# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The timeframe technical entry checks of the day rules cores (docs/tech_checks.md), the twin of
cpp/src/cores/tech_checks.*. A long row's new entry waits, and is offered again the next minute, until the checks the
core turned on pass; an order already working is kept. All off by default.

The bars of a timeframe: the stock's history before the day (the market tech-bars job's file of the day,
market/tech_bars/<day>/<SYM>.json: 1, 5, 15 minute and 1 hour bars of the extended sessions and daily bars) followed by
the day's own 1 minute bars so far, cut by the clock:
  1m   the 1 minute bars (the prior day's and today's); at most 260
  5m, 15m   clock buckets from 04:00 ET; the forming bucket counts; at most 300
  4h   the hours 04-08, 08-12, 12-16, 16-20 ET (history from the hourly bars); the forming one counts; at most 300
  1d   the daily bars; from 09:30 ET the day's forming bar of the regular session's 1 minute bars; at most 300
The price is the last trade (else the last close).

The seven readings of a timeframe, each up or not (a reading with too few bars is not known):
  sma50 last > SMA 50 (50 bars), sma200 last > SMA 200 (200), ema9 last > EMA 9 (18), ema20 last > EMA 20 (40),
  macd the MACD line > its signal (34), rsi50 RSI 14 (Wilder) > 50 (15), sar the Parabolic SAR under the price (10).
A timeframe is up when 4 or more readings are known and more than half of the known ones are up.

