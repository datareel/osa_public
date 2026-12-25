# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""sources: the news sources of the engine as read-only file readers. Each one names its requests (a label and the
symbols asked about, no address: this twin never fetches) and parses a recorded answer body into items, the way the
engine's source parses the live answer. The answers come from recorded folders (service.load_recorded,
backcheck.RecordedFetcher) or a test's script.

The article links some items carry (a halts page, a news site path made whole) are item data, never fetched."""
import json
import re

from osa.data.news.feed_xml import fget, parse_feed
from osa.data.news.item import When, iso_utc, lower, make_item, upper
from osa.data.news.source import BATCH, MARKET_WIDE, PER_SYMBOL, NewsSource, ParseResult, Request, SourceSettings


# ---- shared helpers ----
def py_title(s):
    """str.title() on ASCII letters (any non-ASCII character counts as cased)"""
    o, prev = [], False
    for c in s:
        if ("a" <= c <= "z") or ("A" <= c <= "Z"):
            o.append(c.lower() if prev else c.upper())
            prev = True
        else:
            o.append(c)
            prev = ord(c) >= 0x80
    return "".join(o)


def _alnum(c):
    return "A" <= c <= "Z" or "a" <= c <= "z" or "0" <= c <= "9"


def word_in(sym, title):
    if not sym:
        return True
    p = title.find(sym)
    while p >= 0:
        before = p == 0 or not _alnum(title[p - 1])
        after = p + len(sym) >= len(title) or not _alnum(title[p + len(sym)])
        if before and after:
            return True
        p = title.find(sym, p + 1)
    return False


def utc_day(t):
    return iso_utc(t)[:10]


def _jnum(v):
    """a JSON number as the engine's JSON writer prints it"""
    if isinstance(v, bool):
        return None
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        return json.dumps(v)
    return None


def sval(o, k, dflt=""):
    """o.get(k) as text (str() of a number), else dflt"""
    if not isinstance(o, dict) or k not in o:
        return dflt
    v = o[k]
    if isinstance(v, str):
        return v
    n = _jnum(v)
    return n if n is not None else dflt


def sor(o, k, dflt):
    v = sval(o, k)
    return v if v else dflt


def jget(o, k):
    return o.get(k) if isinstance(o, dict) else None


def _loads(body):
    try:
        return json.loads(body)
    except ValueError:
        return None


def _batches(symbols, n):
    return [symbols[i:i + n] for i in range(0, len(symbols), n)]


# ---- the sources ----
class Alpaca(NewsSource):
    """the paid news API of the market-data plan. Answer: {"news": [{headline, created_at, symbols, url, summary,
    source}], "next_page_token"}; {"message": ...} without news is an error."""
    NAME, TITLE, KIND = "alpaca", "Alpaca news API", BATCH

    def __init__(self):
        # rate_per_min: its own per-label pacing (Fetcher.pace), as the shared limiter cannot space it apart from the
        # market data on the same domain
        # A254: lookback 72 h (the old OSA's) and 2 pages of 50 (next_page_token); A247/A254: a 15 s poll budget, a 15 s
        # request timeout, a refused key rests 30 minutes
        self.settings = SourceSettings(poll_sec=60, max_symbols=500, batch_size=30, lookback_hours=72, stale_min=30,
                                       rate_per_min=60, pages=2, poll_budget_sec=15, request_timeout_sec=15,
                                       auth_rest_sec=1800)

    def requests(self, symbols, since, now):
        return [Request(self.NAME, "alpaca_news", "", [("symbols", ",".join(b)), ("start", iso_utc(since))],
                        key_record="news/alpaca", symbols=b, since=since)
                for b in _batches(symbols, self.settings.batch_size)]

    def next_page(self, req, body):
        """A254: the same request with page_token = the answer's next_page_token, or None"""
        data = _loads(body)
        tok = sval(data, "next_page_token") if isinstance(data, dict) else ""
        if not tok:
            return None
        nxt = Request(req.source, req.label, req.url, req.params, req.headers, req.key_record, req.symbols, req.since)
        nxt.timeout_sec, nxt.connect_timeout_sec = req.timeout_sec, req.connect_timeout_sec
        had = False
        for i, (k, _) in enumerate(nxt.params):
            if k == "page_token":
                nxt.params[i] = (k, tok)
                had = True
        if not had:
            nxt.params.append(("page_token", tok))
        return nxt

    def parse(self, req, body, now):
        res = ParseResult()
        data = _loads(body)
        if not isinstance(data, dict):
            return ParseResult(False, "alpaca: unexpected answer")
        if sval(data, "message") and "news" not in data:
            return ParseResult(False, "alpaca: " + sval(data, "message"))
        wanted = {upper(s) for s in req.symbols}
        news = jget(data, "news")
        if not isinstance(news, list):
            return res
        for n in news:
            if not isinstance(n, dict):
                continue
            tickers = []
            syms = jget(n, "symbols")
            if isinstance(syms, list):
                tickers = [t for t in syms if isinstance(t, str) and (not wanted or upper(t) in wanted)]
            src = sor(n, "source", "alpaca").strip()
            all_lower = bool(src) and src == lower(src) and src != upper(src)
            it = make_item("alpaca", sval(n, "headline"), When.from_json(jget(n, "created_at")), tickers, sval(n, "url"),
                           sval(n, "summary"), py_title(src) if all_lower else src, "news", None, now)
            if it:
                it.source_id = sval(n, "id")
                res.items.append(it)
        return res


