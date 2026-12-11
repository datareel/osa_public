# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The command line of osa_tam_swing_trades.py and osa_fam_long_holds.py (one parser, the model's own settings)."""

from __future__ import annotations

import argparse
import dataclasses
import logging
import os
import sys
from pathlib import Path

EXIT_OK, EXIT_FAILED, EXIT_PARTIAL, EXIT_BUSY, EXIT_USAGE = 0, 1, 2, 3, 64


def default_data_dir() -> Path:
    """$OSA_DATA (or $OSAdata from bash/env/set_vars.sh) when set, else ~/osa_data."""
    return Path(os.environ.get('OSA_DATA') or os.environ.get('OSAdata') or '~/osa_data').expanduser()


def build_parser(prog: str, about: str, settings, version: str, add_options=None) -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog=prog, description=about,
                                epilog='Not financial advice. Exit status: 0 done, 2 done but some stocks failed, '
                                       '1 nothing analyzed, 3 another run is in progress, 64 bad arguments.')
    p.add_argument('tickers', nargs='*', help='Tickers added to the pool, e.g. AAPL MSFT')
    # --top, --min-score, --pool and --keep-runs default to the core's params.json (osa_hold/params.py), whose
    # built-in values are these
    p.add_argument('--top', type=int, default=None, help=f'Stocks on the list (default: params, built in {settings.top})')
    p.add_argument('--min-score', type=float, default=None,
                   help=f'Score a stock needs for a plan (default: params, built in {settings.min_score:g})')
    p.add_argument('--pool', type=int, default=None,
                   help='Stocks considered, most traded (TAM) or largest (FAM) first (default: params, built in '
                        f'{settings.pool})')
    p.add_argument('--pool-source', default='auto', choices=['auto', 'tables', 'elite', 'nasdaq', 'seed'],
                   help='Where the stock pool comes from (default auto: the saved screener tables, the screener '
                        'subscription, the Nasdaq screener, then the seed list)')
    p.add_argument('--follow', action='store_true',
                   help='Only move the active plans on the latest hourly bars and write the pages again (the '
                        'scores and the top 10 stay those of the last full run)')
    p.add_argument('--no-watchlists', action='store_true', help='Skip the watch lists of the profiles')
    p.add_argument('--user', help='Only this profile\'s watch lists (default: every profile)')
    p.add_argument('--watchlists-only', action='store_true',
                   help='Only the watch lists (the top 10 page and plan book are left as they are)')
    p.add_argument('--request-delay', type=float, default=2.0, metavar='SECONDS',
                   help='Seconds between data downloads (default 2)')
    p.add_argument('--keep-runs', type=int, default=None,
                   help=f'Archived runs kept (default: params, built in {settings.keep_runs})')
    p.add_argument('--data-dir', type=Path, help='Data folder (default $OSA_DATA, $OSAdata or ~/osa_data)')
    p.add_argument('--log-level', default='INFO', choices=['DEBUG', 'INFO', 'WARNING', 'ERROR'])
    p.add_argument('--version', action='version', version=version)
    # osa_prod's test hooks and the dev cores' bars (osa_prod osa_tam_swing.cpp / osa_fam_hold.cpp)
    p.add_argument('--now', metavar='ISO', help='The clock (a test hook), e.g. 2026-11-20T17:00:00-05:00')
    p.add_argument('--bars-file', type=Path, metavar='FILE',
                   help='Canned bars {"1d": {sym: [[YYYY-MM-DD, o, h, l, c, v]]}, "60m": {sym: [[UTC s, ...]]}} '
                        'instead of Yahoo (osa_hold/bars.py)')
    p.add_argument('--bars-fallback', action='store_true', help="The bars file's missing symbols from Yahoo")
    p.add_argument('--record-bars', type=Path, metavar='FILE', help='Keep the bars read in FILE (for the dev cores)')
    p.add_argument('--core', default='main',
                   help='The core: main only here; a dev core runs through the wrappers\' --core '
                        '(automate/run_osa_tam_model.sh, run_osa_fam_model.sh, osa_hold_core.sh), which swap the data root')
    if add_options is not None:         # the model's own options (osa_fam/longhold_cli.py: the FAM fundamentals)
        add_options(p, settings)
    return p


def default_provider(key: str, args):
    """The plan bars from yfinance (or the bars file), the per-ticker reads (the FAM company fundamentals) through the
    ticker reader: yfinance in this process (get_market_data/ticker_reader.py; osa_prod's C++ osa_ticker_reader only
    for a parity run, OSA_YAHOO_SOURCE=cpp)."""
    from .marketdata import YahooProvider       # first: it puts python/ on sys.path
    from .bars import CannedBars, SplitProvider
    from get_market_data.ticker_reader import make_provider

    def yahoo():
        return YahooProvider(request_delay=args.request_delay)
    if args.bars_file:
        bars = CannedBars(args.bars_file, make_live=yahoo, fallback=args.bars_fallback)
    else:
        bars = yahoo()
    tickers = make_provider(request_delay=args.request_delay, env_prefix=f'OSA_{key.upper()}',
                            info_op='profile' if key == 'fam' else 'info')
    return SplitProvider(bars, tickers)


