# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
What every broker API of the SIP trader shares: BrokerError and its error classes, log redaction, the
dry-run broker (no API calls) and the live rehearsal wrapper (PreviewBroker). The broker APIs themselves
(Webull first) live in broker/apis/, one module each; see broker/apis/__init__.py for the interface.

Every broker method returns plain Python data or raises BrokerError, so the trader never sees SDK objects.
"""

from __future__ import annotations

import datetime
import fcntl
import json
import logging
import time
from pathlib import Path

log = logging.getLogger('osa_sip.broker')


# Webull's 417 for a cancel of an order that can no longer be cancelled (it filled, or a fill / replace is in
# flight): the broker's cancel re-reads the order once and answers with its final status when it has one
CANCEL_REFUSED_CODE = 'OPENAPI_ORDER_CAN_NOT_BE_CANCEL'
CANCEL_FINAL_STATUSES = ('FILLED', 'CANCELLED', 'FAILED', 'REJECTED', 'EXPIRED')   # REJECTED / EXPIRED: PROD 11/20
CLOSING_ONLY_CODE = 'OPENAPI_CAN_NOT_CREATE_A_OPEN_ORDER'   # "This symbol is restricted to closing orders only."
# Error code parts of a refused order (its price, size, buying power or symbol), e.g.
# OPENAPI_ORDER_RISK_RULE_PRICE_AGGRESSIVE "The order price is too deviated." (10/28)
REJECT_CODE_PARTS = ('ORDER', 'PRICE', 'QTY', 'QUANTITY', 'BUYING_POWER', 'INSUFFICIENT', 'POSITION', 'DUPLICATE',
                     'CAN_NOT_CREATE')
RATE_LIMIT_CODE_PARTS = ('RATE', 'TOO_MANY', 'FREQUEN', 'THROTTL')

# Error classes (BrokerError.error_class)
INFRA, AUTH, REJECT, RATE = 'infra', 'auth', 'reject', 'rate'


class BrokerError(Exception):
    def __init__(self, message: str, status: int | None = None, code: str = ''):
        super().__init__(message)
        self.status, self.code = status, code
        self.order: dict = {}           # the order the failed call was about (set by the trader), or {}
        self.retry_after: float | None = None   # seconds from the server's Retry-After (a 429), if it sent one

    @property
    def auth_failure(self) -> bool:
        return self.status in (401, 403)

    @property
    def rate_limited(self) -> bool:
        """HTTP 429 / a rate limit code (TOO_MANY_REQUESTS, ...): back off and try later."""
        code = (self.code or '').upper()
        return self.status == 429 or any(p in code for p in RATE_LIMIT_CODE_PARTS)

    @property
    def closing_only(self) -> bool:
        """Webull takes only closing orders for this symbol today (a restricted symbol): a buy is refused."""
        return self.code == CLOSING_ONLY_CODE or 'restricted to closing orders' in str(self).lower()

    @property
    def error_class(self) -> str:
        """
        'auth' (credentials refused), 'reject' (the broker refused this one order: its price, size, buying
        power or symbol; the account and connection are fine), 'rate' (HTTP 429 / too many requests: the
        account asked too often; it only slows the trader down) or 'infra' (connection, timeout, 5xx, no
        error code, anything unknown). Only infra errors count toward the kill switch's streak.
        """
        if self.auth_failure:
            return AUTH
        if self.closing_only:
            return REJECT
        code = (self.code or '').upper()
        if self.rate_limited:
            return RATE
        if self.status is not None and self.status >= 500:
            return INFRA
        if code and (self.status in (400, 417, 422) or any(p in code for p in REJECT_CODE_PARTS)):
            return REJECT
        return INFRA


class RateBudget:
    """
    A token bucket per broker account, shared by every trader process of the account through a small
    locked file (the 5 minute cycle, the 30 s fast passes, flatten, manual), so their calls together stay
    under the broker's request rate. Each broker call takes one token; tokens come back at `per_sec`, up
    to `capacity`. A fast pass gives way: it takes a token only while more than `reserve` are left (else
    RateBudgetYield, and the pass ends early), so the cycle and the flatten always find tokens. Those wait
    for a token (at most `max_wait` seconds, then they call anyway). A 429 from the broker empties the
    bucket, so every process slows down at once.
    """

    def __init__(self, path, capacity: float = 6, per_sec: float = 0.5, reserve: float = 3, max_wait: float = 20,
                 clock=time.time, sleep=time.sleep):
        self.path = Path(path)
        self.capacity, self.per_sec, self.reserve, self.max_wait = capacity, per_sec, reserve, max_wait
        self.clock, self.sleep = clock, sleep

    def _update(self, fn):
        """fn(tokens) -> (new_tokens, result), under the file lock."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.path, 'a+') as fh:
            fcntl.flock(fh, fcntl.LOCK_EX)
            fh.seek(0)
            try:
                saved = json.loads(fh.read() or '{}')
            except ValueError:
                saved = {}
            now = self.clock()
            tokens = min(self.capacity, float(saved.get('tokens', self.capacity))
                         + max(0.0, now - float(saved.get('time', now))) * self.per_sec)
            tokens, result = fn(tokens)
            fh.seek(0)
            fh.truncate()
            fh.write(json.dumps({'tokens': round(tokens, 3), 'time': now}))
            return result

    def tokens(self) -> float:
        return self._update(lambda t: (t, t))

    def take(self, priority: str = 'cycle') -> float:
        """Take one token. Returns the seconds waited; a fast pass raises RateBudgetYield instead of waiting."""
        waited = 0.0
        while True:
            def grab(t):
                floor = self.reserve if priority == 'fast' else 0.0
                return (t - 1, None) if t - 1 >= floor else (t, (floor + 1 - t) / self.per_sec)
            wait = self._update(grab)
            if wait is None:
                return waited
            if priority == 'fast':
                raise RateBudgetYield(f"rate budget: {self.path.name} low, the fast pass gives way to the cycle")
            if waited >= self.max_wait:
                return waited
            step = min(wait, self.max_wait - waited)
            self.sleep(step)
            waited += step

    def try_take(self, floor: float | None = None) -> bool:
        """Take one token only while more than `floor` (default the fast pass reserve) are left; never waits.
        For shadow-only reads (broker/depth.py): they never take a token the cycle or the flatten needs."""
        floor = self.reserve if floor is None else floor
        return bool(self._update(lambda t: (t - 1, True) if t - 1 >= floor else (t, False)))

    def drain(self) -> None:
        """The broker answered 429: no tokens left for anyone until they come back."""
        self._update(lambda t: (0.0, None))


