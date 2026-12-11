# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""Command line of osa_sip_trader.py."""

from __future__ import annotations

import argparse
import dataclasses
import datetime
import fcntl
import inspect
import json
import logging
import os
from pathlib import Path

from .. import logsetup
from .. import hot_reload
from ..cores import registry
from . import manual, report
from ..config import FILE_STAMP_FORMAT, Paths, default_data_dir
from .ledger import Ledger, LedgerWriteError
from .risk import KillSwitch
from . import apis, live_switch
from .base import BrokerError, DryRunBroker, PreviewBroker
from .virtual import VirtualBroker, VirtualModel
from .settings import LEGACY_API, MODES, TradeConfigError, TradePaths, TradeSettings, check_mode
from . import night
from .trader import Trader, eastern_now

log = logging.getLogger('osa_sip.broker')

COMMANDS = ('check', 'cycle', 'fast', 'flatten', 'status', 'goal', 'report', 'kill', 'unkill', 'manual',
            'manual-status', 'manual-cancel', 'night', 'overnight', 'manual-bars', 'fillcheck', 'replay', 'fills')
# replay / fills: PROD osa_trader.cpp's names for the validation's trader replay of a day and its fill check (no broker,
# no order, no trading/ file). The old entry points stay: python3 -m osa_sip.validate_cpp replay | fills (same options)
VALIDATION_COMMANDS = ('replay', 'fills')
# Commands that never place, change or cancel an order: in live mode they run while live trading is off
# The rate budget priority of each command (broker/base.py RateBudget): a fast pass gives way
RATE_PRIORITY = {'fast': 'fast', 'flatten': 'flatten', 'kill': 'flatten', 'manual': 'manual',
                 'manual-cancel': 'manual'}

READ_ONLY = ('check', 'status', 'goal', 'manual-status', 'overnight', 'manual-bars')
# Commands that act on an account: on a DRCM cluster only the node the node gate allows may run them, so a
# manual window or a hand-run command on the standby never trades next to the live primary (its ledger can
# be up to a sync behind). flatten and kill --mode X cancel and sell on the shared account, so they are
# gated too; --force runs them anyway (logged). The trader manager asks the gate itself and marks its
# children with OSA_NODE_GATED=1. Never gated: plain kill (it only writes the synced KILL file), unkill.
GATED = ('cycle', 'fast', 'manual', 'manual-cancel', 'flatten', 'kill', 'night')
NOT_THIS_NODE = 'this node is not trading this account'
# A flatten or a kill waits for a running cycle's lock (up to LOCK_WAIT_SEC) instead of being skipped (PROD
# osa_trader.cpp 11/20); exit codes: 2 refusal / error, 3 node gate refusal (NOT_THIS_NODE) or an incomplete flatten
LOCK_WAIT_SEC = 240.0
LOCK_POLL_SEC = 0.5
FLATTEN_INCOMPLETE_RC = 3


def node_gate(command: str, mode: str, env) -> tuple[bool, str]:
    """(True, '') when this node may trade now, else (False, why): automate/drtrade_node_gate.sh."""
    if env.get('OSA_NODE_GATED') == '1' or env.get('DRTRADE_NODE_GATE', 'on') == 'off':
        return True, ''
    script = Path(__file__).resolve().parents[4] / 'automate' / 'drtrade_node_gate.sh'
    if not script.exists():
        # a DRCM node without its gate script fails closed (the managers' gate 'auto' does the same)
        info = env.get('OSA_DRCM_CLUSTER_INFO') or '/etc/drcm/my_cluster_conf/my_cluster_info.sh'
        if os.path.exists(info):
            return False, f"node gate missing ({script}) on a DRCM node: refused (fails closed)"
        return True, ''
    import subprocess
    try:
        rc = subprocess.run([str(script), f"osa_sip_trader_{command}_{mode}"], stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=40).returncode
    except (OSError, subprocess.SubprocessError) as error:
        return False, f"node gate failed: {error}"
    return rc == 0, '' if rc == 0 else f"node gate refused (see /var/log/drcm/drtrade_node_gate.log)"


