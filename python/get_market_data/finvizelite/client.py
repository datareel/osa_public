# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Finviz Elite CSV-export client (subscription only).

Downloads a screener "view" (table) for one or more exchanges straight from the Elite export
endpoint and returns a pandas DataFrame, with retries and pacing. Shared by:
  - get_finvizelite_stock_table.py   (writes the tables SIP joins for its candidate list)
  - osa_fam                          (company fundamentals, instead of one Yahoo .info per ticker)

This module does NOT depend on the free finvizfinance package: the Finviz view codes and filter
codes are defined here, so the subscription path stands on its own.
"""

from __future__ import annotations

import csv
import io
import logging
import time
import urllib.error
import urllib.parse
import urllib.request

import pandas as pd

log = logging.getLogger('osa.marketdata.finvizelite')

EXPORT_URL = 'https://elite.finviz.com/export.ashx'

# Finviz screener view (v=) per table name
VIEW_CODES = {
    'overview': 111, 'valuation': 121, 'ownership': 131,
    'performance': 141, 'financial': 161, 'technical': 171,
    'afterhours': 152, 'profile': 152,
}
# The columns (c=) of a custom view (v=152). afterhours: Ticker, Company, Sector, Industry, Country,
# Market Cap, Gap, Average Volume, Relative Volume, Price, Change, Volume, After-Hours Close,
# After-Hours Change, After-Hours Volume
# profile (the SIP run's Finviz profile fields, osa_sip/profile_source.py): Ticker, Company, Sector, Industry,
# Market Cap, Shares Float, Short Float, Short Ratio, Earnings Date ('11/5/2026 4:30:00 PM', US Eastern)
COLUMN_CODES = {'afterhours': '1,2,3,4,5,6,61,63,64,65,66,67,71,72,141', 'profile': '1,2,3,4,6,25,30,31,68'}
# Exchange filter codes
EXCHANGE_CODES = {'NASDAQ': 'exch_nasd', 'NYSE': 'exch_nyse', 'AMEX': 'exch_amex',
                  'ALL': ''}      # ALL: no exchange filter, one request (the profile table: Cboe listings too)
# "Average Volume" filter labels -> Finviz codes (value is in thousands of shares)
AVG_VOLUME_CODES = {
    'Over 50K': 'sh_avgvol_o50', 'Over 100K': 'sh_avgvol_o100', 'Over 200K': 'sh_avgvol_o200',
    'Over 300K': 'sh_avgvol_o300', 'Over 400K': 'sh_avgvol_o400', 'Over 500K': 'sh_avgvol_o500',
    'Over 750K': 'sh_avgvol_o750', 'Over 1M': 'sh_avgvol_o1000', 'Over 2M': 'sh_avgvol_o2000',
}
DEFAULT_EXCHANGES = ('NASDAQ', 'NYSE', 'AMEX')
USER_AGENT = 'OSA market data (Finviz Elite export)'

# The Elite CSV export gives magnitude columns in scaled units (Market Cap and share counts in
# millions, Average Volume in thousands) as bare numbers, while the finvizfinance scrape used
# suffix strings ("7.86B") and yfinance uses base units (dollars, shares). These multipliers convert
# the Elite numbers to base units so every consumer reads the same thing. Percentages ("78.21%") and
# ratios (P/E, Current Ratio, Short Ratio) are left as published.
#   NOTE: verify these against a real row if Finviz ever changes the export units.
UNIT_SCALE = {
    'Market Cap': 1e6, 'Shares Outstanding': 1e6, 'Shares Float': 1e6, 'Average Volume': 1e3,
}


# HTTP 429 (Too Many Requests): Finviz rate-limits bursts of export calls (the 20:25 patterns collect makes
# ~120 in a row). A 429 is retried on its own schedule, separate from the network-error retries: wait the
# server's Retry-After when it sends one (capped), else 5, 15, 45 s. After a 429 every later request in this
# process is paced at least RATE_LIMIT_PACE s apart for RATE_LIMIT_PACE_FOR s, so a burst does not run straight
# back into the limit. Without a 429 nothing waits (the SIP's live path keeps its speed); a caller that knows it
# makes a burst can ask for pacing up front with min_interval.
RATE_LIMIT_WAITS = (5.0, 15.0, 45.0)
RATE_LIMIT_MAX_WAIT = 120.0
RATE_LIMIT_PACE = 3.0
RATE_LIMIT_PACE_FOR = 600.0
_last_request = 0.0          # time.monotonic() of the last export request in this process
_paced_until = 0.0           # adaptive pacing after a 429 runs until this monotonic time


def _retry_after(error) -> float | None:
    """The Retry-After of a 429 in seconds (the delta-seconds form; an HTTP date is ignored), or None."""
    try:
        value = (error.headers or {}).get('Retry-After')
        return max(0.0, float(str(value).strip())) if value is not None else None
    except (AttributeError, TypeError, ValueError):
        return None


def _pace(min_interval: float = 0.0) -> None:
    """Wait until the request after the last one is at least min_interval s later (RATE_LIMIT_PACE s while the
    after-429 pacing runs). No wait at all when neither applies."""
    global _last_request
    now = time.monotonic()
    gap = max(min_interval or 0.0, RATE_LIMIT_PACE if now < _paced_until else 0.0)
    if gap > 0 and _last_request:
        wait = _last_request + gap - now
        if wait > 0:
            time.sleep(wait)
    _last_request = time.monotonic()


class FinvizEliteError(Exception):
    """A Finviz Elite export request failed or returned no usable table."""


class FinvizEliteNoTable(FinvizEliteError):
    """The export answered, but not with a CSV table (e.g. a login page for a bad token or an
    invalid filter). Retrying the same URL returns the same page, so this is not retried."""


def avg_volume_code(label: str) -> str:
    """The Finviz filter code for an 'Average Volume' label, or a raw 'sh_avgvol_*' code as given."""
    label = (label or '').strip()
    if label == 'Any':                  # no average-volume filter (the profile table: thin listings too)
        return ''
    if label in AVG_VOLUME_CODES:
        return AVG_VOLUME_CODES[label]
    if label.startswith('sh_avgvol_'):
        return label
    raise FinvizEliteError(f"unknown average-volume filter {label!r}; use one of {list(AVG_VOLUME_CODES)}")


def export_url(table: str, exchange: str, auth: str, avg_volume: str = 'Over 2M', extra_filters=(),
               sort: str = '', geo: str = 'usa') -> str:
    """The Elite export URL for one table and exchange. geo 'usa' (the default, as before) adds geo_usa: US
    companies only; 'all' every company listed on the exchange (foreign and ADRs too; still NASDAQ / NYSE / AMEX,
    never OTC). extra_filters appends raw Finviz filter codes, e.g. a price range 'sh_price_1to20', to narrow
    the list. sort is a raw Finviz order code, e.g. '-change' for the biggest gainers first."""
    if table not in VIEW_CODES:
        raise FinvizEliteError(f"unknown table {table!r}; use one of {list(VIEW_CODES)}")
    if exchange.upper() not in EXCHANGE_CODES:
        raise FinvizEliteError(f"unknown exchange {exchange!r}; use one of {list(EXCHANGE_CODES)}")
    codes = [EXCHANGE_CODES[exchange.upper()], avg_volume_code(avg_volume)] + (['geo_usa'] if geo != 'all' else [])
    codes = [c for c in codes if c] + [c for c in (extra_filters or ()) if c]
    params = {'v': VIEW_CODES[table], 'f': ','.join(codes), 'auth': auth}
    if table in COLUMN_CODES:
        params['c'] = COLUMN_CODES[table]
    if sort:
        params['o'] = sort
    return EXPORT_URL + '?' + urllib.parse.urlencode(params)


def parse_number(value):
    """A Finviz value as a float: '1.5', '-1.15%' (-> -0.0115), '1.2M', '$3.40', '-' or '' (-> NaN)."""
    import math
    if value is None:
        return math.nan
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    text = str(value).strip().replace(',', '').replace('$', '')
    if text in ('', '-', '--', 'N/A', 'NA', 'nan', 'NaN', 'None'):
        return math.nan
    scale = 1.0
    if text.endswith('%'):
        text, scale = text[:-1], 0.01
    elif text[-1:] in ('K', 'M', 'B', 'T'):
        scale = {'K': 1e3, 'M': 1e6, 'B': 1e9, 'T': 1e12}[text[-1]]
        text = text[:-1]
    try:
        return float(text) * scale
    except ValueError:
        return math.nan


def _scale_units(df: pd.DataFrame) -> pd.DataFrame:
    """Convert the Elite export's scaled magnitude columns (millions, thousands) to base units."""
    for col, factor in UNIT_SCALE.items():
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors='coerce') * factor
    return df