class EndpointLimiter:
    """
    The broker's own per-endpoint limits ("N/Ts": at most N calls in any T seconds), counted as the broker
    counts them: per endpoint and per app key (Webull: "each endpoint has its own independent rate limit
    counter", "all requests sharing the same app_key count toward a single quota"). A sliding window of the
    last N call times in one locked file per endpoint, so every process using the key (cycle, fast pass,
    flatten, manual, a second mode on the same key) waits its turn. A token bucket would let a burst of N
    plus the refill through one window; the sliding window never does.
    """

    def __init__(self, folder, limits: dict, clock=time.time, sleep=time.sleep, max_wait: float = 65):
        self.folder = Path(folder)
        self.limits = limits                # endpoint -> (calls, seconds)
        self.clock, self.sleep, self.max_wait = clock, sleep, max_wait

    def _path(self, endpoint: str) -> Path:
        return self.folder / (endpoint.replace(' ', '_') + '.json')

    def take(self, endpoint: str) -> float:
        """Wait until one more call fits in the endpoint's window and record it. Returns the seconds
        waited (0 for an endpoint with no known limit)."""
        limit = self.limits.get(endpoint)
        if not limit:
            return 0.0
        n, window = limit
        path = self._path(endpoint)
        path.parent.mkdir(parents=True, exist_ok=True)
        waited = 0.0
        while True:
            with open(path, 'a+') as fh:
                fcntl.flock(fh, fcntl.LOCK_EX)
                fh.seek(0)
                try:
                    times = [float(t) for t in json.loads(fh.read() or '[]')]
                except (ValueError, TypeError):
                    times = []
                now = self.clock()
                times = [t for t in times if now - t < window][-n:]
                if len(times) < n or waited >= self.max_wait:
                    times.append(now)
                    fh.seek(0)
                    fh.truncate()
                    fh.write(json.dumps([round(t, 3) for t in times[-n:]]))
                    return waited
                wait = window - (now - times[0]) + 0.05
            self.sleep(wait)
            waited += wait

    def try_take(self, endpoint: str) -> bool:
        """Record one call when it fits in the endpoint's window now; never waits (False: no room, skip it).
        An endpoint with no known limit always fits."""
        limit = self.limits.get(endpoint)
        if not limit:
            return True
        n, window = limit
        path = self._path(endpoint)
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, 'a+') as fh:
            fcntl.flock(fh, fcntl.LOCK_EX)
            fh.seek(0)
            try:
                times = [float(t) for t in json.loads(fh.read() or '[]')]
            except (ValueError, TypeError):
                times = []
            now = self.clock()
            times = [t for t in times if now - t < window][-n:]
            if len(times) >= n:
                return False
            times.append(now)
            fh.seek(0)
            fh.truncate()
            fh.write(json.dumps([round(t, 3) for t in times[-n:]]))
            return True

    def calls_in_window(self, endpoint: str) -> int:
        """The calls the endpoint's window holds now (tests, status)."""
        limit = self.limits.get(endpoint)
        path = self._path(endpoint)
        if not limit or not path.exists():
            return 0
        try:
            times = json.loads(path.read_text() or '[]')
        except ValueError:
            return 0
        now = self.clock()
        return sum(1 for t in times if now - float(t) < limit[1])