BAR_INTERVALS = ('1m', '5m', '15m')


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description='OSA SIP trader, broker API from the settings (webull): dry run, paper; '
                                            'live is read-only until enabled in code')
    p.add_argument('command', choices=COMMANDS)
    p.add_argument('--mode', choices=MODES, default='off',
                   help='off (default: do nothing), dry_run (no API calls), paper (the broker API sandbox: Webull), live (real money: '
                        'check / status only until live trading is enabled in code)')
    p.add_argument('--since', default=None, metavar='YYYY-MM-DD',
                   help='fillcheck: check the fills of every day from this one to today (default: today)')
    p.add_argument('--api', default=None, choices=apis.API_NAMES,
                   help="the broker to trade through, with its own trading profile, ledgers, kill switches and lock "
                        "(default: the trading profile's api, webull); every broker runs in parallel")
    p.add_argument('--data-dir', type=lambda s: Path(s).expanduser(), default=None,
                   help='OSA data directory (default: $OSA_DATA or ~/osa_data)')
    p.add_argument('--core', default=None,
                   help="SIP core it trades for (default: $OSA_CORE, else the production core on today's paths); "
                        "a dev core trades its own cores/<name> root, never live, and paper only with its own account")
    p.add_argument('--plan-file', type=lambda s: Path(s).expanduser(), default=None,
                   help='day trade plan CSV (default: <data-dir>/screeners/sip/reports/sip_daytrade_top10.csv)')
    p.add_argument('--settings-file', type=lambda s: Path(s).expanduser(), default=None,
                   help="trade limits JSON (default: the mode's own <data-dir>/trading/trade_settings_paper.json or "
                        "trade_settings_live.json when it exists, else trade_settings.json)")
    p.add_argument('--reason', default='manual', help='kill: the reason recorded with the kill switch')
    p.add_argument('--flatten', action='store_true', help='kill: also market-sell everything the trader holds')
    p.add_argument('--scheduled', action='store_true',
                   help="flatten: only at the day's own flatten time (15:55, or ext_flatten_at 19:50 with "
                        "extended_hours on); the cron lines use it, so one schedule fits both settings")
    p.add_argument('--ticket', default=None, help='manual-cancel: the manual ticket id to cancel')
    p.add_argument('--quote', default='', help='manual-status: tickers (comma separated) to get a last price for; '
                                                'overnight: the tickers to ask about')
    p.add_argument('--ticker', default='', help='manual-bars: the ticker to chart')
    p.add_argument('--interval', default='5m', choices=BAR_INTERVALS, help='manual-bars: the candle size (default 5m)')
    p.add_argument('--preview-only', action='store_true',
                   help='live cycle rehearsal: real account reads and Webull order previews, nothing placed '
                        '(runs while live trading is off; its own ledger, lock and kill file: live_preview)')
    p.add_argument('--force', action='store_true',
                   help='flatten / kill --mode: run even when the node gate refuses this node (logged)')
    p.add_argument('--day', default='', metavar='YYYY-MM-DD', help='replay / fills: the day')
    p.add_argument('--replay-from', default='', metavar='HH:MM', help='replay: the first cycle that runs')
    p.add_argument('--now', default='', help='replay / fills: the clock (ISO time; default now)')
    p.add_argument('--out', default='', help='replay / fills: write the JSON here (default: print it)')
    p.add_argument('--record', default='', help='replay / fills: append every bars answer to DIR/bars_replay.jsonl')
    p.add_argument('--inputs', default='', help='replay / fills: answer the bars from DIR/bars_replay.jsonl')
    p.add_argument('--work-dir', default='', help='replay: keep the replay ledger in DIR (default: a temporary folder)')
    p.add_argument('--log-level', default='INFO', choices=['DEBUG', 'INFO', 'WARNING', 'ERROR'])
    return p


def validation_command(args, data_dir: Path) -> int:
    """replay / fills (PROD osa_trader replay | fills): validate_cpp's replay_child / fills_child, the same JSON
    (printed, or written to --out); exit 0, a failure is {"ok": false, "error": ...}."""
    import re
    import sys
    from .. import validate_cpp
    why = ''
    if not re.match(r'^\d{4}-\d{2}-\d{2}$', args.day or ''):
        why = f"ValueError: {args.command} needs --day YYYY-MM-DD"
    elif args.command == 'replay' and args.mode not in ('paper', 'live', 'dry_run'):
        why = 'ValueError: replay --mode paper, live or dry_run'
    elif args.command == 'replay' and args.replay_from and not re.match(r'^\d{2}:\d{2}$', args.replay_from):
        why = 'ValueError: --replay-from HH:MM'
    if why:
        text = json.dumps({'ok': False, 'error': why})
        if args.out:
            Path(args.out).write_text(text)
        else:
            print(text)
        return 0
    logging.basicConfig(level=logging.WARNING, format='%(asctime)s %(levelname)s %(name)s: %(message)s',
                        stream=sys.stderr)
    if str(validate_cpp.REPO / 'python') not in sys.path:      # as validate_cpp.main (the provider's imports)
        sys.path.insert(0, str(validate_cpp.REPO / 'python'))
    a = argparse.Namespace(data=str(data_dir), day=args.day, out=args.out, request_delay=2.0, record=args.record,
                           inputs=args.inputs, now=args.now, mode=args.mode, replay_from=args.replay_from,
                           work_dir=args.work_dir, settings_file=str(args.settings_file or ''))
    return validate_cpp.replay_child(a) if args.command == 'replay' else validate_cpp.fills_child(a)


def cached_loader(load):
    """The loader with each symbol's bars loaded once per run (the trader and the virtual broker share them)."""
    if load is None:
        return None
    seen = {}

    def get(symbol):
        if symbol not in seen:
            seen[symbol] = load(symbol)
        return seen[symbol]
    return get


def yahoo_bars_loader():
    """5 minute bars with extended hours from the shared OSA provider (Alpaca SIP, Yahoo backup, Finviz hot
    backup)."""
    from .. import quotes
    from ..config import Settings
    settings = Settings()
    try:
        from ..marketdata import make_provider
        provider = make_provider(retries=settings.retries, wait=settings.retry_wait, request_delay=0.5)
    except ImportError as error:
        log.warning("No intraday bars (%s): the trader uses the plan's trend reads", error)
        return None

    def load(symbol):
        bars, _, _ = quotes.resolve_bars(symbol, provider, None, settings, eastern_now())
        return bars
    return load


