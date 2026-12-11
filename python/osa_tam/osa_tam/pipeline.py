# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""Runs the analysis for each ticker and writes every output file."""

from __future__ import annotations

import datetime
import logging
import time
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from . import charts
from .catalysts import empty_catalysts, get_catalysts
from .config import (CSS_DIR_NAME, FILE_STAMP_FORMAT, SUMMARY_CSV, SUMMARY_HTML, SUMMARY_INC, TIMESTAMP_FORMAT, Paths,
                     Settings, ticker_dir_name)
from .htmlkit import CSS_FILE, standalone_page, stylesheet_text
from .forecast import add_bar_actions, add_trend_age, forecast
from .indicators import INDICATOR_COLUMNS, VOTE_COLUMNS, calculate_indicators, classify_trend, latest_readings
from .logsetup import ticker_logger
from .marketdata import DataError, MarketDataProvider
from .options import analyze_gamma, analyze_options, confirm_with_options
from .report_summary import SUMMARY_DESCRIPTION, SUMMARY_TITLE, render_summary_page
from .report_ticker import render_ticker_page, ticker_description, ticker_title
from .scoring import bullish_score
from .squeeze import analyze_short_interest, short_confirmation, squeeze_adjust
from .storage import (atomic_write_csv, atomic_write_text, latest_fragment, latest_page, merge_summary, prune_runs,
                      ticker_file)

# Stand-alone pages sit two levels below all_stocks/css (TICKER/ and summary_reports/)
CSS_HREF = f"../{CSS_DIR_NAME}/{CSS_FILE}"

log = logging.getLogger('osa_tam.pipeline')

# Columns that lead the summary CSV; everything else follows in the order it was produced
LEAD_COLUMNS = ['Ticker', 'Report', 'Bullish_Score', 'Final_Action', 'Trend', 'Close', 'As_Of', 'Generated',
                'Buy_Target_1', 'Buy_Target_2', 'Buy_Target_3', 'Sell_Target_1', 'Sell_Target_2', 'Sell_Target_3',
                'Stop', 'Squeeze_Target_1', 'Squeeze_Target_2', 'Trend_Age_Bars', 'Expected_Remaining_Bars',
                'Expected_End', 'Prob_Continue', 'Projected_Price_At_End', 'Technical_Action', 'Options_Action',
                'Reason', 'Options_Note', 'Squeeze_Note']


@dataclass
class RunResult:
    stamp: str
    generated: str
    rows: list = field(default_factory=list)
    failed: dict = field(default_factory=dict)
    summary_csv: object = None
    summary_html: object = None


def bars_frame(df: pd.DataFrame) -> pd.DataFrame:
    """Every bar with its date and time stamp, prices, indicators, votes and trend."""
    columns = ['Open', 'High', 'Low', 'Close', 'Volume'] + INDICATOR_COLUMNS + VOTE_COLUMNS + \
              ['Score', 'Raw_Trend', 'Trend', 'Trend_Change', 'Trend_Age', 'Action']
    out = round_numbers(df[columns], 4)
    out.insert(0, 'Date', df.index.strftime('%Y-%m-%d'))
    out.insert(1, 'Time', df.index.strftime('%H:%M:%S'))
    out.insert(2, 'Timezone', str(df.index.tz) if df.index.tz is not None else '')
    return out


def round_numbers(frame: pd.DataFrame, digits: int) -> pd.DataFrame:
    """Rounds the number columns only. DataFrame.round() warns about date columns (pandas 2.2+), for
    example lastTradeDate in an option chain."""
    return frame.round({c: digits for c in frame.select_dtypes(include='number').columns})


def order_columns(row: dict) -> dict:
    lead = {k: row[k] for k in LEAD_COLUMNS if k in row}
    return {**lead, **{k: v for k, v in row.items() if k not in lead}}


def earnings_in_window(next_earnings, expected_end: str) -> bool:
    if next_earnings is pd.NaT or next_earnings is None or not expected_end:
        return False
    end = pd.Timestamp(expected_end)
    if next_earnings.tz is not None and end.tz is None:
        end = end.tz_localize(next_earnings.tz)
    elif next_earnings.tz is None and end.tz is not None:
        end = end.tz_localize(None)
    return bool(next_earnings <= end)


