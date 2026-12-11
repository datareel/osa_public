# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The Alpaca PAPER broker (osa_sip/broker/apis/alpaca.py) against a fake Alpaca REST API, offline, and the core registry
rules that give a dev core its own Alpaca paper account: python3 -m unittest tests.test_alpaca_broker (python/osa_sip).
"""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from osa_sip.broker.apis import alpaca  # noqa: E402
from osa_sip.broker.base import BrokerError  # noqa: E402
from osa_sip.broker.planner import OrderIntent  # noqa: E402
from osa_sip.broker.settings import TradeConfigError, TradePaths  # noqa: E402
from osa_sip.cores import registry  # noqa: E402

KEY, SECRET = 'PKTESTKEYID0000', 'test-secret-value-0000'


class FakeAlpaca:
    """The REST calls the broker makes, answered from an in-memory account (ids o1, o2, ...)."""

    def __init__(self):
        self.calls = []
        self.orders = {}
        self.n = 0
        self.account = {'account_number': 'PA3TEST', 'cash': '25000', 'non_marginable_buying_power': '20000',
                        'buying_power': '100000', 'multiplier': '4', 'status': 'ACTIVE'}
        self.positions = [{'symbol': 'AAPL', 'qty': '10', 'side': 'long'}, {'symbol': 'TSLA', 'qty': '-5', 'side': 'short'}]
        self.fail = []              # (method, status) answered once each, in order

    def new_id(self):
        self.n += 1
        return f"o{self.n}"

    def __call__(self, method, url, body=None):
        self.calls.append((method, url, body))
        if self.fail and self.fail[0][0] == method:
            _, status = self.fail.pop(0)
            return status, {'code': 40010000 + status, 'message': 'refused'}, {'Retry-After': '1'} if status == 429 else {}
        path = url.split('.markets', 1)[1]
        if path == '/v2/account':
            return 200, self.account, {}
        if path == '/v2/positions':
            return 200, self.positions, {}
        if method == 'POST' and path == '/v2/orders':
            oid = self.new_id()
            o = {**body, 'id': oid, 'status': 'new', 'filled_qty': '0', 'filled_avg_price': None}
            if body.get('order_class') == 'oco':
                leg = {'id': self.new_id(), 'type': 'stop', 'status': 'held', 'filled_qty': '0',
                       'stop_price': body['stop_loss']['stop_price']}
                o['legs'] = [leg]
                self.orders[leg['id']] = leg
            self.orders[oid] = o
            return 200, o, {}
        if path.startswith('/v2/orders:by_client_order_id'):
            cid = path.split('=', 1)[1]
            hit = next((o for o in self.orders.values() if o.get('client_order_id') == cid), None)
            return (200, hit, {}) if hit else (404, {'message': 'order not found'}, {})
        if path.startswith('/v2/orders?'):
            return 200, [o for o in self.orders.values() if o['status'] in ('new', 'partially_filled', 'accepted')
                         and 'legs' in o or o['status'] == 'new'], {}
        if path.startswith('/v2/orders/'):
            oid = path.split('/')[3]
            o = self.orders.get(oid)
            if o is None:
                return 404, {'message': 'order not found'}, {}
            if method == 'GET':
                return 200, o, {}
            if method == 'DELETE':
                o['status'] = 'canceled'
                return 204, None, {}
            if method == 'PATCH':
                o['status'] = 'replaced'
                new = {**o, **body, 'id': self.new_id(), 'status': 'new', 'filled_qty': '0'}
                self.orders[new['id']] = new
                return 200, new, {}
        if path.startswith('/v2/stocks/snapshots'):
            return 200, {'AAPL': {'latestTrade': {'p': 201.5, 't': '2026-11-04T15:59:58Z'}}}, {}
        return 404, {'message': 'no route ' + path}, {}


def order(ticker='AAPL', leg='b1', side='BUY', kind='LIMIT', qty=10, limit=200.0, stop=None, session='CORE',
          combo='', combo_type='NORMAL'):
    return OrderIntent(ticker, leg, side, kind, qty, f"osa261104{ticker}{leg}", limit_price=limit, stop_price=stop,
                       combo_type=combo_type, combo_id=combo, session=session).to_webull()


class Broker(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.paths = TradePaths(Path(self.tmp.name), 'alpaca')
        self.api = FakeAlpaca()
        self.sleeps = []
        creds = alpaca.Credentials(KEY, SECRET, alpaca.HOSTS['paper'])
        self.b = alpaca.AlpacaBroker(creds, 'paper', self.paths.mode_dir('paper'), self.api,
                                     sleep=self.sleeps.append)

    def tearDown(self):
        self.tmp.cleanup()

    def test_paper_host_only_and_live_refused(self):
        self.assertEqual(alpaca.HOSTS, {'paper': 'https://paper-api.alpaca.markets'})
        env = {'ALPACA_PAPER_KEY_ID': KEY, 'ALPACA_PAPER_SECRET': SECRET}
        for call in (lambda: alpaca.make_broker('live', self.paths, env),
                     lambda: alpaca.credentials_from_env('live', env),
                     lambda: alpaca.AlpacaBroker(alpaca.Credentials(KEY, SECRET), 'live', Path(self.tmp.name), self.api)):
            with self.assertRaises(TradeConfigError) as ctx:
                call()
            self.assertIn('refused', str(ctx.exception))
        with self.assertRaises(TradeConfigError):
            alpaca.make_broker('paper', self.paths, {})                 # no keys
        b = alpaca.make_broker('paper', self.paths, env, transport=self.api)
        self.assertEqual(b.creds.host, 'https://paper-api.alpaca.markets')
        self.assertNotIn(KEY, repr(b.creds))
        self.assertNotIn(SECRET, repr(b.creds))

    def test_account(self):
        self.assertEqual(self.b.account_id(), 'PA3TEST')
        self.assertEqual(self.b.accounts(), [{'account_id': 'PA3TEST'}])
        self.assertEqual(self.b.settled_cash(), 20000.0)                # never margin: the non-marginable buying power
        self.assertEqual(self.b.account_type(), 'MARGIN')
        self.assertEqual(self.b.positions(), {'AAPL': 10.0})            # longs only
        self.assertEqual(self.b.cash_balances(), {'settled': 20000.0, 'unsettled': None, 'cash_balance': 25000.0})
        n = len(self.api.calls)
        self.b.positions()
        self.assertEqual(len(self.api.calls), n)                        # cached within the run

    def test_regular_and_extended_hours_orders(self):
        self.b.place([order()])
        body = self.api.calls[-1][2]
        self.assertEqual(body, {'symbol': 'AAPL', 'qty': '10', 'side': 'buy', 'type': 'limit', 'time_in_force': 'day',
                                'client_order_id': 'osa261104AAPLb1', 'limit_price': '200.00'})
        self.b.place([order(leg='b2', session='ALL', limit=0.5123)])
        body = self.api.calls[-1][2]
        self.assertEqual((body['extended_hours'], body['type'], body['time_in_force'], body['limit_price']),
                         (True, 'limit', 'day', '0.5123'))
        for bad in (order(leg='x1s', side='SELL', kind='STOP_LOSS', limit=None, stop=190.0, session='ALL'),
                    order(leg='fl', side='SELL', kind='MARKET', limit=None, session='ALL'),
                    order(leg='b3', session='NIGHT')):
            with self.assertRaises(BrokerError):
                self.b.place([bad])
        self.b.place([order(leg='fl', side='SELL', kind='MARKET', limit=None)])
        self.assertEqual(self.api.calls[-1][2]['type'], 'market')

    def test_oco_exit_pair(self):
        pair = [order(leg='x1t', side='SELL', limit=210.0, combo='c1', combo_type='OCO'),
                order(leg='x1s', side='SELL', kind='STOP_LOSS', limit=None, stop=195.0, combo='c1', combo_type='OCO')]
        res = self.b.place(pair, 'c1')
        body = self.api.calls[-1][2]
        self.assertEqual((body['order_class'], body['take_profit'], body['stop_loss'], body['side'], body['qty']),
                         ('oco', {'limit_price': '210.00'}, {'stop_price': '195.00'}, 'sell', '10'))
        self.assertEqual(res['order_id'], 'o1')
        self.assertEqual(self.b.order('osa261104AAPLx1t')['status'], 'SUBMITTED')
        self.assertEqual(self.b.order('osa261104AAPLx1s')['order_id'], 'o2')     # the stop leg
        self.api.orders['o2'].update(status='filled', filled_qty='10', filled_avg_price='194.9')
        self.api.orders['o1']['status'] = 'canceled'
        self.assertEqual(self.b.order('osa261104AAPLx1s'), {'status': 'FILLED', 'filled_qty': 10.0,
                                                            'filled_price': 194.9, 'order_id': 'o2'})
        self.assertEqual(self.b.order('osa261104AAPLx1t')['status'], 'CANCELLED')
        with self.assertRaises(BrokerError):                            # OCO pairs are regular hours only
            self.b.place([dict(pair[0], client_order_id='z1', support_trading_session='ALL'), pair[1]], 'c2')

    def test_replace_keeps_our_id_and_the_fills_of_the_chain(self):
        self.b.place([order(qty=100)])
        self.api.orders['o1'].update(status='partially_filled', filled_qty='40', filled_avg_price='199.0')
        self.b.replace('osa261104AAPLb1', limit_price=201.0)
        method, url, body = self.api.calls[-1]
        self.assertEqual((method, url.rsplit('/', 1)[1]), ('PATCH', 'o1'))
        self.assertEqual(body, {'limit_price': '201.00', 'client_order_id': 'osa261104AAPLb1-r1'})
        self.api.orders['o2'].update(status='filled', filled_qty='60', filled_avg_price='201.0')
        got = self.b.order('osa261104AAPLb1')
        self.assertEqual((got['status'], got['filled_qty'], got['order_id']), ('FILLED', 100.0, 'o2'))
        self.assertAlmostEqual(got['filled_price'], (40 * 199 + 60 * 201) / 100)
        self.b.cancel('osa261104AAPLb1')
        self.assertEqual(self.api.calls[-1][:2], ('DELETE', 'https://paper-api.alpaca.markets/v2/orders/o2'))
        saved = json.loads((self.paths.mode_dir('paper') / 'order_map.json').read_text())
        self.assertEqual(saved, {'osa261104AAPLb1': ['o1', 'o2']})
        self.assertNotIn(KEY, json.dumps(saved))

    def test_lost_map_found_by_client_order_id(self):
        self.b.place([order()])
        (self.paths.mode_dir('paper') / 'order_map.json').unlink()
        self.assertEqual(self.b.order('osa261104AAPLb1')['order_id'], 'o1')
        self.assertEqual(self.b.order('nosuchorder'), {})

    def test_status_map(self):
        for a, ours in (('new', 'SUBMITTED'), ('accepted', 'SUBMITTED'), ('pending_new', 'SUBMITTED'),
                        ('partially_filled', 'PARTIAL_FILLED'), ('filled', 'FILLED'), ('canceled', 'CANCELLED'),
                        ('expired', 'CANCELLED'), ('done_for_day', 'CANCELLED'), ('rejected', 'FAILED'),
                        ('pending_cancel', 'SUBMITTED')):
            self.assertEqual(alpaca.status_of({'status': a}), ours, a)

    def test_open_order_map(self):
        self.b.place([order()])
        self.b.place([order(leg='x1t', side='SELL', limit=210.0, combo='c1', combo_type='OCO'),
                      order(leg='x1s', side='SELL', kind='STOP_LOSS', limit=None, stop=195.0, combo='c1',
                            combo_type='OCO')], 'c1')
        got = self.b.open_order_map()
        self.assertEqual(sorted(got), ['osa261104AAPLb1', 'osa261104AAPLx1s', 'osa261104AAPLx1t'])

    def test_errors_retries_and_read_only(self):
        self.api.fail = [('GET', 429)]
        self.assertEqual(self.b.account_id(), 'PA3TEST')                # a read retried after Retry-After
        self.assertEqual(self.sleeps, [1.0])
        self.api.fail = [('POST', 429)]
        with self.assertRaises(BrokerError) as ctx:                     # an order is never retried
            self.b.place([order()])
        self.assertEqual(ctx.exception.error_class, 'rate')
        self.api.fail = [('POST', 422)]
        with self.assertRaises(BrokerError) as ctx:
            self.b.place([order()])
        self.assertEqual(ctx.exception.status, 422)
        self.api.fail = [('GET', 403)]
        self.b.invalidate_cache()
        with self.assertRaises(BrokerError) as ctx:
            self.b.positions()
        self.assertEqual(ctx.exception.error_class, 'auth')
        self.assertNotIn(KEY, str(ctx.exception))
        self.assertNotIn(SECRET, str(ctx.exception))
        ro = alpaca.AlpacaBroker(alpaca.Credentials(KEY, SECRET, alpaca.HOSTS['paper']), 'paper',
                                 self.paths.mode_dir('paper'), self.api, read_only=True)
        for call in (lambda: ro.place([order()]), lambda: ro.cancel('x'), lambda: ro.replace('x', limit_price=1),
                     lambda: ro.preview([order()])):
            with self.assertRaises(TradeConfigError):
                call()

    def test_preview_checks_locally_and_quotes(self):
        n = len(self.api.calls)
        self.assertEqual(self.b.preview([order()]), {'ok': True, 'checked_locally': True})
        self.assertEqual(len(self.api.calls), n)
        with self.assertRaises(BrokerError):
            self.b.preview([order(session='NIGHT')])
        q = self.b.quote_details(['aapl', 'MSFT'])
        self.assertEqual(q['AAPL']['price'], 201.5)
        self.assertEqual(self.api.calls[-1][1].split('?')[0], 'https://data.alpaca.markets/v2/stocks/snapshots')
        self.assertIn('feed=sip', self.api.calls[-1][1])


class CoreAccounts(unittest.TestCase):
    """A dev core trades only its own Alpaca paper account, from its own EPDB pair."""

    def setUp(self):
        from unittest import mock
        self.tmp = tempfile.TemporaryDirectory()
        self.main = self.tmp.name
        patcher = mock.patch.dict(os.environ, {'OSA_DEV_DATA': self.main})     # DEV's cores ($OSA_DEV_DATA/cores since 12/04/2026): the scratch main root here
        patcher.start()
        self.addCleanup(patcher.stop)
        cores = Path(self.main) / 'cores'
        (cores / 'devx').mkdir(parents=True)
        (cores / 'registry.json').write_text(json.dumps({'version': 1, 'production': 'public', 'cores': {
            'public': {'owner': '', 'node': ''}, 'devx': {'owner': '', 'node': ''}}}))
        self.manifest = {'name': 'devx', 'run_mode': 'paper', 'paper_api': 'alpaca',
                         'broker_accounts': {'alpaca': {'account_id': 'PA3DEVX'}}}
        (cores / 'devx' / 'core.json').write_text(json.dumps(self.manifest))

    def tearDown(self):
        self.tmp.cleanup()

    def env(self, core='devx'):
        return {'OSA_DATA': self.main, 'OSA_DEV_DATA': self.main, 'OSA_CORE': core,
                'OSA_CORE_DEVX_ALPACA_PAPER_KEY_ID': 'devx-id', 'OSA_CORE_DEVX_ALPACA_PAPER_SECRET': 'devx-secret',
                'OSA_CORE_OTHER_ALPACA_PAPER_KEY_ID': 'other-id', 'OSA_CORE_OTHER_ALPACA_PAPER_SECRET': 'other-secret',
                'WEBULL_PAPER_APP_KEY': 'wb', 'WEBULL_LIVE_APP_KEY': 'wl', 'APCA_API_KEY_ID': 'data-id',
                'ALPACA_PAPER_KEY_ID': 'stray'}

    def test_dev_core_gets_only_its_own_pair(self):
        env = self.env()
        core = registry.activate(None, env)
        self.assertFalse(core.production)
        self.assertEqual({k: v for k, v in env.items() if 'ALPACA' in k or 'WEBULL' in k or 'APCA' in k},
                         {'ALPACA_PAPER_KEY_ID': 'devx-id', 'ALPACA_PAPER_SECRET': 'devx-secret',
                          'ALPACA_PAPER_ACCOUNT_ID': 'PA3DEVX', 'APCA_API_KEY_ID': 'data-id'})
        self.assertEqual(registry.trade_api(core, 'paper'), 'alpaca')
        self.assertEqual(registry.trade_api(core, 'live'), '')
        self.assertEqual(registry.own_account_refusal(core, 'alpaca', 'paper', ['PA3DEVX']), '')
        self.assertIn('not an account', registry.own_account_refusal(core, 'alpaca', 'paper', ['PA3OTHER']))
        self.assertIn('no live', registry.own_account_refusal(core, 'alpaca', 'live', ['PA3DEVX']))

    def test_production_is_untouched_and_falls_back_to_the_profile(self):
        env = self.env('public')
        core = registry.activate(None, env)
        self.assertTrue(core.production)
        self.assertEqual(registry.trade_api(core, 'paper'), '')          # the profile's api (webull)
        self.assertEqual(env['WEBULL_LIVE_APP_KEY'], 'wl')

    def test_manifest_rules(self):
        base = dict(registry.MANIFEST_DEFAULTS, name='devx', run_mode='paper')
        registry.check_manifest(dict(base, paper_api='alpaca', broker_accounts={'alpaca': {'account_id': 'PA3'}}), False)
        for bad in (dict(base, paper_api='alpaca', broker_accounts={'webull': {'account_id': 'W1'}}),
                    dict(base, paper_api='nobroker', broker_accounts={'alpaca': {'account_id': 'PA3'}}),
                    dict(base, live_api='alpaca', broker_accounts={'alpaca': {'account_id': 'PA3'}})):
            with self.assertRaises(registry.CoreError):
                registry.check_manifest(bad, False)
        registry.check_manifest(dict(registry.MANIFEST_DEFAULTS, name='public', live_api='webull'), True)

    def test_trader_cli_picks_the_core_api(self):
        from osa_sip.broker import cli
        self.assertEqual(cli._core_trade_api('paper', self.env()), 'alpaca')
        self.assertEqual(cli._core_trade_api('live', self.env()), '')
        self.assertEqual(cli._core_trade_api('paper', self.env('public')), '')


if __name__ == '__main__':
    unittest.main()
