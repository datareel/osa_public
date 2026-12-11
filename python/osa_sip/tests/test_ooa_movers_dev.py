# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The DEV twins of osa_prod 6c63a70 (the AI cores' options from OOA's shared feed, with OOA's unusual activity) and 79eef56
(liquid movers as candidates): python/osa_options/options_flow.py, python/osa_agents/{today_list,agent_inputs}.py and
their place in the agent (cores/agent.py build_context, cores/agent_runner.py inputs_text). The DEV rules: every write
under $OSA_DEV_DATA, never production's roots or OOA's folders; no Alpaca call by default; everything off unless
switched on in DEV's root of the core. Scratch folders only, no network.

    python3 -m unittest tests.test_ooa_movers_dev        (from python/osa_sip)
"""

import datetime
import importlib.util
import io
import json
import os
import sys
import tempfile
import time
import unittest
import urllib.request
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
PY = HERE.parents[1]
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(PY))

import osa_devdb  # noqa: E402
from osa_sip.cores import agent, agent_runner  # noqa: E402


def load(rel):
    spec = importlib.util.spec_from_file_location(Path(rel).stem + '_dev', PY / rel)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


options_flow = load('osa_options/options_flow.py')
today_list = load('osa_agents/today_list.py')
agent_inputs = load('osa_agents/agent_inputs.py')

DAY = datetime.date.today().isoformat()


def files(d: Path) -> list:
    return sorted(str(p.relative_to(d)) for p in d.rglob('*') if p.is_file()) if d.exists() else []


def quiet(fn, *a):
    out = io.StringIO()
    with redirect_stdout(out):
        rc = fn(*a)
    return rc, out.getvalue()


class DevCase(unittest.TestCase):
    """main = production's main root (read only), root = a production core root, dev = $OSA_DEV_DATA, feed = OOA's."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = Path(self.tmp.name)
        self.main, self.devroot, self.feed = t / 'osa_data', t / 'osa_public_data', t / 'ooa' / 'feed' / 'options'
        self.root = self.main / 'cores' / 'ai_trader'
        self.dev = self.devroot / 'cores' / 'ai_trader'
        rep = self.root / 'screeners' / 'sip' / 'reports'
        rep.mkdir(parents=True)
        (rep / 'sip_daytrade_top10.csv').write_text(
            f'Ticker,Session_Day,Intraday_Last,Change\nAAA,{DAY},10,0.05\nBBB,{DAY},20,0.04\n')
        (self.root / 'etc').mkdir()
        (self.feed / DAY).mkdir(parents=True)
        (self.feed / 'activity' / DAY).mkdir(parents=True)
        exp = (datetime.date.today() + datetime.timedelta(days=3)).strftime('%y%m%d')
        lte = (datetime.date.today() + datetime.timedelta(days=30)).isoformat()
        (self.feed / DAY / 'AAA.json').write_text(json.dumps({
            'schema': 'ooa_shared_options/1', 'epoch': time.time() - 10, 'feed': 'opra', 'expiration_date_lte': lte,
            'strike_price_gte': None, 'strike_price_lte': None,
            'snapshots': {f'AAA{exp}C00010000': {'dailyBar': {'v': 3000}}, f'AAA{exp}P00009000': {'dailyBar': {'v': 600}}}}))
        (self.feed / 'activity' / DAY / 'AAA.json').write_text(json.dumps({
            'schema': 'ooa_options_activity/1', 'epoch': time.time() - 5, 'flags': ['otm_call_buying'], 'unusual': []}))
        env = {'OSA_DEV_DATA': str(self.devroot), 'OSA_OOA_FEED': str(self.feed)}
        self.env = mock.patch.dict(os.environ, env)
        self.env.start()
        for k in ('APCA_API_KEY_ID', 'APCA_API_SECRET_KEY', 'OSA_DEV_OPTIONS_ALPACA', 'OSA_DEV_OPTIONS_OI',
                  'OSA_DEV_TODAY_WEBULL', 'OSA_CORE_MAIN_DATA'):
            os.environ.pop(k, None)
        self.net = mock.patch.object(urllib.request, 'urlopen', side_effect=AssertionError('network call'))
        self.net.start()
        self.prod_before, self.ooa_before = files(self.main), files(self.feed.parent.parent)

    def tearDown(self):
        self.net.stop()
        self.env.stop()
        self.tmp.cleanup()

    def assert_untouched(self):
        self.assertEqual(files(self.main), self.prod_before, "production's roots changed")
        self.assertEqual(files(self.feed.parent.parent), self.ooa_before, "OOA's folders changed")


