# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""html: the SIP run's HTML (docs/sip_pages.md), the twin of the reference engine's sip_html.h: the report fragment
and its stand-alone pages, the session list fragment, the gainers fragment and the day trade watch list, with the
engine's exact text and number formats.

One switch: `legacy` (etc/sip_plan.json legacy_columns). True renders the scale-in cards byte for byte; False renders
the one-entry form: no "Entry: Full size / Scale in" line, no "Add (cost remediation)" price, no "Risk from blended
cost", the list's intro without the entry styles, and the watch list without the add. The rows' entry state and exit
rules are the caller's (single_entry rewrites them before the files are written).

The cards name a chart (charts/<name>) only when a row carries one (the run drew it: `sip run --charts`, as SVG), and
the summary <img> (charts/sip_daytrade_summary[_<phase>].svg) only when a card does; without charts both are left out
exactly as the engine leaves them out."""
import math
import re

from osa.core.pandas_csv import public_banned, py_obj_str, py_repr
from osa.data.sip import html_text as T
from osa.data.sip.base import f, fmt_clock, fmtf, get, isnan, num_or_nan, pct, rstr, truthy, ymd_iso
from osa.data.sip.daytrade import day_text
from osa.data.sip.derived import vendor_column
from osa.data.sip.intraday import ext_prefix


# -- htmlkit ----------------------------------------------------------------------------------------------------------
def esc_s(s):
    """html.escape(quote=True)"""
    return (s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")
            .replace("'", "&#x27;"))


def py_str_of(v):
    """str(value) (None -> 'None', NaN -> 'nan')"""
    if isnan(v):
        return "nan"
    return py_obj_str(v)


def esc(v):
    return "" if v is None else esc_s(py_str_of(v))


def num(v):
    return f(v)


def commas(fixed):
    """f"{v:,...f}": thousands separators"""
    start = 1 if fixed[:1] == "-" else 0
    dot = fixed.find(".")
    if dot < 0:
        dot = len(fixed)
    ip = fixed[start:dot]
    o = ""
    k = 0
    for i in range(len(ip) - 1, -1, -1):
        o = ip[i] + o
        k += 1
        if k % 3 == 0 and i > 0:
            o = "," + o
    return fixed[:start] + o + fixed[dot:]


def money(v):
    x = num(v)
    return commas(fmtf(x, 2)) if x is not None else "&ndash;"


def price_money(v):
    """report._money: a card price at its tick (4 decimals under $1)"""
    x = num(v)
    return commas(fmtf(x, 4 if abs(x) < 1 else 2)) if x is not None else "&ndash;"


def whole(v):
    x = num(v)
    return commas(fmtf(x, 0)) if x is not None else "&ndash;"


def big(v):
    x = num(v)
    if x is None:
        return "&ndash;"
    for lim, suf in ((1e12, "T"), (1e9, "B"), (1e6, "M"), (1e3, "K")):
        if abs(x) >= lim:
            return commas(fmtf(x / lim, 2)) + suf
    return commas(fmtf(x, 0))


def hpct(v, digits=1, sign=False):
    x = num(v)
    if x is None:
        return "&ndash;"
    text = pct(x, digits, sign)
    if sign and x:
        return '<span class="' + ("osa-up" if x > 0 else "osa-down") + '">' + text + "</span>"
    return text


_BADGE = {"BUY": "osa-buy", "SELL": "osa-sell", "SHORT SELL": "osa-short", "HOLD": "", "Bullish": "osa-buy",
          "Bearish": "osa-sell", "Mixed": "", "Sideways": "", "LONG WATCH": "osa-buy", "SHORT WATCH": "osa-short",
          "WATCH": "", "High": "osa-sell", "Moderate": "osa-warn", "Low": "", "Strong": "osa-buy", "Fair": "osa-warn",
          "Weak": "osa-sell", "Poor": "osa-sell"}


def badge_class(t):
    return _BADGE.get(t, "")


def badge(text, cls=None):
    if text is None or text == "" or isnan(text):
        return ""
    c = cls if cls is not None else badge_class(py_str_of(text))
    classes = "osa-badge"
    if c:
        classes += " " + c
    return '<span class="' + classes + '">' + esc(text) + "</span>"


def crumbs(title):
    return ('<nav class="osa-crumbs" aria-label="Breadcrumb"><a href="' + T.SITE_URL + '">' + T.SITE_NAME +
            '</a><span aria-hidden="true">/</span><span>' + esc_s(title) + "</span></nav>")


def fragment(kind, body):
    return ("<!-- " + T.PRODUCT + " report (" + kind + "), " + T.VENDOR + ". Include file: style with " + T.CSS_FILE +
            "; see " + T.SITE_URL + ' -->\n<div class="osa osa-' + kind + '">\n' + body +
            '\n<p class="osa-footer"><a href="' + T.SITE_URL + '">' + T.PRODUCT + "</a> (" + T.PRODUCT_LONG + ") by " +
            T.VENDOR + ". " + esc_s(T.DISCLAIMER) + "</p>\n</div>\n")


def standalone_page(title, frag, css, description):
    return ('<!doctype html>\n<html lang="en">\n<head>\n<meta charset="utf-8">\n'
            '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
            '<meta name="description" content="' + esc_s(description) + '">\n<meta name="robots" content="noindex">\n'
            '<meta name="author" content="' + T.VENDOR + '">\n<meta name="generator" content="' + T.PRODUCT + '">\n'
            '<link rel="icon" href="' + T.ICON + '">\n<link rel="stylesheet" href="' + esc_s(css) + '">\n<title>' +
            esc_s(title) + " | " + T.PRODUCT + '</title>\n</head>\n<body class="osa-standalone" data-osa-theme="auto">\n' +
            frag + "</body>\n</html>\n")


_NUMERIC = ("score", "money", "pct", "spct", "int", "dec1", "dec2", "big")


def cell(c, r):
    key, _label, typ = c
    value = get(r, key)
    v = num(value)
    if typ in _NUMERIC:
        sv = py_repr(v) if v is not None else ""
    elif value is None or isnan(value):
        sv = ""
    else:
        sv = esc(value)
    attr = ' data-v="' + sv + '"'
    if typ == "ticker":
        href = rstr(r, "href")
        inner = '<a href="' + esc_s(href) + '">' + esc(value) + "</a>" if href else esc(value)
        return '<td class="osa-tick"' + attr + ">" + inner + "</td>"
    if typ == "score":
        w = max(0.0, min(100.0, v)) if v is not None else 0.0
        text = fmtf(v, 0) if v is not None else "&ndash;"
        return ('<td class="osa-scorecell"' + attr + '><div class="osa-meter"><div class="osa-meter-track">'
                '<div class="osa-meter-fill" style="width:' + fmtf(w, 0) + '%"></div></div><span>' + text +
                "</span></div></td>")
    if typ == "badge":
        return "<td" + attr + ">" + badge(value) + "</td>"
    t = ""
    if typ == "money":
        t = money(value)
    elif typ == "int":
        t = whole(value)
    elif typ == "big":
        t = big(value)
    elif typ == "pct":
        t = hpct(value)
    elif typ == "spct":
        t = hpct(value, 1, True)
    elif typ == "dec1":
        t = fmtf(v, 1) if v is not None else "&ndash;"
    elif typ == "dec2":
        t = fmtf(v, 2) if v is not None else "&ndash;"
    if t:
        return '<td class="osa-num"' + attr + ">" + t + "</td>"
    text = "" if (value is None or isnan(value)) else py_str_of(value)
    if typ == "date":
        text = text[:16]
    if typ == "wrap":
        return '<td class="osa-wrap"' + attr + "><div>" + esc_s(text) + "</div></td>"
    return "<td" + attr + ">" + esc_s(text) + "</td>"


def sortable_table(id_, cols, rows, sort_key, descending=True, search=True, empty="No tickers.", dkey=None,
                   dlabel=None):
    order = "descending" if descending else "ascending"
    head = []
    for c in cols:
        head.append('<th data-k="' + esc_s(c[0]) + '"' + (' class="osa-num"' if c[2] in _NUMERIC else "") +
                    ' aria-sort="' + (order if c[0] == sort_key else "none") + '"><button type="button">' +
                    esc_s(c[1]) + "</button></th>")
    body = []
    for r in rows:
        body.append("<tr>")
        for c in cols:
            body.append(cell(c, r))
        body.append("</tr>")
        if dkey:
            t = get(r, dkey)
            if isinstance(t, str) and t:
                body.append('<tr class="osa-detail"><td colspan="' + str(len(cols)) +
                            '"><div><span class="osa-muted">' + esc_s(dlabel) + ":</span> " + esc(t) +
                            "</div></td></tr>")
    body = "".join(body)
    if not rows:
        body = '<tr><td colspan="' + str(len(cols)) + '" class="osa-muted">' + esc_s(empty) + "</td></tr>"
    tools = ""
    if search and rows:
        tools = ('<div class="osa-toolbar"><input type="search" data-osa-filter="' + esc_s(id_) +
                 '" placeholder="Search..." aria-label="Search the table"><span class="osa-muted" data-osa-count="' +
                 esc_s(id_) + '">' + str(len(rows)) + " tickers</span></div>")
    return (tools + '<div class="osa-table-wrap"><table class="osa-sum osa-sortable" id="' + esc_s(id_) +
            '"><thead><tr>' + "".join(head) + "</tr></thead><tbody>" + body + "</tbody></table></div>")


# -- intraday.buy_sell_windows ----------------------------------------------------------------------------------------
def _rng(r, k):
    v = get(r, k)
    if not truthy(v) or not isinstance(v, list) or len(v) < 2:
        return None
    a, b = v[0], v[1]
    if not all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in (a, b)):
        return None
    a, b = float(a), float(b)
    if a != a or b != b:
        return None
    return a, b


def buy_sell_windows(r):
    """(has_buy, buy, has_sell, sell, bounce)"""
    has_buy = has_sell = bounce = False
    buy = sell = ""
    p = ext_prefix(rstr(r, "Session_Phase"))
    if p:
        w = _rng(r, p + "_Buy_Window_Min")
        if w:
            has_buy, buy = True, fmt_clock(w[0]) + "–" + fmt_clock(w[1])
        w = _rng(r, p + "_Sell_Window_Min")
        if w:
            has_sell, sell = True, fmt_clock(w[0]) + "–" + fmt_clock(w[1])
        return has_buy, buy, has_sell, sell, bounce
    e, pk, bn = _rng(r, "Entry_Window_Min"), _rng(r, "Peak_Window_Min"), _rng(r, "Bounce_Window_Min")
    if e:
        has_buy, buy = True, fmt_clock(e[0]) + "–" + fmt_clock(e[1])
        bc = (e[0] + e[1]) / 2
        after = []
        if pk and (pk[0] + pk[1]) / 2 > bc:
            after.append(pk)
        if bn and (bn[0] + bn[1]) / 2 > bc:
            after.append(bn)
        if after:
            best = after[0]
            for w in after:
                if (w[0] + w[1]) / 2 < (best[0] + best[1]) / 2:
                    best = w
            has_sell = True
            sell = fmt_clock(best[0]) + "–" + fmt_clock(best[1])
            bounce = bool(bn) and best[0] == bn[0] and best[1] == bn[1]
    return has_buy, buy, has_sell, sell, bounce


# -- report._daytrade_card --------------------------------------------------------------------------------------------
def gain(v, base):
    x, b = num(v), num(base)
    if x is None or b is None or not b:
        return ""
    return ' <span class="osa-up">' + pct(x / b - 1, 1, True) + "</span>"


def list_of(r, k):
    v = get(r, k)
    return [py_str_of(x) for x in v] if isinstance(v, list) else []


def _lower(s):
    return "".join(chr(ord(c) + 32) if "A" <= c <= "Z" else c for c in s)


_STATE_CLS = {"Buy window": "osa-buy", "Add zone": "osa-buy", "Entry still ok": "osa-warn", "Chasing": "osa-sell",
              "Missed": "osa-sell", "Below stop": "osa-sell"}
_STYLE_CLS = {"Full size": "osa-buy", "Scale in": "osa-warn", "Hold off": "osa-sell"}
_RISK_CLS = {"High": "osa-sell", "Moderate": "osa-warn", "Low": "osa-buy"}


def daytrade_card(r, base, legacy=True):
    tam, name = rstr(r, "TAM_Report"), esc(get(r, "Ticker"))
    title = '<a href="' + esc_s(base + tam) + '">' + name + "</a>" if tam else name
    facts = ["Reference " + price_money(get(r, "Reference_Price"))]
    for k, label in (("PM_Change", "pre-market"), ("AH_Change", "after hours")):
        v = num(get(r, k))
        if v is not None and abs(v) >= 0.001:
            facts.append(label + " " + hpct(get(r, k), 1, True))
    if truthy(get(r, "Earnings_Timing")):
        facts.append("earnings " + esc(get(r, "Earnings_Timing")))
    rv = num(get(r, "RVOL"))
    facts.append("volume " + fmtf(rv if rv else 0.0, 1) + "x")
    buy1 = get(r, "Buy_Start")
    targets = []
    for i in range(1, 5):
        k = "Sell_Target_" + str(i)
        targets.append("<li><b>" + ("Peak" if i == 4 else "Target " + str(i)) + "</b> " + price_money(get(r, k)) +
                       gain(get(r, k), buy1) + "</li>")
    targets = "".join(targets)
    warnings = [w for w in list_of(r, "Warnings") if not public_banned(w)]
    warn_html = ""
    if warnings:
        warn_html = ('<div class="osa-dt-warn" role="alert"><b>Warning</b><ul>' +
                     "".join("<li>" + esc_s(w) + "</li>" for w in warnings) + "</ul></div>")
    rules = "".join("<li>" + esc_s(x) + "</li>" for x in list_of(r, "Exit_Rules"))
    ss = list_of(r, "Sessions")
    sessions = "".join(badge(s, "osa-buy") for s in ss)
    if get(r, "Gainer_Slot") is True:
        pre = bool(ss) and ss[0] == "Pre-market"
        mv = num(get(r, "PM_Change" if pre else "AH_Change"))
        if mv is None:
            mv = num(get(r, "Gainer_Change"))
        lbl = ("Top " + ("session" if not ss else _lower(ss[0])) + " gainer" +
               (" " + pct(mv, 1, True) if mv is not None else ""))
        sessions = badge(lbl, "osa-buy") + sessions
    rr = num(get(r, "Reward_Risk"))

    def win(label, key):
        v = get(r, key)
        return "<div><span>" + esc_s(label) + "</span><b>" + esc(v) + "</b></div>" if truthy(v) else ""
    timing = win("Low (buy)", "Entry_Window") + win("High (peak)", "Peak_Window") + win("Bounce (2nd high)",
                                                                                        "Bounce_Window")
    has_buy, buy, has_sell, sell, bounce = buy_sell_windows(r)
    plan = ""
    if has_sell and sell:
        plan = ("Buy the dip around <b>" + esc_s(buy) + "</b>, then sell into the first high after that &ndash; "
                "around <b>" + esc_s(sell) + "</b> (" + ("the bounce" if bounce else "the peak") + ").")
    elif has_buy and buy:
        plan = ("Buy the dip around <b>" + esc_s(buy) + "</b>. No high is modelled after the low today (it tends to "
                "fade into the close), so treat any bounce as the exit and don't hold for a peak.")
    note = (plan + " These times are learned from recent sessions; the live state below says if you are on time."
            if plan else "Times learned from recent sessions; the live state below says if you are on time.")
    timing_html = ('<div class="osa-dt-timing">' + timing + '</div><p class="osa-small osa-dt-timing-note">' + note +
                   "</p>") if timing else ""
    state = py_str_of(get(r, "Entry_State")) if truthy(get(r, "Entry_State")) else ""
    state_html = ('<p class="osa-dt-state">' + badge(state, _STATE_CLS.get(state, "")) + ' <span class="osa-small">' +
                  (esc(get(r, "Entry_Note")) if truthy(get(r, "Entry_Note")) else "") + "</span></p>") if state else ""
    style = py_str_of(get(r, "Entry_Style")) if (legacy and truthy(get(r, "Entry_Style"))) else ""
    style_html = ('<p class="osa-dt-style">' + badge("Entry: " + style, _STYLE_CLS.get(style, "")) +
                  ' <span class="osa-small">' +
                  (esc(get(r, "Entry_Style_Note")) if truthy(get(r, "Entry_Style_Note")) else "") +
                  "</span></p>") if style else ""
    sel = py_str_of(get(r, "Selloff_Type")) if truthy(get(r, "Selloff_Type")) else ""
    broke = (" <b>Peak broken" + ((" &ndash; " + esc_s(sel)) if (sel and sel != "n/a") else "") + ".</b>"
             if truthy(get(r, "Peak_Broken")) else "")
    cycle = py_str_of(get(r, "Cycle_Note")) if truthy(get(r, "Cycle_Note")) else ""
    cycle_html = '<p class="osa-small osa-dt-cycle">' + esc_s(cycle) + broke + "</p>" if cycle else ""
    chart_html = ('<figure class="osa-dt-chart"><img class="osa-zoom" src="charts/' + esc(get(r, "Chart")) +
                  '" loading="lazy" alt="' + name + ' intraday chart" title="Click to enlarge"></figure>'
                  if truthy(get(r, "Chart")) else "")
    extrap_html = ('<p class="osa-dt-extrap" role="note">Some OHLC points are estimated from 5-minute '
                   "intraday snapshots (no live bars this run).</p>" if truthy(get(r, "_extrapolated")) else "")
    tech_html = ('<p class="osa-small osa-dt-tech"><b>Technical check</b> ' + esc(get(r, "Tech_Reasons")) +
                 (" (" + esc(get(r, "Tech_Passed")) + ")" if truthy(get(r, "Tech_Passed")) else "") + "</p>"
                 if truthy(get(r, "Tech_Reasons")) else "")
    facts_s = " &middot; ".join(facts)
    has_risk = isinstance(r, dict) and "Collapse_Risk" in r
    risk = py_str_of(get(r, "Collapse_Risk")) if has_risk else ""
    risk_cls = _RISK_CLS[risk] if (has_risk and isinstance(get(r, "Collapse_Risk"), str) and risk in _RISK_CLS) else ""
    rank = py_str_of(get(r, "DT_Rank")) if (isinstance(r, dict) and "DT_Rank" in r) else ""
    dts = num(get(r, "Day_Trade_Score"))
    if legacy:
        buy_html = ('<div class="osa-dt-buy"><span>Start position</span><b>' + price_money(buy1) + "</b>\n"
                    '<span title="A deeper dip to add a chunk into, lowering your cost per share - not averaging down a '
                    'full position">Add (cost remediation)</span><b>' + price_money(get(r, "Add_Price")) +
                    "</b></div>\n")
        stop_html = ('<div class="osa-dt-stop"><span>Stop / exit</span><b>' + price_money(get(r, "Stop_Exit")) +
                     "</b>\n<span>Risk from blended cost " + hpct(get(r, "Risk_From_Average_Pct"), 1) +
                     "</span></div>\n")
    else:
        buy_html = '<div class="osa-dt-buy"><span>Start position</span><b>' + price_money(buy1) + "</b></div>\n"
        stop_html = ('<div class="osa-dt-stop"><span>Stop / exit</span><b>' + price_money(get(r, "Stop_Exit")) +
                     "</b></div>\n")
    return ('<div class="osa-card osa-dt">\n<div class="osa-dt-head"><span class="osa-dt-rank">' + rank +
            "</span><h3>" + title + '</h3>\n<span class="osa-muted osa-dt-company">' +
            (esc(get(r, "Company")) if truthy(get(r, "Company")) else "") +
            '</span>\n<span class="osa-dt-score" title="Day trade score 0-100">' + fmtf(dts if dts else 0.0, 0) +
            '</span></div>\n<div class="osa-badges">' + sessions + badge("Collapse risk " + _lower(risk), risk_cls) +
            '</div>\n<p class="osa-small">' + facts_s + "</p>\n" + tech_html + '\n<div class="osa-dt-plan">\n' +
            buy_html + stop_html + '<div class="osa-dt-sell"><span>Sell ' + esc_s(T.SELL_SHARE) +
            " at each</span><ol>" + targets + "</ol></div>\n</div>\n" + style_html + "\n" + timing_html + "\n" +
            state_html + "\n" + cycle_html + "\n" + extrap_html + "\n" + chart_html + "\n" + warn_html +
            '\n<ul class="osa-dt-rules">' + rules + '</ul>\n<p class="osa-small">Up to the peak ' +
            hpct(get(r, "Gain_To_Peak_Pct"), 0) + " from the start position" +
            (" &middot; reward / risk " + fmtf(rr, 1) if rr is not None else "") +
            (" &middot; " + esc(get(r, "Reasons")) if truthy(get(r, "Reasons")) else "") + "</p>\n</div>")


def day_intro(legacy):
    if legacy:
        styles = ("Each card\nshows an <b>entry style</b>: <i>Full size</i> on a high-conviction "
                  "bounce (take the whole position at the start price,\nstop out and re-enter lower if it fails), or "
                  "<i>Scale in</i> when the bounce is uncertain (buy a small first piece and\nadd chunks down to the "
                  "add price to remediate your cost per share &ndash; never averaging down a full position). Sell a"
                  "\nquarter")
    else:
        styles = ("Each card\nis <b>one entry</b>: take the whole position at the start price and\nstop out if it "
                  "fails &ndash; never add to a position or average down. Sell a\nquarter")
    return ('<p class="osa-sub">The stocks most likely to be pre-market, market hours or after hours gainers, best '
            "first. " + styles + " at each target up to the peak. Prices come from each stock's own "
            "run-ups and dips on its recent busy days,\nmeasured from the reference price; if it opens far away from "
            "that price, shift the levels by the same percentage. Get\nout at the stop, no exceptions. The <b>low, "
            "peak and bounce windows</b> are the times of day those points usually\nform, learned from recent "
            "intraday bars &ndash; buy the dip in the low window and sell into the first high after it\n(the peak, or "
            "the bounce when the stock topped in the morning and faded), and don't chase an extended move.</p>\n")


def render_daytrade(keep, day, label, base, summary_chart="sip_daytrade_summary.svg", phase="", legacy=True):
    n = 10 if not keep else len(keep)
    heading = "Day trade top " + str(n) + " for " + day_text(day) + " (" + label + ")"
    if phase in ("pre", "regular", "post"):
        nm = {"pre": "Pre-market top", "regular": "Day top", "post": "After-hours top"}[phase]
        hours = {"pre": "4:00-9:30 AM ET", "regular": "9:30 AM-4:00 PM ET", "post": "4:00-8:00 PM ET"}[phase]
        heading = nm + " " + str(n) + " for " + day_text(day) + " (" + hours + ")"
    if not keep:
        return ('<h2 style="margin-top:22px">' + esc_s(heading) +
                '</h2><p class="osa-muted">No day trade setups scored high enough.</p>')
    cards = "".join(daytrade_card(r, base, legacy) for r in keep)
    any_chart = any(truthy(get(r, "Chart")) for r in keep)
    summary = ('<figure class="osa-dt-summary"><img class="osa-zoom" src="charts/' + esc_s(summary_chart) +
               '" loading="lazy" alt="Day trade top 10 trend and predicted time windows" title="Click to enlarge">'
               "</figure>") if any_chart else ""
    if phase in ("pre", "post"):
        when = "pre-market" if phase == "pre" else "after-hours"
        cap = when[0].upper() + when[1:]
        return ('<h2 style="margin-top:22px">' + esc_s(heading) + '</h2>\n<p class="osa-sub">The stocks to trade in '
                "this " + when + " session, best first: ranked by half the day trade score plus the\nstock's " + when +
                " move and any earnings date. Every level and time here comes from each stock's own " + when +
                " trading on recent days,\nnot from the regular session: buy at its usual " + when +
                " dip from the latest " + when + " price, sell a quarter at each target\n(0.5, 1, 1.5 and 2 times "
                "its usual " + when + " swing from the low to the high after it), and exit below the stop.\n<b>" +
                cap + " trading is thin</b>: spreads are wide, brokers take limit orders only and a stop order does "
                "not\ntrigger, so watch the stop yourself and sell with a limit order. Size smaller than in the "
                "regular session.</p>\n" + summary + '\n<div class="osa-dt-grid">' + cards + "</div>")
    return ('<h2 style="margin-top:22px">' + esc_s(heading) + "</h2>\n" + day_intro(legacy) + summary +
            '\n<div class="osa-dt-grid">' + cards + "</div>")


ALL_COLUMNS = (
    ("Ticker", "Ticker", "ticker"), ("SIP_Score", "SIP score", "score"), ("Direction", "Direction", "badge"),
    ("Action", "Action", "badge"), ("Activity_Score", "Activity", "int"), ("Setup_Score", "Setup", "int"),
    ("Direction_Score", "Votes", "int"), ("Close", "Close", "money"), ("Change", "Change", "spct"),
    ("Gap", "Gap", "spct"), ("RVOL", "Rel. volume", "dec1"), ("ATR_Pct", "ATR %", "pct"), ("RSI_14", "RSI", "dec1"),
    ("ADX_14", "ADX", "dec1"), ("SAR_Flip_Bars", "SAR flip (bars)", "int"),
    ("MACD_Cross_Bars", "MACD cross (bars)", "int"), ("Short_Percent_Of_Float", "Short % float", "pct"),
    ("Float_Shares", "Float", "big"), ("Pre_Score", "Pre-screen", "dec1"), ("Company", "Company", "text"),
    ("Industry", "Industry", "text"))


def regime_badge(rg):
    """report._regime_badge: the market regime the run recorded"""
    if not isinstance(rg, dict) or "state" not in rg or not truthy(rg["state"]) or not isinstance(rg["state"], str):
        return ""
    dd = rg.get("drawdown_pct")
    dd = float(dd) if (isinstance(dd, (int, float)) and not isinstance(dd, bool)) else 0.0
    st = rg["state"]
    return badge("Market: " + st + ", S&P 500 -" + ("%.1f" % dd) + "% from its high", "osa-short" if st == "bear" else "")


def vendor_free_columns(cols):
    """A226: a table's columns without the vendor's columns as received (the web host's derived copy, derived.py)"""
    return tuple(c for c in cols if not vendor_column(c[0]))


def render_report(results, generated, note, base, daytrades, day, label, regime=None, legacy=True, derived=False):
    nl = sum(1 for r in results if get(r, "Action") == "LONG WATCH")
    ns = sum(1 for r in results if get(r, "Action") == "SHORT WATCH")
    ranked = []
    for r in results:
        r = dict(r)
        tam = rstr(r, "TAM_Report")
        r["href"] = base + tam if tam else ""
        ranked.append(r)
    body = (crumbs(T.REPORT_TITLE) + "\n<h1>" + esc_s(T.REPORT_TITLE) + '</h1>\n<p class="osa-sub">Stocks traders are '
            "watching today: far more volume than usual, big moves or gaps, a wide range,\nand fresh Parabolic SAR and "
            "MACD signals. The day trade top 10 below is the list to trade. Updated " + esc_s(generated) +
            " &middot; " + esc_s(note) + '</p>\n<div class="osa-stats">' + badge(str(nl) + " long watch", "osa-buy") +
            badge(str(ns) + " short watch", "osa-short") + "\n" + badge(str(len(results)) + " analyzed", "") +
            regime_badge(regime) + "</div>\n" +
            render_daytrade(daytrades, day, label, base, "sip_daytrade_summary.svg", "", legacy) + "\n\n"
            '<h2 style="margin-top:22px">Every analyzed stock</h2>\n' +
            sortable_table("osa-sip-all", vendor_free_columns(ALL_COLUMNS) if derived else ALL_COLUMNS, ranked, "SIP_Score", True, True, "No tickers.", "Reasons",
                           "Signals") + "\n\n"
            '<p class="osa-note">SIP score (0-100): activity up to 60 (relative volume 25, the bigger of the change and '
            "the gap 15,\nATR as a % of price 10, earnings and events 10) plus the setup in the stock's direction up "
            "to 40 (Parabolic SAR 10 and MACD 10, full\npoints for a flip or cross in the last few days; ADX trend "
            "strength 8; a break of the 20 day high or low 8; short\ninterest or a small float 4). Direction comes "
            "from seven votes: SAR, MACD, EMA 9 vs 20, close vs VWAP, RSI vs 50,\n+DI vs -DI and today's change. "
            "LONG WATCH and SHORT WATCH need a clear direction and a high enough score; the top lists show those "
            "first,\nthen other stocks moving the same way with a lower score. Entry is a\nbreak of today's high "
            "(long) or low (short); the stop is the SAR or 1.5 ATR; targets are 1 and 2 times the risk.\nRelative "
            "volume compares the last day's volume with its 20 day average, so it is lower while the market is open."
            "</p>\n" + T.TABLE_SCRIPT)
    return fragment("sip", body)


def run_stamp(phase, epoch):
    """the run stamp (the epoch of the write) the site's session status line reads"""
    return "<!-- osa-sip-run phase=" + phase + " epoch=" + str(int(epoch)) + " -->\n"


MOVERS_COLUMNS = (
    ("Rank", "#", "int"), ("Ticker", "Ticker", "ticker"), ("Change", "Change", "spct"), ("Price", "Price", "money"),
    ("Rel_Volume", "Rel. volume", "dec1"), ("Gap", "Gap", "spct"), ("Avg_Volume", "Avg volume", "big"),
    ("Market_Cap", "Market cap", "big"), ("Company", "Company", "wrap"))
POST_COLUMNS = (
    ("Rank", "#", "int"), ("Ticker", "Ticker", "ticker"), ("Change", "After-hours change", "spct"),
    ("Price", "After-hours price", "money"), ("AH_Volume", "After-hours volume", "big"),
    ("Day_Change", "Day change", "spct"), ("Avg_Volume", "Avg volume", "big"), ("Market_Cap", "Market cap", "big"),
    ("Company", "Company", "wrap"))


def render_movers(rows, has_ah_volume, phase, generated, epoch, derived=False):
    stamp = run_stamp(phase, epoch)
    title = {"pre": T.MOVERS_TITLE_PRE, "regular": T.MOVERS_TITLE_REGULAR, "post": T.MOVERS_TITLE_POST}.get(phase,
                                                                                                            "Gainers")
    intro = {"pre": T.MOVERS_INTRO_PRE, "regular": T.MOVERS_INTRO_REGULAR, "post": T.MOVERS_INTRO_POST}.get(
        phase, "up the most this session, biggest gainer first.")
    if not rows:
        return stamp + fragment("movers", "<h2>" + esc_s(title) + '</h2>\n<p class="osa-muted">No gainers on the last '
                                "run (" + esc_s(generated) + ").</p>")
    post = phase == "post" and has_ah_volume
    mc = POST_COLUMNS if post else MOVERS_COLUMNS
    table = sortable_table("osa-sip-movers-" + phase, vendor_free_columns(mc) if derived else mc, rows, "Change", True,
                           True, "No gainers.")
    about = ("After-hours change and price are measured from the 4:00 PM close, on after-hours trades only; the day "
             "change is shown for context." if post else
             "Change is the move for this session; relative volume is today's volume against the stock's 20-day "
             "average (a gain on heavy volume means more).")
    body = ("<h2>" + esc_s(title) + '</h2>\n<p class="osa-sub">The ' + str(len(rows)) + " stocks " + esc_s(intro) +
            " " + esc_s(about) + " This is a screen, not a buy list - no levels, no plan. Updated " +
            esc_s(generated) + ".</p>\n" + table + "\n" + T.TABLE_SCRIPT)
    return stamp + fragment("movers", body)


def render_session(sess, sday, phase, generated, epoch, legacy=True):
    """the session list fragment (sip_daytrade_<phase>.inc.html): the run stamp, then the list in the SIP fragment"""
    body = (render_daytrade(sess, sday, "today", "../../../", "sip_daytrade_summary_" + phase + ".svg", phase, legacy) +
            '\n<p class="osa-small osa-muted">Updated ' + generated + ".</p>")
    return run_stamp(phase, epoch) + fragment("sip", body)


def daytrade_watchlist(keep, session_day, stamp, legacy=True):
    """the day trade watch list's body (one entry: no "/ add")"""
    s = ("# NAME:SIP Day Trade Top 10 " + ymd_iso(session_day) + "\n# PROC:YES\n# STAMP:" + stamp +
         "\n# Written by osa_sip_analyzer.py. Not financial advice.\n")
    for r in keep:
        def v(k):
            return fmtf(num_or_nan(get(r, k)), 2)
        s += (rstr(r, "Ticker") + "  # buy " + v("Buy_Start") + (" / add " + v("Add_Price") if legacy else "") +
              ", stop " + v("Stop_Exit") + ", targets " + v("Sell_Target_1") + " " + v("Sell_Target_2") + " " +
              v("Sell_Target_3") + " " + v("Sell_Target_4") + "\n")
    return s


_ARTICLE = re.compile(r"<(/?)article\b")


def public_text(t):
    """<article> card markup as <div>"""
    return _ARTICLE.sub(r"<\1div", t)