def _fetch_raw(url: str, timeout: float) -> bytes:
    req = urllib.request.Request(url, headers={'User-Agent': USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def raw_table(raw: bytes) -> dict:
    """{'cols': [...], 'rows': [[...]]} of an export body, every cell as the text Finviz sent (an empty body: no
    columns). The form osa_prod's OSA_FAM_SOURCES_RECORD keeps (cpp/osa_hold/fam_fund.h sources.json)."""
    rows = list(csv.reader(io.StringIO(raw.decode('utf-8', 'replace')))) if raw.strip() else []
    return {'cols': rows[0] if rows else [], 'rows': [r for r in rows[1:] if r]}


def frame_from_raw_table(table: dict) -> pd.DataFrame:
    """The DataFrame _fetch_csv makes of the same body, from a raw_table (a replay; no Ticker check here: the caller
    says which table lacks it)."""
    cols = list(table.get('cols') or [])
    if not cols:
        return pd.DataFrame(columns=['Ticker'])
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator='\n')
    w.writerow(cols)
    w.writerows(table.get('rows') or [])
    df = pd.read_csv(io.BytesIO(buf.getvalue().encode('utf-8')), keep_default_na=False, na_values=[''])
    df = df.drop(columns=[c for c in ('No.',) if c in df.columns])
    return _scale_units(df)


def _fetch_csv(url: str, timeout: float, raw_sink=None) -> pd.DataFrame:
    """The export as a DataFrame. A screen that matches nothing is a valid, empty result: Finviz sends
    just the header row (or an empty body), which is common for the smaller exchanges (AMEX) on a
    narrow screen, e.g. the movers pass's relative-volume bar before the open. Anything that is not
    a CSV table with a Ticker column raises FinvizEliteNoTable. raw_sink(body) gets the body first (a record)."""
    raw = _fetch_raw(url, timeout)
    if raw_sink is not None:
        raw_sink(raw)
    if not raw.strip():
        return pd.DataFrame(columns=['Ticker'])
    try:
        # only an empty cell is missing: real tickers NA (Nano Labs), NAN, NULL ... stay text (11/02 09:18-10:47 the
        # default NA parsing made a ticker NaN and crashed every SIP run)
        df = pd.read_csv(io.BytesIO(raw), keep_default_na=False, na_values=[''])
    except (pd.errors.ParserError, pd.errors.EmptyDataError, UnicodeDecodeError) as error:
        raise FinvizEliteNoTable(f"export is not a CSV table ({error}); check the auth token, "
                                 "subscription or filters") from None
    if df is None or 'Ticker' not in df.columns:
        raise FinvizEliteNoTable("no table in the export (check the auth token, subscription or filters)")
    df = df.drop(columns=[c for c in ('No.',) if c in df.columns])    # drop Finviz's row-number column
    return _scale_units(df)


def export_one(table: str, exchange: str, auth: str, avg_volume: str = 'Over 2M',
               retries: int = 3, retry_wait: float = 60.0, timeout: float = 60.0, extra_filters=(),
               sort: str = '', geo: str = 'usa', min_interval: float = 0.0, raw_sink=None) -> pd.DataFrame:
    """One table for one exchange, retried with a longer wait each time. Returns None on give-up.
    An empty frame (the screen matched nothing on this exchange) is a success. A reply that is not a
    table at all (FinvizEliteNoTable) gives up at once instead of waiting through the backoff. A 429 is
    retried on its own schedule (Retry-After, else RATE_LIMIT_WAITS) and turns on pacing for later calls.
    min_interval paces requests at least that many seconds apart (batch callers; default none)."""
    global _paced_until
    url = export_url(table, exchange, auth, avg_volume, extra_filters, sort, geo)
    wait = retry_wait
    attempt, limited = 0, 0
    while True:
        attempt += 1
        try:
            _pace(min_interval)
            log.debug("Finviz Elite %s %s (attempt %d)", table, exchange, attempt)
            df = _fetch_csv(url, timeout) if raw_sink is None else _fetch_csv(url, timeout, raw_sink)
            log.debug("Finviz Elite %s %s: %d rows", table, exchange, len(df))
            return df
        except FinvizEliteNoTable as error:
            log.warning("Finviz Elite %s %s failed (not retried): %s", table, exchange, error)
            return None
        except urllib.error.HTTPError as error:
            if error.code != 429:
                if not _retry_or_give_up(table, exchange, error, attempt - limited, retries, wait):
                    return None
                wait *= 2
                continue
            limited += 1
            _paced_until = time.monotonic() + RATE_LIMIT_PACE_FOR
            if limited > len(RATE_LIMIT_WAITS):
                log.warning("Finviz Elite %s %s failed: HTTP 429 Too Many Requests %d times, giving up",
                            table, exchange, limited)
                return None
            after = _retry_after(error)
            pause = min(RATE_LIMIT_MAX_WAIT, after if after is not None else RATE_LIMIT_WAITS[limited - 1])
            log.info("Finviz Elite %s %s: HTTP 429 Too Many Requests, retry %d in %.0f s%s", table, exchange,
                     limited, pause, ' (Retry-After)' if after is not None else '')
            time.sleep(pause)
        except Exception as error:
            if not _retry_or_give_up(table, exchange, error, attempt - limited, retries, wait):
                return None
            wait *= 2


def _retry_or_give_up(table, exchange, error, attempt, retries, wait) -> bool:
    """Log a failed attempt; sleep and return True when another try is left, else False."""
    log.warning("Finviz Elite %s %s failed: %s: %s", table, exchange, type(error).__name__, error)
    if attempt > retries:
        return False
    time.sleep(wait)
    return True


def export_table(table: str, auth: str, exchanges=DEFAULT_EXCHANGES, avg_volume: str = 'Over 2M',
                 retries: int = 3, retry_wait: float = 60.0, timeout: float = 60.0,
                 sleep: float = 2.0, extra_filters=(), sort: str = '', geo: str = 'usa',
                 min_interval: float = 0.0, raw_sink=None) -> pd.DataFrame:
    """
    One table for every exchange, concatenated. raw_sink(exchange, body) gets each exchange's export body (a record). Raises FinvizEliteError when any exchange could not
    be downloaded (so a partial, misleading table is never returned). extra_filters narrows the list,
    sort is a raw Finviz order code (e.g. '-change' for the biggest gainers first). min_interval paces every
    request at least that many seconds apart (a batch of many screens); a 429 turns pacing on by itself.
    """
    if not auth:
        raise FinvizEliteError("no Finviz Elite auth token (set FINVIZ_AUTH_TOKEN)")
    frames, empty = [], None
    for i, exchange in enumerate(exchanges):
        if i:
            time.sleep(sleep)
        more = {} if raw_sink is None else {'raw_sink': lambda raw, ex=exchange: raw_sink(ex, raw)}
        df = export_one(table, exchange, auth, avg_volume, retries, retry_wait, timeout, extra_filters, sort, geo,
                        min_interval, **more)
        if df is None:
            raise FinvizEliteError(f"{table} table: {exchange} could not be downloaded")
        if df.empty:           # nothing matched on this exchange: fine, keep the others
            empty = df if empty is None else empty
            continue
        frames.append(df)
    if frames:
        return pd.concat(frames, ignore_index=True)
    return empty if empty is not None else pd.DataFrame()
