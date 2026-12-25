# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""chain: the default audit sink. One append-only JSON-lines file per US Eastern day, $OSA_PUBLIC_DATA/audit/<day>.jsonl,
each record one line:
  {"actor":..,"core":..,"day":..,"epoch":..,"payload":{..},"prev":"<sha256>","seq":N,"time":..,"type":..,"v":1,"hash":"<sha256>"}
The canonical line of a record is its compact JSON (keys sorted) without "hash"; "hash" is the SHA-256 of that line,
written as the line's last field, and "prev" is the previous record's "hash". The first record of a day chains to the
last record of the previous day file (64 zeros for the very first record). The day a record goes to is the US Eastern
day of the write. Before the first record of a day the last earlier day is sealed: a "day_seal" record
{records, last_hash} closes its file.

Writes: under an exclusive flock of the day file, waiting at most lock_wait_ms; one write of the line, fsync. A
failure raises ONE alert ("audit:write_failed") until a write succeeds again; the event is dropped and the caller goes
on (trading is never stopped by the audit trail)."""
import errno
import fcntl
import hashlib
import json
import os
import threading
import time as _time

from osa.audit import events as ev
from osa.calendar import market as cal
from osa.core import json_io
from osa.manager.alerts import AlertLog

GENESIS = "0" * 64
_HASH_KEY = ',"hash":"'
_SUFFIX = len(_HASH_KEY) + 64 + 2


def sha256_hex(data):
    if isinstance(data, str):
        data = data.encode("utf-8", "surrogateescape")
    return hashlib.sha256(data).hexdigest()


def canonical_line(rec):
    """The canonical text of a record: compact JSON, keys sorted, no "hash"."""
    return json_io.dumps({k: v for k, v in rec.items() if k != "hash"})


def chained_line(canonical):
    """(line, hash): the canonical line with its "hash" as the last field."""
    h = sha256_hex(canonical)
    return canonical[:-1] + _HASH_KEY + h + '"}', h


def _split_line(line):
    """(canonical, hash) of a written line; None when it is not a chained line."""
    if len(line) < _SUFFIX + 2 or not line.endswith("}"):
        return None
    at = len(line) - _SUFFIX
    if line[at:at + len(_HASH_KEY)] != _HASH_KEY or line[-2] != '"':
        return None
    h = line[at + len(_HASH_KEY):at + len(_HASH_KEY) + 64]
    if any(c not in "0123456789abcdef" for c in h):
        return None
    return line[:at] + "}", h


def _parse(text):
    try:
        return json.loads(text)
    except ValueError:
        return None


def day_path(d, day):
    return os.path.join(d, day + ".jsonl")


def audit_days(d):
    """The day files in d, oldest first (YYYY-MM-DD)."""
    out = []
    try:
        names = os.listdir(d)
    except OSError:
        return out
    for n in names:
        if len(n) == 16 and n[10:] == ".jsonl":
            dt = cal.parse_date(n[:10])
            if dt is not None and cal.iso(dt) == n[:10]:
                out.append(n[:10])
    return sorted(out)


def _lock_fd(fd, op, wait_ms):
    waited = 0
    while True:
        try:
            fcntl.flock(fd, op | fcntl.LOCK_NB)
            return True
        except OSError as e:
            if e.errno not in (errno.EWOULDBLOCK, errno.EAGAIN, errno.EINTR):
                return False
        if waited >= wait_ms:
            return False
        _time.sleep(0.005)
        waited += 5


def _read_fd(fd):
    chunks = []
    off = 0
    while True:
        b = os.pread(fd, 65536, off)
        if not b:
            break
        chunks.append(b)
        off += len(b)
    return b"".join(chunks).decode("utf-8", "surrogateescape")


def _last_line(text):
    end = text.rfind("\n")
    if end < 0:
        return ""
    start = text.rfind("\n", 0, end)
    return text[start + 1:end]


class _Tail:
    def __init__(self):
        self.hash = GENESIS
        self.seq = 0
        self.sealed = False


def _tail_of(text):
    """The last record's tail; None when the last line is not a chained record."""
    t = _Tail()
    line = _last_line(text)
    if not line:
        return t
    sp = _split_line(line)
    if sp is None:
        return None
    j = _parse(sp[0])
    if not isinstance(j, dict):
        return None
    t.hash = sp[1]
    s = j.get("seq", 0)
    t.seq = s if isinstance(s, int) and not isinstance(s, bool) else 0
    t.sealed = j.get("type", "") == ev.DAY_SEAL
    return t


