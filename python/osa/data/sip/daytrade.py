# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""daytrade: the day trade lists: the blended day list (build: first score, bar pool, extended hours move, score,
plan, regression, technical gate, gainer / news / pick / ETF / premium spots, intraday timing) and the pre-market /
after-hours session list (session_list). Rows are dicts with the run's Python semantics (base.py); a pick's 5 minute
bars are kept beside its row (Pool.bars)."""
import math
import re
import sys

from osa.data.sip.base import (NAN, ascii_lower, close_min, div, f, f0, fk, fmtf, fmtpf, for_, get, is_num, jbool,
                                jnum, jstr, local, max_high, next_bday, prev_bday, pct, py_round, pystr, r4or2, rstr,
                                trading_day, truthy, vol_sum, weekday, where, ymd, ymd_iso)
from osa.data.sip.etf import EtfRule, etf_ticker
from osa.data.sip.intraday import extended_profile, ext_prefix, intraday_analyze
from osa.data.sip.regress import sip_row
from osa.data.sip.select import up_rating
from osa.data.sip.tech import SPANS, session_bars, tech_evaluate

NEWS_SCORES = {"explode": 3, "up_lot": 2, "up_little": 1, "down_little": -1, "down_lot": -2, "dumped": -3}


def down_rating(r):
    return r in ("down_lot", "dumped")


def up_rating_of(r):
    v = get(r, "News_Hot_Rating")
    return isinstance(v, str) and up_rating(v)


def down_rating_of(r):
    v = get(r, "News_Hot_Rating")
    return isinstance(v, str) and down_rating(v)


def session_label(p):
    return "Pre-market" if p == "pre" else "After hours" if p == "post" else "Market hours"


def session_by(p):
    return "9:25 AM (or carry it into the open with a stop)" if p == "pre" else "7:55 PM"


def steps(v, st):
    if v is None:
        return 0.0
    for a, b in st:
        if v >= a:
            return b
    return 0.0


def _st(pairs):
    return [(float(a), float(b)) for a, b in pairs]


class DTParams:
    """The day trade lists' live rules: the params file's "sip" block (settings.model_params.sip)."""

    def __init__(self):
        self.dt_move_steps = _st([(0.12, 25), (0.08, 20), (0.05, 14), (0.03, 8), (0, 3)])
        self.dt_volume_steps = _st([(5, 15), (3, 12), (2, 9), (1.5, 5)])
        self.dt_catalyst_tagged, self.dt_catalyst_news, self.dt_catalyst_earnings, self.dt_catalyst_max = 15.0, 8.0, 10.0, 15.0
        self.dt_momentum_ext_steps = _st([(0.05, 15), (0.02, 10), (0.000001, 5)])
        self.dt_momentum_close_steps = _st([(0.8, 8), (0.6, 4)])
        self.dt_setup_points, self.dt_setup_scale = 10.0, 40.0
        self.dt_small_float, self.dt_small_float_points, self.dt_short_float = 20e6, 5.0, 0.15
        self.dt_short_points, self.dt_squeeze_max = 5.0, 10.0
        self.dt_price_bands = []   # [(low, high, points)]; none: no price points
        self.dt_rsi_overbought, self.dt_rsi_penalty, self.dt_gap_adr_x, self.dt_gap_penalty = 85.0, 8.0, 2.0, 8.0
        self.dt_ah_fade, self.dt_ah_penalty = -0.03, 15.0
        self.dt_dilution_penalty, self.dt_bearish_penalty, self.dt_high_risk_penalty = 15.0, 10.0, 15.0
        self.dt_high_risk_warnings = 2.0
        self.dt_pre_market_ext, self.dt_session_rvol, self.entry_full_score, self.entry_full_rr = 0.02, 1.5, 55.0, 1.5
        self.toxicity_scoring = "info"
        self.open_gainer_carry = True
        self.provisional_bar = True
        self.plan_add_atr, self.plan_stop_atr, self.plan_t1_atr, self.plan_t_step_atr = 0.1, 0.25, 0.25, 0.1
        self.session_move_steps = _st([(0.20, 35), (0.10, 30), (0.05, 22), (0.02, 14), (0.000001, 6)])
        self.session_catalyst, self.session_day_weight, self.session_news_weight = 10.0, 0.5, 0.5
        self.sl_dip_share, self.sl_dip_fallback, self.sl_swing_share, self.sl_swing_fallback = 0.5, 0.01, 0.5, 0.04
        self.sl_dip_min, self.sl_dip_max, self.sl_swing_min, self.sl_swing_max = 0.003, 0.08, 0.01, 0.25
        self.sl_stop_swing, self.sl_stop_min, self.sl_add = 0.6, 0.015, 0.4
        self.sl_targets = [0.5, 1.0, 1.5, 2.0]
        self.etf_pool_3x = ["SOXL", "SOXS", "TECL", "TECS", "TQQQ", "SQQQ", "SPXL", "SPXS", "UPRO", "SPXU", "UDOW",
                            "SDOW", "TNA", "TZA", "URTY", "SRTY", "LABU", "LABD", "FNGU", "FNGD", "BULZ", "BERZ", "GDXU",
                            "GDXD", "YINN", "YANG", "OILU", "OILD", "NRGU", "WTID", "FAS", "FAZ", "DPST", "EDC", "EDZ",
                            "TMF", "TMV", "DRN", "DRV", "CURE", "PILL", "NAIL", "RETL", "KORU", "WEBL", "DFEN", "SHNY",
                            "HIBS", "UTSL", "JETD"]
        self.etf_allowlist, self.etf_denylist = [], []
        self.etf_max_age_hours = 36.0
        self.etf_list_rule = False
        self.etf_spots, self.etf_spot_min_change = 2.0, 0.05
        self.premium_seed = ["PLTR", "ALAB", "NVDA", "AMD", "AVGO", "TSLA", "META", "MU", "SMCI", "ARM", "COIN", "MSTR"]
        self.premium_allowlist, self.premium_denylist = [], []
        self.premium_min_price, self.premium_min_atr_usd, self.premium_min_dollar_volume = 20.0, 4.0, 500000000.0
        self.premium_min_market_cap, self.premium_max_age_hours = 2000000000.0, 84.0
        self.premium_from_universe = True
        self.premium_spots, self.premium_vwap_closes, self.premium_range_points, self.premium_range_cap_usd = 3.0, 2.0, 5.0, 5.0
        self.premium_spots_reserved, self.premium_min_room_usd = 2.0, 4.0
        self.premium_stop_atr, self.premium_stop_daily_atr = 0.5, 0.25
        self.premium_regime = "on"
        self.premium_regime_breadth, self.premium_regime_spy_crash, self.premium_regime_group_crash = 0.5, -0.015, -0.04
        self.premium_regime_sync_share, self.premium_regime_sync_bars = 0.6, 6.0
        self.premium_regime_symbols = ["SPY", "QQQ", "SOXX"]
        self.premium_regime_spy = "up_or_vwap"
        self.premium_start = "09:45"
        self.premium_crowded = ["NVDA", "AMD", "MU", "AVGO", "ALAB", "CRDO", "ARM", "MRVL", "SMCI", "LITE", "SNDK",
                                "INTC", "NBIS", "CRWV", "SOXX"]
        self.price_tier_max = 0.0   # 0: no price tier
        self.price_tier_sessions = "all"
        self.price_tier_exempt = "gainer,news,etf,pick"
        self.pick_slots, self.pick_min_score = 3.0, 0.0

    _NUMS = ("dt_catalyst_tagged", "dt_catalyst_news", "dt_catalyst_earnings", "dt_catalyst_max", "dt_setup_points",
             "dt_setup_scale", "dt_small_float", "dt_small_float_points", "dt_short_float", "dt_short_points",
             "dt_squeeze_max", "dt_rsi_overbought", "dt_rsi_penalty", "dt_gap_adr_x", "dt_gap_penalty", "dt_ah_fade",
             "dt_ah_penalty", "dt_dilution_penalty", "dt_bearish_penalty", "dt_high_risk_penalty",
             "dt_high_risk_warnings", "dt_pre_market_ext", "dt_session_rvol", "entry_full_score", "entry_full_rr",
             "plan_add_atr", "plan_stop_atr", "plan_t1_atr", "plan_t_step_atr", "session_catalyst",
             "session_day_weight", "session_news_weight", "sl_dip_share", "sl_dip_fallback", "sl_swing_share",
             "sl_swing_fallback", "sl_dip_min", "sl_dip_max", "sl_swing_min", "sl_swing_max", "sl_stop_swing",
             "sl_stop_min", "sl_add")
    _NUMS2 = ("premium_min_price", "premium_min_atr_usd", "premium_min_dollar_volume", "premium_min_market_cap",
              "premium_max_age_hours", "premium_spots", "premium_vwap_closes", "premium_range_points",
              "premium_range_cap_usd", "price_tier_max", "premium_spots_reserved", "premium_min_room_usd",
              "premium_stop_atr", "premium_stop_daily_atr", "premium_regime_breadth", "premium_regime_spy_crash",
              "premium_regime_group_crash", "premium_regime_sync_share", "premium_regime_sync_bars")

    def load(self, j):
        if not isinstance(j, dict):
            return

        def num(k):
            if is_num(j.get(k)):
                setattr(self, k, float(j[k]))

        def st(k):
            v = j.get(k)
            if not isinstance(v, list):
                return
            o = [(float(p[0]), float(p[1])) for p in v if isinstance(p, list) and len(p) == 2]
            if o:
                setattr(self, k, o)

        def tickers(k):
            v = j.get(k)
            if not isinstance(v, list):
                return
            o = []
            for t in v:
                if isinstance(t, str):
                    u = etf_ticker(t)
                    if u not in o:
                        o.append(u)
            setattr(self, k, o)

        def text(k):
            if isinstance(j.get(k), str):
                setattr(self, k, j[k])

        def flag(k):
            if isinstance(j.get(k), bool):
                setattr(self, k, j[k])
        for k in ("dt_move_steps", "dt_volume_steps", "dt_momentum_ext_steps", "dt_momentum_close_steps",
                  "session_move_steps"):
            st(k)
        for k in self._NUMS:
            num(k)
        if isinstance(j.get("dt_price_bands"), list):
            self.dt_price_bands = [(float(x[0]), float(x[1]), float(x[2])) for x in j["dt_price_bands"]
                                   if isinstance(x, list) and len(x) == 3]
        for k in ("etf_pool_3x", "etf_allowlist", "etf_denylist"):
            tickers(k)
        num("etf_max_age_hours")
        flag("etf_list_rule")
        for k in ("pick_slots", "pick_min_score", "etf_spots", "etf_spot_min_change"):
            num(k)
        for k in ("premium_seed", "premium_allowlist", "premium_denylist"):
            tickers(k)
        for k in self._NUMS2:
            num(k)
        tickers("premium_regime_symbols")
        tickers("premium_crowded")
        for k in ("premium_regime", "premium_regime_spy", "premium_start"):
            text(k)
        flag("premium_from_universe")
        text("price_tier_sessions")
        text("price_tier_exempt")
        text("toxicity_scoring")
        flag("open_gainer_carry")
        flag("provisional_bar")
        v = j.get("sl_targets")
        if isinstance(v, list) and len(v) == 4:
            self.sl_targets = [float(x) for x in v]


_DT = [DTParams()]


def DT():
    return _DT[0]


def reset_dt(block=None):
    """no state from an earlier run: the defaults, then the run's model_params.sip block"""
    _DT[0] = DTParams()
    if block is not None:
        _DT[0].load(block)


