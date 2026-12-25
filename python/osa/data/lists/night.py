# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""night: the SIP overnight list (docs/lists.md "Overnight list"): every 30 minutes from 20:00 to 04:00 on the nights
before a trading day, the stocks to watch in the overnight session (8 PM - 4 AM ET), written as the engine writes
them:

  screeners/sip/reports/sip_daytrade_top10_night.csv     (+ its var/internal twin)
  screeners/sip/reports/sip_daytrade_night.inc.html      (the website fragment)
  all_stocks/osa_sip_night_list_last_update.txt

Candidates: the news hot list's up-rated items fresh for the night and the evening's after-hours list and gainers;
only stocks traded overnight (the overnight view); a plan from the after-hours bars; the night's technical check from
tonight's quotes; ranked by the news run probability, the rating, the move.

The reads come through a NightPlanner: the overnight view (which stocks trade overnight and their overnight quotes),
the after-hours read of the 5 minute bars, the plan levels and the daily reads (RSI, ADR, trend). The twin has no
live planner (provider_planner refuses, behind the feeds-owner guard); the recorded planner replays a saved full CSV.
"""
import html as _html
import json
import math
import os
import re
from dataclasses import dataclass, field

from osa.calendar import market as cal
from osa.core import json_io, pandas_csv
from osa.core.sip_plan_settings import load_sip_plan_settings, without_scale_in
from osa.data import provider_chain
from osa.data.lists.common import ascii_upper, generated_iso, parse_csv, parse_float_text, parse_iso_time, \
    py_dumps_ordered, py_round
from osa.data.lists.config import load_lists_config

START_MIN, END_MIN, FRESH_HOURS, MOVERS_TAKE, HISTORY_DAYS = 20 * 60, 4 * 60, 24, 10, 30
HOLD_NOISE = 0.005
W3 = ("Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat")
M3 = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
CHECK_NAMES = ("vwap", "hold", "rvol", "higher_lows", "extension", "rsi", "trend")


@dataclass
class Settings:
    news_min_price: float = 0.0
    min_price: float = 0.0
    top: int = 10
    gate: bool = True
    max_adr: float = 5.0
    max_rsi: float = 85.0
    min_hold: float = 0.5
    low_slack: float = 0.002
    min_bars: int = 6
    min_data: int = 3


def settings_of(c):
    return Settings(c.night_news_min_price, c.night_min_price, int(c.night_top), c.night_tech_gate, c.night_max_adr,
                    c.night_max_rsi, c.night_min_hold, c.night_low_slack, int(c.night_min_bars), int(c.night_min_data))


# ---------------- value helpers (Python's view of a cell) ----------------

def _isnum(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def is_nan(v):
    return isinstance(v, float) and math.isnan(v)


def truthy(v):
    if v is None:
        return False
    if isinstance(v, bool):
        return v
    if _isnum(v):
        return v != 0 or is_nan(v)   # NaN is truthy in Python
    if isinstance(v, str):
        return v != ""
    return len(v) > 0


def _get(o, k):
    return o.get(k) if isinstance(o, dict) else None


def _str_of(o, k):
    v = _get(o, k)
    return v if isinstance(v, str) else ""


def _num(o, k):
    v = _get(o, k)
    if not _isnum(v) or is_nan(v):
        return None
    return float(v)


def f_(v):
    """float(v); None for NaN / what float() refuses."""
    if v is None:
        return None
    if isinstance(v, bool):
        return 1.0 if v else 0.0
    if _isnum(v):
        return None if is_nan(v) else float(v)
    if isinstance(v, str):
        return parse_float_text(v.strip())
    return None


def _dump(v):
    return json.dumps(v, separators=(",", ":"), ensure_ascii=False)


def py_str(v):
    return pandas_csv.py_obj_str(v)


def _esc_s(s):
    return _html.escape(s, quote=True)


def _esc(v):
    return "" if v is None else _esc_s(py_str(v))


def _utc_of(v):
    """pd.Timestamp(str(v)) in UTC seconds: (present, t). "" is NaT: present, no time."""
    if v is None:
        return False, None
    s = v if isinstance(v, str) else _dump(v)
    if not s:
        return True, None
    it = parse_iso_time(s)
    if it is None:
        return False, None
    return True, float(it.wall - it.offset)   # a naive text is UTC


def rating_order(r):
    return {"explode": 3, "up_lot": 2, "up_little": 1}.get(r, 0)


def rating_pts(r):
    return {"explode": 25.0, "up_lot": 18.0, "up_little": 8.0}.get(r, 0.0)


def _up(r):
    return rating_order(r) > 0


# ---------------- the clock ----------------

def evening_of(now):
    """The day number of the evening a night belongs to (before 04:00: the day before)."""
    e = cal.to_et(now)
    d = cal.days_from_civil(e.date)
    return d - 1 if e.minute < END_MIN else d


def session_day(now):
    """The trading day after the evening."""
    d = evening_of(now) + 1
    for _ in range(30):
        if cal.is_trading_day(cal.civil_from_days(d)):
            break
        d += 1
    return d


def in_night(now):
    """The one overnight session rule (calendar overnight_open): 20:00-04:00 of an evening whose next day trades."""
    return cal.overnight_open(now)


# ---------------- inputs ----------------

_TICKER = re.compile(r"[A-Z0-9.^=-]{1,12}\Z")


def ticker_ok(t):
    return bool(_TICKER.match(t))


def hot_candidates(doc, now):
    """The hot list's up-rated items fresh at now: {TICKER: {News_Hot_*, Run_Prob, Float_Shares, Avg_Volume,
    News_Price}} (the latest published item per ticker)."""
    out = {}
    items = _get(doc, "items") if isinstance(doc, dict) else doc
    if not isinstance(items, list):
        return out
    for e in items:
        if not isinstance(e, dict) or not truthy(e.get("symbol")):
            continue
        rating = _str_of(e, "rating_after") or _str_of(_get(e, "check"), "rating_after") or _str_of(e, "rating")
        if not _up(rating):
            continue
        fp, ft = _utc_of(e.get("fresh_at"))
        _pp, pt_ = _utc_of(e.get("published"))
        # fresh_at passed: kept (the old OSA). A273: the hot list stamps closed-market news with the next session's 04:00;
        # before then (this evening's run) such an item is judged by its publication, so the night's news stays
        fresh_passed = fp and ft is not None and ft <= float(now)
        if not fresh_passed and (pt_ is None or float(now) - pt_ > FRESH_HOURS * 3600.0):
            continue
        sym = e["symbol"]
        t = ascii_upper(sym if isinstance(sym, str) else _dump(sym))
        if not ticker_ok(t):
            continue
        pj = e.get("published")
        ep = "" if pj is None else pj if isinstance(pj, str) else _dump(pj)
        if t in out:
            pv = out[t]["News_Hot_Time"]
            pt = (pv if isinstance(pv, str) else _dump(pv)) if truthy(pv) else ""
            if pt >= ep:
                continue
        out[t] = {"News_Hot_Rating": rating, "News_Hot_Rule": _str_of(e, "rule"),
                  "News_Hot_Title": _str_of(e, "title")[:200], "News_Hot_Time": pj,
                  "Run_Prob": f_(e.get("run_prob")), "Float_Shares": f_(e.get("float_shares")),
                  "Avg_Volume": f_(e.get("avg_volume")), "News_Price": f_(e.get("price"))}
    return dict(sorted(out.items()))


def mover_candidates(reports, evening):
    """The evening's sip_daytrade_top10_post.csv and sip_movers_post.csv (only when written that evening): the first
    10 rows' tickers -> their source labels."""
    out = {}
    for name, label in (("sip_daytrade_top10_post.csv", "after-hours list"), ("sip_movers_post.csv", "after-hours gainer")):
        path = reports + "/" + name
        try:
            mt = int(os.stat(path).st_mtime)
        except OSError:
            continue
        if cal.days_from_civil(cal.to_et(mt).date) != evening:
            continue
        text = json_io.read_text(path)
        if text is None:
            continue
        csv = parse_csv(text)
        ci = csv.col("Ticker")
        if ci < 0:
            continue
        for r in range(min(len(csv.rows), MOVERS_TAKE)):
            tk = ascii_upper(csv.cell(r, ci))
            if not tk or tk == "NAN" or not ticker_ok(tk):
                continue
            out.setdefault(tk, []).append(label)
    return dict(sorted(out.items()))


