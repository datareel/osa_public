# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Manual trades: tickets the owner enters in the manual trade window (manual_gui.py) that the trader
places and manages for them, outside the SIP trade plan.

  BUY   scale in: a ladder of limit buys (or one market buy), with an optional exit plan for the shares
        that fill: a stop and a ladder of sell targets (scale out)
  SELL  scale out of shares already held (bought by hand, by an earlier ticket or anywhere else in the
        account): a ladder of limit sells (or one market sell), with an optional stop for the rest
  SHORT sell short (design rule 2026-11-04, the chart trading view): a ladder of limit short sales (each higher than
        the one before), a stop that must be set (buy to cover) and an optional ladder of cover targets under
        the entries. Only through broker/short_trader.short_gate: allow_short, a MARGIN account (a cash account,
        like the live Webull account, is refused with the reason), the kill switch and, live, the pattern day
        trader rule. Never on a ticker the account or the SIP trader holds long.

Manual trades are the owner's own, so they sit outside the trader's limits: they never count toward
max_orders_per_day, max_open_positions, max_total_exposure, the AGBRF entry caps or the capital floor
(goal_min_capital_pct), they are never flattened at the end of the day, and their P&L is not part of the
trader's day P&L, goal or kill switch. What they do instead:
  - warn (in the window before sending, and in the manual ledger when the buy is placed) when a buy would
    leave the settled cash under the capital reserve (goal_min_capital_pct of goal_base_capital), would
    spend unsettled cash (a good faith violation if sold before it settles), or leaves the SIP trader
    too little cash for one of its own positions
  - never sell shares the SIP trader holds today, or shares another manual ticket is selling
  - follow the kill switch for buys (no new manual buys while it is tripped); sells and stops still work

