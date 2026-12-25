# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The TAM report pages (osa.data.tamreport render, text, watchlist; the engine's tam_render, tam_text, tam_watchlist
and its test cpp/tests/test_tam_pages.cpp, CHANGELOG A218, A221, A224, A431). The engine's own test compares against
pages of real tickers that the public tree does not ship; here the same properties are checked on invented tickers
(QZT*): the page text against tam_text.h itself, the cards, the escaping, the links, the public copy (no vendor raw
number), the include fragment vs the stand-alone page, the summary and watch list pages and their data."""
import json
import math
import os
import re
import unittest

from osa.data.tamreport import render as R
from osa.data.tamreport import text as T
from osa.data.tamreport.frame import FLT, INT, OBJ, Frame
from osa.data.tamreport.watchlist import WatchListFile, read_watchlists, write_watchlist_pages

from .scen import REPO, scratch

TEXT_H = os.path.join(REPO, "osa_prod/cpp/src/data/tamreport/tam_text.h")
GENERATED = "2026-12-18 20:30:21"
NAN = float("nan")


def put(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(text)


def read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def row(**kw):
    """a full summary row of an invented ticker (the columns analyze_ticker gives the page)"""
    r = {
        "Ticker": "QZTA", "Final_Action": "BUY", "Technical_Action": "HOLD", "Trend": "Bullish", "Close": 1234.5,
        "As_Of": "2026-12-18 00:00:00", "Generated": GENERATED, "Bullish_Score": 71.6, "Score": 3,
        "Reason": "Up trend <confirmed> & \"strong\"", "Options_Note": "calls lead", "Squeeze_Note": "",
        "Options_Bias": "Bullish", "Gamma_Squeeze_Risk": "Moderate", "Short_Squeeze_Risk": "High",
        "Sell_Target_1": 1300.0, "Sell_Target_2": 1350.25, "Sell_Target_3": NAN, "Buy_Target_1": 1200.0, "Buy_Target_2": 1150.0,
        "Buy_Target_3": None, "Stop": 1100.0, "Squeeze_Target_1": 1500.0, "Squeeze_Target_2": NAN, "Projected_Price_At_End": 1280.0,
        "Expected_End": "2027-01-05 00:00:00", "Expected_Remaining_Bars": 11.0, "ADX_Change_5_Bars": 1.5, "Trend_Age_Bars": 9,
        "Horizon_Bars": 5, "Prob_Continue": 0.62, "Past_Runs": 14, "Comparable_Runs": 8, "Median_Run_Bars": 12.0,
        "Confidence": "Medium", "ADX_14": 27.456, "RSI_14": 58.2,
        "Options_Confirmation": "Confirms", "Put_Call_Volume_Ratio": 0.55, "Put_Call_OI_Ratio": 0.8, "Call_Volume": 12000,
        "Call_Open_Interest": 45000, "Put_Volume": 6600, "Put_Open_Interest": 36000, "Unusual_Call_Volume": 3,
        "Unusual_Put_Volume": 1, "ATM_Implied_Volatility": 0.4567, "Implied_Move": 40.0, "Implied_Move_Expiration": "2026-12-26",
        "Gamma_Squeeze_Score": 3, "Call_Wall": 1300.0, "Put_Wall": 1200.0, "Gamma_Concentration": "Call heavy",
        "Call_Gamma_Share": 0.71, "Net_GEX": 1234567.8,
        "Gamma_Checks_Passed": "Price near the call wall; Call open interest above puts; Calls lead news flow",
        "Short_Squeeze_Score": 5, "Short_Percent_Of_Float": 0.234, "Days_To_Cover": 6.5, "Short_Interest_Change": 0.12,
        "Short_Interest_Pattern": "Rising", "Short_Confirmation": "Confirms", "Volume_Ratio_20": 1.8,
        "Short_Interest_Date": "2026-12-01",
        "Short_Checks_Passed": "Short % of float >= 20%; Days to cover >= 5; Short interest rising",
        "Earnings_In_Window": True, "Next_Earnings": "2026-12-30",
    }
    r.update(kw)
    return r


def catalysts(n=3):
    rows = []
    for i in range(1, n + 1):
        rows.append({"Number": i, "Timestamp": "2026-12-%02d 09:30:00" % (i % 28 + 1), "Type": "Analyst" if i % 2 else "Filing",
                     "Tags": "Upgrade", "Detail": "Item %d <b>" % i, "Source": "x", "URL": "https://example.invalid/%d?a=1&b=2" % i})
    return Frame(["Number", "Timestamp", "Type", "Tags", "Detail", "Source", "URL"], [INT, OBJ, OBJ, OBJ, OBJ, OBJ, OBJ], rows)


class _A:
    pass


class _B:
    def __init__(self, n):
        self.n = n

    def size(self):
        return self.n


def readings():
    a = _A()
    a.psar, a.sar_trend, a.vote_sar = [0, 10.5], [0, 1], [0, 1]
    a.macd, a.macd_signal, a.vote_macd = [0, 0.25], [0, 0.125], [0, 1]
    a.sma50, a.sma200, a.vote_sma = [0, 11.0], [0, NAN], [0, 0]
    a.ema9, a.ema20, a.vote_ema = [0, 10.0], [0, 10.5], [0, -1]
    a.vwap, a.vote_vwap = [0, 10.2], [0, 1]
    a.rsi, a.vote_rsi = [0, 45.678], [0, -1]
    a.plus_di, a.minus_di, a.vote_di = [0, 25.0], [0, 15.0], [0, 1]
    a.adx = [0, 19.99]
    return R.latest_readings(_B(2), a)


def raw_strings():
    """the page text as tam_text.h keeps it"""
    src = read(TEXT_H)
    out = {m.group(1): m.group(2) for m in re.finditer(r'static const char \*([A-Z_]+) = R"OSA\((.*?)\)OSA";', src, re.S)}
    m = re.search(r"static const char \*STYLESHEET_PARTS\[\] = \{(.*?)nullptr\};", src, re.S)
    out["STYLESHEET"] = "".join(re.findall(r'R"OSA\((.*?)\)OSA"', m.group(1), re.S))
    return out


class PageText(unittest.TestCase):
    def test_text_is_tam_text_h(self):
        want = raw_strings()
        for k in ("ICON", "DISCLAIMER", "SITE_URL", "SITE_NAME", "PRODUCT", "PRODUCT_LONG", "VENDOR", "CSS_FILE", "SUMMARY_SCRIPT",
                  "INDEX_SCRIPT", "SUMMARY_TITLE", "SUMMARY_DESCRIPTION"):
            self.assertEqual(getattr(T, k), want[k], k)
        self.assertEqual(R.stylesheet_text(), want["STYLESHEET"])
        self.assertIn(".osa .osa-wl-badges { display: flex;", R.stylesheet_text())   # the parts join mid rule
        self.assertEqual(R.css_file_name(), "osa_trend.css")
        self.assertEqual(R.summary_title(), "All stocks trend summary")
        self.assertEqual(R.summary_description(), "Sortable trend summary of every analyzed stock")

    def test_helpers(self):
        self.assertEqual(R.money(1234567.891), "1,234,567.89")
        self.assertEqual(R.money(NAN), "&ndash;")
        self.assertEqual(R.money("12.5"), "12.50")
        self.assertEqual(R.whole(-1234.5), "-1,234")
        self.assertEqual(R.pct(0.1234), "12.3%")
        self.assertEqual(R.pct_from(110, 100), "<span class=\"osa-up\">+10.0%</span>")
        self.assertEqual(R.pct_from(90, 100), "<span class=\"osa-down\">-10.0%</span>")
        self.assertEqual(R.pct_from(90, 0), "")
        self.assertEqual(R.meter(3, 5, "S"), "<div class=\"osa-meter\" role=\"img\" aria-label=\"S 3/5\"><div class=\"osa-meter-track\">"
                                             "<div class=\"osa-meter-fill\" style=\"width:60%\"></div></div><span>3/5</span></div>")
        self.assertIn("width:0%", R.meter(None, 5, "S"))
        self.assertIn("width:100%", R.meter(9, 5, "S"))
        self.assertEqual(R.badge("A&B", "osa-buy", True), "<span class=\"osa-badge osa-buy osa-big\">A&amp;B</span>")
        self.assertEqual(R.crumbs([("All <stocks>", "../a b.html"), ("QZT\"", "")]),
                         "<nav class=\"osa-crumbs\" aria-label=\"Breadcrumb\"><a href=\"https://ocacore.com/stocks/\">OSA</a>"
                         "<span aria-hidden=\"true\">/</span><a href=\"../a b.html\">All &lt;stocks&gt;</a>"
                         "<span aria-hidden=\"true\">/</span><span>QZT&quot;</span></nav>")
        self.assertEqual(R.json_for_script({"a": "<b>&</b>", "n": 1.5, "i": 2, "z": None, "t": True, "u": "é\n"}),
                         '{"a": "\\u003cb\\u003e\\u0026\\u003c/b\\u003e", "n": 1.5, "i": 2, "z": null, "t": true, "u": "é\\n"}')
        with self.assertRaises(ValueError):
            R.json_for_script({"x": NAN})
        self.assertEqual(R.relative_to("/r/all_stocks", "/r/profiles/u/reports"), "../../../all_stocks")
        self.assertEqual(R.relative_to("/r/a/b.html", "/r/a"), "b.html")
        self.assertEqual(R.relative_to("/r/a", "/r/a"), ".")
        self.assertEqual(R.relative_to("r/a", "/r/a"), "")
        self.assertEqual(R.url_quote("QZT.A/QZT A&b~_-.html"), "QZT.A/QZT%20A%26b~_-.html")
        self.assertEqual(R.url_quote("é"), "%C3%A9")
        self.assertEqual(R.date_text("2026-12-18 00:00:00"), "2026-12-18")
        self.assertEqual(R.date_text("2026-12-18 09:30:00"), "2026-12-18 09:30")
        self.assertEqual(R.date_text(NAN), "")
        self.assertEqual(R.date_text("NaT"), "")

    def test_vendor_check(self):   # A221 / A224
        for c in ("Short % of float >= 20%", "Days to cover >= 5", "Call open interest above puts", "FLOAT small"):
            self.assertTrue(R.public_vendor_check(c), c)
        for c in ("Price near the call wall", "Short interest rising", ""):
            self.assertFalse(R.public_vendor_check(c), c)

    def test_latest_readings(self):
        rs = readings()
        self.assertEqual([x.indicator for x in rs], ["Parabolic SAR", "MACD (12, 26, 9)", "SMA 50 / SMA 200", "EMA 9 / EMA 20", "VWAP", "RSI 14",
                                                     "+DI / -DI", "ADX 14"])
        self.assertEqual(rs[0], R.Reading("Parabolic SAR", "10.50", "below price", "Bullish"))
        self.assertEqual(rs[1].value, "0.25 / 0.12")    # %.2f of 0.125: the C rounding
        self.assertEqual(rs[2].value, "11.00 / -")
        self.assertEqual(rs[2].vote, "Neutral")
        self.assertEqual(rs[3].vote, "Bearish")
        self.assertEqual(rs[5].value, "45.68")
        self.assertEqual(rs[7], R.Reading("ADX 14", "19.99", "trend strength", "Weak"))


class TickerPage(unittest.TestCase):
    def setUp(self):
        self.r = row()
        self.full = R.render_ticker_page(self.r, readings(), catalysts(), "QZTA_trend_20261218_203021.png", "QZTA_gamma_20261218_203021.png")
        self.pub = R.render_ticker_page(self.r, readings(), catalysts(), "QZTA_trend_20261218_203021.png",
                                        "QZTA_gamma_public_20261218_203021.png", public_copy=True)

    def test_fragment_shell(self):
        head = ("<!-- OSA TAM report (ticker), Datareel Software Development. Include file: style with osa_trend.css; see "
                "https://ocacore.com/stocks/ -->\n<div class=\"osa osa-ticker\">\n<nav class=\"osa-crumbs\" aria-label=\"Breadcrumb\">"
                "<a href=\"https://ocacore.com/stocks/\">OSA</a><span aria-hidden=\"true\">/</span>"
                "<a href=\"../summary_reports/all_stocks_summary.html\">All stocks</a><span aria-hidden=\"true\">/</span><span>QZTA</span></nav>\n")
        self.assertTrue(self.full.startswith(head))
        tail = ("\n</div>\n<p class=\"osa-footer\"><a href=\"https://ocacore.com/stocks/\">OSA TAM</a> (Open Stock Analysis Technical Analysis "
                "Model) by Datareel Software Development. " + R.esc(T.DISCLAIMER) + "</p>\n</div>\n")
        self.assertTrue(self.full.endswith(tail))
        for h in ("Price targets", "How long the trend may last", "Technical indicators", "Options call / put volume", "Gamma squeeze",
                  "Short interest and short squeeze", "Recent catalysts"):
            self.assertIn("<h2>" + h + "</h2>", self.full)
        self.assertEqual(R.ticker_title(self.r), "QZTA technical analysis - BUY")
        self.assertEqual(R.ticker_description(self.r), "QZTA: BUY, Bullish trend, price targets and squeeze checks")
        self.assertEqual(R.ticker_description({"Ticker": "QZTB", "Final_Action": "HOLD"}), "QZTB: HOLD, None trend, price targets and squeeze checks")

    def test_hero_and_escaping(self):
        p = self.full
        self.assertIn("<h1>QZTA</h1>\n<div class=\"osa-price\">1,234.50<small>close as of 2026-12-18 00:00:00</small></div>", p)
        self.assertIn("<span class=\"osa-badge osa-buy osa-big\">BUY</span>\n<span class=\"osa-badge osa-buy\">Bullish trend</span>\n"
                      "<span class=\"osa-badge osa-buy\">Options bullish</span>\n<span class=\"osa-badge osa-warn\">Gamma squeeze moderate</span>\n"
                      "<span class=\"osa-badge osa-sell\">Short squeeze high</span>", p)
        self.assertIn("<b>Why:</b> Up trend &lt;confirmed&gt; &amp; &quot;strong&quot;. calls lead.\nTechnical action was HOLD.</p>", p)
        self.assertIn("style=\"--p:72\"", p)
        self.assertIn("<div><b>72</b><span>bullish<br>score</span></div>", p)
        self.assertIn("Generated 2026-12-18 20:30:21", p)
        self.assertNotIn("<confirmed>", p)
        same = R.render_ticker_page(row(Technical_Action="BUY", Options_Note="", Squeeze_Note="tight", Bullish_Score=None), [], catalysts(0), "", "")
        self.assertIn("<b>Why:</b> Up trend &lt;confirmed&gt; &amp; &quot;strong&quot;. tight.\n</p>", same)
        self.assertIn("style=\"--p:0\"", same)

    def test_targets_highest_first(self):
        p = self.full
        t = p[p.index("<table class=\"osa-targets\">"):]
        t = t[:t.index("</table>")]
        names = re.findall(r"<td><span class=\"osa-badge[^\"]*\">([^<]+)</span>", t)
        self.assertEqual(names, ["Squeeze target 1", "Sell target 2", "Sell target 1", "Projected at trend end", "Buy target 1", "Buy target 2", "Stop"])
        self.assertIn("Sell target 1</span><div class=osa-small>sell into the up trend</div></td><td class=\"osa-num\">1,300.00</td>"
                      "<td class=\"osa-num\"><span class=\"osa-up\">+5.3%</span></td>", t)
        self.assertIn("Projected at trend end</span><div class=osa-small>2027-01-05 00:00:00</div>", t)
        self.assertIn("Stop</span><div class=osa-small>exit if crossed</div>", t)
        self.assertNotIn("Sell target 3", t)
        bear = R.render_ticker_page(row(Trend="Bearish"), [], catalysts(0), "", "")
        self.assertIn("buy on the down trend / cover shorts", bear)
        self.assertIn("sell the rally", bear)

    def test_projection_and_indicators(self):
        p = self.full
        self.assertIn("<dt>Running for</dt><dd>9 bars</dd>\n<dt>Expected to continue</dt><dd>11 more bars</dd>\n"
                      "<dt>Expected end</dt><dd>2027-01-05 00:00:00</dd>\n<dt>Chance of lasting 5+ more bars</dt><dd>62%</dd>", p)
        self.assertIn("<dt>ADX 14</dt><dd>27.46 (strengthening)</dd>\n</dl><p class=\"osa-note\">About 11 more bars, to around 2027-01-05 00:00:00. "
                      "Projected from this stock's own past trends of the same kind.</p>", p)
        none = R.render_ticker_page(row(Expected_Remaining_Bars=NAN, Expected_End="", ADX_Change_5_Bars=None), [], catalysts(0), "", "")
        self.assertIn("<dt>Expected to continue</dt><dd>&ndash;</dd>\n<dt>Expected end</dt><dd>-</dd>", none)
        self.assertIn("Not enough comparable past bullish runs to project (8 of 14 lasted this long). ", none)
        self.assertIn("(&ndash;)</dd>", none)
        self.assertIn("<tr><td>Parabolic SAR</td><td class='osa-num'>10.50</td><td><span class=\"osa-badge osa-buy\">Bullish</span></td></tr>", p)
        self.assertIn("<tr><td>ADX 14</td><td class='osa-num'>19.99</td><td><span class=\"osa-badge\">Weak</span></td></tr>", p)
        self.assertIn("<p class='osa-note'>Trend score +3 of 7 (sum of the indicator votes).", p)

    def test_full_copy_names_the_vendor_numbers(self):
        p = self.full
        self.assertIn("<dt>Put / call open interest</dt><dd>0.80</dd>", p)
        self.assertIn("<dt>Call volume / open interest</dt><dd>12,000 / 45,000</dd>", p)
        self.assertIn("<dt>Short % of float</dt><dd>23.4%</dd>\n<dt>Days to cover</dt><dd>6.50</dd>", p)
        self.assertIn("<li>Short % of float &gt;= 20%</li><li>Days to cover &gt;= 5</li><li>Short interest rising</li>", p)
        self.assertIn("<li>Call open interest above puts</li>", p)
        self.assertNotIn("Calls lead news flow", p)   # a banned (news) check is never shown
        self.assertIn("<dt>Implied move</dt><dd>&plusmn;40.00 (1,194.50 to 1,274.50) by 2026-12-26</dd>", p)
        self.assertIn("<dt>ATM implied volatility</dt><dd>46%</dd>", p)
        self.assertIn("<dt>Net gamma exposure</dt><dd>$1,234,568 per 1% move</dd>", p)
        self.assertIn("<dt>Call wall</dt><dd>1,300.00 <span class=\"osa-up\">+5.3%</span></dd>", p)
        self.assertIn("<dt>Trend confirmation</dt><dd><span class=\"osa-badge osa-buy\">Confirms</span>", p)
        self.assertIn("<p class=\"osa-note\">calls lead</p>", p)
        self.assertIn("src='QZTA_gamma_20261218_203021.png'", p)
        self.assertIn(" open interest and gamma exposure by strike'></a>", p)

    def test_public_copy_has_no_vendor_raw_number(self):   # A221
        p = self.pub
        for bad in ("Short % of float", "Days to cover", "open interest", "of float", "Days to cover &gt;= 5", "23.4%", "6.50", "45,000", "36,000",
                    "0.80"):
            self.assertNotIn(bad, p, bad)
        self.assertIn("<dt>Call / put volume</dt><dd>12,000 / 6,600</dd>", p)
        self.assertIn("<ul class=\"osa-checks\"><li>Short interest rising</li></ul>", p)
        self.assertIn("<ul class=\"osa-checks\"><li>Price near the call wall</li></ul>", p)
        self.assertIn("Short squeeze risk", p)
        self.assertIn("Call wall", p)
        self.assertIn("Gamma squeeze risk", p)
        self.assertIn("src='QZTA_gamma_public_20261218_203021.png'", p)
        self.assertNotIn("QZTA_gamma_20261218_203021.png", p)
        self.assertIn("QZTA net gamma exposure by strike'></a><figcaption>Net gamma exposure by strike, with the call wall and put wall.</figcaption>", p)
        self.assertNotIn("QZTA_gamma_public", self.full)
        # outside the three cards and the gamma figure the two copies are the same page
        cut = r"<section class=\"osa-card\"><h2>Options call.*?</section>\n<section class=\"osa-card osa-wide\">"
        fig = r"<figure class='osa-card osa-wide'><h2>Options positioning</h2>.*?</figure>"
        self.assertEqual(re.sub(fig, "", re.sub(cut, "", self.full, flags=re.S), flags=re.S),
                         re.sub(fig, "", re.sub(cut, "", p, flags=re.S), flags=re.S))

    def test_without_charts_and_unavailable(self):
        p = R.render_ticker_page(row(Options_Bias=None, Gamma_Squeeze_Risk="Unavailable"), readings(), catalysts(), "", "")
        self.assertNotIn("<figure", p)
        self.assertIn("<h2>Recent catalysts</h2>", p)
        self.assertIn("<p class=\"osa-muted\">No options data available for this ticker.</p>", p)
        self.assertIn("<p class=\"osa-muted\">No option chain available, so gamma squeeze risk cannot be measured.</p>", p)
        r = row()
        del r["Short_Squeeze_Risk"]
        q = R.render_ticker_page(r, [], catalysts(), "t.png", "", public_copy=True)
        self.assertIn("<p class=\"osa-muted\">No short interest data available for this ticker.</p>", q)
        self.assertEqual(q.count("<figure"), 1)
        self.assertIn("<p class=\"osa-muted\">No checks passed.</p>", R.render_ticker_page(row(Gamma_Checks_Passed=""), [], catalysts(), "", ""))

    def test_catalysts(self):
        c = catalysts(30)
        c.rows.append({"Number": 31, "Timestamp": "2026-12-18 00:00:00", "Type": "News", "Tags": "General", "Detail": "x", "Source": "", "URL": ""})
        c.rows.append({"Number": 32.0, "Timestamp": "2026-12-18 10:00:00", "Type": "Earnings (upcoming)", "Tags": NAN, "Detail": "Q4",
                       "Source": "", "URL": "javascript:alert(1)"})
        p = R.render_ticker_page(row(), [], c, "", "")
        card = p[p.index("<ul class='osa-catalysts'>"):]
        self.assertEqual(card.count("<li>"), 25)                 # the newest 25, newest first, no news rows
        self.assertTrue(card.startswith("<ul class='osa-catalysts'><li><span class='osa-n'>#32</span><time>2026-12-18 10:00</time><div>"
                                        "<span class=\"osa-badge osa-sell\">Earnings (upcoming)</span> Q4<div class='osa-src'>nan</div></div></li>"))
        self.assertNotIn("#31<", card)
        self.assertNotIn("javascript", card)
        self.assertIn("<span class=\"osa-badge osa-warn\">Analyst</span> <a href=\"https://example.invalid/29?a=1&amp;b=2\" rel=\"noopener noreferrer\" "
                      "target=\"_blank\">Item 29 &lt;b&gt;</a>", card)
        self.assertNotIn("#6<", card)
        self.assertIn("#7<", card)
        self.assertIn("<p class='osa-note'>Earnings on 2026-12-30 fall inside the projected trend window", card)
        self.assertIn("<p class=\"osa-muted\">No recent catalysts found.</p>", R.render_ticker_page(row(), [], catalysts(0), "", ""))
        only_news = Frame(c.cols, c.kind, [c.rows[30]])
        self.assertIn("No recent catalysts found.", R.render_ticker_page(row(), [], only_news, "", ""))

    def test_standalone_page(self):
        frag = self.full
        page = R.standalone_page(R.ticker_title(self.r), frag, "../css/osa_trend.css", R.ticker_description(self.r) + " <&>")
        self.assertTrue(page.startswith("<!doctype html>\n<html lang=\"en\">\n<head>\n<meta charset=\"utf-8\">\n"))
        self.assertIn("<meta name=\"description\" content=\"QZTA: BUY, Bullish trend, price targets and squeeze checks &lt;&amp;&gt;\">", page)
        self.assertIn("<meta name=\"robots\" content=\"noindex\">\n<meta name=\"author\" content=\"Datareel Software Development\">\n"
                      "<meta name=\"generator\" content=\"OSA TAM\">\n<link rel=\"icon\" href=\"" + T.ICON + "\">\n"
                      "<link rel=\"stylesheet\" href=\"../css/osa_trend.css\">\n<title>QZTA technical analysis - BUY | OSA TAM</title>\n", page)
        self.assertTrue(page.endswith("<body class=\"osa-standalone\" data-osa-theme=\"auto\">\n" + frag + "</body>\n</html>\n"))
        self.assertEqual(page.count(frag), 1)
        self.assertNotIn("<!doctype", frag)
        self.assertNotIn("<html", frag)


def summary_frame():
    cols = ["Rank", "Ticker", "Report", "Bullish_Score", "Final_Action", "Trend", "Close", "Buy_Target_1", "Buy_Target_2", "Sell_Target_1",
            "Sell_Target_2", "Stop", "Expected_End", "Projected_Price_At_End", "Next_Earnings", "As_Of", "Short_Percent_Of_Float", "Extra"]
    rows = [
        ["QZTB", "QZTB/QZTB.html", 40.0, "SELL", "Bearish", 5.5, 5.0, NAN, 6.0, 6.5, 6.2, "2027-01-04 00:00:00", 5.1, "", "2026-12-18 00:00:00", 0.1],
        ["QZTA", "QZTA/QZTA.html", 80.5, "BUY", "Bullish", 1234.5, 1200.0, 1150.0, 1300.0, 1350.0, 1100.0, "2027-01-05 00:00:00", 1280.0,
         "2026-12-30", "2026-12-18 00:00:00", 0.2],
        ["QZT.C", "", NAN, "HOLD", "Sideways", 2.0, 1.9, NAN, 2.1, NAN, NAN, "", NAN, "", "2026-12-18 09:30:00", NAN],
        ["QZTD", "QZTD/QZTD.html", 80.5, "SHORT SELL", "Bearish", 3.0, 2.5, NAN, 3.3, NAN, 3.5, "", NAN, "", "2026-12-18 00:00:00", 0.3],
    ]
    recs = []
    for i, r in enumerate(rows):
        d = {"Rank": i + 1}
        d.update(zip(cols[1:-1], r))
        d["Extra"] = "x"
        recs.append(d)
    kinds = [INT, OBJ, OBJ, FLT, OBJ, OBJ, FLT, FLT, FLT, FLT, FLT, FLT, OBJ, FLT, OBJ, OBJ, FLT, OBJ]
    return Frame(cols, kinds, recs)


def page_data(page):
    open_ = "<script type=\"application/json\" id=\"osa-summary-data\">"
    a = page.index(open_) + len(open_)
    return json.loads(page[a:page.index("</script>", a)])


class TablePages(unittest.TestCase):
    def test_summary_page(self):
        f = summary_frame()
        crumbs = R.crumbs([("All stocks", "")])
        p = R.render_table_page(f, GENERATED, R.summary_title(), crumbs)
        self.assertTrue(p.startswith("<!-- OSA TAM report (summary), "))
        self.assertIn("<div class=\"osa osa-summary\">\n" + crumbs + "\n<div id=\"osa-summary\">\n<h1>All stocks trend summary</h1>\n", p)
        self.assertIn("Updated <span id=\"osa-generated\">2026-12-18 20:30:21</span>", p)
        self.assertIn("data-osa-base=\"../\"><thead><tr></tr></thead><tbody></tbody></table></div>\n<p class=\"osa-note\">Bullish score", p)
        self.assertIn("</script>\n<script>" + T.SUMMARY_SCRIPT + "</script>\n<p class=\"osa-footer\">", p)
        d = page_data(p)
        self.assertEqual(list(d), ["generated", "rows"])
        self.assertEqual(len(d["rows"]), 4)
        r0 = d["rows"][0]
        self.assertEqual(list(r0), [c for c in R.PAGE_COLUMNS if c in f.cols])   # the page's columns, its order; no Extra
        self.assertIsNone(d["rows"][2]["Bullish_Score"])                         # NaN -> null
        self.assertEqual(d["rows"][1]["Close"], 1234.5)
        # the data is escaped for the script tag
        f.rows[0]["Final_Action"] = "</script><b>&"
        q = R.render_table_page(f, GENERATED, "H", "")
        self.assertNotIn("</script><b>", q[:q.index("<script>")])
        self.assertEqual(page_data(q)["rows"][0]["Final_Action"], "</script><b>&")
        # A431: a watch list's table
        w = R.render_table_page(summary_frame(), GENERATED, "L <1>", "", R.TablePage("../../all_stocks/", "watchlist", "<p>x</p>\n", ["QZTA"]))
        self.assertTrue(w.startswith("<!-- OSA TAM report (watchlist), "))
        self.assertIn("<h1>L &lt;1&gt;</h1>", w)
        self.assertIn("data-osa-base=\"../../all_stocks/\"", w)
        self.assertIn("</table></div>\n<p>x</p>\n<p class=\"osa-note\">Bullish score", w)
        self.assertEqual(page_data(w)["tickers"], ["QZTA"])


WATCH = {
    "profiles/qzuser/watchlists/sub/alpha.txt": "QZTA qztb\nQZTX # no report\n",
    "profiles/qzuser/watchlists/zeta.txt": "# NAME: Zeta & Co\nQZTD, QZT.C\nQZTA\nQZTA\nbad!one\n",
    "profiles/qzuser/watchlists/off.txt": "# PROC:NO\nQZTA\n",
    "profiles/qzuser/watchlists/archive/old.txt": "QZTB\n",
    "profiles/qzuser/watchlists/empty.txt": "# nothing\n",
}


class WatchListPages(unittest.TestCase):
    def setUp(self):
        self.root = scratch("tam_pages_watchlists")
        for k, v in WATCH.items():
            put(os.path.join(self.root, k), v)

    def test_read_watchlists(self):
        log = []
        lists = read_watchlists(os.path.join(self.root, "profiles"), log)
        self.assertEqual([(l.user, l.stem, l.name) for l in lists], [("qzuser", "sub_alpha", "alpha"), ("qzuser", "zeta", "Zeta & Co")])
        self.assertEqual(lists[0].tickers, ["QZTA", "QZTB", "QZTX"])
        self.assertEqual(lists[1].tickers, ["QZTD", "QZT.C", "QZTA"])
        self.assertTrue(any("(# PROC:NO)" in l for l in log))
        self.assertTrue(any(l.endswith("empty.txt: no tickers") for l in log))
        self.assertTrue(any("invalid ticker 'bad!one'" in l for l in log))
        self.assertEqual(read_watchlists(os.path.join(self.root, "none"), log), [])

    def test_pages(self):
        lists = read_watchlists(os.path.join(self.root, "profiles"))
        logged = []

        def log(level, msg):
            logged.append(level + " " + msg)

        self.assertEqual(write_watchlist_pages(self.root, lists, GENERATED, "", log), [])   # no summary yet: nothing written
        self.assertEqual(logged, ["WARNING watch list pages: no all_stocks_summary.csv"])
        from osa.data.tamreport.frame import to_csv
        put(os.path.join(self.root, "all_stocks/summary_reports/all_stocks_summary.csv"), to_csv(summary_frame()))
        files = write_watchlist_pages(self.root, lists, GENERATED, "Last run <today>: 4 of 5 tickers analyzed.", log)
        rep = os.path.join(self.root, "profiles/qzuser/reports")
        self.assertEqual([os.path.relpath(f, rep) for f in files],
                         ["sub_alpha.inc.html", "sub_alpha.html", "zeta.inc.html", "zeta.html", "index.inc.html", "index.html"])
        # a list's page: the summary table of its tickers, ranked again, its links from the reports folder
        alpha = read(os.path.join(rep, "sub_alpha.inc.html"))
        self.assertTrue(alpha.startswith("<!-- OSA TAM report (watchlist), "))
        self.assertIn("<a href=\"../../../all_stocks/summary_reports/all_stocks_summary.html\">All stocks</a><span aria-hidden=\"true\">/</span>"
                      "<a href=\"index.html\">qzuser watch lists</a><span aria-hidden=\"true\">/</span><span>alpha</span></nav>", alpha)
        self.assertIn("data-osa-base=\"../../../all_stocks/\"", alpha)
        self.assertIn("</table></div>\n<p class=\"osa-note\">No report yet for 1 of 3 tickers: QZTX. Check the ticker symbols and the analyzer log.</p>\n", alpha)
        d = page_data(alpha)
        self.assertEqual(d["tickers"], ["QZTA", "QZTB", "QZTX"])
        self.assertEqual([(r["Rank"], r["Ticker"]) for r in d["rows"]], [(1, "QZTA"), (2, "QZTB")])
        page = read(os.path.join(rep, "sub_alpha.html"))
        self.assertIn("<link rel=\"stylesheet\" href=\"../../../all_stocks/css/osa_trend.css\">\n<title>alpha | OSA TAM</title>", page)
        self.assertIn("content=\"OSA TAM trend summary of the alpha watch list (3 tickers)\"", page)
        self.assertTrue(page.endswith("data-osa-theme=\"auto\">\n" + alpha + "</body>\n</html>\n"))
        zeta = read(os.path.join(rep, "zeta.html"))
        self.assertIn("<title>Zeta &amp; Co | OSA TAM</title>", zeta)
        # the index: a section per list (by name, any case), the targets, the sort values
        idx = read(os.path.join(rep, "index.inc.html"))
        self.assertTrue(idx.startswith("<!-- OSA TAM report (index), "))
        self.assertIn("<span>qzuser watch lists</span></nav>\n<div id=\"osa-wl-index\">\n<h1>qzuser watch lists</h1>\n"
                      "<p class=\"osa-sub\">2 watch lists, 5 tickers.", idx)
        self.assertIn("<p class=\"osa-runinfo\">Last run &lt;today&gt;: 4 of 5 tickers analyzed.</p>", idx)
        self.assertLess(idx.index(">alpha</span>"), idx.index(">Zeta &amp; Co</span>"))
        self.assertIn("<span class=\"osa-wl-count\">3 tickers</span><span class=\"osa-wl-badges\"><span class=\"osa-badge osa-buy\">1 BUY</span>"
                      "<span class=\"osa-badge osa-sell\">1 SELL</span></span><a class=\"osa-wl-link\" href=\"sub_alpha.html\">Full report</a>", idx)
        self.assertIn("<div class=\"osa-wl-body\"><table class=\"osa-wl-table\"><thead><tr><th data-sort=\"text\" aria-sort=\"none\"><button type=\"button\">"
                      "Ticker</button></th>", idx)
        self.assertIn("<th class=\"osa-num\" data-sort=\"num\" aria-sort=\"none\"><button type=\"button\">Buy 1</button></th>", idx)
        self.assertIn("No report yet for 1 of 3 tickers: QZTX.</p></div></details>", idx)
        self.assertIn("<tr><td class=\"osa-tick\"><a href=\"../../../all_stocks/QZTA/QZTA.html\">QZTA</a></td><td data-v=\"0\">"
                      "<span class=\"osa-badge osa-buy\">BUY</span></td><td data-v=\"0\"><span class=\"osa-badge osa-buy\">Bullish</span></td>"
                      "<td class=\"osa-num\" data-v=\"1234.5\">1,234.50</td>", idx)
        self.assertIn("<td data-v=\"2027-01-05\">2027-01-05</td>", idx)
        self.assertIn("<td data-v=\"2026-12-30\">2026-12-30</td>", idx)
        # zeta: QZTD and QZTA tie at 80.5 (ticker order), QZT.C has no score (last) and no Report (its own folder)
        z = idx[idx.index(">Zeta &amp; Co</span>"):]
        self.assertLess(z.index(">QZTA</a>"), z.index(">QZTD</a>"))
        self.assertLess(z.index(">QZTD</a>"), z.index(">QZT.C</a>"))
        self.assertIn("<a href=\"../../../all_stocks/QZT.C/QZT.C.html\">QZT.C</a></td><td data-v=\"1\"><span class=\"osa-badge\">HOLD</span></td>"
                      "<td data-v=\"1\"><span class=\"osa-badge\">Sideways</span></td>", z)
        self.assertIn("<td data-v=\"3\"><span class=\"osa-badge osa-short\">SHORT SELL</span></td>", z)
        self.assertIn("<td class=\"osa-num\" data-v=\"\">&ndash;</td>", z)
        self.assertIn("<td data-v=\"2026-12-18 09:30\">2026-12-18 09:30</td>", z)
        self.assertNotIn("No report yet", z[:z.index("</details>")])
        self.assertIn("</div>\n<script>" + T.INDEX_SCRIPT + "</script>\n<p class=\"osa-footer\">", idx)
        self.assertIn("<title>qzuser watch lists | OSA TAM</title>", read(os.path.join(rep, "index.html")))

    def test_list_without_reports(self):
        f = summary_frame()
        lp = R.ListPage("Q", ["QZTZ"], "/o/profiles/u/reports/q.html")
        sec = R.list_section(f, lp, "q.html", "../")
        self.assertIn("<div class=\"osa-wl-body\"><p class=\"osa-note\">No report yet for 1 of 1 tickers: QZTZ.</p></div>", sec)
        self.assertNotIn("<table", sec)
        p = R.render_watchlist(f, lp, "/o/all_stocks", "u", GENERATED)
        self.assertEqual(page_data(p)["rows"], [])


class WritePage(unittest.TestCase):
    def test_public_text(self):
        root = scratch("tam_pages_write")
        logged = []
        path = os.path.join(root, "all_stocks", "x.html")
        self.assertTrue(R.write_page(path, "<article>headlines</article>", lambda l, m: logged.append(l + " " + m)))
        self.assertEqual(read(path), "<div>headlines</div>")
        self.assertEqual(len(logged), 1)
        self.assertTrue(logged[0].startswith("WARNING "))
        logged.clear()
        self.assertTrue(R.write_page(os.path.join(root, "all_stocks", "x.csv"), "<article>", lambda l, m: logged.append(m)))
        self.assertEqual(read(os.path.join(root, "all_stocks", "x.csv")), "<article>")
        self.assertEqual(logged, [])


if __name__ == "__main__":
    unittest.main()
