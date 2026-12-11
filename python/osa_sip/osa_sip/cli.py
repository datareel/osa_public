# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""Command line interface of OSA SIP."""

from __future__ import annotations

import argparse
import dataclasses
import datetime
import json
import logging
import os
import sys
from pathlib import Path

from . import __version__, datacache
from .config import FINVIZ_TABLES, FILE_STAMP_FORMAT, YAHOO_SCREENS, Paths, Settings, default_data_dir, \
    normalize_ticker
from .cores import registry
from .logsetup import prune_run_logs, setup_logging
from .storage import run_lock

EXIT_OK, EXIT_FAILED, EXIT_PARTIAL, EXIT_BUSY, EXIT_USAGE = 0, 1, 2, 3, 64
# finished, nothing scored, nothing published: the SIP manager's slot is done (no 2 minute retries), not an ok run
# (PROD osa_sip_driver EXIT_NO_SCORE; osa_sip_run --stage html exits 4 then)
EXIT_NO_SCORE = 5
EXIT_CANCELLED = 130        # stopped on request (osa_sip/cancel.py) before anything was written


def build_parser() -> argparse.ArgumentParser:
    d = Settings()
    p = argparse.ArgumentParser(
        prog='osa_sip_analyzer.py',
        description="Find the top stocks in play: screen US stocks (Finviz overview, technical, performance and "
                    "ownership tables, or Yahoo's most active, gainers and losers lists) and score the most active "
                    "on relative volume, move, gap, range, news and fresh Parabolic SAR, MACD, ADX and breakout "
                    "signals. Writes the top 10 long and short lists, a report and a watch list under "
                    "~/osa_data/screeners/sip.",
        epilog="Not financial advice. Exit status: 0 done, 2 some tickers failed, 1 nothing analyzed, "
               "3 another run is in progress, 64 bad arguments.")
    p.add_argument('tickers', nargs='*', help='Tickers to analyze as well as the screened ones')
    p.add_argument('-f', '--tickers-file', type=Path, action='append', default=[],
                   help='File with ticker symbols, for example a watch list (# starts a comment); may be repeated')
    p.add_argument('--data-dir', type=Path, default=None, help='Data directory (default: $OSA_DATA or ~/osa_data)')
    p.add_argument('--snapshot', default=None, metavar='DIR|latest',
                   help="Run on an input snapshot (a shadow run: no screens, no market data calls): a snapshot "
                        "folder, or 'latest' for the production core's newest one")
    p.add_argument('--print-settings', action='store_true',
                   help='Print the settings record a run would use now (these options + the records: model params, '
                        'the ETF rule, employees, crowdfunding, the premium list, the market regime) as JSON and exit '
                        '(no run, no lock, nothing written; osa_prod: osa_sip_driver --print-settings)')
    p.add_argument('--core', default=None,
                   help="SIP core to run (default: $OSA_CORE, else the production core on today's paths); a dev core "
                        "writes under cores/<name> and its core.json sip_settings come before these options")
    g = p.add_argument_group('validation and confidence (instead of a new screen)')
    g.add_argument('--validate', nargs='?', const='last', metavar='YYYY-MM-DD',
                   help='Backtest the day trade list for a past trading day (default: the most recent weekday) and '
                        'record the results, then exit')
    g.add_argument('--confidence', action='store_true',
                   help='Rebuild the confidence model from the learning database and exit')
    g.add_argument('--session-scores', nargs='?', const='today', metavar='YYYY-MM-DD',
                   help='Score the pre-market, day and after-hours lists of today (and finish the last few days), '
                        'or of the given day, for the confidence page, then exit')
    g.add_argument('--shares', type=int, default=None, help='Shares per trade in the validation (default: 1000)')
    g.add_argument('--trader-replay', choices=['paper', 'live', 'off'], default='paper',
                   help="The validation's trader replay: the settings it runs with, or off (default: paper)")
    g.add_argument('--replay-from', metavar='HH:MM', default=None,
                   help='The trader replay starts at this cycle (US Eastern), e.g. the time the kill switch was '
                        'cleared that day (default: 04:00, the whole day)')
    g.add_argument('--confidence-lookback', type=int, default=0,
                   help='Days of results the confidence model uses, 0 for all (default: all)')
    g.add_argument('--record', metavar='DIR', default=None,
                   help='Validation: also write the bars it fetched to DIR (parity with the C++ validation)')
    g.add_argument('--inputs', metavar='DIR', default=None,
                   help='Validation: read the bars from a --record folder instead of fetching them')
    g.add_argument('--now-for-tests', metavar='ISO', default=None, help=argparse.SUPPRESS)
    g = p.add_argument_group('candidate list')
    g.add_argument('--source', choices=['auto', 'finviz', 'nasdaq', 'yahoo', 'seed', 'none'], default=d.source,
                   help='auto: Finviz, then Nasdaq, then Yahoo; nasdaq: free Nasdaq screener; seed: a fixed '
                        'watch-list file; none: only the given tickers (default: auto)')
    g.add_argument('--seed-file', default=d.seed_file, metavar='FILE',
                   help='Seed watch-list file for --source seed (default: watchlists/sip_seed.txt)')
    g.add_argument('--finviz-tables', default=','.join(d.finviz_tables),
                   help=f"Finviz tables joined by ticker (default: {','.join(FINVIZ_TABLES)})")
    g.add_argument('--finviz-avg-volume', default=d.finviz_avg_volume,
                   help=f'Finviz average volume filter, for example "Over 1M" (default: {d.finviz_avg_volume})')
    g.add_argument('--finviz-max-age', type=float, default=d.finviz_max_age,
                   help=f'Hours a downloaded Finviz table is reused (default: {d.finviz_max_age:g})')
    g.add_argument('--finviz-script', default=d.finviz_script,
                   help='Finviz download script (default: python/get_market_data/finvizfinance/'
                        'get_finvizfinance_stock_table.py of this repository)')
    g.add_argument('--finviz-sleep', type=float, default=d.finviz_sleep,
                   help=f'Seconds between Finviz requests, one per table and exchange (default: {d.finviz_sleep:g})')
    g.add_argument('--finviz-retries', type=int, default=d.finviz_retries,
                   help=f'Retries of a blocked or failed Finviz request (default: {d.finviz_retries})')
    g.add_argument('--finviz-retry-wait', type=float, default=d.finviz_retry_wait,
                   help=f'Seconds before the first Finviz retry, doubled each time (default: {d.finviz_retry_wait:g})')
    g.add_argument('--finviz-timeout', type=float, default=d.finviz_timeout,
                   help=f'Seconds the whole Finviz download may take (default: {d.finviz_timeout:g})')
    g.add_argument('--yahoo-screens', default=','.join(d.yahoo_screens),
                   help=f"Yahoo lists used without Finviz (default: {','.join(YAHOO_SCREENS)})")
    g.add_argument('--min-price', type=float, default=d.min_price, help=f'Lowest price (default: {d.min_price:g})')
    g.add_argument('--max-price', type=float, default=d.max_price, help='Highest price, 0 for none (default: 0)')
    g.add_argument('--min-avg-volume', type=float, default=d.min_avg_volume,
                   help=f'Lowest average daily volume (default: {d.min_avg_volume:,.0f})')
    g.add_argument('--include-etfs', action='store_true', help='Keep ETFs in the candidate list')
    g.add_argument('--no-movers', dest='movers_screen', action='store_false', default=d.movers_screen,
                   help='Turn off the movers screen (the second Finviz pass for today\'s gappers)')
    g.add_argument('--movers-avg-volume', default=d.movers_avg_volume,
                   help=f'Finviz average-volume floor for the movers pass (default: {d.movers_avg_volume})')
    g.add_argument('--movers-min-rel-volume', type=float, default=d.movers_min_rel_volume,
                   help=f'Keep movers trading at least this x their average today (default: {d.movers_min_rel_volume:g})')
    g.add_argument('--movers-min-price', type=float, default=d.movers_min_price,
                   help=f'Price floor for the movers pass (default: {d.movers_min_price:g})')
    g.add_argument('--movers-top', type=int, default=d.movers_top,
                   help=f'Gainers on each dedicated pre/intraday/post list (default: {d.movers_top})')
    g.add_argument('--movers-min-change', type=float, default=d.movers_min_change,
                   help=f'A stock must be up at least this fraction to make a gainers list '
                        f'(default: {d.movers_min_change:g})')
    g.add_argument('--no-gainers', dest='gainers_screen', action='store_false', default=d.gainers_screen,
                   help='Turn off the gainers screen (the dedicated Finviz pass for the session\'s gainers; '
                        'the lists then rank the main universe by change instead)')
    g.add_argument('--gainers-avg-volume', default=d.gainers_avg_volume,
                   help=f'Average-volume floor for the gainers screen (default: {d.gainers_avg_volume})')
    g.add_argument('--gainers-min-price', type=float, default=d.gainers_min_price,
                   help=f'Price floor for the gainers screen (default: {d.gainers_min_price:g})')
    g.add_argument('--finviz-countries', choices=('auto', 'usa', 'all'), default=d.finviz_countries,
                   help='Finviz Elite exports: auto = all companies on NASDAQ/NYSE/AMEX (the free scrape stays US '
                        f'only), usa = US companies only (geo_usa), all (default: {d.finviz_countries})')
    g.add_argument('--alpaca-gainers', action=argparse.BooleanOptionalAction, default=d.alpaca_gainers,
                   help='Also scan every US-listed stock from Alpaca SIP snapshots for gainers (foreign and '
                        'sub-$1 included), merged with the Finviz gainers (default: off)')
    g.add_argument('--alpaca-gainers-min-price', type=float, default=d.alpaca_gainers_min_price,
                   help=f'Price floor of the Alpaca gainers (default: {d.alpaca_gainers_min_price:g})')
    g.add_argument('--alpaca-gainers-min-dollar-volume', type=float, default=d.alpaca_gainers_min_dollar_volume,
                   help=f'Session $ volume an Alpaca gainer needs (default: {d.alpaca_gainers_min_dollar_volume:g})')
    g.add_argument('--alpaca-gainers-max-spread-pct', type=float, default=d.alpaca_gainers_max_spread_pct,
                   help=f'Widest quote spread, %% of the mid (default: {d.alpaca_gainers_max_spread_pct:g})')
    g.add_argument('--candidates', type=int, default=d.candidates,
                   help=f'Most active pre-screened stocks that get the full analysis (default: {d.candidates})')
    g = p.add_argument_group('scoring')
    g.add_argument('--fresh-bars', type=int, default=d.fresh_bars,
                   help=f'A SAR flip or MACD cross this many days old or newer is fresh (default: {d.fresh_bars})')
    g.add_argument('--news-days', type=int, default=d.news_days, help=f'Days of news counted (default: {d.news_days})')
    g.add_argument('--min-score', type=float, default=d.min_score,
                   help=f'SIP score needed for LONG WATCH / SHORT WATCH (default: {d.min_score:g})')
    g.add_argument('--list-min-score', type=float, default=d.list_min_score,
                   help=f'SIP score needed to be in a top list at all (default: {d.list_min_score:g})')
    g.add_argument('--top', type=int, default=d.top, help=f'Stocks in each top list (default: {d.top})')
    g = p.add_argument_group('day trade top list')
    g.add_argument('--show-swing-lists', action='store_true',
                   help='Also show the top-10 long and short swing lists (SIP is day-trade-first; off by default)')
    g.add_argument('--daytrade-top', type=int, default=d.daytrade_top,
                   help=f'Stocks in the day trade list (default: {d.daytrade_top})')
    g.add_argument('--daytrade-candidates', type=int, default=d.daytrade_candidates,
                   help='Best stocks that get 5 minute pre-market / after hours bars, one download each '
                        f'(default: {d.daytrade_candidates})')
    g.add_argument('--daytrade-mover-bars', type=int, default=d.daytrade_mover_bars,
                   help='Most-active movers that ALSO get bars, so pre-market gappers can earn a top-10 '
                        f'spot (default: {d.daytrade_mover_bars})')
    g.add_argument('--daytrade-gainers', type=int, default=d.daytrade_gainers,
                   help='Biggest session gainers from the gainers screen that are analyzed and get bars, so '
                        f'pre-market / after-hours runners can make the list (default: {d.daytrade_gainers})')
    g.add_argument('--daytrade-gainer-slots', type=int, default=d.daytrade_gainer_slots,
                   help='Spots on the day trade list held for the biggest pre-market / after-hours gainers '
                        f'when they do not score their way in; 0 = none (default: {d.daytrade_gainer_slots})')
    g.add_argument('--session-gainer-slots', type=int, default=d.session_gainer_slots,
                   help='Spots on the pre-market / after-hours session lists held for that session\'s biggest '
                        'gainers by session move; 0 = none, -1 = the same as --daytrade-gainer-slots '
                        f'(default: {d.session_gainer_slots})')
    g.add_argument('--session-gainer-min-move', type=float, default=d.session_gainer_min_move,
                   help='Session move a gainers screen stock needs for a session list gainer spot, 0.20 = 20%% '
                        f'(default: {d.session_gainer_min_move:g})')
    g.add_argument('--no-tech-gate', dest='tech_gate', action='store_false', default=d.tech_gate,
                   help='List picks without the technical confirmation gate (testing only; techcheck.py)')
    g.add_argument('--profile-source', choices=['yahoo', 'finviz'], default=d.profile_source,
                   help='profile fields (company, float, short, earnings time) from Yahoo (default) or Finviz Elite')
    g.add_argument('--no-news-hot', dest='news_hot', action='store_false', default=d.news_hot,
                   help='Ignore the news hot list (no news hot picks, no blocking of stocks with bad news)')
    g.add_argument('--daytrade-news-slots', type=int, default=d.daytrade_news_slots,
                   help='Spots on the day trade and session lists held for news hot picks (explode / up_lot news '
                        f'with a plan); 0 = none (default: {d.daytrade_news_slots})')
    g.add_argument('--daytrade-min-score', type=float, default=d.daytrade_min_score,
                   help=f'Day trade score needed to be listed (default: {d.daytrade_min_score:g}). Toxicity flags '
                        '(offering / dilution news, Collapse_Risk, the Toxicity score) never lower a score or keep a '
                        'stock off a list: the params file\'s sip.toxicity_scoring is "info" (notes only, the default); '
                        '"penalty" takes the old dt_dilution_penalty off the score again')
    g.add_argument('--no-session-lists', dest='session_lists', action='store_false', default=d.session_lists,
                   help='Do not write the pre-market / after-hours session lists (sip_daytrade_top10_pre / _post)')
    g.add_argument('--session-min-score', type=float, default=d.session_min_score,
                   help=f'Session score needed on a pre-market / after-hours list (default: {d.session_min_score:g})')
    g.add_argument('--short-top', type=int, default=d.short_top,
                   help='Stocks on the short day trade list (sip_daytrade_short_top10*.csv); 0 writes none (default)')
    g.add_argument('--short-min-score', type=float, default=d.short_min_score,
                   help=f'Short score needed on the short list (default: {d.short_min_score:g})')
    g.add_argument('--daytrade-lookback', type=int, default=d.daytrade_lookback,
                   help=f'Days of run-ups and dips the levels come from (default: {d.daytrade_lookback})')
    g.add_argument('--no-intraday', action='store_true',
                   help='Skip the pre-market / after hours bars (the list then uses the last close)')
    g.add_argument('--chase-mode', default=d.chase_mode, choices=['halfway', 'target1', 'atr'],
                   help="When buying counts as chasing an extended move: halfway (to Target 1), target1, "
                        f"or atr (one ATR above the entry) (default: {d.chase_mode})")
    g.add_argument('--no-intraday-timing', action='store_true',
                   help='Skip the intraday entry/peak/bounce timing and trend-cycle analysis')
    g.add_argument('--no-charts', action='store_true', help='Skip the day trade intraday and summary charts')
    g.add_argument('--bars-source', default=d.bars_source, choices=['yahoo', 'auto', 'finviz'],
                   help="Intraday bars: yahoo (yfinance only), auto (yfinance with the Finviz 5-min poll as a "
                        f"hot backup), or finviz (Finviz polls only, extrapolated) (default: {d.bars_source})")
    g = p.add_argument_group('production')
    g.add_argument('--retries', type=int, default=d.retries, help=f'Retries per download (default: {d.retries})')
    g.add_argument('--retry-wait', type=float, default=d.retry_wait,
                   help=f'Seconds before the first retry, doubled each time (default: {d.retry_wait:g})')
    g.add_argument('--request-delay', type=float, default=d.request_delay, metavar='SECONDS',
                   help=f'Seconds between data downloads (default: {d.request_delay:g})')
    g.add_argument('--no-batch-downloads', action='store_true',
                   help='Download each stock\'s bars on its own (the old way) instead of in bulk')
    g.add_argument('--download-workers', type=int, default=d.download_workers, metavar='N',
                   help=f'Single downloads in flight at once, still --request-delay apart (default: {d.download_workers})')
    g.add_argument('--keep-runs', type=int, default=d.keep_runs,
                   help=f'Runs of archived files kept (default: {d.keep_runs})')
    g.add_argument('--log-level', default='INFO', choices=['DEBUG', 'INFO', 'WARNING', 'ERROR'],
                   help='Console log level; the log files always get DEBUG (default: INFO)')
    p.add_argument('--version', action='version', version=f'%(prog)s {__version__}')
    return p


