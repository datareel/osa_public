# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
One OSA FAM run: score each company and write every output.

Files under ~/osa_data/fam:
  <TICKER>/<TICKER>.html                               latest report (stand-alone page)
  <TICKER>/<TICKER>.inc.html                           latest report (include fragment for PHP pages)
  <TICKER>/<TICKER>_report_<stamp>.html                report of each run
  <TICKER>/<TICKER>_fundamentals_<stamp>.csv           every number and score of the run
  <TICKER>/<TICKER>_checks_<stamp>.csv                 every check with its value and points
  <TICKER>/<TICKER>_toxic_<stamp>.csv                  every toxic asset signal (reverse splits, distress, delisting)
  summary_reports/fam_summary.csv / .html / .inc.html  newest row of every ticker, strongest first, toxic last
  summary_reports/fam_summary_<stamp>.csv              tickers of each run
  css/osa_fam.css                                      the page stylesheet

ETFs and funds are skipped (unless settings.include_etfs): a company fundamentals score does not apply
to a fund. The latest report of a ticker that turns out to be a fund is moved to its archive folder,
so it drops off the summary and the website.

The original OSA swing trade analysis is no longer part of the reports: it is a command line tool,
osa_fam_swing_trade.py (legacy.py).
"""

from __future__ import annotations

import datetime
import json
import logging
import os
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from .config import FILE_STAMP_FORMAT, SUMMARY_CSV, TIMESTAMP_FORMAT, Paths, Settings, ticker_dir_name
from .elite import merge_fundamentals
from .fundamentals import extract, is_fund
from .htmlkit import CSS_FILE, standalone_page, stylesheet_text
from .logsetup import ticker_logger
from .marketdata import DataError
from .report import (SUMMARY_DESCRIPTION, SUMMARY_TITLE, render_summary_page, render_ticker_page, ticker_description,
                     ticker_title)
from .scoring import fam_score
from .storage import atomic_write_csv, atomic_write_text, prune_runs
from .toxic import TOXIC, assess, load_split_calendar

log = logging.getLogger('osa_fam.pipeline')

LEAD_COLUMNS = ['Ticker', 'Report', 'FAM_Score', 'FAM_Rating', 'Coverage', 'Score_Profitability', 'Score_Valuation', 'Score_Financial_health', 'Score_Growth',
                'Score_Analyst_view', 'Toxic_Status', 'Toxic_Reasons', 'Price', 'Generated']


class SkippedFund(Exception):
    """The ticker is an ETF or fund: left out of the analysis and the output."""


@dataclass
class RunResult:
    stamp: str
    generated: str
    rows: list = field(default_factory=list)
    failed: dict = field(default_factory=dict)
    skipped: dict = field(default_factory=dict)
    summary_html: object = None


def retire_fund(paths: Paths, symbol: str) -> None:
    """Moves the latest report of a ticker that is a fund into its archive folder, so it drops off the
    summary (which lists only tickers with a report) and the website."""
    name = ticker_dir_name(symbol)
    folder = paths.ticker(symbol)
    for page in (folder / f"{name}.html", folder / f"{name}.inc.html"):
        if page.exists():
            (folder / 'archive').mkdir(exist_ok=True)
            page.replace(folder / 'archive' / page.name)


def company_fundamentals(symbol: str, provider, settings: Settings, now: datetime.datetime, generated: str,
                         elite_funds: dict | None = None, split_calendar: dict | None = None) -> tuple[dict, list, list]:
    """(row, checks, toxic signals) of one company, nothing written. Raises DataError when there is no
    company profile and SkippedFund for an ETF or fund. With elite_funds (the screener subscription
    export), those values are primary and the company profile fills only the gaps; a failed profile is
    then tolerated instead of skipping the company."""
    tlog = ticker_logger(symbol)
    if not settings.include_etfs and is_fund(elite_funds):   # known from the export: no profile request
        raise SkippedFund('ETF or fund')
    ticker = provider.ticker(symbol)
    try:
        info = ticker.info or {}
    except Exception as error:
        if not elite_funds:
            raise
        tlog.warning("company profile unavailable (%s); using the export fundamentals only", error)
        info = {}
    funds = merge_fundamentals(extract(info), elite_funds)
    if not settings.include_etfs and is_fund(funds):
        raise SkippedFund('ETF or fund')
    if np.isnan(funds['Price']) and not funds['Company']:
        raise DataError('no company profile returned')
    score, checks = fam_score(funds, settings.min_coverage)
    toxic, signals = assess(funds, info, now.date(), (split_calendar or {}).get(symbol),
                            fetch_splits=lambda: ticker.splits,
                            fetch_statements=lambda: (ticker.quarterly_balance_sheet, ticker.income_stmt))
    score.update(toxic)
    if toxic['Toxic_Status'] == TOXIC:
        score['FAM_Rating'] = TOXIC
    name = ticker_dir_name(symbol)
    row = {'Ticker': symbol, 'Report': f"{name}/{name}.html", 'Generated': generated, **score, **funds}
    row = {**{k: row[k] for k in LEAD_COLUMNS if k in row}, **{k: v for k, v in row.items() if k not in LEAD_COLUMNS}}
    return row, checks, signals


def write_company(row: dict, checks: list, signals: list, paths: Paths, settings: Settings, stamp: str) -> dict:
    """Writes one company's report and CSV files under fam/<TICKER>."""
    symbol = row['Ticker']
    name = ticker_dir_name(symbol)
    folder = paths.ticker(symbol)
    folder.mkdir(parents=True, exist_ok=True)
    atomic_write_csv(pd.DataFrame([row]).round(6), folder / f"{name}_fundamentals_{stamp}.csv")
    atomic_write_csv(pd.DataFrame(checks), folder / f"{name}_checks_{stamp}.csv")
    atomic_write_csv(pd.DataFrame(signals), folder / f"{name}_toxic_{stamp}.csv")
    fragment_html = render_ticker_page(row, checks, signals)
    page = standalone_page(ticker_title(row), fragment_html, f"../css/{CSS_FILE}", ticker_description(row))
    atomic_write_text(folder / f"{name}.inc.html", fragment_html)
    atomic_write_text(folder / f"{name}.html", page)
    atomic_write_text(folder / f"{name}_report_{stamp}.html", page)
    prune_runs(folder, settings.keep_runs)
    ticker_logger(symbol).info("FAM score %s (%s)%s", row['FAM_Score'], row['FAM_Rating'],
                               f", {row['Toxic_Status']}: {row['Toxic_Reasons']}" if row['Toxic_Status'] else '')
    return row