@dataclass
class IntradayBar:
    day: int = 0
    minute: int = 0
    o: float = 0.0
    h: float = 0.0
    l: float = 0.0
    c: float = 0.0
    v: float = 0.0


def after_hours_from_bars(bars):
    """The last after-hours session (16:00-20:00) in 5 minute bars: AH_Last, AH_Day, AH_Volume, AH_Change (against
    that day's last regular bar), Regular_Close; {} without after-hours bars."""
    ah = [b for b in bars if cal.close_minute(cal.civil_from_days(b.day)) <= b.minute < 1200]   # A276: from the close
    if not ah:
        return {}
    day = ah[-1].day
    ahd = [b for b in ah if b.day == day]
    reg = [b for b in bars if b.day == day and 570 <= b.minute < cal.close_minute(cal.civil_from_days(day))]
    close = float(reg[-1].c) if reg else None
    last = float(ahd[-1].c)
    vs = 0.0
    for b in ahd:
        vs += b.v if b.v == b.v else 0.0
    return {"AH_Last": last, "AH_Day": cal.iso(cal.civil_from_days(day)), "AH_Volume": int(vs),
            "AH_Change": last / close - 1 if truthy(close) else None, "Regular_Close": close}


@dataclass
class View:   # from the overnight data provider
    supported: dict = field(default_factory=dict)   # a ticker missing here is "unknown" and left out
    quotes: dict = field(default_factory=dict)      # the overnight last price


@dataclass
class NightPlanner:
    view: object = None          # fn(tickers) -> View
    after_hours: object = None   # fn(ticker) -> dict ({} without bars)
    levels: object = None        # fn(row) -> dict ({"Plan_Problem": text}; {} for no plan)
    daily: object = None         # fn(ticker) -> dict (RSI_14, Direction, ADR_Pct, each only when known)


# ---------------- the night's technical check ----------------

@dataclass
class Check:
    state: str = "na"   # pass | fail | na
    value: object = None


def _hold_check(ref, high, last, s):
    c = Check()
    if not ref:
        return c
    if (high - ref) / ref < HOLD_NOISE:
        if last / ref - 1 < -HOLD_NOISE:
            c.state, c.value = "fail", -1.0
        return c
    held = (last - ref) / (high - ref)
    c.state = "pass" if held >= s.min_hold else "fail"
    c.value = held
    return c


def higher_lows(lows, slack, min_bars):
    """np.array_split(lows, 3); the last part's low >= the first part's x (1 - slack); -1: too few."""
    if len(lows) < max(min_bars, 3):
        return -1
    n = len(lows)
    base, extra = n // 3, n % 3
    n0 = base + (1 if extra > 0 else 0)
    start2 = n - base

    def npmin(a, b):
        m = lows[a]
        for x in lows[a:b]:
            if x != x:
                return float("nan")
            m = min(m, x)
        return m

    return 1 if npmin(start2, n) >= npmin(0, n0) * (1 - slack) else 0


