# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The FAM company fundamentals cache, `osa_services market fam-fundamentals`.

Each company's {"epoch", "row", "checks", "signals"} goes to <output root>/var/osa_fam/fundamentals/<T>.json (a '^'
in the ticker written IDX_), json.dumps text with NaN as null. The FAM model and the company reports read it.

The data, through the fundamentals provider chain (saved answers only):
  finviz_elite (paid)  the overview, valuation, financial and ownership exports (every exchange, average volume over
                       50K, US) joined by ticker, and each company's whole table row (view 152, columns 0-160) as
                       .info keys; the last split from the corporate actions (the paid quotes provider)
  yfinance (free)      the backup: quoteSummary as .info, no export tables
  sec_edgar            supplement: companyfacts for the trailing 12 months cash flows, EBITDA and total debt, and the
                       statements of Altman Z''
  nasdaq_splits        supplement: the split calendar (upcoming reverse splits)
A score key the paid answer still lacks after EDGAR is filled from one quoteSummary (only those keys).

NOTICE: Rules based estimate from public market data. It is not financial advice."""
import json
import math
import os
import re
import time

from osa.calendar import market as cal
from osa.core import json_io
from osa.data import provider_chain as pc

from . import sources
from .feed import csv_rows
from .pnum import pandas_xstrtod, parse_number
from .pyjson import py_dumps, py_repr
from .yahoo import parse_summary

NAN = float("nan")
_WS = " \t\r\n\f\v"


def _isnan(v):
    return isinstance(v, float) and math.isnan(v)


def _is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _jget(o, k):
    return o.get(k) if isinstance(o, dict) else None


def fixed(v, dec):
    return "%.*f" % (dec, v)


def commas(f):
    start = 1 if f[:1] in ("-", "+") else 0
    dot = f.find(".")
    if dot < 0:
        dot = len(f)
    ip = f[start:dot]
    o = ""
    for k, i in enumerate(range(len(ip) - 1, -1, -1), 1):
        o = ip[i] + o
        if k % 3 == 0 and i > 0:
            o = "," + o
    return f[:start] + o + f[dot:]


def _pctf(v, dec):
    return "%.*f%%" % (dec, v * 100.0)


def gfmt(v, prec=6):
    return "%.*g" % (prec, v)


def py_round2(x, d):
    if not math.isfinite(x):
        return x
    r = float("%.*f" % (d, x))
    if r == 0 and math.copysign(1.0, x) < 0:
        r = -0.0
    return r


def f2(v):
    return fixed(v, 2)


def f1(v):
    return fixed(v, 1)


def p1(v):
    return _pctf(v, 1)


def c0(v):
    return commas(fixed(v, 0))


def _strip(s):
    return s.strip(_WS)


def _upper(s):
    return "".join(c.upper() if "a" <= c <= "z" else c for c in s)


def _lower(s):
    return "".join(c.lower() if "A" <= c <= "Z" else c for c in s)


_STRTOD = re.compile(r"[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?|[+-]?(inf|infinity|nan)", re.I)
_STRTOD_PREFIX = re.compile(r"[ \t\n\v\f\r]*([+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)")


def _strtod_whole(s):
    """C strtod over the whole text (leading white space allowed); None when it does not take it all."""
    t = s.lstrip(_WS)
    if not _STRTOD.fullmatch(t):
        return None
    return float(t)


def _stod_prefix(s):
    """std::stod: the longest number at the start; None when there is none"""
    m = _STRTOD_PREFIX.match(s)
    return float(m.group(1)) if m else None


def to_numeric(t):
    s = _strip(t)
    if not s:
        return NAN
    v = _strtod_whole(s)
    return NAN if v is None else v


UNIT_SCALE = {"Market Cap": 1e6, "Shares Outstanding": 1e6, "Shares Float": 1e6, "Average Volume": 1e3}


def days_from_civil(y, m, d):
    return cal.days_from_civil(cal.Date(y, m, d))


def _jstr(o, k):
    v = _jget(o, k)
    return v if isinstance(v, str) else ""


def _jnum(o, k):
    if not isinstance(o, dict) or k not in o:
        return NAN
    v = o[k]
    if _is_num(v):
        return float(v)
    if isinstance(v, str):
        x = _strtod_whole(v) if v[:1] not in _WS else None
        return NAN if x is None else x
    return NAN


# ---- fundamentals.py
def number(v):
    if v is None or isinstance(v, bool):
        return None
    if _is_num(v):
        x = float(v)
    elif isinstance(v, str):
        s = _strip(v)
        if not s:
            return None
        lo = _lower(s)
        if "x" in lo and "inf" not in lo:
            return None
        x = _strtod_whole(s.replace("_", ""))
        if x is None:
            return None
    else:
        return None
    return x if math.isfinite(x) else None


def truthy_v(v):
    if v is None:
        return False
    if isinstance(v, bool):
        return v
    if _is_num(v):
        return v != 0 or _isnan(v)
    if isinstance(v, str):
        return v != ""
    return len(v) > 0


def pystr(v):
    if v is None:
        return "None"
    if isinstance(v, bool):
        return "True" if v else "False"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        return py_repr(v)
    if isinstance(v, str):
        return v
    return json.dumps(v)


NUMBERS = [
    ("Price", ("currentPrice", "regularMarketPrice", "previousClose")), ("Trailing_EPS", ("trailingEps", "epsTrailingTwelveMonths")),
    ("Forward_EPS", ("forwardEps", "epsForward")), ("Trailing_PE", ("trailingPE",)), ("Forward_PE", ("forwardPE",)),
    ("PEG", ("trailingPegRatio", "pegRatio")), ("Price_To_Book", ("priceToBook",)), ("Book_Value", ("bookValue",)),
    ("Price_To_Sales", ("priceToSalesTrailing12Months",)), ("EV_To_EBITDA", ("enterpriseToEbitda",)), ("ROE", ("returnOnEquity",)),
    ("ROA", ("returnOnAssets",)), ("Profit_Margin", ("profitMargins",)), ("Operating_Margin", ("operatingMargins",)),
    ("Gross_Margin", ("grossMargins",)), ("Revenue_Growth", ("revenueGrowth",)),
    ("Earnings_Growth", ("earningsGrowth", "earningsQuarterlyGrowth")), ("Free_Cash_Flow", ("freeCashflow",)),
    ("Operating_Cash_Flow", ("operatingCashflow",)), ("Current_Ratio", ("currentRatio",)), ("Quick_Ratio", ("quickRatio",)),
    ("Total_Cash", ("totalCash",)), ("Total_Debt", ("totalDebt",)), ("Total_Revenue", ("totalRevenue",)), ("EBITDA", ("ebitda",)),
    ("Enterprise_Value", ("enterpriseValue",)), ("Market_Cap", ("marketCap",)),
    ("Dividend_Yield", ("trailingAnnualDividendYield",)), ("Payout_Ratio", ("payoutRatio",)), ("Target_Mean", ("targetMeanPrice",)),
    ("Target_High", ("targetHighPrice",)), ("Target_Low", ("targetLowPrice",)), ("Recommendation_Mean", ("recommendationMean",)),
    ("Analyst_Count", ("numberOfAnalystOpinions",)), ("High_52W", ("fiftyTwoWeekHigh",)), ("Low_52W", ("fiftyTwoWeekLow",)),
    ("Beta", ("beta",)), ("Employees", ("fullTimeEmployees",)), ("Float_Shares", ("floatShares",)),
    ("Shares_Short", ("sharesShort",)), ("Short_Percent_Of_Float", ("shortPercentOfFloat",)), ("Short_Ratio", ("shortRatio",)),
    ("Avg_Volume", ("averageVolume",)), ("Avg_Volume_10D", ("averageVolume10days",)), ("Insider_Own", ("heldPercentInsiders",)),
    ("Institution_Own", ("heldPercentInstitutions",))]
TEXTS = [
    ("Company", ("longName", "shortName")), ("Exchange", ("exchange",)), ("Sector", ("sector",)), ("Industry", ("industry",)),
    ("City", ("city",)), ("State", ("state",)), ("Country", ("country",)), ("Website", ("website",)), ("Quote_Type", ("quoteType",)),
    ("Recommendation", ("recommendationKey",)), ("Currency", ("financialCurrency", "currency"))]


def extract(info):
    info = info if isinstance(info, dict) else {}
    nums, out = {}, {}
    for name, keys in NUMBERS:
        v = None
        for k in keys:
            x = number(info.get(k))
            if x is not None:
                v = x
                break
        nums[name] = v
        out[name] = None
    for name, keys in TEXTS:
        v = ""
        for k in keys:
            if k in info and truthy_v(info[k]):
                v = pystr(info[k])
                break
        out[name] = v
    raw = number(info.get("debtToEquity"))
    de = raw / 100 if raw is not None else None
    if not nums["Short_Percent_Of_Float"] and nums["Shares_Short"] and nums["Float_Shares"]:
        nums["Short_Percent_Of_Float"] = nums["Shares_Short"] / nums["Float_Shares"]
    price, target = nums["Price"], nums["Target_Mean"]
    up = target / price - 1 if price and target else None
    for name, _ in NUMBERS:
        out[name] = nums[name] if nums[name] is not None else NAN
    out["Debt_To_Equity"] = de if de is not None else NAN
    out["Target_Upside"] = up if up is not None else NAN
    return out


def is_fund(f):
    if not isinstance(f, dict) or not f:
        return False
    q = f["Quote_Type"] if truthy_v(f.get("Quote_Type")) else f.get("quoteType")
    qt = _upper(_strip(pystr(q))) if truthy_v(q) else ""
    ind = _lower(_strip(pystr(f["Industry"]))) if truthy_v(f.get("Industry")) else ""
    return qt in ("ETF", "MUTUALFUND", "CLOSEDENDFUND") or ind == "exchange traded fund"


# ---- elite.py
class RawTable:
    def __init__(self, cols=None, rows=None):
        self.cols, self.rows = list(cols or []), [list(r) for r in (rows or [])]


class Cell:
    def __init__(self, text=False, s="", x=NAN):
        self.text, self.s, self.x = text, s, x


def elite_frame(t):
    out = {}
    numeric = []
    for i in range(len(t.cols)):
        ok = True
        for r in t.rows:
            c = r[i] if i < len(r) else ""
            if c and math.isnan(pandas_xstrtod(c)):
                ok = False
                break
        numeric.append(ok)
    ti = -1
    for i, c in enumerate(t.cols):
        if c == "Ticker":
            ti = i
    if ti < 0:
        return out
    for r in t.rows:
        row = {}
        for i, col in enumerate(t.cols):
            c = r[i] if i < len(r) else ""
            cell = Cell()
            if col in UNIT_SCALE:
                cell.x = ((NAN if not c else pandas_xstrtod(c)) if numeric[i] else to_numeric(c)) * UNIT_SCALE[col]
            elif numeric[i]:
                cell.x = NAN if not c else pandas_xstrtod(c)
            elif not c:
                cell.x = NAN
            else:
                cell.text, cell.s = True, c
            row[col] = cell
        tk = r[ti] if ti < len(r) else ""
        if tk:
            out[tk] = row
    return out


def _cell_number(r, col):
    c = r.get(col)
    if c is None:
        return NAN
    return parse_number(c.s) if c.text else c.x


def _cell_text(r, col):
    c = r.get(col)
    if c is None:
        return ""
    if c.text:
        return _strip(c.s)
    return "" if math.isnan(c.x) else _strip(py_repr(c.x))


ELITE_NUMS = [
    ("Price", "Price"), ("Trailing_PE", "P/E"), ("Forward_PE", "Forward P/E"), ("PEG", "PEG"), ("Price_To_Book", "P/B"),
    ("Price_To_Sales", "P/S"), ("ROE", "Return on Equity"), ("ROA", "Return on Assets"), ("Profit_Margin", "Profit Margin"),
    ("Operating_Margin", "Operating Margin"), ("Gross_Margin", "Gross Margin"), ("Current_Ratio", "Current Ratio"),
    ("Quick_Ratio", "Quick Ratio"), ("Dividend_Yield", "Dividend Yield"), ("Market_Cap", "Market Cap"),
    ("Short_Percent_Of_Float", "Short Float"), ("Short_Ratio", "Short Ratio"), ("Float_Shares", "Shares Float"),
    ("Avg_Volume", "Average Volume"), ("Insider_Own", "Insider Ownership"), ("Institution_Own", "Institutional Ownership"),
    ("Revenue_Growth", "Sales Growth Past 5 Years"), ("Earnings_Growth", "EPS Growth This Year")]


def extract_elite(row):
    out = {n: float(_cell_number(row, c)) for n, c in ELITE_NUMS}
    out["Debt_To_Equity"] = float(_cell_number(row, "Total Debt/Equity"))
    for t in ("Company", "Sector", "Industry"):
        out[t] = _cell_text(row, t)
    return out


def elite_fundamentals(tables):
    merged, merged_cols, first = {}, set(), True
    for per_ex in tables:
        table_cols, frame, seen = [], {}, set()
        for t in per_ex:
            frame.update(elite_frame(t))
            for c in t.cols:
                if c not in seen:
                    seen.add(c)
                    table_cols.append(c)
        newcols = [c for c in table_cols if first or c not in merged_cols]
        for tk, row in frame.items():
            m = merged.setdefault(tk, {})
            for c in newcols:
                if c in row:
                    m[c] = row[c]
        merged_cols.update(newcols)
        first = False
    out = {}
    for tk in sorted(merged):
        k = _upper(_strip(tk))
        if k:
            out[k] = extract_elite(merged[tk])
    return out


def merge_fundamentals(base, elite):
    if not isinstance(elite, dict) or not elite:
        return base
    out = dict(base)
    for k, v in elite.items():
        if isinstance(v, str):
            if v:
                out[k] = v
        elif v is not None and not _isnan(v):
            out[k] = v

    def good(v):
        return v is not None and not _isnan(v) and truthy_v(v)
    price, target = out.get("Price"), out.get("Target_Mean")
    out["Target_Upside"] = float(target) / float(price) - 1 if good(price) and good(target) else NAN
    return out


# ---- toxic.py
_RATIO = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*(?::|-?\s*for\s*-?|/)\s*(\d+(?:\.\d+)?)\s*$", re.I | re.A)


def split_ratio(v):
    text = pystr(v) if truthy_v(v) else ""
    m = _RATIO.match(text)
    if not m or m.end() != len(text):
        return None
    nw, old = float(m.group(1)), float(m.group(2))
    return nw / old if nw > 0 and old > 0 else None


def _ratio_text(r):
    return "1-for-" + gfmt(1 / r) if r < 1 else gfmt(r) + "-for-1"


def iso_day(d):
    return time.strftime("%Y-%m-%d", time.gmtime(d * 86400))


_US = re.compile(r"\d{1,2}/\d{1,2}/\d{4}")
_ISOD = re.compile(r"\d{4}-\d{1,2}-\d{1,2}")


def to_day(v):
    if v is None:
        return None
    n = number(v)
    if n is not None and n > 0:
        return int(math.floor(n / 86400.0))
    if isinstance(v, (bool, int, float)):
        return None
    s = _strip(pystr(v))
    if _US.fullmatch(s):
        a, b, c = (int(x) for x in s.split("/"))
        return days_from_civil(c, a, b) if 1 <= a <= 12 and 1 <= b <= 31 else None
    if _ISOD.fullmatch(s):
        a, b, c = (int(x) for x in s.split("-"))
        if 1 <= b <= 12 and 1 <= c <= 31:
            return days_from_civil(a, b, c)
    return None


def split_calendar(rows, today):
    out = {}
    if not isinstance(rows, list):
        return out
    for row in rows:
        if not isinstance(row, dict):
            continue
        symbol = _upper(_strip(pystr(row["symbol"]))) if truthy_v(row.get("symbol")) else ""
        ratio = split_ratio(row.get("ratio"))
        dv = row["executionDate"] if truthy_v(row.get("executionDate")) else row.get("payableDate")
        d = to_day(dv)
        if not symbol or ratio is None or ratio >= 1 or d is None or today - d > 365:
            continue
        if symbol not in out or d > out[symbol][0]:
            out[symbol] = (d, ratio)
    return out


def nasdaq_split_rows(doc):
    table = doc["data"] if isinstance(doc, dict) and truthy_v(doc.get("data")) else {}
    if not isinstance(table, dict):
        return []
    if truthy_v(table.get("rows")):
        return table["rows"]
    c = table["calendar"] if truthy_v(table.get("calendar")) else {}
    return c["rows"] if isinstance(c, dict) and truthy_v(c.get("rows")) else []


def _items(v):
    if isinstance(v, list):
        return v
    if isinstance(v, dict):
        return list(v.values())
    return []


class Statement:
    def __init__(self):
        self.index, self.rows = [], []

    def empty(self):
        return not self.index


def statement_of(j):
    s = Statement()
    if not isinstance(j, dict):
        return s
    s.index = [pystr(x) for x in _items(j.get("index"))]
    s.rows = [list(_items(r)) for r in _items(j.get("rows"))]
    return s


class _Unreadable(Exception):
    pass


def _latest(st, labels):
    if st.empty():
        return None
    for label in labels:
        at = [i for i, x in enumerate(st.index) if x == label]
        if not at:
            continue
        if len(at) > 1:
            raise _Unreadable()
        if at[0] >= len(st.rows):
            continue
        for v in st.rows[at[0]]:
            x = number(None if isinstance(v, str) else v)
            if x is not None:
                return x
    return None


def altman_z(balance, income):
    try:
        assets = _latest(balance, ("Total Assets",))
        liabilities = _latest(balance, ("Total Liabilities Net Minority Interest", "Total Liabilities"))
        equity = _latest(balance, ("Stockholders Equity", "Common Stock Equity", "Total Equity Gross Minority Interest"))
        retained = _latest(balance, ("Retained Earnings",))
        working = _latest(balance, ("Working Capital",))
        if working is None:
            ca, cl = _latest(balance, ("Current Assets",)), _latest(balance, ("Current Liabilities",))
            if ca is not None and cl is not None:
                working = ca - cl
        ebit = _latest(income, ("EBIT", "Operating Income"))
    except _Unreadable:
        return None
    if not assets or not liabilities or None in (equity, retained, working, ebit):
        return None
    z = 6.56 * working / assets + 3.26 * retained / assets + 6.72 * ebit / assets + 1.05 * equity / liabilities
    return py_round2(z, 2)


# ---- scoring.py
def check_rows(f):
    out = []

    def add(cat, name, value, maximum, fmt, steps, else_words):
        x = NAN if value is None else value
        if math.isnan(x):
            out.append({"Category": cat, "Check": name, "Value": "", "Points": None, "Max": maximum, "Verdict": "no data"})
            return
        points, words = 0, ""
        for test, pts, w in steps:
            if test(x):
                points, words = pts, w
                break
        out.append({"Category": cat, "Check": name, "Value": fmt(x), "Points": points, "Max": maximum,
                    "Verdict": words or else_words})

    def get(k):
        v = _jget(f, k)
        if v is None or _isnan(v) or not _is_num(v):
            return None
        return float(v)
    eps, fwd = get("Trailing_EPS"), get("Forward_EPS")
    add("Profitability", "EPS (ttm)", eps, 5, f2, [(lambda v: v > 0, 5, "profitable")], "losing money")
    F, E = (NAN if fwd is None else fwd), (NAN if eps is None else eps)
    add("Profitability", "Forward EPS vs trailing", F - E, 5, lambda _v: f2(F) + " vs " + f2(E),
        [(lambda v: v > 0 and F > 0, 5, "earnings expected to grow"), (lambda _v: F > 0, 2, "profitable, not growing")],
        "losses expected")
    add("Profitability", "Return on equity", get("ROE"), 8, p1,
        [(lambda v: v >= .15, 8, "excellent (15%+)"), (lambda v: v >= .08, 5, "good (8%+)"), (lambda v: v > 0, 2, "low")],
        "negative")
    add("Profitability", "Net profit margin", get("Profit_Margin"), 7, p1,
        [(lambda v: v >= .15, 7, "high (15%+)"), (lambda v: v >= .05, 4, "healthy (5%+)"), (lambda v: v > 0, 2, "thin")],
        "negative")
    add("Valuation", "Forward P/E", get("Forward_PE"), 8, f2,
        [(lambda v: 0 < v <= 15, 8, "cheap (15 or less)"), (lambda v: 0 < v <= 25, 5, "fair (25 or less)"),
         (lambda v: 0 < v <= 40, 2, "expensive (40 or less)")], "very expensive or no earnings")
    add("Valuation", "PEG ratio", get("PEG"), 7, f2,
        [(lambda v: 0 < v <= 1, 7, "growth at a fair price (1 or less)"), (lambda v: 0 < v <= 2, 4, "fair (2 or less)"),
         (lambda v: 0 < v <= 3, 1, "rich")], "expensive for its growth")
    add("Valuation", "Price / book", get("Price_To_Book"), 5, f2,
        [(lambda v: 0 < v <= 3, 5, "reasonable (3 or less)"), (lambda v: 0 < v <= 6, 2, "high")],
        "very high or negative book value")
    add("Valuation", "EV / EBITDA", get("EV_To_EBITDA"), 5, f2,
        [(lambda v: 0 < v <= 10, 5, "cheap (10 or less)"), (lambda v: 0 < v <= 20, 2, "fair (20 or less)")],
        "expensive or negative EBITDA")
    add("Financial health", "Debt / equity", get("Debt_To_Equity"), 10, f2,
        [(lambda v: 0 <= v < .5, 10, "low debt"), (lambda v: 0 <= v < 1, 7, "moderate debt"), (lambda v: 0 <= v < 2, 3, "high debt")],
        "very high debt or negative equity")
    add("Financial health", "Current ratio", get("Current_Ratio"), 7, f2,
        [(lambda v: v >= 1.5, 7, "strong (1.5+)"), (lambda v: v >= 1, 4, "adequate (1+)")],
        "short term bills exceed short term assets")
    add("Financial health", "Free cash flow", get("Free_Cash_Flow"), 8, c0, [(lambda v: v > 0, 8, "positive")], "burning cash")
    add("Growth", "Revenue growth", get("Revenue_Growth"), 8, p1,
        [(lambda v: v >= .15, 8, "fast (15%+)"), (lambda v: v >= .05, 5, "steady (5%+)"), (lambda v: v > 0, 2, "slow")],
        "shrinking")
    add("Growth", "Earnings growth", get("Earnings_Growth"), 7, p1,
        [(lambda v: v >= .15, 7, "fast (15%+)"), (lambda v: v > 0, 3, "growing")], "shrinking")
    add("Analyst view", "Upside to mean target", get("Target_Upside"), 6, p1,
        [(lambda v: v >= .20, 6, "large (20%+)"), (lambda v: v >= .05, 3, "some (5%+)"), (lambda v: v > 0, 1, "small")],
        "price is above the target")
    add("Analyst view", "Recommendation (1 buy - 5 sell)", get("Recommendation_Mean"), 4, f1,
        [(lambda v: v <= 2, 4, "buy"), (lambda v: v <= 3, 2, "hold")], "sell")
    return out


def _rating(score, coverage, min_coverage):
    if coverage < min_coverage:
        return "Limited data"
    return "Strong" if score >= 70 else "Fair" if score >= 50 else "Weak" if score >= 30 else "Poor"


def fam_score(f, min_coverage):
    rows = check_rows(f)
    total = sum(r["Max"] for r in rows)
    available = sum(r["Max"] for r in rows if r["Points"] is not None)
    earned = sum(r["Points"] for r in rows if r["Points"] is not None)
    score = py_round2(float(100 * earned) / float(available), 1) if available else NAN
    coverage = float(available) / float(total)
    out = {"FAM_Score": score, "FAM_Rating": _rating(score, coverage, min_coverage) if available else "Limited data",
           "FAM_Points": earned, "FAM_Points_Available": available, "Coverage": py_round2(coverage, 2)}
    for cat in ("Profitability", "Valuation", "Financial health", "Growth", "Analyst view"):
        cmax = sum(r["Max"] for r in rows if r["Points"] is not None and r["Category"] == cat)
        pts = sum(r["Points"] for r in rows if r["Points"] is not None and r["Category"] == cat)
        out["Score_" + cat.replace(" ", "_")] = py_round2(float(100 * pts) / float(cmax), 0) if cmax else NAN
    return out, rows


_OTC = {"PNK", "OTC", "OQB", "OQX", "OEM", "OTCMKTS", "OTCQB", "OTCQX", "PINK", "GREY"}


class ToxicInputs:
    def __init__(self, splits=None, statements=None):
        self.splits, self.statements = splits, statements


def assess(f, info, today, cal_entry, inp):
    info = info if isinstance(info, dict) else {}

    def num_of(k):
        return number(_jget(f, k))
    price = num_of("Price")
    e = f["Exchange"] if truthy_v(_jget(f, "Exchange")) else info.get("exchange")
    exchange = _upper(pystr(e)) if truthy_v(e) else ""
    runway = None
    cash, flow = num_of("Total_Cash"), num_of("Operating_Cash_Flow")
    if flow is None:
        flow = num_of("Free_Cash_Flow")
    if flow is not None and flow < 0 and cash is not None:
        runway = py_round2(max(cash, 0.0) / (-flow / 12), 1)
    neg_equity = None
    for k in ("Book_Value", "Price_To_Book", "Debt_To_Equity"):
        v = num_of(k)
        if v is not None:
            neg_equity = v < 0
            break
    ebitda, fcf, debt, cap, current = (num_of(k) for k in ("EBITDA", "Free_Cash_Flow", "Total_Debt", "Market_Cap", "Current_Ratio"))
    warnings = [
        ("Current ratio under 1", current is not None and current < 1, f2(current) if current is not None else ""),
        ("Negative EBITDA and free cash flow", ebitda is not None and fcf is not None and ebitda < 0 and fcf < 0,
         "" if ebitda is None or fcf is None else "EBITDA " + c0(ebitda) + ", FCF " + c0(fcf)),
        ("Debt above the market cap", debt is not None and cap is not None and cap > 0 and debt > cap,
         "" if debt is None or cap is None else c0(debt) + " vs " + c0(cap)),
        ("Market cap under $25M", cap is not None and 0 < cap < 25e6, c0(cap) if cap is not None else "")]
    last_ratio = split_ratio(info.get("lastSplitFactor"))
    whits = sum(1 for w in warnings if w[1])
    first_look = (cal_entry is not None or (last_ratio is not None and last_ratio < 1) or bool(neg_equity) or
                  (runway is not None and runway < 12) or (price is not None and price < 1.0) or exchange in _OTC or whits >= 1)
    history = inp.splits() if inp.splits and last_ratio is not None and last_ratio < 1 else None
    z = None
    if inp.statements and first_look:
        st = inp.statements()
        if st is not None:
            z = altman_z(st[0], st[1])
    found = []
    for d0, r0 in history or []:
        r, d = number(r0), to_day(d0)
        if r is not None and 0 < r < 1 and d is not None:
            found.append((d, r))
    r, d = split_ratio(info.get("lastSplitFactor")), to_day(info.get("lastSplitDate"))
    if r is not None and r < 1 and d is not None:
        found.append((d, r))
    if cal_entry is not None:
        found.append(cal_entry)
    found.sort()
    splits = []
    for x in found:
        if not splits or x[0] - splits[-1][0] > 5:
            splits.append(x)
    past = [x for x in splits if x[0] <= today]
    recent = [x for x in past if today - x[0] <= 365]
    serial = [x for x in past if today - x[0] <= 3 * 365]
    upcoming = cal_entry if cal_entry is not None and cal_entry[0] > today else None

    def when(items):
        return ", ".join(_ratio_text(x[1]) + " on " + iso_day(x[0]) for x in items)
    signals = []

    def add(group, name, hit, value, known=True):
        signals.append({"Group": group, "Signal": name, "Value": value, "Hit": bool(hit) if known else None})
    rw = when(recent[-1:])
    add("Reverse split", "Reverse split in the last 12 months", bool(recent), rw or "none found")
    add("Reverse split", "2+ reverse splits in 3 years", len(serial) >= 2, str(len(serial)) + (": " + when(serial) if serial else ""))
    up_text = _ratio_text(upcoming[1]) + " on " + iso_day(upcoming[0]) if upcoming else ""
    add("Reverse split", "Upcoming reverse split", upcoming is not None, up_text if upcoming else "none announced")
    add("Severe distress", "Negative shareholders' equity", bool(neg_equity),
        "" if neg_equity is None else ("liabilities exceed assets" if neg_equity else "positive"), neg_equity is not None)
    ocf = num_of("Operating_Cash_Flow") is not None
    add("Severe distress", "Cash runway under 12 months", runway is not None and runway < 12,
        "not burning cash" if runway is None and ocf else "" if runway is None else gfmt(runway) + " months",
        runway is not None or ocf)
    add("Severe distress", "Altman Z'' under 1.1", z is not None and z < 1.1, f2(z) if z is not None else "", z is not None)
    add("Delisting", "Price under $1 (exchange minimum bid)", price is not None and price < 1.0,
        f2(price) if price is not None else "", price is not None)
    add("Delisting", "Trades over the counter", exchange in _OTC, exchange, bool(exchange))
    for name, hit, value in warnings:
        add("Warning sign", name, hit, value, bool(value))
    hits = {}
    for s in signals:
        if s["Hit"] is True:
            hits[s["Group"]] = hits.get(s["Group"], 0) + 1
    severe = hits.get("Severe distress", 0) + hits.get("Delisting", 0)
    status = ""
    if (hits.get("Reverse split") and severe) or severe >= 2:
        status = "Toxic"
    elif hits.get("Reverse split") or severe or hits.get("Warning sign", 0) >= 2:
        status = "At risk"
    reasons = "; ".join(s["Signal"] + (" (" + s["Value"] + ")" if s["Value"] else "") for s in signals
                        if s["Hit"] is True and s["Group"] != "Warning sign")
    if status and hits.get("Warning sign"):
        warns = ", ".join(s["Signal"] for s in signals if s["Hit"] is True and s["Group"] == "Warning sign")
        reasons = "warning signs: " + warns if not reasons else reasons + "; warning signs: " + warns
    fields = {"Toxic_Status": status, "Toxic_Reasons": reasons if status else "", "Reverse_Splits_3Y": len(serial),
              "Last_Reverse_Split": when(past[-1:]), "Upcoming_Reverse_Split": up_text,
              "Cash_Runway_Months": runway if runway is not None else NAN, "Altman_Z": z if z is not None else NAN}
    return fields, signals


def clean_json(v):
    if isinstance(v, dict):
        return {k: clean_json(x) for k, x in v.items()}
    if isinstance(v, list):
        return [clean_json(x) for x in v]
    if isinstance(v, float) and not math.isfinite(v):
        return None
    return v


def cache_name(ticker):
    return ticker.replace("^", "IDX_")


class Skipped(Exception):
    pass


class NoProfile(Exception):
    pass


LEAD = ("Ticker", "Report", "FAM_Score", "FAM_Rating", "Coverage", "Score_Profitability", "Score_Valuation",
        "Score_Financial_health", "Score_Growth", "Score_Analyst_view", "Toxic_Status", "Toxic_Reasons", "Price", "Generated")


def company(symbol, el, info, today, generated, cal_entry, inp, min_coverage=0.5, include_etfs=False):
    if not include_etfs and is_fund(el):
        raise Skipped()
    if not isinstance(info, dict):
        if not truthy_v(el):
            raise NoProfile("no company profile returned")
        info = {}
    funds = merge_fundamentals(extract(info), el)
    if not include_etfs and is_fund(funds):
        raise Skipped()
    if _isnan(funds.get("Price")) and not truthy_v(funds.get("Company")):
        raise NoProfile("no company profile returned")
    score, checks = fam_score(funds, min_coverage)
    toxic, signals = assess(funds, info, today, cal_entry, inp)
    score.update(toxic)
    if toxic["Toxic_Status"] == "Toxic":
        score["FAM_Rating"] = "Toxic"
    name = cache_name(symbol)
    row = {"Ticker": symbol, "Report": name + "/" + name + ".html", "Generated": generated}
    row.update(score)
    row.update(funds)
    ordered = {k: row[k] for k in LEAD if k in row}
    for k, v in row.items():
        if k not in ordered:
            ordered[k] = v
    return {"row": ordered, "checks": checks, "signals": signals}


def entry_text(epoch, got):
    entry = {"epoch": float(epoch), "row": got["row"], "checks": got["checks"], "signals": got["signals"]}
    if "osa_calc" in got:
        entry["osa_calc"] = got["osa_calc"]   # A219 (fam_calc.py): the OSA-calculated values
    return py_dumps(clean_json(entry))


# ---- the profile reads of a company's table row
def _fz(r, c, scale=1.0):
    if c not in r:
        return NAN
    v = parse_number(r[c])
    return v * scale if math.isfinite(v) else NAN


def _fzs(r, c):
    return _strip(r[c]) if c in r else ""


def _money(s):
    v = _stod_prefix(s.replace(",", ""))
    return NAN if v is None else v


_EXM = {"NASD": "NMS", "NYSE": "NYQ", "AMEX": "ASE", "ARCA": "PCX", "CBOE": "BTS"}
_RANGE = re.compile(r"\s*([\d.,]+)\s*-\s*([\d.,]+)\s*", re.A)


def _llround(v):
    return int(math.floor(abs(v) + 0.5)) * (1 if v >= 0 else -1)


def finviz_profile_info(r, symbol):
    i = {}

    def put(k, v):
        if math.isfinite(v):
            i[k] = float(v)

    def puti(k, v):
        if math.isfinite(v):
            i[k] = _llround(v)

    def puts(k, v):
        if v:
            i[k] = v
    price, shares = _fz(r, "Price"), _fz(r, "Shares Outstanding", 1e6)
    cap, ev = _fz(r, "Market Cap", 1e6), _fz(r, "Enterprise Value", 1e6)
    company_ = _fzs(r, "Company")
    puts("longName", company_)
    puts("shortName", company_)
    puts("symbol", symbol)
    puts("sector", _fzs(r, "Sector"))
    puts("industry", _fzs(r, "Industry"))
    country = _fzs(r, "Country")
    puts("country", "United States" if country == "USA" else country)
    ex = _fzs(r, "Exchange")
    puts("exchange", _EXM.get(ex, ex))
    st, ind = _fzs(r, "Security Type"), _fzs(r, "Industry")
    puts("quoteType", "ETF" if st == "ETF" or ind == "Exchange Traded Fund" else "EQUITY" if st == "Stock" else st)
    puts("currency", "USD")
    put("currentPrice", price)
    put("regularMarketPrice", price)
    put("previousClose", _fz(r, "Prev Close"))
    put("trailingEps", _fz(r, "EPS (ttm)"))
    fpe = _fz(r, "Forward P/E")
    put("forwardPE", fpe)
    if math.isfinite(price) and math.isfinite(fpe) and fpe != 0:
        put("forwardEps", price / fpe)
    put("trailingPE", _fz(r, "P/E"))
    put("trailingPegRatio", _fz(r, "PEG"))
    put("priceToBook", _fz(r, "P/B"))
    book = _fz(r, "Book/sh")
    put("bookValue", book)
    put("priceToSalesTrailing12Months", _fz(r, "P/S"))
    eve = _fz(r, "EV/EBITDA")
    put("enterpriseToEbitda", eve)
    put("enterpriseToRevenue", _fz(r, "EV/Sales"))
    put("returnOnEquity", _fz(r, "Return on Equity"))
    put("returnOnAssets", _fz(r, "Return on Assets"))
    put("profitMargins", _fz(r, "Profit Margin"))
    put("operatingMargins", _fz(r, "Operating Margin"))
    put("grossMargins", _fz(r, "Gross Margin"))
    put("revenueGrowth", _fz(r, "Sales Growth Quarter Over Quarter"))
    put("earningsGrowth", _fz(r, "EPS Growth Quarter Over Quarter"))
    pfcf = _fz(r, "P/Free Cash Flow")
    if math.isfinite(cap) and math.isfinite(pfcf) and pfcf != 0:
        put("freeCashflow", cap / pfcf)
    put("currentRatio", _fz(r, "Current Ratio"))
    put("quickRatio", _fz(r, "Quick Ratio"))
    cash_sh = _fz(r, "Cash/sh")
    if math.isfinite(cash_sh) and math.isfinite(shares):
        put("totalCash", cash_sh * shares)
    de = _fz(r, "Total Debt/Equity")
    if math.isfinite(de):
        put("debtToEquity", de * 100)
    if math.isfinite(de) and math.isfinite(book) and math.isfinite(shares) and book > 0:
        put("totalDebt", de * book * shares)
    put("totalRevenue", _fz(r, "Sales", 1e6))
    if math.isfinite(ev) and math.isfinite(eve) and eve != 0:
        put("ebitda", ev / eve)
    put("netIncomeToCommon", _fz(r, "Income", 1e6))
    put("enterpriseValue", ev)
    put("marketCap", cap)
    puti("sharesOutstanding", shares)
    div = _fz(r, "Dividend TTM")
    if math.isfinite(div) and math.isfinite(price) and price > 0:
        put("trailingAnnualDividendYield", div / price)
    put("trailingAnnualDividendRate", div)
    put("payoutRatio", _fz(r, "Payout Ratio"))
    put("targetMeanPrice", _fz(r, "Target Price"))
    put("recommendationMean", _fz(r, "Analyst Recom"))
    m = _RANGE.fullmatch(_fzs(r, "52-Week Range"))
    if m:
        put("fiftyTwoWeekLow", _money(m.group(1)))
        put("fiftyTwoWeekHigh", _money(m.group(2)))
    put("beta", _fz(r, "Beta"))
    puti("fullTimeEmployees", _fz(r, "Employees"))
    puti("floatShares", _fz(r, "Shares Float", 1e6))
    puti("sharesShort", _fz(r, "Short Interest", 1e6))
    put("shortPercentOfFloat", _fz(r, "Short Float"))
    put("shortRatio", _fz(r, "Short Ratio"))
    puti("averageVolume", _fz(r, "Average Volume", 1e3))
    put("heldPercentInsiders", _fz(r, "Insider Ownership"))
    put("heldPercentInstitutions", _fz(r, "Institutional Ownership"))
    return i


def parse_alpaca_splits(body, out):
    """-> (ok, next_token, why); the splits [(YYYY-MM-DD, ratio)] appended to out"""
    try:
        d = json.loads(body)
    except ValueError:
        d = None
    if not isinstance(d, dict):
        return False, "", "corporate actions: not JSON"
    ca = d.get("corporate_actions")
    if isinstance(ca, dict):
        for k in ("forward_splits", "reverse_splits"):
            if isinstance(ca.get(k), list):
                for s in ca[k]:
                    nw, old, day = _jnum(s, "new_rate"), _jnum(s, "old_rate"), _jstr(s, "ex_date")
                    if not day or not nw > 0 or not old > 0:
                        continue
                    out.append((day, nw / old))
    nt = d.get("next_page_token")
    return True, nt if isinstance(nt, str) else "", ""


def split_factor_text(r):
    return "%g:1" % r if r >= 1 else "1:%g" % (1 / r)


# ---- SEC EDGAR
def _atoll(s):
    m = re.match(r"[ \t\n\v\f\r]*([+-]?\d+)", s)
    return int(m.group(1)) if m else 0


def parse_company_tickers(doc):
    m = {}
    if not isinstance(doc, dict):
        return m
    for r in doc.values():
        if not isinstance(r, dict) or "ticker" not in r or "cik_str" not in r or not isinstance(r["ticker"], str):
            continue
        t = _upper(r["ticker"])
        c = r["cik_str"]
        cik = int(c) if _is_num(c) else _atoll(c) if isinstance(c, str) else 0
        if t not in m:
            m[t] = cik
    return m


def _report_form(f):
    return any(f.startswith(p) for p in ("10-Q", "10-K", "20-F", "40-F"))


def _day_num(t):
    m = re.match(r"[ \t]*([+-]?\d+)-([+-]?\d+)-([+-]?\d+)", t)
    if not m:
        return 0
    return days_from_civil(int(m.group(1)), int(m.group(2)), int(m.group(3)))


def _unit_rows(facts, tax, tag, usd_only):
    try:
        units = facts["facts"][tax][tag]["units"]
    except (KeyError, TypeError):
        return None
    if not isinstance(units, dict) or not units:
        return None
    if "USD" in units:
        return units["USD"]
    return None if usd_only else next(iter(units.values()))


def _tag_values(facts, tag, annual, usd_only=False):
    out, filed = {}, {}
    for tax in ("us-gaap", "ifrs-full"):
        rp = _unit_rows(facts, tax, tag, usd_only)
        if rp is None:
            continue
        for r in _items(rp):
            form, start, end, fd = _jstr(r, "form"), _jstr(r, "start"), _jstr(r, "end"), _jstr(r, "filed")
            if not _report_form(form) or not end or not isinstance(r, dict) or not _is_num(r.get("val")):
                continue
            if annual:
                if not start or form.startswith("10-Q"):
                    continue
                n = _day_num(end) - _day_num(start)
                if n < 350 or n > 380:
                    continue
            elif start:
                continue
            if end not in out or fd >= filed[end]:
                out[end] = float(r["val"])
                filed[end] = fd
        if out:
            break
    return dict(sorted(out.items()))


def _duration_facts(facts, tag, unit="USD"):
    """(start, end, filed, val) of the duration facts of a tag in a unit ("USD"; A219 also "USD/shares", "shares")"""
    out = []
    for tax in ("us-gaap", "ifrs-full"):
        if unit == "USD":
            rp = _unit_rows(facts, tax, tag, True)
        else:
            try:
                units = facts["facts"][tax][tag]["units"]
            except (KeyError, TypeError):
                units = None
            rp = units[unit] if isinstance(units, dict) and unit in units else None
        if rp is None:
            continue
        for r in _items(rp):
            if not _report_form(_jstr(r, "form")) or not _jstr(r, "start") or not isinstance(r, dict) or not _is_num(r.get("val")):
                continue
            out.append((_jstr(r, "start"), _jstr(r, "end"), _jstr(r, "filed"), float(r["val"])))
        if out:
            break
    return out


def _find(fs_, ok):
    best = None
    for f in fs_:
        if ok(f) and (best is None or f[1] > best[1] or (f[1] == best[1] and f[2] > best[2])):
            best = f
    return best


def _ttm_of_tag(facts, tag):
    fs_ = _duration_facts(facts, tag)

    def length(f):
        return _day_num(f[1]) - _day_num(f[0])
    annual = _find(fs_, lambda f: 350 <= length(f) <= 380)
    if annual is None:
        return NAN, ""
    fy_end = _day_num(annual[1])
    ytd = _find(fs_, lambda f: abs(_day_num(f[0]) - (fy_end + 1)) <= 10 and 80 <= length(f) < 350)
    if ytd is None:
        return annual[3], annual[1]
    ln, yend = length(ytd), _day_num(ytd[1])
    prior = _find(fs_, lambda f: abs(_day_num(f[1]) - (yend - 364)) <= 10 and abs(length(f) - ln) <= 10 and f[1] <= annual[1])
    if prior is None:
        return annual[3], annual[1]
    return annual[3] + ytd[3] - prior[3], ytd[1]


def _ttm(facts, tags, stale):
    best = (NAN, "")
    for tag in tags:
        t = _ttm_of_tag(facts, tag)
        if math.isfinite(t[0]) and t[1] > best[1]:
            best = t
    if not best[1] or best[1] < stale:
        return NAN, ""
    return best


def _latest_instant(facts, tags, stale):
    best = (NAN, "")
    for t in tags:
        v = _tag_values(facts, t, False, True)
        if v:
            end = max(v)
            if end > best[1]:
                best = (v[end], end)
    if not best[1] or best[1] < stale:
        return NAN, ""
    return best


def _instant_at(facts, tags, end):
    for t in tags:
        v = _tag_values(facts, t, False, True)
        if end in v:
            return v[end]
    return NAN


INCOME_ROWS = [
    ("Total Revenue", ("Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax", "SalesRevenueNet",
                       "RevenueFromContractWithCustomerIncludingAssessedTax", "Revenue")),
    ("Gross Profit", ("GrossProfit",)),
    ("Operating Income", ("OperatingIncomeLoss", "ProfitLossFromOperatingActivities")),
    ("Pretax Income", ("IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest",
                       "IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquityMethodInvestments",
                       "ProfitLossBeforeTax")),
    ("Interest Expense", ("InterestExpense", "InterestExpenseNonoperating", "FinanceCosts")),
    ("Net Income", ("NetIncomeLoss", "ProfitLossAttributableToOwnersOfParent", "ProfitLoss"))]
BALANCE_ROWS = [
    ("Total Assets", ("Assets",)), ("Current Assets", ("AssetsCurrent", "CurrentAssets")),
    ("Current Liabilities", ("LiabilitiesCurrent", "CurrentLiabilities")),
    ("Total Liabilities Net Minority Interest", ("Liabilities",)),
    ("Stockholders Equity", ("StockholdersEquity", "EquityAttributableToOwnersOfParent")),
    ("Total Equity Gross Minority Interest", ("StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest", "Equity")),
    ("Retained Earnings", ("RetainedEarningsAccumulatedDeficit", "RetainedEarnings")),
    ("Cash And Cash Equivalents", ("CashAndCashEquivalentsAtCarryingValue", "CashAndCashEquivalents"))]


def edgar_statement(f, annual, today):
    rows = INCOME_ROWS if annual else BALANCE_ROWS
    vals = []
    for _label, tags in rows:
        m = {}
        for t in tags:
            for k, v in _tag_values(f, t, annual).items():
                if k not in m:
                    m[k] = v
        vals.append(m)
    ends = set()
    for k in range(len(rows)):
        if (not annual and k == 0) or (annual and k in (0, 2, 5)):
            ends.update(vals[k])
    cols = sorted(ends, reverse=True)[:4 if annual else 5]
    if not cols or cols[0] < iso_day(today - 457):
        return {"statement": None}
    index, data = [], []

    def add(label, at):
        r, anyv = [], False
        for c in cols:
            v = at(c)
            r.append(v if math.isfinite(v) else None)
            anyv |= math.isfinite(v)
        if anyv:
            index.append(label)
            data.append(r)

    def at(k):
        return lambda c: vals[k].get(c, NAN)
    for k, (label, _tags) in enumerate(rows):
        if not annual and k == 3:
            le = _tag_values(f, "LiabilitiesAndStockholdersEquity", False)

            def liab(c):
                if c in vals[3]:
                    return vals[3][c]
                if c not in le:
                    return NAN
                if c in vals[5]:
                    return le[c] - vals[5][c]
                return le[c] - vals[4][c] if c in vals[4] else NAN
            add(label, liab)
            continue
        add(label, at(k))
    if not annual:
        add("Working Capital", lambda c: at(1)(c) - at(2)(c))
    else:
        def ebit(c):
            p, i = at(3)(c), at(4)(c)
            return p + i if math.isfinite(p) and math.isfinite(i) else at(2)(c)
        add("EBIT", ebit)
    return {"statement": {"index": index, "rows": data}}


def edgar_profile(f, today):
    stale = iso_day(today - 457)
    out = {}
    ocf = _ttm(f, ("NetCashProvidedByUsedInOperatingActivities", "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations",
                   "CashFlowsFromUsedInOperatingActivities"), stale)
    capex = _ttm(f, ("PaymentsToAcquirePropertyPlantAndEquipment",
                     "PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities"), stale)
    opinc = _ttm(f, ("OperatingIncomeLoss", "ProfitLossFromOperatingActivities"), stale)
    da = _ttm(f, ("DepreciationDepletionAndAmortization", "DepreciationAndAmortization", "DepreciationAmortizationAndAccretionNet",
                  "DepreciationAndAmortisationExpense"), stale)
    if math.isfinite(ocf[0]):
        out["operatingCashflow"] = ocf[0]
    if math.isfinite(ocf[0]) and math.isfinite(capex[0]) and ocf[1] == capex[1]:
        out["freeCashflow"] = ocf[0] - capex[0]
    if math.isfinite(opinc[0]) and math.isfinite(da[0]) and opinc[1] == da[1]:
        out["ebitda"] = opinc[0] + da[0]
    lt, nc = _latest_instant(f, ("LongTermDebt",), stale), _latest_instant(f, ("LongTermDebtNoncurrent",), stale)
    end = nc[1] if nc[1] > lt[1] else lt[1]
    if end:
        if lt[1] == end:
            debt = lt[0]
        else:
            c = _instant_at(f, ("LongTermDebtCurrent", "DebtCurrent"), end)
            debt = nc[0] + (c if math.isfinite(c) else 0.0)
        st = _instant_at(f, ("ShortTermBorrowings",), end)
        out["totalDebt"] = debt + (st if math.isfinite(st) else 0.0)
    return out


PROFILE_GROUPS = [
    ("currentPrice", "regularMarketPrice", "previousClose"), ("longName", "shortName"), ("trailingEps", "epsTrailingTwelveMonths"),
    ("forwardEps", "epsForward"), ("forwardPE",), ("trailingPegRatio", "pegRatio"), ("priceToBook",), ("bookValue",),
    ("enterpriseToEbitda",), ("returnOnEquity",), ("profitMargins",), ("revenueGrowth",), ("earningsGrowth", "earningsQuarterlyGrowth"),
    ("freeCashflow",), ("operatingCashflow",), ("currentRatio",), ("totalCash",), ("totalDebt",), ("ebitda",), ("marketCap",),
    ("targetMeanPrice",), ("recommendationMean",), ("debtToEquity",), ("exchange",), ("industry",), ("quoteType",)]


def _key_missing(m, k):
    if not isinstance(m, dict) or m.get(k) is None:
        return True
    return m[k] == ""


def missing_profile_groups(info):
    return [i for i, g in enumerate(PROFILE_GROUPS) if all(_key_missing(info, k) for k in g)]


def fill_profile_keys(info, fi):
    filled = []
    for gi in missing_profile_groups(info):
        for k in PROFILE_GROUPS[gi]:
            if not _key_missing(fi, k):
                info[k] = fi[k]
                filled.append(k)
    return filled


# ---- the service
class FamFundConfig:
    def __init__(self):
        self.max_age_h = 71.0
        self.max_symbols = 300   # A216: the FAM pool of 120 and the plan run's other symbols (about 225 on 12/21)
        self.min_coverage = 0.5
        self.include_etfs = False
        self.split_calendar = True
        self.key_fill = True
        self.fallback_max = 20   # A241: companies missing from the paid answer asked of the next provider, a cycle
        self.osa_calc = True     # A219 (fam_calc.py): OSA's own ratios (EDGAR raw items, OSA's daily bars of
        #                          <out_root>/var/osa_hold/fam/bars_latest.json) beside the score; False: none
        self.osa_drives = False  # A411: the plans' score is the profile's; True: OSA's ratios replace it (A219)
        self.pause = None


class FamFundReport:
    def __init__(self):
        self.cycle = pc.CycleReport()
        self.files, self.log = [], []
        self.symbols = self.fresh = self.written = 0
        self.failed = {}
        self.partial = None   # A241: the paid answer's missing companies ({provider, backup, missing, answered, not_asked})


FAM_FILTERS = ("exch_nasd", "exch_nyse", "exch_amex")
FAM_TABLES = ("overview", "valuation", "financial", "ownership")
YAHOO_MODULES = "financialData,defaultKeyStatistics,summaryDetail,price,assetProfile,quoteType"


def _http_why(r):
    return "HTTP %d" % r.status if r.status else r.error


def _parse_raw(body):
    if not _strip(body):
        return None, "empty export (no header row)"
    rows = csv_rows(body)
    if not rows or "Ticker" not in rows[0]:
        return None, "no table in the export"
    t = RawTable(rows[0], rows[1:])
    if "No." in t.cols:
        k = t.cols.index("No.")
        del t.cols[k]
        for r in t.rows:
            if k < len(r):
                del r[k]
    return t, ""


def _read_entry(path):
    """(epoch, osa, osa_drives) of a cache entry, or None. A411: osa = the entry has OSA's ratios; osa_drives = its
    score is theirs (an A219 entry has no "drives": its score was OSA's)"""
    j, _ = json_io.read_json(path)
    if not isinstance(j, dict) or not _is_num(j.get("epoch")):
        return None
    oc = j.get("osa_calc")
    if isinstance(oc, dict):
        d = oc.get("drives", True)
        return float(j["epoch"]), True, d if isinstance(d, bool) else True
    return float(j["epoch"]), False, False


def _loads(text):
    try:
        return json.loads(text)
    except (ValueError, TypeError):
        return None


def fam_fundamentals_cycle(chain, f, cfg, out_root, prod_data, symbols, now, epoch):
    rep = FamFundReport()
    d = os.path.join(out_root, "var/osa_fam/fundamentals")
    et = cal.to_et(now)
    today = days_from_civil(et.date.y, et.date.m, et.date.d)
    generated = "%s %02d:%02d:%02d" % (cal.iso(et.date), et.minute // 60, et.minute % 60, et.second)

    def pause(s):
        if cfg.pause:
            cfg.pause(s)
    want, seen = [], set()
    for s0 in symbols:
        s = _upper(_strip(s0))
        if not s or s == "SPY" or s in seen:
            continue
        seen.add(s)
        rep.symbols += 1
        e = _read_entry(os.path.join(d, cache_name(s) + ".json"))
        # A411: an entry scored the other way is read again whatever its age, so the plans never mix two scales
        same_score = e is not None and (not e[1] or e[2] == cfg.osa_drives)
        if e is not None and same_score and epoch - e[0] <= cfg.max_age_h * 3600:
            rep.fresh += 1
            continue
        if len(want) < cfg.max_symbols:
            want.append(s)
    rep.log.append("%d companies, %d fresh, %d to read" % (rep.symbols, rep.fresh, len(want)))
    if not want:
        rep.cycle.ok = True
        return rep
    elite, infos, info_source, info_error = {}, {}, {}, {}
    state = {"provider": ""}

    def fetch(p):
        elite.clear()
        infos.clear()
        info_source.clear()
        info_error.clear()
        state["provider"] = p.name
        if p.name == "finviz_elite":
            tables, first = [], True
            for table in FAM_TABLES:
                per = []
                for ex in FAM_FILTERS:
                    if not first:
                        pause(2.0)
                    first = False
                    r = f.get(sources.export_request(sources.view_code(table), ex + ",sh_avgvol_o50,geo_usa"))
                    if r.status != 200:
                        return pc.Attempt(False, table + " " + ex + ": " + _http_why(r))
                    t, why = _parse_raw(r.body)
                    if t is None:
                        return pc.Attempt(False, table + " " + ex + ": " + why)
                    per.append(t)
                tables.append(per)
            elite.update(elite_fundamentals(tables))
            rep.log.append("finviz_elite: %d companies in the export tables" % len(elite))
            answered, last = 0, ""
            for s in want:
                pause(2.0)
                r = f.get(sources.ticker_export_request(s))
                rows = csv_rows(r.body) if r.status == 200 else []
                if r.status != 200 or not rows or "Ticker" not in rows[0]:
                    last = s + ": " + (_http_why(r) if r.status != 200 else "no table in the export")
                    info_error[s] = last
                    continue
                row = {}
                for k in range(1, len(rows)):
                    m = {}
                    for i in range(min(len(rows[0]), len(rows[k]))):
                        m[rows[0][i]] = rows[k][i]
                    if m.get("Ticker", "") == s:
                        row = m
                        break
                if not row:
                    info_error[s] = s + " is not in the Finviz Elite export"
                    continue
                infos[s] = finviz_profile_info(row, s)
                info_source[s] = "finviz_elite"
                answered += 1
            rep.log.append("finviz_elite: %d of %d company rows" % (answered, len(want)))
            if answered == 0:
                return pc.Attempt(False, "no company row answered (" + last + ")")
            return pc.Attempt(True, "")
        if p.name == "yfinance":
            answered, err = 0, ""
            for s in want:
                r = f.get(sources.yahoo_summary_request(s.replace(".", "-"), YAHOO_MODULES))
                ok, info, why = parse_summary(r.body) if r.status == 200 else (False, None, "")
                if r.status != 200 or not ok:
                    err = s + ": " + (_http_why(r) if r.status != 200 else why)
                    info_error[s] = "yfinance " + err
                    if r.status in (0, 429):
                        break
                    continue
                infos[s] = info
                info_source[s] = "yfinance"
                answered += 1
            rep.log.append("yfinance: %d of %d companies" % (answered, len(want)))
            if answered == 0:
                return pc.Attempt(False, "no company answered (" + err + ")")
            return pc.Attempt(True, "")
        return pc.Attempt(False, "no FAM fundamentals fetcher for this provider")
    rep.cycle = chain.run(now, fetch)
    if not rep.cycle.ok:
        if not rep.cycle.held:
            rep.log.append("no company read: every provider failed")
        return rep
    provider = state["provider"]
    paid = provider == "finviz_elite"
    # A241: the companies the paid answer left out go to the next usable provider of the chain, at most fallback_max a
    # cycle; the paid source's partial answer is alerted (ProviderChain.note_partial: a WARN for a few, a FAIL for many
    # or one unanswered two cycles in a row)
    if paid:
        missing = [s for s in want if s not in infos]
        answered, not_asked, backup = [], [], ""
        if missing:
            past = False
            usable = [u.name for u in chain.usable(now)]
            for p in chain.config().chain:
                if p.name == provider:
                    past = True
                    continue
                if not past:
                    continue
                if p.name in usable:
                    backup = p.name
                    break
            asked = 0
            stop = backup != "yfinance"   # yfinance is the only per-company backup the chain has
            for s in missing:
                if stop or asked >= cfg.fallback_max:
                    not_asked.append(s)
                    continue
                asked += 1
                r = f.get(sources.yahoo_summary_request(s.replace(".", "-"), YAHOO_MODULES))
                ok, yi, why = parse_summary(r.body) if r.status == 200 else (False, None, "")
                if r.status == 200 and ok:
                    infos[s] = yi
                    info_source[s] = backup
                    answered.append(s)
                else:
                    e = _http_why(r) if r.status != 200 else why
                    info_error[s] = (info_error[s] + "; " if s in info_error else "") + backup + ": " + e
                    if r.status in (0, 429):   # the backup is down or capped: the rest are not asked
                        stop = True
            for s in not_asked:
                info_error[s] = ((info_error[s] + "; " if s in info_error else "") +
                                 ("no backup provider usable" if not backup else
                                  backup + " not asked (cap %d or stopped)" % cfg.fallback_max))
            rep.partial = {"provider": provider, "backup": backup, "missing": missing, "answered": answered,
                           "not_asked": not_asked}
            rep.log.append(provider + ": %d companies missing, " % len(missing) +
                           ("no backup usable" if not backup else backup + " answered %d of %d" % (len(answered), asked)) +
                           " (paid partial: WARN for a few, FAIL for many or one unanswered two cycles in a row)")
            chain.note_partial(now, provider, backup, missing, answered, len(want))
        else:   # a whole answer: the streaks end
            chain.note_partial(now, provider, backup, missing, answered, len(want))
    calendar = {}
    if cfg.split_calendar:
        r = f.get(sources.nasdaq_split_calendar_request())
        doc = _loads(r.body) if r.status == 200 else None
        if r.status == 200 and doc is not None:
            calendar = split_calendar(nasdaq_split_rows(doc), today)
            rep.log.append("nasdaq split calendar: %d reverse splits" % len(calendar))
        else:
            rep.log.append("nasdaq split calendar unavailable (" + ("not JSON" if r.status == 200 else _http_why(r)) +
                           "): upcoming reverse splits not checked")
    sec = {"tried": False, "ciks": {}, "asked": 0, "ok": 0}
    facts_of = {}

    def load_ciks():
        if sec["tried"]:
            return
        sec["tried"] = True
        path = os.path.join(prod_data, "var/sec_edgar/company_tickers.json") if prod_data else ""
        try:
            fresh = bool(path) and time.time() - os.stat(path).st_mtime < 86400
        except OSError:
            fresh = False
        if fresh:
            text = json_io.read_text(path)
            if text is not None:
                sec["ciks"] = parse_company_tickers(_loads(text))
        if sec["ciks"]:
            return
        r = f.get(sources.sec_company_tickers_request())
        if r.status == 200:
            sec["ciks"] = parse_company_tickers(_loads(r.body))
            if sec["ciks"] and path:
                json_io.atomic_write(path, r.body)
        if not sec["ciks"] and path:
            text = json_io.read_text(path)
            if text is not None:
                sec["ciks"] = parse_company_tickers(_loads(text))
        if not sec["ciks"]:
            rep.log.append("sec_edgar: no ticker table (" + _http_why(r) + ")")

    def facts(s):
        if s in facts_of:
            return facts_of[s] if isinstance(facts_of[s], dict) else None
        load_ciks()
        facts_of[s] = None
        c = sec["ciks"].get(s)
        if c is None:
            c = sec["ciks"].get(s.replace(".", "-"))
        if c is None:
            return None
        if sec["asked"]:
            pause(0.25)
        sec["asked"] += 1
        r = f.get(sources.sec_companyfacts_request(c))
        if r.status != 200:
            return None
        doc = _loads(r.body)
        if not isinstance(doc, dict):
            return None
        facts_of[s] = doc
        sec["ok"] += 1
        return doc
    splits_of = {}

    def alpaca_splits(s):
        if s in splits_of:
            return splits_of[s]
        out, token, end, tday, ok = [], "", iso_day(today + 90), iso_day(today), True
        for _ in range(10):
            q = sources.corporate_actions_request(s, "1990-01-01", end, token)
            if not q.url:
                ok = False
                break
            r = f.get(q)
            if r.status != 200:
                ok = False
                break
            good, token, _why = parse_alpaca_splits(r.body, out)
            if not good:
                ok = False
                break
            if not token:
                break
        if not ok:
            splits_of[s] = None
            return None
        out.sort()
        splits_of[s] = [x for x in out if x[0] <= tday]
        return splits_of[s]
    # A219: OSA's daily bars (the FAM history file `market history --model fam` writes) for OSA's own price and range
    bars_1d = {}
    if cfg.osa_calc:
        bdoc = _loads(json_io.read_text(os.path.join(out_root, "var/osa_hold/fam/bars_latest.json")) or "")
        if isinstance(bdoc, dict) and isinstance(bdoc.get("1d"), dict):
            for s in want:
                if s in bdoc["1d"]:
                    bars_1d[s] = bdoc["1d"][s]
        rep.log.append("osa calc: OSA daily bars for %d of %d companies" % (len(bars_1d), len(want)))
    filled_keys = written = 0
    yahoo_profiles = len(rep.partial["answered"]) if isinstance(rep.partial, dict) else 0
    for s in want:
        el = elite.get(s)
        if not cfg.include_etfs and is_fund(el):
            rep.failed[s] = {"fund": True}
            continue
        info = infos.get(s)
        backup_profile = s in info_source and info_source[s] != "finviz_elite"   # A241: the backup's whole profile
        if paid and isinstance(info, dict) and not backup_profile:
            sp = alpaca_splits(s)
            if sp:
                info["lastSplitFactor"] = split_factor_text(sp[-1][1])
                m = re.match(r"(\d+)-(\d+)-(\d+)", sp[-1][0])
                if m:
                    info["lastSplitDate"] = days_from_civil(int(m.group(1)), int(m.group(2)), int(m.group(3))) * 86400
            fx = facts(s)
            if fx is not None:
                for k, v in edgar_profile(fx, today).items():
                    if k not in info:
                        info[k] = v
        if paid and isinstance(info, dict) and not backup_profile and cfg.key_fill and missing_profile_groups(info):
            r = f.get(sources.yahoo_summary_request(s, YAHOO_MODULES))
            ok, yi, _why = parse_summary(r.body) if r.status == 200 else (False, None, "")
            if r.status == 200 and ok:
                filled_keys += len(fill_profile_keys(info, yi))

        def splits_in(s=s):
            sp = alpaca_splits(s)
            return None if sp is None else [(x[0], x[1]) for x in sp]

        def statements_in(s=s):
            fx = facts(s)
            if fx is None:
                return None
            return (statement_of(edgar_statement(fx, False, today)["statement"]),
                    statement_of(edgar_statement(fx, True, today)["statement"]))
        try:
            got = company(s, el, info, today, generated, calendar.get(s), ToxicInputs(splits_in, statements_in),
                          cfg.min_coverage, cfg.include_etfs)
            if cfg.osa_calc:
                from .fam_calc import apply_osa, calc_inputs
                fx = facts(s)
                ci = calc_inputs(fx, today, bars_1d.get(s), info, got["row"])
                if fx is not None:
                    sp = alpaca_splits(s)
                    if sp is not None:
                        ci.splits = [(x[0], x[1]) for x in sp]
                apply_osa(got, ci, cfg.min_coverage, cfg.osa_drives)
            path = os.path.join(d, cache_name(s) + ".json")
            ok, why = json_io.atomic_write(path, entry_text(epoch, got))
            if ok:
                written += 1
                rep.files.append("var/osa_fam/fundamentals/" + cache_name(s) + ".json")
            else:
                rep.failed[s] = {"error": "OSError: " + why}
        except Skipped:
            rep.failed[s] = {"fund": True}
        except NoProfile as e:
            why = " (" + info_error[s] + ")" if s in info_error else ""
            rep.failed[s] = {"error": "DataError: " + str(e) + why}
    rep.written = written
    rep.log.append("written %d, failed %d; sec_edgar %d of %d companies; yfinance: %d score keys filled, "
                   "%d whole profiles (no Finviz row)" % (written, len(rep.failed), sec["ok"], sec["asked"], filled_keys,
                                                          yahoo_profiles))
    return rep
