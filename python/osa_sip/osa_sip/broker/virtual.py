# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The virtual broker: a local simulated account the SIP trader trades in `--mode virtual`, the default for a dev
core (design rule 2026-10-30: the Webull paper account stays with production). Modeled on OCA's PaperBroker
(open_crypto python/oca_cip/oca_cip/broker/paper.py). No broker API is ever called.

The account lives in one file, trading/<api>/virtual/account.json (under the core's root), and carries over
from day to day:
  cash           settled cash; starts at the trade setting virtual_cash when the file is first made
  unsettled      long sale proceeds, settled the next weekday (T+1)
  positions      {symbol: {shares, cost}} - the long positions
  shorts         {symbol: {shares, proceeds, held, borrow_fees, opened, charged}} - the short positions
  margin         the margin flag (virtual_margin, default on): a margin account may short, a cash one may not
  orders         every order, by client_order_id, with its status, fills and why it did not fill; DAY orders
                 still working at the end of their session (16:00 for CORE, 20:00 for ALL) are cancelled
  last           the last price of each symbol the trader passed in (update_prices)

THE FILL MODEL (design rule 2026-10-30: "realistic: high-volume orders may not get placed or filled, very fast price
swings typically don't fill; account for every condition where a fill is not realistic"). Every knob is a
virtual_* trade setting (VirtualModel below). Deterministic: the one random draw (a touched limit) is seeded by
the order id and the bar, so a replay gives the same fills.

Fills come only from CLOSED 5 minute bars that started at or after the order was placed (the bar the order
went in on never fills it; a missing bar is no fill, never interpolated), walked in time order, stops and
urgent exits first (a bar that reaches both legs of an OCO pair counts as the stop). In each bar:
  halt          a regular-session bar with no volume, or a gap of 15 minutes or more between bars inside the
                regular session, is a halt (Yahoo's extended-hours bars have no volume at all: there the volume
                is unknown and the capacity comes from the median regular-session bar):
                nothing fills in it; on the bar it reopens, limits do not fill and stops fill at the reopen
  low volume    a bar under virtual_min_bar_volume shares fills nothing
  wide spread   the spread proxy (the bar's range on a thin bar, else virtual_spread_pct) over
                virtual_max_spread_pct: limits do not fill
  fast market   a bar whose range is over virtual_fast_range_atr x the 5 minute ATR of the bars before it, or
                that gaps past an entry limit (the bar before closed short of it, this one opens past it):
                limit entries do not fill; stops fill at the bar's worse extreme (the low for a sell, the high
                for a cover), or at the open when it gapped past the stop
  limit queue   a limit fills when the price trades THROUGH it by virtual_through_cents (or virtual_through_pct
                of the price, the larger); a bar that only touches it fills with virtual_touch_fill_prob
  volume        an order fills at most virtual_participation_pct of the bar's volume (shared by the symbol's
                orders in that bar); the rest stays working (PARTIAL_FILLED, at the average price)
  open / close  the 9:30 and 15:55 bars: participation and touch chance x virtual_open_close_factor
  extended      pre-market / after hours: only session-ALL limit orders, priced by replay.ext_fill_price (a
                limit fills only when a bar opens through it; a watched-stop or flatten sell fills a bar late);
                participation and touch chance x virtual_ext_liquidity_factor, slippage x
                virtual_ext_slippage_mult
  marketable    market, stop, watched-stop and flatten fills pay half the spread proxy plus virtual_slippage_pct
  short sales   SSR: once a stock trades virtual_ssr_drop_pct under the prior close, a short fills only on an
                up bar (close over open); a symbol in virtual_hard_to_borrow is refused at placement
At placement the broker's own refusals (BrokerError, class 'reject'): a limit too far through the last price
(OPENAPI_ORDER_RISK_RULE_PRICE_AGGRESSIVE, replay.PRICE_BAND_PCT), an order over virtual_max_order_pct_adv of
the average daily volume, a buy or short the cash can't carry, a sell or cover over the position, a short in a
cash account, of a symbol held long, or hard to borrow.

Short selling: side SHORT sells short; a BUY of a symbol held short is a buy-to-cover (its limit target fills
once the low trades through it, its stop above the entry once the high reaches it). virtual_short_margin_pct
(150%) of the short value is held while it is open (the proceeds plus the rest from cash); covering releases it
and pays the cover. virtual_borrow_fee_pct a year (360 days) is charged for each night a short is held. The
trader's short strategy is not part of this branch: positions() lists the long positions only, as the trader
expects; short_positions() lists the shorts.

THE SESSION EDGE (11/02 news_trader: the 19:55:10 flatten placed 5 sells that never filled - no 5 minute bar starts
after 19:55:10 inside the session, the order expired at 20:00 and the positions were carried overnight): an urgent
exit (a flatten or a watched-stop / session_only sell, or the same covers) that no 5 minute bar of its own session
can fill any more (the first bar the 5 minute model would use starts at or after the session's end: 09:30, 16:00 or
20:00) fills from the 1 minute bars after it (bars1m: the shared 1 minute bar cache), the first closed minute that
starts at or after the order, at the lower of its limit and that minute's open (a sell; a cover the higher), less the
marketable slippage ('virtual_edge_fill' ledger line, source 1m). When even that is not possible by the time the
order expires (no later minute in the session), it fills at the last available bar's close (1 minute, else 5
minute, else the last price) less the model's slippage, logged as 'session_end_fill' - a position is never carried
past its session by a missing bar. An order placed after its session ended (the 20:01 retry) still just expires.

LIMIT PRICES (11/04 NVTS / BLNK: watched-stop sells filled at 9.2561 / 0.4604 under their 9.27 / 0.4605 limits): a
sell limit never fills under its limit and a buy limit never over it, whatever the slippage (limit_clamp): the
marketable cost of a watched-stop / flatten limit is taken only down to the limit; in the extended hours such a
sell fills only on a bar that opens at or over its limit (a cover: at or under), at the limit; at the session edge
only a minute that traded at the limit fills it. Stop and market orders are not limits and keep their slippage. The
one exception is the session-end fallback (session_end_fill): an urgent exit (flatten / watched stop, a marketable
limit) still working when its session ends fills at the last close less the slippage, as a market-on-close, so a
position is never carried past its session by a limit the walk-down did not reach in time.