def night_checks(row, s, path, base):
    """techcheck.evaluate for the night: tonight's quotes (path) and the 8 PM close (base)."""
    d = {c: Check() for c in CHECK_NAMES}
    move = None
    quotes = [q for q in path if q == q and q != 0]
    if quotes:
        last = quotes[-1]
        if truthy(base) and _isnum(base):
            b = float(base)
            move = last / b - 1
            d["hold"] = _hold_check(b, max(quotes), last, s)
        hl = higher_lows(quotes, s.low_slack, s.min_bars)
        if hl >= 0:
            d["higher_lows"].state = "pass" if hl else "fail"
    if move is None:
        move = _num(row, "Session_Move")
    adr = _num(row, "ADR_Pct")
    if adr is None or adr == 0:
        adr = _num(row, "ATR_Pct")
    if adr is not None and adr > 0 and move is not None:
        mult = max(move, 0.0) / adr
        d["extension"] = Check("pass" if mult <= s.max_adr else "fail", mult)
    rsi = _num(row, "RSI_14")
    if rsi is not None:
        d["rsi"] = Check("pass" if rsi <= s.max_rsi else "fail", rsi)
    di = _get(row, "Direction")
    if isinstance(di, str) and di and di != "Warmup":
        d["trend"] = Check("fail" if di == "Bearish" else "pass", di)
    return d


def _fmtg(v):
    return "%g" % v


def _pct0(v):
    return "%.0f%%" % (v * 100)


def _fail_text(c, value, s):
    v = float(value) if _isnum(value) else float("nan")
    if c == "vwap":
        return "under VWAP %.2f" % v if truthy(value) else "under VWAP"
    if c == "hold":
        return "gave back the session's gains (holds %s)" % _pct0(max(v, -1.0)) if value is not None \
            else "gains not held"
    if c == "rvol":
        return "RVOL %.1fx" % v
    if c == "higher_lows":
        return "lower lows"
    if c == "extension":
        return "extended %.1fx ADR > %sx" % (v, _fmtg(s.max_adr))
    if c == "rsi":
        return "RSI %.0f > %s" % (v, _fmtg(s.max_rsi))
    if c == "trend":
        return "daily trend bearish"
    return c


def _reasons(d, s):
    out = []
    for n in CHECK_NAMES:
        k = d[n]
        if k.state != "pass":
            continue
        v = float(k.value) if _isnum(k.value) else float("nan")
        if n == "vwap":
            out.append("Above VWAP")
        elif n == "hold":
            out.append("holding gains")
        elif n == "rvol":
            out.append("RVOL %.1fx" % v if k.value is not None else "RVOL up")
        elif n == "higher_lows":
            out.append("higher lows")
        elif n == "extension":
            out.append("room to %sx ADR (%.1fx now)" % (_fmtg(s.max_adr), v))
        elif n == "rsi":
            out.append("RSI %.0f" % v)
        elif n == "trend":
            out.append("daily trend up" if k.value == "Bullish" else "daily trend not bearish")
    text = ", ".join(out)
    if not text:
        return "No technical confirmation yet"
    return ascii_upper(text[0]) + text[1:]


def verdict(d, s):
    """Tech_Pass, Tech_Passed, Tech_Checks, Tech_Reasons, Tech_Refusal."""
    failed = [c for c in CHECK_NAMES if d[c].state == "fail"]   # every check is required
    passed = [c for c in CHECK_NAMES if d[c].state == "pass"]
    known = [c for c in CHECK_NAMES if d[c].state != "na"]
    ok = not failed and len(known) >= s.min_data
    refusal = ""
    if failed:
        refusal = "technical check failed: " + ", ".join(_fail_text(c, d[c].value, s) for c in failed)
    elif not ok:
        refusal = "insufficient technical data (%d of %d checks have data)" % (len(known), s.min_data)
    return {"Tech_Pass": ok, "Tech_Passed": "%d/%d" % (len(passed), len(known)),
            "Tech_Checks": ";".join(c + "=" + d[c].state for c in CHECK_NAMES),
            "Tech_Reasons": _reasons(d, s), "Tech_Refusal": refusal}


# ---------------- build ----------------

def move_points(move):
    if not _isnum(move):
        return 0.0
    m = float(move)
    if m <= 0:
        return 0.0
    for floor, pts in ((0.20, 15.0), (0.10, 11.0), (0.05, 8.0), (0.02, 5.0)):
        if m >= floor:
            return pts
    return 2.0


@dataclass
class Build:
    rows: list = field(default_factory=list)   # ranked, at most top
    log: list = field(default_factory=list)    # what was left out and why