def analyze_ticker(symbol: str, provider: MarketDataProvider, settings: Settings, paths: Paths,
                   generated: str, stamp: str) -> dict:
    """Analyzes one ticker and writes its files. Raises DataError when there is no usable price history."""
    tlog = ticker_logger(symbol)
    started = time.monotonic()
    tlog.info("downloading %s of %s bars", settings.history_period, settings.interval)
    df = provider.history(symbol, settings.history_period, settings.interval)
    if df is None or len(df) < settings.min_bars:
        raise DataError(f"only {0 if df is None else len(df)} bars returned, need at least {settings.min_bars}")
    tlog.debug("%d bars from %s to %s", len(df), df.index[0], df.index[-1])

    df = classify_trend(calculate_indicators(df, settings.intraday), settings.adx_threshold,
                        settings.score_threshold, settings.confirm_bars)
    df = add_bar_actions(add_trend_age(df), settings.fresh_bars)
    f, future = forecast(df, settings.interval, settings.intraday, settings.horizon, settings.fresh_bars)
    tlog.info("trend %s for %d bars, technical action %s", f['Trend'], f['Trend_Age_Bars'], f['Action'])

    ticker = provider.ticker(symbol)
    try:
        options, contracts = analyze_options(ticker, f['Close'], settings.option_days, settings.max_expirations,
                                             settings.unusual_volume, settings.bullish_pc, settings.bearish_pc)
    except Exception as error:
        tlog.warning("options unavailable: %s", error)
        options, contracts = {'Options_Bias': 'Unavailable'}, pd.DataFrame()
    try:
        catalysts, next_earnings = get_catalysts(ticker, df.index.tz, settings.news_days, settings.analyst_days,
                                                 log=tlog)
    except Exception as error:
        tlog.warning("catalysts unavailable: %s", error)
        catalysts, next_earnings = empty_catalysts(), pd.NaT
    try:
        info = ticker.info or {}
    except Exception as error:
        tlog.warning("short interest unavailable: %s", error)
        info = {}

    confirm = confirm_with_options(f, options)
    gamma, by_strike = analyze_gamma(contracts, df, f['Trend'], f['Close'], settings.rate, settings.near_days)
    short = analyze_short_interest(info, df, f['Trend'], catalysts, settings.news_days)
    decision = squeeze_adjust(f, confirm['Options_Action'], gamma, short)

    name = ticker_dir_name(symbol)
    row = {
        'Ticker': symbol, 'Report': f"{name}/{name}.html", 'Interval': settings.interval, 'Generated': generated,
        **f, **confirm, **decision, **gamma, **short, **options,
        'Short_Confirmation': short_confirmation(f['Trend'], short),
        'Next_Earnings': '' if next_earnings is pd.NaT else next_earnings.strftime('%Y-%m-%d'),
        'Earnings_In_Window': earnings_in_window(next_earnings, f['Expected_End']),
        'Catalyst_Count': len(catalysts),
        'Latest_Catalyst': '' if catalysts.empty else str(catalysts.iloc[-1]['Detail']),
    }
    row.update(bullish_score(row))
    row = order_columns(row)
    tlog.info("final action %s, bullish score %.0f, options %s (%s), gamma squeeze %s, short squeeze %s",
              row['Final_Action'], row['Bullish_Score'], options.get('Options_Bias'),
              confirm['Options_Confirmation'], gamma.get('Gamma_Squeeze_Risk'), short.get('Short_Squeeze_Risk'))

    # CSV files
    paths.ticker(symbol).mkdir(parents=True, exist_ok=True)
    files: dict[str, str | None] = {}

    def write(kind: str, frame: pd.DataFrame, key: str) -> None:
        path = ticker_file(paths, symbol, kind, stamp, 'csv')
        atomic_write_csv(frame, path)
        files[key] = path.name
        tlog.debug("wrote %s", path)

    write('bars', bars_frame(df), 'bars_csv')
    write('summary', round_numbers(pd.DataFrame([row]), 4), 'summary_csv')
    if not contracts.empty:
        write('options', round_numbers(contracts, 6), 'options_csv')
    if not by_strike.empty:
        write('gamma_by_strike', round_numbers(by_strike, 4), 'gamma_csv')
    out = catalysts.copy()
    out['Timestamp'] = out['Timestamp'].map(lambda t: t.strftime(TIMESTAMP_FORMAT) if hasattr(t, 'strftime') else t)
    write('catalysts', out, 'catalysts_csv')

    # Charts
    if settings.charts:
        notes = '; '.join(n for n in (confirm['Options_Note'], decision['Squeeze_Note']) if n)
        chart_f = {**f, 'Action': decision['Final_Action'], 'Reason': f['Reason'] + (f"; {notes}" if notes else '')}
        pc = options.get('Put_Call_Volume_Ratio', np.nan)
        title = (f"Options P/C volume {pc:.2f} -> {options.get('Options_Bias')} ({confirm['Options_Confirmation']})"
                 if pc == pc else f"Options {options.get('Options_Bias')}")
        title += (f"  |  Gamma squeeze {gamma.get('Gamma_Squeeze_Risk')}  |  Short squeeze "
                  f"{short.get('Short_Squeeze_Risk')} ({short.get('Short_Interest_Pattern')})")
        if next_earnings is not pd.NaT:
            title += f"  |  Earnings {next_earnings:%Y-%m-%d}"
        extra = [('Call wall', gamma.get('Call_Wall'), charts.COLOR_CALL_WALL),
                 ('Put wall', gamma.get('Put_Wall'), charts.COLOR_PUT_WALL),
                 ('Squeeze T1', decision['Squeeze_Target_1'], charts.COLOR_SQUEEZE),
                 ('Squeeze T2', decision['Squeeze_Target_2'], charts.COLOR_SQUEEZE)]
        extra = [lv for lv in extra if not (lv[0].startswith('Squeeze') and lv[1] == gamma.get('Call_Wall'))]
        try:
            path = ticker_file(paths, symbol, 'trend', stamp, 'png')
            charts.plot_trend_chart(symbol, df, chart_f, future, settings, generated, path, levels_extra=extra,
                                    title_extra=title, catalysts=catalysts, next_earnings=next_earnings,
                                    options=options)
            files['trend_png'] = path.name
            path = ticker_file(paths, symbol, 'gamma', stamp, 'png')
            if charts.plot_gamma_chart(symbol, by_strike, f['Close'], gamma, short, generated, f['As_Of'], path):
                files['gamma_png'] = path.name
        except Exception:
            tlog.exception("chart failed")

    # HTML report (charts only, no data file links): <TICKER>.inc.html is the include fragment for PHP
    # pages, <TICKER>.html the same report as a stand-alone page, plus a stand-alone copy per run
    fragment_html = render_ticker_page(row, latest_readings(df), catalysts,
                                       {k: files.get(k) for k in ('trend_png', 'gamma_png')})
    page_html = standalone_page(ticker_title(row), fragment_html, CSS_HREF, ticker_description(row))
    atomic_write_text(latest_fragment(paths, symbol), fragment_html)
    atomic_write_text(ticker_file(paths, symbol, 'report', stamp, 'html'), page_html)
    atomic_write_text(latest_page(paths, symbol), page_html)

    deleted = prune_runs(paths.ticker(symbol), settings.keep_runs)
    if deleted:
        tlog.debug("deleted %d files of older runs", deleted)
    tlog.info("done in %.1fs -> %s", time.monotonic() - started, latest_page(paths, symbol))
    return row


