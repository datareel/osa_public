# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""outcomes: the SIP plan outcome records: each session's archived day trade list replayed to its plan on that
session's bars (simulate / classify), stored per day under <data>/var/sip/outcomes/days/<day>.json, and the seed
from the stock project's validation files (read only)."""
import math
import os
import re

from osa.calendar import market as cal
from osa.core import json_io
from osa.core.types import dollars
from osa.data.sip.base import strtod_whole
from osa.store.market_source import csv_rows

NAN = float("nan")
WIN = 0.002                 # a win is a net result over +0.2%
PHASES = ("night", "pre", "regular", "post")


def _fin(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def round_n(v, n):
    """the decimal text read back (Python's round, near enough)"""
    if not _fin(v):
        return v
    return float("%.*f" % (n, v))


def _jnum(v, n=-1):
    if not _fin(v):
        return None
    return float(v) if n < 0 else round_n(v, n)


def jd(j, k):
    v = j.get(k) if isinstance(j, dict) else None
    return float(v) if (isinstance(v, (int, float)) and not isinstance(v, bool)) else NAN


def js(j, k):
    v = j.get(k) if isinstance(j, dict) else None
    return v if isinstance(v, str) else ""


def jb(j, k):
    if not isinstance(j, dict) or k not in j:
        return False
    v = j[k]
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return v != 0
    if isinstance(v, str):
        return bool(v) and v not in ("False", "false")
    return False


def ji(j, k):
    v = jd(j, k)
    return int(v) if math.isfinite(v) else 0


def _fmt(v, n, sign=False):
    return ("%+.*f" if sign else "%.*f") % (n, v)


def _pct(v, n, sign=False):
    return _fmt(100 * v, n, sign) + "%"


def score_band(s):
    if not _fin(s) or s < 0:
        return ""
    if s < 40:
        return "0-40"
    if s < 55:
        return "40-55"
    if s < 70:
        return "55-70"
    if s < 101:
        return "70+"
    return ""


def result_of(entered, stopped, targets_hit):
    if not entered:
        return "no_entry"
    if targets_hit >= 1:
        return "target"
    if stopped:
        return "stop"
    return "flat"


def r_multiple(net_pct, avg_entry, stop):
    """net_pct x avg_entry / (avg_entry - stop); NaN when the stop is not under the entry"""
    if not _fin(net_pct) or not _fin(avg_entry) or not _fin(stop) or avg_entry <= 0 or stop >= avg_entry:
        return NAN
    return net_pct * avg_entry / (avg_entry - stop)


# ---------------- records ----------------

class OutcomeRecord:
    def __init__(self):
        self.day, self.session, self.symbol = "", "regular", ""
        self.rank = 0
        self.setup = "unknown"
        self.score = NAN
        self.band = ""
        self.collapse_risk = self.sessions = ""
        self.warnings = 0
        self.earnings = False
        self.list_time = ""
        self.result = "no_entry"
        self.outcome = self.why = ""
        self.entered = self.stopped = False
        self.targets_hit = 0
        self.net_pct, self.net_dollars, self.r_mult, self.avg_entry = NAN, 0.0, NAN, NAN
        self.source = "osa"

    def key(self):
        return self.day + "|" + self.session + "|" + self.symbol

    def to_json(self):
        return {"day": self.day, "session": self.session, "symbol": self.symbol, "rank": self.rank,
                "setup": self.setup, "score": _jnum(self.score), "band": self.band,
                "collapse_risk": self.collapse_risk, "sessions": self.sessions, "warnings": self.warnings,
                "earnings": self.earnings, "list_time": self.list_time, "result": self.result,
                "outcome": self.outcome, "why": self.why, "entered": self.entered, "stopped": self.stopped,
                "targets_hit": self.targets_hit, "net_pct": _jnum(self.net_pct),
                "net_dollars": _jnum(self.net_dollars), "r_mult": _jnum(self.r_mult, 4),
                "avg_entry": _jnum(self.avg_entry), "source": self.source}

    @staticmethod
    def from_json(j):
        if not isinstance(j, dict) or not js(j, "day") or not js(j, "symbol"):
            return None
        r = OutcomeRecord()
        r.day = js(j, "day")
        r.session = js(j, "session") or "regular"
        r.symbol = js(j, "symbol")
        r.rank = ji(j, "rank")
        r.setup = js(j, "setup") or "unknown"
        r.score = jd(j, "score")
        r.band = js(j, "band")
        r.collapse_risk = js(j, "collapse_risk")
        r.sessions = js(j, "sessions")
        r.warnings = ji(j, "warnings")
        r.earnings = jb(j, "earnings")
        r.list_time = js(j, "list_time")
        r.result = js(j, "result") or "no_entry"
        r.outcome = js(j, "outcome")
        r.why = js(j, "why")
        r.entered = jb(j, "entered")
        r.stopped = jb(j, "stopped")
        r.targets_hit = ji(j, "targets_hit")
        r.net_pct = jd(j, "net_pct")
        nd = jd(j, "net_dollars")
        r.net_dollars = nd if math.isfinite(nd) else 0.0
        r.r_mult = jd(j, "r_mult")
        r.avg_entry = jd(j, "avg_entry")
        r.source = json_io.renamed_source(js(j, "source") or "osa")
        return r


class SessionReplay:
    def __init__(self, phase=""):
        self.phase = phase
        self.status = "waiting"      # waiting | live | final | no list
        self.list_time = ""
        self.picks = 0
        self.missing = []
        self.updated = ""
        self.records = []
        self.source = "osa"


class DayOutcomes:
    def __init__(self, day=""):
        self.day = day
        self.sessions = {}           # by phase

    def to_json(self):
        s = {}
        for p in PHASES:
            x = self.sessions.get(p)
            if x is None:
                continue
            s[p] = {"phase": x.phase, "status": x.status, "list_time": x.list_time, "picks": x.picks,
                    "missing": list(x.missing), "updated": x.updated, "source": x.source,
                    "records": [r.to_json() for r in x.records]}
        return {"schema": "sip_outcomes/1", "day": self.day, "sessions": s}

    @staticmethod
    def from_json(j):
        if not isinstance(j, dict) or js(j, "schema") != "sip_outcomes/1" or not js(j, "day"):
            return None
        d = DayOutcomes(js(j, "day"))
        if not isinstance(j.get("sessions"), dict):
            return d
        for k in sorted(j["sessions"]):
            v = j["sessions"][k]
            s = SessionReplay(k)
            s.status = js(v, "status") or "waiting"
            s.list_time = js(v, "list_time")
            s.picks = ji(v, "picks")
            s.updated = js(v, "updated")
            s.source = json_io.renamed_source(js(v, "source") or "osa")
            if isinstance(v, dict) and isinstance(v.get("missing"), list):
                s.missing = [m for m in v["missing"] if isinstance(m, str)]
            if isinstance(v, dict) and isinstance(v.get("records"), list):
                for rj in v["records"]:
                    r = OutcomeRecord.from_json(rj)
                    if r is not None:
                        s.records.append(r)
            d.sessions[k] = s
        return d


# ---------------- the replay ----------------

class PlanLevels:
    def __init__(self):
        self.buy = self.add = self.stop = NAN
        self.one_entry = False    # A437: every share at the start price, no add (what osa_prod's cores trade)
        self.targets = []


class SimBar:
    __slots__ = ("t", "o", "h", "l", "c")

    def __init__(self, t=0, o=0.0, h=0.0, l=0.0, c=0.0):
        self.t, self.o, self.h, self.l, self.c = t, o, h, l, c


class SimResult:
    def __init__(self):
        self.entered = self.stopped = False
        self.filled = 0
        self.avg_entry, self.net_dollars, self.net_pct = NAN, 0.0, NAN
        self.targets_hit = 0
        self.exit_reason = "no session data"
        # the session's open, high, low and close (4 decimals) and the high / low against the average entry (the day
        # validation page's columns; NaN without bars or without an entry)
        self.session_open = self.session_high = self.session_low = self.session_close = NAN
        self.max_up = self.max_down = NAN


def simulate(plan, session, shares):
    """half at the buy, half at the add; a quarter out at each target; the stop first; break-even after Target 2"""
    out = SimResult()
    if not session or not _fin(plan.buy) or not _fin(plan.stop):
        return out
    leg, quarter = (shares if plan.one_entry else shares // 2), max(1, shares // 4)
    legs = [[True, plan.buy, leg]]
    if _fin(plan.add) and not plan.one_entry:
        legs.append([True, plan.add, shares - leg])
    filled = position = 0
    cost = proceeds = 0.0
    stop, avg = plan.stop, 0.0
    has_avg = stopped = False
    hits = 0
    remaining = list(plan.targets)
    reason = ""
    hi, lo = session[0].h, session[0].l
    for b in session:
        hi = max(hi, b.h)
        lo = min(lo, b.l)
    out.session_open = round_n(session[0].o, 4)
    out.session_high = round_n(hi, 4)
    out.session_low = round_n(lo, 4)
    out.session_close = round_n(session[-1].c, 4)
    for b in session:
        for L in legs:
            if L[0] and b.l <= L[1]:
                fill = min(L[1], b.o)
                filled += L[2]
                cost += fill * L[2]
                position += L[2]
                L[0], L[1], L[2] = False, 0.0, 0
        has_avg = filled > 0
        if has_avg:
            avg = cost / float(filled)
        if position > 0 and has_avg and b.l <= stop:
            proceeds += min(stop, b.o) * float(position)
            position = 0
            stopped = True
            reason = "stopped at " + _fmt(stop, 2)
            break
        if position > 0:
            while remaining and b.h >= remaining[0]:
                target = remaining.pop(0)
                sell = min(quarter, position)
                proceeds += target * float(sell)
                position -= sell
                hits += 1
                if hits >= 2 and has_avg:
                    stop = max(stop, avg)
                if position <= 0:
                    reason = "hit %d of %d targets" % (hits, len(plan.targets))
                    break
    if position > 0:
        close = session[-1].c
        proceeds += close * float(position)
        if not reason:
            reason = ("%d target(s), rest closed at %s" % (hits, _fmt(close, 2)) if hits
                      else "closed at the bell " + _fmt(close, 2))
    net = proceeds - cost
    out.entered = filled > 0
    out.stopped = stopped
    out.filled = filled
    out.avg_entry = round_n(avg, 4) if (has_avg and avg != 0) else NAN
    out.net_dollars = round_n(net, 2)
    out.net_pct = round_n(net / cost, 4) if cost != 0 else NAN
    out.targets_hit = hits
    out.exit_reason = reason if reason else ("never dipped to the start price" if not filled else "held")
    if has_avg and avg != 0:   # the old OSA: the rounded session high / low over the unrounded average entry
        out.max_up = round_n(out.session_high / avg - 1, 4)
        out.max_down = round_n(out.session_low / avg - 1, 4)
    return out


def classify(s):
    """(Outcome, Why)"""
    if not s.entered:
        return "No entry", "Price never dipped to the start position, so no trade was taken"
    hits = s.targets_hit
    if s.stopped:
        return "Loss (stopped)", "Stopped out for %s after %d target(s)" % (_pct(s.net_pct, 1, True), hits)
    if not _fin(s.net_pct):
        return "No result", s.exit_reason
    net = s.net_pct
    if net > WIN:
        peak = "hit every target" if hits >= 4 else ("hit %d of 4 targets" % hits) if hits else "closed in profit"
        return "Win", peak + ", " + _pct(net, 1, True) + " on the shares filled"
    if net < -WIN:
        return "Loss", "closed down %s (%d target(s) hit)" % (_pct(net, 1, True), hits)
    return "Breakeven", "about flat (" + _pct(net, 1, True) + ")"


# ---------------- the lists ----------------

def read_csv_file(path):
    """the rows of a CSV file as dicts by header (a blank line skipped)"""
    text = json_io.read_text(path)
    out = []
    if text is None:
        return out
    rows = csv_rows(text)
    if not rows:
        return out
    head = rows[0]
    for row in rows[1:]:
        if len(row) == 1 and row[0] == "":
            continue
        out.append({h: (row[c] if c < len(row) else "") for c, h in enumerate(head)})
    return out


def rstr(r, k):
    return r.get(k, "")


def num(r, k):
    s = rstr(r, k)
    if not s:
        return NAN
    v = strtod_whole(s)
    return NAN if v is None else v


def _et_key(d, minute, second=0):
    return cal.days_from_civil(d) * 86400 + minute * 60 + second


def _stamp_key(ymd, hms):
    if len(ymd) != 8 or len(hms) != 6:
        return None
    d = cal.parse_date(ymd[0:4] + "-" + ymd[4:6] + "-" + ymd[6:8])
    if d is None:
        return None
    try:
        return _et_key(d, int(hms[0:2]) * 60 + int(hms[2:4]), int(hms[4:6]))
    except ValueError:
        return None


def _ymd8(d):
    return "%04d%02d%02d" % (d.y, d.m, d.d)


_STAMP_RE = re.compile(r"_(\d{8})_(\d{6})\.csv$", re.A)


def _archived_lists(root, day, pattern, days_before):
    """the archived lists of a name pattern in [day - days_before, day], oldest first (archive wins over history)"""
    first, last = _ymd8(cal.civil_from_days(cal.days_from_civil(day) - days_before)), _ymd8(day)
    found = {}
    rep = os.path.join(root, "screeners/sip/reports/archive")
    for folder in (os.path.join(rep, "history"), rep):
        if not os.path.isdir(folder):
            continue
        for n in sorted(os.listdir(folder)):
            m = _STAMP_RE.search(n)
            if not pattern.fullmatch(n) or not m:
                continue
            if m.group(1) < first or m.group(1) > last:
                continue
            found[n] = os.path.join(folder, n)
    out = []
    for n in sorted(found):
        m = _STAMP_RE.search(n)
        k = _stamp_key(m.group(1), m.group(2))
        if k is None:
            continue
        out.append((m.group(1) + m.group(2), k, found[n]))
    out.sort(key=lambda f: f[0])
    return out


def _rows_for_day(rows, day):
    """(rows of the day, has a Session_Day column)"""
    col = bool(rows) and "Session_Day" in rows[0]
    return [r for r in rows if not col or rstr(r, "Session_Day")[:10] == day], col


def _hm_of(key):
    s = key % 86400
    return "%02d:%02d" % (s // 3600, s // 60 % 60)


def session_window(day, phase):
    """ET minutes of the day: night/pre 240-570, regular 570-close, post close-close+240"""
    if phase in ("night", "pre"):
        return 240, 570
    close = cal.close_minute(day)
    if phase == "regular":
        return 570, close
    return close, close + 240


def _list_window(day, phase):
    return (-240, 240) if phase == "night" else session_window(day, phase)


def session_state(day, phase, now):
    w = session_window(day, phase)
    start = _list_window(day, "night")[0] if phase == "night" else w[0]
    if now < cal.from_et(day, 0) + start * 60:
        return "waiting"
    if now < cal.from_et(day, 0) + (w[1] + 5) * 60:
        return "live"
    return "ended"


class SessionList:
    def __init__(self):
        self.have = False
        self.since = 0
        self.list_time = ""
        self.rows = []


def find_session_list(root, day, phase):
    out = SessionList()
    di = cal.iso(day)
    lw = _list_window(day, phase)
    if phase == "regular":
        files = _archived_lists(root, day, re.compile(r"sip_daytrade_top10_\d{8}_\d{6}\.csv", re.A), 4)
        cutoff = _et_key(day, 570)
        best, best_key, have = [], 0, False
        for _, key, path in files:
            if key > cutoff:
                continue
            rows, col = _rows_for_day(read_csv_file(path), di)
            if not col or not rows:
                continue
            if not have or key > best_key:
                best, best_key, have = rows, key, True
        if not have:
            paths = [f[2] for f in files] + [root + "/screeners/sip/reports/sip_daytrade_top10.csv"]
            for p in reversed(paths):
                rows, col = _rows_for_day(read_csv_file(p), di)
                if col and rows:
                    best, have = rows, True
                    break
        if have:
            out.have, out.rows = True, best
            out.since = cal.from_et(day, lw[0])
            out.list_time = "09:30"
        return out
    pattern = re.compile("sip_daytrade_top10_" + re.escape(phase) + r"_\d{8}_\d{6}\.csv", re.A)
    for _, key, path in _archived_lists(root, day, pattern, 1 if phase == "night" else 4):
        if not (_et_key(day, 0) + lw[0] * 60 <= key < _et_key(day, 0) + lw[1] * 60):
            continue
        allr = read_csv_file(path)
        if not allr or "Ticker" not in allr[0]:
            continue
        rows, _ = _rows_for_day(allr, di)
        if not rows:
            continue
        out.have, out.rows = True, rows
        dd = key // 86400
        out.since = cal.from_et(cal.civil_from_days(dd), (key - dd * 86400) // 60, (key - dd * 86400) % 60)
        out.list_time = _hm_of(key)
        return out
    return out


def levels_of(r):
    p = PlanLevels()
    p.buy = num(r, "Buy_Start")
    p.add = num(r, "Add_Price")
    if not math.isfinite(p.add) or p.add == 0:
        p.add = num(r, "Buy_Average_Down")
    if p.add == 0:
        p.add = NAN
    p.stop = num(r, "Stop_Exit")
    for i in range(1, 5):
        t = num(r, "Sell_Target_%d" % i)
        if math.isfinite(t):
            p.targets.append(t)
    return p


def outcome_of(row, sim, day, phase, list_time, live):
    r = OutcomeRecord()
    r.day, r.session, r.symbol = day, phase, rstr(row, "Ticker")
    rk = num(row, "DT_Rank")
    r.rank = int(rk) if math.isfinite(rk) else 0
    r.setup = rstr(row, "Entry_Style") or "unknown"
    r.score = num(row, "Day_Trade_Score")
    r.band = score_band(r.score)
    r.collapse_risk = rstr(row, "Collapse_Risk")
    r.sessions = rstr(row, "Sessions")
    w = rstr(row, "Warnings")
    r.warnings = 0 if not w else w.count(";") + 1
    et = rstr(row, "Earnings_Timing")
    r.earnings = bool(et) and et not in ("nan", "NaN")
    r.list_time = list_time
    r.outcome, r.why = classify(sim)
    if live and sim.entered and not sim.stopped and not sim.exit_reason.startswith("hit "):
        r.why += " (open, marked at the last price)"
    r.entered, r.stopped, r.targets_hit = sim.entered, sim.stopped, sim.targets_hit
    r.net_pct, r.net_dollars, r.avg_entry = sim.net_pct, sim.net_dollars, sim.avg_entry
    r.result = result_of(sim.entered, sim.stopped, sim.targets_hit)
    r.r_mult = r_multiple(sim.net_pct, sim.avg_entry, num(row, "Stop_Exit"))
    r.source = "osa"
    return r


def _now_text(now):
    e = cal.to_et(now)
    return cal.iso(e.date) + " " + cal.hhmm(e.minute)


def _copy_day(d):
    c = DayOutcomes(d.day)
    c.sessions = dict(d.sessions)
    return c


def replay_day(root, src, day, now, have, shares=1000, bar_seconds=60, one_entry=False):
    """the sessions of one day that are not final in `have` replayed (a final session is kept as it is)"""
    d = _copy_day(have) if have is not None else DayOutcomes()
    d.day = cal.iso(day)
    cache = {}

    def bars_of(sym):
        if sym not in cache:
            cache[sym] = src.bars(sym, day)
        return cache[sym]
    for phase in PHASES:
        cur = d.sessions.get(phase)
        if cur is not None and cur.status in ("final", "no list"):
            continue
        s = SessionReplay(phase)
        s.updated = _now_text(now)
        state = session_state(day, phase, now)
        if state == "waiting":
            d.sessions[phase] = s
            continue
        lst = find_session_list(root, day, phase)
        if not lst.have:
            s.status = "no list" if state == "ended" else "live"
            d.sessions[phase] = s
            continue
        live = state == "live"
        s.list_time = lst.list_time
        s.picks = len(lst.rows)
        w = session_window(day, phase)
        frm, to = max(cal.from_et(day, w[0]), lst.since), cal.from_et(day, w[1])
        if lst.since % 60:
            frm = max(frm, lst.since - lst.since % 60 + 60)
        for row in lst.rows:
            sym = rstr(row, "Ticker")
            sb = []
            for b in bars_of(sym):
                if b.t < frm or b.t >= to:
                    continue
                if live and b.t + bar_seconds > now:
                    continue
                sb.append(SimBar(b.t, dollars(b.o), dollars(b.h), dollars(b.l), dollars(b.c)))
            if not sb:
                if not live:
                    s.missing.append(sym)
                continue
            levels = levels_of(row)
            levels.one_entry = one_entry
            s.records.append(outcome_of(row, simulate(levels, sb, shares), d.day, phase, lst.list_time, live))
        s.status = "live" if live else "final"
        d.sessions[phase] = s
    return d


# ---------------- the store ----------------

def outcomes_root(prod_data):
    return prod_data + "/var/sip/outcomes"


def write_day(dirname, d):
    """(ok, why)"""
    return json_io.atomic_write(dirname + "/" + d.day + ".json", json_io.dump1(d.to_json()) + "\n")


def read_day(dirname, day):
    j, _ = json_io.read_json(dirname + "/" + day + ".json")
    if j is None:
        return None
    return DayOutcomes.from_json(j)


def read_days(dirname):
    """every <day>.json, oldest first"""
    try:
        names = os.listdir(dirname)
    except OSError:
        return []
    days = sorted(set(n[:10] for n in names
                      if len(n) == 15 and n[10:] == ".json" and cal.parse_date(n[:10]) is not None))
    out = []
    for n in days:
        d = read_day(dirname, n)
        if d is not None:
            out.append(d)
    return out


# ---------------- the seed (the stock project's files, read only) ----------------

class SeedReport:
    def __init__(self):
        self.learning = self.with_setup = self.with_entry = self.session_trades = self.days_written = 0
        self.notes = []

    def to_json(self):
        return {"learning": self.learning, "with_setup": self.with_setup, "with_entry": self.with_entry,
                "session_trades": self.session_trades, "days_written": self.days_written, "notes": list(self.notes)}


_PY_CONST = re.compile(r'"(?:[^"\\]|\\.)*"|-Infinity|Infinity|NaN')


def _parse_py_line(line):
    """a learning.jsonl line (Python's NaN / Infinity tokens read as null)"""
    t = _PY_CONST.sub(lambda m: m.group(0) if m.group(0).startswith('"') else "null", line)
    try:
        import json
        return json.loads(t)
    except ValueError:
        return None


def seed_from_old_osa(osa, out_dir):
    rep = SeedReport()
    val = osa + "/screeners/sip/validation"
    days = {}
    text = json_io.read_text(val + "/learning.jsonl")
    if text is None:
        rep.notes.append("no learning.jsonl")
        text = ""
    lists, valrows = {}, {}
    for line in text.split("\n"):
        if not line.strip(" \t\r"):
            continue
        j = _parse_py_line(line)
        if not isinstance(j, dict):
            continue
        day, sym = js(j, "session_day"), js(j, "ticker")
        dt = cal.parse_date(day)
        if dt is None or not sym:
            continue
        if day not in lists:
            lists[day] = {rstr(r, "Ticker"): r for r in find_session_list(osa, dt, "regular").rows}
            valrows[day] = {rstr(r, "Ticker"): r for r in read_csv_file(val + "/sip_validation_" + day + ".csv")}
        rep.learning += 1
        r = OutcomeRecord()
        r.day, r.session, r.symbol = day, "regular", sym
        r.rank = ji(j, "rank")
        r.score = jd(j, "predicted_score")
        r.band = score_band(r.score)
        feat = j["features"] if isinstance(j.get("features"), dict) else {}
        r.collapse_risk = js(feat, "Collapse_Risk")
        r.sessions = js(feat, "Sessions")
        r.warnings = ji(feat, "Warning_Count")
        r.earnings = jb(feat, "Earnings_Timing")
        r.list_time = "09:30"
        r.outcome, r.why = js(j, "outcome"), js(j, "why")
        r.entered, r.stopped = jb(j, "entered"), jb(j, "stopped")
        r.targets_hit = ji(j, "targets_hit")
        r.net_pct = jd(j, "net_pct")
        nd = jd(j, "net_dollars")
        r.net_dollars = nd if math.isfinite(nd) else 0.0
        r.result = result_of(r.entered, r.stopped, r.targets_hit)
        r.source = "old_osa"
        stop = NAN
        li = lists[day].get(sym)
        if li is not None:
            if rstr(li, "Entry_Style"):
                r.setup = rstr(li, "Entry_Style")
                rep.with_setup += 1
            stop = num(li, "Stop_Exit")
        vi = valrows[day].get(sym)
        if vi is not None:
            r.avg_entry = num(vi, "Average_Entry")
            if not math.isfinite(stop):
                stop = num(vi, "Stop_Exit")
            if math.isfinite(r.avg_entry):
                rep.with_entry += 1
        r.r_mult = r_multiple(r.net_pct, r.avg_entry, stop)
        d = days.setdefault(day, DayOutcomes(day))
        s = d.sessions.setdefault("regular", SessionReplay("regular"))
        s.status, s.list_time, s.source = "final", "09:30", "old_osa"
        s.records.append(r)
    for d in days.values():
        s = d.sessions["regular"]
        s.picks = len(s.records)
    sc, _ = json_io.read_json(val + "/sip_session_scores.json")
    if isinstance(sc, dict) and isinstance(sc.get("days"), dict):
        for day in sorted(sc["days"]):
            rec = sc["days"][day]
            if not isinstance(rec, dict) or not isinstance(rec.get("sessions"), dict):
                continue
            for phase in sorted(rec["sessions"]):
                sv = rec["sessions"][phase]
                status = js(sv, "status")
                if status not in ("final", "no list"):
                    continue
                d = days.setdefault(day, DayOutcomes(day))
                from_learning = phase == "regular" and "regular" in d.sessions
                s = d.sessions.setdefault(phase, SessionReplay(phase))
                s.phase, s.status = phase, status
                s.list_time = js(sv, "list_time")
                s.picks = ji(sv, "picks")
                s.source = "old_osa"
                s.updated = js(sv, "updated")
                s.missing = [m for m in sv.get("missing", []) if isinstance(m, str)] \
                    if isinstance(sv.get("missing"), list) else []
                if from_learning:
                    continue
                s.records = []
                if not isinstance(sv.get("trades"), list):
                    continue
                for t in sv["trades"]:
                    r = OutcomeRecord()
                    r.day, r.session = day, phase
                    r.symbol = js(t, "Ticker")
                    r.rank = ji(t, "Rank")
                    r.list_time = s.list_time
                    r.outcome, r.why = js(t, "Outcome"), js(t, "Why")
                    r.entered, r.stopped = jb(t, "Entered"), jb(t, "Stopped")
                    r.targets_hit = ji(t, "Targets_Hit")
                    r.net_pct = jd(t, "Net_Pct")
                    nd = jd(t, "Net_Dollars")
                    r.net_dollars = nd if math.isfinite(nd) else 0.0
                    r.result = result_of(r.entered, r.stopped, r.targets_hit)
                    r.source = "old_osa"
                    s.records.append(r)
                    rep.session_trades += 1
    else:
        rep.notes.append("no sip_session_scores.json")
    for day in sorted(days):
        ok, why = write_day(out_dir, days[day])
        if ok:
            rep.days_written += 1
        else:
            rep.notes.append("cannot write " + day + ": " + why)
    return rep