class RateBudgetYield(BrokerError):
    """A fast pass found the rate budget low and gave way (class 'rate': never the kill switch)."""

    def __init__(self, message: str):
        super().__init__(message, 429, 'RATE_BUDGET')


class RedactFilter(logging.Filter):
    """Replaces the app key / secret (and anything after a signature or token header) in log lines."""

    def __init__(self, secrets: list[str]):
        super().__init__()
        self.secrets = [s for s in secrets if s and len(s) >= 4]

    def filter(self, record: logging.LogRecord) -> bool:
        text = record.getMessage()
        clean = text
        for s in self.secrets:
            clean = clean.replace(s, '***')
        for header in ('x-access-token', 'x-signature', 'x-app-secret'):
            if header in clean:
                clean = clean.split(header)[0] + header + ': ***'
        if clean != text:
            record.msg, record.args = clean, ()
        return True


def install_redaction(secrets: list[str]) -> None:
    """Redact on every handler of the root logger (where logsetup sends everything)."""
    flt = RedactFilter(secrets)
    for handler in logging.getLogger().handlers:
        handler.addFilter(flt)


# ---- response parsing helpers (tolerant of the list-or-wrapped shapes the APIs return) ----

def _items(data) -> list:
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        for key in ('data', 'items', 'list', 'positions', 'accounts'):
            if isinstance(data.get(key), list):
                return data[key]
    return []


def _f(value, default=None):
    try:
        return float(value)
    except (TypeError, ValueError):
        return default



def preview_orders(broker, orders: list[dict], combo_id: str | None) -> None:
    """Preview before placing. Webull's preview refuses an OCO pair (OPENAPI_PARAM_ERR "invalid combo_type",
    seen in the sandbox 2026-10-27) while place takes it, so each leg of a combo is previewed on its own
    as a NORMAL order."""
    if not combo_id:
        broker.preview(orders, None)
        return
    for o in orders:
        broker.preview([{**o, 'combo_type': 'NORMAL'}], None)


