# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The ONE market regime function (bull / bear / neutral) the cores gate on. From SPY daily closes of the days
BEFORE the trading day (no look-ahead): the last close against its N day simple average, plus the drawdown rule (a
close this % or more under the 252 day high close is bear whatever the average says). Read from the stock project's
market feed files (<osa_data>/market/feed/<day>/bars.jsonl, "k": "d" lines), read only; the twin fetches nothing.
The answer for a day is fixed once: it is kept in <prod_data>/regime/<day>.json."""
import json
import math
import os
from dataclasses import dataclass

from osa.calendar import market as cal
from osa.core.cnum import is_num
from osa.core.json_io import atomic_write, dump1, dumps, read_json

LABELS = ("unknown", "bull", "neutral", "bear")


def _num(j, k, d=0.0):
    v = j.get(k) if isinstance(j, dict) else None
    return float(v) if is_num(v) else d


def _str(j, k, d=""):
    v = j.get(k) if isinstance(j, dict) else None
    return v if isinstance(v, str) else d


@dataclass
class RegimeParams:
    ma_days: int = 20
    band_pct: float = 0
    bear_drawdown_pct: float = 20


@dataclass
class Regime:
    label: str = "unknown"
    day: str = ""
    asof: str = ""
    close: float = 0.0
    sma: float = 0.0
    high: float = 0.0
    drawdown_pct: float = 0.0
    sessions: int = 0
    why: str = ""

    def to_json(self):
        return {"schema": "regime/1", "day": self.day, "regime": self.label, "asof": self.asof,
                "close": float(self.close), "sma": float(self.sma), "high": float(self.high),
                "drawdown_pct": float(self.drawdown_pct), "sessions": self.sessions, "why": self.why}

    @staticmethod
    def from_json(j):
        lab = _str(j, "regime", "unknown")
        return Regime(lab if lab in LABELS else "unknown", _str(j, "day"), _str(j, "asof"), _num(j, "close"),
                      _num(j, "sma"), _num(j, "high"), _num(j, "drawdown_pct"),
                      j["sessions"] if isinstance(j.get("sessions"), int) else 0, _str(j, "why"))


def classify_regime(closes, day, p=None):
    """closes: (YYYY-MM-DD, close) pairs, any order (a later one for the same date wins)."""
    p = p or RegimeParams()
    r = Regime(day=cal.iso(day))
    by = {}
    for d, c in closes:
        if d < r.day and c > 0:
            by[d] = c
    keys = sorted(by)
    v = [by[k] for k in keys]
    r.sessions = len(v)
    if len(v) < p.ma_days:
        r.why = "fewer than %d daily closes before the day" % p.ma_days
        return r
    r.asof = keys[-1]
    r.close = v[-1]
    s = 0.0
    for x in v[len(v) - p.ma_days:]:
        s += x
    r.sma = s / p.ma_days
    r.high = max(v[max(len(v) - 252, 0):])
    r.drawdown_pct = (r.high - r.close) / r.high * 100.0 if r.high > 0 else 0
    up, dn = r.sma * (1 + p.band_pct / 100.0), r.sma * (1 - p.band_pct / 100.0)
    if p.bear_drawdown_pct > 0 and r.drawdown_pct >= p.bear_drawdown_pct:
        r.label = "bear"
        r.why = "close %.2f is %.1f%% under the high %.2f (bear at %.0f%%)" % (r.close, r.drawdown_pct, r.high,
                                                                               p.bear_drawdown_pct)
    elif r.close > up:
        r.label = "bull"
        r.why = "close %.2f over the %d day average %.2f" % (r.close, p.ma_days, r.sma)
    elif r.close < dn:
        r.label = "bear"
        r.why = "close %.2f under the %d day average %.2f" % (r.close, p.ma_days, r.sma)
    else:
        r.label = "neutral"
        r.why = "close %.2f within %.2f%% of the %d day average %.2f" % (r.close, p.band_pct, p.ma_days, r.sma)
    return r


# A131: a day file that should hold a year of daily bars but has fewer than this many before the day is filled from
# the older day files, at most this many of them; a newer file's bar of a date wins
FALLBACK_BARS = 20
FALLBACK_FILES = 3


def _feed_days_desc(osa_data, day):
    """A131: the feed day folders with a bars.jsonl at or before day, newest first."""
    feed = os.path.join(osa_data, "market", "feed")
    try:
        names = os.listdir(feed)
    except OSError:
        return []
    dayiso = cal.iso(day)
    out = [n for n in names if cal.parse_date(n) is not None and not dayiso < n
           and os.path.isdir(os.path.join(feed, n)) and os.path.exists(os.path.join(feed, n, "bars.jsonl"))]
    return sorted(out, reverse=True)


def _feed_path(osa_data, n):
    return os.path.join(osa_data, "market", "feed", n, "bars.jsonl")


def _daily_lines(path):
    try:
        f = open(path, encoding="utf-8", errors="replace")
    except OSError:
        return
    with f:
        for line in f:
            if '"k": "d"' not in line and '"k":"d"' not in line:
                continue
            try:
                j = json.loads(line)
            except ValueError:
                continue
            if isinstance(j, dict) and j.get("k") == "d":
                yield line, j


def load_daily_closes(osa_data, day, symbol="SPY"):
    """SPY daily closes from the newest feed folder at or before day (one per date, sorted; the caller drops day and
    later). A131: fewer than 20 closes before the day there: filled from up to 3 older day folders."""
    dayiso = cal.iso(day)
    s1, s2 = '"s": "%s"' % symbol, '"s":"%s"' % symbol
    by = {}
    for i, n in enumerate(_feed_days_desc(osa_data, day)):
        if i > FALLBACK_FILES:
            break
        f = {}   # the last line of a date in this file
        for line, j in _daily_lines(_feed_path(osa_data, n)):
            if s1 not in line and s2 not in line:
                continue
            if _str(j, "s") != symbol or not is_num(j.get("c")):
                continue
            f[_str(j, "d")] = float(j["c"])
        for k, v in f.items():
            by.setdefault(k, v)   # a newer file's date is kept
        if sum(1 for k in by if k < dayiso) >= FALLBACK_BARS:
            break
    return [(k, by[k]) for k in sorted(by)]


def market_regime(osa_data, prod_data, day, p=None):
    """The day's regime: <prod_data>/regime/<day>.json when it exists (fixed for the day), else computed and written
    there (prod_data "": computed, not kept)."""
    path = os.path.join(prod_data, "regime", cal.iso(day) + ".json") if prod_data else ""
    if path:
        j, _ = read_json(path)
        if isinstance(j, dict) and j.get("schema") == "regime/1":
            return Regime.from_json(j)
    r = classify_regime(load_daily_closes(osa_data, day), day, p)
    if path and r.label != "unknown":
        atomic_write(path, dump1(r.to_json()) + "\n")
    return r


@dataclass
class DailyStats:
    atr: float = 0.0
    prior_high: float = 0.0
    prior_low: float = 0.0
    prior_close: float = 0.0
    asof: str = ""
    adv20: float = 0.0   # the mean of (volume x close) over the last 20 sessions before the day; 0: not known


def daily_stats_of(v):
    """From (o, h, l, c) rows in date order: ATR(14) as the mean of the last 14 true ranges and the prior session's
    high, low and close. None with fewer than 15 rows."""
    if len(v) < 15:
        return None
    s = 0.0
    for i in range(len(v) - 14, len(v)):
        h, l, pc = v[i][1], v[i][2], v[i - 1][3]
        s += max(h - l, math.fabs(h - pc), math.fabs(l - pc))
    return DailyStats(s / 14.0, v[-1][1], v[-1][2], v[-1][3])


def daily_stats_htf(osa_data, day, sym):
    """A277: a symbol the feed file did not have: its 1Day bars before day from the market feed's htf cache
    (var/osa_sip/cache/htf/<day>/<SYM>.json, the newest of day and the 5 days before it holding the file). 15 bars or
    more: ATR and the prior levels; fewer (a new listing): the prior levels only, atr 0. None: not known."""
    if not osa_data or not sym or "/" in sym or sym[0] == ".":
        return None
    dayiso = cal.iso(day)
    base = os.path.join(osa_data, "var", "osa_sip", "cache", "htf")
    for back in range(6):
        d = cal.civil_from_days(cal.days_from_civil(day) - back)
        j, _ = read_json(os.path.join(base, cal.iso(d), sym + ".json"))
        if not isinstance(j, dict) or not isinstance(j.get("daily"), list):
            continue
        by_date = {}
        for b in j["daily"]:
            if not isinstance(b, dict):
                continue
            t = _str(b, "t")
            if len(t) < 10:
                continue
            date = t[:10]   # 04:00Z / 05:00Z: the session's own date
            if date >= dayiso:
                continue    # before the day only
            if not all(is_num(b.get(k)) for k in "ohlc"):
                continue
            by_date[date] = (float(b["o"]), float(b["h"]), float(b["l"]), float(b["c"]))
        if not by_date:
            continue
        v = [by_date[k] for k in sorted(by_date)]
        st = daily_stats_of(v)
        if st is None:   # a new listing: the prior levels, no ATR
            st = DailyStats(0.0, v[-1][1], v[-1][2], v[-1][3])
        st.asof = max(by_date)
        if not (st.prior_close > 0):
            continue
        return st
    return None


def adv20_store_wanted(min_avg_dollar_volume_20d, max_order_pct_adv, adv20_source):
    """Whether a core reads the hourly bar store's adv20: either setting that uses adv20 is on (the volume floor
    min_avg_dollar_volume_20d or the order size limit max_order_pct_adv) and adv20_source is feed_then_store. Both
    off: nothing read or recorded (the engine's regime.h, 3617b02)"""
    return (min_avg_dollar_volume_20d > 0 or max_order_pct_adv > 0) and adv20_source == "feed_then_store"


def adv20_from_hourly_store(d, day, days=20):
    """adv20 from the hourly bar store ($OSA_PUBLIC_DATA/market/hourly/bars/<YYYY-MM-DD>.json, every common stock's
    30 minute volumes and closes): over the `days` newest stored days before day, each stock's mean of the day's sum
    of (slot volume x slot close); a stored day without the stock counts 0, a stock on none is absent. Empty when
    fewer than `days` days are stored (or one cannot be read). No request."""
    dayiso = cal.iso(day)
    try:
        names = os.listdir(d)
    except OSError:
        return {}
    names = sorted(n for n in names if len(n) == 15 and n[10:] == ".json" and cal.parse_date(n[:10]) is not None
                   and n[:10] < dayiso)
    if days <= 0 or len(names) < days:
        return {}
    out = {}
    for n in names[len(names) - days:]:
        j, _ = read_json(os.path.join(d, n))
        if not isinstance(j, dict) or not isinstance(j.get("symbols"), dict):
            return {}   # a stored day that cannot be read: not known for anyone
        closes = j["closes"] if isinstance(j.get("closes"), dict) else {}
        for sym in sorted(j["symbols"]):
            vols = j["symbols"][sym]
            if not isinstance(vols, list):
                continue
            c = closes.get(sym) if isinstance(closes.get(sym), list) else None
            dv = 0.0
            for k, v in enumerate(vols):
                if not is_num(v) or c is None or k >= len(c) or not is_num(c[k]):
                    continue
                dv += float(v) * float(c[k])
            out[sym] = out.get(sym, 0.0) + dv
    return {k: v / days for k, v in out.items()}


def daily_stats_json(m):
    syms = {}
    for k in sorted(m):
        d = m[k]
        syms[k] = {"atr": float(d.atr), "prior_high": float(d.prior_high), "prior_low": float(d.prior_low),
                   "prior_close": float(d.prior_close), "asof": d.asof}
        if d.adv20 > 0:
            syms[k]["adv20"] = float(d.adv20)   # only when known (older files: none)
    return {"schema": "daily_stats/1", "symbols": syms}


def daily_stats_from_json(j):
    if not isinstance(j, dict) or not isinstance(j.get("symbols"), dict):
        return {}
    out = {}
    for k, v in j["symbols"].items():
        a = _num(v, "adv20")
        out[k] = DailyStats(_num(v, "atr"), _num(v, "prior_high"), _num(v, "prior_low"), _num(v, "prior_close"),
                            _str(v, "asof"), a if a > 0 else 0.0)
    return out


def daily_stats(osa_data, prod_data, day):
    """Every symbol's daily levels before the day; kept in <prod_data>/regime/<day>_daily.json. A131: a symbol with
    fewer than 20 daily bars before the day in the newest folder (every symbol when it has none) is filled from up to
    3 older day folders (a newer folder's bar of a date wins)."""
    path = os.path.join(prod_data, "regime", cal.iso(day) + "_daily.json") if prod_data else ""
    if path:
        j, _ = read_json(path)
        if isinstance(j, dict) and j.get("schema") == "daily_stats/1":
            return daily_stats_from_json(j)
    out = {}
    dayiso = cal.iso(day)
    bars, dollars_ = {}, {}
    for i, n in enumerate(_feed_days_desc(osa_data, day)):
        if i > FALLBACK_FILES:
            break
        every = not bars
        shorts = set()
        if not every:
            shorts = {k for k, v in bars.items() if len(v) < FALLBACK_BARS}
            if not shorts:
                break
        f, fd = {}, {}
        for _, b in _daily_lines(_feed_path(osa_data, n)):
            d, s = _str(b, "d"), _str(b, "s")
            if not d or not s or d >= dayiso:
                continue
            if not every and s not in shorts:
                continue
            if not all(is_num(b.get(k)) for k in "ohlc"):
                continue
            f.setdefault(s, {})[d] = (float(b["o"]), float(b["h"]), float(b["l"]), float(b["c"]))
            if is_num(b.get("v")) and float(b["v"]) >= 0:
                fd.setdefault(s, {})[d] = float(b["v"]) * float(b["c"])
            else:
                fd.setdefault(s, {}).pop(d, None)
        for s in f:
            for d, row in f[s].items():
                tgt = bars.setdefault(s, {})
                if d not in tgt:   # a newer file's date is kept
                    tgt[d] = row
                    if d in fd.get(s, {}):
                        dollars_.setdefault(s, {})[d] = fd[s][d]
    for s in sorted(bars):
        rows = bars[s]
        st = daily_stats_of([rows[d] for d in sorted(rows)])
        if st is not None:
            st.asof = max(rows)
            dv = dollars_.get(s, {})
            if len(rows) >= 20:   # adv20: the last 20 sessions, each with a volume (else not known: 0)
                acc, n = 0.0, 0
                for d in sorted(rows, reverse=True)[:20]:
                    if d not in dv:
                        break
                    acc += dv[d]
                    n += 1
                if n == 20:
                    st.adv20 = acc / 20.0
            out[s] = st
    if path and out:
        atomic_write(path, dumps(daily_stats_json(out)) + "\n")
    return out
