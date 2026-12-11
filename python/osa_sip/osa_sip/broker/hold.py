# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The hold trader (docs/automation/osa_hold_trader.md): TAM's swing plans and FAM's long hold plans (python/osa_hold
plan books) turned into orders, inside the SIP trader package but on a path of its own. The day-trade cycle, its flatten and
its ledger code are not touched: the hold trader shares the virtual broker (broker/virtual.py), the dry-run broker,
the ledger record format (broker/ledger.py, so the report's exit labels read it), the kill files and the core gates.

  osa_hold_trader.sh COMMAND --model tam|fam [--core NAME] [--mode off|dry_run|virtual] [--json]
  COMMAND: cycle | stops | status | results | replay --from YYYY-MM-DD [--to ...] [--out DIR] [--bars-file F] |
           kill | unkill | agent --point P (a Claude_AI dev hold core: cores/hold_agent.py)

Cores are today's hold cores (automate/osa_hold_core.sh): main trades on the main data root, a dev core on its own
root under DEV's data root, $OSA_DEV_DATA/cores/hold/<model>/<core> (its own plan book, account, book and ledgers;
12/04/2026: never production's cores/ folder). osa_prod's
cpp/osa_hold/hold_trader.h (cpp/bin/osa_hold_trader) is the C++ twin, byte-equal on the same plan book and bars.

Modes: off (default: nothing), dry_run (no broker at all) and virtual (the core's own simulated account). paper and
live are refused for holds in this version.

The plan book (screeners/<model>/reports/<model>_plans.json) stays the model's view; the trader keeps its own book of
what actually filled, trading/<api>/<mode>/hold_<model>/book.json, with a daily ledger beside it
(<day>.jsonl, the SIP trader's record format: placed / status / cancel / stop_level / plan_exit, each order
intent with position_side long, model and plan_id). Only the top 10's plans trade (the model's main book; watch
lists stay analysis), and only plans issued from the book's start day (the owner's decision: clean results).