def analyze_ticker(symbol: str, provider, settings: Settings, paths: Paths, now: datetime.datetime,
                   stamp: str, generated: str, elite_funds: dict | None = None,
                   split_calendar: dict | None = None) -> dict:
    """Scores one company and writes its files (company_fundamentals + write_company)."""
    row, checks, signals = company_fundamentals(symbol, provider, settings, now, generated, elite_funds,
                                                split_calendar)
    return write_company(row, checks, signals, paths, settings, stamp)


def write_summary(paths: Paths, rows: list[dict], stamp: str, generated: str, settings: Settings,
                  replace: bool = False):
    """This run's rows merged into summary_reports/fam_summary.*; returns the stand-alone page path."""
    atomic_write_csv(pd.DataFrame(rows).round(6), paths.summary / f"fam_summary_{stamp}.csv")
    merged = merge_summary(paths, rows, replace, settings.include_etfs)
    atomic_write_csv(merged.round(6), paths.summary / SUMMARY_CSV)
    fragment_html = render_summary_page(merged, generated)
    atomic_write_text(paths.summary / 'fam_summary.inc.html', fragment_html)
    page = atomic_write_text(paths.summary / 'fam_summary.html',
                             standalone_page(SUMMARY_TITLE, fragment_html, f"../css/{CSS_FILE}", SUMMARY_DESCRIPTION))
    prune_runs(paths.summary, settings.keep_runs)
    return page