def build(hot_doc, reports_dir, history, s, p, now, extra=None):
    """history: tonight's earlier quote lines ({"time", "quotes": {T: {"q", "base"}}}); extra: more candidates and
    their source labels (A154: the overnight scan's movers), merged with the after-hours lists'."""
    out = Build()
    evening = evening_of(now)
    news = hot_candidates(hot_doc, now)
    movers = mover_candidates(reports_dir, evening)
    for t, labels in sorted((extra or {}).items()):
        for label in labels:
            if label not in movers.setdefault(t, []):
                movers[t].append(label)
    movers = dict(sorted(movers.items()))
    tickers = sorted(set(news) | set(movers))
    if not tickers:
        out.log.append("night list: no candidates")
        return out
    view = p.view(tickers)
    unknown, keep, dropped = [], [], []
    for t in tickers:
        if t not in view.supported:
            unknown.append(t)
        else:
            (keep if view.supported[t] else dropped).append(t)
    if unknown:
        out.log.append("night list: overnight support unknown for " + ", ".join(unknown) + ": left out")
    if dropped:
        out.log.append("night list: not traded overnight: " + ", ".join(dropped))
    rows = []
    for t in keep:
        r = {"Ticker": t, "Session_Phase": "night", "Overnight": "yes"}
        is_news = t in news
        if is_news:
            r.update(news[t])
        src = ["news"] if is_news else []
        src += movers.get(t, [])
        r["Sources"] = ", ".join(src)
        ah = p.after_hours(t)
        r["Bars_Source"] = ""
        r.update(ah)
        night = float(view.quotes[t]) if t in view.quotes else None
        r["Night_Last"] = night
        base = r.get("AH_Last")
        if is_nan(base):
            base = None
        r["Night_Move"] = night / float(base) - 1 if truthy(night) and truthy(base) else None
        ref = night if truthy(night) else base if truthy(base) else r.get("News_Price")
        if not _isnum(ref) or is_nan(ref) or not truthy(ref):
            continue
        if ref < (s.news_min_price if is_news else s.min_price):
            continue
        lr = dict(r)
        lr["AH_Last"] = ref
        lv = p.levels(lr)
        if "Plan_Problem" in lv:
            out.log.append(t + ": no plan (night): " + py_str(lv["Plan_Problem"]))
            continue
        if not lv:
            continue
        r.update(lv)
        r["Reference_Source"] = "overnight quote" if truthy(night) else "after-hours close"
        ac = r.get("AH_Change")
        move = r["Night_Move"] if r["Night_Move"] is not None else (None if is_nan(ac) else ac)
        r["Session_Move"] = move
        # Python: 60 * (Run_Prob or 0) + RATING_PTS.get(rating, 0) is the int 0 with neither (min() keeps the int)
        rp = r.get("Run_Prob")
        has_rp = truthy(rp) and not is_nan(rp)
        rating = _str_of(r, "News_Hot_Rating")
        news_int = not has_rp and not _up(rating)
        news_pts = 60 * (float(rp) if has_rp else 0.0) + rating_pts(rating)
        score = py_round(min(100.0, news_pts + move_points(move)), 1)
        r["Night_Score"] = score
        np_ = news_pts if news_pts < score else score
        r["News_Points"] = 0 if (news_pts < score and news_int) else py_round(np_, 1)
        r["Tech_Points"] = py_round(score - np_, 1)
        r.update(p.daily(t))
        path = []
        for h in history:
            q = _get(_get(_get(h, "quotes"), t), "q")
            if _isnum(q) and truthy(q):
                path.append(float(q))
        if truthy(night):
            path.append(night)
        r.update(verdict(night_checks(r, s, path, base), s))
        r["Session_Score"] = r["Night_Score"]
        r["Day_Trade_Score"] = r["Night_Score"]
        rows.append(r)
    kept = []
    for r in rows:
        if r["Tech_Pass"] or not s.gate:
            kept.append(r)
        else:
            out.log.append("  night %s refused: %s (%s)" % (py_str(r["Ticker"]), py_str(r["Tech_Refusal"]),
                                                            py_str(r["Tech_Checks"])))

    def key_rp(r):
        v = r.get("Run_Prob")
        return -1.0 if (not _isnum(v) or is_nan(v)) else float(v)

    def key_mv(r):
        v = r.get("Session_Move")
        return float(v) if _isnum(v) else -9.0

    kept.sort(key=lambda r: (-key_rp(r), -rating_order(_str_of(r, "News_Hot_Rating")), -key_mv(r), _str_of(r, "Ticker")))
    kept = kept[:max(0, s.top)]
    day = cal.iso(cal.civil_from_days(session_day(now)))
    for i, r in enumerate(kept):
        r["DT_Rank"] = i + 1
        r["Session_Day"] = day
    out.rows = kept
    return out


# ---------------- write ----------------

COLUMNS = (
    "DT_Rank", "Ticker", "Overnight", "Reference_Price", "Night_Last", "Night_Move", "AH_Last",
    "AH_Change", "AH_Volume", "AH_Day", "Session_Move", "Buy_Start", "Add_Price", "Stop_Exit",
    "Average_Entry", "Sell_Target_1", "Sell_Target_2", "Sell_Target_3", "Sell_Target_4", "Reward_Risk", "Session_Levels",
    "Session_Phase", "Session_Day", "Tech_Pass", "Tech_Passed", "Tech_Checks", "Tech_Reasons", "Tech_Refusal",
    "Tech_Points", "RSI_14", "ADR_Pct", "Direction")
INTERNAL_COLUMNS = ("DT_Rank", "Ticker", "Night_Score", "Run_Prob", "News_Hot_Rating", "News_Hot_Rule", "News_Hot_Time",
                    "News_Hot_Title", "Sources", "Reference_Source", "Bars_Source", "Session_Score", "Day_Trade_Score",
                    "News_Points") + COLUMNS[2:]


def columns():
    return list(COLUMNS)


def internal_columns():
    return list(INTERNAL_COLUMNS)


def _frame(rows, cols):
    t = pandas_csv.make_table(rows, list(cols))
    pandas_csv.round4(t)
    return t


def public_csv(rows, legacy=True):
    """The public file (news words scrubbed). legacy false: without Add_Price (one entry per position)."""
    return pandas_csv.to_csv(pandas_csv.public_table(_frame(rows, COLUMNS if legacy else without_scale_in(COLUMNS))))


def internal_csv(rows, legacy=True):
    return pandas_csv.to_csv(_frame(rows, COLUMNS if legacy else without_scale_in(COLUMNS)))


def full_csv(rows):
    return pandas_csv.to_csv(_frame(rows, INTERNAL_COLUMNS))


def generated_text(now):
    """'%a %b %d, %Y %I:%M %p ET': "Mon Dec 14, 2026 10:30 PM ET"."""
    e = cal.to_et(now)
    h = e.minute // 60
    h12 = 12 if h % 12 == 0 else h % 12
    return "%s %s %02d, %04d %02d:%02d %s ET" % (W3[cal.weekday(e.date)], M3[e.date.m - 1], e.date.d, e.date.y, h12,
                                                 e.minute % 60, "AM" if h < 12 else "PM")


def _pctv(v):
    if not _isnum(v) or is_nan(v):
        return ""
    return "%+.1f%%" % (100 * float(v))


