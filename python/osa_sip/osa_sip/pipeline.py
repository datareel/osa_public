# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
One OSA SIP run: build the candidate list, analyze the best candidates and write every output.

Files under ~/osa_data/screeners/sip:
  reports/sip_report.html                   the stocks in play page (stand-alone)
  reports/sip_report.inc.html               the same page as an include fragment for PHP pages
  reports/sip_daytrade_top10.csv            the day trade top 10 with levels, timing and intraday state
  reports/charts/<TICKER>_intraday.png      a day trade pick's intraday chart (price, VWAP, levels, windows)
  reports/charts/sip_daytrade_summary.png   the whole top 10: trend and predicted time windows at a glance
  reports/sip_daytrade_top10_<phase>.csv    this session's own list (pre / regular / post): what the trader trades
  reports/sip_daytrade_<phase>.inc.html     that list's cards for the website's pre-market / day / after-hours tab
  reports/charts/sip_daytrade_summary_<phase>.png   that list on its session's hours only
  reports/charts/<TICKER>_intraday_<phase>.png      a pre-market / after-hours pick's chart with its session levels
  reports/archive/charts/<name>_<stamp>.png timestamped copies of the charts, kept off the website
  reports/sip_candidates.csv                every analyzed stock of the last run, best first
  reports/sip_top10.csv                     the top long and top short lists of the last run
  reports/archive/sip_<kind>_<stamp>.*      the report, candidates, top lists and pre-screened universe of each run
  watchlists/sip_top10.txt                  watch list of the top tickers (# NAME: and # PROC:YES lines)
  watchlists/archive/sip_top10_<stamp>.txt  earlier watch lists (# PROC:NO, so they are not processed again)
  css/osa_sip.css                           the page stylesheet
"""

from __future__ import annotations

import datetime
import os
import logging
import re
import time
from dataclasses import dataclass, field

import pandas as pd

from . import datacache, daytrade, engine, public, snapshot
from . import shorts as short_lists
from .catalysts import empty_catalysts, get_catalysts
from .config import FILE_STAMP_FORMAT, TIMESTAMP_FORMAT, Paths, Settings
from .htmlkit import CSS_FILE, fragment, standalone_page, stylesheet_text
from .indicators import calculate_indicators
from .logsetup import ticker_logger
from .progress import report as progress
from .marketdata import DataError, MarketDataProvider
from .report import DESCRIPTION, TITLE, render_daytrade, render_report, top_lists
from .report_movers import movers_frame, render_movers, run_stamp, session_phase
from .signals import measure, plan, reasons, score
from . import cancel
from .storage import atomic_write_csv, atomic_write_text, prune_runs
from .universe import afterhours_gainers, build_universe, finviz_gainers

log = logging.getLogger('osa_sip.pipeline')

REPORT = 'sip_report'
WATCHLIST = 'sip_top10.txt'
DAYTRADE_WATCHLIST = 'sip_daytrade_top10.txt'
LEAD_COLUMNS = ['Ticker', 'SIP_Score', 'Action', 'Direction', 'Side', 'Close', 'Change', 'Gap', 'RVOL', 'ATR_Pct',
                'RSI_14', 'ADX_14', 'Entry', 'Stop', 'Target_1', 'Target_2', 'Risk_Per_Share', 'Reasons',
                'Activity_Score', 'Setup_Score', 'Direction_Score']
UNIVERSE_COLUMNS = ['Pre_Score', 'Source', 'Gainer_Change']


@dataclass
class RunResult:
    stamp: str
    generated: str
    results: pd.DataFrame = field(default_factory=pd.DataFrame)
    universe: pd.DataFrame = field(default_factory=pd.DataFrame)
    failed: dict = field(default_factory=dict)
    report_html: object = None
    watchlist: object = None
    daytrade: list = field(default_factory=list)
    daytrade_watchlist: object = None
    snapshot_inputs: object = None      # what the run recorded, until the snapshot is written
    early_stop: object = None           # what inputs_ready answered for a C++ bar pool publish (pool_cpp.py)
    pool_fallback: object = None        # the snapshot the Python outputs are published from (C++ pool differed)
    snapshot: object = None             # the input snapshot's folder (None: not written)
    cone: object = None                 # the forecast cone's waiter process (forecast/handoff.py; None: not started)
    shorts: list = field(default_factory=list)      # the short list (shorts.py), when the core trades shorts
    news_hot: list = field(default_factory=list)    # the news hot list entries the run used (snapshotted)
    picks: list = field(default_factory=list)       # the hot picks active at the run's time (picks.py, snapshotted)
    gainers: object = None                          # the session's gainers screen (the Finviz check reads it)
    publish_failed: str = ''    # the C++ publish AND the Python fallback failed (runner.publish_failed): exit failed
    no_score: bool = False      # the run finished but scored no stock: nothing published (cli exit 5, EXIT_NO_SCORE)


# The daily bars, profile and news each analyzed stock was scored on (this run): daytrade.build scores a pre-market /
# 9:30 row again on a provisional bar for today (reanalyze, sip.provisional_bar). Keyed by symbol, replaced each run.
ANALYSIS_INPUTS: dict = {}
MODEL_SKIP = ('Ticker', 'Company', 'Sector', 'Industry')     # the profile's names (_finish_row may have filled them)


def reanalyze(symbol: str, bar: dict, settings: Settings) -> dict | None:
    """The model part of analyze_ticker's row (measure, score, plan, Reasons, daily_profile) on the stock's daily bars
    plus `bar` (daytrade.provisional_bar: today's bar so far), or None (no inputs kept, or the daily already has it)."""
    got = ANALYSIS_INPUTS.get(symbol)
    if got is None:
        return None
    raw, info, news = got
    if raw is None or raw.empty or raw.index[-1].strftime('%Y-%m-%d') >= bar['date']:
        return None
    when = pd.Timestamp(bar['date'])
    if raw.index.tz is not None:
        when = when.tz_localize(raw.index.tz)
    add = raw.iloc[[-1]].copy()
    add.index = pd.DatetimeIndex([when])
    for col in add.columns:
        add[col] = 0.0
    for col, k in (('Open', 'o'), ('High', 'h'), ('Low', 'l'), ('Close', 'c'), ('Volume', 'v')):
        add[col] = float(bar[k])
    df = calculate_indicators(pd.concat([raw, add]))
    m = measure(df, info, news, settings)
    s = score(m, settings)
    row = {**m, **s, **plan(m, s, settings), 'Reasons': reasons(m, s, settings),
           **daytrade.daily_profile(df, settings.daytrade_lookback)}
    return {k: v for k, v in row.items() if k not in MODEL_SKIP}


def analyze_ticker(symbol: str, provider: MarketDataProvider, settings: Settings, paths: Paths,
                   screened: dict, now: datetime.datetime | None = None, engine_row: dict | None = None) -> dict:
    """Measures and scores one stock. Raises DataError when there is no usable price history. engine_row: the C++
    core engine's model part for it (OSA_SIP_ENGINE=use, engine.py), taken when it was scored on the daily bars
    and the news and profile inputs this run sees; else the bars are read and scored here as always."""
    tlog = ticker_logger(symbol)
    if engine_row is not None:
        row = _from_engine(symbol, provider, settings, paths, screened, now, engine_row, tlog)
        if row is not None:
            return row
    df = provider.history(symbol, settings.history, '1d')
    if df is None or len(df) < settings.min_bars:
        raise DataError(f"only {0 if df is None else len(df)} bars returned, need at least {settings.min_bars}")
    raw = df.copy()
    df = calculate_indicators(df)
    ticker = provider.ticker(symbol)
    try:
        info = ticker.info or {}
    except Exception as error:
        tlog.warning("profile unavailable: %s", error)
        info = {}
    try:
        news, _ = get_catalysts(ticker, df.index.tz, settings.news_days, 0, log=tlog, analyst=False, calendar=False)
    except Exception as error:
        tlog.warning("news unavailable: %s", error)
        news = empty_catalysts()
    ANALYSIS_INPUTS[symbol] = (raw, info, news)

    m = measure(df, info, news, settings)
    s = score(m, settings)
    row = {'Ticker': symbol, **m, **s, **plan(m, s, settings), 'Reasons': reasons(m, s, settings),
           **news_columns(news, now),
           **daytrade.daily_profile(df, settings.daytrade_lookback),
           'Earnings_Timestamp': info.get('earningsTimestamp') or info.get('earningsTimestampStart')}
    return _finish_row(row, symbol, paths, screened, tlog, settings)


def _from_engine(symbol, provider, settings, paths, screened, now, engine_row, tlog):
    """analyze_ticker's row from the engine's model part, or None when its bars or inputs differ from this run's."""
    try:
        df = provider.history(symbol, settings.history, '1d')       # prefetched (datacache): no request
    except Exception:       # noqa: BLE001 - scored here instead (which reports the error)
        return None
    if df is None or len(df) < settings.min_bars or not engine.same_bars(engine_row, df):
        return None
    ticker = provider.ticker(symbol)
    try:
        info = ticker.info or {}
    except Exception:       # noqa: BLE001 - scored here instead
        return None
    try:
        news, _ = get_catalysts(ticker, 'America/New_York', settings.news_days, 0, log=tlog, analyst=False,
                                calendar=False)
    except Exception:       # noqa: BLE001
        return None
    if not engine.same_inputs(engine_row, info, news):
        return None
    ANALYSIS_INPUTS[symbol] = (df.copy(), info, news)
    row = {**engine.model_part(engine_row), 'Ticker': symbol, **news_columns(news, now),
           'Earnings_Timestamp': info.get('earningsTimestamp') or info.get('earningsTimestampStart'),
           'Engine': engine_row.get('Engine_Core', 'engine')}
    return _finish_row(row, symbol, paths, screened, tlog, settings)


def _finish_row(row, symbol, paths, screened, tlog, settings=None):
    for key in ('Company', 'Sector', 'Industry'):   # fill from the screener when the profile has none
        if not row.get(key) and isinstance(screened.get(key), str):
            row[key] = screened[key]
    for key in UNIVERSE_COLUMNS:
        row[key] = screened.get(key, '' if key == 'Source' else float('nan'))
    if not row['Source']:
        row['Source'] = 'Requested'
    name = symbol.replace('^', 'IDX_')
    tam = paths.all_stocks / name / f"{name}.html"
    row['TAM_Report'] = f"all_stocks/{name}/{name}.html" if tam.exists() else ''
    if settings is not None:            # employees as evidence (employees.py): only when the run read a record
        from .employees import add_columns
        add_columns(row, settings)
    if settings is not None:            # crowdfunded origin as evidence (crowdfunding.py): only with a record
        from .crowdfunding import add_columns as _cf_columns
        _cf_columns(row, settings)
    tlog.info("SIP score %.0f, %s %s, volume %.1fx, change %+.1f%%", row['SIP_Score'], row['Direction'],
              row['Action'], row['RVOL'], 100 * row['Change'])
    return row


def prefetch_news(provider, symbols) -> None:
    """The news stack (news_source.py): one direct fetch of every symbol the news manager does not cover,
    before the analysis reads them one by one. A shadow run's snapshot provider has no such step."""
    try:
        step = provider.prefetch_news
    except AttributeError:
        return
    try:
        n = step(symbols)
        if n:
            log.info("news: fetched %d of %d symbols directly (the news manager does not cover them)", n, len(symbols))
    except Exception as error:   # noqa: BLE001 - each ticker reads its news on its own then
        log.warning("news prefetch failed: %s", error)


def read_news_hot(provider, settings) -> list:
    """The news hot list (osa_news.hot) entries of the last news_hot_max_age_min, through the news stack provider
    (none without it, or with news_hot off)."""
    if not getattr(settings, 'news_hot', True):
        return []
    try:
        step = provider.news_hot
    except AttributeError:
        return []
    try:
        return step(getattr(settings, 'news_hot_max_age_min', 240))
    except Exception as error:   # noqa: BLE001 - the run goes on without hot picks
        log.warning("news hot list not read: %s", error)
        return []


def read_picks(paths, now, snap=None) -> list:
    """The hot picks of a run (picks.py): a live run reads its data folder's picks/ at its time; a snapshot (shadow)
    run uses the picks the production run recorded, plus a dev core's own picks (its root's picks/, its own win) when
    the run is a dev core's (OSA_CORE_MAIN_DATA is another folder)."""
    from . import picks as picks_mod
    if snap is None:
        return picks_mod.for_run(paths.root, now)
    recorded = [p for p in snap.get('picks') or [] if isinstance(p, dict)]
    main = os.environ.get('OSA_CORE_MAIN_DATA')
    if not main or os.path.realpath(main) == os.path.realpath(paths.root):
        return recorded
    own = picks_mod.for_run(paths.root, now)
    mine = {p['ticker'] for p in own}
    return sorted(own + [p for p in recorded if p.get('ticker') not in mine], key=picks_mod.order_key)


def hot_rating(e: dict) -> str:
    """A hot entry's rating now: its instant check's rating after (a weekend item rechecked at the open can be
    downgraded), else the news rating."""
    return e.get('rating_after') or e.get('rating') or ''


def add_news_hot(entries, screened: dict, symbols: list, settings) -> list:
    """The hot list's up-rated stocks join the run's analysis (Source 'News hot'), like the gainers, then every other hot
    stock, whatever its rating (personal 12/07)."""
    from .news_source import UP_RATINGS
    added = []
    for e in entries:
        s = e.get('symbol')
        if not s or hot_rating(e) not in UP_RATINGS:
            continue
        screened.setdefault(s, {'Ticker': s, 'Source': 'News hot'})
        if s not in symbols:
            symbols.append(s)
            added.append(s)
    if getattr(settings, 'news_hot_all', True):        # personal 12/07: rate it, but send it all to all cores
        room = int(getattr(settings, 'news_hot_all_max', 0) or 0)
        n = 0
        for e in entries:
            s = e.get('symbol')
            if not s:
                continue
            if room > 0 and n >= room:
                break
            screened.setdefault(s, {'Ticker': s, 'Source': 'News hot'})
            if s not in symbols:
                symbols.append(s)
                added.append(s)
                n += 1
    return added


def mark_news_hot(row: dict, entries) -> None:
    """News_Hot_Rating / _Title / _Time / _Rule on a row: its strongest hot entry (newest first on ties)."""
    from .news_source import SCORES
    mine = [e for e in entries if e.get('symbol') == row.get('Ticker')]
    if not mine:
        return
    best = max(mine, key=lambda e: (abs(SCORES.get(hot_rating(e), 0)), e.get('published') or ''))
    row.update({'News_Hot_Rating': hot_rating(best), 'News_Hot_Title': best.get('title', ''),
                'News_Hot_Time': best.get('published', ''), 'News_Hot_Rule': best.get('rule', '')})


def news_columns(news: pd.DataFrame, now=None) -> dict:
    """News_Sources: the news APIs that had the stock's news (news_days); News_Age_Min: minutes from its
    newest headline to the run's time `now` (US Eastern, naive; a shadow run's is its snapshot's), blank
    without news."""
    rows = news[news['Type'] == 'News'] if not news.empty and 'Type' in news.columns else news.iloc[0:0]
    if rows.empty:
        return {'News_Sources': '', 'News_Age_Min': float('nan'), 'News_Rating': ''}
    from .catalysts import is_halt_notice
    from .news_source import SCORES
    # a halt / resumption notice never rates the news up (a regulatory halt's down rating still counts)
    blank = pd.Series('', index=rows.index, dtype=object)
    rated = [r for r, title, apis in zip(rows.get('Rating', blank).fillna(''), rows.get('Detail', blank).fillna(''),
                                         rows.get('Apis', blank).fillna(''))
             if r in SCORES and not (SCORES[r] > 0 and is_halt_notice(title, apis))]
    rating = max(rated, key=lambda r: abs(SCORES[r])) if rated else ''
    apis = sorted({a.strip() for v in rows.get('Apis', pd.Series(dtype=str)).fillna('') for a in str(v).split(',')
                   if a.strip()})
    newest = rows['Timestamp'].max()
    now = pd.Timestamp(now) if now is not None else pd.Timestamp.now()
    if now.tzinfo is None:
        now = now.tz_localize('America/New_York')
    if getattr(newest, 'tz', None) is not None:
        now = now.tz_convert(newest.tz)
    else:
        now = now.tz_convert('America/New_York').tz_localize(None)
    return {'News_Sources': ', '.join(apis), 'News_Age_Min': round(max(0.0, (now - newest).total_seconds() / 60), 1),
            'News_Rating': rating}


def order_columns(frame: pd.DataFrame) -> pd.DataFrame:
    lead = [c for c in LEAD_COLUMNS if c in frame.columns]
    return frame[lead + [c for c in frame.columns if c not in lead]]


def replace_watchlist(paths: Paths, file_name: str, body: list[str], stamp: str) -> object:
    """Writes watchlists/<file_name>; the previous list moves to watchlists/archive with # PROC:NO."""
    current = paths.watchlists / file_name
    if current.exists():
        old = current.read_text(encoding='utf-8')
        m = re.search(r'^# STAMP:(\S+)', old, re.MULTILINE)
        old_stamp = m.group(1) if m else datetime.datetime.fromtimestamp(current.stat().st_mtime).strftime(
            FILE_STAMP_FORMAT)
        atomic_write_text(paths.watchlists / 'archive' / f"{current.stem}_{old_stamp}.txt",
                          old.replace('# PROC:YES', '# PROC:NO'))
    return atomic_write_text(current, '\n'.join(body) + '\n')


def write_watchlist(paths: Paths, longs: pd.DataFrame, shorts: pd.DataFrame, generated: str, stamp: str) -> object:
    """watchlists/sip_top10.txt: the top long and short tickers."""
    lines = [f"# NAME:Stocks In Play Top 10 {generated[:16]}", '# PROC:YES', f"# STAMP:{stamp}",
             '# Written by osa_sip_analyzer.py. Not financial advice.', '# Long (bullish)']
    lines += [f"{r.Ticker}  # SIP {r.SIP_Score:.0f} {r.Action}" for r in longs.itertuples()]
    lines.append('# Short (bearish)')
    lines += [f"{r.Ticker}  # SIP {r.SIP_Score:.0f} {r.Action}" for r in shorts.itertuples()]
    return replace_watchlist(paths, WATCHLIST, lines, stamp)


def write_daytrade_watchlist(paths: Paths, keep: list[dict], session_day, stamp: str) -> object:
    """watchlists/sip_daytrade_top10.txt: the day trade tickers with their buy, stop and target levels."""
    lines = [f"# NAME:SIP Day Trade Top 10 {session_day:%Y-%m-%d}", '# PROC:YES', f"# STAMP:{stamp}",
             '# Written by osa_sip_analyzer.py. Not financial advice.']
    lines += [f"{r['Ticker']}  # buy {r['Buy_Start']:.2f} / add {r['Add_Price']:.2f}, stop {r['Stop_Exit']:.2f}, "
              f"targets {r['Sell_Target_1']:.2f} {r['Sell_Target_2']:.2f} {r['Sell_Target_3']:.2f} "
              f"{r['Sell_Target_4']:.2f}" for r in keep]
    return replace_watchlist(paths, DAYTRADE_WATCHLIST, lines, stamp)


def write_daytrade_charts(paths: Paths, daytrades: list[dict], now, settings: Settings, stamp: str,
                          phase: str | None = None) -> None:
    """
    An intraday chart for each day trade pick and one summary timeline across the whole list, under
    reports/charts/ (served to the website) with a timestamped copy under archive/charts/. Each pick
    gets r['Chart'] = '<TICKER>_intraday.png' so the report can embed it. Missing bars just skip a chart.
    With `phase` (a session list): the per-pick charts are <TICKER>_intraday_<phase>.png (a pre-market or
    after-hours pick has its own levels), and the summary is session_timeline's zoomed
    sip_daytrade_summary_<phase>.png. The regular session's list is the blended list: its per-pick
    charts are already written, so only its session summary is drawn.
    """
    if not getattr(settings, 'charts', True) or not daytrades:
        return
    import shutil

    from . import charts, intraday
    dpi = getattr(settings, 'chart_dpi', 110)
    chart_rows = []                                   # for the 5 minute refresh between runs (quick_charts.py)
    for r in daytrades if phase in (None, 'pre', 'post') else []:
        bars = r.get('_bars')
        if bars is None or getattr(bars, 'empty', True):
            continue
        try:
            session = intraday.today_session(bars, now)
            name = f"{r['Ticker']}_intraday{'_' + phase if phase else ''}.png"
            from . import trade_chart                 # the C++ run's chart design (sip_run_trade_chart.h), card + full
            full = name[:-4] + '_full.png'
            ok = trade_chart.trade_chart(r, bars, now, phase, paths.charts / name, paths.charts / full, dpi)
            out = (paths.charts / name) if ok else None
            if out is not None:
                r['Chart'] = name
                from .quick_charts import chart_row
                chart_rows.append({'name': name, 'full': full, 'row': chart_row(r)})
                shutil.copy2(out, paths.archive / 'charts' / f"{r['Ticker']}_intraday_{stamp}.png")
        except Exception as error:   # a chart is never worth failing the run
            log.warning("%s: day trade chart failed: %s", r.get('Ticker'), error)
    # the rows the quick refresh redraws (var/osa_sip_run_cpp/chart_rows_<phase|day>.json); not for a shadow folder
    # (runner.ShadowPaths: its charts are not the published ones)
    if chart_rows and not hasattr(paths, '_shadow'):
        try:
            from .quick_charts import write_rows
            write_rows(paths.root, phase, stamp, now, chart_rows)
        except Exception as error:   # noqa: BLE001 - a record only
            log.warning("chart rows not written: %s", error)
    try:
        if phase:
            summary = charts.session_timeline(daytrades, paths.charts / f'sip_daytrade_summary_{phase}.png', now,
                                              phase, dpi)
        else:
            summary = charts.summary_timeline(daytrades, paths.charts / 'sip_daytrade_summary.png', now, dpi)
        if summary is not None:
            shutil.copy2(summary, paths.archive / 'charts' / f"{summary.stem}_{stamp}.png")
    except Exception as error:
        log.warning("day trade %ssummary chart failed: %s", f'{phase} ' if phase else '', error)


def write_session_list(paths: Paths, phase: str, rows: list[dict], now, settings: Settings, stamp: str,
                       generated: str) -> None:
    """
    This session's own top list (daytrade.session_list; the blended list in the regular session):
    reports/sip_daytrade_top10_<phase>.csv (the SIP trader trades the current session's file),
    reports/sip_daytrade_<phase>.inc.html (the website's pre-market / day / after-hours tab, with the run
    stamp the site reads) and the zoomed session chart. Each phase keeps its own files, so the morning's
    pre-market list stays next to the day and after-hours ones. An empty list still writes its files, so a
    stale list from an earlier day is never traded.
    """
    write_daytrade_charts(paths, rows, now, settings, stamp, phase)
    frame = daytrade.to_frame(rows)
    atomic_write_csv(frame.round(4), paths.reports / f'sip_daytrade_top10_{phase}.csv')
    atomic_write_csv(frame.round(4), paths.archive / f'sip_daytrade_top10_{phase}_{stamp}.csv')
    day = now.date() if not rows else datetime.date.fromisoformat(str(rows[0]['Session_Day'])[:10])
    body = render_daytrade(rows, (day, 'today'), '../../../', f'sip_daytrade_summary_{phase}.png', phase)
    body += f'\n<p class="osa-small osa-muted">Updated {generated}.</p>'
    atomic_write_text(paths.reports / f'sip_daytrade_{phase}.inc.html', run_stamp(phase, now) + fragment('sip', body))
    if public.enabled():   # the open website's copy: OSA's own analysis only, no vendor data (public.py)
        try:
            from . import public_charts
            pub_charts = public_charts.write(paths.reports, phase, rows, now, getattr(settings, 'chart_dpi', 110))
        except Exception as error:      # noqa: BLE001 - the list goes out without its charts
            log.warning("public %s charts failed: %s", phase, error)
            pub_charts = {}
        public.write_one(paths.reports, phase, rows, day, generated, run_stamp(phase, now),
                         paths.root / 'var' / public.STATUS_FILE, pub_charts)
    log.info("%s list: %d picks written (sip_daytrade_top10_%s.csv)", phase, len(rows), phase)



def session_gainers(settings, paths, now, phase: str) -> pd.DataFrame:
    """The session's gainers: Finviz (the after-hours pass after 16:00) merged with the Alpaca SIP scan
    (alpaca_gainers: every US-listed stock, foreign and sub-$1 included). One failing source never stops the other
    (11/02 09:18-10:31: a Finviz row crashed every run and the Alpaca scan with it)."""
    try:
        gainers = afterhours_gainers(settings, paths, now) if phase == 'post' else finviz_gainers(settings, paths, now)
    except Exception as error:          # noqa: BLE001 - the Alpaca SIP gainers and the rest of the run go on
        log.error("gainers screen (%s): the Finviz gainers failed (%s): the Alpaca SIP gainers only", phase, error)
        gainers = pd.DataFrame()
    if getattr(settings, 'alpaca_gainers', False):
        from . import alpaca_gainers
        gainers = alpaca_gainers.merge(gainers, alpaca_gainers.scan(settings, paths, now, phase))
    return gainers

def select_symbols(tickers, universe, gainers, news_hot, screened: dict, settings, phase: str = '',
                   sort_kind: str = 'quicksort', picks=None) -> list:
    """The stocks a run analyzes, in order: the requested tickers, the universe's best settings.candidates (all of
    a seed list), the top settings.daytrade_gainers of the gainers screen by change (Gainer_Change set on their
    screened entries), then the news hot list's up-rated picks, then the hot picks of the run's session (picks.py).
    screened is updated in place. sort_kind is the
    gainers sort's (the C++ run's parity check passes 'stable': pandas' quicksort orders equal changes either way)."""
    limit = len(universe) if settings.source == 'seed' else settings.candidates
    symbols = list(dict.fromkeys(list(tickers) + (universe['Ticker'].head(limit).tolist() if 'Ticker' in universe
                                                  else [])))
    added = []
    if not gainers.empty and settings.daytrade_gainers > 0 and 'Change' in gainers.columns:
        top_gainers = gainers.assign(_chg=pd.to_numeric(gainers['Change'], errors='coerce')) \
            .sort_values('_chg', ascending=False, kind=sort_kind).head(settings.daytrade_gainers)
        for g in top_gainers.to_dict(orient='records'):
            symbol = g['Ticker']
            entry = screened.setdefault(symbol, {**g, 'Source': g.get('Source') or 'Finviz gainers'})
            entry['Gainer_Change'] = g['_chg']
            if symbol not in symbols:
                symbols.append(symbol)
                added.append(symbol)
        log.info("gainers screen (%s): analyzing the top %d gainers, %d not already in the run: %s", phase,
                 len(top_gainers), len(added), ', '.join(added) or '-')
    added = add_news_hot(news_hot, screened, symbols, settings)
    if added:
        log.info("news hot list: analyzing %d hot pick(s) no screen found: %s", len(added), ', '.join(added))
    if picks:
        from . import picks as picks_mod
        added = picks_mod.add_picks(picks, screened, symbols, phase)
        if added:
            log.info("hot picks: analyzing %d pick(s) no screen found: %s", len(added), ', '.join(added))
    return symbols


def run_records(settings: Settings, paths: Paths, now: datetime.datetime, tickers: list,
                write_back: bool = True) -> list:
    """The records a real run reads into its settings (model params, the ETF rule, employees, crowdfunding, the
    premium list, the market regime) and the tickers they add; osa_prod's osa_sip_driver records(). write_back False
    (--print-settings): the market regime is not written back."""
    from . import model_params
    mp = model_params.read()
    settings.model_params = mp['params'] if not mp['error'] else None
    if mp['version'] or mp['error']:
        log.info("model params: version %s from %s%s", mp['version'], mp['file'],
                 f" (refused: {mp['error']}; the defaults)" if mp['error'] else '')
    from . import etf_policy                    # the day trade ETF rule: the nightly fast 3x list
    etf_policy.ensure_record(settings, os.environ.get('OSA_CORE_MAIN_DATA') or paths.root, now)
    from . import employees                     # employees as evidence: the nightly / cached counts (files only)
    employees.ensure_record(settings, os.environ.get('OSA_CORE_MAIN_DATA') or paths.root, now)
    from . import crowdfunding                  # crowdfunded origin as evidence: the nightly cache (file only)
    crowdfunding.ensure_record(settings, os.environ.get('OSA_CORE_MAIN_DATA') or paths.root, now)
    rec = settings.etf_effective
    log.info("day trade ETFs: %s (list %s%s)", ', '.join(etf_policy.run_allowed(settings)) or 'none',
             rec.get('generated') or '-', f", {rec['error']}" if rec.get('error') else
             f", {rec['age_hours']:.1f} h old" if rec.get('age_hours') is not None else '')
    if model_params.sip_of(settings).get('etf_add_to_run', True):
        tickers = list(dict.fromkeys(list(tickers) + etf_policy.run_allowed(settings)))
    from . import premium_policy                # the premium list: the nightly premium_effective.json or the seeds
    premium_policy.ensure_record(settings, os.environ.get('OSA_CORE_MAIN_DATA') or paths.root, now)
    prec, sip = settings.premium_effective, premium_policy.params(model_params.sip_of(settings))
    log.info("premium names: %s (list %s%s)", ', '.join(premium_policy.run_listed(settings)) or 'none',
             prec.get('generated') or 'seeds', f", {prec['error']}" if prec.get('error') else
             f", {prec['age_hours']:.1f} h old" if prec.get('age_hours') is not None else '')
    if sip['premium_add_to_run'] and (int(sip['premium_spots']) > 0 or int(sip.get('premium_spots_reserved', 0)) > 0):
        tickers = list(dict.fromkeys(list(tickers) + premium_policy.run_added(settings)))
    from . import market_regime                 # the shared market regime: recorded (sip_mode record)
    try:
        if market_regime.read_config(os.environ.get('OSA_CORE_MAIN_DATA') or paths.root)['sip_mode'] != 'off':
            settings.market_regime = market_regime.for_run(os.environ.get('OSA_CORE_MAIN_DATA') or paths.root, now,
                                                             write_back=write_back)
    except Exception as error:      # noqa: BLE001 - the regime never fails a run
        log.warning("market regime not read: %s", error)
    log.info("market regime: %s", market_regime.describe(getattr(settings, 'market_regime', None)))
    settings.macro_record = macro_record(settings, now)  # the day's macro events (python/osa_macro)
    if settings.macro_record.get('tag') or settings.macro_record.get('error'):
        log.info("macro events: %s%s", settings.macro_record.get('tag') or 'none',
                 f" ({settings.macro_record['error']})" if settings.macro_record.get('error') else '')
    return tickers


def macro_record(settings, now) -> dict:
    """settings.macro_record for a run at `now` (osa_macro.calendar_db.for_run, the calendar at $OSA_DATA/etc or the
    repo copy) plus the pre-market score factor while a pre-market release is still ahead. Never raises."""
    rec = {'day': '', 'events': [], 'tag': '', 'surprise': '', 'pre_event': '', 'pre_score_factor': 1.0, 'error': ''}
    try:
        import sys as _sys
        from pathlib import Path as _P
        _py = _P(__file__).resolve().parents[2] / 'osa_macro'
        if str(_py) not in _sys.path:
            _sys.path.insert(0, str(_py))
        from osa_macro import calendar_db
        t = pd.Timestamp(now)
        if t.tzinfo is not None:
            t = t.tz_convert('America/New_York').tz_localize(None)
        rec.update(calendar_db.for_run(t.to_pydatetime(), getattr(settings, 'macro_list_events', 'true')))
        f = float(getattr(settings, 'macro_pre_score_factor', 1.0) or 1.0)
        rec['pre_score_factor'] = f if rec.get('pre_event') and 0 < f < 1 else 1.0
    except Exception as error:      # noqa: BLE001 - the macro record never fails a run
        rec['error'] = f"{type(error).__name__}: {error}"[:200]
    return rec


def run(tickers: list[str], settings: Settings, paths: Paths, provider: MarketDataProvider,
        now: datetime.datetime | None = None, finviz_downloader=None, yahoo_screener=None,
        nasdaq_downloader=None, snap: dict | None = None, inputs_ready=None) -> RunResult:
    """One SIP run. snap: an input snapshot (snapshot.py) to run on instead of the screens and the market data
    (a shadow run: its time, universe and gainers; the provider is then a SnapshotProvider). Without snap the
    run records its inputs and writes a snapshot at the end, unless OSA_SNAPSHOTS=off. inputs_ready(result): called
    once every input is read (after the day trade lists, before the outputs), with the snapshot already written: the
    C++ runner publishes from it while this run writes its (shadow) outputs."""
    now = now or (snap['now'] if snap else datetime.datetime.now())
    if snap is None:                                # the model's live rules for this run (model_params.py)
        tickers = run_records(settings, paths, now, tickers)
    elif isinstance((snap.get('settings') or {}).get('macro_record'), dict):
        settings.macro_record = snap['settings']['macro_record']     # a shadow run: the macro record as recorded
    result = RunResult(stamp=now.strftime(FILE_STAMP_FORMAT), generated=now.strftime(TIMESTAMP_FORMAT))
    paths.create()
    atomic_write_text(paths.css / CSS_FILE, stylesheet_text())
    recorder = None
    # bulk downloads under the recorder: it still records each symbol's own history() answer (datacache.py)
    if getattr(settings, 'batch_downloads', True):
        provider = datacache.Prefetched(provider, workers=getattr(settings, 'download_workers', 2),
                                        chunk=getattr(settings, 'batch_chunk', 40))
    # the forecast cone (forecast/handoff.py, osa_prod's sip_run_cone.h): a run that publishes hands its lists and
    # bars to the cone after its outputs, when cone.on / OSA_SIP_CONE=on. Not a shadow run (snap) nor the Python
    # side of osa_prod's C++ publish (inputs_ready: the C++ run starts the cone itself)
    from .forecast import handoff as cone_handoff
    cone_on = snap is None and inputs_ready is None and cone_handoff.enabled(paths.root)
    record_snap = snap is None and snapshot.enabled()
    if record_snap or cone_on:      # the cone reads the run's recorded bar answers (snapshots off: recorded anyway)
        provider = recorder = snapshot.RecordingProvider(provider)
    if snap is not None:
        tickers = list(dict.fromkeys(list(snap.get('tickers') or []) + list(tickers)))

    cancel.check('before the universe')
    progress('universe')
    universe = snap['universe'] if snap is not None else None
    if universe is None:
        universe = build_universe(settings, paths, finviz_downloader, yahoo_screener, now, nasdaq_downloader)
    result.universe = universe
    screened = {r['Ticker']: r for r in universe.to_dict(orient='records')} if not universe.empty else {}
    # A seed watch list is already curated, so analyze all of it; other sources take the best candidates.
    # The session's biggest gainers (a dedicated Finviz pass over the whole market, by change). Before
    # the open a pre-market runner has almost no volume yet, so its relative volume - and with it the
    # pre-screen score and the movers screen - cannot see it; it would never be analyzed and could never
    # reach the day trade list. Analyze the top settings.daytrade_gainers by change too, tagged with
    # their screen change, so daytrade.build gives them bars and can hold them a spot.
    phase = session_phase(now)
    cancel.check('before the gainers')
    progress('gainers')
    # After 4 PM Finviz's change is still the day's move: the after-hours pass ranks by the move since the close
    if snap is not None:
        gainers = snap['gainers']
    else:
        gainers = session_gainers(settings, paths, now, phase)
    result.news_hot = news_hot = (list(snap.get('news_hot') or []) if snap is not None
                                  else read_news_hot(provider, settings))
    result.gainers = gainers
    result.picks = hot_picks = read_picks(paths, now, snap)
    if hot_picks:
        log.info("hot picks: %d active (%s)", len(hot_picks), ', '.join(f"{p['ticker']} {p['source']}" for p in hot_picks))
    symbols = select_symbols(tickers, universe, gainers, news_hot, screened, settings, phase, picks=hot_picks)
    if snap is None:        # employees: only the names this run (or the C++ run's own select) can analyze
        from . import employees
        employees.restrict(settings, list(symbols) + list(tickers) +
                           (gainers['Ticker'].tolist() if gainers is not None and 'Ticker' in gainers else []) +
                           [h.get('symbol') for h in news_hot or [] if isinstance(h, dict)] +
                           [p.get('ticker') for p in hot_picks or [] if isinstance(p, dict)])
    if snap is None:        # crowdfunding: only the names this run (or the C++ run's own select) can analyze
        from . import crowdfunding
        crowdfunding.restrict(settings, list(symbols) + list(tickers) +
                              (gainers['Ticker'].tolist() if gainers is not None and 'Ticker' in gainers else []) +
                              [h.get('symbol') for h in news_hot or [] if isinstance(h, dict)] +
                              [p.get('ticker') for p in hot_picks or [] if isinstance(p, dict)])
    source = universe['Source'].iloc[0].split()[0] if not universe.empty else 'requested tickers only'
    log.info("run %s: %d stocks pass the pre-screen (%s), analyzing %d", result.stamp, len(universe), source,
             len(symbols))

    rows = []
    cancel.check('before the downloads')
    datacache.prefetch(provider, symbols, settings.history, '1d')      # the daily bars of all of them at once
    cancel.check('after the downloads')
    # OSA_SIP_ENGINE: off | shadow | use. Started after the cancel checks: a stopped run never writes the engine's
    # params file (Bridge._params_for) and reads the rows as fresh as they can be
    bridge = engine.Bridge.start(settings, paths) if not snap else None
    prefetch_news(provider, symbols)
    # The day trade bar pool in C++ (pool_cpp.py): pool.<core> = cpp asks osa_sip_run which intraday bars the lists
    # need, fetches them and publishes at once; the Python analysis below is then the shadow check of that pool
    pool_rec, pool_published = None, False
    if snap is None and inputs_ready is not None and recorder is not None:
        from . import pool_cpp
        pmode, pwhy = pool_cpp.mode(paths)
        if pmode != 'python':
            pool_rec = {'stamp': result.stamp, 'mode': pmode, 'why': pwhy}
            cpp_pool = pool_cpp.compute(recorder, now, phase, settings, universe, gainers, symbols, tickers, paths,
                                        news_hot=result.news_hot, picks=hot_picks, provider=provider)
            pool_rec['cpp'] = cpp_pool
            if pmode == 'cpp' and 'error' not in cpp_pool:
                pool_rec['fetch'] = pool_cpp.fetch(cpp_pool, provider, settings)
                result.snapshot_inputs = (recorder, phase, universe, gainers, symbols, list(tickers))
                _write_snapshot(paths, settings, result, now)
                log.info("C++ bar pool: %d tickers in %.2f s, %s; publishing before the Python analysis",
                         len(cpp_pool['pool']), cpp_pool['sec'], pool_rec['fetch'])
                try:
                    result.early_stop = inputs_ready(result)
                except Exception as error:      # noqa: BLE001 - the caller publishes after the run instead
                    result.early_stop = None
                    log.exception("early publish failed: %s", error)
                inputs_ready, pool_published = None, True
            elif 'error' in cpp_pool:
                log.warning("C++ bar pool failed (%s): the Python path", cpp_pool['error'])
        if pool_published and _pool_check_off(pool_rec, result, paths, settings, bridge):
            return result
    for i, symbol in enumerate(symbols):
        # the same check for a row from the engine (engine_row) as for one scored here
        cancel.check(f"before {symbol}, {i} of {len(symbols)} analyzed")
        progress('analyze', i, len(symbols), symbol)
        try:
            rows.append(analyze_ticker(symbol, provider, settings, paths, screened.get(symbol, {}), now,
                                       engine_row=bridge.row(symbol) if bridge else None))
            mark_news_hot(rows[-1], news_hot)
            if hot_picks:
                from . import picks as picks_mod
                picks_mod.mark_pick(rows[-1], hot_picks, phase)
        except cancel.Cancelled:        # a download worker saw the stop (datacache): not a failed ticker
            raise
        except DataError as error:
            result.failed[symbol] = str(error)
            log.error("%s: skipped - %s", symbol, error)
        except Exception as error:   # one bad ticker never stops the run
            result.failed[symbol] = f"{type(error).__name__}: {error}"
            log.exception("%s: failed", symbol)
    log_subjects = getattr(provider, 'log_subjects', None)
    if callable(log_subjects):
        try:
            log_subjects()          # news_source: about / mention only (context) / no subjects (counted as before)
        except Exception:           # noqa: BLE001 - a log line only
            pass
    if bridge is not None:
        # the parity report is an output: a run stopped during its last ticker writes none
        cancel.check(f"after the analysis, before the engine parity report ({len(rows)} rows)")
        bridge.finish(rows, result.stamp, ANALYSIS_INPUTS)
    if recorder is not None and record_snap and not pool_published:
        result.snapshot_inputs = (recorder, phase, universe, gainers, symbols, list(tickers))
    if not rows:
        log.error("no stock could be analyzed: nothing published (the trader keeps the last published list)")
        # stocks were asked and none scored: a finished run (exit 5); no stock to ask at all is a failed one
        result.no_score = bool(symbols)
        _write_snapshot(paths, settings, result, now)
        return result

    results = order_columns(pd.DataFrame(rows).sort_values(['SIP_Score', 'Ticker'], ascending=[False, True]))
    result.results = results.reset_index(drop=True)
    longs, shorts = top_lists(result.results, settings.top, settings.list_min_score)
    top = pd.concat([longs.assign(List='Long'), shorts.assign(List='Short')], ignore_index=True)

    extras = {}
    cancel.check('before the day trade list')
    daytrades, session_day, session_label = daytrade.build(result.results.to_dict(orient='records'), provider,
                                                           settings, now, log, paths, extras)
    result.daytrade = daytrades
    if pool_rec is not None:                    # the C++ pool against daytrade.build's
        _pool_check(pool_rec, extras.get('bar_pool'), result, recorder, paths, settings, now,
                    (phase, universe, gainers, symbols, tickers), pool_published)
    if pool_published:
        if getattr(result, 'early_stop', None) == 'stop':
            _write_settings(paths, settings, result)
            log.info("Python shadow parked: the run stops after the bar pool check (C++ published)")
            return result
    if inputs_ready is not None:                # every input is read: the snapshot now, the C++ publish from it
        _write_snapshot(paths, settings, result, now)
        try:
            stop = inputs_ready(result)
        except Exception as error:      # noqa: BLE001 - the caller publishes after the run instead
            stop = None
            log.exception("early publish failed: %s", error)
        if stop == 'stop':                      # the C++ run published and the Python shadow is parked (runner.py)
            _write_settings(paths, settings, result)
            log.info("Python shadow parked: the run stops after its input gather (C++ published)")
            return result
    cancel.check('before the outputs')          # the last check: from here the run writes its outputs whole
    progress('charts')
    write_daytrade_charts(paths, daytrades, now, settings, result.stamp)
    progress('reports')
    dt_frame = daytrade.to_frame(daytrades)
    atomic_write_csv(dt_frame.round(4), paths.reports / 'sip_daytrade_top10.csv')
    atomic_write_csv(dt_frame.round(4), paths.archive / f"sip_daytrade_top10_{result.stamp}.csv")
    session = (session_day, session_label)
    if extras.get('session') is not None:
        try:
            write_session_list(paths, extras['phase'], extras['session'], now, settings, result.stamp,
                               result.generated)
        except Exception as error:   # the blended list and the rest of the report still stand
            log.exception("%s session list failed: %s", extras['phase'], error)

    # The short day trade list (shorts.py), only for a core that trades shorts (settings.short_top > 0): its own
    # files, so the long lists above are written exactly as before
    if getattr(settings, 'short_top', 0) > 0:
        try:
            short_rows = short_lists.build(result.results.to_dict(orient='records'), settings, now, phase, log)
            st_frame = short_lists.to_frame(short_rows).round(4)
            for name in ('sip_daytrade_short_top10', f'sip_daytrade_short_top10_{phase}'):
                atomic_write_csv(st_frame, paths.reports / f"{name}.csv")
                atomic_write_csv(st_frame, paths.archive / f"{name}_{result.stamp}.csv")
            result.shorts = short_rows
            log.info("short list: %d picks", len(short_rows))
        except Exception as error:   # the long lists and the report still stand
            log.exception("short list failed: %s", error)

    # Dedicated gainers list for this session phase, ranked by percent change (biggest gainer first).
    # Each phase (pre / regular / post) keeps its own fragment, so the pre-market list from the
    # morning stays on the site next to the live intraday or after-hours one. The website switches
    # between the curated day trade list ("blended") and these dedicated lists with a tab toggle.
    # Source: a dedicated Finviz pass that screens the whole market for the session's gainers (so an
    # extended-hours runner outside the analyzed universe still shows), falling back to ranking the
    # pre-screened universe by change when that screen is off or finds nothing.
    # (after hours the universe's change is the day's move, so there is no fallback then: an empty list says so)
    movers = movers_frame(gainers if not gainers.empty or phase == 'post' else universe,
                          settings.movers_top, settings.movers_min_change)
    atomic_write_text(paths.reports / f"sip_movers_{phase}.inc.html",
                      render_movers(movers, phase, result.generated, now))
    if not movers.empty:
        atomic_write_csv(movers.round(4), paths.reports / f"sip_movers_{phase}.csv")
    log.info("gainers list (%s): %d stocks up >= %.1f%%", phase, len(movers), 100 * settings.movers_min_change)

    # Public note: name the kind of feed, not the vendor (Finviz / Nasdaq / Yahoo stay in the logs only).
    provider = {'Finviz': 'a paid market-data provider', 'Nasdaq': 'a public screener',
                'Yahoo': 'a public screener'}.get(source, 'a market-data provider')
    note = (f"{len(universe)} stocks pre-screened from {provider}, {len(results)} analyzed"
            if not universe.empty else f"{len(results)} requested stocks analyzed")
    csv_results = results.drop(columns=['TAM_Report']).round(4)
    atomic_write_csv(csv_results, paths.reports / 'sip_candidates.csv')
    atomic_write_csv(csv_results, paths.archive / f"sip_candidates_{result.stamp}.csv")
    if settings.show_swing_lists:
        atomic_write_csv(top.drop(columns=['TAM_Report']).round(4), paths.reports / 'sip_top10.csv')
        atomic_write_csv(top.drop(columns=['TAM_Report']).round(4), paths.archive / f"sip_top10_{result.stamp}.csv")
    if not universe.empty:
        atomic_write_csv(universe.round(4), paths.archive / f"sip_universe_{result.stamp}.csv")

    fragment_html = render_report(result.results, result.generated, note, settings.top, '../../../',
                                  settings.list_min_score, daytrades, session,
                                  settings.show_swing_lists, getattr(settings, 'market_regime', None))
    atomic_write_text(paths.reports / f"{REPORT}.inc.html", fragment_html)
    result.report_html = atomic_write_text(
        paths.reports / f"{REPORT}.html",
        standalone_page(TITLE, fragment_html, f"../css/{CSS_FILE}", DESCRIPTION))
    atomic_write_text(paths.archive / f"{REPORT}_{result.stamp}.html",
                      standalone_page(f"{TITLE} {result.generated[:16]}",
                                      render_report(result.results, result.generated, note, settings.top,
                                                    '../../../../', settings.list_min_score, daytrades, session,
                                                    settings.show_swing_lists, getattr(settings, 'market_regime', None)),
                                      f"../../css/{CSS_FILE}", DESCRIPTION))
    if public.enabled():   # the open website's Blended and gainers tabs: OSA's own scores only (public.py)
        try:
            public.write_report_pages(paths.reports, status_file=paths.root / 'var' / public.STATUS_FILE)
        except Exception as error:      # noqa: BLE001 - the run is written; the public copy waits for the next run
            log.warning("public report pages not written: %s", error)
    if settings.show_swing_lists:
        result.watchlist = write_watchlist(paths, longs, shorts, result.generated, result.stamp)
    result.daytrade_watchlist = write_daytrade_watchlist(paths, daytrades, session_day, result.stamp)
    prune_runs(paths.archive, settings.keep_runs)
    prune_runs(paths.archive / 'charts', settings.keep_runs)
    prune_runs(paths.watchlists / 'archive', settings.keep_runs)

    if settings.show_swing_lists:
        for label, frame in (('long', longs), ('short', shorts)):
            for r in frame.itertuples():
                log.info("  %-5s %2d %-7s SIP %5.1f  %-11s close %8.2f  change %+6.1f%%  volume %4.1fx", label,
                         r.Rank, r.Ticker, r.SIP_Score, r.Action, r.Close, 100 * r.Change, r.RVOL)
    log.info("run %s finished: %d analyzed, %d failed%s", result.stamp, len(rows), len(result.failed),
             f" ({', '.join(result.failed)})" if result.failed else '')
    _write_settings(paths, settings, result)
    _write_snapshot(paths, settings, result, now)
    if cone_on and recorder is not None:
        start_cone(paths, settings, result, now, recorder.history_calls, daytrades, extras, phase)
    return result


def start_cone(paths: Paths, settings: Settings, result: RunResult, now, history: dict, daytrades, extras: dict,
               phase: str):
    """The forecast cone hand-off (forecast/handoff.py): the day list as 'day', then the session list under its
    phase, the run's bars as the C++ run reads them; the cone starts detached. Never fails the run."""
    from . import run_inputs
    from .config import settings_record
    from .forecast import handoff
    try:
        record = settings_record(settings)
        picks = [('day', r) for r in daytrades or []]
        sphase = extras.get('phase') or phase
        picks += [(sphase, r) for r in extras.get('session') or []]
        lines = handoff.run_lines(history, record, now, paths.root)
        result.cone = handoff.forecast_cone(paths.root, result.stamp, sphase, picks, lines,
                                            str(record.get('intraday_interval') or '5m'), run_inputs._ns(now) / 1e9, log)
    except Exception as error:      # noqa: BLE001 - the cone never changes the run's outcome
        log.warning("forecast cone not started: %s", error)


def _write_settings(paths: Paths, settings: Settings, result: RunResult) -> None:
    """archive/settings/<stamp>.json: the settings this run used (a dev core's own, the profile's options), so the C++
    run can be checked against any core's runs (runner.promote_check). The newest 400 are kept."""
    import dataclasses
    import json as _json
    try:
        folder = paths.archive / 'settings'
        folder.mkdir(parents=True, exist_ok=True)
        from .config import settings_record      # no secrets (the Finviz token) in the record
        atomic_write_text(folder / f"{result.stamp}.json", _json.dumps(settings_record(settings), default=str) + '\n')
        for old in sorted(folder.glob('*.json'))[:-400]:
            old.unlink(missing_ok=True)
    except Exception as error:      # noqa: BLE001 - a record only: never fails a run
        log.warning("run settings not recorded: %s", error)


def _pool_check_off(rec: dict, result: RunResult, paths, settings, bridge) -> bool:
    """The pool check off (pool_cpp.check_mode, shadow_checks 'pool'): once the C++ pool published and the Python
    shadow is parked, the run ends here: no analyze_ticker, no daytrade.build, no pool_parity.jsonl line. Its rows
    (the Finviz check, the run's exit code) are the C++ published ones. True = the run is done; False = the Python
    check runs as before (check on, C++ publish failed, shadow not parked, engine bridge on, C++ rows unreadable)."""
    from . import pool_cpp
    state, why = pool_cpp.check_mode(paths)
    result.pool_check = {'check': state, 'why': why}
    if state != 'off':
        return False
    if getattr(result, 'early_stop', None) != 'stop' or bridge is not None:
        result.pool_check['ran'] = 'C++ publish failed or the shadow is not parked: the Python check runs'
        return False
    got = pool_cpp.published_results(paths, getattr(result, 'cpp_work', None))
    if got is None:
        result.pool_check['ran'] = 'C++ rows not readable: the Python check runs'
        log.warning("pool check off (%s), but the C++ published rows were not read: the Python check runs", why)
        return False
    result.results, result.failed = got
    result.pool_check.update(ran='off', cpp_sec=(rec.get('cpp') or {}).get('sec'), rows=len(result.results),
                             fetch=rec.get('fetch'))
    _write_settings(paths, settings, result)
    log.info("pool check off (%s): C++ published %d rows; the Python analysis and daytrade.build skipped", why,
             len(result.results))
    return True


def _pool_check(rec: dict, python_pool, result: RunResult, recorder, paths, settings, now, what, published) -> None:
    """The C++ bar pool against daytrade.build's (pool_cpp.py). When the C++ pool published and they differ, the
    snapshot is written again with every bar the Python analysis read, and result.pool_fallback names it: the
    runner then publishes the Python outputs from it (runner.publish_cpp_late)."""
    from . import pool_cpp
    cpp = rec.get('cpp') or {}
    if 'error' in cpp:
        rec['check'] = {'match': None}
    else:
        rec['check'] = pool_cpp.compare(cpp, python_pool)
    if published and rec['check'].get('match') is False and recorder is not None:
        phase, universe, gainers, symbols, tickers = what
        result.snapshot_inputs = (recorder, phase, universe, gainers, symbols, list(tickers))
        _write_snapshot(paths, settings, result, now)
        result.pool_fallback = result.snapshot
        rec['fallback'] = str(result.snapshot)
        log.warning("C++ bar pool differs from Python's (%s): the Python outputs are published", rec['check'])
    rec['time'] = datetime.datetime.now().isoformat(timespec='seconds')
    pool_cpp.record(paths, rec)


def _write_snapshot(paths: Paths, settings: Settings, result: RunResult, now) -> None:
    """The run's input snapshot (snapshot.py), for the shadow cores and the replay compare."""
    if result.snapshot_inputs is None:
        return
    recorder, phase, universe, gainers, symbols, tickers = result.snapshot_inputs
    result.snapshot_inputs = None
    try:
        snap = snapshot.build(recorder, now, phase, settings, universe, gainers, symbols, tickers)
        snap['news_hot'] = list(result.news_hot)     # the hot list as this run read it (old snapshots: none)
        snap['picks'] = list(result.picks)           # the hot picks active at the run's time (old snapshots: none)
    except Exception as error:      # noqa: BLE001 - a snapshot must never fail the run
        log.warning("input snapshot not built: %s", error)
        return
    result.snapshot = snapshot.write(paths, result.stamp, snap)
    if result.snapshot is not None:
        log.info("input snapshot: %s", result.snapshot)


def check_fills(paths: Paths, provider, day: datetime.date, now: datetime.datetime) -> dict:
    """The day's fill check (broker/fillcheck.py) for paper and live, where their ledgers have the day. Read only
    for trading; writes screeners/sip/trader/fills/<mode>_<day>.csv. {mode: rows}"""
    from .broker import fillcheck
    age = (now.date() - day).days
    period = '1mo' if age <= 25 else '60d'
    out = {}
    for mode in ('paper', 'live'):
        try:
            rows = fillcheck.run(paths.root, paths.sip / 'trader', mode, [day.isoformat()],
                                 lambda symbol: provider.history(symbol, period, '5m', prepost=True))
        except Exception as error:      # noqa: BLE001 - the validation stands without it
            log.exception("fill check of %s %s failed: %s", mode, day, error)
            continue
        if rows:
            out[mode] = rows
    return out


def run_validation(paths: Paths, provider, day: datetime.datetime | None = None, shares: int = 1000,
                   now: datetime.datetime | None = None, trader_mode: str | None = 'paper',
                   active_from: datetime.time | None = None):
    """Validate the day trade list for one past day and write its CSV, report and learning records.
    trader_mode: the trader settings the trader replay runs with (None: no trader replay);
    active_from: the replay's first cycle (e.g. when the mode's kill switch was cleared that morning)."""
    from . import validate
    from .report_validation import VALIDATION_DESCRIPTION, VALIDATION_TITLE, render_validation
    now = now or datetime.datetime.now()
    generated = now.strftime(TIMESTAMP_FORMAT)
    stamp = now.strftime(FILE_STAMP_FORMAT)
    paths.create()
    atomic_write_text(paths.css / CSS_FILE, stylesheet_text())
    result = validate.validate_day(paths, provider, day, shares, now)
    try:        # the short list's own validation (short_validate.py): separate files, the long side unchanged
        from .short_validate import validate_shorts
        validate_shorts(paths, provider, day, shares)
    except Exception as error:      # noqa: BLE001
        log.exception("short validation of %s failed: %s", day, error)
    if not result.rows and not result.missing:
        return result
    total = validate.summary(result.rows, shares)
    daystr = day.isoformat()
    replay = None
    if trader_mode:
        try:
            replay = validate.replay_trader(paths, provider, day, trader_mode, active_from, now)
        except Exception as error:       # the fixed-share validation still stands without it
            log.exception("trader replay of %s failed: %s", daystr, error)
        if replay is not None and not replay.lists:     # no archived lists: nothing to replay
            replay = None
        if replay is not None:
            validate.add_trader_columns(result.rows, replay)
            trades = pd.DataFrame(replay.trades, columns=validate.TRADER_COLUMNS)
            atomic_write_csv(trades, paths.validation / f"sip_validation_{daystr}_trader.csv")
            result.trader = replay
    frame = pd.DataFrame(result.rows)
    cols = [c for c in validate.RESULT_COLUMNS if c in frame.columns]
    frame = frame[cols + [c for c in frame.columns if c not in cols]]
    atomic_write_csv(frame.round(4), paths.validation / f"sip_validation_{daystr}.csv")
    atomic_write_csv(frame.round(4), paths.validation / 'archive' / f"sip_validation_{daystr}_{stamp}.csv")
    fills = check_fills(paths, provider, day, now)
    fragment_html = render_validation(day, result.rows, total, shares, generated, result.missing, replay,
                                      fills=fills)
    atomic_write_text(paths.validation / 'sip_validation_latest.inc.html', fragment_html)
    atomic_write_text(paths.validation / f"sip_validation_{daystr}.inc.html", fragment_html)
    if public.enabled():   # the open website's copies: % and counts only (report_validation.PUBLIC_DROP)
        pub_html = render_validation(day, result.rows, total, shares, generated, result.missing, replay, public=True)
        atomic_write_text(paths.validation / 'sip_validation_latest_public.inc.html', pub_html)
        atomic_write_text(paths.validation / f"sip_validation_{daystr}_public.inc.html", pub_html)
    result.report_html = atomic_write_text(
        paths.validation / 'sip_validation_latest.html',
        standalone_page(f"{VALIDATION_TITLE} {daystr}", fragment_html, f"../css/{CSS_FILE}", VALIDATION_DESCRIPTION))
    prune_runs(paths.validation / 'archive', 60)
    log.info("validated %s: %d of %d taken, %s wins, net $%.2f on %d shares each", daystr, total['taken'],
             total['picks'], total['wins'], total['net_dollars'], shares)
    if replay is not None:
        log.info("trader replay %s (%s settings%s): %d trades, %s wins, net $%.2f", daystr, trader_mode,
                 f", from {active_from:%H:%M}" if active_from else '', replay.total.get('Trades', 0),
                 replay.total.get('Wins', 0), replay.total.get('Net') or 0.0)
    return result


def run_confidence(paths: Paths, lookback_days: int = 0, now: datetime.datetime | None = None):
    """Rebuild the confidence model from the learning database and write its JSON and report."""
    import json as _json
    from . import confidence
    from .report_validation import CONFIDENCE_DESCRIPTION, CONFIDENCE_TITLE, render_confidence
    now = now or datetime.datetime.now()
    generated = now.strftime(TIMESTAMP_FORMAT)
    paths.create()
    atomic_write_text(paths.css / CSS_FILE, stylesheet_text())
    from . import validate as _val
    model = confidence.build(paths.validation / _val.LEARNING_DB, lookback_days)
    atomic_write_text(paths.validation / 'sip_confidence.json', _json.dumps(model, indent=2, default=str))
    fragment_html = render_confidence(model, generated)
    atomic_write_text(paths.validation / 'sip_confidence.inc.html', fragment_html)
    report = atomic_write_text(paths.validation / 'sip_confidence.html',
                               standalone_page(CONFIDENCE_TITLE, fragment_html, f"../css/{CSS_FILE}",
                                               CONFIDENCE_DESCRIPTION))
    log.info("confidence %s (%s) from %d records over %d day(s)", model['confidence']['score'],
             model['confidence']['label'], model['records'], model['days'])
    return model, report


def run_session_scores(paths: Paths, provider, now: datetime.datetime | None = None, shares: int = 1000,
                       days: list | None = None):
    """Score each session of today (and finish the days before it) and write the JSON and the report."""
    import json as _json
    from . import session_scores
    from .report_validation import SESSIONS_DESCRIPTION, SESSIONS_TITLE, render_session_scores
    now = now or datetime.datetime.now()
    generated = now.strftime(TIMESTAMP_FORMAT)
    paths.create()
    atomic_write_text(paths.css / CSS_FILE, stylesheet_text())
    store = session_scores.update(paths, provider, now, shares, days)
    averages = session_scores.history(store)
    store['averages'] = averages
    atomic_write_text(paths.validation / session_scores.SCORES_JSON, _json.dumps(store, indent=2, default=str))
    fragment_html = render_session_scores(store, averages, generated)
    atomic_write_text(paths.validation / 'sip_session_scores.inc.html', fragment_html)
    if public.enabled():
        atomic_write_text(paths.validation / 'sip_session_scores_public.inc.html',
                          render_session_scores(store, averages, generated, public=True))
    report = atomic_write_text(paths.validation / 'sip_session_scores.html',
                               standalone_page(SESSIONS_TITLE, fragment_html, f"../css/{CSS_FILE}",
                                               SESSIONS_DESCRIPTION))
    log.info("session scores: %d day(s) on file", len(store['days']))
    return store, report