How a plan becomes orders (the plan doc's table; every order DAY, re-placed each trading day):
  entry      limit buy at entry_high (never over the last price + 1 %) for entry_weight of the planned dollars,
             from entry_at (09:35) until the plan's buy-by
  adds       limit buys of each add's weight at its level, daily, only until Sell 1 fills
  sells      limit sells of each target's part of what is held then (Sell 1 a third, Sell 2 half of the rest,
             Sell 3 the rest), daily once the entry filled; re-placed when the shares held change
  TAM stop   trader-watched: a closed 5 minute bar whose low is at or under the stop sells everything (a STOP_LOSS
             sell from that bar in virtual: an overnight gap fills at the open less the slippage); checked from
             09:30 by every stop watch pass (osa_hold_manager runs them through SIP's busy windows)
  FAM stop   a weekly close below: Friday from fam_stop_at (15:50), a market sell when the last price is under it
  break-even after the trader's own Sell 1 fills, the TAM stop moves up to the average cost (+ a hair)
  SELL warning, time stop, max hold (the model closed the plan), or the plan's max hold passed: sell what is left
  buy-by passed, or the plan cancelled / expired before a fill: cancel the open buys

Capital: plan_dollars a plan ($2,500), at most max_open_plans (10) open plans, max_exposure ($25,000); buys only
with settled cash net of the working buys (T+1: a cash account never sells shares bought with unsettled funds,
so no good-faith violation can happen). Client order ids "ost" (TAM) and "osf" (FAM) + yymmdd + ticker + leg.
SIP's flatten never touches them: they live in their own account and ledgers.

Everything here is standard library + pandas (bars), no broker API.
"""

from __future__ import annotations

import argparse
import dataclasses
import datetime
import fcntl
import hashlib
import json
import logging
import math
import os
import re
import tempfile
from pathlib import Path

from .base import BrokerError, DryRunBroker
from .ledger import Ledger
from .virtual import VirtualBroker, VirtualModel, hold_account_path

log = logging.getLogger('osa_sip.broker.hold')

MODELS = {'tam': {'prefix': 'ost', 'stop_rule': 'low', 'label': 'TAM'},
          'fam': {'prefix': 'osf', 'stop_rule': 'weekly_close', 'label': 'FAM'}}
HOLD_MODES = ('off', 'dry_run', 'virtual')
REFUSED_MODES = ('paper', 'live')
COMMANDS = ('cycle', 'stops', 'status', 'results', 'replay', 'kill', 'unkill', 'agent')
OPEN, CLOSE = datetime.time(9, 30), datetime.time(16, 0)
BAR = datetime.timedelta(minutes=5)
WORKING = ('PLACED', 'SUBMITTED', 'PENDING', 'PARTIAL_FILLED')
FEE = 0.0005                   # the break-even stop sits a hair over the average cost (osa_hold plans.FEE)
MAX_CLIENT_ID = 40
SELL_OUT_STATUSES = ('STOPPED', 'SOLD')        # a model close that sells whatever is left
NO_FILL_STATUSES = ('CANCELLED', 'EXPIRED')    # a model close before an entry


class HoldError(Exception):
    """A refused mode or a bad setting."""


@dataclasses.dataclass
class HoldSettings:
    virtual_cash: float = 25000.0       # each model's own virtual account (the owner's decision)
    plan_dollars: float = 2500.0        # the full planned size of one plan
    max_open_plans: int = 10
    max_exposure: float = 25000.0       # the cost of what is held plus the working buys
    start_day: str = ''                 # YYYY-MM-DD: plans issued from this day trade ('' = the book's first day)
    entry_at: str = '09:35'             # entries, adds and sells are placed from this time
    cycle_until: str = '15:50'          # the last time a cycle places entries
    fam_stop_at: str = '15:50'          # FAM: the Friday weekly-close stop check
    min_price: float = 1.0
    buy_pad_pct: float = 1.0            # an entry limit is never more than this over the last price
    sell_pad_pct: float = 1.0           # a target under the market sells at most this under the last price
    virtual: dict = dataclasses.field(default_factory=dict)    # virtual fill model knobs (VirtualModel names)
    agent: dict = dataclasses.field(default_factory=dict)      # a Claude_AI hold core's agent (cores/hold_agent.py)
    owner: str = ''                     # the core's owner: the website shows a dev core on its owner's login page
    macro: dict = dataclasses.field(default_factory=dict)      # the macro events block (osa_macro/hold.py); off by default

    @classmethod
    def load(cls, path: Path | None, overrides: dict | None = None) -> 'HoldSettings':
        data = {}
        if path is not None and Path(path).exists():
            try:
                data = json.loads(Path(path).read_text())
            except ValueError as error:
                raise HoldError(f"cannot read {path}: {error}") from error
        data.update(overrides or {})
        names = {f.name for f in dataclasses.fields(cls)}
        unknown = sorted(set(data) - names)
        if unknown:
            raise HoldError(f"unknown hold settings: {', '.join(unknown)}")
        s = cls(**data)
        if s.plan_dollars <= 0 or s.max_open_plans < 1 or s.virtual_cash <= 0:
            raise HoldError("plan_dollars, max_open_plans and virtual_cash must be positive")
        bad = set(s.virtual) - {f.name for f in dataclasses.fields(VirtualModel)}
        if bad:
            raise HoldError(f"unknown virtual knobs: {', '.join(sorted(bad))}")
        if s.macro:
            mh = macro_module()
            try:
                mh.config({'macro': s.macro})
            except mh.MacroConfigError as error:
                raise HoldError(str(error)) from error
        return s


def macro_module():
    """osa_macro.hold (python/osa_macro, standard library): the macro events' advice for the hold side."""
    import sys
    path = str(Path(__file__).resolve().parents[3] / 'osa_macro')
    if path not in sys.path:
        sys.path.insert(0, path)
    from osa_macro import hold as mh
    return mh


def hhmm(text: str) -> datetime.time:
    h, m = str(text).split(':')
    return datetime.time(int(h), int(m))


def naive_et(t) -> datetime.datetime:
    """A naive US Eastern datetime from an aware / naive datetime or an ISO text."""
    if isinstance(t, str):
        t = datetime.datetime.fromisoformat(t)
    if t.tzinfo is not None:
        try:
            from zoneinfo import ZoneInfo
            t = t.astimezone(ZoneInfo('America/New_York'))
        except ImportError:
            pass
        t = t.replace(tzinfo=None)
    return t


def client_order_id(prefix: str, day: datetime.date, ticker: str, leg: str, n: int = 0) -> str:
    """'ost' / 'osf' + yymmdd + ticker + leg (+ 'r<n>' for a re-placement the same day)."""
    clean = re.sub(r'[^A-Z0-9]', '', ticker.upper())
    cid = f"{prefix}{day:%y%m%d}{clean}{leg}" + (f"r{n}" if n else '')
    if len(cid) > MAX_CLIENT_ID:
        cid = f"{prefix}{day:%y%m%d}" + hashlib.sha1(cid.encode()).hexdigest()[:MAX_CLIENT_ID - 9]
    return cid


# ------------------------------------------------------------------------------------------------
# Paths
# ------------------------------------------------------------------------------------------------

@dataclasses.dataclass
class HoldPaths:
    """root: the core's data root (the main root for production); plans_root: where the model's plan book is
    (the same root: a core trades its own plans)."""
    root: Path
    model: str
    mode: str
    api: str = 'webull'
    production: bool = True

    @property
    def dir(self) -> Path:
        return self.root / 'trading' / self.api / self.mode / f'hold_{self.model}'

    @property
    def book(self) -> Path:
        return self.dir / 'book.json'

    def ledger(self, day) -> Path:
        return self.dir / f"{day:%Y-%m-%d}.jsonl"

    @property
    def lock(self) -> Path:
        return self.dir / 'hold.lock'

    @property
    def kill_all(self) -> Path:
        return self.root / 'trading' / 'KILL'

    @property
    def kill(self) -> Path:
        return self.root / 'trading' / f'KILL_hold_{self.model}'

    @property
    def settings(self) -> Path:
        return self.root / 'trading' / f'hold_settings_{self.model}.json'

    @property
    def account(self) -> Path:
        return hold_account_path(self.root, self.api, self.model, self.production)

    @property
    def plans(self) -> Path:
        return self.root / 'screeners' / self.model / 'reports' / f'{self.model}_plans.json'

    @property
    def manual(self) -> Path:
        """The owner's manual tickets (11/30/2026 "We need the manual traders for TAM and FAM"): plans in the model
        book's shape with "manual": true and a fixed "shares" (automate/osa_hold_manual.py writes them)."""
        return self.root / 'trading' / f'hold_manual_{self.model}.json'


def load_manual(path: Path) -> list[dict]:
    """The manual tickets of a dev hold core (none when the file is missing or unreadable)."""
    try:
        doc = json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return []
    tickets = doc.get('tickets') if isinstance(doc, dict) else None
    return [t for t in tickets if isinstance(t, dict) and 'id' in t] if isinstance(tickets, list) else []


def check_hold_mode(mode: str, env=None) -> None:
    """off, dry_run and virtual only (paper and live refused for holds in this version); OSA_TRADING_DISABLED
    stops everything as for SIP."""
    env = os.environ if env is None else env
    if mode in REFUSED_MODES:
        raise HoldError(f"--mode {mode} is refused for holds in this version (off, dry_run, virtual only)")
    if mode not in HOLD_MODES:
        raise HoldError(f"unknown mode {mode!r}")
    if env.get('OSA_TRADING_DISABLED', '').strip() not in ('', '0'):
        raise HoldError("OSA_TRADING_DISABLED is set")


# ------------------------------------------------------------------------------------------------
# Plans as of a time (the model's plan book; levels are fixed at issue, every change carries its time)
# ------------------------------------------------------------------------------------------------

def load_plans(path: Path) -> list[dict]:
    """Every plan of the model's main (top 10) book, active and closed."""
    try:
        book = json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return []
    return list((book.get('active') or {}).values()) + list(book.get('closed') or [])


def plan_view(plan: dict, now: datetime.datetime) -> dict:
    """What the trader may know of a plan at `now`: issued yet, closed yet (status, reason), its fixed levels."""
    issued = naive_et(plan['issued'])
    closed = naive_et(plan['closed']) if plan.get('closed') else None
    known_closed = closed is not None and closed <= now
    return {'issued': issued, 'known': issued <= now, 'closed': known_closed,
            'status': plan.get('status') if known_closed else 'ACTIVE',
            'close_reason': plan.get('close_reason', '') if known_closed else '',
            'entry_by': naive_et(plan['entry_by']), 'max_hold': naive_et(plan['max_hold']),
            'stop': float(plan['stop']), 'stop_rule': plan.get('stop_rule', 'low')}


# ------------------------------------------------------------------------------------------------
# The trader
# ------------------------------------------------------------------------------------------------

def empty_book(model: str, core: str, mode: str) -> dict:
    return {'version': 1, 'model': model, 'core': core, 'mode': mode, 'start_day': '', 'positions': {},
            'closed': [], 'skipped': {}, 'checked': ''}


class HoldTrader:
    """One model's hold trader on one core and mode. broker: a VirtualBroker / DryRunBroker; bars(symbol) -> 5
    minute bars (tz-aware or naive US Eastern); clock() -> naive US Eastern now."""

    def __init__(self, model: str, paths: HoldPaths, settings: HoldSettings, broker, bars=None, clock=None,
                 core: str = 'main', plans=None, agent=None):
        if model not in MODELS:
            raise HoldError(f"unknown hold model {model!r}")
        self.model, self.paths, self.s, self.broker = model, paths, settings, broker
        self.prefix = MODELS[model]['prefix']
        self.bars_fn = bars
        self.clock = clock or (lambda: naive_et(datetime.datetime.now().astimezone()))
        self.core = core
        self.plans_fn = plans or (lambda: load_plans(paths.plans))
        if not paths.production:        # a dev core's manual tickets trade beside its plans (main: none)
            base = self.plans_fn
            self.plans_fn = lambda: base() + load_manual(paths.manual)
        # a Claude_AI hold core's controls: agent(now, plans, book) -> HoldControls; None = the model's plans as they are
        self.agent_fn = agent
        self.ctl = None
        self._bars: dict = {}
        self.book = self._load_book()
        # the macro events (docs/automation/osa_macro.md, TAM / FAM hold side): off unless the hold settings' macro
        # block is enabled; shadow logs the advice (macro_advice ledger lines), on acts on it (only ever more careful)
        self.macro_cfg, self.macro_mode, self.macro_doc = None, 'off', None
        if settings.macro:
            mh = macro_module()
            self.macro_cfg = mh.config({'macro': settings.macro})
            self.macro_mode = mh.active(self.macro_cfg)

    # ---- state ----
    def now(self) -> datetime.datetime:
        return naive_et(self.clock())

    def _load_book(self) -> dict:
        p = self.paths.book
        if p.exists():
            try:
                book = json.loads(p.read_text())
            except ValueError as error:
                raise HoldError(f"cannot read the hold book {p}: {error}") from error
            if book.get('model') != self.model or book.get('core') != self.core:
                raise HoldError(f"hold book {p} belongs to {book.get('model')}/{book.get('core')}, not "
                                f"{self.model}/{self.core}")
            return book
        return empty_book(self.model, self.core, self.paths.mode)

    def save(self) -> None:
        self.paths.dir.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.paths.dir, prefix='.book.', suffix='.tmp')
        try:
            with os.fdopen(fd, 'w') as f:
                json.dump(self.book, f, indent=1, sort_keys=True, default=str)
            os.replace(tmp, self.paths.book)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

    def ledger(self, now=None) -> Ledger:
        now = now or self.now()
        return Ledger(self.paths.ledger(now.date()), clock=lambda: now)

    def killed(self) -> str:
        for p in (self.paths.kill_all, self.paths.kill):
            if p.exists():
                return str(p)
        return ''

    # ---- bars and prices ----
    def bars(self, ticker: str):
        import pandas as pd
        if ticker not in self._bars:
            frame = pd.DataFrame()
            if self.bars_fn is not None:
                try:
                    got = self.bars_fn(ticker)
                    if got is not None and not got.empty:
                        frame = got.copy()
                        if frame.index.tz is not None:
                            frame.index = frame.index.tz_convert('America/New_York').tz_localize(None)
                except Exception as error:      # noqa: BLE001 - no bars: no stop watch, no price this pass
                    log.warning("%s: no bars (%s)", ticker, error)
            self._bars[ticker] = frame
        return self._bars[ticker]

    def closed_bars(self, ticker: str, since: datetime.datetime, now: datetime.datetime):
        """Regular-session 5 minute bars that started at or after `since` and closed by `now`."""
        b = self.bars(ticker)
        if b.empty:
            return b
        idx = b.index
        mask = (idx >= since) & (idx + BAR <= now) & (idx.time >= OPEN) & (idx.time < CLOSE)
        return b[mask]

    def last_price(self, ticker: str, now: datetime.datetime) -> float | None:
        b = self.bars(ticker)
        if b.empty:
            return None
        done = b[b.index + BAR <= now]
        return float(done['Close'].iloc[-1]) if len(done) else None

    # ---- orders ----
    def _intent(self, pos: dict, leg: str, side: str, kind: str, qty: int, now, limit=None, stop=None,
                purpose='entry', fill_from=None) -> dict:
        n = pos.setdefault('versions', {}).get(f"{now:%Y%m%d}{leg}", 0)
        pos['versions'][f"{now:%Y%m%d}{leg}"] = n + 1
        cid = client_order_id(self.prefix, now.date(), pos['ticker'], leg, n)
        intent = {'client_order_id': cid, 'ticker': pos['ticker'], 'side': side, 'purpose': purpose, 'leg': leg,
                  'order_type': kind, 'quantity': int(qty), 'limit_price': limit, 'stop_price': stop,
                  'combo_type': 'NORMAL', 'combo_id': '', 'session': 'CORE', 'time_in_force': 'DAY',
                  'position_side': 'long', 'model': self.model, 'plan_id': pos['plan_id'], 'core': self.core}
        if fill_from is not None:
            intent['fill_from'] = fill_from.isoformat(timespec='seconds')
        return intent

    @staticmethod
    def _broker_order(intent: dict) -> dict:
        o = {'client_order_id': intent['client_order_id'], 'combo_type': 'NORMAL', 'symbol': intent['ticker'],
             'instrument_type': 'EQUITY', 'market': 'US', 'order_type': intent['order_type'], 'side': intent['side'],
             'quantity': str(int(intent['quantity'])), 'entrust_type': 'QTY', 'time_in_force': 'DAY',
             'support_trading_session': 'CORE'}
        if intent.get('limit_price') is not None:
            o['limit_price'] = f"{intent['limit_price']:.4f}" if intent['limit_price'] < 1 else \
                f"{intent['limit_price']:.2f}"
        if intent.get('stop_price') is not None:
            o['stop_price'] = f"{intent['stop_price']:.2f}"
        if intent.get('fill_from'):
            o['fill_from'] = intent['fill_from']
        return o

    def place(self, pos: dict, intent: dict, now, ledger: Ledger) -> bool:
        try:
            got = self.broker.place([self._broker_order(intent)])
        except BrokerError as error:
            ledger.append('reject', ticker=intent['ticker'], client_order_id=intent['client_order_id'],
                          side=intent['side'], order_type=intent['order_type'], price=intent.get('limit_price'),
                          message=str(error), model=self.model, plan_id=pos['plan_id'], counts=False)
            log.warning("%s %s refused: %s", intent['ticker'], intent['leg'], error)
            return False
        ledger.append('placed', intent=intent, order_id=(got or {}).get('order_id'))
        pos['orders'][intent['client_order_id']] = {
            'leg': intent['leg'], 'side': intent['side'], 'type': intent['order_type'], 'qty': int(intent['quantity']),
            'limit': intent.get('limit_price'), 'stop': intent.get('stop_price'), 'day': now.date().isoformat(),
            'status': 'SUBMITTED', 'filled_qty': 0, 'filled_price': None,
            'placed': now.isoformat(timespec='seconds')}
        return True

    def cancel(self, pos: dict, cid: str, ledger: Ledger, why: str) -> None:
        o = pos['orders'][cid]
        try:
            self.broker.cancel(cid)
        except BrokerError as error:
            log.warning("%s cancel %s: %s", pos['ticker'], cid, error)
        self._sync_order(pos, cid, ledger)
        if o['status'] in WORKING:
            o['status'] = 'CANCELLED'
            ledger.append('cancel', client_order_id=cid, ticker=pos['ticker'], reason=why, model=self.model)

    def working(self, pos: dict, side: str | None = None, legs=None) -> list[str]:
        return [cid for cid, o in pos['orders'].items() if o['status'] in WORKING
                and (side is None or o['side'] == side) and (legs is None or o['leg'] in legs)]

    def _detail(self, cid: str) -> dict:
        """The broker's view of one order. The virtual broker was just synced (sync / place): its account state is
        read directly, so a pass costs one fill walk, not one per order."""
        if isinstance(self.broker, VirtualBroker) and getattr(self, '_synced', False):
            o = self.broker.state['orders'].get(cid)
            return self.broker._detail(cid, o) if o else {}
        return self.broker.order(cid) or {}

    def _sync_order(self, pos: dict, cid: str, ledger: Ledger) -> None:
        o = pos['orders'][cid]
        try:
            d = self._detail(cid)
        except BrokerError as error:
            log.warning("%s order %s: %s", pos['ticker'], cid, error)
            return
        filled = float(d.get('filled_qty') or 0)
        status = d.get('status') or o['status']
        delta = filled - float(o['filled_qty'] or 0)
        if delta > 0 and d.get('filled_price') is not None:
            price = float(d['filled_price'])
            # the new shares at the order's average price: (new average x all) - (old average x old)
            old_value = float(o['filled_qty'] or 0) * float(o['filled_price'] or 0)
            value = filled * price - old_value
            if o['side'] == 'BUY':
                pos['shares'] += int(round(delta))
                pos['cost'] = round(pos['cost'] + value, 4)
                pos['bought_value'] = round(pos.get('bought_value', 0.0) + value, 4)
                if pos['status'] == 'waiting':
                    pos['status'] = 'open'
                    pos['entered'] = self.now().isoformat(timespec='seconds')
                    # the stop watch starts with the entry order's first bar (a bar that fills the entry and
                    # reaches the stop counts as the stop)
                    placed = naive_et(o.get('placed') or pos['entered'])
                    pos.setdefault('stop_checked', placed.replace(minute=placed.minute - placed.minute % 5, second=0,
                                                                  microsecond=0).isoformat())
                if o['leg'].startswith('a'):
                    pos.setdefault('adds_filled', []).append(o['leg'])
            else:
                avg = pos['cost'] / pos['shares'] if pos['shares'] else 0.0
                n = min(int(round(delta)), pos['shares'])
                pos['shares'] -= n
                pos['cost'] = round(pos['cost'] - avg * n, 4) if pos['shares'] else 0.0
                pos['proceeds'] = round(pos.get('proceeds', 0.0) + value, 4)
                pos['realized'] = round(pos.get('realized', 0.0) + value - avg * n, 4)
                if o['leg'].endswith('t'):
                    pos.setdefault('targets_sold', []).append(o['leg'])
            o['filled_qty'], o['filled_price'] = filled, float(d['filled_price'])
        if status != o['status'] or delta > 0:
            ledger.append('status', client_order_id=cid, ticker=pos['ticker'], status=status, filled_qty=filled,
                          filled_price=d.get('filled_price'), model=self.model)
        o['status'] = status

    def sync(self, now, ledger: Ledger) -> None:
        prices = {}
        for pos in self.book['positions'].values():
            p = self.last_price(pos['ticker'], now)
            if p:
                prices[pos['ticker']] = p
        if isinstance(self.broker, DryRunBroker):
            self.broker.update_prices(prices, now)
        elif hasattr(self.broker, 'update_prices'):
            self.broker.update_prices(prices)
        self._synced = True
        for pos in self.book['positions'].values():
            for cid, o in list(pos['orders'].items()):
                if o['status'] in WORKING:
                    self._sync_order(pos, cid, ledger)
                    if o['status'] in WORKING and o['day'] < now.date().isoformat():
                        o['status'] = 'CANCELLED'          # a DAY order of an earlier day expired at its close
            if pos['shares'] > 0 and pos.get('first_target_done') is None and \
                    any(leg == 'x1t' for leg in pos.get('targets_sold', [])):
                pos['first_target_done'] = now.isoformat(timespec='seconds')
                if MODELS[self.model]['stop_rule'] == 'low' and pos.get('breakeven_after', 1):
                    be = round(pos['cost'] / pos['shares'] * (1 + FEE), 4)
                    if be > pos['stop']:
                        pos['stop'] = be
                        ledger.append('stop_level', ticker=pos['ticker'], stop_price=be, model=self.model,
                                      note='Target 1 filled: stop to cost')

    # ---- the stop watch ----
    def stops(self, now=None) -> list[str]:
        """The light pass: the watched stops only (TAM: a 5 minute low at or under the stop; FAM: Friday's
        weekly-close check). Its only action is a sell. Returns the tickers sold."""
        now = now or self.now()
        ledger = self.ledger(now)
        if self.killed():
            return []
        self.sync(now, ledger)
        sold = self._stop_watch(now, ledger)
        self.book['checked'] = now.isoformat(timespec='seconds')
        self.save()
        return sold

    def _stop_watch(self, now, ledger) -> list[str]:
        sold = []
        opened = datetime.datetime.combine(now.date(), OPEN)
        for pos in self.book['positions'].values():
            if pos['shares'] <= 0 or pos.get('exiting'):
                continue
            stop = float(pos['stop'])
            if MODELS[self.model]['stop_rule'] == 'low':
                since = max(opened, naive_et(pos['stop_checked'])) if pos.get('stop_checked') else opened
                bars = self.closed_bars(pos['ticker'], since, now)
                hit = bars[bars['Low'] <= stop] if len(bars) else bars
                if len(bars):
                    pos['stop_checked'] = (bars.index[-1] + BAR).isoformat()
                if len(hit):
                    t = hit.index[0].to_pydatetime()
                    self._exit_all(pos, now, ledger, f"stop {stop:.2f} hit ({t:%H:%M} bar low "
                                   f"{float(hit['Low'].iloc[0]):.2f})", stop_from=t, event='ext_stop')
                    sold.append(pos['ticker'])
            elif now.weekday() == 4 and now.time() >= hhmm(self.s.fam_stop_at) and now.time() < CLOSE:
                if pos.get('weekly_checked') == now.date().isoformat():
                    continue
                pos['weekly_checked'] = now.date().isoformat()
                last = self.last_price(pos['ticker'], now)
                if last is not None and last < stop:
                    self._exit_all(pos, now, ledger, f"weekly close {last:.2f} under the stop {stop:.2f}",
                                   event='ext_stop')
                    sold.append(pos['ticker'])
        return sold

    def _exit_all(self, pos, now, ledger, reason, stop_from=None, event='plan_exit') -> None:
        """Cancel every working order of the position and sell what it holds: a STOP_LOSS from the bar that crossed
        the stop (virtual: fill_from), else a market sell."""
        for cid in self.working(pos):
            self.cancel(pos, cid, ledger, 'exit: ' + reason)
        if pos['shares'] <= 0:
            return
        if event == 'ext_stop':
            ledger.append('ext_stop', ticker=pos['ticker'], stop=pos['stop'], reason=reason, model=self.model,
                          plan_id=pos['plan_id'])
        else:
            ledger.append('plan_exit', ticker=pos['ticker'], reason=reason, model=self.model, plan_id=pos['plan_id'],
                          exit_plan='hold')
        if stop_from is not None and isinstance(self.broker, VirtualBroker):
            intent = self._intent(pos, 'x1s', 'SELL', 'STOP_LOSS', pos['shares'], now, stop=float(pos['stop']),
                                  purpose='exit', fill_from=stop_from)
        else:
            intent = self._intent(pos, 'xs', 'SELL', 'MARKET', pos['shares'], now, purpose='exit')
        if self.place(pos, intent, now, ledger):
            pos['exiting'] = reason
            if isinstance(self.broker, VirtualBroker):
                self.broker.update_prices({})          # the stop's bars are closed already: fill it now
            self._sync_order(pos, intent['client_order_id'], ledger)

    # ---- the cycle ----
    def cycle(self, now=None) -> dict:
        """Sync, the stop watch, the plan exits, then (from entry_at to cycle_until) the day's entries, adds and
        sells. Returns a short summary."""
        now = now or self.now()
        out = {'time': now.isoformat(timespec='seconds'), 'placed': 0, 'killed': self.killed()}
        if not self.book.get('start_day'):
            self.book['start_day'] = self.s.start_day or now.date().isoformat()
        if out['killed']:
            log.warning("hold %s: killed (%s), nothing placed", self.model, out['killed'])
            return out
        if now.weekday() >= 5 or not (OPEN <= now.time() < CLOSE):
            self.save()
            return out
        ledger = self.ledger(now)
        self.sync(now, ledger)
        self._stop_watch(now, ledger)
        plans = {p['id']: p for p in self.plans_fn()}
        placed_before = sum(len(p['orders']) for p in self.book['positions'].values())
        self.ctl = None
        if self.agent_fn is not None:
            try:
                self.ctl = self.agent_fn(now, list(plans.values()), self.book)
            except Exception as error:      # noqa: BLE001 - the agent never stops the trader: the plans as they are
                log.warning("hold %s: agent controls not read (%s): the plans as they are", self.model, error)
            if self.ctl is not None:
                self._agent_tighten(now, ledger)
        self.macro_doc = macro_module().default_doc() if self.macro_mode != 'off' else None
        if self.macro_mode != 'off':
            self._macro_hold(plans, now, ledger)
        self._plan_exits(plans, now, ledger)
        if hhmm(self.s.entry_at) <= now.time() <= hhmm(self.s.cycle_until):
            self._adopt(plans, now, ledger)
            for pos in list(self.book['positions'].values()):
                self._day_orders(pos, plans.get(pos['plan_id']), now, ledger)
        self._retire(now)
        out['placed'] = sum(len(p['orders']) for p in self.book['positions'].values()) - placed_before
        self.book['checked'] = now.isoformat(timespec='seconds')
        self.save()
        return out

    def _plan_exits(self, plans, now, ledger) -> None:
        for pos in self.book['positions'].values():
            plan = plans.get(pos['plan_id'])
            if pos.get('exiting'):
                continue
            view = plan_view(plan, now) if plan else None
            if pos['shares'] > 0:
                why = ''
                if view is None:
                    why = 'the plan is gone from the model book'
                elif view['closed'] and view['status'] in SELL_OUT_STATUSES:
                    why = view['close_reason']
                elif view['closed'] and view['status'] in NO_FILL_STATUSES:
                    why = view['close_reason']
                elif now >= view['max_hold']:
                    why = f"max hold {view['max_hold']:%Y-%m-%d} reached"
                elif self.ctl is not None and pos['ticker'] in self.ctl.max_hold and \
                        now.date().isoformat() >= self.ctl.max_hold[pos['ticker']]:
                    why = f"agent: max hold shortened to {self.ctl.max_hold[pos['ticker']]}"
                if why:
                    self._exit_all(pos, now, ledger, why)
            elif pos['status'] == 'waiting':
                why = ''
                if view is None or view['closed']:
                    why = view['close_reason'] if view else 'the plan is gone from the model book'
                elif now > view['entry_by']:
                    why = 'buy-by passed'
                if why:
                    for cid in self.working(pos, 'BUY'):
                        self.cancel(pos, cid, ledger, why)
                    if not self.working(pos):
                        pos['status'] = 'done'
                        pos['close_reason'] = why

    def _open_count(self) -> int:
        return sum(1 for p in self.book['positions'].values() if p['status'] in ('waiting', 'open'))

    def _exposure(self) -> float:
        held = sum(p['cost'] for p in self.book['positions'].values())
        working = sum(o['qty'] * float(o['limit'] or 0) for p in self.book['positions'].values()
                      for o in p['orders'].values() if o['status'] in WORKING and o['side'] == 'BUY')
        return held + working

    def _adopt(self, plans, now, ledger) -> None:
        """New plans of the model's top 10 book: issued from the start day, known by now, still active."""
        start = datetime.date.fromisoformat(self.book['start_day'])
        mine = {p['plan_id'] for p in self.book['positions'].values()} | {c['plan_id'] for c in self.book['closed']}
        fresh = sorted((p for p in plans.values() if p['id'] not in mine and p['id'] not in self.book['skipped']),
                       key=lambda p: (p['issued'], -(p.get('score') or 0)))
        for plan in fresh:
            view = plan_view(plan, now)
            if not view['known'] or view['issued'].date() < start or view['closed'] or now > view['entry_by']:
                continue
            if self.ctl is not None and plan['product'] in self.ctl.drop:
                self._skip(plan, ledger, f"agent: dropped in review ({self.ctl.drop[plan['product']]})")
                continue
            manual = bool(plan.get('manual'))  # the owner's ticket: never held back by the plan count
            if not manual and self._open_count() >= self.s.max_open_plans:
                self._skip(plan, ledger, f"{self.s.max_open_plans} plans open already")
                continue
            if any(p['ticker'] == plan['product'] and p['status'] in ('waiting', 'open')
                   for p in self.book['positions'].values()):
                self._skip(plan, ledger, 'the ticker is held by another plan')
                continue
            self.book['positions'][plan['id']] = {
                'plan_id': plan['id'], 'ticker': plan['product'], 'issued': plan['issued'], 'adopted':
                now.isoformat(timespec='seconds'), 'status': 'waiting', 'shares': 0, 'cost': 0.0, 'proceeds': 0.0,
                'realized': 0.0, 'stop': float(plan['stop']),
                'plan_stop': float(plan['stop']), 'breakeven_after': plan.get('breakeven_after'),
                'orders': {}, 'targets_sold': [], 'adds_filled': [], 'side': 'long', 'model': self.model}
            if manual:
                self.book['positions'][plan['id']]['manual'] = True
            ledger.append('hold_adopt', ticker=plan['product'], plan_id=plan['id'], model=self.model,
                          entry_low=plan['entry_low'], entry_high=plan['entry_high'], entry_by=plan['entry_by'],
                          stop=plan['stop'], side='long')

    def _skip(self, plan, ledger, why) -> None:
        self.book['skipped'][plan['id']] = why
        ledger.append('hold_skip', ticker=plan['product'], plan_id=plan['id'], model=self.model, reason=why)

    def _day_orders(self, pos, plan, now, ledger) -> None:
        """Today's DAY orders of one position, placed once a day (and re-placed when the shares held change)."""
        if plan is None or pos['status'] not in ('waiting', 'open') or pos.get('exiting'):
            return
        view = plan_view(plan, now)
        last = self.last_price(pos['ticker'], now)
        today = now.date().isoformat()
        ctl = self.ctl
        held_back = ctl is not None and pos['ticker'] in ctl.hold
        size = min(1.0, ctl.sizes.get(pos['ticker'], 1.0)) if ctl is not None else 1.0
        placed_today = {o['leg'] for o in pos['orders'].values() if o['day'] == today}
        macro_wait, macro_factor = self._macro_entry(pos, plan, view, now, ledger)
        size *= macro_factor
        # entry
        if pos['status'] == 'waiting' and 'e' not in placed_today and now <= view['entry_by'] and not view['closed']:
            if last is None or last < self.s.min_price or last <= pos['stop']:
                return
            if held_back or macro_wait:
                return
            limit = round(min(float(plan['entry_high']), last * (1 + self.s.buy_pad_pct / 100)), 2)
            qty = math.floor(self.s.plan_dollars * float(plan.get('entry_weight', 0.5)) * size / limit)
            if plan.get('manual') and plan.get('shares'):      # the owner's ticket: its own shares
                qty = int(plan['shares'])
            if qty >= 1 and self._buy_ok(qty * limit, ledger, pos):
                self.place(pos, self._intent(pos, 'e', 'BUY', 'LIMIT', qty, now, limit=limit), now, ledger)
            return
        if pos['status'] != 'open' or pos['shares'] <= 0:
            return
        # adds, only until Sell 1 fills
        if not pos.get('targets_sold') and not held_back and not macro_wait:
            for i, add in enumerate(plan.get('adds') or [], start=1):
                leg = f"a{i}"
                if leg in pos.get('adds_filled', []) or leg in placed_today:
                    continue
                limit = round(float(add['price']), 2)
                if last is not None and limit > last * (1 + self.s.buy_pad_pct / 100):
                    continue
                qty = math.floor(self.s.plan_dollars * float(add['weight']) * size / limit)
                if qty >= 1 and self._buy_ok(qty * limit, ledger, pos):
                    self.place(pos, self._intent(pos, leg, 'BUY', 'LIMIT', qty, now, limit=limit), now, ledger)
        elif pos.get('targets_sold'):
            for cid in self.working(pos, 'BUY'):
                self.cancel(pos, cid, ledger, 'Sell 1 filled: no more adds')
        # sells: each target's part of what is held now; re-placed when the shares changed (not while an exit sell -
        # a trim or a stop - is working: its shares are spoken for)
        if self.working(pos, 'SELL', legs={'xs', 'x1s'}):
            return
        sells = self.working(pos, 'SELL')
        if sells and pos.get('sells_for') == pos['shares']:
            return
        for cid in sells:
            self.cancel(pos, cid, ledger, 'sells re-placed for the shares held')
        left = pos['shares']
        targets = plan.get('targets') or []
        for i, t in enumerate(targets, start=1):
            leg = f"x{i}t"
            if leg in pos.get('targets_sold', []):
                continue
            last_target = all(f"x{j}t" in pos.get('targets_sold', []) for j in range(i + 1, len(targets) + 1))
            qty = left if last_target else int(round(left * float(t['part'])))
            if qty < 1:
                continue
            limit = float(t['price'])
            lowered = (ctl.targets.get(pos['ticker']) or []) if ctl is not None else []
            if i - 1 < len(lowered):
                limit = min(limit, float(lowered[i - 1]))        # the agent may only lower a target
            if last is not None:
                limit = max(limit, last * (1 - self.s.sell_pad_pct / 100))
            if self.place(pos, self._intent(pos, leg, 'SELL', 'LIMIT', qty, now, limit=round(limit, 2),
                                            purpose='exit'), now, ledger):
                left -= qty
        pos['sells_for'] = pos['shares']
        pos['sells_targets'] = list((ctl.targets.get(pos['ticker']) or []) if ctl is not None else [])

    # ---- the macro events (osa_macro/hold.py): entry stage (plan / trading) and hold stage (warnings / follow) ----
    def _macro_log(self, pos, stage, adv, now, ledger) -> bool:
        """One macro_advice ledger line per position, stage, advice and day; True when it is new."""
        key = f"{now:%Y-%m-%d}:{stage}:{adv['action']}:{adv['event']}"
        seen = pos.setdefault('macro_logged', [])
        if key in seen:
            return False
        seen.append(key)
        del seen[:-20]
        ledger.append('macro_advice', ticker=pos['ticker'], plan_id=pos['plan_id'], model=self.model, stage=stage,
                      action=adv['action'], factor=adv.get('factor', 1.0), macro_event=adv['event'], reason=adv['reason'],
                      mode=self.macro_mode)
        return True

    def _macro_entry(self, pos, plan, view, now, ledger) -> tuple[bool, float]:
        """(wait for the release, size factor) for today's buys; shadow: logged only."""
        if self.macro_mode == 'off':
            return False, 1.0
        adv = macro_module().entry_advice(self.macro_cfg, view['entry_by'].date(), now, plan, self.macro_doc)
        if adv['action'] == 'none':
            return False, 1.0
        self._macro_log(pos, 'entry', adv, now, ledger)
        if self.macro_mode != 'on':
            return False, 1.0
        return adv['action'] == 'wait_release', float(adv['factor']) if adv['action'] == 'smaller' else 1.0

    def _macro_hold(self, plans, now, ledger) -> None:
        """A held position with an event ahead (tighten: the stop to the cost; reduce: sell half) or a hot / hawkish
        reading in its watch groups (watch: logged); once per event; shadow: logged only."""
        mh = macro_module()
        for pos in list(self.book['positions'].values()):
            if pos['shares'] <= 0 or pos.get('exiting'):
                continue
            adv = mh.hold_advice(self.macro_cfg, now, plans.get(pos['plan_id']) or {}, self.macro_doc)
            if adv['action'] == 'none':
                continue
            self._macro_log(pos, 'hold', adv, now, ledger)
            if self.macro_mode != 'on' or adv['action'] == 'watch' or adv['event'] in pos.get('macro_acts', []):
                continue
            pos.setdefault('macro_acts', []).append(adv['event'])
            if adv['action'] == 'tighten':
                be = round(pos['cost'] / pos['shares'] * (1 + FEE), 4)
                last = self.last_price(pos['ticker'], now)
                if be > float(pos['stop']) and (last is None or be < last):
                    pos['stop'] = be
                    ledger.append('stop_level', ticker=pos['ticker'], stop_price=be, model=self.model,
                                  note=f"macro: tighten ({adv['reason']})")
            else:
                half = pos['shares'] // 2
                if half >= 1:
                    for cid in self.working(pos, 'SELL'):
                        self.cancel(pos, cid, ledger, 'macro reduce: sells re-placed after it')
                    ledger.append('plan_exit', ticker=pos['ticker'], reason=adv['reason'], model=self.model,
                                  plan_id=pos['plan_id'], exit_plan='hold')
                    self.place(pos, self._intent(pos, 'xs', 'SELL', 'MARKET', half, now, purpose='exit'), now, ledger)
                    pos['sells_for'] = None

    def _agent_tighten(self, now, ledger) -> None:
        """The agent's valid decisions that act on held positions now: a raised stop, a warning review's sell / trim
        (once per decision), lowered targets (the sells are re-placed). Only ever more careful."""
        ctl = self.ctl
        for pos in self.book['positions'].values():
            t = pos['ticker']
            new_stop = ctl.stops.get(t)
            if new_stop is not None and new_stop > float(pos['stop']) and pos['shares'] > 0:
                pos['stop'] = round(float(new_stop), 4)
                ledger.append('stop_level', ticker=t, stop_price=pos['stop'], model=self.model,
                              note='agent: plan_adjust raised the stop')
            if (ctl.targets.get(t) or []) != pos.get('sells_targets', []) and pos['shares'] > 0:
                pos['sells_for'] = None                      # re-place the sells at the lowered targets
            act = ctl.acts.get(t)
            if act is None or pos['shares'] <= 0 or pos.get('exiting') or act[2] in pos.get('agent_acts', []):
                continue
            pos.setdefault('agent_acts', []).append(act[2])
            if act[0] == 'sell':
                self._exit_all(pos, now, ledger, f"agent: warning review sell ({act[1]})")
            else:
                half = pos['shares'] // 2
                if half >= 1:
                    for cid in self.working(pos, 'SELL'):
                        self.cancel(pos, cid, ledger, 'agent trim: sells re-placed after it')
                    ledger.append('plan_exit', ticker=t, reason=f"agent: warning review trim ({act[1]})",
                                  model=self.model, plan_id=pos['plan_id'], exit_plan='hold')
                    intent = self._intent(pos, 'xs', 'SELL', 'MARKET', half, now, purpose='exit')
                    self.place(pos, intent, now, ledger)
                    pos['sells_for'] = None

    def _buy_ok(self, cost: float, ledger, pos) -> bool:
        why = ''
        if self._exposure() + cost > self.s.max_exposure + 1e-6:
            why = f"max exposure {self.s.max_exposure:,.0f}"
        else:
            settled = self.broker.settled_cash()
            reserved = sum(o['qty'] * float(o['limit'] or 0) for p in self.book['positions'].values()
                           for o in p['orders'].values() if o['status'] in WORKING and o['side'] == 'BUY')
            if settled is not None and cost > settled - reserved + 1e-6:
                why = f"settled cash {settled - reserved:,.2f} under {cost:,.2f} (buys only with settled cash)"
        if why:
            ledger.append('risk_refusal', ticker=pos['ticker'], plan_id=pos['plan_id'], model=self.model, reason=why,
                          counts=False)
            return False
        return True

    def _retire(self, now) -> None:
        for pid, pos in list(self.book['positions'].items()):
            if pos['shares'] <= 0 and not self.working(pos) and (pos['status'] == 'done' or pos.get('exiting') or
                                                                  pos.get('targets_sold')):
                pos['status'] = 'closed'
                pos['closed'] = now.isoformat(timespec='seconds')
                pos.setdefault('close_reason', pos.get('exiting') or ('every sell filled' if pos.get('targets_sold')
                                                                       else 'done'))
                self.book['closed'].insert(0, pos)
                del self.book['positions'][pid]
        del self.book['closed'][500:]

    # ---- reports ----
    def results(self, plans=None, now=None) -> list[dict]:
        """One row per plan the trader took: its own fills and result beside the model's plan result."""
        now = now or self.now()
        plans = plans if plans is not None else {p['id']: p for p in self.plans_fn()}
        rows = []
        for pos in list(self.book['positions'].values()) + list(self.book['closed']):
            last = self.last_price(pos['ticker'], now) if pos['shares'] > 0 else None
            invested = pos.get('bought_value', 0.0)
            value = pos.get('proceeds', 0.0) + (pos['shares'] * last if last else 0.0)
            plan = plans.get(pos['plan_id']) or {}
            rows.append({'model': self.model, 'core': self.core, 'plan_id': pos['plan_id'], 'ticker': pos['ticker'],
                         'side': 'long', 'status': pos['status'], 'shares': pos['shares'],
                         'invested': round(invested, 2), 'realized': round(pos.get('realized', 0.0), 2),
                         'open_value': round(pos['shares'] * last, 2) if last else None,
                         'result_pct': round((value / invested - 1) * 100, 2) if invested else None,
                         'plan_result_pct': None if plan.get('result_pct') is None
                         else round(float(plan['result_pct']) * 100, 2),
                         'plan_status': plan.get('status'), 'close_reason': pos.get('close_reason', '')})
        return rows

    def status(self) -> dict:
        b = self.book
        return {'model': self.model, 'core': self.core, 'mode': self.paths.mode, 'start_day': b.get('start_day'),
                'open': {p['ticker']: {'status': p['status'], 'shares': p['shares'], 'stop': p['stop'],
                                       'working': len(self.working(p))} for p in b['positions'].values()},
                'closed': len(b['closed']), 'checked': b.get('checked')}


