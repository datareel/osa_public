# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The candidate list: every US stock with enough average volume, pre-screened for activity.

Finviz gives the broadest list. The overview, technical, performance and ownership tables are joined
by ticker, so each stock has its price, change, gap, volume, relative volume, ATR, RSI, distance
from its moving averages, float and short interest. The tables are downloaded by
python/get_market_data/finvizfinance/get_finvizfinance_stock_table.py, which asks for one exchange
at a time with pauses and retries because Finviz blocks large downloads. A table downloaded in the
last few hours is reused, including the ones written for automate/download_finvizfinance_table.sh
(same file names). With a Finviz Elite auth token (settings.finviz_auth / FINVIZ_AUTH_TOKEN) the
downloader pulls the Elite CSV export instead of scraping, which gets past the Cloudflare bot wall.

Other candidate sources, so a run still works when the Finviz screener is blocked:
  - Nasdaq: the free Nasdaq stock screener API (price, change, volume, market cap; no gap/ATR/RSI,
    which the full per-stock analysis works out from price history anyway).
  - Yahoo: the most active, gainers and losers predefined screens.
  - Seed: a fixed watch-list file (settings.seed_file), analyzed in full with no screener.
'auto' tries Finviz, then Nasdaq, then Yahoo.

The free data feeds ($OSA_DATA/flags/data_feeds free, get_market_data/market_reader.py; osa_prod free_screens.h):
no Finviz Elite request in the screens (the token is not used: no movers, gainers or table exports), 'auto' is
Nasdaq, then Yahoo, and 'finviz' reads only the saved table files of the last finviz_max_age hours (no download).

