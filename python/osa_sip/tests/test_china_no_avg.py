# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
China small caps (toxicity.china_small_cap, tox_flags step 1, china_small_cap_no_long) and no_average_down (every
path that can add shares). design rule 11/02: "Chinese stocks mostly all toxic garbage" (a positive-EPS China small cap
bought at 0.97 was 0.09 the next morning) and "I ended up holding and averaging down for months".
Offline: python3 -m unittest tests.test_china_no_avg (python/osa_sip).
"""

import dataclasses
import datetime
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

from osa_sip import tox_flags as T, toxicity  # noqa: E402
from osa_sip.broker import candles, strategy  # noqa: E402
from osa_sip.broker.settings import TradeSettings  # noqa: E402
from test_broker import Harness, at, plan_row, v1_settings  # noqa: E402

CHINA = {'Country': 'China', 'Market_Cap': 120e6, 'EPS_TTM': 0.03}


def china_checker(root, fund=None, geo=None):
    """No flags; the fundamentals of a China small cap (positive EPS) and optional EDGAR geography."""
    return T.Checker(root, sources={'edgar': lambda t, d: {'ok': True, 'filings': [], 'geo': geo or {}},
                                    T.FUND_SOURCE: lambda t, d: {'ok': True, 'fund': dict(fund or CHINA)}}, wait=1.0)


class ChinaDetection(unittest.TestCase):
    def test_country_and_cap(self):
        self.assertIn('China small cap', toxicity.china_small_cap({'Country': 'China', 'Market_Cap': 150e6}))
        self.assertTrue(toxicity.china_small_cap({'Country': 'Hong Kong', 'Market_Cap': 40}))      # Finviz millions
        self.assertTrue(toxicity.china_small_cap({'Country': 'Macau', 'Market_Cap': 10e6}))
        self.assertTrue(toxicity.china_small_cap({'Country': 'China'}))                            # unknown cap: small
        self.assertEqual(toxicity.china_small_cap({'Country': 'China', 'Market_Cap': 5e9}), '')      # large caps unaffected
        self.assertEqual(toxicity.china_small_cap({'Country': 'USA', 'Market_Cap': 10e6}), '')
        self.assertEqual(toxicity.china_small_cap({'Country': 'Taiwan', 'Market_Cap': 10e6}), '')

    def test_cayman_bvi_holding_with_china_address(self):
        row = {'Country': 'Cayman Islands', 'Market_Cap': 80e6, 'EDGAR_Business_Country': 'HONG KONG',
               'EDGAR_Inc_State': 'E9'}
        why = toxicity.china_small_cap(row)
        self.assertIn('Cayman Islands holding', why)
        self.assertIn('EDGAR_Business_Country HONG KONG', why)
        self.assertTrue(toxicity.china_small_cap({'Country': 'British Virgin Islands', 'Market_Cap': 50e6,
                                                  'EDGAR_Business_Country': 'F4'}))
        self.assertEqual(toxicity.china_small_cap({'Country': 'Cayman Islands', 'Market_Cap': 50e6,
                                                   'EDGAR_Business_Country': 'US'}), '')

    def test_edgar_geo(self):
        data = {'stateOfIncorporation': 'E9', 'stateOfIncorporationDescription': 'Cayman Islands',
                'addresses': {'business': {'stateOrCountry': 'F4', 'stateOrCountryDescription': 'CHINA',
                                           'isForeignLocation': 1},
                              'mailing': {'stateOrCountry': 'K3', 'isForeignLocation': 1}}}
        self.assertEqual(T.edgar_geo(data), {'EDGAR_Business_Country': 'CHINA', 'EDGAR_Mail_Country': 'K3',
                                             'EDGAR_Inc_State': 'Cayman Islands'})
        us = {'addresses': {'business': {'stateOrCountry': 'MO', 'stateOrCountryDescription': 'MO',
                                         'isForeignLocation': 0}}}
        self.assertEqual(T.edgar_geo(us), {'EDGAR_Business_Country': 'US'})                     # Missouri, not Macau
        self.assertEqual(toxicity.china_small_cap({**T.edgar_geo(us), 'Market_Cap': 10e6}), '')


class ChinaPenaltyNeverReduced(unittest.TestCase):
    """Positive EPS, fundamentals or product quality never lower the China penalty, on any toxicity code path."""

    def test_score_components(self):
        base = {'Close': 0.97, 'Country': 'China', 'Market_Cap': 120e6}
        good = dict((n, p) for n, p, _ in toxicity.components({**base, 'EPS_TTM': 0.03}, 'record revenue, great product'))
        plain = {n: p for n, p, _ in toxicity.components(base, '')}
        self.assertEqual(good['china_small_cap'], 40)
        self.assertEqual(plain['china_small_cap'], 40)
        self.assertGreaterEqual(toxicity.score({**base, 'EPS_TTM': 0.03})[0], toxicity.score(base)[0])
        self.assertEqual(toxicity.score({**base, 'EPS_TTM': 0.03})[0], 25 + 10 + 10 + 40)   # price, cap, non-US, China
        self.assertTrue(all(p >= 0 for _, p, _ in toxicity.components({**base, 'EPS_TTM': 5.0}, 'beats estimates')))

    def test_step1_soft_and_hard(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / 'news'
            now = datetime.datetime(2026, 11, 2, 10, 0)
            why, info = T.pre_buy_toxicity('CHNA', {'Close': 0.97}, now, root, china_checker(root))
            self.assertEqual(why, '')                                       # no hard no-long: bought, but...
            self.assertEqual(info['tox_components']['china_small_cap'], 40)  # ...the full +40 with EPS +0.03
            self.assertIn('china small cap', info['session_only_reasons'])
            self.assertEqual(info['size_factor'], 0.5)
            self.assertNotIn('china_small_cap', info['hard_flags'])
            self.assertIn('session only', T.pre_buy_toxicity('CHNA', {'Close': 0.97}, now, root, china_checker(root),
                                                             night=True)[0])          # never a night buy
            why, info = T.pre_buy_toxicity('CHNA', {'Close': 0.97}, now, root, china_checker(root), china_no_long=True)
            self.assertIn('china_small_cap', why)
            self.assertIn('china_small_cap', info['hard_flags'])
            self.assertEqual(info['tox_components']['china_small_cap'], 40)

    def test_step1_edgar_address(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / 'news'
            chk = china_checker(root, fund={'Country': 'Cayman Islands', 'Market_Cap': 60e6, 'EPS_TTM': 0.10},
                                geo={'EDGAR_Business_Country': 'HONG KONG', 'EDGAR_Inc_State': 'E9'})
            why, info = T.pre_buy_toxicity('CAYM', {'Close': 2.0}, datetime.datetime(2026, 11, 2, 10, 0), root, chk,
                                           china_no_long=True)
            self.assertIn('china_small_cap', info['hard_flags'])
            big = china_checker(root, fund={'Country': 'China', 'Market_Cap': 50e9, 'EPS_TTM': 5.0})
            why, info = T.pre_buy_toxicity('BIG', {'Close': 90.0}, datetime.datetime(2026, 11, 2, 10, 0), root, big,
                                           china_no_long=True)
            self.assertEqual((why, info['china_small_cap']), ('', ''))      # a large cap is unaffected


class ChinaTrader(unittest.TestCase):
    def setUp(self):
        self.h = Harness()

    def tearDown(self):
        self.h.close()

    def run_cycle(self, **s):
        self.h.settings = v1_settings(**{'max_total_exposure': 5000.0, **s})
        with mock.patch.object(T, 'checker', return_value=china_checker(self.h.paths.data_dir / 'news')):
            self.h.trader(at(10, 0)).cycle()
        return self.h.trader(at(10, 5)).ledger.records

    def test_hard_no_long(self):
        recs = self.run_cycle(toxicity_hard_flags=True, toxicity_mode='gate', china_small_cap_no_long=True)
        self.assertFalse([r for r in recs if r['event'] == 'placed'])
        ref = [r for r in recs if r['event'] == 'refused' and r['ticker'] == 'RUN']
        self.assertTrue(ref and 'china_small_cap' in ref[-1]['reason'] and ref[-1]['step'] == 1, ref)

    def test_off_session_only_half_size(self):
        full = self.run_cycle(toxicity_hard_flags=False)
        qty_full = [r['intent']['quantity'] for r in full if r['event'] == 'placed'][0]
        self.h.close()
        self.h = Harness()
        recs = self.run_cycle(toxicity_hard_flags=True, toxicity_mode='gate', china_small_cap_no_long=False)
        qty = [r['intent']['quantity'] for r in recs if r['event'] == 'placed']
        self.assertEqual(qty, [qty_full // 2])
        lv = [r for r in recs if r['event'] == 'entry_levels'][-1]
        self.assertIn('china small cap', lv['session_only'])          # sold by the session end, never carried

    def test_no_long_without_the_pull(self):
        """china_small_cap_no_long without toxicity_hard_flags: the row's / Finviz country and cap only."""
        self.h.write([plan_row(Country='China', Market_Cap=90.0)])
        self.h.settings = v1_settings(china_small_cap_no_long=True, toxicity_mode='gate')
        self.h.trader(at(10, 0)).cycle()
        recs = self.h.trader(at(10, 5)).ledger.records
        self.assertFalse([r for r in recs if r['event'] == 'placed'])
        self.h.settings = v1_settings()
        self.assertEqual(self.h.trader(at(10, 0))._tox_step1('RUN', {'Country': 'China', 'Market_Cap': 90.0}), ('', {}))

    def test_settings_defaults_and_live(self):
        s = TradeSettings()
        self.assertFalse(s.china_small_cap_no_long)
        self.assertFalse(s.no_average_down)
        self.assertEqual(s.tox_points_china_small_cap, 40.0)
        t = self.h.trader(at(10, 0))
        t.mode, t.settings = 'live', TradeSettings(china_small_cap_no_long=True, no_average_down=True)
        self.assertEqual(t._hard_flags({'Country': 'China'}, 'X'), ({'Country': 'China'}, ''))
        self.assertFalse(t._no_average_down())


