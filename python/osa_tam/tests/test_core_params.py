# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""OSA TAM swing trades with a core's params.json (osa_prod hold_params.h), the command line over it, the bars kept
for the dev cores (--record-bars) and run again from them (--bars-file), and the --core / --now hooks. Offline."""

import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..'))
sys.path.insert(0, os.path.join(HERE, '..', '..', 'osa_hold', 'tests'))

from osa_tam import swing_cli  # noqa: E402
from osa_tam.swing import TAM_PARAM_DEFAULTS, TamModel  # noqa: E402
from osa_hold.params import Params  # noqa: E402
import hold_fakes as F  # noqa: E402

for _name in ('FINVIZ_AUTH_TOKEN', 'OSA_UPLOAD_KEY', 'OSA_HOLD_PARAMS'):
    os.environ.pop(_name, None)


class CoreParamsTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        seed = self.root / 'seed.txt'
        seed.write_text(' '.join(t for t in F.STOCKS if t != 'SPY'))
        import osa_hold.universe as U
        self._seed = U.SEED_FILE
        U.SEED_FILE = seed
        U.seed_table.__defaults__ = (seed,)

    def tearDown(self):
        import osa_hold.universe as U
        U.SEED_FILE = self._seed
        U.seed_table.__defaults__ = (self._seed,)
        shutil.rmtree(self.root, ignore_errors=True)
        os.environ.pop('OSA_HOLD_PARAMS', None)

    def run_cli(self, *args, provider=None, root=None):
        provider = provider if provider is not None else F.HoldProvider()
        return swing_cli.main(['--data-dir', str(root or self.root), '--log-level', 'ERROR', '--pool-source', 'seed',
                               '--no-watchlists', *args], provider=provider, now=F.NOW)

    def params(self, doc):
        p = self.root / 'var' / 'osa_hold' / 'tam' / 'main' / 'params.json'
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(doc))

    def summary(self):
        return json.loads((self.root / 'screeners' / 'tam' / 'reports' / 'tam_summary.json').read_text())

    def plans(self):
        return json.loads((self.root / 'screeners' / 'tam' / 'reports' / 'tam_plans.json').read_text())

    def last_log(self):
        logs = sorted((self.root / 'logs').glob('osa_tam_swing*_run_*.log')) or sorted((self.root / 'logs').glob('*.log'))
        return '\n'.join(p.read_text() for p in logs)

    def test_rule_numbers_from_the_file_move_the_levels(self):
        model = TamModel()
        row = {'Price': 100.0, 'ATR': 2.0, 'EMA_21': 99.0, 'SMA_50': 0.0, 'High_55': 0.0, 'High_52W': 0.0,
               'Trend_Speed': 0.3, 'Rating': 'BUY'}
        base = model.levels(row, F.NOW)
        path = self.root / 'p.json'
        path.write_text(json.dumps({'params': {'sell1_atr': 3.0, 'sell1_part': 0.5, 'entry_weight': 0.4,
                                               'buy_days': 5}}))
        model.use_params(Params.load(TAM_PARAM_DEFAULTS, path))
        lv = model.levels(row, F.NOW)
        self.assertAlmostEqual(base['targets'][0][1], 104.0)
        self.assertAlmostEqual(lv['targets'][0][1], 106.0)
        self.assertEqual((lv['targets'][0][2], lv['entry_weight']), (0.5, 0.4))
        self.assertEqual(model.s.buy_days, 5)
        self.assertGreater(lv['entry_by'], base['entry_by'])

    def test_settings_from_the_file_and_the_command_line_over_them(self):
        self.params({'params': {'top': 3}})
        self.assertIn(self.run_cli(), (0, 2))
        self.assertLessEqual(len(self.summary()['top10']), 3)
        self.assertIn('params: ', self.last_log())
        self.assertIn(self.run_cli('--top', '1'), (0, 2))
        self.assertLessEqual(len(self.summary()['top10']), 1)

    def test_a_refused_file_runs_on_the_built_in_values(self):
        self.params({'params': {'top': 3, 'not_a_rule': 1}})
        self.assertIn(self.run_cli(), (0, 2))
        self.assertIn('REFUSED (unknown parameter not_a_rule)', self.last_log())

    def test_recorded_bars_give_the_same_run(self):
        bars = self.root / 'bars_latest.json'
        self.assertIn(self.run_cli('--record-bars', str(bars)), (0, 2))
        first = self.summary()
        doc = json.loads(bars.read_text())
        self.assertIn('SPY', doc['1d'])
        other = self.root / 'other'
        other.mkdir()
        # no provider given: the command's own (the bars file; the per-ticker reads are never asked by TAM plans)
        code = swing_cli.main(['--data-dir', str(other), '--log-level', 'ERROR', '--pool-source', 'seed',
                               '--no-watchlists', '--bars-file', str(bars)], now=F.NOW)
        self.assertIn(code, (0, 2))
        second = json.loads((other / 'screeners' / 'tam' / 'reports' / 'tam_summary.json').read_text())
        self.assertEqual(first['top10'], second['top10'])

    def test_hooks_usage(self):
        self.assertEqual(self.run_cli('--core', 'dev1'), 64)
        self.assertEqual(self.run_cli('--bars-fallback'), 64)
        self.assertEqual(swing_cli.main(['--data-dir', str(self.root), '--now', 'not a time']), 64)
        self.assertIn(self.run_cli('--core', 'main'), (0, 2))


if __name__ == '__main__':
    unittest.main()
