# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The per-ticker reads of the OSA TAM detailed reports and of the OSA FAM company fundamentals from Alpaca, Finviz Elite
and SEC EDGAR, in Python: the port of osa_prod's cpp/osa_ticker_reader (osa_public is Python; osa_prod docs/
DEVELOPMENT_MODEL.md). The same requests (byte for byte the same URLs) and the same answers; osa_prod's
cpp/osa_ticker_reader/README.md has the op -> source -> column table.

    reader = TickerReaderPort({"retries": 3, "wait": 2.0, "request_delay": 2.0}, feed='paid')
    reader.handle({"op": "history", "symbol": "AAPL", "period": "1y", "interval": "1d"})   # one answer (a dict)

    python3 -m get_market_data.osa_ticker_reader [--feed paid|free]      the binary's JSON-lines protocol on stdio
        line 1: {"retries": 3, "wait": 2.0, "request_delay": 2.0} -> {"ready": true}; then one request per line, one
        answer per line (history, options, chain, news, upgrades, calendar, info, profile, splits, balance, income);
        {"quit": true} ends it. A failure answers {"error", "type"}; every answer carries {"throttle": {"requests",
        "slept"}}.

ticker_reader.TickerReader runs it in process (PortReader) in the C++ reader's place when OSA_TICKER_READER=on
(opt-in, as OSA_MARKET_READER=on: osa_public's default stays yfinance only, so a dev process never starts paid
downloads); the data feeds switch ($OSA_DATA/flags/data_feeds, OSA_DATA_FEEDS) then orders the two readers as
osa_prod's cpp/osa_hold/yahoo_serve.h: paid = this reader first, yfinance the backup; free = yfinance first, this
reader --feed free (SEC EDGAR balance / income only) the backup.

The feed: the argument, else "feed" in line 1, else the data feeds switch. Keys only from the environment
(APCA_API_KEY_ID / APCA_API_SECRET_KEY as headers, FINVIZ_AUTH_TOKEN in the export URL, OSA_SEC_USER_AGENT for the
EDGAR contact): never in a log line or a fixture; error texts redact them. Tests: OSA_TICKER_READER_HTTP_RECORD=DIR
keeps every HTTP body, OSA_TICKER_READER_HTTP_REPLAY=DIR answers from those files (no network): the files of
osa_prod's automate/tests/ticker_reader/http (named by the FNV-1a hash of the URL with auth=X for the Finviz token).
OSA_TICKER_READER_NOW=EPOCH fixes the clock; OSA_TICKER_READER_CACHE=DIR holds company_tickers.json (default
$OSAvar, else $OSA_DATA/var, osa_ticker_reader/). The clock is US Eastern whatever TZ the process has.

Differences from the binary, by design: the error texts of a failed HTTP request or of a body that is not JSON are
Python's (urllib / json) where the binary gives libcurl's / nlohmann's; the answers and the error types are the same.

NOTICE: Rules based estimate from public market data. It is not financial advice.
"""

from __future__ import annotations

import datetime
import json
import math
import os
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from zoneinfo import ZoneInfo

from . import alpaca_reader as AR

ET = ZoneInfo('America/New_York')
UTC = datetime.timezone.utc
EXPORT_URL = 'https://elite.finviz.com/export'
BARS_URL = 'https://data.alpaca.markets/v2/stocks/bars'
CHUNK = 100
NEWS_ITEMS = 10
EPOCH = datetime.date(1970, 1, 1)


def enabled(env=None) -> bool:
    """The opt-in: OSA_TICKER_READER=on (1, yes). Any other value is osa_prod's binary path (a parity run)."""
    env = os.environ if env is None else env
    return (env.get('OSA_TICKER_READER') or '').strip().lower() in ('on', '1', 'yes')


# ----------------------------------------------------------------------------------------------- errors
class ReaderError(Exception):
    type_name = 'RuntimeError'


class DataError(ReaderError):
    type_name = 'DataError'


class Unavailable(ReaderError):
    type_name = 'Unavailable'


class FetchError(ReaderError):
    type_name = 'FetchError'

    def __init__(self, message: str, status: int = 0):
        super().__init__(message)
        self.status = status


class JsonError(ReaderError):
    type_name = 'JSONDecodeError'


def type_name(e: BaseException) -> str:
    if isinstance(e, ReaderError):
        return e.type_name
    if isinstance(e, (json.JSONDecodeError, TypeError, KeyError)):
        return 'JSONDecodeError'                    # nlohmann's parse / type errors
    if isinstance(e, ValueError):
        return 'ValueError'
    return 'RuntimeError'


# ----------------------------------------------------------------------------------------------- small helpers
def env(k: str) -> str:
    return os.environ.get(k) or ''


def secret(k: str) -> str:
    return (os.environ.get(k) or '').strip(' \t\r\n')


def trim(s: str) -> str:
    return s.strip(' \t\r\n')


def now_epoch() -> int:
    n = env('OSA_TICKER_READER_NOW')
    if n:
        m = re.match(r'\s*([+-]?\d+)', n)          # std::stoll
        if m:
            return int(m.group(1))
    return int(time.time())


def dnum(y: int, m: int, d: int) -> int:
    return (datetime.date(y, m, d) - EPOCH).days


def ymd(day: int) -> str:
    return (EPOCH + datetime.timedelta(days=day)).isoformat()


def et_day_of(t: int) -> int:
    return (datetime.datetime.fromtimestamp(t, ET).date() - EPOCH).days


def iso_utc(t: int) -> str:
    return datetime.datetime.fromtimestamp(t, UTC).strftime('%Y-%m-%dT%H:%M:%SZ')


def day_num(t: str) -> int:
    """sscanf("%d-%d-%d") -> dnum; 0 when it does not read."""
    m = re.match(r'\s*([+-]?\d+)-\s*([+-]?\d+)-\s*([+-]?\d+)', t or '')
    if not m:
        return 0
    try:
        return dnum(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return 0


_NUM = re.compile(r'\s*([+-]?(?:(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?|inf(?:inity)?|nan))', re.I)


def stod(s: str) -> float:
    """std::stod: the longest number at the start (leading spaces skipped); ValueError when there is none."""
    m = _NUM.match(s)
    if not m:
        raise ValueError(s)
    return float(m.group(1))


def strtod_whole(s: str) -> float:
    """strtod that must read the whole text (parse_number); NaN otherwise."""
    m = _NUM.match(s)
    if not m or m.end() != len(s) or (s[:1].isspace()):
        return math.nan
    return float(m.group(1))


def parse_number(t: str) -> float:
    """osafetch::parse_number (Finviz cells: 1.2K, 3.4M, 5%, $12, 1,234)."""
    o = trim(t).replace(',', '').replace('$', '')
    if o in ('', '-', '--', 'N/A', 'NA', 'nan', 'NaN', 'None'):
        return math.nan
    scale = 1.0
    if o.endswith('%'):
        o, scale = o[:-1], 0.01
    elif o[-1] in 'KMBT':
        scale = {'K': 1e3, 'M': 1e6, 'B': 1e9, 'T': 1e12}[o[-1]]
        o = o[:-1]
    v = strtod_whole(o)
    return v * scale


def isnum(x) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool)


def jnum(o, k: str) -> float:
    if not isinstance(o, dict) or k not in o:
        return math.nan
    v = o[k]
    if isnum(v):
        return float(v)
    if isinstance(v, str):
        try:
            return stod(v)
        except ValueError:
            return math.nan
    return math.nan


def jstr(o, k: str) -> str:
    v = o.get(k) if isinstance(o, dict) else None
    return v if isinstance(v, str) else ''


def jobj(o, k: str) -> dict:
    """j.value(k, json::object()) on an object."""
    v = o.get(k, {}) if isinstance(o, dict) else {}
    return v if v is not None else None


def finite(x) -> bool:
    return isinstance(x, float) and math.isfinite(x) or (isnum(x) and not isinstance(x, float))


def num_or_null(x):
    return x if isinstance(x, (int, float)) and math.isfinite(x) else None


def llround(v: float) -> int:
    return int(math.floor(abs(v) + 0.5)) * (1 if v >= 0 else -1)