# ------------------------------------------------------------------------------------------------
# The website's status file (h6): proc/admin/osa_hold_trader/<model>_<core>_<mode>.json under the MAIN root (a dev hold
# core's under DEV's root, $OSA_DEV_DATA, since 12/04/2026: DEV never writes the main root's proc/admin), uploaded
# with the rest of proc/admin (automate/osa_admin_upload.sh osa_hold_trader, off the web root; the hold manager runs it
# after trader passes) for the admin page's hold trader page and the core owner's login page (hold setting "owner").
# Positions, fills and results only: no keys, no news, no paths. osa_prod's hold_trader.h write_status is the twin.
# ------------------------------------------------------------------------------------------------

STATUS_DIR = Path('proc') / 'admin' / 'osa_hold_trader'
STATUS_FILL_DAYS = 30


def status_path(main_root, model, core, mode) -> Path:
    return Path(main_root) / STATUS_DIR / f"{model}_{core}_{mode}.json"


def recent_fills(paths: HoldPaths, now, days=STATUS_FILL_DAYS) -> list[dict]:
    """The filled orders of the last `days` days from the hold ledgers, newest first."""
    out = []
    for back in range(days, -1, -1):
        day = now.date() - datetime.timedelta(days=back)
        path = paths.ledger(day)
        if not path.exists():
            continue
        intents = {}
        for r in Ledger(path).records:
            if r.get('event') == 'placed':
                i = r.get('intent') or {}
                intents[i.get('client_order_id')] = i
            elif r.get('event') == 'status' and r.get('status') in ('FILLED', 'PARTIAL_FILLED') and \
                    r.get('filled_price') is not None:
                i = intents.get(r.get('client_order_id'), {})
                out.append({'time': r.get('time'), 'ticker': r.get('ticker'), 'side': i.get('side'),
                            'position_side': 'long', 'leg': i.get('leg'), 'order_type': i.get('order_type'),
                            'shares': r.get('filled_qty'), 'price': r.get('filled_price'), 'status': r.get('status'),
                            'plan_id': i.get('plan_id')})
    out.sort(key=lambda f: f.get('time') or '', reverse=True)
    return out[:200]


