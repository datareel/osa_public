# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""trade_memory: rules cores learn from their own past trades before making similar ones.

* Every closed round trip appends one record to $OSA_PUBLIC_DATA/memory/trades.jsonl: core, model, setup (the
  plan's Entry_Style), entry time bucket, price band, gap bucket, relative-volume bucket, news flag, market regime, the
  options lean at the entry, hold time, R multiple and P&L. A record has an id (core|day|symbol|closed time): adding
  it twice is a no-op, so a manager that rebuilds a day after a restart does not duplicate it.
* Before a rules entry the core looks up records that match the entry on the configured keys (core.json
  "memory.keys") from the lookback window of EARLIER trading days only: a trade closed today, or later, is never
  seen. A replay or a rebuild gets the same answer whatever order the cores ran in (no look-ahead).
* The verdict: fewer than min_samples matches -> "not_enough" (the entry goes ahead); a win rate under min_win_rate
  or an average R under min_avg_r -> "poor" (enforce: skip or half size; shadow: logged only).

The store's backend: memory/store.json {"backend": "jsonl" | "oodb"}; no file means jsonl. "oodb" is the record
store (osa.store.record_store: a JSON Lines stand-in until the binary format is decided) in memory/trades.oodb.
Lookups give the same answers on both. The engine's seed from the stock project's ledgers is not ported.
"""
import math
import os
import sys
import threading
import weakref
from dataclasses import dataclass

from osa.calendar import market as cal
from osa.core.cnum import cround, jvalue
from osa.core.json_io import append_jsonl, dumps, read_json, read_jsonl, renamed_source
from osa.core.types import Dir, dollars
from osa.store.record_store import WriterClaim, open_record_store


# ---------------- buckets ----------------

def entry_bucket(t):
    """US Eastern: pre < 09:30 <= open < 10:00 <= am < 11:30 <= mid < 14:00 <= pm < 16:00 <= post."""
    m = cal.to_et(t).minute
    if m < 570:
        return "pre"
    if m < 600:
        return "open"
    if m < 690:
        return "am"
    close = cal.close_minute(cal.to_et(t).date)   # A276: the close (13:00 on a half day)
    if m < 840 and m < close:
        return "mid"
    if m < close:
        return "pm"
    return "post"


def _fin(x):
    return isinstance(x, (int, float)) and math.isfinite(x)


def price_band(p):
    if not _fin(p) or p <= 0:
        return "unknown"
    if p < 2:
        return "u2"
    if p < 5:
        return "2_5"
    if p < 10:
        return "5_10"
    if p < 20:
        return "10_20"
    if p < 50:
        return "20_50"
    return "50up"


def gap_bucket(c):
    if not _fin(c):
        return "unknown"
    pct = c * 100
    if pct < 0:
        return "down"
    if pct < 10:
        return "0_10"
    if pct < 25:
        return "10_25"
    if pct < 50:
        return "25_50"
    if pct < 100:
        return "50_100"
    return "100up"


def rvol_bucket(r):
    if not _fin(r) or r < 0:
        return "unknown"
    if r < 2:
        return "u2"
    if r < 5:
        return "2_5"
    if r < 20:
        return "5_20"
    return "20up"


def news_flag(catalyst):
    if not _fin(catalyst):
        return "unknown"
    return "yes" if catalyst > 0 else "no"


def score_band(s):
    """A hold plan's score (0-100); 0 or less / NaN -> unknown."""
    if not _fin(s) or s <= 0:
        return "unknown"
    if s < 50:
        return "u50"
    if s < 60:
        return "50_60"
    if s < 70:
        return "60_70"
    if s < 80:
        return "70_80"
    if s < 90:
        return "80_90"
    return "90up"


# ---------------- records ----------------

@dataclass
class TradeRecord:
    core: str = ""
    model: str = ""
    day: str = ""
    symbol: str = ""
    setup: str = ""              # Entry_Style ("" -> "unknown")
    entry_bucket: str = ""
    price_band: str = ""
    gap_bucket: str = ""
    rvol_bucket: str = ""
    news: str = ""
    regime: str = "unknown"
    options_lean: str = "unknown"   # bullish | bearish | neutral | absent; unknown for older records
    entered: int = 0
    closed: int = 0
    hold_min: int = 0
    r_mult: float = 0.0          # P&L / (risk per share x shares bought); 0 when the risk is not known
    pnl: float = 0.0             # dollars
    source: str = "osa"
    side: str = "long"           # long | short; a record without the field is long
    # a hold position: the plan id (non-empty marks a hold record), calendar days held, score band, first buy day,
    # why it closed; day trade records carry none of these
    plan_id: str = ""
    hold_days: int = -1
    score_band: str = "unknown"
    entry_day: str = "unknown"
    exit_reason: str = "unknown"

    def is_hold(self):
        return bool(self.plan_id)

    def id(self):
        """One trade, one id: the entry time, not the close (12/23: a restart's replay closed a trade again at another
        minute and the store kept both). The close time only when the entry time is unknown. A short adds "short"; a
        hold record adds its plan id."""
        if self.entered <= 0:
            return self.legacy_id()
        return "%s|%s|%s|e%d%s%s" % (self.core, self.day, self.symbol, self.entered,
                                     "|short" if self.side == "short" else "",
                                     "" if not self.plan_id else "|" + self.plan_id)

    def legacy_id(self):
        """The id before 12/23 (core|day|symbol|close time[|plan id]): the key of the records stored before then."""
        return "%s|%s|%s|%d%s" % (self.core, self.day, self.symbol, self.closed,
                                  "" if not self.plan_id else "|" + self.plan_id)

    def key(self, k):
        if k == "setup":
            return self.setup or "unknown"
        if k in ("core", "model", "entry_bucket", "price_band", "gap_bucket", "rvol_bucket", "news", "regime",
                 "options_lean", "score_band"):
            return getattr(self, k)
        return ""

    def to_json(self):
        j = {"id": self.id(), "core": self.core, "model": self.model, "day": self.day, "symbol": self.symbol,
             "setup": self.setup or "unknown", "entry_bucket": self.entry_bucket, "price_band": self.price_band,
             "gap_bucket": self.gap_bucket, "rvol_bucket": self.rvol_bucket, "news": self.news, "regime": self.regime,
             "options_lean": self.options_lean, "entered": self.entered, "closed": self.closed,
             "hold_min": self.hold_min, "r_mult": cround(float(self.r_mult) * 1000) / 1000,
             "pnl": cround(float(self.pnl) * 100) / 100, "source": self.source}
        if self.side == "short":
            j["side"] = self.side
        if self.is_hold():
            j.update({"plan_id": self.plan_id, "hold_days": self.hold_days, "score_band": self.score_band,
                      "entry_day": self.entry_day, "exit_reason": self.exit_reason})
        return j

    @staticmethod
    def from_json(j):
        """The record, or None (not an object, a required key missing, a wrong kind, a bad day)."""
        if not isinstance(j, dict) or any(k not in j for k in ("core", "day", "symbol", "closed")):
            return None
        try:
            r = TradeRecord(
                core=jvalue(j, "core", ""), model=jvalue(j, "model", ""), day=jvalue(j, "day", ""),
                symbol=jvalue(j, "symbol", ""), setup=jvalue(j, "setup", "unknown"),
                entry_bucket=jvalue(j, "entry_bucket", "unknown"), price_band=jvalue(j, "price_band", "unknown"),
                gap_bucket=jvalue(j, "gap_bucket", "unknown"), rvol_bucket=jvalue(j, "rvol_bucket", "unknown"),
                news=jvalue(j, "news", "unknown"), regime=jvalue(j, "regime", "unknown"),
                options_lean=jvalue(j, "options_lean", "unknown"), entered=jvalue(j, "entered", 0),
                closed=jvalue(j, "closed", 0), hold_min=jvalue(j, "hold_min", 0), r_mult=jvalue(j, "r_mult", 0.0),
                pnl=jvalue(j, "pnl", 0.0), source=renamed_source(jvalue(j, "source", "osa")), side=jvalue(j, "side", "long"),
                plan_id=jvalue(j, "plan_id", ""), hold_days=jvalue(j, "hold_days", -1),
                score_band=jvalue(j, "score_band", "unknown"), entry_day=jvalue(j, "entry_day", "unknown"),
                exit_reason=jvalue(j, "exit_reason", "unknown"))
        except TypeError:
            return None
        return r if cal.parse_date(r.day) is not None else None


def carried_record(record, from_day):
    """A262: the trade record an AI core carried overnight (its carry plan's memory.record). A record saved before
    A262 has an empty day, which from_json refuses: such a record is read with the day it was carried from.
    (record, why): None (why set) only for a record that cannot be read at all."""
    r = TradeRecord.from_json(record)
    if r is not None:
        return r, ""
    if isinstance(record, dict):
        d = record.get("day")
        if not (isinstance(d, str) and cal.parse_date(d) is not None):
            r = TradeRecord.from_json(dict(record, day=from_day))
            if r is not None:
                return r, ""
    if not isinstance(record, dict):
        return None, "the carried trade record is missing"
    return None, ("the carried trade record cannot be read (core, day, symbol or closed missing or bad; carried from '"
                  + from_day + "')")


def _lower_ascii(s):
    return "".join(c.lower() if c.isascii() else c for c in s)


def entry_features(core, model, row, now, regime="unknown"):
    """The features of an entry before it is placed (the query of a lookup). A437: a row with no Entry_Style takes
    its entry state ("entry still ok", "chasing", "missed"); A471: a short row with neither, its direction."""
    es = getattr(row, "entry_state", "")
    setup = row.entry_style if row.entry_style else (_lower_ascii(es) if es else "unknown")
    if setup == "unknown" and row.side == Dir.Short and row.direction:
        setup = "short " + _lower_ascii(row.direction)
    return TradeRecord(core=core, model=model, symbol=row.symbol, setup=setup,
                       entry_bucket=entry_bucket(now), price_band=price_band(dollars(row.buy)),
                       gap_bucket=gap_bucket(row.change), rvol_bucket=rvol_bucket(row.rvol),
                       news=news_flag(row.catalyst), regime=regime, entered=now)


@dataclass
class MemoryStats:
    n: int = 0
    wins: int = 0
    win_rate: float = 0.0
    avg_r: float = 0.0
    pnl: float = 0.0

    def to_json(self):
        return {"matches": self.n, "wins": self.wins, "win_rate": cround(float(self.win_rate) * 1000) / 1000,
                "avg_r": cround(float(self.avg_r) * 1000) / 1000, "pnl": cround(float(self.pnl) * 100) / 100}


@dataclass
class MemoryVerdict:
    verdict: str = ""     # off | not_enough | ok | poor
    action: str = ""      # none | skip | half_size: what is done (enforce) or would be done (shadow)
    applied: bool = False  # enforce mode and a poor verdict


def memory_verdict(m, s):
    if not m.enabled:
        return MemoryVerdict("off", "none", False)
    if s.n < m.min_samples:
        return MemoryVerdict("not_enough", "none", False)
    poor = s.win_rate < m.min_win_rate or s.avg_r < m.min_avg_r
    return MemoryVerdict("poor" if poor else "ok", ("skip" if m.action == "skip" else "half_size") if poor else "none",
                         poor and m.mode == "enforce")


# ---------------- the store ----------------

BACKENDS = ("jsonl", "oodb")


def load_memory_backend(prod_data):
    """(backend, why): store.json's backend. A missing file is jsonl with why ""; a bad file (unknown key, unknown
    backend, not JSON) is refused: jsonl with the reason."""
    p = os.path.join(prod_data, "memory", "store.json")
    if not os.path.exists(p):
        return "jsonl", ""

    def bad(m):
        return "jsonl", "%s: %s (the store stays jsonl)" % (p, m)
    j, why = read_json(p)
    if j is None:
        return bad(why)
    if not isinstance(j, dict):
        return bad("not a JSON object")
    for k in sorted(j):
        if k not in ("backend", "description"):
            return bad('unknown key "%s"' % k)
    if not isinstance(j.get("backend"), str) or j["backend"] not in BACKENDS:
        return bad('"backend" must be "jsonl" or "oodb"')
    return j["backend"], ""


# A restart's replay (sip_manager): while a core replays its day, every trade store of this process (the shared trade
# memory, each AI memory) keeps that core's new records in memory only: lookups see them, nothing is written. Once the
# manager knows whether the replay stands: commit_replay_records writes them; drop_replay_records forgets them.
_replay_lock = threading.Lock()
_replay_held = set()
_replay_stores = weakref.WeakSet()


def register_replay_store(m):
    """A store that takes part (it has replay_commit(core) and replay_drop(core))."""
    with _replay_lock:
        _replay_stores.add(m)


def hold_replay_records(core):
    with _replay_lock:
        _replay_held.add(core)


def replay_records_held(core):
    with _replay_lock:
        return core in _replay_held


def _end_hold(core):
    with _replay_lock:
        _replay_held.discard(core)
        return list(_replay_stores)


def commit_replay_records(core):
    for m in _end_hold(core):
        m.replay_commit(core)


def drop_replay_records(core):
    for m in _end_hold(core):
        m.replay_drop(core)


def trade_memory_path(prod_data, backend):
    return os.path.join(prod_data, "memory", "trades.oodb" if backend == "oodb" else "trades.jsonl")


class TradeMemory:
    """path: the JSONL file (backend jsonl) or the database folder (oodb). writer: this process is the store's ONE
    writer (oodb): it claims writer.lock for its life; a refused claim leaves the store read-only (add() fails with
    the reason). A reader never writes."""

    def __init__(self, path, backend="jsonl", writer=True):
        self._path = path
        self._backend = backend
        self._writer = writer
        self._error = ""
        self._claim = None
        self._recs = []
        self._ids = set()
        self._held = []
        self._dups = 0
        register_replay_store(self)
        if backend == "oodb" and writer:
            self._claim = WriterClaim()
            ok, why = self._claim.claim(path)
            if not ok:
                self._claim = None
                self._writer = False
                self._error = "read-only: " + why
            else:
                ok, why = open_record_store(path).recover()
                if not ok:
                    self._error = why
        self.reload()

    def path(self):
        return self._path

    def backend(self):
        return self._backend

    def records(self):
        return self._recs

    def has(self, rid):
        return rid in self._ids

    def error(self):
        """"" when the store loaded; else why. With damage the store holds no records (a lookup says not_enough,
        the entry goes ahead) until it is repaired."""
        return self._error

    def _take(self, j):
        r = TradeRecord.from_json(j)
        if r is None or r.id() in self._ids:
            return
        self._ids.add(r.id())
        self._recs.append(r)

    def reload(self):
        self._recs, self._ids = [], set()
        if self._backend == "jsonl":
            for j in read_jsonl(self._path)[0]:
                self._take(j)
            return
        import json
        recs, why = open_record_store(self._path).read_all()
        if why:
            self._error = why    # never a partial set that could mislead a verdict
            return
        if not self._error.startswith("read-only: "):
            self._error = ""
        for d in recs:
            try:
                j = json.loads(d.body)
            except ValueError:
                continue
            self._take(j)

    def held(self):
        """Records held back for a replaying core."""
        return len(self._held)

    def duplicates(self):
        """Second closes of a stored trade, ignored."""
        return self._dups

    def replay_commit(self, core):
        keep = []
        for r in self._held:
            if r.core != core:
                keep.append(r)
                continue
            ok, why = self._store(r)
            if not ok:
                sys.stderr.write("trade_memory: %s: not stored after the replay: %s\n" % (r.id(), why))
        self._held = keep

    def replay_drop(self, core):
        gone = {r.id() for r in self._held if r.core == core}
        self._held = [r for r in self._held if r.core != core]
        if not gone:
            return
        self._ids -= gone
        self._recs = [r for r in self._recs if r.id() not in gone]

    def add(self, r):
        """(ok, why): appends a record (a no-op when its id is stored: a replay's second close changes nothing)."""
        if r.id() in self._ids:
            self._dups += 1
            sys.stderr.write("trade_memory: %s: duplicate close ignored (closed %d)\n" % (r.id(), r.closed))
            return True, ""
        if replay_records_held(r.core):   # its core is replaying a restart: held until the replay stands or not
            self._ids.add(r.id())
            self._recs.append(r)
            self._held.append(r)
            return True, ""
        ok, why = self._store(r)
        if not ok:
            return False, why
        self._ids.add(r.id())
        self._recs.append(r)
        return True, ""

    def _store(self, r):
        if self._backend == "oodb":
            if not self._writer:
                return False, "the store is open read-only here" + (": " + self._error if self._error else "")
            got, why = open_record_store(self._path).put(r.id(), dumps(r.to_json()))
            if got == "failed":
                return False, why
        else:
            ok, why = append_jsonl(self._path, r.to_json())
            if not ok:
                return False, why
        return True, ""

    def lookup(self, q, keys, day, lookback_days):
        """Records matching q on every key, closed on a day in [day - lookback_days, day) (calendar days). Only
        records of q's kind (a hold or a day trade) and, for day trades, q's side are matched."""
        s = MemoryStats()
        today = cal.iso(day)
        first = cal.iso(cal.civil_from_days(cal.days_from_civil(day) - lookback_days))
        rsum = 0.0
        for r in self._recs:
            if r.day >= today or r.day < first:
                continue
            if r.is_hold() != q.is_hold() or (not q.is_hold() and r.side != q.side):
                continue
            if any(r.key(k) != q.key(k) for k in keys):
                continue
            s.n += 1
            if r.pnl > 0:
                s.wins += 1
            rsum += r.r_mult
            s.pnl += r.pnl
        if s.n:
            s.win_rate = s.wins / s.n
            s.avg_r = rsum / s.n
        return s

    def close(self):
        if self._claim is not None:
            self._claim.release()
            self._claim = None


def open_trade_memory(prod_data, writer, notes=None):
    """The store the manager uses: store.json's backend under prod_data (notes: the backend, a refused store.json, a load
    error)."""
    b, why = load_memory_backend(prod_data)
    if why and notes is not None:
        notes.append("trade_memory: " + why)
    m = TradeMemory(trade_memory_path(prod_data, b), b, writer)
    if notes is not None:
        if b == "oodb":
            notes.append("trade_memory: oodb store, %d records" % len(m.records()))
        if m.error():
            notes.append("trade_memory: " + m.error())
    return m


def export_memory(path, backend):
    """(ok, text, why): the store as JSON lines in commit order."""
    if backend == "jsonl":
        return True, "".join(dumps(r.to_json()) + "\n" for r in TradeMemory(path).records()), ""
    recs, why = open_record_store(path).read_all()
    if why:
        return False, "", why
    return True, "".join(d.body + "\n" for d in recs), ""


@dataclass
class MigrateResult:
    ok: bool = False
    read: int = 0
    bad: int = 0
    added: int = 0
    already: int = 0
    repeated: int = 0
    error: str = ""

    def to_json(self):
        return {"ok": self.ok, "read": self.read, "bad_lines": self.bad, "added": self.added,
                "already_stored": self.already, "repeated_ids": self.repeated, "error": self.error}


def migrate_memory(jsonl_path, oodb_dir):
    """Every record of a JSONL store into the record store folder, idempotent by record id. Refused while another
    process is the database's writer."""
    m = MigrateResult()
    claim = WriterClaim()
    ok, m.error = claim.claim(oodb_dir)
    if not ok:
        return m
    try:
        db = open_record_store(oodb_dir)
        ok, m.error = db.recover()
        if not ok:
            return m
        recs, m.bad = read_jsonl(jsonl_path)
        seen = set()
        for j in recs:
            r = TradeRecord.from_json(j)
            if r is None:
                m.bad += 1
                continue
            m.read += 1
            if r.id() in seen:
                m.repeated += 1
                continue
            seen.add(r.id())
            got, why = db.put(r.id(), dumps(r.to_json()))
            if got == "failed":
                m.error = r.id() + ": " + why
                return m
            if got == "added":
                m.added += 1
            else:
                m.already += 1
        m.ok = True
        return m
    finally:
        claim.release()