def fmt_g(x: float) -> str:
    return '%g' % x


def csv_rows(text: str) -> list:
    """osafetch::csv_rows: quoted fields, CR dropped, an empty line skipped."""
    out, rec, f = [], [], []
    q = any_ = False
    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        if q:
            if ch == '"':
                if i + 1 < n and text[i + 1] == '"':
                    f.append('"')
                    i += 1
                else:
                    q = False
            else:
                f.append(ch)
            i += 1
            continue
        if ch == '"':
            q = any_ = True
        elif ch == ',':
            rec.append(''.join(f))
            f = []
            any_ = True
        elif ch == '\r':
            pass
        elif ch == '\n':
            rec.append(''.join(f))
            f = []
            if not (len(rec) == 1 and rec[0] == ''):
                out.append(rec)
            rec = []
            any_ = False
        else:
            f.append(ch)
            any_ = True
        i += 1
    if any_ or f or rec:
        rec.append(''.join(f))
        out.append(rec)
    return out


def fixture_key_url(url: str) -> str:
    return re.sub(r'([?&])auth=[^&]*', r'\1auth=X', url)


def fnv(s: str) -> str:
    return AR.fnv_hex(s)


def query(q: list) -> str:
    return AR.query(q)


def redact(text: str, secrets) -> str:
    return AR.redact(text, secrets)


def logw(level: str, m: str) -> None:
    stamp = datetime.datetime.now(ET).strftime('%Y-%m-%d %H:%M:%S')
    print(f"{stamp} {level} [osa_ticker_reader] {m}", file=sys.stderr, flush=True)


# NYSE calendar (fetch_common.h's holidays, OSA_MARKET_CLOSED too)
def _wday(n: int) -> int:
    return (n + 3) % 7


