# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The TAM technical report of one ticker (tam_analysis.cpp/.h); the pages and charts (A218) are render.py and chart.py:
  the indicators, trend votes and trend runs on pandas' own arithmetic (Kahan rolling sums, ewm with pandas' alpha,
  numpy and Python rounding), the forecast and targets, the option contracts' Unusual / Gamma / GEX, the options
  summary and confirmation, the gamma squeeze check and gamma by strike, the short interest check, the
  squeeze-adjusted action and the bullish score.
Files (under the output root):
  all_stocks/<SYM>/<SYM>_bars_<stamp>.csv              every bar: Date, Time, Timezone, OHLCV, indicators, votes, trend
  all_stocks/<SYM>/<SYM>_options_<stamp>.csv           the option contracts
  all_stocks/<SYM>/<SYM>_summary_<stamp>.csv           the ticker's one summary row
  all_stocks/<SYM>/<SYM>_gamma_by_strike_<stamp>.csv, <SYM>_catalysts_<stamp>.csv
  all_stocks/summary_reports/all_stocks_summary_<stamp>.csv and all_stocks_summary.csv (merged, ranked)
  all_stocks/summary_reports/all_stocks_summary_public.csv   A224: the web host's copy, without the vendor's values
  all_stocks/<SYM>/<SYM>.inc.html, <SYM>.html, <SYM>_report_<stamp>.html, the PNG charts, the summary page and
  all_stocks/css/osa_trend.css                         the pages (A218; Settings.charts False: no PNGs)
A234: OSA's own implied volatility (bs_price, implied_vol, option_years) for an option snapshot that has none.
Public files: news columns and News rows left out.

