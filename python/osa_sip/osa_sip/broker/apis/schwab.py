# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The Schwab API of the SIP trader: the Schwab Trader API (REST, OAuth 2), ported from PROD's
cpp/osa_trader/broker_schwab.h with the same endpoints, token file, refusals, settings keys and errors.

  - Schwab has no paper account: mode live only, READ-ONLY (account, positions, orders, quotes) until the owner's go;
    place / replace / cancel / preview refuse. paper and dry_run are refused (the dry run is the trader's own).
  - Keys from the environment only (secrets group schwab, record schwab/live: osa_keys.sh schwab): SCHWAB_APP_KEY /
    SCHWAB_APP_SECRET (the app's client id / secret), SCHWAB_ACCOUNT_NUMBER (which account when the login sees
    several), SCHWAB_REDIRECT_URI (the app's callback, default https://127.0.0.1). Tokens: oauth_http.OAuth in
    trading/schwab/live/token/oauth.json (mode 600; access 30 min, refresh 7 days: osa_broker_login --api schwab once
    a week; check_lines warns 2 days ahead). The secret and the tokens are redacted from every log line and error.
  - Orders: the trader's Webull-shaped dicts -> Schwab orders (LIMIT / STOP_LOSS / MARKET -> LIMIT / STOP / MARKET,
    duration DAY; session CORE -> NORMAL, ALL -> SEAMLESS (limit only), NIGHT refused; an OCO exit pair ->
    orderStrategyType OCO with two children). Schwab has no client order id: our id -> Schwab's order ids in
    trading/schwab/live/order_map.json, each order's body in order_specs.json (a replace is a PUT of the whole order
    and makes a new order id). The filled quantity of a chain is summed over the chain.
  - Endpoints per the Schwab Trader API (developer.schwab.com); to be checked on the owner's account at setup.