def _previous_tail(d, day, wait_ms):
    for p in reversed(audit_days(d)):
        if p >= day:
            continue
        try:
            fd = os.open(day_path(d, p), os.O_RDONLY | os.O_CLOEXEC)
        except OSError:
            continue
        try:
            text = _read_fd(fd) if _lock_fd(fd, fcntl.LOCK_SH, wait_ms) else None
        finally:
            os.close(fd)
        if text is None:
            continue
        t = _tail_of(text)
        if t is not None and t.seq > 0:
            return t   # an empty file passes the link on
    return _Tail()


class ChainOptions:
    def __init__(self, dir="", alerts_path="", lock_wait_ms=1000, clock=None):
        self.dir = dir                    # $OSA_PUBLIC_DATA/audit
        self.alerts_path = alerts_path    # "" = no alert (tests)
        self.lock_wait_ms = lock_wait_ms
        self.clock = clock or (lambda: int(_time.time()))


class JsonlChainSink(ev.AuditSink):
    def __init__(self, o):
        self._o = o
        self._alerts = AlertLog(o.alerts_path) if o.alerts_path else None
        self._mu = threading.Lock()
        self._sealed_through = ""
        self._failures = 0
        self._alerted = False

    def dir(self):
        return self._o.dir

    def failures(self):
        return self._failures

    def alerted(self):
        return self._alerted

    def _fail(self, why, now):
        self._failures += 1
        if self._alerted:
            return
        self._alerted = True
        try:
            if self._alerts:
                self._alerts.raise_("audit:write_failed", "error", "audit trail write failed: " + why +
                                    " (events are dropped until it writes again; trading goes on)", now)
        except Exception:
            pass

    def _append(self, day, rec):
        """One record appended to day under the file's lock (seq, prev and hash set here). (ok, why)."""
        path = day_path(self._o.dir, day)
        try:
            json_io._check(path)
            os.makedirs(self._o.dir, exist_ok=True)
            fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_CLOEXEC, 0o644)
        except json_io.WriteRefused as e:
            return False, str(e)
        except OSError as e:
            return False, "cannot open %s: %s" % (path, e.strerror)
        try:
            if not _lock_fd(fd, fcntl.LOCK_EX, self._o.lock_wait_ms):
                return False, "no lock on %s within %d ms" % (path, self._o.lock_wait_ms)
            text = _read_fd(fd)
            seal = rec.get("type", "") == ev.DAY_SEAL
            prefix = "\n" if text and not text.endswith("\n") else ""
            if not text:
                if seal:
                    return True, ""   # nothing to seal
                t = _previous_tail(self._o.dir, day, self._o.lock_wait_ms)
                t.seq = 0
            else:
                t = _tail_of(text)
                if t is None:
                    return False, "the last line of " + path + " is not a chained record"
                if t.sealed:
                    if seal:
                        return True, ""
                    return False, day + " is sealed: no record may follow its seal"
            if seal:
                rec["payload"] = {"records": t.seq, "last_hash": t.hash}
            rec["seq"] = t.seq + 1
            rec["prev"] = t.hash
            rec["day"] = day
            rec["v"] = 1
            line = prefix + chained_line(canonical_line(rec))[0] + "\n"
            json_io._write_all(fd, line.encode("utf-8", "surrogateescape"))
            os.fsync(fd)
            return True, ""
        except OSError as e:
            return False, "cannot write %s: %s" % (path, e.strerror)
        finally:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            finally:
                os.close(fd)

    def seal_before(self, day):
        """Seal every day file before day whose last record is not a seal. (ok, why)."""
        ok, why = True, ""
        for d in audit_days(self._o.dir):
            if d >= day:
                break
            now = self._o.clock()
            rec = {"type": ev.DAY_SEAL, "epoch": now, "time": cal.et_iso(now), "core": "", "actor": ev.SYSTEM}
            a, w = self._append(d, rec)
            if not a:
                ok = False
                why = why or w
        return ok, why

    def tick(self, now):
        try:
            with self._mu:
                day = cal.iso(cal.to_et(now).date)
                if self._sealed_through == day:
                    return
                ok, why = self.seal_before(day)
                if ok:
                    self._sealed_through = day
                else:
                    self._fail(why, now)
        except Exception:
            pass

    def emit(self, e):
        now = 0
        try:
            with self._mu:
                now = self._o.clock()
                day = cal.iso(cal.to_et(now).date)
                if self._sealed_through != day:
                    ok, why = self.seal_before(day)
                    if not ok:
                        self._fail(why, now)
                        return
                    self._sealed_through = day
                epoch = e.epoch or now
                rec = {"type": e.type, "epoch": epoch, "time": e.time or cal.et_iso(epoch), "core": e.core,
                       "actor": e.actor or ev.SYSTEM,
                       "payload": e.payload if isinstance(e.payload, dict) else {"value": e.payload}}
                ok, why = self._append(day, rec)
                if not ok:
                    self._fail(why, now)
                    return
                self._alerted = False
                if e.type == ev.STOP_FAILED and self._alerts:
                    p = rec["payload"]
                    self._alerts.raise_("stop_failed:" + e.core + ":" + p.get("symbol", ""), "error",
                                        e.core + ": " + p.get("symbol", "") + ": the protective stop was refused (" +
                                        p.get("why", "") + "): the position was " +
                                        p.get("action", "closed at the market"), epoch)
        except Exception as x:
            try:
                self._fail("exception: %s" % x, now)
            except Exception:
                pass


