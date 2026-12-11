# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The OAuth brokers of the SIP trader (osa_sip/broker/apis/oauth_http.py, schwab.py, tradestation.py, the login tool
osa_sip/broker/broker_login.py and automate/osa_broker_login.sh), offline: python3 -m unittest tests.test_broker_oauth
(python/osa_sip). A fake transport and a fake HTTP server on 127.0.0.1 only: never a broker, never a real key.

The parity test replays PROD's cpp/osa_trader/broker_oauth_test.cpp cases (tests/data/broker_oauth/prod_requests.json,
made by prod_requests_dump.cpp on PROD's C++ brokers) and checks every request (method, URL, headers, body), the
token files, the order map and the results / error texts byte for byte.
"""

from __future__ import annotations

from http import server as hs
import io
import json
import logging
import os
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from osa_sip.broker import broker_login  # noqa: E402
from osa_sip.broker.apis import oauth_http as http  # noqa: E402
from osa_sip.broker.apis import schwab, tradestation  # noqa: E402
from osa_sip.broker.base import BrokerError  # noqa: E402
from osa_sip.broker.settings import TradeConfigError, TradePaths  # noqa: E402

FIXTURE = HERE / 'data' / 'broker_oauth' / 'prod_requests.json'
REPO = HERE.parents[2]


class Fake:
    """The transport: answers queued per 'METHOD url-without-query', every request kept as PROD's fake keeps it."""

    def __init__(self):
        self.sent = []
        self.answers = {}

    def __call__(self, method, url, headers, body):
        self.sent.append({'method': method, 'url': url, 'headers': list(headers), 'body': body})
        key = f"{method} {url.split('?', 1)[0]}"
        queue = self.answers.get(key)
        if not queue:
            return http.Reply(status=404, body={'message': f"no fake for {key}"})
        return queue.pop(0)

    def on(self, key, status, body, headers=None):
        self.answers.setdefault(key, []).append(http.Reply(status=status, body=body, headers=dict(headers or {})))

    def sent_header(self, i, h):
        return h in self.sent[i]['headers']


def order(cid, typ, side, qty, limit=None, stop=None, session='CORE'):
    o = {'client_order_id': cid, 'symbol': 'abc', 'order_type': typ, 'side': side, 'quantity': qty,
         'support_trading_session': session}
    if limit is not None:
        o['limit_price'] = limit
    if stop is not None:
        o['stop_price'] = stop
    return o


def throws(f):
    try:
        f()
    except Exception as error:      # noqa: BLE001
        return str(error)
    return ''


def slurp(path):
    try:
        return Path(path).read_text()
    except OSError:
        return ''


