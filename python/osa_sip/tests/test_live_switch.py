"""The live / paper switches, the order throttles and the halt (broker/live_switch.py, 12/10/2026).

No network: a counting broker stands in for the real one.
    python3 -m unittest tests.test_live_switch
"""
from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from osa_sip.broker import live_switch as ls  # noqa: E402
from osa_sip.broker.settings import TradeConfigError, check_mode  # noqa: E402

FAKE_KEY = 'FAKEKEY0123456789abcdef'
FAKE_ACCOUNT = 'ACCT55501234'
FAKE_BALANCE = '98765.43'


class CountingBroker:
    """Counts every call; holds a made-up key, account and balance that must never reach a log."""

    def __init__(self):
        self.calls = []
        self.priority = 'cycle'
        self.app_key = FAKE_KEY

    def account_id(self):
        self.calls.append('account_id')
        return FAKE_ACCOUNT

    def settled_cash(self):
        self.calls.append('settled_cash')
        return float(FAKE_BALANCE)

    def preview(self, orders, combo_id=None):
        self.calls.append('preview')
        return {}

    def place(self, orders, combo_id=None):
        self.calls.append(('place', [dict(o) for o in orders]))
        return {'ok': True}

    def replace(self, client_order_id, quantity=None, limit_price=None, stop_price=None):
        self.calls.append(('replace', client_order_id))
        return {}

    def cancel(self, client_order_id):
        self.calls.append(('cancel', client_order_id))
        return {}