def _truthy(v):
    """Python truthiness of a JSON value, as the engine's sources read it"""
    return bool(v) if v is not None else False


def _text_of(v):
    if isinstance(v, str):
        return v
    if v is None:
        return ""
    return json.dumps(v, separators=(",", ":"), ensure_ascii=False)


def _bz_kind(channels):
    """the channel names decide analyst / press_release / news"""
    names = []
    if isinstance(channels, list):
        names = [sval(c, "name") if isinstance(c, dict) else _text_of(c) for c in channels]
    n = lower(" ".join(names))
    if "analyst" in n or "price target" in n or "upgrades" in n or "downgrades" in n:
        return "analyst"
    if "press release" in n:
        return "press_release"
    return "news"


def _bz_error(m):
    """an error text for the status file: one line, 200 characters at most, any token=... value cut out"""
    s = "".join(" " if c in "\n\r\t" else c for c in m)
    for k in ("token=", "apikey=", "api_key="):
        p = 0
        while True:
            p = lower(s).find(k, p)
            if p < 0:
                break
            a = p + len(k)
            e = a
            while e < len(s) and s[e] not in "& \"'":
                e += 1
            s = s[:a] + "..." + s[e:]
            p = a + 3
    return s[:200] + "..." if len(s) > 200 else s


class Benzinga(NewsSource):   # no-feeds-ok: the paid news API's reader (no host; the feeds table has its endpoint)
    """the paid news API, symbols in batches of 50 (tickers, pageSize 100, displayOutput abstract, dateFrom: the UTC
    day of `since`). Answer: a JSON array of stories {id, title, created, url, teaser, channels: [{name}], stocks:
    [{name}]}; an object is {"data"|"news": [...]} or an error ({"error"} / {"message"}), cut short and never with a
    key. Its 30 requests a minute is the shared rate limiter's entry (etc/rate_limits.json)."""
    NAME, TITLE, KIND = "benzinga", "Benzinga news API", BATCH   # no-feeds-ok: the source's name and title

    def __init__(self):
        # A247: an 8 s poll budget, a 15 s request timeout, a refused key rests 30 minutes. 12/24: each refusal in a row
        # doubles the rest (30 min, 1 h, 2 h, 4 h) up to 6 h, so a key refused for days is tried about 4 times a day,
        # and the staleness check tells it once a day (the alert news_key_refused_<source>). A good answer ends the rest at once.
        self.settings = SourceSettings(poll_sec=60, max_symbols=500, batch_size=50, stale_min=30, poll_budget_sec=8,
                                       request_timeout_sec=15, auth_rest_sec=1800, auth_rest_cap_sec=6 * 3600)

    def requests(self, symbols, since, now):
        return [Request(self.NAME, self.NAME + "_news", "", [("tickers", ",".join(b)), ("pageSize", "100"),
                                                             ("displayOutput", "abstract"), ("dateFrom", utc_day(since))],
                        key_record="news/" + self.NAME, symbols=b, since=since)
                for b in _batches(symbols, self.settings.batch_size)]

    def parse(self, req, body, now):
        res = ParseResult()
        who = self.NAME
        data = _loads(body)
        if data is None:
            return ParseResult(False, who + ": answer is not JSON")
        if isinstance(data, dict):
            if _truthy(data.get("error")) or _truthy(data.get("message")):
                return ParseResult(False, who + ": " + _bz_error(_text_of(data["error"] if _truthy(data.get("error"))
                                                                           else data["message"])))
            data = data["data"] if _truthy(data.get("data")) else data["news"] if _truthy(data.get("news")) else []
        if not isinstance(data, list):
            return res
        wanted = {upper(s) for s in req.symbols}
        for n in data:
            if not isinstance(n, dict):
                continue
            tickers = []
            stocks = jget(n, "stocks")
            if isinstance(stocks, list):
                for st in stocks:
                    t = jget(st, "name") if isinstance(st, dict) else st
                    if _truthy(t) and (not wanted or upper(_text_of(t)) in wanted):
                        tickers.append(_text_of(t))
            it = make_item(who, _text_of(jget(n, "title")), When.from_json(jget(n, "created")), tickers, sval(n, "url"),
                           sval(n, "teaser"), self.TITLE.split(" ")[0], _bz_kind(jget(n, "channels")), None, now)
            if it:
                it.source_id = sval(n, "id")
                res.items.append(it)
        return res