def write_status(trader: 'HoldTrader', main_root, owner: str = '', now=None) -> Path:
    now = now or trader.now()
    cash = trader.broker.cash_balances() if hasattr(trader.broker, 'cash_balances') else {}
    rows = trader.results(now=now)
    positions = []
    for p in trader.book['positions'].values():
        last = trader.last_price(p['ticker'], now) if p['shares'] > 0 else None
        positions.append({'ticker': p['ticker'], 'plan_id': p['plan_id'], 'status': p['status'], 'shares': p['shares'],
                          'avg_cost': round(p['cost'] / p['shares'], 4) if p['shares'] else None, 'last': last,
                          'stop': p['stop'], 'targets_sold': p.get('targets_sold', []), 'side': 'long',
                          'adopted': p.get('adopted'), 'working': len(trader.working(p))})
    open_value = sum(r['open_value'] or 0 for r in rows)
    equity = (cash.get('settled') or 0) + (cash.get('unsettled') or 0) + open_value if cash.get('settled') is not None \
        else None
    doc = {'version': 1, 'model': trader.model, 'core': trader.core, 'owner': owner, 'mode': trader.paths.mode,
           'production': trader.paths.production, 'updated': now.isoformat(timespec='seconds'),
           'start_day': trader.book.get('start_day'), 'side': 'long',
           'account': {'start_cash': trader.s.virtual_cash, 'settled': cash.get('settled'),
                       'unsettled': cash.get('unsettled'), 'open_value': round(open_value, 2),
                       'equity': round(equity, 2) if equity is not None else None,
                       'realized': round(sum(r['realized'] for r in rows), 2)},
           'positions': positions, 'fills': recent_fills(trader.paths, now), 'results': rows,
           'killed': bool(trader.killed())}
    path = status_path(main_root, trader.model, trader.core, trader.paths.mode)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix='.status.', suffix='.tmp')
    with os.fdopen(fd, 'w') as f:
        json.dump(doc, f, indent=1, default=str)
    os.replace(tmp, path)
    return path


