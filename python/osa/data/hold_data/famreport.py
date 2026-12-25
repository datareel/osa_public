# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The FAM company reports and the fundamentals summary, run by the FAM full run after its plans: from the
fundamentals cache (any age) each stock's fam/<T>/<T>.inc.html, <T>.html, the per-run report page and its
fundamentals / checks / toxic CSV files, then fam/summary_reports/fam_summary.{inc.html,html,csv} of the top 10 and
open plan stocks.

The CSV files go through the one CSV writer, osa.core.pandas_csv (the frame's column types, round(6) of the float
columns, then this module's public scrub)."""
import json
import math
import os
import re

from osa.core import pandas_csv as pc
from osa.data.hold_data import famtext as T
from osa.data.hold_data.pyfmt import commas, esc, fixed, jget, num, pandas_xstrtod, pctf, py_repr, py_str

NAN = float("nan")
_BADGE_CLASS = json.loads(T.BADGE_CLASS_JSON)
_RATING_TEXT = json.loads(T.RATING_TEXT_JSON)
_CATEGORIES = json.loads(T.CATEGORIES_JSON)
_SUMMARY_COLUMNS = json.loads(T.SUMMARY_COLUMNS_JSON)
_TOXIC_COLUMNS = json.loads(T.TOXIC_COLUMNS_JSON)


def _missing(v):
    return v is None or (isinstance(v, float) and math.isnan(v))


def _isnum(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _ascii_lower(s):
    return "".join(chr(ord(c) + 32) if "A" <= c <= "Z" else c for c in s)


def ticker_dir_name(symbol):
    return symbol.replace("^", "IDX_")


def stylesheet_text():
    return T.STYLESHEET


# ---- the frame: (cols, kinds, rows) as pd.DataFrame(records) builds it
class Frame:
    def __init__(self, cols=None, kinds=None, rows=None):
        self.cols = cols if cols is not None else []
        self.kinds = kinds if kinds is not None else []
        self.rows = rows if rows is not None else []

    def index(self, c):
        return self.cols.index(c) if c in self.cols else -1


def _kind(records, c):
    """the column's dtype: numbers (ints with no gap) int64, numbers with gaps or NaN float64, bools with no gap
    bool, anything else object"""
    any_ = any_missing = False
    all_int = all_num = all_bool = True
    for r in records:
        v = r.get(c)
        if c not in r or _missing(v):
            any_missing = True
            if _isnum(v):
                all_int = False
                any_ = True
            continue
        any_ = True
        if not (isinstance(v, int) and not isinstance(v, bool)):
            all_int = False
        if not _isnum(v):
            all_num = False
        if not isinstance(v, bool):
            all_bool = False
    if not any_:
        k = pc.OBJECT
    elif all_num and all_int and not any_missing:
        k = pc.INT
    elif all_num:
        k = pc.FLOAT
    elif all_bool and not any_missing:
        k = pc.BOOL
    else:
        k = pc.OBJECT
    if records and all(isinstance(r.get(c), float) and math.isnan(r.get(c)) for r in records):
        k = pc.FLOAT
    return k


def frame_of(records):
    """columns in order of first appearance, the dtype pandas gives each (pandas_csv.infer); a missing key is NaN,
    a float column's numbers are floats"""
    cols = []
    for r in records:
        for k in r:
            if k not in cols:
                cols.append(k)
    kinds = [_kind(records, c) for c in cols]
    rows = []
    for r in records:
        o = {}
        for c, k in zip(cols, kinds):
            v = r[c] if c in r else NAN
            if k == pc.FLOAT:
                v = NAN if _missing(v) else float(v)
            o[c] = v
        rows.append(o)
    return Frame(cols, kinds, rows)


def np_round6(x):
    """numpy round(x, 6): rint(x * 1e6) / 1e6 (halves to even; the sign of zero kept)"""
    if not math.isfinite(x):
        return x
    y = x * 1e6
    if not math.isfinite(y):
        return y / 1e6
    r = round(y) / 1e6
    if r == 0 and math.copysign(1.0, x) < 0:
        return -0.0
    return r


def round_numbers(f, d=6):
    assert d == 6
    rows = []
    for r in f.rows:
        o = dict(r)
        for c, k in zip(f.cols, f.kinds):
            if k == pc.FLOAT and isinstance(o[c], float):
                o[c] = np_round6(o[c])
        rows.append(o)
    return Frame(list(f.cols), list(f.kinds), rows)


def public_frame(f):
    """no banned column, no news row, no banned "; " part of a text cell (the fam/ tree keeps its other columns)"""
    keep = [(c, k) for c, k in zip(f.cols, f.kinds) if not pc.public_banned(c)]
    has_type = any(c == "Type" for c, _ in keep)
    rows = []
    for r in f.rows:
        if has_type:
            t = r.get("Type")
            if _ascii_lower("nan" if _missing(t) else py_str(t)).startswith("news"):
                continue
        o = {}
        for c, k in keep:
            v = r.get(c)
            if k == pc.OBJECT and isinstance(v, str):
                v = pc.public_cell(v)
            o[c] = v
        rows.append(o)
    return Frame([c for c, _ in keep], [k for _, k in keep], rows)


def to_csv(f):
    """the frame's CSV text by the one writer"""
    if not f.cols:
        return "\n"
    t = pc.Table(rows=len(f.rows))
    for c, k in zip(f.cols, f.kinds):
        t.cols.append(pc.Column(c, k, [r.get(c, NAN) for r in f.rows]))
    return pc.to_csv(t)


# ---- the HTML of the FAM reports
def _escv(v):
    return "" if v is None else esc(py_str(v))


def _money(v):
    x = num(v)
    return commas(fixed(x, 2)) if x is not None else "&ndash;"


def _whole(v):
    x = num(v)
    return commas(fixed(x, 0)) if x is not None else "&ndash;"


def _big(v):
    x = num(v)
    if x is None:
        return "&ndash;"
    for f, s in ((1e12, "T"), (1e9, "B"), (1e6, "M"), (1e3, "K")):
        if abs(x) >= f:
            return commas(fixed(x / f, 2)) + s
    return commas(fixed(x, 0))


def _pct(v, digits=1, sign=False):
    x = num(v)
    if x is None:
        return "&ndash;"
    text = pctf(x, digits, sign)
    if sign and x:
        return '<span class="' + ("osa-up" if x > 0 else "osa-down") + '">' + text + "</span>"
    return text


def _badge(text, cls=None, big_badge=False):
    if text is None or text == "" or (isinstance(text, float) and math.isnan(text)):
        return ""
    c = cls if cls is not None else _BADGE_CLASS.get(py_str(text), "")
    classes = "osa-badge" + (" " + c if c else "") + (" osa-big" if big_badge else "")
    return '<span class="' + classes + '">' + _escv(text) + "</span>"


def _crumbs(items):
    out = '<nav class="osa-crumbs" aria-label="Breadcrumb"><a href="' + T.SITE_URL + '">' + T.SITE_NAME + "</a>"
    for label, href in items:
        out += '<span aria-hidden="true">/</span>'
        out += ("<span>" + esc(label) + "</span>") if not href else ('<a href="' + esc(href) + '">' + esc(label) + "</a>")
    return out + "</nav>"


def _fragment(kind, body):
    return ("<!-- " + T.PRODUCT + " report (" + kind + "), " + T.VENDOR + ". Include file: style with " + T.CSS_FILE +
            "; see " + T.SITE_URL + ' -->\n<div class="osa osa-' + kind + '">\n' + body +
            '\n<p class="osa-footer"><a href="' + T.SITE_URL + '">' + T.PRODUCT + "</a> (" + T.PRODUCT_LONG + ") by " +
            T.VENDOR + ". " + esc(T.DISCLAIMER) + "</p>\n</div>\n")


def _standalone_page(title, frag, css_href, description):
    return ('<!doctype html>\n<html lang="en">\n<head>\n<meta charset="utf-8">\n'
            '<meta name="viewport" content="width=device-width, initial-scale=1">\n<meta name="description" content="' +
            esc(description) + '">\n<meta name="robots" content="noindex">\n<meta name="author" content="' + T.VENDOR +
            '">\n<meta name="generator" content="' + T.PRODUCT + '">\n<link rel="icon" href="' + T.ICON +
            '">\n<link rel="stylesheet" href="' + esc(css_href) + '">\n<title>' + esc(title) + " | " + T.PRODUCT +
            '</title>\n</head>\n<body class="osa-standalone" data-osa-theme="auto">\n' + frag + "</body>\n</html>\n")


_NUMERIC = {"score", "money", "pct", "spct", "int", "dec1", "dec2", "big"}


def _cell(kind, key, row):
    value = jget(row, key)
    v = num(value)
    sortv = "" if v is None else (py_repr(v) if kind in _NUMERIC else _escv(value))
    attr = ' data-v="' + sortv + '"'
    if kind == "ticker":
        href = jget(row, "href")
        inner = ('<a href="' + _escv(href) + '">' + _escv(value) + "</a>") if (isinstance(href, str) and href) else _escv(value)
        return '<td class="osa-tick"' + attr + ">" + inner + "</td>"
    if kind == "score":
        w = max(0.0, min(100.0, v)) if v is not None else 0.0
        text = fixed(v, 0) if v is not None else "&ndash;"
        return ('<td class="osa-scorecell"' + attr + '><div class="osa-meter"><div class="osa-meter-track">'
                '<div class="osa-meter-fill" style="width:' + fixed(w, 0) + '%"></div></div><span>' + text +
                "</span></div></td>")
    if kind == "badge":
        return "<td" + attr + ">" + _badge(value) + "</td>"
    fmt = True
    if kind == "money":
        t = _money(value)
    elif kind == "int":
        t = _whole(value)
    elif kind == "big":
        t = _big(value)
    elif kind == "pct":
        t = _pct(value)
    elif kind == "spct":
        t = _pct(value, 1, True)
    elif kind == "dec1":
        t = fixed(v, 1) if v is not None else "&ndash;"
    elif kind == "dec2":
        t = fixed(v, 2) if v is not None else "&ndash;"
    else:
        fmt = False
    if fmt:
        return '<td class="osa-num"' + attr + ">" + t + "</td>"
    text = "" if _missing(value) else py_str(value)
    if kind == "date":
        text = text[:16]
    if kind == "wrap":
        return '<td class="osa-wrap"' + attr + "><div>" + esc(text) + "</div></td>"
    return "<td" + attr + ">" + esc(text) + "</td>"


def _sortable_table(id_, columns, rows, sort_key, descending=True, search=True, empty="No tickers.", detail=("", "")):
    order = "descending" if descending else "ascending"
    head = body = ""
    for k, label, t in columns:
        head += ('<th data-k="' + esc(k) + '"' + (' class="osa-num"' if t in _NUMERIC else "") + ' aria-sort="' +
                 (order if k == sort_key else "none") + '"><button type="button">' + esc(label) + "</button></th>")
    for r in rows:
        body += "<tr>" + "".join(_cell(t, k, r) for k, _, t in columns) + "</tr>"
        if detail[0]:
            t = jget(r, detail[0])
            if isinstance(t, str) and t:
                body += ('<tr class="osa-detail"><td colspan="' + str(len(columns)) +
                         '"><div><span class="osa-muted">' + esc(detail[1]) + ":</span> " + _escv(t) + "</div></td></tr>")
    if not rows:
        body = '<tr><td colspan="' + str(len(columns)) + '" class="osa-muted">' + esc(empty) + "</td></tr>"
    tools = ""
    if search and rows:
        tools = ('<div class="osa-toolbar"><input type="search" data-osa-filter="' + esc(id_) +
                 '" placeholder="Search..." aria-label="Search the table"><span class="osa-muted" data-osa-count="' +
                 esc(id_) + '">' + str(len(rows)) + " tickers</span></div>")
    return (tools + '<div class="osa-table-wrap"><table class="osa-sum osa-sortable" id="' + esc(id_) + '"><thead><tr>' +
            head + "</tr></thead><tbody>" + body + "</tbody></table></div>")


def _rtruthy(r, k):
    if not isinstance(r, dict) or k not in r:
        return False
    v = r[k]
    if v is None:
        return False
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return v != 0 or math.isnan(v)
    if isinstance(v, str):
        return v != ""
    return True


def _getstr(r, k, d=""):
    if k not in r:
        return d
    return "None" if r[k] is None else py_str(r[k])


def _checks_table(checks, category, osa=False, pub=False):
    """osa: A219's OSA calc column after Value; pub (A224): the web host's copy: no Value column"""
    body = ""
    for c in checks or []:
        if py_str(jget(c, "Category")) != category:
            continue
        value, calc = _escv(jget(c, "Value")), _escv(jget(c, "OSA_Calc"))
        pts = jget(c, "Points")
        body += ("<tr><td>" + _escv(jget(c, "Check")) + "</td>" +
                 ("" if pub else "<td class='osa-num'>" + (value if value else "&ndash;") + "</td>") +
                 ("<td class='osa-num'>" + (calc if calc else "&ndash;") + "</td>" if osa else "") +
                 "<td class='osa-num'>" + ("&ndash;" if pts is None else py_str(pts)) + "/" +
                 py_str(jget(c, "Max")) + "</td><td class='" + ("osa-muted" if pts is None else "") + "'>" +
                 _escv(jget(c, "Verdict")) + "</td></tr>")
    return ("<table><thead><tr><th>Check</th>" + ("" if pub else "<th class='osa-num'>Value</th>") +
            ("<th class='osa-num'>OSA calc</th>" if osa else "") +
            "<th class='osa-num'>Points</th><th>Verdict</th></tr></thead><tbody>" + body + "</tbody></table>")


def _signals_table(signals, pub=False):
    body = ""
    for s in signals:
        hit = jget(s, "Hit")
        if isinstance(hit, bool):
            truth = hit
        elif isinstance(hit, (int, float)):
            truth = hit != 0
        else:
            truth = hit is not None
        if hit is None:
            verdict = "<td class='osa-muted'>no data</td>"
        elif not truth and jget(s, "Watch") is True:
            verdict = "<td>" + _badge("Watch", "osa-warn") + "</td>"
        elif not truth:
            verdict = "<td>no</td>"
        else:
            verdict = ("<td>" + _badge("Yes", "osa-warn" if py_str(jget(s, "Group")) == "Warning sign" else "osa-sell") +
                       "</td>")
        value = _escv(jget(s, "Value"))
        body += ("<tr><td>" + _escv(jget(s, "Group")) + "</td><td>" + _escv(jget(s, "Signal")) + "</td>" +
                 ("" if pub else "<td>" + (value if value else "&ndash;") + "</td>") + verdict + "</tr>")
    return ("<table><thead><tr><th>Group</th><th>Signal</th>" + ("" if pub else "<th>Value</th>") +
            "<th>Found</th></tr></thead><tbody>" + body + "</tbody></table>")


def _value_table(rows):
    return '<dl class="osa-kv">' + "".join("<dt>" + esc(a) + "</dt><dd>" + b + "</dd>" for a, b in rows) + "</dl>"


def _ticker_title(r):
    return py_str(r["Ticker"]) + " fundamental analysis - " + _getstr(r, "FAM_Rating")


def _ticker_description(r):
    return (py_str(r["Ticker"]) + ": FAM score " + _getstr(r, "FAM_Score", "None") +
            ", profitability, valuation, financial health and growth")


def _eps_badges(r):
    """A219: the EPS context flag, its notes and the low confidence mark as badges (entries with EPS_Flag only)"""
    if "EPS_Flag" not in r:
        return ""
    out = ""
    flag = py_str(r["EPS_Flag"]) if _rtruthy(r, "EPS_Flag") else ""
    if flag:
        out += "\n" + _badge("EPS: " + flag, "osa-warn")
    notes = py_str(r["EPS_Flag_Notes"]) if _rtruthy(r, "EPS_Flag_Notes") else ""
    a = 0
    while notes and a < len(notes):
        e = notes.find("; ", a)
        out += "\n" + _badge(notes[a:] if e < 0 else notes[a:e], "")
        if e < 0:
            break
        a = e + 2
    if _rtruthy(r, "FAM_Confidence") and py_str(r["FAM_Confidence"]) == "low":
        out += "\n" + _badge("low confidence (under 70% of the checks)", "osa-warn")
    return out


def _osa_key_numbers(r):
    """A219: OSA's own key numbers (from SEC filings' raw items and OSA's daily bars), the card the open site shows in
    place of Key numbers"""
    def g(k):
        return jget(r, k)

    def ratio(k):
        x = num(g(k))
        return fixed(x, 2) if x is not None else "&ndash;"
    pos = "&ndash;"
    x = num(g("OSA_52W_Position"))
    if x is not None:
        pos = fixed(x * 100, 0) + "% of the range"
    rw = num(g("OSA_Runway_Months"))
    body = _value_table([
        ("EPS (ttm)", _money(g("OSA_EPS_TTM"))),
        ("P/E / PEG", ratio("OSA_PE") + " / " + ratio("OSA_PEG")),
        ("Price / book / price / sales", ratio("OSA_PB") + " / " + ratio("OSA_PS")),
        ("Return on equity / assets", _pct(g("OSA_ROE")) + " / " + _pct(g("OSA_ROA"))),
        ("Gross / operating / net margin",
         _pct(g("OSA_Gross_Margin")) + " / " + _pct(g("OSA_Operating_Margin")) + " / " + _pct(g("OSA_Net_Margin"))),
        ("Revenue (ttm) / growth", _big(g("OSA_Revenue_TTM")) + " / " + _pct(g("OSA_Revenue_Growth"), 1, True)),
        ("Operating / free cash flow (ttm)", _big(g("OSA_Operating_Cash_Flow_TTM")) + " / " +
         _big(g("OSA_Free_Cash_Flow_TTM"))),
        ("FCF margin / FCF yield", _pct(g("OSA_FCF_Margin")) + " / " + _pct(g("OSA_FCF_Yield"))),
        ("EBITDA (ttm) / EV / EBITDA", _big(g("OSA_EBITDA_TTM")) + " / " + ratio("OSA_EV_EBITDA")),
        ("Cash / debt", _big(g("OSA_Cash")) + " / " + _big(g("OSA_Debt"))),
        ("Debt / equity / current ratio", ratio("OSA_Debt_To_Equity") + " / " + ratio("OSA_Current_Ratio")),
        ("Market cap / enterprise value", _big(g("OSA_Market_Cap")) + " / " + _big(g("OSA_Enterprise_Value"))),
        ("Cash runway", fixed(rw, 0) + " months" if rw is not None else "&ndash;"),
        ("52 week position", pos)])
    return ('<section class="osa-card"><h2>OSA-calculated key numbers</h2>' + body +
            '<p class="osa-note">OSA-calculated from the company\'s SEC filings (raw statement items) and OSA\'s own daily '
            "prices. Analyst targets and recommendations are not shown.</p></section>")


_A219_NOTE = (
    '<p class="osa-note">FAM score (0-100), OSA-calculated: profitability 25 (EPS with its context flag, the EPS trend, '
    "return on equity, net margin), valuation 25 (P/E, PEG, price / book, EV / EBITDA), financial health 25 (debt / "
    "equity, current ratio, free cash flow with the cash runway), growth 15 (revenue growth, earnings growth: never a "
    "percentage from a loss) and the analyst view 10 (scored, not shown). With a loss, P/E and PEG are n/a and cost "
    "nothing; with negative equity so are return on equity, price / book and debt / equity. Checks without data are "
    "left out and the score is scaled to the rest; under 70% of the checks the score is marked low confidence. 70+ "
    "strong, 50+ fair, 30+ weak, below 30 poor.</p>")


def render_ticker_page(r, checks, signals, osa=False, pub=False):
    """osa: A219's OSA calc column + card. pub (A224): the web host's copy: no Value column and no Key numbers card"""
    a219 = any(isinstance(c, dict) and py_str(jget(c, "Check")) == "EPS trend" for c in (checks or []))
    symbol = py_str(r["Ticker"])
    score = num(jget(r, "FAM_Score"))
    rating = _getstr(r, "FAM_Rating")
    where = " &middot; ".join(_escv(r[k]) for k in ("Exchange", "Sector", "Industry") if _rtruthy(r, k))
    place = ", ".join(py_str(r[k]) for k in ("City", "State", "Country") if _rtruthy(r, k))
    website = py_str(r["Website"]) if _rtruthy(r, "Website") else ""
    site = (' &middot; <a href="' + esc(website) + '" rel="noopener nofollow">' + esc(website) + "</a>"
            if (website.startswith("http://") or website.startswith("https://")) else "")
    rtext = _RATING_TEXT[rating] if rating in _RATING_TEXT else rating
    cov = num(jget(r, "Coverage"))
    status_badge = _badge(r["Toxic_Status"], None, True) if (_rtruthy(r, "Toxic_Status") and rating != "Toxic") else ""
    hero = ('<section class="osa-hero">\n<div>\n<h1>' + esc(symbol) + ' <small class="osa-muted">' +
            (_escv(r["Company"]) if "Company" in r else "") + '</small></h1>\n<div class="osa-price">' +
            _money(jget(r, "Price")) + "<small>" + where + '</small></div>\n<div class="osa-badges">' +
            _badge(rtext, "osa-sell" if rating == "Toxic" else None, True) + "\n" + status_badge + "\n" +
            _badge("Data for " + _pct(jget(r, "Coverage"), 0) + " of the checks",
                   "" if (cov if cov is not None else 0) >= .5 else "osa-warn") +
            _eps_badges(r) + '</div>\n<p class="osa-why">' + esc(place) + site +
            '</p>\n</div>\n<div class="osa-hero-side">\n<div class="osa-ring" style="--p:' +
            fixed(score if score is not None else 0, 0) +
            '" title="FAM score: 0 = weakest, 100 = strongest fundamentals">\n<div><b>' +
            (fixed(score, 0) if score is not None else "&ndash;") +
            '</b><span>FAM<br>score</span></div></div>\n<span class="osa-muted">Generated ' +
            (_escv(r["Generated"]) if "Generated" in r else "") + "</span>\n</div></section>")
    cards = ""
    for category in _CATEGORIES:
        key = ("Score_" + category).replace(" ", "_")
        part = num(jget(r, key))
        part_text = fixed(part, 0) + "/100" if part is not None else "&ndash;"
        cards += ("<section class='osa-card'><h2>" + esc(category) + " <span class='osa-muted'>" + part_text +
                  "</span></h2>" + _checks_table(checks, category, osa, pub) + "</section>")

    def g(k):
        return jget(r, k)
    rec = py_str(r["Recommendation"]) if _rtruthy(r, "Recommendation") else "-"
    key = _value_table([
        ("Trailing / forward EPS", _money(g("Trailing_EPS")) + " / " + _money(g("Forward_EPS"))),
        ("Trailing / forward P/E", _money(g("Trailing_PE")) + " / " + _money(g("Forward_PE"))),
        ("Debt / equity (mrq)", _money(g("Debt_To_Equity"))),
        ("Return on equity / assets", _pct(g("ROE")) + " / " + _pct(g("ROA"))),
        ("Gross / operating / net margin",
         _pct(g("Gross_Margin")) + " / " + _pct(g("Operating_Margin")) + " / " + _pct(g("Profit_Margin"))),
        ("Revenue / EBITDA", _big(g("Total_Revenue")) + " / " + _big(g("EBITDA"))),
        ("Free / operating cash flow", _big(g("Free_Cash_Flow")) + " / " + _big(g("Operating_Cash_Flow"))),
        ("Cash / debt", _big(g("Total_Cash")) + " / " + _big(g("Total_Debt"))),
        ("Market cap / enterprise value", _big(g("Market_Cap")) + " / " + _big(g("Enterprise_Value"))),
        ("Dividend yield / payout", _pct(g("Dividend_Yield")) + " / " + _pct(g("Payout_Ratio"))),
        ("Analyst targets low / mean / high",
         _money(g("Target_Low")) + " / " + _money(g("Target_Mean")) + " / " + _money(g("Target_High"))),
        ("Analysts / recommendation", _big(g("Analyst_Count")) + " / " + esc(rec)),
        ("52 week low / high", _money(g("Low_52W")) + " / " + _money(g("High_52W"))),
        ("Float / short % of float", _big(g("Float_Shares")) + " / " + _pct(g("Short_Percent_Of_Float"))),
        ("Employees", _big(g("Employees"))),
        ("Book value per share", _money(g("Book_Value")))])
    status = py_str(r["Toxic_Status"]) if _rtruthy(r, "Toxic_Status") else ""
    toxic_card = ""
    if isinstance(signals, list) and signals:
        found = (("<p><b>" + esc(status) + ":</b> " + (_escv(r["Toxic_Reasons"]) if "Toxic_Reasons" in r else "") + "</p>")
                 if status else "<p>No toxic asset signals found.</p>")
        toxic_card = ("<section class='osa-card osa-wide'><h2>Toxic asset checks " +
                      (_badge(status) if status else _badge("Clear", "osa-buy")) + "</h2>" + found +
                      _signals_table(signals, pub) + "<p class='osa-note'>" + esc(T.TOXIC_NOTE) + "</p></section>")
    body = (_crumbs([("Fundamentals", T.SUMMARY_LINK), (symbol, "")]) + "\n" + hero + '\n<div class="osa-grid">\n' +
            (toxic_card if status else "") + "\n" + cards + "\n" +
            ("" if pub else '<section class="osa-card"><h2>Key numbers</h2>' + key + "</section>\n") +
            (_osa_key_numbers(r) + "\n" if osa else "") +
            (toxic_card if not status else "") + "\n</div>\n" + (_A219_NOTE if a219 else
            '<p class="osa-note">FAM score (0-100): profitability 25 (EPS, EPS growth, ROE, net margin), valuation 25 '
            "(forward P/E, PEG,\nprice / book, EV / EBITDA), financial health 25 (debt / equity, current ratio, free cash "
            "flow), growth 15 (revenue and\nearnings growth) and analyst view 10 (upside to the mean target, "
            "recommendation). Checks without data are left out and\nthe score is scaled to the rest. 70+ strong, 50+ fair, "
            "30+ weak, below 30 poor.</p>"))
    return _fragment("ticker", body)


def _summary_columns(rows):
    """the summary's columns; A219 entries add the EPS flag after the rating (the screen column)"""
    cols = json.loads(T.SUMMARY_COLUMNS_JSON)
    if not any(isinstance(r.get("EPS_Flag"), str) for r in rows):
        return cols
    out = []
    for c in cols:
        out.append(c)
        if c[0] == "FAM_Rating":
            out.append(["EPS_Flag", "EPS flag", "text"])
    return out


_TWIN = {"Trailing_EPS": "OSA_EPS_TTM", "Forward_PE": "OSA_PE", "PEG": "OSA_PEG", "Debt_To_Equity": "OSA_Debt_To_Equity",
         "ROE": "OSA_ROE", "Profit_Margin": "OSA_Net_Margin", "Revenue_Growth": "OSA_Revenue_Growth",
         "Market_Cap": "OSA_Market_Cap", "Target_Upside": ""}


def _public_columns(cols, rows):
    """A224: (columns, osa_used): a vendor column becomes OSA's own calculation when the rows carry it, else it goes;
    the analyst target upside always goes"""
    out = []
    used = False
    for c in cols:
        k = c[0]
        if k not in _TWIN:
            if public_summary_column(k):
                out.append(c)
            continue
        tw = _TWIN[k]
        if not tw or not any(tw in r for r in rows):
            continue
        out.append([tw, "P/E" if k == "Forward_PE" else c[1], c[2]])
        used = True
    return out, used


_PUBLIC_KEEP = {"Rank", "Ticker", "Report", "FAM_Score", "FAM_Rating", "FAM_Confidence", "FAM_Points",
                "FAM_Points_Available", "Coverage", "Toxic_Status", "Toxic_Reasons", "Price", "Generated",
                "Reverse_Splits_3Y", "Last_Reverse_Split", "Upcoming_Reverse_Split", "Cash_Runway_Months", "Altman_Z",
                "EPS_Flag", "EPS_Flag_Notes", "Company", "Exchange", "Sector", "Industry", "Quote_Type", "Currency"}


def public_summary_column(c):
    """A224: a column of fam_summary_public.csv: OSA's scores, rating, coverage, toxic verdicts, flags, the company's
    name and classification, the price, OSA's own calculations (OSA_*, never a hidden analyst value)"""
    if c in _PUBLIC_KEEP or c.startswith("Score_"):
        return True
    return c.startswith("OSA_") and c != "OSA_Calc" and "Hidden" not in c


def summary_public_frame(f):
    keep = [i for i, c in enumerate(f.cols) if public_summary_column(c)]
    cols = [f.cols[i] for i in keep]
    return Frame(cols, [f.kinds[i] for i in keep], [{c: jget(r, c) for c in cols} for r in f.rows])


def render_summary_page(summary, generated, pub=False):
    rows = []
    counts = {}
    for r in summary.rows:
        rec = dict(r)
        rep = jget(r, "Report")
        has = not (rep is None or rep == "")
        rec["href"] = "../" + py_str(rep) if has else ""
        rows.append(rec)
        fr = jget(r, "FAM_Rating")
        if not _missing(fr):
            counts[py_str(fr)] = counts.get(py_str(fr), 0) + 1
    stats = "".join(_badge(str(counts.get(k, 0)) + " " + _ascii_lower(k)) for k in ("Strong", "Fair", "Weak", "Poor"))
    nt = counts.get("Toxic", 0)
    stats += _badge(str(nt) + " toxic", "osa-sell" if nt else None)
    toxic_rows = [r for r in rows if py_str(jget(r, "FAM_Rating")) == "Toxic"]
    toxic_html = ""
    if toxic_rows:
        toxic_html = ('<section class="osa-card osa-wide" style="margin:16px 0">\n<h2>Toxic assets ' +
                      _badge(str(len(toxic_rows)), "osa-sell") +
                      '</h2>\n<p class="osa-sub">Companies with a recent, repeated or upcoming reverse split and severe '
                      "financial distress or delisting\nrisk. High risk of bankruptcy, heavy dilution or delisting to the "
                      "OTC market.</p>\n" +
                      _sortable_table("osa-fam-toxic", _public_columns(_TOXIC_COLUMNS, toxic_rows)[0] if pub else
                                      _TOXIC_COLUMNS, toxic_rows, "FAM_Score", True, False, "No tickers.",
                                      ("Toxic_Reasons", "Why")) + "\n</section>")
    columns, osa_used = _public_columns(_summary_columns(rows), rows) if pub else (_summary_columns(rows), False)
    osa_note = ('<p class="osa-note">EPS, P/E, PEG, debt / equity, ROE, margin, revenue growth and market cap: '
                "OSA-calculated from the company's SEC filings and OSA's own daily prices.</p>\n" if osa_used else "")
    body = (_crumbs([("Fundamentals", "")]) + "\n<h1>" + esc(T.SUMMARY_TITLE) +
            '</h1>\n<p class="osa-sub">Strongest fundamentals first; companies with limited data, then toxic assets, '
            "last. Click a column heading to sort. Updated " + esc(generated) + '</p>\n<div class="osa-stats">' + stats +
            "</div>\n" + toxic_html + "\n" + _sortable_table("osa-fam-sum", columns, rows, "Rank", False) +
            '\n<p class="osa-note">FAM score (0-100) from fundamentals only; the category columns are each out of 100. '
            "Risk marks toxic assets and companies at risk. ETFs and funds are not analyzed.\nOpen a ticker for every "
            "check and number.</p>\n" + osa_note + '<p class="osa-note">' + esc(T.TOXIC_NOTE) + "</p>\n" + T.TABLE_SCRIPT)
    return _fragment("summary", body)


def merge_summary(rows):
    """this run's rows: toxic last, then limited data, FAM_Score high to low, Ticker; Rank first"""
    m = frame_of(rows)
    si = m.index("FAM_Score")
    if si >= 0 and m.kinds[si] not in (pc.FLOAT, pc.INT):
        m.kinds[si] = pc.FLOAT
        for r in m.rows:
            v = r["FAM_Score"]
            x = num(v)
            if x is not None:
                r["FAM_Score"] = x
            elif isinstance(v, str) and pandas_xstrtod(v) is not None:
                r["FAM_Score"] = pandas_xstrtod(v)
            else:
                r["FAM_Score"] = NAN

    def score(r):
        v = jget(r, "FAM_Score")
        return float(v) if (_isnum(v) and not math.isnan(v)) else None

    def key(r):
        s = score(r)
        return (py_str(jget(r, "FAM_Rating")) == "Toxic", py_str(jget(r, "FAM_Rating")) == "Limited data",
                0 if s is not None else 1, -s if s is not None else 0.0, py_str(jget(r, "Ticker")))
    m.rows.sort(key=key)
    ri = m.index("Rank")
    if ri >= 0:
        del m.cols[ri]
        del m.kinds[ri]
    m.cols.insert(0, "Rank")
    m.kinds.insert(0, pc.INT)
    m.rows = [dict([("Rank", i + 1)] + [(k, v) for k, v in r.items() if k != "Rank"]) for i, r in enumerate(m.rows)]
    return m


# ---- the files
def _write_csv(write, out_root, f, path):
    rel = os.path.relpath(path, out_root).split(os.sep)
    pub = not any(x in ("archive", "proc", "var") for x in rel)
    write(path, to_csv(public_frame(f) if pub else f))


_STAMPED = re.compile(r"_(\d{8}_\d{6})\.(csv|png|html)$", re.ASCII)


def prune_runs(folder, keep):
    """the files of the newest `keep` run stamps stay; older runs' files move to <folder>/archive"""
    if keep <= 0 or not os.path.isdir(folder):
        return
    by = {}
    for n in os.listdir(folder):
        m = _STAMPED.search(n)
        p = os.path.join(folder, n)
        if m and os.path.isfile(p):
            by.setdefault(m.group(1), []).append(p)
    if len(by) <= keep:
        return
    store = os.path.join(folder, "archive")
    os.makedirs(store, exist_ok=True)
    for stamp in sorted(by)[:len(by) - keep]:
        for p in by[stamp]:
            try:
                os.replace(p, os.path.join(store, os.path.basename(p)))
            except OSError:
                pass


def _write_company(row, checks, signals, out_root, keep_runs, stamp, write):
    symbol = py_str(row["Ticker"])
    name = ticker_dir_name(symbol)
    folder = os.path.join(out_root, "fam", name)
    _write_csv(write, out_root, round_numbers(frame_of([row]), 6),
               os.path.join(folder, name + "_fundamentals_" + stamp + ".csv"))
    _write_csv(write, out_root, frame_of(list(checks or [])), os.path.join(folder, name + "_checks_" + stamp + ".csv"))
    _write_csv(write, out_root, frame_of(list(signals or [])), os.path.join(folder, name + "_toxic_" + stamp + ".csv"))
    frag = render_ticker_page(row, checks, signals)
    page = _standalone_page(_ticker_title(row), frag, "../css/" + T.CSS_FILE, _ticker_description(row))
    write(os.path.join(folder, name + ".inc.html"), frag)
    # A219: the page with OSA's own values, <T>.osa.inc.html (held from upload until the owner approves it)
    osa = any(isinstance(c, dict) and "OSA_Calc" in c for c in (checks or []))
    if osa:
        write(os.path.join(folder, name + ".osa.inc.html"), render_ticker_page(row, checks, signals, True))
    # A224: the web host's copies: no company number as received (no Value column, no Key numbers card)
    write(os.path.join(folder, name + "_public.inc.html"), render_ticker_page(row, checks, signals, False, True))
    if osa:
        write(os.path.join(folder, name + "_osa_public.inc.html"), render_ticker_page(row, checks, signals, True, True))
    write(os.path.join(folder, name + ".html"), page)
    write(os.path.join(folder, name + "_report_" + stamp + ".html"), page)
    prune_runs(folder, keep_runs)
    return row


def _write_summary(out_root, rows, stamp, generated, keep_runs, write):
    d = os.path.join(out_root, "fam", "summary_reports")
    _write_csv(write, out_root, round_numbers(frame_of(rows), 6), os.path.join(d, "fam_summary_" + stamp + ".csv"))
    merged = merge_summary(rows)
    _write_csv(write, out_root, round_numbers(merged, 6), os.path.join(d, "fam_summary.csv"))
    frag = render_summary_page(merged, generated)   # the page reads the frame's values: rounding is for the CSV only
    write(os.path.join(d, "fam_summary.inc.html"), frag)
    write(os.path.join(d, "fam_summary.html"),
          _standalone_page(T.SUMMARY_TITLE, frag, "../css/" + T.CSS_FILE, T.SUMMARY_DESCRIPTION))
    # A224: the web host's copies (sent as fam_summary.csv / .inc.html): OSA's scores and OSA-calculated values only
    _write_csv(write, out_root, summary_public_frame(round_numbers(merged, 6)), os.path.join(d, "fam_summary_public.csv"))
    write(os.path.join(d, "fam_summary_public.inc.html"), render_summary_page(merged, generated, True))
    prune_runs(d, keep_runs)


def after_run(out_root, tickers, funds, pub, stamp, generated, keep_runs, write, warn):
    """every stock's company report (tickers with a cache entry that has a row), then the summary of the pub stocks;
    returns the summary's row count. funds: ticker -> the cache entry ({row, checks, signals})."""
    write(os.path.join(out_root, "fam", "css", T.CSS_FILE), stylesheet_text())
    rows = []
    seen = set()
    for t in tickers:
        if t in seen:
            continue
        seen.add(t)
        e = funds.get(t)
        if not isinstance(e, dict) or "row" not in e:
            continue
        try:
            rows.append(_write_company(e["row"], jget(e, "checks"), jget(e, "signals"), out_root, keep_runs, stamp, write))
        except Exception as ex:  # noqa: BLE001  (one company's report must not stop the others)
            warn(t + ": company report not written (" + str(ex) + ")")
    keep = [r for r in rows if py_str(r["Ticker"]) in pub]
    if keep:
        _write_summary(out_root, keep, stamp, generated, keep_runs, write)
    return len(keep)
