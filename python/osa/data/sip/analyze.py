# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""analyze: the SIP model's per-ticker analysis on daily bars (indicators, measure, score, plan, reasons and the
daily profile), with pandas' semantics kept where they decide a number: ewm(adjust=False) with its NaN rules,
rolling windows with min_periods, quantile 'linear', Python round() and Python's format rules.

Every rule constant is a parameter (Params); the defaults are the engine's."""
import math

from osa.data.sip.base import NAN, div, py_round, is_num


def ok(v):
    return math.isfinite(v)


def fmt(f, v):
    return f % v


def pct(v, dec, plus):
    return ("%+.*f%%" if plus else "%.*f%%") % (dec, v * 100.0)


def sign(v):
    return 1 if v > 0 else -1 if v < 0 else 0


class ParamsError(ValueError):
    pass


class Params:
    def __init__(self):
        self.version = 0
        self.fresh_bars = 5
        self.min_score = 50.0
        self.min_bars = 60
        self.daytrade_lookback = 60
        self.volume_steps = [(4.0, 25.0), (3.0, 21.0), (2.0, 16.0), (1.5, 10.0), (1.2, 5.0)]
        self.move_steps = [(0.10, 15.0), (0.06, 12.0), (0.03, 8.0), (0.015, 4.0)]
        self.range_steps = [(0.06, 10.0), (0.04, 7.0), (0.025, 4.0), (0.015, 2.0)]
        self.short_steps = [(0.20, 4.0), (0.10, 2.0)]
        self.catalyst_tagged, self.catalyst_news = 10.0, 6.0
        self.sar_fresh, self.sar_aligned = 10.0, 4.0
        self.macd_fresh, self.macd_rising, self.macd_aligned = 10.0, 6.0, 3.0
        self.trend_strong_adx, self.trend_adx = 25.0, 20.0
        self.trend_strong, self.trend_aligned, self.trend_weak = 8.0, 5.0, 2.0
        self.breakout_full, self.breakout_near, self.breakout_near_long, self.breakout_near_short = 8.0, 3.0, 0.98, 1.02
        self.squeeze_max, self.small_float, self.small_float_points = 4.0, 20e6, 2.0
        self.stop_atr = 1.5
        self.direction_votes = 2

    KNOWN = {"version", "fresh_bars", "min_score", "min_bars", "daytrade_lookback", "volume_steps", "move_steps",
             "range_steps", "short_steps", "catalyst_tagged", "catalyst_news", "sar_fresh", "sar_aligned", "macd_fresh",
             "macd_rising", "macd_aligned", "trend_strong_adx", "trend_adx", "trend_strong", "trend_aligned", "trend_weak",
             "breakout_full", "breakout_near", "breakout_near_long", "breakout_near_short", "squeeze_max", "small_float",
             "small_float_points", "stop_atr", "direction_votes", "comment", "comments", "core", "updated", "updated_by"}

    def load(self, j):
        """Reads the known keys; returns the unknown ones. Raises ParamsError on a bad value."""
        if not isinstance(j, dict):
            raise ParamsError("the params file is not a JSON object")
        unknown = [k for k in j if k not in self.KNOWN]

        def num(k, lo, hi):
            if k not in j:
                return
            v = j[k]
            if not is_num(v):
                raise ParamsError(k + " must be a number")
            x = float(v)
            if not (lo <= x <= hi):
                raise ParamsError(k + " out of range")
            setattr(self, k, x)

        def integer(k, lo, hi):
            if k not in j:
                return
            v = j[k]
            if not is_num(v):
                raise ParamsError(k + " must be a number")
            x = float(v)
            if not (lo <= x <= hi):
                raise ParamsError(k + " out of range")
            if x != math.floor(x):
                raise ParamsError(k + " must be a whole number")
            setattr(self, k, int(x))

        def steps(k):
            if k not in j:
                return
            v = j[k]
            if not isinstance(v, list) or not v:
                raise ParamsError(k + " must be a list of [threshold, points]")
            out = []
            for p in v:
                if not isinstance(p, list) or len(p) != 2 or not is_num(p[0]) or not is_num(p[1]):
                    raise ParamsError(k + " must be a list of [threshold, points]")
                out.append((float(p[0]), float(p[1])))
            for i in range(1, len(out)):
                if out[i][0] > out[i - 1][0]:
                    raise ParamsError(k + ": thresholds must go from high to low")
            setattr(self, k, out)

        integer("version", 0, 1 << 30)
        integer("fresh_bars", 1, 100)
        num("min_score", 0, 100)
        integer("min_bars", 30, 1000)
        integer("daytrade_lookback", 10, 1000)
        for k in ("volume_steps", "move_steps", "range_steps", "short_steps"):
            steps(k)
        for k in ("catalyst_tagged", "catalyst_news", "sar_fresh", "sar_aligned", "macd_fresh", "macd_rising",
                  "macd_aligned", "trend_strong_adx", "trend_adx", "trend_strong", "trend_aligned", "trend_weak",
                  "breakout_full", "breakout_near"):
            num(k, 0, 100)
        num("breakout_near_long", 0.5, 1)
        num("breakout_near_short", 1, 1.5)
        num("squeeze_max", 0, 100)
        num("small_float", 0, 1e12)
        num("small_float_points", 0, 100)
        num("stop_atr", 0.1, 10)
        integer("direction_votes", 1, 7)
        return unknown


