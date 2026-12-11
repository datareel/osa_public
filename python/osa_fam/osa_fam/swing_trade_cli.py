# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""Command line of osa_fam_swing_trade.py: the original OSA swing trade analysis (legacy.py) of any ticker."""

from __future__ import annotations

import argparse
import datetime
import sys
from pathlib import Path

from . import __version__
from .config import FILE_STAMP_FORMAT, normalize_ticker, ticker_dir_name
from .storage import atomic_write_text

EXIT_OK, EXIT_FAILED, EXIT_PARTIAL, EXIT_USAGE = 0, 1, 2, 64


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog='osa_fam_swing_trade.py',
        description="The original OSA swing trade analysis (12 categories of up to 5 points, 60 in all: employees, "
                    "float, short interest, forward P/E, ROE, EBITDA, enterprise value, volume and the price against "
                    "the analyst targets and the 52 week range), printed for each ticker. It is not part of the FAM "
                    "web pages; the FAM long holds and the FAM score replace it there.",
        epilog="Not financial advice. Exit status: 0 all tickers done, 2 some failed, 1 all failed, 64 bad arguments.")
    p.add_argument('tickers', nargs='+', help='Ticker symbols, for example AAPL MSFT NVDA')
    p.add_argument('-o', '--output-dir', type=Path, default=None,
                   help='Also write <TICKER>_swing_trade_analysis_<stamp>.txt into this folder')
    p.add_argument('-q', '--quiet', action='store_true', help='Print only the score line of each ticker')
    p.add_argument('--retries', type=int, default=3, help='Retries per download (default: 3)')
    p.add_argument('--request-delay', type=float, default=2.0, metavar='SECONDS',
                   help='Seconds between data downloads (default: 2)')
    p.add_argument('--version', action='version', version=f'%(prog)s {__version__}')
    return p


def main(argv=None, provider=None, now=None, out=None) -> int:
    out = out or sys.stdout
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
        tickers = list(dict.fromkeys(normalize_ticker(t) for t in args.tickers))
    except SystemExit as stop:
        return EXIT_USAGE if stop.code else EXIT_OK
    except ValueError as error:
        parser.print_usage(sys.stderr)
        print(f"error: {error}", file=sys.stderr)
        return EXIT_USAGE
    from .legacy import swing_trade_analysis
    if provider is None:
        from .marketdata import YahooProvider
        provider = YahooProvider(retries=args.retries, request_delay=args.request_delay)
    now = now or datetime.datetime.now()
    done, failed = 0, 0
    for symbol in tickers:
        try:
            info = provider.ticker(symbol).info or {}
            if not info:
                raise ValueError('no company profile returned')
        except Exception as error:
            print(f"{symbol}: no data ({type(error).__name__}: {error})", file=sys.stderr)
            failed += 1
            continue
        result = swing_trade_analysis(symbol, info, now)
        if args.quiet:
            out.write(f"{symbol}: {result['Legacy_Score']}/{result['Legacy_Max']} ({result['Legacy_Percent']}%)\n")
        else:
            out.write(result['text'] + '\n')
        if args.output_dir:
            folder = args.output_dir.expanduser()
            folder.mkdir(parents=True, exist_ok=True)
            atomic_write_text(folder / f"{ticker_dir_name(symbol)}_swing_trade_analysis_"
                                       f"{now.strftime(FILE_STAMP_FORMAT)}.txt", result['text'])
        done += 1
    if not done:
        return EXIT_FAILED
    return EXIT_PARTIAL if failed else EXIT_OK