tech_entry_choice: 0 / 1 none, 2 the daily and 4 hour charts up, 3 the 5 and 15 minute charts up, 4 all five up,
5 the momentum entry. tech_entry_news: the choice also needs strong good news on the row (explode / up_lot).
tech_checks: named checks, every one must pass (an unknown one does not); see osa.settings.tech_names.
"""
import math
from dataclasses import dataclass, field

from osa.calendar import market as cal
from osa.core.types import dollars
from osa.data.hold_data.ind import ewm, ewm_span
from osa.settings.tech_names import READING_NAMES, TF_NAMES

NAN = float("nan")
INF = float("inf")
_OPEN = 570   # 09:30 ET

M1, M5, M15, H4, D1 = range(5)
TFS = 5

SMA50, SMA200, EMA9, EMA20, MACD_UP, RSI50, SAR_UP = range(7)
READINGS = 7

# Tri: -1 not known, 0 no, 1 yes
UNKNOWN, NO, YES = -1, 0, 1


@dataclass
class TBar:
    t: int = 0       # the bar's start (a daily bar: 09:30 ET of its day)
    o: float = 0.0
    h: float = 0.0
    l: float = 0.0
    c: float = 0.0
    v: float = 0.0


@dataclass
class History:
    """The history before the day (tech_bars/1 file)."""
    m1: list = field(default_factory=list)
    m5: list = field(default_factory=list)
    m15: list = field(default_factory=list)
    h1: list = field(default_factory=list)
    d1: list = field(default_factory=list)

    def empty(self):
        return not (self.m1 or self.m5 or self.m15 or self.h1 or self.d1)


def tf_name(tf):
    return TF_NAMES[tf] if 0 <= tf < TFS else "?"


def tf_parse(s):
    """The timeframe of a name, or None."""
    return TF_NAMES.index(s) if s in TF_NAMES else None


def reading_name(r):
    return READING_NAMES[r] if 0 <= r < READINGS else "?"


def _fmt(x):
    return "%.4g" % x


def _is_num(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool)


def _to_int(s):
    """A count 1..9999, or None."""
    if not s or len(s) > 4 or not (s.isascii() and s.isdigit()):
        return None
    v = int(s)
    return v if v > 0 else None


def _parse_series(a):
    s = []
    if not isinstance(a, list):
        return s
    for x in a:
        if not isinstance(x, list) or len(x) < 6 or not all(_is_num(x[i]) for i in range(6)):
            continue
        s.append(TBar(int(x[0]), float(x[1]), float(x[2]), float(x[3]), float(x[4]), float(x[5])))
    s.sort(key=lambda b: b.t)
    return s


def _series_json(s):
    return [[b.t, b.o, b.h, b.l, b.c, b.v] for b in s]


def history_from_json(j):
    h = History()
    if not isinstance(j, dict):
        return h
    h.m1 = _parse_series(j.get("1m"))
    h.m5 = _parse_series(j.get("5m"))
    h.m15 = _parse_series(j.get("15m"))
    h.h1 = _parse_series(j.get("1h"))
    h.d1 = _parse_series(j.get("1d"))
    return h


def history_to_json(h):
    return {"1m": _series_json(h.m1), "5m": _series_json(h.m5), "15m": _series_json(h.m15),
            "1h": _series_json(h.h1), "1d": _series_json(h.d1)}


def _h4_of(minute):
    """The 4 hour bucket of an ET minute (04-08, 08-12, 12-16, 16-20), -1 outside 04:00-20:00."""
    return -1 if minute < 240 or minute >= 1200 else (minute - 240) // 240


def _add_to(out, start, b):
    o, h, l, c, v = dollars(b.o), dollars(b.h), dollars(b.l), dollars(b.c), float(b.v)
    if not out or out[-1].t != start:
        out.append(TBar(start, o, h, l, c, v))
        return
    x = out[-1]
    x.h = max(x.h, h)
    x.l = min(x.l, l)
    x.c = c
    x.v += v


def series(h, day_1m, now, tf):
    """The timeframe's bars at now: history, then the day's 1 minute bars (t < now + 60) cut by the clock."""
    d = cal.to_et(now).date
    day0 = cal.from_et(d, 0)
    out = []
    if tf in (M1, M5, M15, D1):
        src = {M1: h.m1, M5: h.m5, M15: h.m15, D1: h.d1}[tf]
        out.extend(TBar(b.t, b.o, b.h, b.l, b.c, b.v) for b in src if b.t < day0)
    elif tf == H4:
        for b in h.h1:   # the hourly bars to 4 hour buckets of their own day
            if b.t >= day0:
                continue
            et = cal.to_et(b.t)
            k = _h4_of(et.minute)
            if k < 0:
                continue
            start = cal.from_et(et.date, 240 + 240 * k)
            if not out or out[-1].t != start:
                out.append(TBar(start, b.o, b.h, b.l, b.c, b.v))
            else:
                x = out[-1]
                x.h = max(x.h, b.h)
                x.l = min(x.l, b.l)
                x.c = b.c
                x.v += b.v
    close = cal.close_minute(d)
    for b in day_1m:
        if b.t < day0 or b.t >= now + 60:
            continue
        et = cal.to_et(b.t)
        if et.date != d:
            continue
        if tf == M1:
            _add_to(out, b.t, b)
        elif tf == M5:
            if et.minute >= 240:
                _add_to(out, cal.from_et(d, et.minute // 5 * 5), b)
        elif tf == M15:
            if et.minute >= 240:
                _add_to(out, cal.from_et(d, et.minute // 15 * 15), b)
        elif tf == H4:
            k = _h4_of(et.minute)
            if k >= 0:
                _add_to(out, cal.from_et(d, 240 + 240 * k), b)
        elif tf == D1:   # the regular session's forming daily bar
            if _OPEN <= et.minute < close:
                _add_to(out, cal.from_et(d, _OPEN), b)
    cap = 260 if tf == M1 else 300
    if len(out) > cap:
        out = out[len(out) - cap:]
    return out


@dataclass
class Params:
    macd_fast: int = 12
    macd_slow: int = 26
    macd_signal: int = 9
    sar_step: float = 0.02
    sar_max: float = 0.2
    vwap_bars: int = 14
    srsi_rsi: int = 14
    srsi_stoch: int = 14
    srsi_k: int = 3
    srsi_d: int = 3
    breakout_bars: int = 3
    rsi_min: float = 0.0
    rsi_max: float = 100.0
    vol_mult: float = 2.0


def params_of(s):
    return Params(s.tech_macd_fast, s.tech_macd_slow, s.tech_macd_signal, s.tech_sar_step, s.tech_sar_max,
                  s.tech_vwap_bars, s.tech_stochrsi_rsi, s.tech_stochrsi_stoch, s.tech_stochrsi_k, s.tech_stochrsi_d,
                  s.tech_breakout_bars, s.tech_rsi_min, s.tech_rsi_max, s.tech_vol_mult)


# ---------------------------------------------------------------- the maths

def _closes(s):
    return [b.c for b in s]


def sma(s, n):
    if n <= 0 or len(s) < n:
        return NAN
    acc = 0.0
    for b in s[len(s) - n:]:   # a plain loop: the C++ sum (Python's sum() of floats is compensated)
        acc += b.c
    return acc / n


def ema(s, span):
    """pandas ewm(span, adjust=False) of the closes."""
    if not s:
        return NAN
    return ewm_span(_closes(s), span)[-1]


def macd(s, p):
    """(line, signal) series."""
    c = _closes(s)
    f, sl = ewm_span(c, p.macd_fast), ewm_span(c, p.macd_slow)
    line = [f[i] - sl[i] for i in range(len(c))]
    return line, ewm_span(line, p.macd_signal)


def _rsi_series(c, ln):
    n = len(c)
    gain, loss = [NAN] * n, [NAN] * n
    for i in range(1, n):
        d = c[i] - c[i - 1]
        gain[i] = d if d > 0 else 0.0
        loss[i] = -d if d < 0 else 0.0
    ag, al = ewm(gain, 1.0 / ln), ewm(loss, 1.0 / ln)
    out = []
    for i in range(n):
        if al[i] == 0:
            out.append(100.0)
        else:
            out.append(100 - 100 / (1 + ag[i] / al[i]) if al[i] == al[i] and ag[i] == ag[i] else NAN)
    for i in range(min(n, ln - 1)):   # hold_ind blanks the first 13
        out[i] = NAN
    return out


def rsi(s, ln=14):
    """Wilder (ewm alpha 1 / len), as the hold indicators."""
    if len(s) < ln + 1:
        return NAN
    return _rsi_series(_closes(s), ln)[-1]


def sar_trend(s, step, max_af):
    """+1: the SAR under the price (the hold indicators' psar_trend with the step and cap as parameters)."""
    n = len(s)
    tr = [0] * n
    if not n:
        return tr
    trend = 1 if (n > 1 and s[1].c >= s[0].c) else -1
    sar = s[0].l if trend == 1 else s[0].h
    ep = s[0].h if trend == 1 else s[0].l
    af = step
    tr[0] = trend
    for i in range(1, n):
        sar = sar + af * (ep - sar)
        if trend == 1:
            sar = min(sar, s[i - 1].l, s[i - 2].l if i >= 2 else s[i - 1].l)
            if s[i].l < sar:
                trend, sar, ep, af = -1, ep, s[i].l, step
            elif s[i].h > ep:
                ep = s[i].h
                af = min(af + step, max_af)
        else:
            sar = max(sar, s[i - 1].h, s[i - 2].h if i >= 2 else s[i - 1].h)
            if s[i].h > sar:
                trend, sar, ep, af = 1, ep, s[i].h, step
            elif s[i].l < ep:
                ep = s[i].l
                af = min(af + step, max_af)
        tr[i] = trend
    return tr


def _fin(x):
    return x == x and x not in (INF, -INF)


def stoch_rsi(s, p):
    """(k, d) at the last bar (NaN: too few bars)."""
    r = _rsi_series(_closes(s), p.srsi_rsi)
    n = len(r)
    st, k, d = [NAN] * n, [NAN] * n, [NAN] * n
    w = p.srsi_stoch
    for i in range(w - 1, n):
        win = r[i + 1 - w:i + 1]
        if not all(_fin(x) for x in win):
            continue
        lo, hi = min(win), max(win)
        st[i] = (r[i] - lo) / (hi - lo) * 100 if hi > lo else 0.0   # a flat RSI: 0

    def mean_of(x, y, ln):
        for i in range(ln - 1, n):
            win = x[i + 1 - ln:i + 1]
            if all(_fin(v) for v in win):
                acc = 0.0
                for v in win:
                    acc += v
                y[i] = acc / ln
    mean_of(st, k, p.srsi_k)
    mean_of(k, d, p.srsi_d)
    return (k[-1], d[-1]) if n else (NAN, NAN)


def vwap_n(s, n):
    """sum(typical price x volume) / sum(volume) of the last n bars."""
    if n <= 0 or len(s) < n:
        return NAN
    pv = v = 0.0
    for b in s[len(s) - n:]:
        pv += (b.h + b.l + b.c) / 3.0 * b.v
        v += b.v
    return pv / v if v > 0 else NAN


class Readings:
    def __init__(self):
        self.r = [UNKNOWN] * READINGS

    def known(self):
        return sum(1 for x in self.r if x != UNKNOWN)

    def up(self):
        return sum(1 for x in self.r if x == YES)

    def tf_up(self):
        return self.known() >= 4 and 2 * self.up() > self.known()


def _yes(b):
    return YES if b else NO


def readings(s, last, p=None):
    p = p or Params()
    out = Readings()
    n = len(s)
    if not n:
        return out
    if not _fin(last):
        last = s[-1].c
    if n >= 50:
        out.r[SMA50] = _yes(last > sma(s, 50))
    if n >= 200:
        out.r[SMA200] = _yes(last > sma(s, 200))
    if n >= 18:
        out.r[EMA9] = _yes(last > ema(s, 9))
    if n >= 40:
        out.r[EMA20] = _yes(last > ema(s, 20))
    if n >= 34:
        line, sig = macd(s, p)
        out.r[MACD_UP] = _yes(line[-1] > sig[-1])
    if n >= 15:
        out.r[RSI50] = _yes(rsi(s, 14) > 50)
    if n >= 10:
        out.r[SAR_UP] = _yes(sar_trend(s, p.sar_step, p.sar_max)[-1] == 1)
    return out


class Inputs:
    """What one check sees."""

    def __init__(self, history=None, day_1m=None, now=0, last=NAN, p=None):
        self.history = history
        self.day_1m = day_1m
        self.now = now
        self.last = last   # the last trade (NaN: the last close)
        self.p = p or Params()
        self.cache = {}

    def at(self, tf):
        if tf not in self.cache:
            self.cache[tf] = series(self.history or History(), self.day_1m or [], self.now, tf)
        return self.cache[tf]

    def price(self, tf):
        """last, else the timeframe's last close."""
        if _fin(self.last) and self.last > 0:
            return self.last
        s = self.at(tf)
        return s[-1].c if s else NAN


# ---------------------------------------------------------------- the named checks

def _ma(s, kind, ln):
    """(value, known)."""
    need = 2 * ln if kind == "ema" else ln
    if len(s) < need:
        return NAN, False
    return (ema(s, ln) if kind == "ema" else sma(s, ln)), True


def _breakout(s, p):
    """The MACD line crossed over its signal within the last breakout_bars bars and is still over it: (tri, why)."""
    n = len(s)
    if n < 35:
        return UNKNOWN, "too few bars for the MACD"
    line, sig = macd(s, p)
    e = n - 1
    if not (line[e] > sig[e]):
        return NO, "the MACD line is under its signal"
    k = 0
    while k < p.breakout_bars and e - k >= 34:
        i = e - k
        if line[i] > sig[i] and not (line[i - 1] > sig[i - 1]):
            return YES, "crossed %d bars ago" % k
        k += 1
    return NO, "no cross in the last %d bars" % p.breakout_bars


def _ema_9_over_20(s):
    if len(s) < 40:
        return UNKNOWN, "too few bars for EMA 20"
    a, b = ema(s, 9), ema(s, 20)
    return _yes(a > b), "EMA 9 " + _fmt(a) + ", EMA 20 " + _fmt(b)


def _k_over_d(s, p):
    k, d = stoch_rsi(s, p)
    if not _fin(k) or not _fin(d):
        return UNKNOWN, "too few bars for the Stochastic RSI"
    return _yes(k >= d), "%K " + _fmt(k) + ", %D " + _fmt(d)


def _vwap_above(s, price, n):
    v = vwap_n(s, n)
    if not _fin(v) or not _fin(price):
        return UNKNOWN, "too few bars for the %d bar VWAP" % n
    return _yes(price >= v), _fmt(price) + " vs the %d bar VWAP " % n + _fmt(v)


def _one_reading(s, price, r, p):
    x = readings(s, price, p)
    return x.r[r], ("too few bars (%d)" % len(s) if x.r[r] == UNKNOWN else "")


def _chart_1m_setup(inp):
    s = inp.at(M1)
    price = inp.price(M1)
    parts = [("MACD over its signal",) + _one_reading(s, price, MACD_UP, inp.p),
             ("EMA 9 over EMA 20",) + _ema_9_over_20(s),
             ("the SAR under the price",) + _one_reading(s, price, SAR_UP, inp.p),
             ("over the VWAP",) + _vwap_above(s, price, inp.p.vwap_bars),
             ("%K over %D",) + _k_over_d(s, inp.p)]
    for name, t, w in parts:
        if t != YES:
            return t, name + (": not known" if t == UNKNOWN else ": no") + (" (" + w + ")" if w else "")
    return YES, "every part"


def check(name, inp):
    """A named check: (tri, why)."""
    if name.startswith("any:"):   # Yes when one part is, No when all are, else not known
        unknown = False
        all_ = ""
        for p in name[4:].split("|"):
            t, w = (UNKNOWN, "") if p.startswith("any:") else check(p, inp)
            if t == YES:
                return YES, p + ": " + w
            unknown = unknown or t == UNKNOWN
            all_ += ("; " if all_ else "") + p + (" not known" if t == UNKNOWN else " no") + (" (" + w + ")" if w else "")
        return (UNKNOWN if unknown else NO), all_
    if name == "chart_1m_setup":
        return _chart_1m_setup(inp)
    a = name.split(":")

    def tf_at(i):
        return tf_parse(a[i]) if i < len(a) else None
    if len(a) == 2 and a[0] in READING_NAMES and tf_at(1) is not None:
        tf = tf_at(1)
        return _one_reading(inp.at(tf), inp.price(tf), READING_NAMES.index(a[0]), inp.p)
    if len(a) == 2 and a[0] == "up" and tf_at(1) is not None:
        tf = tf_at(1)
        x = readings(inp.at(tf), inp.price(tf), inp.p)
        why = "%d of %d readings up" % (x.up(), x.known())
        if x.known() < 4:
            return UNKNOWN, why
        return _yes(x.tf_up()), why
    if (len(a) == 4 and a[0] == "ma_above" and a[1] in ("sma", "ema") and tf_at(2) is not None
            and _to_int(a[3]) is not None):
        tf = tf_at(2)
        v, known = _ma(inp.at(tf), a[1], _to_int(a[3]))
        if not known:
            return UNKNOWN, "too few bars"
        return _yes(inp.price(tf) > v), _fmt(inp.price(tf)) + " vs " + _fmt(v)
    if (len(a) == 5 and a[0] == "ma_cross" and a[1] in ("sma", "ema") and tf_at(2) is not None
            and _to_int(a[3]) is not None and _to_int(a[4]) is not None):
        tf = tf_at(2)
        x, k1 = _ma(inp.at(tf), a[1], _to_int(a[3]))
        y, k2 = _ma(inp.at(tf), a[1], _to_int(a[4]))
        if not k1 or not k2:
            return UNKNOWN, "too few bars"
        return _yes(x > y), _fmt(x) + " vs " + _fmt(y)
    if len(a) == 2 and a[0] == "rsi_range" and tf_at(1) is not None:
        s = inp.at(tf_at(1))
        if len(s) < 15:
            return UNKNOWN, "too few bars"
        r = rsi(s, 14)
        return _yes(inp.p.rsi_min <= r <= inp.p.rsi_max), "RSI " + _fmt(r)
    if len(a) == 2 and a[0] == "macd_breakout" and tf_at(1) is not None:
        return _breakout(inp.at(tf_at(1)), inp.p)
    if len(a) == 2 and a[0] == "macd_breakout_ema" and tf_at(1) is not None:
        s = inp.at(tf_at(1))
        b, why = _breakout(s, inp.p)
        if b != YES:
            return b, why
        e, w = _ema_9_over_20(s)
        return e, why + "; " + w
    if len(a) == 2 and a[0] == "stochrsi_k_over_d" and tf_at(1) is not None:
        return _k_over_d(inp.at(tf_at(1)), inp.p)
    if len(a) == 3 and a[0] == "vwap_n_above" and tf_at(1) is not None and _to_int(a[2]) is not None:
        tf = tf_at(1)
        return _vwap_above(inp.at(tf), inp.price(tf), _to_int(a[2]))
    return UNKNOWN, "not a check"


def tech_entry_on(s):
    return s.tech_entry_choice >= 2 or s.tech_entry_news or bool(s.tech_checks)


def _momentum(inp):
    """Choice 5: over the session VWAP, over the EMA 9 of the finished 5 minute bars, over the day's earlier high, the
    last finished 5 minute bar's volume at least vol_mult times the mean of the 12 before it."""
    day = inp.day_1m or []
    now = inp.now
    d = cal.to_et(now).date
    ses = cal.session_at(now - 60)
    v = pv = 0.0
    last_c = NAN
    for b in day:
        if cal.to_et(b.t).date != d or b.t + 60 > now:
            continue
        last_c = dollars(b.c)
        if cal.session_at(b.t) != ses:
            continue
        v += float(b.v)
        pv += (dollars(b.h) + dollars(b.l) + dollars(b.c)) / 3.0 * float(b.v)
    price = inp.last if _fin(inp.last) and inp.last > 0 else last_c
    if not (v > 0) or not _fin(price):
        return UNKNOWN, "no session VWAP yet"
    if not (price > pv / v):
        return NO, _fmt(price) + " is not over the session VWAP " + _fmt(pv / v)
    s5 = list(inp.at(M5))   # the finished 5 minute bars (the forming one left out)
    if s5 and s5[-1].t + 300 > now:
        s5.pop()
    if len(s5) < 18:
        return UNKNOWN, "too few finished 5 minute bars for EMA 9"
    e9 = ema(s5, 9)
    if not (price > e9):
        return NO, _fmt(price) + " is not over the 5 minute EMA 9 " + _fmt(e9)
    bucket = cal.from_et(d, cal.to_et(now - 60).minute // 5 * 5)
    hi = -INF
    for b in day:
        if cal.to_et(b.t).date == d and b.t < bucket:
            hi = max(hi, dollars(b.h))
    if not _fin(hi):
        return UNKNOWN, "no earlier high yet"
    if not (price > hi):
        return NO, _fmt(price) + " is not over the day's earlier high " + _fmt(hi)
    day0 = cal.from_et(d, 0)
    vols = [b.v for b in s5 if b.t >= day0]
    if len(vols) < 13:
        return UNKNOWN, "fewer than 13 finished 5 minute bars today"
    acc = 0.0
    for x in vols[len(vols) - 13:-1]:
        acc += x
    avg, lastv = acc / 12, vols[-1]
    if not (lastv >= inp.p.vol_mult * avg):
        return NO, ("the 5 minute volume " + _fmt(lastv) + " is under " + _fmt(inp.p.vol_mult) + " times "
                    + _fmt(avg))
    return YES, "momentum"


def tech_entry_reason(s, news_rating, history, day_1m, last, now, news_time=""):
    """The core's whole entry check: "" when it passes or is off, else why the entry waits. last: Px (0: none)."""
    if not tech_entry_on(s):
        return ""
    inp = Inputs(history, day_1m, now, dollars(last) if last > 0 else NAN, params_of(s))
    if s.tech_entry_news and news_rating not in ("explode", "up_lot"):
        return "tech_entry_news: no strong good news" + (" (" + news_rating + ")" if news_rating else "")
    if s.tech_entry_news and s.tech_entry_news_max_age_hours > 0 and news_time:
        # the story's age (a rating with no time: the SIP run saw it fresh, it passes)
        pub = cal.parse_time(news_time)
        if pub is not None and float(now - pub) > s.tech_entry_news_max_age_hours * 3600:
            return ("tech_entry_news: the " + news_rating + " news is " + _fmt(float(now - pub) / 3600)
                    + " hours old (over " + _fmt(s.tech_entry_news_max_age_hours) + ")")
    # a stock with no history file is not refused for that: what is not known for want of it passes; with the
    # history, not known (too few bars yet) waits
    no_history = history is None or history.empty()
    w = []

    def up(tf):
        x = readings(inp.at(tf), inp.price(tf), inp.p)
        w.append("%s %d/%d" % (tf_name(tf), x.up(), x.known()))
        if no_history and x.known() < 4:
            return True
        return x.tf_up()
    c = s.tech_entry_choice
    if c == 2:
        a, b = up(D1), up(H4)   # both read, so both show in the reason
        if not (a and b):
            return "tech_entry_choice 2: the daily and 4 hour charts are not both up (" + ", ".join(w) + ")"
    elif c == 3:
        a, b = up(M5), up(M15)
        if not (a and b):
            return "tech_entry_choice 3: the 5 and 15 minute charts are not both up (" + ", ".join(w) + ")"
    elif c == 4:
        all_ = True
        for t in range(TFS):
            all_ = up(t) and all_
        if not all_:
            return "tech_entry_choice 4: not every chart is up (" + ", ".join(w) + ")"
    elif c == 5:
        m, why = _momentum(inp)
        if m == NO or (m == UNKNOWN and not no_history):
            return "tech_entry_choice 5: " + why
    for name in s.tech_checks:
        t, why = check(name, inp)
        if t == UNKNOWN and no_history and why != "not a check":
            continue
        if t != YES:
            return "tech_checks " + name + (": not known" if t == UNKNOWN else ": no") + (" (" + why + ")" if why else "")
    return ""


def tech_bars_wanted(s):
    """The bars before the day are read for the core (the tech-bars file): tech_entry_on, or momentum_fade_block."""
    return tech_entry_on(s) or s.momentum_fade_block


def momentum_fade_reason(s, history, day_1m, now):
    """momentum_fade_block (a manual switch, docs/manual_switches.md): "" or why a long entry waits. Over the last 12
    finished 5 minute bars (the hour), the move from the lowest low up to the highest high is momentum_fade_move_pct
    or more, and the 5 minute MACD (12, 26, 9) fades: its histogram fell momentum_fade_decline_bars bars in a row, or
    the MACD is under its signal now after being over it within the hour. Off, or fewer than 30 finished 5 minute bars
    (history included): ""."""
    if not s.momentum_fade_block:
        return ""
    b5 = list(series(history if history is not None else History(), day_1m or [], now, M5))
    if b5 and b5[-1].t + 300 > now:
        b5.pop()   # the forming bucket left out
    n = len(b5)
    if n < 30:
        return ""
    st = n - 12
    hi_at, any_ = st, False
    for i in range(st, n):   # the first highest high of the hour
        if _fin(b5[i].h) and (not any_ or b5[i].h > b5[hi_at].h):
            hi_at, any_ = i, True
    if not any_:
        return ""
    lo = INF
    for i in range(st, hi_at + 1):   # the lowest low up to that high
        if _fin(b5[i].l):
            lo = min(lo, b5[i].l)
    move = (b5[hi_at].h / lo - 1) * 100 if _fin(lo) and lo > 0 else 0.0
    if move < s.momentum_fade_move_pct:
        return ""
    line, signal = macd(b5, Params())
    hist = [line[i] - signal[i] for i in range(n)]
    up = "%.0f" % move
    k = int(s.momentum_fade_decline_bars)
    if n > k:
        if all(hist[n - i] < hist[n - i - 1] for i in range(1, k + 1)):
            return ("momentum_fade_block: up " + up + "% in the hour, the 5m MACD histogram down " + str(k)
                    + " bars")
    all_below = all(line[i] < signal[i] for i in range(st, n))
    if line[n - 1] < signal[n - 1] and not all_below:
        return "momentum_fade_block: up " + up + "% in the hour, the 5m MACD crossed under its signal"
    return ""