class Clock:
    def __init__(self, t=1_800_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


def buy(sym='RUN'):
    return {'symbol': sym, 'side': 'BUY', 'order_type': 'LIMIT', 'qty': 1}


def sell(sym='RUN'):
    return {'symbol': sym, 'side': 'SELL', 'order_type': 'LIMIT', 'qty': 1}


class LiveSwitchTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data = Path(self.tmp.name)
        self.trading = self.data / 'trading'
        self.trading.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def gated(self, mode, clock=None, kill_path=False):
        b = CountingBroker()
        return b, ls.GatedBroker(b, self.trading, 'webull', mode, clock=clock or Clock(), kill_path=kill_path)

    # ---- defaults and the typed confirm ----
    def test_live_off_by_default_paper_on(self):
        for b in ls.BROKERS:
            self.assertEqual(ls.level(self.trading, b, 'live'), 'off')
            self.assertEqual(ls.level(self.trading, b, 'paper'), 'on')
        self.assertFalse(ls.PROD_LIMITS)                 # the published copy's tighter numbers
        self.assertTrue(ls.AI_CORES_MAY_TRADE_LIVE)      # 8.1 Option B (12/10/2026)
        self.assertEqual(ls.default_limits('live'), (5, 20))
        self.assertEqual(ls.default_limits('paper'), (30, 150))
        st = ls.status(self.trading)
        self.assertFalse(st['limits']['live']['looser_than_default'])

    def test_confirm_required_to_go_up_not_down(self):
        self.assertIn('confirm', ls.set_switch(self.trading, 'webull', 'live', 'view'))
        self.assertIn('confirm', ls.set_switch(self.trading, 'webull', 'live', 'on', 'live webull'))
        self.assertEqual(ls.level(self.trading, 'webull', 'live'), 'off')
        self.assertEqual(ls.set_switch(self.trading, 'webull', 'live', 'on', 'LIVE WEBULL'), '')
        self.assertEqual(ls.level(self.trading, 'webull', 'live'), 'on')
        self.assertEqual(ls.set_switch(self.trading, 'webull', 'live', 'view'), '')        # down: no confirm
        self.assertEqual(ls.set_switch(self.trading, 'webull', 'live', 'off'), '')
        self.assertIn('unknown broker', ls.set_switch(self.trading, 'nobroker', 'live', 'off'))
        log = ls.log_path(self.trading).read_text().splitlines()
        self.assertGreaterEqual(len(log), 3)

    # ---- while off nothing new is sent, not even a read; a cancel still goes (review 12/10 PI2-1) ----
    def test_live_off_sends_nothing(self):
        why, ro = ls.open_refusal(self.trading, 'webull', 'live')
        self.assertTrue(why and ro)
        b, g = self.gated('live')
        for call in (g.account_id, g.settled_cash, lambda: g.preview([buy()]), lambda: g.place([sell()]),
                     lambda: g.place([dict(sell(), order_type='STOP_LOSS')]), lambda: g.replace('x', limit_price=1.0),
                     lambda: g.replace('x', stop_price=1.0)):
            with self.assertRaises(ls.GateRefused):
                call()
        self.assertEqual(b.calls, [])
        with self.assertRaisesRegex(ls.GateRefused, 'no order is sent, only cancels'):
            g.place([buy()])
        g.cancel('x0')                                   # PI2-1: a cancel passes the switch at every level
        self.assertEqual(b.calls, [('cancel', 'x0')])
        # view: reads pass, every new order refused, a cancel goes
        ls.set_switch(self.trading, 'webull', 'live', 'view', 'LIVE WEBULL')
        self.assertEqual(ls.open_refusal(self.trading, 'webull', 'live'), ('', True))
        self.assertEqual(g.account_id(), FAKE_ACCOUNT)
        with self.assertRaisesRegex(ls.GateRefused, 'view only'):
            g.place([buy()])
        g.cancel('x1')
        self.assertEqual(b.calls, [('cancel', 'x0'), 'account_id', ('cancel', 'x1')])
        # on: an order goes; the osa_open mark never reaches the broker
        ls.set_switch(self.trading, 'webull', 'live', 'on', 'LIVE WEBULL')
        self.assertEqual(ls.open_refusal(self.trading, 'webull', 'live'), ('', False))
        g.place([dict(sell(), osa_open=True)])
        self.assertNotIn('osa_open', b.calls[-1][1][0])
        g.priority = 'flatten'                          # attribute writes reach the real broker
        self.assertEqual(b.priority, 'flatten')

    def test_off_refusal_applies_to_a_copy_of_the_real_env(self):
        """--data-dir copies the environment (follow-up review P5): the copy is still the real one, so live off
        builds no broker at all; only an env a caller made up (the tests) is exempt."""
        from osa_sip.broker import cli
        from osa_sip.broker.settings import TradePaths, TradeSettings
        import datetime
        tp = TradePaths(self.data)
        self.assertTrue(ls.real_env(None) and ls.real_env(os.environ) and ls.real_env(ls.ProcessEnv(os.environ)))
        self.assertFalse(ls.real_env({}))
        with self.assertRaisesRegex(TradeConfigError, 'live switch'):
            cli.make_broker('live', tp, TradeSettings(), datetime.date(2026, 12, 10), env=ls.ProcessEnv())
        from osa_sip.broker.apis import webull
        with self.assertRaisesRegex(TradeConfigError, 'live switch is off'):
            webull.make_broker('live', tp, env=ls.ProcessEnv())
        # main() with --data-dir from the real environment hands make_broker a ProcessEnv
        seen = {}
        real = cli.make_broker

        def spy(mode, tpaths, settings, day, env=None, **kw):
            seen['env'] = env
            raise TradeConfigError('stop here')
        cli.make_broker = spy
        try:
            with redirect_stdout(io.StringIO()):
                try:
                    cli.main(['check', '--mode', 'live', '--data-dir', str(self.data)], gate=lambda c, m: (True, ''))
                except (SystemExit, TradeConfigError):
                    pass
        finally:
            cli.make_broker = real
        self.assertIn('env', seen)
        self.assertTrue(ls.real_env(seen['env']))

    def test_cli_default_root_is_dev(self):
        """The DEV repo's switch/halt default to DEV's root, never production's ~/osa_data (follow-up review P6)."""
        from unittest import mock
        env = {k: v for k, v in os.environ.items() if k not in ('OSA_DATA', 'OSA_DEV_DATA', 'OSAdata')}
        with mock.patch.dict(os.environ, env, clear=True):
            os.environ['OSAdata'] = '/nonexistent/osa_data'          # set_vars.sh's default is not an explicit choice
            self.assertEqual(ls._data_dir(None), Path.home() / 'osa_public_data')
            os.environ['OSA_DEV_DATA'] = str(self.data)
            self.assertEqual(ls._data_dir(None), self.data)
            os.environ['OSA_DATA'] = '/x/explicit'
            self.assertEqual(ls._data_dir(None), Path('/x/explicit'))
            self.assertEqual(ls._data_dir('/y'), Path('/y'))

    def test_check_mode_needs_the_switch_on(self):
        with self.assertRaisesRegex(TradeConfigError, 'live switch of webull is off'):
            check_mode('live', {}, data_dir=str(self.data))
        ls.set_switch(self.trading, 'webull', 'live', 'view', 'LIVE WEBULL')
        with self.assertRaisesRegex(TradeConfigError, 'is view'):
            check_mode('live', {}, data_dir=str(self.data))
        check_mode('live', {}, read_only=True, data_dir=str(self.data))

    # ---- the kill path (review 12/10 PI2-1) ----
    def test_kill_path_reads_and_cancels_at_every_level_never_a_new_order(self):
        for lvl in ('off', 'view'):
            if lvl == 'view':
                ls.set_switch(self.trading, 'webull', 'live', 'view', 'LIVE WEBULL')
            b, g = self.gated('live', kill_path=True)
            self.assertEqual(g.account_id(), FAKE_ACCOUNT)          # the kill reads its orders back
            g.cancel('k1')
            for call in (lambda: g.place([sell()]), lambda: g.place([buy()]), lambda: g.replace('k1', limit_price=1.0)):
                with self.assertRaisesRegex(ls.GateRefused, 'a flatten sells only while the live switch is on'):
                    call()
            self.assertEqual(b.calls, ['account_id', ('cancel', 'k1')], lvl)
        # on: the kill's --flatten sells go
        ls.set_switch(self.trading, 'webull', 'live', 'on', 'LIVE WEBULL')
        b, g = self.gated('live', kill_path=True)
        g.place([sell()])
        self.assertEqual(b.calls[-1][0], 'place')

    def test_cli_kill_builds_its_broker_at_live_off(self):
        """kill --mode live: make_broker(kill_path=True) skips the "off" refusal (made writable, its cancels go);
        every other command at live off is still refused before any broker is made."""
        from osa_sip.broker import cli
        from osa_sip.broker.settings import TradePaths, TradeSettings
        from unittest import mock
        import datetime
        tp = TradePaths(self.data)
        seen = {}

        class Api:
            @staticmethod
            def make_broker(mode, tpaths, env, read_only=False, kill_path=False):
                seen.update(read_only=read_only, kill_path=kill_path)
                return CountingBroker()
        with mock.patch.object(cli.apis, 'get', lambda name: Api):
            with self.assertRaisesRegex(TradeConfigError, 'live switch'):
                cli.make_broker('live', tp, TradeSettings(), datetime.date(2026, 12, 11), env=ls.ProcessEnv())
            g = cli.make_broker('live', tp, TradeSettings(), datetime.date(2026, 12, 11), env=ls.ProcessEnv(),
                                read_only=True, kill_path=True)
        self.assertEqual(seen, {'read_only': False, 'kill_path': True})
        g.cancel('c1')
        with self.assertRaises(ls.GateRefused):
            g.place([buy()])

    def test_webull_kill_path_at_live_off(self):
        """apis/webull.make_broker(kill_path=True) at live off: no switch refusal, read-only for place / replace,
        cancels allowed (allow_kill_cancels); without kill_path the same broker refuses a cancel (unchanged)."""
        from unittest import mock
        from osa_sip.broker.apis import webull
        from osa_sip.broker.settings import TradePaths
        tp = TradePaths(self.data)
        env = ls.ProcessEnv(WEBULL_LIVE_APP_KEY=FAKE_KEY, WEBULL_LIVE_APP_SECRET='FAKESECRET0123456789',
                            WEBULL_LIVE_ACCOUNT_ID=FAKE_ACCOUNT)
        with mock.patch.object(webull.WebullBroker, '_make_client', staticmethod(lambda creds: object())):
            with self.assertRaisesRegex(TradeConfigError, 'live switch is off'):
                webull.make_broker('live', tp, env=env)
            b = webull.make_broker('live', tp, env=env, kill_path=True)
        self.assertTrue(b.read_only and b.cancel_ok)
        b._writable('cancel')
        for what in ('place', 'replace', 'preview'):
            with self.assertRaisesRegex(TradeConfigError, 'read-only'):
                b._writable(what)

    # ---- throttles ----
    def test_burst_of_closes_is_counted_never_refused(self):
        """review 12/10 PI2-2: closes and cancels count toward the per-minute limit but are never refused by it; an
        opening order is refused once the minute is full."""
        clock = Clock()
        b, g = self.gated('paper', clock)
        per_min = ls.default_limits('paper')[0]
        for i in range(per_min):
            g.place([sell('S%d' % i)])
        g.place([sell('LAST')])                          # a close: counted, never refused
        g.cancel('x')
        with self.assertRaisesRegex(ls.GateRefused, 'a minute'):
            g.place([buy('OPEN')])                       # an opening order is refused (the closes counted)
        self.assertEqual(sum(1 for c in b.calls if c[0] == 'place'), per_min + 1)
        self.assertEqual(b.calls[-1], ('cancel', 'x'))
        clock.t += 61
        g.place([buy('OPEN')])                           # a new minute

    def test_stop_and_closing_replaces_reduce_risk(self):
        ls.set_switch(self.trading, 'webull', 'live', 'on', 'LIVE WEBULL')
        clock = Clock()
        b, g = self.gated('live', clock)
        per_min = ls.default_limits('live')[0]
        g.place([dict(sell('C'), client_order_id='close1')])
        for i in range(per_min):
            g.replace('stop%d' % i, stop_price=1.0)      # a stop moved: never refused
        g.replace('close1', limit_price=2.0)             # this broker placed it as a closing order
        with self.assertRaisesRegex(ls.GateRefused, 'a minute'):
            g.replace('entry1', limit_price=1.0)         # an entry chase: throttled
        rows = [json.loads(r) for r in next((self.trading / 'gate').glob('*.jsonl')).read_text().splitlines()]
        self.assertTrue(all(r['reduces'] for r in rows[:-1]))
        self.assertFalse(rows[-1]['reduces'])

    def test_gate_fails_closed_when_it_cannot_log(self):
        """review 12/10 PI2-5: no lock or no log line -> every order that does not lower risk is refused."""
        ls.set_switch(self.trading, 'webull', 'live', 'on', 'LIVE WEBULL')
        (self.trading / 'gate').write_text('not a folder')      # neither the lock nor the log can be made
        b, g = self.gated('live')
        with self.assertRaisesRegex(ls.GateRefused, 'the gate cannot lock'):
            g.place([buy()])
        g.place([sell()])                                # risk-reducing orders still go
        g.cancel('x')
        self.assertEqual([c[0] for c in b.calls], ['place', 'cancel'])

    def test_live_replace_burst_and_opening_day_limit(self):
        ls.set_switch(self.trading, 'webull', 'live', 'on', 'LIVE WEBULL')
        clock = Clock()
        b, g = self.gated('live', clock)
        per_min, per_day = ls.default_limits('live')
        for i in range(per_min):
            g.replace('r%d' % i, limit_price=1.0)
        with self.assertRaises(ls.GateRefused):
            g.replace('one more', limit_price=1.0)
        sent_opens = 0
        for i in range(per_day + 3):
            clock.t += 61
            try:
                g.place([buy('B%d' % i)])
                sent_opens += 1
            except ls.GateRefused as e:
                self.assertIn('a day', str(e))
        self.assertEqual(sent_opens, per_day)
        clock.t += 61
        g.place([sell()])                                # a close still goes after the day limit
        g.place([dict(buy(), osa_open=False)])           # a buy-to-cover marked as a close
        self.assertTrue(ls.opening({'side': 'SELL_SHORT'}))
        self.assertFalse(ls.opening({'side': 'BUY', 'order_type': 'STOP_LOSS'}))

    def test_file_limits_and_looser_flag(self):
        ls.write_doc(self.trading, {'limits': {'live': {'max_orders_minute': 2, 'max_opening_orders_day': 500}}})
        self.assertEqual(ls.limits(ls.read_doc(self.trading), 'live'), (2, 500))
        self.assertTrue(ls.status(self.trading)['limits']['live']['looser_than_default'])

    # ---- the halt ----
    def test_halt_turns_everything_off(self):
        for b in ls.BROKERS:
            ls.set_switch(self.trading, b, 'live', 'on', 'LIVE ' + b.upper())
        changed = ls.halt(self.trading, 'all', 'live', 'test', 'test halt')
        self.assertEqual(len(changed), len(ls.BROKERS))
        self.assertTrue(all(ls.level(self.trading, b, 'live') == 'off' for b in ls.BROKERS))
        ls.halt(self.trading, 'all', 'all', 'test', 'test halt')
        self.assertTrue(all(ls.level(self.trading, b, 'paper') == 'off' for b in ls.BROKERS))
        b, g = self.gated('paper')
        with self.assertRaisesRegex(ls.GateRefused, 'paper switch'):
            g.place([sell()])
        g.cancel('still goes')                           # cancels pass while paper is halted
        self.assertEqual(b.calls, [('cancel', 'still goes')])

    def test_halt_cli_text_names_kill_live_and_the_resume_steps(self):
        """12/11 decision D1: a live halt says the kill cancels working orders and trips KILL_live, and that resuming
        takes unkill --mode live, then the switch's typed confirm; a paper-only halt names only the paper confirm."""
        for mode, want, never in (('live', ('trips the live kill switch (trading/KILL_live)',
                                             'To resume live: osa_trader.sh unkill --mode live, then the switch with its typed confirm',
                                             '--confirm "LIVE BROKER"'), ('To resume paper',)),
                                  ('all', ('KILL_live', 'unkill --mode live', 'To resume paper'), ()),
                                  ('paper', ('To resume paper', '--confirm "PAPER BROKER"'), ('unkill', 'KILL_live'))):
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(ls.main(['halt', 'all', '--mode', mode, '--data', str(self.data), '--by', 'test']), 0)
            for w in want:
                self.assertIn(w, out.getvalue(), mode)
            for n in never:
                self.assertNotIn(n, out.getvalue(), mode)

    def test_halt_cli_walks_core_roots(self):
        core = self.data / 'cores' / 'c1' / 'trading'
        core.mkdir(parents=True)
        ls.set_switch(core, 'webull', 'live', 'on', 'LIVE WEBULL')
        ls.set_switch(self.trading, 'webull', 'live', 'on', 'LIVE WEBULL')
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(ls.main(['halt', 'all', '--mode', 'all', '--data', str(self.data), '--by', 'test']), 0)
        self.assertIn('HALTED', out.getvalue())
        self.assertEqual(ls.level(core, 'webull', 'live'), 'off')
        self.assertEqual(ls.level(self.trading, 'webull', 'live'), 'off')
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(ls.main(['set', 'webull', '--mode', 'live', '--on', '--data', str(self.data)]), 3)
        self.assertIn('REFUSED', out.getvalue())

    # ---- 12/11 decision D2: a live AI core with no hard limits file has its entries refused ----
    def test_ai_live_entry_refused_without_hard_limits_file(self):
        from types import SimpleNamespace
        from osa_sip.broker import risk
        from osa_sip.broker.trader import Trader

        class T:                                # the trader's three D2 methods on a bare object (no broker)
            ai_live_hard_path = Trader.ai_live_hard_path
            ai_core_name = Trader.ai_core_name
            ai_live_entry_refusal = Trader.ai_live_entry_refusal

            def __init__(self, mode, data):
                self.mode, self.paths = mode, SimpleNamespace(data_dir=data)
        core = self.data / 'cores' / 'deimos'
        hard = core / 'etc' / 'live_safety_limits.json'
        why = T('live', core).ai_live_entry_refusal()
        for part in ('AI core deimos', 'live entry refused', str(hard), 'is missing', 'no clamp',
                     'exits, stops and cancels still go', '"max_position_dollars"', 'docs/safeguards.md'):
            self.assertIn(part, why)
        self.assertIn('AI core main', T('live', self.data).ai_live_entry_refusal())
        self.assertIn('AI core deimos', T('live_preview', core).ai_live_entry_refusal())
        for mode in ('virtual', 'paper', 'dry_run'):     # unchanged there
            self.assertEqual(T(mode, core).ai_live_entry_refusal(), '')
        hard.parent.mkdir(parents=True)
        for text in ('[1, 2]', 'not json', '"x"'):
            hard.write_text(text)
            self.assertIn('is not a JSON object of limits', T('live', core).ai_live_entry_refusal())
        hard.write_text('{"max_position_dollars": 1000}')
        self.assertEqual(T('live', core).ai_live_entry_refusal(), '')
        # the rule itself: only an AI core, only live
        self.assertEqual(risk.ai_live_entry_refusal('live', False, 'phobos', str(hard), 'missing'), '')
        self.assertEqual(risk.ai_live_entry_refusal('paper', True, 'deimos', str(hard), 'missing'), '')
        self.assertEqual(risk.ai_live_hard_state(core / 'etc' / 'none.json'), 'missing')

    def test_ai_live_refusal_only_on_the_entry_path(self):
        """D2 touches entries only: the one call site is the ai_trader row's entry check in the entry loop; exits,
        stops, cancels, the kill and the flatten never call it."""
        import inspect
        from osa_sip.broker import trader
        src = inspect.getsource(trader)
        self.assertEqual(src.count('self.ai_live_entry_refusal()'), 1)
        at = src.index('self.ai_live_entry_refusal()')
        self.assertIn("reason = '' if ai else self._pre_buy(", src[at - 400:at])

    # ---- no key, account number or balance in any log ----
    def test_logs_hold_no_key_account_or_balance(self):
        ls.set_switch(self.trading, 'webull', 'live', 'on', 'LIVE WEBULL', reason='test')
        b, g = self.gated('live')
        g.account_id()
        g.settled_cash()
        g.place([buy()])
        g.cancel('c1')
        ls.halt(self.trading)
        texts = []
        for root, _dirs, files in os.walk(self.trading):
            for f in files:
                texts.append(Path(root, f).read_text())
        blob = '\n'.join(texts)
        self.assertTrue(blob)
        for secret in (FAKE_KEY, FAKE_ACCOUNT, FAKE_BALANCE, '98765'):
            self.assertNotIn(secret, blob)
        for line in (self.trading / 'gate').glob('*.jsonl'):
            for row in line.read_text().splitlines():
                self.assertEqual(set(json.loads(row)), {'time', 't', 'api', 'mode', 'what', 'orders', 'opens',
                                                        'reduces', 'symbols', 'answer'})


if __name__ == '__main__':
    unittest.main()