NOTICE: Rules based estimate from public market data. It is not financial advice."""
import functools
import math
import os
import re

from osa.core import pandas_csv as pcsv
from osa.data.hold_data import htime
from osa.data.hold_data.ind import _pairwise_sum_np, np_mean, roll_mean
from osa.data.hold_data.pyfmt import fixed, py_str

from .frame import (BOOL, DT, FLT, INT, OBJ, Frame, frame_of, isnum, jget, latest_page, lower, missing, np_round, parse_float,
                    parse_int, prune_runs, py_round, round_numbers, merge_summary, ticker_dir, ticker_dir_name,
                    ticker_file, to_csv, write_file)

NAN = float("nan")
INF = float("inf")
LL_MIN = -(1 << 63)


def div(a, b):
    """IEEE division (x / 0 is +-inf, 0 / 0 NaN)"""
    try:
        return a / b
    except ZeroDivisionError:
        if a != a or a == 0:
            return NAN
        return math.copysign(INF, a) * math.copysign(1.0, b)


def clog(x):
    if x != x or x < 0:
        return NAN
    if x == 0:
        return -INF
    return math.log(x)


def csqrt(x):
    return NAN if x != x or x < 0 else math.sqrt(x)


def ll(x):
    """static_cast<long long>(double) (x86: the minimum for NaN or out of range)"""
    if not math.isfinite(x) or not (-9.223372036854776e18 <= x < 9.223372036854776e18):
        return LL_MIN
    return int(x)


def _nan(x):
    return x != x


# ---- numpy / pandas sums
def np_sum(v):
    return _pairwise_sum_np(v, 0, len(v)) if v else 0.0


def roll_sum(x, w, mp):
    """pandas rolling sum (min_periods mp) with Kahan add / remove compensation"""
    n = len(x)
    out = [NAN] * n
    st = {"sum": 0.0, "ca": 0.0, "cr": 0.0, "prev": NAN, "nobs": 0, "same": 0}

    def add(v):
        if v != v:
            return
        st["nobs"] += 1
        y = v - st["ca"]
        t = st["sum"] + y
        st["ca"] = t - st["sum"] - y
        st["sum"] = t
        if v == st["prev"]:
            st["same"] += 1
        else:
            st["same"] = 1
        st["prev"] = v

    def rem(v):
        if v != v:
            return
        st["nobs"] -= 1
        y = -v - st["cr"]
        t = st["sum"] + y
        st["cr"] = t - st["sum"] - y
        st["sum"] = t
    for i in range(n):
        s = i + 1 - w if i + 1 >= w else 0
        if i == 0:
            st.update(prev=x[0], same=0, sum=0.0, ca=0.0, cr=0.0, nobs=0)
            add(x[0])
        else:
            prev_s = i - w if i >= w else 0
            for j in range(prev_s, s):
                rem(x[j])
            add(x[i])
        nobs = st["nobs"]
        if nobs == 0 and mp == 0:
            out[i] = 0.0
        elif nobs >= mp:
            out[i] = st["prev"] * float(nobs) if st["same"] >= nobs else st["sum"]
    return out


def ewm_com(x, com):
    """pandas ewm(com=..., adjust=False).mean(): alpha = 1 / (1 + com)"""
    alpha = 1.0 / (1.0 + com)
    n = len(x)
    out = [NAN] * n
    if not n:
        return out
    old_wt_factor, new_wt, old_wt = 1.0 - alpha, alpha, 1.0
    weighted = x[0]
    nobs = 1 if weighted == weighted else 0
    out[0] = weighted if nobs >= 1 else NAN
    for i in range(1, n):
        cur = x[i]
        obs = cur == cur
        nobs += obs
        if weighted == weighted:
            old_wt *= old_wt_factor
            if obs:
                if weighted != cur:
                    weighted = old_wt * weighted + new_wt * cur
                    weighted /= (old_wt + new_wt)
                old_wt = 1.0
        elif obs:
            weighted = cur
        out[i] = weighted if nobs >= 1 else NAN
    return out


def ewm_span(x, span):
    return ewm_com(x, (span - 1) / 2.0)


def ewm_alpha(x, alpha):
    return ewm_com(x, (1.0 - alpha) / alpha)


def median(v):
    if not v:
        return NAN
    v = sorted(v)
    k = len(v) // 2
    return v[k] if len(v) % 2 else (v[k - 1] + v[k]) / 2


def day_num(t):
    d = htime.parse_day(t[:10])
    return d if d is not None else 0


def wd(d):
    return htime.weekday_mon0(d)


def future_index(index, bars, interval, intraday):
    """forecast.future_index: the next `bars` bar times after the last one"""
    out = []
    if bars <= 0 or not index:
        return out
    last = index[-1]
    day = day_num(last)
    tod = last[10:19] if len(last) >= 19 else " 00:00:00"
    if not intraday:
        freq = {"1wk": "W-FRI", "1mo": "BMS", "3mo": "BQS"}.get(interval, "B")

        def ymd(d):
            s = htime.day_iso(d)
            return int(s[0:4]), int(s[5:7])

        def month_start(y, m):
            d = htime.day_of(y, m, 1)
            while wd(d) >= 5:
                d += 1
            return d

        def on_anchor(d):
            if freq == "B":
                return wd(d) < 5
            if freq == "W-FRI":
                return wd(d) == 4
            y, m = ymd(d)
            if freq == "BQS" and (m - 1) % 3 != 0:
                return False
            return d == month_start(y, m)

        def next_anchor(d):
            if freq == "B":
                d += 1
                while wd(d) >= 5:
                    d += 1
                return d
            if freq == "W-FRI":
                return d + 7
            y, m = ymd(d)
            m += 3 if freq == "BQS" else 1
            if m > 12:
                m -= 12
                y += 1
            return month_start(y, m)
        d = day
        while not on_anchor(d):
            d += 1
        for _ in range(bars):
            d = next_anchor(d)
            out.append(htime.day_iso(d) + tod)
        return out
    times = sorted({t[11:19] if len(t) >= 19 else "00:00:00" for t in index})
    d = day
    while len(out) < bars:
        for t in times:
            ts = htime.day_iso(d) + " " + t
            if ts > last[:19]:
                out.append(ts)
                if len(out) == bars:
                    break
        d += 1
        while wd(d) >= 5:
            d += 1
    return out


def dget(o, k):
    v = jget(o, k)
    return float(v) if isnum(v) else NAN


def fmt0(v):
    return fixed(v, 0)


class Settings:
    def __init__(self):
        self.interval, self.period = "1d", ""
        self.adx_threshold = 20.0
        self.score_threshold, self.confirm_bars, self.fresh_bars, self.horizon = 3, 3, 5, 5
        self.plot_bars = 300    # the trend chart's bars
        self.charts = True      # the PNG charts (the old OSA's --no-charts: False)
        self.option_days, self.max_expirations, self.unusual_volume = 45, 6, 500
        self.bullish_pc, self.bearish_pc = 0.7, 1.0
        self.near_days = 14
        self.rate = 0.04
        self.news_days, self.analyst_days, self.min_bars, self.keep_runs = 7, 30, 60, 10

    def intraday(self):
        return self.interval in ("1m", "2m", "5m", "15m", "30m", "60m", "90m", "1h")

    def history_period(self):
        if self.period:
            return self.period
        if self.interval == "1m":
            return "7d"
        return "60d" if self.intraday() else "5y"


class Bars:
    """the bars of one ticker: index 'YYYY-MM-DD HH:MM:SS', tz '' = naive"""

    def __init__(self):
        self.index, self.tz = [], ""
        self.o, self.h, self.l, self.c, self.v = [], [], [], [], []
        self.v_int = True

    def size(self):
        return len(self.c)


class Analysis:
    pass


class Raw:
    """a frame with numpy dtype names (the option contracts as yfinance's option_chain gives them)"""

    def __init__(self, cols=None, dtypes=None, rows=None):
        self.cols, self.dtypes = list(cols or []), list(dtypes or [])
        self.rows = [list(r) for r in (rows or [])]

    def empty(self):
        return not self.rows

    def ci(self, c):
        return self.cols.index(c) if c in self.cols else -1

    def copy(self):
        return Raw(self.cols, self.dtypes, self.rows)


def is_int_dtype(d):
    return d.startswith("int") or d.startswith("uint")


def is_float_dtype(d):
    return d.startswith("float")


def concat_raw(frames):
    """pd.concat(frames, ignore_index=True)"""
    out = Raw()
    for f in frames:
        for c in f.cols:
            if out.ci(c) < 0:
                out.cols.append(c)
    for c in out.cols:
        cm, miss, first = "", False, True
        for f in frames:
            i = f.ci(c)
            if i < 0:
                miss = True
                continue
            d = f.dtypes[i]
            if first:
                cm, first = d, False
                continue
            if d == cm:
                continue
            if (is_int_dtype(d) or is_float_dtype(d)) and (is_int_dtype(cm) or is_float_dtype(cm)):
                cm = "float64"
            else:
                cm = "object"
        if miss:
            if is_int_dtype(cm):
                cm = "float64"
            elif cm == "bool":
                cm = "object"
        out.dtypes.append(cm)
    for f in frames:
        for row in f.rows:
            r = []
            for k, c in enumerate(out.cols):
                i = f.ci(c)
                v = None if i < 0 else row[i]
                if is_float_dtype(out.dtypes[k]) and isnum(v):
                    v = float(v)
                r.append(v)
            out.rows.append(r)
    return out


class TickerData:
    def __init__(self):
        self.symbol = ""
        self.bars = Bars()
        self.expirations = []
        self.chains = []            # per expiration: (calls, puts)
        self.options_error = ""
        self.today = ""
        self.catalysts = empty_catalysts()
        self.next_earnings = ""
        self.info = {}


def empty_catalysts():
    return Frame(["Number", "Timestamp", "Type", "Tags", "Detail", "Source", "URL"], [INT, OBJ, OBJ, OBJ, OBJ, OBJ, OBJ])


def public_catalysts(fin):
    """A430: the web host's copy of the frame: without the analysts' grades (the vendor's rows as received)"""
    return Frame(fin.cols, fin.kind, [r for r in fin.rows if jget(r, "Type") != "Analyst"])


class Report:
    def __init__(self):
        self.row, self.files, self.error = None, [], ""


# ---- forecast.py
def _pymin(x, y):
    return y if y < x else x


def _pymax(x, y):
    return y if y > x else x


def forecast(b, a, s, slope20):
    n = b.size()
    L = n - 1
    trend, age = a.trend[L], a.trend_age[L]
    runs = []
    for i in range(n):
        if a.trend[i] == "Warmup":
            continue
        if not runs or runs[-1][0] != a.trend[i]:
            runs.append([a.trend[i], 1])
        else:
            runs[-1][1] += 1
    lengths = [float(runs[k][1]) for k in range(1, len(runs) - 1) if runs[k][0] == trend]
    survivors = [x for x in lengths if x >= age]
    dur = {"Trend": trend, "Trend_Age_Bars": age, "Past_Runs": len(lengths), "Comparable_Runs": len(survivors),
           "Median_Run_Bars": NAN if not lengths else median(lengths), "Expected_Remaining_Bars": NAN,
           "Prob_Continue": NAN, "Horizon_Bars": s.horizon}
    if len(survivors) >= 3:
        dur["Expected_Remaining_Bars"] = max(median(survivors) - age, 0.0)
        cnt = 0.0
        for x in survivors:
            if x >= age + s.horizon:
                cnt += 1
        dur["Prob_Continue"] = py_round(cnt / float(len(survivors)), 2)
    dur["Confidence"] = "High" if len(survivors) >= 15 else "Medium" if len(survivors) >= 8 else "Low"

    close, atr, psar = b.c[L], a.atr[L], a.psar[L]
    range_low = range_high = NAN
    for i in range(n - 20 if n >= 20 else 0, n):
        if b.l[i] == b.l[i] and (range_low != range_low or b.l[i] < range_low):
            range_low = b.l[i]
        if b.h[i] == b.h[i] and (range_high != range_high or b.h[i] > range_high):
            range_high = b.h[i]
    t = {}
    if trend == "Bullish":
        t["Sell_Target_1"] = _pymax(close + atr, range_high)
        t["Sell_Target_2"] = close + 2 * atr
        t["Sell_Target_3"] = close + 3 * atr
        t["Buy_Target_1"] = a.ema20[L]
        t["Buy_Target_2"] = NAN
        t["Buy_Target_3"] = NAN
        t["Stop"] = _pymin(psar, close - 2 * atr)
    elif trend == "Bearish":
        t["Buy_Target_1"] = _pymin(close - atr, range_low)
        t["Buy_Target_2"] = close - 2 * atr
        t["Buy_Target_3"] = close - 3 * atr
        t["Sell_Target_1"] = a.ema20[L]
        t["Sell_Target_2"] = NAN
        t["Sell_Target_3"] = NAN
        t["Stop"] = _pymax(psar, close + 2 * atr)
    else:
        t["Buy_Target_1"] = range_low
        t["Buy_Target_2"] = range_low - atr
        t["Buy_Target_3"] = NAN
        t["Sell_Target_1"] = range_high
        t["Sell_Target_2"] = range_high + atr
        t["Sell_Target_3"] = NAN
        t["Stop"] = NAN

    remaining, rsi = dur["Expected_Remaining_Bars"], a.rsi[L]
    mature = remaining <= 1 if remaining == remaining else (len(lengths) >= 3 and len(survivors) < 3)
    if trend == "Bullish":
        if age <= s.fresh_bars:
            action, reason = "BUY", "new uptrend (%d bars old)" % age
        elif mature:
            action, reason = "SELL", "uptrend has run longer than most past uptrends - take profit at the sell targets"
        elif rsi >= 70:
            action, reason = "SELL", "uptrend is overbought (RSI " + fmt0(rsi) + ") - take profit at the sell targets"
        else:
            action, reason = "HOLD", "uptrend still running - hold longs, sell into the sell targets, buy dips at the buy target"
    elif trend == "Bearish":
        if age <= s.fresh_bars:
            action, reason = "SHORT SELL", "new downtrend (%d bars old)" % age
        elif mature:
            action, reason = "BUY", "downtrend has run longer than most past downtrends - buy at the buy targets / cover shorts"
        elif rsi <= 30:
            action, reason = "BUY", "downtrend is oversold (RSI " + fmt0(rsi) + ") - buy at the buy targets / cover shorts"
        else:
            action, reason = "SELL", "downtrend still running - stay out of longs, buy only at the buy targets"
    else:
        action, reason = "HOLD", "sideways range - buy near the range low, sell near the range high"

    slope = slope20
    bars = int(remaining) if remaining == remaining else 0
    intra = s.intraday()

    def bar_text(x):
        return x[:19] if intra else x[:10]
    expected_end = ""
    if bars > 0:
        expected_end = bar_text(future_index(b.index, bars, s.interval, intra)[bars - 1])
    if trend == "Bullish":
        slope = max(slope, 0.0)
    elif trend == "Bearish":
        slope = min(slope, 0.0)
    else:
        slope = 0.0
    limit = atr * math.sqrt(float(bars))
    move = 0.0
    if bars > 0:
        m = slope * bars
        move = -limit if m < -limit else limit if m > limit else m
    adx_change = a.adx[L] - a.adx[n - 6] if n > 6 else NAN
    f = {"As_Of": bar_text(b.index[L]), "Close": close, "Action": action, "Reason": reason}
    f.update(dur)
    f["Expected_End"] = expected_end
    f["Slope_Per_Bar"] = float(slope)
    f["Projected_Price_At_End"] = close + move if bars > 0 else NAN
    f["ATR_14"] = atr
    f["RSI_14"] = rsi
    f["ADX_14"] = a.adx[L]
    f["ADX_Change_5_Bars"] = adx_change
    f["Score"] = a.score[L]
    f["SMA_50"] = a.sma50[L]
    f["SMA_200"] = a.sma200[L]
    f["EMA_9"] = a.ema9[L]
    f["EMA_20"] = a.ema20[L]
    f["VWAP"] = a.vwap[L]
    f["PSAR"] = a.psar[L]
    f["MACD"] = a.macd[L]
    f["MACD_Signal"] = a.macd_signal[L]
    f.update(t)
    return f, bars


# ---- the option contracts
def cell(c, r, col):
    if col < 0:
        return NAN
    v = c.rows[r][col]
    if isinstance(v, bool):
        return 1.0 if v else 0.0
    return float(v) if isnum(v) else NAN


def scell(c, r, col):
    if col < 0:
        return ""
    v = c.rows[r][col]
    return v if isinstance(v, str) else ""


def numeric_fill(c, col):
    """pd.to_numeric(column, errors='coerce').fillna(0) in place"""
    i = c.ci(col)
    if i < 0:
        c.cols.append(col)
        c.dtypes.append("float64")
        for r in c.rows:
            r.append(0.0)
        return
    d = c.dtypes[i]
    if is_int_dtype(d):
        return
    if is_float_dtype(d):
        for r in c.rows:
            if not isnum(r[i]):
                r[i] = 0.0
        return
    all_int, vals = True, []
    for r in c.rows:
        v = r[i]
        if isinstance(v, bool):
            vals.append(1.0 if v else 0.0)
        elif isinstance(v, int):
            vals.append(float(v))
        elif isinstance(v, float):
            vals.append(v)
            all_int = False
        elif isinstance(v, str) and parse_float(v) is not None:
            if parse_int(v) is None:
                all_int = False
            vals.append(float(parse_float(v)))
        else:
            vals.append(None)
            all_int = False
    c.dtypes[i] = "int64" if all_int else "float64"
    for k, r in enumerate(c.rows):
        x = vals[k] if vals[k] is not None else 0.0
        r[i] = ll(x) if all_int else x


def bs_gamma(spot, strike, years, iv, rate):
    """options.bs_gamma (numpy's order of operations)"""
    if not iv > 0:
        iv = NAN
    years = max(years, 1.0 / 365)
    if not strike > 0:
        strike = NAN
    d1 = div(clog(div(spot, strike)) + (rate + iv * iv / 2) * years, iv * csqrt(years))
    return div(div(math.exp(-(d1 * d1) / 2) if d1 == d1 else NAN, math.sqrt(2 * math.pi)), spot * iv * csqrt(years))


def polyfit_slope(y):
    """numpy.polyfit(arange(n), y, 1)[0]"""
    n = len(y)
    if n < 2:
        return 0.0
    mx = float(n - 1) / 2.0
    my = 0.0
    for v in y:
        my += v
    my /= float(n)
    sxy = sxx = 0.0
    for i in range(n):
        dx = float(i) - mx
        sxy += dx * (y[i] - my)
        sxx += dx * dx
    return sxy / sxx


def prepare_options(d, s, price):
    """the chains with Type / Expiration in front, concat, the numbers filled, then Unusual, Gamma, GEX and the four
    strikes nearest the price of the nearest expiration -> (contracts, atm rows, expirations text)"""
    empty = (Raw(), [], "")
    if d.options_error:
        return empty
    frames = []
    for i in range(min(len(d.chains), len(d.expirations))):
        e = d.expirations[i]
        for side in (0, 1):
            t = d.chains[i][side].copy()
            if t.empty():
                continue
            t.cols[0:0] = ["Type", "Expiration"]
            t.dtypes[0:0] = ["object", "object"]
            for r in t.rows:
                r[0:0] = ["Call" if side == 0 else "Put", e]
            frames.append(t)
    if not d.expirations or not frames:
        return empty
    c = concat_raw(frames)
    for col in ("volume", "openInterest", "impliedVolatility", "lastPrice", "strike"):
        numeric_fill(c, col)
    td = day_num(d.today)
    ty, ex, st, vo, oi, iv = (c.ci(x) for x in ("Type", "Expiration", "strike", "volume", "openInterest", "impliedVolatility"))
    c.cols.append("Unusual")
    c.dtypes.append("bool")
    for r in range(len(c.rows)):
        v, o = cell(c, r, vo), cell(c, r, oi)
        c.rows[r].append(bool(v > o and v >= s.unusual_volume))
    c.cols += ["Gamma", "GEX"]
    c.dtypes += ["float64", "float64"]
    for r in range(len(c.rows)):
        days = max(float(day_num(scell(c, r, ex)) - td), 0.0)
        g = bs_gamma(price, cell(c, r, st), days / 365, cell(c, r, iv), s.rate)
        sign = 1.0 if scell(c, r, ty) == "Call" else -1.0
        gex = sign * (0.0 if math.isnan(g) else g) * cell(c, r, oi) * 100 * (price * price) * 0.01
        c.rows[r].append(None if math.isnan(g) else g)
        c.rows[r].append(None if math.isnan(gex) else gex)
    near = [(abs(cell(c, r, st) - price), r) for r in range(len(c.rows)) if scell(c, r, ex) == d.expirations[0]]
    near.sort(key=lambda x: (1, 0.0) if math.isnan(x[0]) else (0, x[0]))
    atm = [x[1] for x in near[:4]]
    return c, atm, ", ".join(d.expirations)


def analyze_options(c, price, expirations_text, today, s, atm_rows):
    if c.empty() or not expirations_text:
        return {"Options_Bias": "Unavailable"}
    exps = expirations_text.split(", ")
    ty, vo, oi, un, iv = (c.ci(x) for x in ("Type", "volume", "openInterest", "Unusual", "impliedVolatility"))
    cv, pv, coi, poi, ucv, upv = [], [], [], [], [], []
    for r in range(len(c.rows)):
        call = scell(c, r, ty) == "Call"
        (cv if call else pv).append(cell(c, r, vo))
        (coi if call else poi).append(cell(c, r, oi))
        if cell(c, r, un) == 1:
            (ucv if call else upv).append(cell(c, r, vo))
    call_vol, put_vol, call_oi, put_oi = np_sum(cv), np_sum(pv), np_sum(coi), np_sum(poi)
    pc_volume = div(put_vol, call_vol) if call_vol else NAN
    pc_oi = div(put_oi, call_oi) if call_oi else NAN
    unusual_calls, unusual_puts = np_sum(ucv), np_sum(upv)
    ivsum, ivn = 0.0, 0
    for r in atm_rows:
        x = cell(c, r, iv)
        if x > 0:
            ivsum += x
            ivn += 1
    atm_iv = ivsum / ivn if ivn else NAN
    days = max(float(day_num(exps[0]) - day_num(today)), 1.0)
    implied_move = price * atm_iv * math.sqrt(days / 365) if atm_iv == atm_iv else NAN
    if pc_volume != pc_volume:
        bias = "Unavailable"
    elif pc_volume <= s.bullish_pc:
        bias = "Bullish"
    elif pc_volume >= s.bearish_pc:
        bias = "Bearish"
    elif unusual_calls > 2 * unusual_puts and unusual_calls > 0:
        bias = "Bullish"
    elif unusual_puts > 2 * unusual_calls and unusual_puts > 0:
        bias = "Bearish"
    else:
        bias = "Neutral"
    return {"Options_Expirations": expirations_text, "Call_Volume": ll(call_vol), "Put_Volume": ll(put_vol),
            "Call_Open_Interest": ll(call_oi), "Put_Open_Interest": ll(put_oi),
            "Put_Call_Volume_Ratio": py_round(pc_volume, 3) if pc_volume == pc_volume else NAN,
            "Put_Call_OI_Ratio": py_round(pc_oi, 3) if pc_oi == pc_oi else NAN,
            "Unusual_Call_Volume": ll(unusual_calls), "Unusual_Put_Volume": ll(unusual_puts),
            "ATM_Implied_Volatility": py_round(atm_iv, 4) if atm_iv == atm_iv else NAN,
            "Implied_Move": implied_move, "Implied_Move_Expiration": exps[0], "Options_Bias": bias}


def confirm_with_options(f, options):
    trend, action = f["Trend"], f["Action"]
    b = jget(options, "Options_Bias")
    bias = b if isinstance(b, str) else "Unavailable"
    if trend == "Sideways":
        confirmation = "N/A (sideways)"
        note = "" if bias in ("Neutral", "Unavailable") else "options lean " + lower(bias) + " - watch for a breakout that way"
    elif bias == trend:
        confirmation, note = "Confirmed", "options flow agrees with the " + lower(trend) + " trend"
    elif bias in ("Bullish", "Bearish"):
        confirmation, note = "Conflicting", "options flow is " + lower(bias) + " against a " + lower(trend) + " trend"
    else:
        confirmation, note = "Unconfirmed", "options flow is " + lower(bias)
    final = action
    if confirmation == "Conflicting" and action in ("BUY", "SHORT SELL"):
        final = "HOLD"
        note += " - " + action + " held back until options agree"
    return {"Technical_Action": action, "Options_Confirmation": confirmation, "Options_Action": final,
            "Options_Note": note}


class _K:
    __slots__ = ("sum", "comp", "nobs")

    def __init__(self):
        self.sum, self.comp, self.nobs = 0.0, 0.0, 0

    def add(self, v):
        if v != v:
            return
        self.nobs += 1
        y = v - self.comp
        t = self.sum + y
        self.comp = t - self.sum - y
        self.sum = t


def _ends(col, tail):
    return len(col) > len(tail) + 1 and col.endswith(tail)


def analyze_gamma(c, b, trend, price, s, today):
    """-> (the gamma fields, (by strike columns, rows))"""
    out = {}
    bs_cols, bs_rows = [], []
    if c.empty():
        return {"Gamma_Squeeze_Score": NAN, "Gamma_Squeeze_Risk": "Unavailable"}, (bs_cols, bs_rows)
    ty, ex, st, vo, oi, gx = (c.ci(x) for x in ("Type", "Expiration", "strike", "volume", "openInterest", "GEX"))
    oi_int = oi >= 0 and is_int_dtype(c.dtypes[oi])
    vo_int = vo >= 0 and is_int_dtype(c.dtypes[vo])
    calls_vol, near, unus = [], [], []
    td = day_num(today)
    g, types = {}, set()
    for r in range(len(c.rows)):
        t = scell(c, r, ty)
        strike, vol, o, gex = cell(c, r, st), cell(c, r, vo), cell(c, r, oi), cell(c, r, gx)
        days = max(float(day_num(scell(c, r, ex)) - td), 0.0)
        if t == "Call":
            calls_vol.append(vol)
            if strike > price and days <= s.near_days:
                near.append(vol)
            if vol > o:
                unus.append(vol)
        a = g.setdefault(strike, {}).setdefault(t, [_K(), _K(), _K()])
        a[0].add(o)
        a[1].add(vol)
        a[2].add(gex)
        types.add(t)
    puts_vol = [cell(c, r, vo) for r in range(len(c.rows)) if scell(c, r, ty) == "Put"]
    call_vol, put_vol, near_otm, unusual_calls = np_sum(calls_vol), np_sum(puts_vol), np_sum(near), np_sum(unus)
    tsorted = sorted(types, key=lambda x: x.encode("utf-8", "surrogateescape"))
    pcols = [(v, t) for v in ("GEX", "openInterest", "volume") for t in tsorted]
    bs_cols.append("Strike")
    bs_cols += [t + "_" + v for v, t in pcols]
    need = ("Call_openInterest", "Put_openInterest", "Call_volume", "Put_volume", "Call_GEX", "Put_GEX")
    for nd in need:
        if nd not in bs_cols:
            bs_cols.append(nd)
    bs_cols.append("Net_GEX")

    def is_int_col(col):
        if _ends(col, "openInterest"):
            return oi_int
        if _ends(col, "volume"):
            return vo_int
        return False
    pos = {col: i for i, col in enumerate(bs_cols)}
    for strike in sorted(g):
        by = g[strike]
        row = [None] * len(bs_cols)
        row[0] = float(strike)
        for v, t in pcols:
            vi = 2 if v == "GEX" else 0 if v == "openInterest" else 1
            x = by[t][vi].sum if t in by else 0.0
            col = t + "_" + v
            row[pos[col]] = ll(x) if is_int_col(col) else float(x)
        for nd in need:
            if nd[:nd.index("_")] not in types:
                row[pos[nd]] = 0.0
        row[pos["Net_GEX"]] = float(row[pos["Call_GEX"]]) + float(row[pos["Put_GEX"]])
        bs_rows.append(row)

    def col_d(r, k):
        return float(bs_rows[r][pos[k]])
    call_wall = put_wall = NAN
    best = bestp = -INF
    cw = pw = -1
    for r in range(len(bs_rows)):
        k = col_d(r, "Strike")
        if k > price:
            v = col_d(r, "Call_openInterest")
            if v > best:
                best, cw = v, r
        if k < price:
            v = col_d(r, "Put_openInterest")
            if v > bestp:
                bestp, pw = v, r
    if cw >= 0 and best > 0:
        call_wall = col_d(cw, "Strike")
    if pw >= 0 and bestp > 0:
        put_wall = col_d(pw, "Strike")
    netv = [col_d(r, "Net_GEX") for r in range(len(bs_rows))]
    callv = [col_d(r, "Call_GEX") for r in range(len(bs_rows))]
    putv = [col_d(r, "Put_GEX") for r in range(len(bs_rows))]
    net_gex, call_gex = np_sum(netv), np_sum(callv)
    call_share = div(call_gex, call_gex - np_sum(putv)) if call_gex else 0.0
    n = b.size()
    gain_5 = div(b.c[n - 1], b.c[n - 6]) - 1 if n > 6 else 0
    checks = [("Calls dominate (call volume >= 2x puts)", call_vol >= 2 * max(put_vol, 1.0)),
              ("Short dated OTM calls >= 50%% of call volume (<= %d days)" % s.near_days,
               call_vol > 0 and div(near_otm, call_vol) >= 0.5),
              ("Unusual call volume >= 25% of call volume", call_vol > 0 and div(unusual_calls, call_vol) >= 0.25),
              ("Call wall within 10% above price", call_wall == call_wall and call_wall <= price * 1.10),
              ("Price moving up (bullish trend or 5 bar gain)", trend == "Bullish" or gain_5 > 0)]
    score = sum(1 for _, ok in checks if ok)
    passed = "; ".join(name for name, ok in checks if ok)
    out["Gamma_Squeeze_Score"] = score
    out["Gamma_Squeeze_Risk"] = "High" if score >= 4 else "Moderate" if score == 3 else "Low"
    out["Gamma_Checks_Passed"] = passed
    out["Call_Wall"] = call_wall
    out["Put_Wall"] = put_wall
    out["Net_GEX"] = py_round(net_gex, 0)
    out["Call_Gamma_Share"] = py_round(call_share, 3)
    out["Gamma_Concentration"] = gamma_concentration(call_share)
    out["Near_OTM_Call_Volume"] = ll(near_otm)
    return out, (bs_cols, bs_rows)


# ---- squeeze.py
def info_num(info, k):
    e = jget(info, k)
    if not isinstance(e, dict):
        return None
    t = py_str(jget(e, "t"))
    v = jget(e, "v")
    if t not in ("int", "float", "int64", "float64") or not isnum(v):
        return None
    return float(v)


def day_of_epoch(secs):
    s = int(math.floor(secs))
    d = s // 86400
    return htime.day_iso(d)


def _truthy(x):
    return x is not None and x != 0


def analyze_short_interest(info, b, a, trend, news_count, news_days):
    shares_short, prior = info_num(info, "sharesShort"), info_num(info, "sharesShortPriorMonth")
    float_shares, avg_volume = info_num(info, "floatShares"), info_num(info, "averageVolume")
    short_pct = info_num(info, "shortPercentOfFloat")
    if short_pct is None and _truthy(shares_short) and _truthy(float_shares):
        short_pct = shares_short / float_shares
    dtc = info_num(info, "shortRatio")
    if dtc is None and _truthy(shares_short) and _truthy(avg_volume):
        dtc = shares_short / avg_volume
    change = shares_short / prior - 1 if _truthy(shares_short) and _truthy(prior) else None
    as_of = ""
    e = jget(info, "dateShortInterest")
    v = jget(e, "v")
    t = py_str(jget(e, "t"))
    if isnum(v) and t in ("int", "float"):
        as_of = day_of_epoch(float(v))
    if short_pct is None:
        return {"Short_Squeeze_Score": NAN, "Short_Squeeze_Risk": "Unavailable", "Short_Interest_Pattern": "Unavailable"}
    n = b.size()
    L = n - 1
    prior_high = NAN
    vols = []
    i = n - 21 if n >= 21 else 0
    while i + 1 < n:
        if b.h[i] == b.h[i] and (prior_high != prior_high or b.h[i] > prior_high):
            prior_high = b.h[i]
        vols.append(b.v[i])
        i += 1
    avg20 = NAN if not vols else np_mean(vols)
    volume_ratio = div(b.v[L], avg20) if (avg20 == avg20 and avg20 != 0) else NAN
    checks = [("Short interest >= 15% of float", short_pct >= 0.15),
              ("Short interest >= 25% of float", short_pct >= 0.25),
              ("Days to cover >= 5", dtc is not None and dtc >= 5),
              ("Price breakout (above 20 bar high or new uptrend)",
               b.c[L] > prior_high or (trend == "Bullish" and a.trend_age[L] <= 5)),
              ("Volume spike (>= 1.5x 20 bar average)", volume_ratio == volume_ratio and volume_ratio >= 1.5),
              ("News catalyst in the last %d days" % news_days, news_count > 0)]
    score = sum(1 for _, ok in checks if ok)
    passed = "; ".join(name for name, ok in checks if ok)
    if change is None:
        pattern = "No prior month data"
    elif change >= 0.05:
        pattern = ("Rising into uptrend (squeeze fuel)" if trend == "Bullish" else
                   "Rising (confirms downtrend)" if trend == "Bearish" else "Rising")
    elif change <= -0.05:
        pattern = ("Falling (short covering confirms uptrend)" if trend == "Bullish" else
                   "Falling (shorts taking profit)" if trend == "Bearish" else "Falling")
    else:
        pattern = "Stable"
    return {"Short_Squeeze_Score": score, "Short_Squeeze_Risk": "High" if score >= 5 else "Moderate" if score >= 3 else "Low",
            "Short_Checks_Passed": passed, "Shares_Short": shares_short, "Shares_Short_Prior_Month": prior,
            "Short_Interest_Change": py_round(change, 4) if change is not None else NAN,
            "Short_Interest_Pattern": pattern, "Short_Percent_Of_Float": py_round(short_pct, 4),
            "Days_To_Cover": py_round(dtc, 2) if _truthy(dtc) else NAN, "Float_Shares": float_shares,
            "Short_Interest_Date": as_of,
            "Volume_Ratio_20": py_round(volume_ratio, 2) if volume_ratio == volume_ratio else NAN,
            "Breakout_Level": prior_high}


def short_confirmation(trend, shortj):
    p = jget(shortj, "Short_Interest_Pattern")
    pattern = p if isinstance(p, str) else "Unavailable"
    if pattern in ("Unavailable", "No prior month data", "Stable"):
        return "Neutral"
    if trend == "Bullish":
        return "Confirms" if pattern.startswith("Falling") or pattern.startswith("Rising into") else "Neutral"
    if trend == "Bearish":
        return "Confirms" if pattern.startswith("Rising") else "Conflicts"
    return "Neutral"


def squeeze_adjust(f, options_action, gamma, shortj):
    action, notes = options_action, []
    gr, sr = py_str(jget(gamma, "Gamma_Squeeze_Risk")), py_str(jget(shortj, "Short_Squeeze_Risk"))
    on = gr == "High" or sr == "High"
    watch = gr == "Moderate" or sr == "Moderate"
    trend = f["Trend"]
    if on and action == "SHORT SELL":
        action = "HOLD"
        notes.append("squeeze risk is high - shorting held back")
    elif on and trend == "Bullish" and action == "SELL":
        action = "HOLD"
        notes.append("squeeze risk is high - hold for the squeeze targets instead of selling early")
    elif on and trend == "Sideways":
        lv = jget(shortj, "Breakout_Level")
        level = float(lv) if isinstance(lv, (int, float)) and not isinstance(lv, bool) else NAN
        notes.append("squeeze risk is high - watch for a break above " + fixed(level, 2) if level == level
                     else "squeeze risk is high - watch for an upside breakout")
    elif on:
        notes.append("squeeze risk is high - expect larger and faster moves than the targets suggest")
    elif watch:
        notes.append("moderate squeeze risk")
    targets = []
    if on or watch:
        close = dget(f, "Close")
        uniq = set()
        for t in (dget(gamma, "Call_Wall"), close + 3 * dget(f, "ATR_14")):
            if t == t and t > close:
                uniq.add(py_round(t, 2))
        targets = sorted(uniq)
    return {"Final_Action": action, "Squeeze_Note": "; ".join(notes),
            "Squeeze_Target_1": targets[0] if targets else NAN, "Squeeze_Target_2": targets[1] if len(targets) > 1 else NAN}


def py_sum_nums(v):
    """CPython sum(): ints exact while every item is an int; then floats with Neumaier, later ints added plainly.
    v: [(value, is_int)] -> (value, is_int)"""
    i, k = 0, 0
    while k < len(v) and v[k][1]:
        i += int(v[k][0])
        k += 1
    if k == len(v):
        return float(i), True
    f, c = float(i), 0.0
    while k < len(v):
        x, is_int = v[k]
        k += 1
        if is_int:
            f += x
            continue
        t = f + x
        if abs(f) >= abs(x):
            c += (f - t) + x
        else:
            c += (x - t) + f
        f = t
    if c != 0.0 and math.isfinite(c):
        f += c
    return f, False


def bullish_score(row):
    def numv(k):
        v = jget(row, k)
        if isinstance(v, bool):
            return 1.0 if v else 0.0
        if isnum(v):
            x = float(v)
            return None if math.isnan(x) else x
        if isinstance(v, str):
            x = parse_float(v)
            if x is not None and not math.isnan(x):
                return float(x)
        return None
    sc = numv("Score")
    score = sc if sc else 0.0
    trend = py_str(jget(row, "Trend"))
    sv = jget(row, "Short_Confirmation")
    sconf = sv if isinstance(sv, str) else "Neutral"
    if sconf == "Confirms":
        short_part = (5.0 if trend == "Bullish" else 0.0 if trend == "Bearish" else 2.5, False)
    elif sconf == "Conflicts":
        short_part = (5.0 if trend == "Bearish" else 0.0, False)
    else:
        short_part = (2.5, False)
    gamma, shortv = numv("Gamma_Squeeze_Score"), numv("Short_Squeeze_Score")
    ob = py_str(jget(row, "Options_Bias"))
    parts = [("Score_Votes", (45 * (score + 7) / 14, False)),
             ("Score_Trend", (15.0, True) if trend == "Bullish" else (7.5, False) if trend == "Sideways" else (0.0, True)),
             ("Score_Options", (15.0, True) if ob == "Bullish" else (0.0, True) if ob == "Bearish" else (7.5, False)),
             ("Score_Gamma", (10 * gamma / 5, False) if gamma is not None else (5.0, True)),
             ("Score_Short", (10 * shortv / 6, False) if shortv is not None else (5.0, True)),
             ("Score_Short_Pattern", short_part)]
    vals, partsj = [], {}
    for name, (v, is_int) in parts:
        r = (v, True) if is_int else (py_round(v, 1), False)
        partsj[name] = int(r[0]) if r[1] else r[0]
        vals.append(r)
    total, is_int = py_sum_nums(vals)
    out = {"Bullish_Score": int(total) if is_int else py_round(total, 1)}
    out.update(partsj)
    return out


LEAD_COLUMNS = (
    "Ticker", "Report", "Bullish_Score", "Final_Action", "Trend", "Close", "As_Of", "Generated", "Buy_Target_1",
    "Buy_Target_2", "Buy_Target_3", "Sell_Target_1", "Sell_Target_2", "Sell_Target_3", "Stop", "Squeeze_Target_1",
    "Squeeze_Target_2", "Trend_Age_Bars", "Expected_Remaining_Bars", "Expected_End", "Prob_Continue",
    "Projected_Price_At_End", "Technical_Action", "Options_Action", "Reason", "Options_Note", "Squeeze_Note")


def order_columns(row):
    out = {k: row[k] for k in LEAD_COLUMNS if k in row}
    for k, v in row.items():
        if k not in out:
            out[k] = v
    return out


def bars_frame(b, a):
    """pipeline.bars_frame"""
    cols = [("Date", OBJ), ("Time", OBJ), ("Timezone", OBJ)] + [(c, FLT) for c in ("Open", "High", "Low", "Close")]
    cols.append(("Volume", INT if b.v_int else FLT))
    cols += [(c, FLT) for c in ("SMA_50", "SMA_200", "EMA_9", "EMA_20", "VWAP", "PSAR")]
    cols.append(("SAR_Trend", INT))
    cols += [(c, FLT) for c in ("MACD", "MACD_Signal", "MACD_Hist", "RSI_14", "ADX_14", "Plus_DI", "Minus_DI", "ATR_14")]
    cols += [(c, INT) for c in ("Vote_SAR", "Vote_MACD", "Vote_SMA", "Vote_EMA", "Vote_VWAP", "Vote_RSI", "Vote_DI", "Score")]
    cols += [("Raw_Trend", OBJ), ("Trend", OBJ), ("Trend_Change", BOOL), ("Trend_Age", INT), ("Action", OBJ)]
    f = Frame([c for c, _ in cols], [k for _, k in cols])

    def R(x):
        return np_round(x, 4)
    for i in range(b.size()):
        f.rows.append({
            "Date": b.index[i][:10], "Time": b.index[i][11:19], "Timezone": b.tz, "Open": R(b.o[i]), "High": R(b.h[i]),
            "Low": R(b.l[i]), "Close": R(b.c[i]), "Volume": ll(b.v[i]) if b.v_int else R(b.v[i]),
            "SMA_50": R(a.sma50[i]), "SMA_200": R(a.sma200[i]), "EMA_9": R(a.ema9[i]), "EMA_20": R(a.ema20[i]),
            "VWAP": R(a.vwap[i]), "PSAR": R(a.psar[i]), "SAR_Trend": a.sar_trend[i], "MACD": R(a.macd[i]),
            "MACD_Signal": R(a.macd_signal[i]), "MACD_Hist": R(a.macd_hist[i]), "RSI_14": R(a.rsi[i]),
            "ADX_14": R(a.adx[i]), "Plus_DI": R(a.plus_di[i]), "Minus_DI": R(a.minus_di[i]), "ATR_14": R(a.atr[i]),
            "Vote_SAR": a.vote_sar[i], "Vote_MACD": a.vote_macd[i], "Vote_SMA": a.vote_sma[i], "Vote_EMA": a.vote_ema[i],
            "Vote_VWAP": a.vote_vwap[i], "Vote_RSI": a.vote_rsi[i], "Vote_DI": a.vote_di[i], "Score": a.score[i],
            "Raw_Trend": a.raw_trend[i], "Trend": a.trend[i], "Trend_Change": bool(a.trend_change[i]),
            "Trend_Age": a.trend_age[i], "Action": a.action[i]})
    return f


def contracts_frame(c):
    """the contracts as their CSV frame (pandas dtypes; a datetime column as its text)"""
    f = Frame(c.cols)
    for d in c.dtypes:
        f.kind.append(INT if is_int_dtype(d) else FLT if is_float_dtype(d) else BOOL if d == "bool"
                      else DT if d.startswith("datetime64") else OBJ)
    for r in c.rows:
        o = {}
        for i, col in enumerate(f.cols):
            v = r[i]
            if v is None and f.kind[i] in (FLT, OBJ):
                v = NAN
            if f.kind[i] == FLT and isnum(v):
                v = float(v)
            o[col] = v
        f.rows.append(o)
    return f


def _parts(p):
    if p.startswith("/"):
        return ["/"] + [x for x in p.split("/") if x]
    return [x for x in p.split("/") if x]


def is_public(p):
    parts = _parts(p)
    if "archive" in parts or "proc" in parts:
        return False
    for i, x in enumerate(parts):
        if x == "var" and not (i == 1 and parts[0] == "/"):
            return False
    return True


def public_frame(fin):
    """storage.public_frame"""
    f = Frame()
    for i, c in enumerate(fin.cols):
        if not pcsv.public_banned(c):
            f.cols.append(c)
            f.kind.append(fin.kind[i])
    has_type = f.has("Type")
    for r in fin.rows:
        if has_type:
            t = jget(r, "Type")
            if lower("nan" if missing(t) else py_str(t)).startswith("news"):
                continue
        o = {}
        for i, c in enumerate(f.cols):
            v = jget(r, c)
            if f.kind[i] == OBJ and isinstance(v, str):
                v = pcsv.public_cell(v)
            o[c] = v
        f.rows.append(o)
    return f


def write_csv(f, path):
    """the frame written as the atomic CSV writer writes it (the public frame for a public path)"""
    return write_file(path, to_csv(public_frame(f) if is_public(path) else f))


def gamma_concentration(call_share):
    """A238: the gamma concentration wording from the call share of the gamma exposure, call / (call - put) (Put_GEX
    is negative): "Call heavy" at >= 0.6, "Put heavy" at <= 0.4, else "Balanced". The analysis (Gamma_Concentration)
    and the gamma charts' headers both use it."""
    return "Call heavy" if call_share >= 0.6 else "Put heavy" if call_share <= 0.4 else "Balanced"


def future_bar_index(index, bars, interval, intraday):
    """the bar times after the last bar (the forecast's and the trend chart's future axis)"""
    return future_index(index, bars, interval, intraday)


def is_public_path(p):
    """storage.is_public: no archive / proc / var part"""
    return is_public(p)


def calculate(b, st):
    adx_threshold, score_threshold = st.adx_threshold, st.score_threshold
    confirm_bars, fresh_bars = st.confirm_bars, st.fresh_bars
    intraday = st.intraday()
    n = b.size()
    a = Analysis()
    a.sma50 = roll_mean(b.c, 50)
    a.sma200 = roll_mean(b.c, 200)
    a.ema9 = ewm_span(b.c, 9)
    a.ema20 = ewm_span(b.c, 20)
    tpv, vol = [NAN] * n, [NAN] * n
    for i in range(n):
        tp = (b.h[i] + b.l[i] + b.c[i]) / 3
        vol[i] = NAN if b.v[i] == 0 else b.v[i]
        tpv[i] = tp * vol[i]
    a.vwap = [NAN] * n
    if intraday:
        sn = cn = sd = cd = 0.0
        session = None
        for i in range(n):
            day = b.index[i][:10]
            if day != session:
                session = day
                sn = cn = sd = cd = 0.0
            xn = xd = NAN
            if tpv[i] == tpv[i]:
                y = tpv[i] - cn
                t = sn + y
                cn = t - sn - y
                sn = t
                xn = t
            if vol[i] == vol[i]:
                y = vol[i] - cd
                t = sd + y
                cd = t - sd - y
                sd = t
                xd = t
            a.vwap[i] = div(xn, xd)
    else:
        num_, den = roll_sum(tpv, 20, 1), roll_sum(vol, 20, 1)
        a.vwap = [div(num_[i], den[i]) for i in range(n)]
        for i in range(min(19, n)):
            a.vwap[i] = NAN
    fast, slow = ewm_span(b.c, 12), ewm_span(b.c, 26)
    a.macd = [fast[i] - slow[i] for i in range(n)]
    a.macd_signal = ewm_span(a.macd, 9)
    a.macd_hist = [a.macd[i] - a.macd_signal[i] for i in range(n)]
    gain, loss = [NAN] * n, [NAN] * n
    for i in range(1, n):
        d = b.c[i] - b.c[i - 1]
        gain[i] = d if d != d else (0.0 if d < 0 else d)
        nd = -(0.0 if d > 0 else d)
        loss[i] = d if d != d else nd
    ag, al = ewm_alpha(gain, 1.0 / 14), ewm_alpha(loss, 1.0 / 14)
    a.rsi = [NAN] * n
    for i in range(n):
        den2 = NAN if al[i] == 0 else al[i]
        rs = div(ag[i], den2)
        v = 100 - div(100, 1 + rs)
        a.rsi[i] = v if al[i] != 0 else 100.0
    pdm, mdm, tr = [0.0] * n, [0.0] * n, [NAN] * n
    for i in range(n):
        up = b.h[i] - b.h[i - 1] if i else NAN
        down = -(b.l[i] - b.l[i - 1]) if i else NAN
        pdm[i] = up if (up > down and up > 0) else 0.0
        mdm[i] = down if (down > up and down > 0) else 0.0
        hl = b.h[i] - b.l[i]
        if i == 0:
            tr[i] = hl
        else:
            pc = b.c[i - 1]
            m = NAN
            for x in (hl, abs(b.h[i] - pc), abs(b.l[i] - pc)):
                if x == x and (m != m or x > m):
                    m = x
            tr[i] = m
    a.atr = ewm_alpha(tr, 1.0 / 14)
    ps, ms = ewm_alpha(pdm, 1.0 / 14), ewm_alpha(mdm, 1.0 / 14)
    a.plus_di, a.minus_di = [NAN] * n, [NAN] * n
    for i in range(n):
        safe = NAN if a.atr[i] == 0 else a.atr[i]
        a.plus_di[i] = div(100 * ps[i], safe)
        a.minus_di[i] = div(100 * ms[i], safe)
    dx = [NAN] * n
    for i in range(n):
        s = a.plus_di[i] + a.minus_di[i]
        if s == 0:
            s = NAN
        dx[i] = div(100 * abs(a.plus_di[i] - a.minus_di[i]), s)
    a.adx = ewm_alpha(dx, 1.0 / 14)
    a.psar, a.sar_trend = [NAN] * n, [0] * n
    if n:
        trend = 1 if (n > 1 and b.c[1] >= b.c[0]) else -1
        sar = b.l[0] if trend == 1 else b.h[0]
        ep = b.h[0] if trend == 1 else b.l[0]
        af = 0.02
        a.psar[0], a.sar_trend[0] = sar, trend
        for i in range(1, n):
            sar = sar + af * (ep - sar)
            if trend == 1:
                sar = min(sar, b.l[i - 1], b.l[i - 2] if i >= 2 else b.l[i - 1])
                if b.l[i] < sar:
                    trend, sar, ep, af = -1, ep, b.l[i], 0.02
                elif b.h[i] > ep:
                    ep = b.h[i]
                    af = min(af + 0.02, 0.2)
            else:
                sar = max(sar, b.h[i - 1], b.h[i - 2] if i >= 2 else b.h[i - 1])
                if b.h[i] > sar:
                    trend, sar, ep, af = 1, ep, b.h[i], 0.02
                elif b.l[i] < ep:
                    ep = b.l[i]
                    af = min(af + 0.02, 0.2)
            a.psar[i], a.sar_trend[i] = sar, trend
    for col, k in ((a.ema20, 19), (a.macd, 33), (a.macd_signal, 33), (a.macd_hist, 33), (a.rsi, 13), (a.atr, 13),
                   (a.adx, 27), (a.plus_di, 27), (a.minus_di, 27)):
        for i in range(min(k, n)):
            col[i] = NAN

    def vote(x, y):
        d = x - y
        if d != d:
            return 0
        return 1 if d > 0 else -1 if d < 0 else 0
    a.vote_sar = list(a.sar_trend)
    a.vote_macd, a.vote_sma, a.vote_ema, a.vote_vwap, a.vote_rsi, a.vote_di = [], [], [], [], [], []
    a.score, a.raw_trend = [], []
    for i in range(n):
        a.vote_macd.append(vote(a.macd[i], a.macd_signal[i]))
        a.vote_sma.append(vote(a.sma50[i], a.sma200[i]))
        a.vote_ema.append(vote(a.ema9[i], a.ema20[i]))
        a.vote_vwap.append(vote(b.c[i], a.vwap[i]))
        a.vote_rsi.append(vote(a.rsi[i], 50))
        a.vote_di.append(vote(a.plus_di[i], a.minus_di[i]))
        a.score.append(a.vote_sar[i] + a.vote_macd[i] + a.vote_sma[i] + a.vote_ema[i] + a.vote_vwap[i] + a.vote_rsi[i] +
                       a.vote_di[i])
        t = "Bullish" if a.score[i] >= score_threshold else "Bearish" if a.score[i] <= -score_threshold else "Sideways"
        if a.adx[i] < adx_threshold:
            t = "Sideways"
        if a.adx[i] != a.adx[i]:
            t = "Warmup"
        a.raw_trend.append(t)
    a.trend = []
    for i in range(n):
        label = a.raw_trend[i]
        s = i + 1 - confirm_bars if i + 1 >= confirm_bars else 0
        same = all(a.raw_trend[k] == a.raw_trend[s] for k in range(s, i + 1))
        ln = i - s + 1
        if not a.trend or label == "Warmup" or (ln == confirm_bars and same):
            a.trend.append(label)
        elif a.trend[-1] == "Warmup":
            a.trend.append("Sideways")
        else:
            a.trend.append(a.trend[-1])
    a.trend_change = [(i == 0 or a.trend[i] != a.trend[i - 1]) and a.trend[i] != "Warmup" for i in range(n)]
    a.trend_age = []
    for i in range(n):
        a.trend_age.append(a.trend_age[i - 1] + 1 if i and a.trend[i] == a.trend[i - 1] else 1)
    a.action = []
    for i in range(n):
        t = a.trend[i]
        fresh = a.trend_age[i] <= fresh_bars
        a.action.append(("BUY" if fresh else "HOLD") if t == "Bullish" else ("SHORT SELL" if fresh else "SELL")
                        if t == "Bearish" else "HOLD" if t == "Sideways" else "")
    return a


def analyze_ticker(d, s, root, generated, stamp, log):
    """pipeline.analyze_ticker: the analysis and the CSV files under root (the output root)"""
    rep = Report()
    b = d.bars
    if b.size() < s.min_bars:
        rep.error = "only %d bars returned, need at least %d" % (b.size(), s.min_bars)
        return rep
    symbol = d.symbol
    last20 = b.c[len(b.c) - min(20, len(b.c)):]
    slope20 = polyfit_slope(last20)
    price = b.c[-1]
    a = calculate(b, s)
    f, fc_bars = forecast(b, a, s, slope20)
    log("INFO", symbol + ": trend " + f["Trend"] + " for %d bars, technical action " % f["Trend_Age_Bars"] + f["Action"])
    c, atm, expirations = prepare_options(d, s, price)
    options = analyze_options(c, f["Close"], expirations, d.today, s, atm) if not d.options_error else \
        {"Options_Bias": "Unavailable"}
    news = sum(1 for r in d.catalysts.rows if py_str(jget(r, "Type")) == "News")
    confirm = confirm_with_options(f, options)
    gamma, (bs_cols, bs_rows) = analyze_gamma(c, b, f["Trend"], f["Close"], s, d.today)
    shortj = analyze_short_interest(d.info, b, a, f["Trend"], news, s.news_days)
    decision = squeeze_adjust(f, confirm["Options_Action"], gamma, shortj)
    name = ticker_dir_name(symbol)
    row = {"Ticker": symbol, "Report": name + "/" + name + ".html", "Interval": s.interval, "Generated": generated}
    for part in (f, confirm, decision, gamma, shortj, options):
        row.update(part)
    row["Short_Confirmation"] = short_confirmation(f["Trend"], shortj)
    nxt = d.next_earnings
    row["Next_Earnings"] = nxt[:10] if nxt else ""
    end = py_str(f["Expected_End"])
    row["Earnings_In_Window"] = bool(nxt) and bool(end) and nxt <= end + " 00:00:00"
    row["Catalyst_Count"] = len(d.catalysts.rows)
    row["Latest_Catalyst"] = py_str(jget(d.catalysts.rows[-1], "Detail")) if d.catalysts.rows else ""
    row.update(bullish_score(row))
    row = order_columns(row)
    os.makedirs(ticker_dir(root, symbol), exist_ok=True)

    def put(fr, path):
        if write_csv(fr, path):
            rep.files.append(path)
        else:
            rep.error = "cannot write " + path
    put(bars_frame(b, a), ticker_file(root, symbol, "bars", stamp, "csv"))
    put(round_numbers(frame_of([row]), 4), ticker_file(root, symbol, "summary", stamp, "csv"))
    if not c.empty():
        put(round_numbers(contracts_frame(c), 6), ticker_file(root, symbol, "options", stamp, "csv"))
    if bs_rows:
        g = Frame(bs_cols)
        for i in range(len(bs_cols)):
            v0 = bs_rows[0][i]
            g.kind.append(INT if isinstance(v0, int) and not isinstance(v0, bool) else FLT)
        for r in bs_rows:
            g.rows.append({bs_cols[i]: r[i] for i in range(len(bs_cols))})
        put(round_numbers(g, 4), ticker_file(root, symbol, "gamma_by_strike", stamp, "csv"))
    put(d.catalysts, ticker_file(root, symbol, "catalysts", stamp, "csv"))
    # the charts and the report page (A218: the old OSA tam_run.h analyze_ticker). The engine draws PNG files (cairo);
    # the twin draws the same charts as SVG (chart.py), so the pages name <SYM>_trend_<stamp>.svg where the engine's
    # name .png: every other byte of the pages is the engine's
    from . import render
    trend_png = gamma_png = gamma_public_png = ""
    if s.charts:
        try:
            from . import chart
            ti = chart.TrendInputs()
            ti.symbol, ti.generated, ti.b, ti.a, ti.catalysts, ti.options = symbol, generated, b, a, d.catalysts, options
            ti.interval, ti.intraday, ti.plot_bars = s.interval, s.intraday(), s.plot_bars
            ti.score_threshold, ti.adx_threshold = s.score_threshold, s.adx_threshold
            ti.future_bars = max(fc_bars, 1)
            ti.next_earnings = nxt
            cf = dict(f)
            notes = ""
            for n in (confirm.get("Options_Note"), decision.get("Squeeze_Note")):
                if py_str(n):
                    notes += ("; " if notes else "") + py_str(n)
            cf["Action"] = decision["Final_Action"]
            cf["Reason"] = py_str(f["Reason"]) + ("; " + notes if notes else "")
            ti.f = cf
            pcv = jget(options, "Put_Call_Volume_Ratio")
            if isnum(pcv) and math.isfinite(float(pcv)):
                title = "Options P/C volume " + fixed(float(pcv), 2) + " -> " + py_str(jget(options, "Options_Bias")) + \
                    " (" + py_str(confirm["Options_Confirmation"]) + ")"
            else:
                title = "Options " + py_str(jget(options, "Options_Bias"))
            title += "  |  Gamma squeeze " + py_str(jget(gamma, "Gamma_Squeeze_Risk")) + "  |  Short squeeze " + \
                py_str(jget(shortj, "Short_Squeeze_Risk")) + " (" + py_str(jget(shortj, "Short_Interest_Pattern")) + ")"
            if nxt:
                title += "  |  Earnings " + nxt[:10]
            ti.title_extra = title
            cw = dget(gamma, "Call_Wall")
            extra = [("Call wall", cw, chart.CALL_WALL), ("Put wall", dget(gamma, "Put_Wall"), chart.PUT_WALL),
                     ("Squeeze T1", dget(decision, "Squeeze_Target_1"), chart.SQUEEZE),
                     ("Squeeze T2", dget(decision, "Squeeze_Target_2"), chart.SQUEEZE)]
            ti.levels_extra = [e for e in extra if not (e[0].startswith("Squeeze") and e[1] == cw)]
            tp = ticker_file(root, symbol, "trend", stamp, "svg")
            gp = ticker_file(root, symbol, "gamma", stamp, "svg")
            by_strike = Frame(bs_cols)
            by_strike.rows = [{bs_cols[i]: r[i] for i in range(len(bs_cols))} for r in bs_rows]
            if chart.plot_trend_chart(ti, tp):
                trend_png = os.path.basename(tp)
                rep.files.append(tp)
                if chart.plot_gamma_chart(symbol, by_strike, f["Close"], gamma, shortj, generated, py_str(f["As_Of"]), gp):
                    gamma_png = os.path.basename(gp)
                    rep.files.append(gp)
                # A221: the derived-only chart for the public upload (the full one above stays local / private)
                gpp = ticker_file(root, symbol, "gamma_public", stamp, "svg")
                if chart.plot_gamma_public_chart(symbol, by_strike, f["Close"], gamma, shortj, generated,
                                                 py_str(f["As_Of"]), gpp):
                    gamma_public_png = os.path.basename(gpp)
                    rep.files.append(gpp)
            else:
                log("ERROR", "chart failed")
        except Exception as e:   # the engine's catch (std::exception): the page goes on without the charts
            log("ERROR", "chart failed: " + str(e))
    readings = render.latest_readings(b, a)
    frag = render.render_ticker_page(row, readings, d.catalysts, trend_png, gamma_png)
    # A221: the public copy (<SYM>_public.inc.html): no vendor raw number, the derived-only gamma chart
    pub = render.render_ticker_page(row, readings, public_catalysts(d.catalysts), trend_png, gamma_public_png, True)
    page = render.standalone_page(render.ticker_title(row), frag, "../css/" + render.css_file_name(),
                                  render.ticker_description(row))
    tdir = ticker_dir(root, symbol)
    for path, txt in ((os.path.join(tdir, name + ".inc.html"), frag), (os.path.join(tdir, name + "_public.inc.html"), pub),
                      (ticker_file(root, symbol, "report", stamp, "html"), page), (latest_page(root, symbol), page)):
        if render.write_page(path, txt, log):
            rep.files.append(path)
        else:
            rep.error = "cannot write " + path
    prune_runs(ticker_dir(root, symbol), s.keep_runs)
    rep.row = row
    return rep


def _score(r):
    v = jget(r, "Bullish_Score")
    if isnum(v) and not math.isnan(float(v)):
        return float(v)
    return None


def write_stylesheet(root):
    """the stylesheet the pages link (all_stocks/css/osa_trend.css), written at the start of a run as old_osa does:
    the page text is render.py's (stylesheet_text, css_file_name)"""
    from . import render   # pages and charts (A218): wired with render.py / chart.py
    return write_file(os.path.join(root, "all_stocks", "css", render.css_file_name()), render.stylesheet_text())


_VENDOR_COLUMNS = ("Shares_Short", "Shares_Short_Prior_Month", "Short_Percent_Of_Float", "Days_To_Cover", "Float_Shares",
                   "Short_Interest_Date", "Call_Open_Interest", "Put_Open_Interest", "Put_Call_OI_Ratio")


def summary_vendor_columns():
    """A224: the columns of all_stocks_summary.csv that are the vendor's values as received (short interest, float,
    open interest and its ratio, the short interest report date); never in the public copy"""
    return list(_VENDOR_COLUMNS)


def public_vendor_check(check):
    """a passed check that names the vendor's numbers (short % of float, days to cover, open interest): left out of
    the public copies (tam_render.cpp vendor_check)"""
    t = lower(check)
    return "float" in t or "days to cover" in t or "open interest" in t


_CALENDAR = re.compile(r"(next earnings|earnings|ex-dividend)\b", re.I | re.A)


def summary_public_frame(fin):
    """A224: all_stocks_summary_public.csv, the copy the web host gets: without summary_vendor_columns(), the
    passed-check lists without a check that names short % of float, days to cover or open interest, Latest_Catalyst
    only when a calendar fact (next earnings, earnings, ex-dividend; else empty). Every other column is kept, values
    unchanged"""
    f = Frame()
    for i, c in enumerate(fin.cols):
        if c not in _VENDOR_COLUMNS:
            f.cols.append(c)
            f.kind.append(fin.kind[i])
    for r in fin.rows:
        o = {}
        for c in f.cols:
            v = jget(r, c)
            if c in ("Gamma_Checks_Passed", "Short_Checks_Passed") and isinstance(v, str):
                v = "; ".join(p for p in v.split("; ") if p and not public_vendor_check(p))
            elif c == "Latest_Catalyst" and isinstance(v, str) and not _CALENDAR.match(v):
                v = ""
            o[c] = v
        f.rows.append(o)
    return f


def write_summary(root, rows, stamp, generated, keep_runs, replace, log):
    """pipeline.write_summary: this run's CSV (most bullish first), the merged all_stocks_summary.csv, its public copy
    all_stocks_summary_public.csv (A224) and its page (all_stocks_summary.inc.html, .html; A218); the files written"""
    files = []
    d = os.path.join(root, "all_stocks", "summary_reports")
    os.makedirs(d, exist_ok=True)

    def cmp(x, y):
        a, b = _score(x), _score(y)

        def less(p, q):
            if p is None or q is None:
                return p is not None and q is None
            return p > q
        return -1 if less(a, b) else 1 if less(b, a) else 0
    srt = sorted(rows, key=functools.cmp_to_key(cmp))
    run = os.path.join(d, "all_stocks_summary_" + stamp + ".csv")
    if write_csv(round_numbers(frame_of(srt), 4), run):
        files.append(run)
    merged = merge_summary(root, rows, replace, lambda m: log("WARNING", m))
    csv = os.path.join(d, "all_stocks_summary.csv")
    if write_csv(round_numbers(merged, 4), csv):
        files.append(csv)
    # A224: the web host's copy, without the vendor's values as received
    pub = os.path.join(d, "all_stocks_summary_public.csv")
    if write_csv(summary_public_frame(round_numbers(merged, 4)), pub):
        files.append(pub)
    # the page (A218): render_table_page of the merged rows, unrounded, as the old OSA renders them
    from . import render
    frag = render.render_table_page(merged, generated, render.summary_title(), render.crumbs([("All stocks", "")]))
    inc, html = os.path.join(d, "all_stocks_summary.inc.html"), os.path.join(d, "all_stocks_summary.html")
    if render.write_page(inc, frag, log):
        files.append(inc)
    if render.write_page(html, render.standalone_page(render.summary_title(), frag, "../css/" + render.css_file_name(),
                                                      render.summary_description()), log):
        files.append(html)
    prune_runs(d, keep_runs)
    return files


# ---- A234: OSA's own implied volatility (Black-Scholes, European, q = 0)
IV_MIN, IV_MAX = 0.01, 5.0   # the engine's kIvMin, kIvMax


def _norm_cdf(x):
    return 0.5 * math.erfc(-x / math.sqrt(2.0))


def bs_price(spot, strike, years, iv, rate, call):
    """A234: the Black-Scholes price of a European call / put (no dividend; spot, strike, years, volatility and the
    rate Settings.rate as bs_gamma takes them); NaN on an input that is not positive"""
    if not (spot > 0) or not (strike > 0) or not (years > 0) or not (iv > 0) or not math.isfinite(rate):
        return NAN
    sq = iv * math.sqrt(years)
    d1 = div(clog(div(spot, strike)) + (rate + iv * iv / 2) * years, sq)
    d2 = d1 - sq
    disc = strike * _cexp(-rate * years)
    return spot * _norm_cdf(d1) - disc * _norm_cdf(d2) if call else disc * _norm_cdf(-d2) - spot * _norm_cdf(-d1)


def _cexp(x):
    """std::exp: inf past the double range (Python's math.exp raises)"""
    try:
        return math.exp(x)
    except OverflowError:
        return INF


def implied_vol(price, spot, strike, years, rate, call):
    """A234: the implied volatility OSA computes when the vendor gives none: the volatility in [IV_MIN, IV_MAX] whose
    bs_price is price, by bisection (the price rises with the volatility); NaN when there is none (a price under the
    IV_MIN price, e.g. under the intrinsic value, or over the IV_MAX price) or an input is not positive"""
    if not (price > 0) or not math.isfinite(price):
        return NAN
    lo, hi = IV_MIN, IV_MAX
    plo, phi = bs_price(spot, strike, years, lo, rate, call), bs_price(spot, strike, years, hi, rate, call)
    if not math.isfinite(plo) or not math.isfinite(phi) or price < plo or price > phi:
        return NAN
    i = 0
    while i < 200 and hi - lo > 1e-10:
        mid = (lo + hi) / 2
        if bs_price(spot, strike, years, mid, rate, call) < price:
            lo = mid
        else:
            hi = mid
        i += 1
    return (lo + hi) / 2


def option_years(today, expiration):
    """A234: the years to an expiration as the gamma counts them: whole days from today / 365, at least 1 / 365"""
    days = max(float(day_num(expiration) - day_num(today)), 0.0)
    return max(days / 365, 1.0 / 365)
