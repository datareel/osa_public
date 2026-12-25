# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The whole market's volume by the hour (the engine's market_hourly.h; docs/market_data.md "Hourly market volume").

  1. the hour marks (`market hour-marks`, job market_hour_marks; no request): at each hh:00 ET from 04:00 to 20:00 of
     a trading day the quote snapshot nearest that time (market/snapshots/sip/<epoch>.json under the output root)
     gives every stock's day volume so far: $OSA_PUBLIC_DATA/market/hourly/marks/<day>.json (hour_marks/1), each
     mark with its volume_basis (incl_ext, regular_only or unknown, from the day's premarket and postmarket tests)
  2. the half hour bar store (`market hourly-bars`, job market_hourly_bars, off): every common stock's 30 minute bars
     (volume and close), 04:00 to 20:00 ET, of the last D trading days, from the bars API (alpaca_sip), outside the
     regular session only, paced by the limiter "alpaca-data": market/hourly/bars/<day>.json (halfhour_bars/1)
  3. the hourly volume picks (`market hv-picks`, job market_hv_picks): every half hour the common stocks whose last
     hour traded far over that hour's normal, rising fastest first: market/hourly/picks/<day>/<HHMM>.json (hv_picks/1)

The documents are the engine's plain JSON (sorted keys, compact), byte for byte."""
import json
import math
import os
import re
import shutil
import time as _time

from osa.calendar import market as cal
from osa.core import json_io
from osa.data.news.source import Fetcher, Response

from .bars import MINUTE, valid_symbol
from .fetch import BarsQuery, fetch_bars

OPEN_MIN = 570   # 09:30 ET
SLOTS = 32       # 30 minute slots 04:00 .. 20:00 ET; slot k starts at 04:00 + 30 k
NAN = float("nan")


def _isnum(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _num(o, k):
    v = o.get(k) if isinstance(o, dict) else None
    return float(v) if _isnum(v) else 0.0


def _s(o, k):
    v = o.get(k) if isinstance(o, dict) else None
    return v if isinstance(v, str) else ""


def _int(o, k, d=0):
    v = o.get(k) if isinstance(o, dict) else None
    return v if isinstance(v, int) and not isinstance(v, bool) else d


def llround(x):
    """std::llround: half away from zero"""
    return int(math.copysign(math.floor(abs(x) + 0.5), x))


def _round(x):
    return math.copysign(math.floor(abs(x) + 0.5), x)


def r6(x):
    return _round(x * 1e6) / 1e6


def _div(a, b):
    """a / b as a double does it (x / 0: +-inf, 0 / 0 and NaN: nan)"""
    try:
        return a / b
    except ZeroDivisionError:
        return NAN if a == 0 or math.isnan(a) else math.copysign(math.inf, a) * math.copysign(1.0, b)


def jdump(v):
    """osa::J dump(): sorted keys, compact, UTF-8 kept"""
    return json.dumps(v, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _hh(h):
    return "%02d" % h


def hhmm(minute):
    return "%02d%02d" % (minute // 60, minute % 60)


def _day_of(bar):
    t = _s(bar, "t")
    return t[:10] if len(t) >= 10 else ""


def _read(path):
    j, why = json_io.read_json(path)
    return j, why or ""


def snapshot_files(d):
    """epoch -> path of a snapshot folder's <epoch>.json files"""
    out = {}
    try:
        names = os.listdir(d)
    except OSError:
        return out
    for n in names:
        if len(n) < 6 or not n.endswith(".json"):
            continue
        stem = n[:-5]
        if stem and stem.isdigit() and stem.isascii():
            out[int(stem)] = os.path.join(d, n)
    return out


def day_files(d):
    """the <YYYY-MM-DD>.json day files of a folder, oldest first"""
    out = []
    try:
        names = os.listdir(d)
    except OSError:
        return out
    for n in names:
        if len(n) == 15 and n[10:] == ".json" and cal.parse_date(n[:10]) is not None:
            out.append(n[:10])
    return sorted(out)


def _prune_days(d, keep):
    ds = day_files(d)
    for x in ds[:max(0, len(ds) - keep)]:
        try:
            os.remove(os.path.join(d, x + ".json"))
        except OSError:
            pass


# ---------------------------------------------------------------- 1. the hour marks
class HourMarksConfig:
    def __init__(self):
        self.first_hour, self.last_hour = 4, 20
        self.window_min = 15      # a snapshot within this many minutes of hh:00 may stand for it
        self.settle_min = 2       # a mark is taken this long after hh:00
        self.min_evidence = 10    # stocks that must show a test's evidence


class HourMarksReport:
    def __init__(self):
        self.day = self.file = self.skipped = self.error = ""
        self.marked, self.missed = [], []


def mark_values(snap, day):
    """(values, with_today, with_volume): {SYM: [day volume, last price, the last close before the day]} for the
    stocks with a price; the volume is 0 when the snapshot's daily bar is not of day"""
    out, wt, wv = {}, 0, 0
    d = cal.iso(day)
    if isinstance(snap, dict):
        for k in sorted(snap):
            s = snap[k]
            if not isinstance(s, dict) or not valid_symbol(k):
                continue
            db = s.get("dailyBar")
            today = _day_of(db) == d
            p = _num(s.get("latestTrade"), "p")
            if not p > 0:
                continue
            v = _num(db, "v") if today else 0.0
            pc = _num(s.get("prevDailyBar"), "c") if today else _num(db, "c")
            if today:
                wt += 1
            if v > 0:
                wv += 1
            out[k] = [llround(v), p, pc]
    return out, wt, wv


def hour_marks_path(prod_data, day):
    return prod_data + "/market/hourly/marks/" + day + ".json"


def _settle_bases(doc, day, cfg):
    marks = doc["marks"]
    close_hour = cal.close_minute(day) // 60
    pre = {"result": "unknown"}
    any_pre = False
    h = cfg.first_hour
    while h * 60 < OPEN_MIN:
        m = marks.get(_hh(h))
        if m is None:
            h += 1
            continue
        any_pre = True
        wv = _int(m, "with_volume")
        base = {"hour": h, "snapshot": m.get("snapshot"), "snapshot_et": m.get("snapshot_et"),
                "today_bars": _int(m, "with_today"), "with_volume": wv}
        if wv >= cfg.min_evidence:
            pre = dict(base, result="incl_ext")
            break
        pre = dict(base, result="regular_only" if (h + 1) * 60 > OPEN_MIN - 30 else "pending")
        h += 1
    if not any_pre:
        pre = {"result": "unknown", "why": "no premarket mark"}
    doc["premarket_test"] = pre
    post = {"result": "unknown", "why": "no two marks in a row after the close"}
    for h in range(close_hour + 1, cfg.last_hour):
        if _hh(h) not in marks or _hh(h + 1) not in marks:
            continue
        a, b = marks[_hh(h)]["values"], marks[_hh(h + 1)]["values"]
        compared = grew = 0
        for k in sorted(a):
            v0 = float(a[k][0])
            if not v0 > 0 or k not in b:
                continue
            compared += 1
            if float(b[k][0]) > v0:
                grew += 1
        ext = grew >= cfg.min_evidence and grew * 100 >= compared
        post = {"result": "incl_ext" if ext else "regular_only", "from_hour": h, "to_hour": h + 1,
                "compared": compared, "grew": grew}
        break
    doc["postmarket_test"] = post
    pre_r, post_r = pre["result"], post["result"]
    for k in marks:
        m = marks[k]
        h = _int(m, "hour")
        if h * 60 < OPEN_MIN:
            basis = "incl_ext" if _int(m, "with_volume") >= cfg.min_evidence else "regular_only"   # its own reading
        elif h <= close_hour:
            basis = pre_r if pre_r in ("incl_ext", "regular_only") else "unknown"
        else:
            basis = post_r if post_r in ("incl_ext", "regular_only") else "unknown"
        m["volume_basis"] = basis


def hour_marks_cycle(snap_dir, marks_dir, now, cfg=None):
    """one pass: marks every hour of today whose time has come and that has no mark yet"""
    cfg = cfg or HourMarksConfig()
    rep = HourMarksReport()
    et = cal.to_et(now)
    rep.day = cal.iso(et.date)
    if not cal.is_trading_day(et.date):
        rep.skipped = rep.day + " is not a trading day"
        return rep
    if et.minute < cfg.first_hour * 60 + cfg.settle_min:
        rep.skipped = "before the first mark"
        return rep
    path = marks_dir + "/" + rep.day + ".json"
    doc, _ = _read(path)
    if not isinstance(doc, dict) or _s(doc, "schema") != "hour_marks/1" or _s(doc, "day") != rep.day:
        doc = {"schema": "hour_marks/1", "day": rep.day, "source": "market/snapshots/sip", "missed": [], "marks": {}}
    files = snapshot_files(snap_dir)
    epochs = sorted(files)
    changed = False
    missed = set(int(x) for x in doc.get("missed", []))
    for h in range(cfg.first_hour, cfg.last_hour + 1):
        if _hh(h) in doc["marks"] or h in missed:
            continue
        at = cal.from_et(et.date, h * 60)
        if now < at + cfg.settle_min * 60:
            break
        best = 0
        for e in epochs:
            if e < at - cfg.window_min * 60:
                continue
            if e > at + cfg.window_min * 60:
                break
            if not best or abs(e - at) < abs(best - at):
                best = e
        if not best:
            if now > at + cfg.window_min * 60:
                missed.add(h)
                rep.missed.append(h)
                changed = True
            continue
        snap, why = _read(files[best])
        if not isinstance(snap, dict):
            rep.error = files[best] + ": " + why   # tried again next pass (or missed past the window)
            continue
        values, wt, wv = mark_values(snap, et.date)
        doc["marks"][_hh(h)] = {"hour": h, "snapshot": best, "snapshot_et": cal.et_iso(best),
                                "provider": snap["_source"] if isinstance(snap.get("_source"), str) else "",
                                "symbols": len(values), "with_today": wt, "with_volume": wv, "values": values}
        rep.marked.append(h)
        changed = True
    if not changed:
        return rep
    doc["missed"] = sorted(missed)
    _settle_bases(doc, et.date, cfg)
    os.makedirs(marks_dir, exist_ok=True)
    ok, why = json_io.atomic_write(path, jdump(doc) + "\n")
    if not ok:
        rep.error = "cannot write " + path + ": " + str(why)
        return rep
    rep.file = path
    _prune_days(marks_dir, 30)
    return rep


# ---------------------------------------------------------------- 2. the half hour bar store
class HourlyBarsConfig:
    def __init__(self):
        self.symbols = 0             # 0: every common stock of the newest snapshot; N: the N busiest of them
        self.assets_file = ""        # the asset list for stock_kind (needed)
        self.days = 20               # trading days kept and filled
        self.max_days_per_run = 20   # days fetched by one run (the oldest missing first)
        self.chunk = 200             # stocks per request
        self.rate_per_min = 150.0    # the "alpaca-data" limiter's default when etc/rate_limits.json has none


class HourlyBarsReport:
    def __init__(self):
        self.filled, self.failed = [], []
        self.skipped = self.error = ""
        self.requests = self.symbols = 0


def slot_of_minute(m):
    return -1 if m < 240 or m >= 1200 else (m - 240) // 30


def hourly_bars_dir(prod_data):
    return prod_data + "/market/hourly/bars"


class PacedFetcher(Fetcher):
    """each request takes a slot of its own limiter ("alpaca-data") first; a slot not had in time answers "rate
    limited" without a request"""

    def __init__(self, inner, lim, deadline=0.0):
        self.inner, self.lim, self.deadline, self.limited = inner, lim, deadline, 0

    def get(self, req):
        ok, why, _ = self.lim.acquire(self.deadline)
        if not ok:
            self.limited += 1
            x = Response(0, "", why)
            x.rate_limited = True
            return x
        x = self.inner.get(req)
        self.lim.record(x.status)
        return x

    def pace(self, req, rate_per_min):
        return self.inner.pace(req, rate_per_min)

    def clock_sec(self):
        return self.inner.clock_sec()


def hourly_bars_cycle(f, snap_dir, bars_dir, now, cfg=None, deadline=0.0):
    """one pass: fills the missing days (the newest cfg.days trading days before today, and today after 20:05 ET);
    nothing is asked in the regular session (09:25 to 5 minutes after the close)"""
    cfg = cfg or HourlyBarsConfig()
    rep = HourlyBarsReport()
    et = cal.to_et(now)
    if cal.is_trading_day(et.date) and OPEN_MIN - 5 <= et.minute < cal.close_minute(et.date) + 5:
        rep.skipped = "the regular session (the store asks nothing from 09:25 to 5 minutes after the close)"
        return rep
    days = []
    d0 = cal.days_from_civil(et.date)
    if cal.is_trading_day(et.date) and et.minute >= 1205:
        days.append(et.date)
    d = d0 - 1
    while len(days) < cfg.days and d > d0 - 3 * cfg.days - 10:
        x = cal.civil_from_days(d)
        if cal.is_trading_day(x):
            days.append(x)
        d -= 1
    have = set(day_files(bars_dir))
    todo = [x for x in reversed(days) if cal.iso(x) not in have]   # the oldest first
    if not todo:
        rep.skipped = "every day is stored"
        return rep
    kinds, kwhy = stock_kinds(cfg.assets_file)
    if not kinds:
        rep.error = "no asset list to tell the common stocks: " + kwhy
        return rep
    files = snapshot_files(snap_dir)
    snap = _read(files[max(files)])[0] if files else None
    if not isinstance(snap, dict):
        rep.error = "no snapshot to choose the stocks from (" + snap_dir + ")"
        return rep
    rank = []
    for k in sorted(snap):
        s = snap[k]
        if not isinstance(s, dict) or not valid_symbol(k) or "prevDailyBar" not in s:
            continue
        if kinds.get(k, -1) != 0:
            continue
        usd = _num(s["prevDailyBar"], "c") * _num(s["prevDailyBar"], "v")
        if usd > 0:
            rank.append((-usd, k))
    rank.sort()
    if cfg.symbols > 0 and len(rank) > cfg.symbols:
        rank = rank[:cfg.symbols]
    syms = sorted(r[1] for r in rank)
    rep.symbols = len(syms)
    os.makedirs(bars_dir, exist_ok=True)
    done = 0
    for day in todo:
        if done >= cfg.max_days_per_run:
            break
        if deadline > 0 and _time.time() + 120 > deadline:   # job_deadline: UTC seconds
            rep.skipped = "the job's time is up; the rest next run"
            break
        q = BarsQuery(syms, "30Min", cal.from_et(day, 240), cal.from_et(day, 1200), "raw", MINUTE, 240, 1200,
                      chunk=cfg.chunk, now=now)
        r = fetch_bars(f, ["alpaca_sip"], q)
        rep.requests += r.requests
        if r.failed > 0:
            rep.failed.append(cal.iso(day))
            rep.error = cal.iso(day) + ": " + str(r.failed) + " requests failed: " + r.error
            break   # a day is written whole or not at all; the next run asks again
        outv, closes = {}, {}
        dn = cal.days_from_civil(day)
        for sym in sorted(r.bars):
            v, c = [0.0] * SLOTS, [NAN] * SLOTS
            anyb = False
            for b in r.bars[sym]:
                if b.day != dn:
                    continue
                k = slot_of_minute(cal.to_et(b.t).minute)
                if k < 0 or not b.v > 0:
                    continue
                v[k] += b.v
                c[k] = float(b.c)   # bars come oldest first: the slot's last close
                anyb = True
            if not anyb:
                continue
            outv[sym] = [llround(x) for x in v]
            closes[sym] = [None if math.isnan(x) else x for x in c]
        doc = {"schema": "halfhour_bars/1", "day": cal.iso(day), "timeframe": "30Min", "first_slot": "04:00",
               "slot_min": 30, "source": "alpaca_sip", "asked": len(syms), "with_bars": len(outv), "symbols": outv,
               "closes": closes}
        ok, why = json_io.atomic_write(bars_dir + "/" + cal.iso(day) + ".json", jdump(doc) + "\n")
        if not ok:
            rep.error = "cannot write " + bars_dir + ": " + str(why)
            break
        rep.filled.append(cal.iso(day))
        done += 1
    _prune_days(bars_dir, cfg.days + 5)
    return rep


# ---------------------------------------------------------------- 3. common stocks
_FUND = re.compile(r"\b(ETF|ETN|Fund|Funds|ProShares|iShares|Direxion|SPDR|Vanguard|Index|Portfolio|Strategy Shares|Notes|"
                   r"Shares Trust|Trust Units|VelocityShares|GraniteShares|Bull|Bear|2X|3X|1X|Income Trust|Municipal|"
                   r"Closed)\b", re.I | re.A)
_BAD = re.compile(r"\b(Warrants?|Rights?|Units?|Preferred|Preference|Depositary Shares, each|Debentures?|Senior Notes|"
                  r"Acquisition Corp)\b", re.I | re.A)


def stock_kind(sym, name, exchange):
    """0 a common stock, 1 a fund (ETF, ETN, trust, leveraged product; or listed on ARCA or BATS), 2 other (warrants,
    rights, units, preferred, notes, an acquisition company; a symbol with a "." not ending A or B; 5 letters ending W,
    R, U, P or Z)"""
    last = sym[-1] if sym else ""
    if _BAD.search(name) or ("." in sym and last not in ("A", "B")) or (len(sym) == 5 and last in "WRUPZ"):
        return 2
    if _FUND.search(name) or exchange in ("ARCA", "BATS"):
        return 1
    return 0


def stock_kinds(path):
    """(symbol -> kind, why) of the asset list [{symbol, name, exchange}]; ({}, why) when it cannot be read"""
    if not path:
        return {}, "no asset list named"
    a, why = _read(path)
    if not isinstance(a, list):
        return {}, why or path + ": not a list"
    out = {}
    for x in a:
        if not isinstance(x, dict):
            continue
        sym = _s(x, "symbol")
        if sym:
            out[sym] = stock_kind(sym, _s(x, "name"), _s(x, "exchange"))
    return out, ("" if out else path + ": no stocks")


# ---------------------------------------------------------------- 4. the hourly volume picks
class HvPicksConfig:
    def __init__(self):
        self.top = 50
        self.min_dollars, self.min_rel, self.min_change, self.max_change, self.min_avg_volume = 5e4, 3.0, 0.0, 0.10, 5e4
        self.norm_floor, self.prev_rel_floor = 100.0, 0.05
        self.lookback = 20    # stored days in the means
        self.min_days = 20    # stored days needed and days a stock must have bars on
        self.chunk = 200
        self.settle_sec = 60
        self.keep_days = 10


class HvToday:
    """today's slots so far: symbol -> 32 slot volumes and closes (NaN: no trade)"""

    def __init__(self):
        self.vol, self.close = {}, {}


class HvPicksReport:
    def __init__(self):
        self.file = self.skipped = self.error = ""
        self.requests = self.universe = self.picks = 0


def hv_picks_compute(today, k, days, prior_close, day_volume, kinds, cfg=None):
    """the picks at boundary slot k (slots < k are finished). days: the stored halfhour_bars/1 days before today
    (newest first); prior_close / day_volume: symbol -> value. Pure."""
    cfg = cfg or HvPicksConfig()
    out = {"schema": "hv_picks/1", "slot": k, "store_days": len(days), "picks": [], "x_score": {}}
    if k < 1 or k > SLOTS:
        out["why"] = "no finished slot"
        return out
    a, a2 = max(k - 2, 0), max(k - 4, 0)
    nm = {}   # symbol -> [h, hp, total, present]
    nd = 0
    for d in days:
        if nd >= cfg.lookback:
            break
        if not isinstance(d, dict) or not isinstance(d.get("symbols"), dict):
            continue
        nd += 1
        for sym, v in d["symbols"].items():
            if not isinstance(v, list) or len(v) < SLOTS:
                continue
            n = nm.setdefault(sym, [0.0, 0.0, 0.0, 0])
            tot = 0.0
            for i in range(SLOTS):
                x = float(v[i]) if _isnum(v[i]) else 0.0
                tot += x
                if a <= i < k:
                    n[0] += x
                if a2 <= i < a:
                    n[1] += x
            n[2] += tot
            n[3] += 1
    out["store_days"] = nd
    if nd < cfg.min_days:
        out["why"] = "the bar store has %d days (needs %d)" % (nd, cfg.min_days)
        return out
    picked = []
    universe = 0
    for sym in sorted(today.vol):
        if kinds.get(sym, -1) != 0:
            continue
        n = nm.get(sym)
        if n is None or n[3] < cfg.min_days:
            continue
        av = n[2] / n[3]
        if not av >= cfg.min_avg_volume:
            continue
        universe += 1
        v = today.vol[sym]
        H = Hp = 0.0
        for i in range(a, k):
            H += v[i]
        for i in range(a2, a):
            Hp += v[i]
        h, hp = n[0] / nd, n[1] / nd
        rel, relp = H / max(h, cfg.norm_floor), Hp / max(hp, cfg.norm_floor)
        gr = rel / max(relp, cfg.prev_rel_floor)
        p = NAN
        cl = today.close.get(sym)
        if cl is not None:
            for i in range(k - 1, -1, -1):
                if math.isfinite(cl[i]):
                    p = cl[i]
                    break
        pc = prior_close.get(sym, NAN)
        mv, usd = _div(p, pc) - 1, H * p
        if not math.isfinite(p) or not math.isfinite(mv):
            continue
        if usd >= cfg.min_dollars and math.isfinite(gr):
            out["x_score"][sym] = r6(100 * gr / (gr + 1))
        if not usd >= cfg.min_dollars or not rel >= cfg.min_rel or not mv >= cfg.min_change or not mv <= cfg.max_change:
            continue
        dv = day_volume.get(sym)
        r = {"symbol": sym, "shares": llround(H), "normal": r6(h), "rel": r6(rel), "shares_prev": llround(Hp),
             "normal_prev": r6(hp), "rel_prev": r6(relp), "growth": r6(gr), "price": float(p), "prior_close": float(pc),
             "change": r6(mv), "dollars": llround(usd), "avg_volume": llround(av),
             "day_volume": None if dv is None else llround(dv)}
        picked.append((gr, r))
    picked.sort(key=lambda x: -x[0])   # stable: symbol order on ties
    out["universe"] = universe
    out["passed"] = len(picked)
    for i, (_, r) in enumerate(picked[:max(cfg.top, 0)]):
        r["rank"] = i + 1
        out["picks"].append(r)
    return out


def hv_picks_dir(prod_data, day):
    return prod_data + "/market/hourly/picks/" + day


def _stored_days_before(prod_data, day, lookback):
    days = []
    for x in reversed(day_files(hourly_bars_dir(prod_data))):
        if len(days) >= lookback:
            break
        if x >= day:
            continue
        d, _ = _read(hourly_bars_dir(prod_data) + "/" + x + ".json")
        if isinstance(d, dict) and "symbols" in d:
            days.append(d)
    return days


def hv_picks_cycle(f, prod_data, out_root, now, cfg=None):
    """one pass (job market_hv_picks): the newest due half hour's picks when it has none yet"""
    cfg = cfg or HvPicksConfig()
    rep = HvPicksReport()
    et = cal.to_et(now)
    day = cal.iso(et.date)
    if not cal.is_trading_day(et.date):
        rep.skipped = day + " is not a trading day"
        return rep
    secs = int((now - cal.from_et(et.date, 0)) % 60)
    b = int(int((et.minute * 60 + secs - cfg.settle_sec) / 60) / 30) * 30
    if b < 270:
        rep.skipped = "before the first half hour (04:30 ET)"
        return rep
    b = min(b, 1200)
    d = hv_picks_dir(prod_data, day)
    path = d + "/" + hhmm(b) + ".json"
    if os.path.exists(path):
        rep.skipped = hhmm(b) + " is made"
        return rep
    if et.minute * 60 + secs - b * 60 > 25 * 60:
        rep.skipped = hhmm(b) + " is past (more than 25 minutes)"
        return rep
    days = _stored_days_before(prod_data, day, cfg.lookback)
    if len(days) < cfg.min_days:
        rep.error = "the bar store has %d days before %s (needs %d)" % (len(days), day, cfg.min_days)
        return rep
    kinds, kwhy = stock_kinds(out_root + "/var/osa_sip/cache/alpaca_assets.json")
    if not kinds:
        rep.error = "no asset list: " + kwhy
        return rep
    tot = {}
    for x in days:
        syms = x["symbols"] if isinstance(x["symbols"], dict) else {}
        for sym, v in syms.items():
            if not isinstance(v, list):
                continue
            e = tot.setdefault(sym, [0.0, 0])
            e[0] += sum(float(y) for y in v if _isnum(y))
            e[1] += 1
    syms = [s for s in sorted(tot) if kinds.get(s, -1) == 0 and tot[s][1] >= cfg.min_days
            and tot[s][0] / tot[s][1] >= cfg.min_avg_volume]
    rep.universe = len(syms)
    pc, dv = {}, {}
    files = snapshot_files(out_root + "/market/snapshots/sip")
    if files and max(files) > now - 600:
        snap, _ = _read(files[max(files)])
        if isinstance(snap, dict):
            for k in sorted(snap):
                x = snap[k]
                if not isinstance(x, dict):
                    continue
                db = x.get("dailyBar")
                td = _day_of(db) == day
                c = _num(x.get("prevDailyBar"), "c") if td else _num(db, "c")
                if c > 0:
                    pc[k] = c
                if td and _num(db, "v") > 0:
                    dv[k] = _num(db, "v")
    sp, _ = _read(out_root + "/market/splits.json")
    if isinstance(sp, dict) and isinstance(sp.get("splits"), list):
        for x in sp["splits"]:
            if not isinstance(x, dict) or _s(x, "ex_date") != day:
                continue
            sym = _s(x, "symbol")
            o, n = _num(x, "old_rate"), _num(x, "new_rate")
            if sym in pc and o > 0 and n > 0:
                pc[sym] *= o / n
    if not pc:
        rep.error = "no snapshot of the last 10 minutes for the prior closes"
        return rep
    k = slot_of_minute(b - 1) + 1
    q = BarsQuery(syms, "30Min", cal.from_et(et.date, max(240, b - 120)), cal.from_et(et.date, b) - 60, "raw", MINUTE,
                  240, 1200, chunk=cfg.chunk, now=now)
    r = fetch_bars(f, ["alpaca_sip"], q)
    rep.requests = r.requests
    if r.failed > 0:
        rep.error = "%d requests failed: %s" % (r.failed, r.error)
        return rep
    td = HvToday()
    dn = cal.days_from_civil(et.date)
    for sym, bars in r.bars.items():
        v, c = [0.0] * SLOTS, [NAN] * SLOTS
        for x in bars:
            if x.day != dn:
                continue
            s = slot_of_minute(cal.to_et(x.t).minute)
            if s < 0 or s >= k or not x.v > 0:
                continue
            v[s] += x.v
            c[s] = float(x.c)
        td.vol[sym], td.close[sym] = v, c
    doc = hv_picks_compute(td, k, days, pc, dv, kinds, cfg)
    doc["day"] = day
    doc["at"] = hhmm(b)[:2] + ":" + hhmm(b)[2:]
    doc["made"] = cal.et_iso(now)
    doc["requests"] = r.requests
    doc["asked"] = len(syms)
    doc["with_bars"] = len(r.bars)
    os.makedirs(d, exist_ok=True)
    ok, why = json_io.atomic_write(path, jdump(doc) + "\n")
    if not ok:
        rep.error = "cannot write " + path + ": " + str(why)
        return rep
    rep.file = path
    rep.picks = len(doc["picks"])
    root = prod_data + "/market/hourly/picks"
    try:
        alld = sorted(n for n in os.listdir(root) if len(n) == 10 and cal.parse_date(n) is not None)
    except OSError:
        alld = []
    for n in alld[:max(0, len(alld) - cfg.keep_days)]:   # keep cfg.keep_days days of picks
        shutil.rmtree(root + "/" + n, ignore_errors=True)
    return rep


def hv_picks_from_store(prod_data, day, b, prior_close, kinds, cfg=None):
    """the picks of a stored day at half hour b (minute of the day) from the store alone (no request)"""
    cfg = cfg or HvPicksConfig()
    t, _ = _read(hourly_bars_dir(prod_data) + "/" + day + ".json")
    if not isinstance(t, dict) or "symbols" not in t:
        return {"why": "no stored day " + day}
    days = _stored_days_before(prod_data, day, cfg.lookback)
    k = slot_of_minute(b - 1) + 1
    td = HvToday()
    closes = t.get("closes") if isinstance(t.get("closes"), dict) else {}
    for sym in sorted(t["symbols"]):
        vals = t["symbols"][sym]
        v, c = [0.0] * SLOTS, [NAN] * SLOTS
        cl = closes.get(sym)
        for i in range(min(k, SLOTS)):
            v[i] = float(vals[i])
            if isinstance(cl, list) and _isnum(cl[i]):
                c[i] = float(cl[i])
        td.vol[sym], td.close[sym] = v, c
    doc = hv_picks_compute(td, k, days, prior_close, {}, kinds, cfg)
    doc["day"] = day
    doc["at"] = hhmm(b)[:2] + ":" + hhmm(b)[2:]
    return doc


def newest_hv_picks(prod_data, now, max_age_min=35):
    """the newest picks of now's day made at most max_age_min minutes before now; None when none"""
    et = cal.to_et(now)
    d = hv_picks_dir(prod_data, cal.iso(et.date))
    try:
        names = os.listdir(d)
    except OSError:
        return None
    best = ""
    for n in names:
        if len(n) != 9 or n[4:] != ".json" or not (n[:4].isdigit() and n[:4].isascii()):
            continue
        mm = int(n[:2]) * 60 + int(n[2:4])
        if mm > et.minute or et.minute - mm > max_age_min:
            continue
        best = max(best, n)
    if not best:
        return None
    j, _ = _read(d + "/" + best)
    return j if isinstance(j, dict) and _s(j, "schema") == "hv_picks/1" else None
