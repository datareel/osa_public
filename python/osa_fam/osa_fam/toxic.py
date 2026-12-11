# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Toxic assets: companies whose shares are at serious risk of being wiped out or pushed off the
exchange. Separate from the FAM score (a toxic company keeps its score), but the rating becomes
"Toxic" and the company is listed in its own table on the summary page.

Signals
  Reverse split (a company propping up its share price, usually before more dilution)
    recent      a reverse split in the last 365 days (Yahoo lastSplitFactor / split history, Nasdaq calendar)
    serial      2 or more reverse splits in the last 3 years
    upcoming    an announced reverse split that has not taken effect yet (Nasdaq split calendar)
  Severe distress (bankruptcy risk)
    negative shareholders' equity: liabilities exceed assets
    cash runway under 12 months: operating cash flow negative and cash covers less than a year of the burn
    Altman Z'' under 1.1 (distress zone; Z'' = 6.56 X1 + 3.26 X2 + 6.72 X3 + 1.05 X4, the non-manufacturing
                 model: working capital, retained earnings, EBIT, each over total assets, and book equity
                 over total liabilities)
  Delisting to OTC
    price under $1: below the Nasdaq / NYSE minimum bid; 30 trading days under it starts delisting
    already trades over the counter
  Warning signs (add weight, never decide alone)
    current ratio under 1; negative EBITDA and negative free cash flow; total debt above the market cap;
    market cap under $25M

Status
  Toxic     a reverse split signal plus one severe or delisting signal, or two severe / delisting signals
  At risk   one reverse split, severe or delisting signal, or two warning signs
  (blank)   none of the above