def capped_num(cap, v):
    """min(cap, v) as Python keeps it: v (an int when whole) under the cap, the (float) cap at it"""
    if v < cap:
        return int(v) if (v == math.floor(v) and abs(v) < 9e15) else v
    return float(cap)


class Clock:
    """the run's time, US Eastern"""

    def __init__(self):
        self.now_s = 0.0
        self.day = self.minute = self.wday = 0
        self.close = 16 * 60    # A161: the day's close minute (780 on an early close day; 960 on a non-trading day)
        self.trading = True     # A161: the day is a trading day

    @classmethod
    def from_ns(cls, now_ns):
        c = cls()
        c.now_s = float(now_ns) / 1e9
        lt = local(int(math.floor(c.now_s)))
        c.day = ymd(lt)
        c.minute = lt.hour * 60 + lt.minute
        c.wday = weekday(c.day)
        c.trading = trading_day(c.day)
        c.close = close_min(c.day) if c.trading else 16 * 60
        return c


def session_phase_of(c):
    """A161: the regular session ends at the day's close (13:00 on 12/24)"""
    return "pre" if c.minute < 9 * 60 + 30 else "regular" if c.minute < c.close else "post"


def next_session(c):
    """(the plan's session day, 'today' / 'next session'); A161: "today" only on a trading day before its close"""
    if c.wday < 5 and c.trading and c.minute < c.close:
        return c.day, "today"
    return next_bday(c.day), "next session"


def earnings_timing(epoch_v, session_day):
    e = f(epoch_v)
    if e is None:
        return ""
    lt = local(int(math.floor(e)))
    m, d = lt.hour * 60 + lt.minute, ymd(lt)
    if d == session_day:
        return "before open" if m < 570 else "after close" if m >= close_min(d) else "during the session"
    if d == prev_bday(session_day) and m >= close_min(d):   # A161: that day's close
        return "yesterday after close"
    return ""


def extended_hours(bars):
    out = {"AH_Last": NAN, "AH_Change": NAN, "PM_Last": NAN, "PM_Change": NAN, "PM_High": NAN,
           "Last_Hour_Volume_Ratio": NAN, "Regular_Close": NAN}
    if not bars:
        return out
    # A276: the regular session to the day's close (13:00 on an early close day), the after hours from it
    regular = where(bars, lambda b: 570 <= b.minute < close_min(b.day))
    if not regular:
        return out
    last_day = regular[-1].day
    session = [b for b in regular if b.day == last_day]
    close = session[-1].c
    out["Regular_Close"] = close
    last_close = close_min(last_day)
    after = [b for b in bars if b.day == last_day and b.minute >= last_close]
    if after:
        ah = after[-1].c
        out["AH_Last"] = ah
        out["AH_Change"] = div(ah, close) - 1
    later = [b for b in bars if b.day > last_day and b.minute < 570]
    if later:
        pm = later[-1].c
        out["PM_Last"] = pm
        out["PM_High"] = max_high(later)
        out["PM_Change"] = div(pm, close) - 1
    hourly = vol_sum(session) / max(float(len(session)) / 12, 1.0)
    last_hour = vol_sum([b for b in session if b.minute >= last_close - 60])   # A276
    out["Last_Hour_Volume_Ratio"] = last_hour / hourly if hourly else NAN
    return out


DILUTION_RE = re.compile(r"offering|dilut|warrant|reverse split|shelf|at-the-market|\bATM\b|private placement",
                         re.I | re.A)


def ext_move_of(r):
    a, b = fk(r, "PM_Change"), fk(r, "AH_Change")
    if a is not None and b is not None:
        return max(a, b)
    return a if a is not None else b


def dt_score(row):
    P = DT()
    ext = ext_move_of(row)
    price = for_(row, "Reference_Price", for_(row, "Close", 0.0))
    earnings = pystr(get(row, "Earnings_Timing")) if truthy(get(row, "Earnings_Timing")) else ""
    parts = {}
    parts["DT_Move"] = steps(fk(row, "Runup_P70"), P.dt_move_steps)
    parts["DT_Volume"] = steps(fk(row, "RVOL"), P.dt_volume_steps)
    cat = (P.dt_catalyst_tagged if truthy(get(row, "Tagged_News_Count")) else
           P.dt_catalyst_news if truthy(get(row, "News_Count")) else 0.0)
    parts["DT_Catalyst"] = capped_num(P.dt_catalyst_max, cat + (0.0 if not earnings else P.dt_catalyst_earnings))
    parts["DT_Momentum"] = (steps(ext, P.dt_momentum_ext_steps) if (ext is not None and ext > 0)
                            else steps(fk(row, "Close_Location"), P.dt_momentum_close_steps))
    parts["DT_Setup"] = (py_round(P.dt_setup_points * f0(row, "Setup_Score") / P.dt_setup_scale, 1)
                         if rstr(row, "Side") == "Long" else 0.0)
    parts["DT_Squeeze"] = capped_num(P.dt_squeeze_max,
                                     (P.dt_small_float_points if for_(row, "Float_Shares", 1e12) < P.dt_small_float else 0.0) +
                                     (P.dt_short_points if f0(row, "Short_Percent_Of_Float") >= P.dt_short_float else 0.0))
    pts = 0.0
    for lo, hi, p in P.dt_price_bands:
        if lo <= price < hi:
            pts = p
            break
    parts["DT_Price"] = pts

    warnings = []
    penalty = 0.0
    rsi = fk(row, "RSI_14")
    if rsi is not None and rsi >= P.dt_rsi_overbought:
        warnings.append("Overbought (RSI " + fmtf(rsi, 0) + "): it can reverse fast; take profits early")
        penalty += P.dt_rsi_penalty
    adr = fk(row, "ADR_Pct")
    if ext is not None and adr is not None and adr and ext >= P.dt_gap_adr_x * adr:
        warnings.append("Gap of " + pct(ext, 0, True) + " is more than two average days: gap-and-fade risk, do not "
                        "chase the open")
        penalty += P.dt_gap_penalty
    ah = fk(row, "AH_Change")
    if ah is not None and ah <= P.dt_ah_fade and f0(row, "Change") > 0:
        warnings.append("Fading after hours (" + pct(ah, 1, True) + ") after an up day: buyers are leaving")
        penalty += P.dt_ah_penalty
    headline = ((pystr(get(row, "Latest_News")) if truthy(get(row, "Latest_News")) else "") + " " +
                (pystr(get(row, "News_Tags")) if truthy(get(row, "News_Tags")) else ""))
    tox_penalty = 0.0
    if DILUTION_RE.search(headline):
        warnings.append("Offering / dilution news: new shares usually push the price down - sell into strength")
        tox_penalty += P.dt_dilution_penalty
    if rstr(row, "Direction") == "Bearish":
        warnings.append("The daily trend is bearish: only a quick bounce trade, no holding")
        penalty += P.dt_bearish_penalty
    risk_penalty = penalty + tox_penalty
    if P.toxicity_scoring == "penalty":
        penalty += tox_penalty
    total = 0.0
    for v in parts.values():
        total += float(v)
    total = max(0.0, total - penalty)
    news_pts = min(total, max(0.0, float(parts["DT_Catalyst"]) - (0.0 if not earnings else P.dt_catalyst_earnings)))
    risk = ("High" if (risk_penalty >= P.dt_high_risk_penalty or float(len(warnings)) >= P.dt_high_risk_warnings)
            else "Moderate" if warnings else "Low")
    sessions = []
    if (ext is not None and ext >= P.dt_pre_market_ext) or earnings in ("before open", "yesterday after close"):
        sessions.append("Pre-market")
    if ((rstr(row, "Side") == "Long" and f0(row, "RVOL") >= P.dt_session_rvol) or rstr(row, "Breakout") == "Up" or
            earnings == "during the session" or not sessions):
        sessions.append("Market hours")
    if earnings == "after close":
        sessions.append("After hours")
    out = {"Day_Trade_Score": py_round(total, 1), "DT_Penalty": penalty, "DT_Tox_Penalty": tox_penalty}
    out.update(parts)
    out["News_Points"] = py_round(news_pts, 1)
    out["Tech_Points"] = py_round(total - news_pts, 1)
    out["Collapse_Risk"] = risk
    out["Warnings"] = warnings
    out["Sessions"] = sessions
    return out


