# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""picks: the hot picks (docs/lists.md "Hot picks"). A pick request is one line of picks/requests.jsonl (append only,
under the folder lock); active.json is their fold at a time: one pick per ticker, a manual pick wins over a feed pick
and a feed never overwrites it, a manual remove keeps the feeds out of that ticker until its own expiry. The SIP plan
producer reads active.json.

Times are naive US Eastern wall clock text without a zone ("2026-12-14T20:01:56"). Every JSON object keeps the key
order it was built in (json.dumps of a dict built key by key), so the files are byte-equal to the engine's.

The command line (`lists picks add|remove|list|expire`) is picks_main(argv, staging): it writes only <staging>/picks.
"""
import json
import os
import pwd
import random
import re
import sys
import time

from osa.calendar import market as cal
from osa.core import json_io
from osa.data.lists.common import ascii_upper, parse_float_text, parse_iso_time, py_dumps_ordered, py_float


class PickError(Exception):
    """A request the caller got wrong (exit 64); file errors are OSError / RuntimeError (exit 1)."""


SIZE_MIN, SIZE_HARD_MAX = 0.1, 3.0
MANUAL_PRIORITY, FEED_PRIORITY, REASON_MAX = 5, 1, 300
SESSIONS = ("pre", "regular", "post")
_SOURCE_RE = re.compile(r"(manual|finviz):[A-Za-z0-9_.@-]{1,40}\Z")
_TICKER_RE = re.compile(r"[A-Z][A-Z0-9.\-]{0,9}\Z")
_WS = re.compile(r"[ \t\n\v\f\r]+")
_SPLIT = re.compile(r"[,\s]+", re.ASCII)


def _lower(s):
    return "".join(chr(ord(c) + 32) if "A" <= c <= "Z" else c for c in s)


def _repr_str(s):
    """repr(str) for the error texts: '...'."""
    return '"' + s + '"' if "'" in s and '"' not in s else "'" + s + "'"


def s_of(p, k):
    """str(p.get(k)) for a text field, "" when missing or null."""
    v = p.get(k) if isinstance(p, dict) else None
    if v is None:
        return ""
    return v if isinstance(v, str) else json.dumps(v, separators=(",", ":"), ensure_ascii=False)


def _priority_of(p):
    v = p.get("priority")
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return 0
    return int(v)


def _round4(v):
    return float("%.4f" % v)


# ---------------- times ----------------

def naive_of(utc):
    """A naive US Eastern time: the wall clock's seconds counted as if it were UTC."""
    e = cal.to_et(utc)
    return cal.days_from_civil(e.date) * 86400 + e.minute * 60 + e.second