def cache_1m_loader(data_dir, clock=None):
    """symbol -> today's 1 minute bars from the shared bar cache (bar_cache.py), brought up to date first when the
    clock is the wall clock (never in a replay): the virtual broker's session edge fills (virtual.py)."""
    def get(symbol):
        from .. import bar_cache, mtf_matrix
        now = clock() if clock is not None else eastern_now()
        if mtf_matrix.is_live(now):
            bar_cache.refresh(data_dir, [symbol], now)
        rows = bar_cache.read(data_dir, now.strftime('%Y-%m-%d'), symbol)
        return bar_cache._frame(rows) if rows else None
    return get


def make_broker(mode: str, tpaths: TradePaths, settings: TradeSettings, day, env=None, read_only: bool = False,
                bars=None, clock=None, client_cache: dict | None = None, kill_path: bool = False):
    """kill_path: the broker of `kill` (review 12/10 PI2-1): made at every live switch level (off and view too) and
    writable, so the kill can cancel the working orders OSA placed before a halt; the gate still refuses every new
    order unless live is on, so a kill never opens anything (and its --flatten sells only while live is on)."""
    if mode == 'dry_run':
        return DryRunBroker(settings.dry_run_cash, tpaths.mode_dir(mode) / f"dry_run_orders_{day:%Y-%m-%d}.json")
    if mode == 'virtual':       # the local simulated account: never a broker API (broker/virtual.py)
        return VirtualBroker(tpaths.mode_dir(mode) / 'account.json', settings.virtual_cash, bars=bars, clock=clock,
                             model=VirtualModel.from_settings(settings), ledger_dir=tpaths.mode_dir(mode),
                             bars1m=cache_1m_loader(Path(os.environ.get('OSA_CORE_MAIN_DATA') or tpaths.data_dir),
                                                    clock))
    api = apis.get(settings.api)
    # the live / paper switches (broker/live_switch.py): live off = no broker at all (nothing sent to the live
    # host, not even a read), live view = reads only; every order of paper and live passes the throttle gate.
    # A given env (tests, made-up keys) talks to no real host: only the gate applies then.
    if kill_path:
        read_only = False
    else:
        off, forced_ro = live_switch.open_refusal(tpaths.root, settings.api, mode)
        if off and live_switch.real_env(env):
            raise TradeConfigError(off)
        read_only = read_only or forced_ro
    params = inspect.signature(api.make_broker).parameters
    kw = {'read_only': read_only}
    if client_cache is not None and 'client_cache' in params:
        kw['client_cache'] = client_cache
    if kill_path and 'kill_path' in params:     # Webull: cancels allowed below "on" only when asked (allow_kill_cancels)
        kw['kill_path'] = True
    raw = api.make_broker(mode, tpaths, env, **kw)
    return live_switch.GatedBroker(raw, tpaths.root, settings.api, mode, kill_path=kill_path)


def require_cash_account(broker) -> str:
    """Live trades a cash account only (no margin, so no pattern day trader rule): the account type."""
    kind = broker.account_type() if hasattr(broker, 'account_type') else 'CASH'
    if kind != 'CASH':
        raise TradeConfigError(f"live trading needs a cash account; account {broker.account_id()} is "
                               f"{kind or 'of an unknown type'} (check --mode live shows the account record)")
    return kind


def check_report(mode: str, broker, trader) -> str:
    """check: what the trader would see, without placing, changing or cancelling anything."""
    lines = [f"{mode}: account {broker.account_id()}, settled cash {broker.settled_cash()}, "
             f"{len(broker.positions())} positions, kill switch {trader.kill.reason() or 'clear'}"]
    if hasattr(broker, 'check_lines'):     # the broker API's own account details
        lines.extend(broker.check_lines(mode))
    return '\n'.join(lines)


def mode_kill(tpaths: TradePaths, mode: str, env) -> KillSwitch:
    """A mode's kill switch: its own KILL_<mode> (what its errors and losses trip), blocked too by the
    every-mode KILL. A paper error never stops live."""
    return KillSwitch(tpaths.mode_kill_file(mode), env, also=[tpaths.kill_file],
                      off=broker_off(tpaths) if mode not in ('dry_run', 'virtual') else "")


def broker_off(tpaths: TradePaths) -> str:
    """Why the broker takes no new orders by its own switch ('' when it is on): turned off in its API settings,
    or a framework API that is not built yet. Exits, the flatten and kill still run."""
    try:
        if not apis.implemented(tpaths.api):
            return f"the {apis.title(tpaths.api)} API is a framework only (not built yet)"
        if not apis.load_settings(tpaths.api, tpaths).get('enabled', True):
            return f"{apis.title(tpaths.api)} is turned off in its API settings"
    except TradeConfigError as error:
        return f"{apis.title(tpaths.api)} API settings: {error}"
    return ''


