# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Company fundamentals from the Finviz Elite CSV export (subscription), as an alternative to the
Yahoo Ticker.info profile.

Finviz Elite is the primary source when an auth token is set: the overview, valuation, financial and
ownership tables are downloaded once per run (a few requests), joined by ticker, and mapped to the
same fields as fundamentals.extract(). Yahoo then fills only the fields Finviz does not carry
(EV/EBITDA, free and operating cash flow, analyst targets and recommendation, 52-week range, beta,
employees), so no scoring check is lost and a thin or failed Yahoo profile no longer empties a
company's fundamentals.

Magnitudes (market cap, share counts, average volume) are already converted to base units by the
finvizelite client; percentages and ratios are read as published.
"""

from __future__ import annotations

import logging
import math
import os
import sys

import numpy as np

_PYTHON_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _PYTHON_DIR not in sys.path:
    sys.path.insert(0, _PYTHON_DIR)

from get_market_data.finvizelite.client import (  # noqa: E402
    DEFAULT_EXCHANGES, FinvizEliteError, export_table, frame_from_raw_table, parse_number, raw_table,
)

log = logging.getLogger('osa_fam.elite')

# The four Elite tables joined for a company's fundamentals (overview carries the name/sector)
ELITE_TABLES = ('overview', 'valuation', 'financial', 'ownership')

# FAM field -> Finviz Elite export column (base units / fractions after the client's conversion)
ELITE_NUMBERS = {
    'Price': 'Price', 'Trailing_PE': 'P/E', 'Forward_PE': 'Forward P/E', 'PEG': 'PEG',
    'Price_To_Book': 'P/B', 'Price_To_Sales': 'P/S', 'ROE': 'Return on Equity', 'ROA': 'Return on Assets',
    'Profit_Margin': 'Profit Margin', 'Operating_Margin': 'Operating Margin', 'Gross_Margin': 'Gross Margin',
    'Current_Ratio': 'Current Ratio', 'Quick_Ratio': 'Quick Ratio', 'Dividend_Yield': 'Dividend Yield',
    'Market_Cap': 'Market Cap', 'Short_Percent_Of_Float': 'Short Float', 'Short_Ratio': 'Short Ratio',
    'Float_Shares': 'Shares Float', 'Avg_Volume': 'Average Volume', 'Insider_Own': 'Insider Ownership',
    'Institution_Own': 'Institutional Ownership',
    'Revenue_Growth': 'Sales Growth Past 5 Years',   # Finviz has 5-year sales growth, not Yahoo's YoY
    'Earnings_Growth': 'EPS Growth This Year',        # Finviz has this-year EPS growth, not Yahoo's YoY
}
ELITE_TEXTS = {'Company': 'Company', 'Sector': 'Sector', 'Industry': 'Industry'}


def _text(value) -> str:
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return ''
    return str(value).strip()


def extract_elite(row: dict) -> dict:
    """The fundamentals of one company from a joined Elite row (NaN for a missing number)."""
    out = {field: parse_number(row.get(col)) for field, col in ELITE_NUMBERS.items()}
    out['Debt_To_Equity'] = parse_number(row.get('Total Debt/Equity'))   # Finviz reports it as a ratio
    for field, col in ELITE_TEXTS.items():
        out[field] = _text(row.get(col))
    return out


def merge_fundamentals(base: dict, elite: dict | None) -> dict:
    """Overlay Elite fundamentals on the Yahoo-derived ones: Elite wins wherever it has a value, Yahoo
    fills the rest. Target upside is recomputed from whichever price and target survive."""
    if not elite:
        return base
    out = dict(base)
    for key, value in elite.items():
        if isinstance(value, str):
            if value:
                out[key] = value
        elif value is not None and not (isinstance(value, float) and math.isnan(value)):
            out[key] = value
    price, target = out.get('Price'), out.get('Target_Mean')
    good = lambda v: v is not None and not (isinstance(v, float) and math.isnan(v)) and v
    out['Target_Upside'] = target / price - 1 if good(price) and good(target) else np.nan
    return out


def recording_downloader(auth: str, tables: dict, exchanges=DEFAULT_EXCHANGES, avg_volume: str = 'Over 50K',
                         retries: int = 3, retry_wait: float = 60.0, sleep: float = 2.0):
    """downloader(table) for load_elite_fundamentals: the live export, each exchange's body also kept in
    tables[table][exchange] as {'cols', 'rows'} (OSA_FAM_SOURCES_RECORD; osa_prod fam_fund.h's sources.json form)."""
    def fetch(table):
        def sink(exchange, raw):
            tables.setdefault(table, {})[exchange] = raw_table(raw)
        return export_table(table, auth, exchanges, avg_volume, retries, retry_wait, sleep=sleep, raw_sink=sink)
    return fetch


def replay_downloader(saved: dict, exchanges=DEFAULT_EXCHANGES):
    """downloader(table) from a recorded sources.json 'finviz' part (OSA_FAM_SOURCES_REPLAY; osa_prod's or ours):
    the same frames the live export gives, no request. A table or exchange the recording lacks raises
    FinvizEliteError (the run goes on with Yahoo only, as on a failed download)."""
    import pandas as pd

    def fetch(table):
        frames, empty = [], None
        for exchange in exchanges:
            try:
                got = saved[table][exchange]
            except (KeyError, TypeError):
                raise FinvizEliteError(f"{table} table: {exchange} not in the replayed sources") from None
            df = frame_from_raw_table(got)
            if 'Ticker' not in df.columns:
                raise FinvizEliteError(f"{table} table missing a Ticker column")
            if df.empty:
                empty = df if empty is None else empty
                continue
            frames.append(df)
        if frames:
            return pd.concat(frames, ignore_index=True)
        return empty if empty is not None else pd.DataFrame()
    return fetch


def load_elite_fundamentals(auth: str, exchanges=DEFAULT_EXCHANGES, avg_volume: str = 'Over 50K',
                            retries: int = 3, retry_wait: float = 60.0, sleep: float = 2.0,
                            downloader=None) -> dict:
    """
    {TICKER: fundamentals dict} for every US company, from the Elite tables joined by ticker.
    Raises FinvizEliteError when a table could not be downloaded. `downloader(table)` is for the
    tests; by default it calls the Elite client.
    """
    import pandas as pd

    def fetch(table):
        if downloader is not None:
            return downloader(table)
        return export_table(table, auth, exchanges, avg_volume, retries, retry_wait, sleep=sleep)

    merged = None
    for table in ELITE_TABLES:
        df = fetch(table)
        if df is None or 'Ticker' not in df.columns:
            raise FinvizEliteError(f"{table} table missing a Ticker column")
        if merged is None:
            merged = df
        else:
            merged = merged.merge(df[['Ticker'] + [c for c in df.columns if c not in merged.columns]],
                                  on='Ticker', how='outer')
    out = {}
    for row in (merged if merged is not None else pd.DataFrame()).to_dict(orient='records'):
        ticker = str(row.get('Ticker', '')).strip().upper()
        if ticker:
            out[ticker] = extract_elite(row)
    log.info("Finviz Elite fundamentals: %d companies", len(out))
    return out