class DevRootTests(DevCase):
    def test_dev_core_root(self):
        self.assertEqual(osa_devdb.dev_core_root(self.root, self.main), self.dev)
        self.assertEqual(osa_devdb.dev_core_root(self.main, self.main), self.devroot)
        self.assertEqual(agent.dev_root_of(self.root), self.dev)

    def test_check_dev_write(self):
        self.assertEqual(osa_devdb.check_dev_write(self.dev / 'x'), self.dev / 'x')
        for p in (self.root / 'x', self.feed / 'requests' / 'osa_agents_ai_trader.txt', self.devroot.parent / 'osa_public_data2'):
            with self.assertRaises(osa_devdb.DevWriteRefused):
                osa_devdb.check_dev_write(p)


class OptionsFlowDevTests(DevCase):
    def run_flow(self, *extra):
        rc, out = quiet(options_flow.main, ['--root', str(self.root), '--main', str(self.main), '--day', DAY] + list(extra))
        return rc, json.loads(out.strip().splitlines()[-1])

    def test_off_unless_switched_on_in_dev_root(self):
        (self.root / 'etc' / 'options_flow.on').write_text('')       # production's switch does not turn DEV on
        self.prod_before = files(self.main)
        rc, res = self.run_flow()
        self.assertEqual(rc, 0)
        self.assertTrue(res['options_flow'].startswith('off'))
        self.assertFalse(self.devroot.exists())
        self.assert_untouched()

    def test_writes_land_in_dev_data_and_no_alpaca_by_default(self):
        (self.dev / 'etc').mkdir(parents=True)
        (self.dev / 'etc' / 'options_flow.on').write_text('')
        with mock.patch.object(options_flow, 'snapshots', side_effect=AssertionError('Alpaca call')) as snap:
            rc, res = self.run_flow()
        self.assertEqual(rc, 0)
        snap.assert_not_called()
        self.assertEqual((res['alpaca'], res['alpaca_reads'], res['no_ooa'], res['sources']), ('off', 0, ['BBB'], {'AAA': 'ooa'}))
        latest = json.loads((self.dev / 'var' / 'osa_options' / 'latest.json').read_text())
        self.assertEqual(latest['AAA']['tag'], 'heavy_calls')
        self.assertEqual(latest['AAA']['ooa_activity']['flags'], ['otm_call_buying'])
        self.assertEqual(latest['AAA']['price'], 10.0)                # the core's list price, read only
        # the request: a DEV record, never in OOA's folder
        rq = self.devroot / 'ooa_requests' / 'osa_agents_ai_trader.txt'
        self.assertEqual([x for x in rq.read_text().splitlines() if not x.startswith('#')], ['AAA', 'BBB'])
        self.assertFalse((self.feed / 'requests').exists())
        for p in files(self.devroot):
            self.assertTrue(p.startswith(('cores/ai_trader/var/osa_options/', 'ooa_requests/', 'proc/osa_forecast/'))
                            or p == 'cores/ai_trader/etc/options_flow.on', p)
        self.assert_untouched()

    def test_alpaca_opt_in_uses_dev_keys_from_the_environment(self):
        (self.dev / 'etc').mkdir(parents=True)
        (self.dev / 'etc' / 'options_flow.on').write_text('')
        got = []

        def fake(sym, day, key, secret, days=30):
            got.append((sym, key))
            return []
        with mock.patch.object(options_flow, 'snapshots', side_effect=fake):
            with mock.patch.dict(os.environ, {'OSA_DEV_OPTIONS_ALPACA': '1'}):
                rc, res = self.run_flow()
                self.assertEqual((res['alpaca'], got), ('no keys', []))
                with mock.patch.dict(os.environ, {'APCA_API_KEY_ID': 'dev-k', 'APCA_API_SECRET_KEY': 'dev-s'}):
                    rc, res = self.run_flow()
        self.assertEqual(got, [('BBB', 'dev-k')])
        self.assertEqual(res['sources'], {'AAA': 'ooa', 'BBB': 'alpaca'})
        self.assert_untouched()

    def test_data_outside_dev_root_refused(self):
        rc, res = self.run_flow('--data', str(self.root))
        self.assertEqual(rc, 64)
        self.assert_untouched()

    def test_open_interest_only_with_opt_in_and_under_dev(self):
        oi = options_flow.oi_change(self.devroot, 'AAA', DAY, reader=lambda s, d: {'call_oi': 100, 'put_oi': 50})
        self.assertEqual(oi['change'], 'first read')
        self.assertTrue((self.devroot / 'var' / 'osa_options' / 'oi' / f'{DAY}.json').exists())
        with self.assertRaises(osa_devdb.DevWriteRefused):
            options_flow.oi_change(self.main, 'AAA', DAY, reader=lambda s, d: {})