def load_profile(tpaths: TradePaths, args) -> TradeSettings:
    """The trading profile of the broker (--api) for the mode; without --api the profile's own api (webull)
    picks the broker, as before."""
    source = tpaths.settings_source(args.mode, args.settings_file)
    process = f"trader {args.command} ({args.mode})"
    try:
        settings = TradeSettings.load_for_mode(tpaths, args.mode, args.settings_file)
    except TradeConfigError as error:
        # hot reload (osa_sip/hot_reload.py): a broken edit keeps the last good profile (never for live, which
        # refuses as before), so the cycles keep managing exits; the error is logged every run until it is fixed
        good = None if args.mode == 'live' else hot_reload.trade_settings_fallback(tpaths.data_dir, source, error,
                                                                                    process, log)
        if good is None:
            raise
        own = source == tpaths.mode_settings_file(args.mode)
        settings = TradeSettings.load(Path(good), own_file=own)
        settings = settings if own else settings.for_mode(args.mode)
    else:
        # a changed key out of the catalog's range / kind is held back like a broken file (the last good copy)
        bad = [] if args.mode == 'live' else hot_reload.changed_key_errors(tpaths.data_dir, source, args.mode,
                                                                           tpaths.api)
        good = hot_reload.trade_settings_fallback(tpaths.data_dir, source, '; '.join(bad), process, log) if bad \
            else None
        if good is not None:
            own = source == tpaths.mode_settings_file(args.mode)
            settings = TradeSettings.load(Path(good), own_file=own)
            settings = settings if own else settings.for_mode(args.mode)
        else:
            hot_reload.note_trade_settings(tpaths.data_dir, source, process, log)
    if args.api:
        settings = dataclasses.replace(settings, api=args.api)
    tpaths.api = settings.api
    return settings


def _core_trade_api(mode: str, env=None) -> str:
    """The selected core's broker API for the mode (core.json paper_api / live_api), '' = the profile's api."""
    try:
        from ..cores import registry
        return registry.trade_api(registry.resolve(None, os.environ if env is None else env), mode)
    except Exception:       # noqa: BLE001 - no registry: the profile decides, as before
        return ''


def write_report(args, tpaths: TradePaths, now, env) -> int:
    """report: the trader page from the ledgers only (no broker, no lock), so it works while trading is off."""
    try:
        settings = load_profile(tpaths, args)
    except TradeConfigError as error:
        log.error("%s", error)
        print(f"ERROR: {error}")
        return 2
    # one page per broker: WeBull's where it always was (the website shows it), the others in trader/<api>/
    report_dir = tpaths.data_dir / 'screeners' / 'sip' / 'trader'
    legacy = tpaths.api == LEGACY_API
    if not legacy:
        report_dir = report_dir / tpaths.api
    head = report.write(report_dir, args.mode, tpaths.mode_dir(args.mode), now.date(), settings,
                        mode_kill(tpaths, args.mode, env).reason() or None, now.strftime('%Y-%m-%d %H:%M'),
                        broker='' if legacy else apis.title(tpaths.api), css_up=1 if legacy else 2)
    print(f"trader page written to {report_dir}: {head['trades']} trades over {head['days']} day(s), "
          f"net {head['net']:.2f}")
    return 0


def fill_bars(day=None):
    """symbol -> 5 minute bars with extended hours reaching back to `day` (the fill check)."""
    from ..config import Settings
    from ..marketdata import make_provider
    settings = Settings()
    provider = make_provider(retries=settings.retries, wait=settings.retry_wait, request_delay=0.5)
    age = (eastern_now().date() - day).days if day else 0
    period = '1mo' if age <= 25 else '60d'          # 5 minute bars go back 60 days at most
    return lambda symbol: provider.history(symbol, period, '5m', prepost=True)


def write_fillcheck(args, tpaths: TradePaths, now) -> int:
    """fillcheck: every fill of the mode's ledgers (from --since to today) against the 5 minute bars. Read only:
    no broker, no lock, no order or kill switch is touched; it writes trader/fills/ and the page's fills CSV."""
    import pandas as pd
    from . import fillcheck
    try:
        first = datetime.date.fromisoformat(args.since) if args.since else now.date()
    except ValueError:
        print('ERROR: --since needs a date as YYYY-MM-DD')
        return 2
    days = [str(d.date()) for d in pd.bdate_range(first, now.date())]
    report_dir = tpaths.data_dir / 'screeners' / 'sip' / 'trader'
    if tpaths.api != LEGACY_API:
        report_dir = report_dir / tpaths.api
    rows = fillcheck.run(tpaths.data_dir, report_dir, args.mode, days, fill_bars(first), tpaths.api)
    s = fillcheck.summary(rows)
    print(f"fill check {args.mode} {days[0] if days else ''}..{days[-1] if days else ''}: {s['fills']} fills, "
          f"{s['suspect']} suspect ({s['through_limit']} through the limit, {s['out_of_range']} outside the bars, "
          f"{s['late']} late), gap {s['gap']:.2f}")
    return 0


def short_side(mode, settings, tpaths, broker, clock, trader):
    from .short_trader import ShortTrader
    return ShortTrader(mode, settings, tpaths, broker, clock, kill=trader.kill, bars_loader=trader.bars_loader,
                       extra_rows=getattr(trader, 'china_short_rows', None))


def china_short_on(settings) -> bool:
    """The short side runs: allow_short, or the China timing core's first_spike_short (china_timing_short)."""
    return bool(settings.allow_short or (getattr(settings, 'china_timing_mode', False) and
                                         getattr(settings, 'china_timing_short', False)))


