# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
PROD rules in DEV's manual tools: a dev core's manual-submit to paper / live refused as a cycle is (PROD
osa_trader.cpp manual-submit), and automate/osa_manual_flatten.py a dry run unless --place, node gated (exit 3) when
placing (PROD osa_trader manual-flatten). python3 -m unittest tests.test_manual_prod_rules (from python/osa_sip).
Scratch data roots, the fake broker only: no network, no broker.
"""

import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
REPO = HERE.parents[2]
sys.path.insert(0, str(REPO / 'automate'))

from osa_sip.broker import manual  # noqa: E402

SCRIPT = HERE.parent / 'osa_sip_manual_trade.py'
FORM = {'form': {'ticker': 'RUN', 'first': '9.8', 'amount': '30', 'stop': '9.2'}, 'last': 10.0,
        'view': {'cash': {'settled': 10000}}}


def clean_env(**extra):
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(('OSA_CORE', 'WEBULL_', 'ALPACA_', 'APCA_')) and k not in ('DISPLAY', 'WAYLAND_DISPLAY')}
    env.update(extra)
    return env


class DevCoreSubmitTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.main = Path(os.path.realpath(self.tmp.name))
        patcher = mock.patch.dict(os.environ, {'OSA_DEV_DATA': str(self.main)})     # DEV's cores ($OSA_DEV_DATA/cores since 12/04/2026): the scratch main root here
        patcher.start()
        self.addCleanup(patcher.stop)
        for n in ('alpha', 'own'):
            (self.main / 'cores' / n).mkdir(parents=True)
        (self.main / 'cores' / 'registry.json').write_text(json.dumps(
            {'version': 1, 'production': 'public', 'cores': {'public': {}, 'alpha': {}, 'own': {}}}))
        (self.main / 'cores' / 'alpha' / 'core.json').write_text(json.dumps({'name': 'alpha'}))
        (self.main / 'cores' / 'own' / 'core.json').write_text(json.dumps(
            {'name': 'own', 'run_mode': 'paper', 'broker_accounts': {'webull': {'account_id': 'OWN1'}}}))

    def run_script(self, *args, stdin=''):
        p = subprocess.run([sys.executable, str(SCRIPT), *args], input=stdin, capture_output=True, text=True,
                           timeout=120, env=clean_env(OSA_DATA=str(self.main), OSAdata=str(self.main),
                                         OSA_DEV_DATA=str(self.main)))
        return p.returncode, json.loads(p.stdout)

    def tickets(self, root, mode):
        d = Path(root) / 'trading' / 'webull' / mode / 'manual' / 'tickets'
        return sorted(d.glob('*.json')) if d.exists() else []

    def test_a_virtual_dev_core_cannot_submit_to_paper_or_live(self):
        rc, out = self.run_script('submit', '--core', 'alpha', '--mode', 'paper', stdin=json.dumps(FORM))
        self.assertEqual((rc, out['ok']), (2, False))
        self.assertIn("the broker's paper account belongs to the production core", out['error'])
        rc, out = self.run_script('submit', '--core', 'alpha', '--mode', 'live', stdin=json.dumps(FORM))
        self.assertEqual((rc, out['ok']), (2, False))
        self.assertEqual(out['error'], 'core alpha is a dev core: only the production core trades live')
        self.assertEqual(self.tickets(self.main / 'cores' / 'alpha', 'paper'), [])
        # the ticket readers and check stay ledger-only; virtual is the core's own
        rc, out = self.run_script('check', '--core', 'alpha', '--mode', 'paper', stdin=json.dumps(FORM))
        self.assertEqual((rc, out['ok']), (0, True))
        rc, out = self.run_script('submit', '--core', 'alpha', '--mode', 'virtual', stdin=json.dumps(FORM))
        self.assertEqual((rc, out['ok']), (0, True), out)

    def test_own_account_core_and_production_may_submit_to_paper(self):
        rc, out = self.run_script('submit', '--core', 'own', '--mode', 'paper', stdin=json.dumps(FORM))
        self.assertEqual((rc, out['ok']), (0, True), out)
        self.assertEqual(len(self.tickets(self.main / 'cores' / 'own', 'paper')), 1)
        rc, out = self.run_script('submit', '--mode', 'paper', stdin=json.dumps(FORM))
        self.assertEqual((rc, out['ok']), (0, True), out)
        self.assertEqual(len(self.tickets(self.main, 'paper')), 1)

    def test_refusal_function(self):
        self.assertEqual(manual.dev_core_submit_refusal('', 'live'), '')
        self.assertEqual(manual.dev_core_submit_refusal('alpha', 'virtual'), '')
        self.assertEqual(manual.dev_core_submit_refusal('alpha', 'dry_run'), '')
        self.assertIn('only the production core trades live', manual.dev_core_submit_refusal('alpha', 'live'))
        env = {'OSA_DATA': str(self.main), 'OSA_CORE': 'alpha'}
        self.assertIn('paper account', manual.dev_core_submit_refusal('alpha', 'paper', env))
        self.assertEqual(manual.dev_core_submit_refusal('own', 'paper', dict(env, OSA_CORE='own')), '')


class ManualFlattenTests(unittest.TestCase):
    def setUp(self):
        import osa_manual_flatten as mf
        self.mf = mf
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.data = Path(os.path.realpath(self.tmp.name))

    def run_main(self, *argv, **env):
        out = io.StringIO()
        with mock.patch.dict(os.environ, dict({'OSA_DATA': str(self.data)}, **env)), redirect_stdout(out):
            rc = self.mf.main(['--day', '2026-11-13', '--stale-prefix', 'osa261112', 'NTHI:177', 'MTRI:36',
                               *argv])
        return rc, out.getvalue()

    def records(self):
        path = self.data / 'trading' / 'webull' / 'paper' / 'manual_flatten_20261113.jsonl'
        return [json.loads(x) for x in path.read_text().splitlines()]

    def test_a_dry_run_unless_place(self):
        with mock.patch.object(self.mf, 'node_gate', side_effect=AssertionError('no gate for a dry run')):
            rc, out = self.run_main('--fake-broker')
        self.assertIn('OSA manual paper flatten 2026-11-13 (DRY RUN)', out)
        self.assertEqual(rc, 1)                              # nothing sent: everything still unfilled
        recs = self.records()
        self.assertTrue(all(r.get('dry_run') for r in recs))
        self.assertFalse(any(r['event'] == 'sync' for r in recs))
        self.assertEqual({r['ticker'] for r in recs if r['event'] == 'place'}, {'NTHI', 'MTRI'})

    def test_place_sends_and_fills(self):
        rc, out = self.run_main('--fake-broker', '--place', OSA_FAKE_FILL='NTHI,MTRI')
        self.assertEqual(rc, 0, out)
        self.assertIn('(done)', out)
        self.assertTrue(any(r['event'] == 'sync' and r['status'] == 'FILLED' for r in self.records()))

    def test_dry_run_wins_over_place(self):
        rc, out = self.run_main('--fake-broker', '--place', '--dry-run')
        self.assertIn('(DRY RUN)', out)

    def test_place_is_node_gated(self):
        with mock.patch.object(self.mf, 'node_gate', return_value=(False, 'node gate refused')), \
                mock.patch.object(self.mf, 'PaperBroker', side_effect=AssertionError('no broker on a refused node')):
            rc, out = self.run_main('--place')
        self.assertEqual(rc, 3)
        self.assertIn('this node is not trading the paper account (node gate refused): manual-flatten not run', out)
        self.assertFalse((self.data / 'trading').exists())

    def test_gate_uses_the_trader_gate(self):
        from osa_sip.broker import cli
        with mock.patch.object(cli, 'node_gate', return_value=(True, '')) as gate:
            self.assertEqual(self.mf.node_gate(), (True, ''))
        self.assertEqual(gate.call_args[0][:2], ('manual_flatten', 'paper'))

    def test_dry_run_reads_the_account_read_only(self):
        made = []

        class Paper:
            def __init__(self, data, read_only):
                made.append(read_only)
                raise SystemExit(0)
        with mock.patch.object(self.mf, 'PaperBroker', Paper), \
                mock.patch.object(self.mf, 'node_gate', side_effect=AssertionError('no gate for a dry run')):
            with self.assertRaises(SystemExit):
                self.run_main()
        self.assertEqual(made, [True])

    # review dev.md 3: the stale cancel is confirmed and the positions read again before the sells are sized
    def test_stale_sell_filled_during_cancel_no_oversell(self):
        rc, out = self.run_main('--fake-broker', '--place', OSA_FAKE_STALE_FILL='NTHI', OSA_FAKE_FILL='MTRI')
        recs = self.records()
        self.assertTrue(any(r['event'] == 'cancel_final' and r['status'] == 'FILLED' for r in recs))
        after = [r for r in recs if r['event'] == 'positions_after_cancel']
        self.assertEqual(after[0]['sell'], {'NTHI': 0, 'MTRI': 36})
        self.assertEqual({r['ticker'] for r in recs if r['event'] == 'place'}, {'MTRI'})   # no SELL for sold shares
        self.assertEqual(rc, 0, out)

    def test_unconfirmed_cancel_places_nothing_for_that_ticker(self):
        rc, out = self.run_main('--fake-broker', '--place', OSA_FAKE_STALE_STUCK='NTHI', OSA_FAKE_FILL='MTRI')
        recs = self.records()
        self.assertTrue(any(r['event'] == 'cancel_unconfirmed' and r['ticker'] == 'NTHI' for r in recs))
        self.assertEqual({r['ticker'] for r in recs if r['event'] == 'place'}, {'MTRI'})
        self.assertIn('NTHI: NOT SOLD, the cancel of osa261112NTHIflv1 is not confirmed', out)
        self.assertEqual(rc, 1)

    def test_broker_error_on_one_ticker_still_reports(self):
        rc, out = self.run_main('--fake-broker', '--place', OSA_FAKE_PLACE_ERROR='NTHI', OSA_FAKE_FILL='MTRI')
        recs = self.records()
        self.assertTrue(any(r['event'] == 'place_failed' and r['ticker'] == 'NTHI' for r in recs))
        self.assertTrue(any(r['event'] == 'sync' and r['ticker'] == 'MTRI' and r['status'] == 'FILLED' for r in recs))
        self.assertEqual(recs[-1]['event'], 'report')
        self.assertIn('NTHI: NOT SOLD, place failed: RuntimeError', out)
        self.assertEqual(rc, 1)


if __name__ == '__main__':
    unittest.main()