class Bars:
    def __init__(self):
        self.date, self.o, self.h, self.l, self.c, self.v = [], [], [], [], [], []

    def size(self):
        return len(self.c)

    def push(self, d, o, h, l, c, v):
        self.date.append(d)
        self.o.append(o)
        self.h.append(h)
        self.l.append(l)
        self.c.append(c)
        self.v.append(v)

    def tail(self, n):
        """the last n bars (all when n >= size)"""
        if n >= self.size():
            return self
        b = Bars()
        s = self.size() - n
        b.date, b.o, b.h, b.l, b.c, b.v = (self.date[s:], self.o[s:], self.h[s:], self.l[s:], self.c[s:],
                                           self.v[s:])
        return b

    def copy(self):
        b = Bars()
        b.date, b.o, b.h, b.l, b.c, b.v = list(self.date), list(self.o), list(self.h), list(self.l), list(self.c), list(self.v)
        return b


class Inputs:
    def __init__(self):
        self.float_shares = self.shares_short = self.short_pct = self.short_ratio = self.market_cap = NAN
        self.company = self.sector = self.industry = ""
        self.news_count = self.tagged_news_count = 0
        self.latest_news = self.news_tags = ""

    @staticmethod
    def fnum(j, k):
        v = j.get(k)
        if not is_num(v):
            return NAN
        v = float(v)
        return v if math.isfinite(v) else NAN

    @staticmethod
    def fstr(j, k):
        v = j.get(k)
        return v if isinstance(v, str) else ""

    @classmethod
    def from_json(cls, j):
        i = cls()
        if not isinstance(j, dict):
            return i
        i.float_shares = cls.fnum(j, "floatShares")
        i.shares_short = cls.fnum(j, "sharesShort")
        i.short_pct = cls.fnum(j, "shortPercentOfFloat")
        i.short_ratio = cls.fnum(j, "shortRatio")
        i.market_cap = cls.fnum(j, "marketCap")
        i.company = cls.fstr(j, "longName") or cls.fstr(j, "shortName")
        i.sector = cls.fstr(j, "sector")
        i.industry = cls.fstr(j, "industry")
        n = j.get("news_count")
        if isinstance(n, int) and not isinstance(n, bool):
            i.news_count = n
        t = j.get("tagged_news_count")
        if isinstance(t, int) and not isinstance(t, bool):
            i.tagged_news_count = t
        i.latest_news = cls.fstr(j, "latest_news")
        i.news_tags = cls.fstr(j, "news_tags")
        return i


# ---------------- pandas building blocks ----------------

def ewm(x, alpha):
    """Series.ewm(alpha=a, adjust=False).mean() (ignore_na=False), pandas' own loop"""
    n = len(x)
    out = [NAN] * n
    if not n:
        return out
    old_wt_factor, new_wt, old_wt = 1.0 - alpha, alpha, 1.0
    weighted = x[0]
    out[0] = weighted
    for i in range(1, n):
        cur = x[i]
        obs = cur == cur
        if weighted == weighted:
            old_wt *= old_wt_factor
            if obs:
                if weighted != cur:
                    weighted = old_wt * weighted + new_wt * cur
                    weighted /= (old_wt + new_wt)
                old_wt = 1.0
        elif obs:
            weighted = cur
        out[i] = weighted
    return out