# ------------------------------------------------------------------------------------------------
# Building one from the command line
# ------------------------------------------------------------------------------------------------

def make_broker(mode: str, paths: HoldPaths, settings: HoldSettings, core: str, bars=None, clock=None):
    if mode == 'dry_run':
        return DryRunBroker(settings.virtual_cash, paths.dir / 'dry_run_orders.json')
    model = dataclasses.replace(VirtualModel(), **settings.virtual)
    return VirtualBroker(paths.account, settings.virtual_cash, bars=bars, clock=clock, model=model,
                         ledger_dir=paths.dir, owner={'model': paths.model, 'core': core})


def bars_loader(clock=None):
    """symbol -> today's and recent 5 minute bars from the SIP trader's own loader (Alpaca SIP, Yahoo backup)."""
    from .cli import yahoo_bars_loader
    load = yahoo_bars_loader()
    if load is None:
        return None
    cache = {}

    def get(symbol):
        if symbol not in cache:
            cache[symbol] = load(symbol)
        return cache[symbol]
    return get


@dataclasses.dataclass
class HoldCore:
    """A TAM / FAM core of today's hold cores (automate/osa_hold_core.sh): main on the main data root, a dev core on
    DEV's $OSA_DEV_DATA/cores/hold/<model>/<name>."""
    name: str
    root: Path
    main: Path
    production: bool


