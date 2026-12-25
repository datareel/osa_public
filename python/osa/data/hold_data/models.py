# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The TAM swing model and the FAM long hold model: the daily bar analysis of a stock (its row: score, rating,
reasons, the facts the pages show), the plan levels, the sell warnings. Each model's rule numbers are a typed
parameter table (HoldParams): a core's params file sets any of them; an unknown name, a value that is not a number or
one out of its range refuses the file.

Numbers keep Python's types (an int stays an int in the JSON), so the rows and plans come out as the stock project
writes them."""
import math
from fractions import Fraction

from osa.data.hold_data import htime as ht
from osa.data.hold_data.html import big, esc, hpct
from osa.data.hold_data.ind import ewm, ewm_span, indicators, np_mean, roll_mean, smax, smin
from osa.data.hold_data.plan import Levels, Warning_, any_hit
from osa.data.hold_data.pool import PoolSettings, stock_pool
from osa.data.hold_data.pyfmt import (csv_rows, fixed, gfmt, jget, num, pctf, py_loads, py_repr, py_str, read_file,
                                       sv, truthy)

NAN = float("nan")


class DailyBars:
    """closed daily bars, oldest first"""

    def __init__(self):
        self.day, self.o, self.h, self.l, self.c, self.v = [], [], [], [], [], []

    def size(self):
        return len(self.c)


class DataError(Exception):
    pass


def _div(a, b):
    """a / b as IEEE doubles divide (no exception on a zero)"""
    if b == 0:
        if a != a or a == 0:
            return NAN
        neg = (a < 0) != (math.copysign(1.0, b) < 0)
        return -math.inf if neg else math.inf
    return a / b


# ---- the parameters of a model: name, built-in value, range, integer or not
TAM_PARAMS = [
    ("pool", 150, 1, 2000, True), ("min_price", 0.0, 0, 100000, False), ("min_market_cap", 2e9, 0, 1e14, False),
    ("min_dollar_volume", 20e6, 0, 1e13, False), ("history_days", 600, 250, 4000, True),
    ("min_bars", 220, 210, 3000, True), ("top", 10, 1, 100, True), ("min_score", 55.0, 0, 100, False),
    ("buy_days", 3, 1, 60, True), ("pullback_days", 7, 1, 60, True), ("max_hold_days", 126, 5, 2000, True),
    ("max_stop_pct", 0.25, 0.01, 0.9, False), ("earnings_days", 5, 0, 60, True), ("cooldown_days", 3, 0, 365, True),
    ("keep_runs", 60, 1, 1000, True), ("hot_rsi", 80, 1, 100, False), ("hot_ext_atr", 3.5, 0, 50, False),
    ("buy_max_ext_atr", 1.0, -10, 50, False), ("entry_max_ext_atr", 0.75, -10, 50, False),
    ("entry_low_ema_atr", 0.5, 0, 50, False), ("entry_low_atr", 1.25, 0, 50, False),
    ("entry_low_fallback_atr", 0.75, 0, 50, False), ("add1_atr", 1.75, 0, 50, False), ("add2_atr", 3.0, 0, 50, False),
    ("add_gap_atr", 1.0, 0, 50, False), ("stop_under_add2_atr", 1.0, 0, 50, False), ("sell1_atr", 2.0, 0, 100, False),
    ("sell2_atr", 4.0, 0, 100, False), ("sell3_atr", 7.0, 0, 100, False),
    ("sell1_part", 0.3333333333333333, 0, 1, False), ("sell2_part", 0.5, 0, 1, False),
    ("speed_min", 0.15, 0.001, 10, False), ("speed_max", 0.6, 0.001, 10, False), ("entry_weight", 0.5, 0, 1, False),
    ("add_weight", 0.25, 0, 1, False), ("warn_rsi_hot", 80, 1, 100, False), ("warn_blowoff_ext_atr", 4.0, 0, 50, False)]

FAM_PARAMS = [
    ("pool", 120, 1, 2000, True), ("min_price", 0.0, 0, 100000, False), ("min_market_cap", 10e9, 0, 1e14, False),
    ("min_dollar_volume", 10e6, 0, 1e13, False), ("history_days", 1900, 300, 8000, True),
    ("min_bars", 300, 210, 6000, True), ("top", 10, 1, 100, True), ("min_score", 60.0, 0, 100, False),
    ("buy_days", 10, 1, 250, True), ("accumulate_days", 40, 1, 500, True), ("max_hold_days", 1260, 100, 5000, True),
    ("review_days", 63, 1, 1000, True), ("cooldown_days", 14, 0, 365, True), ("keep_runs", 60, 1, 1000, True),
    ("fund_max_age_hours", 72.0, 1, 10000, False), ("buy_zone_low", 0.93, 0.1, 1, False),
    ("accumulate_entry_sma200", 1.1, 0.1, 5, False), ("accumulate_low_sma200", 0.97, 0.1, 5, False),
    ("accumulate_low_entry", 0.95, 0.1, 1, False), ("add1_entry", 0.88, 0.1, 1, False),
    ("add2_add1", 0.88, 0.1, 1, False), ("add2_entry", 0.76, 0.1, 1, False), ("stop_add2", 0.85, 0.1, 1, False),
    ("sell1_min", 1.2, 1, 20, False), ("sell1_max", 1.6, 1, 20, False), ("sell2_sell1", 1.3, 1, 20, False),
    ("sell2_min", 1.8, 1, 20, False), ("sell3_sell2", 1.35, 1, 20, False), ("sell3_min", 2.5, 1, 50, False),
    ("pace_min", 0.08, 0.001, 5, False), ("pace_max", 0.4, 0.001, 5, False), ("entry_weight", 0.5, 0, 1, False),
    ("add_weight", 0.25, 0, 1, False), ("sell1_part", 0.25, 0, 1, False),
    ("sell2_part", 0.3333333333333333, 0, 1, False), ("sell3_part", 0.5, 0, 1, False),
    ("warn_stretched_trim", 1.45, 0, 20, False), ("warn_stretched_sell", 1.8, 0, 20, False),
    ("warn_weekly_rsi", 85, 1, 100, False), ("warn_fund_floor", 40, 0, 100, False),
    ("warn_fund_drop_watch", 15, 0, 100, False), ("warn_fund_drop_trim", 25, 0, 100, False)]


def _llround(x):
    return int(math.floor(x + 0.5)) if x >= 0 else -int(math.floor(-x + 0.5))


class HoldParams:
    def __init__(self):
        self.values = {}
        self.file = ""   # the file read ("" none)

    def get(self, k):
        if k not in self.values:
            raise KeyError("no parameter " + k)
        return self.values[k]

    def geti(self, k):
        return _llround(self.get(k))

    @staticmethod
    def defaults(fields):
        p = HoldParams()
        for f in fields:
            p.values[f[0]] = float(f[1])
        return p

    @staticmethod
    def load(fields, path):
        """(params, ""), or (None, why). The built-in values, then the file's ({"params": {...}} or the names at the
        top level; "_" keys skipped). An empty path or a missing file gives the built-in values."""
        out = HoldParams.defaults(fields)
        text = read_file(path) if path else None
        if text is None:
            return out, ""
        try:
            doc = py_loads(text)
        except ValueError as e:
            return None, path + ": not JSON (" + str(e) + ")"
        if isinstance(doc, dict) and isinstance(doc.get("params"), dict):
            doc = doc["params"]
        if not isinstance(doc, dict):
            return None, path + ": not a JSON object"
        byname = {f[0]: f for f in fields}
        for k, v in doc.items():
            if k.startswith("_"):
                continue
            f = byname.get(k)
            if f is None:
                return None, path + ": unknown parameter " + k
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
                return None, path + ": parameter " + k + " is not a number"
            v = float(v)
            if v < f[2] or v > f[3]:
                return None, ("%s: parameter %s = %s is out of its range %s to %s" %
                              (path, k, py_repr(v), py_repr(f[2]), py_repr(f[3])))
            if f[4] and v != math.floor(v):
                return None, path + ": parameter " + k + " must be a whole number"
            out.values[k] = v
        out.file = path
        return out, ""


class ModelInputs:
    def __init__(self):
        self.osa_root = ""     # the stock project's data root (read only): tables, earnings summary, fundamentals
        self.seed_file = ""    # the seed pool list
        self.now = 0
        self.log = lambda level, text: None


def _ret_n(c, days):
    if len(c) <= days:
        return NAN
    return _div(c[-1], c[-1 - days]) - 1


def _clampd(x, lo, hi):
    return max(lo, min(hi, x))


def _fnum0(v):
    x = num(v)
    if x is not None:
        return x
    return NAN


def _lower(s):
    return "".join(chr(ord(c) + 32) if "A" <= c <= "Z" else c for c in s)


def _clamp01(x):
    return max(0, min(1, x))


def _pool_snaps(inp, ps, ctx):
    rows, source = stock_pool(inp.osa_root + "/var/stock_market_data", inp.seed_file, ps, inp.now / 1e6, inp.log)
    ctx["pool_source"] = source
    out = []
    for r in rows:
        out.append((r.ticker, {"Pool_Rank": int(r.rank), "Dollar_Volume": float(r.dollar_volume), "Market_Cap": float(r.market_cap),
                               "Name": r.company, "Sector": r.sector}))
    return out


def weekly_bars(d, now):
    """W-FRI weekly closes, labelled with the week's last trading day; a week still forming is left out."""
    day, close = [], []
    if not d.size():
        return day, close

    def friday_of(x):
        return x + ((4 - ht.weekday_mon0(x)) % 7 + 7) % 7
    cur = None
    for i in range(d.size()):
        f = friday_of(d.day[i])
        if f != cur:
            day.append(d.day[i])
            close.append(d.c[i])
            cur = f
        else:
            day[-1] = max(day[-1], d.day[i])
            close[-1] = d.c[i]
    last_day, friday = day[-1], friday_of(d.day[-1])
    final_ = friday if ht.is_trading_day(friday) else ht.next_trading_day(friday, -1)
    done = ht.close_at(final_) <= now
    if not (done and last_day >= final_):
        day.pop()
        close.pop()
    return day, close