class TodayListDevTests(DevCase):
    def setUp(self):
        super().setUp()
        drv = self.main / 'var' / 'osa_sip_run_cpp' / 'driver' / '20261203_1000' / 'inputs'
        drv.mkdir(parents=True)
        (drv / 'gainers.csv').write_text('Ticker,Price,Change,Volume\nBIG,100,0.06,900000\nTINY,1,0.5,9000000\n')
        self.prod_before = files(self.main)

    def test_liquid_movers_and_picks_in_dev_root(self):
        (self.dev / 'etc').mkdir(parents=True)
        (self.dev / 'etc' / 'today_list.json').write_text(json.dumps({'liquid_movers': {'enabled': True}}))
        rc, out = quiet(today_list.main, ['--root', str(self.root), '--main', str(self.main), '--repo', str(PY.parent)])
        res = json.loads(out)
        self.assertEqual((rc, res['today_list'], res['new_picks']), (0, ['BIG'], ['BIG']))
        self.assertEqual((self.dev / 'etc' / 'today_list.txt').read_text().splitlines()[1:], ['BIG'])
        self.assertTrue((self.dev / 'picks' / 'active.json').exists())
        self.assertFalse((self.root / 'picks').exists())
        self.assert_untouched()
        # the agent's context carries DEV's today list (candidates only: not tradeable unless listed)
        p = agent.build_context(self.root, 'pick_review', datetime.datetime.now())
        self.assertEqual(p['today_list'], ['BIG'])

    def test_off_without_config(self):
        rc, out = quiet(today_list.main, ['--root', str(self.root), '--main', str(self.main), '--repo', str(PY.parent)])
        self.assertIn('no etc/today_list.json', out)
        self.assertFalse(self.devroot.exists())
        self.assertNotIn('today_list', agent.build_context(self.root, 'pick_review', datetime.datetime.now()))


class AgentInputsDevTests(DevCase):
    def run_inputs(self):
        return quiet(agent_inputs.main, ['--root', str(self.root), '--main', str(self.main), '--repo', str(PY.parent),
                                         '--day', DAY])

    def test_off_unless_switched_on(self):
        rc, out = self.run_inputs()
        self.assertIn('off', out)
        self.assertFalse(self.devroot.exists())

    def test_inputs_in_dev_root_with_options_and_today_list(self):
        (self.dev / 'etc').mkdir(parents=True)
        for f in ('agent_inputs.on', 'options_flow.on'):
            (self.dev / 'etc' / f).write_text('')
        (self.dev / 'etc' / 'today_list.txt').write_text('# file\nZZZ\n')
        quiet(options_flow.main, ['--root', str(self.root), '--main', str(self.main), '--day', DAY])
        with mock.patch.object(agent_inputs, 'similar', return_value='0 lines'):
            rc, out = self.run_inputs()
        d = self.dev / 'agent' / DAY / 'inputs'
        self.assertEqual(json.loads((d / 'candidates.json').read_text()), ['ZZZ', 'AAA', 'BBB'])
        self.assertIn('AAA', json.loads((d / 'options.json').read_text()))
        self.assertIn('level2.json (the Level 2 book): left out', (d / 'README.txt').read_text())
        self.assert_untouched()
        # the agent: the options in the context, DEV's inputs in the api backend's text
        p = agent.build_context(self.root, 'pick_review', datetime.datetime.now())
        self.assertEqual(p['options']['AAA']['source'], 'ooa')
        self.assertEqual(p['options']['AAA']['ooa_activity']['flags'], ['otm_call_buying'])
        ctx = self.root / 'agent' / DAY / 'context_pick_review_x.json'
        ctx.parent.mkdir(parents=True)
        ctx.write_text('{}')
        text = agent_runner.inputs_text(ctx)
        self.assertIn('Input dev_inputs/candidates.json:', text)
        self.assertNotIn('dev_inputs/README.txt', text)

    def test_sip_free_candidates_are_movers_not_lists(self):
        (self.root / 'etc' / 'agent_sip_free.on').write_text('')
        drv = self.main / 'var' / 'osa_sip_run_cpp' / 'driver' / '20261203_1000' / 'inputs'
        drv.mkdir(parents=True)
        (drv / 'gainers.csv').write_text('Ticker,Change\nMOV,0.2\nAAA,0.1\n')
        agent_inputs.ROWS.clear()
        self.assertEqual(agent_inputs.candidates(self.root, self.main, DAY, data=self.dev), ['AAA', 'MOV'])


if __name__ == '__main__':
    unittest.main()