def read_tickers(args) -> list[str]:
    words = list(args.tickers)
    for path in args.tickers_file:
        for line in path.read_text(encoding='utf-8').splitlines():
            words.extend(line.split('#', 1)[0].replace(',', ' ').split())
    return list(dict.fromkeys(normalize_ticker(w) for w in words))


def _names(text: str) -> tuple:
    return tuple(n.strip().lower() for n in text.split(',') if n.strip())


def settings_from(args) -> Settings:
    return Settings(source=args.source, finviz_tables=_names(args.finviz_tables),
                    finviz_avg_volume=args.finviz_avg_volume, finviz_max_age=args.finviz_max_age,
                    finviz_script=args.finviz_script, finviz_sleep=args.finviz_sleep,
                    finviz_retries=args.finviz_retries, finviz_retry_wait=args.finviz_retry_wait,
                    finviz_timeout=args.finviz_timeout,
                    # the token from the environment only (osa_keys.sh finviz), never an argv
                    finviz_auth=os.environ.get('FINVIZ_AUTH_TOKEN', ''),
                    seed_file=args.seed_file,
                    yahoo_screens=_names(args.yahoo_screens), include_etfs=args.include_etfs,
                    min_price=args.min_price, max_price=args.max_price, min_avg_volume=args.min_avg_volume,
                    movers_screen=args.movers_screen, movers_avg_volume=args.movers_avg_volume,
                    movers_min_rel_volume=args.movers_min_rel_volume, movers_min_price=args.movers_min_price,
                    movers_top=args.movers_top, movers_min_change=args.movers_min_change,
                    gainers_screen=args.gainers_screen, gainers_avg_volume=args.gainers_avg_volume,
                    gainers_min_price=args.gainers_min_price, alpaca_gainers=args.alpaca_gainers,
                    finviz_countries=args.finviz_countries,
                    alpaca_gainers_min_price=args.alpaca_gainers_min_price,
                    alpaca_gainers_min_dollar_volume=args.alpaca_gainers_min_dollar_volume,
                    alpaca_gainers_max_spread_pct=args.alpaca_gainers_max_spread_pct,
                    candidates=args.candidates, fresh_bars=args.fresh_bars, news_days=args.news_days,
                    min_score=args.min_score, list_min_score=args.list_min_score, top=args.top,
                    show_swing_lists=args.show_swing_lists,
                    daytrade_top=args.daytrade_top, daytrade_candidates=args.daytrade_candidates,
                    daytrade_mover_bars=args.daytrade_mover_bars, daytrade_gainers=args.daytrade_gainers,
                    daytrade_gainer_slots=args.daytrade_gainer_slots, session_gainer_slots=args.session_gainer_slots,
                    session_gainer_min_move=args.session_gainer_min_move,
                    news_hot=args.news_hot, profile_source=args.profile_source, daytrade_news_slots=args.daytrade_news_slots, tech_gate=args.tech_gate,
                    daytrade_min_score=args.daytrade_min_score, daytrade_lookback=args.daytrade_lookback,
                    session_lists=args.session_lists, session_min_score=args.session_min_score,
                    short_top=args.short_top, short_min_score=args.short_min_score,
                    intraday=not args.no_intraday, chase_mode=args.chase_mode,
                    intraday_timing=not args.no_intraday_timing, charts=not args.no_charts,
                    bars_source=args.bars_source,
                    retries=args.retries, retry_wait=args.retry_wait,
                    request_delay=args.request_delay, keep_runs=args.keep_runs,
                    batch_downloads=not args.no_batch_downloads, download_workers=max(1, args.download_workers))