Refusals PROD raises as BrokerError code CONFIG at construction or for a write raise TradeConfigError here (DEV's
config error, as alpaca.py does), with the same text.
"""

from __future__ import annotations

import math
import time
from pathlib import Path

from ..base import BrokerError
from ..settings import TradeConfigError
from . import oauth_http as http
from .oauth_http import get, py_str, upper

NAME = 'schwab'
TITLE = 'Schwab'
IMPLEMENTED = True
DOCS = 'https://developer.schwab.com/'
CREDENTIAL_ENV = 'SCHWAB_APP_KEY / SCHWAB_APP_SECRET (+ SCHWAB_ACCOUNT_NUMBER, SCHWAB_REDIRECT_URI): osa_keys.sh schwab'

HOST = 'https://api.schwabapi.com'
AUTHORIZE_URL = 'https://api.schwabapi.com/v1/oauth/authorize'
TOKEN_URL = 'https://api.schwabapi.com/v1/oauth/token'
LIVE_WRITE_REFUSED = "Schwab live trading is refused: the account is read-only until the owner's go"
NO_PAPER = "Schwab has no paper account: the Schwab API runs mode live (read-only until the owner's go), not "

API_DEFAULTS = {
    'enabled': True,            # off: no new entries through Schwab (PROD broker_off: "turned off in its API settings")
    'timeout_sec': 15.0,        # one HTTP request
    'retries': 2,               # HTTP 429 / 5xx / network retries of a read (orders are never retried)
    'retry_sec': 2.0,           # the first wait (doubles each retry)
    'cache_sec': 15.0,          # the account reused within a run
    'use_quotes': True,         # Schwab quotes for the fast pass
}
API_LIMITS = {
    'enabled': ('bool', None, None), 'timeout_sec': ('float', 2, 60), 'retries': ('int', 0, 6),
    'retry_sec': ('float', 0.5, 30), 'cache_sec': ('float', 0, 120), 'use_quotes': ('bool', None, None),
}

# Set only by the offline tests (a fake transport): production has no way to turn Schwab writes on
_TEST_WRITES = False


def status_of(o) -> str:
    s = upper(py_str(o['status']) if isinstance(o, dict) and 'status' in o else '')
    if s == 'FILLED':
        return 'FILLED'
    if s == 'REJECTED':
        return 'FAILED'
    if s in ('CANCELED', 'EXPIRED', 'REPLACED'):
        return 'CANCELLED'
    f = http.num(o, 'filledQuantity')
    if f is not None and f > 0:
        return 'PARTIAL_FILLED'
    return 'SUBMITTED'          # WORKING, QUEUED, ACCEPTED, PENDING_*, AWAITING_*, NEW


def qty_of(q) -> str:
    return str(int(math.floor(http.fnum(q, 'quantity'))))


def session_of(o) -> str:
    return py_str(o['support_trading_session']) if 'support_trading_session' in o else 'CORE'


_TYPES = {'LIMIT': 'LIMIT', 'STOP_LOSS': 'STOP', 'MARKET': 'MARKET'}


def single(o: dict) -> dict:
    """One trader order dict -> a Schwab SINGLE order."""
    t = _TYPES.get(py_str(o.get('order_type')))
    if t is None:
        raise BrokerError(f"place: order type {py_str(o.get('order_type'))} is not supported on Schwab", 400, 'BAD_ORDER')
    session = session_of(o)
    if session == 'NIGHT':
        raise BrokerError("place: the overnight session is not traded through the Schwab API", 400, 'SESSION')
    if session == 'ALL' and t != 'LIMIT':
        raise BrokerError("place: outside 9:30-16:00 Schwab takes limit orders only (the trader watches the stop)",
                          400, 'SESSION')
    b = {'orderType': t, 'session': 'SEAMLESS' if session == 'ALL' else 'NORMAL', 'duration': 'DAY',
         'orderStrategyType': 'SINGLE'}
    if t == 'LIMIT':
        b['price'] = o.get('limit_price')
    if t == 'STOP':
        b['stopPrice'] = o.get('stop_price')
    b['orderLegCollection'] = [{'instruction': upper(py_str(o.get('side'))), 'quantity': int(qty_of(o.get('quantity'))),
                                'instrument': {'symbol': upper(py_str(o.get('symbol'))), 'assetType': 'EQUITY'}}]
    return b


def to_schwab(orders, combo=None) -> dict:
    """The request of one order or one OCO exit pair (target LIMIT + STOP_LOSS, both SELL, same size)."""
    if isinstance(orders, list) and len(orders) == 2 and combo:
        target = next((o for o in orders if py_str(o.get('order_type')) == 'LIMIT'), None)
        stop = next((o for o in orders if py_str(o.get('order_type')) == 'STOP_LOSS'), None)
        if target is None or stop is None or py_str(target.get('side')) != 'SELL' or py_str(stop.get('side')) != 'SELL' \
                or qty_of(target.get('quantity')) != qty_of(stop.get('quantity')) \
                or py_str(target.get('symbol')) != py_str(stop.get('symbol')):
            raise BrokerError("place: a Schwab OCO pair is a SELL limit target and a SELL stop of the same size", 400,
                              'BAD_OCO')
        if session_of(target) != 'CORE':
            raise BrokerError("place: Schwab OCO exits trade 9:30-16:00 only", 400, 'SESSION')
        return {'orderStrategyType': 'OCO', 'childOrderStrategies': [single(target), single(stop)]}
    if not isinstance(orders, list) or len(orders) != 1:
        raise BrokerError("place: Schwab takes one order or one OCO pair a call", 400, 'BAD_ORDER')
    return single(orders[0])


def price(p: float) -> str:
    return f"{p:.4f}" if p < 1 else f"{p:.2f}"


def _round6(x: float) -> float:
    """C++ std::round(x * 1e6) / 1e6 (half away from zero)."""
    v = x * 1e6
    return math.copysign(math.floor(abs(v) + 0.5), v) / 1e6


def _id_from_location(r: http.Reply) -> str:
    loc = r.headers.get('location')
    if loc is None:
        return ''
    return loc[loc.rfind('/') + 1:]


class SchwabBroker:
    """Schwab over its Trader API (BrokerAPI in apis/__init__.py), live READ-ONLY."""

    def __init__(self, mode: str, mode_dir, transport, auth: http.OAuth, account_number: str = '',
                 options: dict | None = None, sleep=None):
        if mode != 'live':
            raise TradeConfigError(NO_PAPER + mode)
        self.mode, self.http, self.auth = mode, transport, auth
        self.want_account = account_number or ''
        self.options = {**API_DEFAULTS, **(options or {})}
        self.map = http.OrderMap(Path(mode_dir) / 'order_map.json')
        self.specs_file = str(Path(mode_dir) / 'order_specs.json')
        self.sleep = sleep or (lambda s: time.sleep(s) if s > 0 else None)
        self._hash = self._number = ''
        self._cache: dict = {}
        self.calls = 0
        self.priority = 'cycle'
        self.read_only = True

    # -- the account
    def account_hash(self) -> str:
        if self._hash:
            return self._hash
        data = self._request('account numbers', 'GET', '/trader/v1/accounts/accountNumbers')
        found = [(py_str(get(a, 'accountNumber')), py_str(get(a, 'hashValue'))) for a in data] \
            if isinstance(data, list) else []
        if not found:
            raise BrokerError("Schwab: the login sees no account", None, 'AUTH')
        if self.want_account:
            for number, hv in found:
                if number == self.want_account:
                    self._number, self._hash = number, hv
                    return hv
            raise BrokerError("Schwab: SCHWAB_ACCOUNT_NUMBER is not one of the login's accounts", None, 'CONFIG')
        if len(found) > 1:
            raise BrokerError(f"Schwab: the login sees {len(found)} accounts: set SCHWAB_ACCOUNT_NUMBER", None, 'CONFIG')
        self._number, self._hash = found[0]
        return self._hash

    def account(self) -> dict:
        def fetch():
            a = self._request('account', 'GET', f"/trader/v1/accounts/{self.account_hash()}?fields=positions")
            return a['securitiesAccount'] if isinstance(a, dict) and 'securitiesAccount' in a else {}
        return self._cached('account', fetch)

    def account_id(self) -> str:
        self.account_hash()
        return self._number

    def account_type(self):
        t = upper(py_str(get(self.account(), 'type')))
        return t or None

    def settled_cash(self):
        b = get(self.account(), 'currentBalances')
        v = http.num(b, 'cashAvailableForTrading')
        if v is None:
            v = http.num(b, 'cashBalance')
        return max(0.0, v) if v is not None else None

    def cash_balances(self) -> dict:
        b = get(self.account(), 'currentBalances')
        u, c = http.num(b, 'unsettledCash'), http.num(b, 'cashBalance')
        return {'settled': self.settled_cash(), 'unsettled': u, 'cash_balance': c}

    def positions(self) -> dict:
        out: dict = {}
        p = get(self.account(), 'positions')
        if isinstance(p, list):
            for x in p:
                q = http.num(x, 'longQuantity')
                sym = upper(py_str(get(get(x, 'instrument'), 'symbol')))
                if sym and q is not None and q > 0:
                    out[sym] = out.get(sym, 0.0) + q
        return out

    # -- orders (refused in live until the owner's go)
    def preview(self, orders, combo_id=None) -> dict:
        self._writable('preview')
        to_schwab(orders, combo_id)
        return {'ok': True, 'checked_locally': True}

    def place(self, orders, combo_id=None) -> dict:
        self._writable('place')
        body = to_schwab(orders, combo_id)
        self._cache.pop('account', None)
        r = self._raw('place', 'POST', f"/trader/v1/accounts/{self.account_hash()}/orders", http.dumps(body), False,
                      (200, 201))
        oid = _id_from_location(r)
        if not oid:
            raise BrokerError("place: Schwab returned no order id (Location)")
        if body.get('orderStrategyType') == 'OCO':
            # the children's ids from the parent order: target first, stop second (the request's order)
            parent = self._request('order detail', 'GET', f"/trader/v1/accounts/{self.account_hash()}/orders/{oid}")
            kids = get(parent, 'childOrderStrategies')
            if not isinstance(kids, list) or len(kids) != 2:
                raise BrokerError("place: Schwab returned the OCO order without its two legs")
            tcid = scid = ''
            for o in orders:
                if py_str(o.get('order_type')) == 'LIMIT':
                    tcid = py_str(o.get('client_order_id'))
                else:
                    scid = py_str(o.get('client_order_id'))
            self.map.remember(tcid, py_str(get(kids[0], 'orderId')), False)
            self.map.remember(scid, py_str(get(kids[1], 'orderId')), False)
            self._save_spec(tcid, body['childOrderStrategies'][0])
            self._save_spec(scid, body['childOrderStrategies'][1])
            return {'client_order_id': tcid, 'order_id': oid}
        cid = py_str(orders[0].get('client_order_id'))
        self.map.remember(cid, oid, False)
        self._save_spec(cid, body)
        return {'client_order_id': cid, 'order_id': oid}

    def replace(self, client_order_id: str, quantity=None, limit_price=None, stop_price=None) -> dict:
        self._writable('replace')
        cid = client_order_id
        chain = self.map.ids(cid)
        spec = self._load_specs().get(cid)
        if not chain or not isinstance(spec, dict):
            raise BrokerError(f"replace: no Schwab order for {cid}", 404, 'NOT_FOUND')
        if quantity is not None:
            spec['orderLegCollection'][0]['quantity'] = int(qty_of(quantity))
        if limit_price is not None:
            spec['price'] = price(http.fnum(limit_price, 'limit'))
        if stop_price is not None:
            spec['stopPrice'] = price(http.fnum(stop_price, 'stop'))
        self._cache.pop('account', None)
        r = self._raw('replace', 'PUT', f"/trader/v1/accounts/{self.account_hash()}/orders/{chain[-1]}",
                      http.dumps(spec), False, (200, 201))
        oid = _id_from_location(r)
        if not oid:
            raise BrokerError("replace: Schwab returned no order id (Location)")
        self.map.remember(cid, oid, True)
        self._save_spec(cid, spec)
        return {'client_order_id': cid, 'order_id': oid}

    def cancel(self, client_order_id: str) -> dict:
        self._writable('cancel')
        chain = self.map.ids(client_order_id)
        if not chain:
            raise BrokerError(f"cancel: no Schwab order for {client_order_id}", 404, 'NOT_FOUND')
        self._cache.pop('account', None)
        self._raw('cancel', 'DELETE', f"/trader/v1/accounts/{self.account_hash()}/orders/{chain[-1]}", '', False,
                  (200, 204))
        return {'client_order_id': client_order_id}

    def order(self, client_order_id: str) -> dict:
        chain = self.map.ids(client_order_id)
        if not chain:
            return {}
        filled = value = 0.0
        last: dict = {}
        for oid in chain:
            o = self._request('order detail', 'GET', f"/trader/v1/accounts/{self.account_hash()}/orders/{oid}")
            if not isinstance(o, dict):
                o = {}
            acts = get(o, 'orderActivityCollection')
            for a in acts if isinstance(acts, list) else []:
                legs = get(a, 'executionLegs')
                for g in legs if isinstance(legs, list) else []:
                    q, p = http.num(g, 'quantity'), http.num(g, 'price')
                    if q is not None and p is not None:
                        filled += q
                        value += q * p
            last = o
        return {'status': status_of(last), 'filled_qty': filled,
                'filled_price': _round6(value / filled) if filled else None, 'order_id': py_str(get(last, 'orderId'))}

    # -- quotes, check lines, the extras
    def quote_details(self, symbols) -> dict:
        s = sorted({upper(py_str(x).strip()) for x in (symbols or [])} - {''})
        out: dict = {}
        if not s or not self.options['use_quotes']:
            return out
        try:
            d = self._request('quotes', 'GET', '/marketdata/v1/quotes?symbols=' + http.urlq(','.join(s)))
        except BrokerError:
            return out
        if not isinstance(d, dict):
            return out
        for key, v in d.items():
            q = get(v, 'quote')
            p, t = http.num(q, 'lastPrice'), http.num(q, 'tradeTime')
            if p is not None and p > 0:
                out[upper(key)] = {'price': p, 'time': t / 1000.0 if t is not None else None}
        return out

    def quotes(self, symbols) -> dict:
        return {k: v['price'] for k, v in self.quote_details(symbols).items()}

    def check_lines(self, mode: str | None = None) -> list:
        b = get(self.account(), 'currentBalances')
        kv = ', '.join(f"{k}={py_str(b[k])}" for k in ('cashAvailableForTrading', 'cashBalance', 'unsettledCash',
                                                         'buyingPower') if isinstance(b, dict) and k in b)
        left = self.auth.refresh_days_left()
        lines = [f"  broker API schwab: account type {py_str(self.account_type())} ({kv})",
                 f"  host {HOST} (live), read-only"]
        if left >= 0:
            lines.append(f"  login: {left:.1f} days left on the refresh token"
                         + (" - run osa_broker_login --api schwab" if left < 2 else ''))
        return lines

    def invalidate_cache(self) -> None:
        self._cache.clear()

    # -- HTTP
    def _writable(self, what: str) -> None:
        if not _TEST_WRITES:
            raise TradeConfigError(f"{what} refused: {LIVE_WRITE_REFUSED}")

    def _raw(self, what: str, method: str, path: str, body: str, read: bool, ok) -> http.Reply:
        retries = int(self.options['retries']) if read else 0
        refreshed = False
        attempt = 0
        while True:
            self.calls += 1
            h = ['Authorization: Bearer ' + self.auth.access_token(), 'Accept: application/json']
            if body:
                h.append('Content-Type: application/json')
            r = self.http(method, HOST + path, h, body)
            if r.status == 0:
                if attempt < retries:
                    self._wait(attempt, -1)
                    attempt += 1
                    continue
                raise BrokerError(http.redact(f"{what}: {r.error}", self.auth.secrets()))
            if r.status in ok:
                return r
            if r.status == 401 and not refreshed:
                refreshed = True
                self.auth.expire()          # a 401: refresh the access token once, then retry
                continue
            msg = py_str(r.body['message'] if 'message' in r.body else get(r.body, 'error')) \
                if isinstance(r.body, dict) else ''
            err = BrokerError(http.redact(f"{what}: HTTP {r.status} {msg}".strip(), self.auth.secrets()), r.status)
            if r.retry_after() >= 0:
                err.retry_after = r.retry_after()
            if (r.status == 429 or r.status >= 500) and attempt < retries:
                self._wait(attempt, r.retry_after())
                attempt += 1
                continue
            raise err

    def _request(self, what: str, method: str, path: str):
        return self._raw(what, method, path, '', True, (200,)).body

    def _wait(self, attempt: int, ra: float) -> None:
        self.sleep(min(ra if ra > 0 else self.options['retry_sec'] * 2.0 ** attempt, 60.0))

    def _cached(self, name: str, fetch):
        now = time.monotonic()
        hit = self._cache.get(name)
        if hit and now - hit[0] < self.options['cache_sec']:
            return hit[1]
        v = fetch()
        self._cache[name] = (now, v)
        return v

    def _load_specs(self) -> dict:
        return http.read_json_object(self.specs_file)

    def _save_spec(self, cid: str, spec) -> None:
        d = self._load_specs()
        d[cid] = spec
        http.write_json_quiet(self.specs_file, d)


def oauth_config(env=None) -> http.OAuthConfig:
    redirect = http.env('SCHWAB_REDIRECT_URI', env)
    return http.OAuthConfig(api='schwab', title='Schwab', token_url=TOKEN_URL, authorize_url=AUTHORIZE_URL,
                            client_id=http.key('SCHWAB_APP_KEY', env), client_secret=http.key('SCHWAB_APP_SECRET', env),
                            redirect_uri=redirect or 'https://127.0.0.1', basic_auth=True, refresh_life_sec=7 * 86400.0)


def token_file(mode_dir) -> Path:
    return Path(mode_dir) / 'token' / 'oauth.json'


def make_broker(mode: str, paths, env=None, read_only: bool = False, transport=None) -> SchwabBroker:
    """The Schwab live broker, read-only whatever read_only says (paper / dry_run raise TradeConfigError)."""
    from . import load_settings
    if mode != 'live':
        raise TradeConfigError(NO_PAPER + mode)
    c = oauth_config(env)
    if not c.client_id or not c.client_secret:
        raise TradeConfigError("set SCHWAB_APP_KEY and SCHWAB_APP_SECRET in the environment or OSA's key store "
                               "(osa_keys.sh schwab loads "
                               "them from the secrets database)")
    options = load_settings(NAME, paths)
    t = transport or http.urllib_transport(options['timeout_sec'])
    mode_dir = Path(paths.root) / NAME / mode
    auth = http.OAuth(c, token_file(mode_dir), t)
    http.install_token_redaction(auth)
    return SchwabBroker(mode, mode_dir, t, auth, http.env('SCHWAB_ACCOUNT_NUMBER', env), options)
