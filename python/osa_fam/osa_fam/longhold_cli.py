# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""Command line of osa_fam_long_holds.py (the shared plan engine's command line with the FAM settings)."""

from __future__ import annotations

import dataclasses
import json
import sys

from . import __version__
from .longhold import FamModel, FamSettings

ABOUT = ('OSA FAM long holds: the best 10 stocks to buy and hold for months or years, with an accumulation zone, '
         'average-down levels, sell points with dates, a weekly-close stop and sell warnings, followed hour by hour; '
         'plus the same for every watch list under profiles/<user>, kept under that profile. Writes the company '
         'fundamentals report of every stock it shows.')


def add_options(p, settings) -> None:
    """The FAM fundamentals options of osa_prod's osa_fam_hold (cpp/osa_hold/osa_fam_hold.cpp), same names."""
    p.add_argument('--no-fund-fetch', action='store_true',
                   help='The fundamentals cache only: a stock without fresh cached fundamentals is not analyzed')
    p.add_argument('--fund-max-age-hours', type=float, default=None, metavar='HOURS',
                   help='Cached company fundamentals this old are reused (default: params, built in '
                        f'{settings.fund_max_age_hours:g})')
    p.add_argument('--no-reports', action='store_true', help='No company report pages after the run')
    p.add_argument('--fetch-funds-only', action='store_true',
                   help='Read the given tickers\' company fundamentals into the cache, print {"failed": {...}} '
                        'and exit (no plan run)')
    # 11/21/2026: the three osa_fam analyzer options of osa_fam_hold (cpp/osa_hold/osa_fam_hold.cpp:156-158)
    p.add_argument('--min-coverage', type=float, default=None, metavar='X',
                   help=f'Share of the score that needs data for a rating (default: {settings.min_coverage:g})')
    p.add_argument('--include-etfs', action='store_true', help='ETFs and funds analyzed too (skipped by default)')
    p.add_argument('--no-split-calendar', action='store_true',
                   help='No Nasdaq split calendar read (the toxic asset check goes without it)')


def apply_options(model: FamModel, args) -> None:
    if args.fund_max_age_hours is not None:
        model.s = dataclasses.replace(model.s, fund_max_age_hours=args.fund_max_age_hours)
    if args.min_coverage is not None:
        model.s = dataclasses.replace(model.s, min_coverage=args.min_coverage)
    if args.no_split_calendar:
        model.s = dataclasses.replace(model.s, split_calendar=False)
    model.include_etfs = args.include_etfs
    model.no_fund_fetch = args.no_fund_fetch
    model.write_reports = not args.no_reports


def early(model: FamModel, root, args, now, provider, out=None):
    """--fetch-funds-only TICKER ...: the tickers' fundamentals into the cache (every one read again, as osa_prod's
    does), {"failed": {ticker: why}} on stdout, exit 0; no lock, no plan run."""
    if not args.fetch_funds_only:
        return None
    from osa_hold.cli import default_provider
    from osa_hold.profiles import normalize_ticker
    model.root = root
    if provider is None:
        provider = default_provider(model.key, args)
    failed = model.fetch_funds(provider, now, [normalize_ticker(t) for t in args.tickers])
    (out or sys.stdout).write(json.dumps({'failed': failed}) + '\n')
    return 0


def main(argv=None, provider=None, now=None) -> int:
    from osa_hold.cli import main as hold_main
    return hold_main(FamModel, FamSettings, 'osa_fam_long_holds.py', ABOUT, f'OSA FAM long holds {__version__}',
                     argv, provider, now, log_name='osa_fam_longhold', add_options=add_options,
                     apply_options=apply_options, early=early)