def _ld(q):
    """q rounded to an x87 long double (64 bit significand, halves to even)"""
    if q == 0:
        return Fraction(0)
    neg = q < 0
    a = -q if neg else q
    e = a.numerator.bit_length() - a.denominator.bit_length()
    if a < Fraction(2) ** e:
        e -= 1
    m = round(a * Fraction(2) ** (63 - e))
    r = m * Fraction(2) ** (e - 63)
    return -r if neg else r


def trend_cagr(close, bars=756):
    """The yearly trend of a log-linear fit of the last `bars` closes (sums in long double, as the engine)."""
    s = len(close) - bars if len(close) > bars else 0
    c = [x for x in close[s:] if x > 0]
    if len(c) < 120:
        return NAN
    n = Fraction(len(c))
    sx = sy = sxx = sxy = Fraction(0)
    for i, v in enumerate(c):
        x = Fraction(i)
        y = Fraction(math.log(v))
        sx = _ld(sx + x)
        sy = _ld(sy + y)
        sxx = _ld(sxx + _ld(x * x))
        sxy = _ld(sxy + _ld(x * y))
    num_ = _ld(_ld(n * sxy) - _ld(sx * sy))
    den = _ld(_ld(n * sxx) - _ld(sx * sx))
    slope = float(_ld(num_ / den))
    return math.exp(slope * 252) - 1


class Model:
    key = product = product_long = title = noun = card_label = description = score_help = watchlist_text = ""
    table_columns = []
    # A224: the table columns that are the vendor's values as received (FAM: market cap, forward P/E). With
    # vendor_free set, the pages are the web host's derived copy: those columns and the card's "cap" fact left out
    vendor_columns = []
    vendor_free = False
    plan_ratings = []
    weekly_stop = False
    news_hot_hours = 24

    def __init__(self):
        self.history_days = 800
        self.min_bars = 200
        self.top = 10
        self.keep_runs = 60
        self.cooldown_days = 3
        self.prm = HoldParams()
        self.inp = ModelInputs()

    def P(self, k):
        return self.prm.get(k)

    def prepare(self, symbols):
        pass

    def weekly(self, d):
        return []

    def rates_plan(self, row):
        return sv(row, "Rating") in self.plan_ratings


# ======================================================================== TAM
class _TamFrame:
    def __init__(self, d):
        self.b = d
        self.ind = indicators(d.h, d.l, d.c)
        self.sma50 = roll_mean(d.c, 50)
        self.sma200 = roll_mean(d.c, 200)
        self.ema21 = ewm_span(d.c, 21)
        self.dv = [d.c[i] * d.v[i] for i in range(d.size())]


def _col3(*a):
    from osa.data.hold_data.html import Col3
    return Col3(*a)