def run_prod_cases(d: str):
    """PROD's broker_oauth_test.cpp cases (as prod_requests_dump.cpp runs them) on the Python port."""
    clock_now = [1800000000.0]
    clock = lambda: clock_now[0]          # noqa: E731
    nosleep = lambda s: None              # noqa: E731
    V = {}
    store = http.MemoryTokenStore()       # the tokens are in the encrypted key store (C++ session_tokens::memory_store)

    sc = schwab.oauth_config({})
    sc.client_id, sc.client_secret, sc.redirect_uri = 'APPKEY123', 'APPSECRET456', 'https://127.0.0.1'
    f = Fake()
    auth = http.OAuth(sc, f"{d}/schwab/live/token/oauth.json", f, clock, store)
    V['no_token'] = throws(auth.access_token)
    V['login_url'] = auth.login_url('st8')
    f.on('POST ' + schwab.TOKEN_URL, 200, {'access_token': 'ACC1TOKEN', 'refresh_token': 'REF1TOKEN', 'expires_in': 1800})
    auth.login_with('https://127.0.0.1/?code=C0DE%40x&session=s&state=st8')
    V['token_after_login'] = store.values.get(auth.record, '')
    V['fresh_access'] = auth.access_token()
    V['refresh_days'] = auth.refresh_days_left()
    clock_now[0] += 1700
    f.on('POST ' + schwab.TOKEN_URL, 200, {'access_token': 'ACC2TOKEN', 'refresh_token': 'REF1TOKEN', 'expires_in': 1800})
    V['refreshed_access'] = auth.access_token()
    V['token_after_refresh'] = store.values.get(auth.record, '')
    clock_now[0] += 8 * 86400
    V['refresh_expired'] = throws(auth.access_token)

    clock_now[0] = 1800000000.0
    g = Fake()
    sa = http.OAuth(sc, f"{d}/s2/token/oauth.json", g, clock, store)
    g.on('POST ' + schwab.TOKEN_URL, 200, {'access_token': 'SACC', 'refresh_token': 'SREF', 'expires_in': 1800})
    sa.login_with('SCODE')
    V['schwab_paper'] = throws(lambda: schwab.SchwabBroker('paper', f"{d}/s2", g, sa))
    sb = schwab.SchwabBroker('live', f"{d}/s2", g, sa, '', None, nosleep)
    base = schwab.HOST + '/trader/v1/accounts'
    g.on(f"GET {base}/accountNumbers", 200, [{'accountNumber': '12345678', 'hashValue': 'HASHX'}])
    g.on(f"GET {base}/HASHX", 200, {'securitiesAccount': {
        'type': 'CASH', 'currentBalances': {'cashAvailableForTrading': 900.5, 'cashBalance': 1000.0, 'unsettledCash': 99.5},
        'positions': [{'longQuantity': 10, 'instrument': {'symbol': 'abc'}},
                      {'longQuantity': 0, 'shortQuantity': 5, 'instrument': {'symbol': 'XYZ'}}]}})
    V['schwab_type'] = sb.account_type()
    V['schwab_settled'] = sb.settled_cash()
    V['schwab_cash'] = sb.cash_balances()
    V['schwab_positions'] = sb.positions()
    V['schwab_account_id'] = sb.account_id()
    V['schwab_check_lines'] = sb.check_lines()
    V['schwab_live_place'] = throws(lambda: sb.place([order('e1', 'LIMIT', 'BUY', '100', '2.50')], None))
    V['schwab_live_preview'] = throws(lambda: sb.preview([order('e1', 'LIMIT', 'BUY', '100', '2.50')], None))
    V['to_schwab_all'] = http.dumps(schwab.to_schwab([order('e1', 'LIMIT', 'BUY', '100', '2.50', None, 'ALL')], None))
    V['to_schwab_oco'] = http.dumps(schwab.to_schwab([order('t1', 'LIMIT', 'SELL', '50', '3.10'),
                                                      order('s1', 'STOP_LOSS', 'SELL', '50', None, '2.40')], 'c1'))
    V['to_schwab_night'] = throws(lambda: schwab.to_schwab([order('e1', 'LIMIT', 'BUY', '100', '2.50', None, 'NIGHT')]))
    V['to_schwab_stop_all'] = throws(lambda: schwab.to_schwab([order('e1', 'STOP_LOSS', 'SELL', '100', None, '2.40',
                                                                     'ALL')]))
    V['to_schwab_bad_oco'] = throws(lambda: schwab.to_schwab([order('t1', 'LIMIT', 'SELL', '50', '3.10'),
                                                              order('s1', 'STOP_LOSS', 'SELL', '40', None, '2.40')], 'c1'))
    schwab._TEST_WRITES = True
    try:
        g.on(f"POST {base}/HASHX/orders", 201, None, {'location': f"{base}/HASHX/orders/1001"})
        V['schwab_place'] = sb.place([order('e1', 'LIMIT', 'BUY', '100', '2.50')], None)
        g.on(f"PUT {base}/HASHX/orders/1001", 201, None, {'location': f"{base}/HASHX/orders/1002"})
        V['schwab_replace'] = sb.replace('e1', None, 2.555, None)
        g.on(f"GET {base}/HASHX/orders/1001", 200, {'orderId': 1001, 'status': 'REPLACED', 'orderActivityCollection': [
            {'executionLegs': [{'quantity': 40, 'price': 2.5}]}]})
        g.on(f"GET {base}/HASHX/orders/1002", 200, {'orderId': 1002, 'status': 'WORKING', 'filledQuantity': 20,
                                                    'orderActivityCollection': [{'executionLegs': [
                                                        {'quantity': 20, 'price': 2.56}]}]})
        V['schwab_order'] = sb.order('e1')
        g.on(f"DELETE {base}/HASHX/orders/1002", 200, None)
        V['schwab_cancel'] = sb.cancel('e1')
        g.on(f"POST {base}/HASHX/orders", 201, None, {'location': f"{base}/HASHX/orders/2000"})
        g.on(f"GET {base}/HASHX/orders/2000", 200, {'orderId': 2000, 'childOrderStrategies': [{'orderId': 2001},
                                                                                             {'orderId': 2002}]})
        V['schwab_oco_place'] = sb.place([order('t1', 'LIMIT', 'SELL', '50', '3.10'),
                                          order('s1', 'STOP_LOSS', 'SELL', '50', None, '2.40')], 'c1')
        g.on(f"GET {base}/HASHX/orders/2002", 200, {'orderId': 2002, 'status': 'WORKING'})
        V['schwab_oco_stop'] = sb.order('s1')
        g.on(f"GET {base}/HASHX/orders/2002", 401, {'message': 'expired'})
        g.on('POST ' + schwab.TOKEN_URL, 200, {'access_token': 'SACC2', 'refresh_token': 'SREF', 'expires_in': 1800})
        g.on(f"GET {base}/HASHX/orders/2002", 200, {'orderId': 2002, 'status': 'FILLED', 'orderActivityCollection': [
            {'executionLegs': [{'quantity': 50, 'price': 2.4}]}]})
        V['schwab_after_401'] = sb.order('s1')
        g.on(f"POST {base}/HASHX/orders", 400, {'message': 'bad SACC2 token'})
        V['schwab_redacted'] = throws(lambda: sb.place([order('q', 'LIMIT', 'BUY', '1', '1.00')], None))
    finally:
        schwab._TEST_WRITES = False
    V['schwab_order_map'] = slurp(f"{d}/s2/order_map.json")
    V['schwab_order_specs'] = slurp(f"{d}/s2/order_specs.json")
    V['schwab_token'] = store.values.get(sa.record, '')

    tc = tradestation.oauth_config({})
    tc.client_id, tc.client_secret = 'TSID', 'TSSECRET'
    h = Fake()
    ta = http.OAuth(tc, f"{d}/ts/token/oauth.json", h, clock, store)
    h.on('POST ' + tradestation.TOKEN_URL, 200, {'access_token': 'TACC', 'refresh_token': 'TREF', 'expires_in': 1200})
    ta.login_with('http://localhost/?code=TCODE')
    V['ts_login_url'] = ta.login_url('s')
    V['ts_token'] = store.values.get(ta.record, '')
    tb = tradestation.TradeStationBroker('paper', f"{d}/ts", h, ta, '', False, None, nosleep)
    V['ts_host'] = tb.host
    ts = tradestation.SIM_HOST + '/v3'
    h.on(f"GET {ts}/brokerage/accounts", 200, {'Accounts': [{'AccountID': 'SIM111F', 'AccountType': 'Futures'},
                                                           {'AccountID': 'SIM111M', 'AccountType': 'Cash'}]})
    h.on(f"GET {ts}/brokerage/accounts/SIM111M/balances", 200, {'Balances': [{
        'CashBalance': '5000', 'BuyingPower': '4000', 'Equity': '5100', 'BalanceDetail': {'UnsettledFunds': '1000'}}]})
    V['ts_account_id'] = tb.account_id()
    V['ts_type'] = tb.account_type()
    V['ts_settled'] = tb.settled_cash()
    V['ts_cash'] = tb.cash_balances()
    V['ts_check_lines'] = tb.check_lines()
    h.on(f"GET {ts}/brokerage/accounts/SIM111M/positions", 200, {'Positions': [
        {'Symbol': 'abc', 'Quantity': '30', 'LongShort': 'Long'}, {'Symbol': 'XYZ', 'Quantity': '5', 'LongShort': 'Short'}]})
    V['ts_positions'] = tb.positions()
    h.on(f"GET {ts}/marketdata/quotes/ABC%2CXYZ", 200, {'Quotes': [
        {'Symbol': 'ABC', 'Last': '2.61', 'TradeTime': '2026-11-20T15:59:58Z'}, {'Symbol': 'XYZ', 'Last': '0'}]})
    V['ts_quotes'] = tb.quote_details(['xyz', ' abc', ''])
    h.on(f"POST {ts}/orderexecution/orders", 200, {'Orders': [{'OrderID': '777', 'Message': 'sent'}]})
    V['ts_place'] = tb.place([order('e1', 'LIMIT', 'BUY', '100', '2.50', None, 'ALL')], None)
    h.on(f"PUT {ts}/orderexecution/orders/777", 200, {'OrderID': '777'})
    V['ts_replace'] = tb.replace('e1', None, 2.6, None)
    h.on(f"GET {ts}/brokerage/accounts/SIM111M/orders/777", 200, {'Orders': [{
        'OrderID': '777', 'Status': 'FPR', 'Legs': [{'ExecQuantity': '30', 'ExecutionPrice': '2.6'}]}]})
    V['ts_order'] = tb.order('e1')
    h.on(f"POST {ts}/orderexecution/ordergroups", 200, {'Orders': [{'OrderID': '801'}, {'OrderID': '802'}]})
    V['ts_oco_place'] = tb.place([order('t1', 'LIMIT', 'SELL', '50', '3.10'),
                                  order('s1', 'STOP_LOSS', 'SELL', '50', None, '2.40')], 'c1')
    h.on(f"DELETE {ts}/orderexecution/orders/802", 200, None)
    V['ts_cancel'] = tb.cancel('s1')
    h.on(f"POST {ts}/orderexecution/orders", 200, {'Errors': [{'Message': 'Insufficient buying power'}]})
    V['ts_refused'] = throws(lambda: tb.place([order('e9', 'LIMIT', 'BUY', '1', '1.00')], None))
    h.on(f"GET {ts}/brokerage/accounts/SIM111M/orders/801", 503, {'Message': 'busy'}, {'retry-after': '3'})
    h.on(f"GET {ts}/brokerage/accounts/SIM111M/orders/801", 503, {'Message': 'busy'})
    h.on(f"GET {ts}/brokerage/accounts/SIM111M/orders/801", 503, {'Error': 'still busy'})
    V['ts_503'] = throws(lambda: tb.order('t1'))
    tl = tradestation.TradeStationBroker('live', f"{d}/tsl", h, ta)
    V['ts_live_host'] = tl.host
    V['ts_live_place'] = throws(lambda: tl.place([order('x', 'LIMIT', 'BUY', '1', '1.00')], None))
    V['ts_bad_mode'] = throws(lambda: tradestation.TradeStationBroker('dry_run', f"{d}/tsx", h, ta))
    V['ts_order_map'] = slurp(f"{d}/ts/order_map.json")
    return {'oauth': f.sent, 'schwab': g.sent, 'tradestation': h.sent, 'values': V}


class TempCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = self.tmp.name
        http.DEFAULT_STORE = http.MemoryTokenStore()     # never a real key database

    def tearDown(self):
        schwab._TEST_WRITES = False
        http.DEFAULT_STORE = None
        self.tmp.cleanup()


class ProdParityTests(TempCase):
    """Byte-equal to PROD's C++ on PROD's own test inputs."""

    def test_every_request_and_result_matches_prods(self):
        want = json.loads(FIXTURE.read_text())
        got = run_prod_cases(self.d)
        for side in ('oauth', 'schwab', 'tradestation'):
            self.assertEqual(len(got[side]), len(want[side]), side)
            for i, (g, w) in enumerate(zip(got[side], want[side])):
                self.assertEqual(json.dumps(g), json.dumps(w), f"{side} request {i}")
        self.assertEqual(sorted(got['values']), sorted(want['values']))
        for key, w in want['values'].items():
            self.assertEqual(json.dumps(got['values'][key]), json.dumps(w), key)


class OAuthTests(TempCase):
    def auth(self, fake, clock=lambda: 1800000000.0, cfg=None):
        c = cfg or schwab.oauth_config({'SCHWAB_APP_KEY': 'APPKEY123', 'SCHWAB_APP_SECRET': 'APPSECRET456'})
        self.store = getattr(self, 'store', None) or http.MemoryTokenStore()
        return http.OAuth(c, Path(self.d) / 'schwab' / 'live' / 'token' / 'oauth.json', fake, clock, self.store)

    def test_the_tokens_are_in_the_store_never_a_file_and_hold_no_client_secret(self):
        f = Fake()
        a = self.auth(f)
        f.on('POST ' + schwab.TOKEN_URL, 200, {'access_token': 'ACC1TOKEN', 'refresh_token': 'REF1TOKEN', 'expires_in': 1800})
        a.login_with('CODE1')
        self.assertEqual(a.record, 'schwab/live/oauth')
        self.assertIn('ACC1TOKEN', self.store.values['schwab/live/oauth'])
        self.assertNotIn('APPSECRET456', self.store.values['schwab/live/oauth'])
        self.assertFalse(Path(a.file).exists())
        self.assertFalse(Path(a.file).parent.exists())

    def test_a_plain_token_file_is_refused_unread_and_a_locked_store_is_an_auth_error(self):
        tf = Path(self.d) / 'schwab' / 'live' / 'token' / 'oauth.json'
        tf.parent.mkdir(parents=True)
        tf.write_text('{"access_token": "MADE-UP-PLAIN", "expires_at": 9999999999}')
        f = Fake()
        a = self.auth(f)
        with self.assertRaises(BrokerError) as cm:
            a.access_token()
        self.assertEqual((cm.exception.status, cm.exception.code), (401, 'AUTH'))
        self.assertIn('osa_webull_2fa_migrate.sh --dry-run', str(cm.exception))
        self.assertNotIn('MADE-UP-PLAIN', str(cm.exception))
        self.assertEqual(f.sent, [])

        class Locked:
            name = 'locked'

            def get(self, record):
                return False, '', 'locked (made up)'

            def put(self, record, value):
                return False, 'locked (made up)'
        b = http.OAuth(schwab.oauth_config({}), Path(self.d) / 'b' / 'live' / 'token' / 'oauth.json', f,
                       lambda: 1800000000.0, Locked())
        with self.assertRaises(BrokerError) as cm:
            b.access_token()
        self.assertIn('locked (made up)', str(cm.exception))
        self.assertEqual(f.sent, [])

    def test_a_refused_refresh_asks_for_the_login_and_other_errors_are_redacted(self):
        f = Fake()
        a = self.auth(f)
        f.on('POST ' + schwab.TOKEN_URL, 200, {'access_token': 'ACC1TOKEN', 'refresh_token': 'REF1TOKEN', 'expires_in': 1})
        a.login_with('CODE1')
        f.on('POST ' + schwab.TOKEN_URL, 400, {'error': 'invalid_grant'})
        with self.assertRaises(BrokerError) as cm:
            a.access_token()
        self.assertEqual((cm.exception.status, cm.exception.code, cm.exception.error_class), (401, 'AUTH', 'auth'))
        self.assertIn('osa_broker_login --api schwab', str(cm.exception))
        f.on('POST ' + schwab.TOKEN_URL, 500, {'error': 'APPSECRET456 REF1TOKEN'})
        with self.assertRaises(BrokerError) as cm:
            a.access_token()
        self.assertEqual(str(cm.exception), 'Schwab token: HTTP 500 <redacted> <redacted>')
        self.assertEqual(cm.exception.error_class, 'infra')

    def test_no_code_pasted_and_a_401_expires_the_access_token(self):
        f = Fake()
        a = self.auth(f)
        self.assertIn('no code', throws(lambda: a.login_with('https://127.0.0.1/?code=&state=x')))
        f.on('POST ' + schwab.TOKEN_URL, 200, {'access_token': 'ACC1TOKEN', 'refresh_token': 'REF1TOKEN', 'expires_in': 1800})
        a.login_with('CODE1')
        a.expire()
        self.assertEqual(a.load()['expires_at'], 0.0)
        f.on('POST ' + schwab.TOKEN_URL, 200, {'access_token': 'ACC9TOKEN', 'expires_in': 1800})
        self.assertEqual(a.access_token(), 'ACC9TOKEN')
        self.assertEqual(a.load()['refresh_token'], 'REF1TOKEN')       # kept when the answer has none

    def test_tokens_never_reach_a_log_line(self):
        f = Fake()
        a = self.auth(f)
        f.on('POST ' + schwab.TOKEN_URL, 200, {'access_token': 'ACC1TOKEN', 'refresh_token': 'REF1TOKEN', 'expires_in': 1800})
        a.login_with('CODE1')
        stream = io.StringIO()
        handler = logging.StreamHandler(stream)
        root = logging.getLogger()
        root.addHandler(handler)
        try:
            http.install_token_redaction(a)
            logging.getLogger('osa_sip.broker').warning('call with ACC1TOKEN / REF1TOKEN / APPSECRET456 / %s', 'APPKEY123')
        finally:
            root.removeHandler(handler)
        text = stream.getvalue()
        for s in ('ACC1TOKEN', 'REF1TOKEN', 'APPSECRET456', 'APPKEY123'):
            self.assertNotIn(s, text)
        self.assertNotIn('APPSECRET456', repr(a.cfg))

    def test_form_encoding_and_base64_are_prods(self):
        self.assertEqual(http.form([('a b', 'x/y~z_.-'), ('c', 'é&=')]), 'a%20b=x%2Fy~z_.-&c=%C3%A9%26%3D')
        self.assertEqual(http.urldecode('C0DE%40x+y'), 'C0DE@x y')
        self.assertEqual(http.base64('APPKEY123:APPSECRET456'), 'QVBQS0VZMTIzOkFQUFNFQ1JFVDQ1Ng==')