The pre-screen score ranks the list by how much is happening today (relative volume, price move,
gap and range), and only the best candidates get the full analysis (one price history download
each).
"""

from __future__ import annotations

import datetime
import logging
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Callable

import numpy as np
import pandas as pd

from .config import Paths, Settings, TICKER_PATTERN

log = logging.getLogger('osa_sip.universe')


def free_feeds() -> bool:
    """True with the free data feeds (flags/data_feeds free or OSA_DATA_FEEDS=free; market_reader.mode)."""
    from . import marketdata  # noqa: F401 - python/ on sys.path
    from get_market_data import market_reader
    return market_reader.free_mode()


def elite_token(settings) -> str:
    """The Finviz Elite token the screens may use: '' with the free data feeds (osa_fetch.cpp screens clears it)."""
    return '' if free_feeds() else (getattr(settings, 'finviz_auth', '') or '')


# Tables written by either downloader: finvizfinance_* (scrape) or finvizelite_* (Elite export)
FINVIZ_FILE_RE = re.compile(r'^finviz(?:finance|elite)_(?P<table>[a-z]+)_stock_table_\d{8}_\d{6}_(?P<epoch>\d+)\.csv$')

# Finviz column names (as finvizfinance returns them) -> the names used here
FINVIZ_COLUMNS = {
    'Ticker': 'Ticker', 'Company': 'Company', 'Sector': 'Sector', 'Industry': 'Industry', 'Country': 'Country',
    'Market Cap': 'Market_Cap', 'P/E': 'PE', 'Price': 'Price', 'Change': 'Change', 'Change %': 'Change',
    'Volume': 'Volume', 'Avg Volume': 'Avg_Volume', 'Rel Volume': 'Rel_Volume', 'Gap': 'Gap', 'ATR': 'ATR',
    'RSI': 'RSI', 'SMA20': 'SMA20_Dist', 'SMA50': 'SMA50_Dist', 'SMA200': 'SMA200_Dist',
    '52W High': 'High52_Dist', '52W Low': 'Low52_Dist', 'Change from Open': 'Change_From_Open',
    'Change from Open %': 'Change_From_Open', 'Beta': 'Beta', 'Float': 'Float', 'Outstanding': 'Outstanding',
    'Short Float': 'Short_Float', 'Short Ratio': 'Short_Ratio', 'Insider Own': 'Insider_Own',
    'Inst Own': 'Inst_Own', 'Perf Week': 'Perf_Week', 'Perf Month': 'Perf_Month', 'Volatility W': 'Volatility_W',
    'Volatility M': 'Volatility_M', 'Recom': 'Recom',
    # Finviz Elite CSV export uses the full column names; map them to the same internal names so a
    # table from either downloader reads the same. Anything not mapped (some technical columns) is
    # simply recomputed from Yahoo price history during the full per-stock analysis.
    'Change': 'Change', 'Average Volume': 'Avg_Volume', 'Relative Volume': 'Rel_Volume',
    'Average True Range': 'ATR', 'Change from Open': 'Change_From_Open', '52-Week High': 'High52_Dist',
    '52-Week Low': 'Low52_Dist', 'Shares Outstanding': 'Outstanding', 'Shares Float': 'Float',
    'Insider Ownership': 'Insider_Own', 'Institutional Ownership': 'Inst_Own',
    'Performance (Week)': 'Perf_Week', 'Performance (Month)': 'Perf_Month',
    'Volatility (Week)': 'Volatility_W', 'Volatility (Month)': 'Volatility_M',
}
TEXT_COLUMNS = {'Ticker', 'Company', 'Sector', 'Industry', 'Country'}


def parse_number(value):
    """Finviz numbers: 1.5, '1.5', '-1.15%' (-> -0.0115), '1.2M', '3.4B', '-' or blank (-> NaN)."""
    if value is None:
        return np.nan
    if isinstance(value, (int, float, np.number)) and not isinstance(value, bool):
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


def normalize_finviz(df: pd.DataFrame) -> pd.DataFrame:
    """Renames the columns, converts the numbers and drops rows without a valid ticker."""
    if df is None or df.empty:
        return pd.DataFrame(columns=['Ticker'])
    df = df.loc[:, [c for c in df.columns if c in FINVIZ_COLUMNS]].rename(columns=FINVIZ_COLUMNS)
    df = df.loc[:, ~df.columns.duplicated()].copy()
    for col in df.columns:
        if col not in TEXT_COLUMNS:
            df[col] = df[col].map(parse_number)
    # a blank ticker stays NaN through astype(str) in this pandas (11/02 09:18-10:31: every screener run crashed)
    df['Ticker'] = df['Ticker'].map(lambda t: str(t).strip().upper() if isinstance(t, str) else '')
    df = df[df['Ticker'].map(lambda t: bool(TICKER_PATTERN.match(t)))]
    return df.drop_duplicates('Ticker').reset_index(drop=True)


def latest_finviz_file(directory: Path, table: str, max_age_hours: float, now: float | None = None) -> Path | None:
    """The newest saved table of this kind that is at most max_age_hours old."""
    now = time.time() if now is None else now
    best = None
    if not directory.is_dir():
        return None
    for path in directory.iterdir():
        m = FINVIZ_FILE_RE.match(path.name)
        if not m or m.group('table') != table:
            continue
        epoch = int(m.group('epoch'))
        if now - epoch <= max_age_hours * 3600 and (best is None or epoch > best[0]):
            best = (epoch, path)
    return best[1] if best else None


def finviz_file_name(table: str, when: datetime.datetime) -> str:
    """Same name as get_finvizfinance_stock_table.py, so the two share downloads."""
    return f"finvizfinance_{table}_stock_table_{when:%Y%m%d_%H%M%S}_{int(when.timestamp())}.csv"


def run_finviz_script(tables: list[str], settings: Settings, paths: Paths) -> int:
    """
    Downloads Finviz tables with python/get_market_data/finvizfinance/get_finvizfinance_stock_table.py,
    which requests one exchange at a time with pauses and retries, because Finviz blocks large
    downloads. The script writes the tables to paths.market_data. Returns its exit code (0 every
    table written, 2 some, 1 none; -1 when it could not be started or ran too long).
    """
    # With an Elite token, download from the subscription CSV export; otherwise scrape with finvizfinance.
    token = elite_token(settings)
    elite = bool(token)
    script = Path(settings.finvizelite_script if elite else settings.finviz_script)
    if not script.is_file():
        log.error("Finviz download script not found: %s", script)
        return -1
    command = [sys.executable, str(script), '--path', str(paths.market_data), '--tables', ','.join(tables),
               '--avg-volume', settings.finviz_avg_volume, '--sleep', f"{settings.finviz_sleep:g}",
               '--retries', str(settings.finviz_retries), '--retry-wait', f"{settings.finviz_retry_wait:g}"]
    command += ['--geo', finviz_geo(settings)] if elite else ['--verbose', '0']   # the Elite script has no --verbose
    if elite and getattr(settings, 'finviz_exchanges', ''):        # the profile table: ALL (one export)
        command += ['--exchanges', settings.finviz_exchanges]
    # Pass the Finviz Elite token through the child's environment, not the command line, so it is not
    # visible in `ps` or logged with the command. The Elite download script reads FINVIZ_AUTH_TOKEN.
    env = os.environ.copy()
    if elite:
        env['FINVIZ_AUTH_TOKEN'] = token
    log.info("Finviz: downloading the %s tables with %s%s", ', '.join(tables), script.name,
             ' (Elite export)' if elite else '')
    log.debug("running %s", ' '.join(command))
    try:
        done = subprocess.run(command, capture_output=True, text=True, timeout=settings.finviz_timeout, env=env)
    except subprocess.TimeoutExpired:
        log.error("Finviz download stopped after %gs (--finviz-timeout)", settings.finviz_timeout)
        return -1
    except OSError as error:
        log.error("Finviz download script could not be started: %s", error)
        return -1
    for line in (done.stdout + done.stderr).splitlines():
        line = line.rstrip()
        if line:
            log.log(logging.WARNING if line.startswith(('WARNING', 'ERROR', 'Traceback')) else logging.DEBUG,
                    "finviz script: %s", line)
    log.info("Finviz download script finished with exit code %d", done.returncode)
    return done.returncode


def finviz_universe(settings: Settings, paths: Paths, downloader: Callable | None = None,
                    now: datetime.datetime | None = None) -> pd.DataFrame:
    """
    Joins the Finviz tables by ticker. Tables downloaded in the last finviz_max_age hours are reused;
    the others are downloaded in one run of the download script (downloader). Raises RuntimeError
    when no table could be read.
    """
    downloader = downloader or run_finviz_script
    now = now or datetime.datetime.now()
    paths.market_data.mkdir(parents=True, exist_ok=True)
    tables = list(settings.finviz_tables)

    def fresh(table):
        return latest_finviz_file(paths.market_data, table, settings.finviz_max_age, max(now.timestamp(), time.time()))

    missing = [t for t in tables if fresh(t) is None]
    if missing and free_feeds():          # the free data feeds: no Finviz request, the saved tables only (PROD)
        log.warning("data feeds free: Finviz %s table(s) with no file in the last %g hours are not downloaded",
                    ', '.join(missing), settings.finviz_max_age)
    elif missing:
        downloader(missing, settings, paths)
    merged = None
    for table in tables:
        path = fresh(table)
        if path is None:
            log.warning("Finviz %s table: no download in the last %g hours, left out", table, settings.finviz_max_age)
            continue
        log.info("Finviz %s table: %s", table, path.name)
        try:
            # No index_col: the finvizfinance scrape writes a leading index column and the
            # finvizelite export does not; reading without one handles both (normalize_finviz drops
            # the scrape's extra 'Unnamed: 0' column, and the Elite file's Ticker column survives).
            df = normalize_finviz(pd.read_csv(path, keep_default_na=False, na_values=['']))   # NA is a ticker
        except Exception as error:   # a damaged file is skipped like a missing one
            log.warning("Finviz %s table: could not read %s: %s", table, path.name, error)
            continue
        if df.empty:
            continue
        if merged is None:
            merged = df
        else:   # keep the first table's copy of shared columns (price, change, volume)
            merged = merged.merge(df[['Ticker'] + [c for c in df.columns if c not in merged.columns]],
                                  on='Ticker', how='outer')
    if merged is None or merged.empty:
        raise RuntimeError('no Finviz table could be read')
    merged['Source'] = 'Finviz'
    return merged


def finviz_geo(settings) -> str:
    """The Finviz Elite exports' country filter: 'usa' (geo_usa) or 'all'. finviz_countries 'auto' (the default,
    design rule 11/02: "we only need the US restriction if we fall back to the free downloads"): every company on
    NASDAQ / NYSE / AMEX with the Elite export (the free finvizfinance scrape keeps Country USA); 'usa' / 'all'
    force it."""
    c = str(getattr(settings, 'finviz_countries', 'auto') or 'auto').lower()
    return 'usa' if c == 'usa' else 'all'


# Finviz "Relative Volume", "Price over" and "Change up" filter codes (the UI presets); a requested
# threshold maps down to the nearest code at or below it.
REL_VOLUME_STEPS = (0.25, 0.5, 0.75, 1, 1.5, 2, 3, 5, 10, 20)
PRICE_OVER_STEPS = (1, 2, 3, 4, 5, 7, 10, 15, 20, 30, 40, 50)
CHANGE_UP_STEPS = (1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 15, 20)   # percent, Finviz "Change - Up x%" presets


def _rel_volume_filter(x: float) -> str | None:
    if not x or x <= 0:
        return None
    step = max((c for c in REL_VOLUME_STEPS if c <= x), default=REL_VOLUME_STEPS[0])
    return f"sh_relvol_o{step:g}"


def _price_over_filter(x: float) -> str | None:
    if not x or x <= 0:
        return None
    step = max((c for c in PRICE_OVER_STEPS if c <= x), default=None)
    return f"sh_price_o{step}" if step else None


def _change_up_filter(x: float) -> str | None:
    """Finviz 'Change - Up' filter code for a fraction (0.02 -> up 2% -> 'ta_change_u2'). The move
    is the stock's change for the live session; during the extended hours Finviz's real-time quotes
    make that the pre-market or after-hours move."""
    pct = (x or 0) * 100
    if pct <= 0:
        return 'ta_change_u'                                 # up at all
    step = max((c for c in CHANGE_UP_STEPS if c <= pct), default=None)
    return f"ta_change_u{step}" if step else 'ta_change_u'


def _finvizelite_client():
    """The Finviz Elite client module (python/get_market_data), importable without installing."""
    python_dir = str(Path(__file__).resolve().parents[2])
    if python_dir not in sys.path:
        sys.path.insert(0, python_dir)
    from get_market_data.finvizelite import client as fvz
    return fvz


def finviz_movers(settings: Settings, paths: Paths, now: datetime.datetime | None = None,
                  client=None) -> pd.DataFrame:
    """
    A second Finviz Elite pass for TODAY's movers: a lower average-volume floor
    (settings.movers_avg_volume) plus a relative-volume bar (settings.movers_min_rel_volume), so
    pre-market gappers and news runners whose 20-day average volume is under the main floor still
    enter the universe. Best effort - any failure returns an empty frame and the run continues on the
    main universe. Not cached (movers are time-sensitive, so each run pulls fresh).
    """
    token = elite_token(settings)
    if not settings.movers_screen or not token:
        return pd.DataFrame()
    try:
        fvz = client or _finvizelite_client()
    except Exception as error:   # the Elite client is optional; the run still works without movers
        log.warning("movers screen: Finviz Elite client unavailable (%s)", error)
        return pd.DataFrame()
    filters = [f for f in (_rel_volume_filter(settings.movers_min_rel_volume),
                           _price_over_filter(settings.movers_min_price)) if f]
    merged = None
    for table in settings.finviz_tables:
        try:
            df = fvz.export_table(table, token, avg_volume=settings.movers_avg_volume,
                                  extra_filters=filters, sleep=settings.finviz_sleep, geo=finviz_geo(settings))
        except Exception as error:
            log.warning("movers screen: %s table failed (%s)", table, error)
            continue
        if df is None or df.empty:
            continue
        df = normalize_finviz(df)
        if merged is None:
            merged = df
        else:
            merged = merged.merge(df[['Ticker'] + [c for c in df.columns if c not in merged.columns]],
                                  on='Ticker', how='outer')
    if merged is None or merged.empty:
        log.info("movers screen: no movers matched (avg vol %s, rel vol >= %g, price >= %.2f)",
                 settings.movers_avg_volume, settings.movers_min_rel_volume, settings.movers_min_price)
        return pd.DataFrame()
    # Python backstop for the relative-volume bar, in case the Finviz filter is approximate or dropped
    if 'Rel_Volume' in merged.columns:
        rvol = merged['Rel_Volume']
        if 'Volume' in merged.columns and 'Avg_Volume' in merged.columns:
            rvol = rvol.fillna(merged['Volume'] / merged['Avg_Volume'].replace(0, np.nan))
        merged = merged[rvol.fillna(0) >= settings.movers_min_rel_volume]
    merged['Source'] = 'Finviz movers'
    log.info("movers screen: %d movers (avg vol %s, rel vol >= %g, price >= %.2f)", len(merged),
             settings.movers_avg_volume, settings.movers_min_rel_volume, settings.movers_min_price)
    return merged


GAINERS_ARCHIVE = Path('var') / 'osa_sip' / 'finviz_gainers'       # the raw gainers exports, a day folder each
GAINERS_ARCHIVE_OLD = Path('proc') / 'osa_sip' / 'finviz_gainers'  # before 2026-11-02n (read fallback)
GAINERS_KEEP_DAYS = 10


def _archive_gainers(df: pd.DataFrame, table: str, paths: Paths, now: datetime.datetime | None) -> None:
    """Keep the raw Finviz gainers export as it came (var/osa_sip/finviz_gainers/<day>/<table>_<HHMMSS>.csv), so an
    odd row can be looked at later (11/02 09:18 the crashing row was gone with the export). Best effort; day folders
    past GAINERS_KEEP_DAYS are removed."""
    import shutil
    try:
        when = now or datetime.datetime.now()
        from osa_sip.var_paths import pick
        root = pick(Path(paths.root) / GAINERS_ARCHIVE, Path(paths.root) / GAINERS_ARCHIVE_OLD)
        day = root / f"{when:%Y-%m-%d}"
        day.mkdir(parents=True, exist_ok=True)
        df.to_csv(day / f"{table}_{when:%H%M%S}.csv", index=False)
        for old in sorted(p for p in root.iterdir() if p.is_dir())[:-GAINERS_KEEP_DAYS]:
            shutil.rmtree(old, ignore_errors=True)
    except Exception as error:      # noqa: BLE001 - the archive never stops the screen
        log.warning("gainers screen: export not archived (%s)", error)


def finviz_gainers(settings: Settings, paths: Paths, now: datetime.datetime | None = None,
                   client=None) -> pd.DataFrame:
    """
    A dedicated Finviz Elite pass for the session's GAINERS: the whole market filtered to stocks up at
    least settings.movers_min_change, above a price floor and a (low) average-volume floor, sorted by
    change so the biggest gainer is first. This screens the market directly, so it catches extended-
    hours runners that never entered the main universe (their regular-session volume was too low). It
    feeds the dedicated pre-market / intraday / after-hours gainers lists. Finviz's change is the
    stock's live-session move, so during the extended hours it reflects the pre-market or after-hours
    move (Elite real-time quotes). Best effort - any failure returns an empty frame and the pipeline
    falls back to ranking the main universe by change. Not cached (gainers are time-sensitive).
    """
    token = elite_token(settings)
    if not settings.gainers_screen or not token:
        return pd.DataFrame()
    try:
        fvz = client or _finvizelite_client()
    except Exception as error:   # the Elite client is optional; the lists still work off the universe
        log.warning("gainers screen: Finviz Elite client unavailable (%s)", error)
        return pd.DataFrame()
    filters = [f for f in (_change_up_filter(settings.movers_min_change),
                           _price_over_filter(settings.gainers_min_price)) if f]
    merged = None
    for table in settings.finviz_tables:
        try:
            df = fvz.export_table(table, token, avg_volume=settings.gainers_avg_volume,
                                  extra_filters=filters, sort='-change', sleep=settings.finviz_sleep,
                                  geo=finviz_geo(settings))
        except Exception as error:
            log.warning("gainers screen: %s table failed (%s)", table, error)
            continue
        if df is None or df.empty:
            continue
        _archive_gainers(df, table, paths, now)
        df = normalize_finviz(df)
        if merged is None:
            merged = df
        else:
            merged = merged.merge(df[['Ticker'] + [c for c in df.columns if c not in merged.columns]],
                                  on='Ticker', how='outer')
    if merged is None or merged.empty:
        log.info("gainers screen: nothing up >= %.1f%% (avg vol %s, price >= %.2f)",
                 100 * settings.movers_min_change, settings.gainers_avg_volume, settings.gainers_min_price)
        return pd.DataFrame()
    # Python backstop for the change bar, in case the Finviz filter is approximate
    if 'Change' in merged.columns:
        merged = merged[pd.to_numeric(merged['Change'], errors='coerce').fillna(-1) >= settings.movers_min_change]
    merged['Source'] = 'Finviz gainers'
    log.info("gainers screen: %d gainers up >= %.1f%% (avg vol %s, price >= %.2f)", len(merged),
             100 * settings.movers_min_change, settings.gainers_avg_volume, settings.gainers_min_price)
    return merged


def afterhours_gainers(settings: Settings, paths: Paths, now: datetime.datetime | None = None,
                       client=None) -> pd.DataFrame:
    """
    The session's gainers after the close, by the AFTER-HOURS move. After 4 PM Finviz's Change column
    is still the regular session's move (checked on 2026-10-23: CLRO showed +69% at the 3.25 close
    while it traded 2.93, -9.8%, after hours), so finviz_gainers would list the day's winners. This
    pass reads the Elite export's After-Hours Change, Close and Volume columns for the whole market
    instead: Change becomes the after-hours change and Price the after-hours price (the day's are kept
    in Day_Change / Day_Close). A stock needs settings.afterhours_min_volume shares traded after the
    close and a move of at least settings.movers_min_change. Best effort, like finviz_gainers: any
    failure (or no token) returns an empty frame, and the after-hours list then says so - it never
    falls back to the day's move.
    """
    token = elite_token(settings)
    if not settings.gainers_screen or not token:
        return pd.DataFrame()
    try:
        fvz = client or _finvizelite_client()
    except Exception as error:
        log.warning("after-hours gainers: Finviz Elite client unavailable (%s)", error)
        return pd.DataFrame()
    filters = [f for f in (_price_over_filter(settings.gainers_min_price),) if f]
    try:
        raw = fvz.export_table('afterhours', token, avg_volume=settings.gainers_avg_volume,
                               extra_filters=filters, sleep=settings.finviz_sleep, geo=finviz_geo(settings))
    except Exception as error:
        log.warning("after-hours gainers: export failed (%s)", error)
        return pd.DataFrame()
    if raw is None or raw.empty or 'After-Hours Change' not in raw.columns:
        log.info("after-hours gainers: no after-hours data in the export")
        return pd.DataFrame()
    ah = pd.DataFrame({'Ticker': raw['Ticker'].astype(str).str.strip().str.upper(),
                       'AH_Change': raw['After-Hours Change'].map(parse_number),
                       'AH_Close': raw['After-Hours Close'].map(parse_number),
                       'AH_Volume': raw['After-Hours Volume'].map(parse_number)
                       if 'After-Hours Volume' in raw.columns else np.nan}).drop_duplicates('Ticker')
    df = normalize_finviz(raw).merge(ah, on='Ticker', how='left')
    df['Day_Change'], df['Day_Close'] = df.get('Change'), df.get('Price')
    df['Change'] = df['AH_Change']
    df['Price'] = df['AH_Close'].where(df['AH_Close'] > 0, df['Day_Close'])
    keep = (df['Change'].fillna(-1) >= settings.movers_min_change) & \
        (df['AH_Volume'].fillna(0) >= getattr(settings, 'afterhours_min_volume', 0))
    df = df[keep].sort_values('Change', ascending=False, kind='stable').reset_index(drop=True)     # ties as the C++ run
    df['Source'] = 'Finviz after-hours gainers'
    log.info("after-hours gainers: %d up >= %.1f%% after the close on %s+ shares (avg vol %s, price >= %.2f)",
             len(df), 100 * settings.movers_min_change, f"{getattr(settings, 'afterhours_min_volume', 0):,.0f}",
             settings.gainers_avg_volume, settings.gainers_min_price)
    return df


def yahoo_screen(name: str, count: int) -> list[dict]:
    """Quotes of one Yahoo predefined screen (needs yfinance)."""
    import yfinance
    result = yfinance.screen(name, count=count)
    return (result or {}).get('quotes', [])


def yahoo_universe(settings: Settings, screener: Callable | None = None) -> pd.DataFrame:
    """Most active, gainers and losers lists. Raises RuntimeError when no list could be read."""
    screener = screener or yahoo_screen
    rows = {}
    for name in settings.yahoo_screens:
        try:
            quotes = screener(name, settings.yahoo_count)
        except Exception as error:
            log.warning("Yahoo %s list failed: %s: %s", name, type(error).__name__, error)
            continue
        log.info("Yahoo %s list: %d stocks", name, len(quotes))
        for q in quotes:
            symbol = str(q.get('symbol', '')).upper()
            if not TICKER_PATTERN.match(symbol) or symbol in rows:
                continue
            change = parse_number(q.get('regularMarketChangePercent'))
            volume, avg = parse_number(q.get('regularMarketVolume')), parse_number(q.get('averageDailyVolume3Month'))
            price, open_ = parse_number(q.get('regularMarketPrice')), parse_number(q.get('regularMarketOpen'))
            prev = parse_number(q.get('regularMarketPreviousClose'))
            rows[symbol] = {
                'Ticker': symbol, 'Company': q.get('longName') or q.get('shortName') or '',
                'Price': price, 'Change': change / 100 if change == change else np.nan,
                'Volume': volume, 'Avg_Volume': avg, 'Rel_Volume': volume / avg if avg else np.nan,
                'Gap': open_ / prev - 1 if prev and open_ == open_ else np.nan,
                'Market_Cap': parse_number(q.get('marketCap')),
                'Industry': 'Exchange Traded Fund' if q.get('quoteType') == 'ETF' else '',
                'Source': f'Yahoo {name}',
            }
    if not rows:
        raise RuntimeError('no Yahoo list could be read')
    return pd.DataFrame(list(rows.values()))


NASDAQ_SCREENER_URL = ('https://api.nasdaq.com/api/screener/stocks'
                       '?tableonly=true&limit=0&offset=0&download=true')


def nasdaq_download(url: str = NASDAQ_SCREENER_URL) -> list[dict]:
    """Rows of the free Nasdaq stock screener JSON API (needs browser-like headers)."""
    import json
    import urllib.request
    headers = {
        'User-Agent': 'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) '
                      'Chrome/125 Safari/537.36',
        'Accept': 'application/json, text/plain, */*', 'Accept-Language': 'en-US,en;q=0.9',
        'Origin': 'https://www.nasdaq.com', 'Referer': 'https://www.nasdaq.com/',
    }
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=60) as resp:
        data = json.loads(resp.read().decode('utf-8', 'replace'))
    table = (data or {}).get('data') or {}
    return table.get('rows') or ((table.get('table') or {}).get('rows')) or []


def nasdaq_universe(settings: Settings, downloader: Callable | None = None) -> pd.DataFrame:
    """
    US stocks from the free Nasdaq screener API. A no-subscription alternative to Finviz: it gives
    each stock's price, day change, volume and market cap (no gap, ATR, RSI or float, which the full
    per-stock analysis works out from price history instead). Raises RuntimeError when it fails.
    """
    downloader = downloader or nasdaq_download
    try:
        rows = downloader()
    except Exception as error:
        raise RuntimeError(f'Nasdaq screener could not be read: {type(error).__name__}: {error}')
    out = {}
    for q in rows:
        symbol = str(q.get('symbol', '')).strip().upper()
        if not TICKER_PATTERN.match(symbol) or symbol in out:
            continue
        out[symbol] = {
            'Ticker': symbol, 'Company': (q.get('name') or '').strip(),
            'Price': parse_number(q.get('lastsale')),        # "$12.34"
            'Change': parse_number(q.get('pctchange')),      # "1.23%" -> 0.0123
            'Volume': parse_number(q.get('volume')),
            'Market_Cap': parse_number(q.get('marketCap')),
            'Sector': (q.get('sector') or '').strip(), 'Industry': (q.get('industry') or '').strip(),
            'Source': 'Nasdaq',
        }
    if not out:
        raise RuntimeError('Nasdaq screener returned no stocks')
    return pd.DataFrame(list(out.values()))


def read_seed_tickers(path: Path) -> list[str]:
    """Valid tickers from a seed watch-list file: one per line, '#' comments and commas allowed."""
    words = []
    for line in path.read_text(encoding='utf-8').splitlines():
        words.extend(line.split('#', 1)[0].replace(',', ' ').split())
    seen = {}
    for w in words:
        t = w.strip().upper()
        if TICKER_PATTERN.match(t):
            seen[t] = True
    return list(seen)


def seed_universe(settings: Settings, paths: Paths) -> pd.DataFrame:
    """
    Candidate list from a fixed seed watch-list file (settings.seed_file, else watchlists/sip_seed.txt),
    with no screener at all. Every seed ticker is analyzed. Raises RuntimeError when the file is
    missing or empty.
    """
    path = Path(settings.seed_file) if settings.seed_file else (paths.watchlists / 'sip_seed.txt')
    if not path.is_file():
        raise RuntimeError(f'seed watch list not found: {path}')
    tickers = read_seed_tickers(path)
    if not tickers:
        raise RuntimeError(f'seed watch list has no tickers: {path}')
    log.info('Seed watch list %s: %d tickers', path.name, len(tickers))
    return pd.DataFrame({'Ticker': tickers, 'Source': 'Seed'})


def prescreen_score(df: pd.DataFrame) -> pd.Series:
    """
    0-100 activity score from the screener table alone:
      relative volume   40  (5x average or more scores full)
      price change      30  (15% or more either way)
      opening gap       15  (10% or more either way)
      ATR % of price    15  (10% or more)
    """
    def col(name):
        return df[name] if name in df.columns else pd.Series(np.nan, index=df.index)

    rvol = col('Rel_Volume').fillna(col('Volume') / col('Avg_Volume'))
    atr_pct = col('ATR') / col('Price')
    parts = (40 * (rvol.clip(0, 5) / 5).fillna(0) + 30 * (col('Change').abs().clip(0, .15) / .15).fillna(0)
             + 15 * (col('Gap').abs().clip(0, .10) / .10).fillna(0) + 15 * (atr_pct.clip(0, .10) / .10).fillna(0))
    return parts.round(1)


def prescreen(df: pd.DataFrame, settings: Settings) -> pd.DataFrame:
    """Applies the price, volume and ETF filters and ranks by the pre-screen score (best first)."""
    if df.empty:
        return df.assign(Pre_Score=pd.Series(dtype=float))
    keep = pd.Series(True, index=df.index)
    # Movers enter via today's activity, not average volume, so they use their own price floor and are
    # exempt from the main average-volume floor (both default to the same values today).
    is_mover = (df['Source'].astype(str).str.contains('movers', case=False)
                if 'Source' in df else pd.Series(False, index=df.index))
    if 'Price' in df:
        price_floor = pd.Series(settings.min_price, index=df.index).where(~is_mover, settings.movers_min_price)
        keep &= df['Price'].fillna(0) >= price_floor
        if settings.max_price > 0:
            keep &= df['Price'].fillna(np.inf) <= settings.max_price
    # Average volume when the source has it (Finviz, Yahoo), else the latest day's volume (Nasdaq)
    vol_col = ('Avg_Volume' if 'Avg_Volume' in df and df['Avg_Volume'].notna().any()
               else 'Volume' if 'Volume' in df and df['Volume'].notna().any() else None)
    if vol_col:
        keep &= (df[vol_col].fillna(0) >= settings.min_avg_volume) | is_mover
    if not settings.include_etfs and 'Industry' in df:
        keep &= ~df['Industry'].fillna('').str.contains('Exchange Traded Fund', case=False)
    out = df[keep].copy()
    out['Pre_Score'] = prescreen_score(out)
    return out.sort_values(['Pre_Score', 'Ticker'], ascending=[False, True]).reset_index(drop=True)


# The source order each --source setting tries, best first. 'auto' falls Finviz -> Nasdaq -> Yahoo,
# so a Cloudflare-blocked Finviz now drops to Nasdaq (free) instead of only the Yahoo screener.
SOURCE_CHAINS = {
    'auto': ('finviz', 'nasdaq', 'yahoo'),
    'finviz': ('finviz',), 'nasdaq': ('nasdaq',), 'yahoo': ('yahoo',), 'seed': ('seed',),
}


def source_chain(source: str, free: bool = False) -> tuple:
    """The steps of a --source (free_screens.h source_chain): one step for finviz / nasdaq / yahoo / seed; auto (and
    any other word) Finviz, Nasdaq, Yahoo, or Nasdaq, Yahoo with the free data feeds."""
    if source in ('finviz', 'nasdaq', 'yahoo', 'seed'):
        return SOURCE_CHAINS[source]
    return ('nasdaq', 'yahoo') if free else SOURCE_CHAINS['auto']


def build_universe(settings: Settings, paths: Paths, finviz_downloader: Callable | None = None,
                   yahoo_screener: Callable | None = None, now: datetime.datetime | None = None,
                   nasdaq_downloader: Callable | None = None) -> pd.DataFrame:
    """The pre-screened candidate list from the chosen source (or the auto fall-back chain). Empty
    when every source in the chain failed."""
    if settings.source == 'none':
        return pd.DataFrame(columns=['Ticker', 'Pre_Score'])
    free = free_feeds()
    chain = source_chain(settings.source, free)
    if free:                            # osa_sip_driver.cpp's line
        log.info("data feeds free: the screens make no Finviz Elite request (--source %s%s", settings.source,
                 ': Nasdaq, then Yahoo)' if chain == ('nasdaq', 'yahoo') else ')')
    elif 'finviz' in chain and not settings.finviz_auth:
        log.warning("Finviz Elite token not set (FINVIZ_AUTH_TOKEN): the free Finviz screener scrape is "
                    "behind a Cloudflare bot wall and usually returns nothing. Load the token from the "
                    "secrets database (`. automate/osa_keys.sh finviz`) for the Elite export, or use --source nasdaq.")
    frame = None
    for i, step in enumerate(chain):
        try:
            if step == 'finviz':
                frame = finviz_universe(settings, paths, finviz_downloader, now)
                movers = finviz_movers(settings, paths, now)   # today's gappers (lower avg-vol floor)
                if not movers.empty:
                    before = frame['Ticker'].nunique()
                    frame = pd.concat([frame, movers], ignore_index=True).drop_duplicates('Ticker', keep='first')
                    log.info("movers screen added %d new ticker(s) to the Finviz universe",
                             frame['Ticker'].nunique() - before)
            elif step == 'nasdaq':
                frame = nasdaq_universe(settings, nasdaq_downloader)
            elif step == 'yahoo':
                frame = yahoo_universe(settings, yahoo_screener)
            elif step == 'seed':
                frame = seed_universe(settings, paths)
            log.info("%s list: %d stocks", step.capitalize(), len(frame))
            break
        except RuntimeError as error:
            nxt = chain[i + 1] if i + 1 < len(chain) else None
            log.log(logging.WARNING if nxt else logging.ERROR, "%s%s", error,
                    f', trying {nxt.capitalize()}' if nxt else '')
    if frame is None:
        return pd.DataFrame(columns=['Ticker', 'Pre_Score'])
    return prescreen(frame, settings)