class Finnhub(NewsSource):
    """company news, per symbol. Answer: a JSON array of {headline, datetime (epoch s), url, summary, source}; an
    object is an error ({"error": ...})."""
    NAME, TITLE, KIND = "finnhub", "Finnhub company news", PER_SYMBOL

    def __init__(self):
        self.settings = SourceSettings(poll_sec=600, max_symbols=150, lookback_hours=72, stale_min=40)

    def requests(self, symbols, since, now):
        return [Request(self.NAME, "finnhub_news", "", [("symbol", s), ("from", utc_day(since)), ("to", utc_day(now + 86400))],
                        key_record="news/finnhub", symbols=[s], since=since) for s in symbols]

    def parse(self, req, body, now):
        res = ParseResult()
        try:
            data = json.loads(body)
        except ValueError:
            return ParseResult(False, "finnhub: not JSON")
        if isinstance(data, dict):
            why = data["error"] if isinstance(data.get("error"), str) else json.dumps(data, separators=(",", ":"),
                                                                                      ensure_ascii=False)
            return ParseResult(False, "finnhub: " + why[:200])
        if not isinstance(data, list) or not req.symbols:
            return res
        for n in data:
            if not isinstance(n, dict):
                continue
            src = n["source"] if isinstance(n.get("source"), str) and n["source"] else "Finnhub"
            it = make_item("finnhub", sval(n, "headline"), When.from_json(jget(n, "datetime")), req.symbols,
                           sval(n, "url"), sval(n, "summary"), src, "news", None, now)
            if it:
                it.source_id = sval(n, "id")
                res.items.append(it)
        return res


def csv_rows(text):
    """csv.DictReader rows (quoted fields, "" in quotes, CR LF or LF)"""
    rows, row, f = [], [], []
    q = anyc = False
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if q:
            if c == '"':
                if i + 1 < n and text[i + 1] == '"':
                    f.append('"')
                    i += 1
                else:
                    q = False
            else:
                f.append(c)
            i += 1
            continue
        if c == '"':
            q = anyc = True
        elif c == ",":
            row.append("".join(f))
            f = []
            anyc = True
        elif c in "\n\r":
            if c == "\r" and i + 1 < n and text[i + 1] == "\n":
                i += 1
            if anyc or f:
                row.append("".join(f))
                rows.append(row)
            row, f, anyc = [], [], False
        else:
            f.append(c)
            anyc = True
        i += 1
    if anyc or f:
        row.append("".join(f))
        rows.append(row)
    return rows


