# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""Orders and fills, and the VirtualBroker (fills on recorded 1 minute bars).

Fill rules on a 1 minute bar (an order works from the first bar that starts at or after it was placed):
  market: the bar's open;  buy limit: low <= limit, at min(open, limit);  sell limit: high >= limit, at
  max(open, limit);  sell stop: low <= stop, at min(open, stop) (a gap fills at the open). In one bar the sell stops
  of a symbol are filled before its sell limits (the careful assumption when both are touched).
The short side mirrors it: a short sale limit fills as a sell limit, a cover limit as a buy limit, a cover stop (a
  buy stop over the price): high >= stop, at max(open, stop); cover stops before cover limits in one bar.
Outside the regular session (a pre / post-market bar) no broker rests a plain stop order, so an exit stop is not
  filled at its stop price there: a bar that trades through it TRIGGERS it (no fill on that bar; reported by
  take_triggered()), and it then fills at the NEXT bar's open of the symbol (any session).
That is the best case. Under "realistic" rules (A435, fill_rules.py, by the bar's time): a market or stop fill pays a
  half spread and slippage; a limit fills when the bar opens at or beyond it (paying the spread, never past the limit)
  or trades a tick through it, not on a touch; an entry fills once a part of the volume traded at its price covers it;
  an exit always fills, at a worse price when it is large for the bar. Quote exits pay the bid / ask.
"""
import copy
import enum
from dataclasses import dataclass, field

from osa.calendar import market as cal
from osa.core.types import PX_SCALE, Side, _llround, buys

from .fill_rules import fill_rules_at, order_delay_at


class OrderType(enum.Enum):
    Market = "MARKET"
    Limit = "LIMIT"
    Stop = "STOP"


class Purpose(enum.Enum):
    Entry = "entry"
    Target = "target"
    Stop = "stop"
    Exit = "exit"
    Flatten = "flatten"


def order_type_name(t):
    return t.value


def purpose_name(p):
    return p.value


@dataclass
class OrderIntent:
    symbol: str = ""
    side: Side = Side.Buy
    type: OrderType = OrderType.Limit
    qty: int = 0
    limit: int = 0       # Limit orders
    stop: int = 0        # Stop orders
    purpose: Purpose = Purpose.Entry
    tag: str = ""        # the strategy's own label (b1, t1, sl ...)
    risk_stop: int = 0   # an entry: the stop its risk is measured to (the risk gate reads it)


@dataclass
class Order:
    id: int = 0
    in_: OrderIntent = field(default_factory=OrderIntent)
    placed: int = 0
    open: bool = True


@dataclass
class Fill:
    order_id: int = 0
    symbol: str = ""
    side: Side = Side.Buy
    qty: int = 0
    price: int = 0
    t: int = 0
    purpose: Purpose = Purpose.Entry
    tag: str = ""


@dataclass
class Quote:
    """A214: the latest bid / ask of a symbol: t = the quote's own time, seen = when the feed read it."""
    symbol: str = ""
    bid: int = 0
    ask: int = 0
    t: int = 0
    seen: int = 0


def _rank_entry(side):
    return side in (Side.Buy, Side.Short)


def _half_spread(r, price, bar):
    ses = cal.session_at(bar.t)
    ext = ses in (cal.Session.Pre, cal.Session.Post)
    return max(r.min_half_spread * PX_SCALE, price * (r.half_spread_ext_bps if ext else r.half_spread_bps) / 1e4)


def _costed(r, i, price, bar):
    """What a market or stop fill at `price` costs or gives under the rules at the bar."""
    if r is None or price <= 0:
        return price
    cost = _half_spread(r, price, bar) + price * r.slippage_bps / 1e4
    exit_ = i.side in (Side.Sell, Side.Cover)
    part = bar.v * r.participation_pct / 100
    if exit_ and part > 0 and i.qty > part:
        cost += price * min(r.impact_max_bps, r.impact_bps * (i.qty / part)) / 1e4
    c = _llround(cost)
    return price + c if buys(i.side) else max(1, price - c)


def _limit_fills(r, i, bar):
    """A limit's fill under realistic rules: the bar opens at or beyond it, or trades through it by a tick.
    The price, or None."""
    tick = 100 if i.limit >= PX_SCALE else 1
    half = _llround(_half_spread(r, bar.o, bar))
    if buys(i.side):
        if bar.o + half <= i.limit:
            return bar.o + half   # marketable at the open
        if bar.l <= i.limit - tick:
            return i.limit
        return None
    if bar.o - half >= i.limit:
        return bar.o - half
    if bar.h >= i.limit + tick:
        return i.limit
    return None


def _stops_first(o):
    return (0 if o.in_.type == OrderType.Stop else 1, o.id)


class VirtualBroker:
    def __init__(self):
        self._orders = {}            # id -> Order (ids ascend, so dict order = id order)
        self._next = 1
        self._triggered = set()
        self._new_triggered = []
        self._rules = []      # A435: the fill rules by time; none: simple
        self._volume = {}     # an entry's part of the volume traded at its price so far

    def submit(self, intent, now):
        o = Order(self._next, copy.copy(intent), now, True)
        self._next += 1
        self._orders[o.id] = o
        return o.id

    def restore(self, o):
        """Recovery: an order read back from the journal (keeps its id)."""
        self._orders[o.id] = o
        self._orders = dict(sorted(self._orders.items()))
        self._next = max(self._next, o.id + 1)

    def cancel(self, oid):
        o = self._orders.get(oid)
        if o is None or not o.open:
            return False
        o.open = False
        return True

    def order(self, oid):
        return self._orders.get(oid)

    def open_orders(self, symbol=""):
        return [o for o in self._orders.values() if o.open and (not symbol or o.in_.symbol == symbol)]

    def triggered(self, oid):
        return oid in self._triggered

    def set_triggered(self, oid):
        self._triggered.add(oid)

    def next_id(self):
        """The id the next order gets; a restored book keeps it, so a filled order's id is never given again."""
        return self._next

    def set_next_id(self, i):
        self._next = max(self._next, i)

    def set_fill_rules(self, r):
        self._rules = list(r)

    def fill_rules(self):
        return self._rules

    def take_triggered(self):
        v, self._new_triggered = self._new_triggered, []
        return v

    def on_bar(self, symbol, bar):
        """The fills one finished bar of a symbol produces (in fill order)."""
        delay = order_delay_at(self._rules, bar.t)   # 0: the bar that starts at the order's date may fill it
        work = [o for o in self._orders.values() if o.open and o.in_.symbol == symbol and o.placed + delay <= bar.t]

        # market first, then the entries, then the exits' stops, then the exits' limits; by id inside each group
        def rank(o):
            if o.in_.type == OrderType.Market or o.id in self._triggered:
                return 0
            if _rank_entry(o.in_.side):
                return 1
            return 2 if o.in_.type == OrderType.Stop else 3

        work.sort(key=lambda o: (rank(o), o.id))
        ses = cal.session_at(bar.t)
        extended = ses in (cal.Session.Pre, cal.Session.Post)
        real = fill_rules_at(self._rules, bar.t)
        fills = []
        for o in work:
            i = o.in_
            hit, price = False, 0
            if i.type == OrderType.Market or o.id in self._triggered:
                hit, price = True, _costed(real, i, bar.o, bar)
            elif i.type == OrderType.Limit and real is not None:
                p = _limit_fills(real, i, bar)
                hit, price = p is not None, p or 0
            elif i.type == OrderType.Limit:
                if buys(i.side) and bar.l <= i.limit:
                    hit, price = True, min(bar.o, i.limit)
                elif not buys(i.side) and bar.h >= i.limit:
                    hit, price = True, max(bar.o, i.limit)
            elif i.type == OrderType.Stop:
                if not buys(i.side) and bar.l <= i.stop:
                    hit, price = True, min(bar.o, i.stop)
                elif buys(i.side) and bar.h >= i.stop:
                    hit, price = True, max(bar.o, i.stop)
                price = _costed(real, i, price, bar)
            if not hit:
                continue
            if i.type == OrderType.Stop and not _rank_entry(i.side) and o.id not in self._triggered and extended:
                self._triggered.add(o.id)
                self._new_triggered.append(o.id)
                continue
            if real is not None and _rank_entry(i.side) and bar.v > 0:   # no volume known: not held back
                got = self._volume.get(o.id, 0.0) + bar.v * real.participation_pct / 100
                self._volume[o.id] = got
                if got < float(i.qty):
                    continue   # still working
            self._volume.pop(o.id, None)
            o.open = False
            fills.append(Fill(o.id, i.symbol, i.side, i.qty, price, bar.t, i.purpose, i.tag))
        return fills

    def stops_on_fill_bar(self, symbol, bar):
        """A191: the exit stops placed after `bar` started (the ones an entry filled in that bar just placed) are
        checked on that same bar: a sell stop its low reached (a cover stop its high reached) fills at the stop price
        (or the open beyond it, A435). Outside the regular session it triggers (the next bar's open), as on_bar does."""
        fills = []
        extended = cal.session_at(bar.t) in (cal.Session.Pre, cal.Session.Post)
        for o in self._orders.values():
            i = o.in_
            if not o.open or i.symbol != symbol or o.placed <= bar.t or i.type != OrderType.Stop:
                continue
            if i.side not in (Side.Sell, Side.Cover) or o.id in self._triggered:
                continue
            if not (bar.l <= i.stop if i.side == Side.Sell else bar.h >= i.stop):
                continue
            if extended:
                self._triggered.add(o.id)
                self._new_triggered.append(o.id)
                continue
            o.open = False
            price = min(bar.o, i.stop) if i.side == Side.Sell else max(bar.o, i.stop)
            fills.append(Fill(o.id, i.symbol, i.side, i.qty, _costed(fill_rules_at(self._rules, bar.t), i, price, bar),
                              bar.t, i.purpose, i.tag))
        return fills

    def exits_on_late_bar(self, symbol, bar):
        """A199: a bar that landed after its minute was traded: only its exits (stops, then limits, by id), as
        on_bar would have filled them then; an exit stop outside the regular session triggers. Market orders and
        triggered stops wait for the next bar."""
        delay = order_delay_at(self._rules, bar.t)
        work = [o for o in self._orders.values()
                if o.open and o.in_.symbol == symbol and o.placed + delay <= bar.t and o.id not in self._triggered
                and o.in_.side in (Side.Sell, Side.Cover) and o.in_.type != OrderType.Market]
        work.sort(key=_stops_first)
        extended = cal.session_at(bar.t) in (cal.Session.Pre, cal.Session.Post)
        real = fill_rules_at(self._rules, bar.t)
        fills = []
        for o in work:
            i = o.in_
            sell = i.side == Side.Sell
            if i.type == OrderType.Stop:
                hit = bar.l <= i.stop if sell else bar.h >= i.stop
                price = min(bar.o, i.stop) if sell else max(bar.o, i.stop)
                if hit and extended:
                    self._triggered.add(o.id)
                    self._new_triggered.append(o.id)
                    continue
                price = _costed(real, i, price, bar)
            elif real is not None:
                p = _limit_fills(real, i, bar)
                hit, price = p is not None, p or 0
            else:
                hit = bar.h >= i.limit if sell else bar.l <= i.limit
                price = max(bar.o, i.limit) if sell else min(bar.o, i.limit)
            if not hit:
                continue
            o.open = False
            fills.append(Fill(o.id, i.symbol, i.side, i.qty, price, bar.t, i.purpose, i.tag))
        return fills

    def exits_on_quote(self, q, fill_t, apply=True):
        """A214: a held symbol with no 1 minute bar in a minute: its exit stops and limits placed by q.seen checked
        against the quote (stops before limits, by id): a sell stop on bid <= stop, a sell limit on bid >= limit (at
        the bid); a cover stop on ask >= stop, a cover limit on ask <= limit (at the ask). A222: a carried long's sale
        (market, tag "carried") fills at the first usable bid, a carried short's cover at the ask. apply False: nothing is filled."""
        work = []
        delay = order_delay_at(self._rules, fill_t)
        for o in self._orders.values():
            i = o.in_
            if not o.open or i.symbol != q.symbol or o.placed + delay > q.seen or o.id in self._triggered:
                continue
            if i.side not in (Side.Sell, Side.Cover):
                continue
            carried = i.type == OrderType.Market and i.tag == "carried"
            if i.type not in (OrderType.Stop, OrderType.Limit) and not carried:
                continue
            work.append(o)
        work.sort(key=_stops_first)
        fills = []
        for o in work:
            i = o.in_
            sell = i.side == Side.Sell
            if i.type == OrderType.Market:
                hit = (q.bid if sell else q.ask) > 0
            elif i.type == OrderType.Stop:
                hit = q.bid <= i.stop if sell else q.ask >= i.stop
            else:
                hit = q.bid >= i.limit if sell else q.ask <= i.limit
            if not hit:
                continue
            if apply:
                o.open = False
            fills.append(Fill(o.id, i.symbol, i.side, i.qty, q.bid if sell else q.ask, fill_t, i.purpose, i.tag))
        return fills
