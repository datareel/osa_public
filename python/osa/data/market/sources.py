# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The market data requests, one builder per provider answer the service reads. The public twin fetches nothing: a
request is only a name for a saved answer. Its url is "<provider tag>:<path>" (no host), and a fetcher (a reader of
saved answers, or one the caller injects) answers it. Key values are never in a request: a header or parameter holds a
{key:<field>} placeholder of the key record named in key_record."""
from osa.data.news.source import Request

from .bars import iso_utc

BARS_KEY_RECORD = "market/alpaca"
TABLES_KEY_RECORD = "market/finviz"
SEC_KEY_RECORD = "market/sec_edgar"

# the provider tags (the twin's stand-in for a host)
BARS_DATA = "alpaca_data:"
BARS_TRADING = "alpaca_trading:"
BARS_PAPER = "alpaca_paper:"     # A231: the paper trading API (the option contract list on a paper key)
TABLES = "finviz_elite:"
NASDAQ = "nasdaq_api:"
SEC_FILES = "sec_files:"
SEC_DATA = "sec_data:"
YAHOO_FC = "yahoo_fc:"
YAHOO_Q1 = "yahoo_q1:"
YAHOO_Q2 = "yahoo_q2:"

_BROWSER_UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125 Safari/537.36"
_TABLES_UA = "OSA market data (Finviz Elite export)"


def bar_source_names():
    return ["alpaca_sip", "alpaca_iex", "yfinance"]


def _key_headers():
    return [("api-key-id", "{key:key_id}"), ("api-secret-key", "{key:secret_key}"), ("Accept", "application/json")]


def bars_request(source, symbols, timeframe, start, end=0, adjustment="all", page_token=""):
    if source not in ("alpaca_sip", "alpaca_iex"):
        raise ValueError("unknown bar source " + source)
    r = Request(source=source, label=source, url=BARS_DATA + "/v2/stocks/bars")
    r.params = [("symbols", ",".join(symbols)), ("timeframe", timeframe), ("start", iso_utc(start))]
    if end > 0:
        r.params.append(("end", iso_utc(end)))
    r.params += [("limit", "10000"), ("feed", "iex" if source == "alpaca_iex" else "sip"), ("adjustment", adjustment),
                 ("sort", "asc")]
    if page_token:
        r.params.append(("page_token", page_token))
    r.headers = _key_headers()
    r.key_record = BARS_KEY_RECORD
    r.symbols = list(symbols)
    return r


def assets_request():
    r = Request(source="alpaca_sip", label="alpaca_assets", url=BARS_TRADING + "/v2/assets")
    r.params = [("status", "active"), ("asset_class", "us_equity")]
    r.headers = _key_headers()
    r.key_record = BARS_KEY_RECORD
    return r


def snapshots_request(source, symbols, feed=""):
    if source not in ("alpaca_sip", "alpaca_iex"):
        raise ValueError("unknown snapshot source " + source)
    if feed and feed not in ("sip", "boats"):
        raise ValueError("unknown snapshot feed " + feed)
    r = Request(source=source, label=source, url=BARS_DATA + "/v2/stocks/snapshots")
    r.params = [("symbols", ",".join(symbols)), ("feed", "iex" if source == "alpaca_iex" else (feed or "sip"))]
    r.headers = _key_headers()
    r.key_record = BARS_KEY_RECORD
    r.symbols = list(symbols)
    return r


def corporate_actions_request(symbol, start, end, page_token=""):
    a = symbol if 0 < len(symbol) <= 10 else ""
    o = []
    for c in a:
        c = "." if c == "-" else c.upper()
        if not (c.isascii() and (c.isalnum() or c == ".")):
            o = None
            break
        o.append(c)
    a = "" if o is None else "".join(o)
    dot = a.rfind(".")
    if a and dot >= 0 and 1 <= len(a) - dot - 1 <= 3:
        if all("A" <= ch <= "Z" for ch in a[dot + 1:]) and "." in symbol:
            a = ""   # a foreign listing
    r = Request(source="alpaca_sip", label="alpaca_corporate_actions",
                url=(BARS_DATA + "/v1/corporate-actions") if a else "")
    r.params = [("symbols", a), ("types", "forward_split,reverse_split"), ("start", start), ("end", end), ("limit", "1000")]
    if page_token:
        r.params.append(("page_token", page_token))
    r.headers = _key_headers()
    r.key_record = BARS_KEY_RECORD
    r.symbols = [symbol]
    return r


# ---- Alpaca options (A231, provider alpaca_contracts of the options chain; the TAM report only)
def alpaca_underlying(symbol):
    """the underlying in Alpaca's form ("BRK-B" -> "BRK.B"); "" when it is not an Alpaca symbol (an index "^VIX", a
    foreign listing "X.TO", anything but letters, digits and one class dot)"""
    if not symbol or len(symbol) > 10:
        return ""
    out, dots = [], 0
    for c in symbol:
        if c == "-":
            c = "."
        c = c.upper() if "a" <= c <= "z" else c
        if c == ".":
            dots += 1
        elif not (c.isascii() and c.isalnum()):
            return ""
        out.append(c)
    a = "".join(out)
    if dots > 1 or a[0] == "." or a[-1] == ".":
        return ""
    dot = a.find(".")
    if dot >= 0 and "." in symbol and len(a) - dot - 1 >= 2:
        return ""   # "X.TO": a foreign listing
    return a


def option_contracts_request(host, underlying, frm, to, limit, page_token=""):
    """one page of an underlying's option contracts (the trading API's read-only contract list: open_interest and
    open_interest_date per contract). host 0 = the live trading API, 1 = the paper one (asked only when the live one
    answers 401 / 403: a paper key). status active, expirations frm..to, limit 1..10000"""
    if host not in (0, 1):
        raise ValueError("option contracts: host 0 (live) or 1 (paper)")
    r = Request(source="alpaca_contracts", label="alpaca_contracts" if host == 0 else "alpaca_contracts_paper",
                url=(BARS_TRADING if host == 0 else BARS_PAPER) + "/v2/options/contracts")
    r.params = [("underlying_symbols", underlying), ("status", "active"), ("expiration_date_gte", frm),
                ("expiration_date_lte", to), ("limit", str(min(max(limit, 1), 10000)))]
    if page_token:
        r.params.append(("page_token", page_token))
    r.headers = _key_headers()
    r.key_record = BARS_KEY_RECORD
    r.symbols = [underlying]
    return r


def option_snapshots_request(underlying, feed, frm, to, limit, page_token=""):
    """one page of an underlying's option snapshots (quote, last trade, daily bars, implied volatility): feed "paid"
    (the paid options feed) or "indicative" (the free one), expirations frm..to, limit 1..1000"""
    if feed not in ("paid", "indicative"):
        raise ValueError("unknown option snapshot feed " + feed)
    r = Request(source="alpaca_contracts", label="alpaca_option_snapshots",
                url=BARS_DATA + "/v1beta1/options/snapshots/" + underlying)
    r.params = [("feed", "opra" if feed == "paid" else "indicative"), ("expiration_date_gte", frm),
                ("expiration_date_lte", to), ("limit", str(min(max(limit, 1), 1000)))]
    if page_token:
        r.params.append(("page_token", page_token))
    r.headers = _key_headers()
    r.key_record = BARS_KEY_RECORD
    r.symbols = [underlying]
    return r


# ---- the whole-market tables (paid)
def exchange_filter(exchange):
    ex = {"NASDAQ": "exch_nasd", "NYSE": "exch_nyse", "AMEX": "exch_amex"}
    if exchange not in ex:
        raise ValueError("unknown exchange " + exchange)
    return ex[exchange]


def table_request(view, filters="", columns="", tickers=""):
    r = Request(source="finviz", label="finviz", url=TABLES + "/export")
    r.params = [("v", str(view))]
    if filters:
        r.params.append(("f", filters))
    if tickers:
        r.params.append(("t", tickers))
    if columns and view == 152:
        r.params.append(("c", columns))
    r.params.append(("auth", "{key:auth_token}"))
    if columns and view != 152:
        r.params.append(("c", columns))
    r.headers = [("User-Agent", _TABLES_UA)]
    r.key_record = TABLES_KEY_RECORD
    return r


def info_table_request():
    return table_request(152, "", "1,2,3,4,5,6,11,16,24,25,30,31,63,65,67,74,76,81,84,134", "")


VIEW_CODES = {"overview": 111, "valuation": 121, "ownership": 131, "performance": 141, "financial": 161,
              "technical": 171, "afterhours": 152, "profile": 152}


def view_code(t):
    return VIEW_CODES.get(t, -1)


def export_request(view, filters, columns="", sort=""):
    r = Request(source="finviz_elite", label="finviz", url=TABLES + "/export")
    r.params = [("v", str(view)), ("f", filters), ("auth", "{key:auth_token}")]
    if columns:
        r.params.append(("c", columns))
    if sort:
        r.params.append(("o", sort))
    r.headers = [("User-Agent", _TABLES_UA)]
    r.key_record = TABLES_KEY_RECORD
    return r


def ticker_export_request(symbol):
    r = table_request(152, "", ",".join(str(i) for i in range(161)), symbol)
    r.source = "finviz_elite"
    r.symbols = [symbol]
    return r


def profile_request():
    return export_request(152, "", "1,2,3,4,6,25,30,31,68", "")


def table_head_ok(body):
    if isinstance(body, bytes):
        body = body.decode("utf-8", "surrogateescape")
    if body.startswith("﻿"):
        body = body[1:]
    elif body.startswith("\udcef\udcbb\udcbf"):
        body = body[3:]
    return body.startswith('"Ticker",') or body.startswith("Ticker,")


# ---- free sources
def nasdaq_screener_request():
    r = Request(source="nasdaq_screener", label="nasdaq_screener", url=NASDAQ + "/api/screener/stocks")
    r.params = [("tableonly", "true"), ("limit", "0"), ("offset", "0"), ("download", "true")]
    r.headers = [("User-Agent", _BROWSER_UA), ("Accept", "application/json, text/plain, */*"),
                 ("Accept-Language", "en-US,en;q=0.9")]
    return r


def nasdaq_split_calendar_request():
    r = nasdaq_screener_request()
    r.source = r.label = "nasdaq_splits"
    r.url = NASDAQ + "/api/calendar/splits"
    r.params = []
    return r


def sec_company_tickers_request():
    r = Request(source="sec_edgar", label="sec_company_tickers", url=SEC_FILES + "/files/company_tickers.json")
    r.headers = [("User-Agent", "{key:user_agent}"), ("Accept", "application/json")]
    r.key_record = SEC_KEY_RECORD
    return r


def sec_companyfacts_request(cik):
    r = Request(source="sec_edgar", label="sec_companyfacts", url=SEC_DATA + "/api/xbrl/companyfacts/CIK%010d.json" % cik)
    r.headers = [("User-Agent", "{key:user_agent}"), ("Accept", "application/json")]
    r.key_record = SEC_KEY_RECORD
    return r


def _ybase(source, url):
    return Request(source=source, label="yahoo", url=url, headers=[("User-Agent", _BROWSER_UA), ("Accept", "application/json")])


def is_yahoo(r):
    return r.label in ("yahoo", "yahoo_session")


def yahoo_cookie_request():
    r = _ybase("yfinance", YAHOO_FC + "/")
    r.label = "yahoo_session"
    return r


def yahoo_crumb_request():
    r = _ybase("yfinance", YAHOO_Q1 + "/v1/test/getcrumb")
    r.label = "yahoo_session"
    return r


def yahoo_chart_request(symbol, interval, period1, period2, prepost):
    r = _ybase("yfinance", YAHOO_Q2 + "/v8/finance/chart/" + symbol)
    r.params = [("period1", str(period1)), ("period2", str(period2)), ("interval", interval),
                ("includePrePost", "true" if prepost else "false"), ("events", "div,splits")]
    r.symbols = [symbol]
    return r


def yahoo_quote_request(symbols):
    if len(symbols) > 50:
        raise ValueError("at most 50 symbols in one Yahoo quote request")
    r = _ybase("yfinance", YAHOO_Q1 + "/v7/finance/quote")
    r.params = [("symbols", ",".join(symbols)), ("formatted", "false"), ("lang", "en-US"), ("region", "US"), ("crumb", "{crumb}")]
    r.symbols = list(symbols)
    return r


def yahoo_summary_request(symbol, modules):
    r = _ybase("yfinance", YAHOO_Q2 + "/v10/finance/quoteSummary/" + symbol)
    r.params = [("modules", modules), ("formatted", "false"), ("lang", "en-US"), ("region", "US"), ("crumb", "{crumb}")]
    r.symbols = [symbol]
    return r


def yahoo_options_request(symbol, date=0):
    r = _ybase("yfinance_options", YAHOO_Q2 + "/v7/finance/options/" + symbol)
    if date > 0:
        r.params.append(("date", str(date)))
    r.params.append(("crumb", "{crumb}"))
    r.symbols = [symbol]
    return r


def yahoo_screen_request(screen, count):
    r = _ybase("yfinance_screens", YAHOO_Q1 + "/v1/finance/screener/predefined/saved")
    r.params = [("scrIds", screen), ("count", str(count)), ("formatted", "false"), ("lang", "en-US"), ("region", "US"),
                ("crumb", "{crumb}")]
    return r