def ewm_span(x, span):
    return ewm(x, 2.0 / (span + 1.0))


def rolling(x, w, mp, mean):
    n = len(x)
    out = [NAN] * n
    for i in range(n):
        s = i + 1 - w if i + 1 >= w else 0
        tot, cnt = 0.0, 0
        for k in range(s, i + 1):
            v = x[k]
            if v == v:
                tot += v
                cnt += 1
        if cnt >= mp and cnt > 0:
            out[i] = tot / cnt if mean else tot
    return out


def quantile(v, q):
    v = sorted(x for x in v if x == x)
    if not v:
        return NAN
    pos = float(len(v) - 1) * q
    lo, hi = int(math.floor(pos)), int(math.ceil(pos))
    frac = pos - lo
    if lo == hi:
        return v[lo]
    return v[lo] + (v[hi] - v[lo]) * frac


def mean_skipna(v):
    s, n = 0.0, 0
    for x in v:
        if x == x:
            s += x
            n += 1
    return s / n if n else NAN


def _pairwise(a, lo, n):
    if n < 8:
        r = 0.0
        for i in range(n):
            r += a[lo + i]
        return r
    if n <= 128:
        r = [a[lo + j] for j in range(8)]
        i = 8
        end = n - (n % 8)
        while i < end:
            for j in range(8):
                r[j] += a[lo + i + j]
            i += 8
        res = ((r[0] + r[1]) + (r[2] + r[3])) + ((r[4] + r[5]) + (r[6] + r[7]))
        while i < n:
            res += a[lo + i]
            i += 1
        return res
    n2 = n // 2
    n2 -= n2 % 8
    return _pairwise(a, lo, n2) + _pairwise(a, lo + n2, n - n2)


def mean_pairwise_skipna(v):
    x = [d if d == d else 0.0 for d in v]
    n = sum(1 for d in v if d == d)
    return _pairwise(x, 0, len(x)) / n if n else NAN


# ---------------- indicators ----------------

class Ind:
    pass


def psar_calc(high, low, close, init_af=0.02, af_step=0.02, max_af=0.2):
    n = len(close)
    psar, tr = [NAN] * n, [0] * n
    if not n:
        return psar, tr
    trend = 1 if (n > 1 and close[1] >= close[0]) else -1
    sar = low[0] if trend == 1 else high[0]
    ep = high[0] if trend == 1 else low[0]
    af = init_af
    psar[0], tr[0] = sar, trend
    for i in range(1, n):
        sar = sar + af * (ep - sar)
        if trend == 1:
            sar = min(sar, low[i - 1], low[i - 2] if i >= 2 else low[i - 1])
            if low[i] < sar:
                trend, sar, ep, af = -1, ep, low[i], init_af
            elif high[i] > ep:
                ep = high[i]
                af = min(af + af_step, max_af)
        else:
            sar = max(sar, high[i - 1], high[i - 2] if i >= 2 else high[i - 1])
            if high[i] > sar:
                trend, sar, ep, af = 1, ep, high[i], init_af
            elif low[i] < ep:
                ep = low[i]
                af = min(af + af_step, max_af)
        psar[i], tr[i] = sar, trend
    return psar, tr