# ---------------- verify ----------------

class VerifyResult:
    def __init__(self, ok=True, days=0, records=0, file="", line=0, why=""):
        self.ok, self.days, self.records, self.file, self.line, self.why = ok, days, records, file, line, why

    def text(self):
        if self.ok:
            return "OK: %d day(s), %d record(s)" % (self.days, self.records)
        return "BROKEN %s:%d: %s" % (self.file, self.line, self.why)


def _broken(r, name, line, why):
    r.ok, r.file, r.line, r.why = False, name, line, why
    return None


def _check_file(d, day, prev, sealed_required, r):
    """One day file chained from prev; the day's last hash, or None when broken (r says why)."""
    name = day + ".jsonl"
    text = json_io.read_text(day_path(d, day))
    if text is None:
        return _broken(r, name, 0, "cannot read the file")
    r.days += 1
    pos, n, sealed = 0, 0, False
    while pos < len(text):
        nl = text.find("\n", pos)
        n += 1
        if nl < 0:
            return _broken(r, name, n, "torn line (no newline at the end of the file)")
        line = text[pos:nl]
        pos = nl + 1
        sp = _split_line(line)
        if sp is None:
            return _broken(r, name, n, "not a chained record (no hash field at the end)")
        canon, h = sp
        if sha256_hex(canon) != h:
            return _broken(r, name, n, "the hash does not match the line (the line was edited)")
        j = _parse(canon)
        if not isinstance(j, dict):
            return _broken(r, name, n, "not a JSON record")
        if sealed:
            return _broken(r, name, n, "a record after the day's seal")
        seq = j.get("seq", -1)
        if not isinstance(seq, int) or isinstance(seq, bool):
            seq = -1
        if seq != n:
            return _broken(r, name, n, "seq %d where %d belongs (a line was deleted, added or moved)" % (seq, n))
        p = j.get("prev") if isinstance(j.get("prev"), str) else ""
        if p != prev:
            return _broken(r, name, n, "the first record does not chain to the last record of the day before" if n == 1
                           else "prev does not match the hash of the line before (a line was deleted, added or moved)")
        if j.get("day", "") != day:
            return _broken(r, name, n, "the record's day is not the file's day")
        t = j.get("type", "")
        if t == ev.DAY_SEAL:
            pl = j.get("payload", {}) if isinstance(j.get("payload"), dict) else {}
            if pl.get("records", -1) != n - 1 or pl.get("last_hash", "") != prev:
                return _broken(r, name, n, "the seal does not match the records before it")
            sealed = True
        elif not ev.known_type(t):
            return _broken(r, name, n, "unknown event type '" + str(t) + "'")
        else:
            r.records += 1
        prev = h
    if sealed_required and n > 0 and not sealed:
        return _broken(r, name, n, "the day is not sealed though a later day has records")
    return prev


def _day_end_hash(d, day, prev):
    """(hash, None) of a day file whose last line is intact (prev passes through an empty file), or (None, result)."""
    text = json_io.read_text(day_path(d, day))
    if text is None:
        return None, VerifyResult(False, 0, 0, day + ".jsonl", 0, "cannot read the file")
    line = _last_line(text)
    if not line:
        return prev, None
    sp = _split_line(line)
    if sp is None or sha256_hex(sp[0]) != sp[1]:
        return None, VerifyResult(False, 0, 0, day + ".jsonl", text.count("\n"),
                                  "the last record (the link to the next day) was edited")
    return sp[1], None


def verify_all(d):
    r = VerifyResult()
    days = audit_days(d)
    prev = GENESIS
    for i, day in enumerate(days):
        prev = _check_file(d, day, prev, i + 1 < len(days), r)
        if prev is None:
            return r
    return r


def verify_day(d, day):
    r = VerifyResult()
    days = audit_days(d)
    if day not in days:
        return VerifyResult(False, 0, 0, day + ".jsonl", 0, "no audit file for this day")
    i = days.index(day)
    prev = GENESIS
    for b in days[:i]:
        prev, bad = _day_end_hash(d, b, prev)
        if bad is not None:
            return bad
    _check_file(d, day, prev, i + 1 < len(days), r)
    return r