class Finviz(NewsSource):
    """the paid screener's news export, symbols in batches. Answer: CSV with a header (Title, Source, Date, Url,
    Category, Ticker); an HTML page means the token expired."""
    NAME, TITLE, KIND = "finviz", "Finviz Elite news export", BATCH

    def __init__(self):
        # A247/A254: a 25 s poll budget, a 15 s request timeout, a refused key rests 30 minutes
        self.settings = SourceSettings(poll_sec=60, max_symbols=400, batch_size=10, stale_min=30, poll_budget_sec=25,
                                       request_timeout_sec=15, auth_rest_sec=1800)

    def requests(self, symbols, since, now):
        return [Request(self.NAME, "finviz_news", "", [("t", ",".join(b))], key_record="news/finviz", symbols=b, since=since)
                for b in _batches(symbols, self.settings.batch_size)]

    def parse(self, req, body, now):
        res = ParseResult()
        text = body[1:] if body.startswith("﻿") else body
        a = text.lstrip(" \t\r\n")
        if a.startswith("<"):
            return ParseResult(False, "finviz: an HTML page instead of the CSV export (token expired or not Elite?)")
        rows = csv_rows(text)
        if not rows:
            return res
        head = rows[0]

        def col(r, k):
            for i, h in enumerate(head):
                if h == k:
                    return r[i] if i < len(r) else ""
            return ""
        wanted = {upper(s) for s in req.symbols}
        since_s = iso_utc(req.since)
        for r in rows[1:]:
            tickers = [upper(t.strip()) for t in col(r, "Ticker").split(",") if t.strip()]
            if wanted:
                if tickers:
                    tickers = [t for t in tickers if t in wanted]
                elif len(wanted) == 1:
                    tickers = [next(iter(wanted))]
            cat = lower(col(r, "Category"))
            it = make_item("finviz", col(r, "Title"), When.of_text(col(r, "Date")), tickers, col(r, "Url"), "",
                           col(r, "Source"), "press_release" if cat == "press release" else "news", None, now)
            if it and iso_utc(it.time) >= since_s:
                res.items.append(it)
        return res


class Google(NewsSource):
    """the news RSS search, per symbol: the " - <publisher>" end of a title is cut; a title must name the symbol."""
    NAME, TITLE, KIND = "google", "Google News RSS search", PER_SYMBOL

    def __init__(self):
        self.settings = SourceSettings(poll_sec=1800, max_symbols=40, stale_min=120)

    def requests(self, symbols, since, now):
        return [Request(self.NAME, "google_news", "", [("q", '"' + s + '" stock when:7d')], symbols=[s], since=since)
                for s in symbols]

    def parse(self, req, body, now):
        res = ParseResult()
        try:
            entries = parse_feed(body)
        except ValueError as e:
            return ParseResult(False, "google: " + str(e))
        if not req.symbols:
            return res
        sym = upper(req.symbols[0])
        for e in entries:
            t, pub = fget(e, "title"), fget(e, "source")
            suffix = " - " + pub
            if pub and t.endswith(suffix):
                t = t[:-len(suffix)]
            if not word_in(sym, t):
                continue
            it = make_item("google", t, When.from_json(e.get("time")), req.symbols, fget(e, "link"), "", pub, "news", None, now)
            if it:
                it.source_id = fget(e, "guid")
                res.items.append(it)
        return res


_AGO = re.compile(r"(\d+)\s+(minute|min|hour|hr|day|week)s?\s+ago", re.I | re.A)


class Nasdaq(NewsSource):
    """news by symbol. Answer: {"data": {"rows": [{title, url (a path), created, ago, publisher}]}, "status":
    {"rCode", "bCodeMessage"}}; "N units ago" is the time when given."""
    NAME, TITLE, KIND = "nasdaq", "Nasdaq.com news", PER_SYMBOL
    SITE = "https://www.nasdaq.com"   # article paths are made whole links (item data, never fetched)

    def __init__(self):
        # a free BACKUP of the news chain only: asked when the three paid sources all failed or rest. The top 20
        # watched symbols (no rotation), 10 s per request at most, the whole poll cut at 60 s
        self.settings = SourceSettings(poll_sec=600, max_symbols=20, rotate_symbols=False, request_timeout_sec=10,
                                       poll_deadline_sec=60, stale_min=40)

    def requests(self, symbols, since, now):
        return [Request(self.NAME, "nasdaq_news", "", [("q", lower(s) + "|stocks")], symbols=[s], since=since)
                for s in symbols]

    def parse(self, req, body, now):
        res = ParseResult()
        data = _loads(body)
        if not isinstance(data, dict):
            return ParseResult(False, "nasdaq: unexpected answer")
        status = data["status"] if isinstance(data.get("status"), dict) else {}
        has_data = isinstance(data.get("data"), dict) and bool(data["data"])
        rc = status.get("rCode")
        if "rCode" in status and rc is not None and (rc != 200 or isinstance(rc, bool)) and not has_data:
            what = status["bCodeMessage"] if "bCodeMessage" in status else status
            return ParseResult(False, "nasdaq: " + json.dumps(what, separators=(",", ":"), ensure_ascii=False))
        if not has_data or not isinstance(data["data"].get("rows"), list) or not req.symbols:
            return res
        for row in data["data"]["rows"]:
            if not isinstance(row, dict):
                continue
            url = sval(row, "url")
            if url.startswith("/"):
                url = self.SITE + url
            w = When.from_json(jget(row, "created"))
            a = row["ago"] if isinstance(row.get("ago"), str) else ""
            m = _AGO.search(a)
            if m:
                unit = lower(m.group(2))
                sec = 60 if unit in ("minute", "min") else 3600 if unit in ("hour", "hr") else 86400 if unit == "day" else 7 * 86400
                w = When.at(now - int(m.group(1)) * sec)
            pub = row["publisher"] if isinstance(row.get("publisher"), str) and row["publisher"] else "Nasdaq"
            it = make_item("nasdaq", sval(row, "title"), w, req.symbols, url, "", pub, "news", None, now)
            if it:
                res.items.append(it)
        return res