def _last_weekday(now: datetime.datetime) -> datetime.date:
    import pandas as pd
    return (pd.Timestamp(now).normalize() - pd.offsets.BDay(1)).date()


def _run_tools(args, paths, now, provider) -> int:
    """The --validate and --confidence modes (no screen, no network beyond the backtest)."""
    run_log = setup_logging(paths.logs, now.strftime(FILE_STAMP_FORMAT), args.log_level)
    log = logging.getLogger('osa_sip')
    log.info("OSA SIP %s (tools), log %s", __version__, run_log)
    shares = args.shares if args.shares else Settings().shares
    if args.shares is not None and args.shares < 1:
        print("error: --shares must be 1 or more", file=sys.stderr)
        return EXIT_USAGE
    from .pipeline import run_confidence, run_validation
    rc = EXIT_OK
    if args.validate is not None:
        import datetime as _dt
        if args.validate == 'last':
            day = _last_weekday(now)
        else:
            try:
                day = _dt.date.fromisoformat(args.validate)
            except ValueError:
                print("error: --validate needs a date as YYYY-MM-DD", file=sys.stderr)
                return EXIT_USAGE
        active_from = None
        if args.replay_from:
            try:
                active_from = _dt.datetime.strptime(args.replay_from, '%H:%M').time()
            except ValueError:
                print("error: --replay-from needs a time as HH:MM", file=sys.stderr)
                return EXIT_USAGE
        trader_mode = None if args.trader_replay == 'off' else args.trader_replay
        # the C++ validation only with OSA_SIP_VALIDATE=cpp (validate_cpp.py: a parity hook, osa_prod's binary); None = Python
        from . import validate_cpp
        cpp_rc = validate_cpp.dispatch(paths, day, shares, now, trader_mode, active_from, args.confidence_lookback,
                                       args.request_delay, args.record, args.inputs) if provider is None else None
        if cpp_rc is not None:
            if cpp_rc == EXIT_CANCELLED:
                return EXIT_CANCELLED
            rc = cpp_rc
            log.info("validated %s by osa_prod's C++ (OSA_SIP_VALIDATE=cpp parity hook), confidence refreshed", day)
        else:
            if provider is None:
                provider = validate_cpp.provider_for(args.request_delay, args.record, args.inputs)
            result = run_validation(paths, provider, day, shares, now, trader_mode, active_from)
            if not result.rows:
                log.error("nothing validated for %s (no list, or no intraday data)", day)
                rc = EXIT_FAILED
            run_confidence(paths, args.confidence_lookback, now)   # refresh the model after a validation too
    elif args.confidence:
        run_confidence(paths, args.confidence_lookback, now)
    if args.session_scores is not None:
        days = None
        if args.session_scores != 'today':
            import datetime as _dt
            try:
                days = [_dt.date.fromisoformat(args.session_scores)]
            except ValueError:
                print("error: --session-scores needs a date as YYYY-MM-DD", file=sys.stderr)
                return EXIT_USAGE
        if provider is None:
            from .marketdata import make_provider
            provider = make_provider(retries=Settings().retries, wait=Settings().retry_wait,
                                     request_delay=args.request_delay)
        from .pipeline import run_session_scores
        run_session_scores(paths, provider, now, shares, days)
    return rc