class BrokerTests(TempCase):
    def paths(self):
        return TradePaths(Path(self.d), 'schwab')

    def test_make_broker_takes_keys_from_the_environment_only(self):
        for api in (schwab, tradestation):
            with self.assertRaises(TradeConfigError) as cm:
                api.make_broker('live', TradePaths(Path(self.d), api.NAME), env={})
            self.assertIn('osa_keys.sh', str(cm.exception))
        b = schwab.make_broker('live', self.paths(), env={'SCHWAB_APP_KEY': 'k123', 'SCHWAB_APP_SECRET': 's123',
                                                          'SCHWAB_ACCOUNT_NUMBER': '42'}, transport=Fake())
        self.assertEqual((b.want_account, b.auth.file), ('42', str(Path(self.d) / 'trading' / 'schwab' / 'live' /
                                                                   'token' / 'oauth.json')))
        self.assertIn('read-only', throws(lambda: b.place([order('e1', 'LIMIT', 'BUY', '1', '1.00')])))
        env = {'TRADESTATION_CLIENT_ID': 'tid1', 'TRADESTATION_CLIENT_SECRET': 'tsec1',
               'TRADESTATION_PAPER_ACCOUNT_ID': 'SIM9M'}
        t = tradestation.make_broker('paper', TradePaths(Path(self.d), 'tradestation'), env=env, transport=Fake())
        self.assertEqual((t.host, t.want, t.read_only), (tradestation.SIM_HOST, 'SIM9M', False))
        t = tradestation.make_broker('paper', TradePaths(Path(self.d), 'tradestation'), env=env, read_only=True,
                                     transport=Fake())
        self.assertIn('read-only', throws(lambda: t.cancel('x')))
        t = tradestation.make_broker('live', TradePaths(Path(self.d), 'tradestation'), env=env, transport=Fake())
        self.assertEqual((t.host, t.read_only), (tradestation.LIVE_HOST, True))

    def test_the_api_settings_are_checked_and_used(self):
        from osa_sip.broker import apis
        root = Path(self.d) / 'trading' / 'tradestation'
        root.mkdir(parents=True)
        (root / 'api_settings.json').write_text(json.dumps({'retries': 0, 'use_quotes': False}))
        env = {'TRADESTATION_CLIENT_ID': 'tid1', 'TRADESTATION_CLIENT_SECRET': 'tsec1'}
        t = tradestation.make_broker('paper', TradePaths(Path(self.d), 'tradestation'), env=env, transport=Fake())
        self.assertEqual((t.options['retries'], t.quote_details(['ABC'])), (0, {}))
        for bad in ({'retries': 7}, {'timeout_sec': 1}, {'client_secret': 'x'}, {'nope': 1}):
            with self.assertRaises(TradeConfigError):
                apis.check_settings('schwab', bad)
        self.assertTrue(apis.enabled('schwab', self.paths()))

    def test_retries_wait_and_writes_are_never_retried(self):
        f = Fake()
        a = http.OAuth(tradestation.oauth_config({}), Path(self.d) / 'ts' / 'token' / 'oauth.json', f,
                       lambda: 1800000000.0)
        f.on('POST ' + tradestation.TOKEN_URL, 200, {'access_token': 'TACC', 'refresh_token': 'TREF', 'expires_in': 1200})
        a.login_with('C')
        waits = []
        tb = tradestation.TradeStationBroker('paper', Path(self.d) / 'ts', f, a, 'SIM1M', sleep=waits.append)
        ts = tradestation.SIM_HOST + '/v3'
        f.on(f"GET {ts}/brokerage/accounts", 200, {'Accounts': [{'AccountID': 'SIM1M', 'AccountType': 'Margin'}]})
        f.on(f"GET {ts}/brokerage/accounts/SIM1M/balances", 429, {'Message': 'slow'}, {'retry-after': '3'})
        f.on(f"GET {ts}/brokerage/accounts/SIM1M/balances", 200, {'Balances': [{'CashBalance': 10}]})
        self.assertEqual((tb.account_type(), tb.settled_cash(), waits), ('MARGIN', 10.0, [3.0]))
        f.answers[f"GET {ts}/brokerage/accounts/SIM1M/balances"] = [http.Reply(error='network: refused')] * 3
        tb.invalidate_cache()
        with self.assertRaises(BrokerError) as cm:
            tb.balances()
        self.assertEqual((str(cm.exception), waits[1:]), ('balances: network: refused', [2.0, 4.0]))
        f.on(f"POST {ts}/orderexecution/orders", 503, {'Message': 'busy'})
        n = len(f.sent)
        with self.assertRaises(BrokerError) as cm:
            tb.place([order('e1', 'LIMIT', 'BUY', '1', '1.00')])
        self.assertEqual((len(f.sent) - n, cm.exception.status, cm.exception.error_class), (1, 503, 'infra'))

    def test_account_picking(self):
        f = Fake()
        a = http.OAuth(schwab.oauth_config({}), Path(self.d) / 's' / 'token' / 'oauth.json', f, lambda: 1800000000.0)
        f.on('POST ' + schwab.TOKEN_URL, 200, {'access_token': 'SACC', 'refresh_token': 'SREF', 'expires_in': 1800})
        a.login_with('C')
        url = schwab.HOST + '/trader/v1/accounts/accountNumbers'
        two = [{'accountNumber': '1', 'hashValue': 'H1'}, {'accountNumber': '2', 'hashValue': 'H2'}]
        f.on('GET ' + url, 200, two)
        self.assertIn('set SCHWAB_ACCOUNT_NUMBER', throws(schwab.SchwabBroker('live', self.d, f, a).account_id))
        f.on('GET ' + url, 200, two)
        self.assertEqual(schwab.SchwabBroker('live', self.d, f, a, '2').account_hash(), 'H2')
        f.on('GET ' + url, 200, two)
        with self.assertRaises(BrokerError) as cm:
            schwab.SchwabBroker('live', self.d, f, a, '3').account_id()
        self.assertEqual(cm.exception.code, 'CONFIG')
        f.on('GET ' + url, 200, [])
        with self.assertRaises(BrokerError) as cm:
            schwab.SchwabBroker('live', self.d, f, a).account_id()
        self.assertEqual(cm.exception.code, 'AUTH')


