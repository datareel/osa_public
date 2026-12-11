# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The Alpaca API of the SIP trader: Alpaca's Trading API (REST, v2), PAPER ONLY - a dev core's own paper trader
(design rule 2026-11-04: each dev core gets its own Alpaca paper account; production trades on Webull).

  - Live is refused here whatever LIVE_ENABLED says: the host is the paper host (paper-api.alpaca.markets), picked
    from the code, never from a setting or the environment. Alpaca live is the owner's decision, later.
  - Credentials from the environment only: ALPACA_PAPER_KEY_ID / ALPACA_PAPER_SECRET. A dev core gets them from its
    own EPDB record alpaca/paper/<core> (OSA_CORE_<NAME>_ALPACA_PAPER_KEY_ID / _SECRET, osa_keys.sh group
    alpaca-paper), mapped to these names by cores/registry.broker_env; never a file, argv or log (the key and
    secret are redacted from every log line, and HTTP errors never echo the request headers).
  - The trader's orders (planner.OrderIntent.to_webull) are translated: LIMIT / STOP_LOSS / MARKET -> limit / stop /
    market, time_in_force DAY; support_trading_session ALL (pre-market and after hours) -> extended_hours true, which
    Alpaca takes on limit day orders only (a stop or market order outside 9:30-16:00 is refused here, as Webull
    refuses it; the trader watches the stop itself then); NIGHT (Webull's overnight session) is refused. An OCO exit
    pair (target LIMIT + STOP_LOSS, one combo id) becomes one Alpaca order_class=oco order: the target is the parent,
    the stop its leg (regular hours only, as the trader places OCO pairs). No brackets.
  - Alpaca's replace gives the order a new id: the trader's client_order_id keeps pointing at the newest one through
    the order map trading/alpaca/paper/order_map.json (ids only, no secrets); the filled quantity of a replaced chain
    is the sum over the chain.

Docs: https://docs.alpaca.markets/reference/ (Trading API: account, positions, orders).
"""

from __future__ import annotations

import json
import logging
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

from ..base import BrokerError, _f, install_redaction
from ..planner import price_text
from ..settings import TradeConfigError

log = logging.getLogger('osa_sip.broker')

NAME = 'alpaca'
TITLE = 'Alpaca'
IMPLEMENTED = True
DOCS = 'https://docs.alpaca.markets/'
CREDENTIAL_ENV = 'ALPACA_PAPER_KEY_ID / ALPACA_PAPER_SECRET (a dev core: its EPDB record alpaca/paper/<core>)'
# Paper only: the host comes from here, never from config, so no setting or variable can reach the live host
HOSTS = {'paper': 'https://paper-api.alpaca.markets'}
DATA_HOST = 'https://data.alpaca.markets'
LIVE_REFUSED = ("Alpaca live trading is refused: the Alpaca API is a dev core's paper trader only "
                "(production trades on Webull; Alpaca live is the owner's decision, later)")

API_DEFAULTS = {
    'enabled': True,            # off: no new entries through Alpaca (exits and the flatten still run)
    'timeout_sec': 15.0,        # one HTTP request
    'retries': 2,               # HTTP 429 / 5xx retries of a read (orders are never retried)
    'retry_sec': 2.0,           # the first wait (doubles each retry)
    'cache_sec': 15.0,          # account and positions reused within a run
    'use_quotes': True,         # Alpaca snapshots for the fast pass (else bars)
    'quote_feed_sip': True,     # the SIP feed for snapshots (off: IEX, which every account has)
}
API_LIMITS = {
    'enabled': ('bool', None, None), 'timeout_sec': ('float', 2, 60), 'retries': ('int', 0, 6),
    'retry_sec': ('float', 0.5, 30), 'cache_sec': ('float', 0, 120), 'use_quotes': ('bool', None, None),
    'quote_feed_sip': ('bool', None, None),
}

# Alpaca order status -> the trader's (ledger.OPEN_STATUSES / DONE_STATUSES)
STATUS = {
    'new': 'SUBMITTED', 'accepted': 'SUBMITTED', 'pending_new': 'SUBMITTED', 'accepted_for_bidding': 'SUBMITTED',
    'held': 'SUBMITTED', 'calculated': 'SUBMITTED', 'pending_cancel': 'SUBMITTED', 'pending_replace': 'SUBMITTED',
    'partially_filled': 'PARTIAL_FILLED', 'filled': 'FILLED',
    'canceled': 'CANCELLED', 'expired': 'CANCELLED', 'done_for_day': 'CANCELLED', 'stopped': 'CANCELLED',
    'suspended': 'CANCELLED', 'rejected': 'FAILED',
}
TYPES = {'LIMIT': 'limit', 'STOP_LOSS': 'stop', 'MARKET': 'market'}
ORDER_MAP_FILE = 'order_map.json'


@dataclass
class Credentials:
    """Alpaca paper keys from the environment. Never printed: repr hides both."""
    key_id: str = field(repr=False)
    secret: str = field(repr=False)
    host: str = ''

    def secrets(self) -> list[str]:
        return [s for s in (self.key_id, self.secret) if s]


def credentials_from_env(mode: str, env=None) -> Credentials:
    env = os.environ if env is None else env
    if mode == 'live':
        raise TradeConfigError(LIVE_REFUSED)
    if mode not in HOSTS:
        raise TradeConfigError(f"mode {mode!r} uses no Alpaca credentials")
    # the keys only through keys.key_source.live_key() (the environment, then OSA's encrypted key store; 12/10/2026,
    # as OOA and the C++ broker); a given env (tests) is read as it is
    from .oauth_http import key as broker_key
    given = None if env is os.environ else env
    key = broker_key('ALPACA_PAPER_KEY_ID', given)
    secret = broker_key('ALPACA_PAPER_SECRET', given) if key else ''
    if not key or not secret:
        raise TradeConfigError("set ALPACA_PAPER_KEY_ID and ALPACA_PAPER_SECRET in the environment or OSA's key store "
                               "(a dev core: its "
                               "EPDB record alpaca/paper/<core>, loaded by osa_keys.sh alpaca-paper)")
    return Credentials(key_id=key, secret=secret, host=HOSTS[mode])


class Transport:
    """HTTPS JSON calls with the key headers (urllib, standard library). Replaced by a fake in the tests."""

    def __init__(self, creds: Credentials, timeout: float = 15.0):
        self.creds, self.timeout = creds, timeout

    def __call__(self, method: str, url: str, body: dict | None = None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, method=method, headers={
            'APCA-API-KEY-ID': self.creds.key_id, 'APCA-API-SECRET-KEY': self.creds.secret,
            'Accept': 'application/json', **({'Content-Type': 'application/json'} if data is not None else {})})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as res:
                text = res.read().decode() or 'null'
                return res.status, json.loads(text) if text.strip() else None, dict(res.headers)
        except urllib.error.HTTPError as error:
            try:
                payload = json.loads(error.read().decode() or 'null')
            except ValueError:
                payload = None
            return error.code, payload, dict(error.headers or {})


def make_broker(mode: str, paths, env=None, read_only: bool = False, transport=None) -> 'AlpacaBroker':
    """The Alpaca PAPER broker (live raises TradeConfigError), its keys redacted from every log line."""
    from . import load_settings
    if mode == 'live':
        raise TradeConfigError(LIVE_REFUSED)
    options = load_settings(NAME, paths)
    creds = credentials_from_env(mode, env)
    install_redaction(creds.secrets())
    return AlpacaBroker(creds, mode, Path(paths.mode_dir(mode)), read_only=read_only, options=options,
                        transport=transport or Transport(creds, options['timeout_sec']))


def status_of(o: dict) -> str:
    return STATUS.get(str(o.get('status') or '').lower(), 'SUBMITTED')


def to_alpaca(orders: list[dict], combo_id: str | None = None) -> dict:
    """One Alpaca order request for the trader's order dicts: one plain order, or an OCO exit pair."""
    if len(orders) == 2 and combo_id:
        target = next((o for o in orders if o['order_type'] == 'LIMIT'), None)
        stop = next((o for o in orders if o['order_type'] == 'STOP_LOSS'), None)
        if target is None or stop is None or target['side'] != 'SELL' or stop['side'] != 'SELL' \
                or target['quantity'] != stop['quantity'] or target['symbol'] != stop['symbol']:
            raise BrokerError("place: an Alpaca OCO pair is a SELL limit target and a SELL stop of the same size",
                              400, 'BAD_OCO')
        if target.get('support_trading_session', 'CORE') != 'CORE':
            raise BrokerError("place: Alpaca OCO orders trade 9:30-16:00 only", 400, 'SESSION')
        return {'symbol': target['symbol'], 'qty': str(int(float(target['quantity']))), 'side': 'sell',
                'type': 'limit', 'time_in_force': 'day', 'order_class': 'oco',
                'limit_price': target['limit_price'], 'take_profit': {'limit_price': target['limit_price']},
                'stop_loss': {'stop_price': stop['stop_price']}, 'client_order_id': target['client_order_id']}
    if len(orders) != 1:
        raise BrokerError(f"place: Alpaca takes one order or one OCO pair a call ({len(orders)} given)", 400,
                          'BAD_ORDER')
    o = orders[0]
    kind = TYPES.get(o['order_type'])
    if kind is None:
        raise BrokerError(f"place: order type {o['order_type']} is not supported on Alpaca", 400, 'BAD_ORDER')
    session = o.get('support_trading_session', 'CORE')
    if session == 'NIGHT':
        raise BrokerError("place: the overnight session is not traded on Alpaca", 400, 'SESSION')
    body = {'symbol': o['symbol'], 'qty': str(int(float(o['quantity']))), 'side': o['side'].lower(), 'type': kind,
            'time_in_force': 'day', 'client_order_id': o['client_order_id']}
    if o.get('limit_price') is not None:
        body['limit_price'] = o['limit_price']
    if o.get('stop_price') is not None:
        body['stop_price'] = o['stop_price']
    if session == 'ALL':
        if kind != 'limit':
            raise BrokerError("place: outside 9:30-16:00 Alpaca takes limit orders only (the trader watches the "
                              "stop)", 400, 'SESSION')
        body['extended_hours'] = True
    return body


class AlpacaBroker:
    """Alpaca paper trading over its REST API (BrokerAPI in apis/__init__.py)."""

    def __init__(self, creds: Credentials, mode: str, mode_dir: Path, transport, read_only: bool = False,
                 options: dict | None = None, sleep=time.sleep):
        if mode != 'paper':
            raise TradeConfigError(LIVE_REFUSED if mode == 'live' else f"Alpaca runs paper only (asked for {mode!r})")
        self.mode, self.creds, self.read_only = mode, creds, read_only
        self.options = {**API_DEFAULTS, **(options or {})}
        self.http, self.sleep = transport, sleep
        self.map_file = Path(mode_dir) / ORDER_MAP_FILE
        self._cache: dict = {}
        self.calls = 0
        self.rate_waits = 0.0
        self.priority = 'cycle'
        self.quotes_off = '' if self.options['use_quotes'] else 'Alpaca quotes are off in the Alpaca API settings'

    # -- HTTP
    def _request(self, what: str, method: str, path: str, body: dict | None = None, read: bool = True,
                 host: str | None = None, ok=(200,)):
        url = (host or self.creds.host) + path
        retries = int(self.options['retries']) if read else 0
        for attempt in range(retries + 1):
            self.calls += 1
            try:
                status, payload, headers = self.http(method, url, body)
            except Exception as error:      # noqa: BLE001 - connection, timeout, TLS
                if attempt < retries:
                    self._wait(attempt)
                    continue
                raise BrokerError(f"{what}: {type(error).__name__}: {error}") from error
            if status in ok or (200 <= status < 300 and ok == (200,)):
                return payload
            message = payload.get('message', '') if isinstance(payload, dict) else ''
            code = str(payload.get('code', '')) if isinstance(payload, dict) else ''
            err = BrokerError(f"{what}: HTTP {status} {message}".strip(), status, code)
            try:
                err.retry_after = float((headers or {}).get('Retry-After'))
            except (TypeError, ValueError):
                pass
            if (status == 429 or status >= 500) and attempt < retries:
                self._wait(attempt, err.retry_after)
                continue
            raise err

    def _wait(self, attempt: int, retry_after: float | None = None) -> None:
        wait = retry_after or self.options['retry_sec'] * 2 ** attempt
        self.sleep(min(wait, 60.0))
        self.rate_waits += wait

    def _writable(self, what: str) -> None:
        if self.read_only:
            raise TradeConfigError(f"{what} refused: the {self.mode} broker is read-only")

    def _cached(self, name: str, fetch):
        hit = self._cache.get(name)
        if hit and time.monotonic() - hit[0] < self.options['cache_sec']:
            return hit[1]
        value = fetch()
        self._cache[name] = (time.monotonic(), value)
        return value

    def invalidate_cache(self) -> None:
        self._cache.clear()

    # -- the order map: our client_order_id -> Alpaca's order ids (the newest last)
    def _load_map(self) -> dict:
        try:
            data = json.loads(self.map_file.read_text())
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save_map(self, data: dict) -> None:
        self.map_file.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.map_file.with_suffix('.tmp')
        tmp.write_text(json.dumps(data, sort_keys=True))
        os.replace(tmp, self.map_file)

    def _remember(self, cid: str, order_id: str, replaced: bool = False) -> None:
        data = self._load_map()
        chain = data.get(cid, []) if replaced else []
        data[cid] = chain + [order_id]
        self._save_map(data)

    def _ids(self, cid: str) -> list:
        ids = self._load_map().get(cid)
        if ids:
            return list(ids)
        try:                                # not in the map (a lost file): Alpaca finds a parent order by our id
            o = self._request('order detail', 'GET', '/v2/orders:by_client_order_id?' +
                              urllib.parse.urlencode({'client_order_id': cid}))
        except BrokerError as error:
            if error.status == 404:
                return []
            raise
        if isinstance(o, dict) and o.get('id'):
            self._remember(cid, o['id'])
            return [o['id']]
        return []

    # -- the account
    def account(self) -> dict:
        return self._cached('account', lambda: self._request('account', 'GET', '/v2/account') or {})

    def account_id(self) -> str:
        return str(self.account().get('account_number') or self.account().get('id') or '')

    def accounts(self) -> list[dict]:
        return [{'account_id': self.account_id()}]

    def account_type(self) -> str | None:
        m = _f(self.account().get('multiplier'))
        return None if m is None else ('CASH' if m <= 1 else 'MARGIN')

    def settled_cash(self) -> float | None:
        """Cash the trader may spend without margin: the account's cash, never more than its non-marginable
        buying power (the cash a cash account could spend)."""
        a = self.account()
        cash, nmbp = _f(a.get('cash')), _f(a.get('non_marginable_buying_power'))
        if cash is None:
            return None
        return max(0.0, min(cash, nmbp) if nmbp is not None else cash)

    def cash_balances(self) -> dict:
        a = self.account()
        return {'settled': self.settled_cash(), 'unsettled': None, 'cash_balance': _f(a.get('cash'))}

    def positions(self) -> dict:
        def fetch():
            out = {}
            for p in self._request('positions', 'GET', '/v2/positions') or []:
                qty = _f(p.get('qty'), 0) or 0
                if p.get('symbol') and qty > 0 and str(p.get('side', 'long')).lower() == 'long':
                    out[str(p['symbol']).upper()] = out.get(str(p['symbol']).upper(), 0) + qty
            return out
        return self._cached('positions', fetch)

    # -- orders
    def preview(self, orders: list[dict], combo_id: str | None = None) -> dict:
        """Alpaca has no order preview: the request is built and checked here (session, types, OCO), nothing sent."""
        self._writable('preview')
        to_alpaca(orders, combo_id)
        return {'ok': True, 'checked_locally': True}

    def place(self, orders: list[dict], combo_id: str | None = None) -> dict:
        self._writable('place')
        body = to_alpaca(orders, combo_id)
        self._cache.pop('account', None)
        res = self._request('place', 'POST', '/v2/orders', body, read=False)
        if not isinstance(res, dict) or not res.get('id'):
            raise BrokerError('place: Alpaca returned no order id')
        self._remember(body['client_order_id'], res['id'])
        if body.get('order_class') == 'oco':
            stop_cid = next(o['client_order_id'] for o in orders if o['order_type'] == 'STOP_LOSS')
            leg = next((g for g in res.get('legs') or [] if str(g.get('type')) in ('stop', 'stop_limit')), None)
            if leg is None or not leg.get('id'):
                raise BrokerError('place: Alpaca returned the OCO order without its stop leg')
            self._remember(stop_cid, leg['id'])
        return {'client_order_id': body['client_order_id'], 'order_id': res['id']}

    def replace(self, client_order_id: str, quantity=None, limit_price=None, stop_price=None) -> dict:
        self._writable('replace')
        ids = self._ids(client_order_id)
        if not ids:
            raise BrokerError(f"replace: no Alpaca order for {client_order_id}", 404, 'NOT_FOUND')
        body = {}
        if quantity is not None:
            body['qty'] = str(int(quantity))
        if limit_price is not None:
            body['limit_price'] = price_text(limit_price)
        if stop_price is not None:
            body['stop_price'] = price_text(stop_price)
        # Alpaca makes a new order: it needs a new client id of its own (ours stays the key of the map)
        body['client_order_id'] = f"{client_order_id}-r{len(ids)}"
        self._cache.pop('account', None)
        res = self._request('replace', 'PATCH', f"/v2/orders/{ids[-1]}", body, read=False)
        if not isinstance(res, dict) or not res.get('id'):
            raise BrokerError('replace: Alpaca returned no order id')
        self._remember(client_order_id, res['id'], replaced=True)
        return {'client_order_id': client_order_id, 'order_id': res['id']}

    def cancel(self, client_order_id: str) -> dict:
        self._writable('cancel')
        ids = self._ids(client_order_id)
        if not ids:
            raise BrokerError(f"cancel: no Alpaca order for {client_order_id}", 404, 'NOT_FOUND')
        self._cache.pop('account', None)
        self._request('cancel', 'DELETE', f"/v2/orders/{ids[-1]}", read=False, ok=(200, 204))
        return {'client_order_id': client_order_id}

    def order(self, client_order_id: str) -> dict:
        """{'status', 'filled_qty', 'filled_price', 'order_id'} of the newest order of the chain; the filled quantity
        over the whole chain (a replaced order's fills stay), the price their volume-weighted average."""
        ids = self._ids(client_order_id)
        if not ids:
            return {}
        filled, value, last = 0.0, 0.0, {}
        for oid in ids:
            o = self._request('order detail', 'GET', f"/v2/orders/{oid}") or {}
            q, p = _f(o.get('filled_qty'), 0) or 0, _f(o.get('filled_avg_price'))
            filled += q
            value += q * (p or 0)
            last = o
        return {'status': status_of(last), 'filled_qty': filled,
                'filled_price': round(value / filled, 6) if filled else None, 'order_id': last.get('id')}

    def open_order_map(self) -> dict:
        """{client_order_id: order} of every working order (OCO legs too) in one call. A replaced chain's earlier
        fills are not in the open list: such an order is left out, so the trader asks it by order()."""
        data = self._request('open orders', 'GET', '/v2/orders?' + urllib.parse.urlencode(
            {'status': 'open', 'nested': 'true', 'limit': 500})) or []
        ours = {}
        for cid, ids in self._load_map().items():
            if len(ids) == 1:
                ours[ids[-1]] = cid
        out = {}
        stack = list(data)
        while stack:
            o = stack.pop()
            stack.extend(o.get('legs') or [])
            cid = ours.get(o.get('id'))
            if cid:
                q = _f(o.get('filled_qty'), 0) or 0
                out[cid] = {'status': status_of(o), 'filled_qty': q, 'filled_price': _f(o.get('filled_avg_price')),
                            'order_id': o.get('id')}
        return out

    # -- quotes (the fast pass): the snapshot's latest trade
    def quotes(self, symbols) -> dict:
        return {k: v['price'] for k, v in self.quote_details(symbols).items()}

    def quote_details(self, symbols) -> dict:
        symbols = sorted({str(s).upper() for s in symbols if s})
        if not symbols or self.quotes_off:
            return {}
        feed = 'sip' if self.options['quote_feed_sip'] else 'iex'
        try:
            data = self._request('quotes', 'GET', '/v2/stocks/snapshots?' + urllib.parse.urlencode(
                {'symbols': ','.join(symbols[:100]), 'feed': feed}), host=DATA_HOST) or {}
        except BrokerError as error:
            if error.status in (401, 403):
                self.quotes_off = f"no Alpaca {feed} data for these keys"
            log.warning("Alpaca quotes failed (%s): using bars", error)
            return {}
        out = {}
        for sym, snap in (data.items() if isinstance(data, dict) else []):
            trade = (snap or {}).get('latestTrade') or {}
            price = _f(trade.get('p'))
            if price:
                when = trade.get('t')
                try:
                    import datetime
                    ts = datetime.datetime.fromisoformat(str(when).replace('Z', '+00:00')).timestamp() if when else None
                except ValueError:
                    ts = None
                out[str(sym).upper()] = {'price': price, 'time': ts}
        return out

    def check_lines(self, mode: str) -> list[str]:
        a = self.account()
        keep = ('status', 'currency', 'cash', 'non_marginable_buying_power', 'buying_power', 'multiplier',
                'pattern_day_trader', 'trading_blocked', 'shorting_enabled')
        return [f"  broker API alpaca: account type {self.account_type() or 'unknown'} "
                f"({', '.join(f'{k}={a.get(k)}' for k in keep if k in a)})",
                f"  open orders at Alpaca: {len(self._request('open orders', 'GET', '/v2/orders?status=open&limit=500') or [])}",
                f"  host {self.creds.host} (paper), {'read-only' if self.read_only else 'trading enabled'}"]
