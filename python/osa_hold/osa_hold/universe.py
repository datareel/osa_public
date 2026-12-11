# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The stock pool of the swing trade (TAM) and long hold (FAM) top 10 lists.

The pool is a broad, liquid list of US stocks with price, market cap and volume, read from the first
source that answers:

  1. tables  the newest screener tables OSA SIP already saved under ~/osa_data/var/stock_market_data
             (overview + ownership, up to max_age_hours old, so the pool costs no extra download on a
             weekday; SIP saves them every few minutes while it runs)
  2. elite   the screener subscription export (overview + ownership), when its token is set
  3. nasdaq  the free Nasdaq stock screener (price, day volume, market cap)
  4. seed    the fixed list of large, liquid US stocks in seed_pool.txt (no screener at all)

Then the model's filters (price, market cap, dollar volume, no ETFs or funds) and its ranking: TAM ranks
by dollar volume (the most traded first), FAM by market cap (the largest first), and keeps the first `pool`.
Watch list tickers never enter the pool: they stay under their profile.
"""

from __future__ import annotations

import logging
import math
import os
import re
import sys
import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

from .profiles import TICKER_PATTERN

log = logging.getLogger('osa_hold.universe')

SEED_FILE = Path(__file__).resolve().parent / 'seed_pool.txt'
TABLE_RE = re.compile(r'^finviz(?:finance|elite)_(?P<table>[a-z]+)_stock_table_\d{8}_\d{6}_(?P<epoch>\d+)\.csv$')
COLUMNS = {'Ticker': 'Ticker', 'Company': 'Company', 'Sector': 'Sector', 'Industry': 'Industry',
           'Market Cap': 'Market_Cap', 'Price': 'Price', 'Volume': 'Volume', 'Avg Volume': 'Avg_Volume',
           'Average Volume': 'Avg_Volume', 'Country': 'Country'}
TEXT = {'Ticker', 'Company', 'Sector', 'Industry', 'Country'}
FUND_INDUSTRY = 'exchange traded fund'


@dataclass
class PoolSettings:
    pool: int = 150                 # stocks kept after the ranking
    rank_by: str = 'dollar_volume'  # dollar_volume (TAM) | market_cap (FAM)
    min_price: float = 10.0
    min_market_cap: float = 2e9
    min_dollar_volume: float = 20e6  # average (or the day's) volume x price
    max_age_hours: float = 96.0     # saved screener tables this old are still used (a long weekend)
    source: str = 'auto'            # auto | tables | elite | nasdaq | seed


def parse_number(value):
    """1.5, '1.5', '-1.15%' (-> -0.0115), '1.2M', '$3.40', '-' or '' (-> NaN)."""
    if value is None or isinstance(value, bool):
        return np.nan
    if isinstance(value, (int, float, np.number)):
        return float(value)
    text = str(value).strip().replace(',', '').replace('$', '')
    if text in ('', '-', '--', 'N/A', 'NA', 'nan', 'NaN', 'None'):
        return np.nan
    scale = 1.0
    if text.endswith('%'):
        text, scale = text[:-1], 0.01
    elif text[-1:] in ('K', 'M', 'B', 'T'):
        scale = {'K': 1e3, 'M': 1e6, 'B': 1e9, 'T': 1e12}[text[-1]]
        text = text[:-1]
    try:
        return float(text) * scale
    except ValueError:
        return np.nan


def normalize(df: pd.DataFrame) -> pd.DataFrame:
    df = df.loc[:, [c for c in df.columns if c in COLUMNS]].rename(columns=COLUMNS)
    df = df.loc[:, ~df.columns.duplicated()].copy()
    for col in df.columns:
        if col not in TEXT:
            df[col] = df[col].map(parse_number)
    df['Ticker'] = df['Ticker'].astype(str).str.strip().str.upper()
    df = df[df['Ticker'].map(lambda t: bool(TICKER_PATTERN.match(t)))]
    return df.drop_duplicates('Ticker').reset_index(drop=True)


def _join(frames: list[pd.DataFrame]) -> pd.DataFrame:
    merged = None
    for df in frames:
        if df is None or df.empty:
            continue
        df = normalize(df)
        merged = df if merged is None else merged.merge(
            df[['Ticker'] + [c for c in df.columns if c not in merged.columns]], on='Ticker', how='left')
    if merged is None or merged.empty:
        raise RuntimeError('no table')
    return merged


def saved_tables(folder: Path, max_age_hours: float, now: float | None = None) -> pd.DataFrame:
    """The newest saved overview table (and ownership table, for the average volume) within max_age_hours."""
    now = time.time() if now is None else now
    best: dict = {}
    if folder.is_dir():
        for path in folder.iterdir():
            m = TABLE_RE.match(path.name)
            if not m or m.group('table') not in ('overview', 'ownership'):
                continue
            epoch = int(m.group('epoch'))
            if now - epoch <= max_age_hours * 3600 and epoch > best.get(m.group('table'), (0, None))[0]:
                best[m.group('table')] = (epoch, path)
    if 'overview' not in best:
        raise RuntimeError(f'no saved screener table in the last {max_age_hours:g} hours')
    frames = [pd.read_csv(best['overview'][1])]
    if 'ownership' in best:
        frames.append(pd.read_csv(best['ownership'][1]))
    log.info("stock pool: saved screener tables %s", ', '.join(p.name for _, p in best.values()))
    return _join(frames)


def elite_tables(auth: str) -> pd.DataFrame:
    """Overview + ownership from the screener subscription export (average volume over 500K)."""
    if not auth:
        raise RuntimeError('no screener subscription token')
    python_dir = str(Path(__file__).resolve().parents[2])
    if python_dir not in sys.path:
        sys.path.insert(0, python_dir)
    from get_market_data.finvizelite import client
    frames = []
    for table in ('overview', 'ownership'):
        try:
            frames.append(client.export_table(table, auth, avg_volume='Over 500K', extra_filters=['sh_price_o5']))
        except Exception as error:
            if not frames:
                raise RuntimeError(f'screener export failed: {error}') from None
            log.warning("stock pool: %s table failed (%s), using the day's volume", table, error)
    return _join(frames)


def nasdaq_table(downloader=None) -> pd.DataFrame:
    """The free Nasdaq stock screener: ticker, name, price, the day's volume, market cap, sector."""
    if downloader is None:
        python_dir = str(Path(__file__).resolve().parents[2] / 'osa_sip')
        if python_dir not in sys.path:
            sys.path.insert(0, python_dir)
        from osa_sip.universe import nasdaq_download as downloader
    try:
        rows = downloader()
    except Exception as error:
        raise RuntimeError(f'Nasdaq screener failed: {type(error).__name__}: {error}') from None
    out = [{'Ticker': str(q.get('symbol', '')).strip().upper(), 'Company': (q.get('name') or '').strip(),
            'Price': q.get('lastsale'), 'Volume': q.get('volume'), 'Market Cap': q.get('marketCap'),
            'Sector': (q.get('sector') or '').strip(), 'Industry': (q.get('industry') or '').strip()} for q in rows]
    return _join([pd.DataFrame(out)])