def indicators(b):
    n = b.size()
    r = Ind()
    r.sma50 = rolling(b.c, 50, 50, True)
    r.sma200 = rolling(b.c, 200, 200, True)
    r.ema9 = ewm_span(b.c, 9)
    r.ema20 = ewm_span(b.c, 20)
    vol = [NAN if b.v[i] == 0 else b.v[i] for i in range(n)]
    tpv = [(b.h[i] + b.l[i] + b.c[i]) / 3.0 * vol[i] for i in range(n)]
    num, den = rolling(tpv, 20, 1, False), rolling(vol, 20, 1, False)
    r.vwap = [NAN] * n
    for i in range(19, n):
        r.vwap[i] = div(num[i], den[i])
    fast, slow = ewm_span(b.c, 12), ewm_span(b.c, 26)
    r.macd = [fast[i] - slow[i] for i in range(n)]
    r.macd_signal = ewm_span(r.macd, 9)
    r.macd_hist = [r.macd[i] - r.macd_signal[i] for i in range(n)]
    gain, loss = [NAN] * n, [NAN] * n
    for i in range(1, n):
        d = b.c[i] - b.c[i - 1]
        gain[i] = d if d > 0 else 0.0
        loss[i] = -d if d < 0 else 0.0
    ag, al = ewm(gain, 1.0 / 14), ewm(loss, 1.0 / 14)
    r.rsi = [NAN] * n
    for i in range(n):
        if al[i] == 0:
            r.rsi[i] = 100.0
            continue
        rs = div(ag[i], al[i])
        r.rsi[i] = 100 - div(100, 1 + rs)
    pdm, mdm, trr = [0.0] * n, [0.0] * n, [NAN] * n
    for i in range(n):
        if i > 0:
            up, down = b.h[i] - b.h[i - 1], -(b.l[i] - b.l[i - 1])
            pdm[i] = up if (up > down and up > 0) else 0.0
            mdm[i] = down if (down > up and down > 0) else 0.0
            pc = b.c[i - 1]
            trr[i] = max(b.h[i] - b.l[i], abs(b.h[i] - pc), abs(b.l[i] - pc))
        else:
            trr[i] = b.h[i] - b.l[i]
    atr = ewm(trr, 1.0 / 14)
    ps, ms = ewm(pdm, 1.0 / 14), ewm(mdm, 1.0 / 14)
    r.plus_di, r.minus_di, dx = [NAN] * n, [NAN] * n, [NAN] * n
    for i in range(n):
        a = NAN if atr[i] == 0 else atr[i]
        r.plus_di[i] = 100 * ps[i] / a if a == a else NAN
        r.minus_di[i] = 100 * ms[i] / a if a == a else NAN
        s = r.plus_di[i] + r.minus_di[i]
        if s == 0:
            s = NAN
        dx[i] = 100 * abs(r.plus_di[i] - r.minus_di[i]) / s if s == s else NAN
    r.adx = ewm(dx, 1.0 / 14)
    r.atr = atr
    r.psar, r.sar_trend = psar_calc(b.h, b.l, b.c)

    def blank(c, k):
        for i in range(min(k, n)):
            c[i] = NAN
    blank(r.ema20, 19)
    blank(r.macd, 33)
    blank(r.macd_signal, 33)
    blank(r.macd_hist, 33)
    blank(r.rsi, 13)
    blank(r.atr, 13)
    blank(r.adx, 27)
    blank(r.plus_di, 27)
    blank(r.minus_di, 27)
    return r


def bars_since_change(x):
    """bars since the sign of the series last changed (-1 = None)"""
    s = []
    for v in x:
        if v == v:
            g = sign(v)
            if g:
                s.append(g)
    if len(s) < 2:
        return -1
    last = -1
    for i in range(1, len(s)):
        if s[i] != s[i - 1]:
            last = i - 1
    return -1 if last < 0 else len(s) - 2 - last


def steps(value, st):
    if value != value:
        return 0.0
    for t, p in st:
        if value >= t:
            return p
    return 0.0


def num_or_null(v):
    return float(v) if math.isfinite(v) else None


def _max_element(v):
    m = v[0]
    for x in v[1:]:
        if m < x:
            m = x
    return m


def _min_element(v):
    m = v[0]
    for x in v[1:]:
        if x < m:
            m = x
    return m


