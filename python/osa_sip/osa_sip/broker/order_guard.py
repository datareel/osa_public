# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Broker-layer order safety (the Knight Capital lesson, 2026-11-11): two hard guards every order the SIP trader
sends passes, whatever rule or loop asked for it.

1. The order-rate cap. Every broker request that changes an order - a place (each order in it), a replace, a
   cancel - takes one slot in the mode's rolling counter (all three counted together: each is one request to the
   broker that changes the book, a replace storm and a cancel/re-place loop are the runaway shapes, and the broker's
   own rate limits count them together too). At most order_cap_per_min in any 60 s and order_cap_per_10min in any
   10 min (live: the tighter live_order_cap_*; virtual: virtual_order_cap_*). A request over the cap is refused (never
   sent) and the caller trips the mode's kill switch (category order_cap: clear by hand on live; paper's and virtual's
   clear at the next 4:00 pre-market start).
   Risk-reducing requests (a SELL place: stop-out, flatten, exit; a cancel; a replace of a protective stop / target)
   keep a reserve up to twice the cap, so the kill switch's own cancels, the protective sells and the stop moves
   still go out once a buy / entry replace storm hit the cap; past twice the cap nothing is sent. The counter lives in the mode folder (order_rate.json, written atomically
   under a lock file) because each cycle and fast pass is its own process; the times are the trader's clock, so a
   replay counts its own simulated minutes.