def seed_table(path: Path = SEED_FILE) -> pd.DataFrame:
    tickers = []
    for line in path.read_text(encoding='utf-8').splitlines():
        tickers += [w.strip().upper() for w in line.split('#', 1)[0].replace(',', ' ').split()]
    tickers = [t for t in dict.fromkeys(tickers) if TICKER_PATTERN.match(t)]
    if not tickers:
        raise RuntimeError(f'no tickers in {path}')
    return pd.DataFrame({'Ticker': tickers})


def apply_filters(df: pd.DataFrame, s: PoolSettings) -> pd.DataFrame:
    """The model's floors and ranking. A stock missing a number passes that floor (the seed list has none)."""
    df = df.copy()
    for col in ('Price', 'Market_Cap', 'Volume', 'Avg_Volume'):
        if col not in df.columns:
            df[col] = np.nan
    vol = df['Avg_Volume'].where(df['Avg_Volume'].notna(), df['Volume'])
    df['Dollar_Volume'] = vol * df['Price']
    keep = pd.Series(True, index=df.index)
    keep &= ~(df['Price'] < s.min_price)
    keep &= ~(df['Market_Cap'] < s.min_market_cap)
    keep &= ~(df['Dollar_Volume'] < s.min_dollar_volume)
    if 'Industry' in df.columns:
        keep &= df['Industry'].fillna('').astype(str).str.strip().str.lower() != FUND_INDUSTRY
    df = df[keep]
    key = 'Market_Cap' if s.rank_by == 'market_cap' else 'Dollar_Volume'
    df = df.sort_values([key, 'Ticker'], ascending=[False, True], na_position='last').reset_index(drop=True)
    df['Pool_Rank'] = np.arange(1, len(df) + 1)
    return df.head(s.pool).reset_index(drop=True)


CHAIN = {'auto': ('tables', 'elite', 'nasdaq', 'seed'), 'tables': ('tables',), 'elite': ('elite',),
         'nasdaq': ('nasdaq',), 'seed': ('seed',)}


def stock_pool(root: Path, s: PoolSettings, auth: str | None = None, nasdaq_downloader=None,
               now: float | None = None) -> tuple[pd.DataFrame, str]:
    """(the pool, the source used). The pool is empty only when every source failed."""
    auth = os.environ.get('FINVIZ_AUTH_TOKEN', '') if auth is None else auth
    for step in CHAIN.get(s.source, CHAIN['auto']):
        try:
            if step == 'tables':
                new, old = root / 'var' / 'stock_market_data', root / 'proc' / 'stock_market_data'  # proc/ before 11-02n
                raw = saved_tables(new if new.exists() or not old.exists() else old, s.max_age_hours, now)
            elif step == 'elite':
                raw = elite_tables(auth)
            elif step == 'nasdaq':
                raw = nasdaq_table(nasdaq_downloader)
            else:
                raw = seed_table()
        except Exception as error:   # the next source
            log.warning("stock pool: %s source unavailable (%s)", step, error)
            continue
        pool = apply_filters(raw, s)
        if pool.empty:
            log.warning("stock pool: no stock of the %s source passed the filters", step)
            continue
        log.info("stock pool: %d stocks from the %s source (%d before the filters)", len(pool), step, len(raw))
        return pool, step
    return pd.DataFrame(columns=['Ticker']), ''


def finite(value) -> float | None:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(v) or math.isinf(v) else v