def iso(n):
    """datetime.isoformat() of a whole-second naive time."""
    d = n // 86400
    s = n - d * 86400
    return "%sT%02d:%02d:%02d" % (cal.iso(cal.civil_from_days(d)), s // 3600, s // 60 % 60, s % 60)


def parse_naive(text):
    """datetime.fromisoformat: a naive text as is, an aware one moved to US Eastern; fractions dropped. None when it
    is not a time."""
    t = parse_iso_time(text)
    if t is None:
        return None
    if t.aware:
        return naive_of(t.wall - t.offset)
    return t.wall


def session_end(now, which):
    """The end of the next session named pre (09:30), regular (the close), post or day (the post session's end) after
    now, on a trading day."""
    day = now // 86400
    for _ in range(30):
        d = cal.civil_from_days(day)
        if cal.is_trading_day(d):
            if which == "pre":
                minute = 9 * 60 + 30
            elif which == "regular":
                minute = cal.session_end_minute(d, cal.Session.Regular)
            else:
                minute = cal.session_end_minute(d, cal.Session.Post)
            end = day * 86400 + minute * 60
            if end > now:
                return end
        day += 1
    return now + 86400   # not reached: a trading day comes within 30 days


def resolve_expires(expires, now):
    """"day" (the default), pre, regular, post or an ISO time in the future."""
    text = (expires or "day").strip()
    low = _lower(text)
    if low in ("pre", "regular", "post", "day"):
        return session_end(now, low)
    t = parse_naive(text)
    if t is None:
        raise PickError("expires " + _repr_str(text) + ": an ISO time (2026-11-05T15:30) or pre / regular / post / day")
    if t <= now:
        raise PickError("expires " + text + ": already past (" + iso(now) + ")")
    return t


def is_manual(source):
    return source.startswith("manual:")


def normalize_ticker(ticker):
    t = ascii_upper(ticker.strip())
    if not _TICKER_RE.match(t):
        raise PickError("ticker " + _repr_str(ticker) + " is not a ticker")
    return t


def _login_name():
    try:
        return pwd.getpwuid(os.getuid()).pw_name
    except (KeyError, OSError):
        return ""


def manual_source(user=""):
    """manual:<user>: the user given, else $OSA_PICKS_USER, else the login name, else "user"; [A-Za-z0-9_.@-], 40."""
    if not user:
        user = os.environ.get("OSA_PICKS_USER", "")
    if not user:
        user = _login_name()
    u = "".join(c for c in user if (c.isascii() and c.isalnum()) or c in "_.@-")[:40]
    return "manual:" + (u or "user")


class RequestArgs:
    def __init__(self, ticker="", action="add", side="long", reason="", source="", expires="day", size_factor=1.0,
                 sessions="", priority=None, target_id="", id_suffix=""):
        self.ticker, self.action, self.side, self.reason, self.source = ticker, action, side, reason, source
        self.expires, self.size_factor, self.sessions, self.priority = expires, size_factor, sessions, priority
        self.target_id = target_id   # remove --id
        self.id_suffix = id_suffix   # the id's 6 hex characters (tests); empty: random


def _random_hex6():
    return "%06x" % random.SystemRandom().getrandbits(24)


def make_request(a, now):
    """The request line (an ordered dict) or PickError."""
    if a.action not in ("add", "remove"):
        raise PickError("action " + _repr_str(a.action) + ": add or remove")
    source = a.source or manual_source("")
    if not _SOURCE_RE.match(source):
        raise PickError("source " + _repr_str(source) + ": manual:<user> or finviz:<screen>")
    ticker = normalize_ticker(a.ticker) if (a.ticker or a.action == "add") else ""
    side = _lower((a.side or "long").strip())
    if side not in ("long", "short"):
        raise PickError("side " + _repr_str(side) + ": long or short")
    sf = float(a.size_factor)
    if not (SIZE_MIN <= sf <= SIZE_HARD_MAX):
        raise PickError("size factor " + py_float(sf) +
                        ": 0.1-1 (above 1 up to 3.0, and the trader caps it at its pick_size_factor_max)")
    names = [_lower(x.strip()) for x in _SPLIT.split(a.sessions) if x]
    if not names:
        names = list(SESSIONS)
    bad = [x for x in names if x not in SESSIONS]
    if bad:
        raise PickError("sessions " + ", ".join(bad) + ": pre, regular, post")
    sessions = [s for s in SESSIONS if s in names]
    pr = a.priority if a.priority is not None else MANUAL_PRIORITY if is_manual(source) else FEED_PRIORITY
    if pr < 0 or pr > 9:
        raise PickError("priority %d: 0-9" % pr)
    reason = " ".join(w for w in _WS.split(a.reason) if w)[:REASON_MAX]
    expires_at = resolve_expires(a.expires, now)
    created = iso(now)
    stamp = created[0:4] + created[5:7] + created[8:10] + created[11:13] + created[14:16] + created[17:19]
    r = {"id": stamp + "-" + (ticker or "X") + "-" + (a.id_suffix or _random_hex6()), "ticker": ticker, "side": side,
         "reason": reason, "source": source, "created": created, "expires": a.expires or "day",
         "expires_at": iso(expires_at), "size_factor": _round4(sf), "sessions": sessions, "priority": int(pr),
         "action": a.action}
    if a.target_id:
        r["target_id"] = a.target_id
    return r


def valid_line(r):
    if not isinstance(r, dict):
        return False
    a = s_of(r, "action")
    if a not in ("add", "remove"):
        return False
    src = r.get("source")
    if not isinstance(src, str) or not _SOURCE_RE.match(src):
        return False
    if not isinstance(r.get("created"), str) or not isinstance(r.get("expires_at"), str):
        return False
    if a == "remove":
        return True
    t = r.get("ticker")
    return isinstance(t, str) and bool(_TICKER_RE.match(t))


def parse_requests(text, label, warnings=None):
    """The request lines of a requests.jsonl text; what is not JSON or not a request is skipped with a warning."""
    out = []
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    for n, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            r = json.loads(line)
        except ValueError:
            if warnings is not None:
                warnings.append("%s line %d: not JSON, skipped" % (label, n))
            continue
        if valid_line(r):
            out.append(r)
        elif warnings is not None:
            warnings.append("%s line %d: not a pick request, skipped" % (label, n))
    return out


class Fold:
    def __init__(self):
        self.picks = []     # the active picks: manual first, priority high first, the oldest, the ticker
        self.blocked = {}   # {ticker: until} of the manual removes keeping the feeds out now


def fold_state(requests, now):
    entries = []   # [id, request], in insertion order
    blocks = {}    # ticker -> (from, until), first-insertion order
    for r in requests:
        t = s_of(r, "ticker")
        if s_of(r, "action") == "add":
            b = blocks.get(t)
            created = s_of(r, "created")
            if not is_manual(s_of(r, "source")) and b is not None and b[0] <= created < b[1]:
                continue
            rid = s_of(r, "id")
            for e in entries:
                if e[0] == rid:
                    e[1] = r
                    break
            else:
                entries.append([rid, r])
            continue
        manual = is_manual(s_of(r, "source"))
        target = s_of(r, "target_id")
        keep = []
        for e in entries:
            match = (target and e[0] == target) or (not target and t and s_of(e[1], "ticker") == t)
            if match and (manual or s_of(e[1], "source") == s_of(r, "source")):
                if target:
                    t = s_of(e[1], "ticker")
                continue
            keep.append(e)
        entries = keep
        if manual and t:
            blocks[t] = (s_of(r, "created"), s_of(r, "expires_at"))

    def rank(p):
        return (1 if is_manual(s_of(p, "source")) else 0, s_of(p, "created"), s_of(p, "id"))

    best = {}
    for _id, e in entries:
        ex = parse_naive(s_of(e, "expires_at"))
        if ex is None or ex <= now:
            continue
        tk = s_of(e, "ticker")
        if tk not in best:
            best[tk] = e
        elif rank(e) > rank(best[tk]):
            best[tk] = e
    f = Fold()
    f.picks = sorted(best.values(), key=lambda p: (0 if is_manual(s_of(p, "source")) else 1, -_priority_of(p),
                                                   s_of(p, "created"), s_of(p, "ticker")))
    n = iso(now)
    for t, b in blocks.items():
        if b[0] <= n < b[1]:
            f.blocked[t] = b[1]
    return f


def active_doc(requests, now):
    """active.json at now: {"generated", "picks", "blocked", "counts"}."""
    st = fold_state(requests, now)
    manual = sum(1 for p in st.picks if is_manual(s_of(p, "source")))
    return {"generated": iso(now), "picks": list(st.picks), "blocked": st.blocked,
            "counts": {"active": len(st.picks), "manual": manual, "feed": len(st.picks) - manual,
                       "requests": len(requests)}}


def active_text(doc):
    return py_dumps_ordered(doc, 1) + "\n"


def request_line(r):
    return py_dumps_ordered(r, -1) + "\n"


# ---------------- the folder (<staging>/picks) ----------------

def requests_path(folder):
    return folder + "/requests.jsonl"


def active_path(folder):
    return folder + "/active.json"


def read_requests(folder, warnings=None):
    text = json_io.read_text(requests_path(folder))
    if text is None:
        return []
    return parse_requests(text, requests_path(folder), warnings)


def write_active(folder, now):
    doc = active_doc(read_requests(folder), now)
    ok, why = json_io.atomic_write(active_path(folder), active_text(doc))
    if not ok:
        raise RuntimeError("cannot write " + active_path(folder) + ": " + why)
    return doc


def read_active(folder):
    """{} when missing or not JSON."""
    doc, _ = json_io.read_json(active_path(folder))
    return doc if isinstance(doc, dict) else {}


def append(folder, requests, now):
    """Appends the requests under the folder lock and rewrites active.json (atomic); returns the new active doc."""
    if not requests:
        return read_active(folder)
    text = "".join(request_line(r) for r in requests).encode("utf-8")
    path = requests_path(folder)
    res = {}

    def work():
        if not json_io.write_allowed(path):
            res["err"] = "refused: " + path + " is outside the twin's data folder"
            return
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_CLOEXEC, 0o644)
        except OSError as e:
            res["err"] = "cannot open %s: %s" % (path, e.strerror)
            return
        try:
            ok = os.write(fd, text) == len(text)
            os.fsync(fd)
        except OSError:
            ok = False
        finally:
            os.close(fd)
        if not ok:
            res["err"] = "cannot write " + path
            return
        try:
            res["doc"] = write_active(folder, now)
        except (OSError, RuntimeError) as e:
            res["err"] = str(e)

    locked, why = json_io.with_lock(path, work)
    if not locked:
        raise RuntimeError("cannot lock " + path + ": " + why)
    if "err" in res:
        raise RuntimeError(res["err"])
    return res["doc"]