def _easter(year: int) -> int:
    a, b, c = year % 19, year // 100, year % 100
    d, e, f = b // 4, b % 4, (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    lv = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * lv) // 451
    return dnum(year, (h + lv - 7 * m + 114) // 31, (h + lv - 7 * m + 114) % 31 + 1)


def _nth(y, mo, wd, n):
    f = dnum(y, mo, 1)
    return f + ((wd - _wday(f)) % 7 + 7) % 7 + 7 * (n - 1)


def _last(y, mo, wd):
    last = (dnum(y + 1, 1, 1) if mo == 12 else dnum(y, mo + 1, 1)) - 1
    return last - ((_wday(last) - wd) % 7 + 7) % 7


def _observed(d):
    w = _wday(d)
    return d - 1 if w == 5 else d + 1 if w == 6 else d


def holidays(y: int) -> set:
    s = set()
    ny = dnum(y, 1, 1)
    if _wday(ny) != 5:
        s.add(_observed(ny))
    s |= {_nth(y, 1, 0, 3), _nth(y, 2, 0, 3), _easter(y) - 2, _last(y, 5, 0)}
    if y >= 2022:
        s.add(_observed(dnum(y, 6, 19)))
    s |= {_observed(dnum(y, 7, 4)), _nth(y, 9, 0, 1), _nth(y, 11, 3, 4), _observed(dnum(y, 12, 25))}
    for t in (env('OSA_MARKET_CLOSED') or '').split(','):
        m = re.match(r'\s*(\d+)-(\d+)-(\d+)', t)
        if m and int(m.group(1)) == y:
            try:
                s.add(dnum(int(m.group(1)), int(m.group(2)), int(m.group(3))))
            except ValueError:
                pass
    return s


def is_trading_day(d: int) -> bool:
    return _wday(d) < 5 and d not in holidays((EPOCH + datetime.timedelta(days=d)).year)


def period_first_day(period: str, now: int) -> int:
    """alpaca_bars.h period_first_day (day numbers); -1 when Alpaca can't answer the period."""
    today = et_day_of(now)
    t = EPOCH + datetime.timedelta(days=today)
    if period == 'ytd':
        return dnum(t.year, 1, 1)
    m = re.fullmatch(r'(\d+)(d|wk|mo|y)', period or '')
    if not m:
        return -1
    n, unit = int(m.group(1)), m.group(2)
    if unit == 'd':
        d, got = today, 0
        while True:
            if is_trading_day(d):
                got += 1
                if got >= n:
                    return d
            d -= 1
    if unit == 'wk':
        return today - 7 * n
    months = n if unit == 'mo' else 12 * n
    total = t.year * 12 + (t.month - 1) - months
    ny, nm = total // 12, total % 12 + 1
    mdays = [31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31]
    lim = mdays[nm - 1] + (1 if nm == 2 and ((ny % 4 == 0 and ny % 100 != 0) or ny % 400 == 0) else 0)
    return dnum(ny, nm, min(t.day, lim)) - 1


def et_epoch(day: int, hour: int, minute: int) -> int:
    d = EPOCH + datetime.timedelta(days=day)
    return int(datetime.datetime(d.year, d.month, d.day, hour, minute, tzinfo=ET).timestamp())


TIMEFRAMES = {'1m': '1Min', '5m': '5Min', '15m': '15Min', '30m': '30Min', '1d': '1Day'}


def alpaca_symbol(s: str) -> str:
    return AR.alpaca_symbol(s)


def data_feeds_mode() -> str:
    from .ticker_reader import data_feeds_mode as mode
    return mode()


# ----------------------------------------------------------------------------------------------- HTTP
class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def _secret_header(headers: dict) -> bool:
    for k in headers:
        lk = k.lower()
        if 'key' in lk or 'secret' in lk or 'auth' in lk or 'token' in lk or lk.startswith('apca-'):
            return True
    return False


def http_get(url: str, headers: dict, timeout: float, secrets) -> str:
    """One HTTPS GET (fetch_common.h http_get): no redirect when a header carries a secret, User-Agent osa_fetch/1.0
    unless one is given; FetchError("HTTP <status>: <body>"), "timeout: ...", "network: ..." with the secrets
    redacted."""
    h = {'User-Agent': 'osa_fetch/1.0', **headers}
    req = urllib.request.Request(url, headers=h)
    opener = urllib.request.build_opener(_NoRedirect) if _secret_header(headers) else urllib.request.build_opener()
    try:
        with opener.open(req, timeout=timeout) as resp:
            body = resp.read().decode('utf-8', 'replace')
            st = resp.status
    except urllib.error.HTTPError as e:
        try:
            body = e.read().decode('utf-8', 'replace')
        except Exception:      # noqa: BLE001
            body = ''
        if 300 <= e.code < 400:
            raise FetchError(f"HTTP {e.code}: redirect not followed", e.code) from None
        raise FetchError(redact(f"HTTP {e.code}: {body[:200]}", secrets), e.code) from None
    except (TimeoutError, OSError) as e:
        if isinstance(e, TimeoutError) or 'timed out' in str(e):
            raise FetchError(redact(f"timeout: {e}", secrets)) from None
        raise FetchError(redact(f"network: {getattr(e, 'reason', e)}", secrets)) from None
    if st >= 300:
        raise FetchError(f"HTTP {st}: redirect not followed", st)
    return body


class Throttle:
    """One for the run: request_delay seconds between the starts of two requests (ticker_serve's throttle)."""

    def __init__(self, delay: float = 0.0):
        self.delay, self.last, self.slept, self.requests = delay, -1.0, 0.0, 0

    def wait(self, min_gap: float = 0.0) -> None:
        gap, now = max(self.delay, min_gap), time.monotonic()
        start = max(now, self.last + gap) if self.last >= 0 and gap > 0 else now
        self.last = start
        self.requests += 1
        if start > now:
            self.slept += start - now
            time.sleep(start - now)


# ----------------------------------------------------------------------------------------------- the reader
_GRADE_VERB = re.compile(r'\b(Upgrades|Downgrades|Maintains|Reiterates|Initiates Coverage [Oo]n|Initiates|Resumes Coverage '
                         r'[Oo]n|Assumes Coverage [Oo]n|Reinstates Coverage [Oo]n|Raises|Lowers|Cuts|Boosts|Adjusts|Trims|'
                         r'Lifts)\b')
_PT = re.compile(r'\b[Pp]rice [Tt]arget\b')
# ECMAScript '$' is the end of the input and '.' no line terminator: \Z and [^\n\r  ]
_DOT = '[^\\n\\r\\u2028\\u2029]'
_TO = re.compile(r'\bto (' + _DOT + r'+?)(?: [Ff]rom (' + _DOT + r'+?))?(?:,|;|\Z)')
_MAIN = re.compile(r'^\s*(' + _DOT + r'+?)\s+(?:[Rr]ating\s+)?[Oo]n\b')
_PT_ANY = re.compile(r'[Pp]rice [Tt]arget')
_COVER = re.compile(r'\b[Rr]ating\b|\b[Cc]overage\b')
_WITH = re.compile(r'[Ww]ith (?:an? )?(' + _DOT + r'+?)(?: [Rr]ating)?(?:,|;|\Z)')
_PT_VERB = re.compile(r'\b(Raises|Lowers|Cuts|Boosts|Maintains|Announces|Sets|Adjusts)\b[^,;]*[Pp]rice [Tt]arget')
_PT_TO = re.compile(r'\bto \$([\d,]+(?:\.\d+)?)')
_PT_AT = re.compile(r'\b(?:of|at|Maintains) \$([\d,]+(?:\.\d+)?)')
_PT_FIG = re.compile(r'\$([\d,]+(?:\.\d+)?) [Pp]rice [Tt]arget')
_PT_FROM = re.compile(r'\b[Ff]rom \$([\d,]+(?:\.\d+)?)')
_RATING_END = re.compile(r'\s+[Rr]ating\Z')


def money(s: str) -> float:
    try:
        return stod(s.replace(',', ''))
    except ValueError:
        return math.nan


def grade_clean(s: str) -> str:
    return trim(_RATING_END.sub('', s))


def parse_grade(h: str):
    """The analyst action of a headline: (firm, to, from, action, pt_action, pt, prior), None when it is none."""
    m = _GRADE_VERB.search(h)
    if not m:
        return None
    firm = trim(h[:m.start()])
    v, rest = m.group(1), h[m.end():]
    if not firm or len(firm.encode()) > 60:
        return None
    pt_on = bool(_PT.search(h))
    to = frm = action = pt_action = ''
    pt = prior = math.nan
    if v in ('Upgrades', 'Downgrades'):
        action = 'up' if v == 'Upgrades' else 'down'
        x = _TO.search(rest)
        if x:
            to = grade_clean(x.group(1))
            if x.group(2) is not None:
                frm = grade_clean(x.group(2))
    elif v in ('Maintains', 'Reiterates'):
        action = 'main' if v == 'Maintains' else 'reit'
        x = _MAIN.search(rest)
        if x and '$' not in x.group(1) and not _PT_ANY.search(x.group(1)):
            to = grade_clean(x.group(1))
        if not to and not pt_on:
            return None
        frm = to
    elif v.startswith(('Initiates', 'Resumes', 'Assumes', 'Reinstates')):
        if v == 'Initiates' and not _COVER.search(rest) and not pt_on:
            return None
        action = 'init'
        x = _WITH.search(rest)
        if x:
            to = grade_clean(x.group(1))
    else:
        if not pt_on:
            return None
        action = 'main'
        pt_action = 'Raises' if v in ('Raises', 'Boosts', 'Lifts') else 'Adjusts' if v == 'Adjusts' else 'Lowers'
    if pt_on:
        if not pt_action:
            x = _PT_VERB.search(h)
            if x:
                a = x.group(1)
                pt_action = {'Cuts': 'Lowers', 'Boosts': 'Raises', 'Sets': 'Announces'}.get(a, a)
        x = _PT_TO.search(h) or _PT_AT.search(h) or _PT_FIG.search(h)
        if x:
            pt = money(x.group(1))
        x = _PT_FROM.search(h)
        if x:
            prior = money(x.group(1))
    return firm, to, frm, action, pt_action, pt, prior


BALANCE_ROWS = [
    ('Total Assets', ['Assets']),
    ('Current Assets', ['AssetsCurrent', 'CurrentAssets']),
    ('Current Liabilities', ['LiabilitiesCurrent', 'CurrentLiabilities']),
    ('Total Liabilities Net Minority Interest', ['Liabilities']),
    ('Stockholders Equity', ['StockholdersEquity', 'EquityAttributableToOwnersOfParent']),
    ('Total Equity Gross Minority Interest', ['StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest',
                                              'Equity']),
    ('Retained Earnings', ['RetainedEarningsAccumulatedDeficit', 'RetainedEarnings']),
    ('Cash And Cash Equivalents', ['CashAndCashEquivalentsAtCarryingValue', 'CashAndCashEquivalents'])]
INCOME_ROWS = [
    ('Total Revenue', ['Revenues', 'RevenueFromContractWithCustomerExcludingAssessedTax', 'SalesRevenueNet',
                       'RevenueFromContractWithCustomerIncludingAssessedTax', 'Revenue']),
    ('Gross Profit', ['GrossProfit']),
    ('Operating Income', ['OperatingIncomeLoss', 'ProfitLossFromOperatingActivities']),
    ('Pretax Income', ['IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest',
                       'IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquityMethodInvestments',
                       'ProfitLossBeforeTax']),
    ('Interest Expense', ['InterestExpense', 'InterestExpenseNonoperating', 'FinanceCosts']),
    ('Net Income', ['NetIncomeLoss', 'ProfitLossAttributableToOwnersOfParent', 'ProfitLoss'])]
CHAIN_COLUMNS = ['contractSymbol', 'lastTradeDate', 'strike', 'lastPrice', 'bid', 'ask', 'change', 'percentChange',
                 'volume', 'openInterest', 'impliedVolatility', 'inTheMoney', 'contractSize', 'currency']
CHAIN_DTYPES = ['str', 'datetime64[s, UTC]', 'float64', 'float64', 'float64', 'float64', 'float64', 'float64',
                'float64', 'int64', 'float64', 'bool', 'str', 'str']
EXCHANGES = {'NASD': 'NMS', 'NYSE': 'NYQ', 'AMEX': 'ASE', 'ARCA': 'PCX', 'CBOE': 'BTS'}


def frame(cols, dtypes, rows) -> dict:
    return {'columns': list(cols), 'dtypes': list(dtypes), 'rows': rows}


def utc_text(t: str) -> str:
    """'2026-11-13T18:16:18.000997459Z' -> '2026-11-13 18:16:18+00:00'."""
    return '' if len(t) < 19 else t[:10] + ' ' + t[11:19] + '+00:00'


def us_date(t: str) -> str:
    """'11/2/2026 4:30:00 PM' or '11/12/2026' -> '2026-11-02' (sscanf %d/%d/%d)."""
    m = re.match(r'\s*([+-]?\d+)/\s*([+-]?\d+)/\s*([+-]?\d+)', t)
    if not m:
        return ''
    mo, d, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
    if mo < 1 or mo > 12 or d < 1 or d > 31:
        return ''
    return '%04d-%02d-%02d' % (y, mo, d)


def typed(v: float, integer: bool) -> dict:
    if not math.isfinite(v):
        return {'v': None, 't': 'NoneType'}
    if integer:
        return {'v': llround(v), 't': 'int'}
    return {'v': v, 't': 'float'}


def ratio_text(r: float) -> str:
    return f"{fmt_g(r)}:1" if r >= 1 else f"1:{fmt_g(1 / r)}"


def report_form(f: str) -> bool:
    return f.startswith(('10-Q', '10-K', '20-F', '40-F'))


class TickerReaderPort:
    """One reader process's state (osa_ticker_reader's globals): the throttle, the retries, the caches, the feed."""

    def __init__(self, first: dict | None = None, feed: str = ''):
        first = first if isinstance(first, dict) else {}
        self.rec_dir = env('OSA_TICKER_READER_HTTP_RECORD')
        self.rep_dir = env('OSA_TICKER_READER_HTTP_REPLAY')
        self.retries = int(first.get('retries', 3)) if isnum(first.get('retries', 3)) else 3
        w = first.get('wait', 2.0)
        self.retry_wait = float(w) if isnum(w) else 2.0
        d = first.get('request_delay', 2.0)
        self.throttle = Throttle(max(0.0, float(d) if isnum(d) else 2.0))
        mode = feed or (first['feed'] if isinstance(first.get('feed'), str) else '') or data_feeds_mode()
        self.feed_mode = 'free' if mode == 'free' else 'paid'
        self.contracts_cache: dict = {}
        self.spot_cache: dict = {}
        self.news_cache: dict = {}
        self.finviz_cache: dict = {}
        self.splits_cache: dict = {}
        self.cik_map: dict = {}
        self.facts_cache: dict = {}

    # ---- HTTP: the hooks (replay / record, the throttle) and the retries
    def _get_once(self, url: str, headers: dict, secrets, timeout: float) -> str:
        if self.rep_dir:
            k = fixture_key_url(url)
            p = Path(self.rep_dir) / (fnv(k) + '.body')
            try:
                return p.read_bytes().decode('utf-8', 'replace')
            except OSError:
                raise FetchError('no fixture for ' + k) from None
        self.throttle.wait(0.25 if 'sec.gov/' in url else 0.0)
        body = http_get(url, headers, timeout, secrets)
        if self.rec_dir:
            os.makedirs(self.rec_dir, exist_ok=True)
            k = fixture_key_url(url)
            h = fnv(k)
            AR.atomic_write(os.path.join(self.rec_dir, h + '.body'), body)
            with open(os.path.join(self.rec_dir, 'index.txt'), 'a', encoding='utf-8') as fh:
                fh.write(f"{h} {k}\n")
        return body

    def get(self, url: str, headers: dict, secrets, timeout: float = 30) -> str:
        wait = self.retry_wait
        attempt = 0
        while True:
            try:
                return self._get_once(url, headers, secrets, timeout)
            except FetchError as e:
                st = e.status
                fatal = bool(self.rep_dir) or (400 <= st < 500 and st != 429)
                if fatal or attempt >= self.retries:
                    raise
                logw('WARNING', redact(str(e), secrets) + f", retry {attempt + 1} of {self.retries} in {int(wait)}s")
                time.sleep(wait)
                wait *= 2
                attempt += 1

    def keys(self):
        k, s = secret('APCA_API_KEY_ID'), secret('APCA_API_SECRET_KEY')
        if self.rep_dir:                            # a replay sends nothing: the key names only need a value
            k, s = k or 'replay', s or 'replay'
        return k, s

    def alpaca(self, url: str):
        k, s = self.keys()
        if not self.rep_dir and (not k or not s):
            raise Unavailable('no Alpaca keys (APCA_API_KEY_ID / APCA_API_SECRET_KEY)')
        body = self.get(url, {'APCA-API-KEY-ID': k, 'APCA-API-SECRET-KEY': s, 'Accept': 'application/json'}, [k, s])
        return json.loads(body)

    @staticmethod
    def asym(symbol: str) -> str:
        a = alpaca_symbol(symbol)
        if not a:
            raise Unavailable(symbol + ' is not an Alpaca symbol')
        return a

    # ---- history (alpaca_bars.h history_many, one symbol)
    def history_many(self, symbols, period, interval, prepost, now, feed='sip', timeout=15.0):
        """(bars {symbol: [(t, day, o, h, l, c, v)]}, missing, error)."""
        bars, missing = {}, []
        tf = TIMEFRAMES.get(interval, '')
        first = period_first_day(period, now)
        names = {}
        for s in symbols:
            a = alpaca_symbol(s)
            if a:
                names[a] = s
            else:
                missing.append(s)
        names = dict(sorted(names.items(), key=lambda kv: kv[0].encode()))
        if not tf or first < 0:
            return {}, missing + list(names.values()), f"interval {interval} / period {period} not on Alpaca"
        key, sec = self.keys()
        if not key or not sec:
            return {}, missing + list(names.values()), 'no Alpaca keys'
        start = et_epoch(first, 0 if tf == '1Day' else 4, 0)
        keys = list(names)
        raw: dict = {}
        stock_feed = 'iex' if data_feeds_mode() == 'free' else feed
        try:
            for i in range(0, len(keys), CHUNK):
                syms = ','.join(keys[i:i + CHUNK])
                token = ''
                for _page in range(200):
                    q = [('symbols', syms), ('timeframe', tf), ('start', iso_utc(start)), ('limit', '10000'),
                         ('feed', stock_feed), ('adjustment', 'all'), ('sort', 'asc')]
                    if token:
                        q.append(('page_token', token))
                    # one GET through the hooks (replay / throttle), no retry of its own (op_history retries)
                    doc = json.loads(self._get_once(BARS_URL + '?' + query(q),
                                                    {'APCA-API-KEY-ID': key, 'APCA-API-SECRET-KEY': sec,
                                                     'Accept': 'application/json'}, [key, sec], timeout))
                    if isinstance(doc.get('bars'), dict):
                        for s in sorted(doc['bars'], key=lambda x: x.encode()):
                            if isinstance(doc['bars'][s], list):
                                raw.setdefault(s, []).extend(doc['bars'][s])
                    token = doc['next_page_token'] if isinstance(doc.get('next_page_token'), str) else ''
                    if not token:
                        break
        except Exception as e:      # noqa: BLE001 - the caller falls back for all
            return {}, list(symbols), redact(str(e), [key, sec])
        for a, ysym in names.items():
            keyed = {}
            for r in raw.get(a, []):
                ts = r.get('t', '') if isinstance(r.get('t', ''), str) else ''
                try:
                    t = int(datetime.datetime.strptime(ts[:19], '%Y-%m-%dT%H:%M:%S').replace(tzinfo=UTC).timestamp())
                except ValueError:
                    continue
                o, h, lo, c = (float(r.get(k, 0.0)) for k in ('o', 'h', 'l', 'c'))
                v = int(float(r['v'])) if isnum(r.get('v')) else 0
                day = et_day_of(t)
                b = (t, day, o, h, lo, c, v)
                if tf == '1Day':
                    keyed[day] = b
                    continue
                x = datetime.datetime.fromtimestamp(t, ET)
                mins = x.hour * 60 + x.minute
                lo_m, hi_m = (240, 1200) if prepost else (570, 960)
                if lo_m <= mins < hi_m:
                    keyed[t] = b
            if not keyed:
                missing.append(ysym)
                continue
            bars[ysym] = [keyed[k] for k in sorted(keyed)]
        return bars, missing, ''

    def op_history(self, symbol: str, period: str, interval: str) -> dict:
        self.asym(symbol)
        now = now_epoch()
        wait = self.retry_wait
        attempt = 0
        while True:
            bars, _missing, error = self.history_many([symbol], period, interval, False, now, 'sip', 30)
            if (not error or 'not on Alpaca' in error or error == 'no Alpaca keys' or attempt >= self.retries
                    or self.rep_dir):
                break
            logw('WARNING', f"{symbol} bars: {error}, retry {attempt + 1}")
            time.sleep(wait)
            wait *= 2
            attempt += 1
        if error:
            raise DataError(f"no price history returned for {symbol} ({error})")
        got = bars.get(symbol)
        if not got:
            raise DataError('no price history returned for ' + symbol)
        daily = interval == '1d'
        idx = []
        for b in got:
            if daily:
                idx.append(ymd(b[1]) + ' 00:00:00')
            else:
                idx.append(datetime.datetime.fromtimestamp(b[0], ET).strftime('%Y-%m-%d %H:%M:%S'))
        return {'bars': {'tz': None if daily else 'America/New_York', 'index': idx, 'o': [b[2] for b in got],
                         'h': [b[3] for b in got], 'l': [b[4] for b in got], 'c': [b[5] for b in got],
                         'v': [b[6] for b in got], 'v_dtype': 'int64'}}

    # ---- options
    def list_contracts(self, symbol: str, frm: str, to: str) -> list:
        base = env('OSA_ALPACA_TRADING_URL')
        bases = [base] if base else ['https://api.alpaca.markets', 'https://paper-api.alpaca.markets']
        out = []
        for bi, b in enumerate(bases):
            out, token = [], ''
            try:
                for _page in range(50):
                    q = [('underlying_symbols', self.asym(symbol)), ('status', 'active'), ('expiration_date_gte', frm),
                         ('expiration_date_lte', to), ('limit', '10000')]
                    if token:
                        q.append(('page_token', token))
                    d = self.alpaca(b + '/v2/options/contracts?' + query(q))
                    if isinstance(d.get('option_contracts'), list):
                        out.extend(d['option_contracts'])
                    token = d['next_page_token'] if isinstance(d.get('next_page_token'), str) else ''
                    if not token:
                        break
                return out
            except FetchError as e:
                w = str(e)
                if bi + 1 < len(bases) and (w.startswith('HTTP 401') or w.startswith('HTTP 403')):
                    continue                            # a paper key
                raise
        return out

    @staticmethod
    def option_days() -> int:
        d = env('OSA_TICKER_READER_OPTION_DAYS')
        if not d:
            return 120
        m = re.match(r'\s*([+-]?\d+)', d)
        return max(1, int(m.group(1))) if m else 120

    def op_options(self, symbol: str) -> dict:
        today = et_day_of(now_epoch())
        cs = self.list_contracts(symbol, ymd(today), ymd(today + self.option_days()))
        self.contracts_cache[symbol] = cs
        ex = sorted({c['expiration_date'] for c in cs if isinstance(c.get('expiration_date'), str)},
                    key=lambda x: x.encode())
        return {'expirations': ex}

    def spot(self, symbol: str) -> float:
        if symbol in self.spot_cache:
            return self.spot_cache[symbol]
        p = math.nan
        try:
            d = self.alpaca('https://data.alpaca.markets/v2/stocks/' + self.asym(symbol) + '/trades/latest?feed=sip')
            if 'trade' in d:
                p = jnum(d['trade'], 'p')
        except Exception as e:      # noqa: BLE001
            logw('WARNING', f"{symbol} latest trade unavailable ({e}): inTheMoney left false")
        self.spot_cache[symbol] = p
        return p

    def op_chain(self, symbol: str, expiration: str) -> dict:
        cs = [c for c in self.contracts_cache.get(symbol, []) if jstr(c, 'expiration_date') == expiration]
        if not cs:
            cs = self.list_contracts(symbol, expiration, expiration)
        if not cs:
            raise DataError(f"no option contracts for {symbol} {expiration}")
        snaps: dict = {}
        for feed in ('opra', 'indicative'):
            try:
                token = ''
                snaps = {}
                for _page in range(50):
                    q = [('feed', feed), ('expiration_date', expiration), ('limit', '1000')]
                    if token:
                        q.append(('page_token', token))
                    d = self.alpaca('https://data.alpaca.markets/v1beta1/options/snapshots/' + self.asym(symbol) + '?' +
                                    query(q))
                    if isinstance(d.get('snapshots'), dict):
                        snaps.update(d['snapshots'])
                    token = d['next_page_token'] if isinstance(d.get('next_page_token'), str) else ''
                    if not token:
                        break
                break
            except FetchError as e:
                w = str(e)
                if feed == 'opra' and (w.startswith('HTTP 403') or w.startswith('HTTP 401')):
                    continue
                raise
        session = ''
        for s in snaps.values():
            d = jstr(jobj(s, 'dailyBar') or {}, 't')[:10]
            if d > session:
                session = d
        px = self.spot(symbol)
        cs = sorted(cs, key=lambda c: jnum(c, 'strike_price'))
        calls, puts = [], []
        for c in cs:
            sym, typ = jstr(c, 'symbol'), jstr(c, 'type')
            s = snaps[sym] if sym in snaps else {}
            q, tr, db, pb = (jobj(s, k) for k in ('latestQuote', 'latestTrade', 'dailyBar', 'prevDailyBar'))
            strike, last = jnum(c, 'strike_price'), jnum(tr, 'p')
            if not math.isfinite(last):
                last = 0.0
            today = bool(session) and jstr(db, 't')[:10] == session
            vol = jnum(db, 'v') if today else math.nan
            prev, change, pct = jnum(pb, 'c'), 0.0, 0.0
            if today and math.isfinite(prev) and prev > 0 and math.isfinite(jnum(db, 'c')):
                change = jnum(db, 'c') - prev
                pct = change / prev * 100
            oi = jnum(c, 'open_interest')
            iv = jnum(s, 'impliedVolatility')
            itm = math.isfinite(px) and math.isfinite(strike) and (strike < px if typ == 'call' else strike > px)
            row = [sym, utc_text(jstr(tr, 't')) if isinstance(tr, dict) and 't' in tr else None, num_or_null(strike),
                   last, num_or_null(jnum(q, 'bp')), num_or_null(jnum(q, 'ap')), change, pct, num_or_null(vol),
                   int(oi) if math.isfinite(oi) else 0, num_or_null(iv), bool(itm), 'REGULAR', 'USD']
            (calls if typ == 'call' else puts).append(row)
        return {'calls': frame(CHAIN_COLUMNS, CHAIN_DTYPES, calls), 'puts': frame(CHAIN_COLUMNS, CHAIN_DTYPES, puts)}

    # ---- news and upgrades
    def alpaca_news(self, symbol: str) -> list:
        if symbol in self.news_cache:
            return self.news_cache[symbol]
        out = []
        start = now_epoch() - 30 * 86400
        token = ''
        for _page in range(4):
            q = [('symbols', self.asym(symbol)), ('start', iso_utc(start - start % 3600)), ('limit', '50'),
                 ('sort', 'desc'), ('include_content', 'false')]
            if token:
                q.append(('page_token', token))
            d = self.alpaca('https://data.alpaca.markets/v1beta1/news?' + query(q))
            if isinstance(d.get('news'), list):
                out.extend(d['news'])
            token = d['next_page_token'] if isinstance(d.get('next_page_token'), str) else ''
            if not token:
                break
        self.news_cache[symbol] = out
        return out

    def op_news(self, symbol: str) -> dict:
        out = []
        for n in self.alpaca_news(symbol):
            if len(out) >= NEWS_ITEMS:
                break
            content = {'title': jstr(n, 'headline'), 'pubDate': jstr(n, 'created_at'), 'summary': jstr(n, 'summary'),
                       'contentType': 'STORY', 'provider': {'displayName': jstr(n, 'source')},
                       'canonicalUrl': {'url': jstr(n, 'url')}}
            out.append({'id': str(int(n['id'])) if 'id' in n else None, 'content': content})
        return {'news': out}

    def op_upgrades(self, symbol: str) -> dict:
        rows = []
        for n in self.alpaca_news(symbol):
            g = parse_grade(jstr(n, 'headline'))
            if g is None:
                continue
            t = jstr(n, 'created_at')
            firm, to, frm, action, pt_action, pt, prior = g
            rows.append([t[:10] + ' ' + t[11:19] if len(t) >= 19 else t, firm, to, frm, action, pt_action,
                         num_or_null(pt), num_or_null(prior)])
        if not rows:
            return {'upgrades': None}
        return {'upgrades': frame(['GradeDate', 'Firm', 'ToGrade', 'FromGrade', 'Action', 'priceTargetAction',
                                   'currentPriceTarget', 'priorPriceTarget'],
                                  ['datetime64[s]', 'str', 'str', 'str', 'str', 'str', 'float64', 'float64'], rows)}

    # ---- Finviz Elite
    def finviz_row(self, symbol: str) -> dict:
        if symbol in self.finviz_cache:
            return self.finviz_cache[symbol]
        auth = secret('FINVIZ_AUTH_TOKEN')
        if not self.rep_dir and not auth:
            raise Unavailable('no Finviz Elite auth token (FINVIZ_AUTH_TOKEN)')
        cols = ','.join(str(i) for i in range(161))
        url = EXPORT_URL + '?' + query([('v', '152'), ('t', symbol), ('c', cols), ('auth', auth)])
        body = self.get(url, {'User-Agent': 'OSA market data (Finviz Elite export)'}, [auth])
        rows = csv_rows(body)
        if not rows or 'Ticker' not in rows[0]:
            raise FetchError('no table in the Finviz export (check the auth token or subscription)')
        row = {}
        for r in rows[1:]:
            m = {}
            for i in range(min(len(rows[0]), len(r))):
                m[rows[0][i]] = r[i]
            if m.get('Ticker', '') == symbol:
                row = m
                break
        if not row:
            raise DataError(symbol + ' is not in the Finviz Elite export')
        self.finviz_cache[symbol] = row
        return row

    @staticmethod
    def fz(r: dict, c: str, scale: float = 1.0) -> float:
        if c not in r:
            return math.nan
        v = parse_number(r[c])
        return v * scale if math.isfinite(v) else math.nan

    @staticmethod
    def fzs(r: dict, c: str) -> str:
        return trim(r[c]) if c in r else ''

    def op_calendar(self, symbol: str) -> dict:
        r = self.finviz_row(symbol)
        cal = {}
        e, x = us_date(self.fzs(r, 'Earnings Date')), us_date(self.fzs(r, 'Dividend Ex Date'))
        if e and e >= ymd(et_day_of(now_epoch())):
            cal['Earnings Date'] = [e]
        if x:
            cal['Ex-Dividend Date'] = x
        return {'calendar': cal or None}

    def op_info(self, symbol: str) -> dict:
        r, fz = self.finviz_row(symbol), self.fz
        return {'info': {'sharesShort': typed(fz(r, 'Short Interest', 1e6), True),
                         'sharesShortPriorMonth': typed(math.nan, False),
                         'floatShares': typed(fz(r, 'Shares Float', 1e6), True),
                         'averageVolume': typed(fz(r, 'Average Volume', 1e3), True),
                         'shortPercentOfFloat': typed(fz(r, 'Short Float'), False),
                         'shortRatio': typed(fz(r, 'Short Ratio'), False),
                         'dateShortInterest': typed(math.nan, False)}}

    # ---- splits
    def alpaca_splits(self, symbol: str) -> list:
        if symbol in self.splits_cache:
            return self.splits_cache[symbol]
        out = []
        token, end = '', ymd(et_day_of(now_epoch()) + 90)
        for _page in range(10):
            q = [('symbols', self.asym(symbol)), ('types', 'forward_split,reverse_split'), ('start', '1990-01-01'),
                 ('end', end), ('limit', '1000')]
            if token:
                q.append(('page_token', token))
            d = self.alpaca('https://data.alpaca.markets/v1/corporate-actions?' + query(q))
            ca = d.get('corporate_actions')
            if isinstance(ca, dict):
                for k in ('forward_splits', 'reverse_splits'):
                    if isinstance(ca.get(k), list):
                        for s in ca[k]:
                            nw, old, day = jnum(s, 'new_rate'), jnum(s, 'old_rate'), jstr(s, 'ex_date')
                            if not day or not nw > 0 or not old > 0:
                                continue
                            out.append((day, nw / old))
            token = d['next_page_token'] if isinstance(d.get('next_page_token'), str) else ''
            if not token:
                break
        out.sort(key=lambda s: (s[0].encode(), s[1]))
        today = ymd(et_day_of(now_epoch()))
        out = [s for s in out if not s[0] > today]
        self.splits_cache[symbol] = out
        return out

    def op_splits(self, symbol: str) -> dict:
        return {'splits': [[d, r] for d, r in self.alpaca_splits(symbol)]}

    # ---- profile
    def op_profile(self, symbol: str) -> dict:
        r, fz, fzs = self.finviz_row(symbol), self.fz, self.fzs
        i: dict = {}

        def put(k, v):
            if math.isfinite(v):
                i[k] = v

        def puti(k, v):
            if math.isfinite(v):
                i[k] = llround(v)

        def puts(k, v):
            if v:
                i[k] = v
        price, shares = fz(r, 'Price'), fz(r, 'Shares Outstanding', 1e6)
        cap, ev = fz(r, 'Market Cap', 1e6), fz(r, 'Enterprise Value', 1e6)
        company = fzs(r, 'Company')
        puts('longName', company)
        puts('shortName', company)
        puts('symbol', symbol)
        puts('sector', fzs(r, 'Sector'))
        puts('industry', fzs(r, 'Industry'))
        country = fzs(r, 'Country')
        puts('country', 'United States' if country == 'USA' else country)
        ex = fzs(r, 'Exchange')
        puts('exchange', EXCHANGES.get(ex, ex))
        st, ind = fzs(r, 'Security Type'), fzs(r, 'Industry')
        puts('quoteType', 'ETF' if st == 'ETF' or ind == 'Exchange Traded Fund' else 'EQUITY' if st == 'Stock' else st)
        puts('currency', 'USD')
        put('currentPrice', price)
        put('regularMarketPrice', price)
        put('previousClose', fz(r, 'Prev Close'))
        put('trailingEps', fz(r, 'EPS (ttm)'))
        fpe = fz(r, 'Forward P/E')
        put('forwardPE', fpe)
        if math.isfinite(price) and math.isfinite(fpe) and fpe != 0:
            put('forwardEps', price / fpe)
        put('trailingPE', fz(r, 'P/E'))
        put('trailingPegRatio', fz(r, 'PEG'))
        put('priceToBook', fz(r, 'P/B'))
        book = fz(r, 'Book/sh')
        put('bookValue', book)
        put('priceToSalesTrailing12Months', fz(r, 'P/S'))
        eve = fz(r, 'EV/EBITDA')
        put('enterpriseToEbitda', eve)
        put('enterpriseToRevenue', fz(r, 'EV/Sales'))
        put('returnOnEquity', fz(r, 'Return on Equity'))
        put('returnOnAssets', fz(r, 'Return on Assets'))
        put('profitMargins', fz(r, 'Profit Margin'))
        put('operatingMargins', fz(r, 'Operating Margin'))
        put('grossMargins', fz(r, 'Gross Margin'))
        put('revenueGrowth', fz(r, 'Sales Growth Quarter Over Quarter'))
        put('earningsGrowth', fz(r, 'EPS Growth Quarter Over Quarter'))
        pfcf = fz(r, 'P/Free Cash Flow')
        if math.isfinite(cap) and math.isfinite(pfcf) and pfcf != 0:
            put('freeCashflow', cap / pfcf)
        put('currentRatio', fz(r, 'Current Ratio'))
        put('quickRatio', fz(r, 'Quick Ratio'))
        cash_sh = fz(r, 'Cash/sh')
        if math.isfinite(cash_sh) and math.isfinite(shares):
            put('totalCash', cash_sh * shares)
        de = fz(r, 'Total Debt/Equity')
        if math.isfinite(de):
            put('debtToEquity', de * 100)
        if math.isfinite(de) and math.isfinite(book) and math.isfinite(shares) and book > 0:
            put('totalDebt', de * book * shares)
        put('totalRevenue', fz(r, 'Sales', 1e6))
        if math.isfinite(ev) and math.isfinite(eve) and eve != 0:
            put('ebitda', ev / eve)
        put('netIncomeToCommon', fz(r, 'Income', 1e6))
        put('enterpriseValue', ev)
        put('marketCap', cap)
        puti('sharesOutstanding', shares)
        div = fz(r, 'Dividend TTM')
        if math.isfinite(div) and math.isfinite(price) and price > 0:
            put('trailingAnnualDividendYield', div / price)
        put('trailingAnnualDividendRate', div)
        put('payoutRatio', fz(r, 'Payout Ratio'))
        put('targetMeanPrice', fz(r, 'Target Price'))
        put('recommendationMean', fz(r, 'Analyst Recom'))
        m = re.fullmatch(r'\s*([\d.,]+)\s*-\s*([\d.,]+)\s*', fzs(r, '52-Week Range'))
        if m:
            put('fiftyTwoWeekLow', money(m.group(1)))
            put('fiftyTwoWeekHigh', money(m.group(2)))
        put('beta', fz(r, 'Beta'))
        puti('fullTimeEmployees', fz(r, 'Employees'))
        puti('floatShares', fz(r, 'Shares Float', 1e6))
        puti('sharesShort', fz(r, 'Short Interest', 1e6))
        put('shortPercentOfFloat', fz(r, 'Short Float'))
        put('shortRatio', fz(r, 'Short Ratio'))
        puti('averageVolume', fz(r, 'Average Volume', 1e3))
        put('heldPercentInsiders', fz(r, 'Insider Ownership'))
        put('heldPercentInstitutions', fz(r, 'Institutional Ownership'))
        try:
            sp = self.alpaca_splits(symbol)
            if sp:
                i['lastSplitFactor'] = ratio_text(sp[-1][1])
                n = day_num(sp[-1][0])
                if re.match(r'\s*[+-]?\d+-\s*[+-]?\d+-\s*[+-]?\d+', sp[-1][0]):
                    i['lastSplitDate'] = n * 86400
        except Exception as e:      # noqa: BLE001
            logw('WARNING', f"{symbol} splits unavailable for the profile ({e})")
        if not env('OSA_TICKER_READER_NO_EDGAR_PROFILE'):
            try:
                for k, v in self.edgar_profile(symbol).items():
                    if k not in i:
                        i[k] = v
            except Exception as e:      # noqa: BLE001
                logw('WARNING', f"{symbol} SEC EDGAR cash flows unavailable for the profile ({e})")
        return {'info': i}

    # ---- SEC EDGAR
    @staticmethod
    def sec_contact() -> str:
        v = secret('OSA_SEC_USER_AGENT')
        m = re.search(r'[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]+', v)
        return m.group(0) if m else v

    def sec_ua(self) -> str:
        c = self.sec_contact()
        return 'osa_prod research reader ' + c if c else ''

    def sec_json(self, url: str):
        ua = self.sec_ua()
        if not self.rep_dir and not ua:
            raise Unavailable('no SEC EDGAR contact (OSA_SEC_USER_AGENT)')
        return json.loads(self.get(url, {'User-Agent': ua}, [ua, self.sec_contact()]))

    @staticmethod
    def cache_dir() -> Path:
        d = env('OSA_TICKER_READER_CACHE')
        if d:
            return Path(d)
        v = env('OSAvar')
        if not v:
            data = env('OSA_DATA') or env('OSAdata')
            if data:
                v = data + '/var'
        if not v:
            v = env('HOME') + '/.cache'
        return Path(v) / 'osa_ticker_reader'

    def cik_of(self, symbol: str) -> int:
        if not self.cik_map:
            p = self.cache_dir() / 'company_tickers.json'
            doc = None
            try:
                fresh = time.time() - p.stat().st_mtime < 86400
            except OSError:
                fresh = False
            if fresh:
                try:
                    doc = json.loads(p.read_text(encoding='utf-8'))
                except (OSError, ValueError):
                    doc = None
            if not isinstance(doc, dict):
                try:
                    doc = self.sec_json('https://www.sec.gov/files/company_tickers.json')
                    p.parent.mkdir(parents=True, exist_ok=True)
                    if not AR.atomic_write(str(p), json.dumps(doc, separators=(',', ':'), sort_keys=True,
                                                              ensure_ascii=False)):
                        logw('WARNING', f"company_tickers.json cache not written in {p.parent}")
                except Exception as e:
                    if not p.exists():
                        raise
                    logw('WARNING', f"company_tickers.json not downloaded ({e}), using the cached copy")
                    doc = json.loads(p.read_text(encoding='utf-8'))
            items = sorted(doc.items(), key=lambda kv: kv[0].encode()) if isinstance(doc, dict) else \
                [(str(i), x) for i, x in enumerate(doc or [])]
            for _k, r in items:
                if not isinstance(r, dict) or 'ticker' not in r or 'cik_str' not in r:
                    continue
                t = str(r['ticker']).upper()
                c = r['cik_str']
                cik = int(c) if isnum(c) else int(re.match(r'\s*([+-]?\d+)', c).group(1))
                self.cik_map.setdefault(t, cik)
        t = symbol.upper()
        if t in self.cik_map:
            return self.cik_map[t]
        d = t.replace('.', '-')
        if d in self.cik_map:
            return self.cik_map[d]
        raise DataError(symbol + ' has no SEC CIK (company_tickers.json)')

    def company_facts(self, symbol: str) -> dict:
        cik = self.cik_of(symbol)
        if cik in self.facts_cache:
            return self.facts_cache[cik]
        d = self.sec_json('https://data.sec.gov/api/xbrl/companyfacts/CIK%010d.json' % cik)
        self.facts_cache.clear()                    # one company at a time
        self.facts_cache[cik] = d
        return d

    @staticmethod
    def stale_before() -> str:
        return ymd(et_day_of(now_epoch()) - 457)

    @staticmethod
    def unit_rows(facts: dict, tax: str, tag: str, usd_only: bool):
        f = facts.get('facts') if isinstance(facts, dict) else None
        if not isinstance(f, dict) or tax not in f or not isinstance(f[tax], dict) or tag not in f[tax]:
            return None
        units = f[tax][tag].get('units') if isinstance(f[tax][tag], dict) else None
        if not isinstance(units, dict) or not units:
            return None
        if 'USD' in units:
            return units['USD']
        return None if usd_only else units[sorted(units, key=lambda k: k.encode())[0]]

    def tag_values(self, facts, tag: str, annual: bool, usd_only: bool = False) -> dict:
        out, filed = {}, {}
        for tax in ('us-gaap', 'ifrs-full'):
            rows = self.unit_rows(facts, tax, tag, usd_only)
            if rows is None:
                continue
            for r in rows if isinstance(rows, list) else []:
                form, start, end, fd = jstr(r, 'form'), jstr(r, 'start'), jstr(r, 'end'), jstr(r, 'filed')
                if not report_form(form) or not end or 'val' not in r or not isnum(r['val']):
                    continue
                if annual:
                    if not start or form.startswith('10-Q'):
                        continue
                    n = day_num(end) - day_num(start)
                    if n < 350 or n > 380:
                        continue
                elif start:
                    continue
                if end not in out or fd.encode() >= filed.get(end, '').encode():
                    out[end] = float(r['val'])
                    filed[end] = fd
            if out:
                break
        return dict(sorted(out.items(), key=lambda kv: kv[0].encode()))

    def statement(self, symbol: str, annual: bool) -> dict:
        f = self.company_facts(symbol)
        rows = INCOME_ROWS if annual else BALANCE_ROWS
        vals = []
        for _label, tags in rows:
            m = {}
            for t in tags:
                for k, v in self.tag_values(f, t, annual).items():
                    m.setdefault(k, v)
            vals.append(m)
        ends = set()
        for k in range(len(rows)):
            if (not annual and k == 0) or (annual and k in (0, 2, 5)):
                ends |= set(vals[k])
        cols = sorted(ends, key=lambda x: x.encode(), reverse=True)[:4 if annual else 5]
        if not cols or cols[0] < self.stale_before():
            return {'statement': None}
        index, out = [], []

        def add(label, at):
            r = [num_or_null(at(c)) for c in cols]
            if any(x is not None for x in r):
                index.append(label)
                out.append(r)

        def at(k):
            return lambda c: vals[k].get(c, math.nan)
        for k in range(len(rows)):
            if not annual and k == 3:
                le = self.tag_values(f, 'LiabilitiesAndStockholdersEquity', False)

                def total_liab(c):
                    if c in vals[3]:
                        return vals[3][c]
                    if c not in le:
                        return math.nan
                    if c in vals[5]:
                        return le[c] - vals[5][c]
                    return le[c] - vals[4][c] if c in vals[4] else math.nan
                add(rows[k][0], total_liab)
                continue
            add(rows[k][0], at(k))
        if not annual:
            add('Working Capital', lambda c: at(1)(c) - at(2)(c))
        else:
            def ebit(c):
                p, i = at(3)(c), at(4)(c)
                return p + i if math.isfinite(p) and math.isfinite(i) else at(2)(c)
            add('EBIT', ebit)
        return {'statement': {'index': index, 'rows': out}}

    def duration_facts(self, facts, tag: str) -> list:
        out = []
        for tax in ('us-gaap', 'ifrs-full'):
            rows = self.unit_rows(facts, tax, tag, True)
            if rows is None:
                continue
            for r in rows if isinstance(rows, list) else []:
                if not report_form(jstr(r, 'form')) or not jstr(r, 'start') or 'val' not in r or not isnum(r['val']):
                    continue
                out.append((jstr(r, 'start'), jstr(r, 'end'), jstr(r, 'filed'), float(r['val'])))
            if out:
                break
        return out

    def ttm_of_tag(self, facts, tag: str):
        fs_ = self.duration_facts(facts, tag)

        def find(ok):
            best = None
            for f in fs_:
                if ok(f) and (best is None or f[1].encode() > best[1].encode()
                              or (f[1] == best[1] and f[2].encode() > best[2].encode())):
                    best = f
            return best
        length = lambda f: day_num(f[1]) - day_num(f[0])        # noqa: E731
        annual = find(lambda f: 350 <= length(f) <= 380)
        if annual is None:
            return math.nan, ''
        fy_end = day_num(annual[1])
        ytd = find(lambda f: abs(day_num(f[0]) - (fy_end + 1)) <= 10 and 80 <= length(f) < 350)
        if ytd is None:
            return annual[3], annual[1]
        n, yend = length(ytd), day_num(ytd[1])
        prior = find(lambda f: abs(day_num(f[1]) - (yend - 364)) <= 10 and abs(length(f) - n) <= 10
                     and f[1].encode() <= annual[1].encode())
        if prior is None:
            return annual[3], annual[1]
        return annual[3] + ytd[3] - prior[3], ytd[1]

    def ttm(self, facts, tags):
        best = (math.nan, '')
        for tag in tags:
            t = self.ttm_of_tag(facts, tag)
            if math.isfinite(t[0]) and t[1].encode() > best[1].encode():
                best = t
        if not best[1] or best[1] < self.stale_before():
            return math.nan, ''
        return best

    def latest_instant(self, facts, tags):
        best = (math.nan, '')
        for t in tags:
            v = self.tag_values(facts, t, False, True)
            if v:
                last = max(v, key=lambda x: x.encode())
                if last.encode() > best[1].encode():
                    best = (v[last], last)
        if not best[1] or best[1] < self.stale_before():
            return math.nan, ''
        return best

    def instant_at(self, facts, tags, end: str) -> float:
        for t in tags:
            v = self.tag_values(facts, t, False, True)
            if end in v:
                return v[end]
        return math.nan

    def edgar_profile(self, symbol: str) -> dict:
        f = self.company_facts(symbol)
        out = {}
        ocf = self.ttm(f, ['NetCashProvidedByUsedInOperatingActivities',
                           'NetCashProvidedByUsedInOperatingActivitiesContinuingOperations',
                           'CashFlowsFromUsedInOperatingActivities'])
        capex = self.ttm(f, ['PaymentsToAcquirePropertyPlantAndEquipment',
                             'PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities'])
        opinc = self.ttm(f, ['OperatingIncomeLoss', 'ProfitLossFromOperatingActivities'])
        da = self.ttm(f, ['DepreciationDepletionAndAmortization', 'DepreciationAndAmortization',
                          'DepreciationAmortizationAndAccretionNet', 'DepreciationAndAmortisationExpense'])
        if math.isfinite(ocf[0]):
            out['operatingCashflow'] = ocf[0]
        if math.isfinite(ocf[0]) and math.isfinite(capex[0]) and ocf[1] == capex[1]:
            out['freeCashflow'] = ocf[0] - capex[0]
        if math.isfinite(opinc[0]) and math.isfinite(da[0]) and opinc[1] == da[1]:
            out['ebitda'] = opinc[0] + da[0]
        lt, nc = self.latest_instant(f, ['LongTermDebt']), self.latest_instant(f, ['LongTermDebtNoncurrent'])
        end = nc[1] if nc[1].encode() > lt[1].encode() else lt[1]
        if end:
            if lt[1] == end:
                debt = lt[0]
            else:
                c = self.instant_at(f, ['LongTermDebtCurrent', 'DebtCurrent'], end)
                debt = nc[0] + (c if math.isfinite(c) else 0.0)
            st = self.instant_at(f, ['ShortTermBorrowings'], end)
            out['totalDebt'] = debt + (st if math.isfinite(st) else 0.0)
        return out

    # ---- the protocol
    def answer(self, req) -> dict:
        if not isinstance(req, dict):
            raise JsonError('type must be an object')
        op, symbol = req.get('op', ''), req.get('symbol', '')
        if not isinstance(op, str) or not isinstance(symbol, str):
            raise JsonError('type must be string')
        if self.feed_mode == 'free' and op not in ('balance', 'income'):
            raise Unavailable(f"op {op} is not served on the free data feeds")

        def text(k, d):
            v = req.get(k, d)
            if not isinstance(v, str):
                raise JsonError('type must be string')
            return v
        if op == 'history':
            return self.op_history(symbol, text('period', '1y'), text('interval', '1d'))
        if op == 'options':
            return self.op_options(symbol)
        if op == 'chain':
            return self.op_chain(symbol, text('expiration', ''))
        if op == 'news':
            return self.op_news(symbol)
        if op == 'upgrades':
            return self.op_upgrades(symbol)
        if op == 'calendar':
            return self.op_calendar(symbol)
        if op == 'info':
            return self.op_info(symbol)
        if op == 'profile':
            return self.op_profile(symbol)
        if op == 'splits':
            return self.op_splits(symbol)
        if op == 'balance':
            return self.statement(symbol, False)
        if op == 'income':
            return self.statement(symbol, True)
        raise ValueError(f"unknown op '{op}'")

    def handle(self, req) -> dict:
        """One answer as the binary writes it (parsed): the op's keys, or {"error", "type"}; plus "throttle"."""
        try:
            out = self.answer(req)
        except Exception as e:      # noqa: BLE001 - every failure is an answer
            k, s = self.keys() if not self.rep_dir else (secret('APCA_API_KEY_ID'), secret('APCA_API_SECRET_KEY'))
            sec = [k, s, secret('FINVIZ_AUTH_TOKEN'), secret('OSA_SEC_USER_AGENT'), self.sec_contact()]
            out = {'error': redact(str(e), sec), 'type': type_name(e)}
        out['throttle'] = {'requests': self.throttle.requests, 'slept': self.throttle.slept}
        return json.loads(json.dumps(_null_nan(out)))         # what a reader of the binary's line gets


def _null_nan(v):
    """NaN / inf as null (nlohmann writes them so), tuples as lists."""
    if isinstance(v, float):
        return v if math.isfinite(v) else None
    if isinstance(v, dict):
        return {k: _null_nan(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_null_nan(x) for x in v]
    return v


def dumps(answer: dict) -> str:
    """One answer line (compact, keys sorted as nlohmann's json, UTF-8 as is)."""
    return json.dumps(answer, separators=(',', ':'), sort_keys=True, ensure_ascii=False)


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    feed = ''
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == '--feed' and i + 1 < len(argv):
            feed = argv[i + 1]
            i += 2
            continue
        if a in ('--help', '-h'):
            print('osa_ticker_reader [--feed paid|free]: the TAM / FAM per-ticker reads (Alpaca, Finviz Elite, SEC '
                  'EDGAR), JSON lines on stdin/stdout\n  (the protocol of osa_prod python/osa_yahoo/ticker_serve.py; '
                  'get_market_data/osa_ticker_reader.py)')
            return 0
        print('usage: osa_ticker_reader [--feed paid|free]', file=sys.stderr)
        return 64
    line = sys.stdin.readline()
    if not line:
        return 0
    try:
        first = json.loads(line) if line.strip() else {}
    except ValueError:
        first = {}
    reader = TickerReaderPort(first if isinstance(first, dict) else {}, feed)
    print(json.dumps({'ready': True}, separators=(',', ':')), flush=True)
    for line in sys.stdin:
        if not trim(line):
            continue
        try:
            req = json.loads(line)
        except ValueError as e:
            out = {'error': str(e), 'type': 'JSONDecodeError',
                   'throttle': {'requests': reader.throttle.requests, 'slept': reader.throttle.slept}}
            print(dumps(out), flush=True)
            continue
        if isinstance(req, dict) and req.get('quit') is True:
            break
        print(dumps(reader.handle(req)), flush=True)
    return 0


if __name__ == '__main__':
    sys.exit(main())
