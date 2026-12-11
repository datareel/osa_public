# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The plan sanity guard (11/07): a long plan must have 0 < stop < buy < Target 1 <= Target 2, or the row gets no plan.
  daytrade.plan_problem / plan / session_levels / no_plan and their C++ twins (cpp/osa_sip_run/sip_run_daytrade.h,
  checked byte for byte through osa_sip_run --plan-check), the swing levels (signals.plan) and the trader's own
  check before any long entry (broker/planner.invalid_plan, Trader._plan_refused: ledger event 'invalid_plan').
The 11/06 replay case: WFF's daily bars of 10/09-10/14 (52 -> 1,265 -> 4) left an ATR_14 of 36.70 on a 1.31 price.
"""

from __future__ import annotations

import json
import logging
import math
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

from osa_sip import daytrade, intraday, report, signals  # noqa: E402
from osa_sip.broker import planner  # noqa: E402
from osa_sip.config import Settings  # noqa: E402

from test_broker import Harness, at, v1_settings  # noqa: E402

from osa_sip import prod_bin  # noqa: E402
BINARY = prod_bin.prod_bin('osa_sip_run')
LOG = logging.getLogger('test_plan_sanity')

DIPS = {'Dip_P40': 0.04, 'Dip_P75': 0.08, 'Dip_P90': 0.12,
        'Runup_P50': 0.06, 'Runup_P70': 0.09, 'Runup_P85': 0.12, 'Runup_P95': 0.16}


def row(**over) -> dict:
    r = {'Ticker': 'AAA', 'Reference_Price': 20.0, 'Close': 20.0, 'ATR_14': 1.0, 'Day_Trade_Score': 60.0,
         'Collapse_Risk': 'Low', 'Direction': 'Bullish', **DIPS}
    r.update(over)
    return r


WFF = row(Ticker='WFF', Reference_Price=1.31, Close=1.14, ATR_14=36.70)
CDT = row(Ticker='CDT', Reference_Price=0.083, Close=0.083, ATR_14=11.76)
TIE = row(Ticker='TIE', Reference_Price=0.33, Close=0.33, ATR_14=0.004, Dip_P40=0.01, Dip_P75=0.012, Dip_P90=0.02,
          Runup_P50=0.005, Runup_P70=0.008, Runup_P85=0.01, Runup_P95=0.012)
GOOD = row(Ticker='GOOD')
PLANS = [WFF, CDT, TIE, GOOD, row(Ticker='NOP', Reference_Price=None, Close=None)]
SESSIONS = [{'row': {'Ticker': 'S1', 'PM_Last': 5.0, 'PM_Dip_Pct': 0.02, 'PM_Swing_Pct': 0.05}, 'phase': 'pre'},
            {'row': {'Ticker': 'S2', 'AH_Last': 0.33, 'AH_Dip_Pct': 0.001, 'AH_Swing_Pct': 0.001}, 'phase': 'post'},
            {'row': {'Ticker': 'S3', 'PM_Last': 0.05}, 'phase': 'pre'}]
SUB = row(Ticker='SUB', Reference_Price=0.0221, Close=0.0174, ATR_14=0.004)       # KPTI 11/10 after hours
SESSIONS_SUB = [{'row': {'Ticker': 'S4', 'AH_Last': 0.0221, 'AH_Dip_Pct': 0.08, 'AH_Swing_Pct': 0.10}, 'phase': 'post'},
                {'row': {'Ticker': 'S5', 'PM_Last': 0.0463, 'PM_Dip_Pct': 0.02, 'PM_Swing_Pct': 0.05}, 'phase': 'pre'}]
LIVE = [{'bars': [[0.0240, 0.0201, 0.0215], [0.0236, 0.0210, 0.0221]],
         'plan': {'Buy_Start': 0.0203, 'Add_Price': 0.0190, 'Stop_Exit': 0.0173, 'Sell_Target_1': 0.0224,
                  'Sell_Target_4': 0.0260}, 'mode': 'halfway', 'atr': None},
        {'bars': [[12.50, 11.90, 12.3456]], 'plan': {'Buy_Start': 12.0, 'Add_Price': 11.8, 'Stop_Exit': 11.5,
                                                     'Sell_Target_1': 12.9}, 'mode': 'atr', 'atr': 0.4}]
MONEY = [0.0221, 0.02, 0.9999, 1.0, 12.3456, 1234.5, -0.5, None]
PLANS.append(SUB)
SESSIONS.extend(SESSIONS_SUB)
PROBLEMS = [{'levels': {'Buy_Start': 1.0, 'Add_Price': 0.9, 'Stop_Exit': 0.8, 'Sell_Target_1': 1.1, 'Sell_Target_2': 1.2,
                        'Sell_Target_3': 1.3, 'Sell_Target_4': 1.4}, 'stop_raw': None},
            {'levels': {'Buy_Start': 1.14, 'Add_Price': -2.43, 'Stop_Exit': 0.01, 'Sell_Target_1': 10.32,
                        'Sell_Target_2': 13.99, 'Sell_Target_3': 17.66, 'Sell_Target_4': 21.33}, 'stop_raw': -11.6},
            {'levels': {'Buy_Start': 96.07, 'Add_Price': 95.0, 'Stop_Exit': 100.2, 'Sell_Target_1': 79.74,
                        'Sell_Target_2': 70.0}, 'stop_raw': None},
            {'levels': {'Buy_Start': 0.33, 'Add_Price': 0.33, 'Stop_Exit': 0.33, 'Sell_Target_1': 0.33,
                        'Sell_Target_2': 0.34}, 'stop_raw': None},
            {'levels': {'Buy_Start': 1.0, 'Stop_Exit': 0.9}, 'stop_raw': None}]


def live_frame(case: dict):
    """A session frame from [high, low, close] bars (intraday.live_state reads only these)."""
    import pandas as pd
    return pd.DataFrame(case['bars'], columns=['High', 'Low', 'Close'])


def norm(v):
    """NaN and None alike (Python writes NaN, the C++ json null)."""
    if isinstance(v, dict):
        return {k: norm(x) for k, x in v.items()}
    if isinstance(v, list):
        return [norm(x) for x in v]
    return None if isinstance(v, float) and math.isnan(v) else v


class PlanGuardTests(unittest.TestCase):
    def test_wff_atr_off_the_price_scale_gets_no_plan(self):
        out = daytrade.plan(WFF)
        self.assertEqual(list(out), ['Plan_Problem'])
        self.assertIn('at or under 0', out['Plan_Problem'])
        self.assertTrue(out['Plan_Problem'].startswith('stop -'))      # the 0.01 floor no longer hides it

    def test_sub_dollar_levels_at_the_tick(self):
        self.assertNotIn('Plan_Problem', daytrade.plan(TIE))     # 4 decimals under $1: no tie

    def test_good_plan_unchanged(self):
        out = daytrade.plan(GOOD)
        self.assertNotIn('Plan_Problem', out)
        self.assertEqual(daytrade.plan_problem(out), '')
        self.assertLess(out['Stop_Exit'], out['Buy_Start'])
        self.assertLess(out['Buy_Start'], out['Sell_Target_1'])

    def test_plan_problem_reasons(self):
        got = [daytrade.plan_problem(c['levels'], c['stop_raw']) for c in PROBLEMS]
        self.assertEqual(got[0], '')
        self.assertEqual(got[1], 'stop -11.60 at or under 0; at or under 0: Add_Price -2.43')
        self.assertEqual(got[2], 'stop 100.20 at or above the buy 96.07; Target 1 79.74 at or under the buy 96.07; '
                                 'Target 2 70.00 under Target 1 79.74')
        self.assertEqual(got[3], 'stop 0.3300 at or above the buy 0.3300; Target 1 0.3300 at or under the buy 0.3300')
        self.assertEqual(got[4], 'no Sell_Target_1, Sell_Target_2')

    def test_no_plan_takes_the_plan_off_the_row(self):
        r = {**GOOD, **daytrade.plan(GOOD)}
        r['Sell_Target_1'] = r['Buy_Start']             # a correction that broke it
        with self.assertLogs(LOG, 'WARNING') as logs:
            self.assertTrue(daytrade.no_plan(r, LOG, 'day'))
        self.assertNotIn('Buy_Start', r)
        self.assertIn('Target 1', r['Plan_Problem'])
        self.assertIn('GOOD: no plan (day)', logs.output[0])
        ok = {**GOOD, **daytrade.plan(GOOD)}
        self.assertFalse(daytrade.no_plan(ok, LOG, 'day'))
        self.assertIn('Buy_Start', ok)

    def test_session_levels_guarded(self):
        self.assertNotIn('Plan_Problem', daytrade.session_levels(SESSIONS[0]['row'], 'pre'))
        lv = daytrade.session_levels(SESSIONS[1]['row'], 'post')    # a 0.33 stock: 4 decimal levels, no tie
        self.assertEqual(daytrade.plan_problem(lv), '')
        self.assertEqual(lv['Stop_Exit'], 0.3241)

    def test_sub_dollar_reference_price_at_the_tick(self):
        """11/14: Reference_Price was round(x, 2): KPTI's 0.0221 after-hours last read 0.02, LICN's 0.0463 0.05."""
        self.assertEqual(daytrade.plan(SUB)['Reference_Price'], 0.0221)
        self.assertEqual(daytrade.session_levels(SESSIONS_SUB[0]['row'], 'post')['Reference_Price'], 0.0221)
        self.assertEqual(daytrade.session_levels(SESSIONS_SUB[1]['row'], 'pre')['Reference_Price'], 0.0463)
        self.assertEqual(daytrade.plan(GOOD)['Reference_Price'], 20.0)               # $1 up: 2 decimals as before
        self.assertEqual(daytrade.session_levels(SESSIONS[0]['row'], 'pre')['Reference_Price'], 5.0)

    def test_sub_dollar_live_state_at_the_tick(self):
        """The intraday last / high / low / chase line at the order tick: at 2 decimals a 0.0221 last read 0.02,
        under the 0.0203 buy, so a reader of Intraday_Last (broker/strategy.bottom_confirmed) saw the wrong zone."""
        out = intraday.live_state(live_frame(LIVE[0]), LIVE[0]['plan'], 'halfway', None)
        self.assertEqual((out['Intraday_Last'], out['Session_High'], out['Session_Low'], out['Chase_Line']),
                         (0.0221, 0.024, 0.0201, 0.0214))       # chase halfway 0.0203 -> 0.0224 = 0.02135
        self.assertEqual(out['Entry_Note'], 'Price 0.0221 is above the chase line 0.0214: buying here is chasing. '
                                            'Wait for a pullback toward 0.0203 or the next session.')
        out = intraday.live_state(live_frame(LIVE[1]), LIVE[1]['plan'], 'atr', 0.4)
        self.assertEqual((out['Intraday_Last'], out['Session_High'], out['Chase_Line']), (12.35, 12.5, 12.4))
        self.assertIn('Price 12.35 ', out['Entry_Note'])                               # $1 up: 2 decimals as before

    def test_card_money_at_the_tick(self):
        self.assertEqual([report._money(v) for v in MONEY],
                         ['0.0221', '0.0200', '0.9999', '1.00', '12.35', '1,234.50', '-0.5000', '&ndash;'])

    def test_swing_levels_never_negative(self):
        m = {'Direction': 'Bearish', 'ATR_14': 36.70, 'Day_High': 1.33, 'Day_Low': 1.14, 'PSAR': None}
        out = signals.plan(m, {'SIP_Score': 80.0, 'Side': 'Short'}, Settings())
        self.assertTrue(all(math.isnan(out[k]) for k in ('Entry', 'Stop', 'Target_1', 'Target_2')))
        m.update(ATR_14=0.05)
        out = signals.plan(m, {'SIP_Score': 80.0, 'Side': 'Short'}, Settings())
        self.assertGreater(out['Target_2'], 0)
        self.assertLess(out['Target_1'], out['Entry'])                 # a short: the mirror image


@unittest.skipUnless(BINARY.exists(), 'osa_prod not built (osa_sip_run)')
class PlanGuardTwinTests(unittest.TestCase):
    def test_cpp_twin_matches(self):
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp) / 'cases.json'
            f.write_text(json.dumps({'plans': PLANS, 'sessions': SESSIONS, 'problems': PROBLEMS, 'live': LIVE,
                                     'money': MONEY}))
            lines = subprocess.run([str(BINARY), '--plan-check', str(f)], capture_output=True, text=True,
                                   check=True).stdout.splitlines()
        cpp = [json.loads(x) for x in lines]
        py = ([daytrade.plan(r) for r in PLANS] + [daytrade.session_levels(c['row'], c['phase']) for c in SESSIONS]
              + [daytrade.plan_problem(c['levels'], c['stop_raw']) for c in PROBLEMS]
              + [intraday.live_state(live_frame(c), c['plan'], c['mode'], c['atr']) for c in LIVE]
              + [report._money(v) for v in MONEY])
        self.assertEqual(len(cpp), len(py))
        for a, b in zip(py, cpp):
            self.assertEqual(norm(json.loads(json.dumps(a))), norm(b))


class OrderTickTests(unittest.TestCase):
    """The order prices follow the Webull tick ($0.0001 under $1, $0.01 from $1 up) on the buy, target and stop, and a
    4 decimal plan reaches the order at 4 decimals (never back to 2, which would trip the plan check). No SDK here:
    our own rounding (strategy.px / planner.price_text) is what the orders carry."""

    def test_sub_dollar_plan_keeps_its_tick_to_the_order(self):
        r = {**daytrade.session_levels(SESSIONS[1]['row'], 'post'), 'Ticker': 'LABT', 'Entry_Style': 'Full size'}
        buys = planner.entry_intents(r, 'full', v1_settings(), at(16, 20).date(), 'ALL')
        self.assertEqual([b.to_webull()['limit_price'] for b in buys], ['0.3290'])
        self.assertEqual(planner.invalid_plan(r, buys), '')
        ex = planner.exit_intents('LABT', 100, r, 'target1', at(16, 20).date())
        self.assertEqual([(i.leg, i.to_webull().get('limit_price'), i.to_webull().get('stop_price')) for i in ex],
                         [('x1t', '0.3307', None), ('x1s', None, '0.3241')])
        ext = planner.ext_exit_intents('LABT', 100, r, 'target1', at(16, 20).date())
        self.assertEqual(ext[0].to_webull()['limit_price'], '0.3307')

    def test_tick_by_price(self):
        from osa_sip.broker.strategy import px, tick
        self.assertEqual((px(0.32416), tick(0.32416)), (0.3242, 0.0001))
        self.assertEqual((px(12.3456), tick(12.3456)), (12.35, 0.01))
        self.assertEqual(planner.price_text(px(0.99996)), '1.00')
        self.assertEqual(planner.price_text(px(1.004)), '1.00')
        self.assertEqual(daytrade.tick_round(0.32416), px(0.32416))
        self.assertEqual(daytrade.tick_round(12.3456), px(12.3456))


class TraderPlanCheckTests(unittest.TestCase):
    def test_invalid_plan_reasons(self):
        good = {'Buy_Start': 9.8, 'Stop_Exit': 9.2, 'Sell_Target_1': 10.4}
        self.assertEqual(planner.invalid_plan(good), '')
        self.assertIn('at or under 0', planner.invalid_plan({**good, 'Stop_Exit': -1.0}))
        self.assertIn('at or above the buy', planner.invalid_plan({**good, 'Stop_Exit': 9.8}))
        self.assertIn('Target 1', planner.invalid_plan({**good, 'Sell_Target_1': 9.8}))
        self.assertIn('Target 1', planner.invalid_plan({**good, 'Sell_Target_1': -53.96}))
        self.assertEqual(planner.invalid_plan({**good, 'Stop_Exit': None}), 'no Stop_Exit')
        hi = planner.OrderIntent('AAA', 'b1', 'BUY', 'LIMIT', 10, 'x', limit_price=10.5)
        self.assertIn('b1 buy 10.5 not between', planner.invalid_plan(good, [hi]))
        sell = planner.OrderIntent('AAA', 'x1t', 'SELL', 'LIMIT', 10, 'y', limit_price=10.5, purpose='exit')
        self.assertEqual(planner.invalid_plan(good, [sell]), '')

    def _run(self, **row):
        h = Harness()
        try:
            msg = h.cycle(at(9, 40), **row)
            again = h.cycle(at(9, 45), **row)
            recs = h.trader(at(9, 50)).ledger.records
            return h, msg, again, recs
        finally:
            h.close()

    def test_trader_refuses_an_inverted_plan(self):
        h, msg, _, recs = self._run(Stop_Exit=56.26, Sell_Target_1=-53.96, Sell_Target_2=-109.0)
        self.assertNotIn('entered RUN', msg)
        self.assertFalse(any(r['event'] == 'placed' for r in recs))
        self.assertFalse(any(r['event'] == 'entry_levels' for r in recs))
        bad = [r for r in recs if r['event'] == 'invalid_plan']
        self.assertEqual(len(bad), 1)                    # once per ticker and reason a day
        self.assertEqual(bad[0]['ticker'], 'RUN')
        self.assertEqual(bad[0]['levels']['Sell_Target_1'], -53.96)
        self.assertEqual(bad[0]['levels']['Stop_Exit'], 56.26)

    def test_trader_refuses_target_at_the_buy(self):
        _, msg, _, recs = self._run(Sell_Target_1=9.8)
        self.assertNotIn('entered RUN', msg)
        self.assertTrue(any(r['event'] == 'invalid_plan' for r in recs))

    def test_trader_still_enters_a_good_plan(self):
        _, msg, _, recs = self._run()
        self.assertIn('entered RUN', msg)
        self.assertFalse(any(r['event'] == 'invalid_plan' for r in recs))

    def test_place_backstop(self):
        """An entry path that skipped _plan_refused: _place drops the buy when the entry_levels fail the check."""
        h = Harness()
        try:
            t = h.trader(at(9, 40))
            t.ledger.append('entry_levels', ticker='RUN', levels={'Buy_Start': 9.8, 'Stop_Exit': 9.9,
                                                                    'Sell_Target_1': 10.4})
            buy = planner.OrderIntent('RUN', 'b1', 'BUY', 'LIMIT', 10, 'osaRUNb1', limit_price=9.8)
            self.assertEqual(t._plan_screen([buy]), [])
            self.assertEqual([r['event'] for r in t.ledger.records][-1], 'invalid_plan')
            night = planner.OrderIntent('NGT', 'nb1', 'BUY', 'LIMIT', 10, 'osaNGTnb1', limit_price=5.0)
            self.assertEqual(t._plan_screen([night]), [night])          # no list plan: not this check's call
        finally:
            h.close()


if __name__ == '__main__':
    unittest.main()