def write_summary(paths: Paths, rows: list[dict], stamp: str, generated: str, keep_runs: int,
                  replace: bool = False) -> tuple:
    """all_stocks_summary.csv (every ticker), the CSV of this run and the summary page."""
    paths.summary.mkdir(parents=True, exist_ok=True)
    run_frame = pd.DataFrame(rows).sort_values('Bullish_Score', ascending=False)
    atomic_write_csv(round_numbers(run_frame, 4), paths.summary / f"all_stocks_summary_{stamp}.csv")
    merged = merge_summary(paths, rows, replace=replace)
    summary_csv = atomic_write_csv(round_numbers(merged, 4), paths.summary / SUMMARY_CSV)
    fragment_html = render_summary_page(merged, generated)
    atomic_write_text(paths.summary / SUMMARY_INC, fragment_html)
    summary_html = atomic_write_text(paths.summary / SUMMARY_HTML,
                                     standalone_page(SUMMARY_TITLE, fragment_html, CSS_HREF, SUMMARY_DESCRIPTION))
    prune_runs(paths.summary, keep_runs)
    return summary_csv, summary_html


def run(tickers: list[str], settings: Settings, paths: Paths, provider: MarketDataProvider,
        replace_summary: bool = False, now: datetime.datetime | None = None) -> RunResult:
    now = now or datetime.datetime.now()
    result = RunResult(stamp=now.strftime(FILE_STAMP_FORMAT), generated=now.strftime(TIMESTAMP_FORMAT))
    paths.create()
    atomic_write_text(paths.css / CSS_FILE, stylesheet_text())   # shared by every page and fragment
    log.info("run %s: %d tickers, %s bars, %gs between data downloads, data in %s", result.stamp, len(tickers),
             settings.interval, settings.request_delay, paths.root)

    for i, symbol in enumerate(tickers):
        if i and settings.pause > 0:
            time.sleep(settings.pause)   # optional extra gap between tickers
        try:
            result.rows.append(analyze_ticker(symbol, provider, settings, paths, result.generated, result.stamp))
        except DataError as error:
            result.failed[symbol] = str(error)
            log.error("%s: skipped - %s", symbol, error)
        except Exception as error:   # one bad ticker never stops the run
            result.failed[symbol] = f"{type(error).__name__}: {error}"
            log.exception("%s: failed", symbol)

    if result.rows:
        result.summary_csv, result.summary_html = write_summary(paths, result.rows, result.stamp, result.generated,
                                                                settings.keep_runs, replace_summary)
        log.info("summary: %s", result.summary_html)
        ranked = sorted(result.rows, key=lambda r: r['Bullish_Score'], reverse=True)
        for r in ranked:
            log.info("  %-8s %5.1f  %-10s %-8s close %s", r['Ticker'], r['Bullish_Score'], r['Final_Action'],
                     r['Trend'], f"{r['Close']:.2f}")
    log.info("run %s finished: %d ok, %d failed%s", result.stamp, len(result.rows), len(result.failed),
             f" ({', '.join(result.failed)})" if result.failed else '')
    return result