The balance sheet and income statement (for Altman Z'') and the split history are downloaded only for
companies that already show a signal, so a healthy company costs no extra requests.
"""

from __future__ import annotations

import datetime
import json
import logging
import math
import re
import urllib.request

log = logging.getLogger('osa_fam.toxic')

TOXIC, AT_RISK = 'Toxic', 'At risk'
RECENT_DAYS = 365
SERIAL_YEARS = 3
RUNWAY_MONTHS = 12
ALTMAN_DISTRESS = 1.1
MIN_BID = 1.0
MICRO_CAP = 25e6
OTC_EXCHANGES = {'PNK', 'OTC', 'OQB', 'OQX', 'OEM', 'OTCMKTS', 'OTCQB', 'OTCQX', 'PINK', 'GREY'}

NASDAQ_SPLITS_URL = 'https://api.nasdaq.com/api/calendar/splits'
RATIO_RE = re.compile(r'^\s*(\d+(?:\.\d+)?)\s*(?::|-?\s*for\s*-?|/)\s*(\d+(?:\.\d+)?)\s*$', re.I)


def _num(v):
    if v is None or isinstance(v, bool):
        return None
    try:
        v = float(v)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(v) or math.isinf(v) else v


def split_ratio(text) -> float | None:
    """'1:10', '1 : 10', '1-for-10' -> new shares per old share (0.1). A ratio under 1 is a reverse split."""
    m = RATIO_RE.match(str(text or ''))
    if not m:
        return None
    new, old = float(m.group(1)), float(m.group(2))
    return new / old if new > 0 and old > 0 else None


def ratio_text(ratio: float) -> str:
    """0.1 -> '1-for-10', 2.0 -> '2-for-1'."""
    return f"1-for-{1 / ratio:g}" if ratio < 1 else f"{ratio:g}-for-1"


def _date(value) -> datetime.date | None:
    if value is None:
        return None
    if isinstance(value, datetime.datetime):
        return value.date()
    if isinstance(value, datetime.date):
        return value
    if hasattr(value, 'to_pydatetime'):   # pandas Timestamp
        return value.to_pydatetime().date()
    v = _num(value)
    if v is not None and v > 0:         # Unix time (Yahoo lastSplitDate)
        return datetime.datetime.fromtimestamp(v, datetime.timezone.utc).date()
    for fmt in ('%m/%d/%Y', '%Y-%m-%d'):
        try:
            return datetime.datetime.strptime(str(value).strip(), fmt).date()
        except ValueError:
            pass
    return None


def reverse_splits(info: dict, history=None, calendar: dict | None = None) -> list[tuple[datetime.date, float]]:
    """Every known reverse split as (date, ratio), oldest first, from the split history (a pandas Series
    of ratios by date, as yfinance Ticker.splits), Yahoo's lastSplitFactor / lastSplitDate and the Nasdaq
    calendar entry. Duplicates (same split from two sources, within 5 days) are kept once."""
    found = []
    if history is not None:
        try:
            for when, ratio in history.items():
                r, d = _num(ratio), _date(when)
                if r is not None and 0 < r < 1 and d:
                    found.append((d, r))
        except AttributeError:
            pass
    r, d = split_ratio((info or {}).get('lastSplitFactor')), _date((info or {}).get('lastSplitDate'))
    if r is not None and r < 1 and d:
        found.append((d, r))
    if calendar and calendar.get('Ratio') is not None and calendar.get('Date'):
        found.append((calendar['Date'], calendar['Ratio']))
    out = []
    for d, r in sorted(found):
        if not out or (d - out[-1][0]).days > 5:
            out.append((d, r))
    return out


def altman_z(balance, income) -> float | None:
    """Altman Z'' (non-manufacturing) from the latest balance sheet and income statement columns, or None."""
    def latest(df, *labels):
        if df is None or getattr(df, 'empty', True):
            return None
        for label in labels:
            if label in df.index:
                for value in df.loc[label].tolist():   # newest column first; skip blanks
                    v = _num(value)
                    if v is not None:
                        return v
        return None
    try:
        assets = latest(balance, 'Total Assets')
        liabilities = latest(balance, 'Total Liabilities Net Minority Interest', 'Total Liabilities')
        equity = latest(balance, 'Stockholders Equity', 'Common Stock Equity', 'Total Equity Gross Minority Interest')
        retained = latest(balance, 'Retained Earnings')
        working = latest(balance, 'Working Capital')
        if working is None:
            ca, cl = latest(balance, 'Current Assets'), latest(balance, 'Current Liabilities')
            working = ca - cl if ca is not None and cl is not None else None
        ebit = latest(income, 'EBIT', 'Operating Income')
    except Exception as error:   # an odd statement layout never stops the analysis
        log.debug("Altman Z'': unreadable statements (%s)", error)
        return None
    if not assets or not liabilities or None in (equity, retained, working, ebit):
        return None
    z = 6.56 * working / assets + 3.26 * retained / assets + 6.72 * ebit / assets + 1.05 * equity / liabilities
    return round(z, 2)


def cash_runway_months(f: dict) -> float | None:
    """Months of cash at the current operating cash burn (None when the company is not burning cash)."""
    cash = _num(f.get('Total_Cash'))
    flow = _num(f.get('Operating_Cash_Flow'))
    if flow is None:
        flow = _num(f.get('Free_Cash_Flow'))
    if flow is None or flow >= 0 or cash is None:
        return None
    return round(max(cash, 0) / (-flow / 12), 1)


def _negative_equity(f: dict) -> bool | None:
    for key in ('Book_Value', 'Price_To_Book', 'Debt_To_Equity'):
        v = _num(f.get(key))
        if v is not None:
            return v < 0
    return None


def assess(f: dict, info: dict | None = None, today: datetime.date | None = None, calendar: dict | None = None,
           fetch_splits=None, fetch_statements=None) -> tuple[dict, list[dict]]:
    """
    (fields, signals) for one company. f is the merged fundamentals, info the Yahoo profile, calendar
    the company's Nasdaq calendar entry ({'Date', 'Ratio'}) if any. fetch_splits() returns the split
    history and fetch_statements() (balance sheet, income statement); both are called only when a
    first look from the profile already shows a signal, and a failed download only leaves that check out.
    """
    info = info or {}
    today = today or datetime.date.today()
    price = _num(f.get('Price'))
    exchange = str(f.get('Exchange') or info.get('exchange') or '').upper()
    runway = cash_runway_months(f)
    neg_equity = _negative_equity(f)
    ebitda, fcf = _num(f.get('EBITDA')), _num(f.get('Free_Cash_Flow'))
    debt, cap, current = _num(f.get('Total_Debt')), _num(f.get('Market_Cap')), _num(f.get('Current_Ratio'))

    warnings = [
        ('Current ratio under 1', current is not None and current < 1,
         '' if current is None else f"{current:.2f}"),
        ('Negative EBITDA and free cash flow', ebitda is not None and fcf is not None and ebitda < 0 and fcf < 0,
         '' if ebitda is None or fcf is None else f"EBITDA {ebitda:,.0f}, FCF {fcf:,.0f}"),
        ('Debt above the market cap', debt is not None and cap is not None and cap > 0 and debt > cap,
         '' if debt is None or cap is None else f"{debt:,.0f} vs {cap:,.0f}"),
        ('Market cap under $25M', cap is not None and 0 < cap < MICRO_CAP, '' if cap is None else f"{cap:,.0f}"),
    ]
    last_ratio = split_ratio(info.get('lastSplitFactor'))
    first_look = (bool(calendar) or (last_ratio is not None and last_ratio < 1) or neg_equity
                  or (runway is not None and runway < RUNWAY_MONTHS) or (price is not None and price < MIN_BID)
                  or exchange in OTC_EXCHANGES or sum(bool(w[1]) for w in warnings) >= 1)

    history = None
    if fetch_splits is not None and last_ratio is not None and last_ratio < 1:
        try:
            history = fetch_splits()
        except Exception as error:
            log.debug("split history unavailable: %s", error)
    z = None
    if fetch_statements is not None and first_look:
        try:
            z = altman_z(*fetch_statements())
        except Exception as error:
            log.debug("statements unavailable: %s", error)

    splits = reverse_splits(info, history, calendar)
    past = [(d, r) for d, r in splits if d <= today]
    recent = [(d, r) for d, r in past if (today - d).days <= RECENT_DAYS]
    serial = [(d, r) for d, r in past if (today - d).days <= SERIAL_YEARS * 365]
    upcoming = calendar if calendar and calendar.get('Date') and calendar['Date'] > today else None

    def when(items):
        return ', '.join(f"{ratio_text(r)} on {d.isoformat()}" for d, r in items)

    signals = []

    def add(group, name, hit, value, known=True):
        signals.append({'Group': group, 'Signal': name, 'Value': value,
                        'Hit': bool(hit) if known else None})

    add('Reverse split', 'Reverse split in the last 12 months', recent, when(recent[-1:]) or 'none found')
    add('Reverse split', f'2+ reverse splits in {SERIAL_YEARS} years', len(serial) >= 2,
        f"{len(serial)}" + (f": {when(serial)}" if serial else ''))
    add('Reverse split', 'Upcoming reverse split', upcoming,
        f"{ratio_text(upcoming['Ratio'])} on {upcoming['Date'].isoformat()}" if upcoming else 'none announced')
    add('Severe distress', "Negative shareholders' equity", neg_equity, '' if neg_equity is None else
        ('liabilities exceed assets' if neg_equity else 'positive'), known=neg_equity is not None)
    add('Severe distress', f'Cash runway under {RUNWAY_MONTHS} months', runway is not None and runway < RUNWAY_MONTHS,
        'not burning cash' if runway is None and _num(f.get('Operating_Cash_Flow')) is not None
        else '' if runway is None else f"{runway:g} months",
        known=runway is not None or _num(f.get('Operating_Cash_Flow')) is not None)
    add('Severe distress', f"Altman Z'' under {ALTMAN_DISTRESS:g}", z is not None and z < ALTMAN_DISTRESS,
        '' if z is None else f"{z:.2f}", known=z is not None)
    add('Delisting', 'Price under $1 (exchange minimum bid)', price is not None and price < MIN_BID,
        '' if price is None else f"{price:.2f}", known=price is not None)
    add('Delisting', 'Trades over the counter', exchange in OTC_EXCHANGES, exchange or '', known=bool(exchange))
    for name, hit, value in warnings:
        add('Warning sign', name, hit, value, known=value != '')

    hits = {g: sum(1 for s in signals if s['Group'] == g and s['Hit']) for g in
            ('Reverse split', 'Severe distress', 'Delisting', 'Warning sign')}
    severe = hits['Severe distress'] + hits['Delisting']
    if (hits['Reverse split'] and severe) or severe >= 2:
        status = TOXIC
    elif hits['Reverse split'] or severe or hits['Warning sign'] >= 2:
        status = AT_RISK
    else:
        status = ''
    reasons = '; '.join(s['Signal'] + (f" ({s['Value']})" if s['Value'] else '')
                        for s in signals if s['Hit'] and s['Group'] != 'Warning sign')
    if status and hits['Warning sign']:
        warns = ', '.join(s['Signal'] for s in signals if s['Hit'] and s['Group'] == 'Warning sign')
        reasons = f"{reasons}; warning signs: {warns}" if reasons else f"warning signs: {warns}"
    fields = {
        'Toxic_Status': status,
        'Toxic_Reasons': reasons if status else '',
        'Reverse_Splits_3Y': len(serial),
        'Last_Reverse_Split': when(past[-1:]),
        'Upcoming_Reverse_Split': f"{ratio_text(upcoming['Ratio'])} on {upcoming['Date'].isoformat()}" if upcoming else '',
        'Cash_Runway_Months': runway if runway is not None else float('nan'),
        'Altman_Z': z if z is not None else float('nan'),
    }
    return fields, signals


def nasdaq_split_download(url: str = NASDAQ_SPLITS_URL) -> list[dict]:
    """Rows of the Nasdaq stock split calendar (JSON API, needs browser-like headers)."""
    return nasdaq_split_rows(nasdaq_split_doc(url))


def nasdaq_split_doc(url: str = NASDAQ_SPLITS_URL):
    """The Nasdaq split calendar's whole JSON answer (what OSA_FAM_SOURCES_RECORD keeps as sources.json 'nasdaq')."""
    headers = {
        'User-Agent': 'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) '
                      'Chrome/125 Safari/537.36',
        'Accept': 'application/json, text/plain, */*', 'Accept-Language': 'en-US,en;q=0.9',
        'Origin': 'https://www.nasdaq.com', 'Referer': 'https://www.nasdaq.com/',
    }
    with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=60) as resp:
        return json.loads(resp.read().decode('utf-8', 'replace'))


def nasdaq_split_rows(data) -> list[dict]:
    """The rows of a Nasdaq split calendar answer (the live one or a recorded one)."""
    table = (data or {}).get('data') or {}
    return table.get('rows') or ((table.get('calendar') or {}).get('rows')) or []


def load_split_calendar(today: datetime.date | None = None, downloader=None) -> dict:
    """{TICKER: {'Date', 'Ratio'}} for the reverse splits on the Nasdaq split calendar (announced, upcoming
    and the last year's), latest per ticker. Raises on a failed download; the caller decides."""
    today = today or datetime.date.today()
    rows = (downloader or nasdaq_split_download)()
    out = {}
    for row in rows:
        symbol = str(row.get('symbol') or '').strip().upper()
        ratio = split_ratio(row.get('ratio'))
        d = _date(row.get('executionDate') or row.get('payableDate'))
        if not symbol or ratio is None or ratio >= 1 or d is None or (today - d).days > RECENT_DAYS:
            continue
        if symbol not in out or d > out[symbol]['Date']:
            out[symbol] = {'Date': d, 'Ratio': ratio}
    log.info("Nasdaq split calendar: %d reverse splits", len(out))
    return out