def measure(b, ind, inp, p):
    n = b.size()
    L, P = n - 1, n - 2
    close, prev_close = b.c[L], b.c[P]

    def window(c, from_end, to_end):
        s = n - from_end if n >= from_end else 0
        e = n - to_end if n >= to_end else 0
        return c[s:e]
    v20, h20, l20 = window(b.v, 21, 1), window(b.h, 21, 1), window(b.l, 21, 1)
    avg20 = mean_skipna(v20)
    high20 = _max_element(h20) if h20 else NAN
    low20 = _min_element(l20) if l20 else NAN
    ys = n - 252 if n > 252 else 0
    hi52 = _max_element(b.h[ys:])
    lo52 = _min_element(b.l[ys:])
    atr = ind.atr[L]
    short_pct = inp.short_pct
    if not ok(short_pct) and ok(inp.shares_short) and inp.shares_short != 0 and ok(inp.float_shares) and inp.float_shares != 0:
        short_pct = inp.shares_short / inp.float_shares
    v_sar = ind.sar_trend[L]
    v_macd = sign(ind.macd[L] - ind.macd_signal[L]) if ok(ind.macd_signal[L]) else 0
    v_ema = sign(ind.ema9[L] - ind.ema20[L]) if ok(ind.ema20[L]) else 0
    v_vwap = sign(close - ind.vwap[L]) if ok(ind.vwap[L]) else 0
    v_rsi = sign(ind.rsi[L] - 50) if ok(ind.rsi[L]) else 0
    v_di = sign(ind.plus_di[L] - ind.minus_di[L]) if ok(ind.minus_di[L]) else 0
    v_day = sign(close - prev_close)
    ds = v_sar + v_macd + v_ema + v_vwap + v_rsi + v_di + v_day
    direction = "Bullish" if ds >= p.direction_votes else "Bearish" if ds <= -p.direction_votes else "Mixed"
    sar_flip = bars_since_change([float(x) for x in ind.sar_trend])
    macd_cross = bars_since_change(ind.macd_hist)

    def opt_int(v):
        return None if v < 0 else v
    change = close / prev_close - 1 if prev_close != 0 else NAN
    gap = b.o[L] / prev_close - 1 if prev_close != 0 else NAN
    m = {}
    m["As_Of"] = b.date[L]
    m["Close"] = py_round(close, 4)
    m["Prev_Close"] = py_round(prev_close, 4)
    m["Change"] = num_or_null(change)
    m["Gap"] = num_or_null(gap)
    m["Day_High"] = b.h[L]
    m["Day_Low"] = b.l[L]
    m["Volume"] = b.v[L]
    m["Avg_Volume_20"] = num_or_null(avg20)
    m["RVOL"] = num_or_null(div(b.v[L], avg20) if avg20 != 0 else NAN)
    m["ATR_14"] = num_or_null(atr)
    m["ATR_Pct"] = num_or_null(atr / close if (ok(atr) and atr != 0 and close != 0) else NAN)
    m["RSI_14"] = num_or_null(ind.rsi[L])
    m["ADX_14"] = num_or_null(ind.adx[L])
    m["Plus_DI"] = num_or_null(ind.plus_di[L])
    m["Minus_DI"] = num_or_null(ind.minus_di[L])
    m["PSAR"] = num_or_null(ind.psar[L])
    m["SAR_Trend"] = v_sar
    m["SAR_Flip_Bars"] = opt_int(sar_flip)
    m["MACD"] = num_or_null(ind.macd[L])
    m["MACD_Signal"] = num_or_null(ind.macd_signal[L])
    m["MACD_Hist"] = num_or_null(ind.macd_hist[L])
    m["MACD_Hist_Prev"] = num_or_null(ind.macd_hist[P])
    m["MACD_Cross_Bars"] = opt_int(macd_cross)
    m["EMA_9"] = num_or_null(ind.ema9[L])
    m["EMA_20"] = num_or_null(ind.ema20[L])
    m["VWAP_20"] = num_or_null(ind.vwap[L])
    m["High_20"] = num_or_null(high20)
    m["Low_20"] = num_or_null(low20)
    m["Breakout"] = "Up" if close > high20 else "Down" if close < low20 else ""
    m["High_52W"] = hi52
    m["Low_52W"] = lo52
    m["Float_Shares"] = num_or_null(inp.float_shares)
    m["Short_Percent_Of_Float"] = num_or_null(short_pct)
    m["Days_To_Cover"] = num_or_null(inp.short_ratio)
    m["Market_Cap"] = num_or_null(inp.market_cap)
    m["Company"] = inp.company
    m["Sector"] = inp.sector
    m["Industry"] = inp.industry
    m["News_Count"] = inp.news_count
    m["Tagged_News_Count"] = inp.tagged_news_count
    m["Latest_News"] = inp.latest_news
    m["News_Tags"] = inp.news_tags
    m["Vote_SAR"] = v_sar
    m["Vote_MACD"] = v_macd
    m["Vote_EMA"] = v_ema
    m["Vote_VWAP"] = v_vwap
    m["Vote_RSI"] = v_rsi
    m["Vote_DI"] = v_di
    m["Vote_Day"] = v_day
    m["Direction_Score"] = ds
    m["Direction"] = direction
    m["Dist_52W_High"] = num_or_null(close / hi52 - 1 if hi52 != 0 else NAN)
    return m