def snapshot_folder(spec: str, paths: Paths) -> Path:
    """--snapshot: a folder, or 'latest' = the production core's newest complete snapshot."""
    from . import snapshot as snapshots
    if spec != 'latest':
        folder = Path(spec).expanduser()
        if not (folder / 'READY').exists():
            raise ValueError(f"{folder} is not a complete input snapshot")
        return folder
    main = Paths(Path(os.environ.get('OSA_CORE_MAIN_DATA') or paths.root))
    ready = snapshots.ready(main)
    if not ready:
        raise ValueError(f"no input snapshot in {snapshots.inputs_dir(main)}")
    return ready[-1]


def core_argv(argv=None) -> tuple[list, 'registry.Core']:
    """Select the SIP core (--core NAME / OSA_CORE; none: the production core, nothing changes) and return the
    analyzer options with the core's sip_settings put first, so the run's own options still win."""
    argv = list(sys.argv[1:] if argv is None else argv)
    pre = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    pre.add_argument('--core', default=None)
    known, _ = pre.parse_known_args(argv)
    core = registry.activate(known.core)
    return registry.analyzer_options(core.manifest) + argv, core


def production_cpp(tickers, settings, paths, provider, now, finviz_downloader=None, yahoo_screener=None,
                   nasdaq_downloader=None):
    """The production run with the C++ runner (runner.py): the Python run gathers the inputs into a shadow folder,
    C++ publishes as soon as they are read, the Python shadow / fallback after. Returns the run's result."""
    from . import runner
    from .pipeline import run
    log = logging.getLogger('osa_sip')
    shadow = runner.ShadowPaths(paths, runner.root(paths=paths) / 'python')
    early = {}

    def _publish_early(res):            # publish first, shadow after: C++ from the inputs at once
        if runner.publish_first():
            early['rec'] = runner.publish_cpp_early(paths, shadow, res, settings)
            early['rec']['early'] = True
            res.cpp_work = early['rec'].get('_work')     # its failed.json: the pool check off reads it
            if early['rec'].get('published') == 'cpp':
                early['rec']['early_upload'] = runner.early_upload(paths) is not None
            log.info("runner cpp: %s published ahead of the Python shadow's outputs",
                     'C++' if early['rec'].get('published') == 'cpp' else 'nothing (fallback pending)')
            if early['rec'].get('published') == 'cpp' and runner.shadow_parked(paths=paths):
                early['rec']['shadow'] = 'parked'
                return 'stop'           # the routine Python shadow is parked: no shadow outputs
    result = run(tickers, settings, shadow, provider, now, finviz_downloader, yahoo_screener,
                 nasdaq_downloader, inputs_ready=_publish_early)
    if 'rec' in early:
        rec = runner.publish_cpp_late(paths, shadow, result, settings, early['rec'])
    elif not result.results.empty:
        rec = runner.publish_cpp(paths, shadow, result, settings)
    else:
        if getattr(result, 'no_score', False):     # the record says nothing was published (PROD: published none)
            runner.record({'published': 'none', 'no_score': True, 'stamp': result.stamp,
                           'why': 'no stock was scored: nothing published (the trader keeps the last published list)'},
                          paths)
        return result
    # which Python checks ran beside C++ this run (shadow_checks.py): one record per run in production.jsonl
    try:
        checks = {'pool': getattr(result, 'pool_check', None) or {'check': 'n/a (pool not cpp)'}}
        if isinstance(rec.get('inputs_gather'), dict):
            checks['inputs'] = rec['inputs_gather'].get('diff', 'on')
        from . import market_regime
        checks['regime'] = market_regime.LAST_CHECK.get('for-run') or 'n/a'
        rec['checks'] = checks
        log.info("shadow checks: pool %s, inputs diff %s, regime %s",
                 checks['pool'].get('ran') or checks['pool'].get('check'), checks.get('inputs', 'n/a'), checks['regime'])
    except Exception as error:      # noqa: BLE001 - a record field only
        log.warning("shadow checks not recorded: %s", error)
    if rec.get('no_score') and result.results.empty:
        result.no_score = True
    runner.record(rec, paths)
    result.publish_failed = runner.publish_failed(rec)
    if result.publish_failed:
        log.error("runner cpp: NOTHING PUBLISHED - %s", result.publish_failed)
    return result


