# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Append-only JSONL journal of one trading day ($OSA_DATA/trading/webull/<mode>/<date>.jsonl).

Every intent, risk refusal, place / cancel, status change, fill, error and kill is one line. The file is
the audit trail and the source of "what the trader owns": positions it didn't open are never touched.
"""

from __future__ import annotations

import datetime
import json
import os
from dataclasses import dataclass, field
from pathlib import Path

OPEN_STATUSES = ('PLACED', 'SUBMITTED', 'PENDING', 'PARTIAL_FILLED')
DONE_STATUSES = ('FILLED', 'CANCELLED', 'FAILED')


class LedgerWriteError(BaseException):
    """A ledger line that could not be written (disk full, a read-only folder): it ends the run loudly (PROD ledger.h
    11/20: an order whose 'placed' line is lost would be an unseen position). A BaseException on purpose, like
    SystemExit: the trader's per-ticker and per-book 'except Exception' handlers never swallow it; the command line
    (broker/cli.py) reports it and exits 2."""


def reject_key(r: dict) -> tuple:
    """The identity of a refused order: the same key is never sent again unchanged too often."""
    price = r.get('price')
    return (r.get('ticker'), r.get('side'), r.get('order_type'), None if price is None else round(float(price), 2))


@dataclass
class Holding:
    """What the trader holds in one ticker today, from its own fills. bought / cost / sold / proceeds are the day's
    totals (cash and settlement). A ticker bought again after it was sold out (news_unlimited_trades: a runner
    re-entry) starts a new round trip: avg_cost and the open P&L are the current round's, realized adds up the
    closed rounds. With one round trip (every ticker before re-entries) every number is as before."""
    bought: float = 0.0
    cost: float = 0.0
    sold: float = 0.0
    proceeds: float = 0.0
    rounds: int = 0                 # round trips started today
    closed: float = 0.0             # realized P&L of the closed earlier rounds
    r_bought: float = 0.0           # the current round's shares bought / cost / sold / proceeds
    r_cost: float = 0.0
    r_sold: float = 0.0
    r_proceeds: float = 0.0
    carry_cost: float = 0.0         # the cost of shares adopted from an overnight carry (bought on an earlier day)

    @property
    def shares(self) -> int:
        return int(round(self.bought - self.sold))

    @property
    def avg_cost(self) -> float:
        return self.r_cost / self.r_bought if self.r_bought else 0.0

    @property
    def realized(self) -> float:
        return self.closed + self.r_proceeds - self.avg_cost * self.r_sold

    def buy(self, qty: float, price: float) -> None:
        if self.rounds == 0 or (self.shares <= 0 and self.r_sold > 0):
            self.closed = self.realized if self.rounds else 0.0      # the last round is closed: start a new one
            self.r_bought = self.r_cost = self.r_sold = self.r_proceeds = 0.0
            self.rounds += 1
        self.bought += qty
        self.cost += qty * price
        self.r_bought += qty
        self.r_cost += qty * price

    def sell(self, qty: float, price: float) -> None:
        self.sold += qty
        self.proceeds += qty * price
        self.r_sold += qty
        self.r_proceeds += qty * price


@dataclass
class DayState:
    """The ledger folded into the numbers the trader and the risk checks need."""
    orders: dict = field(default_factory=dict)           # client_order_id -> order record
    holdings: dict = field(default_factory=dict)         # ticker -> Holding
    entry_modes: dict = field(default_factory=dict)      # ticker -> entry mode (fixed once chosen)
    exit_modes: dict = field(default_factory=dict)       # ticker -> exit mode (only ever downgraded)
    exit_versions: dict = field(default_factory=dict)    # ticker -> version of the live exit orders
    stops: dict = field(default_factory=dict)            # ticker -> current stop price of the exits
    start_cash: float | None = None                      # settled cash at the first cycle of the day
    placed: int = 0                                      # place + replace requests today
    error_streak: int = 0                                # cycles in a row with an infrastructure error
    flattened: bool = False
    rejects: list = field(default_factory=list)          # 'reject' records: orders the broker refused
    fallbacks: dict = field(default_factory=dict)        # ticker -> (session, time) of its last exit fallback
    lockouts: dict = field(default_factory=dict)         # ticker -> session it was locked out in

    def open_orders(self, ticker: str | None = None, purpose: str | None = None) -> list[dict]:
        return [o for o in self.orders.values() if o['status'] in OPEN_STATUSES
                and (ticker is None or o['ticker'] == ticker) and (purpose is None or o['purpose'] == purpose)]

    def held(self) -> dict:
        return {t: h for t, h in self.holdings.items() if h.shares > 0}

    def working_buy_cost(self) -> float:
        return sum((o['quantity'] - o.get('filled_qty', 0)) * (o.get('limit_price') or 0)
                   for o in self.open_orders(purpose='entry'))

    def bought_cost(self) -> float:
        return sum(h.cost - h.carry_cost for h in self.holdings.values())     # a carry was paid for on its own day

    def exposure(self, prices: dict | None = None) -> float:
        """Open positions at cost (or last price when known) plus the working buys."""
        prices = prices or {}
        held = sum(h.shares * (prices.get(t) or h.avg_cost) for t, h in self.held().items())
        return held + self.working_buy_cost()

    def sold_proceeds(self) -> float:
        """Today's sale proceeds: unsettled until the next trading day (T+1), never spendable today."""
        return sum(h.proceeds for h in self.holdings.values())

    def day_pnl(self, prices: dict | None = None) -> float:
        prices = prices or {}
        realized = sum(h.realized for h in self.holdings.values())
        unrealized = sum(h.shares * ((prices.get(t) or h.avg_cost) - h.avg_cost) for t, h in self.held().items())
        return realized + unrealized

    def entries(self) -> dict:
        """ticker -> time its first entry buy was placed, for every entry that filled or still works (a buy
        cancelled unfilled gives the entry back)."""
        out = {}
        for o in self.orders.values():
            if o['purpose'] != 'entry':
                continue
            h = self.holdings.get(o['ticker'])
            if (h and h.bought > 0) or o['status'] in OPEN_STATUSES:
                t = o.get('placed_at') or ''
                if o['ticker'] not in out or t < out[o['ticker']]:
                    out[o['ticker']] = t
        return out

    def tickers_traded(self) -> set:
        return {o['ticker'] for o in self.orders.values() if o['purpose'] == 'entry'}

    def reject_count(self, key: tuple) -> int:
        """Refusals of the same order: (ticker, side, order type, price)."""
        return sum(1 for r in self.rejects if reject_key(r) == key)

    def ticker_rejects(self, ticker: str, session: str | None, purpose: str | None = None) -> list[dict]:
        """The ticker's refusals in a session (pre / regular / post / closed)."""
        return [r for r in self.rejects if r.get('ticker') == ticker and r.get('session') == (session or 'closed')
                and (purpose is None or r.get('purpose') == purpose)]

    def fallback_pending(self, ticker: str, session: str | None) -> bool:
        """An exit fallback (a refused exit) this session whose marketable sell isn't placed yet."""
        fb = self.fallbacks.get(ticker)
        if not fb or fb[0] != (session or 'closed'):
            return False
        return not any(o['ticker'] == ticker and o['leg'] == 'xs' and (o.get('placed_at') or '') >= fb[1]
                       for o in self.orders.values())