class TamModel(Model):
    key = "tam"
    product = "OSA TAM"
    product_long = "Open Stock Analysis Technical Analysis Model"
    title = "Swing trades"
    noun = "swing trades"
    card_label = "swing"
    description = ("OSA TAM: the best 10 stock swing trades to buy and hold for days, weeks or months, each with an entry, "
                   "average-down levels, sell points with dates and sell warnings.")
    score_help = ("TAM swing score 0-100: trend 30, momentum against SPY 25, setup (pullback or breakout) 25, room to the "
                  "52 week high 20.")
    watchlist_text = ("Swing trade plans (days to months) for every stock of the list: an entry with a buy-by time, "
                      "average-down levels, sell points with dates, a stop and the sell warnings.")
    plan_ratings = ["BUY", "PULLBACK"]
    weekly_stop = False

    def __init__(self):
        Model.__init__(self)
        self.table_columns = [_col3("Product", "Ticker", "ticker"), _col3("Score", "Score", "score"),
                              _col3("Rating", "Rating", "badge"), _col3("Price", "Price", "price"),
                              _col3("Change_30d", "30d", "spct"), _col3("RS_30", "30d vs SPY", "spct"),
                              _col3("RSI_14", "RSI", "dec1"), _col3("ADX_14", "ADX", "dec1"),
                              _col3("ATR_Pct", "ATR / day", "pct"), _col3("Ext_ATR", "ATRs over EMA 21", "dec1"),
                              _col3("Dollar_Volume", "$ volume", "big")]
        self.use_params(HoldParams.defaults(TAM_PARAMS))

    def use_params(self, p):
        self.prm = p
        self.pool = p.geti("pool")
        self.min_price = p.get("min_price")
        self.min_market_cap = p.get("min_market_cap")
        self.min_dollar_volume = p.get("min_dollar_volume")
        self.history_days = p.geti("history_days")
        self.min_bars = p.geti("min_bars")
        self.top = p.geti("top")
        self.min_score = p.get("min_score")
        self.buy_days = p.geti("buy_days")
        self.pullback_days = p.geti("pullback_days")
        self.max_hold_days = p.geti("max_hold_days")
        self.max_stop_pct = p.get("max_stop_pct")
        self.earnings_days = p.geti("earnings_days")
        self.cooldown_days = p.geti("cooldown_days")
        self.keep_runs = p.geti("keep_runs")

    def context(self, daily):
        ctx = {}
        try:
            bars, price = daily("SPY", self.history_days)
            f = _TamFrame(bars)
            L = f.b.size() - 1
            ctx["spy"] = {"close": f.b.c[L], "sma50": f.sma50[L], "sma200": f.sma200[L], "ret30": _ret_n(f.b.c, 30),
                          "ret90": _ret_n(f.b.c, 90), "price": price, "time": ht.iso(ht.close_at(f.b.day[L]))}
        except DataError as e:
            ctx["spy"] = None
            ctx["spy_error"] = str(e)
        earn = {}
        text = read_file(self.inp.osa_root + "/all_stocks/summary_reports/all_stocks_summary.csv")
        if text is not None:
            rows = csv_rows(text)
            if rows:
                ti = ei = -1
                for c, h in enumerate(rows[0]):
                    if h == "Ticker":
                        ti = c
                    if h == "Next_Earnings":
                        ei = c
                if ti >= 0 and ei >= 0:
                    for r in rows[1:]:
                        t = r[ti] if ti < len(r) else ""
                        d = r[ei] if ei < len(r) else ""
                        if not t:
                            t = "nan"
                        ts = ht.parse(d)
                        if ts is None or not d:
                            continue
                        earn[t] = ht.day_iso(ht.et_day(ts))
        ctx["earnings"] = earn
        return ctx

    def universe(self, ctx):
        ps = PoolSettings(self.pool, "dollar_volume", self.min_price, self.min_market_cap, self.min_dollar_volume)
        return _pool_snaps(self.inp, ps, ctx)

    def analyze(self, ticker, daily, price, snap, ctx):
        f = _TamFrame(daily)
        n = f.b.size()
        L, PV = n - 1, n - 2
        c = f.b.c
        close, atr = c[L], f.ind.atr[L]
        if not atr or atr != atr:
            raise DataError("no ATR yet")
        ema21, sma50, sma200 = f.ema21[L], f.sma50[L], f.sma200[L]
        if sma200 != sma200:
            raise DataError("no 200 day average yet")
        spy = jget(ctx, "spy")
        spy_ok = isinstance(spy, dict) and bool(spy)
        r30, r90 = _ret_n(c, 30), _ret_n(c, 90)
        rs30 = _div(1 + r30, 1 + spy["ret30"]) - 1 if spy_ok and r30 == r30 else NAN
        rs90 = _div(1 + r90, 1 + spy["ret90"]) - 1 if spy_ok and r90 == r90 else NAN
        sma50_slope = _div(f.sma50[L], f.sma50[n - 21]) - 1 if n > 21 else NAN
        sma200_slope = _div(f.sma200[L], f.sma200[n - 31]) - 1 if n > 231 else NAN
        ext = (close - ema21) / atr
        high55 = smax(f.b.h[-60:-5]) if n > 60 else NAN
        high52w = smax(f.b.h[-253:-1])
        breakout = False
        if high55 == high55:
            for x in c[-5:]:
                if x > high55:
                    breakout = True
        vol_trend = _div(np_mean(f.dv[-20:]), np_mean(f.dv[-60:])) if n >= 60 else NAN
        atr_ratio = _div(atr, np_mean(f.ind.atr[-50:]))
        slope_atr = (f.ema21[L] - f.ema21[n - 11]) / 10 / atr if n > 11 else 0.0
        trend_up = close > sma50 and close > sma200 and sma50_slope > 0

        adx, rsi = f.ind.adx[L], f.ind.rsi[L]
        trend = ((10 if close > sma50 and sma50 > sma200 else 5 if close > sma200 else 0) + (5 if sma50_slope > 0 else 0) +
                 (5 if adx >= 20 and f.ind.plus_di[L] > f.ind.minus_di[L] else 0) + (5 if close > ema21 else 0) +
                 (5 if sma200_slope > 0 else 0))
        a, b = 5, 2.5
        if rs30 == rs30:
            a = 10 * _clamp01((rs30 + 0.03) / 0.15)
        if rs90 == rs90:
            b = 5 * _clamp01((rs90 + 0.05) / 0.25)
        cc = 5 if f.ind.macd[L] > f.ind.macd_signal[L] else 0
        dd = 5 if 50 <= rsi <= 70 else 3 if (45 <= rsi < 50) or (70 < rsi <= 75) else 0
        momentum = a + b + cc + dd
        pullback = 15 if trend_up and -0.5 <= ext <= 1.0 else 8 if trend_up and 1.0 < ext <= 2.0 else 0
        brk = 15 if breakout and vol_trend >= 1.2 else 0
        setup = max(pullback, brk) + (5 if vol_trend >= 1.2 else 3 if vol_trend >= 1.0 else 0) + (5 if atr_ratio <= 0.9 else 0)
        room = (high52w - close) / atr
        roomp = 20 if close >= high52w or room >= 6 else 14 if room >= 4 else 8 if room >= 2 else 3
        score = round(sum([trend, momentum, setup, roomp]), 1)

        hot = rsi >= self.P("hot_rsi") or ext >= self.P("hot_ext_atr")
        no_plan = ""
        if not trend_up:
            rating = "AVOID"
            bad = []
            if close <= sma50:
                bad.append("close under the 50 day average")
            if close <= sma200:
                bad.append("close under the 200 day average")
            if not (sma50_slope > 0):
                bad.append("50 day average falling")
            no_plan = "No uptrend: " + ", ".join(bad)
        elif hot:
            rating = "WATCH"
            no_plan = "Overheated (RSI %.0f, %.1f ATR over the 21 day EMA): wait for a reset" % (rsi, ext)
        elif score < self.min_score:
            rating = "WATCH"
            no_plan = "Uptrend, but the score %.0f is under %.0f" % (score, self.min_score)
        else:
            rating = "BUY" if (price - ema21) / atr <= self.P("buy_max_ext_atr") else "PULLBACK"
        reasons = []
        if close > sma50 and sma50 > sma200:
            reasons.append("above the 50 and 200 day averages")
        if rs30 == rs30:
            reasons.append("30d " + pctf(rs30, 0, True) + " vs SPY")
        if breakout:
            reasons.append("broke the 55 day high")
        if pullback == 15:
            reasons.append("pulled back to the 21 day EMA")
        if vol_trend >= 1.2:
            reasons.append("volume up " + pctf(vol_trend - 1, 0))
        if close < high52w:
            reasons.append("%.1f ATR to the 52 week high" % room)
        else:
            reasons.append("at a 52 week high")

        macd_cross = None
        for back in range(1, 4):
            ia, ib = n - back, n - back - 1
            if f.ind.macd[ia] < f.ind.macd_signal[ia] and f.ind.macd[ib] >= f.ind.macd_signal[ib]:
                macd_cross = back
                break
        earnings = jget(jget(ctx, "earnings"), ticker)
        dvs = jget(snap, "Dollar_Volume")
        row = {
            "Product": ticker, "Name": snap["Name"] if truthy(jget(snap, "Name")) else "", "Score": score,
            "Rating": rating, "No_Plan": no_plan, "Reasons": "; ".join(reasons), "Price": price, "Close": close,
            "Change_30d": r30, "Change_90d": r90, "RS_30": rs30, "RS_90": rs90, "RSI_14": rsi, "ADX_14": adx, "ATR": atr,
            "ATR_Pct": atr / close, "EMA_21": ema21, "SMA_50": sma50, "SMA_200": sma200, "Ext_ATR": ext,
            "High_55": high55, "High_52W": high52w, "Breakout": breakout, "Volume_Trend": vol_trend,
            "ATR_Ratio": atr_ratio, "Trend_Speed": slope_atr, "Pool_Rank": jget(snap, "Pool_Rank"),
            "Dollar_Volume": dvs if truthy(dvs) else np_mean(f.dv[-20:]),
            "Sector": snap["Sector"] if truthy(jget(snap, "Sector")) else "",
            "Next_Earnings": earnings if truthy(earnings) else "", "Trend_Points": trend,
            "Momentum_Points": round(momentum, 1), "Setup_Points": setup, "Room_Points": roomp, "Bars": n}
        row["_last"] = {"time": ht.iso(ht.close_at(f.b.day[L])), "close": close, "prev_close": c[PV], "ema21": ema21,
                        "prev_ema21": f.ema21[PV], "sma50": sma50, "sma200": sma200, "rsi": rsi,
                        "rsi_max10": smax(f.ind.rsi[-10:]), "ext": ext, "macd_cross": macd_cross,
                        "sar": f.ind.sar_trend[L], "prev_sar": f.ind.sar_trend[PV]}
        return row

    def levels(self, row):
        P = self.P
        now = self.inp.now
        price, atr, ema = float(row["Price"]), float(row["ATR"]), float(row["EMA_21"])
        entry = price if (price - ema) / atr <= P("entry_max_ext_atr") else ema + P("entry_max_ext_atr") * atr
        a = min(atr, self.max_stop_pct * entry / 4.0)
        low = max(ema - P("entry_low_ema_atr") * a, entry - P("entry_low_atr") * a)
        if low >= entry:
            low = entry - P("entry_low_fallback_atr") * a
        add1, sma50 = entry - P("add1_atr") * a, float(row["SMA_50"])
        if entry - 2.5 * a <= sma50 <= entry - 1.25 * a:
            add1 = sma50
        add2 = min(add1 - P("add_gap_atr") * a, entry - P("add2_atr") * a)
        stop = add2 - P("stop_under_add2_atr") * a
        t1, h55, h52 = entry + P("sell1_atr") * a, _fnum0(row["High_55"]), float(row["High_52W"])
        if entry + 1.5 * a <= h55 <= entry + 3 * a:
            t1 = h55 * 0.995
        t2 = entry + P("sell2_atr") * a
        if entry + 3.5 * a <= h52 <= entry + 6 * a:
            t2 = h52 * 0.995
        t3 = entry + P("sell3_atr") * a
        ts = jget(row, "Trend_Speed")
        speed = _clampd(float(ts) if truthy(ts) else 0.0, P("speed_min"), P("speed_max"))
        d1 = int(_clampd(math.ceil((t1 - entry) / a / speed), 3, 35))
        d2 = int(_clampd(math.ceil((t2 - entry) / a / speed), d1 + 2, 70))
        d3 = int(_clampd(math.ceil((t3 - entry) / a / speed), d2 + 3, 110))
        time_stop = int(_clampd(2 * d1, 10, 45))
        bdays = self.buy_days if sv(row, "Rating") == "BUY" else self.pullback_days
        lv = Levels()
        lv.entry_low = low
        lv.entry_high = entry
        lv.entry_by = ht.next_close(now, bdays)
        lv.entry_weight = P("entry_weight")
        lv.adds = [("Average down 1", add1, P("add_weight")), ("Average down 2", add2, P("add_weight"))]
        lv.stop = stop
        lv.stop_rule = "low"
        lv.stop_text = "a trade at or under it sells everything"
        lv.targets = [("Sell 1", t1, P("sell1_part"), ht.next_close(now, d1)),
                      ("Sell 2", t2, P("sell2_part"), ht.next_close(now, d2)),
                      ("Sell 3", t3, 1.0, ht.next_close(now, d3))]
        lv.time_stop = ht.next_close(now, time_stop)
        lv.time_stop_text = "sell everything if Sell 1 has not been reached by then"
        lv.max_hold = ht.next_close(now, min(d3 + 20, self.max_hold_days))
        lv.breakeven_after = 1
        if truthy(jget(row, "Next_Earnings")):
            lv.notes.append("Next earnings " + py_str(row["Next_Earnings"]) + ": an earnings gap can open past the stop.")
        lv.cooldown_days = self.cooldown_days
        return lv

    def warnings(self, row, plan, ctx):
        P = self.P
        now = self.inp.now
        x = row["_last"]
        t = ht.parse(x["time"])
        c = float(x["close"])
        sold_one = plan is not None and any_hit(plan)
        out = []

        def add(code, level, text, w=None):
            out.append(Warning_(code, level, text, w if w is not None else t, c))
        sma50, sma200, rsi, ext = float(x["sma50"]), float(x["sma200"]), float(x["rsi"]), float(x["ext"])
        if c < sma50:
            add("below_sma50", "SELL", "Daily close %.2f under the 50 day average %.2f: the swing trend is broken" % (c, sma50))
        if sma50 < sma200:
            add("death_cross", "SELL", "50 day average under the 200 day average (death cross)")
        if c < x["ema21"] and x["prev_close"] < x["prev_ema21"]:
            if sold_one:
                add("below_ema21", "SELL", "Two daily closes under the 21 day EMA after Sell 1: sell the rest")
            else:
                add("below_ema21", "TRIM", "Two daily closes under the 21 day EMA: momentum is fading")
        if rsi >= P("warn_rsi_hot"):
            add("rsi_hot", "TRIM", "RSI %.0f: overbought, take some profit" % rsi)
        if ext >= P("warn_blowoff_ext_atr"):
            add("blowoff", "TRIM", "%.1f ATR over the 21 day EMA: a blow-off move, take some profit" % ext)
        if truthy(x["macd_cross"]):
            hot = x["rsi_max10"] >= 70
            add("macd_down", "TRIM" if hot else "WATCH", "MACD crossed under its signal" + (" after RSI 70+" if hot else ""))
        if x["sar"] < 0:
            add("sar_down", "WATCH", "Parabolic SAR is above the price")
        spy = jget(ctx, "spy")
        if isinstance(spy, dict) and spy and sv(row, "Product") != "SPY":
            if spy["close"] < spy["sma200"]:
                add("market_weak", "TRIM", "SPY closed under its 200 day average: market risk")
            elif spy["close"] < spy["sma50"]:
                add("market_weak", "WATCH", "SPY closed under its 50 day average")
        e = jget(row, "Next_Earnings")
        if truthy(e) and isinstance(e, str):
            day = ht.parse_day(e)
            if day is not None and ht.et_day(now) <= day and \
                    ht.trading_days_between(now, ht.from_wall(day, 0, 0)) <= self.earnings_days:
                add("earnings", "WATCH", "Earnings on " + ht.strf(ht.from_wall(day, 12, 0), "%a %b %d") +
                    ": a gap can jump the stop", now)
        return out

    def facts(self, row):
        rsi = num(jget(row, "RSI_14"))
        pr = num(jget(row, "Pool_Rank"))
        return ["30d " + hpct(jget(row, "Change_30d"), 1, True), "vs SPY " + hpct(jget(row, "RS_30"), 1, True),
                "RSI " + fixed(rsi if rsi is not None else 0.0, 0), "ATR " + hpct(jget(row, "ATR_Pct"), 1) + " a day",
                ("pool rank " + str(int(pr))) if pr else "watch list stock"]

    def market_html(self, ctx):
        parts = ""
        spy = jget(ctx, "spy")
        if isinstance(spy, dict) and spy:
            cl, s50, s200 = spy["close"], spy["sma50"], spy["sma200"]
            trend = ("above its 50 and 200 day averages" if cl > s50 and cl > s200 else
                     "under its 200 day average" if cl < s200 else "under its 50 day average")
            parts += '<span class="osa-session">SPY ' + esc(trend) + "</span>"
            parts += '<span class="osa-session">SPY 30d ' + hpct(spy["ret30"], 1, True) + "</span>"
        return '<div class="osa-stats">' + parts + "</div>" if parts else ""

    def intro_html(self):
        return ('<p class="osa-sub">The best 10 swing trades among the most traded US stocks: buy and hold for days, weeks, '
                "possibly months. Each stock has a <b>plan</b> that keeps its levels and dates until it closes: buy half of "
                "the full size in the <b>entry zone</b> by the buy-by time, <b>average down</b> a quarter at each lower level "
                "(only before Sell 1), <b>sell</b> a third at Sell 1, half the rest at Sell 2 and the rest at Sell 3, each "
                "with the date it is expected around, and sell everything at the <b>stop</b>, the <b>time stop</b> or a "
                "<b>SELL warning</b>. Plans are followed hour by hour through the session, so every buy, sell and warning "
                "shows the time it happened. Daily signals use the 16:00 ET close. The full size is what you would put into "
                "the trade in total. After Sell 1 the stop moves to break-even. Expected dates follow each stock's own trend "
                "speed, in trading days.</p>")

    def notes_html(self):
        return ('<p class="osa-note">' + esc(self.score_help) +
                " Rating: BUY (in an uptrend and near the 21 day EMA: buy now), PULLBACK (in an uptrend but stretched: "
                "the entry waits at the EMA), WATCH (overheated or a low score), AVOID (no uptrend). Warnings: SELL sells "
                "what is left now, TRIM takes some profit, WATCH is a heads up. After a stop or a sell signal a stock sits "
                "out for " + str(self.cooldown_days) + " days. Not financial advice.</p>")