CORE_NAME = re.compile(r'^[A-Za-z0-9_-]+$')


def dev_data_root(env=None) -> Path:
    """DEV's data root: $OSA_DEV_DATA (env, then this process's environment), else ~/osa_public_data."""
    env = os.environ if env is None else env
    return Path(env.get('OSA_DEV_DATA') or os.environ.get('OSA_DEV_DATA') or '~/osa_public_data').expanduser()


def hold_core_root(model: str, name: str, env=None) -> Path:
    """A dev hold core's root: DEV's $OSA_DEV_DATA/cores/hold/<model>/<name> (12/04/2026; the main root's
    cores/hold/ is production's)."""
    return dev_data_root(env) / 'cores' / 'hold' / model / name


def resolve_core(model: str, name: str | None, env, data_dir: Path | None = None) -> HoldCore:
    """--core NAME, else $OSA_TAM_CORE / $OSA_FAM_CORE, else main. A dev core must exist (osa_hold_core.sh init)."""
    main = Path(data_dir or env.get('OSA_DATA') or env.get('OSAdata') or '~/osa_data').expanduser()
    name = name or env.get(f"OSA_{model.upper()}_CORE") or 'main'
    if name == 'main':
        return HoldCore('main', main, main, True)
    if not CORE_NAME.match(name):
        raise HoldError(f"bad core name {name!r} (letters, digits, _ -)")
    root = hold_core_root(model, name, env)
    if not root.is_dir():
        raise HoldError(f"{model} core {name}: no {root} (osa_hold_core.sh init {model} {name})")
    return HoldCore(name, root, main, False)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog='osa_hold_trader.sh', description='OSA hold trader: TAM / FAM plans')
    p.add_argument('command', choices=COMMANDS)
    p.add_argument('--model', required=True, choices=sorted(MODELS))
    p.add_argument('--mode', default='off', choices=HOLD_MODES + REFUSED_MODES)
    p.add_argument('--core', default=None, help='the TAM / FAM core (default $OSA_TAM_CORE / $OSA_FAM_CORE, else '
                                                'main)')
    p.add_argument('--api', default='webull')
    p.add_argument('--data-dir', type=lambda s: Path(s).expanduser(), default=None)
    p.add_argument('--from', dest='first', default=None, help='replay: YYYY-MM-DD')
    p.add_argument('--to', dest='last', default=None, help='replay: YYYY-MM-DD (default today)')
    p.add_argument('--out', type=lambda s: Path(s).expanduser(), default=None, help='replay: the folder it writes')
    p.add_argument('--bars-file', type=lambda s: Path(s).expanduser(), default=None,
                   help='replay: {ticker: [[ISO ET, open, high, low, close, volume], ...]} instead of a download')
    p.add_argument('--reason', default='manual')
    p.add_argument('--point', default=None, help='agent: the decision point (cores/hold_agent.py POINTS)')
    p.add_argument('--now', default=None, help='agent: the time of the run (naive local ISO; the tests)')
    p.add_argument('--json', action='store_true')
    p.add_argument('--log-level', default='INFO', choices=['DEBUG', 'INFO', 'WARNING', 'ERROR'])
    return p


