# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The TAM report pages (CHANGELOG A218, A221, A224, A431), the twin of the engine's
osa_prod/cpp/src/data/tamreport/tam_render.cpp / tam_render.h (itself a port of old_osa's tam_page.h: the ticker
report, report_ticker.py render_ticker_page and indicators.latest_readings; tam_watchlist.h's render_table_page, the
all-stocks summary page, and the watch list pages; tam_core.h's htmlkit helpers: badges, meters, the include
fragment, the stand-alone page, json.dumps for the page script), with the page text of text.py (tam_text.h). The same
file names, texts and number formats as the engine:
  all_stocks/<SYM>/<SYM>.inc.html, <SYM>.html, <SYM>_report_<stamp>.html, <SYM>_public.inc.html (A221)
  all_stocks/summary_reports/all_stocks_summary.inc.html, all_stocks_summary.html
  all_stocks/css/osa_trend.css
  profiles/<user>/reports/<list>.{inc.html,html}, index.{inc.html,html} (A431)
The chart files are named only (strings): this module draws nothing.

NOTICE: Rules based estimate from public market data. It is not financial advice."""
import json
import math
import os

from osa.core import pandas_csv as pcsv
from osa.data.hold_data.pages import public_text
from osa.data.hold_data.pyfmt import clean_for_json, commas, esc, gfmt, pctf, py_repr

from . import text
from .frame import INT, Frame, fixed, jget, lower, missing, num, py_str, write_file

SUMMARY_DIR_NAME = "summary_reports"
SUMMARY_HTML = "all_stocks_summary.html"

PAGE_COLUMNS = (
    "Rank", "Ticker", "Report", "Bullish_Score", "Final_Action", "Trend", "Close", "Buy_Target_1", "Sell_Target_1", "Stop",
    "Squeeze_Target_1", "Trend_Age_Bars", "Expected_Remaining_Bars", "Expected_End", "Prob_Continue", "Score", "RSI_14", "ADX_14",
    "Options_Bias", "Put_Call_Volume_Ratio", "Gamma_Squeeze_Risk", "Short_Squeeze_Risk", "Short_Percent_Of_Float",
    "Short_Interest_Pattern", "Next_Earnings", "Latest_Catalyst", "As_Of", "Generated")

LL_MIN = -(1 << 63)


# ---- htmlkit.py
def escv(v):
    """esc(None) -> ''"""
    return "" if v is None else esc(py_str(v))


def money(v):
    x = num(v)
    return commas(fixed(x, 2)) if x is not None else "&ndash;"


def whole(v):
    x = num(v)
    return commas(fixed(x, 0)) if x is not None else "&ndash;"


def pct(v, digits=1):
    x = num(v)
    return pctf(x, digits) if x is not None else "&ndash;"


def pct_from(value, close):
    v, c = num(value), num(close)
    if v is None or c is None or c == 0:
        return ""
    change = v / c - 1
    cls = "osa-up" if change > 0 else "osa-down" if change < 0 else ""
    return "<span class=\"" + cls + "\">" + pctf(change, 1, True) + "</span>"


def badge(txt, cls="", big=False):
    classes = "osa-badge"
    if cls:
        classes += " " + cls
    if big:
        classes += " osa-big"
    return "<span class=\"" + classes + "\">" + esc(txt) + "</span>"


def gnum(v):
    """f"{v:g}" """
    return gfmt(v, 6)


def meter(value, maximum, label):
    v = num(value)
    width = 0.0 if v is None else max(0.0, min(100.0, 100 * v / maximum))
    t = "&ndash;" if v is None else gnum(v) + "/" + gnum(maximum)
    return ("<div class=\"osa-meter\" role=\"img\" aria-label=\"" + esc(label) + " " + t +
            "\"><div class=\"osa-meter-track\">"
            "<div class=\"osa-meter-fill\" style=\"width:" + fixed(width, 0) + "%\"></div></div><span>" + t + "</span></div>")


def fragment(kind, body):
    T = text
    return ("<!-- " + T.PRODUCT + " report (" + kind + "), " + T.VENDOR + ". Include file: style with " + T.CSS_FILE + "; see " +
            T.SITE_URL + " -->\n<div class=\"osa osa-" + kind + "\">\n" + body + "\n<p class=\"osa-footer\"><a href=\"" + T.SITE_URL +
            "\">" + T.PRODUCT + "</a> (" + T.PRODUCT_LONG + ") by " + T.VENDOR + ". " + esc(T.DISCLAIMER) + "</p>\n</div>\n")


# ---- tam_page.h
def truthy_s(r, k):
    """Python truthiness of r.get(k) (NaN is true)"""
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


def one(v):
    return "-" if v != v else fixed(v, 2)


def pair2(a, b):
    return one(a) + " / " + one(b)


def action_class(a):
    return {"BUY": "osa-buy", "SELL": "osa-sell", "SHORT SELL": "osa-short"}.get(a, "")


def trend_class(t):
    return "osa-buy" if t == "Bullish" else "osa-sell" if t == "Bearish" else ""


def risk_class(r):
    return "osa-sell" if r == "High" else "osa-warn" if r == "Moderate" else ""


def bias_class(b):
    return "osa-buy" if b == "Bullish" else "osa-sell" if b == "Bearish" else ""


def _has(r, k):
    return isinstance(r, dict) and k in r


def sget(r, k, dflt=""):
    if not _has(r, k):
        return dflt
    v = r[k]
    return "None" if v is None else py_str(v)


def eget(r, k, dflt=""):
    """r.get(k, '') through esc: None -> ''"""
    if not _has(r, k):
        return esc(dflt)
    return escv(r[k])


def _known(r, k):
    """r.contains(k) && !r[k].is_null() ? py_str(r[k]) : "Unavailable" """
    return py_str(r[k]) if _has(r, k) and r[k] is not None else "Unavailable"


def targets_table(r):
    close = jget(r, "Close")
    trend = sget(r, "Trend", "None")
    buy_note = "buy the dip" if trend == "Bullish" else "buy on the down trend / cover shorts" if trend == "Bearish" else "range low"
    sell_note = "sell into the up trend" if trend == "Bullish" else "sell the rally" if trend == "Bearish" else "range high"
    rows = []   # (cls, name, value, note)
    for i in range(1, 4):
        v = jget(r, "Sell_Target_%d" % i)
        if num(v) is not None:
            rows.append(("osa-sell", "Sell target %d" % i, v, sell_note if i == 1 else ""))
    for i in range(1, 4):
        v = jget(r, "Buy_Target_%d" % i)
        if num(v) is not None:
            rows.append(("osa-buy", "Buy target %d" % i, v, buy_note if i == 1 else ""))
    if num(jget(r, "Stop")) is not None:
        rows.append(("", "Stop", jget(r, "Stop"), "exit if crossed"))
    for i in range(1, 3):
        v = jget(r, "Squeeze_Target_%d" % i)
        if num(v) is not None:
            rows.append(("osa-warn", "Squeeze target %d" % i, v, "if a squeeze develops"))
    if num(jget(r, "Projected_Price_At_End")) is not None:
        rows.append(("", "Projected at trend end", jget(r, "Projected_Price_At_End"), eget(r, "Expected_End")))
    rows.sort(key=lambda x: -num(x[2]))   # stable, highest first
    body = ""
    for cls, name, v, note in rows:
        body += ("<tr><td>" + badge(name, cls) + ("" if not note else "<div class=osa-small>" + note + "</div>") +
                 "</td><td class=\"osa-num\">" + money(v) + "</td><td class=\"osa-num\">" + pct_from(v, close) + "</td></tr>")
    return ("<table class=\"osa-targets\"><thead><tr><th>Level</th><th class=\"osa-num\">Price</th><th class=\"osa-num\">vs close</th>"
            "</tr></thead><tbody>" + body + "</tbody></table>")


def _text_or_dash(r, k):
    v = jget(r, k)
    return escv(v) if isinstance(v, str) and v != "" else esc("-")


def projection(r):
    remaining = num(jget(r, "Expected_Remaining_Bars"))
    adx_change = num(jget(r, "ADX_Change_5_Bars"))
    strength = "&ndash;" if adx_change is None else ("strengthening" if adx_change > 0 else "weakening")
    if remaining is None:
        duration = ("Not enough comparable past " + esc(lower(sget(r, "Trend"))) + " runs to project (" + whole(jget(r, "Comparable_Runs")) +
                    " of " + whole(jget(r, "Past_Runs")) + " lasted this long)")
    else:
        duration = "About " + fixed(remaining, 0) + " more bars, to around " + eget(r, "Expected_End")
    trend = sget(r, "Trend")
    end = _text_or_dash(r, "Expected_End")
    return ("<dl class=\"osa-kv\">\n<dt>Trend</dt><dd>" + badge(trend, trend_class(trend)) + "</dd>\n<dt>Running for</dt><dd>" +
            whole(jget(r, "Trend_Age_Bars")) + " bars</dd>\n<dt>Expected to continue</dt><dd>" +
            ("&ndash;" if remaining is None else fixed(remaining, 0) + " more bars") +
            "</dd>\n<dt>Expected end</dt><dd>" + end + "</dd>\n<dt>Chance of lasting " + whole(jget(r, "Horizon_Bars")) + "+ more bars</dt><dd>" +
            pct(jget(r, "Prob_Continue"), 0) + "</dd>\n<dt>Past / comparable runs</dt><dd>" + whole(jget(r, "Past_Runs")) + " / " +
            whole(jget(r, "Comparable_Runs")) + "</dd>\n<dt>Median run length</dt><dd>" + whole(jget(r, "Median_Run_Bars")) +
            " bars</dd>\n<dt>Confidence</dt><dd>" + eget(r, "Confidence") + "</dd>\n<dt>ADX 14</dt><dd>" + money(jget(r, "ADX_14")) + " (" +
            strength + ")</dd>\n</dl><p class=\"osa-note\">" + duration + ". Projected from this stock's own past trends of the same kind.</p>")


def indicators_card(readings, r):
    rows = ""
    for x in readings:
        cls = "osa-buy" if x.vote in ("Bullish", "Trending") else "osa-sell" if x.vote == "Bearish" else ""
        rows += "<tr><td>" + esc(x.indicator) + "</td><td class='osa-num'>" + esc(x.value) + "</td><td>" + badge(x.vote, cls) + "</td></tr>"
    score = num(jget(r, "Score"))
    b = "%+.0f" % score if score is not None else ""
    return ("<table><thead><tr><th>Indicator</th><th class='osa-num'>Value</th><th>Vote</th></tr></thead><tbody>" + rows +
            "</tbody></table><p class='osa-note'>Trend score " + b + " of 7 (sum of the indicator votes). ADX below the threshold means sideways.</p>")


def options_card(r, pub=False):
    bias = _known(r, "Options_Bias")
    if bias == "Unavailable":
        return "<p class=\"osa-muted\">No options data available for this ticker.</p>"
    close, move = num(jget(r, "Close")), num(jget(r, "Implied_Move"))
    if move is None or close is None:
        move_text = "&ndash;"
    else:
        move_text = ("&plusmn;" + commas(fixed(move, 2)) + " (" + commas(fixed(close - move, 2)) + " to " + commas(fixed(close + move, 2)) +
                     ") by " + escv(jget(r, "Implied_Move_Expiration")))
    note = "<p class=\"osa-note\">" + escv(r["Options_Note"]) + "</p>" if truthy_s(r, "Options_Note") else ""
    if pub:   # A221: no vendor open interest (raw or as a ratio) on the public page
        return ("<dl class=\"osa-kv\">\n<dt>Options bias</dt><dd>" + badge(bias, bias_class(bias)) + "</dd>\n<dt>Confirmation</dt><dd>" +
                eget(r, "Options_Confirmation") + "</dd>\n<dt>Put / call volume ratio</dt><dd>" + money(jget(r, "Put_Call_Volume_Ratio")) +
                "</dd>\n<dt>Call / put volume</dt><dd>" + whole(jget(r, "Call_Volume")) + " / " + whole(jget(r, "Put_Volume")) +
                "</dd>\n<dt>Unusual call / put volume</dt><dd>" + whole(jget(r, "Unusual_Call_Volume")) + " / " +
                whole(jget(r, "Unusual_Put_Volume")) + "</dd>\n<dt>ATM implied volatility</dt><dd>" + pct(jget(r, "ATM_Implied_Volatility"), 0) +
                "</dd>\n<dt>Implied move</dt><dd>" + move_text + "</dd>\n</dl>" + note)
    return ("<dl class=\"osa-kv\">\n<dt>Options bias</dt><dd>" + badge(bias, bias_class(bias)) + "</dd>\n<dt>Confirmation</dt><dd>" +
            eget(r, "Options_Confirmation") + "</dd>\n<dt>Put / call volume ratio</dt><dd>" + money(jget(r, "Put_Call_Volume_Ratio")) +
            "</dd>\n<dt>Put / call open interest</dt><dd>" + money(jget(r, "Put_Call_OI_Ratio")) + "</dd>\n<dt>Call volume / open interest</dt><dd>" +
            whole(jget(r, "Call_Volume")) + " / " + whole(jget(r, "Call_Open_Interest")) + "</dd>\n<dt>Put volume / open interest</dt><dd>" +
            whole(jget(r, "Put_Volume")) + " / " + whole(jget(r, "Put_Open_Interest")) + "</dd>\n<dt>Unusual call / put volume</dt><dd>" +
            whole(jget(r, "Unusual_Call_Volume")) + " / " + whole(jget(r, "Unusual_Put_Volume")) + "</dd>\n<dt>ATM implied volatility</dt><dd>" +
            pct(jget(r, "ATM_Implied_Volatility"), 0) + "</dd>\n<dt>Implied move</dt><dd>" + move_text + "</dd>\n</dl>" + note)


def vendor_check(c):
    """A221 public: a check that names short % of float, days to cover or open interest is left out"""
    l = lower(c)
    return "float" in l or "days to cover" in l or "open interest" in l


def checks_list(txt, pub=False):
    t = "" if txt is None else py_str(txt)   # str(text or ''): NaN is 'nan'
    items = [p for p in t.split("; ") if p]
    if not items:
        return "<p class=\"osa-muted\">No checks passed.</p>"
    out = "<ul class=\"osa-checks\">"
    for c in items:
        if not pcsv.public_banned(c) and not (pub and vendor_check(c)):
            out += "<li>" + esc(c) + "</li>"
    return out + "</ul>"


def gamma_card(r, pub=False):
    risk = _known(r, "Gamma_Squeeze_Risk")
    if risk == "Unavailable":
        return "<p class=\"osa-muted\">No option chain available, so gamma squeeze risk cannot be measured.</p>"
    return ("<dl class=\"osa-kv\">\n<dt>Gamma squeeze risk</dt><dd>" + badge(risk, risk_class(risk)) + "</dd>\n<dt>Score</dt><dd>" +
            meter(jget(r, "Gamma_Squeeze_Score"), 5, "Gamma squeeze score") + "</dd>\n<dt>Call wall</dt><dd>" + money(jget(r, "Call_Wall")) + " " +
            pct_from(jget(r, "Call_Wall"), jget(r, "Close")) + "</dd>\n<dt>Put wall</dt><dd>" + money(jget(r, "Put_Wall")) + " " +
            pct_from(jget(r, "Put_Wall"), jget(r, "Close")) + "</dd>\n<dt>Gamma concentration</dt><dd>" + eget(r, "Gamma_Concentration") + " (" +
            pct(jget(r, "Call_Gamma_Share"), 0) + " calls)</dd>\n<dt>Net gamma exposure</dt><dd>$" + whole(jget(r, "Net_GEX")) +
            " per 1% move</dd>\n</dl>" + checks_list(jget(r, "Gamma_Checks_Passed"), pub))


def short_card(r, pub=False):
    risk = _known(r, "Short_Squeeze_Risk")
    if risk == "Unavailable":
        return "<p class=\"osa-muted\">No short interest data available for this ticker.</p>"
    change = num(jget(r, "Short_Interest_Change"))
    change_text = ("&ndash;" if change is None else
                   "<span class=\"" + ("osa-up" if change > 0 else "osa-down") + "\">" + pctf(change, 1, True) + "</span>")
    conf = py_str(r["Short_Confirmation"]) if _has(r, "Short_Confirmation") else "Neutral"
    conf_cls = (("osa-buy" if sget(r, "Trend") == "Bullish" else "osa-sell") if conf == "Confirms" else
                "osa-warn" if conf == "Conflicts" else "")
    date = _text_or_dash(r, "Short_Interest_Date")
    if pub:   # A221: no short % of float, no days to cover on the public page
        return ("<dl class=\"osa-kv\">\n<dt>Short squeeze risk</dt><dd>" + badge(risk, risk_class(risk)) + "</dd>\n<dt>Score</dt><dd>" +
                meter(jget(r, "Short_Squeeze_Score"), 6, "Short squeeze score") + "</dd>\n<dt>Change vs prior month</dt><dd>" + change_text +
                "</dd>\n<dt>Pattern</dt><dd>" + eget(r, "Short_Interest_Pattern") + "</dd>\n<dt>Trend confirmation</dt><dd>" + badge(conf, conf_cls) +
                "</dd>\n<dt>Volume vs 20 bar average</dt><dd>" + money(jget(r, "Volume_Ratio_20")) + "x</dd>\n<dt>Reported</dt><dd>" + date +
                "</dd>\n</dl>" + checks_list(jget(r, "Short_Checks_Passed"), True))
    return ("<dl class=\"osa-kv\">\n<dt>Short squeeze risk</dt><dd>" + badge(risk, risk_class(risk)) + "</dd>\n<dt>Score</dt><dd>" +
            meter(jget(r, "Short_Squeeze_Score"), 6, "Short squeeze score") + "</dd>\n<dt>Short % of float</dt><dd>" +
            pct(jget(r, "Short_Percent_Of_Float")) + "</dd>\n<dt>Days to cover</dt><dd>" + money(jget(r, "Days_To_Cover")) +
            "</dd>\n<dt>Change vs prior month</dt><dd>" + change_text + "</dd>\n<dt>Pattern</dt><dd>" + eget(r, "Short_Interest_Pattern") +
            "</dd>\n<dt>Trend confirmation</dt><dd>" + badge(conf, conf_cls) + "</dd>\n<dt>Volume vs 20 bar average</dt><dd>" +
            money(jget(r, "Volume_Ratio_20")) + "x</dd>\n<dt>Reported</dt><dd>" + date + "</dd>\n</dl>" + checks_list(jget(r, "Short_Checks_Passed")))


def _ll_text(v):
    """std::to_string(static_cast<long long>(double)) (x86: the minimum for NaN or out of range)"""
    x = float(v)
    if not math.isfinite(x) or not (-9.223372036854776e18 <= x < 9.223372036854776e18):
        return str(LL_MIN)
    return str(int(x))


def catalysts_card(cat, r):
    """the catalysts frame (Number, Timestamp 'YYYY-MM-DD HH:MM:SS', Type, Tags, Detail, Source, URL)"""
    rows = [c for c in cat.rows if not lower(py_str(jget(c, "Type"))).startswith("news")]
    if not cat.rows or not rows:
        return "<p class=\"osa-muted\">No recent catalysts found.</p>"
    items = ""
    for c in list(reversed(rows))[:25]:
        stamp = py_str(jget(c, "Timestamp"))[:16]
        typ = py_str(jget(c, "Type"))
        type_cls = "osa-warn" if typ == "Analyst" else "osa-sell" if typ == "Earnings (upcoming)" else ""
        detail = esc(py_str(jget(c, "Detail")))
        u = jget(c, "URL")
        url = "" if missing(u) else py_str(u)
        if url.startswith("https://") or url.startswith("http://"):
            detail = "<a href=\"" + esc(url) + "\" rel=\"noopener noreferrer\" target=\"_blank\">" + detail + "</a>"
        tags = jget(c, "Tags")
        number = jget(c, "Number")
        nt = _ll_text(number) if isinstance(number, (int, float)) and not isinstance(number, bool) else py_str(number)
        items += ("<li><span class='osa-n'>#" + nt + "</span><time>" + stamp + "</time><div>" + badge(typ, type_cls) + " " + detail +
                  "<div class='osa-src'>" + ("nan" if missing(tags) else esc(py_str(tags))) + "</div></div></li>")
    warn = ""
    if truthy_s(r, "Earnings_In_Window"):
        warn = ("<p class='osa-note'>Earnings on " + eget(r, "Next_Earnings") +
                " fall inside the projected trend window, so the projection is less reliable across the report.</p>")
    return "<ul class='osa-catalysts'>" + items + "</ul>" + warn


def summary_rows(f):
    """report_summary.summary_rows"""
    out = []
    for r in f.rows:
        o = {c: jget(r, c) for c in PAGE_COLUMNS if f.has(c)}
        out.append(clean_for_json(o))
    return out


def public_vendor_check(check):
    """A221 / A224: a check text that names short % of float, days to cover or open interest (the vendor's numbers)"""
    return vendor_check(check)


class Reading:
    """indicators.latest_readings: one row per indicator at the last bar"""

    def __init__(self, indicator, value, meaning, vote):
        self.indicator, self.value, self.meaning, self.vote = indicator, value, meaning, vote

    def __eq__(self, o):
        return isinstance(o, Reading) and (self.indicator, self.value, self.meaning, self.vote) == (o.indicator, o.value, o.meaning, o.vote)

    def __repr__(self):
        return "Reading(%r, %r, %r, %r)" % (self.indicator, self.value, self.meaning, self.vote)


def latest_readings(b, a):
    L = b.size() - 1

    def label(v):
        return "Bullish" if v == 1 else "Bearish" if v == -1 else "Neutral"

    out = [Reading("Parabolic SAR", one(a.psar[L]), "below price" if a.sar_trend[L] == 1 else "above price", label(a.vote_sar[L])),
           Reading("MACD (12, 26, 9)", pair2(a.macd[L], a.macd_signal[L]), "MACD / signal", label(a.vote_macd[L])),
           Reading("SMA 50 / SMA 200", pair2(a.sma50[L], a.sma200[L]), "golden / death cross state", label(a.vote_sma[L])),
           Reading("EMA 9 / EMA 20", pair2(a.ema9[L], a.ema20[L]), "short term momentum", label(a.vote_ema[L])),
           Reading("VWAP", one(a.vwap[L]), "close vs VWAP", label(a.vote_vwap[L])),
           Reading("RSI 14", one(a.rsi[L]), "above / below 50", label(a.vote_rsi[L])),
           Reading("+DI / -DI", pair2(a.plus_di[L], a.minus_di[L]), "directional movement", label(a.vote_di[L]))]
    adx = a.adx[L]
    out.append(Reading("ADX 14", one(adx), "trend strength", "Trending" if (adx == adx and adx >= 20) else "Weak"))
    return out


def crumbs(items):
    """the breadcrumb: (text, href or "") pairs after the site's link"""
    out = "<nav class=\"osa-crumbs\" aria-label=\"Breadcrumb\"><a href=\"" + text.SITE_URL + "\">" + text.SITE_NAME + "</a>"
    for t, href in items:
        out += "<span aria-hidden=\"true\">/</span>"
        out += "<span>" + esc(t) + "</span>" if not href else "<a href=\"" + esc(href) + "\">" + esc(t) + "</a>"
    return out + "</nav>"


def standalone_page(title, frag, css_href, description):
    """htmlkit.standalone_page: the fragment in a page of its own"""
    T = text
    return ("<!doctype html>\n<html lang=\"en\">\n<head>\n<meta charset=\"utf-8\">\n"
            "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">\n<meta name=\"description\" content=\"" +
            esc(description) + "\">\n<meta name=\"robots\" content=\"noindex\">\n<meta name=\"author\" content=\"" + T.VENDOR + "\">\n"
            "<meta name=\"generator\" content=\"" + T.PRODUCT + "\">\n<link rel=\"icon\" href=\"" + T.ICON +
            "\">\n<link rel=\"stylesheet\" href=\"" + esc(css_href) + "\">\n<title>" + esc(title) + " | " + T.PRODUCT +
            "</title>\n</head>\n<body class=\"osa-standalone\" data-osa-theme=\"auto\">\n" + frag + "</body>\n</html>\n")


def json_for_script(data):
    """json.dumps(data, ensure_ascii=False) with <, > and & escaped (htmlkit.json_for_script); NaN raises ValueError"""
    t = json.dumps(data, ensure_ascii=False, allow_nan=False)
    return t.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")


def stylesheet_text():
    """osa_trend.css"""
    return text.stylesheet_text()


def css_file_name():
    """"osa_trend.css" """
    return text.CSS_FILE


def summary_title():
    return text.SUMMARY_TITLE


def summary_description():
    return text.SUMMARY_DESCRIPTION


def render_ticker_page(r, readings, cat, trend_png, gamma_png, public_copy=False):
    """the ticker report fragment (the include file); a chart file name "" = no chart.
    public_copy (A221): <SYM>_public.inc.html, the copy the public site gets: no vendor raw number (no short % of float,
    no days to cover, no call / put open interest or its ratio, no check that names them) and gamma_png is the
    derived-only chart (<SYM>_gamma_public_<stamp>.<ext>). False: old_osa's fragment, byte for byte."""
    symbol = py_str(jget(r, "Ticker"))
    action = sget(r, "Final_Action")
    notes = ""
    for k in ("Options_Note", "Squeeze_Note"):
        if truthy_s(r, k):
            notes += ("" if not notes else "; ") + py_str(r[k])
    sc = num(jget(r, "Bullish_Score"))
    score = sc if sc else 0.0
    trend, bias, gr, sr = sget(r, "Trend"), sget(r, "Options_Bias"), sget(r, "Gamma_Squeeze_Risk"), sget(r, "Short_Squeeze_Risk")
    tech = ("None" if r["Technical_Action"] is None else py_str(r["Technical_Action"])) if _has(r, "Technical_Action") else "None"
    hero = ("<section class=\"osa-hero\">\n<div>\n<h1>" + esc(symbol) + "</h1>\n<div class=\"osa-price\">" + money(jget(r, "Close")) +
            "<small>close as of " + eget(r, "As_Of") + "</small></div>\n<div class=\"osa-badges\">" + badge(action, action_class(action), True) +
            "\n" + badge(trend + " trend", trend_class(trend)) + "\n" + badge("Options " + lower(bias), bias_class(bias)) + "\n" +
            badge("Gamma squeeze " + lower(gr), risk_class(gr)) + "\n" + badge("Short squeeze " + lower(sr), risk_class(sr)) +
            "</div>\n"
            "<p class=\"osa-why\"><b>Why:</b> " +
            eget(r, "Reason") + ("" if not notes else ". " + esc(notes)) + ".\n" + ("Technical action was " + esc(tech) + "." if tech != action else "") +
            "</p>\n</div>\n<div class=\"osa-hero-side\">\n"
            "<div class=\"osa-ring\" style=\"--p:" + fixed(score, 0) + "\" title=\"Bullish score: 0 = most bearish, 100 = most bullish\">\n<div><b>" +
            fixed(score, 0) + "</b><span>bullish<br>score</span></div></div>\n<span class=\"osa-muted\">Generated " + eget(r, "Generated") +
            "</span>\n</div></section>")
    charts = ""
    if trend_png:
        charts += ("<figure class='osa-card osa-wide'><h2>Trend, indicators and forecast</h2><a href='" + esc(trend_png) + "'><img src='" +
                   esc(trend_png) + "' loading='lazy' alt='" + esc(symbol) +
                   " price chart with SAR, VWAP, SMA 50, SMA 200, EMA 9, EMA 20, MACD, RSI, ADX and the forecast'></a>"
                   "<figcaption>SAR green below price and red above, VWAP yellow, SMA 200 black, SMA 50 blue, EMA 9 gray, EMA 20 light purple. "
                   "Shaded zone on the right is the forecast. Tap the chart for full size.</figcaption></figure>")
    if gamma_png and public_copy:   # A221: the derived-only chart
        charts += ("<figure class='osa-card osa-wide'><h2>Options positioning</h2><a href='" + esc(gamma_png) + "'><img src='" + esc(gamma_png) +
                   "' loading='lazy' alt='" + esc(symbol) +
                   " net gamma exposure by strike'></a><figcaption>Net gamma exposure by strike, with the call wall and put wall.</figcaption></figure>")
    elif gamma_png:
        charts += ("<figure class='osa-card osa-wide'><h2>Options positioning</h2><a href='" + esc(gamma_png) + "'><img src='" + esc(gamma_png) +
                   "' loading='lazy' alt='" + esc(symbol) +
                   " open interest and gamma exposure by strike'></a><figcaption>Call and put open interest and net gamma "
                   "exposure by strike, with the call wall and put wall.</figcaption></figure>")
    body = (crumbs([("All stocks", "../" + SUMMARY_DIR_NAME + "/" + SUMMARY_HTML), (symbol, "")]) + "\n" + hero +
            "\n<div class=\"osa-grid\">\n<section class=\"osa-card\"><h2>Price targets</h2>" + targets_table(r) +
            "</section>\n"
            "<section class=\"osa-card\"><h2>How long the trend may last</h2>" + projection(r) +
            "</section>\n"
            "<section class=\"osa-card\"><h2>Technical indicators</h2>" + indicators_card(readings, r) +
            "</section>\n"
            "<section class=\"osa-card\"><h2>Options call / put volume</h2>" + options_card(r, public_copy) +
            "</section>\n"
            "<section class=\"osa-card\"><h2>Gamma squeeze</h2>" + gamma_card(r, public_copy) +
            "</section>\n"
            "<section class=\"osa-card\"><h2>Short interest and short squeeze</h2>" + short_card(r, public_copy) +
            "</section>\n"
            "<section class=\"osa-card osa-wide\"><h2>Recent catalysts</h2>" + catalysts_card(cat, r) + "</section>\n" + charts + "\n</div>")
    return fragment("ticker", body)


def ticker_title(r):
    return py_str(jget(r, "Ticker")) + " technical analysis - " + sget(r, "Final_Action")


def ticker_description(r):
    return py_str(jget(r, "Ticker")) + ": " + sget(r, "Final_Action") + ", " + sget(r, "Trend", "None") + " trend, price targets and squeeze checks"


class TablePage:
    """report_summary.render_table_page's page: A431 a watch list's page is the same table, with its tickers
    ("data.tickers"), its links' base, its kind and a note"""

    def __init__(self, ticker_base="../", kind="summary", extra_html="", tickers=None):
        self.ticker_base, self.kind, self.extra_html, self.tickers = ticker_base, kind, extra_html, tickers


def render_table_page(summary, generated, heading, crumbs_html, page=None):
    """report_summary.render_table_page (the all-stocks summary: kind "summary", the ticker links under "../")"""
    page = page if page is not None else TablePage()
    data = {"generated": generated, "rows": summary_rows(summary)}
    if page.tickers is not None:
        data["tickers"] = list(page.tickers)
    body = (crumbs_html + "\n<div id=\"osa-summary\">\n<h1>" + esc(heading) +
            "</h1>\n"
            "<p class=\"osa-sub\">Most bullish first. Click any column heading to sort by it, click again to reverse.\n"
            "Updated <span id=\"osa-generated\">" + esc(generated) +
            "</span> &middot; <span class=\"osa-live\" id=\"osa-live\"></span></p>\n"
            "<div class=\"osa-stats\" id=\"osa-stats\"></div>\n<div class=\"osa-toolbar\">\n"
            "<input id=\"osa-q\" type=\"search\" placeholder=\"Search ticker, action, catalyst...\" aria-label=\"Search\">\n"
            "<select id=\"osa-trend\" aria-label=\"Trend\"><option value=\"\">All trends</option><option>Bullish</option>\n"
            "<option>Sideways</option><option>Bearish</option></select>\n"
            "<select id=\"osa-action\" aria-label=\"Action\"><option value=\"\">All actions</option><option>BUY</option><option>HOLD</option>\n"
            "<option>SELL</option><option>SHORT SELL</option></select>\n<span class=\"osa-muted\" id=\"osa-count\"></span>\n</div>\n"
            "<div class=\"osa-table-wrap\"><table class=\"osa-sum\" id=\"osa-sum\" data-osa-base=\"" + esc(page.ticker_base) +
            "\"><thead><tr></tr></thead><tbody></tbody></table></div>\n" + page.extra_html +
            "<p class=\"osa-note\">Bullish score (0-100) combines the seven indicator votes, the confirmed trend, options call / put\n"
            "volume, gamma and short squeeze scores and the short interest pattern. Action is after options and squeeze\n"
            "confirmation. Buy targets are where to buy on a pull back or down trend, sell targets where to take profit on an\n"
            "up trend. Open a ticker for its full report and charts.</p>\n</div>\n"
            "<script type=\"application/json\" id=\"osa-summary-data\">" + json_for_script(data) +
            "</script>\n"
            "<script>" + text.SUMMARY_SCRIPT + "</script>")
    return fragment(page.kind, body)


# ---- A431: tam_watchlist.h
class ListPage:
    """a watch list's page: its name, its tickers, its report <profile>/reports/<list>.html"""

    def __init__(self, name, tickers, report):
        self.name, self.tickers, self.report = name, list(tickers), report


def _path_parts(p):
    """std::filesystem's elements: the root "/" first, empty elements (a doubled "/") dropped"""
    p = str(p)
    head = ["/"] if p.startswith("/") else []
    return head + [x for x in p.split("/") if x]


def relative_to(target, start):
    """path::lexically_relative(start).generic_string()"""
    t, b = _path_parts(target), _path_parts(start)
    if (t[:1] == ["/"]) != (b[:1] == ["/"]):
        return ""
    i = 0
    while i < len(t) and i < len(b) and t[i] == b[i]:
        i += 1
    if i == len(t) and i == len(b):
        return "."
    n = 0
    for x in b[i:]:
        if x == "..":
            n -= 1
        elif x not in (".", ""):
            n += 1
    if n < 0:
        return ""
    if n == 0 and i == len(t):
        return "."
    return "/".join([".."] * n + t[i:])


_SAFE = frozenset(b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_.-~/")


def url_quote(s):
    """urllib.parse.quote"""
    return "".join(chr(c) if c in _SAFE else "%%%02X" % c for c in s.encode("utf-8", "surrogateescape"))


def action_class_of(a):
    return action_class(a)


def trend_class_of(t):
    return trend_class(t)


def cell_text(v):
    if missing(v):
        return ""
    s = py_str(v)
    return "" if s in ("nan", "NaT") else s


def rows_of(summary, tickers):
    """the rows of these tickers, the most bullish first (no score last), then by ticker"""
    want = set(tickers)
    rows = [dict(r) for r in summary.rows if cell_text(jget(r, "Ticker")) in want]

    def key(r):
        x = num(jget(r, "Bullish_Score"))
        t = cell_text(jget(r, "Ticker")).encode("utf-8", "surrogateescape")
        return (0, -x, t) if x is not None else (1, 0.0, t)

    rows.sort(key=key)
    return Frame(summary.cols, summary.kind, rows)


def without_report(rows, tickers):
    have = {cell_text(jget(r, "Ticker")) for r in rows.rows}
    return [t for t in tickers if t not in have]


def no_report_note(none, of):
    return "<p class=\"osa-note\">No report yet for " + str(len(none)) + " of " + str(of) + " tickers: " + esc(", ".join(none))


INDEX_COLUMNS = (   # (key, label, money; else a date)
    ("Close", "Close", True),
    ("Buy_Target_1", "Buy 1", True),
    ("Buy_Target_2", "Buy 2", True),
    ("Sell_Target_1", "Sell 1", True),
    ("Sell_Target_2", "Sell 2", True),
    ("Stop", "Stop", True),
    ("Expected_End", "Trend end", False),
    ("Projected_Price_At_End", "Price at end", True),
    ("Next_Earnings", "Earnings", False),
    ("As_Of", "As of", False))


def heading_cell(label, number):
    return ("<th" + (" class=\"osa-num\"" if number else "") + " data-sort=\"" + ("num" if number else "text") +
            "\" aria-sort=\"none\"><button type=\"button\">" + esc(label) + "</button></th>")


def date_text(v):
    """the day, with the time when it is not midnight; "" none"""
    t = cell_text(v)[:16]
    return t[:10] if len(t) == 16 and t[11:16] == "00:00" else t


def badge_cell(txt, cls, order):
    return "<td data-v=\"" + ("" if not txt else str(order)) + "\">" + ("&ndash;" if not txt else badge(txt, cls)) + "</td>"


_ACTIONS = ("BUY", "HOLD", "SELL", "SHORT SELL")


def list_section(summary, lst, report_href, ticker_base):
    rows = rows_of(summary, lst.tickers)
    none = without_report(rows, lst.tickers)
    count = {}
    body = ""
    for r in rows.rows:
        tick, action, trend = cell_text(jget(r, "Ticker")), cell_text(jget(r, "Final_Action")), cell_text(jget(r, "Trend"))
        report = cell_text(jget(r, "Report"))
        if not report:
            report = tick + "/" + tick + ".html"
        count[action] = count.get(action, 0) + 1
        body += "<tr><td class=\"osa-tick\"><a href=\"" + esc(ticker_base + url_quote(report)) + "\">" + esc(tick) + "</a></td>"
        body += badge_cell(action, action_class_of(action), _ACTIONS.index(action) if action in _ACTIONS else 9)
        body += badge_cell(trend, trend_class_of(trend),
                           0 if trend == "Bullish" else 1 if trend in ("Neutral", "Sideways") else 2 if trend == "Bearish" else 9)
        for key, _label, is_money in INDEX_COLUMNS:
            v = jget(r, key)
            if is_money:
                x = num(v)
                body += "<td class=\"osa-num\" data-v=\"" + (py_repr(x) if x is not None else "") + "\">" + money(v) + "</td>"
            else:
                d = esc(date_text(v))
                body += "<td data-v=\"" + d + "\">" + ("&ndash;" if not d else d) + "</td>"
        body += "</tr>"
    badges = "".join(badge(str(count[a]) + " " + a, action_class_of(a)) for a in _ACTIONS if a in count)
    head = "".join(heading_cell(label, m) for _k, label, m in INDEX_COLUMNS)
    table = ""
    if body:
        table = ("<table class=\"osa-wl-table\"><thead><tr>" + heading_cell("Ticker", False) + heading_cell("Action", False) +
                 heading_cell("Trend", False) + head + "</tr></thead><tbody>" + body + "</tbody></table>")
    return ("<details class=\"osa-wl\"><summary><span class=\"osa-wl-name\">" + esc(lst.name) + "</span><span class=\"osa-wl-count\">" +
            str(len(lst.tickers)) + " tickers</span><span class=\"osa-wl-badges\">" + badges + "</span><a class=\"osa-wl-link\" href=\"" +
            esc(report_href) + "\">Full report</a></summary>\n<div class=\"osa-wl-body\">" + table +
            ("" if not none else no_report_note(none, len(lst.tickers)) + ".</p>") + "</div></details>")


def render_watchlist(summary, lst, all_stocks, profile, generated):
    """A431: a watch list's page (the summary table of its tickers). all_stocks: <root>/all_stocks; lst.report: the
    page's path (the links are relative to its folder)"""
    d = os.path.dirname(str(lst.report))
    rows = rows_of(summary, lst.tickers)
    for i, r in enumerate(rows.rows):
        r["Rank"] = i + 1
    if not rows.has("Rank"):
        rows.cols.append("Rank")
        rows.kind.append(INT)
    none = without_report(rows, lst.tickers)
    p = TablePage(ticker_base=relative_to(all_stocks, d) + "/", kind="watchlist", tickers=lst.tickers)
    if none:
        p.extra_html = no_report_note(none, len(lst.tickers)) + ". Check the ticker symbols and the analyzer log.</p>\n"
    return render_table_page(rows, generated, lst.name,
                             crumbs([("All stocks", relative_to(os.path.join(str(all_stocks), "summary_reports", "all_stocks_summary.html"), d)),
                                     (profile + " watch lists", "index.html"),
                                     (lst.name, "")]),
                             p)


def render_index(summary, profile, lists, all_stocks, out_dir, generated, run_info):
    """A431: a user's index of every watch list (a section each, with its targets)"""
    lists = sorted(lists, key=lambda l: lower(l.name).encode("utf-8", "surrogateescape"))
    sections, unique = [], set()
    for l in lists:
        sections.append(list_section(summary, l, relative_to(l.report, out_dir), relative_to(all_stocks, out_dir) + "/"))
        unique.update(l.tickers)
    body = (crumbs([("All stocks", relative_to(os.path.join(str(all_stocks), "summary_reports", "all_stocks_summary.html"), out_dir)),
                    (profile + " watch lists", "")]) +
            "\n<div id=\"osa-wl-index\">\n<h1>" + esc(profile) + " watch lists</h1>\n<p class=\"osa-sub\">" + str(len(lists)) + " watch lists, " +
            str(len(unique)) + " tickers. Open a watch list for its buy and sell targets,\nmost bullish first;\n"
            "click a column heading to sort by it. Updated " + esc(generated) + ".</p>\n" +
            ("" if not run_info else "<p class=\"osa-runinfo\">" + esc(run_info) + "</p>") +
            "<div class=\"osa-wl-tools\" hidden><button type=\"button\" data-osa-wl=\"open\">Expand all</button>\n"
            "<button type=\"button\" data-osa-wl=\"close\">Collapse all</button></div>\n" + "\n".join(sections) +
            "\n<p class=\"osa-note\">Buy targets are where to buy on a pull back or down trend, sell targets where to take profit on an\n"
            "up trend. Trend end is the projected end of the current trend and Price at end the projected price then.</p>\n</div>\n"
            "<script>" + text.INDEX_SCRIPT + "</script>")
    return fragment("index", body)


def _is_public_path(p):
    from .analysis import is_public   # tam_analysis.h is_public_path
    return is_public(p)


def write_page(path, txt, log=None):
    """storage.public_text through hold_data's public_text (<article> as <div>), then an atomic write; a banned word
    left in a public page is logged as a WARNING, as old_osa does. False: not written"""
    path = str(path)
    ext = lower(os.path.splitext(path)[1])
    if ext in (".html", ".htm") and _is_public_path(path):
        txt, warning = public_text(txt, path)
        if warning and log:
            log("WARNING", warning)
    return write_file(path, txt)