HALT_REASONS = {
    "T1": "news pending", "T2": "news released", "T3": "news and resumption times", "T5": "single stock pause",
    "T6": "extraordinary market activity", "T7": "quotation only period", "T8": "ETF halt",
    "T12": "more information requested", "H4": "non-compliance", "H9": "not current in filings",
    "H10": "SEC trading suspension", "H11": "regulatory concern", "LUDP": "volatility pause (LULD)",
    "LUDS": "volatility pause, straddle", "MWC1": "market wide circuit breaker", "M": "volatility pause",
    "IPO1": "IPO not yet trading", "D": "security deletion"}


class NasdaqHalts(NewsSource):
    """the exchange's trading halts RSS, market wide (times US Eastern). The title says the reason ("ABCD trading
    halted (T1 news pending)", ", resumed ... ET" once it trades again). A 403 blocks the feed 60 s, then 120, 240
    ... 900 s at most."""
    NAME, TITLE, KIND = "nasdaq_halts", "Nasdaq Trader trading halts", MARKET_WIDE
    PAGE = "https://www.nasdaqtrader.com/trader.aspx?id=TradeHalts"   # the halts page link of every item (data)

    def __init__(self):
        # poll_sec 20 (A113): one run of the every-minute job polls up to 3 times
        self.settings = SourceSettings(poll_sec=20, backoff_base_sec=60, backoff_cap_sec=900, stale_min=15,
                                       alert_after_failures=2)

    def requests(self, symbols, since, now):
        return [Request(self.NAME, "nasdaq_halts", "", [("feed", "tradehalts")], since=since)]

    def parse(self, req, body, now):
        res = ParseResult()
        try:
            entries = parse_feed(body)
        except ValueError as e:
            start = body[:120].replace("\n", " ").replace("\r", " ")
            return ParseResult(False, "nasdaq_halts: " + str(e) + " (answer began: " + start + ")")
        for e in entries:
            sym = (fget(e, "IssueSymbol") or fget(e, "title")).strip()
            code = fget(e, "ReasonCode").strip()
            when = (fget(e, "HaltDate").strip() + " " + fget(e, "HaltTime").strip()[:8]).strip()
            rd, rt = fget(e, "ResumptionDate").strip(), fget(e, "ResumptionTradeTime").strip()[:8]
            resume = " ".join(x for x in (rd, rt) if x)
            title = sym + " trading halted (" + code + " " + HALT_REASONS.get(code, "") + ")"
            title = title.replace(" )", ")", 1)
            if resume:
                title += ", resumed " + resume + " ET"
            item = make_item("nasdaq_halts", title, When.of_text(when), [sym], self.PAGE,
                             fget(e, "IssueName") + " (" + fget(e, "Market") + ")", "Nasdaq Trader", "halt", ["Halt"], now,
                             {"reason": code, "resumed": resume})
            if item:
                res.items.append(item)
        return res


_ITEM_TEXT = {
    "1.01": "material agreement", "1.02": "agreement ended", "1.03": "bankruptcy", "2.01": "acquisition or sale",
    "2.02": "results of operations", "2.03": "new debt", "2.04": "debt acceleration", "2.05": "restructuring costs",
    "2.06": "impairment", "3.01": "delisting notice", "3.02": "unregistered share sale",
    "3.03": "holder rights changed", "4.01": "auditor change", "4.02": "restatement", "5.01": "change in control",
    "5.02": "officer or director change", "5.03": "charter or bylaws change", "5.07": "shareholder vote",
    "7.01": "Reg FD disclosure", "8.01": "other events", "9.01": "exhibits"}