def _pxv(v):
    x = f_(v)
    if x is None:
        return ""
    return "%.2f" % x if x >= 1 else "%.4f" % x


def _day_title(d):
    x = cal.civil_from_days(d)
    return "%s %s %d" % (W3[cal.weekday(x)], M3[x.m - 1], x.d)


DISCLAIMER = ("Rules based estimate from public market data. It is not financial advice and it cannot foresee events "
              "that move a stock. Do your own research.")
SITE = "https://ocacore.com/stocks/"


def fragment(body):
    return ("<!-- OSA SIP report (sip), Datareel Software Development. Include file: style with osa_sip.css; see "
            + SITE + " -->\n<div class=\"osa osa-sip\">\n" + body
            + "\n<p class=\"osa-footer\"><a href=\"" + SITE + "\">OSA SIP</a> (Open Stock Analysis Stocks In Play Model) "
            "by Datareel Software Development. " + _esc_s(DISCLAIMER) + "</p>\n</div>\n")


CHART_FIGURE = ("<figure class=\"osa-dt-summary\"><img class=\"osa-zoom\" src=\"charts/sip_daytrade_summary_night.svg\" "
                "alt=\"Overnight moves since 8 PM\"></figure>")


def render(rows, now, chart):
    head = ("<h2 style=\"margin-top:22px\">Overnight top %d for the night before %s (8:00 PM - 4:00 AM ET)</h2>"
            % (len(rows) if rows else 10, _day_title(session_day(now))))
    note = ("<p class=\"osa-small osa-muted\">Overnight trading (the 24-hour market from 8 PM to 4 AM ET) works only "
            "with limit orders, at brokers that offer it, and only for the stocks they list for it: this list keeps "
            "stocks with an overnight session. Volume is very thin and spreads wide; size small and never chase. Every "
            "pick passed the technical check (above its 8 PM close and holding it, not overextended against its average "
            "daily range, RSI not overheated, daily trend not bearish).</p>")
    if not rows:
        return head + note + "<p class=\"osa-muted\">No overnight setups yet tonight.</p>"
    fig = CHART_FIGURE if chart else ""   # the chart's <img> only when the chart exists: no broken image link
    trs = ""
    for r in rows:
        tr = r.get("Tech_Reasons")
        why = _esc("" if tr is None else tr)
        if truthy(r.get("Tech_Passed")):
            why += " (" + _esc(r["Tech_Passed"]) + ")"
        cells = [py_str(r.get("DT_Rank")), "<strong>" + _esc(r.get("Ticker")) + "</strong>", why,
                 _pxv(r.get("Reference_Price")), _pctv(r.get("Session_Move")), _pxv(r.get("Buy_Start")),
                 _pxv(r.get("Stop_Exit")), _pxv(r.get("Sell_Target_1")), _pxv(r.get("Sell_Target_2"))]
        trs += "<tr>" + "".join("<td>" + c + "</td>" for c in cells) + "</tr>"
    table = ("<div class=\"osa-table-wrap\"><table class=\"osa-table\"><thead><tr><th>#</th><th>Ticker</th>"
             "<th>Technical reasons</th><th>Price</th><th>Move</th><th>Buy</th><th>Stop</th><th>Target 1</th>"
             "<th>Target 2</th></tr></thead><tbody>" + trs + "</tbody></table></div>")
    rules = ("<p class=\"osa-small\">Exits: sell with a limit order at or just under the bid if it trades below the "
             "stop (stop orders do not trigger overnight); after Target 2 raise your exit to your cost; be out by 4 AM "
             "or carry it into the pre-market with a stop.</p>")
    return (head + note + fig + table + rules + "\n<p class=\"osa-small osa-muted\">Updated "
            + _esc_s(generated_text(now)) + ".</p>")


def html(rows, now, chart=False):
    """The run stamp + the SIP fragment; chart: the night chart exists (only then is its <img> in the fragment)."""
    return "<!-- osa-sip-run phase=night epoch=%d -->\n" % int(now) + fragment(render(rows, now, chart))


_WHOLE = re.compile(r"-?[0-9]+\Z")


def cell_value(s):
    """A cell of a pandas CSV back to its value: "" None, True / False, a whole number int, a number float, else text."""
    if s == "":
        return None
    if s == "True":
        return True
    if s == "False":
        return False
    if _WHOLE.match(s):
        return int(s)
    x = parse_float_text(s)
    return x if x is not None else s


def _csv_rows(csv):
    return [{csv.header[c]: cell_value(csv.cell(r, c)) for c in range(len(csv.header))} for r in range(len(csv.rows))]


def html_from_csv(text, now, chart):
    """The same fragment from the list's published CSV: (html, "") or ("", why) when the text is not the night list."""
    csv = parse_csv(text)
    for c in ("DT_Rank", "Ticker", "Reference_Price", "Buy_Start", "Stop_Exit"):
        if csv.col(c) < 0:
            return "", "not the overnight list (no column " + c + ")"
    return html(_csv_rows(csv), now, chart), ""


def archive_name(now):
    """sip_daytrade_top10_night_<YYYYMMDD_HHMMSS ET>.csv."""
    e = cal.to_et(now)
    return "sip_daytrade_top10_night_%04d%02d%02d_%02d%02d%02d.csv" % (e.date.y, e.date.m, e.date.d, e.minute // 60,
                                                                       e.minute % 60, e.second)


def history_line(rows, now):
    """Tonight's quote line ({"time", "quotes"}) or "" when no row has an overnight quote."""
    pts = {}
    for r in rows:
        if truthy(r.get("Night_Last")):
            b = r.get("AH_Last")
            pts[_str_of(r, "Ticker")] = {"q": float(r["Night_Last"]),
                                         "base": float(b) if _isnum(b) and not is_nan(b) else None}
    if not pts:
        return ""
    return py_dumps_ordered({"time": generated_iso(now), "quotes": pts}, -1) + "\n"


