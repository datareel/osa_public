# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
list_runner_pre_vwap off | shadow | on (11/10): the setting's parse (old bools too), the shadow record file and the
report's replay math (broker/pre_vwap_shadow.py, broker/pre_vwap_shadow_report.py). The trader side (nothing placed,
the record written) is in tests/test_plan_rules.py ListRunnerTests:
python3 -m unittest tests.test_pre_vwap_shadow (from python/osa_sip)
"""

import datetime
import json
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

import pandas as pd  # noqa: E402

from osa_sip import settings_catalog as catalog  # noqa: E402
from osa_sip import settings_store as store  # noqa: E402
from osa_sip.broker import pre_vwap_shadow as pvs  # noqa: E402
from osa_sip.broker import pre_vwap_shadow_report as rep  # noqa: E402
from osa_sip.broker.settings import TradeConfigError, TradePaths, TradeSettings, pre_vwap_mode  # noqa: E402


class ParseTests(unittest.TestCase):
    def test_modes(self):
        for v, want in ((False, 'off'), (True, 'on'), (None, 'off'), ('off', 'off'), ('shadow', 'shadow'),
                        ('on', 'on'), (' Shadow ', 'shadow'), ('bogus', 'off')):
            self.assertEqual(pre_vwap_mode(v), want, v)
        self.assertEqual(TradeSettings().list_runner_pre_vwap, 'off')

    def test_load_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / 'trade_settings_paper.json'
            for v, want in ((False, 'off'), (True, 'on'), ('off', 'off'), ('shadow', 'shadow'), ('on', 'on')):
                p.write_text(json.dumps({'list_runner_pre_vwap': v}))
                self.assertEqual(TradeSettings.load(p).list_runner_pre_vwap, want, v)
            p.write_text(json.dumps({'list_runner_pre_vwap': 'maybe'}))
            with self.assertRaises(TradeConfigError):
                TradeSettings.load(p)

    def test_catalog_and_store_check(self):
        spec = catalog.TRADER['list_runner_pre_vwap']
        self.assertEqual((spec.kind, spec.choices), ('choice', ('off', 'shadow', 'on')))
        for v, ok in ((False, True), (True, True), ('off', True), ('shadow', True), ('on', True), ('maybe', False),
                      (1, False)):
            errors = []
            store._check_value(spec, v, errors)
            self.assertEqual(not errors, ok, (v, errors))
        self.assertEqual(catalog.choice_value('list_runner_pre_vwap', True), 'on')
        self.assertEqual(catalog.choice_value('list_runner_pre_vwap', False), 'off')
        self.assertIs(catalog.choice_value('other_key', True), True)


def minute_bars(start, rows):
    """[(open, high, low, close), ...] one a minute from start (ET naive)."""
    idx = pd.date_range(start, periods=len(rows), freq='1min')
    return pd.DataFrame([dict(zip(('Open', 'High', 'Low', 'Close'), r), Volume=1000.0) for r in rows], index=idx)


def rec(ticker='AAA', time='2026-11-09T05:00:00-05:00', entry=10.0, stop=9.5, target=11.0, shares=100, **kw):
    return {'ticker': ticker, 'time': time, 'entry': entry, 'stop': stop, 'target': target, 'shares': shares,
            'time_stop_min': 60.0, 'kind': 'entry', 'would_refuse': {}, 'would_place': True, **kw}


class ReplayTests(unittest.TestCase):
    def test_target(self):
        b = minute_bars('2026-11-09 05:00', [(10.2, 10.3, 9.98, 10.1), (10.1, 10.6, 10.0, 10.5), (10.5, 11.2, 10.4, 11.0)])
        t = rep.replay_one(rec(), b)
        self.assertEqual((t['fill'], t['exit'], t['why']), (10.0, 11.0, 'target'))
        self.assertEqual(t['pnl'], 100.0)
        self.assertEqual(t['pnl_norm'], 200.0)                    # $2,000 a trade: +10 %

    def test_stop_first_and_gap(self):
        # the bar after the fill touches both: the stop first; a gap under it fills at the open
        b = minute_bars('2026-11-09 05:00', [(10.0, 10.0, 9.9, 9.95), (9.95, 11.5, 9.4, 10.0)])
        t = rep.replay_one(rec(), b)
        self.assertEqual((t['exit'], t['why']), (9.5, 'stop'))
        self.assertEqual(t['pnl'], -50.0)
        b = minute_bars('2026-11-09 05:00', [(10.0, 10.0, 9.9, 9.95), (9.2, 9.3, 9.1, 9.2)])
        self.assertEqual(rep.replay_one(rec(), b)['exit'], 9.2)

    def test_fill_at_the_open_under_the_entry(self):
        b = minute_bars('2026-11-09 05:00', [(10.3, 10.4, 10.2, 10.3), (9.8, 10.0, 9.7, 9.9), (9.9, 11.0, 9.9, 11.0)])
        t = rep.replay_one(rec(), b)
        self.assertEqual((t['fill'], t['fill_time'][11:16]), (9.8, '05:01'))

    def test_time_stop_and_no_fill(self):
        rows = [(10.0, 10.05, 9.99, 10.0)] + [(10.1, 10.2, 10.0, 10.1)] * 70
        t = rep.replay_one(rec(), minute_bars('2026-11-09 05:00', rows))
        self.assertEqual((t['why'], t['exit'], t['exit_time'][11:16]), ('time stop', 10.1, '06:00'))
        late = minute_bars('2026-11-09 05:00', [(10.5, 10.6, 10.4, 10.5)] * 5 + [(10.0, 10.0, 9.0, 9.0)])
        self.assertIsNone(rep.replay_one(rec(), late))           # under the entry only after the 5 minute window

    def test_day_total_update_and_filters(self):
        b = {'AAA': minute_bars('2026-11-09 05:00', [(10.5, 10.6, 10.4, 10.5)] * 10 + [(10.2, 10.3, 9.95, 10.2),
                                                                                     (10.2, 11.5, 10.2, 11.2)]),
             'BBB': minute_bars('2026-11-09 06:00', [(5.0, 5.0, 4.9, 4.95), (4.95, 4.95, 4.5, 4.6)])}
        records = [rec(),                                                       # no fill
                   rec(time='2026-11-09T05:10:00-05:00', kind='update'),        # the update fills, target
                   rec(ticker='BBB', time='2026-11-09T06:00:00-05:00', entry=5.0, stop=4.8, target=5.5, shares=200,
                       would_refuse={'tech': 'x'}, would_place=False),
                   rec(ticker='CCC')]
        out = rep.replay_day(records, lambda s: (b.get(s), 'test' if s in b else 'none'))
        by = {r['ticker']: r for r in out['rows']}
        self.assertEqual((by['AAA']['result'], by['AAA']['kind'], by['AAA']['pnl']), ('filled', 'update', 100.0))
        self.assertEqual((by['BBB']['why'], by['BBB']['pnl']), ('stop', -40.0))
        self.assertEqual(by['CCC']['result'], 'no bars')
        self.assertEqual((out['trades'], out['total']), (2, 60.0))
        self.assertEqual(out['total_norm'], round(200.0 + 2000 * (4.8 / 5.0 - 1), 2))
        only = rep.replay_day(records, lambda s: (b.get(s), 'test'), placeable_only=True)
        self.assertEqual((only['trades'], only['total']), (1, 100.0))
        self.assertIn('day total: 2 trade(s)', rep.render('2026-11-09', Path('x'), out))

    def test_main_reads_the_mode_file_and_candles(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)
            path = pvs.path_for(TradePaths(data), 'paper', '2026-11-09')
            pvs.append(path, rec())
            cdir = data / 'patterns' / 'candles' / '2026-11-09'
            cdir.mkdir(parents=True)
            b = minute_bars('2026-11-09 05:00', [(10.2, 10.3, 9.98, 10.1), (10.1, 11.2, 10.0, 11.0)])
            b.index = b.index.tz_localize('America/New_York')
            b.index.name = 'Datetime'
            b.to_csv(cdir / 'AAA_1m.csv.gz', compression='gzip')
            import contextlib
            import io
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rep.main(['--day', '2026-11-09', '--data', str(data), '--no-fetch', '--json'])
            doc = json.loads(out.getvalue())
            self.assertEqual((doc['trades'], doc['total'], doc['rows'][0]['bars']), (1, 100.0, 'candles'))


class RecordFileTests(unittest.TestCase):
    def test_kind_dedupe(self):
        a = {'bar': '04:20', 'entry': 10.0, 'stop': 9.5}
        self.assertEqual(pvs.kind_for([], a), 'entry')
        self.assertEqual(pvs.kind_for([a], dict(a)), '')                          # the same bar
        self.assertEqual(pvs.kind_for([a], {**a, 'bar': '04:25'}), '')            # the same levels
        self.assertEqual(pvs.kind_for([a], {**a, 'bar': '04:25', 'entry': 10.2}), 'update')
        many = [a] + [{**a, 'kind': 'update'}] * pvs.MAX_UPDATES
        self.assertEqual(pvs.kind_for(many, {**a, 'bar': '05:00', 'entry': 11.0}), '')

    def test_file_out_of_the_ledger_globs(self):
        with tempfile.TemporaryDirectory() as tmp:
            tp = TradePaths(Path(tmp))
            p = pvs.path_for(tp, 'paper', datetime.date(2026, 11, 9))
            self.assertEqual(p, tp.mode_dir('paper') / 'pre_vwap_shadow' / '2026-11-09.jsonl')
            self.assertNotEqual(p, tp.ledger_file('paper', datetime.date(2026, 11, 9)))
            pvs.append(p, {'ticker': 'A', 'session': 'pre'})
            with p.open('a') as h:
                h.write('{torn')
            pvs.append(p, {'ticker': 'B', 'session': 'pre'})
            self.assertEqual([r['ticker'] for r in pvs.read(p)], ['A', 'B'])
            self.assertEqual(pvs.read(p, ticker='B')[0]['ticker'], 'B')
            from osa_sip import journal
            self.assertEqual(journal.ledgers(Path(tmp), '2026-11-09'), [])         # the journal never sees it


if __name__ == '__main__':
    unittest.main()