def jd(m, k):
    v = m.get(k)
    return float(v) if is_num(v) else NAN


def ji(m, k, dflt=-1):
    v = m.get(k)
    if not is_num(v):
        return dflt
    if isinstance(v, float):
        return int(v) if math.isfinite(v) else dflt
    return v


def js(m, k):
    v = m.get(k)
    return v if isinstance(v, str) else ""


def score(m, p):
    d = js(m, "Direction")
    dscore = ji(m, "Direction_Score", 0)
    change, gap = jd(m, "Change"), jd(m, "Gap")
    if d == "Bullish":
        side = 1
    elif d == "Bearish":
        side = -1
    elif dscore > 0:
        side = 1
    elif dscore < 0:
        side = -1
    else:
        side = 1 if (False if change != change else change >= 0) else -1
    move = max(abs(change) if ok(change) else 0.0, abs(gap) if ok(gap) else 0.0)
    sar_al = ji(m, "SAR_Trend", 0) == side
    flip, cross = ji(m, "SAR_Flip_Bars"), ji(m, "MACD_Cross_Bars")
    sar = p.sar_fresh if (sar_al and 0 <= flip < p.fresh_bars) else p.sar_aligned if sar_al else 0.0
    hist, hist_prev = jd(m, "MACD_Hist"), jd(m, "MACD_Hist_Prev")
    macd_al = ok(hist) and sign(hist) == side
    if macd_al and 0 <= cross < p.fresh_bars:
        macd = p.macd_fresh
    elif macd_al and ok(hist_prev) and (hist - hist_prev) * side > 0:
        macd = p.macd_rising
    else:
        macd = p.macd_aligned if macd_al else 0.0
    adx = jd(m, "ADX_14")
    if not ok(adx):
        adx = 0.0
    di_al = ji(m, "Vote_DI", 0) == side
    if adx >= p.trend_strong_adx and di_al:
        trend = p.trend_strong
    elif adx >= p.trend_adx and di_al:
        trend = p.trend_aligned
    elif adx >= p.trend_adx:
        trend = p.trend_weak
    else:
        trend = 0.0
    bo = js(m, "Breakout")
    close, h20, l20 = jd(m, "Close"), jd(m, "High_20"), jd(m, "Low_20")
    if (side > 0 and bo == "Up") or (side < 0 and bo == "Down"):
        breakout = p.breakout_full
    elif (side > 0 and close >= p.breakout_near_long * h20) or (side < 0 and close <= p.breakout_near_short * l20):
        breakout = p.breakout_near
    else:
        breakout = 0.0
    fl = jd(m, "Float_Shares")
    squeeze = min(p.squeeze_max, steps(jd(m, "Short_Percent_Of_Float"), p.short_steps) +
                  (p.small_float_points if (ok(fl) and fl != 0 and fl < p.small_float) else 0.0))
    catalyst = p.catalyst_tagged if ji(m, "Tagged_News_Count", 0) else p.catalyst_news if ji(m, "News_Count", 0) else 0.0
    sv, sm, sr = steps(jd(m, "RVOL"), p.volume_steps), steps(move, p.move_steps), steps(jd(m, "ATR_Pct"), p.range_steps)
    activity = sv + sm + sr + catalyst
    total = activity + sar + macd + trend + breakout + squeeze
    s = {}
    s["SIP_Score"] = py_round(total, 1)
    s["Activity_Score"] = float(activity)
    s["Setup_Score"] = float(total - activity)
    s["Side"] = "Long" if side > 0 else "Short"
    s["Score_Volume"] = float(sv)
    s["Score_Move"] = float(sm)
    s["Score_Range"] = float(sr)
    s["Score_Catalyst"] = float(catalyst)
    s["Score_SAR"] = float(sar)
    s["Score_MACD"] = float(macd)
    s["Score_Trend"] = float(trend)
    s["Score_Breakout"] = float(breakout)
    s["Score_Squeeze"] = float(squeeze)
    return s


