# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Offline tests of the Webull 2FA token at rest (osa_sip/broker/apis/webull.py, osa_sip/keys/key_source.py):
python3 -m unittest tests.test_webull_token_store (from python/osa_sip). No network, no Webull SDK and no key
database: a fake SDK (ApiClient / TradeClient in sys.modules) and an in-memory token store stand in. Made-up tokens.

The token lives only in the encrypted store; the SDK's token.txt exists only while TradeClient starts, in a memory
folder (0700, the file 0600), and is wiped after; the refreshed token goes back to the store; a plain token.txt in the
old token dir is refused unread, naming the migration; a store that can't be read fails closed.
"""

from __future__ import annotations

import os
import shutil
import stat
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from osa_sip.broker.apis import webull as wb  # noqa: E402
from osa_sip.broker.base import BrokerError  # noqa: E402
from osa_sip.keys import key_source  # noqa: E402

SAVED = 'TOKEN-saved-0001\n1795000000000\nNORMAL'
FRESH = 'TOKEN-fresh-0002\n1796000000000\nNORMAL'


class FakeApi:
    """webull.core.client.ApiClient: only what _make_client uses."""

    def __init__(self, key, secret, region):
        self.token_dir = None

    def add_endpoint(self, region, host):
        pass

    def set_token_dir(self, path):
        self.token_dir = path


class FakeTradeClient:
    """webull.trade.trade_client.TradeClient: notes what it found in token.txt, then leaves NEXT there (the SDK's
    refresh), or raises RAISE."""
    SEEN = []
    NEXT = FRESH
    RAISE = None

    def __init__(self, api):
        path = os.path.join(api.token_dir, 'token.txt')
        if os.path.exists(path):
            st = os.stat(path)
            dst = os.stat(api.token_dir)
            with open(path, encoding='utf-8') as handle:
                FakeTradeClient.SEEN.append((path, stat.S_IMODE(st.st_mode), stat.S_IMODE(dst.st_mode),
                                             handle.read().rstrip()))
        else:
            FakeTradeClient.SEEN.append((path, None, None, ''))
        if FakeTradeClient.RAISE:
            raise FakeTradeClient.RAISE
        if FakeTradeClient.NEXT is not None:
            with open(path, 'w', encoding='utf-8') as handle:
                handle.write(FakeTradeClient.NEXT + '\n')


def fake_sdk():
    core = types.ModuleType('webull.core.client')
    core.ApiClient = FakeApi
    trade = types.ModuleType('webull.trade.trade_client')
    trade.TradeClient = FakeTradeClient
    return {'webull': types.ModuleType('webull'), 'webull.core': types.ModuleType('webull.core'),
            'webull.core.client': core, 'webull.trade': types.ModuleType('webull.trade'),
            'webull.trade.trade_client': trade}


class MemoryStore:
    """The key store's session token calls on a dict; broken = the database can't be opened."""

    def __init__(self, values=None, broken=False, put_fails=False):
        self.values, self.broken, self.put_fails, self.puts = dict(values or {}), broken, put_fails, 0

    def module(self):
        ns = types.SimpleNamespace()
        ns.session_token_record = key_source.session_token_record
        ns.runtime_dir = key_source.runtime_dir
        ns.wipe_file = key_source.wipe_file
        ns.session_token_get = self.get
        ns.session_token_put = self.put
        return ns

    def get(self, record):
        if self.broken:
            return False, '', 'the encrypted keys database: wrong password'
        return True, self.values.get(record, ''), ''

    def put(self, record, value):
        if self.put_fails:
            return False, 'the encrypted keys database: read-only'
        self.puts += 1
        self.values[record] = value
        return True, ''


@unittest.skipUnless(os.path.isdir('/dev/shm') and key_source._is_tmpfs('/dev/shm'), 'no tmpfs at /dev/shm')
class TokenStoreTest(unittest.TestCase):

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.shm = '/dev/shm/osa-token-test-%d' % os.getpid()
        self.token_dir = self.tmp / 'trading' / 'webull' / 'paper' / 'token'
        self.token_dir.mkdir(parents=True)
        self.creds = wb.Credentials('k', 's', account_id='ACC1', token_dir=str(self.token_dir), host=wb.HOSTS['paper'])
        FakeTradeClient.SEEN, FakeTradeClient.NEXT, FakeTradeClient.RAISE = [], FRESH, None
        wb.TOKEN_INFO.clear()
        self.patches = [mock.patch.dict(os.environ, {'OSA_RUNTIME_DIR': self.shm}),
                        mock.patch.dict(sys.modules, fake_sdk())]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)
        shutil.rmtree(self.shm, ignore_errors=True)

    def connect(self, store):
        with mock.patch.object(wb, '_key_source', store.module):
            return wb.WebullBroker._make_client(self.creds)

    def runtime_token(self):
        return os.path.join(self.shm, 'webull', 'paper', 'token.txt')

    def test_saved_token_given_to_sdk_in_memory_then_wiped_and_refresh_saved(self):
        store = MemoryStore({'webull/paper/token': SAVED})
        self.connect(store)
        path, mode, dmode, seen = FakeTradeClient.SEEN[0]
        self.assertEqual(path, self.runtime_token())
        self.assertTrue(path.startswith(self.shm))
        self.assertEqual((mode, dmode), (0o600, 0o700))
        self.assertEqual(seen, SAVED)
        self.assertFalse(os.path.lexists(path), 'the SDK token file is wiped after the start')
        self.assertEqual(store.values['webull/paper/token'], FRESH)
        self.assertEqual(wb.TOKEN_INFO['paper'], ('1796000000000', 'NORMAL'))
        self.assertEqual(os.listdir(self.token_dir), [], 'nothing written to the data token folder')

    def test_unchanged_token_not_rewritten(self):
        FakeTradeClient.NEXT = SAVED
        store = MemoryStore({'webull/paper/token': SAVED})
        self.connect(store)
        self.assertEqual(store.puts, 0)

    def test_first_run_no_saved_token(self):
        store = MemoryStore()
        self.connect(store)
        self.assertIsNone(FakeTradeClient.SEEN[0][1], 'no file handed to the SDK when nothing is saved')
        self.assertEqual(store.values['webull/paper/token'], FRESH)

    def test_2fa_off_no_token(self):
        FakeTradeClient.NEXT = None
        store = MemoryStore()
        self.connect(store)
        self.assertEqual(store.puts, 0)
        self.assertIsNone(wb.TOKEN_INFO['paper'])

    def test_plain_token_file_refused_unread(self):
        plain = self.token_dir / 'token.txt'
        plain.write_text(SAVED + '\n')
        store = MemoryStore({'webull/paper/token': SAVED})
        with self.assertRaises(BrokerError) as ctx:
            self.connect(store)
        text = str(ctx.exception)
        self.assertIn('ERROR_PLAIN_TOKEN', text)
        self.assertIn('osa_webull_2fa_migrate.sh --dry-run', text)
        self.assertNotIn('TOKEN-saved', text)
        self.assertEqual(ctx.exception.status, 401)
        self.assertEqual(FakeTradeClient.SEEN, [], 'nothing sent to Webull')
        self.assertTrue(plain.exists(), 'the plain file is left for the migration')

    def test_store_unreadable_fails_closed(self):
        store = MemoryStore(broken=True)
        with self.assertRaises(BrokerError) as ctx:
            self.connect(store)
        self.assertIn('ERROR_LOAD_TOKEN', str(ctx.exception))
        self.assertEqual(FakeTradeClient.SEEN, [], 'no new 2FA request when the store is locked')

    def test_store_write_fails(self):
        store = MemoryStore({'webull/paper/token': SAVED}, put_fails=True)
        with self.assertRaises(BrokerError) as ctx:
            self.connect(store)
        self.assertIn('ERROR_SAVE_TOKEN', str(ctx.exception))
        self.assertFalse(os.path.lexists(self.runtime_token()))

    def test_sdk_error_still_wipes(self):
        FakeTradeClient.RAISE = RuntimeError('boom')
        store = MemoryStore({'webull/paper/token': SAVED})
        with self.assertRaises(BrokerError):
            self.connect(store)
        self.assertFalse(os.path.lexists(self.runtime_token()))

    def test_signal_handler_wipes(self):
        path = os.path.join(key_source.runtime_dir('webull/paper')[0], 'token.txt')
        tf = wb._sdk_token_file(path, SAVED)
        with mock.patch.object(wb, '_key_source', lambda: key_source):
            tf.__enter__()
            self.assertTrue(os.path.exists(path))
            with self.assertRaises(SystemExit):
                tf._on_signal(15, None)
            self.assertFalse(os.path.lexists(path))
            tf.__exit__(None, None, None)

    def test_runtime_dir_modes_and_refusals(self):
        d, why = key_source.runtime_dir('webull/live')
        self.assertEqual(why, '')
        self.assertEqual(stat.S_IMODE(os.stat(self.shm).st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(os.stat(d).st_mode), 0o700)
        os.chmod(self.shm, 0o755)
        self.assertIn('mode 700', key_source.runtime_dir('webull/live')[1])
        os.chmod(self.shm, 0o700)
        with mock.patch.dict(os.environ, {'OSA_RUNTIME_DIR': str(self.tmp / 'disk')}):
            d, why = key_source.runtime_dir('x')
        if not key_source._is_tmpfs(str(self.tmp)):
            self.assertEqual(d, '')
            self.assertIn('not a tmpfs', why)

    def test_live_keys_no_source_switch_no_record(self):
        # 12/10/2026 (as OCA and OOA): no TRADE_KEYS_ACCEPTED source switch and no owner's record; live_key reads the
        # environment, then the store; the live switch (make_broker, osa_keys.sh) and the node gate decide the rest
        self.assertFalse(hasattr(key_source, 'TRADE_KEYS_ACCEPTED'))
        self.assertFalse(hasattr(key_source, 'live_keys_allowed'))
        env = {'WEBULL_LIVE_APP_KEY': 'k', 'WEBULL_LIVE_APP_SECRET': 's', 'WEBULL_LIVE_ACCOUNT_ID': 'L1'}
        with mock.patch.dict(os.environ, env):
            creds = wb.credentials_from_env('live', types.SimpleNamespace(token_dir=lambda m: self.token_dir))
            self.assertEqual(creds.account_id, 'L1')
            self.assertEqual(key_source.live_key('WEBULL_LIVE_APP_KEY'), ('k', ''))
            self.assertEqual(key_source.secret('WEBULL_LIVE_APP_KEY')[0], '')    # secret() never returns a live key

    def test_broker_keys_only_through_live_key(self):
        # 12/10/2026 (OOA reference item 6): the brokers read their keys only through key_source.live_key() (the
        # environment, then the encrypted store), never os.environ directly; made-up values, a fake store lookup
        from osa_sip.broker.apis import alpaca, oauth_http, schwab, tradestation
        names = ('WEBULL_PAPER_APP_KEY', 'WEBULL_PAPER_APP_SECRET', 'ALPACA_PAPER_KEY_ID', 'ALPACA_PAPER_SECRET',
                 'SCHWAB_APP_KEY', 'SCHWAB_APP_SECRET', 'TRADESTATION_CLIENT_ID', 'TRADESTATION_CLIENT_SECRET')
        store = {n: 'MADE-UP-STORE-' + n for n in names}
        asked = []

        def fake_live_key(n):
            asked.append(n)
            return (store.get(n, ''), '' if n in store else 'no key')
        clean = {k: v for k, v in os.environ.items() if k not in names}
        with mock.patch.dict(os.environ, clean, clear=True), mock.patch.object(key_source, 'live_key', fake_live_key):
            c = wb.credentials_from_env('paper', types.SimpleNamespace(token_dir=lambda m: self.token_dir))
            self.assertEqual((c.app_key, c.app_secret), (store['WEBULL_PAPER_APP_KEY'], store['WEBULL_PAPER_APP_SECRET']))
            a = alpaca.credentials_from_env('paper')
            self.assertEqual((a.key_id, a.secret), (store['ALPACA_PAPER_KEY_ID'], store['ALPACA_PAPER_SECRET']))
            sc, ts = schwab.oauth_config(), tradestation.oauth_config()
            self.assertEqual((sc.client_id, sc.client_secret), (store['SCHWAB_APP_KEY'], store['SCHWAB_APP_SECRET']))
            self.assertEqual((ts.client_id, ts.client_secret),
                             (store['TRADESTATION_CLIENT_ID'], store['TRADESTATION_CLIENT_SECRET']))
            self.assertEqual(set(asked), set(names))
            store.clear()
            with self.assertRaises(Exception) as e:
                alpaca.credentials_from_env('paper')
            self.assertIn("key store", str(e.exception))
            self.assertNotIn('MADE-UP', str(e.exception))
        # a given env (tests) is read as it is, the store is never asked
        asked.clear()
        with mock.patch.object(key_source, 'live_key', fake_live_key):
            self.assertEqual(oauth_http.key('SCHWAB_APP_KEY', {'SCHWAB_APP_KEY': ' x '}), 'x')
        self.assertEqual(asked, [])

if __name__ == '__main__':
    unittest.main()