2. The position-count check before any BUY: the broker's actual positions plus its working buy orders (and the
   ledger's working entry buys), as distinct tickers. A buy of a ticker not in that set is refused when the set is
   at the hard cap (max_broker_positions, at least the trader's own position books); the broker showing MORE
   positions than the cap (a runaway) trips the kill switch. And one ticker never holds more working entry buys than
   max_entry_buys_per_ticker (one entry ladder is 3, an add 1): a second ladder of a ticker is refused.

A cap of 0 turns that guard off (the rollback, per setting).
"""

from __future__ import annotations

import contextlib
import datetime
import fcntl
import json
import logging
import os
import time
from pathlib import Path

from . import risk
from .base import BrokerError

log = logging.getLogger(__name__)

CODE = 'ORDER_GUARD_REFUSED'


class OrderGuardRefused(BrokerError):
    """The order guard refused a request before it reached the broker (class 'reject': one order, never sent)."""

    def __init__(self, message: str, runaway: bool = False):
        super().__init__(message, status=400, code=CODE)
        self.runaway = runaway


def trip_kill(kill, reason: str, mode: str, now: datetime.datetime) -> None:
    """Trip the mode's kill switch for a guard breach (category order_cap), unless it is tripped already."""
    if kill is None or kill.tripped():
        return
    kill.trip(f"order guard: {reason}", now, risk.ORDER_CAP, risk.auto_reset_at(risk.ORDER_CAP, mode, now))
    log.error("KILL SWITCH (order_cap, %s): %s", mode, reason)

FILE = 'order_rate.json'
WINDOWS = ((60, 'min'), (600, '10min'))
KEEP = 600                                  # seconds of submit times kept


def _positive_min(a, b):
    """The tighter of two caps, where 0 means off (a 0 never turns the other off)."""
    a, b = int(a or 0), int(b or 0)
    return min(a, b) if a and b else (a or b)


def caps(settings, mode: str) -> tuple[int, int]:
    """(per 60 s, per 10 min) for this mode; 0 is off."""
    if mode == 'virtual':
        return (int(getattr(settings, 'virtual_order_cap_per_min', 0) or 0),
                int(getattr(settings, 'virtual_order_cap_per_10min', 0) or 0))
    per_min = int(getattr(settings, 'order_cap_per_min', 0) or 0)
    per_10 = int(getattr(settings, 'order_cap_per_10min', 0) or 0)
    if mode == 'live':                      # live is never looser than live_order_cap_*
        per_min = _positive_min(per_min, getattr(settings, 'live_order_cap_per_min', 0))
        per_10 = _positive_min(per_10, getattr(settings, 'live_order_cap_per_10min', 0))
    return per_min, per_10


def position_cap(settings, mode: str) -> int:
    """The hard cap of distinct tickers held or with a working buy at the broker; 0 is off."""
    base = int(getattr(settings, 'max_broker_positions', 0) or 0)
    if mode == 'live':
        base = _positive_min(base, getattr(settings, 'live_max_broker_positions', 0))
    if not base:
        return 0
    slots = int(getattr(settings, 'max_open_positions', 0) or 0)
    if getattr(settings, 'dynamic_positions', False):
        slots = max(slots, int(getattr(settings, 'position_slots_max', 0) or 0))
    books = slots + int(getattr(settings, 'news_slots', 0) or 0)
    if getattr(settings, 'news_book', False):
        books += int(getattr(settings, 'news_max_open_positions', 0) or 0)
    return max(base, books)


def _epoch(clock) -> float:
    if clock is None:
        return time.time()
    now = clock()
    return now.timestamp() if isinstance(now, datetime.datetime) else float(now)


class OrderRate:
    """The mode's rolling submit counter (order_rate.json in the mode folder), shared by every process."""

    def __init__(self, folder, settings, mode: str, clock=None):
        self.folder = Path(folder)
        self.path = self.folder / FILE
        self.mode = mode
        self.per_min, self.per_10min = caps(settings, mode)
        self.clock = clock

    @contextlib.contextmanager
    def _locked(self):
        self.folder.mkdir(parents=True, exist_ok=True)
        with open(self.folder / (FILE + '.lock'), 'a+') as fh:
            fcntl.flock(fh, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(fh, fcntl.LOCK_UN)

    def _read(self, now: float) -> list:
        try:
            data = json.loads(self.path.read_text())
            rows = [(float(t), str(k)) for t, k in data.get('times', [])]
        except (OSError, ValueError, TypeError, AttributeError):
            rows = []
        # a time in the future (a replay started earlier than the last one) or older than 10 min is dropped
        return [r for r in rows if now - KEEP < r[0] <= now + 1]

    def _write(self, rows: list) -> None:
        tmp = self.path.with_name(f".{FILE}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps({'times': [[round(t, 3), k] for t, k in rows]}))
        os.replace(tmp, self.path)

    def counts(self) -> dict:
        now = _epoch(self.clock)
        with self._locked():
            rows = self._read(now)
        return {name: sum(1 for t, _ in rows if t > now - sec) for sec, name in WINDOWS}

    def admit(self, kind: str, n: int = 1, reducing: bool = False) -> str:
        """Take n slots for a request of this kind ('place' / 'replace' / 'cancel'): '' when admitted (and
        counted), else why it is refused (nothing counted)."""
        if not (self.per_min or self.per_10min) or n <= 0:
            return ''
        now = _epoch(self.clock)
        with self._locked():
            rows = self._read(now)
            for (sec, name), cap in zip(WINDOWS, (self.per_min, self.per_10min)):
                if not cap:
                    continue
                used = sum(1 for t, _ in rows if t > now - sec)
                limit = cap * 2 if reducing else cap
                if used + n > limit:
                    span = '60 s' if sec == 60 else '10 min'
                    return (f"order-rate cap: {used} orders in the last {span}, {kind} of {n} more would pass "
                            f"the {self.mode} cap of {cap} per {span}"
                            + (" (twice the cap for exits, cancels and stop / target moves)" if reducing else ""))
            rows.extend((now, kind) for _ in range(n))
            self._write(rows)
        return ''


# ---- the position-count check ----

def _broker_working_buys(broker, ledger_orders: dict) -> set:
    """Tickers with a working BUY at the broker (open_order_details when the API has it, else the open order map
    matched to the ledger's orders)."""
    out = set()
    details = None
    try:
        if hasattr(broker, 'open_order_details'):
            details = broker.open_order_details()
        elif hasattr(broker, 'open_order_map'):
            details = broker.open_order_map()
    except Exception as error:      # noqa: BLE001 - the ledger's working buys still count
        log.warning("order guard: open orders unavailable (%s)", error)
        return out
    for cid, d in (details or {}).items():
        d = d or {}
        mine = ledger_orders.get(cid) or {}
        side = str(d.get('side') or mine.get('side') or '').upper()
        ticker = d.get('symbol') or mine.get('ticker')
        if side == 'BUY' and ticker:
            out.add(ticker)
    return out


def entry_buys_refusal(settings, ticker: str, n: int, ledger_open: list) -> str:
    """One open entry a ticker: why n more entry buys of this ticker are refused, or ''. ledger_open: the working
    orders before the request (a ladder placed in one call counts all its chunks against the same snapshot)."""
    per_ticker = int(getattr(settings, 'max_entry_buys_per_ticker', 0) or 0)
    if not per_ticker:
        return ''
    have = sum(1 for o in ledger_open if o.get('ticker') == ticker and str(o.get('side') or 'BUY').upper() == 'BUY'
               and o.get('purpose', 'entry') == 'entry')
    if have + n > per_ticker:
        return (f"{ticker}: {have} working entry buys already, {n} more would pass "
                f"max_entry_buys_per_ticker {per_ticker} (one open entry a ticker)")
    return ''


def check_buys(broker, settings, mode: str, buys: dict, ledger_open: list, ledger_orders: dict | None = None,
               per_ticker: bool = True) -> tuple[str, bool]:
    """Before a BUY submit. buys: {ticker: number of BUY orders in this request}; ledger_open: the ledger's working
    orders (dicts with ticker, side, purpose). Returns (why refused or '', runaway: trip the kill switch)."""
    if not buys:
        return '', False
    if per_ticker:
        for t, n in buys.items():
            why = entry_buys_refusal(settings, t, n, ledger_open)
            if why:
                return why, False
    cap = position_cap(settings, mode)
    if not cap:
        return '', False
    try:
        held = {t for t, q in (broker.positions() or {}).items() if (q or 0) > 0}
    except Exception as error:      # noqa: BLE001 - fail closed: no buy without the broker's positions
        return f"broker positions unavailable ({error}): buy not sent", False
    working = _broker_working_buys(broker, ledger_orders or {})
    working |= {o['ticker'] for o in ledger_open if o.get('ticker') and str(o.get('side') or 'BUY').upper() == 'BUY'}
    if len(held) > cap:
        return (f"runaway: the broker shows {len(held)} positions, over the hard cap of {cap} "
                f"({', '.join(sorted(held)[:12])})"), True
    book = held | working
    new = [t for t in buys if t not in book]
    if new and len(book) + len(new) > cap:
        return (f"position cap: {len(held)} positions + {len(working - held)} working buys at the broker, "
                f"{', '.join(new)} would pass the hard cap of {cap}"), False
    return '', False