Files ($OSA_DATA/trading/webull/<mode>/manual/):
  tickets/<stamp>_<id>.json     one per ticket, written once by the window (or submit())
  tickets/<stamp>_<id>.cancel   a cancel request (the trader cancels the ticket's working orders)
  manual.jsonl                  the manual ledger: everything the trader did with the tickets, across days

The trader works the tickets on every cycle (cron, every 5 minutes) and on `osa_sip_trader.py manual`
(the window runs it right after a ticket is sent). Orders follow the session rules of the SIP trader:
limit orders only outside 9:30-16:00 (session ALL, only when the ticket allows extended hours), stops
resting as STOP_LOSS orders in the regular session and watched by the trader outside it, market orders
in the regular session only. Every order is a DAY order: a ticket that runs until cancelled places its
unfilled orders again each trading day; a today-only ticket ends after its first trading day.
"""

from __future__ import annotations

import dataclasses
import datetime
import json
import logging
import math
import os
import secrets
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import order_guard, risk
from .ledger import DONE_STATUSES, OPEN_STATUSES, Ledger
from .planner import MAX_CLIENT_ID, OrderIntent
from .base import BrokerError, preview_orders

log = logging.getLogger('osa_sip.broker')

SIDES = ('BUY', 'SELL', 'SHORT')
ORDER_TYPES = ('LIMIT', 'MARKET')
DURATIONS = ('day', 'gtc')          # today only / until cancelled
MAX_TRANCHES = 9
MAX_TICKET_ERRORS = 3               # broker errors before a ticket is given up (refused)
ACTIVE = ('new', 'active')
# A ticket's end states: done (everything filled), ended (a today-only ticket's day is over), cancelled,
# refused (the ticket could not be traded as entered)
FINAL = ('done', 'ended', 'cancelled', 'refused')


class TicketError(ValueError):
    """A ticket that can't be traded as entered."""


# ------------------------------------------------------------------------------------------------
# Tickets
# ------------------------------------------------------------------------------------------------
@dataclass
class Ticket:
    ticker: str
    side: str                                   # BUY / SELL / SHORT (sell short, cover with buys)
    tranches: list                              # [{'price': float | None, 'shares': int}, ...]
    order_type: str = 'LIMIT'                   # LIMIT (every tranche) / MARKET (one tranche, 9:30-16:00)
    stop: float | None = None                   # BUY: stop for the filled shares; SELL: stop for the rest;
                                                # SHORT: the buy-to-cover stop over the entries (required)
    targets: list = field(default_factory=list)  # BUY: scale-out sells; SHORT: cover buys [{'price', 'shares'}, ...]
    extended: bool = False                      # also trade 4:00-9:30 and 16:00-20:00 (limit orders only)
    duration: str = 'day'                       # day (today only) / gtc (until cancelled)
    note: str = ''
    mode: str = 'paper'
    id: str = ''
    created: str = ''
    warnings: list = field(default_factory=list)   # what the window warned about when it was sent

    @property
    def shares(self) -> int:
        return sum(int(t['shares']) for t in self.tranches)

    def errors(self) -> list[str]:
        """Why the ticket can't be traded (empty: it can)."""
        out = []
        if not self.ticker or not self.ticker.replace('.', '').replace('-', '').isalnum():
            out.append(f"ticker {self.ticker!r} is not a symbol")
        if self.side not in SIDES:
            out.append(f"side {self.side!r} is not BUY, SELL or SHORT")
        if self.order_type not in ORDER_TYPES:
            out.append(f"order type {self.order_type!r} is not LIMIT or MARKET")
        if self.duration not in DURATIONS:
            out.append(f"duration {self.duration!r} is not day or gtc")
        if not self.tranches:
            out.append('no shares to trade')
        if len(self.tranches) > MAX_TRANCHES or len(self.targets) > MAX_TRANCHES:
            out.append(f"at most {MAX_TRANCHES} tranches and {MAX_TRANCHES} targets")
        for i, t in enumerate(self.tranches, start=1):
            if int(t.get('shares') or 0) <= 0:
                out.append(f"tranche {i}: shares must be 1 or more")
            if self.order_type == 'LIMIT' and not (t.get('price') or 0) > 0:
                out.append(f"tranche {i}: a limit order needs a price")
        if self.order_type == 'MARKET':
            if len(self.tranches) != 1:
                out.append('a market order is one tranche (scale with limit orders)')
            if self.extended:
                out.append('market orders only trade 9:30-16:00: use limit orders for extended hours')
        if self.side == 'SELL' and self.targets:
            out.append('a sell ticket scales out with its own tranches: targets are for buys')
        for i, t in enumerate(self.targets, start=1):
            if int(t.get('shares') or 0) <= 0 or not (t.get('price') or 0) > 0:
                out.append(f"target {i}: needs a price and 1 or more shares")
        if self.stop is not None and not self.stop > 0:
            out.append('the stop must be a price above 0')
        if self.side == 'BUY' and self.targets and sum(int(t['shares']) for t in self.targets) > self.shares:
            out.append('the targets sell more shares than the buy tranches buy')
        prices = [t['price'] for t in self.tranches if t.get('price')]
        if self.side == 'SHORT':
            out += self._short_errors(prices)
            return out
        if self.stop and prices and self.side == 'BUY' and self.stop >= min(prices):
            out.append(f"the stop {self.stop:.2f} is not under the lowest buy {min(prices):.2f}")
        if self.stop and self.targets and self.stop >= min(t['price'] for t in self.targets if t.get('price')):
            out.append(f"the stop {self.stop:.2f} is not under the lowest target")
        if self.stop and prices and self.side == 'SELL' and self.stop >= min(prices):
            out.append(f"the stop {self.stop:.2f} is not under the lowest sell {min(prices):.2f}")
        return out

    def _short_errors(self, prices: list) -> list[str]:
        """A short sale: limit orders, a stop over the highest entry, cover targets under the lowest entry."""
        out = []
        if self.order_type != 'LIMIT':
            out.append('a short sale is a limit order (pick the price)')
        if not self.stop:
            out.append('a short needs a stop (buy to cover): its loss has no ceiling without one')
        elif prices and self.stop <= max(prices):
            out.append(f"the stop {self.stop:.2f} is not over the highest short sale {max(prices):.2f}")
        if self.targets and sum(int(t['shares']) for t in self.targets) > self.shares:
            out.append('the cover targets buy more shares than the short sales sell')
        tprices = [t['price'] for t in self.targets if t.get('price')]
        if tprices and prices and max(tprices) >= min(prices):
            out.append(f"the cover target {max(tprices):.2f} is not under the lowest short sale {min(prices):.2f}")
        return out

    def cost(self, last: float | None = None) -> float:
        """What the buy tranches cost at their limits (a market tranche at the last price)."""
        return sum(int(t['shares']) * (t.get('price') or last or 0) for t in self.tranches)

    def to_dict(self) -> dict:
        return dataclasses.asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> 'Ticket':
        known = {f.name for f in dataclasses.fields(cls)}
        t = cls(**{k: v for k, v in data.items() if k in known})
        t.ticker = str(t.ticker).strip().upper()
        t.side = str(t.side).upper()
        t.order_type = str(t.order_type).upper()
        t.tranches = [{'price': _price(x.get('price')), 'shares': int(x.get('shares') or 0)} for x in t.tranches]
        t.targets = [{'price': _price(x.get('price')), 'shares': int(x.get('shares') or 0)} for x in t.targets]
        t.stop = _price(t.stop)
        return t


def round_price(price: float) -> float:
    """An order price on the broker's tick: cents at $1 and over, 1/100 cent under $1 (planner.price_text)."""
    return round(price, 4) if price < 1 else round(price, 2)


def _price(value):
    try:
        return None if value in (None, '') else round_price(float(value))
    except (TypeError, ValueError):
        return None


def ladder(first: float, step: float, count: int, total_shares: int, side: str, step_kind: str = 'pct',
           weighting: str = 'even') -> list[dict]:
    """
    A scale-in / scale-out ladder: `count` limit prices from `first`, each `step` (% or $) further from
    it - lower for a buy (adds as the price drops), higher for a sell or a target (sells as it rises).
    weighting 'even' splits the shares evenly; 'heavier' puts more on the later (better priced) rungs,
    1:2:3...
    """
    count = max(1, min(int(count), MAX_TRANCHES))
    sign = -1 if side == 'BUY' else 1
    prices = []
    for i in range(count):
        if step_kind == 'pct':
            p = first * (1 + sign * step * i / 100)
        else:
            p = first + sign * step * i
        prices.append(round_price(max(p, 0.0001 if first < 1 else 0.01)))
    weights = list(range(1, count + 1)) if weighting == 'heavier' else [1] * count
    return [{'price': p, 'shares': q} for p, q in zip(prices, weighted_split(total_shares, weights)) if q > 0]


def weighted_split(total: int, weights: list) -> list[int]:
    """total whole shares over weights (floors, the remainder one each on the heaviest, then first)."""
    total, s = int(total), sum(weights)
    if total <= 0 or s <= 0:
        return [0] * len(weights)
    out = [math.floor(total * w / s) for w in weights]
    order = sorted(range(len(weights)), key=lambda i: (-weights[i], i))
    for i in order[:total - sum(out)]:
        out[i] += 1
    return out


def shares_for_dollars(dollars: float, prices: list) -> int:
    """Whole shares an even ladder at these prices buys for about `dollars`."""
    prices = [p for p in prices if p]
    if not prices or dollars <= 0:
        return 0
    return int(dollars // (sum(prices) / len(prices)))


# ------------------------------------------------------------------------------------------------
# Files
# ------------------------------------------------------------------------------------------------
class ManualPaths:
    def __init__(self, tpaths, mode: str):
        self.dir = tpaths.mode_dir(mode) / 'manual'
        self.tickets = self.dir / 'tickets'
        self.ledger_file = self.dir / 'manual.jsonl'

    def ticket_files(self) -> list[Path]:
        return sorted(self.tickets.glob('*.json')) if self.tickets.exists() else []

    def cancel_file(self, ticket_file: Path) -> Path:
        return ticket_file.with_suffix('.cancel')


def new_id() -> str:
    """Six lowercase hex characters (client order ids: osm + yymmdd + id + leg + version, under 32)."""
    return secrets.token_hex(3)


def dev_core_submit_refusal(core_name: str, mode: str, env=None) -> str:
    """'' when the core may write a ticket the paper / live trader acts on, else why not. A dev core's submit is
    refused as its trader cycle is (PROD osa_trader.cpp manual-submit): live never (only the production core trades
    live), paper only with its own account (registry.paper_refusal). core_name '' = the production core: ''."""
    if not core_name or mode not in ('paper', 'live'):
        return ''
    if mode == 'live':
        return f"core {core_name} is a dev core: only the production core trades live"
    from ..cores import registry
    return registry.paper_refusal(env)


def submit(tpaths, mode: str, ticket: Ticket, now: datetime.datetime | None = None) -> Path:
    """Write a new ticket for the trader to work (refuses a ticket with errors). Returns its file."""
    errors = ticket.errors()
    if errors:
        raise TicketError('; '.join(errors))
    now = now or datetime.datetime.now()
    mp = ManualPaths(tpaths, mode)
    mp.tickets.mkdir(parents=True, exist_ok=True)
    ticket.mode, ticket.id = mode, ticket.id or new_id()
    ticket.created = ticket.created or now.isoformat(timespec='seconds')
    path = mp.tickets / f"{now:%Y%m%d_%H%M%S}_{ticket.id}.json"
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(ticket.to_dict(), indent=2) + '\n')
    os.replace(tmp, path)
    return path


def request_cancel(tpaths, mode: str, ticket_id: str, now: datetime.datetime | None = None) -> Path:
    mp = ManualPaths(tpaths, mode)
    for f in mp.ticket_files():
        if f.stem.endswith('_' + ticket_id):
            path = mp.cancel_file(f)
            path.write_text(json.dumps({'time': (now or datetime.datetime.now()).isoformat(timespec='seconds')}) + '\n')
            return path
    raise TicketError(f"no ticket {ticket_id}")


def client_order_id(day, ticket_id: str, leg: str, version: int) -> str:
    cid = f"osm{day:%y%m%d}{ticket_id}{leg}v{version}"
    if len(cid) > MAX_CLIENT_ID:
        raise TicketError(f"client order id {cid} is too long")
    return cid


# ------------------------------------------------------------------------------------------------
# The book: tickets + the manual ledger folded into each ticket's state
# ------------------------------------------------------------------------------------------------
@dataclass
class TicketState:
    ticket: Ticket
    file: Path | None = None
    status: str = 'new'
    reason: str = ''
    orders: dict = field(default_factory=dict)          # client_order_id -> order record
    bought: float = 0.0
    cost: float = 0.0
    sold: float = 0.0
    proceeds: float = 0.0
    versions: dict = field(default_factory=dict)        # leg -> last version placed
    first_day: str = ''                                 # the trading day of the first order placed
    cancel_requested: bool = False
    blocked: str = ''                                   # last 'blocked' reason recorded (once each)
    errors: int = 0                                     # broker errors of this ticket's orders
    warned: bool = False

    @property
    def id(self) -> str:
        return self.ticket.id

    @property
    def held(self) -> int:
        """Shares the ticket's exits still have to sell: a buy's filled shares not sold yet; a sell's
        planned shares not sold yet."""
        if self.ticket.side == 'BUY':
            return int(round(self.bought - self.sold))
        if self.ticket.side == 'SHORT':        # shares short not covered yet (sold short, bought back)
            return int(round(self.sold - self.bought))
        return int(round(self.ticket.shares - self.sold))

    def open_orders(self, purpose: str | None = None) -> list[dict]:
        return [o for o in self.orders.values() if o['status'] in OPEN_STATUSES
                and (purpose is None or o['purpose'] == purpose)]

    def leg_filled(self, leg: str) -> float:
        return sum(float(o.get('filled_qty') or 0) for o in self.orders.values() if o['leg'] == leg)

    def avg_buy(self) -> float | None:
        return round(self.cost / self.bought, 4) if self.bought else None

    def avg_sell(self) -> float | None:
        return round(self.proceeds / self.sold, 4) if self.sold else None

    def working_buy_cost(self) -> float:
        return sum((o['quantity'] - (o.get('filled_qty') or 0)) * (o.get('limit_price') or 0)
                   for o in self.open_orders('manual_buy'))

    def summary(self) -> dict:
        t = self.ticket
        return {'id': t.id, 'created': t.created, 'side': t.side, 'ticker': t.ticker, 'shares': t.shares,
                'status': self.status, 'reason': self.reason, 'bought': int(self.bought), 'sold': int(self.sold),
                'avg_buy': self.avg_buy(), 'avg_sell': self.avg_sell(), 'held': self.held,
                'open_orders': len(self.open_orders()), 'duration': t.duration, 'extended': t.extended,
                'note': t.note, 'cancel_requested': self.cancel_requested}


def load_book(mp: ManualPaths, clock=None) -> tuple[list[TicketState], Ledger]:
    """Every ticket with its state from the manual ledger, oldest first."""
    ledger = Ledger(mp.ledger_file, clock=clock)
    states, by_id = [], {}
    for f in mp.ticket_files():
        try:
            ticket = Ticket.from_dict(json.loads(f.read_text()))
        except (OSError, ValueError, TypeError) as error:
            log.warning("manual ticket %s unreadable: %s", f.name, error)
            continue
        st = TicketState(ticket, f, cancel_requested=mp.cancel_file(f).exists())
        states.append(st)
        by_id[ticket.id] = st
    for r in ledger.records:
        st = by_id.get(r.get('ticket'))
        if st is None:
            continue
        ev = r['event']
        if ev == 'ticket':
            st.status, st.reason = r['status'], r.get('reason', st.reason)
        elif ev == 'placed':
            o = dict(r['intent'])
            o.update(status='PLACED', filled_qty=0, filled_price=None, order_id=r.get('order_id'),
                     placed_at=r.get('time'), day=r.get('day'))
            st.orders[o['client_order_id']] = o
            st.versions[o['leg']] = max(st.versions.get(o['leg'], 0), r.get('version', 1))
            st.first_day = st.first_day or r.get('day', '')
        elif ev == 'replaced':
            o = st.orders.get(r['client_order_id'])
            if o:
                o.update({k: v for k, v in r.items() if k in ('limit_price', 'stop_price', 'quantity')})
        elif ev == 'status':
            o = st.orders.get(r['client_order_id'])
            if o:
                _apply_fill(st, o, r)
        elif ev == 'blocked':
            st.blocked = r.get('reason', '')
        elif ev == 'warning':
            st.warned = True
        elif ev == 'error':
            st.errors += 1
    return states, ledger


def _apply_fill(st: TicketState, o: dict, r: dict) -> None:
    new_qty = float(r.get('filled_qty') or 0)
    price = r.get('filled_price')
    delta = new_qty - float(o.get('filled_qty') or 0)
    if delta > 0 and price is not None:
        if o['side'] == 'BUY':
            st.bought += delta
            st.cost += delta * float(price)
        else:
            st.sold += delta
            st.proceeds += delta * float(price)
    o.update(status=r.get('status', o['status']), filled_qty=max(new_qty, float(o.get('filled_qty') or 0)),
             filled_price=price if price is not None else o.get('filled_price'))


def summaries(tpaths, mode: str) -> list[dict]:
    """Every ticket's summary, newest first (no broker needed: the window's ticket list)."""
    states, _ = load_book(ManualPaths(tpaths, mode))
    return [s.summary() for s in reversed(states)]


def ticket_history(tpaths, mode: str, ticket_id: str) -> tuple[dict | None, list[dict]]:
    """A ticket as entered and its manual ledger lines."""
    states, ledger = load_book(ManualPaths(tpaths, mode))
    st = next((s for s in states if s.id == ticket_id), None)
    return (st.ticket.to_dict() if st else None), [r for r in ledger.records if r.get('ticket') == ticket_id]


# ------------------------------------------------------------------------------------------------
# Cash and the capital reserve
# ------------------------------------------------------------------------------------------------
def reserve_floor(settings) -> float:
    """The capital reserve: the AGBRF capital floor, goal_min_capital_pct of goal_base_capital."""
    return round(settings.goal_base_capital * settings.goal_min_capital_pct / 100, 2)


def buy_warnings(settings, settled_cash: float | None, cost: float, auto_working: float = 0.0,
                 manual_working: float = 0.0) -> list[str]:
    """What to warn about before a manual buy of `cost` (manual buys are never refused for these)."""
    out = []
    if settled_cash is None:
        return ['settled cash unknown: cannot check the capital reserve']
    free = settled_cash - auto_working - manual_working
    after = free - cost
    floor = reserve_floor(settings)
    if cost > free + 0.01:
        out.append(f"cost {cost:,.2f} is over the settled cash not already committed ({free:,.2f}): it would "
                   f"spend unsettled cash (a good faith violation if sold before it settles) or be rejected")
    if after < floor - 0.01:
        out.append(f"capital reserves low: settled cash after this buy {after:,.2f} is under the reserve "
                   f"{floor:,.2f} ({settings.goal_min_capital_pct:g}% of {settings.goal_base_capital:,.0f})")
    if after < settings.max_position_dollars:
        out.append(f"leaves {max(after, 0):,.2f}: under one SIP trader position "
                   f"({settings.max_position_dollars:,.2f}), so the SIP trader opens smaller or no new positions")
    return out


def limit_warnings(ticket: Ticket, last: float | None, drift_pct: float = 5.0) -> list[str]:
    """Limits far from the last price (likely a typo), checked by the window."""
    out = []
    if not last:
        return out
    for t in ticket.tranches:
        p = t.get('price')
        if p and abs(p / last - 1) * 100 > max(drift_pct, 20.0):
            out.append(f"limit {p:.2f} is {abs(p / last - 1) * 100:.0f}% from the last price {last:.2f}")
    if ticket.side == 'BUY' and ticket.order_type == 'LIMIT':
        top = max((t['price'] for t in ticket.tranches if t.get('price')), default=0)
        if top > last * (1 + drift_pct / 100):
            out.append(f"buy limit {top:.2f} is more than {drift_pct:g}% over the last price {last:.2f}: "
                       "it fills at once, at the market")
    if ticket.side == 'SHORT' and ticket.order_type == 'LIMIT':
        low = min((t['price'] for t in ticket.tranches if t.get('price')), default=0)
        if low and low < last * (1 - drift_pct / 100):
            out.append(f"short limit {low:.2f} is more than {drift_pct:g}% under the last price {last:.2f}: "
                       "it fills at once, at the market")
    return out


def session_warnings(ticket: Ticket, now: datetime.datetime) -> list[str]:
    phase = risk.session_of(now)
    if now.weekday() >= 5:
        return ['weekend: the orders go in on Monday']
    if phase == 'regular':
        return []
    if not ticket.extended:
        return ['outside 9:30-16:00: the orders go in at the open (allow extended hours to trade now)']
    if phase is None:
        return ['outside 4:00-20:00: the orders go in at 4:00']
    return []


# ------------------------------------------------------------------------------------------------
# Working the tickets
# ------------------------------------------------------------------------------------------------
class ManualTrader:
    """One pass over the open tickets: sync, cancel, place, re-place and watch stops. Each step is a
    manual ledger line, so a re-run picks up where the last one stopped."""

    def __init__(self, mode: str, settings, tpaths, broker, clock, kill=None, bars_loader=None,
                 throttle: float = 0.0, sleep=time.sleep, auto_held: dict | None = None,
                 auto_working: float = 0.0):
        self.mode, self.settings, self.tpaths, self.broker = mode, settings, tpaths, broker
        self.clock = clock
        self.now = clock()
        self.day = self.now.date()
        self.phase = risk.session_of(self.now)
        self.mp = ManualPaths(tpaths, mode)
        self.kill = kill
        self.bars_loader = bars_loader
        self.throttle, self.sleep = throttle, sleep
        self.auto_held = auto_held if auto_held is not None else self._auto_held()
        self.auto_working = auto_working
        self.ledger = None
        self.notes: list[str] = []
        # the mode's order-rate counter, shared with the SIP trader (order_guard.py)
        self.order_rate = order_guard.OrderRate(tpaths.mode_dir(mode), settings, mode, clock)

    def _auto_held(self) -> dict:
        """The SIP trader's shares today (manual sells never touch them)."""
        state = Ledger(self.tpaths.ledger_file(self.mode, self.day)).state()
        self.auto_working = state.working_buy_cost()
        return {t: h.shares for t, h in state.held().items()}

    def _record(self, event: str, st: TicketState, **data) -> None:
        self.ledger.append(event, ticket=st.id, ticker=st.ticket.ticker, **data)

    def _set_status(self, st: TicketState, status: str, reason: str = '') -> None:
        if (st.status, st.reason) != (status, reason):
            self._record('ticket', st, status=status, reason=reason)
            st.status, st.reason = status, reason
            self.notes.append(f"{st.ticket.side} {st.ticket.ticker} {st.id}: {status}" + (f" ({reason})" if reason else ''))

    # ---- the pass ----

    def run(self) -> str:
        states, self.ledger = load_book(self.mp, self.clock)
        live = [s for s in states if s.status in ACTIVE]
        if not live:
            return 'manual: no open tickets'
        try:
            prices = self._prices({s.ticket.ticker for s in live})
            if hasattr(self.broker, 'update_prices') and prices:
                self.broker.update_prices(prices, self.now)
            for st in live:
                self._sync(st)
            trading_day = self.now.weekday() < 5
            positions = None
            for st in live:
                if st.status == 'new':
                    reason = '; '.join(st.ticket.errors())
                    if reason:
                        self._set_status(st, 'refused', reason)
                        continue
                    self._set_status(st, 'active')
                if st.cancel_requested:
                    self._cancel_ticket(st)
                    continue
                self._expire(st)
                if st.status != 'active':
                    continue
                if st.ticket.duration == 'day' and st.first_day and st.first_day < str(self.day):
                    self._set_status(st, 'ended', f"today-only ticket: its day {st.first_day} is over"
                                     + (f"; {st.held} shares stay in the account" if st.held and st.ticket.side == 'BUY' else '')
                                     + (f"; {st.held} shares stay short" if st.held and st.ticket.side == 'SHORT' else ''))
                    continue
                if not trading_day or not self._may_trade(st):
                    continue
                try:
                    if st.ticket.side == 'SELL' and not st.orders:
                        if positions is None:
                            positions = self.broker.positions()
                        reason = self._sell_check(st, states, positions)
                        if reason:
                            self._set_status(st, 'refused', reason)
                            continue
                    if st.ticket.side == 'SHORT' and not st.orders:
                        if positions is None:
                            positions = self.broker.positions()
                        reason = self._short_check(st, positions)
                        if reason:
                            self._set_status(st, 'refused', reason)
                            continue
                    if st.ticket.side in ('BUY', 'SHORT'):
                        self._entries(st, prices.get(st.ticket.ticker), states)
                        if st.status != 'active':
                            continue
                    self._exits(st, prices.get(st.ticket.ticker))
                    self._finish(st)
                except BrokerError as error:       # one ticket's rejected order doesn't stop the others
                    if error.auth_failure:
                        raise
                    self._record('error', st, message=str(error), status=error.status, code=error.code)
                    st.errors += 1
                    log.error("manual %s %s: broker error: %s", st.ticket.ticker, st.id, error)
                    self.notes.append(f"{st.id} broker error: {error}")
                    if st.errors >= MAX_TICKET_ERRORS:
                        for o in st.open_orders():
                            try:
                                self._cancel(st, o, 'too many broker errors')
                            except BrokerError:
                                pass
                        self._set_status(st, 'refused', f"{st.errors} broker errors, the last: {error}")
        except BrokerError as error:
            self.ledger.append('error', message=str(error), status=error.status, code=error.code)
            log.error("manual trades: broker error: %s", error)
            return f"manual: broker error: {error}"
        open_n = sum(1 for s in live if s.status == 'active')
        return f"manual: {open_n} open ticket(s)" + ('; ' + '; '.join(self.notes) if self.notes else '')

    def _prices(self, tickers) -> dict:
        prices = {}
        if self.bars_loader is None:
            return {t: p for t, p in getattr(self.broker, 'prices', {}).items() if t in tickers}
        for t in sorted(tickers):
            try:
                bars = self.bars_loader(t)
                if bars is not None and not getattr(bars, 'empty', True):
                    prices[t] = float(bars['Close'].iloc[-1])
            except Exception as error:
                log.warning("manual %s: no fresh price (%s)", t, error)
        return prices

    def _may_trade(self, st: TicketState) -> bool:
        if self.phase == 'regular':
            return True
        return bool(st.ticket.extended and self.phase in ('pre', 'post'))

    def _sync(self, st: TicketState) -> None:
        for o in st.open_orders():
            d = self.broker.order(o['client_order_id'])
            if self.throttle:
                self.sleep(self.throttle)
            if not d:
                continue
            if d.get('status') != o['status'] or (d.get('filled_qty') or 0) != (o.get('filled_qty') or 0):
                rec = {k: v for k, v in d.items() if k != 'client_order_id'}
                self._record('status', st, client_order_id=o['client_order_id'], **rec)
                _apply_fill(st, o, rec)

    def _expire(self, st: TicketState) -> None:
        """DAY orders from an earlier day that the broker no longer shows as working: expired."""
        for o in st.open_orders():
            if (o.get('day') or str(self.day)) < str(self.day):
                rec = {'status': 'EXPIRED', 'filled_qty': o.get('filled_qty') or 0, 'filled_price': o.get('filled_price')}
                self._record('status', st, client_order_id=o['client_order_id'], **rec)
                _apply_fill(st, o, rec)

    def _sell_check(self, st: TicketState, states: list, positions: dict) -> str:
        """'' when the account holds the shares a sell ticket plans to sell, else why not."""
        t = st.ticket.ticker
        others = sum(s.held for s in states if s is not st and s.status == 'active' and s.ticket.ticker == t
                     and s.ticket.side != 'SHORT' and (s.ticket.side == 'SELL' or s.ticket.targets or s.ticket.stop))
        free = int(positions.get(t, 0)) - self.auto_held.get(t, 0) - others
        if st.ticket.shares > free:
            return (f"sells {st.ticket.shares} {t} but only {max(free, 0)} are free (account "
                    f"{int(positions.get(t, 0))}, SIP trader {self.auto_held.get(t, 0)}, other tickets {others})")
        return ''

    def _short_check(self, st: TicketState, positions: dict) -> str:
        """'' when a short ticket may sell short here, else why not: never a ticker held long (the account or
        the SIP trader: a short sale there would sell those shares). The short gate is checked by _entries."""
        t = st.ticket.ticker
        held, auto = int(positions.get(t, 0) or 0), int(self.auto_held.get(t, 0) or 0)
        if held > 0 or auto > 0:
            return (f"the account holds {held} {t} long (SIP trader {auto}): sell those shares, a short sale "
                    "would sell them")
        return ''

    def _cancel_ticket(self, st: TicketState) -> None:
        for o in st.open_orders():
            self._cancel(st, o, 'ticket cancelled')
        if not st.open_orders():
            held = f"; {st.held} shares stay in the account" if st.ticket.side == 'BUY' and st.held else ''
            if st.ticket.side == 'SHORT' and st.held:
                held = f"; {st.held} shares stay short (cover them by hand)"
            self._set_status(st, 'cancelled', 'cancelled by request' + held)

    def _entries(self, st: TicketState, last: float | None, states: list) -> None:
        """Place each buy (or short sale) tranche once a trading day until it has filled (gtc), or on its day
        (day)."""
        t = st.ticket
        short = t.side == 'SHORT'
        purpose = 'manual_short' if short else 'manual_buy'
        todo = []
        for i, tr in enumerate(t.tranches, start=1):
            leg = f"b{i}"
            left = int(tr['shares']) - int(round(st.leg_filled(leg)))
            working = [o for o in st.open_orders(purpose) if o['leg'] == leg]
            if left <= 0 or working:
                continue
            placed_today = any(o['leg'] == leg and o.get('day') == str(self.day) for o in st.orders.values())
            if placed_today:
                continue                         # cancelled or rejected today: not again until tomorrow
            if t.duration == 'day' and st.first_day and st.first_day != str(self.day):
                continue
            if self.phase != 'regular' and t.order_type == 'MARKET':
                continue
            todo.append((leg, left, tr.get('price')))
        if not todo:
            return
        if self.kill is not None and self.kill.tripped():
            reason = (f"kill switch: {self.kill.reason()} (no new manual {'short sales' if short else 'buys'}; "
                      "cancel the ticket or clear the switch)")
            if st.blocked != reason:
                self._record('blocked', st, reason=reason)
                st.blocked = reason
            return
        if short:
            from .short_trader import short_gate
            why = short_gate(self.settings, self.broker, self.mode, self.tpaths, self.day, kill=None, manual=True)
            if why and not st.orders:          # never sold short: the ticket can't be traded as entered
                self._set_status(st, 'refused', f"sell short not available: {why}")
                return
            if why:                             # part of the ladder is in: the rest waits (once each reason)
                reason = f"sell short not available now: {why}"
                if st.blocked != reason:
                    self._record('blocked', st, reason=reason)
                    st.blocked = reason
                return
            for leg, qty, price in todo:
                version = st.versions.get(leg, 0) + 1
                intent = OrderIntent(t.ticker, leg, 'SHORT', 'LIMIT', qty, client_order_id(self.day, st.id, leg, version),
                                     limit_price=price, purpose=purpose, session='ALL' if t.extended else 'CORE')
                self._place(st, [intent], version)
            return
        cost = sum(q * (p or last or 0) for _, q, p in todo)
        manual_working = sum(s.working_buy_cost() for s in states if s.status == 'active')
        warnings = buy_warnings(self.settings, self._settled(), cost, self.auto_working, manual_working)
        for w in warnings:
            self._record('warning', st, message=w)
            log.warning("manual %s %s: %s", t.ticker, st.id, w)
        session = 'ALL' if t.extended else 'CORE'
        for leg, qty, price in todo:
            version = st.versions.get(leg, 0) + 1
            intent = OrderIntent(t.ticker, leg, 'BUY', t.order_type, qty, client_order_id(self.day, st.id, leg, version),
                                 limit_price=price if t.order_type == 'LIMIT' else None, purpose='manual_buy',
                                 session=session if t.order_type == 'LIMIT' else 'CORE')
            self._place(st, [intent], version)

    def _exits(self, st: TicketState, last: float | None) -> None:
        """Keep the sells in line with the shares the ticket holds: target ladder legs (OCO with the stop in
        the regular session), a lone stop, or the watched stop's limit sell outside 9:30-16:00. A short's exits
        are the same with buys to cover: targets under it, the stop over it."""
        t = st.ticket
        short = t.side == 'SHORT'
        side, purpose = ('BUY', 'manual_cover') if short else ('SELL', 'manual_sell')
        slip = self.settings.ext_stop_slippage_pct / 100
        held = st.held
        targets = t.tranches if t.side == 'SELL' else t.targets
        open_exits = st.open_orders(purpose)
        stopping = [o for o in open_exits if o['leg'] == 'ws']
        if stopping:                            # the watched stop fired: keep its order marketable
            if last:
                for o in stopping:
                    if short:
                        price = round(last * (1 + slip), 2)
                        if (o.get('limit_price') or 0) < price - 0.005:
                            self._replace(st, o, limit_price=price)
                    else:
                        price = round(last * (1 - slip), 2)
                        if (o.get('limit_price') or 0) > price + 0.005:
                            self._replace(st, o, limit_price=max(price, 0.01))
            return
        if held <= 0:
            for o in open_exits:                # nothing left to sell / cover (e.g. a pair's other half)
                self._cancel(st, o, 'nothing left to cover' if short else 'nothing left to sell')
            return
        if not targets and not t.stop:
            return
        extended = self.phase != 'regular'
        hit = last is not None and t.stop and (last >= t.stop if short else last <= t.stop)
        if extended and hit:
            for o in open_exits:
                self._cancel(st, o, f"watched stop {t.stop:.2f}: last {last:.2f}")
            if st.open_orders(purpose):
                return                          # sell / cover once the cancels are in
            version = st.versions.get('ws', 0) + 1
            self._record('ext_stop', st, last=last, stop=t.stop, session=self.phase)
            price = round(last * (1 + slip), 2) if short else max(round(last * (1 - slip), 2), 0.01)
            self._place(st, [OrderIntent(t.ticker, 'ws', side, 'LIMIT', held,
                                         client_order_id(self.day, st.id, 'ws', version), limit_price=price,
                                         purpose=purpose, session='ALL')], version)
            return
        want = self._exit_plan(st, targets, held, extended)
        have = sorted((o['leg'], int(o['quantity'] - (o.get('filled_qty') or 0)), o['order_type']) for o in open_exits)
        if sorted((i.leg, i.quantity, i.order_type) for i in want) == have:
            return
        if open_exits:
            for o in open_exits:
                self._cancel(st, o, f"re-place the {'covers' if short else 'sells'} for {held} shares "
                                    f"({self.phase or 'closed'} session)")
            if st.open_orders(purpose):
                return                          # re-place next pass, once the cancels are in
            want = self._exit_plan(st, targets, held, extended)
        groups = {}
        for i in want:
            groups.setdefault(i.combo_id or i.client_order_id, []).append(i)
        for group in groups.values():
            self._place(st, group, int(group[0].client_order_id.rsplit('v', 1)[1]))

    def _exit_plan(self, st: TicketState, targets: list, held: int, extended: bool) -> list[OrderIntent]:
        t = st.ticket
        side, purpose = ('BUY', 'manual_cover') if t.side == 'SHORT' else ('SELL', 'manual_sell')
        session = 'ALL' if t.extended else 'CORE'
        legs = []                                # (index, qty, price)
        if targets:
            left = [(i, int(x['shares']) - int(round(st.leg_filled(f"t{i}"))), x['price'])
                    for i, x in enumerate(targets, start=1)]
            left = [x for x in left if x[1] > 0] or [(len(targets), held, targets[-1]['price'])]
            for (i, _, price), qty in zip(left, weighted_split(held, [q for _, q, _ in left])):
                if qty > 0:
                    legs.append((i, qty, price))
            covered = sum(q for _, q, _ in legs)
        else:
            covered = 0
        out = []
        for i, qty, price in legs:
            leg = f"t{i}"
            v = st.versions.get(leg, 0) + 1
            if t.order_type == 'MARKET' and t.side == 'SELL':
                if extended:
                    continue
                out.append(OrderIntent(t.ticker, leg, 'SELL', 'MARKET', qty, client_order_id(self.day, st.id, leg, v),
                                       purpose='manual_sell'))
                continue
            if t.stop and not extended:
                combo = client_order_id(self.day, st.id, f"c{i}", v)
                out.append(OrderIntent(t.ticker, leg, side, 'LIMIT', qty, client_order_id(self.day, st.id, leg, v),
                                       limit_price=price, combo_type='OCO', combo_id=combo, purpose=purpose))
                out.append(OrderIntent(t.ticker, f"s{i}", side, 'STOP_LOSS', qty,
                                       client_order_id(self.day, st.id, f"s{i}", v), stop_price=t.stop,
                                       combo_type='OCO', combo_id=combo, purpose=purpose))
            else:
                out.append(OrderIntent(t.ticker, leg, side, 'LIMIT', qty, client_order_id(self.day, st.id, leg, v),
                                       limit_price=price, purpose=purpose, session=session))
        rest = held - covered
        if rest > 0 and t.stop and not extended:  # shares no target covers: a lone stop
            v = st.versions.get('sx', 0) + 1
            out.append(OrderIntent(t.ticker, 'sx', side, 'STOP_LOSS', rest, client_order_id(self.day, st.id, 'sx', v),
                                   stop_price=t.stop, purpose=purpose))
        if extended and not t.extended:
            return []
        return out

    def _finish(self, st: TicketState) -> None:
        t = st.ticket
        if t.side == 'SHORT':
            entries_left = any(int(tr['shares']) - int(round(st.leg_filled(f"b{i}"))) > 0
                               for i, tr in enumerate(t.tranches, start=1))
            if entries_left or st.open_orders('manual_short') or st.held > 0 or st.open_orders():
                return
            what = f"sold short {int(st.sold)} at {st.avg_sell() or 0:.2f}"
            if st.bought:
                what += f", covered {int(st.bought)} at {st.avg_buy() or 0:.2f}"
            self._set_status(st, 'done', what)
            return
        if t.side == 'SELL':
            if st.held <= 0 and not st.open_orders():
                self._set_status(st, 'done', f"sold {int(st.sold)} at {st.avg_sell() or 0:.2f}")
            return
        entries_left = any(int(tr['shares']) - int(round(st.leg_filled(f"b{i}"))) > 0
                           for i, tr in enumerate(t.tranches, start=1))
        if entries_left or st.open_orders('manual_buy'):
            return
        if (t.targets or t.stop) and st.held > 0:
            return
        if not st.open_orders():
            what = f"bought {int(st.bought)} at {st.avg_buy() or 0:.2f}"
            if st.sold:
                what += f", sold {int(st.sold)} at {st.avg_sell() or 0:.2f}"
            self._set_status(st, 'done', what)

    # ---- broker calls, each a manual ledger line ----

    def _settled(self):
        try:
            return self.broker.settled_cash()
        except BrokerError as error:
            log.warning("settled cash unavailable (%s)", error)
            return None

    def _guard(self, kind: str, intents: list, reducing: bool) -> None:
        """The order guard before a manual request (order_guard.py): the position-count check for buys and the
        order-rate cap. Raises OrderGuardRefused (one ticket's error, never sent); a cap breach or a runaway trips
        the kill switch."""
        buys = {}
        for i in intents:
            if str(i.side).upper() == 'BUY' and i.ticker not in self._manual_held():
                buys[i.ticker] = buys.get(i.ticker, 0) + 1
        if buys:
            why, runaway = order_guard.check_buys(self.broker, self.settings, self.mode, buys, [])
            if why:
                if runaway:
                    order_guard.trip_kill(self.kill, why, self.mode, self.now)
                raise order_guard.OrderGuardRefused(why, runaway)
        why = self.order_rate.admit(kind, len(intents) or 1, reducing)
        if why:
            order_guard.trip_kill(self.kill, why, self.mode, self.now)
            raise order_guard.OrderGuardRefused(why)

    def _manual_held(self) -> set:
        """Tickers held now (a manual buy of a held ticker adds to it: never a new position)."""
        try:
            return {t for t, q in (self.broker.positions() or {}).items() if (q or 0) > 0}
        except BrokerError:
            return set()

    def _place(self, st: TicketState, intents: list, version: int) -> None:
        self._guard('place', intents, all(str(i.side).upper() == 'SELL' for i in intents))
        orders = [i.to_webull() for i in intents]
        combo_id = intents[0].combo_id if intents[0].combo_type == 'OCO' else None
        preview_orders(self.broker, orders, combo_id)
        res = self.broker.place(orders, combo_id)
        for i in intents:
            self._record('placed', st, intent=i.record(), order_id=(res or {}).get('order_id'), version=version,
                         day=str(self.day))
            o = i.record()
            o.update(status='PLACED', filled_qty=0, filled_price=None, day=str(self.day))
            st.orders[i.client_order_id] = o
            st.versions[i.leg] = max(st.versions.get(i.leg, 0), version)
            st.first_day = st.first_day or str(self.day)
            log.info("Manual %s: placed %s %s %s x%d %s", st.id, i.ticker, i.leg, i.order_type, i.quantity,
                     i.limit_price or i.stop_price or '')
            self.notes.append(f"{st.id} placed {i.side} {i.ticker} {i.leg} {i.order_type} x{i.quantity}"
                              + (f" @ {i.limit_price or i.stop_price}" if (i.limit_price or i.stop_price) else ''))
        for i in intents:                       # a market order fills at once: book it in the same pass
            if i.order_type == 'MARKET':
                if self.throttle:
                    self.sleep(self.throttle)
                d = self.broker.order(i.client_order_id)
                o = st.orders[i.client_order_id]
                if d and (d.get('status') != o['status'] or (d.get('filled_qty') or 0) != (o.get('filled_qty') or 0)):
                    rec = {k: v for k, v in d.items() if k != 'client_order_id'}
                    self._record('status', st, client_order_id=i.client_order_id, **rec)
                    _apply_fill(st, o, rec)

    def _replace(self, st: TicketState, o: dict, **change) -> None:
        self._guard('replace', [], False)
        self.broker.replace(o['client_order_id'], **change)
        self._record('replaced', st, client_order_id=o['client_order_id'], **change)
        o.update(change)

    def _cancel(self, st: TicketState, o: dict, reason: str) -> None:
        self._guard('cancel', [], True)
        self.broker.cancel(o['client_order_id'])
        self._record('cancel_requested', st, client_order_id=o['client_order_id'], reason=reason)
        if self.throttle:
            self.sleep(self.throttle)
        d = self.broker.order(o['client_order_id'])
        if d and d.get('status') != o['status']:
            rec = {k: v for k, v in d.items() if k != 'client_order_id'}
            self._record('status', st, client_order_id=o['client_order_id'], **rec)
            _apply_fill(st, o, rec)


def status_view(mode: str, settings, tpaths, broker, now: datetime.datetime, kill=None, quotes: dict | None = None) -> dict:
    """What the window shows next to the order form: cash, the reserve, positions and who holds them."""
    state = Ledger(tpaths.ledger_file(mode, now.date())).state()
    cash = broker.cash_balances()
    positions = broker.positions()
    states, _ = load_book(ManualPaths(tpaths, mode))
    active = [s for s in states if s.status in ACTIVE]
    tickets_holding, tickets_short = {}, {}
    for s in active:
        if s.ticket.side == 'SHORT':
            if s.held:
                tickets_short[s.ticket.ticker] = tickets_short.get(s.ticket.ticker, 0) + s.held
        elif s.held and (s.ticket.side == 'SELL' or s.ticket.targets or s.ticket.stop):
            tickets_holding[s.ticket.ticker] = tickets_holding.get(s.ticket.ticker, 0) + s.held
    return {'mode': mode, 'time': now.isoformat(timespec='seconds'), 'session': risk.session_of(now) or 'closed',
            'kill': (kill.reason() if kill is not None and kill.tripped() else ''),
            'cash': cash, 'positions': positions,
            'auto_held': {t: h.shares for t, h in state.held().items()},
            'tickets_selling': tickets_holding,
            'tickets_short': tickets_short,
            'auto_working_buys': round(state.working_buy_cost(), 2),
            'manual_working_buys': round(sum(s.working_buy_cost() for s in active), 2),
            'reserve_floor': reserve_floor(settings),
            'settings': {k: getattr(settings, k) for k in ('max_position_dollars', 'goal_min_capital_pct',
                                                           'goal_base_capital', 'ext_stop_slippage_pct',
                                                           'max_limit_drift_pct')},
            'quotes': quotes or {},
            'working_orders': _working_orders(state, active),
            'averages': _averages(state, active)}


def _working_orders(state, active: list) -> list[dict]:
    """Every working order the window can draw on its chart: the SIP trader's (today's ledger) and the manual
    tickets', [{'ticker', 'by' sip|manual, 'ticket', 'side', 'order_type', 'price', 'stop', 'quantity', 'leg'}]."""
    def row(o, by, ticket=''):
        return {'ticker': o.get('ticker'), 'by': by, 'ticket': ticket, 'side': o.get('side'),
                'order_type': o.get('order_type'), 'price': o.get('limit_price'), 'stop': o.get('stop_price'),
                'quantity': int((o.get('quantity') or 0) - (o.get('filled_qty') or 0)), 'leg': o.get('leg')}
    out = [row(o, 'sip') for o in state.open_orders()]
    for s in active:
        out += [row(o, 'manual', s.id) for o in s.open_orders()]
    return out


def _averages(state, active: list) -> dict:
    """{ticker: [{'by', 'shares' (negative: short), 'average'}]}: the positions the window marks on its chart."""
    out = {}
    for t, h in state.held().items():
        out.setdefault(t, []).append({'by': 'sip', 'shares': h.shares, 'average': round(h.avg_cost, 4)})
    for s in active:
        if s.held <= 0:
            continue
        if s.ticket.side == 'SHORT' and s.avg_sell():
            out.setdefault(s.ticket.ticker, []).append({'by': 'manual', 'ticket': s.id, 'shares': -s.held,
                                                        'average': s.avg_sell()})
        elif s.ticket.side == 'BUY' and s.avg_buy():
            out.setdefault(s.ticket.ticker, []).append({'by': 'manual', 'ticket': s.id, 'shares': s.held,
                                                        'average': s.avg_buy()})
    return out