class DryRunBroker:
    """
    No API calls. Orders are kept in memory for the run and filled against the last prices the trader
    passes in (buy limit at or under, sell limit at or over, stop at or under, market at last), with OCO
    pairs cancelling each other, so a dry run exercises the whole flow.
    """

    def __init__(self, cash: float = 10000.0, state_file: Path | None = None):
        self.cash = cash
        self.orders: dict = {}
        self.prices: dict = {}
        self.now = None                 # the cycle's time (update_prices); None = no session rules
        self.calls: list = []
        # cron runs each cycle as a new process: the day's dry-run orders persist in this file
        self.state_file = Path(state_file) if state_file else None
        if self.state_file and self.state_file.exists():
            try:
                saved = json.loads(self.state_file.read_text())
                self.orders, self.prices = saved.get('orders', {}), saved.get('prices', {})
            except (OSError, ValueError):
                pass

    def _save(self) -> None:
        if self.state_file:
            self.state_file.parent.mkdir(parents=True, exist_ok=True)
            self.state_file.write_text(json.dumps({'orders': self.orders, 'prices': self.prices}))

    def update_prices(self, prices: dict, now=None) -> None:
        """The cycle's last prices; with `now` (US Eastern) outside 9:30-16:00 only session-ALL limit
        orders can fill, as at Webull (no stop or market orders, CORE orders wait for the open)."""
        self.prices.update({k: v for k, v in prices.items() if v})
        self.now = now
        self._save()

    def account_id(self) -> str:
        return 'DRYRUN'

    def settled_cash(self) -> float | None:
        return self.cash

    def cash_balances(self) -> dict:
        return {'settled': self.cash, 'unsettled': None, 'cash_balance': None}

    def positions(self) -> dict:
        held = {}
        for o in self.orders.values():
            if o['filled_qty']:
                sign = 1 if o['side'] == 'BUY' else -1
                held[o['symbol']] = held.get(o['symbol'], 0) + sign * o['filled_qty']
        return {k: v for k, v in held.items() if v > 0}

    def preview(self, orders: list[dict], combo_id: str | None = None) -> dict:
        self.calls.append(('preview', [o['client_order_id'] for o in orders]))
        return {'ok': True}

    def place(self, orders: list[dict], combo_id: str | None = None) -> dict:
        self.calls.append(('place', [o['client_order_id'] for o in orders]))
        for o in orders:
            if o['client_order_id'] in self.orders:
                raise BrokerError(f"place: duplicate client_order_id {o['client_order_id']}", 417, 'DUPLICATE')
        for o in orders:
            self.orders[o['client_order_id']] = {**o, 'combo': combo_id, 'status': 'SUBMITTED',
                                                 'filled_qty': 0, 'filled_price': None}
        self._save()
        return {'client_order_id': orders[0]['client_order_id'], 'order_id': 'DRY-' + orders[0]['client_order_id']}

    def replace(self, client_order_id: str, quantity=None, limit_price=None, stop_price=None) -> dict:
        self.calls.append(('replace', client_order_id))
        o = self.orders[client_order_id]
        if quantity is not None:
            o['quantity'] = str(int(quantity))
        if limit_price is not None:
            o['limit_price'] = f"{limit_price:.4f}" if limit_price < 1 else f"{limit_price:.2f}"
        if stop_price is not None:
            o['stop_price'] = f"{stop_price:.4f}" if stop_price < 1 else f"{stop_price:.2f}"
        self._save()
        return {'client_order_id': client_order_id}

    def cancel(self, client_order_id: str) -> dict:
        self.calls.append(('cancel', client_order_id))
        o = self.orders.get(client_order_id)
        if o and o['status'] in ('SUBMITTED', 'PARTIAL_FILLED'):
            o['status'] = 'CANCELLED'
        self._save()
        return {'client_order_id': client_order_id}

    def order(self, client_order_id: str) -> dict:
        self._match()
        self._save()
        o = self.orders.get(client_order_id)
        if not o:
            return {}
        return {'status': o['status'], 'filled_qty': o['filled_qty'], 'filled_price': o['filled_price'],
                'order_id': 'DRY-' + client_order_id}

    def _match(self) -> None:
        from .. import market_calendar             # an early close day: the core session ends at 13:00
        core = self.now is None or market_calendar.session_of_minute(
            self.now.hour * 60 + self.now.minute, market_calendar.close_minute(self.now.date())) == 'regular'
        for o in self.orders.values():
            last = self.prices.get(o['symbol'])
            if o['status'] != 'SUBMITTED' or not last:
                continue
            kind, side = o['order_type'], o['side']
            session = o.get('support_trading_session', 'CORE')
            night = self.now is not None and (self.now.time() >= datetime.time(20, 0) or
                                              self.now.time() < datetime.time(4, 0))
            if not core and (kind != 'LIMIT' or session != ('NIGHT' if night else 'ALL')):
                continue                # overnight (20:00-4:00) only NIGHT orders fill, 4:00-20:00 only ALL ones
            limit, stop = _f(o.get('limit_price')), _f(o.get('stop_price'))
            hit = ((kind == 'MARKET') or (kind == 'LIMIT' and side == 'BUY' and last <= limit)
                   or (kind == 'LIMIT' and side == 'SELL' and last >= limit)
                   or (kind == 'STOP_LOSS' and (last >= stop if side == 'BUY' else last <= stop)))   # a BUY stop (short cover) triggers up
            if hit:
                o.update(status='FILLED', filled_qty=float(o['quantity']),
                         filled_price=limit if kind == 'LIMIT' else last)
                if o.get('combo'):
                    for other in self.orders.values():
                        if other is not o and other.get('combo') == o['combo'] and other['status'] == 'SUBMITTED':
                            other['status'] = 'CANCELLED'