def recorded_planner(text):
    """The engine's own night run: from its sip_daytrade_top10_night_full.csv every ticker is supported overnight with
    its Night_Last as the quote; its after-hours, level and daily columns are the reads. (NightPlanner, "") or
    (None, why)."""
    csv = parse_csv(text)
    for c in ("Ticker", "Night_Last", "AH_Last", "Reference_Price", "Buy_Start", "Stop_Exit", "Bars_Source", "RSI_14"):
        if csv.col(c) < 0:
            return None, "not a night list full CSV (no column " + c + ")"
    rows = {}
    ti = csv.col("Ticker")
    for r, row in enumerate(_csv_rows(csv)):
        t = csv.cell(r, ti)
        if t:
            rows[t] = row

    def pick(t, keys, keep_null):
        row = rows.get(t)
        if row is None:
            return {}
        return {k: row.get(k) for k in keys if keep_null or row.get(k) is not None}

    def view(tickers):
        v = View()
        for t in tickers:
            if t not in rows:
                continue
            v.supported[t] = True
            q = rows[t].get("Night_Last")
            if _isnum(q):
                v.quotes[t] = float(q)
        return v

    def after_hours(t):
        o = pick(t, ("AH_Last", "AH_Change", "AH_Volume", "AH_Day", "Bars_Source"), True)
        if o and o["Bars_Source"] is None:
            o["Bars_Source"] = ""
        return o

    def levels(row):
        return pick(_str_of(row, "Ticker"), ("Reference_Price", "Buy_Start", "Add_Price", "Stop_Exit", "Average_Entry",
                                             "Sell_Target_1", "Sell_Target_2", "Sell_Target_3", "Sell_Target_4",
                                             "Reward_Risk", "Session_Levels"), True)

    def daily(t):
        return pick(t, ("RSI_14", "ADR_Pct", "Direction"), False)

    return NightPlanner(view, after_hours, levels, daily), ""


# ---------------- the live reads from osa_prod's own files (A154) ----------------
#
# The live planner reads only files osa_prod already writes; it makes no request of its own:
#   view          the overnight venue's snapshots (<out_root>/market/snapshots/boats/<epoch>.json), the newest at or
#                 before the run and at most 15 minutes old: a symbol in them trades overnight; its last trade since
#                 20:00 ET is tonight's quote
#   after_hours   the market feed's 1 minute cache (var/osa_sip/cache/mtf/<day>/<SYM>.json, the newest day folder up
#                 to the session day): the last after-hours session (after_hours_from_bars)
#   daily         the SIP model's analyze of the daily cache (var/osa_sip/cache/htf/<day>/<SYM>.json "daily"):
#                 RSI_14, ADR_Pct, Direction
#   levels        the SIP lists' session_levels (the after-hours plan) with the daily profile's Dip_P40 and Runup_P50

SNAPSHOT_MAX_AGE_SEC = 15 * 60


def _newest_day_dir(d, day):
    """the newest day folder (YYYY-MM-DD) under d at or before day; "" when none"""
    best = ""
    try:
        names = os.listdir(d)
    except OSError:
        return ""
    for n in names:
        if len(n) != 10 or not os.path.isdir(d + "/" + n):
            continue
        if cal.parse_date(n) is None:
            continue
        if n <= day and n > best:
            best = n
    return d + "/" + best if best else ""


def _read_doc(path):
    text = json_io.read_text(path)
    if text is None:
        return None
    try:
        return json.loads(text)
    except ValueError:
        return None


def _num_of(o, k):
    v = o.get(k)
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else 0.0