def main(model_cls, settings_cls, prog: str, about: str, version: str, argv=None, provider=None, now=None,
         log_name: str = 'osa_hold', add_options=None, apply_options=None, early=None) -> int:
    """add_options(parser, settings) adds a model's own options; apply_options(model, args) sets them on the model
    after the params and the common options; early(model, root, args, now, provider) runs after the log is set up
    and, when it returns an exit code, ends the command there (no plan run, no lock: osa_prod's --fetch-funds-only)."""
    import pandas as pd
    from .market_days import MARKET_TZ
    from .logsetup import prune_run_logs, setup_logging
    from .profiles import normalize_ticker
    from .params import Params
    from .run import FILE_STAMP_FORMAT, Runner
    from .storage import run_lock
    d = settings_cls()
    parser = build_parser(prog, about, d, version, add_options)
    try:
        args = parser.parse_args(argv)
    except SystemExit as stop:   # argparse exits 2 on bad options; 2 means "some stocks failed" here
        return EXIT_USAGE if stop.code else EXIT_OK
    try:
        tickers = [normalize_ticker(t) for t in args.tickers]
        if any(v is not None and v < 1 for v in (args.top, args.pool, args.keep_runs)):
            raise ValueError('--top, --pool and --keep-runs must be 1 or more')
        if args.core != 'main':
            raise ValueError('this command runs the main core only (dev cores: the wrappers\' --core)')
        if args.bars_fallback and not args.bars_file:
            raise ValueError('--bars-fallback needs --bars-file')
        if args.now is not None and now is None:
            try:
                now = pd.Timestamp(args.now)
            except ValueError:
                raise ValueError(f"--now: not a time: {args.now}") from None
        if args.request_delay < 0:
            raise ValueError('--request-delay cannot be negative')
        if args.follow and args.watchlists_only:
            raise ValueError('--follow and --watchlists-only do not go together')
    except ValueError as error:
        parser.print_usage(sys.stderr)
        print(f"error: {error}", file=sys.stderr)
        return EXIT_USAGE
    root = args.data_dir.expanduser() if args.data_dir else default_data_dir()
    model = model_cls(d)
    # the core's live params (osa_hold/params.py), read at every run start, then the command line's options over them
    prm = Params.load(model.param_defaults, Params.default_path(root, model.key, 'main'))
    model.use_params(prm)
    over = {k: v for k, v in (('top', args.top), ('min_score', args.min_score), ('pool', args.pool),
                              ('keep_runs', args.keep_runs)) if v is not None}
    model.s = dataclasses.replace(model.s, pool_source=args.pool_source, **over)
    model.top, model.keep_runs = model.s.top, model.s.keep_runs
    if apply_options is not None:
        apply_options(model, args)
    settings = model.s

    now = pd.Timestamp(now) if now is not None else pd.Timestamp.now(tz=MARKET_TZ)
    now = now.tz_localize(MARKET_TZ) if now.tzinfo is None else now.tz_convert(MARKET_TZ)
    run_log = setup_logging(root / 'logs', now.strftime(FILE_STAMP_FORMAT), args.log_level, name=log_name)
    log = logging.getLogger(log_name)
    log.info("%s %s, log %s", model.product, version.split()[-1], run_log)
    if early is not None:
        code = early(model, root, args, now, provider)
        if code is not None:
            return code
    log.log(logging.WARNING if prm.error else logging.INFO, "%s", prm.describe())

    try:
        with run_lock(root / 'screeners' / model.key, f'osa_{model.key}_plans'):
            if provider is None:
                provider = default_provider(model.key, args)
            recorder = None
            if args.record_bars:
                from .bars import RecordingBars
                provider = recorder = RecordingBars(provider)
            runner = Runner(model, root, provider, now)
            if args.follow:
                result = runner.follow_run(not args.no_watchlists, args.user)
            elif args.watchlists_only:
                result = runner.watchlists_only(args.user)
            else:
                result = runner.run(tickers, not args.no_watchlists, args.user)
            if recorder is not None:
                try:
                    recorder.save(args.record_bars)
                except (OSError, ValueError) as error:
                    log.warning("bars not kept for the dev cores: %s", error)
    except BlockingIOError:
        log.error("another %s plan run is in progress in %s", model.product, root)
        return EXIT_BUSY
    except KeyboardInterrupt:
        log.error("interrupted")
        return EXIT_FAILED
    finally:
        prune_run_logs(root / 'logs', max(model.s.keep_runs * 10, 30), name=log_name)

    if not result.rows:
        log.error("no stock could be analyzed")
        return EXIT_FAILED
    if result.page:
        log.info("page: %s", result.page)
    for wl, page in result.watchlists:
        log.info("watch list %s/%s: %s", wl.user, wl.stem, page)
    return EXIT_PARTIAL if result.failed else EXIT_OK