def settings_record(settings) -> dict:
    """The run's settings as the C++ driver's record has them (finviz_auth left out: the token stays in the
    environment; driver_settings.LEFT_OUT)."""
    from .driver_settings import LEFT_OUT
    return {k: v for k, v in dataclasses.asdict(settings).items() if k not in LEFT_OUT}


def print_settings(settings, paths, now, out=None) -> int:
    """--print-settings: the records read into the settings (pipeline.run_records, the market regime not written
    back), then the record as JSON (indent 1, as osa_prod's py_dumps(st, 1)). Exit 0."""
    from .pipeline import run_records
    run_records(settings, paths, now, [], write_back=False)
    (out or sys.stdout).write(json.dumps(settings_record(settings), indent=1, default=str) + '\n')
    return EXIT_OK


def main(argv=None, provider=None, finviz_downloader=None, yahoo_screener=None, nasdaq_downloader=None) -> int:
    parser = build_parser()
    try:
        argv, _core = core_argv(argv)
    except registry.CoreError as error:
        print(f"error: {error}", file=sys.stderr)
        return EXIT_USAGE
    try:
        args = parser.parse_args(argv)
    except SystemExit as stop:   # argparse exits 2 on bad options; 2 means "some tickers failed" here
        return EXIT_USAGE if stop.code else EXIT_OK
    try:
        tickers = read_tickers(args)
        unknown = set(_names(args.finviz_tables)) - set(FINVIZ_TABLES + ('valuation', 'financial'))
        if unknown:
            raise ValueError(f"unknown Finviz table: {', '.join(sorted(unknown))}")
        if min(args.finviz_sleep, args.finviz_retries, args.finviz_retry_wait) < 0 or args.finviz_timeout <= 0:
            raise ValueError('the --finviz-* times and retries cannot be negative')
        if args.daytrade_top < 1 or args.daytrade_candidates < 0 or args.daytrade_lookback < 20:
            raise ValueError('--daytrade-top must be 1 or more, --daytrade-lookback 20 or more')
        if args.request_delay < 0 or args.candidates < 0 or args.top < 1:
            raise ValueError('--request-delay and --candidates cannot be negative, --top must be 1 or more')
    except (ValueError, OSError) as error:
        parser.print_usage(sys.stderr)
        print(f"error: {error}", file=sys.stderr)
        return EXIT_USAGE
    if args.source == 'none' and not tickers and args.validate is None and not args.confidence \
            and args.session_scores is None:
        parser.print_usage(sys.stderr)
        print("error: --source none needs ticker symbols or --tickers-file", file=sys.stderr)
        return EXIT_USAGE

    paths = Paths(args.data_dir.expanduser() if args.data_dir else default_data_dir())
    now = datetime.datetime.fromisoformat(args.now_for_tests) if args.now_for_tests else datetime.datetime.now()
    from . import cancel
    cancel.install()        # a stop (SIGINT / SIGTERM) ends the run at its next safe point, nothing half written

    if args.validate is not None or args.confidence or args.session_scores is not None:
        try:
            return _run_tools(args, paths, now, provider)
        except cancel.Cancelled as error:
            logging.getLogger('osa_sip').warning("validation stopped: %s; nothing written", error)
            return EXIT_CANCELLED

    settings = settings_from(args)
    if args.print_settings:
        return print_settings(settings, paths, now)
    run_log = setup_logging(paths.logs, now.strftime(FILE_STAMP_FORMAT), args.log_level)
    log = logging.getLogger('osa_sip')
    log.info("OSA SIP %s, log %s", __version__, run_log)

    from .pipeline import run   # after logging is set up
    snap = None
    if args.snapshot:
        from . import snapshot as snapshots
        try:
            folder = snapshot_folder(args.snapshot, paths)
            snap = snapshots.load(folder)
        except (OSError, ValueError) as error:
            log.error("no input snapshot: %s", error)
            return EXIT_FAILED
        provider = snapshots.SnapshotProvider(snap)
        main = os.environ.get('OSA_CORE_MAIN_DATA')
        if main and os.path.realpath(main) != os.path.realpath(paths.root) and not paths.quotes.exists():
            # the Finviz quote ticks the production run fell back to, read (never written) by the shadow run
            paths.quotes.parent.mkdir(parents=True, exist_ok=True)
            paths.quotes.symlink_to(Paths(Path(main)).quotes, target_is_directory=True)
        log.info("shadow run on the input snapshot %s (%s, %d symbols)", folder, snap['phase'], len(snap['symbols']))
    try:
        with run_lock(paths.root / 'screeners' / 'sip'):
            if provider is None:
                from .marketdata import make_provider
                provider = make_provider(retries=settings.retries, wait=settings.retry_wait,
                                         request_delay=settings.request_delay)
                log.info("data feeds: python (osa_public is Python; osa_fetch is osa_prod's)")
                if datacache.cache_enabled():
                    provider = datacache.CachingProvider(provider, datacache.cache_dir(paths))
                # news from the OSA news stack (osa_news), not yfinance Ticker.news (OSA_SIP_NEWS=yahoo | off: no news)
                from . import news_source
                provider = news_source.NewsStackProvider(      # OSA_SIP_NEWS=yahoo | off: no news (as PROD)
                    provider, paths.root,
                    cache=datacache.DiskCache(datacache.cache_dir(paths)) if datacache.cache_enabled() else None)
                from . import profile_source        # profile fields from Finviz Elite when switched on (off: Yahoo)
                provider = profile_source.wrap(provider, settings, paths)
            # the run is published by Python (osa_public is Python; the C++ runner, osa_sip_run, is osa_prod's)
            log.info("runner: python (%s)", 'snapshot run' if snap is not None else "osa_public is Python")
            result = run(tickers, settings, paths, provider, None if snap else now, finviz_downloader,
                         yahoo_screener, nasdaq_downloader, snap=snap)
            if snap is None and _core.production and not result.results.empty:
                # after the publish, under the run lock (never beside this run's own screens): the Finviz hot picks
                # feed (off unless switched on) and the standing Finviz check (finviz_picks.py; never fails the run).
                # Its rows: the Python analysis, or with the pool check off the C++ published rows (pipeline)
                from . import finviz_picks
                finviz_picks.after_run(paths, settings, result, now)
            fetches = getattr(provider, 'fetches', None)
            if callable(fetches):               # the market data sources of this run (Alpaca SIP / Yahoo backup)
                try:
                    log.info("market data: %s", ', '.join(f"{k} {v}" for k, v in sorted(fetches().items())) or 'none')
                except Exception:               # noqa: BLE001 - a summary line only
                    pass
    except BlockingIOError:
        log.error("another SIP run is in progress in %s", paths.root)
        return EXIT_BUSY
    except cancel.Cancelled as error:
        log.warning("run stopped: %s; nothing written", error)
        return EXIT_CANCELLED
    except KeyboardInterrupt:
        log.error("interrupted")
        return EXIT_FAILED
    finally:
        prune_run_logs(paths.logs, max(settings.keep_runs * 10, 30))

    throttle = getattr(provider, 'throttle', None)
    if throttle is not None:
        log.info("%d data downloads, %.0fs spent waiting between them", throttle.requests, throttle.slept)
    hits = getattr(provider, 'hits', None)
    if hits:
        log.info("data cache: %s", ', '.join(f"{n} {k}" for k, n in sorted(hits.items())))
    if result.results.empty:
        if getattr(result, 'no_score', False) and not getattr(result, 'publish_failed', ''):
            log.warning("run finished: no stock was scored, nothing published (exit %d)", EXIT_NO_SCORE)
            return EXIT_NO_SCORE
        return EXIT_FAILED
    if getattr(result, 'publish_failed', ''):  # C++ and its Python fallback both failed: a failed run, not a partial one
        log.error("run failed: %s", result.publish_failed)
        return EXIT_FAILED
    log.info("report: %s", result.report_html)
    log.info("watch list: %s", result.watchlist)
    log.info("day trade list: %d stocks, %s", len(result.daytrade), result.daytrade_watchlist)
    return EXIT_PARTIAL if result.failed else EXIT_OK