class NightChina(unittest.TestCase):
    def test_night_never_buys_a_china_small_cap(self):
        import test_night
        case = test_night.Night('test_toxic_stock_is_a_day_trade_only')
        case.setUp()
        try:
            case.news(title='NITE wins FDA approval')
            case.broker.quote = {'NITE': 5.0}
            when = test_night.et(test_night.WED, 21, 0)
            with mock.patch.object(T, 'checker', return_value=china_checker(case.data / 'news')):
                case.trader(when, s=test_night.settings(toxicity_hard_flags=True, toxicity_mode='gate')).night_cycle()
            ref = [r for r in case.records(when, 'refused') if r['ticker'] == 'NITE']
            self.assertTrue(ref and 'session only' in ref[-1]['reason'], ref)
            self.assertEqual(case.buys(when), [])
        finally:
            case.tearDown()


# ---- no_average_down: one test per path that can add shares ----

class NoAverageDown(unittest.TestCase):
    def setUp(self):
        self.h = Harness()

    def tearDown(self):
        self.h.close()

    def legs(self, rows, on, when=at(10, 0), **s):
        self.h.write(rows)
        self.h.settings = v1_settings(no_average_down=on, max_total_exposure=5000.0, **s)
        self.h.trader(when).cycle()
        return [r['intent']['leg'] for r in self.h.trader(when).ledger.records
                if r['event'] == 'placed' and r['intent']['purpose'] == 'entry']

    def test_list_scale_in(self):
        self.assertEqual(self.legs([plan_row(Entry_Style='Scale in')], False), ['b1', 'b2', 'b3'])   # today
        self.h.close()
        self.h = Harness()
        self.assertEqual(self.legs([plan_row(Entry_Style='Scale in')], True), ['b1'])

    def test_list_runner_row(self):
        self.assertEqual(self.legs([plan_row(Entry_Style='Scale in', Runner_Gain_Pct=80.0)], True), ['b1'])

    def test_news_pick_row(self):
        news = dict(News_Hot_Rating='up_lot', News_Hot_Title='Runco wins $2 billion Army contract',
                    News_Hot_Time='2026-10-21T13:55:00Z')
        self.assertEqual(self.legs([plan_row(Entry_Style='Scale in', **news)], True), ['b1'])

    def test_remembered_scale_in_mode(self):
        """A runner / candle row of a ticker whose earlier list row recorded scale_in reuses that mode (3 legs today,
        the flush under the buy)."""
        t = self.h.trader(at(9, 45))
        t.ledger.append('entry_mode', ticker='RUN', mode=strategy.SCALE_IN, reads={}, levels={})
        self.assertEqual(self.legs([plan_row()], True), ['b1'])

    def test_candle_row_scale_in(self):
        """A candle row built on a list row with Selloff_Type Holding (Higher_Low True) is scale_in today: a flush leg
        5 % under the buy. no_average_down makes it one buy."""
        s = TradeSettings()
        row = candles.row({'Selloff_Type': 'Holding', 'Ticker': 'X'}, 'X', {'name': 'hammer', 'tf': '1m', 'score': 1,
                                                                            'stop': 0.9}, 1.0, s, '2026-11-02', 'regular')
        mode = strategy.entry_mode(row)
        self.assertEqual(mode, strategy.SCALE_IN)
        self.assertEqual(len(strategy.buy_levels(row, mode)), 3)
        t = self.h.trader(at(10, 0))
        t.settings = v1_settings(no_average_down=True)
        self.assertTrue(t._no_average_down())

    def held(self, on, last, filled=9.8, extra_session_only=''):
        self.h.write([plan_row(Entry_Style='Scale in')])
        self.h.settings = v1_settings(max_total_exposure=5000.0)
        self.h.trader(at(10, 0)).cycle()                                # off: b1 b2 b3 resting
        t = self.h.trader(at(10, 1))
        b1 = [o for o in t.ledger.state().open_orders(purpose='entry') if o['leg'] == 'b1'][0]
        t.ledger.append('status', client_order_id=b1['client_order_id'], ticker='RUN', status='FILLED',
                        filled_qty=b1['quantity'], filled_price=filled)
        if extra_session_only:
            t.ledger.append('session_only', ticker='RUN', reason=extra_session_only, session='regular')
        self.h.settings = v1_settings(max_total_exposure=5000.0, no_average_down=on)
        t = self.h.trader(at(10, 5))
        t._prices = {'RUN': last}
        t._cancel_average_down({'RUN': last})
        return t, [o['leg'] for o in t.ledger.state().open_orders(purpose='entry')]

    def test_resting_add_legs_cancelled_when_underwater(self):
        _, legs = self.held(False, 9.6)
        self.assertEqual(sorted(legs), ['b2', 'b3'])                     # today: they fill on the way down
        self.h.close()
        self.h = Harness()
        t, legs = self.held(True, 9.6)
        self.assertEqual(legs, [])
        self.assertTrue([r for r in t.ledger.records if r['event'] == 'no_average_down'])

    def test_place_screen(self):
        from osa_sip.broker import planner
        t, _ = self.held(True, 9.6)
        add = planner.OrderIntent('RUN', 'a1', 'BUY', 'LIMIT', 10, 'add1', limit_price=9.6)
        self.assertEqual(t._no_add_screen([add]), [])                     # underwater: no add
        self.assertIn('underwater', [r for r in t.ledger.records if r['event'] == 'refused'][-1]['reason'])
        t._prices = {'RUN': 10.2}
        up = planner.OrderIntent('RUN', 'a2', 'BUY', 'LIMIT', 10, 'add2', limit_price=10.2)
        self.assertEqual(t._no_add_screen([up]), [up])                    # pyramiding into strength
        low = planner.OrderIntent('RUN', 'a3', 'BUY', 'LIMIT', 10, 'add3', limit_price=9.5)
        self.assertEqual(t._no_add_screen([low]), [])                     # a buy under the entry
        t.settings = v1_settings(no_average_down=False)
        self.assertEqual(t._no_add_screen([add]), [add])                  # off: as before

    def test_flagged_ticker_never_added(self):
        from osa_sip.broker import planner
        t, _ = self.held(True, 10.2, extra_session_only='china small cap')
        t._prices = {'RUN': 10.2}
        up = planner.OrderIntent('RUN', 'a2', 'BUY', 'LIMIT', 10, 'add2', limit_price=10.2)
        self.assertEqual(t._no_add_screen([up]), [up])      # toxicity_mode 'info' (default): a flag never blocks
        t.settings = dataclasses.replace(t.settings, toxicity_mode='gate')
        self.assertEqual(t._no_add_screen([up]), [])
        self.assertIn('flagged', [r for r in t.ledger.records if r['event'] == 'refused'][-1]['reason'])
        t.__dict__['_pre_info'] = {'RUN': {'distressed': {'fired': True}}}
        self.assertIn('distressed', t._add_flags('RUN'))

    def test_night_one_buy_a_ticker(self):
        """The night trader buys a ticker once a night and never one it holds: no add path."""
        import test_night
        case = test_night.Night('test_toxic_stock_is_a_day_trade_only')
        case.setUp()
        try:
            case.news()
            case.broker.quote = {'NITE': 5.0}
            s = test_night.settings(no_average_down=True)
            when = test_night.et(test_night.WED, 21, 0)
            case.trader(when, s=s).night_cycle()
            case.broker.quote = {'NITE': 4.0}
            later = test_night.et(test_night.WED, 21, 30)
            case.trader(later, s=s).night_cycle()
            self.assertEqual(len(case.buys(later)), 1)
        finally:
            case.tearDown()


if __name__ == '__main__':
    unittest.main()
