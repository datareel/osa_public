# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""Command line interface of OSA FAM."""

from __future__ import annotations

import argparse
import datetime
import logging
import os
import sys
from pathlib import Path

from . import __version__
from .config import FILE_STAMP_FORMAT, Paths, Settings, default_data_dir, normalize_ticker
from .logsetup import prune_run_logs, setup_logging
from .storage import run_lock
from .watchlists import read_watchlist, watchlist_tickers

EXIT_OK, EXIT_FAILED, EXIT_PARTIAL, EXIT_BUSY, EXIT_USAGE = 0, 1, 2, 3, 64


def build_parser() -> argparse.ArgumentParser:
    d = Settings()
    p = argparse.ArgumentParser(
        prog='osa_fam_analyzer.py',
        description="Score company fundamentals 0-100 (profitability, valuation, financial health, growth and the "
                    "analyst view: EPS, P/E, PEG, debt to equity, ROE, margins, free cash flow, current ratio, "
                    "revenue and earnings growth, price targets), flag "
                    "toxic assets (reverse splits with severe financial distress or delisting risk), and write "
                    "CSV files and HTML reports under ~/osa_data/fam. ETFs and funds are skipped.",
        epilog="Not financial advice. Exit status: 0 all tickers done, 2 some failed, 1 all failed, "
               "3 another run is in progress, 64 bad arguments.")
    p.add_argument('tickers', nargs='*', help='Ticker symbols, for example AAPL MSFT NVDA')
    p.add_argument('-f', '--tickers-file', type=Path, action='append', default=[],
                   help='Watch list or ticker file (# starts a comment); may be repeated')
    p.add_argument('--watchlists', action='store_true',
                   help='Add every ticker of the watch lists under <data dir>/profiles/*/watchlists')
    p.add_argument('--data-dir', type=Path, default=None, help='Data directory (default: $OSA_DATA or ~/osa_data)')
    p.add_argument('--min-coverage', type=float, default=d.min_coverage,
                   help=f'Share of the score that needs data for a rating (default: {d.min_coverage:g})')
    p.add_argument('--replace-summary', action='store_true',
                   help='Summary lists only the tickers of this run (default: merge with earlier runs)')
    p.add_argument('--retries', type=int, default=d.retries, help=f'Retries per download (default: {d.retries})')
    p.add_argument('--retry-wait', type=float, default=d.retry_wait,
                   help=f'Seconds before the first retry, doubled each time (default: {d.retry_wait:g})')
    p.add_argument('--request-delay', type=float, default=d.request_delay, metavar='SECONDS',
                   help=f'Seconds between data downloads (default: {d.request_delay:g})')
    p.add_argument('--keep-runs', type=int, default=d.keep_runs,
                   help=f'Runs of files kept per ticker (default: {d.keep_runs})')
    p.add_argument('--log-level', default='INFO', choices=['DEBUG', 'INFO', 'WARNING', 'ERROR'],
                   help='Console log level; the log files always get DEBUG (default: INFO)')
    p.add_argument('--include-etfs', action='store_true',
                   help='Analyze ETFs and funds too (default: skipped and left out of the output, since a '
                        'company fundamentals score does not apply to a fund)')
    p.add_argument('--no-split-calendar', action='store_true',
                   help='Do not read the Nasdaq split calendar (upcoming reverse splits for the toxic assets '
                        'check); the split history from the company profile is still used')
    # 11/21/2026: the run's time, a test hook (as osa_prod's osa_fam_report analyze --now, fam_analyze.h) for replay
    p.add_argument('--now', metavar="'YYYY-MM-DD HH:MM:SS'", default=None, help=argparse.SUPPRESS)
    p.add_argument('--version', action='version', version=f'%(prog)s {__version__}')
    return p


def parse_now(text):
    """--now 'YYYY-MM-DD HH:MM:SS' (the first 19 characters, as osa_prod): the run's time; None = the clock."""
    if text is None:
        return datetime.datetime.now()
    try:
        if len(text) < 19:
            raise ValueError
        return datetime.datetime.strptime(text[:19].replace('T', ' '), '%Y-%m-%d %H:%M:%S')
    except ValueError:
        raise ValueError("--now 'YYYY-MM-DD HH:MM:SS'") from None


def main(argv=None, provider=None) -> int:
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as stop:   # argparse exits 2 on bad options; 2 means "some tickers failed" here
        return EXIT_USAGE if stop.code else EXIT_OK
    paths = Paths(args.data_dir.expanduser() if args.data_dir else default_data_dir())
    try:
        tickers = [normalize_ticker(t) for t in args.tickers]
        for path in args.tickers_file:
            tickers += read_watchlist(path)
        if args.watchlists:
            tickers += watchlist_tickers(paths.profiles)
        tickers = list(dict.fromkeys(tickers))
        if args.request_delay < 0:
            raise ValueError('--request-delay cannot be negative')
        now = parse_now(args.now)
    except (ValueError, OSError) as error:
        parser.print_usage(sys.stderr)
        print(f"error: {error}", file=sys.stderr)
        return EXIT_USAGE
    if not tickers:
        parser.print_usage(sys.stderr)
        print("error: give ticker symbols, --tickers-file or --watchlists (with tickers in them)", file=sys.stderr)
        return EXIT_USAGE

    settings = Settings(retries=args.retries, retry_wait=args.retry_wait, request_delay=args.request_delay,
                        keep_runs=args.keep_runs, min_coverage=args.min_coverage,
                        # the screener subscription token from the environment only (osa_keys.sh finviz): never an
                        # argv (osa_prod rule: keys only from the environment; the old --finviz-auth TOKEN is gone)
                        finviz_auth=os.environ.get('FINVIZ_AUTH_TOKEN', ''),
                        include_etfs=args.include_etfs, split_calendar=not args.no_split_calendar)
    run_log = setup_logging(paths.logs, now.strftime(FILE_STAMP_FORMAT), args.log_level)
    log = logging.getLogger('osa_fam')
    log.info("OSA FAM %s, log %s", __version__, run_log)

    from .pipeline import run   # after logging is set up
    try:
        with run_lock(paths.fam):
            if provider is None:
                # the ticker reader (get_market_data/ticker_reader.py): yfinance in this process (osa_prod's C++
                # osa_ticker_reader only for a parity run, OSA_YAHOO_SOURCE=cpp); the feeds switch flags/data_feeds
                from . import marketdata  # noqa: F401 - puts python/ on sys.path
                from get_market_data.ticker_reader import make_provider
                provider = make_provider(retries=settings.retries, wait=settings.retry_wait,
                                         request_delay=settings.request_delay, env_prefix='OSA_FAM', info_op='profile')
            result = run(tickers, settings, paths, provider, args.replace_summary, now)
    except BlockingIOError:
        log.error("another FAM run is in progress in %s", paths.fam)
        return EXIT_BUSY
    except KeyboardInterrupt:
        log.error("interrupted")
        return EXIT_FAILED
    finally:
        prune_run_logs(paths.logs, max(settings.keep_runs * 10, 30))

    if not result.rows:
        return EXIT_OK if result.skipped and not result.failed else EXIT_FAILED
    log.info("summary page: %s", result.summary_html)
    return EXIT_PARTIAL if result.failed else EXIT_OK