class PreviewBroker:
    """
    A live rehearsal: reads the real account (cash, positions, account type) and sends every order to
    Webull's preview_order, which checks it (permissions, session, buying power, price rules) without
    placing it. Nothing is placed, replaced or cancelled at Webull; "placed" orders are kept in a state
    file and never fill, so a rehearsal cycle exercises the gates, sizing and entry orders only.
    """

    def __init__(self, live, state_file: Path | None = None):
        self.live = live
        self.state_file = Path(state_file) if state_file else None
        self.orders: dict = {}
        self.previews: list = []            # (client_order_ids, response or error) of this run
        if self.state_file and self.state_file.exists():
            try:
                self.orders = json.loads(self.state_file.read_text())
            except (OSError, ValueError):
                pass

    def _save(self) -> None:
        if self.state_file:
            self.state_file.parent.mkdir(parents=True, exist_ok=True)
            self.state_file.write_text(json.dumps(self.orders))

    def account_id(self) -> str:
        return self.live.account_id()

    def account_type(self) -> str | None:
        return self.live.account_type()

    def settled_cash(self) -> float | None:
        return self.live.settled_cash()

    def cash_balances(self) -> dict:
        return self.live.cash_balances()

    def positions(self) -> dict:
        return self.live.positions()

    def tradability(self, symbols) -> dict:
        return self.live.tradability(symbols)

    def preview(self, orders: list[dict], combo_id: str | None = None) -> dict:
        ids = [o['client_order_id'] for o in orders]
        try:
            res = self.live._call('preview', self.live.trade.order_v3.preview_order, self.live.account_id(), orders,
                                  client_combo_order_id=combo_id)
        except BrokerError as error:
            self.previews.append((ids, f"REJECTED {error}"))
            log.warning("PREVIEW rejected %s: %s", ids, error)
            raise
        self.previews.append((ids, res))
        log.info("PREVIEW ok %s: %s", ids, res)
        return res

    def place(self, orders: list[dict], combo_id: str | None = None) -> dict:
        for o in orders:
            self.orders[o['client_order_id']] = 'SUBMITTED'
        self._save()
        return {'client_order_id': orders[0]['client_order_id'], 'order_id': 'PREVIEW-' + orders[0]['client_order_id']}

    def replace(self, client_order_id: str, quantity=None, limit_price=None, stop_price=None) -> dict:
        return {'client_order_id': client_order_id}

    def cancel(self, client_order_id: str) -> dict:
        if client_order_id in self.orders:
            self.orders[client_order_id] = 'CANCELLED'
            self._save()
        return {'client_order_id': client_order_id}

    def order(self, client_order_id: str) -> dict:
        status = self.orders.get(client_order_id)
        return {'status': status, 'filled_qty': 0, 'filled_price': None, 'order_id': 'PREVIEW-' + client_order_id} \
            if status else {}
