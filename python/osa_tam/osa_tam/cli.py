# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""Command line interface."""

from __future__ import annotations

import argparse
import datetime
import logging
import sys
from pathlib import Path

from . import __version__
from .config import FILE_STAMP_FORMAT, Paths, Settings, default_data_dir, normalize_ticker
from .logsetup import prune_run_logs, setup_logging
from .storage import run_lock

EXIT_OK, EXIT_FAILED, EXIT_PARTIAL, EXIT_BUSY, EXIT_USAGE = 0, 1, 2, 3, 64


def build_parser() -> argparse.ArgumentParser:
    d = Settings()
    p = argparse.ArgumentParser(
        prog='osa_tam_analyzer.py',
        description="Detect sideways, bullish or bearish trends with ADX, SAR, MACD, SMA 50/200, VWAP, RSI and "
                    "EMA 9/20, confirm them with options call/put volume, gamma squeeze, recent catalysts and the "
                    "short interest pattern, project how long each trend lasts with BUY / HOLD / SELL / SHORT SELL "
                    "actions and price targets, and write CSV files, charts and HTML reports under ~/osa_data.",
        epilog="Not financial advice. Exit status: 0 all tickers done, 2 some failed, 1 all failed, "
               "3 another run is in progress, 64 bad arguments.")
    p.add_argument('tickers', nargs='*', help='Ticker symbols, for example AAPL MSFT NVDA')
    p.add_argument('-f', '--tickers-file', type=Path,
                   help='File with ticker symbols (one or more per line, # starts a comment)')
    p.add_argument('--data-dir', type=Path, default=None,
                   help='Data directory (default: $OSA_DATA or ~/osa_data)')
    p.add_argument('--interval', default=d.interval, help='Bar size: 1d, 1wk, 1h, 30m, 15m, 5m (default: 1d)')
    p.add_argument('--period', default=None, help='History to download (default: 5y daily, 60d intraday)')
    g = p.add_argument_group('trend detection')
    g.add_argument('--adx-threshold', type=float, default=d.adx_threshold,
                   help=f'ADX below this is sideways (default: {d.adx_threshold:g})')
    g.add_argument('--score-threshold', type=int, default=d.score_threshold,
                   help=f'Indicator votes needed for bullish or bearish (default: {d.score_threshold})')
    g.add_argument('--confirm-bars', type=int, default=d.confirm_bars,
                   help=f'Bars a new trend must hold before it is confirmed (default: {d.confirm_bars})')
    g.add_argument('--fresh-bars', type=int, default=d.fresh_bars,
                   help=f'A trend this young is new: BUY / SHORT SELL (default: {d.fresh_bars})')
    g.add_argument('--horizon', type=int, default=d.horizon,
                   help=f'Bars ahead for the chance-of-continuing figure (default: {d.horizon})')
    g.add_argument('--plot-bars', type=int, default=d.plot_bars,
                   help=f'Most recent bars drawn on the chart (default: {d.plot_bars})')
    g = p.add_argument_group('options, catalysts and squeeze checks')
    g.add_argument('--option-days', type=int, default=d.option_days,
                   help=f'Use option expirations within this many days (default: {d.option_days})')
    g.add_argument('--max-expirations', type=int, default=d.max_expirations,
                   help=f'Most option expirations to download (default: {d.max_expirations})')
    g.add_argument('--unusual-volume', type=int, default=d.unusual_volume,
                   help=f'Minimum contract volume counted as unusual (default: {d.unusual_volume})')
    g.add_argument('--bullish-pc', type=float, default=d.bullish_pc,
                   help=f'Put/call volume ratio at or below this is bullish (default: {d.bullish_pc:g})')
    g.add_argument('--bearish-pc', type=float, default=d.bearish_pc,
                   help=f'Put/call volume ratio at or above this is bearish (default: {d.bearish_pc:g})')
    g.add_argument('--near-days', type=int, default=d.near_days,
                   help=f'Options expiring within this many days are short dated (default: {d.near_days})')
    g.add_argument('--rate', type=float, default=d.rate, help=f'Risk free rate for option gamma (default: {d.rate:g})')
    g.add_argument('--news-days', type=int, default=d.news_days, help=f'Days of news to use (default: {d.news_days})')
    g.add_argument('--analyst-days', type=int, default=d.analyst_days,
                   help=f'Days of analyst rating changes to use (default: {d.analyst_days})')
    g = p.add_argument_group('production')
    g.add_argument('--retries', type=int, default=d.retries, help=f'Retries per download (default: {d.retries})')
    g.add_argument('--retry-wait', type=float, default=d.retry_wait,
                   help=f'Seconds before the first retry, doubled each time (default: {d.retry_wait:g})')
    g.add_argument('--request-delay', type=float, default=d.request_delay, metavar='SECONDS',
                   help='Seconds to wait between data downloads (price history, option chains, news, '
                        f'analyst actions, earnings calendar, short interest) (default: {d.request_delay:g})')
    g.add_argument('--pause', type=float, default=d.pause,
                   help=f'Extra seconds between tickers (default: {d.pause:g})')
    g.add_argument('--keep-runs', type=int, default=d.keep_runs,
                   help=f'Runs of files kept per ticker; older ones are deleted (default: {d.keep_runs})')
    g.add_argument('--replace-summary', action='store_true',
                   help='Summary lists only the tickers of this run (default: merge with earlier runs)')
    g.add_argument('--no-charts', action='store_true', help='Skip the PNG charts')
    g.add_argument('--log-level', default='INFO', choices=['DEBUG', 'INFO', 'WARNING', 'ERROR'],
                   help='Console log level; the log files always get DEBUG (default: INFO)')
    g.add_argument('--site-url', default=d.site_url, help=f'Public site URL printed at the end (default: {d.site_url})')
    p.add_argument('--version', action='version', version=f'%(prog)s {__version__}')
    return p