def short_ledger_open(tpaths, mode, day) -> bool:
    """A short ledger exists today (a short may be held even after allow_short was turned off)."""
    from .short_trader import short_ledger_file
    return short_ledger_file(tpaths, mode, day).exists()


def risk_end_times(settings):
    from .risk import end_times
    return end_times(settings)


def manual_pass(args, settings, tpaths, broker, clock, env, bars_loader) -> str:
    """Work the manual trade tickets (manual.py): every cycle, and `manual` / `manual-cancel` right away."""
    return manual.ManualTrader(args.mode, settings, tpaths, broker, clock, kill=mode_kill(tpaths, args.mode, env),
                               bars_loader=bars_loader, throttle=1.0 if args.mode in ('paper', 'live') else 0.0).run()


def manual_status(args, settings, tpaths, broker, now, env, bars_loader) -> dict:
    """manual-status: the manual trade window's numbers as JSON (read-only, no lock)."""
    quotes = {}
    for t in [t.strip().upper() for t in args.quote.split(',') if t.strip()]:
        try:
            bars = bars_loader(t) if bars_loader is not None else None
            quotes[t] = float(bars['Close'].iloc[-1]) if bars is not None and not bars.empty else None
        except Exception as error:
            log.warning("%s: no last price (%s)", t, error)
            quotes[t] = None
    view = manual.status_view(args.mode, settings, tpaths, broker, now, mode_kill(tpaths, args.mode, env), quotes)
    # may this account sell short (manual SHORT tickets)? The window greys Sell short with the reason. The kill
    # switch is left out here: as for buys, it holds a ticket's entries, it doesn't refuse the ticket
    from .short_trader import short_gate
    why = short_gate(settings, broker, args.mode, tpaths, now.date(), kill=None, manual=True)
    view['short'] = {'allowed': not why, 'why': why}
    return view


def bars_fetcher(interval: str):
    """symbol -> (bars, source): the day's candles from the shared OSA provider through quotes.resolve_bars (Alpaca
    SIP, Yahoo backup, the Finviz quote store last), extended hours included, 5 days back for the prior close."""
    from .. import quotes
    from ..config import Paths, Settings
    settings = Settings()
    settings.intraday_period, settings.intraday_interval = '5d', interval
    from ..marketdata import make_provider
    provider = make_provider(retries=1, wait=1.0, request_delay=0.0)

    def fetch(symbol):
        bars, source, _ = quotes.resolve_bars(symbol, provider, Paths(default_data_dir()), settings, eastern_now())
        return bars, source
    return fetch


def manual_bars(ticker: str, interval: str, now, fetch) -> dict:
    """manual-bars: one day of candles for the chart trading view (cpp/osa_manual_trade), read-only, no lock and
    no broker: {'ticker', 'interval', 'source', 'time', 'day', 'prior_close', 'last', 'bars': [[epoch seconds,
    open, high, low, close, volume, ET seconds of the day], ...]} with the bars of the latest day in the data, 4:00-20:00 ET. The prior
    close is the last regular-session close (before 16:00) of the day before. Nothing is stored."""
    import pandas as pd
    out = {'ticker': ticker, 'interval': interval, 'source': '', 'time': now.isoformat(timespec='seconds'),
           'day': None, 'prior_close': None, 'last': None, 'bars': []}
    try:
        got = fetch(ticker)
    except Exception as error:      # noqa: BLE001 - the window shows why, it never crashes on a data error
        out['error'] = f"no bars: {error}"[:300]
        return out
    bars, source = got if isinstance(got, tuple) else (got, '')
    out['source'] = source or (getattr(bars, 'attrs', {}) or {}).get('source', '')
    if bars is None or getattr(bars, 'empty', True):
        out['error'] = 'no bars'
        return out
    idx = pd.DatetimeIndex(bars.index)
    idx = idx.tz_localize('America/New_York') if idx.tz is None else idx.tz_convert('America/New_York')
    frame = bars.set_axis(idx).sort_index()
    frame = frame[~frame.index.duplicated(keep='last')]
    day = frame.index[-1].date()
    minutes = frame.index.hour * 60 + frame.index.minute
    today = frame[(frame.index.date == day) & (minutes >= 240) & (minutes < 1200)]
    before = frame[(frame.index.date < day) & (minutes >= 570) & (minutes < 960)]
    if not before.empty:
        last_day = before.index[-1].date()
        out['prior_close'] = round(float(before[before.index.date == last_day]['Close'].iloc[-1]), 4)
    rows = []
    for t, r in today.iterrows():
        vals = [float(r.get(k)) if r.get(k) == r.get(k) and r.get(k) is not None else None
                for k in ('Open', 'High', 'Low', 'Close', 'Volume')]
        if None in vals[:4]:
            continue
        rows.append([int(t.timestamp())] + [round(v, 4) for v in vals[:4]] + [int(vals[4] or 0),
                                                                               t.hour * 3600 + t.minute * 60 + t.second])
    out.update(day=str(day), bars=rows, last=rows[-1][4] if rows else None)
    return out