def merge_summary(paths: Paths, rows: list[dict], replace: bool = False, include_etfs: bool = False) -> pd.DataFrame:
    """This run's rows plus earlier tickers whose report still exists, strongest first with a Rank
    (companies rated "Limited data" after the others, toxic assets last). Funds from earlier runs are
    dropped unless include_etfs."""
    new = pd.DataFrame(rows)
    frames = [new]
    path = paths.summary / SUMMARY_CSV
    if not replace and path.exists():
        try:
            old = pd.read_csv(path, dtype={'Ticker': str}, keep_default_na=False, na_values=[''])
            old = old[~old['Ticker'].isin(set(new['Ticker']))]
            old = old[old['Ticker'].map(lambda t: (paths.ticker(t) / f"{ticker_dir_name(t)}.html").exists())]
            if not include_etfs and not old.empty:
                old = old[~old.apply(lambda r: is_fund(r.to_dict()), axis=1)]
            if not old.empty:
                frames.insert(0, old)
        except Exception as error:   # a damaged summary is rebuilt from this run
            log.warning("could not read %s (%s), starting a new summary", path, error)
    merged = pd.concat(frames, ignore_index=True, sort=False)
    merged['FAM_Score'] = pd.to_numeric(merged['FAM_Score'], errors='coerce')
    merged['_limited'] = merged['FAM_Rating'].eq('Limited data')   # too little data: ranked after the rest
    merged['_toxic'] = merged['FAM_Rating'].eq(TOXIC)              # toxic assets: ranked last
    merged = merged.sort_values(['_toxic', '_limited', 'FAM_Score', 'Ticker'], ascending=[True, True, False, True],
                                na_position='last')
    merged = merged.drop(columns=['Rank', '_limited', '_toxic'], errors='ignore').reset_index(drop=True)
    merged.insert(0, 'Rank', np.arange(1, len(merged) + 1))
    return merged


SOURCES_FILE = 'sources.json'


def _read_saved_sources(folder: str) -> dict:
    try:
        with open(os.path.join(folder, SOURCES_FILE), encoding='utf-8') as handle:
            got = json.load(handle)
        return got if isinstance(got, dict) else {}
    except (OSError, ValueError):
        return {}


def load_sources(settings: Settings, now: datetime.datetime, elite_downloader=None,
                 split_downloader=None) -> tuple[dict, dict]:
    """(export fundamentals by ticker, split calendar by ticker): both empty when unavailable.

    OSA_FAM_SOURCES_RECORD=DIR keeps the two run-wide sources' raw answers in DIR/sources.json ({"finviz": {table:
    {exchange: {"cols", "rows"}}}, "nasdaq": the split calendar's JSON}); OSA_FAM_SOURCES_REPLAY=DIR reads them from
    there instead of the network (a part the file lacks is read live). The same file and form as osa_prod's
    cpp/osa_hold/fam_fund.h, so a FAM parity replay pins both sources (OSA_FAM_RECORD / _REPLAY pin the per-ticker
    reads)."""
    rec = os.environ.get('OSA_FAM_SOURCES_RECORD', '')
    rep = os.environ.get('OSA_FAM_SOURCES_REPLAY', '')
    saved = _read_saved_sources(rep) if rep else {}
    record = {}
    elite_map = {}
    replay_finviz = elite_downloader is None and isinstance(saved.get('finviz'), dict)
    if settings.finviz_auth or elite_downloader is not None or replay_finviz:
        from .elite import load_elite_fundamentals, recording_downloader, replay_downloader
        from get_market_data.finvizelite.client import FinvizEliteError
        tables = {}
        downloader = elite_downloader
        if replay_finviz:
            downloader = replay_downloader(saved['finviz'])
        elif rec and downloader is None:
            downloader = recording_downloader(settings.finviz_auth, tables, retries=settings.retries,
                                              retry_wait=settings.retry_wait)
        try:
            elite_map = load_elite_fundamentals(settings.finviz_auth, retries=settings.retries,
                                                retry_wait=settings.retry_wait, downloader=downloader)
            if rec and (replay_finviz or tables):
                record['finviz'] = saved['finviz'] if replay_finviz else tables
            log.info("Finviz Elite is the primary fundamentals source (%d companies); Yahoo fills the gaps",
                     len(elite_map))
        except FinvizEliteError as error:
            log.error("Finviz Elite fundamentals unavailable (%s); using Yahoo only", error)
    else:
        log.warning("Finviz Elite token not set (FINVIZ_AUTH_TOKEN): using the Yahoo company profile only for "
                    "fundamentals, which is less reliable. Load the token from the secrets database "
                    "(`. automate/osa_keys.sh finviz`) for the Elite fundamentals source.")

    calendar = {}
    if settings.split_calendar or split_downloader is not None:
        from .toxic import nasdaq_split_doc, nasdaq_split_rows
        downloader = split_downloader
        if downloader is None and 'nasdaq' in saved:
            def downloader():
                if rec:
                    record['nasdaq'] = saved['nasdaq']
                return nasdaq_split_rows(saved['nasdaq'])
        elif downloader is None and rec:
            def downloader():
                record['nasdaq'] = nasdaq_split_doc()
                return nasdaq_split_rows(record['nasdaq'])
        try:
            calendar = load_split_calendar(now.date(), downloader)
        except Exception as error:   # the split history from the company profile still counts
            log.warning("Nasdaq split calendar unavailable (%s: %s); upcoming reverse splits are not checked",
                        type(error).__name__, error)
    if rec:
        try:
            os.makedirs(rec, exist_ok=True)
            tmp = os.path.join(rec, '.' + SOURCES_FILE + '.tmp')
            with open(tmp, 'w', encoding='utf-8') as handle:
                handle.write(json.dumps(record))
            os.replace(tmp, os.path.join(rec, SOURCES_FILE))
        except OSError as error:
            log.warning("FAM sources not recorded in %s (%s)", rec, error)
    return elite_map, calendar