# ======================================================================== FAM
def _rsi_ewm(c, n=14):
    L = len(c)
    gain, loss = [NAN] * L, [NAN] * L
    for i in range(1, L):
        d = c[i] - c[i - 1]
        gain[i] = d if d > 0 else 0.0
        loss[i] = -d if d < 0 else 0.0
    ag, al = ewm(gain, 1.0 / n), ewm(loss, 1.0 / n)
    return [100.0 if al[i] == 0 else 100 - 100 / (1 + ag[i] / al[i]) for i in range(L)]


class FamModel(Model):
    key = "fam"
    product = "OSA FAM"
    product_long = "Open Stock Analysis Fundamental Analysis Model"
    title = "Long holds"
    noun = "long holds"
    card_label = "long hold"
    description = ("OSA FAM: the best 10 stocks to buy and hold for months or years, each with an accumulation zone, "
                   "average-down levels, sell points with dates and sell warnings.")
    score_help = ("FAM long hold score 0-100: company fundamentals 50 (profitability, valuation, financial health, growth, "
                  "analyst view), value 20 (under the 5 year high, price against the 200 day average), health 30 (200 day "
                  "and 50 week averages, weekly RSI, a year vs SPY, trend line).")
    watchlist_text = ("Long hold plans (months to years) for every stock of the list: an accumulation zone with a buy-by "
                      "time, average-down levels, sell points with dates, a weekly-close stop and the sell warnings.")
    plan_ratings = ["BUY", "ACCUMULATE"]
    weekly_stop = True

    def __init__(self):
        Model.__init__(self)
        self.funds = {}   # ticker -> the fundamentals cache entry, or {"error": text}
        self.table_columns = [_col3("Product", "Ticker", "ticker"), _col3("Score", "Score", "score"),
                              _col3("Rating", "Rating", "badge"), _col3("Price", "Price", "price"),
                              _col3("Fund_Score", "Fundamentals", "int"), _col3("Market_Cap", "Market cap", "big"),
                              _col3("From_High", "From 5y high", "spct"), _col3("To_SMA200", "Price / 200d", "dec2"),
                              _col3("Forward_PE", "Fwd P/E", "dec1"), _col3("RS_1y", "1y vs SPY", "spct"),
                              _col3("Weekly_RSI", "Weekly RSI", "dec1"), _col3("Trend_CAGR", "Trend / yr", "spct")]
        self.vendor_columns = ["Market_Cap", "Forward_PE"]   # A224: as received from the fundamentals source
        self.use_params(HoldParams.defaults(FAM_PARAMS))

    def use_params(self, p):
        self.prm = p
        self.pool = p.geti("pool")
        self.min_price = p.get("min_price")
        self.min_market_cap = p.get("min_market_cap")
        self.min_dollar_volume = p.get("min_dollar_volume")
        self.history_days = p.geti("history_days")
        self.min_bars = p.geti("min_bars")
        self.top = p.geti("top")
        self.min_score = p.get("min_score")
        self.buy_days = p.geti("buy_days")
        self.accumulate_days = p.geti("accumulate_days")
        self.max_hold_days = p.geti("max_hold_days")
        self.review_days = p.geti("review_days")
        self.cooldown_days = p.geti("cooldown_days")
        self.keep_runs = p.geti("keep_runs")
        self.fund_max_age_hours = p.get("fund_max_age_hours")

    def cache_file(self, t):
        return self.inp.osa_root + "/var/osa_fam/fundamentals/" + t.replace("^", "IDX_") + ".json"

    def context(self, daily):
        ctx = {}
        try:
            bars, price = daily("SPY", self.history_days)
            c = bars.c
            sma200 = roll_mean(c, 200)
            ctx["spy"] = {"close": c[-1], "sma200": sma200[-1],
                          "ret1y": _div(c[-1], c[len(c) - 253]) - 1 if len(c) > 253 else None,
                          "price": price, "time": ht.iso(ht.close_at(bars.day[-1]))}
        except DataError as e:
            ctx["spy"] = None
            ctx["spy_error"] = str(e)
        return ctx

    def universe(self, ctx):
        ps = PoolSettings(self.pool, "market_cap", self.min_price, self.min_market_cap, self.min_dollar_volume)
        return _pool_snaps(self.inp, ps, ctx)

    def prepare(self, symbols):
        """The company fundamentals: the cache entry under the data root when fresh at the run's time. No network
        reads; a missing or stale entry is a failed stock."""
        for t in symbols:
            if t in self.funds or t == "SPY":
                continue
            text = read_file(self.cache_file(t))
            if text is None:
                self.funds[t] = {"error": "not in the fundamentals cache"}
                continue
            try:
                got = py_loads(text)
            except ValueError:
                self.funds[t] = {"error": "fundamentals cache entry unreadable"}
                continue
            if not isinstance(got, dict):
                self.funds[t] = {"error": "fundamentals cache entry unreadable"}
                continue
            ep = got.get("epoch")
            epoch = float(ep) if isinstance(ep, (int, float)) and not isinstance(ep, bool) else 0.0
            if self.inp.now / 1e6 - epoch > self.fund_max_age_hours * 3600:
                self.funds[t] = {"error": "fundamentals cache entry older than " + gfmt(self.fund_max_age_hours) + " hours"}
                continue
            self.funds[t] = got

    def weekly(self, d):
        day, close = weekly_bars(d, self.inp.now)
        return list(zip(day, close))

    def analyze(self, ticker, daily, price, snap, ctx):
        got = self.funds.get(ticker, {})
        if truthy(jget(got, "fund")):
            raise DataError("an ETF or fund: no company fundamentals")
        if "row" not in got:
            raise DataError("no company fundamentals (" + (py_str(got["error"]) if "error" in got else "not read") + ")")
        f = got["row"]
        c = daily.c
        n = daily.size()
        sma200, sma50 = roll_mean(c, 200), roll_mean(c, 50)
        if sma200[-1] != sma200[-1]:
            raise DataError("no 200 day average yet")
        close = c[-1]
        wdays, wc = weekly_bars(daily, self.inp.now)
        w_sma50 = roll_mean(wc, 50)
        w50 = w_sma50[-1] if w_sma50 else NAN
        w50_prev = w_sma50[len(w_sma50) - 5] if len(w_sma50) > 5 else NAN
        w_rsi = _rsi_ewm(wc)
        weekly_rsi = w_rsi[-1] if len(w_rsi) > 15 else NAN
        high5y, high52w = smax(daily.h[-1260:]), smax(daily.h[-252:])
        low1y, low2y = smin(daily.l[-252:]), smin(daily.l[-504:])
        from_high, to200 = _div(price, high5y) - 1, _div(price, sma200[-1])
        ret1y = _div(c[-1], c[n - 253]) - 1 if n > 253 else NAN
        spy = jget(ctx, "spy")
        spy1y = jget(spy, "ret1y") if isinstance(spy, dict) else None
        rs1y = _div(1 + ret1y, 1 + spy1y) - 1 if (spy1y is not None and ret1y == ret1y) else NAN
        cagr = trend_cagr(c)
        fund = _fnum0(jget(f, "FAM_Score"))
        fund_rating = py_str(f["FAM_Rating"]) if truthy(jget(f, "FAM_Rating")) else ""
        toxic = fund_rating == "Toxic"

        p_fund = round(fund / 2, 1) if fund == fund else 0.0
        dd = -from_high
        p_high = 10 if 0.10 <= dd <= 0.35 else 6 if dd < 0.10 else 6 if dd <= 0.55 else 2
        p_avg = 10 if to200 <= 0.95 else 8 if to200 <= 1.05 else 6 if to200 <= 1.15 else 3 if to200 <= 1.3 else 0
        rising50w = w50 == w50 and w50_prev == w50_prev and w50 > w50_prev
        p_health = ((8 if close > sma200[-1] else 0) + (6 if rising50w else 0) +
                    (6 if 40 <= weekly_rsi <= 65 else 3 if 35 <= weekly_rsi <= 75 else 0) +
                    ((6 if rs1y >= 0 else 3 if rs1y >= -0.15 else 0) if rs1y == rs1y else 3) +
                    (4 if cagr == cagr and cagr > 0 else 0))
        score = round(sum([p_fund, p_high, p_avg, p_health]), 1)

        downtrend = w50 == w50 and close < w50 and not rising50w
        no_plan = ""
        if toxic:
            rating = "AVOID"
            no_plan = "Toxic asset: " + (py_str(f["Toxic_Reasons"]) if truthy(jget(f, "Toxic_Reasons"))
                                         else "reverse split and distress")
        elif fund == fund and fund < 40:
            rating = "AVOID"
            no_plan = "Fundamentals score %.0f: %s fundamentals" % (fund, _lower(fund_rating))
        elif score < 45:
            rating = "AVOID"
            no_plan = "Score %.0f: weak fundamentals, value or health" % score
        elif fund_rating == "Limited data":
            rating = "WATCH"
            no_plan = "Limited fundamentals data: not enough to hold for years"
        elif to200 >= 1.5 or weekly_rsi >= 80:
            rating = "WATCH"
            no_plan = "Overheated (%.2fx the 200 day average, weekly RSI %.0f): wait for it to cool off" % (to200, weekly_rsi)
        elif downtrend:
            rating = "WATCH"
            no_plan = "Still in a downtrend (under a falling 50 week average): wait for a weekly close over it"
        elif score < self.min_score:
            rating = "WATCH"
            no_plan = "Score %.0f is under %.0f" % (score, self.min_score)
        else:
            rating = "BUY" if to200 <= 1.15 else "ACCUMULATE"

        reasons = []
        if fund == fund:
            reasons.append("fundamentals %.0f/100 (%s)" % (fund, _lower(fund_rating)))
        reasons.append(pctf(dd, 0) + " under its 5 year high" if dd >= 0.03 else "at its 5 year high")
        reasons.append("%.2fx the 200 day average" % to200)
        if rs1y == rs1y:
            reasons.append("1y " + pctf(rs1y, 0, True) + " vs SPY")
        if cagr == cagr:
            reasons.append("trend " + pctf(cagr, 0, True) + " a year")
        if truthy(jget(f, "Toxic_Status")) and not toxic:
            t = py_str(f["Toxic_Status"]) + ": " + (py_str(f["Toxic_Reasons"]) if truthy(jget(f, "Toxic_Reasons")) else "")
            reasons.append(t.strip(": "))

        cross = None
        for back in range(1, 11):
            if n > back + 1 and sma50[n - back] < sma200[n - back] and sma50[n - back - 1] >= sma200[n - back - 1]:
                cross = back
                break
        week_time = week_close = None
        if wdays:
            week_time = ht.iso(ht.close_at(wdays[-1]))
            week_close = wc[-1]
        below_w50 = (len(wdays) >= 2 and w50 == w50 and wc[-1] < w_sma50[-1] and wc[-2] < w_sma50[-2])
        target = _fnum0(jget(f, "Target_Mean"))
        mcap = _fnum0(jget(f, "Market_Cap"))

        row = {
            "Product": ticker,
            "Name": f["Company"] if truthy(jget(f, "Company")) else snap["Name"] if truthy(jget(snap, "Name")) else "",
            "Score": score, "Rating": rating, "No_Plan": no_plan, "Reasons": "; ".join(reasons), "Price": price,
            "Close": close, "Fund_Score": fund, "Fund_Rating": fund_rating, "Coverage": _fnum0(jget(f, "Coverage")),
            "Toxic_Status": f["Toxic_Status"] if truthy(jget(f, "Toxic_Status")) else ""}
        if "EPS_Flag" in f:
            row["EPS_Flag"] = f["EPS_Flag"]   # A219: the EPS context flag (cards and screens)
        row.update({
            "Market_Cap": mcap if mcap == mcap else jget(snap, "Market_Cap"),
            "Forward_PE": _fnum0(jget(f, "Forward_PE")), "Target_Mean": target,
            "Sector": f["Sector"] if truthy(jget(f, "Sector")) else snap["Sector"] if truthy(jget(snap, "Sector")) else "",
            "High_5Y": high5y, "High_52W": high52w, "From_High": from_high, "To_SMA200": to200, "SMA_200": sma200[-1],
            "SMA_50": sma50[-1], "Week_SMA_50": w50, "Weekly_RSI": weekly_rsi, "Change_1y": ret1y, "RS_1y": rs1y,
            "Trend_CAGR": cagr, "Low_1y": low1y, "Low_2y": low2y, "Pool_Rank": jget(snap, "Pool_Rank"),
            "Fundamentals_Points": p_fund, "Value_Points": p_high + p_avg, "Health_Points": p_health, "Bars": n})
        row["_last"] = {"time": ht.iso(ht.close_at(daily.day[-1])), "close": close, "to200": _div(close, sma200[-1]),
                        "weekly_rsi": weekly_rsi, "cross": cross, "week_time": week_time, "week_close": week_close,
                        "below_w50": below_w50, "w50": w50, "fund": fund, "toxic": toxic}
        return row

    def levels(self, row):
        P = self.P
        now = self.inp.now
        price, sma200 = float(row["Price"]), float(row["SMA_200"])
        if sv(row, "Rating") == "BUY":
            entry = price
            low = price * P("buy_zone_low")
            days = self.buy_days
        else:
            entry = min(price, sma200 * P("accumulate_entry_sma200"))
            low = min(sma200 * P("accumulate_low_sma200"), entry * P("accumulate_low_entry"))
            days = self.accumulate_days
        low1, low2 = float(row["Low_1y"]), float(row["Low_2y"])
        add1 = entry * P("add1_entry")
        if entry * 0.75 <= low1 * 1.02 <= entry * 0.92:
            add1 = low1 * 1.02
        add2 = min(add1 * P("add2_add1"), entry * P("add2_entry"))
        if entry * 0.6 <= low2 * 1.02 <= entry * 0.8 and low2 * 1.02 < add1 * 0.92:
            add2 = low2 * 1.02
        stop = add2 * P("stop_add2")
        target = _fnum0(jget(row, "Target_Mean"))
        first = max(float(row["High_52W"]), target if (target == target and target) else 0.0)
        s1 = _clampd(first, entry * P("sell1_min"), entry * P("sell1_max"))
        s2 = max(s1 * P("sell2_sell1"), entry * P("sell2_min"))
        s3 = max(s2 * P("sell3_sell2"), entry * P("sell3_min"))
        cagr = _fnum0(jget(row, "Trend_CAGR"))
        pace = _clampd(cagr if cagr == cagr else 0.1, P("pace_min"), P("pace_max"))

        def days_to(tp):
            return math.log(tp / entry) / math.log(1 + pace) * 252
        d1 = int(_clampd(days_to(s1), 40, 504))
        d2 = int(_clampd(days_to(s2), d1 + 40, 756))
        d3 = int(_clampd(days_to(s3), d2 + 60, self.max_hold_days - 20))
        lv = Levels()
        lv.entry_low = low
        lv.entry_high = entry
        lv.entry_by = ht.next_close(now, days)
        lv.entry_weight = P("entry_weight")
        lv.adds = [("Average down 1", add1, P("add_weight")), ("Average down 2", add2, P("add_weight"))]
        lv.stop = stop
        lv.stop_rule = "weekly_close"
        lv.stop_text = ("a weekly close (the week's last trading day, 16:00 ET) under it sells everything: the thesis is "
                        "broken")
        lv.targets = [("Sell 1", s1, P("sell1_part"), ht.next_close(now, d1)),
                      ("Sell 2", s2, P("sell2_part"), ht.next_close(now, d2)),
                      ("Sell 3", s3, P("sell3_part"), ht.next_close(now, d3))]
        lv.runner = ("The last quarter rides until a SELL warning (2 weekly closes under the 50 week average after Sell 1, "
                     "1.8x the 200 day average, broken fundamentals) or the max hold.")
        lv.time_stop = None
        lv.max_hold = ht.next_close(now, self.max_hold_days)
        lv.reviews = [ht.next_close(now, self.review_days * i) for i in range(1, 5)]
        lv.breakeven_after = None
        lv.cooldown_days = self.cooldown_days
        lv.notes = ["Review the company after each quarterly report: the fundamentals score is checked every run."]
        lv.meta = {"fund": jget(row, "Fund_Score"), "pace": pace}
        return lv

    def warnings(self, row, plan, ctx):
        P = self.P
        x = row["_last"]
        t = ht.parse(x["time"])
        c = float(x["close"])
        sold_one = plan is not None and any_hit(plan)
        out = []

        def add(code, level, text, w=None, p=None):
            out.append(Warning_(code, level, text, w if w is not None else t, p if p else c))
        if truthy(x["below_w50"]) and x["week_time"] is not None:
            add("below_w50", "SELL" if sold_one else "TRIM",
                "Two weekly closes under the 50 week average" + (": sell the rest" if sold_one else
                                                                  ": the long trend is turning down"),
                ht.parse(x["week_time"]), float(x["week_close"]))
        to200 = float(x["to200"])
        if to200 >= P("warn_stretched_sell"):
            add("stretched", "SELL", "%.2fx the 200 day average: a blow-off zone" % to200)
        elif to200 >= P("warn_stretched_trim"):
            add("stretched", "TRIM", "%.2fx the 200 day average: overheated, take some profit" % to200)
        wr = _fnum0(x["weekly_rsi"])
        if wr >= P("warn_weekly_rsi"):
            add("weekly_rsi", "TRIM", "Weekly RSI %.0f: overbought" % wr)
        if truthy(x["cross"]):
            add("death_cross", "WATCH", "50 day average crossed under the 200 day average (death cross)")
        if truthy(jget(x, "toxic")):
            add("toxic", "SELL", "Toxic asset: a reverse split with severe financial distress or delisting risk")
        fund = num(jget(x, "fund"))
        fund0 = num(jget(jget(plan, "meta"), "fund")) if plan is not None else None
        if fund is not None and fund < P("warn_fund_floor"):
            add("fundamentals", "SELL", "Fundamentals score fell to %.0f: the company no longer qualifies" % fund)
        elif fund is not None and fund0 is not None and fund0 - fund >= P("warn_fund_drop_watch"):
            drop = fund0 - fund
            add("fundamentals", "TRIM" if drop >= P("warn_fund_drop_trim") else "WATCH",
                "Fundamentals score down %.0f points since the plan (%.0f to %.0f)" % (drop, fund0, fund))
        spy = jget(ctx, "spy")
        if (isinstance(spy, dict) and spy and truthy(jget(spy, "sma200")) and spy["close"] < spy["sma200"] and
                sv(row, "Product") != "SPY"):
            add("market_weak", "WATCH", "SPY closed under its 200 day average: a weak market")
        return out

    def facts(self, row):
        fund = num(jget(row, "Fund_Score"))
        frm = num(jget(row, "From_High"))
        to = num(jget(row, "To_SMA200"))
        out = [("fundamentals " + fixed(fund, 0) + "/100") if fund is not None else "no fundamentals",
               "cap " + big(jget(row, "Market_Cap")),
               hpct(-frm if frm is not None else None, 0) + " under its 5y high",
               "%.2fx the 200 day" % (to if to else 0.0),
               "1y vs SPY " + hpct(jget(row, "RS_1y"), 0, True)]
        if self.vendor_free:
            del out[1]   # A224: the vendor's market cap stays off the web host's copy
        return out

    def market_html(self, ctx):
        parts = ""
        spy = jget(ctx, "spy")
        if isinstance(spy, dict) and spy:
            where = "above" if spy["close"] >= spy["sma200"] else "under"
            parts += '<span class="osa-session">SPY ' + where + " its 200 day average</span>"
            if jget(spy, "ret1y") is not None:
                parts += '<span class="osa-session">SPY 1y ' + hpct(spy["ret1y"], 0, True) + "</span>"
        return '<div class="osa-stats">' + parts + "</div>" if parts else ""

    def intro_html(self):
        return ('<p class="osa-sub">The best 10 long holds among the largest US companies: buy and hold for months or '
                "years. Each stock has a <b>plan</b> that keeps its levels and dates until it closes: buy half of the full "
                "size in the <b>accumulation zone</b> by the buy-by time, <b>average down</b> a quarter at each lower level "
                "(only before Sell 1), <b>sell</b> a quarter at Sell 1, a third of the rest at Sell 2 and half of the rest at "
                "Sell 3, each with the date it is expected around, and let the last quarter ride until a <b>SELL "
                "warning</b>. The <b>stop</b> is a weekly close (the week's last trading day, 16:00 ET), so a single bad day "
                "does not shake you out; when a week closes under it, the thesis is broken. Review the company on each "
                "review date (about each quarterly report). Plans are followed hour by hour through the session, so every "
                "buy, sell and warning shows the time it happened. Expected dates follow each stock's long-term trend pace, "
                "in trading days.</p>")

    def notes_html(self):
        return ('<p class="osa-note">' + esc(self.score_help) +
                " Rating: BUY (accumulate now), ACCUMULATE (a good company, but stretched: the zone waits near the "
                "200 day average), WATCH (limited data, overheated, a downtrend or a low score), AVOID (weak fundamentals "
                "or a toxic asset). Open the fundamentals report of a stock for every check. Warnings: SELL sells what is "
                "left now, TRIM takes some profit, WATCH is a heads up. After a stop or a sell signal a stock sits out for " +
                str(self.cooldown_days) + " days. Not financial advice.</p>")


def make_model(key):
    """"tam" | "fam"; None otherwise"""
    if key == "tam":
        return TamModel()
    if key == "fam":
        return FamModel()
    return None