def plan(m, s, p):
    d = js(m, "Direction")
    action = "WATCH"
    if jd(s, "SIP_Score") >= p.min_score:
        action = "LONG WATCH" if d == "Bullish" else "SHORT WATCH" if d == "Bearish" else "WATCH"
    out = {"Action": action, "Entry": None, "Stop": None, "Target_1": None, "Target_2": None, "Risk_Per_Share": None}
    atr = jd(m, "ATR_14")
    if not ok(atr):
        atr = 0.0
    if atr <= 0:
        return out
    lng = js(s, "Side") == "Long"
    entry = jd(m, "Day_High") if lng else jd(m, "Day_Low")
    stop = entry - p.stop_atr * atr if lng else entry + p.stop_atr * atr
    sar = jd(m, "PSAR")
    if ok(sar) and ((stop < sar < entry) if lng else (entry < sar < stop)):
        stop = sar
    risk = abs(entry - stop)
    sg = 1 if lng else -1
    lv = [py_round(entry, 2), py_round(stop, 2), py_round(entry + sg * risk, 2), py_round(entry + sg * 2 * risk, 2)]
    for v in lv:
        if not (v > 0):
            return out
    out["Entry"], out["Stop"], out["Target_1"], out["Target_2"] = lv
    out["Risk_Per_Share"] = py_round(risk, 2)
    return out


def reasons(m, s):
    out = []
    rvol, gap, change = jd(m, "RVOL"), jd(m, "Gap"), jd(m, "Change")
    if rvol == rvol and rvol >= 1.5:
        out.append("volume " + fmt("%.1f", rvol) + "x average")
    if gap == gap and abs(gap) >= 0.03:
        out.append("gapped " + pct(gap, 1, True))
    if change == change and abs(change) >= 0.03:
        out.append("moved " + pct(change, 1, True))
    if jd(s, "Score_SAR") == 10:
        bars = ji(m, "SAR_Flip_Bars")
        when = "today" if bars <= 0 else "1 day ago" if bars == 1 else str(bars) + " days ago"
        out.append("SAR flipped " + ("up" if ji(m, "SAR_Trend", 0) > 0 else "down") + " " + when)
    if jd(s, "Score_MACD") == 10:
        out.append("fresh MACD cross")
    if jd(s, "Score_Breakout") == 8:
        out.append("broke the 20 day " + ("high" if js(m, "Breakout") == "Up" else "low"))
    if jd(s, "Score_Trend") == 8:
        out.append("strong trend (ADX " + fmt("%.0f", jd(m, "ADX_14")) + ")")
    sp = jd(m, "Short_Percent_Of_Float")
    if ok(sp) and sp != 0 and sp >= 0.20:
        out.append("short interest " + pct(sp, 0, False) + " of float")
    rsi = jd(m, "RSI_14")
    side = js(s, "Side")
    if ok(rsi) and ((side == "Long" and rsi >= 80) or (side == "Short" and rsi <= 20)):
        out.append("extended (RSI " + fmt("%.0f", rsi) + "), chasing risk")
    return "; ".join(out)