def run(tickers: list[str], settings: Settings, paths: Paths, provider, replace_summary: bool = False,
        now: datetime.datetime | None = None, elite_downloader=None, split_downloader=None) -> RunResult:
    now = now or datetime.datetime.now()
    result = RunResult(stamp=now.strftime(FILE_STAMP_FORMAT), generated=now.strftime(TIMESTAMP_FORMAT))
    paths.create()
    atomic_write_text(paths.css / CSS_FILE, stylesheet_text())
    log.info("run %s: %d tickers, data in %s", result.stamp, len(tickers), paths.fam)

    elite_map, calendar = load_sources(settings, now, elite_downloader, split_downloader)

    for symbol in tickers:
        try:
            result.rows.append(analyze_ticker(symbol, provider, settings, paths, now, result.stamp,
                                              result.generated, elite_map.get(symbol), calendar))
        except SkippedFund as why:
            result.skipped[symbol] = str(why)
            retire_fund(paths, symbol)
            log.info("%s: skipped - %s", symbol, why)
        except DataError as error:
            result.failed[symbol] = str(error)
            log.error("%s: skipped - %s", symbol, error)
        except Exception as error:   # one bad ticker never stops the run
            result.failed[symbol] = f"{type(error).__name__}: {error}"
            log.exception("%s: failed", symbol)
    if result.rows:
        result.summary_html = write_summary(paths, result.rows, result.stamp, result.generated, settings,
                                            replace_summary)
        for r in sorted(result.rows, key=lambda r: -(r['FAM_Score'] if r['FAM_Score'] == r['FAM_Score'] else -1)):
            log.info("  %-8s FAM %5.1f %s", r['Ticker'], r['FAM_Score'], r['FAM_Rating'])
    toxic = [r['Ticker'] for r in result.rows if r.get('FAM_Rating') == TOXIC]
    log.info("run %s finished: %d ok, %d failed%s, %d ETFs/funds skipped, %d toxic%s", result.stamp,
             len(result.rows), len(result.failed), f" ({', '.join(result.failed)})" if result.failed else '',
             len(result.skipped), len(toxic), f" ({', '.join(toxic)})" if toxic else '')
    return result