def _plain(v):
    if isinstance(v, float) and v != v:
        return None
    if isinstance(v, dict):
        return {k: _plain(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_plain(x) for x in v]
    return v


def provider_planner(prod_data, out_root="", now=0):
    """The overnight list's live reads (A154): (NightPlanner, "") or (None, why): the feeds-owner guard first, then the
    overnight snapshots (none fresh at now: refused)."""
    o = provider_chain.read_feeds_owner(prod_data)
    if not o.osa():   # one poller per provider: the guard before anything else
        return None, provider_chain.FEEDS_HELD + ("; " + o.error if o.error else "")
    from osa.data.news.hot import FileMarket
    from osa.data.sip import analyze as A
    from osa.data.sip.daytrade import session_levels
    m = FileMarket("", out_root + "/market/snapshots", "")
    m.max_age_sec = SNAPSHOT_MAX_AGE_SEC
    snaps, swhy = m.snapshots("boats", now)
    if snaps is None:
        return None, "no overnight view: " + swhy
    evening_start = cal.from_et(cal.civil_from_days(evening_of(now)), cal.OVERNIGHT_START_MIN)
    sday = cal.iso(cal.civil_from_days(session_day(now)))
    mtf = _newest_day_dir(out_root + "/var/osa_sip/cache/mtf", sday)
    htf = _newest_day_dir(out_root + "/var/osa_sip/cache/htf", cal.iso(cal.to_et(now).date))
    dailies = {}

    def view(tickers):
        v = View()
        for t in tickers:
            sn = snaps.get(t)
            v.supported[t] = sn is not None
            if sn is not None and sn.last > 0 and sn.last_t >= evening_start:
                v.quotes[t] = sn.last
        return v

    def after_hours(t):
        if not mtf:
            return {}
        recs = _read_doc(mtf + "/" + t + ".json")
        if not isinstance(recs, list):
            return {}
        bars = []
        for r in recs:
            if not isinstance(r, dict) or not isinstance(r.get("t"), str):
                continue
            ts = cal.parse_time(r["t"])
            if ts is None:
                continue
            e = cal.to_et(ts)
            b = IntradayBar(cal.days_from_civil(e.date), e.minute, _num_of(r, "o"), _num_of(r, "h"), _num_of(r, "l"),
                            _num_of(r, "c"), _num_of(r, "v"))
            if b.c > 0:
                bars.append(b)
        bars.sort(key=lambda b: (b.day, b.minute))
        ah = after_hours_from_bars(bars)
        if ah:
            ah["Bars_Source"] = "1 minute cache"
        return ah

    def daily_of(t):
        if t in dailies:
            return dailies[t]
        dailies[t] = {}
        if not htf:
            return dailies[t]
        doc = _read_doc(htf + "/" + t + ".json")
        if not isinstance(doc, dict) or not isinstance(doc.get("daily"), list):
            return dailies[t]
        b = A.Bars()
        for r in doc["daily"]:
            if not isinstance(r, dict) or not isinstance(r.get("t"), str):
                continue
            o_, h, l, c = _num_of(r, "o"), _num_of(r, "h"), _num_of(r, "l"), _num_of(r, "c")
            if o_ <= 0 or c <= 0 or h < l:
                continue
            b.push(r["t"][:10], o_, h, l, c, _num_of(r, "v"))
        row, _why = A.analyze(t, b, A.Inputs(), A.Params())
        if isinstance(row, dict):
            dailies[t] = _plain(row)   # as plain json: NaN is null
        return dailies[t]

    def daily(t):
        d = daily_of(t)
        return {k: d[k] for k in ("RSI_14", "ADR_Pct", "Direction") if d.get(k) is not None}

    def levels(row):
        r = dict(row)
        d = daily_of(row.get("Ticker") if isinstance(row.get("Ticker"), str) else "")
        for k in ("Dip_P40", "Runup_P50"):
            if isinstance(d.get(k), (int, float)) and not isinstance(d.get(k), bool):
                r[k] = float(d[k])
        lv = session_levels(r, "post")
        if not isinstance(lv, dict):
            return {}
        lv = dict(lv)
        if "Plan_Problem" not in lv:
            lv.pop("Reference_Source", None)   # build() names the reference (overnight quote / after-hours close)
        return lv

    return NightPlanner(view, after_hours, levels, daily), ""


def store_hot_doc(items_dir, facts_file, now):
    """The news candidates: osa_prod's hot list rules (hot_list.py, A155) on its news store at the run, as hot_list.json's
    {"items": [...]}; facts_file: the facts cache (liquidity), "" or missing = unknown"""
    from osa.data.news.hot_list import build_hot_list
    facts = {}
    if facts_file:
        f, _ = json_io.read_json(facts_file)
        if isinstance(f, dict):
            facts = f
    doc = build_hot_list(items_dir, facts, now)
    return json.loads(json.dumps(doc)) if isinstance(doc, dict) else {"items": []}


def overnight_movers(out_root, evening):
    """The overnight scan's movers (<out_root>/news/hot/ah_watch/overnight_<evening>.json "symbols"): ticker ->
    ["overnight mover"]; none when the file is not that evening's"""
    day = cal.iso(cal.civil_from_days(evening))
    doc = _read_doc(out_root + "/news/hot/ah_watch/overnight_" + day + ".json")
    if not isinstance(doc, dict) or doc.get("evening") != day or not isinstance(doc.get("symbols"), dict):
        return {}
    return {t: ["overnight mover"] for t in sorted(doc["symbols"]) if ticker_ok(t)}


# ---------------- one run ----------------

CSV_REL = "screeners/sip/reports/sip_daytrade_top10_night.csv"


def archive_dir(staging):
    return staging + "/screeners/sip/reports/archive"


def chart_path(staging):
    return staging + "/screeners/sip/reports/charts/sip_daytrade_summary_night.svg"


def public_csv_path(staging):
    return staging + "/" + CSV_REL


def html_path(staging):
    return staging + "/screeners/sip/reports/sip_daytrade_night.inc.html"


def stamp_path(staging):
    return staging + "/all_stocks/osa_sip_night_list_last_update.txt"


def night_dir(prod_data):
    return prod_data + "/lists/night"


def status_path(prod_data):
    return prod_data + "/lists/status/night.json"


@dataclass
class NightOptions:
    prod_data: str = ""
    osa_data: str = ""
    staging: str = ""
    recorded: str = ""   # the engine's sip_daytrade_top10_night_full.csv: the recorded planner
    hot_list: str = ""   # default <osa_data>/news/hot/hot_list.json
    reports: str = ""    # default <osa_data>/screeners/sip/reports (the evening's after-hours lists)
    force: bool = False  # run outside the night too
    now: int = 0
    charts: bool = False  # the night chart (SVG, its dated copy and its click map); off: the engine's files only


@dataclass
class NightResult:
    rc: int = 0          # 0 written (or outside the night), 1 failed, 2 refused (no planner)
    message: str = ""
    rows: int = 0


def _write_status(o, r):
    path = status_path(o.prod_data)
    st, _ = json_io.read_json(path)
    if not isinstance(st, dict):
        st = {}
    st["list"] = "night"
    st["file"] = html_path(o.staging)
    st["last_try"] = cal.et_iso(o.now)
    st["last_rc"] = r.rc
    st["last_message"] = r.message
    if r.rc == 0:
        st["last_success"] = cal.et_iso(o.now)
        st["failures_in_row"] = 0
        st.pop("last_error", None)   # A242: a success shows no stale error (last_message is this run's)
        st["last_source"] = "live" if not o.recorded else "recorded " + os.path.basename(o.recorded)
        st["rows"] = r.rows
    else:
        f = st.get("failures_in_row", 0)
        st["failures_in_row"] = (f if isinstance(f, int) and not isinstance(f, bool) else 0) + 1
        st["last_error"] = r.message
    json_io.atomic_write(path, json_io.dump1(st) + "\n")


def _record_history(d, line, evening):
    """Tonight's quote line appended; history files older than HISTORY_DAYS evenings removed."""
    if not line:
        return
    path = d + "/" + cal.iso(cal.civil_from_days(evening)) + ".jsonl"

    def append():
        text = json_io.read_text(path) or ""
        json_io.atomic_write(path, text + line)

    json_io.with_lock(path, append)
    keep = cal.iso(cal.civil_from_days(evening - HISTORY_DAYS))
    try:
        names = os.listdir(d)
    except OSError:
        return
    for n in names:
        if len(n) == 16 and n[10:] == ".jsonl" and n[4] == "-" and n[7] == "-" and n[:10] < keep:
            for p in (d + "/" + n, d + "/" + n + ".lock"):
                try:
                    os.remove(p)
                except OSError:
                    pass


def _archive_run(staging, public_text, now):
    """The per-run archive, kept HISTORY_DAYS (30) days: older night archives are removed (by the stamp's day)."""
    d = archive_dir(staging)
    json_io.atomic_write(d + "/" + archive_name(now), public_text)
    old = cal.civil_from_days(cal.days_from_civil(cal.to_et(now).date) - HISTORY_DAYS)
    keep = "%04d%02d%02d" % (old.y, old.m, old.d)
    pre = "sip_daytrade_top10_night_"
    try:
        names = os.listdir(d)
    except OSError:
        return
    for n in names:
        if len(n) == len(pre) + 19 and n.startswith(pre) and n.endswith(".csv") and n[len(pre):len(pre) + 8] < keep:
            try:
                os.remove(d + "/" + n)
            except OSError:
                pass


def run(o):
    """One overnight list run. Reads the hot list and the evening's after-hours lists read-only; writes only under the
    twin's data folder."""
    r = NightResult()
    if not o.force and not in_night(o.now):
        r.message = "outside the night (20:00-04:00 before a trading day): nothing to do"
        return r
    cfg, why = load_lists_config(o.prod_data)
    if cfg is None:
        r = NightResult(1, "etc/lists.json: " + why)
        _write_status(o, r)
        return r
    plan, why = load_sip_plan_settings(o.prod_data, "")
    if plan is None:
        r = NightResult(1, why)
        _write_status(o, r)
        return r
    live = not o.recorded
    evening = evening_of(o.now)
    if live:   # A154: the live reads from osa_prod's own files, behind the feeds guard
        planner, why = provider_planner(o.prod_data, o.staging, o.now)
        if planner is None:
            r = NightResult(2, "no overnight reads: " + why)
            _write_status(o, r)
            return r
    else:
        text = json_io.read_text(o.recorded)
        planner, why = (None, "") if text is None else recorded_planner(text)
        if planner is None:
            r = NightResult(1, o.recorded + ": " + (why or "cannot read"))
            _write_status(o, r)
            return r
    # the news candidates: --hot, else (live) osa_prod's hot list rules on its news store (A155), else (recorded) the engine's
    if o.hot_list:
        hot, _ = json_io.read_json(o.hot_list)
    elif live:
        hot = store_hot_doc(o.prod_data + "/news/items", o.staging + "/news/facts/facts.json", o.now)
    else:
        hot, _ = json_io.read_json(o.osa_data + "/news/hot/hot_list.json")   # none: no news candidates
    if hot is None:
        hot = {}
    extra = overnight_movers(o.staging, evening) if live else {}
    d = night_dir(o.prod_data)
    history, _bad = json_io.read_jsonl(d + "/" + cal.iso(cal.civil_from_days(evening)) + ".jsonl")
    b = build(hot, o.reports or o.osa_data + "/screeners/sip/reports", history, settings_of(cfg), planner, o.now, extra)
    if b.rows and o.charts:
        # the chart (tonight's quote history with this pass, before the page): its dated copy
        # archive/charts/sip_daytrade_summary_night_<stamp>.svg and its click map under <staging>/var/internal
        from osa.charts import sip_charts, sip_timelines
        from osa.data.sip.daytrade import Clock
        hist = list(history)
        line = history_line(b.rows, o.now)
        try:
            j = json.loads(line) if line else None
        except ValueError:
            j = None
        if isinstance(j, dict):
            hist.append(j)
        stamp = archive_name(o.now)[len("sip_daytrade_top10_night_"):][:15]
        dopt = sip_charts.DrawOptions(plan=False)
        dr = sip_charts.DrawResult()
        sip_timelines.write_summary_chart(o.staging, sip_timelines.night_chart_rows(b.rows, hist), None,
                                          Clock.from_ns(int(o.now) * 1000000000), stamp, "night", dopt, dr)
        if dr.failed:
            b.log.append("night chart not drawn")
    elif b.rows:
        b.log.append("night chart not drawn (--charts not given)")
    chart = os.path.exists(chart_path(o.staging))   # no <img> until a chart exists
    pub = public_csv(b.rows, plan.legacy_columns)
    for path, body in ((o.staging + "/var/internal/" + CSV_REL, internal_csv(b.rows, plan.legacy_columns)),
                       (public_csv_path(o.staging), pub),
                       (html_path(o.staging), html(b.rows, o.now, chart)),
                       (d + "/sip_daytrade_top10_night_full.csv", full_csv(b.rows)),
                       (stamp_path(o.staging), "%d\n" % int(o.now))):
        ok, why = json_io.atomic_write(path, body)
        if not ok:
            r = NightResult(1, "cannot write: " + why)
            _write_status(o, r)
            return r
    _record_history(d, history_line(b.rows, o.now), evening)
    # the archive is the validation replay's input (never published): the engine's columns in both modes (Add_Price)
    _archive_run(o.staging, pub if plan.legacy_columns else public_csv(b.rows, True), o.now)
    r.rows = len(b.rows)
    r.message = "night list: %d picks written (%s)" % (r.rows, public_csv_path(o.staging))
    for line in b.log:
        r.message += "\n  " + line
    _write_status(o, r)
    return r
