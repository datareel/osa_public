# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""intraday: a pick's 5 minute bars: the usual low / high / bounce clock windows (timing_profile), the pre-market /
after-hours profile (extended_profile), where the price sits in the buy / chase cycle (live_state) and the live
trend and sell-off call (trend_cycle)."""
from osa.data.sip import analyze as model
from osa.data.sip.base import (NAN, argmax, argmin, div, fmt_clock, fmtf, get, max_high, mean_skipna, min_low,
                                np_median, np_percentile, num_or_nan, pair_json, py_round, rstr, truthy, where,
                                ymd_iso)

OPEN_MIN, CLOSE_MIN = 9 * 60 + 30, 16 * 60


def ext_prefix(phase):
    return "PM" if phase == "pre" else "AH" if phase == "post" else ""


def session_span(phase):
    if phase == "pre":
        return 4 * 60, OPEN_MIN
    if phase == "post":
        return CLOSE_MIN, 20 * 60
    return OPEN_MIN, CLOSE_MIN


class Window:
    def __init__(self):
        self.start = self.end = self.median = NAN
        self.text = ""
        self.n = 0


def window_of(v):
    w = Window()
    if not v:
        return w
    w.start, w.median, w.end = np_percentile(v, 25), np_percentile(v, 50), np_percentile(v, 75)
    w.text = fmt_clock(w.start) + "–" + fmt_clock(w.end)
    w.n = len(v)
    return w


def days_of(frame):
    return sorted(set(b.day for b in frame))


def _last(v, n):
    return v[len(v) - n:] if len(v) > n else v


def timing_profile(bars, today, lookback):
    empty = {"Entry_Window": "", "Peak_Window": "", "Bounce_Window": "",
             "Entry_Window_Min": pair_json(NAN, NAN), "Peak_Window_Min": pair_json(NAN, NAN),
             "Bounce_Window_Min": pair_json(NAN, NAN), "Timing_Days": 0}
    if not bars:
        return empty
    regular = where(bars, lambda b: OPEN_MIN <= b.minute < CLOSE_MIN)
    if not regular:
        return empty
    prior = _last([d for d in days_of(regular) if d < today], lookback)
    lows, highs, bounces = [], [], []
    for day in prior:
        s = [b for b in regular if b.day == day]
        if len(s) < 12:
            continue
        lo = [b.l for b in s]
        hi = [b.h for b in s]
        lows.append(float(s[argmin(lo)].minute))
        peak_i = argmax(hi)
        highs.append(float(s[peak_i].minute))
        aft = [b for b in s if b.minute >= 12 * 60]
        if aft and peak_i + 3 < len(s):
            bounces.append(float(aft[argmax([b.h for b in aft])].minute))
    entry, peak, bounce = window_of(lows), window_of(highs), window_of(bounces)
    has_bounce = bounce.n >= max(2, len(prior) // 2)
    return {"Entry_Window": entry.text, "Peak_Window": peak.text, "Bounce_Window": bounce.text if has_bounce else "",
            "Entry_Window_Min": pair_json(entry.start, entry.end), "Peak_Window_Min": pair_json(peak.start, peak.end),
            "Bounce_Window_Min": pair_json(bounce.start, bounce.end) if has_bounce else pair_json(NAN, NAN),
            "Timing_Days": len(prior)}


def extended_profile(bars, today, phase, lookback, min_bars=6, min_days=3):
    p = ext_prefix(phase)
    lo_m, hi_m = session_span(phase)
    out = {p + "_Buy_Window": "", p + "_Sell_Window": "", p + "_Buy_Window_Min": pair_json(NAN, NAN),
           p + "_Sell_Window_Min": pair_json(NAN, NAN), p + "_Dip_Pct": NAN, p + "_Swing_Pct": NAN,
           p + "_Timing_Days": 0}
    if not bars:
        return out
    ext = where(bars, lambda b: lo_m <= b.minute < hi_m)
    if not ext:
        return out
    days = _last([d for d in days_of(ext) if d < today], lookback)
    lows, highs, dips, swings = [], [], [], []
    for day in days:
        s = [b for b in ext if b.day == day]
        if len(s) < min_bars:
            continue
        low = [b.l for b in s]
        li = argmin(low)
        first = s[0].o
        lows.append(float(s[li].minute))
        if first > 0:
            dips.append(max(0.0, 1 - low[li] / first))
        if li + 1 < len(s) and low[li] > 0:
            hk = argmax([s[k].h for k in range(li + 1, len(s))])
            highs.append(float(s[li + 1 + hk].minute))
            swings.append(max(0.0, s[li + 1 + hk].h / low[li] - 1))
    if len(lows) < min_days:
        return out
    buy, sell = window_of(lows), window_of(highs)
    out[p + "_Buy_Window"] = buy.text
    out[p + "_Buy_Window_Min"] = pair_json(buy.start, buy.end)
    out[p + "_Dip_Pct"] = NAN if not dips else np_median(dips)
    out[p + "_Timing_Days"] = len(lows)
    if len(highs) >= min_days:
        out[p + "_Sell_Window"] = sell.text
        out[p + "_Sell_Window_Min"] = pair_json(sell.start, sell.end)
        out[p + "_Swing_Pct"] = np_median(swings)
    return out


def chase_line(plan, mode, atr):
    b, t = get(plan, "Buy_Start"), get(plan, "Sell_Target_1")
    if b is None:
        return None
    buy1 = num_or_nan(b)
    if mode == "target1" and t is not None:
        return num_or_nan(t)
    if mode == "atr" and atr is not None and atr:
        return buy1 + atr
    if t is not None:
        return buy1 + 0.5 * (num_or_nan(t) - buy1)
    return buy1


def today_session(bars, today):
    if not bars:
        return []
    d = [b for b in bars if b.day == today]
    if not d:
        last = 0
        for b in bars:
            last = max(last, b.day)
        d = [b for b in bars if b.day == last]
    return d


def or_num(r, keys, last):
    """float(x or y): the first truthy value"""
    for k in keys:
        v = get(r, k)
        if truthy(v):
            return num_or_nan(v)
    return last


def _tick(x):
    return py_round(x, 4) if x < 1 else py_round(x, 2)


def _pt(x):
    return fmtf(x, 4 if abs(x) < 1 else 2)


def live_state(s, plan, mode, atr):
    out = {"Entry_State": "", "Chase_Line": NAN, "Entry_Note": "", "Intraday_Last": NAN,
           "Session_High": NAN, "Session_Low": NAN}
    if not s or not truthy(get(plan, "Buy_Start")):
        return out
    cur, hi, lo = s[-1].c, max_high(s), min_low(s)
    buy1 = num_or_nan(get(plan, "Buy_Start"))
    buy2 = or_num(plan, ("Add_Price",), buy1)
    stop = or_num(plan, ("Stop_Exit",), 0.0)
    t4 = or_num(plan, ("Sell_Target_4", "Sell_Target_1"), buy1)
    line = chase_line(plan, mode, atr)
    has_line = line is not None and line != 0
    out["Chase_Line"] = _tick(line) if has_line else NAN
    out["Intraday_Last"] = _tick(cur)
    out["Session_High"] = _tick(hi)
    out["Session_Low"] = _tick(lo)
    c = _pt(cur)
    if stop and cur < stop:
        state = "Below stop"
        note = "Price " + c + " is below the stop " + _pt(stop) + ": stand aside, the setup is broken."
    elif cur <= buy2:
        state = "Add zone"
        note = ("Price " + c + " is at the add price (≤ " + _pt(buy2) + "): a deeper dip to add a chunk into and "
                "remediate your cost per share, keep the stop " + _pt(stop) + ".")
    elif cur <= buy1:
        state = "Buy window"
        note = "Price " + c + " is in the buy zone (≤ " + _pt(buy1) + "): this is the entry, not a chase."
    elif has_line and cur <= line:
        state = "Entry still ok"
        note = ("Price " + c + " is a little above the " + _pt(buy1) + " entry but still under the chase line " +
                _pt(line) + ": ok to start, size down.")
    elif cur >= t4:
        state = "Missed"
        note = ("Price " + c + " is at the likely peak (" + _pt(t4) +
                "): the move is done, do not buy - wait for the next setup.")
    else:
        state = "Chasing"
        note = (("Price " + c + " is above the chase line " + _pt(line) + ": buying here is chasing. Wait for a "
                 "pullback toward " + _pt(buy1) + " or the next session.") if has_line
                else "Price " + c + " is extended above the " + _pt(buy1) + " entry: do not chase.")
    out["Entry_State"] = state
    out["Entry_Note"] = note
    return out


class ITrend:
    def __init__(self):
        self.ind = None
        self.vwap = []
        self.trend = []


def _vote(a, b):
    d = a - b
    return 0 if d != d else 1 if d > 0 else -1 if d < 0 else 0


def intraday_trend(s):
    b = model.Bars()
    for x in s:
        b.push(ymd_iso(x.day), x.o, x.h, x.l, x.c, x.v)
    t = ITrend()
    t.ind = ind = model.indicators(b)
    n = len(s)
    t.vwap = [NAN] * n
    num = den = 0.0
    day = -1
    for i in range(n):
        if s[i].day != day:
            day, num, den = s[i].day, 0.0, 0.0
        vol = NAN if (s[i].v == 0 or s[i].v != s[i].v) else s[i].v
        tp = (s[i].h + s[i].l + s[i].c) / 3 * vol
        if tp == tp:
            num += tp
        if vol == vol:
            den += vol
        t.vwap[i] = div(num, den) if (tp == tp and vol == vol) else NAN
    raw = []
    for i in range(n):
        score = (ind.sar_trend[i] + _vote(ind.macd[i], ind.macd_signal[i]) + _vote(ind.sma50[i], ind.sma200[i]) +
                 _vote(ind.ema9[i], ind.ema20[i]) + _vote(s[i].c, t.vwap[i]) + _vote(ind.rsi[i], 50) +
                 _vote(ind.plus_di[i], ind.minus_di[i]))
        tr = "Bullish" if score >= 3 else "Bearish" if score <= -3 else "Sideways"
        if ind.adx[i] < 20:
            tr = "Sideways"
        raw.append("Warmup" if ind.adx[i] != ind.adx[i] else tr)
    for i in range(n):
        a = i - 2 if i + 1 >= 3 else 0
        same = (i - a + 1) == 3
        if same:
            same = all(raw[k] == raw[i] for k in range(a, i + 1))
        if not t.trend or raw[i] == "Warmup" or same:
            t.trend.append(raw[i])
        elif t.trend[-1] == "Warmup":
            t.trend.append("Sideways")
        else:
            t.trend.append(t.trend[-1])
    return t


def confirmed_downturn(t, s, frm, to):
    """bars [frm, to)"""
    if frm >= to:
        return False
    i = to - 1
    sig = 0
    sig += t.ind.sar_trend[i] == -1
    sig += t.ind.ema9[i] < t.ind.ema20[i]
    sig += s[i].c < t.vwap[i]
    sig += t.ind.macd_hist[i] < 0
    return sig >= 3


def trend_cycle(s):
    out = {"Intraday_Trend": "", "Peak_Broken": False, "Peak_Time": "", "Break_Time": "",
           "Selloff_Type": "n/a", "Cycle_Note": ""}
    if len(s) < 8:
        return out
    t = intraday_trend(s)
    n = len(s)
    cur, hi = s[-1].c, max_high(s)
    peak_i = argmax([b.h for b in s])
    out["Intraday_Trend"] = t.trend[-1]
    peak_time = fmt_clock(s[peak_i].minute)
    out["Peak_Time"] = peak_time
    drop = 1 - div(cur, hi) if hi else 0.0
    broken = peak_i + 2 < n and drop >= 0.01 and confirmed_downturn(t, s, peak_i + 1, n)
    out["Peak_Broken"] = bool(broken)
    if broken:
        for i in range(peak_i + 1, n):
            if confirmed_downturn(t, s, peak_i + 1, i + 1):
                out["Break_Time"] = fmt_clock(s[i].minute)
                break
        vol = [b.v for b in s]
        sv = mean_skipna(vol)
        sess_vol = 1.0 if sv == 0 else sv
        recent = mean_skipna(vol[-3:])
        rsi = t.ind.rsi[n - 1]
        above_vwap = s[n - 1].c >= t.vwap[n - 1]
        lmin = min(s[n - 3].l, s[n - 2].l)
        if s[n - 3].l != s[n - 3].l:
            lmin = s[n - 2].l
        elif s[n - 2].l != s[n - 2].l:
            lmin = s[n - 3].l
        higher_low = s[n - 1].l > lmin
        fading = recent < 0.7 * sess_vol
        if (fading and (rsi != rsi or rsi < 40)) and (above_vwap or higher_low):
            out["Selloff_Type"] = "Bounce likely"
            out["Cycle_Note"] = ("Peaked " + peak_time + " then rolled over; sellers are drying up and it is trying to "
                                 "hold - a bounce and retest of the highs is possible. Watch for a higher low and a VWAP "
                                 "reclaim.")
        elif recent > sess_vol and not above_vwap and not higher_low:
            out["Selloff_Type"] = "Exhausted"
            out["Cycle_Note"] = ("Peaked " + peak_time + " and selling hard on rising volume below VWAP: the buyers look "
                                 "gone for now, limited upside today. Don't try to catch it.")
        else:
            out["Selloff_Type"] = "Holding"
            out["Cycle_Note"] = ("Peaked " + peak_time + " and pulling back; undecided - wait for either a VWAP reclaim "
                                 "(bounce) or a break of the session low (more downside).")
    else:
        tr = t.trend[-1]
        out["Cycle_Note"] = ("Still trending up and has not peaked: trail the stop, let the targets work."
                             if tr == "Bullish" else "Trending down from the open: wait, no long setup yet."
                             if tr == "Bearish" else "Sideways / building: wait for the dip into the buy zone.")
    return out


def intraday_analyze(bars, plan, today, chase_mode, atr, lookback):
    r = timing_profile(bars, today, lookback)
    ph = rstr(plan, "Session_Phase")
    if ph in ("pre", "post"):
        r.update(extended_profile(bars, today, ph, lookback))
    s = today_session(bars, today)
    r.update(live_state(s, plan, chase_mode, atr))
    r.update(trend_cycle(s))
    if r["Selloff_Type"] == "Bounce likely" and truthy(r["Bounce_Window"]):
        r["Cycle_Note"] = r["Cycle_Note"] + " A second push usually comes around " + r["Bounce_Window"] + "."
    return r