_ITEM_TAGS = {"2.02": ["Earnings"], "1.01": ["Product"], "2.01": ["M&A"], "5.01": ["M&A"], "5.02": ["Management"],
              "3.01": ["Regulatory"], "4.02": ["Regulatory"], "1.03": ["Legal"], "2.03": ["Capital"],
              "3.02": ["Capital", "Offering"]}


def form_tags(form_in, items):
    form = upper(form_in)
    tags = []
    if any(form.startswith(p) for p in ("S-1", "S-3", "424B1", "424B3", "424B4", "424B5")):
        tags = ["Capital", "Offering"]
    elif form.startswith("424B"):
        tags.append("Capital")
    if form.startswith("SC 13") or form.startswith("SCHEDULE 13"):
        tags.append("13D")
    for i in items:
        for t in _ITEM_TAGS.get(i, []):
            if t not in tags:
                tags.append(t)
    return tags


def what_of(items):
    return ", ".join(_ITEM_TEXT.get(i, "item " + i) for i in items if i != "9.01")


def ws_join(s):
    return " ".join(w for w in re.split(r"[ \t\n\v\f\r]+", s) if w)


_SEC_TITLE = re.compile("^([^\n\r\u2028\u2029]+?) - ([^\n\r\u2028\u2029]+?) \\((\\d{10})\\) \\(([^)]+)\\)", re.A)
_SEC_FORM = re.compile(r"(8-K|6-K|S-1|S-3|424B\d?|SC 13[DG]|SCHEDULE 13[DG])(/A)?", re.A)
_SEC_TAG = re.compile(r"<[^>]+>")
_SEC_ITEM = re.compile(r"Item (\d\.\d\d)", re.A)


class Sec(NewsSource):
    """the filings agency's latest filings, market wide: one Atom request per form (8-K, 6-K, S-1, S-3, 424B, SC 13D,
    SC 13G, and SCHEDULE 13D / 13G, the names they are filed under since 12/2024); "8-K - Name Inc. (0001234567) (Filer)" becomes "8-K Name Inc.: <what its items are>". The CIK -> ticker
    table is <data root>/news/sec/company_tickers.json (the first ticker of a CIK wins)."""
    NAME, TITLE, KIND = "sec", "SEC EDGAR latest filings (market wide)", MARKET_WIDE
    FORMS = ("8-K", "6-K", "S-1", "S-3", "424B", "SC 13D", "SC 13G", "SCHEDULE 13D", "SCHEDULE 13G")

    def __init__(self):
        # poll_sec 30 (A113): one run of the every-minute job polls twice
        self.settings = SourceSettings(poll_sec=30, stale_min=60, backoff_cap_sec=1800)
        self.by_cik = {}

    def set_data_root(self, root):
        from osa.core import json_io
        text = json_io.read_text(root + "/news/sec/company_tickers.json")
        doc = _loads(text) if text is not None else None
        self.by_cik = {}

        def row(r):
            if not isinstance(r, dict) or "cik_str" not in r or not isinstance(r.get("ticker"), str):
                return
            c = r["cik_str"]
            cik = 0
            if isinstance(c, (int, float)) and not isinstance(c, bool):
                cik = int(c)
            elif isinstance(c, str):
                m = re.match(r"\s*([+-]?\d+)", c)
                cik = int(m.group(1)) if m else 0
            if cik > 0 and cik not in self.by_cik:
                self.by_cik[cik] = upper(r["ticker"])
        if isinstance(doc, dict):
            for v in doc.values():
                row(v)
        elif isinstance(doc, list):
            for r in doc:
                row(r)

    def requests(self, symbols, since, now):
        return [Request(self.NAME, "sec_filings", "", [("type", f)], key_record="news/sec", since=since) for f in self.FORMS]

    def parse(self, req, body, now):
        res = ParseResult()
        try:
            entries = parse_feed(body)
        except ValueError as e:
            return ParseResult(False, "sec: " + str(e))
        if not self.by_cik and entries:
            return ParseResult(False, "sec: no company_tickers.json (CIK -> ticker)")
        for e in entries:
            m = _SEC_TITLE.search(fget(e, "title"))
            if not m:
                continue
            form = m.group(1).strip()
            if not _SEC_FORM.fullmatch(upper(form)):
                continue
            tick = self.by_cik.get(int(m.group(3)))
            if not tick:
                continue
            summary = _SEC_TAG.sub(" ", fget(e, "summary"))
            items = _SEC_ITEM.findall(summary)
            what = what_of(items)
            title = form + " " + py_title(m.group(2)) + (": " + what if what else "")
            item = make_item("sec", title, When.of_text(fget(e, "time")), [tick], fget(e, "link"), ws_join(summary),
                             "SEC EDGAR", "filing", form_tags(form, items), now, {"form": form, "role": m.group(4)})
            if item:
                item.source_id = fget(e, "id")
                res.items.append(item)
        return res