class Ledger:
    # OSA_LEDGER_VERIFY=1 (the tests): every state() also rebuilds from scratch and fails if the cached one
    # differs, i.e. a caller changed a returned DayState in place
    verify = os.environ.get('OSA_LEDGER_VERIFY', '') not in ('', '0')

    def __init__(self, path: Path, clock=None):
        self.path = Path(path)
        self.clock = clock or datetime.datetime.now
        self.records: list[dict] = []
        self._cache = None                    # (id of records, record count, DayState): state() is folded once
        if self.path.exists():
            for line in self.path.read_text().splitlines():
                line = line.strip()
                if line:
                    try:
                        self.records.append(json.loads(line))
                    except ValueError:
                        continue      # a torn last line from a crash: skip it, the rest still counts

    def append(self, event: str, **data) -> dict:
        record = {'time': self.clock().isoformat(timespec='seconds'), 'event': event, **data}
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
        except OSError as error:
            raise LedgerWriteError(f"ledger {self.path}: write failed ({event}): {error}") from error
        line = (json.dumps(record, default=str) + '\n').encode()
        try:
            with open(self.path, 'a+b') as f:
                if f.seek(0, os.SEEK_END) > 0:
                    f.seek(-1, os.SEEK_END)
                    if f.read(1) != b'\n':      # a torn last line (crash, sync): end it so this record stays whole
                        line = b'\n' + line
                f.write(line)
                f.flush()
        except OSError as error:
            raise LedgerWriteError(f"ledger {self.path}: write failed ({event}): {error}") from error
        self.records.append(record)
        self._cache = None
        return record

    def state(self) -> DayState:
        """The day folded from the records. Cached until the records change (append, or a new records list);
        callers share the returned DayState and must never change it."""
        key = (id(self.records), len(self.records))
        if self._cache is None or self._cache[:2] != key:
            self._cache = key + (self._fold(),)
        elif self.verify:
            fresh = self._fold()
            if fresh != self._cache[2]:
                raise AssertionError(f"ledger {self.path}: a caller changed the cached DayState")
        return self._cache[2]

    def _fold(self) -> DayState:
        s = DayState()
        for r in self.records:
            ev = r['event']
            if ev == 'start_of_day' and s.start_cash is None:
                s.start_cash = r.get('settled_cash')
            elif ev == 'entry_mode':
                s.entry_modes.setdefault(r['ticker'], r['mode'])
            elif ev == 'exit_mode':
                s.exit_modes[r['ticker']] = r['mode']
            elif ev == 'placed':
                o = dict(r['intent'])
                o.update(status='PLACED', filled_qty=0, filled_price=None, order_id=r.get('order_id'),
                         placed_at=r.get('time'))
                s.orders[o['client_order_id']] = o
                s.placed += 1
                if o['purpose'] == 'exit':
                    s.exit_versions[o['ticker']] = r.get('version', 1)
                    if o['order_type'] == 'STOP_LOSS':
                        s.stops[o['ticker']] = o.get('stop_price')
            elif ev == 'replaced':
                o = s.orders.get(r['client_order_id'])
                if o:
                    o.update({k: v for k, v in r.items() if k in ('limit_price', 'stop_price', 'quantity')})
                    if o['order_type'] == 'STOP_LOSS' and r.get('stop_price') is not None:
                        s.stops[o['ticker']] = r['stop_price']
                s.placed += 1
            elif ev == 'status':
                o = s.orders.get(r['client_order_id'])
                if o:
                    self._apply_fill(s, o, r)
            elif ev == 'stop_level':           # a watched (pre-market / after hours) stop moved
                s.stops[r['ticker']] = r['stop_price']
            elif ev == 'error':                # infrastructure errors count once a cycle; refusals never
                if r.get('counts', True):
                    s.error_streak += 1
            elif ev == 'reject':
                if r.get('counts', True):            # a stop through the market never counts
                    s.rejects.append(r)
            elif ev == 'exit_fallback':
                s.fallbacks[r['ticker']] = (r.get('session'), r.get('time') or '')
            elif ev == 'lockout':
                s.lockouts[r['ticker']] = r.get('session')
            elif ev == 'cycle_ok':
                s.error_streak = 0
            elif ev == 'flattened':
                s.flattened = True
            elif ev == 'adopted_carry':        # the previous day's overnight carry, booked into today (broker/carry.py)
                h = s.holdings.setdefault(r['ticker'], Holding())
                cost = float(r.get('mark') or r.get('avg_cost') or 0.0)      # marked at the prior close
                h.buy(float(r.get('shares') or 0), cost)
                h.carry_cost += float(r.get('shares') or 0) * cost
        return s

    @staticmethod
    def _apply_fill(s: DayState, o: dict, r: dict) -> None:
        """Book the newly filled shares of a status update into the ticker's holding."""
        new_qty = float(r.get('filled_qty') or 0)
        price = r.get('filled_price')
        delta = new_qty - float(o.get('filled_qty') or 0)
        if delta > 0 and price is not None:
            h = s.holdings.setdefault(o['ticker'], Holding())
            if o['side'] == 'BUY':
                h.buy(delta, float(price))
            else:
                h.sell(delta, float(price))
        o.update(status=r.get('status', o['status']), filled_qty=max(new_qty, float(o.get('filled_qty') or 0)),
                 filled_price=price if price is not None else o.get('filled_price'))