def overnight_view(broker, tickers: str) -> dict:
    """overnight: {'supported': {ticker: bool}, 'quotes': {ticker: price}} from the broker, for the SIP overnight
    list (osa_sip/night_list.py): whether each stock trades in the overnight session (Webull's instrument flag)
    and its quote now (the overnight price at night). Read-only; a part the broker can't answer is {}."""
    names = sorted({t.strip().upper() for t in tickers.split(',') if t.strip()})
    out = {'supported': {}, 'quotes': {}}
    for key, method in (('supported', 'overnight_supported'), ('quotes', 'quotes')):
        fn = getattr(broker, method, None)
        if names and callable(fn):
            try:
                out[key] = {str(k).upper(): v for k, v in (fn(names) or {}).items()}
            except BrokerError as error:
                log.warning("overnight %s failed: %s", key, error)
    return out


def main(argv=None, broker=None, bars_loader=None, clock=None, env=None, gate=None, client_cache=None) -> int:
    """gate(command, mode) -> (ok, why): the node gate. By default node_gate() when the real environment is
    used; a caller passing its own env (the tests) gets no gate unless it passes one. client_cache: the
    persistent fast pass worker's broker API clients, reused across its passes (broker/fast_worker.py)."""
    args = build_parser().parse_args(argv)
    if gate is None and env is None:
        gate = lambda command, mode: node_gate(command, mode, os.environ)   # noqa: E731
    env = os.environ if env is None else env
    if args.data_dir is not None:       # an explicit data directory is the main root the cores resolve from
        # a copy of the real environment stays "real" for the live switch refusal (follow-up review P5)
        copy = live_switch.ProcessEnv if live_switch.real_env(env) else dict
        env = copy((k, v) for k, v in env.items() if k != 'OSA_CORE_MAIN_DATA')
        env['OSA_DATA'] = str(args.data_dir)
    try:
        core = registry.activate(args.core, env)    # a dev core: its root (and env) for this run
    except registry.CoreError as error:
        print(f"ERROR: {error}")
        return 2
    # A dev core never reaches a broker account it does not own, not even read-only (its rate budget and token
    # folder are its own, so a check would compete with production's calls): live never, paper only with
    # run_mode paper in its core.json. The ledger-only commands still run.
    if not core.production and args.mode in ('paper', 'live') and args.command not in ('report', 'unkill') + VALIDATION_COMMANDS:
        why = (f"core {core.name} is a dev core: only the production core trades live" if args.mode == 'live'
               else registry.paper_refusal(env))
        if why:
            print(f"ERROR: {why}")
            return 2
    forced = ''
    if gate is not None and args.command in GATED and args.mode in ('paper', 'live') and not args.preview_only:
        ok, why = gate(args.command, args.mode)
        if not ok:
            if args.force and args.command in ('flatten', 'kill'):
                forced = why
            else:
                print(f"{NOT_THIS_NODE} ({why}): {args.command} --mode {args.mode} not run"
                      + (' (--force runs it anyway)' if args.command in ('flatten', 'kill') else ''))
                return 3
    data_dir = args.data_dir or (default_data_dir() if core.production else Path(core.root))
    if not getattr(args, 'api', None) and getattr(args, 'mode', None):
        args.api = _core_trade_api(args.mode, env) or None    # core.json paper_api / live_api (a dev core's own Alpaca)
    tpaths = TradePaths(data_dir, args.api or LEGACY_API)
    clock = clock or eastern_now
    now = clock()
    if args.command in VALIDATION_COMMANDS:     # no broker, lock or trader log: the JSON on stdout (or --out)
        return validation_command(args, data_dir)
    if args.command == 'manual-bars':   # the chart's candles, polled every few seconds: no log file, lock or broker
        from .manual_form import checked_ticker
        try:
            ticker = checked_ticker(args.ticker)
        except ValueError as error:
            print(json.dumps({'error': str(error)}))
            return 2
        logging.basicConfig(level=logging.ERROR)
        fetch = (lambda symbol: (bars_loader(symbol), 'test')) if bars_loader is not None else bars_fetcher(args.interval)
        print(json.dumps(manual_bars(ticker, args.interval, now, fetch), default=str))
        return 0
    # the trader manager's 30 s fast passes share one log a day instead of one log a run
    stamp = (f"trader_fast_{args.mode}_{now:%Y%m%d}" if args.command == 'fast'
             else 'trader_' + now.strftime(FILE_STAMP_FORMAT))
    logsetup.setup_logging(Paths(data_dir).logs, stamp,
                           console_level=args.log_level)
    if forced:
        log.warning("%s --mode %s forced on a node the gate refused (%s)", args.command, args.mode, forced)
        print(f"forced on a node the gate refused ({forced})")

    if args.command == 'unkill':        # --mode X clears KILL_X; without --mode the every-mode KILL
        path = tpaths.kill_file if args.mode == 'off' else tpaths.mode_kill_file(args.mode)
        reason = KillSwitch(path, env).clear()
        print(f"kill switch {path.name} cleared (was: {reason or 'not tripped'})")
        others = [p.name for p in [tpaths.kill_file, *(tpaths.mode_kill_file(m) for m in ('dry_run', 'virtual', 'paper', 'live'))]
                  if p.exists()]
        if others:
            print(f"still tripped: {', '.join(others)}")
        return 0
    if args.command == 'kill' and args.mode == 'off':     # no broker: just block every mode
        KillSwitch(tpaths.kill_file, env).trip(args.reason, now)
        print(f"kill switch tripped: {args.reason} (no orders cancelled: give --mode to cancel them)")
        return 0
    if args.command == 'report' and args.mode != 'off':
        return write_report(args, tpaths, now, env)
    if args.command == 'fillcheck' and args.mode != 'off':
        return write_fillcheck(args, tpaths, now)
    if args.mode == 'off':
        print('mode is off: nothing to do (use --mode dry_run, paper or live)')
        return 0
    if args.command == 'night' and args.mode not in night.MODES:
        print(f"ERROR: overnight trading (night) is not for --mode {args.mode}")
        return 2
    if args.command == 'night' and args.mode == 'live':
        from .settings import live_night_refusal
        try:
            ns = load_profile(tpaths, args)
            why = live_night_refusal(ns, live_switch.level(tpaths.root, getattr(ns, 'api', None) or 'webull', 'live'))
        except TradeConfigError as error:
            why = str(error)
        if why:
            print(f"ERROR: night --mode live refused: {why}")
            return 2
    preview = args.preview_only
    flatten_rc = 0
    if preview and (args.mode != 'live' or args.command != 'cycle'):
        print('ERROR: --preview-only is for: cycle --mode live')
        return 2
    try:
        if args.command != 'kill':          # kill must work even when trading is disabled
            check_mode(args.mode, env, read_only=args.command in READ_ONLY or preview, data_dir=data_dir, api=tpaths.api,
                       allow_disabled=args.command == 'flatten')
        settings = load_profile(tpaths, args)
        log.info("settings: %s (broker API %s)", tpaths.settings_source(args.mode, args.settings_file), settings.api)
        tpaths.create(args.mode)
        tpaths.root.mkdir(parents=True, exist_ok=True)
        if args.command == 'manual-status':     # read-only and lock free, so the window never waits on a cycle
            broker = broker or make_broker(args.mode, tpaths, settings, now.date(), env, read_only=True)
            loader = bars_loader if bars_loader is not None else (yahoo_bars_loader() if args.quote else None)
            print(json.dumps(manual_status(args, settings, tpaths, broker, now, env, loader), default=str))
            return 0
        if args.command == 'overnight':         # read-only and lock free: the SIP overnight list's broker answers
            broker = broker or make_broker(args.mode, tpaths, settings, now.date(), env, read_only=True)
            print(json.dumps(overnight_view(broker, args.quote)))
            return 0
        if args.command == 'manual-cancel':
            if not args.ticket:
                raise TradeConfigError('manual-cancel needs --ticket ID')
            try:
                manual.request_cancel(tpaths, args.mode, args.ticket, now)
            except manual.TicketError as error:
                raise TradeConfigError(str(error)) from error
            print(f"cancel requested for manual ticket {args.ticket}")
        # a rehearsal keeps its own ledger, lock and kill file, so it can never block or touch live
        run_mode = 'live_preview' if preview else args.mode
        with open(tpaths.lock_file(run_mode), 'w') as lock:
            locked = _try_lock(lock)
            # a kill trips the mode's kill file at once, before it waits for the lock: a running cycle stops entering
            # at its next check (PROD 11/20: a kill during a cycle used to exit 0 with no kill file at all)
            if args.command == 'kill':
                KillSwitch(tpaths.mode_kill_file(run_mode), env).trip(args.reason, now)
            if not locked and args.command in ('flatten', 'kill'):    # waits for a running cycle (up to 240 s)
                waited = 0.0
                while not locked and waited < LOCK_WAIT_SEC:
                    _sleep(LOCK_POLL_SEC)
                    waited += LOCK_POLL_SEC
                    locked = _try_lock(lock)
                if not locked:
                    print(f"ERROR: {args.command}: another trader run held the lock for {LOCK_WAIT_SEC:.0f} s: "
                          + ('the kill switch is tripped, orders not cancelled' if args.command == 'kill'
                             else 'not flattened'))
                    return 2
            if not locked:
                print('another trader run holds the lock: exiting')
                return 0
            if args.command == 'night':
                holidays = night.holidays_from(os.environ.get('OSAvar') or Path(data_dir) / 'var')
                if not settings.news_overnight:
                    print('night: off (news_overnight)')            # no broker connection needed
                    return 0
                if not night.in_night(now, holidays) and not night.something_open(tpaths, run_mode, now):
                    print('night: outside the overnight session, nothing held or working')
                    return 0
            if args.command == 'fast' and not preview:
                state = Ledger(tpaths.ledger_file(run_mode, now.date())).state()
                if not state.held() and not state.open_orders():
                    print('fast: nothing held or working')     # no broker connection needed
                    return 0
            if args.mode == 'virtual' and bars_loader is None and args.command in ('cycle', 'fast', 'flatten', 'manual',
                                                                                   'manual-cancel', 'check', 'status'):
                bars_loader = cached_loader(yahoo_bars_loader())    # the virtual fills read the same bars
            if args.command != 'goal':          # the goal projection reads the ledgers only
                broker = broker or make_broker(args.mode, tpaths, settings, now.date(), env,
                                               read_only=args.command in READ_ONLY or preview,
                                               bars=bars_loader, clock=clock, client_cache=client_cache,
                                               kill_path=args.command == 'kill' and not preview)
                if not core.production and args.mode in ('paper', 'live') and broker is not None:
                    # a dev core trades only its own account, never production's (registry.own_account_refusal)
                    listed = [a.get('account_id') for a in broker.accounts()] if hasattr(broker, 'accounts') \
                        else [broker.account_id()]
                    why = registry.own_account_refusal(core, tpaths.api, args.mode, listed)
                    if why:
                        raise TradeConfigError(why)
                if hasattr(broker, 'priority'):  # the account's rate budget: fast passes give way to the rest
                    broker.priority = RATE_PRIORITY.get(args.command, 'cycle')
                if args.mode == 'live' and args.command in ('cycle', 'fast', 'flatten', 'manual', 'manual-cancel'):
                    require_cash_account(broker)
                if preview:
                    tpaths.create(run_mode)
                    broker = PreviewBroker(broker, tpaths.mode_dir(run_mode) /
                                           f"preview_orders_{now.date():%Y-%m-%d}.json")
            if args.command == 'night':
                print(night.NightTrader(run_mode, settings, tpaths, broker, args.plan_file or tpaths.plan_file(),
                                        holidays=holidays, clock=clock, kill=mode_kill(tpaths, run_mode, env),
                                        throttle=1.0 if args.mode == 'paper' else 0.0).night_cycle())
                return 0
            trader = Trader(run_mode, settings, tpaths, broker, args.plan_file or tpaths.plan_file(),
                            bars_loader=bars_loader if bars_loader is not None else
                            (yahoo_bars_loader() if args.command in ('cycle', 'fast', 'flatten', 'manual', 'manual-cancel')
                             else None),
                            clock=clock, kill=mode_kill(tpaths, run_mode, env),
                            throttle=1.0 if args.mode in ('paper', 'live') else 0.0, session_plans=args.plan_file is None)
            if args.command == 'check':
                print(check_report(args.mode, broker, trader))
            elif args.command == 'cycle' and preview:   # no manual tickets: they are live orders
                print(trader.cycle())
                for ids, res in broker.previews:
                    print(f"  preview {', '.join(ids)}: {res}")
                if not broker.previews:
                    print('  no orders to preview this cycle')
            elif args.command == 'cycle':
                # an error in the SIP cycle (not a broker error) never skips the manual and short traders (PROD 11/20):
                # they still run, and the run exits 2; a broker error and a ledger write failure end it as before
                cycle_failed = False
                try:
                    print(trader.cycle())
                except (BrokerError, TradeConfigError):
                    raise
                except Exception as error:      # noqa: BLE001
                    log.exception("cycle failed: %s", error)
                    print(f"ERROR: cycle: {error}")
                    cycle_failed = True
                try:                            # after the SIP trader's own cycle, which it never holds up
                    print(manual_pass(args, settings, tpaths, broker, clock, env, trader.bars_loader))
                except Exception as error:      # noqa: BLE001 - a manual ticket problem must not fail the cycle
                    log.exception("manual trades failed: %s", error)
                    print(f"manual: failed: {error}")
                if china_short_on(settings) or short_ledger_open(tpaths, run_mode, now.date()):   # the short side
                    try:
                        print(short_side(run_mode, settings, tpaths, broker, clock, trader).cycle())
                    except Exception as error:      # noqa: BLE001 - the short side never fails the long cycle
                        log.exception("short side failed: %s", error)
                        print(f"short: failed: {error}")
                if cycle_failed:
                    return 2
            elif args.command == 'fast':
                print(trader.fast_pass())
            elif args.command in ('manual', 'manual-cancel'):
                print(manual_pass(args, settings, tpaths, broker, clock, env, trader.bars_loader))
            elif args.command == 'flatten':
                print(trader.scheduled_flatten() if args.scheduled else trader.flatten())
                if trader.flatten_incomplete:   # a held ticker left unsold: exit 3, the manager runs it again
                    flatten_rc = FLATTEN_INCOMPLETE_RC
                if china_short_on(settings) or short_ledger_open(tpaths, run_mode, now.date()):
                    st = short_side(run_mode, settings, tpaths, broker, clock, trader)
                    _, flatten_at = risk_end_times(settings)
                    due = datetime.datetime.combine(now.date(), datetime.datetime.strptime(flatten_at, '%H:%M').time()) \
                        - datetime.timedelta(minutes=2)
                    if not args.scheduled or now >= due:
                        print(st.flatten())
            elif args.command == 'goal':
                print(trader.goal_projection())
            elif args.command == 'status':
                print(json.dumps(trader.status(), indent=2, default=str))
            elif args.command == 'kill':
                print(trader.trip(args.reason, flatten=args.flatten))
    except TradeConfigError as error:
        log.error("%s", error)
        print(f"ERROR: {error}")
        return 2
    except BrokerError as error:
        log.error("Broker error: %s", error)
        print(f"BROKER ERROR: {error}")
        return 1
    except LedgerWriteError as error:   # never caught per ticker or per book: the run ends here, loudly
        log.critical("%s", error)
        print(f"ERROR: {error}")
        return 2
    return flatten_rc


def _try_lock(lock) -> bool:
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except BlockingIOError:
        return False


def _sleep(sec: float) -> None:
    import time
    time.sleep(sec)