TIME IN FORCE AND HOLDS (the TAM / FAM hold trader, broker/hold.py, docs/automation/osa_hold_trader.md): an order
may carry time_in_force DAY (the default, every SIP order: nothing changes) or GTC. A GTC order does not expire at
the end of its session; it keeps working on the closed bars of later days (regular-session bars for a CORE order;
the walk resumes where the last sync stopped, so a sync after a weekend replays the missed bars in order) until it
fills, is cancelled, or is GTC_DAYS calendar days old. An order may also carry fill_from (ISO time, virtual only):
the first bar it may fill on, when that is earlier than its placement - the hold trader's watched stop, decided on
bars that already closed, fills from the bar that crossed the stop (a gap at the open fills at the open less the
slippage, the gap rule of STOP_LOSS orders below).

One account per core and model: the hold trader keeps TAM's and FAM's accounts apart from SIP's
(hold_account_path) and opens them with owner {"model": ..., "core": ...}; the account file carries that owner
and refuses to be opened by another (a SIP account, which has no owner, is refused to a hold owner and the other
way round), so TAM, FAM and SIP never pool a position or cash.

Why an order did not fill is kept on the order ({reason: bars}) and written once per order and reason to the
trader's ledger (trading/<api>/virtual/<day>.jsonl) as a 'virtual_miss' line; the trader's own lines are the
same as for paper, so the trader page, validation, the regressions and the C++ windows read virtual the same way.
"""

from __future__ import annotations

import dataclasses
import datetime
import hashlib
import json
import logging
import math
import os
import tempfile
from pathlib import Path

import pandas as pd

from .base import BrokerError, _f
from .replay import PRICE_BAND_PCT, _eastern, ext_fill_price, price_rejection, urgent_sell

log = logging.getLogger('osa_sip.broker.virtual')

BAR = datetime.timedelta(minutes=5)
MINUTE = datetime.timedelta(minutes=1)
OPEN, CLOSE, EXT_END = datetime.time(9, 30), datetime.time(16, 0), datetime.time(20, 0)
OPEN_BAR, CLOSE_BAR = datetime.time(9, 30), datetime.time(15, 55)
WORKING = ('SUBMITTED', 'PARTIAL_FILLED')
KEEP_DAYS = 10                       # finished orders kept in the account file
HALT_GAP = datetime.timedelta(minutes=15)
ATR_BARS = 14


def _close_minute(day: datetime.date) -> int:
    from .. import market_calendar
    return market_calendar.close_minute(day)


def close_of(day: datetime.date) -> datetime.time:
    """The day's regular close: 16:00, or the early close (13:00) from the SIP manager's early_closes
    (market_calendar.py; PROD virtual.h 11/20: a fixed 16:00 filled CORE orders after an early close as core bars)."""
    m = _close_minute(day)
    return datetime.time(m // 60, m % 60)


def ext_end_of(day: datetime.date) -> datetime.time:
    """The day's extended end: 20:00, or the early close + 4 h (17:00)."""
    m = _close_minute(day) + 240
    return datetime.time(m // 60, m % 60)


def close_bar_of(day: datetime.date) -> datetime.time:
    """The last regular 5 minute bar: 15:55, or 12:55 on a 13:00 close."""
    m = _close_minute(day) - 5
    return datetime.time(m // 60, m % 60)


def core_mask(index):
    """A numpy bool mask of the bar starts (a DatetimeIndex) inside 09:30 to their own day's close."""
    import numpy as np
    key = (len(index), index[0], index[-1]) if len(index) else None
    hit = _MASKS.get(key) if key else None
    if hit is not None:
        return hit
    dates = index.date
    closes = {d: close_of(d) for d in set(dates)}
    times = index.time
    out = np.array([OPEN <= tm < closes[d] for d, tm in zip(dates, times)], dtype=bool)
    if key:
        if len(_MASKS) > 64:
            _MASKS.clear()
        _MASKS[key] = out
    return out


_MASKS: dict = {}


def in_core(t: datetime.datetime) -> bool:
    """09:30 to the day's close."""
    return OPEN <= t.time() < close_of(t.date())


MISS = ('halt', 'reopen', 'low_volume', 'wide_spread', 'fast_market', 'gap', 'touch_miss', 'volume_cap', 'ssr')
TIME_IN_FORCE = ('DAY', 'GTC')
GTC_DAYS = 90                        # a GTC order this many calendar days old is cancelled (expired)


@dataclasses.dataclass
class VirtualModel:
    """The fill model's knobs (TradeSettings virtual_*; see the module notes)."""
    slippage_pct: float = 0.05
    fee_per_order: float = 0.0
    margin: bool = True
    short_margin_pct: float = 150.0
    borrow_fee_pct: float = 3.0
    participation_pct: float = 5.0
    max_order_pct_adv: float = 1.0
    through_cents: float = 0.01
    through_pct: float = 0.1
    touch_fill_prob: float = 0.3
    fast_range_atr: float = 2.0
    ext_liquidity_factor: float = 0.5
    ext_slippage_mult: float = 2.0
    spread_pct: float = 0.1
    max_spread_pct: float = 3.0
    min_bar_volume: float = 100.0
    open_close_factor: float = 0.5
    ssr_drop_pct: float = 10.0
    hard_to_borrow: list = dataclasses.field(default_factory=list)

    @classmethod
    def from_settings(cls, settings) -> 'VirtualModel':
        names = {f.name for f in dataclasses.fields(cls)}
        return cls(**{n: getattr(settings, 'virtual_' + n) for n in names if hasattr(settings, 'virtual_' + n)})


def urgent_cover(order: dict) -> bool:
    """A watched-stop or flatten buy-to-cover (the short side's urgent_sell)."""
    cid = order.get('client_order_id', '')
    return order['side'] == 'BUY' and ('xsv' in cid or 'flv' in cid)


def limit_clamp(order: dict, price: float) -> float:
    """A LIMIT order's fill price kept on its side of the limit: a sell never under it, a buy never over it (stop and
    market orders as they are)."""
    limit = _f(order.get('limit_price'))
    if order.get('order_type') != 'LIMIT' or limit is None:
        return price
    return max(price, limit) if order['side'] in ('SELL', 'SHORT') else min(price, limit)


def limit_reached(order: dict, high: float, low: float) -> bool:
    """A LIMIT order's price traded in the bar (a sell: the high at or over it; a buy: the low at or under it); any
    other order is always reached."""
    limit = _f(order.get('limit_price'))
    if order.get('order_type') != 'LIMIT' or limit is None:
        return True
    return high >= limit if order['side'] in ('SELL', 'SHORT') else low <= limit


def urgent(order: dict) -> bool:
    """A flatten or watched-stop exit (sell or cover): the orders the session edge fills (see the module notes)."""
    return urgent_sell(order) or urgent_cover(order)


def phase_end(t: datetime.datetime) -> datetime.datetime:
    """The end of the session t falls in: 09:30 (pre-market), 16:00 (regular) or 20:00 (after hours and later);
    the early close and its extended end (13:00 / 17:00) on an early close day."""
    for end in (OPEN, close_of(t.date())):
        if t.time() < end:
            return datetime.datetime.combine(t.date(), end)
    return datetime.datetime.combine(t.date(), ext_end_of(t.date()))


def first_5m_bar(order: dict) -> datetime.datetime:
    """The start of the first 5 minute bar the 5 minute model could fill the order on: its own bar for a market
    order, the next bar for the rest, one more for an urgent session-ALL limit outside 9:30-16:00 (filled a bar
    late, replay.ext_fill_price)."""
    placed = datetime.datetime.fromisoformat(order['placed_at'])
    if order['order_type'] == 'MARKET':
        return floor_bar(placed)
    start = ceil_bar(placed)
    if not in_core(start) and order.get('support_trading_session', 'CORE') == 'ALL' and urgent(order):
        start += BAR
    return start


def at_session_edge(order: dict) -> bool:
    """An urgent exit no 5 minute bar of its own session (nor before its expiry) can fill any more."""
    placed = datetime.datetime.fromisoformat(order['placed_at'])
    end = min(phase_end(placed), session_end(placed, order.get('support_trading_session', 'CORE')))
    return urgent(order) and placed < end and first_5m_bar(order) >= end


def session_end(placed: datetime.datetime, session: str) -> datetime.datetime:
    """When a DAY order placed at `placed` expires: 16:00 for a CORE order, 20:00 for a session-ALL one (13:00 /
    17:00 on an early close day)."""
    d = placed.date()
    return datetime.datetime.combine(d, close_of(d) if session != 'ALL' else ext_end_of(d))


def time_in_force(order: dict) -> str:
    """DAY (the default) or GTC."""
    tif = str(order.get('time_in_force') or 'DAY').upper()
    return tif if tif in TIME_IN_FORCE else 'DAY'


def order_end(order: dict) -> datetime.datetime:
    """When a working order expires: its session's end for a DAY order (session_end), GTC_DAYS after it was placed
    for a GTC one (at that day's session end)."""
    placed = datetime.datetime.fromisoformat(order['placed_at'])
    session = order.get('support_trading_session', 'CORE')
    if time_in_force(order) == 'GTC':
        return session_end(placed + datetime.timedelta(days=GTC_DAYS), session)
    return session_end(placed, session)


def hold_account_path(root, api: str, model: str, production: bool) -> Path:
    """The virtual account of a TAM / FAM core: trading/<api>/virtual_<model>/account.json under the main root for
    the production core (main), trading/<api>/virtual/account.json under a dev core's own root
    (cores/hold/<model>/<core>)."""
    sub = f"virtual_{model}" if production else 'virtual'
    return Path(root) / 'trading' / api / sub / 'account.json'


def next_weekday(day: datetime.date) -> datetime.date:
    day += datetime.timedelta(days=1)
    while day.weekday() >= 5:
        day += datetime.timedelta(days=1)
    return day


def floor_bar(t: datetime.datetime) -> datetime.datetime:
    """The start of the bar t falls in."""
    return t.replace(minute=t.minute - t.minute % 5, second=0, microsecond=0)


def ceil_bar(t: datetime.datetime) -> datetime.datetime:
    """The start of the first bar that begins at or after t."""
    floor = t.replace(minute=t.minute - t.minute % 5, second=0, microsecond=0)
    return floor if floor == t else floor + BAR


def chance(cid: str, t: datetime.datetime) -> float:
    """A deterministic draw in [0, 1) for one order and one bar."""
    digest = hashlib.sha256(f"{cid}|{t.isoformat()}".encode()).digest()
    return int.from_bytes(digest[:8], 'big') / 2 ** 64


class VirtualBroker:
    """A simulated account (see the module notes). clock() -> naive US Eastern now; bars(symbol) -> 5 minute bars
    with extended hours (the trader's loader); ledger_dir: the trader's ledger folder for the 'virtual_miss' lines."""

    def __init__(self, path: Path, cash: float, bars=None, clock=None, model: VirtualModel | None = None,
                 price_band_pct: float = PRICE_BAND_PCT, ledger_dir: Path | None = None, bars1m=None,
                 owner: dict | None = None, **knobs):
        self.path = Path(path)
        self.bars_fn = bars
        self.bars1m_fn = bars1m         # symbol -> 1 minute bars (the session edge; read fresh each time)
        self.clock = clock or (lambda: datetime.datetime.now())
        self.model = dataclasses.replace(model or VirtualModel(), **knobs)
        m = self.model
        self.slippage = m.slippage_pct / 100
        self.fee = m.fee_per_order
        self.price_band_pct = price_band_pct
        self.short_margin = max(m.short_margin_pct, 100.0) / 100
        self.borrow_fee = m.borrow_fee_pct / 100
        self.ledger_dir = Path(ledger_dir) if ledger_dir else None
        self.calls: list = []
        self._bars: dict = {}
        if self.path.exists():
            try:
                self.state = json.loads(self.path.read_text())
            except ValueError as error:
                raise BrokerError(f"cannot read the virtual account {self.path}: {error}") from error
        else:
            self.state = {'created': self._now().isoformat(timespec='seconds'), 'start_cash': float(cash),
                          'cash': float(cash), 'unsettled': [], 'positions': {}, 'orders': {}, 'last': {},
                          'margin': bool(m.margin), 'shorts': {}}
            if owner:                   # a hold core's account; SIP's accounts carry no owner, as before
                self.state['owner'] = dict(owner)
            self.save()
        if (self.state.get('owner') or None) != (dict(owner) if owner else None):
            raise BrokerError(f"virtual account {self.path} belongs to {self.state.get('owner') or 'SIP'}, not "
                              f"{owner or 'SIP'}: accounts are never pooled across cores and models")
        self.state.setdefault('margin', bool(m.margin))
        self.state.setdefault('shorts', {})

    # ---- state ----

    def _now(self) -> datetime.datetime:
        now = self.clock()
        return now.replace(tzinfo=None) if now.tzinfo else now

    def save(self) -> None:
        now = self._now()
        orders = self.state['orders']
        for cid in [c for c, o in orders.items() if o['status'] not in WORKING
                    and now - datetime.datetime.fromisoformat(o['placed_at']) > datetime.timedelta(days=KEEP_DAYS)]:
            del orders[cid]
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix='.account.', suffix='.tmp')
        try:
            with os.fdopen(fd, 'w') as f:
                json.dump(self.state, f, indent=1, default=str)
            os.replace(tmp, self.path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

    def _charge_borrow(self, now: datetime.datetime) -> None:
        """The borrow fee of every short for each night it was held since it was last charged."""
        for symbol, s in self.state['shorts'].items():
            nights = (now.date() - datetime.date.fromisoformat(s['charged'])).days
            if nights > 0:
                price = self.state['last'].get(symbol) or s['proceeds'] / s['shares']
                fee = round(self.borrow_fee / 360 * s['shares'] * price * nights, 2)
                self.state['cash'] = round(self.state['cash'] - fee, 2)
                s['borrow_fees'] = round(s.get('borrow_fees', 0.0) + fee, 2)
                s['charged'] = now.date().isoformat()

    def _settle(self, now: datetime.datetime) -> None:
        self._charge_borrow(now)
        keep = []
        for u in self.state['unsettled']:
            if datetime.date.fromisoformat(u['settles']) <= now.date():
                self.state['cash'] = round(self.state['cash'] + u['amount'], 2)
            else:
                keep.append(u)
        self.state['unsettled'] = keep

    def _bars_for(self, symbol: str) -> pd.DataFrame:
        if symbol not in self._bars:
            bars = pd.DataFrame()
            if self.bars_fn is not None:
                try:
                    got = self.bars_fn(symbol)
                    if got is not None and not got.empty:
                        bars = _eastern(got)
                except Exception as error:      # noqa: BLE001 - no bars: the order just waits
                    log.warning("%s: no bars for the virtual fills (%s)", symbol, error)
            self._bars[symbol] = bars
        return self._bars[symbol]

    def _miss(self, o: dict, reason: str, t: datetime.datetime) -> None:
        """Count why an order did not fill in a bar; the first time for a reason, a 'virtual_miss' ledger line."""
        misses = o.setdefault('misses', {})
        first = reason not in misses
        misses[reason] = misses.get(reason, 0) + 1
        if first and self.ledger_dir is not None:
            try:
                from .ledger import Ledger
                Ledger(self.ledger_dir / f"{t:%Y-%m-%d}.jsonl", clock=self.clock).append(
                    'virtual_miss', client_order_id=o['client_order_id'], ticker=o['symbol'], reason=reason,
                    bar=t.isoformat(timespec='minutes'))
            except Exception as error:      # noqa: BLE001 - the record must never stop a fill pass
                log.warning("virtual miss line not written: %s", error)

    # ---- the fill pass ----

    def _sync(self) -> None:
        """Settle, fill the working orders on the closed bars and expire DAY orders past their session."""
        now = self._now()
        self._settle(now)
        working = [o for o in self.state['orders'].values() if o['status'] in WORKING]
        for symbol in sorted({o['symbol'] for o in working}):
            self._fill_symbol(symbol, now)
        for o in self.state['orders'].values():
            if o['status'] in WORKING:
                placed = datetime.datetime.fromisoformat(o['placed_at'])
                end = order_end(o)
                if now >= end:
                    if urgent(o) and placed < end and self._session_end_fill(o, end):
                        continue
                    o.update(status='CANCELLED', done_at=end.isoformat(timespec='seconds'),
                             note='expired (GTC)' if time_in_force(o) == 'GTC' else 'expired (DAY)')
        self.save()

    def _fill_symbol(self, symbol: str, now: datetime.datetime) -> None:
        for o in [o for o in self.state['orders'].values() if o['symbol'] == symbol and o['status'] in WORKING
                  and at_session_edge(o)]:
            self._edge_fill(o, now)
        mine = [o for o in self.state['orders'].values() if o['symbol'] == symbol and o['status'] in WORKING]
        bars = self._bars_for(symbol)
        if bars.empty or not mine:
            return
        first = min(datetime.datetime.fromisoformat(o['checked_from']) for o in mine)
        index = bars.index
        closed = [i for i in range(len(bars)) if index[i] >= pd.Timestamp(first) and index[i] + BAR <= pd.Timestamp(now)]
        prior_close = self._prior_close(bars, now.date())
        for i in closed:
            t = index[i].to_pydatetime()
            live = [o for o in self.state['orders'].values() if o['symbol'] == symbol and o['status'] in WORKING
                    and datetime.datetime.fromisoformat(o['checked_from']) <= t
                    and t < order_end(o)]
            if not live:
                continue
            ctx = self._bar_context(bars, i, prior_close)
            capacity = [ctx['capacity']]
            for o in sorted(live, key=lambda o: (o['order_type'] != 'STOP_LOSS' and not urgent_sell(o)
                                                 and not urgent_cover(o))):
                if o['status'] in WORKING:
                    self._try(o, ctx, t, capacity)
            for o in live:
                if o['status'] in WORKING:
                    o['checked_from'] = (t + BAR).isoformat(timespec='seconds')

    # ---- the session edge (see the module notes) ----

    def _bars1m(self, symbol: str) -> pd.DataFrame:
        """The symbol's 1 minute bars (naive US Eastern), read fresh each time (a flatten waits on new minutes)."""
        if self.bars1m_fn is None:
            return pd.DataFrame()
        try:
            got = self.bars1m_fn(symbol)
            return _eastern(got) if got is not None and not got.empty else pd.DataFrame()
        except Exception as error:      # noqa: BLE001 - no minute bars: the session-end fill still holds
            log.warning("%s: no 1 minute bars for the session edge (%s)", symbol, error)
            return pd.DataFrame()

    def _worse(self, core: bool) -> float:
        """The marketable fill's cost as a fraction: half the spread proxy plus the slippage (x the extended-hours
        multiplier outside 9:30-16:00)."""
        m = self.model
        return m.spread_pct / 2 / 100 + self.slippage * (1 if core else m.ext_slippage_mult)

    def _edge_price(self, o: dict, base: float, core: bool, limit_bound: bool = True) -> float:
        """A marketable exit's price from a bar price: the lower of the limit and the price for a sell (the higher for
        a cover; limit_bound), less the marketable cost."""
        limit = _f(o.get('limit_price'))
        sells = o['side'] in ('SELL', 'SHORT')
        if limit_bound and limit is not None and o['order_type'] == 'LIMIT':
            base = min(limit, base) if sells else max(limit, base)
        worse = self._worse(core)
        price = base * (1 - worse) if sells else base * (1 + worse)
        return round(limit_clamp(o, price) if limit_bound else price, 4)

    def _edge_line(self, event: str, o: dict, t: datetime.datetime, **fields) -> None:
        if self.ledger_dir is None:
            return
        try:
            from .ledger import Ledger
            Ledger(self.ledger_dir / f"{t:%Y-%m-%d}.jsonl", clock=self.clock).append(
                event, client_order_id=o['client_order_id'], ticker=o['symbol'], **fields)
        except Exception as error:      # noqa: BLE001 - the record must never stop a fill pass
            log.warning("%s line not written: %s", event, error)

    def _edge_fill(self, o: dict, now: datetime.datetime) -> bool:
        """An urgent exit at the session edge: the first closed 1 minute bar starting at or after it, inside its
        session. True when it filled."""
        m1 = self._bars1m(o['symbol'])
        if m1.empty:
            return False
        placed = datetime.datetime.fromisoformat(o['placed_at'])
        end = min(phase_end(placed), session_end(placed, o.get('support_trading_session', 'CORE')))
        first = placed if placed.second == 0 and placed.microsecond == 0 else \
            placed.replace(second=0, microsecond=0) + MINUTE
        for ts, row in m1.iterrows():
            t = ts.to_pydatetime()
            if t < first or t + MINUTE > now or t >= end:
                continue
            core = in_core(t)
            if core and float(row.get('Volume', 0) or 0) <= 0:
                continue                # a halted minute: nothing fills
            if not limit_reached(o, float(row['High']), float(row['Low'])):
                continue                # a limit the minute never traded at: the next minute
            qty = int(float(o['quantity'])) - int(o.get('filled_qty') or 0)
            price = self._edge_price(o, float(row['Open']), core)
            self._fill(o, qty, price, t, o['side'] == 'BUY' and o['symbol'] in self.state['shorts'])
            o['done_at'] = (t + MINUTE).isoformat(timespec='seconds')
            o['note'] = 'session edge: 1 minute fill'
            self._edge_line('virtual_edge_fill', o, t, source='1m', bar=t.isoformat(timespec='minutes'), price=price,
                            shares=qty)
            return True
        return False

    def _session_end_fill(self, o: dict, end: datetime.datetime) -> bool:
        """An urgent exit still working when its session ended: filled at the last available bar's close (1 minute,
        else 5 minute, else the last price) less the slippage ('session_end_fill'). True when it filled. The one
        place a limit may fill past its price: the urgent exits (flatten, watched stop) are marketable limits priced
        through the market to get out, and this fallback treats them as the market-on-close they stand for, so a
        position is never carried past its session (11/03; see the module notes, LIMIT PRICES)."""
        base, source, bar = None, '', None
        for name, frame, width in (('1m', self._bars1m(o['symbol']), MINUTE), ('5m', self._bars_for(o['symbol']), BAR)):
            if frame.empty:
                continue
            before = frame[(frame.index < pd.Timestamp(end)) & (frame.index.date == end.date())]
            if len(before):
                base, source, bar = float(before['Close'].iloc[-1]), name, before.index[-1].to_pydatetime()
                break
        if base is None and self.state['last'].get(o['symbol']):
            base, source = float(self.state['last'][o['symbol']]), 'last price'
        if not base:
            return False
        price = self._edge_price(o, base, in_core(end - MINUTE), limit_bound=False)
        qty = int(float(o['quantity'])) - int(o.get('filled_qty') or 0)
        self._fill(o, qty, price, end - BAR, o['side'] == 'BUY' and o['symbol'] in self.state['shorts'])
        if o['status'] not in WORKING and o['status'] != 'CANCELLED':
            o.update(done_at=end.isoformat(timespec='seconds'), note='session_end_fill')
        self._edge_line('session_end_fill', o, end - MINUTE, source=source, base=base, price=price, shares=qty,
                        bar=bar.isoformat(timespec='minutes') if bar else None, session_end=end.isoformat(timespec='minutes'))
        log.warning("%s: %s still working at the session end %s: filled at %.4f (last %s close %.4f less slippage)",
                    o['symbol'], o['client_order_id'], end.strftime('%H:%M'), price, source, base)
        return True

    @staticmethod
    def _prior_close(bars: pd.DataFrame, day: datetime.date) -> float | None:
        """The last regular-session close before `day` (for the short sale rule)."""
        before = bars[(bars.index.date < day) & (bars.index.time >= OPEN)]
        if not before.empty:
            before = before[core_mask(before.index)]
        return float(before['Close'].iloc[-1]) if not before.empty else None

    def _bar_context(self, bars: pd.DataFrame, i: int, prior_close: float | None) -> dict:
        m = self.model
        row = bars.iloc[i]
        t = bars.index[i].to_pydatetime()
        o_, h, l_, c = (float(row[k]) for k in ('Open', 'High', 'Low', 'Close'))
        v = float(row.get('Volume', 0) or 0)
        core = in_core(t)
        prev_t = bars.index[i - 1].to_pydatetime() if i > 0 else None
        prev_v = float(bars.iloc[i - 1].get('Volume', 0) or 0) if i > 0 else None
        prev_c = float(bars.iloc[i - 1]['Close']) if i > 0 else None
        same_session = prev_t is not None and prev_t.date() == t.date() and \
            (in_core(prev_t) == core)
        reopen = core and ((prev_v == 0 and v > 0 and same_session) or (same_session and t - prev_t >= HALT_GAP))
        ranges = (bars['High'] - bars['Low']).iloc[max(0, i - ATR_BARS):i]
        atr = float(ranges.mean()) if len(ranges) >= 5 else None
        rng = h - l_
        factor = (m.ext_liquidity_factor if not core else 1.0) * \
            (m.open_close_factor if t.time() in (OPEN_BAR, close_bar_of(t.date())) else 1.0)
        # Yahoo's pre-market and after-hours bars carry no volume: there the volume is unknown, not zero (no halt,
        # no low-volume miss), and the capacity comes from the symbol's median regular-session bar instead
        known = core or v > 0
        if known:
            capacity = math.floor(v * m.participation_pct / 100 * factor)
        else:
            reg = bars['Volume'][core_mask(bars.index) & (bars['Volume'] > 0).to_numpy()]
            capacity = math.floor(float(reg.median()) * m.participation_pct / 100 * factor) if len(reg) else 10 ** 9
        thin = known and v < m.min_bar_volume * 5
        spread = (rng / c * 100 if thin and c else m.spread_pct)
        day_low = bars[(bars.index.date == t.date()) & (bars.index <= bars.index[i])]['Low'].min()
        ssr = prior_close is not None and day_low <= prior_close * (1 - m.ssr_drop_pct / 100)
        return {'open': o_, 'high': h, 'low': l_, 'close': c, 'volume': v, 'prev_close': prev_c, 'core': core,
                'halt': known and v <= 0, 'volume_known': known,
                'reopen': reopen, 'fast': atr is not None and atr > 0 and rng > m.fast_range_atr * atr,
                'factor': factor, 'spread_pct': spread, 'ssr': ssr, 'up_bar': c > o_,
                'capacity': capacity}

    def _through(self, price: float) -> float:
        return max(self.model.through_cents, price * self.model.through_pct / 100)

    def _try(self, o: dict, ctx: dict, t: datetime.datetime, capacity: list) -> None:
        """Fill what the bar allows of one working order, or record why it does not fill."""
        m = self.model
        kind, side = o['order_type'], o['side']
        cover = side == 'BUY' and o['symbol'] in self.state['shorts']
        marketable = kind in ('MARKET', 'STOP_LOSS') or urgent_sell(o) or urgent_cover(o)
        entry = (side == 'BUY' and not cover) or side == 'SHORT'
        if not ctx['core']:
            o['_ext_bars'] = o.get('_ext_bars', 0) + 1
        if ctx['halt']:
            return self._miss(o, 'halt', t)
        if ctx['volume_known'] and ctx['volume'] < m.min_bar_volume:
            return self._miss(o, 'low_volume', t)
        if not marketable and ctx['reopen']:
            return self._miss(o, 'reopen', t)
        price = self._price(o, ctx, t, kind, side, cover, entry, marketable)
        if isinstance(price, str):
            return self._miss(o, price, t)
        if price is None:
            return
        remaining = int(float(o['quantity'])) - int(o.get('filled_qty') or 0)
        qty = min(remaining, capacity[0])
        if qty <= 0:
            return self._miss(o, 'volume_cap', t)
        capacity[0] -= qty
        if marketable:
            worse = ctx['spread_pct'] / 2 / 100 + self.slippage * (1 if ctx['core'] else m.ext_slippage_mult)
            price = price * (1 + worse) if side == 'BUY' else price * (1 - worse)
        price = limit_clamp(o, price)       # a limit never fills past its price, slippage or not (11/04 NVTS / BLNK)
        self._fill(o, qty, round(price, 4), t, cover)
        if o['status'] == 'PARTIAL_FILLED':
            self._miss(o, 'volume_cap', t)

    def _price(self, o, ctx, t, kind, side, cover, entry, marketable):
        """The bar's fill price for the order, None when the price never got there, or a miss reason."""
        m = self.model
        bopen, high, low = ctx['open'], ctx['high'], ctx['low']
        limit, stop = _f(o.get('limit_price')), _f(o.get('stop_price'))
        sells = side in ('SELL', 'SHORT')
        if not ctx['core']:             # pre-market / after hours: session-ALL limits only, as at the broker
            if kind != 'LIMIT' or o.get('support_trading_session', 'CORE') != 'ALL':
                return None
            if urgent_cover(o):     # a bar late, and only when the bar opens at or under the limit: at the limit
                return limit if limit is not None and o['_ext_bars'] >= 2 and bopen <= limit else None
            as_long = {**o, 'side': 'SELL' if sells else 'BUY'} if side == 'SHORT' else o
            price = ext_fill_price(as_long, bar_row(ctx), o['_ext_bars'])
            if price is None:
                return None
            if limit is not None and (price < limit if sells else price > limit):
                return None         # a watched-stop / flatten sell whose bar opened under its limit: no fill yet
            if not marketable and ctx['spread_pct'] > m.max_spread_pct:
                return 'wide_spread'
            if side == 'SHORT' and ctx['ssr'] and not ctx['up_bar']:
                return 'ssr'
            return price
        if kind == 'MARKET':      # on the bar it went in on (mid-bar): the bar's close, after that the open
            placed = datetime.datetime.fromisoformat(o['placed_at'])
            if o.get('fill_from') and t < placed:     # a watched stop decided on closed bars (hold trader)
                return bopen
            return ctx['close'] if t < placed else bopen
        if kind == 'STOP_LOSS':
            if stop is None:
                return None
            if sells and low <= stop:           # a long's stop (a sell)
                return bopen if bopen < stop else (low if ctx['fast'] else stop)
            if not sells and high >= stop:      # a short's stop (a cover)
                return bopen if bopen > stop else (high if ctx['fast'] else stop)
            return None
        if limit is None:
            return None
        through = self._through(limit)
        prev = ctx['prev_close']
        if sells:       # gapped: the last bar closed short of the limit and this one opened past it
            reached, past = high >= limit, high >= limit + through
            gapped = bopen > limit and (prev is None or prev <= limit)
        else:
            reached, past = low <= limit, low <= limit - through
            gapped = bopen < limit and (prev is None or prev >= limit)
        if not reached:
            return None
        if ctx['spread_pct'] > m.max_spread_pct:
            return 'wide_spread'
        if entry and ctx['fast']:
            return 'fast_market'
        if entry and gapped:
            return 'gap'
        if side == 'SHORT' and ctx['ssr'] and not ctx['up_bar']:
            return 'ssr'
        if not past and chance(o['client_order_id'], t) >= m.touch_fill_prob * ctx['factor']:
            return 'touch_miss'
        return max(limit, bopen) if sells else min(limit, bopen)

    def _fill(self, o: dict, qty: int, price: float, t: datetime.datetime, cover: bool) -> None:
        side = o['side']
        if side == 'SHORT' or cover:
            qty = self._fill_short(o, side, qty, price)
        else:
            pos = self.state['positions'].setdefault(o['symbol'], {'shares': 0, 'cost': 0.0})
            if side == 'BUY':
                self.state['cash'] = round(self.state['cash'] - qty * price, 2)
                pos['cost'] = round(pos['cost'] + qty * price, 4)
                pos['shares'] += qty
            else:
                qty = min(qty, pos['shares'])
                if qty > 0:
                    avg = pos['cost'] / pos['shares'] if pos['shares'] else 0.0
                    pos['shares'] -= qty
                    pos['cost'] = round(pos['cost'] - avg * qty, 4) if pos['shares'] else 0.0
                    self.state['unsettled'].append({'amount': round(qty * price, 2),
                                                    'settles': next_weekday(t.date()).isoformat()})
            if not pos['shares']:
                del self.state['positions'][o['symbol']]
        if qty <= 0:            # nothing left to sell or cover (the other leg did): cancelled, not filled
            o.update(status='CANCELLED', done_at=t.isoformat(timespec='seconds'), note='nothing held')
            return
        done = int(o.get('filled_qty') or 0)
        avg = ((o.get('filled_price') or 0) * done + price * qty) / (done + qty)
        if not done:
            self.state['cash'] = round(self.state['cash'] - self.fee, 2)     # the fee once per order
        full = done + qty >= int(float(o['quantity']))
        o.update(status='FILLED' if full else 'PARTIAL_FILLED', filled_qty=float(done + qty),
                 filled_price=round(avg, 4), done_at=(t + BAR).isoformat(timespec='seconds'))
        if o.get('combo'):
            for other in self.state['orders'].values():
                if other is not o and other.get('combo') == o['combo'] and other['status'] in WORKING:
                    other.update(status='CANCELLED', done_at=(t + BAR).isoformat(timespec='seconds'), note='OCO')

    def _fill_short(self, o: dict, side: str, qty: int, price: float) -> int:
        """A short sale (SHORT) or a buy-to-cover (BUY of a symbol held short); returns the shares done."""
        shorts = self.state['shorts']
        now = self._now()
        if side == 'SHORT':
            s = shorts.setdefault(o['symbol'], {'shares': 0, 'proceeds': 0.0, 'held': 0.0, 'borrow_fees': 0.0,
                                                'opened': now.isoformat(timespec='seconds'),
                                                'charged': now.date().isoformat()})
            value = qty * price
            self.state['cash'] = round(self.state['cash'] - (self.short_margin - 1) * value, 2)
            s['shares'] += qty
            s['proceeds'] = round(s['proceeds'] + value, 4)
            s['held'] = round(s['held'] + self.short_margin * value, 4)
            return qty
        s = shorts.get(o['symbol'])
        qty = min(qty, s['shares'] if s else 0)
        if qty <= 0:
            return 0
        part = qty / s['shares']
        release = s['held'] * part
        self.state['cash'] = round(self.state['cash'] + release - qty * price, 2)
        s['held'] = round(s['held'] - release, 4)
        s['proceeds'] = round(s['proceeds'] * (1 - part), 4)
        s['shares'] -= qty
        if not s['shares']:
            del shorts[o['symbol']]
        return qty

    # ---- the broker interface (apis.BrokerAPI) ----

    def account_id(self) -> str:
        return f"VIRTUAL ({self.path})"

    def account_type(self) -> str:
        """MARGIN (shorts allowed, the default) or CASH (long only): the account's margin flag."""
        return 'MARGIN' if self.state['margin'] else 'CASH'

    def update_prices(self, prices: dict, now=None) -> None:
        self.state['last'].update({k: v for k, v in prices.items() if v})
        self._sync()

    def _cost(self, o: dict) -> float:
        """Cash an order needs: a buy its cost, a short sale the margin above its proceeds, a cover none (the
        short's margin pays for it)."""
        price = _f(o.get('limit_price')) or self.state['last'].get(o['symbol']) or 0
        qty = int(float(o['quantity'])) - int(o.get('filled_qty') or 0)
        if o['side'] == 'SHORT':
            return (self.short_margin - 1) * qty * price + self.fee
        if o['side'] == 'BUY' and o['symbol'] not in self.state['shorts']:
            return qty * price + self.fee
        return 0.0

    def _reserved(self) -> float:
        """Cash held by working buys and short sales."""
        return sum(self._cost(o) for o in self.state['orders'].values() if o['status'] in WORKING)

    def average_daily_volume(self, symbol: str, today: datetime.date) -> float | None:
        """The average volume of the full days before today in the loaded bars (None without any)."""
        bars = self._bars_for(symbol)
        if bars.empty or 'Volume' not in bars:
            return None
        past = bars[bars.index.date < today]
        if past.empty:
            return None
        days = past['Volume'].groupby(past.index.date).sum()
        return float(days.mean()) if len(days) else None

    def settled_cash(self) -> float | None:
        self._sync()
        return round(self.state['cash'], 2)

    def cash_balances(self) -> dict:
        self._sync()
        unsettled = round(sum(u['amount'] for u in self.state['unsettled']), 2)
        return {'settled': round(self.state['cash'], 2), 'unsettled': unsettled,
                'cash_balance': round(self.state['cash'] + unsettled, 2)}

    def positions(self) -> dict:
        self._sync()
        return {s: p['shares'] for s, p in self.state['positions'].items() if p['shares'] > 0}

    def short_positions(self) -> dict:
        """{symbol: shares held short}."""
        self._sync()
        return {s: p['shares'] for s, p in self.state['shorts'].items() if p['shares'] > 0}

    def preview(self, orders: list[dict], combo_id: str | None = None) -> dict:
        self.calls.append(('preview', [o['client_order_id'] for o in orders]))
        return {'ok': True}

    def place(self, orders: list[dict], combo_id: str | None = None) -> dict:
        self.calls.append(('place', [o['client_order_id'] for o in orders]))
        self._sync()
        now = self._now()
        m = self.model
        for o in orders:
            if o['client_order_id'] in self.state['orders']:
                raise BrokerError(f"place: duplicate client_order_id {o['client_order_id']}", 417, 'DUPLICATE')
            reason = price_rejection({**o, 'side': 'SELL' if o['side'] == 'SHORT' else o['side']},
                                     self.state['last'].get(o['symbol']), self.price_band_pct)
            if reason:
                raise BrokerError(f"place: {reason}", 417, 'OPENAPI_ORDER_RISK_RULE_PRICE_AGGRESSIVE')
            adv = self.average_daily_volume(o['symbol'], now.date()) if m.max_order_pct_adv > 0 else None
            if adv and int(float(o['quantity'])) > adv * m.max_order_pct_adv / 100:
                raise BrokerError(f"place: {o['quantity']} {o['symbol']} is over {m.max_order_pct_adv:g}% of its "
                                  f"average daily volume {adv:,.0f}", 417, 'ORDER_SIZE_EXCEEDS_ADV')
            if o['side'] == 'SHORT':
                if not self.state['margin']:
                    raise BrokerError(f"place: short {o['symbol']}: the virtual account is a cash account (no "
                                      f"margin, no shorts)", 417, 'SHORT_NOT_ALLOWED')
                if o['symbol'] in {str(s).upper() for s in m.hard_to_borrow}:
                    raise BrokerError(f"place: short {o['symbol']}: hard to borrow", 417, 'HARD_TO_BORROW')
                if self.state['positions'].get(o['symbol'], {}).get('shares', 0) > 0:
                    raise BrokerError(f"place: short {o['symbol']} while the account holds it long", 417,
                                      'SHORT_NOT_ALLOWED')
            elif o['side'] == 'BUY' and o['symbol'] in self.state['shorts']:
                short = self.state['shorts'][o['symbol']]['shares']
                if int(float(o['quantity'])) > short:
                    raise BrokerError(f"place: cover {o['quantity']} {o['symbol']}, virtual account is short {short}",
                                      417, 'INSUFFICIENT_POSITION')
            elif o['side'] == 'SELL':
                held = self.state['positions'].get(o['symbol'], {}).get('shares', 0)
                if int(float(o['quantity'])) > held:
                    raise BrokerError(f"place: sell {o['quantity']} {o['symbol']}, virtual account holds {held}",
                                      417, 'INSUFFICIENT_POSITION')
            elif o['side'] != 'BUY':
                raise BrokerError(f"place: unknown side {o['side']}", 417, 'INVALID_SIDE')
            if str(o.get('time_in_force') or 'DAY').upper() not in TIME_IN_FORCE:
                raise BrokerError(f"place: time_in_force {o.get('time_in_force')} is not DAY or GTC", 417,
                                  'INVALID_TIME_IN_FORCE')
        needs = sum(self._cost(o) for o in orders)
        if needs and needs > self.state['cash'] - self._reserved() + 1e-6:
            raise BrokerError(f"place: virtual buying power {self.state['cash'] - self._reserved():.2f} under "
                              f"{needs:.2f}", 417, 'INSUFFICIENT_BUYING_POWER')
        for o in orders:
            checked = floor_bar(now) if o['order_type'] == 'MARKET' else ceil_bar(now)
            if o.get('fill_from'):      # the hold trader's watched stop: from the bar that crossed the stop
                checked = min(checked, floor_bar(datetime.datetime.fromisoformat(str(o['fill_from']))
                                                 .replace(tzinfo=None)))
            self.state['orders'][o['client_order_id']] = {
                **o, 'combo': combo_id, 'status': 'SUBMITTED', 'filled_qty': 0, 'filled_price': None,
                'placed_at': now.isoformat(timespec='seconds'),
                # a market order executes at once: it fills on the bar it went in on (at that bar's close), so a
                # flatten at 15:55 is done before the 16:00 close; every other order only on the bars after it
                'checked_from': checked.isoformat(timespec='seconds')}
        self.save()
        return {'client_order_id': orders[0]['client_order_id'], 'order_id': 'VIRT-' + orders[0]['client_order_id']}

    def replace(self, client_order_id: str, quantity=None, limit_price=None, stop_price=None) -> dict:
        self.calls.append(('replace', client_order_id))
        self._sync()
        o = self.state['orders'].get(client_order_id)
        if not o or o['status'] not in WORKING:
            raise BrokerError(f"replace: order {client_order_id} is not working", 417, 'ORDER_NOT_WORKING')
        if quantity is not None:
            o['quantity'] = str(int(quantity))
        # under $1 to 4 decimals, as placement (planner.price_text): %.2f moved a 0.4567 stop to 0.46
        def ptxt(v) -> str:
            return f"{v:.4f}" if abs(v) < 1 else f"{v:.2f}"
        if limit_price is not None:
            o['limit_price'] = ptxt(limit_price)
        if stop_price is not None:
            o['stop_price'] = ptxt(stop_price)
        o['checked_from'] = max(o['checked_from'], ceil_bar(self._now()).isoformat(timespec='seconds'))
        self.save()
        return {'client_order_id': client_order_id}

    def cancel(self, client_order_id: str) -> dict:
        self.calls.append(('cancel', client_order_id))
        self._sync()
        o = self.state['orders'].get(client_order_id)
        if o and o['status'] in WORKING:
            o.update(status='CANCELLED', done_at=self._now().isoformat(timespec='seconds'))
            self.save()
        return {'client_order_id': client_order_id}

    def _detail(self, cid: str, o: dict) -> dict:
        return {'status': o['status'], 'filled_qty': o['filled_qty'], 'filled_price': o['filled_price'],
                'order_id': 'VIRT-' + cid}

    def order(self, client_order_id: str) -> dict:
        self._sync()
        o = self.state['orders'].get(client_order_id)
        return self._detail(client_order_id, o) if o else {}

    def open_order_map(self) -> dict:
        """{client_order_id: detail} of the working orders, in one call (the trader's sync asks the rest)."""
        self._sync()
        return {cid: self._detail(cid, o) for cid, o in self.state['orders'].items() if o['status'] in WORKING}

    def check_lines(self, mode: str) -> list:
        cash = self.cash_balances()
        held = self.positions()
        shorts = self.short_positions()
        return [f"  virtual account {self.path}: created {self.state['created']}, start cash "
                f"{self.state['start_cash']:.2f}, {'margin' if self.state['margin'] else 'cash'} account",
                f"  settled {cash['settled']:.2f}, unsettled {cash['unsettled']:.2f}, "
                f"{len(held)} long: {', '.join(f'{s} {n}' for s, n in sorted(held.items())) or '-'}, "
                f"{len(shorts)} short: {', '.join(f'{s} {n}' for s, n in sorted(shorts.items())) or '-'}"]


def bar_row(ctx: dict) -> dict:
    return {'Open': ctx['open'], 'High': ctx['high'], 'Low': ctx['low'], 'Close': ctx['close']}