_EXCH = re.compile(r"\b(?:NASDAQ(?:\s*(?:GS|GM|CM))?|NYSE(?:\s*(?:American|MKT|Arca))?|AMEX|NYSEAMERICAN|CBOE|"
                   r"OTC(?:QB|QX|\s*Pink)?|OTC\s*Markets)\s*:\s*\$?([A-Z][A-Z0-9]{0,4}(?:\.[A-Z])?)\b", re.I | re.A)


def exchange_tickers(text):
    """the "(NASDAQ: ABCD)" tickers of a text, in order, once each"""
    out = []
    for m in _EXCH.finditer(text):
        t = upper(m.group(1))
        if t not in out:
            out.append(t)
    return out


class Wires(NewsSource):
    """press release wires, market wide: one request per feed, each its own label (one feed's 403 blocks only it);
    a release names its stock as "(NASDAQ: ABCD)"."""
    NAME, TITLE, KIND = "wires", "Press release wires (PR Newswire, Business Wire, GlobeNewswire)", MARKET_WIDE
    FEEDS = ("PR Newswire", "Business Wire", "GlobeNewswire")

    def __init__(self):
        # poll_sec 30 (A113): one run of the every-minute job polls twice
        self.settings = SourceSettings(poll_sec=30, stale_min=60, backoff_cap_sec=21600)

    def requests(self, symbols, since, now):
        return [Request(self.NAME, f, "", since=since) for f in self.FEEDS]

    def parse(self, req, body, now):
        res = ParseResult()
        try:
            entries = parse_feed(body)
        except ValueError as e:
            return ParseResult(False, "wires " + req.label + ": " + str(e))
        for e in entries:
            symbols = exchange_tickers(fget(e, "title") + " " + fget(e, "summary"))
            for c in e.get("categories") or []:
                if isinstance(c, str):
                    symbols += exchange_tickers(c)
            if not symbols:
                continue
            it = make_item("wires", fget(e, "title"), When.of_text(fget(e, "time")), symbols, fget(e, "link"),
                           fget(e, "summary"), req.label, "press_release", None, now)
            if it:
                it.source_id = fget(e, "guid")
                res.items.append(it)
        return res


class Massive(NewsSource):
    """ticker news, per symbol (A477; the wire add-on of this source is not ported). Answer: {"status": "OK", "results": [{title,
    published_utc, article_url, description, publisher: {name}}]}; status ERROR / NOT_AUTHORIZED, or an error without
    results, is an error. Limits: the first 25 of the watch list every 10 minutes, hourly while the market is closed.
    The twin reads saved answers only."""
    NAME, TITLE, KIND = "massive", "Massive ticker news", PER_SYMBOL

    def __init__(self):
        self.settings = SourceSettings(poll_sec=600, slow_poll_sec=3600, max_symbols=25, rotate_symbols=False,
                                       lookback_hours=72, request_timeout_sec=20, poll_deadline_sec=420, stale_min=90,
                                       auth_rest_sec=1800)

    def requests(self, symbols, since, now):
        return [Request(self.NAME, "massive_news", "", [("ticker", s), ("published_utc.gte", iso_utc(since)),
                                                        ("order", "desc"), ("sort", "published_utc"), ("limit", "50"),
                                                        ],
                        key_record="news/massive", symbols=[s], since=since) for s in symbols]

    def parse(self, req, body, now):
        res = ParseResult()
        data = _loads(body)
        if not isinstance(data, dict):
            return ParseResult(False, "massive: unexpected answer")
        st, why = sval(data, "status"), sval(data, "error")
        if st in ("ERROR", "NOT_AUTHORIZED") or ("results" not in data and why):
            return ParseResult(False, "massive: " + (why if why else sor(data, "message", st))[:200])
        rows = jget(data, "results")
        if not isinstance(rows, list) or not req.symbols:
            return res
        for n in rows:
            if not isinstance(n, dict):
                continue
            it = make_item("massive", sval(n, "title"), When.from_json(jget(n, "published_utc")), req.symbols,
                           sval(n, "article_url"), sval(n, "description"), sor(jget(n, "publisher"), "name", "Massive"),
                           "news", None, now)
            if it:
                it.source_id = sval(n, "id")
                res.items.append(it)
        return res