def read_tickers(args) -> list[str]:
    words = list(args.tickers)
    if args.tickers_file:
        for line in args.tickers_file.read_text(encoding='utf-8').splitlines():
            words.extend(line.split('#', 1)[0].replace(',', ' ').split())
    tickers: list[str] = []
    for word in words:
        symbol = normalize_ticker(word)
        if symbol not in tickers:
            tickers.append(symbol)
    return tickers


def settings_from(args) -> Settings:
    return Settings(interval=args.interval, period=args.period, adx_threshold=args.adx_threshold,
                    score_threshold=args.score_threshold, confirm_bars=args.confirm_bars,
                    fresh_bars=args.fresh_bars, horizon=args.horizon, plot_bars=args.plot_bars,
                    option_days=args.option_days, max_expirations=args.max_expirations,
                    unusual_volume=args.unusual_volume, bullish_pc=args.bullish_pc, bearish_pc=args.bearish_pc,
                    near_days=args.near_days, rate=args.rate, news_days=args.news_days,
                    analyst_days=args.analyst_days, retries=args.retries, retry_wait=args.retry_wait,
                    pause=args.pause, request_delay=args.request_delay, keep_runs=args.keep_runs, charts=not args.no_charts,
                    site_url=args.site_url.rstrip('/'))


def main(argv=None, provider=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.request_delay < 0:
        parser.print_usage(sys.stderr)
        print("error: --request-delay cannot be negative", file=sys.stderr)
        return EXIT_USAGE
    try:
        tickers = read_tickers(args)
    except (ValueError, OSError) as error:
        parser.print_usage(sys.stderr)
        print(f"error: {error}", file=sys.stderr)
        return EXIT_USAGE
    if not tickers:
        parser.print_usage(sys.stderr)
        print("error: give at least one ticker symbol or --tickers-file", file=sys.stderr)
        return EXIT_USAGE

    settings = settings_from(args)
    paths = Paths(args.data_dir.expanduser() if args.data_dir else default_data_dir())
    now = datetime.datetime.now()
    run_log = setup_logging(paths.logs, now.strftime(FILE_STAMP_FORMAT), args.log_level)
    log = logging.getLogger('osa_tam')
    log.info("OSA TAM %s, log %s", __version__, run_log)

    from .pipeline import run   # after logging is set up
    try:
        with run_lock(paths.root):
            if provider is None:
                # the ticker reader (get_market_data/ticker_reader.py): yfinance in this process (osa_prod's C++
                # osa_ticker_reader only for a parity run, OSA_YAHOO_SOURCE=cpp); the feeds switch flags/data_feeds
                from . import marketdata  # noqa: F401 - puts python/ on sys.path
                from get_market_data.ticker_reader import make_provider
                provider = make_provider(retries=settings.retries, wait=settings.retry_wait,
                                         request_delay=settings.request_delay, env_prefix='OSA_TAM', info_op='info')
            result = run(tickers, settings, paths, provider, replace_summary=args.replace_summary, now=now)
    except BlockingIOError:
        log.error("another run is already writing to %s", paths.root)
        return EXIT_BUSY
    except KeyboardInterrupt:
        log.error("interrupted")
        return EXIT_FAILED
    finally:
        prune_run_logs(paths.logs, max(settings.keep_runs * 10, 30))

    throttle = getattr(provider, 'throttle', None)
    if throttle is not None:
        log.info("%d data downloads, %.0fs spent waiting between them", throttle.requests, throttle.slept)
    if result.rows:
        log.info("summary page: %s", result.summary_html)
        log.info("on the web site: %s/  and  %s/ticker.php?t=%s", settings.site_url, settings.site_url,
                 result.rows[0]['Ticker'])
    if not result.rows:
        return EXIT_FAILED
    return EXIT_PARTIAL if result.failed else EXIT_OK
