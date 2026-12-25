# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The twin's ONE way in for market data. It makes no market-data API call of its own: a MarketSource reads files
other programs already write.
  FixtureSource  a replay folder (plan.jsonl, bars/<SYMBOL>.json, decisions.jsonl, regime.json, daily.json)
  OsaFileSource  the stock project's live files, read only: the 1 minute bar cache and the SIP day trade plan CSV
"""
import math
import os
from dataclasses import dataclass, field

from osa.calendar import market as cal
from osa.core.cnum import is_num, strtod_all
from osa.core.json_io import read_json, read_jsonl, read_text
from osa.core.types import Bar, Dir, px

NAN = float("nan")


@dataclass
class PlanRow:
    """One SIP plan row as the trader saw it. A short row (side Short) carries its levels in the same fields:
    buy = Short_Entry, add = Short_Add, stop = Stop_Cover, t1 / t2 = Cover_Target_1 / _2, score = Short_Score."""
    time: int = 0
    symbol: str = ""
    side: Dir = Dir.Long
    buy: int = 0
    add: int = 0
    stop: int = 0
    t1: int = 0
    t2: int = 0
    reward_risk: float = NAN
    score: float = NAN
    session_day: str = ""
    session_phase: str = ""     # Session_Phase (pre / regular / post: the session the list was built for; "" = not given)
    direction: str = ""
    entry_style: str = ""
    entry_state: str = ""       # Entry_State (the SIP run's intraday state: "Below stop", "Missed", ...; "" = not given)
    exit_plan: str = ""
    change: float = NAN
    rvol: float = NAN
    catalyst: float = NAN
    reference_price: float = NAN
    atr_pct: float = NAN
    atr14: float = NAN
    resistance: float = NAN
    session_high: float = NAN
    toxicity: float = NAN       # Toxicity, 0-100 (toxicity_limit, A489)
    toxicity_why: str = ""      # Toxicity_Reasons
    fund: bool = False          # an exchange traded fund, by its Company name (etf_allow, etf_deny)
    # News_Hot_Rating (explode / up_lot / ...; "" not known): from the list's internal twin, only when the core reads it
    news_rating: str = ""
    news_time: str = ""         # News_Hot_Time: when the story behind news_rating was published (ISO; "" not known)


@dataclass
class RecordedDecision:
    time: int = 0
    decision: object = field(default_factory=dict)


class MarketSource:
    def symbols(self, day):
        raise NotImplementedError

    def bars(self, symbol, day):
        raise NotImplementedError

    def plan(self, day):
        raise NotImplementedError

    def decisions(self, day):
        return []

    def regime_info(self, day):
        return None

    def daily_info(self, day):
        return None


def _jpx(j, k):
    v = j.get(k)
    return px(float(v)) if is_num(v) else 0


def _str(j, k):
    v = j.get(k)
    return v if isinstance(v, str) else ""


def parse_bars(j):
    """An OSA bar cache file ([{"t": "...Z", "o", "h", "l", "c", "v"}...]) as bars in time order, one per minute."""
    out = []
    if not isinstance(j, list):
        return out
    for r in j:
        if not isinstance(r, dict) or not isinstance(r.get("t"), str):
            continue
        t = cal.parse_time(r["t"])
        if t is None:
            continue
        v = r.get("v")
        b = Bar(t, _jpx(r, "o"), _jpx(r, "h"), _jpx(r, "l"), _jpx(r, "c"), int(v) if is_num(v) else 0)
        if b.o <= 0 or b.h <= 0 or b.l <= 0 or b.c <= 0 or b.l > b.h:
            continue
        out.append(b)
    out.sort(key=lambda b: b.t)
    dedup = []
    for b in out:
        if not dedup or dedup[-1].t != b.t:
            dedup.append(b)
    return dedup


_FUND_WORDS = (" etf ", " etfs ", " etn ", " etns ", " proshares ", " direxion ", " ishares ", " spdr ")


def is_fund_name(company):
    """A489: a company name that is an exchange traded fund's or note's"""
    s = " " + "".join(c.lower() if (c.isascii() and c.isalnum()) else " " for c in company) + " "
    return any(w in s for w in _FUND_WORDS)


def plan_row_from_json(j):
    r = PlanRow()
    if isinstance(j.get("time"), str):
        r.time = cal.parse_time(j["time"]) or 0
    r.symbol = _str(j, "ticker")
    if j.get("side") == "short":
        r.side = Dir.Short
    r.buy, r.add, r.stop, r.t1, r.t2 = (_jpx(j, k) for k in ("buy", "add", "stop", "t1", "t2"))
    if is_num(j.get("rr")):
        r.reward_risk = float(j["rr"])
    if is_num(j.get("score")):
        r.score = float(j["score"])
    r.direction, r.entry_style, r.exit_plan = _str(j, "direction"), _str(j, "entry_style"), _str(j, "exit_plan")
    r.entry_state = _str(j, "entry_state")

    def dnum(k):
        v = j.get(k)
        return float(v) if is_num(v) else NAN
    r.reference_price = dnum("reference_price")
    r.atr_pct = dnum("atr_pct")
    r.atr14 = dnum("atr_14")
    r.resistance = dnum("resistance")
    r.session_high = dnum("session_high")
    r.toxicity = dnum("toxicity")
    r.toxicity_why = _str(j, "toxicity_why")
    r.fund = j.get("fund") is True
    r.news_rating = _str(j, "news_rating")
    r.news_time = _str(j, "news_time")
    return r


def _json_stems(folder):
    try:
        names = os.listdir(folder)
    except OSError:
        return []
    return sorted(n[:-5] for n in names if n.endswith(".json") and len(n) > 5)


class FixtureSource(MarketSource):
    def __init__(self, folder):
        self.dir = folder

    def symbols(self, day):
        return _json_stems(os.path.join(self.dir, "bars"))

    def bars(self, symbol, day):
        j, _ = read_json(os.path.join(self.dir, "bars", symbol + ".json"))
        if j is None:
            return []
        return [b for b in parse_bars(j) if cal.to_et(b.t).date == day]

    def plan(self, day):
        out = []
        for j in read_jsonl(os.path.join(self.dir, "plan.jsonl"))[0]:
            if not isinstance(j, dict):
                continue
            r = plan_row_from_json(j)
            if r.symbol and r.time > 0 and cal.to_et(r.time).date == day:
                out.append(r)
        out.sort(key=lambda r: r.time)
        return out

    def regime_info(self, day):
        return read_json(os.path.join(self.dir, "regime.json"))[0]

    def daily_info(self, day):
        return read_json(os.path.join(self.dir, "daily.json"))[0]

    def decisions(self, day):
        out = []
        for j in read_jsonl(os.path.join(self.dir, "decisions.jsonl"))[0]:
            if not isinstance(j, dict) or not isinstance(j.get("time"), str):
                continue
            t = cal.parse_time(j["time"])
            if t is None or cal.to_et(t).date != day:
                continue
            out.append(RecordedDecision(t, j.get("decision", {})))
        out.sort(key=lambda d: d.time)
        return out


class OsaFileSource(MarketSource):
    """The stock project's files, read only: <osa_data>/var/osa_sip/cache/bars1m/<day>/<SYMBOL>.json and the plan
    CSV (its rows carry no time: they are stamped with the file's modification time). The folder is always handed
    in by the caller (never a built-in path)."""

    def __init__(self, osa_data, plan_csv):
        self.osa, self.plan_csv = osa_data, plan_csv

    def _day_dir(self, day):
        return os.path.join(self.osa, "var", "osa_sip", "cache", "bars1m", cal.iso(day))

    def symbols(self, day):
        return _json_stems(self._day_dir(day))

    def bars(self, symbol, day):
        j, _ = read_json(os.path.join(self._day_dir(day), symbol + ".json"))
        return [] if j is None else parse_bars(j)

    def plan(self, day):
        text = read_text(self.plan_csv)
        try:
            mtime = int(os.stat(self.plan_csv).st_mtime)
        except OSError:
            return []
        if text is None:
            return []
        return [r for r in parse_plan_csv(text, mtime) if cal.to_et(r.time).date == day]


def csv_rows(text):
    """The rows of a CSV text (quotes, "" inside quotes, CRLF)."""
    rows = [[]]
    cell = []
    q = False
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if q:
            if c == '"' and i + 1 < n and text[i + 1] == '"':
                cell.append('"')
                i += 1
            elif c == '"':
                q = False
            else:
                cell.append(c)
        elif c == '"':
            q = True
        elif c == ",":
            rows[-1].append("".join(cell))
            cell = []
        elif c in "\n\r":
            if c == "\r" and i + 1 < n and text[i + 1] == "\n":
                i += 1
            rows[-1].append("".join(cell))
            cell = []
            rows.append([])
        else:
            cell.append(c)
        i += 1
    if cell or rows[-1]:
        rows[-1].append("".join(cell))
    while rows and (not rows[-1] or (len(rows[-1]) == 1 and rows[-1][0] == "")):
        rows.pop()
    return rows


def _num(s):
    if not s:
        return NAN
    d = strtod_all(s)
    return NAN if d is None else d


def _price(s):
    d = _num(s)
    return px(d) if math.isfinite(d) else 0


def plan_csv_path(root, short_side, phase=""):
    """The plan file a core trades: <root>/screeners/sip/reports/sip_daytrade_top10.csv, or for the short side the
    session's own short list when it is there, else the blended sip_daytrade_short_top10.csv."""
    reports = os.path.join(root, "screeners", "sip", "reports")
    if not short_side:
        return os.path.join(reports, "sip_daytrade_top10.csv")
    if phase:
        own = os.path.join(reports, "sip_daytrade_short_top10_" + phase + ".csv")
        if os.path.exists(own):
            return own
    return os.path.join(reports, "sip_daytrade_short_top10.csv")


def long_plan_csv(root, phase, extended):
    """A258: the long list a core trades in a session. extended_hours on: the session's own list
    sip_daytrade_top10_<pre|regular|post>.csv (regular: the blended list when there is no regular file); off, or
    outside the sessions: the blended sip_daytrade_top10.csv."""
    reports = os.path.join(root, "screeners", "sip", "reports")
    blended = os.path.join(reports, "sip_daytrade_top10.csv")
    if not extended or phase not in ("pre", "regular", "post"):
        return blended
    own = os.path.join(reports, "sip_daytrade_top10_" + phase + ".csv")
    if phase == "regular" and not os.path.exists(own):
        return blended
    return own


def plan_twin_path(csv):
    """the internal twin of a list (<root>/var/internal/screeners/sip/reports/<name>, holding the News_Hot_Rating
    column the public list leaves out) of the list file under <root>/screeners/sip/reports/ ("": not that layout)"""
    reports = os.path.dirname(csv)
    sip = os.path.dirname(reports)
    scr = os.path.dirname(sip)
    if os.path.basename(reports) != "reports" or os.path.basename(sip) != "sip" or os.path.basename(scr) != "screeners":
        return ""
    return os.path.join(os.path.dirname(scr), "var", "internal", "screeners", "sip", "reports", os.path.basename(csv))


def add_news_ratings(rows, twin_text):
    """sets news_rating and news_time (News_Hot_Rating, News_Hot_Time) of each row without a rating from the twin
    list's text (by Ticker)"""
    t = csv_rows(twin_text)
    if len(t) < 2:
        return
    head = t[0]
    tk = head.index("Ticker") if "Ticker" in head else None
    nr = head.index("News_Hot_Rating") if "News_Hot_Rating" in head else None
    nt = head.index("News_Hot_Time") if "News_Hot_Time" in head else None
    if tk is None or nr is None:
        return
    by = {}
    for r in t[1:]:
        if tk < len(r) and nr < len(r) and r[nr] and r[tk] not in by:
            by[r[tk]] = (r[nr], r[nt] if nt is not None and nt < len(r) else "")
    for p in rows:
        if p.news_rating or p.symbol not in by:
            continue
        p.news_rating, p.news_time = by[p.symbol]


def session_list_rows(rows, phase, day):
    """A258: a session list's rows for `day` in `phase` (pre / post: none when the list was built for another
    session), only the rows whose Session_Day is the day or not given"""
    if not rows:
        return []
    if phase in ("pre", "post") and rows[0].session_phase != phase:
        return []
    return [r for r in rows if not r.session_day or r.session_day[:10] == day]


def parse_plan_csv(text, stamp):
    """The SIP day trade CSV as plan rows stamped at `stamp`. A short list (its header has Short_Entry) gives short
    rows."""
    rows = csv_rows(text)
    if len(rows) < 2:
        return []
    col = {}
    for i, name in enumerate(rows[0]):
        col[name] = i

    def get(r, k):
        i = col.get(k)
        return "" if i is None or i >= len(r) else r[i]

    out = []
    if "Short_Entry" in col:
        for r in rows[1:]:
            side = get(r, "Side")
            if side and side != "short":
                continue
            p = PlanRow(time=stamp, side=Dir.Short, symbol=get(r, "Ticker"))
            p.buy, p.add, p.stop = _price(get(r, "Short_Entry")), _price(get(r, "Short_Add")), _price(get(r, "Stop_Cover"))
            p.t1, p.t2 = _price(get(r, "Cover_Target_1")), _price(get(r, "Cover_Target_2"))
            p.reward_risk = _num(get(r, "Reward_Risk"))
            p.score = _num(get(r, "Short_Score"))
            p.direction = get(r, "Direction")
            p.session_day = get(r, "Session_Day")
            p.session_phase = get(r, "Session_Phase")
            p.change = _num(get(r, "Change"))
            p.rvol = _num(get(r, "RVOL"))
            if p.symbol and p.buy > 0 and p.stop > 0:
                out.append(p)
        return out
    for r in rows[1:]:
        p = PlanRow(time=stamp, symbol=get(r, "Ticker"))
        p.buy, p.add, p.stop = _price(get(r, "Buy_Start")), _price(get(r, "Add_Price")), _price(get(r, "Stop_Exit"))
        p.t1, p.t2 = _price(get(r, "Sell_Target_1")), _price(get(r, "Sell_Target_2"))
        p.reward_risk = _num(get(r, "Reward_Risk"))
        p.score = _num(get(r, "Day_Trade_Score"))
        p.direction = get(r, "Direction")
        p.entry_style = get(r, "Entry_Style")
        p.entry_state = get(r, "Entry_State")
        p.session_day = get(r, "Session_Day")
        p.session_phase = get(r, "Session_Phase")
        p.change = _num(get(r, "Change"))
        p.rvol = _num(get(r, "RVOL"))
        p.catalyst = _num(get(r, "DT_Catalyst"))
        p.reference_price = _num(get(r, "Reference_Price"))
        if not (math.isfinite(p.reference_price) and p.reference_price != 0):
            p.reference_price = _num(get(r, "Close"))
        p.atr_pct = _num(get(r, "ATR_Pct"))
        p.atr14 = _num(get(r, "ATR_14"))
        p.resistance = _num(get(r, "Resistance"))
        p.session_high = _num(get(r, "Session_High"))
        p.toxicity = _num(get(r, "Toxicity"))
        p.toxicity_why = get(r, "Toxicity_Reasons")
        p.fund = is_fund_name(get(r, "Company"))
        if p.symbol and p.buy > 0 and p.stop > 0:
            out.append(p)
    return out