class Marketaux(NewsSource):
    """news, 20 symbols a request (A477). Answer: {"data": [{title, published_at, url, description, snippet, source,
    entities: [{symbol}]}]}; {"error": {message}} is an error. The free plan allows 25 requests a day: the budget is 24
    (max_requests_per_day), one request (20 symbols) every 30 minutes 04:00-15:00 US Eastern, 22 a day, 2 spare; no
    poll outside those hours. HTTP 402 is the plan's "used up" (quota_status): the day's budget is spent, one WARN, no
    retry until 04:00 the next day. The twin reads saved answers only."""
    NAME, TITLE, KIND = "marketaux", "Marketaux news", BATCH

    def __init__(self):
        # stale_min 900: the last answer is 14:30, the next 04:00: no "stale" in the quiet hours
        self.settings = SourceSettings(poll_sec=1800, slow_poll_sec=7200, max_requests_per_day=24, day_from_min=4 * 60,
                                       day_to_min=15 * 60, quota_status=402, max_symbols=20, batch_size=20,
                                       rotate_symbols=False, lookback_hours=48, request_timeout_sec=20,
                                       stale_min=900, auth_rest_sec=7200)

    def requests(self, symbols, since, now):
        return [Request(self.NAME, "marketaux_news", "", [("symbols", ",".join(b)), ("filter_entities", "true"),
                                                          ("language", "en"), ("published_after", iso_utc(since)[:16]),
                                                          ],
                        key_record="news/marketaux", symbols=b, since=since)
                for b in _batches(symbols, self.settings.batch_size)]

    def parse(self, req, body, now):
        res = ParseResult()
        data = _loads(body)
        if not isinstance(data, dict):
            return ParseResult(False, "marketaux: unexpected answer")
        err = jget(data, "error")
        if err is not None:
            t = sval(err, "message") if isinstance(err, dict) else json.dumps(err, separators=(",", ":"),
                                                                              ensure_ascii=False)
            return ParseResult(False, "marketaux: " + t[:200])
        wanted = {upper(s) for s in req.symbols}
        rows = jget(data, "data")
        if not isinstance(rows, list):
            return res
        for n in rows:
            if not isinstance(n, dict):
                continue
            tickers = []
            ents = jget(n, "entities")
            if isinstance(ents, list):
                for e in ents:
                    t = sval(e, "symbol") if isinstance(e, dict) else ""
                    if t and (not wanted or upper(t) in wanted):
                        tickers.append(t)
            if not tickers:
                continue
            it = make_item("marketaux", sval(n, "title"), When.from_json(jget(n, "published_at")), tickers,
                           sval(n, "url"), sor(n, "description", sval(n, "snippet")), sor(n, "source", "Marketaux"),
                           "news", None, now)
            if it:
                it.source_id = sval(n, "uuid")
                res.items.append(it)
        return res


_MAKERS = {"massive": Massive, "marketaux": Marketaux, "finnhub": Finnhub, "nasdaq": Nasdaq, "finviz": Finviz, "google": Google, "sec": Sec,
           "nasdaq_halts": NasdaqHalts, "wires": Wires, "alpaca": Alpaca, Benzinga.NAME: Benzinga}   # no-feeds-ok: the source table
SOURCE_NAMES = ["nasdaq_halts", "sec", "wires", "finviz", Benzinga.NAME,   # no-feeds-ok: the poll order
                "alpaca", "finnhub", "nasdaq", "google", "massive", "marketaux"]   # no-feeds-ok: the poll order


def make_source(name):
    m = _MAKERS.get(name)
    return m() if m else None


def source_names():
    """the sources, in poll order"""
    return list(SOURCE_NAMES)
