# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Offline tests of the shared manual trade form (osa_sip/broker/manual_form.py) and the JSON commands of
osa_sip_manual_trade.py that the C++ window uses: python3 -m unittest tests.test_manual_form
"""

import datetime
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from osa_sip.broker import manual, manual_form  # noqa: E402
from osa_sip.broker.settings import TradeSettings  # noqa: E402

SCRIPT = HERE.parent / 'osa_sip_manual_trade.py'
NOON = datetime.datetime(2026, 10, 21, 12, 0)           # a Wednesday, regular session


class ManualFormTests(unittest.TestCase):
    def test_buy_ladder_with_targets(self):
        t = manual_form.build({'ticker': 'run', 'first': '9.80', 'tranches': '3', 'step': '1', 'amount': '300',
                               'stop': '9.2', 'targets': '2', 'target_first': '10.4'}, 10.0, {}, 'paper')
        self.assertEqual(t.ticker, 'RUN')
        self.assertEqual(t.tranches, manual.ladder(9.8, 1, 3, 300, 'BUY'))
        self.assertEqual(sum(x['shares'] for x in t.targets), 300)
        self.assertEqual(t.errors(), [])

    def test_dollars_and_percent_of_free(self):
        t = manual_form.build({'ticker': 'RUN', 'first': '10', 'amount': '1000', 'unit': 'dollars'}, 10.0, {}, 'paper')
        self.assertEqual(t.shares, 100)
        view = {'positions': {'RUN': 200}, 'auto_held': {'RUN': 50}, 'tickets_selling': {}}
        t = manual_form.build({'side': 'SELL', 'ticker': 'RUN', 'first': '11', 'amount': '50',
                               'unit': '% of free shares'}, 10.0, view, 'paper')
        self.assertEqual(t.shares, 75)
        with self.assertRaises(ValueError):
            manual_form.build({'side': 'SELL', 'ticker': 'RUN', 'first': '11', 'unit': '% of free shares'},
                              10.0, {}, 'paper')

    def test_labels_of_the_tk_window(self):
        t = manual_form.build({'ticker': 'RUN', 'first': '10', 'tranches': '3', 'amount': '6',
                               'weight': 'more at better prices', 'duration': 'until cancelled'}, None, {}, 'paper')
        self.assertEqual([x['shares'] for x in t.tranches], [1, 2, 3])
        self.assertEqual(t.duration, 'gtc')

    def test_warnings(self):
        t = manual_form.build({'ticker': 'RUN', 'first': '10', 'amount': '10'}, 10.0, {}, 'live')
        w = manual_form.warnings(t, 'live', {'kill': 'manual'}, TradeSettings(), 10.0, NOON)
        self.assertIn('LIVE account: real money', w)
        self.assertTrue(any('kill switch' in x for x in w))
        self.assertTrue(any('no stop' in x for x in w))
        self.assertTrue(any('settled cash unknown' in x for x in w))
        w = manual_form.warnings(t, 'paper', {}, TradeSettings(), 10.0, NOON)
        self.assertTrue(any('account not read' in x for x in w))

    def test_preview_numbers(self):
        t = manual_form.build({'ticker': 'RUN', 'first': '10', 'tranches': '2', 'step': '1', 'amount': '100',
                               'stop': '9', 'targets': '1', 'target_first': '11'}, 10.0, {}, 'paper')
        p = manual_form.preview(t, 10.0)
        self.assertAlmostEqual(p['cost'], 50 * 10 + 50 * 9.9)
        self.assertAlmostEqual(p['risk'], round((p['cost'] / 100 - 9) * 100, 2))
        self.assertEqual(p['targets'][0]['shares'], 100)


class ManualJsonCommandTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.tmp.cleanup()

    def run_script(self, *args, stdin=''):
        p = subprocess.run([sys.executable, str(SCRIPT), *args, '--mode', 'dry_run', '--data-dir', self.tmp.name],
                           input=stdin, capture_output=True, text=True, timeout=120)
        return p.returncode, json.loads(p.stdout)

    def test_check_submit_tickets_history(self):
        form = {'form': {'ticker': 'RUN', 'first': '9.8', 'amount': '30', 'stop': '9.2'}, 'last': 10.0,
                'view': {'cash': {'settled': 10000}}}
        rc, out = self.run_script('check', stdin=json.dumps(form))
        self.assertEqual(rc, 0)
        self.assertTrue(out['ok'])
        self.assertEqual(out['ticket']['tranches'], [{'price': 9.8, 'shares': 30}])
        rc, out = self.run_script('submit', stdin=json.dumps(form))
        self.assertEqual(rc, 0)
        tid = out['id']
        self.assertTrue(Path(out['file']).exists())
        rc, rows = self.run_script('tickets')
        self.assertEqual([r['id'] for r in rows], [tid])
        rc, hist = self.run_script('history', tid)
        self.assertEqual(hist['ticket']['ticker'], 'RUN')

    def test_errors_are_not_submitted(self):
        bad = {'form': {'ticker': 'RUN', 'first': '9.8', 'amount': '30', 'stop': '9.9'}, 'last': 10.0}
        rc, out = self.run_script('submit', stdin=json.dumps(bad))
        self.assertEqual(rc, 1)
        self.assertFalse(out['ok'])
        self.assertTrue(out['errors'])
        rc, rows = self.run_script('tickets')
        self.assertEqual(rows, [])
        rc, out = self.run_script('check', stdin=json.dumps({'form': {'ticker': 'RUN'}}))
        self.assertEqual((rc, out['ok']), (1, False))


if __name__ == '__main__':
    unittest.main()
