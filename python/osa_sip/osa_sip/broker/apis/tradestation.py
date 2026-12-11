# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The TradeStation API of the SIP trader: TradeStation's API v3 (REST, OAuth 2), ported from PROD's
cpp/osa_trader/broker_tradestation.h with the same endpoints, token file, refusals, settings keys and errors.

  - paper = TradeStation's simulator (https://sim-api.tradestation.com, orders allowed); live =
    https://api.tradestation.com READ-ONLY until the owner's go (place / replace / cancel / preview refuse).
  - Keys from the environment only (secrets group tradestation, record tradestation/app: osa_keys.sh tradestation):
    TRADESTATION_CLIENT_ID / TRADESTATION_CLIENT_SECRET, TRADESTATION_REDIRECT_URI (the app's callback, default
    http://localhost); the account: TRADESTATION_PAPER_ACCOUNT_ID / TRADESTATION_LIVE_ACCOUNT_ID, or the login's only
    equities account. Tokens: oauth_http.OAuth in trading/tradestation/<mode>/token/oauth.json (mode 600; access
    20 min; the refresh token keeps working: one osa_broker_login). The secret and the tokens are redacted from every
    log line and error.
  - Orders: LIMIT / STOP_LOSS / MARKET -> Limit / StopMarket / Market, TimeInForce DAY; session ALL -> DYP (day +
    pre / post market, limit only), NIGHT refused; an OCO exit pair -> an order group of type OCO. TradeStation
    keeps an order's id through a replace; our id -> its ids in trading/tradestation/<mode>/order_map.json.
  - Endpoints per api.tradestation.com/docs; to be checked on the owner's account at setup.

Refusals PROD raises as BrokerError code CONFIG at construction or for a write raise TradeConfigError here (DEV's
config error, as alpaca.py does), with the same text.
"""

from __future__ import annotations

import calendar
import datetime
import math
import time
from pathlib import Path

from ..base import BrokerError
from ..settings import TradeConfigError
from . import oauth_http as http
from .oauth_http import get, lower, py_str, upper
from .schwab import _round6, price

NAME = 'tradestation'
TITLE = 'TradeStation'
IMPLEMENTED = True
DOCS = 'https://api.tradestation.com/docs/'
CREDENTIAL_ENV = ('TRADESTATION_CLIENT_ID / TRADESTATION_CLIENT_SECRET (+ TRADESTATION_<MODE>_ACCOUNT_ID, '
                  'TRADESTATION_REDIRECT_URI): osa_keys.sh tradestation')

SIM_HOST = 'https://sim-api.tradestation.com'
LIVE_HOST = 'https://api.tradestation.com'
AUTHORIZE_URL = 'https://signin.tradestation.com/authorize'
TOKEN_URL = 'https://signin.tradestation.com/oauth/token'
LIVE_WRITE_REFUSED = "TradeStation live trading is refused: the live account is read-only until the owner's go"

API_DEFAULTS = {
    'enabled': True,            # off: no new entries through TradeStation (exits and the flatten still run)
    'timeout_sec': 15.0,        # one HTTP request
    'retries': 2,               # HTTP 429 / 5xx / network retries of a read (orders are never retried)
    'retry_sec': 2.0,           # the first wait (doubles each retry)
    'cache_sec': 15.0,          # balances and positions reused within a run
    'use_quotes': True,         # TradeStation quotes for the fast pass
}
API_LIMITS = {
    'enabled': ('bool', None, None), 'timeout_sec': ('float', 2, 60), 'retries': ('int', 0, 6),
    'retry_sec': ('float', 0.5, 30), 'cache_sec': ('float', 0, 120), 'use_quotes': ('bool', None, None),
}


def status_of(o) -> str:
    s = upper(py_str(get(o, 'Status')))
    if s == 'FLL':
        return 'FILLED'
    if s == 'FPR':
        return 'PARTIAL_FILLED'
    if s == 'REJ':
        return 'FAILED'
    if s in ('CAN', 'EXP', 'OUT', 'BRO', 'TSC', 'SCN'):
        return 'CANCELLED'
    return 'SUBMITTED'          # ACK, DON, OPN, UCN (cancel sent), UCH, RSN, ...


def qty_of(q) -> str:
    return str(int(math.floor(http.fnum(q, 'quantity'))))


def session_of(o) -> str:
    return py_str(o['support_trading_session']) if 'support_trading_session' in o else 'CORE'


_TYPES = {'LIMIT': 'Limit', 'STOP_LOSS': 'StopMarket', 'MARKET': 'Market'}


def single(o: dict, account: str) -> dict:
    t = _TYPES.get(py_str(o.get('order_type')))
    if t is None:
        raise BrokerError(f"place: order type {py_str(o.get('order_type'))} is not supported on TradeStation", 400,
                          'BAD_ORDER')
    session = session_of(o)
    if session == 'NIGHT':
        raise BrokerError("place: the overnight session is not traded on TradeStation", 400, 'SESSION')
    if session == 'ALL' and t != 'Limit':
        raise BrokerError("place: outside 9:30-16:00 TradeStation takes limit orders only (the trader watches the "
                          "stop)", 400, 'SESSION')
    b = {'AccountID': account, 'Symbol': upper(py_str(o.get('symbol'))), 'Quantity': qty_of(o.get('quantity')),
         'OrderType': t, 'TradeAction': upper(py_str(o.get('side'))),
         'TimeInForce': {'Duration': 'DYP' if session == 'ALL' else 'DAY'}, 'Route': 'Intelligent'}
    if t == 'Limit':
        b['LimitPrice'] = o.get('limit_price')
    if t == 'StopMarket':
        b['StopPrice'] = o.get('stop_price')
    return b


def to_tradestation(orders, combo, account: str):
    """(path, body): one order (/orderexecution/orders) or an OCO exit pair (/orderexecution/ordergroups)."""
    if isinstance(orders, list) and len(orders) == 2 and combo:
        target = next((o for o in orders if py_str(o.get('order_type')) == 'LIMIT'), None)
        stop = next((o for o in orders if py_str(o.get('order_type')) == 'STOP_LOSS'), None)
        if target is None or stop is None or py_str(target.get('side')) != 'SELL' or py_str(stop.get('side')) != 'SELL' \
                or qty_of(target.get('quantity')) != qty_of(stop.get('quantity')) \
                or py_str(target.get('symbol')) != py_str(stop.get('symbol')):
            raise BrokerError("place: a TradeStation OCO pair is a SELL limit target and a SELL stop of the same size",
                              400, 'BAD_OCO')
        if session_of(target) != 'CORE':
            raise BrokerError("place: TradeStation OCO exits trade 9:30-16:00 only", 400, 'SESSION')
        return '/v3/orderexecution/ordergroups', {'Type': 'OCO', 'Orders': [single(target, account),
                                                                             single(stop, account)]}
    if not isinstance(orders, list) or len(orders) != 1:
        raise BrokerError("place: TradeStation takes one order or one OCO pair a call", 400, 'BAD_ORDER')
    return '/v3/orderexecution/orders', single(orders[0], account)


def _trade_time(t: str):
    """strptime('%Y-%m-%dT%H:%M:%S') of the text's start, as UTC seconds, else None."""
    if not t:
        return None
    try:
        return float(calendar.timegm(datetime.datetime.strptime(t[:19], '%Y-%m-%dT%H:%M:%S').timetuple()))
    except ValueError:
        return None


class TradeStationBroker:
    """TradeStation over its API v3 (BrokerAPI in apis/__init__.py): the simulator for paper, live READ-ONLY."""

    def __init__(self, mode: str, mode_dir, transport, auth: http.OAuth, account: str = '', read_only: bool = False,
                 options: dict | None = None, sleep=None):
        self.mode = mode
        self.read_only = bool(read_only or mode == 'live')
        self.http, self.auth, self.want = transport, auth, account or ''
        self.options = {**API_DEFAULTS, **(options or {})}
        self.map = http.OrderMap(Path(mode_dir) / 'order_map.json')
        self.sleep = sleep or (lambda s: time.sleep(s) if s > 0 else None)
        if mode == 'paper':
            self.host = SIM_HOST
        elif mode == 'live':
            self.host = LIVE_HOST
        else:
            raise TradeConfigError(f"TradeStation runs paper (its simulator) or live (read-only), not {mode}")
        self._acct = self._type = ''
        self._cache: dict = {}
        self.calls = 0
        self.priority = 'cycle'

    # -- the account
    def account(self) -> str:
        if self._acct:
            return self._acct
        d = self._request('accounts', 'GET', '/v3/brokerage/accounts')
        eq = []                 # equities accounts: id, type
        lst = get(d, 'Accounts')
        for a in lst if isinstance(lst, list) else []:
            t = py_str(get(a, 'AccountType'))
            if t in ('Cash', 'Margin', 'DVP'):
                eq.append((py_str(get(a, 'AccountID')), t))
        if self.want:
            for aid, t in eq:
                if aid == self.want:
                    self._acct, self._type = aid, t
                    return aid
            raise BrokerError("TradeStation: the account id set in the environment is not one of the login's equities "
                              "accounts", None, 'CONFIG')
        if not eq:
            raise BrokerError("TradeStation: the login sees no equities account", None, 'AUTH')
        if len(eq) > 1:
            raise BrokerError("TradeStation: the login sees several equities accounts: set TRADESTATION_"
                              f"{upper(self.mode)}_ACCOUNT_ID", None, 'CONFIG')
        self._acct, self._type = eq[0]
        return self._acct

    def balances(self) -> dict:
        def fetch():
            d = self._request('balances', 'GET', f"/v3/brokerage/accounts/{self.account()}/balances")
            b = get(d, 'Balances')
            return b[0] if isinstance(b, list) and b else {}
        return self._cached('balances', fetch)

    def account_id(self) -> str:
        return self.account()

    def account_type(self):
        self.account()
        return upper(self._type) if self._type else None

    def settled_cash(self):
        b = self.balances()
        cash, bp = http.num(b, 'CashBalance'), http.num(b, 'BuyingPower')
        if cash is None:
            return None
        return max(0.0, min(cash, bp) if bp is not None else cash)

    def cash_balances(self) -> dict:
        b = self.balances()
        cash = http.num(b, 'CashBalance')
        uns = http.num(get(b, 'BalanceDetail'), 'UnsettledFunds')
        return {'settled': self.settled_cash(), 'unsettled': uns, 'cash_balance': cash}

    def positions(self) -> dict:
        def fetch():
            out: dict = {}
            d = self._request('positions', 'GET', f"/v3/brokerage/accounts/{self.account()}/positions")
            p = get(d, 'Positions')
            for x in p if isinstance(p, list) else []:
                q = http.num(x, 'Quantity')
                sym = upper(py_str(get(x, 'Symbol')))
                if not sym or q is None or q <= 0 or lower(py_str(get(x, 'LongShort'))) == 'short':
                    continue
                out[sym] = out.get(sym, 0.0) + q
            return out
        return self._cached('positions', fetch)

    # -- orders
    def preview(self, orders, combo_id=None) -> dict:
        self._writable('preview')
        to_tradestation(orders, combo_id, 'X')
        return {'ok': True, 'checked_locally': True}

    def place(self, orders, combo_id=None) -> dict:
        self._writable('place')
        path, body = to_tradestation(orders, combo_id, self.account())
        self._cache.pop('balances', None)
        res = self._raw('place', 'POST', path, http.dumps(body), False, (200, 201)).body
        placed = get(res, 'Orders')
        errors = get(res, 'Errors')
        if isinstance(errors, list) and errors:
            raise BrokerError("place: TradeStation refused: " + py_str(get(errors[0], 'Message')), 400, 'REJECT')
        if not isinstance(placed, list) or len(placed) != (2 if 'ordergroups' in path else 1):
            raise BrokerError("place: TradeStation returned no order id")
        if len(placed) == 2:
            tcid = scid = ''
            for o in orders:
                if py_str(o.get('order_type')) == 'LIMIT':
                    tcid = py_str(o.get('client_order_id'))
                else:
                    scid = py_str(o.get('client_order_id'))
            self.map.remember(tcid, py_str(get(placed[0], 'OrderID')), False)
            self.map.remember(scid, py_str(get(placed[1], 'OrderID')), False)
            first = tcid
        else:
            first = py_str(orders[0].get('client_order_id'))
            self.map.remember(first, py_str(get(placed[0], 'OrderID')), False)
        return {'client_order_id': first, 'order_id': get(placed[0], 'OrderID')}

    def replace(self, client_order_id: str, quantity=None, limit_price=None, stop_price=None) -> dict:
        self._writable('replace')
        cid = client_order_id
        chain = self.map.ids(cid)
        if not chain:
            raise BrokerError(f"replace: no TradeStation order for {cid}", 404, 'NOT_FOUND')
        body: dict = {}
        if quantity is not None:
            body['Quantity'] = qty_of(quantity)
        if limit_price is not None:
            body['LimitPrice'] = price(http.fnum(limit_price, 'limit'))
        if stop_price is not None:
            body['StopPrice'] = price(http.fnum(stop_price, 'stop'))
        self._cache.pop('balances', None)
        res = self._raw('replace', 'PUT', f"/v3/orderexecution/orders/{chain[-1]}", http.dumps(body), False,
                        (200,)).body
        oid = py_str(get(res, 'OrderID'))
        if oid and oid != chain[-1]:
            self.map.remember(cid, oid, True)
        return {'client_order_id': cid, 'order_id': oid or chain[-1]}

    def cancel(self, client_order_id: str) -> dict:
        self._writable('cancel')
        chain = self.map.ids(client_order_id)
        if not chain:
            raise BrokerError(f"cancel: no TradeStation order for {client_order_id}", 404, 'NOT_FOUND')
        self._cache.pop('balances', None)
        self._raw('cancel', 'DELETE', f"/v3/orderexecution/orders/{chain[-1]}", '', False, (200,))
        return {'client_order_id': client_order_id}

    def order(self, client_order_id: str) -> dict:
        chain = self.map.ids(client_order_id)
        if not chain:
            return {}
        filled = value = 0.0
        last: dict = {}
        for oid in chain:
            d = self._request('order detail', 'GET', f"/v3/brokerage/accounts/{self.account()}/orders/{oid}")
            lst = get(d, 'Orders')
            o = lst[0] if isinstance(lst, list) and lst else {}
            legs = get(o, 'Legs')
            for g in legs if isinstance(legs, list) else []:
                q, p = http.num(g, 'ExecQuantity'), http.num(g, 'ExecutionPrice')
                if q is not None and q > 0:
                    filled += q
                    value += q * (p if p is not None else 0)
            last = o
        return {'status': status_of(last), 'filled_qty': filled,
                'filled_price': _round6(value / filled) if filled else None, 'order_id': py_str(get(last, 'OrderID'))}

    # -- quotes, check lines, the extras
    def quote_details(self, symbols) -> dict:
        s = sorted({upper(py_str(x).strip()) for x in (symbols or [])} - {''})
        out: dict = {}
        if not s or not self.options['use_quotes']:
            return out
        try:
            d = self._request('quotes', 'GET', '/v3/marketdata/quotes/' + http.urlq(','.join(s)))
        except BrokerError:
            return out
        q = get(d, 'Quotes')
        if not isinstance(q, list):
            return out
        for x in q:
            p = http.num(x, 'Last')
            if p is None or p <= 0:
                continue
            out[upper(py_str(get(x, 'Symbol')))] = {'price': p, 'time': _trade_time(py_str(get(x, 'TradeTime')))}
        return out

    def quotes(self, symbols) -> dict:
        return {k: v['price'] for k, v in self.quote_details(symbols).items()}

    def check_lines(self, mode: str | None = None) -> list:
        b = self.balances()
        kv = ', '.join(f"{k}={py_str(b[k])}" for k in ('CashBalance', 'BuyingPower', 'Equity')
                       if isinstance(b, dict) and k in b)
        return [f"  broker API tradestation: account type {py_str(self.account_type())} ({kv})",
                f"  host {self.host} ({'simulator' if self.mode == 'paper' else self.mode}), "
                f"{'read-only' if self.read_only else 'trading enabled'}"]

    def invalidate_cache(self) -> None:
        self._cache.clear()

    # -- HTTP
    def _writable(self, what: str) -> None:
        if self.mode == 'live':
            raise TradeConfigError(f"{what} refused: {LIVE_WRITE_REFUSED}")
        if self.read_only:
            raise TradeConfigError(f"{what} refused: the {self.mode} broker is read-only")

    def _raw(self, what: str, method: str, path: str, body: str, read: bool, ok) -> http.Reply:
        retries = int(self.options['retries']) if read else 0
        refreshed = False
        attempt = 0
        while True:
            self.calls += 1
            h = ['Authorization: Bearer ' + self.auth.access_token(), 'Accept: application/json']
            if body:
                h.append('Content-Type: application/json')
            r = self.http(method, self.host + path, h, body)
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
                self.auth.expire()
                continue
            msg = py_str(r.body['Message'] if 'Message' in r.body else get(r.body, 'Error')) \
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


def oauth_config(env=None) -> http.OAuthConfig:
    redirect = http.env('TRADESTATION_REDIRECT_URI', env)
    return http.OAuthConfig(api='tradestation', title='TradeStation', token_url=TOKEN_URL, authorize_url=AUTHORIZE_URL,
                            client_id=http.key('TRADESTATION_CLIENT_ID', env),
                            client_secret=http.key('TRADESTATION_CLIENT_SECRET', env),
                            redirect_uri=redirect or 'http://localhost',
                            scope='openid offline_access profile MarketData ReadAccount Trade',
                            extra_query='audience=' + http.urlq('https://api.tradestation.com'), basic_auth=False)


def token_file(mode_dir) -> Path:
    return Path(mode_dir) / 'token' / 'oauth.json'


def make_broker(mode: str, paths, env=None, read_only: bool = False, transport=None) -> TradeStationBroker:
    """The TradeStation broker: paper = the simulator, live read-only (anything else raises TradeConfigError)."""
    from . import load_settings
    c = oauth_config(env)
    if not c.client_id or not c.client_secret:
        raise TradeConfigError("set TRADESTATION_CLIENT_ID and TRADESTATION_CLIENT_SECRET in the environment or "
                               "OSA's key store "
                               "(osa_keys.sh tradestation loads them from the secrets database)")
    options = load_settings(NAME, paths)
    t = transport or http.urllib_transport(options['timeout_sec'])
    mode_dir = Path(paths.root) / NAME / mode
    auth = http.OAuth(c, token_file(mode_dir), t)
    http.install_token_redaction(auth)
    return TradeStationBroker(mode, mode_dir, t, auth, http.env(f"TRADESTATION_{upper(mode)}_ACCOUNT_ID", env),
                              read_only, options)