class _Handler(hs.BaseHTTPRequestHandler):
    seen = []

    def log_message(self, *args):
        pass

    def _answer(self):
        n = int(self.headers.get('Content-Length') or 0)
        body = self.rfile.read(n).decode() if n else ''
        type(self).seen.append((self.command, self.path, dict(self.headers), body))
        if self.path.startswith('/redirect'):
            self.send_response(302)
            self.send_header('Location', '/elsewhere')
            self.end_headers()
            return
        if self.path.startswith('/busy'):
            data = b'{"Message": "busy"}'
            self.send_response(429)
            self.send_header('Retry-After', '7')
        else:
            data = json.dumps({'ok': True, 'path': self.path}).encode()
            self.send_response(201)
            self.send_header('Location', 'https://example.invalid/orders/55')
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    do_GET = do_POST = do_PUT = do_DELETE = _answer


class TransportTests(unittest.TestCase):
    """The urllib transport against a fake HTTP server on 127.0.0.1 (never a broker)."""

    @classmethod
    def setUpClass(cls):
        cls.server = hs.HTTPServer(('127.0.0.1', 0), _Handler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        _Handler.seen.clear()
        self.t = http.urllib_transport(5)

    def test_headers_body_and_the_answer(self):
        r = self.t('POST', self.base + '/orders', ['Authorization: Bearer TOK1', 'Content-Type: application/json'],
                   '{"a": 1}')
        self.assertEqual((r.status, r.body['ok'], r.headers['location']), (201, True, 'https://example.invalid/orders/55'))
        method, path, headers, body = _Handler.seen[-1]
        self.assertEqual((method, path, body, headers['Authorization'], headers['User-Agent']),
                         ('POST', '/orders', '{"a": 1}', 'Bearer TOK1', 'osa_trader/1.0'))
        r = self.t('DELETE', self.base + '/orders/1', ['Accept: application/json'], '')
        self.assertEqual((r.status, _Handler.seen[-1][0], _Handler.seen[-1][3]), (201, 'DELETE', ''))

    def test_an_error_status_keeps_its_body_and_retry_after(self):
        r = self.t('GET', self.base + '/busy', [], '')
        self.assertEqual((r.status, r.body, r.retry_after()), (429, {'Message': 'busy'}, 7.0))

    def test_redirects_are_not_followed(self):
        r = self.t('GET', self.base + '/redirect', [], '')
        self.assertEqual((r.status, len(_Handler.seen)), (302, 1))

    def test_no_server_is_status_0(self):
        s = __import__('socket').socket()
        s.bind(('127.0.0.1', 0))
        port = s.getsockname()[1]
        s.close()
        r = self.t('GET', f"http://127.0.0.1:{port}/x", [], '')
        self.assertEqual(r.status, 0)
        self.assertTrue(r.error.startswith('network: '), r.error)


class LoginToolTests(TempCase):
    def setUp(self):
        super().setUp()
        self.store = http.MemoryTokenStore()

    ENV = {'SCHWAB_APP_KEY': 'APPKEY123', 'SCHWAB_APP_SECRET': 'APPSECRET456', 'HOME': '/nonexistent'}

    def run_login(self, argv, env=None, stdin='', transport=None, clock=lambda: 1800000000.0):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = broker_login.main(argv, env=dict(env if env is not None else self.ENV, OSA_DATA=self.d),
                                   stdin=io.StringIO(stdin), transport=transport, clock=clock, store=self.store)
        return rc, out.getvalue(), err.getvalue()

    def test_usage_and_refusals(self):
        self.assertEqual(self.run_login(['--api', 'webull', '--mode', 'live'])[0], 64)
        self.assertEqual(self.run_login(['--api', 'schwab', '--mode', 'live', '--token', 'x'])[0], 64)
        rc, _, err = self.run_login(['--api', 'schwab', '--mode', 'paper'])
        self.assertEqual((rc, err), (64, 'Schwab has no paper account: --mode live\n'))
        rc, _, err = self.run_login(['--api', 'tradestation', '--mode', 'paper'], env={})
        self.assertEqual(rc, 1)
        self.assertIn('client id / secret are not in the environment', err)
        rc, out, _ = self.run_login(['--api', 'schwab', '--mode', 'live', '--status'])
        self.assertEqual(rc, 1)
        self.assertIn('no login yet', out)

    def test_the_login_saves_the_tokens_and_prints_none(self):
        f = Fake()
        f.on('POST ' + schwab.TOKEN_URL, 200, {'access_token': 'ACC1TOKEN', 'refresh_token': 'REF1TOKEN', 'expires_in': 1800})
        rc, out, err = self.run_login(['--api', 'schwab', '--mode', 'live'], stdin='https://127.0.0.1/?code=C%40D\n',
                                      transport=f)
        self.assertEqual((rc, err), (0, ''))
        tf = Path(self.d) / 'trading' / 'schwab' / 'live' / 'token' / 'oauth.json'
        self.assertIn("Schwab live: signed in; tokens saved in OSA's encrypted key store (schwab/live/oauth)", out)
        self.assertIn(schwab.AUTHORIZE_URL + '?response_type=code&client_id=APPKEY123', out)
        for s in ('ACC1TOKEN', 'REF1TOKEN', 'APPSECRET456', 'C%40D', 'C@D'):
            self.assertNotIn(s, out + err)
        self.assertIn('code=C%40D', f.sent[0]['body'])
        self.assertFalse(tf.exists())
        self.assertIn('ACC1TOKEN', self.store.values['schwab/live/oauth'])
        rc, out, _ = self.run_login(['--api', 'schwab', '--mode', 'live', '--status'],
                                    clock=lambda: 1800000000.0 + 3600)
        self.assertEqual((rc, out), (0, 'Schwab live: access token -0.5 h left, refresh token 167.0 h left, '
                                        'login 1.0 h ago\n'))

    def test_another_logins_state_is_refused(self):
        f = Fake()
        rc, _, err = self.run_login(['--api', 'schwab', '--mode', 'live'], stdin='https://127.0.0.1/?code=X&state=1\n',
                                    transport=f)
        self.assertEqual((rc, f.sent), (1, []))
        self.assertIn('state does not match', err)
        rc, _, err = self.run_login(['--api', 'schwab', '--mode', 'live'], stdin='\n', transport=f)
        self.assertEqual((rc, err), (1, 'nothing pasted\n'))

    def test_the_shell_wrapper(self):
        script = REPO / 'automate' / 'osa_broker_login.sh'
        self.assertTrue(os.access(script, os.X_OK))
        env = {k: v for k, v in os.environ.items() if k not in ('DISPLAY', 'WAYLAND_DISPLAY')}
        env.update(OSAdata=self.d, OSA_DATA=self.d, OSA_PUBLIC_REPO=str(REPO))
        r = subprocess.run(['bash', str(script), '--mode', 'live'], env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 64)
        self.assertIn('usage: osa_broker_login.sh', r.stdout)


if __name__ == '__main__':
    unittest.main()
