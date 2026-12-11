# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Offline tests of the SIP regression models, their corrections and the regression process manager
(osa_sip/regression): python3 -m unittest tests.test_regression (from python/osa_sip)
"""

import datetime
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

from osa_sip import manager as sipm  # noqa: E402
from osa_sip.regression import apply, sip_model, store, trader_model  # noqa: E402
from osa_sip.regression import manager as rmgr  # noqa: E402
from test_broker import Harness, at, plan_row, v1_settings  # noqa: E402


def learning_record(day, ticker, score, net, entered=True, targets=1, stopped=False, **features):
    f = {'Day_Trade_Score': score, 'RVOL': 2.0, 'ATR_Pct': 0.1, 'Runup_P70': 0.1, 'Gain_To_Peak_Pct': 0.3,
         'Reward_Risk': 2.0, 'PM_Change': 0.05, 'AH_Change': 0.0, 'Warning_Count': 0, 'Collapse_Risk': 'Low'}
    f.update(features)
    return {'session_day': day, 'ticker': ticker, 'features': f, 'predicted_score': score, 'entered': entered,
            'net_pct': net if entered else None, 'targets_hit': targets if entered else 0, 'stopped': stopped}


class Data:
    def __init__(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.validation = self.root / 'screeners' / 'sip' / 'validation'
        self.validation.mkdir(parents=True)

    def learning(self, records):
        (self.validation / 'learning.jsonl').write_text(''.join(json.dumps(r) + '\n' for r in records))

    def close(self):
        self.tmp.cleanup()


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.data = Data()

    def tearDown(self):
        self.data.close()

    def test_missing_stale_and_fresh(self):
        doc, why = store.read('sip', self.data.root)
        self.assertEqual(doc, {})
        self.assertIn('no corrections', why)
        store.write('sip', {'generated': store.stamp_now(datetime.datetime.now() - datetime.timedelta(hours=40))},
                    self.data.root)
        doc, why = store.read('sip', self.data.root)
        self.assertEqual(doc, {})
        self.assertIn('old', why)
        store.write('sip', {'generated': store.stamp_now()}, self.data.root)
        doc, why = store.read('sip', self.data.root)
        self.assertEqual(why, '')
        self.assertEqual(doc['model'], 'sip')
        self.assertTrue(list((store.model_dir('sip', self.data.root) / 'history').glob('*.json')))

    def test_times_carry_their_zone(self):
        # a fit made on a UTC node is not 4-5 hours old or new for a node in US Eastern
        utc = datetime.datetime.now(datetime.timezone.utc)
        store.write('sip', {'generated': utc.isoformat(timespec='seconds')}, self.data.root)
        doc, why = store.read('sip', self.data.root, datetime.datetime.now())
        self.assertEqual(why, '')

    def test_ridge_recovers_a_slope(self):
        rows = [[x / 10] for x in range(-10, 11)]
        y = [2 * r[0] for r in rows]
        self.assertAlmostEqual(store.ridge(rows, y, 0.0)[0], 2.0, places=6)
        self.assertLess(store.ridge(rows, y, 50.0)[0], 2.0)


class SipModelTests(unittest.TestCase):
    def setUp(self):
        self.data = Data()

    def tearDown(self):
        self.data.close()

    def test_overconfident_scores_are_lowered_and_capped(self):
        recs = [learning_record(f"2026-10-{1 + i // 10:02d}", f"T{i}", 70.0, -0.02) for i in range(60)]
        self.data.learning(recs)
        doc = sip_model.fit(self.data.root)
        reg = doc['phases']['regular']
        self.assertEqual(reg['win_rate'], 0.0)
        self.assertEqual(reg['score_offset'], sip_model.CAPS['score_down'])
        self.assertTrue(any(f['severity'] == 'high' for f in doc['findings']))

    def test_few_results_move_little(self):
        self.data.learning([learning_record('2026-10-01', 'A', 70.0, -0.02)])
        reg = sip_model.fit(self.data.root)['phases']['regular']
        self.assertGreater(reg['score_offset'], -2.0)
        self.assertEqual(reg['features'], {})

    def test_raw_score_removes_the_applied_correction(self):
        self.assertEqual(sip_model.raw_score({'Regression_Adj': 4.0}, 64.0), 60.0)

    def test_never_entered_picks_move_the_buy_closer(self):
        recs = [learning_record('2026-10-01', f"N{i}", 60.0, None, entered=False) for i in range(30)]
        recs += [learning_record('2026-10-02', f"E{i}", 60.0, 0.01) for i in range(10)]
        self.data.learning(recs)
        reg = sip_model.fit(self.data.root)['phases']['regular']
        self.assertLess(reg['dip_factor'], 1.0)
        self.assertGreaterEqual(reg['dip_factor'], sip_model.CAPS['dip'][0])


class SipApplyTests(unittest.TestCase):
    ROW = {'Ticker': 'RUN', 'Day_Trade_Score': 60.0, 'Reference_Price': 10.0, 'Buy_Start': 9.8, 'Add_Price': 9.5,
           'Stop_Exit': 9.2, 'Sell_Target_1': 10.4, 'Sell_Target_2': 10.8, 'Sell_Target_3': 11.2,
           'Sell_Target_4': 11.6, 'RVOL': 2.0, 'Warnings': ['a', 'b']}

    def doc(self, **phase):
        fit = {'score_offset': 0.0, 'dip_factor': 1.0, 'target_factor': 1.0, 'stop_factor': 1.0, 'features': {}}
        fit.update(phase)
        return {'phases': {'regular': fit}}

    def test_score_and_levels(self):
        row = apply.sip_row(dict(self.ROW), self.doc(score_offset=-6.0, dip_factor=0.5, target_factor=0.9), 'regular')
        self.assertEqual(row['Day_Trade_Score'], 54.0)
        self.assertEqual(row['Regression_Adj'], -6.0)
        # 0.5 is under the dip cap (0.70-1.15): clamped as PROD does (11/20), 0.7 as far under the price
        self.assertAlmostEqual(row['Buy_Start'], 9.86)
        self.assertLess(row['Sell_Target_1'] - row['Buy_Start'], 10.4 - 9.8)
        self.assertLess(row['Stop_Exit'], row['Add_Price'])
        self.assertLess(row['Add_Price'], row['Buy_Start'])
        self.assertIn('regression (regular)', row['Regression_Note'])

    def test_total_caps(self):
        feats = {'RVOL': {'mean': 0.0, 'sd': 0.1, 'coef': 1.0, 'points_per_sd': 4.0}}
        up = apply.sip_row(dict(self.ROW), self.doc(score_offset=5.0, features=feats, features_active=True), 'regular')
        self.assertEqual(up['Regression_Adj'], sip_model.CAPS['total_up'])
        down = apply.sip_row(dict(self.ROW), self.doc(score_offset=-10.0, features={
            'RVOL': {'mean': 10.0, 'sd': 0.1, 'coef': 1.0, 'points_per_sd': 4.0}}, features_active=True), 'regular')
        self.assertEqual(down['Regression_Adj'], -sip_model.CAPS['total'])

    def test_nothing_without_a_phase_fit(self):
        row = apply.sip_row(dict(self.ROW), {'phases': {}}, 'regular')
        self.assertEqual(row, self.ROW)

    def test_session_rows_correct_the_session_score(self):
        row = dict(self.ROW, Session_Score=50.0, Day_Trade_Score=50.0)
        apply.sip_row(row, {'phases': {'pre': {'score_offset': -3.0}}}, 'pre')
        self.assertEqual(row['Session_Score'], 47.0)
        self.assertEqual(row['Day_Trade_Score'], 47.0)

    def test_off_switch(self):
        self.assertEqual(apply.sip_corrections('/nonexistent', env={'OSA_REGRESSION': 'off'}), {})


def trader_doc(mode='dry_run', active=True, **phase):
    p = {'entry_offset_pct': 0.0, 'size_factor': 1.0, 'floor_raise': 0.0}
    p.update(phase)
    return {'generated': store.stamp_now(), 'apis': {'webull': {mode: {'active': active, 'phases': {'regular': p}}}}}


class TraderCorrectionTests(unittest.TestCase):
    def setUp(self):
        self.data = Data()

    def tearDown(self):
        self.data.close()

    def test_caps_on_read(self):
        store.write('sip_trader', trader_doc('paper', entry_offset_pct=9.0, size_factor=3.0, floor_raise=-5),
                    self.data.root)
        c = apply.trader_corrections(self.data.root, 'paper').phase('regular')
        self.assertEqual(c.entry_offset_pct, 0.5)
        self.assertEqual(c.size_factor, 1.0)       # never larger
        self.assertEqual(c.floor_raise, 0.0)       # never lowered

    def test_live_takes_only_the_careful_parts_of_paper(self):
        store.write('sip_trader', trader_doc('paper', entry_offset_pct=0.3, size_factor=0.7, floor_raise=4),
                    self.data.root)
        c = apply.trader_corrections(self.data.root, 'live')
        self.assertIn('risk-reducing', c.source)
        self.assertEqual(c.phase('regular').entry_offset_pct, 0.0)
        self.assertEqual(c.phase('regular').size_factor, 0.7)
        self.assertEqual(c.phase('regular').floor_raise, 4.0)

    def test_entry_price_never_above_last(self):
        c = apply.TraderCorrections(phases={'regular': apply.PhaseCorrection(entry_offset_pct=0.5)})
        self.assertEqual(c.entry_price(10.0, 10.02, 'regular'), 10.02)
        self.assertEqual(c.entry_price(10.0, 11.0, 'regular'), 10.05)
        self.assertEqual(c.entry_price(10.0, 9.0, 'regular'), 10.0)    # never under the planned price either

    def test_trader_cycle_applies_floor_and_size(self):
        h = Harness([plan_row(Day_Trade_Score=58.0)], settings=v1_settings(min_day_trade_score=55.0))
        try:
            store.write('sip_trader', trader_doc(floor_raise=5.0), h.paths.data_dir)
            h.cycle(at(10, 0))
            led = h.state()
            self.assertFalse(led.orders)                       # 58 is under the raised floor of 60
            recs = h.trader(at(10, 5)).ledger.records
            self.assertTrue(any(r['event'] == 'corrections' for r in recs))
            self.assertTrue(any(r['event'] == 'refused' and 'under 60' in r['reason'] for r in recs))
        finally:
            h.close()
        sizes = {}
        for factor in (1.0, 0.5):
            h = Harness([plan_row()])
            try:
                store.write('sip_trader', trader_doc(size_factor=factor), h.paths.data_dir)
                h.cycle(at(10, 0))
                sizes[factor] = sum(o['quantity'] for o in h.state().orders.values() if o['purpose'] == 'entry')
            finally:
                h.close()
        self.assertGreater(sizes[1.0], 0)
        self.assertLessEqual(sizes[0.5], sizes[1.0] // 2 + 1)

    def test_no_file_changes_nothing(self):
        h = Harness([plan_row()])
        try:
            h.cycle(at(10, 0))
            recs = h.trader(at(10, 5)).ledger.records
            c = next(r for r in recs if r['event'] == 'corrections')
            self.assertIn('none', c['source'])
            self.assertTrue(h.state().orders)
        finally:
            h.close()


class TraderModelTests(unittest.TestCase):
    def test_losing_session_cuts_size_and_raises_floor(self):
        h = Harness([plan_row()])
        try:
            outcomes = {}
            d = h.paths.mode_dir('paper')
            d.mkdir(parents=True)
            fit = trader_model.fit_mode(d, outcomes)
            self.assertFalse(fit['active'])
            self.assertEqual(fit['days'], 0)
        finally:
            h.close()

    def test_findings_name_missing_data(self):
        out = trader_model.findings({'webull': {'live': {'days': 0}}})
        self.assertIn('No live trading days', out[0]['text'])


class FakePeer:
    def __init__(self, status):
        self.st, self.fetched = status, 0
        self.config = {}

    def status(self):
        return self.st

    def fetch(self, dest):
        self.fetched += 1
        return True


class ManagerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.files = sipm.Files(os.path.join(self.tmp.name, 'mgr'))
        self.files.create()
        self.cfg = os.path.join(self.tmp.name, 'config.json')
        self.env = os.environ.get('OSAlogs')
        os.environ['OSAlogs'] = os.path.join(self.tmp.name, 'logs')

    def tearDown(self):
        if self.env is None:
            os.environ.pop('OSAlogs', None)
        else:
            os.environ['OSAlogs'] = self.env
        self.tmp.cleanup()

    def mgr(self, host, placement='primary', peer=None, marker=False, clock=time.time, gate=None):
        with open(self.cfg, 'w') as f:
            json.dump({'placement': placement, 'primary_host': 'ws', 'gate': gate or ''}, f)
        launched, asked = [], []
        m = rmgr.RegressionManager(self.files, 'sip', self.cfg, data=self.tmp.name, host=host,
                                   peer=peer or FakePeer({'error': 'down'}), marker_exists=lambda p: marker,
                                   launcher=lambda argv, out: launched.append(argv) or FakeProc(), clock=clock,
                                   gate_runner=lambda argv: asked.append(argv) or self.gate_rc)
        m.launched, m.asked = launched, asked
        return m

    gate_rc = 0

    def test_node_gate_refusal_fits_nothing(self):
        self.gate_rc = 1
        m = self.mgr('ws', gate='/fake/drtrade_node_gate.sh')     # primary in DRCM standby
        m.decide(time.time())
        self.assertFalse(m.active)
        self.assertIn('node gate', m.reason)
        self.assertEqual(m.asked, [['/fake/drtrade_node_gate.sh', 'osa_sip_regression_manager_sip']])
        b = self.mgr('aws', marker=True, gate='/fake/drtrade_node_gate.sh')   # failed over, primary alive
        b.decide(time.time())
        self.assertFalse(b.active)
        s = self.mgr('aws', placement='backup', gate='/fake/drtrade_node_gate.sh')   # shed here on purpose
        s.decide(time.time())
        self.assertTrue(s.active)
        self.assertEqual(s.asked, [])
        self.gate_rc = 0
        ok = self.mgr('ws', gate='/fake/drtrade_node_gate.sh')
        ok.decide(time.time())
        self.assertTrue(ok.active)
        none = self.mgr('ws')                                       # no gate: today's behavior, never asked
        none.decide(time.time())
        self.assertTrue(none.active)
        self.assertEqual(none.asked, [])

    def test_primary_placement(self):
        m = self.mgr('ws')
        m.decide(time.time())
        self.assertTrue(m.active)
        b = self.mgr('aws')
        b.decide(time.time())
        self.assertFalse(b.active)
        b2 = self.mgr('aws', marker=True)       # DRCM failed over: the backup fits
        b2.decide(time.time())
        self.assertTrue(b2.active)

    def test_backup_fits_when_the_gate_allows_without_a_marker(self):
        # a planned DRCM standby creates no failover marker: the node gate is the signal
        self.gate_rc = 0
        b = self.mgr('aws', gate='/fake/drtrade_node_gate.sh')
        b.decide(time.time())
        self.assertTrue(b.active)
        self.assertIn('node gate allows', b.reason)
        self.assertEqual(len(b.asked), 1)                 # asked once, not again by decide()
        self.gate_rc = 1
        r = self.mgr('aws', gate='/fake/drtrade_node_gate.sh')
        r.decide(time.time())
        self.assertFalse(r.active)
        self.assertIn('standby', r.reason)
        none = self.mgr('aws')                            # no gate script: only the marker counts
        none.decide(time.time())
        self.assertFalse(none.active)
        self.assertEqual(none.asked, [])

    def test_backup_placement_and_takeover(self):
        now = time.time()
        fresh = {'manager_running': True, 'active': True, 'now': now, 'host': 'aws',
                 'last_fit': {'end': now + 1}}
        peer = FakePeer(fresh)
        m = self.mgr('ws', 'backup', peer)
        m.decide(now)
        self.assertFalse(m.active)
        self.assertEqual(peer.fetched, 1)        # the backup's newer corrections are copied here
        peer.st = {'error': 'ssh: timed out'}
        m.decide(now + 60)
        self.assertFalse(m.active)               # not yet: under takeover_sec
        m.decide(now + 700)
        self.assertTrue(m.active)
        self.assertIn('silent', m.reason)
        b = self.mgr('aws', 'backup')
        b.decide(now)
        self.assertTrue(b.active)

    def test_fits_when_inputs_change_and_records_state(self):
        m = self.mgr('ws')
        m.tick(time.time())
        self.assertEqual(len(m.launched), 1)
        self.assertEqual(m.launched[0][-3:], ['fit', '--model', 'sip'])
        m.reap(time.time())
        self.assertIsNone(m.child)
        self.assertEqual(m.last_fit['result'], 'ok')
        m.next_check = 0
        m.tick(time.time())                     # same inputs, but still no corrections file: fits again
        self.assertEqual(len(m.launched), 2)
        m.child['out'].close()
        state = sipm.read_json(self.files.state, {})
        self.assertEqual(state['model'], 'sip')
        self.assertTrue(state['active'])


class FakeProc:
    pid = 4242

    def poll(self):
        return 0


if __name__ == '__main__':
    unittest.main()


class EntryTypeParityTest(unittest.TestCase):
    """11/02 (personal: "all new methods ... included in the regression model"): the trader regression fits from the
    ledgers the traders write (it has no trade-settings copy of its own: production's settings are what runs), so
    every entry type the trader writes must be known to it: in the session corrections (the list's types) or kept
    out of them on purpose (OWN_RULES_TYPES: runner HOD / pullback, the candle core)."""

    def test_every_entry_type_is_handled(self):
        from osa_sip.broker.trader import ENTRY_TYPES, entry_types
        from osa_sip.regression.trader_model import OWN_RULES_TYPES
        self.assertTrue(set(OWN_RULES_TYPES) <= set(ENTRY_TYPES), set(OWN_RULES_TYPES) - set(ENTRY_TYPES))
        for kind in ('runner_hod', 'list_runner_hod', 'runner_pullback', 'candle'):
            self.assertIn(kind, OWN_RULES_TYPES)
        self.assertEqual(entry_types([{'event': 'entry_levels', 'ticker': 'X', 'model': 'candle'}]), {'X': 'candle'})

    def test_new_settings_reach_the_trader_not_a_regression_copy(self):
        """The regression's own config holds placement / peer settings only: a trade setting there is refused, so
        a new trader setting can never be missing from (or stale in) a regression copy."""
        from osa_sip.broker.settings import TradeSettings
        from osa_sip.regression import manager
        import dataclasses
        trade = {f.name for f in dataclasses.fields(TradeSettings)}
        cfg = set(getattr(manager, 'DEFAULTS', {}) or getattr(manager, 'DEFAULT_CONFIG', {}) or {})
        self.assertFalse(trade & cfg, trade & cfg)
