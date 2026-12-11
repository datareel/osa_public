# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The forecast cone's entry check (osa_sip/broker/cone_gate.py and Trader._cone_check):
python3 -m unittest tests.test_cone_gate (from python/osa_sip). Offline: the dry-run broker, a cone file written here.
"""

from __future__ import annotations

import dataclasses
import datetime
import json
import os
import sys
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

from osa_sip.broker import cone_gate as cg  # noqa: E402
from osa_sip.broker.planner import OrderIntent  # noqa: E402
from osa_sip.broker.settings import TradeConfigError, TradeSettings  # noqa: E402
from test_broker import DAY, Harness, at, plan_row, v1_settings  # noqa: E402

STAMP = DAY.strftime('%Y%m%d') + '_093500'
NOW = at(9, 40)


def pick(ticker='RUN', p_t1=0.10, q90=10.0, t1=10.4, stop=9.2, baseline=False, cut60=True):
    hz = {'5': {'cut': False, 'q10': 9.6, 'q25': 9.7, 'q50': 9.8, 'q75': 9.85, 'q90': 9.9},
          '15': {'cut': False, 'q10': 9.5, 'q25': 9.65, 'q50': 9.8, 'q75': 9.9, 'q90': 9.95},
          '30': {'cut': False, 'q10': 9.4, 'q25': 9.6, 'q50': 9.8, 'q75': 9.9, 'q90': q90},
          '60': {'cut': True} if cut60 else {'cut': False, 'q10': 9.0, 'q25': 9.5, 'q50': 9.8, 'q75': 10.5,
                                             'q90': 11.0}}
    return {'ticker': ticker, 'session': 'regular', 'origin_time': f'{DAY} 09:35', 'origin_price': 9.8,
            'baseline': baseline, 'horizons': hz, 'p_t1_first': p_t1, 'p_new_high': 0.2, 'worst_dip_pct': 3.0,
            'window_min': 60, 'levels': {'buy_start': 9.8, 't1': t1, 't2': 10.8, 't3': None, 'stop': stop}}


def doc(picks=None, day=str(DAY), phase='regular', stamp=STAMP, baseline=False, mtime=None):
    d = {'stamp': stamp, 'day': day, 'phase': phase, 'model_version': 'forecast-test', 'baseline': baseline,
         'picks': [pick()] if picks is None else picks}
    if mtime is not None:
        d['_mtime'] = mtime
    return d


def s(**over):
    return dataclasses.replace(TradeSettings(), **{'cone_mode': 'on', **over})


def decide(d, row=None, entry=9.8, settings=None, phase='regular', plan_mtime=None, ticker='RUN'):
    return cg.decide(d, ticker, row or plan_row(), entry, settings or s(), NOW, str(DAY), phase, plan_mtime)


def intent(q=50, price=9.8):
    return OrderIntent(ticker='RUN', leg='b1', side='BUY', order_type='LIMIT', quantity=q, client_order_id='x',
                       limit_price=price)


class DecideTests(unittest.TestCase):
    def test_off_reads_nothing(self):
        self.assertEqual(decide(doc(), settings=s(cone_mode='off')).decision, cg.NO_CONE)

    def test_skip_needs_both_signs_by_default(self):
        d = decide(doc())                               # odds 0.10 < 0.20, q90 10.0 < T1 10.4, upside 0.2 < risk 0.6
        self.assertEqual(d.decision, cg.SKIP)
        self.assertEqual(d.numbers['horizon_min'], 30)
        self.assertAlmostEqual(d.numbers['breakeven'], 0.5)
        self.assertEqual(decide(doc([pick(p_t1=0.35)])).decision, cg.NONE)     # band weak, odds fine
        self.assertEqual(decide(doc([pick(q90=10.5)])).decision, cg.NONE)      # odds weak, band reaches T1

    def test_rules(self):
        self.assertEqual(decide(doc([pick(p_t1=0.35)]), settings=s(cone_skip_rule='band')).decision, cg.SKIP)
        self.assertEqual(decide(doc([pick(q90=10.5)]), settings=s(cone_skip_rule='odds')).decision, cg.SKIP)
        self.assertEqual(decide(doc([pick(q90=10.5)]), settings=s(cone_skip_rule='either')).decision, cg.SKIP)
        self.assertEqual(decide(doc([pick(p_t1=0.35, q90=10.5)]), settings=s(cone_skip_rule='either')).decision,
                         cg.NONE)

    def test_odds_floor_is_never_above_break_even(self):
        # T1 far away (break-even 0.6 / 3.6 = 0.17): odds 0.18 are under 0.20 but over the break-even
        row = plan_row(Sell_Target_1=12.8)
        d = decide(doc([pick(p_t1=0.18, t1=12.8)]), row=row, settings=s(cone_skip_rule='odds'))
        self.assertEqual(d.decision, cg.NONE)
        d = decide(doc([pick(p_t1=0.15, t1=12.8)]), row=row, settings=s(cone_skip_rule='odds'))
        self.assertEqual(d.decision, cg.SKIP)

    def test_odds_unused_when_the_levels_changed(self):
        row = plan_row(Sell_Target_1=11.0)              # the cone's T1 was 10.4
        d = decide(doc(), row=row, settings=s(cone_skip_rule='odds'))
        self.assertEqual(d.decision, cg.NONE)
        self.assertFalse(d.numbers['levels_match'])

    def test_horizon_falls_back_under_the_session_cut(self):
        p = pick()
        p['horizons']['30'] = {'cut': True}
        d = decide(doc([p]))
        self.assertEqual(d.numbers['horizon_min'], 15)
        d = decide(doc([pick(cut60=False)]), settings=s(cone_horizon_min=60))
        self.assertEqual((d.numbers['horizon_min'], d.decision), (60, cg.NONE))   # q90 11.0 reaches T1

    def test_no_cone_cases(self):
        for d, why in ((None, 'no cone file'),
                       (doc(day='2026-10-20'), 'not 2026-10-21'),
                       (doc(phase='pre'), 'session'),
                       (doc(baseline=True), 'baseline'),
                       (doc(picks=[pick(baseline=True)]), 'baseline'),
                       (doc(stamp=DAY.strftime('%Y%m%d') + '_090000'), 'min old'),
                       (doc(stamp=DAY.strftime('%Y%m%d') + '_100000'), 'after now'),
                       (doc(picks=[pick('OTHER')]), 'not in the cone')):
            r = decide(d)
            self.assertEqual(r.decision, cg.NO_CONE, why)
            self.assertIn(why, r.reason)
        r = decide(doc(mtime=1000.0), plan_mtime=1005.0)     # the list is newer than the cone: last run's cone
        self.assertEqual(r.decision, cg.NO_CONE)
        self.assertIn('older than the current list', r.reason)
        self.assertEqual(decide(doc(mtime=1005.0), plan_mtime=1004.5).decision, cg.SKIP)
        r = decide(doc(), row=plan_row(Stop_Exit=9.9))       # no long plan (stop over the buy)
        self.assertEqual(r.decision, cg.NO_CONE)

    def test_shadow_decides_the_same(self):
        self.assertEqual(decide(doc(), settings=s(cone_mode='shadow')).decision, cg.SKIP)

    def test_reduce(self):
        st = s(cone_reduce_p_t1=0.40, cone_reduce_factor=0.5)
        d = decide(doc([pick(p_t1=0.30)]), settings=st)
        self.assertEqual((d.decision, d.size_factor), (cg.REDUCE, 0.5))
        self.assertEqual(decide(doc([pick(p_t1=0.30)]), settings=s(cone_reduce_p_t1=0.40)).decision, cg.NONE)  # f 1
        self.assertEqual(decide(doc([pick(p_t1=0.45)]), settings=st).decision, cg.NONE)


class TwoTierTests(unittest.TestCase):
    """cone_reduce_low_*: a second, lower odds tier; the smaller factor wins; never above 1 (never more size)."""

    def st(self, **over):
        return s(cone_reduce_p_t1=0.55, cone_reduce_factor=0.75, cone_reduce_low_p_t1=0.35, cone_reduce_low_factor=0.5,
                 **over)

    def test_tiers(self):
        for p, f, act in ((0.30, 0.5, 'reduce'), (0.45, 0.75, 'reduce'), (0.60, 1.0, 'none')):
            d = decide(doc([pick(p_t1=p, q90=10.6)]), settings=self.st())
            self.assertEqual((d.size_factor, d.action), (f, act), p)
            self.assertLessEqual(d.size_factor, 1.0)
            self.assertEqual(d.record('RUN', 'on')['size_factor'], f)

    def test_smaller_factor_wins_even_when_the_tiers_are_swapped(self):
        st = s(cone_reduce_p_t1=0.35, cone_reduce_factor=0.5, cone_reduce_low_p_t1=0.55, cone_reduce_low_factor=0.75)
        self.assertEqual(decide(doc([pick(p_t1=0.30, q90=10.6)]), settings=st).size_factor, 0.5)
        self.assertEqual(decide(doc([pick(p_t1=0.45, q90=10.6)]), settings=st).size_factor, 0.75)

    def test_defaults_change_nothing(self):
        d = decide(doc([pick(p_t1=0.30, q90=10.6)]))
        self.assertEqual((d.decision, d.size_factor, d.new_t1, d.action), (cg.NONE, 1.0, None, 'none'))

    def test_no_reduce_without_the_plan_odds(self):
        d = decide(doc([pick(p_t1=0.30, q90=10.6)]), row=plan_row(Sell_Target_1=11.0), settings=self.st())
        self.assertEqual(d.size_factor, 1.0)          # levels changed: the odds are not the plan's

    def test_quantities_never_grow(self):
        ins = [intent(51), intent(7, 9.5)]
        for f in (0.5, 0.75, 0.999, 1.0):
            out, _ = cg.apply(cg.ConeDecision(cg.REDUCE, 'r', size_factor=f), ins, 'on')
            self.assertTrue(all(o.quantity <= i.quantity for o, i in zip(out, ins)))
            self.assertLessEqual(sum(o.quantity for o in out), sum(i.quantity for i in ins))


class TightenTests(unittest.TestCase):
    """cone_t1_band: Sell 1 down to the band top, never under entry + cone_t1_min_r x risk, never up, stop kept.
    plan_row: buy 9.80, stop 9.20 (risk 0.60), T1 10.40; pick 30 min q75 9.9, q90 10.0."""

    def test_q90_moves_t1_down_to_the_band(self):
        d = decide(doc([pick(p_t1=0.6)]), settings=s(cone_t1_band='q90'))
        self.assertEqual((d.decision, d.action, d.new_t1), (cg.TIGHTEN, 'tighten', 10.0))
        rec = d.record('RUN', 'on')
        self.assertEqual((rec['action'], rec['new_t1'], rec['t1']), ('tighten', 10.0, 10.4))
        row = plan_row()
        new = cg.apply_row(d, row, 9.8, 'on')
        self.assertEqual(new['Sell_Target_1'], 10.0)
        self.assertEqual({k: v for k, v in new.items() if k != 'Sell_Target_1'},
                         {k: v for k, v in row.items() if k != 'Sell_Target_1'})    # the stop and buy untouched
        self.assertEqual(row['Sell_Target_1'], 10.4)                               # the original untouched

    def test_floor_at_entry_plus_min_r(self):
        d = decide(doc([pick(p_t1=0.6)]), settings=s(cone_t1_band='q80'))       # q80 9.93 under 9.8 + 0.25 x 0.6
        self.assertEqual(d.new_t1, 9.95)
        self.assertGreaterEqual(d.new_t1, 9.8 + 0.25 * 0.6 - 1e-9)
        d = decide(doc([pick(p_t1=0.6)]), settings=s(cone_t1_band='q75', cone_t1_min_r=0.5))
        self.assertEqual(d.new_t1, 10.1)
        d = decide(doc([pick(p_t1=0.6)]), settings=s(cone_t1_band='q90', cone_t1_min_r=1.0))   # floor = T1
        self.assertIsNone(d.new_t1)
        self.assertEqual(d.decision, cg.NONE)

    def test_q80_is_between_q75_and_q90(self):
        top = cg._band_top({'q75': 9.9, 'q90': 10.0}, 'q80')
        self.assertTrue(9.9 < top < 10.0)

    def test_never_up_and_never_at_or_under_the_entry(self):
        self.assertIsNone(decide(doc([pick(p_t1=0.6, q90=10.6)]), settings=s(cone_t1_band='q90')).new_t1)
        self.assertIsNone(decide(doc([pick(p_t1=0.6, q90=10.4)]), settings=s(cone_t1_band='q90')).new_t1)
        p = pick(p_t1=0.6, q90=9.7)
        p['horizons']['30']['q75'] = 9.6
        d = decide(doc([p]), settings=s(cone_t1_band='q90', cone_t1_min_r=0.0))
        self.assertIsNone(d.new_t1)                      # the band at / under the entry: Sell 1 stays

    def test_apply_row_refuses_a_forged_decision(self):
        row = plan_row()
        for bad in (10.4, 10.9, 9.8, 9.0, None):
            d = cg.ConeDecision(cg.TIGHTEN, 'x', new_t1=bad)
            self.assertIs(cg.apply_row(d, row, 9.8, 'on'), row, bad)
        d = cg.ConeDecision(cg.TIGHTEN, 'x', new_t1=10.0)
        for mode in ('shadow', 'off'):
            self.assertIs(cg.apply_row(d, row, 9.8, mode), row)
        self.assertIs(cg.apply_row(cg.ConeDecision(cg.SKIP, 'x', new_t1=10.0), row, 9.8, 'on'), row)

    def test_runner_rows_keep_their_plan(self):
        d = decide(doc([pick(p_t1=0.6)]), row=plan_row(Exit_Plan='runner'), settings=s(cone_t1_band='q90'))
        self.assertIsNone(d.new_t1)

    def test_a_skip_wins(self):
        d = decide(doc(), settings=s(cone_t1_band='q90'))
        self.assertEqual((d.decision, d.action), (cg.SKIP, 'skip'))

    def test_reduce_and_tighten_together(self):
        d = decide(doc([pick(p_t1=0.30)]), settings=s(cone_t1_band='q90', cone_reduce_p_t1=0.5,
                                                         cone_reduce_factor=0.75))
        self.assertEqual((d.decision, d.action, d.size_factor, d.new_t1), (cg.REDUCE, 'reduce+tighten', 0.75, 10.0))
        self.assertEqual(cg.apply_row(d, plan_row(), 9.8, 'on')['Sell_Target_1'], 10.0)

    def test_shadow_band_sign_is_a_log_only(self):
        p = pick(p_t1=0.6, q90=11.2)                    # q90 11.2 = T1 10.4 + 1.33R
        st = s(cone_band_above_t1_r=1.0)
        d = decide(doc([p]), settings=st)
        self.assertEqual((d.decision, d.action, d.size_factor, d.new_t1), (cg.NONE, cg.SHADOW_BAND, 1.0, None))
        self.assertEqual(d.record('RUN', 'on')['q90_over_t1_r'], 1.33)
        ins, row = [intent()], plan_row()
        self.assertEqual(cg.apply(d, ins, 'on'), (ins, ''))
        self.assertIs(cg.apply_row(d, row, 9.8, 'on'), row)
        self.assertEqual(decide(doc([pick(p_t1=0.6, q90=10.9)]), settings=st).action, 'none')   # 0.83R: no sign


class ApplyBoundTests(unittest.TestCase):
    def test_skip_only_when_on(self):
        d = cg.ConeDecision(cg.SKIP, 'cone (both): x')
        ins = [intent()]
        self.assertEqual(cg.apply(d, ins, 'on'), (ins, 'cone (both): x'))
        self.assertEqual(cg.apply(d, ins, 'shadow'), (ins, ''))
        self.assertEqual(cg.apply(d, ins, 'off'), (ins, ''))

    def test_reduce_never_adds_and_never_moves_a_price(self):
        ins = [intent(51, 9.8), intent(30, 9.5)]
        out, why = cg.apply(cg.ConeDecision(cg.REDUCE, 'r', size_factor=0.5), ins, 'on')
        self.assertEqual(why, '')
        self.assertEqual([i.quantity for i in out], [25, 15])
        self.assertEqual([i.limit_price for i in out], [9.8, 9.5])
        self.assertEqual([i.quantity for i in ins], [51, 30])          # the originals untouched
        out, _ = cg.apply(cg.ConeDecision(cg.REDUCE, 'r', size_factor=3.0), ins, 'on')    # clamped to 1
        self.assertEqual([i.quantity for i in out], [51, 30])
        out, why = cg.apply(cg.ConeDecision(cg.REDUCE, 'r', size_factor=0.01), [intent(10)], 'on')
        self.assertIn('rounds to 0', why)
        self.assertEqual(cg.apply(cg.ConeDecision(cg.REDUCE, 'r', size_factor=0.5), ins, 'shadow'), (ins, ''))

    def test_none_and_no_cone_change_nothing(self):
        ins = [intent()]
        for dec in (cg.NONE, cg.NO_CONE):
            self.assertEqual(cg.apply(cg.ConeDecision(dec, 'x', size_factor=0.1), ins, 'on'), (ins, ''))


class SettingsTests(unittest.TestCase):
    def test_defaults_off(self):
        t = TradeSettings()
        self.assertEqual((t.cone_mode, t.cone_skip_rule, t.cone_skip_p_t1, t.cone_horizon_min, t.cone_reduce_factor),
                         ('off', 'both', 0.20, 30, 1.0))
        self.assertEqual(cg.validate(t), '')
        self.assertEqual((t.cone_reduce_low_p_t1, t.cone_reduce_low_factor, t.cone_t1_band, t.cone_band_above_t1_r),
                         (0.0, 1.0, 'off', 0.0))

    def test_validation(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            for bad in ({'cone_mode': 'yes'}, {'cone_skip_rule': 'any'}, {'cone_reduce_factor': 1.5},
                        {'cone_skip_p_t1': -0.1}, {'cone_max_age_min': -1}):
                p = Path(d) / 'trade_settings.json'
                p.write_text(json.dumps(bad))
                with self.assertRaises(TradeConfigError, msg=str(bad)):
                    TradeSettings.load(p)
            for bad in ({'cone_t1_band': 'q50'}, {'cone_reduce_low_factor': 1.5}, {'cone_reduce_low_p_t1': 2},
                        {'cone_t1_min_r': -0.1}, {'cone_band_above_t1_r': -1}, {'cone_t1_horizon_min': -5}):
                p = Path(d) / 'trade_settings.json'
                p.write_text(json.dumps(bad))
                with self.assertRaises(TradeConfigError, msg=str(bad)):
                    TradeSettings.load(p)
            p.write_text(json.dumps({'cone_mode': 'shadow', 'cone_skip_p_t1': 0.15}))
            self.assertEqual(TradeSettings.load(p).cone_mode, 'shadow')


class TraderHookTests(unittest.TestCase):
    """The Harness trader (dry run, plan_row RUN: buy 9.80, stop 9.20, T1 10.40) with a cone file beside its list."""

    def setUp(self):
        self.h = None

    def tearDown(self):
        if self.h:
            self.h.close()

    def run_with(self, mode, d, **over):
        self.h = Harness(settings=v1_settings(cone_mode=mode, **over))
        if d is not None:
            path = Path(self.h.tmp.name) / 'screeners' / 'sip' / 'reports' / 'forecast' / cg.LATEST
            path.parent.mkdir(parents=True, exist_ok=True)
            time.sleep(0.01)
            path.write_text(json.dumps({**d, 'phase': self.h.trader(NOW).phase or d['phase']}))
            t = os.path.getmtime(self.h.plan) + 2
            os.utime(path, (t, t))
        out = self.h.cycle(NOW)
        recs = self.h.trader(NOW).ledger.records
        return out, [r for r in recs if r['event'] == 'cone'], recs

    def placed(self):
        return sum(1 for c in self.h.broker.calls if c[0] == 'place')

    def test_on_skips_the_entry(self):
        out, cone, recs = self.run_with('on', doc())
        self.assertEqual(self.placed(), 0)
        self.assertEqual([c['decision'] for c in cone], ['skip'])
        self.assertEqual(cone[0]['p_t1_first'], 0.1)
        ref = [r for r in recs if r['event'] == 'refused']
        self.assertIn('cone (both)', ref[-1]['reason'])

    def test_shadow_logs_and_enters(self):
        out, cone, _ = self.run_with('shadow', doc())
        self.assertIn('entered RUN', out)
        self.assertEqual(self.placed(), 1)
        self.assertEqual([(c['decision'], c['effect']) for c in cone], [('skip', 'none (shadow)')])

    def test_off_reads_nothing(self):
        out, cone, _ = self.run_with('off', doc())
        self.assertIn('entered RUN', out)
        self.assertEqual(cone, [])

    def test_missing_cone_enters(self):
        out, cone, _ = self.run_with('on', None)
        self.assertIn('entered RUN', out)
        self.assertEqual([c['decision'] for c in cone], ['no_cone'])

    def test_weak_cone_reduces(self):
        out, cone, _ = self.run_with('on', doc([pick(p_t1=0.30)]), cone_reduce_p_t1=0.40, cone_reduce_factor=0.5)
        self.assertIn('entered RUN (full, 25 sh)', out)      # 51 shares at full size
        self.assertEqual(cone[0]['decision'], 'reduce')

    def test_strong_cone_changes_nothing(self):
        out, cone, _ = self.run_with('on', doc([pick(p_t1=0.6, q90=10.6)]))
        self.assertIn('entered RUN (full, 51 sh)', out)
        self.assertEqual(cone[0]['decision'], 'none')

    def levels(self, recs):
        return [r['levels'] for r in recs if r['event'] == 'entry_levels'][-1]

    def test_tighten_lowers_the_recorded_t1_only(self):
        out, cone, recs = self.run_with('on', doc([pick(p_t1=0.6)]), cone_t1_band='q90')
        self.assertIn('entered RUN (full, 51 sh)', out)       # the size untouched
        self.assertEqual((cone[0]['action'], cone[0]['new_t1']), ('tighten', 10.0))
        lv = self.levels(recs)
        self.assertEqual((lv['Sell_Target_1'], lv['Stop_Exit'], lv['Buy_Start']), (10.0, 9.2, 9.8))

    def test_tighten_in_shadow_changes_nothing(self):
        out, cone, recs = self.run_with('shadow', doc([pick(p_t1=0.6)]), cone_t1_band='q90')
        self.assertEqual((cone[0]['action'], cone[0]['effect']), ('tighten', 'none (shadow)'))
        self.assertEqual(self.levels(recs)['Sell_Target_1'], 10.4)

    def test_every_entry_gets_one_cone_line_with_an_action(self):
        out, cone, _ = self.run_with('on', doc([pick(p_t1=0.6, q90=11.2)]), cone_band_above_t1_r=1.0)
        self.assertIn('entered RUN (full, 51 sh)', out)
        self.assertEqual([(c['action'], c['size_factor']) for c in cone], [('shadow_band_above_t1', 1.0)])

    def test_one_line_per_cone_run_and_decision(self):
        self.run_with('shadow', doc())
        self.h.cycle(at(9, 41))
        cone = [r for r in self.h.trader(NOW).ledger.records if r['event'] == 'cone']
        self.assertEqual(len(cone), 1)


class InternalRootTests(unittest.TestCase):
    """The cone reads and writes the internal twin root the C++ run writes (var/internal since 11/02n)."""

    def test_var_internal_wins(self):
        import tempfile
        from osa_sip.forecast import spec
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(spec.internal_root(d), os.path.join(d, 'var', 'internal'))     # neither: the new one
            os.makedirs(os.path.join(d, 'proc', 'internal'))
            self.assertEqual(spec.internal_root(d), os.path.join(d, 'proc', 'internal'))    # only the old one
            os.makedirs(os.path.join(d, 'var', 'internal'))
            self.assertEqual(spec.internal_root(d), os.path.join(d, 'var', 'internal'))
            self.assertEqual(spec.list_paths(d, 'pre')[0],
                             os.path.join(d, 'var', 'internal', 'screeners', 'sip', 'reports', 'sip_daytrade_top10_pre.csv'))
            self.assertEqual(spec.forecast_dir(d), os.path.join(d, 'var', 'internal', 'screeners', 'sip', 'reports',
                                                                 'forecast'))

    def test_trader_finds_the_cone_in_var_internal(self):
        import tempfile
        from osa_sip.storage import full_path
        with tempfile.TemporaryDirectory() as d:
            twin = Path(d, 'var', 'internal', 'screeners', 'sip', 'reports', 'forecast', cg.LATEST)
            twin.parent.mkdir(parents=True)
            twin.write_text('{}')
            self.assertEqual(full_path(cg.cone_path(Path(d) / 'screeners' / 'sip' / 'reports')), twin)


if __name__ == '__main__':
    unittest.main()