def _char_pad(x, w):
    return x + " " * max(0, w - len(x))


def list_line(p):
    """One line of `picks list`."""
    v = p.get("size_factor")
    v = float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else 1.0
    if v == 0:
        v = 1.0
    sf = " size x%g" % v if v != 1 else ""
    ses = p.get("sessions")
    ses = [x if isinstance(x, str) else json.dumps(x, separators=(",", ":")) for x in ses] if isinstance(ses, list) \
        else []
    if not ses:
        ses = list(SESSIONS)
    sess = " [" + ",".join(ses) + "]" if ses != list(SESSIONS) else ""
    side = "" if s_of(p, "side") == "long" else " " + s_of(p, "side") + " (recorded, not traded)"
    ea = s_of(p, "expires_at")
    until = (ea[5:16] if len(ea) >= 16 else ea[5:]).replace("T", " ")
    return ("  " + _char_pad(s_of(p, "ticker"), 6) + " " + _char_pad(s_of(p, "source"), 22) + " until " + until + sess
            + " p" + s_of(p, "priority") + sf + side + "  " + s_of(p, "reason") + "  (" + s_of(p, "id") + ")")


# ---------------- the command line ----------------

USAGE = ("usage: lists picks add TICKER [--reason TEXT] [--expires day|pre|regular|post|ISO] [--size-factor F]\n"
         "                       [--sessions pre,regular,post] [--priority N] [--side long|short] [--user NAME] [--json]\n"
         "       lists picks remove [TICKER] [--id ID] [--reason TEXT] [--expires ...] [--user NAME] [--json]\n"
         "       lists picks list [--all] [--json] | expire        (+ --staging DIR, --now ISO)\n")
