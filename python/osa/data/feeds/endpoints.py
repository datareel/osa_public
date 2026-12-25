# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""endpoints: the one table of the hosts the twin's own feed may ask, and the mapping of the twin's host-free requests
onto them. It mirrors the engine's marked public endpoints (cpp/src/data/...): the same hosts, paths, extra parameters
and headers, so a live answer is the answer the engine would get, read by the same parsers.

Every line that names a host is marked `public-endpoint: <vendor>`; a vendor's header NAME is marked `guard-ok:`. No
broker host is here: the trading host of the bars vendor (its asset list and every order path) is left out, so an
asset-list request is refused by name and no order request can be built at all. Only GET, only https, only the paths
listed (an entry ending in "/" is a prefix for one path segment)."""
import re

from osa.data.news.source import full_url


class Endpoint:
    def __init__(self, name, base, paths, service, provider, gap_sec, vendor):
        self.name = name              # the twin's provider tag (market requests: "<name>:<path>")
        self.base = base              # scheme and host, no path
        self.paths = tuple(paths)     # the allowed paths ("/x/" = a prefix for one more path segment)
        self.service = service        # the etc/providers.json service whose probe_sec / probe_cap_sec rest a 429
        self.provider = provider      # the provider name in that service (or the news / calendar source)
        self.gap_sec = gap_sec        # the floor between two requests to this host
        self.vendor = vendor

    def host(self):
        return self.base.split("://", 1)[1]


E = Endpoint
TABLE = {e.name: e for e in (
    E("alpaca_data", "https://data.alpaca.markets", ("/v2/stocks/bars", "/v2/stocks/snapshots", "/v1/corporate-actions", "/v1beta1/news"), "quotes", "alpaca_sip", 0.3, "Alpaca"),   # public-endpoint: Alpaca (market data only)
    E("finviz_elite", "https://elite.finviz.com", ("/export", "/news_export.ashx"), "screener", "finviz_elite", 1.0, "Finviz"),   # public-endpoint: Finviz
    E("benzinga", "https://api.benzinga.com", ("/api/v2/news",), "news", "benzinga", 2.0, "Benzinga"),   # public-endpoint: Benzinga
    E("nasdaq_api", "https://api.nasdaq.com", ("/api/screener/stocks", "/api/calendar/splits", "/api/news/topic/articlebysymbol"), "screener", "nasdaq_screener", 1.0, "Nasdaq"),   # public-endpoint: Nasdaq
    E("sec_files", "https://www.sec.gov", ("/files/company_tickers.json", "/cgi-bin/browse-edgar"), "fundamentals", "sec_edgar", 0.2, "SEC EDGAR"),   # public-endpoint: SEC EDGAR
    E("sec_data", "https://data.sec.gov", ("/api/xbrl/companyfacts/",), "fundamentals", "sec_edgar", 0.2, "SEC EDGAR"),   # public-endpoint: SEC EDGAR
    E("yahoo_fc", "https://fc.yahoo.com", ("/",), "quotes", "yfinance", 0.0, "Yahoo Finance"),   # public-endpoint: Yahoo Finance
    E("yahoo_q1", "https://query1.finance.yahoo.com", ("/v1/test/getcrumb", "/v7/finance/quote", "/v1/finance/screener/predefined/saved"), "quotes", "yfinance", 0.0, "Yahoo Finance"),   # public-endpoint: Yahoo Finance
    E("yahoo_q2", "https://query2.finance.yahoo.com", ("/v8/finance/chart/", "/v10/finance/quoteSummary/", "/v7/finance/options/"), "quotes", "yfinance", 0.0, "Yahoo Finance"),   # public-endpoint: Yahoo Finance
    E("finnhub", "https://finnhub.io", ("/api/v1/company-news", "/api/v1/calendar/earnings", "/api/v1/calendar/economic"), "calendar", "finnhub", 1.0, "Finnhub"),   # public-endpoint: Finnhub
    E("fred", "https://api.stlouisfed.org", ("/fred/release/dates", "/fred/series/observations"), "calendar", "fred", 1.0, "FRED"),   # public-endpoint: FRED
    E("fed", "https://www.federalreserve.gov", ("/monetarypolicy/fomccalendars.htm",), "calendar", "fomc", 1.0, "Federal Reserve"),   # public-endpoint: Federal Reserve
    E("bea", "https://www.bea.gov", ("/news/schedule",), "calendar", "bea", 1.0, "BEA"),   # public-endpoint: BEA
    E("census", "https://www.census.gov", ("/economic-indicators/calendar-listview.html",), "calendar", "census", 1.0, "Census Bureau"),   # public-endpoint: Census Bureau
    E("google_news", "https://news.google.com", ("/rss/search",), "news", "google", 1.0, "Google News"),   # public-endpoint: Google News
    E("nasdaq_trader", "https://www.nasdaqtrader.com", ("/rss.aspx",), "news", "nasdaq_halts", 1.0, "Nasdaq Trader"),   # public-endpoint: Nasdaq Trader
    E("prnewswire", "https://www.prnewswire.com", ("/rss/news-releases-list.rss",), "news", "wires", 1.0, "PR Newswire"),   # public-endpoint: PR Newswire
    E("businesswire", "https://feed.businesswire.com", ("/rss/home/",), "news", "wires", 1.0, "Business Wire"),   # public-endpoint: Business Wire
    E("globenewswire", "https://www.globenewswire.com", ("/RssFeed/orgclass/1/feedTitle/GlobeNewswire%20-%20News%20about%20Public%20Companies",), "news", "wires", 1.0, "GlobeNewswire"),   # public-endpoint: GlobeNewswire
)}

# tags the twin's requests may carry that are NOT in the table, with the reason a request to them is refused
REFUSED_TAGS = {"alpaca_trading": "the bars vendor's trading host is a broker's host: not in the feeds table "
                                  "(the twin never calls a broker; its asset list is not fetched live)"}

# the vendor's key header names for the generic names the twin's requests use
KEY_HEADER_NAMES = {
    "api-key-id": "APCA-API-KEY-ID",            # guard-ok: the bars vendor's public header name, no key
    "api-secret-key": "APCA-API-SECRET-KEY",    # guard-ok: the bars vendor's public header name, no key
}
LISTS_KEY_HEADER_NAMES = {
    "key_id": "APCA-API-KEY-ID",                # guard-ok: the bars vendor's public header name, no key
    "secret": "APCA-API-SECRET-KEY",            # guard-ok: the bars vendor's public header name, no key
}
NASDAQ_HEADERS = [("Origin", "https://www.nasdaq.com"),   # public-endpoint: Nasdaq
                  ("Referer", "https://www.nasdaq.com/")]   # public-endpoint: Nasdaq
USER_AGENT = "osa_public_feed/1.0"


class Refused(Exception):
    """A request the feeds table does not allow (its message names why; it never holds a key)."""


class Prepared:
    """One request ready to send: the endpoint, the path, the parameters and headers (still with {key:...}
    placeholders) and the key record they name."""

    def __init__(self, endpoint, path, params, headers, key_record):
        self.endpoint, self.path, self.params, self.headers, self.key_record = (
            endpoint, path, list(params), list(headers), key_record)


_BAD_PATH = re.compile(r"[\s?#@\\]|\.\.|//|[\x00-\x1f\x7f]")


def path_allowed(e, path):
    if not path.startswith("/") or _BAD_PATH.search(path):
        return False
    for p in e.paths:
        if path == p:
            return True
        if p.endswith("/") and p != "/" and path.startswith(p):
            rest = path[len(p):]
            if rest and "/" not in rest:
                return True
    return False


def endpoint(name, path):
    """the endpoint, or Refused"""
    if name in REFUSED_TAGS:
        raise Refused(name + ": " + REFUSED_TAGS[name])
    e = TABLE.get(name)
    if e is None:
        raise Refused(name + ": not in the feeds table")
    if not path_allowed(e, path):
        raise Refused("%s: path %s is not in the feeds table" % (name, path))
    return e


def _headers(e, hs, names):
    out = [(names.get(k, k), v) for k, v in hs]
    if e.name == "nasdaq_api":
        have = {k.lower() for k, _ in out}
        out += [(k, v) for k, v in NASDAQ_HEADERS if k.lower() not in have]
    if not any(k.lower() == "user-agent" for k, _ in out):
        out.append(("User-Agent", USER_AGENT))
    return out


# ---- the market requests (python/osa/data/market/sources.py: url "<tag>:<path>")
def market(r):
    tag, sep, path = r.url.partition(":")
    if not sep or not tag:
        raise Refused("not a market request (no provider tag): " + r.url[:80])
    e = endpoint(tag, path)
    return Prepared(e, path, r.params, _headers(e, r.headers, KEY_HEADER_NAMES), r.key_record)


# ---- the news sources (python/osa/data/news/sources.py: url "", the source and label name the request); the engine's own
# extra parameters and headers (cpp/src/data/news/sources/*.cpp) are added here
_WIRES = {"PR Newswire": ("prnewswire", "/rss/news-releases-list.rss", []),
          "Business Wire": ("businesswire", "/rss/home/", [("rss", "G1QFDERJXkJeGVtRWA==")]),   # guard-ok: a URL path
          "GlobeNewswire": ("globenewswire",
                            "/RssFeed/orgclass/1/feedTitle/GlobeNewswire%20-%20News%20about%20Public%20Companies", [])}


def news(r):
    s, p = r.source, list(r.params)
    if s == "alpaca":
        e, path = endpoint("alpaca_data", "/v1beta1/news"), "/v1beta1/news"
        params = p + [("limit", "50"), ("sort", "desc"), ("include_content", "false")]
        hs = [("api-key-id", "{key:id}"), ("api-secret-key", "{key:secret}")]
    elif s == "benzinga":   # public-endpoint: Benzinga (the paid news API; its key is the token parameter)
        e, path = endpoint("benzinga", "/api/v2/news"), "/api/v2/news"   # public-endpoint: Benzinga
        params, hs = [("token", "{key:token}")] + p, [("Accept", "application/json")]
    elif s == "finnhub":
        e, path = endpoint("finnhub", "/api/v1/company-news"), "/api/v1/company-news"
        params, hs = p + [("token", "{key:token}")], []
    elif s == "finviz":
        e, path = endpoint("finviz_elite", "/news_export.ashx"), "/news_export.ashx"
        params, hs = [("v", "3")] + p + [("auth", "{key:token}")], []
    elif s == "google":
        e, path = endpoint("google_news", "/rss/search"), "/rss/search"
        params, hs = p + [("hl", "en-US"), ("gl", "US"), ("ceid", "US:en")], []
    elif s == "nasdaq":
        path = "/api/news/topic/articlebysymbol"
        e = endpoint("nasdaq_api", path)
        params, hs = p + [("offset", "0"), ("limit", "20"), ("fallback", "true")], []
    elif s == "nasdaq_halts":
        e, path = endpoint("nasdaq_trader", "/rss.aspx"), "/rss.aspx"
        params, hs = p, []
    elif s == "sec":
        e, path = endpoint("sec_files", "/cgi-bin/browse-edgar"), "/cgi-bin/browse-edgar"
        params = [("action", "getcurrent")] + p + [("company", ""), ("dateb", ""), ("owner", "include"), ("start", "0"),
                                                   ("count", "100"), ("output", "atom")]
        hs = [("User-Agent", "{key:user_agent}")]
    elif s == "wires":
        if r.label not in _WIRES:
            raise Refused("wires: no feed named " + r.label)
        name, path, extra = _WIRES[r.label]
        e = endpoint(name, path)
        params, hs = p + extra, [("Accept", "application/rss+xml, application/xml, text/xml")]
    else:
        raise Refused("news source %s: not in the feeds table" % s)
    return Prepared(e, path, params, _headers(e, hs + list(r.headers), KEY_HEADER_NAMES), r.key_record)


def fetcher_request(r):
    """a market or news request (osa.data.news.source.Request) -> Prepared, or Refused"""
    return market(r) if r.url else news(r)


# ---- the calendar (python/osa/data/newscal/sources.py: a path relative to its host)
_CAL = (("monetarypolicy/", "fed"), ("news/schedule", "bea"), ("economic-indicators/", "census"),
        ("api/v1/calendar/", "finnhub"), ("fred/", "fred"))


def calendar(path, headers, params, key_record):
    for prefix, name in _CAL:
        if path.startswith(prefix):
            e = endpoint(name, "/" + path)
            hs = list(headers)
            if name == "finnhub":      # the engine sends the calendar key as a header (cal_sources.h)
                hs.append(("X-Finnhub-Token", "{key:token}"))
            return Prepared(e, "/" + path, params, _headers(e, hs, {}), key_record)
    raise Refused("calendar path %s: not in the feeds table" % path)


# ---- the list builders (python/osa/data/lists/sources.py: a source name and a path)
def lists(r):
    if r.source == "alpaca_assets":
        raise Refused("alpaca_assets: " + REFUSED_TAGS["alpaca_trading"])
    if r.source != "alpaca_daily":
        raise Refused("list source %s: not in the feeds table" % r.source)
    e = endpoint("alpaca_data", r.path)
    return Prepared(e, r.path, r.params, _headers(e, r.headers, LISTS_KEY_HEADER_NAMES), r.key_record)


def url_of(p, params=None):
    """the full URL of a prepared request (params: the filled parameters; default its own, placeholders kept)"""
    class _R:
        pass
    q = _R()
    q.url = p.endpoint.base + p.path
    q.params = p.params if params is None else params
    return full_url(q)


def allowed_hosts():
    return {e.host() for e in TABLE.values()}
