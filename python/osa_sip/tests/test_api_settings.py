# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The SIP trader's settings per API stack: trading/<api>/api_settings.json (broker/apis load_settings)."""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from osa_sip import settings_store as store                       # noqa: E402
from osa_sip.broker import apis                                    # noqa: E402
from osa_sip.broker.apis import webull                             # noqa: E402
from osa_sip.broker.settings import TradeConfigError, TradePaths   # noqa: E402


class ApiSettingsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.paths = TradePaths(Path(self.tmp.name))
        self.file = apis.settings_file('webull', self.paths)

    def write(self, data):
        self.file.parent.mkdir(parents=True, exist_ok=True)
        self.file.write_text(json.dumps(data))

    def test_no_file_is_the_old_hard_coded_values(self):
        s = apis.load_settings('webull', self.paths)
        self.assertEqual(s, webull.API_DEFAULTS)
        b = webull.WebullBroker
        self.assertEqual((s['retry_sec'], s['backoff_max_sec'], s['cache_sec'], s['open_orders_cache_sec']),
                         (b.RETRY_SEC, b.RATE_BACKOFF_MAX, b.CACHE_SEC, b.OPEN_ORDERS_CACHE_SEC))
        self.assertEqual({p: s[f'retries_{p}'] for p in b.RATE_RETRIES}, b.RATE_RETRIES)
        self.assertEqual(webull.endpoint_limits('api.webull.com', s['rate_limit_share']),
                         webull.endpoint_limits('api.webull.com'))
        self.assertEqual(self.file, Path(self.tmp.name) / 'trading' / 'webull' / 'api_settings.json')

    def test_the_file_overrides_and_comments_are_ignored(self):
        self.write({'_note': 'why', 'retries_cycle': 2, 'use_quotes': False, 'rate_limit_share': 0.5})
        s = apis.load_settings('webull', self.paths)
        self.assertEqual((s['retries_cycle'], s['use_quotes'], s['retries_fast']), (2, False, 1))
        self.assertEqual(webull.endpoint_limits('api.webull.com', 0.5)['balance'], (1, 2))
        self.assertEqual(webull.endpoint_limits('api.webull.com', 0.5)['place'], (300, 60))

    def test_a_file_the_trader_cant_trust_is_refused(self):
        for bad in ({'app_key': 'x'}, {'account_id': '1'}, {'nope': 1}, {'retries_cycle': 2.5},
                    {'rate_limit_share': 1.5}, {'use_quotes': 1}, {'cache_sec': 'ten'}, []):
            self.write(bad)
            with self.assertRaises(TradeConfigError, msg=bad):
                apis.load_settings('webull', self.paths)
        self.file.write_text('{not json')
        with self.assertRaises(TradeConfigError):
            apis.load_settings('webull', self.paths)

    def test_the_broker_runs_with_the_settings(self):
        creds = webull.Credentials(app_key='k', app_secret='s', account_id='1', host='api.sandbox.webull.com')
        options = dict(webull.API_DEFAULTS, retry_sec=4.0, retries_cycle=1, cache_sec=5.0, use_quotes=False)
        b = webull.WebullBroker(creds, 'paper', client=object(), options=options)
        self.assertEqual((b.RETRY_SEC, b.RATE_RETRIES['cycle'], b.CACHE_SEC), (4.0, 1, 5.0))
        self.assertEqual(b.quotes(['AAPL']), {})
        self.assertIn('off in the Webull API settings', b.quotes_off)
        plain = webull.WebullBroker(creds, 'paper', client=object())
        self.assertEqual((plain.RETRY_SEC, plain.quotes_off), (2.5, ''))
        self.assertEqual(webull.WebullBroker.RATE_RETRIES['cycle'], 3)     # the class is never changed

    def test_the_frameworks_are_listed_and_never_trade(self):
        self.assertEqual(apis.API_NAMES, ('webull', 'alpaca', 'ibkr', 'tradier', 'schwab', 'tradestation', 'public', 'etrade'))
        for name in ('ibkr', 'tradier', 'public', 'etrade'):     # webull, alpaca, schwab, tradestation are built
            self.assertFalse(apis.implemented(name))
            self.assertFalse(apis.enabled(name, self.paths))
            with self.assertRaises(TradeConfigError):
                apis.get(name).make_broker('paper', self.paths, env={})
            [t] = [x for x in store.api_targets(self.tmp.name) if x.api == name]
            self.assertTrue(t.check({'enabled': True}).errors)
            with self.assertRaises(store.SaveError):
                t.check_text(json.dumps({'enabled': True}))
        self.assertTrue(apis.implemented('webull'))
        self.assertTrue(apis.implemented('alpaca'))
        for name in ('schwab', 'tradestation'):         # the OAuth ports of PROD's C++ brokers: no keys, no broker
            self.assertTrue(apis.implemented(name))
            with self.assertRaises(TradeConfigError):
                apis.get(name).make_broker('live', self.paths, env={})
        with self.assertRaises(TradeConfigError):       # Schwab has no paper account, whatever the keys
            apis.get('schwab').make_broker('paper', self.paths, env={'SCHWAB_APP_KEY': 'k', 'SCHWAB_APP_SECRET': 's'})
        with self.assertRaises(TradeConfigError):       # no keys; and live is refused whatever the keys
            apis.get('alpaca').make_broker('paper', self.paths, env={})
        with self.assertRaises(TradeConfigError):
            apis.get('alpaca').make_broker('live', self.paths, env={'ALPACA_PAPER_KEY_ID': 'k', 'ALPACA_PAPER_SECRET': 's'})
        self.assertTrue(apis.enabled('webull', self.paths))
        self.write({'enabled': False})
        self.assertFalse(apis.enabled('webull', self.paths))

    def test_each_broker_has_its_own_profiles_kill_switches_and_locks(self):
        root = Path(self.tmp.name) / 'trading'
        w, a = TradePaths(Path(self.tmp.name)), TradePaths(Path(self.tmp.name), 'alpaca')
        self.assertEqual((w.mode_settings_file('live'), w.mode_kill_file('paper'), w.lock_file('paper')),
                         (root / 'trade_settings_live.json', root / 'KILL_paper', root / 'trader_paper.lock'))
        self.assertEqual((a.mode_settings_file('live'), a.mode_kill_file('paper'), a.lock_file('paper'), a.kill_file),
                         (root / 'alpaca' / 'trade_settings_live.json', root / 'alpaca' / 'KILL_paper',
                          root / 'alpaca' / 'trader_paper.lock', root / 'KILL'))
        self.assertEqual(a.ledger_file('paper', __import__('datetime').date(2026, 10, 30)),
                         root / 'alpaca' / 'paper' / '2026-10-30.jsonl')
        t = store.AccountTarget(store.AccountTarget.path_for('paper', self.tmp.name, 'alpaca'), 'paper', 'alpaca')
        self.assertEqual((t.name, t.title, t.path), ('trader-alpaca-paper', 'Alpaca Paper trader',
                                                     root / 'alpaca' / 'trade_settings_paper.json'))
        self.assertNotIn('Broker API', [g.name for g in t.groups])
        w = store.AccountTarget(store.AccountTarget.path_for('paper', self.tmp.name), 'paper')
        self.assertEqual((w.name, w.path), ('trader-paper', root / 'trade_settings_paper.json'))

    def test_the_cli_runs_one_broker_with_its_own_switches(self):
        import contextlib
        import io
        from osa_sip.broker import cli

        def run(*argv):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = cli.main([*argv, '--data-dir', self.tmp.name], env={})
            return rc, out.getvalue()
        rc, out = run('check', '--mode', 'paper', '--api', 'ibkr')
        self.assertEqual(rc, 2)
        self.assertIn('framework only', out)
        rc, out = run('kill', '--mode', 'dry_run', '--api', 'tradier', '--reason', 'test')
        self.assertEqual(rc, 0)
        self.assertTrue((Path(self.tmp.name) / 'trading' / 'tradier' / 'KILL_dry_run').exists())
        self.assertFalse((Path(self.tmp.name) / 'trading' / 'KILL_dry_run').exists())
        rc, out = run('unkill', '--mode', 'dry_run', '--api', 'tradier')
        self.assertFalse((Path(self.tmp.name) / 'trading' / 'tradier' / 'KILL_dry_run').exists())
        # off in its API settings: the broker's kill switch reads as tripped, WeBull's files untouched
        tp = TradePaths(Path(self.tmp.name))
        self.assertEqual(cli.mode_kill(tp, 'paper', {}).reason(), '')
        self.write({'enabled': False})
        k = cli.mode_kill(tp, 'paper', {})
        self.assertTrue(k.tripped())
        self.assertIn('turned off', k.reason())
        self.assertFalse(tp.mode_kill_file('paper').exists())
        self.assertFalse(cli.mode_kill(tp, 'dry_run', {}).tripped())

    def test_each_broker_has_its_own_trader_page(self):
        import contextlib
        import io
        from osa_sip.broker import cli
        for argv in (['report', '--mode', 'dry_run'], ['report', '--mode', 'dry_run', '--api', 'alpaca']):
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(cli.main(argv + ['--data-dir', self.tmp.name], env={}), 0)
        page = Path(self.tmp.name) / 'screeners' / 'sip' / 'trader'
        webull = sorted(p.name for p in page.iterdir() if p.is_file())
        alpaca = sorted(p.name for p in (page / 'alpaca').iterdir())
        self.assertEqual(webull, alpaca)
        self.assertTrue(webull)
        html = next((page / 'alpaca').glob('*[!c].html')).read_text()
        self.assertIn('SIP trader (Alpaca)', html)
        self.assertIn('../../css/', html)
        self.assertNotIn('(Alpaca)', next(page.glob('*[!c].html')).read_text())

    def test_the_settings_window_target(self):
        targets = store.api_targets(self.tmp.name)
        self.assertEqual([x.api for x in targets], list(apis.API_NAMES))
        t = targets[0]
        self.assertEqual((t.name, t.title, t.path), ('api-webull', 'WeBull API', self.file))
        self.assertEqual(sorted(t.catalog), sorted(webull.API_DEFAULTS))
        self.assertEqual(t.check({}).errors, [])
        self.assertTrue(t.check({'retries_cycle': 99}).errors)
        with self.assertRaises(store.SaveError):
            t.check_text(json.dumps({'app_secret': 'x'}))
        changes = store.ChangeStore(Path(self.tmp.name) / 'history')
        changes.save(t, {'retries_cycle': 2}, 'fewer retries', t.read().sha)
        self.assertEqual(apis.load_settings('webull', self.paths)['retries_cycle'], 2)
        self.assertEqual(changes.history()[0]['target'], 'api-webull')


if __name__ == '__main__':
    unittest.main()