def daily_profile(b, lookback):
    n = b.size()
    avg20 = [NAN] * n
    roll = rolling(b.v, 20, 20, True)
    for i in range(1, n):
        avg20[i] = roll[i - 1]
    s = n - lookback if n > lookback else 0
    d, busy = [], []
    for i in range(s, n):
        if b.o[i] > 0 and b.h[i] >= b.l[i]:
            d.append(i)
            if b.v[i] >= 1.5 * avg20[i]:
                busy.append(i)
    sample = busy if len(busy) >= 12 else d
    runup = [max(b.h[i] / b.o[i] - 1, 0.0) for i in sample]
    dip = [max(1 - b.l[i] / b.o[i], 0.0) for i in sample]
    adr_all = [div(b.h[i] - b.l[i], b.c[i - 1]) if i > 0 else NAN for i in d]
    adr10 = adr_all[-10:] if len(adr_all) > 10 else adr_all
    adr = mean_pairwise_skipna(adr10)
    span = b.h[n - 1] - b.l[n - 1]
    out = {}
    for q in (50, 70, 85, 95):
        out["Runup_P%d" % q] = num_or_null(quantile(runup, q / 100.0))
    for q in (40, 75, 90):
        out["Dip_P%d" % q] = num_or_null(quantile(dip, q / 100.0))
    out["Profile_Days"] = len(sample)
    out["Profile_Busy_Days"] = len(busy) >= 12
    out["ADR_Pct"] = num_or_null(adr)
    out["Close_Location"] = num_or_null((b.c[n - 1] - b.l[n - 1]) / span if span > 0 else NAN)
    return out


# A break in the daily history: the last bar whose open (or close) is more than BREAK_RATIO times off the bar
# before it, i.e. a split the provider's adjusted series did not adjust, or a bad stretch of bars (one stock of
# 12/23: the bars before 12/04 ran 200 to 4245 against 6 to 9 after, so ATR_14 was 307.70 on a 7.37 close and
# short_bias's stop came out at 113.75 and target 1 at 0.01). Returns its index (0: none). Only the last `within`
# bars are looked at.
BREAK_RATIO = 5.0


def history_break(b, within):
    n = b.size()
    frm = n - within if n > within else 1
    if frm < 1:
        frm = 1
    at = 0
    for i in range(frm, n):
        pc = b.c[i - 1]
        if not pc > 0:
            continue
        for x in (b.o[i], b.c[i]):
            if x > 0 and (x / pc > BREAK_RATIO or pc / x > BREAK_RATIO):
                at = i
    return at


def _true_range(b, i):
    return max(b.h[i] - b.l[i], abs(b.h[i] - b.c[i - 1]), abs(b.l[i] - b.c[i - 1]))


def atr14_of(b):
    """Wilder's ATR 14 over these bars; with 6 to 14 bars the mean true range of those there are (a break leaves a
    short history); NaN with fewer"""
    n = b.size()
    if n < 6:
        return NAN
    if n < 15:
        total = 0.0
        for i in range(1, n):
            total += _true_range(b, i)
        return total / float(n - 1)
    a = 0.0
    for i in range(1, 15):
        a += _true_range(b, i)
    a /= 14
    for i in range(15, n):
        a = (a * 13 + _true_range(b, i)) / 14
    return a


def flag_history(row, b, p):
    """Flags only (old_osa parity: the plan's levels are not changed here; the executor clamps a level far from the
    entry, max_level_distance_pct): a history break names its day (History_Break) and the ATR of the bars after it
    (ATR_14_After_Break); an ATR over half the close is named (ATR_Unusable)"""
    k = history_break(b, max(p.daytrade_lookback, 30))
    close = b.c[-1] if b.c else NAN
    if k > 0:
        row["History_Break"] = b.date[k]
        row["ATR_14_After_Break"] = num_or_null(atr14_of(b.tail(b.size() - k)))
    atr = row.get("ATR_14")
    atr = float(atr) if is_num(atr) else NAN
    if ok(atr) and close > 0 and atr > 0.5 * close:
        row["ATR_Unusable"] = num_or_null(atr)


def analyze(ticker, b, inp, p):
    """(row, "") or (None, why) when the bars are too few."""
    if b.size() < p.min_bars or b.size() < 2:
        return None, "only %d bars, need at least %d" % (b.size(), p.min_bars)
    ind = indicators(b)
    m = measure(b, ind, inp, p)
    s = score(m, p)
    pl = plan(m, s, p)
    row = {"Ticker": ticker}
    row.update(m)
    row.update(s)
    row.update(pl)
    row["Reasons"] = reasons(m, s)
    row.update(daily_profile(b, p.daytrade_lookback))
    flag_history(row, b, p)
    return row, ""