def main(argv=None, env=None, bars=None, clock=None, out=None) -> int:
    import sys
    out = out or sys.stdout
    env = os.environ if env is None else env
    args = build_parser().parse_args(argv)
    logging.basicConfig(level=getattr(logging, args.log_level), format='%(asctime)s %(levelname)-7s %(message)s')
    try:
        check_hold_mode(args.mode, env)
        core = resolve_core(args.model, args.core, env, args.data_dir)
    except HoldError as error:
        out.write(f"ERROR: {error}\n")
        return 2
    root = core.root
    paths = HoldPaths(root, args.model, args.mode if args.mode != 'off' else 'virtual', args.api, core.production)
    try:
        settings = HoldSettings.load(paths.settings)
    except HoldError as error:
        out.write(f"ERROR: {error}\n")
        return 2
    if args.command in ('kill', 'unkill'):
        if args.command == 'kill':
            paths.kill.parent.mkdir(parents=True, exist_ok=True)
            paths.kill.write_text(f"{datetime.datetime.now().isoformat(timespec='seconds')} {args.reason}\n")
        elif paths.kill.exists():
            paths.kill.unlink()
        out.write(f"{args.command}: {paths.kill}\n")
        return 0
    if args.command == 'replay':
        from . import hold_replay
        return hold_replay.main(args, core, settings, out)
    # a Claude_AI hold core: a dev core whose hold settings turn the agent on (never main)
    agent_cfg = None
    if (settings.agent or {}).get('enabled') and not core.production:
        from ..cores import hold_agent
        agent_cfg = hold_agent.agent_config(settings.agent)
    if args.command == 'agent':
        if agent_cfg is None:
            out.write(f"ERROR: {args.model} core {core.name} has no agent (a dev hold core with agent.enabled in "
                      f"{paths.settings.name})\n")
            return 2
        from ..cores import agent_runner, hold_agent
        try:
            book = json.loads(paths.book.read_text()) if paths.book.exists() else empty_book(args.model, core.name,
                                                                                               paths.mode)
            result = hold_agent.run(core, args.model, args.point, load_plans(paths.plans), book, settings.agent,
                                    now=datetime.datetime.fromisoformat(args.now) if args.now else
                                    clock() if clock else None, settings_path=paths.settings, mode=paths.mode)
        except (agent_runner.AgentRunError, ValueError, OSError) as error:
            out.write(f"ERROR: {error}\n")
            return 2
        out.write(json.dumps(result, indent=1, default=str) + '\n')
        return 0 if result.get('status') == 'applied' else 1
    if args.mode == 'off' and args.command in ('cycle', 'stops'):
        out.write("mode off: nothing to do\n")
        return 0
    if args.mode == 'off':              # status / results in mode off: read the virtual book, write nothing
        trader = HoldTrader(args.model, paths, settings, DryRunBroker(settings.virtual_cash), bars=bars,
                            clock=clock, core=core.name)
        result = trader.status() if args.command == 'status' else trader.results()
        out.write(json.dumps(result, indent=1, default=str) + '\n')
        return 0
    paths.dir.mkdir(parents=True, exist_ok=True)
    with open(paths.lock, 'w') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            out.write("another hold trader run is active\n")
            return 3
        bars = bars or bars_loader(clock)
        try:
            broker = make_broker(paths.mode, paths, settings, core.name, bars=bars, clock=clock)
            agent = None
            if agent_cfg is not None:
                from ..cores import hold_agent

                def agent(now, plans, book):
                    return hold_agent.controls(root, args.model, now, agent_cfg, hold_agent.limits_for(plans, book))
            own = None
            if (settings.agent or {}).get('own_trades') and not core.production:
                from ..cores import hold_agent
                own_cfg = hold_agent.agent_config(settings.agent)

                def own():          # an ai_trader hold core (11/24): its agent's own plans, never the model's
                    when = clock() if clock else datetime.datetime.now()
                    return hold_agent.own_plans(root, args.model, when, own_cfg)
            trader = HoldTrader(args.model, paths, settings, broker, bars=bars, clock=clock, core=core.name,
                                agent=agent, plans=own)
        except (HoldError, BrokerError) as error:
            out.write(f"ERROR: {error}\n")
            return 2
        if args.command == 'cycle':
            result = trader.cycle()
        elif args.command == 'stops':
            result = {'sold': trader.stops()}
        elif args.command == 'results':
            result = trader.results()
        else:
            result = trader.status()
        try:                                # the website's status file (h6); never stops the trader
            # a dev hold core's under DEV's root ($OSA_DEV_DATA/proc/admin/...): never the main root (production's)
            write_status(trader, core.main if core.production else dev_data_root(env), settings.owner)
        except Exception as error:      # noqa: BLE001
            log.warning("hold status file not written: %s", error)
    out.write((json.dumps(result, indent=1, default=str) if args.json or args.command != 'cycle'
               else f"hold {args.model} {core.name} {paths.mode}: {result}") + '\n')
    return 0