_VALUED = {"--reason", "--expires", "--size-factor", "--sessions", "--priority", "--side", "--user", "--id", "--staging",
           "--now"}


def _usage(err):
    err.write(USAGE)
    return 64


def picks_main(argv, staging, out=None, err=None):
    """lists picks add|remove|list|expire. Writes only <staging>/picks. Exit 0 done, 64 a bad request or usage, 1 a
    file error."""
    out = out or sys.stdout
    err = err or sys.stderr
    if not argv:
        return _usage(err)
    cmd = argv[0]
    opt, flags, pos = {}, set(), []
    i = 1
    while i < len(argv):
        a = argv[i]
        if a in ("--json", "--all"):
            flags.add(a)
        elif a in _VALUED:
            if i + 1 >= len(argv):
                err.write("error: argument %s: expected one argument\n" % a)
                return 64
            i += 1
            opt[a] = argv[i]
        elif a.startswith("-"):
            err.write("error: unknown option %s\n" % a)
            return _usage(err)
        else:
            pos.append(a)
        i += 1
    folder = opt.get("--staging", staging) + "/picks"
    now = naive_of(int(time.time()))
    if "--now" in opt:
        t = parse_naive(opt["--now"])
        if t is None:
            err.write("error: --now: an ISO time (naive US Eastern)\n")
            return 64
        now = t
    test_id = os.environ.get("OSA_PICKS_TEST_ID", "")
    try:
        if cmd == "add":
            if len(pos) != 1:
                err.write("error: add: one ticker\n")
                return 64
            a = RequestArgs(ticker=pos[0], action="add", side=opt.get("--side", "long"), reason=opt.get("--reason", ""),
                            source=manual_source(opt.get("--user", "")), expires=opt.get("--expires", "day"),
                            sessions=opt.get("--sessions", ""), id_suffix=test_id)
            if "--size-factor" in opt:
                v = parse_float_text(opt["--size-factor"])
                if v is None:
                    raise PickError("size factor " + opt["--size-factor"] + " is not a number")
                a.size_factor = v
            if "--priority" in opt:
                t = opt["--priority"].strip()
                if not re.fullmatch(r"\s*[+-]?[0-9]+", t):
                    raise PickError("priority " + opt["--priority"] + " is not a whole number")
                a.priority = int(t)
            req = make_request(a, now)
            append(folder, [req], now)
            if "--json" in flags:
                out.write(request_line(req))
            else:
                out.write("added %s (%s, until %s, id %s)\n" % (s_of(req, "ticker"), s_of(req, "source"),
                                                                s_of(req, "expires_at"), s_of(req, "id")))
                if req["size_factor"] > 1:
                    out.write("note: a size factor above 1 is capped by the trade setting pick_size_factor_max "
                              "(default 1)\n")
                if s_of(req, "side") != "long":
                    out.write("note: short picks are recorded but not traded yet\n")
            return 0
        if cmd == "remove":
            if len(pos) > 1:
                return _usage(err)
            a = RequestArgs(ticker=pos[0] if pos else "", target_id=opt.get("--id", ""), action="remove",
                            reason=opt.get("--reason", ""), source=manual_source(opt.get("--user", "")),
                            expires=opt.get("--expires", "day"), id_suffix=test_id)
            if not a.ticker and not a.target_id:
                raise PickError("remove: a ticker or --id")
            req = make_request(a, now)
            append(folder, [req], now)
            if "--json" in flags:
                out.write(request_line(req))
            else:
                out.write("removed %s (feeds kept out until %s)\n" % (s_of(req, "ticker") or s_of(req, "target_id"),
                                                                      s_of(req, "expires_at")))
            return 0
        if pos:
            return _usage(err)
        if cmd == "expire":
            before = read_active(folder)
            doc = write_active(folder, now)
            was = {s_of(p, "ticker") for p in before.get("picks", [])} if isinstance(before.get("picks"), list) \
                else set()
            is_ = {s_of(p, "ticker") for p in doc["picks"]}
            gone = ", ".join(sorted(was - is_))
            out.write("%d active, expired or removed since the last fold: %s\n" % (doc["counts"]["active"],
                                                                                    gone or "none"))
            return 0
        if cmd == "list":
            warns = []
            reqs = read_requests(folder, warns)
            for w in warns:
                err.write(w + "\n")
            st = fold_state(reqs, now)
            if "--json" in flags:
                out.write(py_dumps_ordered({"now": iso(now), "picks": st.picks, "blocked": st.blocked}, 1) + "\n")
                return 0
            out.write("%d active hot pick(s) at %s (%s):\n" % (len(st.picks), iso(now), folder))
            for p in st.picks:
                out.write(list_line(p) + "\n")
            if st.blocked:
                out.write("kept out of the feeds (manual remove): " + ", ".join(
                    "%s until %s" % (k, v[11:16]) for k, v in st.blocked.items()) + "\n")
            if "--all" in flags:
                day = iso(now)[:10]
                out.write("today's requests:\n")
                for q in reqs:
                    c = s_of(q, "created")
                    if not c.startswith(day):
                        continue
                    t = s_of(q, "ticker") or s_of(q, "target_id")
                    out.write("  %s %s %s %s %s\n" % (c[11:], s_of(q, "action").ljust(6), t.ljust(6), s_of(q, "source"),
                                                      s_of(q, "reason")))
            return 0
        return _usage(err)
    except PickError as e:
        err.write("error: %s\n" % e)
        return 64
    except (OSError, RuntimeError) as e:
        err.write("error: %s\n" % e)
        return 1


# ---- the news hot path's picks (A197; the old OSA cpp/osa_news_hot/worker.h add_pick_reason)
# the old OSA's hot worker ran `osa_sip_picks add SYM --reason R --expires day --user USER --priority 3` with R the first
# 200 code points of its reason: a manual:<user> pick (news_hot, pm_trigger, gap_plan, event) for the day at priority 3
HOT_PICK_PRIORITY = 3
HOT_REASON_MAX = 200


def hot_pick(sym, reason, user, now, id_suffix=""):
    return make_request(RequestArgs(ticker=sym, action="add", reason=reason[:HOT_REASON_MAX],
                                    source=manual_source(user), expires="day", priority=HOT_PICK_PRIORITY,
                                    id_suffix=id_suffix), now)


def adds_since(requests, source, now, seconds):
    """The adds of `source` created in the `seconds` before now (old_osa's pm_budget window: now - created <=
    seconds)."""
    n = 0
    for r in requests:
        if s_of(r, "action") != "add" or s_of(r, "source") != source:
            continue
        c = parse_naive(s_of(r, "created"))
        if c is not None and c <= now and now - c <= seconds:
            n += 1
    return n