def entry_style(row, plan, selloff=""):
    buy1, add, stop = fk(plan, "Buy_Start"), fk(plan, "Add_Price"), fk(plan, "Stop_Exit")
    if buy1 is None:
        return {"Entry_Style": "", "Entry_Style_Note": ""}
    if selloff == "Exhausted":
        return {"Entry_Style": "Hold off",
                "Entry_Style_Note": "Sell-off looks exhausted: no bounce edge right now. Don't start a position - wait "
                                    "for sellers to dry up and a VWAP reclaim, or move on."}
    score = f0(row, "Day_Trade_Score")
    rr = fk(row, "Reward_Risk")
    bearish = rstr(row, "Direction") == "Bearish"
    full = (rstr(row, "Collapse_Risk") == "Low" and score >= DT().entry_full_score and not bearish and
            (rr is None or rr >= DT().entry_full_rr))
    if selloff == "Bounce likely":
        full = True

    def s2(v):
        return fmtf(v, 2) if v is not None else "None"
    if full:
        return {"Entry_Style": "Full size",
                "Entry_Style_Note": "High-conviction bounce: take your full planned size at " + s2(buy1) + " in one "
                                    "entry, not a scale-in. If it loses " + s2(stop) + " exit in full and only re-enter "
                                    "lower on a fresh bounce - never add to a loser."}
    return {"Entry_Style": "Scale in",
            "Entry_Style_Note": "Uncertain bounce: scale in to remediate your cost per share. Buy a small first piece "
                                "(about a third) at " + s2(buy1) + ", add about a third at " + s2(add) + ", keep a third "
                                "for a flush toward " + s2(stop) + ". A small size chunked down lowers your average "
                                "cost - cost-per-share remediation, not averaging down a full position - and the whole "
                                "position still exits at " + s2(stop) + "."}


PLAN_LEVELS = ("Buy_Start", "Add_Price", "Stop_Exit", "Sell_Target_1", "Sell_Target_2", "Sell_Target_3",
               "Sell_Target_4")


def _pt(x):
    return fmtf(x, 4 if abs(x) < 1 else 2)


def plan_problem(lv, stop_raw=NAN):
    """"" when a long plan can be traded (every level over 0, Stop_Exit < Buy_Start < Sell_Target_1 <=
    Sell_Target_2), else the reason"""
    missing = [k for k in ("Buy_Start", "Stop_Exit", "Sell_Target_1", "Sell_Target_2") if fk(lv, k) is None]
    if missing:
        return "no " + ", ".join(missing)
    why = []
    if stop_raw == stop_raw and stop_raw <= 0:
        why.append("stop " + _pt(stop_raw) + " at or under 0")
    low = []
    for k in PLAN_LEVELS:
        v = fk(lv, k)
        if v is not None and v <= 0:
            low.append(k + " " + _pt(v))
    if low:
        why.append("at or under 0: " + ", ".join(low))
    buy, stop, t1, t2 = fk(lv, "Buy_Start"), fk(lv, "Stop_Exit"), fk(lv, "Sell_Target_1"), fk(lv, "Sell_Target_2")
    if stop >= buy:
        why.append("stop " + _pt(stop) + " at or above the buy " + _pt(buy))
    if t1 <= buy:
        why.append("Target 1 " + _pt(t1) + " at or under the buy " + _pt(buy))
    if t2 < t1:
        why.append("Target 2 " + _pt(t2) + " under Target 1 " + _pt(t1))
    return "; ".join(why)


def no_plan_log(r, where_, why):
    sys.stderr.write("osa_sip_run: " + rstr(r, "Ticker") + ": no plan (" + where_ + "): " + why + "\n")


def no_plan(r, where_):
    """a bad plan is taken off the row (no Buy_Start: no list, no trade), its reason kept in Plan_Problem"""
    why = rstr(r, "Plan_Problem")
    if not why and truthy(get(r, "Buy_Start")):
        why = plan_problem(r)
    if not why:
        return False
    for k in PLAN_LEVELS + ("Average_Entry", "Gain_To_Peak_Pct", "Gain_To_T2_From_Average_Pct",
                            "Risk_From_Average_Pct", "Reward_Risk", "Resistance", "Entry_Style", "Entry_Style_Note",
                            "Exit_Rules"):
        r.pop(k, None)
    r["Plan_Problem"] = why
    no_plan_log(r, where_, why)
    return True


def dt_plan(row):
    p0 = fk(row, "Reference_Price")
    if p0 is None or not p0:
        p0 = fk(row, "Close")
    atr = f0(row, "ATR_14")

    def g(k):
        return max(f0(row, k), 0.0)
    if p0 is None or not p0:
        return {}
    P = DT()
    buy1 = p0 * (1 - g("Dip_P40"))
    add = min(p0 * (1 - g("Dip_P75")), buy1 - P.plan_add_atr * atr)
    stop = min(p0 * (1 - g("Dip_P90")), add - P.plan_stop_atr * atr)
    t = [p0 * (1 + g(k)) for k in ("Runup_P50", "Runup_P70", "Runup_P85", "Runup_P95")]
    t[0] = max(t[0], buy1 + P.plan_t1_atr * atr)
    for i in range(1, 4):
        t[i] = max(t[i], t[i - 1] + P.plan_t_step_atr * atr)
    avg = (buy1 + add) / 2
    res = []
    for k in ("High_20", "High_52W", "PM_High"):
        v = fk(row, k)
        if v is not None and v and t[0] < v < t[3]:
            res.append(v)
    res.sort()
    out = {"Reference_Price": r4or2(p0), "Buy_Start": r4or2(buy1), "Add_Price": r4or2(add),
           "Stop_Exit": r4or2(max(stop, 0.0001)), "Average_Entry": r4or2(avg)}   # one tick floor
    for i in range(4):
        out["Sell_Target_%d" % (i + 1)] = r4or2(t[i])
    why = plan_problem(out, stop)
    if why:
        return {"Plan_Problem": why}
    out["Gain_To_Peak_Pct"] = py_round(div(t[3], buy1) - 1, 4)
    out["Gain_To_T2_From_Average_Pct"] = py_round(div(t[1], avg) - 1, 4)
    out["Risk_From_Average_Pct"] = py_round(1 - div(stop, avg), 4)
    out["Resistance"] = NAN if not res else py_round(res[0], 2)
    risk = avg - stop
    out["Reward_Risk"] = py_round((t[1] - avg) / risk, 2) if risk > 0 else NAN
    out.update(entry_style(row, out))
    return out


_DAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def day_text(d):
    """f"{day:%a %b} {day.day}" """
    return _DAYS[weekday(d)] + " " + _MONTHS[d // 100 % 100 - 1] + " " + str(d % 100)


def _f2(r, k):
    return fmtf(f(get(r, k)) if f(get(r, k)) is not None else NAN, 2)


def exit_rules(row, session_day):
    rules = ["EXIT the whole position if it trades below " + _f2(row, "Stop_Exit") + " - never add below it: " +
             _f2(row, "Add_Price") + " is the lowest cost-remediation add, past the stop the trade is wrong, not "
             "cheaper.",
             "After Target 2 (" + _f2(row, "Sell_Target_2") + ") move the stop up to your blended cost (" +
             _f2(row, "Average_Entry") + "): never let a winner turn into a loss."]
    r = fk(row, "Resistance")
    if r is not None and r:
        rules.append("Expect sellers near " + fmtf(r, 2) + " (recent high): take profits into it.")
    s = get(row, "Sessions")
    ah = isinstance(s, list) and any(x == "After hours" for x in s)
    rules.append("It is a day trade: be out " + ("by 7:55 PM (after hours)" if ah else "by 3:55 PM") + " on " +
                 day_text(session_day) + ", win or lose.")
    return rules


class Pool:
    """the rows of one list and their 5 minute bars"""

    def __init__(self):
        self.rows = []
        self.bars = {}      # by ticker; present = the row has bars (possibly empty)

    def bars_of(self, r):
        return self.bars.get(rstr(r, "Ticker"))

    def copy(self):
        p = Pool()
        p.rows = [dict(r) for r in self.rows]
        p.bars = self.bars
        return p


def session_move(r, phase, P):
    m = fk(r, "PM_Change") if phase == "pre" else fk(r, "AH_Change") if phase == "post" else None
    if m is not None:
        return m
    b = P.bars_of(r)
    if phase == "post" and b:
        return None
    return fk(r, "Gainer_Change")


class DTSettings:
    def __init__(self, st):
        self.st = st if isinstance(st, dict) else {}

    def num(self, k, d):
        return jnum(self.st, k, d)

    def flag(self, k, d):
        return jbool(self.st, k, d)

    def text(self, k, d):
        return jstr(self.st, k, d)


def is_pick(r):
    v = get(r, "Pick_Source")
    return isinstance(v, str) and bool(v)


def price_floor(r, S):
    fl = S.num("min_price", 0.0)
    if S.flag("news_hot", True) and up_rating_of(r):
        fl = min(fl, S.num("news_min_price", fl))
    if fk(r, "Gainer_Change") is not None or is_pick(r):
        fl = min(fl, S.num("gainers_min_price", fl))
    return fl


def news_blocked(r, S):
    return S.flag("news_hot", True) and S.flag("news_hot_block_down", True) and down_rating_of(r)


def sort_by(v, P, key):
    v.sort(key=lambda i: (-f0(P.rows[i], key), rstr(P.rows[i], "Ticker")))


def session_gainer_slots(S):
    v = S.num("session_gainer_slots", -1)
    return int(S.num("daytrade_gainer_slots", 0)) if v < 0 else int(v)


class ProvBar:
    def __init__(self):
        self.date = ""
        self.o = self.h = self.l = self.c = NAN
        self.v = 0.0


def provisional_bar(bars, c):
    """today's daily bar so far from the 5 minute bars (NaN skipped)"""
    pb = ProvBar()
    on = False
    for b in bars:
        if b.day != c.day:
            continue
        if not on:
            pb.o = b.o
            on = True
        if b.h == b.h and not (pb.h >= b.h):
            pb.h = b.h
        if b.l == b.l and not (pb.l <= b.l):
            pb.l = b.l
        pb.c = b.c
        if b.v == b.v:
            pb.v += b.v
    if not on:
        return None
    pb.date = ymd_iso(c.day)
    return pb


def open_carry_move(bars, c, interval_min):
    """the 9:30 run: the last price against the previous session's regular close; else None"""
    if not bars or c.minute < 570 or c.minute >= c.close:   # A276: the day's close
        return None
    on = False
    last = prev = NAN
    for b in bars:
        if b.day == c.day:
            on = True
            last = b.c
            if b.minute >= 570 and b.minute + interval_min <= c.minute:
                return None
        elif b.day < c.day and 570 <= b.minute < close_min(b.day):
            prev = b.c
    if not on or not (prev == prev):
        return None
    if not prev:
        return None
    return last / prev - 1


def interval_minutes(iv):
    d = "".join(ch for ch in iv if "0" <= ch <= "9")
    return int(d) if d else 5


def _cut(v, n):
    return v[:max(0, n)]


def hold_gainer_slots(keep, pool, P, phase, S, slots=-1, key="Day_Trade_Score", min_move=NAN, screened_only=False):
    if slots < 0:
        slots = int(S.num("daytrade_gainer_slots", 0))
    top = int(S.num("daytrade_top", 10))
    carry = phase == "regular" and DT().open_gainer_carry
    if slots <= 0 or (phase == "regular" and not carry):
        return keep

    def move(r):
        return fk(r, "_carry_move") if carry else session_move(r, phase, P)

    def mv0(i):
        m = move(P.rows[i])
        return m if m is not None else 0.0
    floor = min_move if min_move == min_move else S.num("movers_min_change", 0.02)
    ranked = [i for i in pool if truthy(get(P.rows[i], "Buy_Start")) and mv0(i) >= floor and
              (not screened_only or fk(P.rows[i], "Gainer_Change") is not None)]
    ranked.sort(key=lambda i: (-mv0(i), rstr(P.rows[i], "Ticker")))
    held = _cut(ranked, min(slots, top))
    if not held:
        return keep
    label = "After hours" if phase == "post" else "Pre-market"
    for i in held:
        r = P.rows[i]
        r["Gainer_Slot"] = True
        s = [label]
        if isinstance(r.get("Sessions"), list):
            s += [x for x in r["Sessions"] if x != label]
        r["Sessions"] = s
    hs = set(held)
    others = [i for i in keep if i not in hs]
    sort_by(others, P, key)
    out = list(held) + _cut(others, top - len(held))
    sort_by(out, P, key)
    return out


def hold_news_slots(keep, cands, P, key, S):
    slots, top = int(S.num("daytrade_news_slots", 0)), int(S.num("daytrade_top", 10))
    if slots <= 0 or not S.flag("news_hot", True):
        return keep
    floor = S.num("news_hot_min_score", 35.0)
    hot = [i for i in cands if up_rating_of(P.rows[i]) and truthy(get(P.rows[i], "Buy_Start")) and
           f0(P.rows[i], key) >= floor and not news_blocked(P.rows[i], S)]
    hot.sort(key=lambda i: (-NEWS_SCORES[rstr(P.rows[i], "News_Hot_Rating")], -f0(P.rows[i], key),
                            rstr(P.rows[i], "Ticker")))
    if len(hot) > min(slots, top):
        hot = _cut(hot, min(slots, top))
    if not hot:
        return keep
    for i in hot:
        P.rows[i]["News_Slot"] = True
    hs = set(hot)
    fixed = [i for i in keep if truthy(get(P.rows[i], "Gainer_Slot")) and i not in hs]
    others = [i for i in keep if i not in hs and not truthy(get(P.rows[i], "Gainer_Slot"))]
    sort_by(others, P, key)
    out = hot + fixed + _cut(others, top - len(hot) - len(fixed))
    if len(out) > top:
        out = _cut(out, top)
    sort_by(out, P, key)
    return out


def hold_pick_slots(keep, cands, P, key, S):
    slots, top = int(DT().pick_slots), int(S.num("daytrade_top", 10))
    if slots <= 0:
        return keep
    floor = DT().pick_min_score
    kept = set(keep)
    picks = [i for i in cands if is_pick(P.rows[i]) and i not in kept and truthy(get(P.rows[i], "Buy_Start")) and
             f0(P.rows[i], key) >= floor and not news_blocked(P.rows[i], S)]

    def manual(i):
        return rstr(P.rows[i], "Pick_Source").startswith("manual:")
    picks.sort(key=lambda i: (not manual(i), -f0(P.rows[i], "Pick_Priority"), -f0(P.rows[i], key),
                              rstr(P.rows[i], "Ticker")))
    if len(picks) > min(slots, top):
        picks = _cut(picks, min(slots, top))
    if not picks:
        return keep
    for i in picks:
        P.rows[i]["Pick_Slot"] = True

    def held(i):
        r = P.rows[i]
        return truthy(get(r, "Gainer_Slot")) or truthy(get(r, "News_Slot")) or truthy(get(r, "Pick_Slot"))
    fixed = [i for i in keep if held(i)]
    others = [i for i in keep if not held(i)]
    sort_by(others, P, key)
    out = picks + fixed + _cut(others, top - len(picks) - len(fixed))
    if len(out) > top:
        out = _cut(out, top)
    sort_by(out, P, key)
    return out


def tech_gate(rows, P, phase, S, ts, c):
    keep = []
    for i in rows:
        r = P.rows[i]
        tp = rstr(r, "_tech_phase") if "_tech_phase" in r else phase
        if "Tech_Pass" not in r or tp != phase:
            r.update(tech_evaluate(r, phase, ts, int(c.now_s), c.day, P.bars_of(r)))
            r["_tech_phase"] = phase
        if truthy(get(r, "Tech_Pass")) or not ts.gate:
            keep.append(i)
    return keep


def session_score(r, phase, P):
    move = session_move(r, phase, P)
    e = pystr(get(r, "Earnings_Timing")) if truthy(get(r, "Earnings_Timing")) else ""
    mp = steps(move, DT().session_move_steps) if (move is not None and move > 0) else 0.0
    cat = (e in ("before open", "yesterday after close")) if phase == "pre" else e == "after close"
    ds = r["Day_Score"] if "Day_Score" in r else get(r, "Day_Trade_Score")
    fd = f(ds)
    base = DT().session_day_weight * (fd if fd is not None else 0.0)
    total = py_round(min(100.0, base + mp + (DT().session_catalyst if cat else 0.0)), 1)
    news = py_round(min(total, DT().session_news_weight * f0(r, "News_Points")), 1)
    return {"Session_Score": total, "Session_Move": move, "News_Points": news,
            "Tech_Points": py_round(total - news, 1)}


def x_score(r, S, key):
    """x_score (settings, ticker -> 0..100; a core with sel_universe hourly_volume): the rank in place of the score; a
    stock it does not name ranks 0. Absent: the scores as they are."""
    xs = S.st.get("x_score")
    if not isinstance(xs, dict):
        return
    v = xs.get(rstr(r, "Ticker"))
    r[key] = float(v) if is_num(v) else 0.0


def session_levels(r, phase):
    p = ext_prefix(phase)
    ref = fk(r, p + "_Last")
    if ref is None or not ref:
        return {}
    dip, swing = fk(r, p + "_Dip_Pct"), fk(r, p + "_Swing_Pct")
    learned = dip is not None and swing is not None
    P = DT()
    d = dip if dip is not None else P.sl_dip_share * for_(r, "Dip_P40", P.sl_dip_fallback)
    s = swing if swing is not None else P.sl_swing_share * for_(r, "Runup_P50", P.sl_swing_fallback)
    d = min(max(d, P.sl_dip_min), P.sl_dip_max)
    s = min(max(s, P.sl_swing_min), P.sl_swing_max)
    buy1 = ref * (1 - d)
    stop = buy1 * (1 - max(P.sl_stop_swing * s, P.sl_stop_min))
    add = buy1 - P.sl_add * (buy1 - stop)
    t = [buy1 * (1 + P.sl_targets[i] * s) for i in range(4)]
    avg = (buy1 + add) / 2
    out = {"Reference_Price": r4or2(ref), "Reference_Source": ascii_lower(session_label(phase)),
           "Buy_Start": r4or2(buy1), "Add_Price": r4or2(add), "Stop_Exit": r4or2(max(stop, 0.0001)),
           "Average_Entry": r4or2(avg)}
    for i in range(4):
        out["Sell_Target_%d" % (i + 1)] = r4or2(t[i])
    out["Gain_To_Peak_Pct"] = py_round(div(t[3], buy1) - 1, 4)
    out["Gain_To_T2_From_Average_Pct"] = py_round(div(t[1], avg) - 1, 4)
    out["Risk_From_Average_Pct"] = py_round(1 - div(stop, avg), 4)
    out["Session_Levels"] = "learned" if learned else "daily"
    out["Reward_Risk"] = py_round((t[1] - avg) / (avg - stop), 2) if avg > stop else NAN
    why = plan_problem(out, stop)
    return out if not why else {"Plan_Problem": why}


def session_exit_rules(r, phase):
    return ["EXIT if it trades below " + _f2(r, "Stop_Exit") + ". In " + ascii_lower(session_label(phase)) +
            " trading brokers take limit orders only and a stop order does not trigger, so sell with a limit order "
            "at or just under the bid.",
            "After Target 2 (" + _f2(r, "Sell_Target_2") + ") raise your exit to your blended cost (" +
            _f2(r, "Average_Entry") + ").",
            "Spreads are wide and volume thin: never chase, and size smaller than in the regular session.",
            "Be out by " + session_by(phase) + ", win or lose."]


def timing(r, bars, S, c):
    r.update(intraday_analyze(bars, r, c.day, S.text("chase_mode", "halfway"), fk(r, "ATR_14"),
                              int(S.num("intraday_lookback_days", 10))))
    so = get(r, "Selloff_Type")
    r.update(entry_style(r, r, so if isinstance(so, str) else ""))


def _etf_effective(S):
    return S.st["etf_effective"] if "etf_effective" in S.st else None


def etf_spot_set(S):
    if int(DT().etf_spots) <= 0:
        return set()
    etf = EtfRule()
    etf.allowlist, etf.denylist = DT().etf_allowlist, DT().etf_denylist
    etf.set_allowed(_etf_effective(S), DT().etf_max_age_hours)
    return set(etf.allow)


def etf_move(r, phase, P):
    return session_move(r, phase, P) if phase in ("pre", "post") else fk(r, "Change")


def _em0(r, phase, P):
    m = etf_move(r, phase, P)
    return m if m is not None else 0.0


def _held(P, i, kinds):
    r = P.rows[i]
    return any(truthy(get(r, k)) for k in kinds)


_HELD4 = ("Gainer_Slot", "News_Slot", "Pick_Slot", "Etf_Slot")
_HELD5 = _HELD4 + ("Premium_Slot",)


def hold_etf_slots(keep, cands, P, key, S, phase, etfs):
    slots, top = int(DT().etf_spots), int(S.num("daytrade_top", 10))
    if slots <= 0 or not etfs:
        return keep
    floor = DT().etf_spot_min_change
    kept = set(keep)
    cand = [i for i in cands if rstr(P.rows[i], "Ticker") in etfs and i not in kept and
            truthy(get(P.rows[i], "Buy_Start")) and _em0(P.rows[i], phase, P) >= floor and
            not news_blocked(P.rows[i], S)]
    cand.sort(key=lambda i: (-_em0(P.rows[i], phase, P), rstr(P.rows[i], "Ticker")))
    out = list(keep)
    placed = 0
    for ci in cand:
        if placed >= min(slots, top):
            break
        cm = _em0(P.rows[ci], phase, P)
        if len(out) < top:
            out.append(ci)
        else:
            ord_ = [i for i in out if not _held(P, i, _HELD4)]
            sort_by(ord_, P, key)
            victim = None
            for i in reversed(ord_):
                if _em0(P.rows[i], phase, P) < cm:
                    victim = i
                    break
            if victim is None:
                continue
            out[out.index(victim)] = ci
        P.rows[ci]["Etf_Slot"] = True
        placed += 1
    sort_by(out, P, key)
    return out


def premium_listed(S):
    rec = S.st["premium_effective"] if "premium_effective" in S.st else None
    age = get(rec, "age_hours")
    fresh = (isinstance(rec, dict) and bool(rec) and not truthy(get(rec, "error")) and is_num(age) and
             age <= DT().premium_max_age_hours)
    src = []
    if fresh:
        if isinstance(get(rec, "selected"), list):
            src = [t for t in rec["selected"] if isinstance(t, str)]
    else:
        src = list(DT().premium_seed)
    src += DT().premium_allowlist
    return set(t for t in src if t not in DT().premium_denylist)


def premium_row_passes(r):
    D = DT()
    if not D.premium_from_universe or rstr(r, "Ticker") in D.premium_denylist:
        return False
    cl, atr, vol, cap = fk(r, "Close"), fk(r, "ATR_14"), fk(r, "Avg_Volume_20"), fk(r, "Market_Cap")
    if cl is None or atr is None or vol is None or cap is None:
        return False
    return (cl >= D.premium_min_price and atr >= D.premium_min_atr_usd and vol * cl >= D.premium_min_dollar_volume and
            cap >= D.premium_min_market_cap)


def tier_exempt():
    out = set()
    for part in DT().price_tier_exempt.split(","):
        p = part.strip(" \t")
        if p:
            out.add(p)
    return out


def tier_active(phase):
    return DT().price_tier_max > 0 and (DT().price_tier_sessions == "all" or phase == "pre")


def drop_tier(rows, P, phase, etfs):
    if not tier_active(phase):
        return rows
    ex = tier_exempt()
    etf_ok = "etf" in ex
    out = []
    for i in rows:
        r = P.rows[i]
        price = fk(r, "Reference_Price")
        drop = (price is not None and price > DT().price_tier_max and not truthy(get(r, "_premium")) and
                not (etf_ok and rstr(r, "Ticker") in etfs))
        if drop and (("gainer" in ex and fk(r, "Gainer_Change") is not None) or ("news" in ex and up_rating_of(r)) or
                     ("pick" in ex and is_pick(r))):
            drop = False
        if not drop:
            out.append(i)
    return out


def _sess_vwap(s):
    cv = pv = 0.0
    for b in s:
        v = b.v if b.v == b.v else 0.0
        cv += v
        pv += (b.h + b.l + b.c) / 3 * v
    return cv, pv


def vwap_reclaim(bars, phase, c, need):
    sb = session_bars(bars or [], phase, int(c.now_s), c.day)
    if not sb.has_session or len(sb.session) < need + 1:
        return "too few bars for a VWAP reclaim"
    s = sb.session
    n = len(s)
    vol, above = [0.0] * n, [False] * n
    cv = pv = 0.0
    for i in range(n):
        vol[i] = s[i].v if s[i].v == s[i].v else 0.0
        cv += vol[i]
        pv += (s[i].h + s[i].l + s[i].c) / 3 * vol[i]
        above[i] = s[i].c > (pv / cv if cv > 0 else s[i].c)
    streak = 0
    for k in range(n - 1, -1, -1):
        if not above[k]:
            break
        streak += 1
    if streak < need:
        return "%d of %d closes above VWAP" % (streak, need)
    for k in range(1, need + 1):
        if not (s[n - k].l > s[n - k - 1].l):
            return "no higher lows"
    i = n - streak
    if i >= 1 and not (vol[i] > vol[i - 1]):
        return "reclaim bar volume not rising"
    return ""


def premium_refusal(r, phase, P, c):
    move = etf_move(r, phase, P)
    if move is not None and move >= 0:
        return ""
    return vwap_reclaim(P.bars_of(r), phase, c, int(DT().premium_vwap_closes))


def premium_rank(r, key):
    buy, t1 = fk(r, "Buy_Start"), fk(r, "Sell_Target_1")
    rng = max(0.0, t1 - buy) if (buy is not None and t1 is not None) else 0.0
    return f0(r, key) + DT().premium_range_points * min(rng, DT().premium_range_cap_usd)


PREMIUM_NOTE = ("Premium long: VWAP reclaim on rising volume and higher lows; the stop is under the last higher low")


def _cfloor(x):
    return float(math.floor(x)) if math.isfinite(x) else x


def premium_long(r, phase, P, c, day_list):
    """(refusal, plan): up this session, the VWAP reclaim, the plan's room to Target 1"""
    D = DT()
    move = etf_move(r, phase, P)
    if move is None or move <= 0:
        return "not up this session", {}
    why = vwap_reclaim(P.bars_of(r), phase, c, int(D.premium_vwap_closes))
    if why:
        return why, {}
    sb = session_bars(P.bars_of(r) or [], phase, int(c.now_s), c.day)
    s = sb.session
    n = len(s)
    cv, pv = _sess_vwap(s)
    last = s[n - 1].c
    vwap = pv / cv if cv > 0 else last
    if day_list:
        b = dict(r)
        b["Reference_Price"] = last
        lv = dt_plan(b)
        if not lv:
            return "no plan", {}
    else:
        lv = {k: get(r, k) for k in ("Sell_Target_1", "Sell_Target_2", "Sell_Target_3", "Sell_Target_4", "Buy_Start")}
    t = []
    for i in range(4):
        v = fk(lv, "Sell_Target_%d" % (i + 1))
        if v is None:
            return "no plan", {}
        t.append(v)
    pb = fk(lv, "Buy_Start")
    if pb is None:
        return "no plan", {}
    buy = py_round(min(last, max(pb, vwap)), 2)
    k = min(12, n)
    rng = 0.0
    for i in range(n - k, n):
        rng += s[i].h - s[i].l
    pad = max(D.premium_stop_atr * (rng / float(k)), D.premium_stop_daily_atr * f0(r, "ATR_14"))
    stop = py_round(min(s[n - 2].l, buy) - pad, 2)
    whole = _cfloor(stop * 2 + 0.5) / 2
    if abs(stop - whole) < 0.05:
        stop = py_round(whole - 0.07, 2)
    if stop <= 0 or stop >= buy:
        return "no room for an intraday stop", {}
    room = t[0] - buy
    if room < D.premium_min_room_usd:
        return fmtf(room, 2) + " dollars to Target 1", {}
    add = py_round(buy - D.sl_add * (buy - stop), 2)
    avg = py_round((buy + add) / 2, 2)
    out = {"Buy_Start": buy, "Add_Price": add, "Stop_Exit": stop, "Average_Entry": avg}
    for i in range(4):
        out["Sell_Target_%d" % (i + 1)] = t[i]
    out["Gain_To_Peak_Pct"] = py_round(div(t[3], buy) - 1, 4)
    out["Gain_To_T2_From_Average_Pct"] = py_round(div(t[1], avg) - 1, 4)
    out["Risk_From_Average_Pct"] = py_round(1 - div(stop, avg), 4)
    out["Reward_Risk"] = py_round((t[1] - avg) / (avg - stop), 2) if avg > stop else NAN
    if day_list:
        out["Reference_Price"] = lv.get("Reference_Price")
        out["Resistance"] = lv.get("Resistance")
    return "", out


class RegimeRead:
    def __init__(self):
        self.above = False
        self.move = None
        self.low_age = self.low_i = self.streak = 0


def regime_read(bars, phase, c):
    sb = session_bars(bars or [], phase, int(c.now_s), c.day)
    if not sb.has_session or not sb.session:
        return None
    s = sb.session
    n = len(s)
    low_i = 0
    above = [False] * n
    cv = pv = 0.0
    for i in range(n):
        v = s[i].v if s[i].v == s[i].v else 0.0
        cv += v
        pv += (s[i].h + s[i].l + s[i].c) / 3 * v
        above[i] = s[i].c > (pv / cv if cv > 0 else s[i].c)
        if s[i].l < s[low_i].l:
            low_i = i
    r = RegimeRead()
    for k in range(n - 1, -1, -1):
        if not above[k]:
            break
        r.streak += 1
    r.above = above[n - 1]
    if sb.prev_close is not None and sb.prev_close:
        r.move = s[n - 1].c / sb.prev_close - 1
    r.low_age = n - 1 - low_i
    r.low_i = low_i
    return r


def regime_pct(v):
    return fmtpf(100 * v, 2) + "%" if v is not None else "n/a"


class Regime:
    def __init__(self):
        self.allowed = True
        self.text = ""


REGIME_OPENING_MINUTES = 5
REGIME_OPENING_READ = {"pre": ("", "(opening: no closed bar yet)"), "regular": ("pre", "(opening: pre-market bars)"),
                       "post": ("regular", "(opening: regular session bars)")}


def premium_regime(regime_bars, P, phase, c):
    D = DT()
    reads, prem = {}, {}

    def read_all(ph):
        reads.clear()
        prem.clear()
        for k in sorted(regime_bars):
            reads[k] = regime_read(regime_bars[k], ph, c)
        for r in P.rows:
            t = rstr(r, "Ticker")
            if truthy(get(r, "_premium")) and t not in prem:
                prem[t] = regime_read(P.bars_of(r), ph, c)
    read_all(phase)
    opening = ""
    oit = REGIME_OPENING_READ.get(phase)
    since = c.minute - SPANS[phase][0] if oit is not None else -1
    none = all(v is None for v in reads.values()) and all(v is None for v in prem.values())
    if 0 <= since < REGIME_OPENING_MINUTES and none:
        opening = oit[1]
        if oit[0]:
            read_all(oit[0])
    names = [t for t in sorted(prem) if prem[t] is not None]
    spy = reads.get("SPY")
    above_n = sum(1 for t in names if prem[t].above)
    breadth = None if not names else float(above_n) / float(len(names))
    pool_reads = {}
    for t, v in prem.items():
        if v is not None:
            pool_reads[t] = v
    for t, v in reads.items():
        if v is not None:
            pool_reads[t] = v
    crowd = [t for t in sorted(pool_reads) if t in D.premium_crowded]
    moves = sorted(pool_reads[t].move for t in crowd if pool_reads[t].move is not None)
    med = None
    if moves:
        m = len(moves) // 2
        med = moves[m] if len(moves) % 2 else (moves[m - 1] + moves[m]) / 2
    low_n = reclaim_n = 0
    for t in crowd:
        if pool_reads[t].low_age < int(D.premium_regime_sync_bars) and pool_reads[t].low_i > 0:
            low_n += 1
        if pool_reads[t].streak >= int(D.premium_vwap_closes):
            reclaim_n += 1
    thr = D.premium_regime_breadth
    crash = []
    if spy is not None and spy.move is not None and spy.move <= D.premium_regime_spy_crash:
        crash.append("SPY")
    if med is not None and med <= D.premium_regime_group_crash:
        crash.append("group")
    if len(crowd) >= 3 and float(low_n) / float(len(crowd)) >= D.premium_regime_sync_share:
        crash.append("sync lows")
    reclaim = bool(crowd) and float(reclaim_n) / float(len(crowd)) >= thr
    spy_ok = spy is not None and (spy.above or (D.premium_regime_spy == "up_or_vwap" and spy.move is not None and
                                                spy.move > 0))
    ok = spy_ok and breadth is not None and breadth >= thr and (not crash or reclaim)
    on = D.premium_regime == "on"
    g = Regime()
    g.allowed = ok or not on
    g.text = (D.premium_regime + " " + ("allowed" if g.allowed else "blocked") + " (" + ("pass" if ok else "fail") +
              "): SPY " + ("no bars" if spy is None else ("over" if spy.above else "under") + " VWAP " +
                           regime_pct(spy.move)) +
              ", breadth %d/%d, crowd %d median " % (above_n, len(names), len(crowd)) + regime_pct(med) +
              " lows %d, crash " % low_n + ("no" if not crash else "+".join(crash)) +
              (" (group reclaim %d)" % reclaim_n if (crash and reclaim) else "") +
              ("" if not opening else " " + opening))
    return g


def premium_open(c):
    s = DT().premium_start
    if len(s) < 5:
        return True
    from osa.data.sip.base import atoi
    return c.minute >= atoi(s[0:2]) * 60 + atoi(s[3:5])


def premium_reserved(label):
    return int(DT().premium_spots_reserved) if label in ("day", "pre") else 0


def hold_premium_slots(keep, cands, P, key, S, phase, c, label="", ungated=None, regime=None):
    D = DT()
    slots, top = int(D.premium_spots), int(S.num("daytrade_top", 10))
    reserved = premium_reserved(label) if ungated is not None else 0
    if reserved > 0:
        if not premium_open(c):
            return keep
        if regime is not None and not regime.allowed:
            return keep
        limit = min(max(slots, reserved), top)
        kept = set(keep)
        cand = []
        for i in ungated:
            r = P.rows[i]
            if (not truthy(get(r, "_premium")) or i in kept or not truthy(get(r, "Buy_Start")) or
                    news_blocked(r, S)):
                continue
            why, lv = premium_long(r, phase, P, c, label == "day")
            if why:
                continue
            m = dict(r)
            m.update(lv)
            cand.append((i, lv, premium_rank(m, key)))
        cand.sort(key=lambda cd: (-cd[2], rstr(P.rows[cd[0]], "Ticker")))
        out = list(keep)
        placed = 0
        for ci, lv, _ in cand:
            if placed >= limit:
                break
            cm = _em0(P.rows[ci], phase, P)
            if len(out) < top:
                out.append(ci)
            else:
                ord_ = [i for i in out if not _held(P, i, _HELD5)]
                sort_by(ord_, P, key)
                victim = None
                for i in reversed(ord_):
                    if placed < reserved or _em0(P.rows[i], phase, P) < cm:
                        victim = i
                        break
                if victim is None:
                    continue
                out[out.index(victim)] = ci
            r = P.rows[ci]
            r.update(lv)
            w = list(r["Warnings"]) if isinstance(r.get("Warnings"), list) else []
            w.append(PREMIUM_NOTE)
            r["Warnings"] = w
            r.update(entry_style(r, r))
            r["Premium_Slot"] = True
            placed += 1
        sort_by(out, P, key)
        return out
    if slots <= 0:
        return keep
    kept = set(keep)
    cand = []
    for i in cands:
        r = P.rows[i]
        if not truthy(get(r, "_premium")) or i in kept or not truthy(get(r, "Buy_Start")) or news_blocked(r, S):
            continue
        if premium_refusal(r, phase, P, c):
            continue
        cand.append(i)
    cand.sort(key=lambda i: (-premium_rank(P.rows[i], key), rstr(P.rows[i], "Ticker")))
    out = list(keep)
    placed = 0
    for ci in cand:
        if placed >= min(slots, top):
            break
        cm = _em0(P.rows[ci], phase, P)
        if len(out) < top:
            out.append(ci)
        else:
            ord_ = [i for i in out if not _held(P, i, _HELD5)]
            sort_by(ord_, P, key)
            victim = None
            for i in reversed(ord_):
                if _em0(P.rows[i], phase, P) < cm:
                    victim = i
                    break
            if victim is None:
                continue
            out[out.index(victim)] = ci
        P.rows[ci]["Premium_Slot"] = True
        placed += 1
    sort_by(out, P, key)
    return out


def macro_tags(r, S):
    if not S.flag("macro_tag", True):
        return
    rec = S.st.get("macro_record")
    if not isinstance(rec, dict):
        return
    t, u = jstr(rec, "tag"), jstr(rec, "surprise")
    if t:
        r["Macro_Event"] = t
    if u:
        r["Macro_Surprise"] = u


def macro_pre_factor(S):
    rec = S.st.get("macro_record")
    if not isinstance(rec, dict):
        return 1.0
    v = rec.get("pre_score_factor")
    if not is_num(v):
        return 1.0
    v = float(v)
    return v if 0 < v < 1 else 1.0


def _sessions_first(r, label):
    ss = [label]
    if isinstance(r.get("Sessions"), list):
        ss += [x for x in r["Sessions"] if x != label]
    r["Sessions"] = ss


# ---- Selection switches (docs/sip_plan.md "Selection switches") ----
# Per-core list settings (sel_*). Every default is today's list, byte for byte.
class SelSwitches:
    def __init__(self):
        self.active_by = "avg_volume"      # sel_active_by: avg_volume | hourly_growth (which universe rows get bars)
        self.order = "day_trade_score"     # sel_order: day_trade_score | hourly_growth | screen_rank
        self.growth_pool = 150.0           # sel_growth_pool: rows read for hourly growth
        self.score_floor = True            # sel_score_floor: the daytrade_min_score / session_min_score floor
        self.points_off = True             # sel_points_off: the warnings' points come off Day_Trade_Score
        self.price_tier = True             # sel_price_tier: the price tiers (sip.price_tier_max)
        self.held_places = True            # sel_held_places: the held spots (gainer, news, pick, ETF, premium)
        # the hourly volume source (sel_hv_*; off by default): stocks of the active pool whose last full hour traded
        # far over their own normal for that hour, from the bars the run already has (no request)
        self.hv_source = "off"             # sel_hv_source: off | add | replace
        self.hv_min_rel = 3.0
        self.hv_lookback = 20.0
        self.hv_min_change, self.hv_max_change = 0.0, 0.10
        self.hv_min_price, self.hv_max_price = 0.0, 0.0
        self.hv_min_dollars = 50000.0
        self.hv_max = 10.0
        self.hv_min_growth = 0.0
        self.hv_places = 0.0

    @classmethod
    def of(cls, S):
        w = cls()
        w.active_by = S.text("sel_active_by", w.active_by)
        w.order = S.text("sel_order", w.order)
        w.growth_pool = S.num("sel_growth_pool", w.growth_pool)
        w.score_floor = S.flag("sel_score_floor", True)
        w.points_off = S.flag("sel_points_off", True)
        w.price_tier = S.flag("sel_price_tier", True)
        w.held_places = S.flag("sel_held_places", True)
        w.hv_source = S.text("sel_hv_source", w.hv_source)
        w.hv_min_rel = S.num("sel_hv_min_rel", w.hv_min_rel)
        w.hv_lookback = S.num("sel_hv_lookback_days", w.hv_lookback)
        w.hv_min_change = S.num("sel_hv_min_change", w.hv_min_change)
        w.hv_max_change = S.num("sel_hv_max_change", w.hv_max_change)
        w.hv_min_price = S.num("sel_hv_min_price", w.hv_min_price)
        w.hv_max_price = S.num("sel_hv_max_price", w.hv_max_price)
        w.hv_min_dollars = S.num("sel_hv_min_dollars", w.hv_min_dollars)
        w.hv_max = S.num("sel_hv_max", w.hv_max)
        w.hv_min_growth = S.num("sel_hv_min_growth", w.hv_min_growth)
        w.hv_places = S.num("sel_hv_places", w.hv_places)
        return w

    def hv_on(self):
        return self.hv_source in ("add", "replace")

    def hourly(self):
        return self.active_by == "hourly_growth"

    def needs_growth(self):
        return self.hourly() or self.order == "hourly_growth"

    def screen(self):
        return self.order == "screen_rank"

    def key(self, today):
        """the list's order key"""
        if self.order == "hourly_growth":
            return "Hourly_Volume_Growth"
        if self.order == "screen_rank":
            return "Screen_Order"
        return today


def _hour_rel(bars, c, hour, lookback, dollars=None):
    """the hour's shares today / that hour's mean over up to `lookback` prior days (NaN when not covered); dollars:
    [usd] gets today's shares x close over that hour"""
    vol, usd = {}, 0.0
    for b in bars:
        if b.hour() == hour and b.v == b.v:
            vol[b.day] = vol.get(b.day, 0.0) + b.v
            if b.day == c.day and b.c == b.c:
                usd += b.v * b.c
    if dollars is not None:
        dollars.append(usd)
    if c.day not in vol:
        return NAN
    prior = [vol[d] for d in sorted(vol) if d < c.day and vol[d] > 0]
    if len(prior) > lookback:
        prior = prior[len(prior) - lookback:]
    if not prior:
        return NAN
    n = 0.0
    for v in prior:
        n += v
    n /= float(len(prior))
    return vol[c.day] / n if n > 0 else NAN


def hourly_volume_growth(bars, c, lookback=20):
    """the last full hour's rel / the hour before's rel; NaN when the bars do not cover both hours"""
    h = c.minute // 60 - 1
    if h < 5 or not bars:
        return NAN
    a, b = _hour_rel(bars, c, h, lookback), _hour_rel(bars, c, h - 1, lookback)
    return a / b if (a == a and b == b and b > 0) else NAN


class HourlyVolume:
    def __init__(self):
        self.rel = self.dollars = self.price = self.change = self.growth = NAN


def hourly_volume_of(bars, c, lookback):
    """the hourly volume source's reading of one stock's bars (NaN fields: the bars do not cover it)"""
    o = HourlyVolume()
    h = c.minute // 60 - 1
    if h < 4 or not bars:
        return o
    usd = []
    o.rel = _hour_rel(bars, c, h, lookback, usd)
    o.dollars = usd[0]
    before = _hour_rel(bars, c, h - 1, lookback) if h > 4 else NAN
    o.growth = o.rel / before if (o.rel == o.rel and before == before and before > 0) else NAN
    prev = NAN
    for b in bars:
        if b.day < c.day and 9 * 60 + 30 <= b.minute < 16 * 60 and b.c == b.c:
            prev = b.c
        if b.day == c.day and b.minute < c.minute and b.c == b.c:
            o.price = b.c
    o.change = o.price / prev - 1 if (prev == prev and prev > 0 and o.price == o.price) else NAN
    return o


def session_list(src, phase, S, ts, c, corrections, regime=None):
    """(pool, order): the pre-market / after-hours session list on the build's bar pool (copies of its rows)"""
    P = Pool()
    P.bars = src.bars
    p = ext_prefix(phase)
    for s in src.rows:
        b = src.bars_of(s)
        last = fk(s, p + "_Last")
        if not b or not (last is not None and last):
            continue
        r = dict(s)
        r["Session_Phase"] = phase
        r["Day_Score"] = get(r, "Day_Trade_Score")
        for k in ("Gainer_Slot", "Pick_Slot", "Etf_Slot", "Premium_Slot", "Plan_Problem"):
            r.pop(k, None)
        r.update(extended_profile(b, c.day, phase, int(S.num("intraday_lookback_days", 10))))
        lv = session_levels(r, phase)
        if "Plan_Problem" in lv:
            no_plan_log(r, phase, rstr(lv, "Plan_Problem"))
            continue
        rp = fk(lv, "Reference_Price")
        rp = rp if rp is not None else 0.0
        if not lv or not rp > 0 or rp < price_floor(r, S):
            continue
        r.update(lv)
        r.update(session_score(r, phase, src))
        if phase == "pre" and macro_pre_factor(S) != 1.0:
            r["Session_Score"] = float(r["Session_Score"]) * macro_pre_factor(S)
        x_score(r, S, "Session_Score")
        r["Day_Trade_Score"] = r["Session_Score"]
        if truthy(corrections):
            sip_row(r, corrections, phase)
        if no_plan(r, phase):
            continue
        label = session_label(phase)
        _sessions_first(r, label)
        w = list(r["Warnings"]) if isinstance(r.get("Warnings"), list) else []
        w.append(label + " trading: thin volume and wide spreads, limit orders only")
        r["Warnings"] = w
        r["Exit_Rules"] = session_exit_rules(r, phase)
        r.update(entry_style(r, r))
        P.rows.append(r)
    sw = SelSwitches.of(S)
    key = sw.key("Session_Score")
    floor = S.num("session_min_score", S.num("daytrade_min_score", 55)) if sw.score_floor else -math.inf

    def screened(i):   # sel_order screen_rank: the screen's picks only
        return not sw.screen() or fk(P.rows[i], "Screen_Order") is not None
    cand = [i for i in range(len(P.rows)) if not news_blocked(P.rows[i], S) and screened(i)]
    rated = tech_gate(cand, P, phase, S, ts, c)
    etf = EtfRule()
    etf.allowlist, etf.denylist = DT().etf_allowlist, DT().etf_denylist
    etf.set_allowed(_etf_effective(S), DT().etf_max_age_hours)
    tiered = drop_tier(rated, P, phase, set(etf.allow)) if sw.price_tier else list(rated)
    ex = tier_exempt()

    def pick_(kind):
        return rated if kind in ex else tiered
    out = [i for i in tiered if f0(P.rows[i], "Session_Score") >= floor or
           truthy(get(P.rows[i], "Hourly_Volume_Source"))]
    sort_by(out, P, key)
    top = int(S.num("daytrade_top", 10))
    if len(out) > top:
        out = _cut(out, top)
    if sw.held_places:
        out = hold_gainer_slots(out, pick_("gainer"), P, phase, S, session_gainer_slots(S), key,
                                S.num("session_gainer_min_move", 0.20), True)
        out = hold_news_slots(out, pick_("news"), P, key, S)
        out = hold_pick_slots(out, pick_("pick"), P, key, S)
        out = hold_etf_slots(out, pick_("etf"), P, key, S, phase, etf_spot_set(S))
        ungated = [i for i in range(len(P.rows)) if not news_blocked(P.rows[i], S) and screened(i)]
        out = hold_premium_slots(out, tiered, P, key, S, phase, c, phase, ungated, regime)
    if regime is not None:
        for i in out:
            P.rows[i]["Premium_Regime"] = regime.text
    if premium_reserved(phase) > 0:
        for i in out:
            if truthy(get(P.rows[i], "Premium_Slot")):
                P.rows[i]["Exit_Rules"] = session_exit_rules(P.rows[i], phase)
    rank = 1
    for i in out:
        r = P.rows[i]
        if S.flag("intraday", True) and S.flag("intraday_timing", True):
            b = P.bars_of(r)
            if b is not None:
                timing(r, b, S, c)
        r["DT_Rank"] = rank
        rank += 1
        r["Session_Day"] = ymd_iso(c.day)
        macro_tags(r, S)
    return P, out


class Lists:
    def __init__(self):
        self.day = Pool()            # the bar pool (rows mutated as in Python)
        self.keep = []               # the day list, in order
        self.session = Pool()        # the session list's rows (pre / post), or the day list (regular)
        self.session_order = []
        self.has_session = False
        self.session_day = 0
        self.label = self.phase = ""
        self.premium_regime = None


def build(rows, S, ts, c, corrections, bars_for):
    """rows: the analyzed rows as the run's DataFrame gives them (frame_records, sorted by SIP_Score);
    bars_for(ticker) -> (has bars, frame, source, extrapolated); bars_for.reanalyze(ticker, provisional bar)."""
    D = DT()
    L = Lists()
    L.session_day, L.label = next_session(c)
    pool = []
    etf = EtfRule()
    etf.pool, etf.allowlist, etf.denylist = D.etf_pool_3x, D.etf_allowlist, D.etf_denylist
    etf.list_rule = D.etf_list_rule
    if isinstance(S.st.get("etf_overrides"), dict):
        etf.overrides = S.st["etf_overrides"]
    etf.set_allowed(_etf_effective(S), D.etf_max_age_hours)
    premium = premium_listed(S)
    sw = SelSwitches.of(S)
    key = sw.key("Day_Trade_Score")
    for r0 in rows:
        r = dict(r0)
        if etf.list_exclusion(r):
            continue
        rp = fk(r, "Runup_P70")
        if not f0(r, "Close") > 0 or f0(r, "Close") < price_floor(r, S) or not (rp is not None and rp):
            continue
        et = get(r, "Earnings_Timestamp")
        r["Earnings_Timing"] = earnings_timing(et if truthy(et) else None, L.session_day)
        r["Reference_Price"] = fk(r, "Close")
        r["First_Score"] = dt_score(r)["Day_Trade_Score"]
        x_score(r, S, "First_Score")
        r["_premium"] = rstr(r, "Ticker") in premium or premium_row_passes(r)
        if sw.screen():
            sr = fk(r, "Screen_Rank")
            if sr is not None and sr == sr and sr > 0:
                r["Screen_Order"] = 1e6 - sr
        pool.append(r)
    pool.sort(key=lambda r: (-f0(r, "First_Score"), rstr(r, "Ticker")))
    nc = min(len(pool), int(S.num("daytrade_candidates", 25)))
    if sw.hourly():   # cut by growth after the bars
        nc = min(len(pool), int(max(0.0, sw.growth_pool)))
    chosen = list(range(nc))
    inn = set(chosen)
    movers = [i for i in range(len(pool)) if "mover" in ascii_lower(pystr(get(pool[i], "Source")))]

    def mkey(i):
        v = for_(pool[i], "RVOL", NAN)
        if v != v:
            v = for_(pool[i], "Pre_Score", 0.0)
        return v
    movers.sort(key=lambda i: (-mkey(i), rstr(pool[i], "Ticker")))
    nm, mb = 0, int(S.num("daytrade_mover_bars", 0))
    for i in movers:
        if nm >= mb:
            break
        if i not in inn:
            chosen.append(i)
            inn.add(i)
            nm += 1

    def add_if(cond):
        for i in range(len(pool)):
            if cond(pool[i]) and i not in inn:
                chosen.append(i)
                inn.add(i)
    add_if(lambda r: fk(r, "Gainer_Change") is not None)
    add_if(up_rating_of)
    add_if(is_pick)
    etfs = etf_spot_set(S)
    add_if(lambda r: rstr(r, "Ticker") in etfs)
    if int(D.premium_spots) > 0 or int(D.premium_spots_reserved) > 0:
        add_if(lambda r: rstr(r, "Ticker") in premium)
    hv_only = set()   # read for the hourly volume source alone (the active pool)
    if sw.hv_on():
        for i in range(min(len(pool), int(max(0.0, sw.growth_pool)))):
            if i not in inn:
                chosen.append(i)
                inn.add(i)
                hv_only.add(i)
    P = L.day
    P.rows = [pool[i] for i in chosen]
    by_score = [k < nc for k in chosen]   # the rows that came in by the candidates cut alone
    hv_extra = [k in hv_only for k in chosen]

    for r in P.rows:
        if S.flag("intraday", True):
            t = rstr(r, "Ticker")
            has, fr, source, extrap = bars_for(t)
            if has:
                P.bars[t] = fr
                r["Bars_Source"] = source
                r["_extrapolated"] = extrap
                if fr:
                    r.update(extended_hours(fr))
                    r["_carry_move"] = open_carry_move(fr, c, interval_minutes(S.text("intraday_interval", "5m")))
                    if D.provisional_bar:
                        pb = provisional_bar(fr, c)
                        if pb is not None:
                            model = bars_for.reanalyze(t, pb)
                            if model is not None:
                                r.update(model)
                                r["_provisional"] = pb.date
        pm, ah = fk(r, "PM_Last"), fk(r, "AH_Last")
        ref = pm if (pm is not None and pm) else ah if (ah is not None and ah) else None
        cl = fk(r, "Close")
        r["Reference_Price"] = ref if ref is not None else cl
        r["Reference_Source"] = ("pre-market" if (pm is not None and pm) else
                                 "after hours" if (ah is not None and ah) else "last close")
        r.update(dt_score(r))
        r.update(dt_plan(r))
        if not sw.points_off:   # sel_points_off false: the parts' sum, no warning points off
            tot = 0.0
            for k in ("DT_Move", "DT_Volume", "DT_Catalyst", "DT_Momentum", "DT_Setup", "DT_Squeeze", "DT_Price"):
                tot += f0(r, k)
            r["Day_Trade_Score"] = py_round(tot, 1)
        x_score(r, S, "Day_Trade_Score")
        if truthy(corrections) and truthy(get(r, "Buy_Start")):
            sip_row(r, corrections, "regular")
            r.update(entry_style(r, r))
        no_plan(r, "day")
        r["Exit_Rules"] = exit_rules(r, L.session_day) if truthy(get(r, "Buy_Start")) else []
    if sw.needs_growth():
        for r in P.rows:
            b = P.bars_of(r)
            g = hourly_volume_growth(b, c) if b is not None else NAN
            r["Hourly_Volume_Growth"] = py_round(g, 3) if g == g else None
    drop = set()
    if sw.hourly():   # the candidates cut by hourly volume growth, not First_Score
        cand = [i for i in range(len(P.rows)) if by_score[i]]
        sort_by(cand, P, "Hourly_Volume_Growth")
        n = min(len(cand), int(S.num("daytrade_candidates", 25)))
        drop.update(cand[n:])
    if sw.hv_on():   # the hourly volume source (sel_hv_*)
        hits = []
        for i in range(len(P.rows)):
            b = P.bars_of(P.rows[i])
            if b is None:
                continue
            h = hourly_volume_of(b, c, int(sw.hv_lookback))
            if not (h.rel >= sw.hv_min_rel) or not (h.dollars >= sw.hv_min_dollars) or not (h.price > 0) or \
                    not (h.price >= sw.hv_min_price) or (sw.hv_max_price > 0 and not (h.price <= sw.hv_max_price)) or \
                    not (h.change >= sw.hv_min_change) or not (h.change <= sw.hv_max_change):
                continue
            if sw.hv_min_growth > 0 and not (h.growth >= sw.hv_min_growth):
                continue
            P.rows[i]["Hourly_Rel_Volume"] = py_round(h.rel, 2)
            hits.append(i)
        sort_by(hits, P, "Hourly_Rel_Volume")
        hits = hits[:int(max(0.0, sw.hv_max))]
        hit = set(hits)
        for i in range(len(P.rows)):
            if i in hit:
                P.rows[i]["Hourly_Volume_Source"] = True
                drop.discard(i)
                continue
            P.rows[i].pop("Hourly_Rel_Volume", None)
            if hv_extra[i] or (sw.hv_source == "replace" and by_score[i]):
                drop.add(i)
    if drop:
        P.rows = [r for i, r in enumerate(P.rows) if i not in drop]
    regime = None
    if int(D.premium_spots_reserved) > 0 and D.premium_regime_symbols and S.flag("intraday", True):
        rb = {}
        for sym in D.premium_regime_symbols:
            has, fr, _, _ = bars_for(sym)
            if has:
                rb[sym] = fr
        regime = premium_regime(rb, P, session_phase_of(c), c)
    minsc = S.num("daytrade_min_score", 55) if sw.score_floor else -math.inf
    gate_in = [i for i, r in enumerate(P.rows)
               if truthy(get(r, "Buy_Start")) and (f0(r, "Day_Trade_Score") >= minsc or
                                                   truthy(get(r, "News_Hot_Rating")) or
                                                   get(r, "Gainer_Change") is not None or is_pick(r) or
                                                   rstr(r, "Ticker") in etfs or truthy(get(r, "_premium")) or
                                                   truthy(get(r, "Hourly_Volume_Source")))]
    listed = tech_gate(gate_in, P, "regular", S, ts, c)
    phase = session_phase_of(c)
    every = set(listed)
    tiered = drop_tier(listed, P, phase, set(etf.allow)) if sw.price_tier else list(listed)
    okset = set(tiered)
    ex = tier_exempt()
    keep, okpool, okall, xpool, xall = [], [], [], [], []
    for i in range(len(P.rows)):
        if i not in every:
            continue
        if sw.screen() and fk(P.rows[i], "Screen_Order") is None:   # sel_order screen_rank: the screen's picks only
            continue
        xall.append(i)
        blocked = news_blocked(P.rows[i], S)
        if not blocked:
            xpool.append(i)
        if i not in okset:
            continue
        okall.append(i)
        if not blocked:
            okpool.append(i)
        if (f0(P.rows[i], "Day_Trade_Score") >= minsc or truthy(get(P.rows[i], "Hourly_Volume_Source"))) and \
                not blocked:
            keep.append(i)

    def all_(kind):
        return xall if kind in ex else okall
    sort_by(keep, P, key)
    top = int(S.num("daytrade_top", 10))
    if len(keep) > top:
        keep = _cut(keep, top)
    if sw.held_places:
        keep = hold_gainer_slots(keep, xpool if "gainer" in ex else okpool, P, phase, S, -1, key)
        keep = hold_news_slots(keep, all_("news"), P, key, S)
        keep = hold_pick_slots(keep, all_("pick"), P, key, S)
        keep = hold_etf_slots(keep, all_("etf"), P, key, S, phase, etfs)
        all_rows = [i for i in range(len(P.rows)) if not sw.screen() or fk(P.rows[i], "Screen_Order") is not None]
        keep = hold_premium_slots(keep, okall, P, key, S, phase, c, "day", all_rows, regime)
    if sw.hv_on() and sw.hv_places > 0:   # sel_hv_places: the hourly volume source's stocks not on the list
        on = set(keep)
        hv = [i for i in okpool if i not in on and truthy(get(P.rows[i], "Hourly_Volume_Source"))]
        sort_by(hv, P, "Hourly_Rel_Volume")
        keep = keep + hv[:int(sw.hv_places)]
    if premium_reserved("day") > 0:
        for i in keep:
            if truthy(get(P.rows[i], "Premium_Slot")):
                P.rows[i]["Exit_Rules"] = exit_rules(P.rows[i], L.session_day)
    if S.flag("intraday", True) and S.flag("intraday_timing", True):
        for i in keep:
            b = P.bars_of(P.rows[i])
            if b:
                timing(P.rows[i], b, S, c)
    rank = 1
    for i in keep:
        r = P.rows[i]
        if regime is not None:
            r["Premium_Regime"] = regime.text
        r["DT_Rank"] = rank
        rank += 1
        r["Session_Day"] = ymd_iso(L.session_day)
        r["Session_Phase"] = "regular"
        r["Day_Score"] = r.get("Day_Trade_Score")
        macro_tags(r, S)
    L.keep = keep
    L.phase = phase
    L.premium_regime = regime.text if regime is not None else None
    weekday_ = c.wday < 5
    if phase != "regular" and weekday_ and S.flag("session_lists", True):
        L.session, L.session_order = session_list(P, phase, S, ts, c, corrections, regime)
        L.has_session = True
    elif phase == "regular" and weekday_:
        L.session, L.session_order, L.has_session = P.copy(), list(keep), True
    return L
