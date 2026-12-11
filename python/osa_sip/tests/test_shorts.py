# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Short selling: the short list (osa_sip/shorts.py) and the short side of the SIP trader (broker/short_trader.py)
on the virtual broker: python3 -m unittest tests.test_shorts (from python/osa_sip)
"""

import datetime
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

import pandas as pd  # noqa: E402

from osa_sip import shorts  # noqa: E402
from osa_sip.broker import short_trader  # noqa: E402
from osa_sip.broker.settings import TradePaths, TradeSettings  # noqa: E402
from osa_sip.broker.virtual import VirtualBroker  # noqa: E402
from osa_sip.config import Settings  # noqa: E402
from test_virtual import IDEAL, at, bars  # noqa: E402

DAY = datetime.date(2026, 10, 29)


def row(**over):
    r = {'Ticker': 'DUMP', 'Close': 10.0, 'Reference_Price': 10.0, 'ATR_14': 0.4, 'RVOL': 4.0, 'Dip_P40': 0.03,
         'Dip_P75': 0.08, 'Dip_P90': 0.11, 'Runup_P50': 0.02, 'Runup_P70': 0.04, 'Runup_P85': 0.06, 'Runup_P95': 0.08,
         'Side': 'Short', 'Setup_Score': 30, 'Direction': 'Bearish', 'Close_Location': 0.1, 'News_Count': 1,
         'Latest_News': 'Company prices public offering', 'RSI_14': 40, 'Short_Percent_Of_Float': 0.05,
         'Float_Shares': 50e6}
    r.update(over)
    return r


class ShortListTests(unittest.TestCase):
    def test_score_and_mirrored_levels(self):
        s = shorts.short_score(row())
        self.assertEqual(s['ST_Catalyst'], 15.0)                  # offering news
        self.assertEqual(s['Squeeze_Risk'], 'Low')
        p = shorts.short_plan(row())
        self.assertGreater(p['Stop_Cover'], p['Short_Add'])
        self.assertGreater(p['Short_Add'], p['Short_Entry'])
        self.assertGreater(p['Short_Entry'], p['Cover_Target_1'])
        self.assertGreater(p['Cover_Target_1'], p['Cover_Target_2'])
        self.assertGreater(p['Cover_Target_3'], p['Cover_Target_4'])
        self.assertGreater(p['Reward_Risk'], 0)

    def test_squeeze_and_bullish_penalties(self):
        calm = shorts.short_score(row())['Short_Score']
        squeezy = shorts.short_score(row(Short_Percent_Of_Float=0.3))
        self.assertEqual(squeezy['Squeeze_Risk'], 'High')
        self.assertLess(squeezy['Short_Score'], calm)
        self.assertLess(shorts.short_score(row(Direction='Bullish'))['Short_Score'], calm)

    def test_build_off_by_default_and_sides(self):
        now = datetime.datetime(2026, 10, 29, 10, 0)
        self.assertEqual(shorts.build([row()], Settings(), now, 'regular'), [])
        out = shorts.build([row(), row(Ticker='MEH', News_Count=0, Latest_News='', RVOL=1.0, Dip_P75=0.02, Close_Location=0.9, Side='Long')],
                           Settings(short_top=5, short_min_score=40), now, 'regular')
        self.assertEqual([r['Ticker'] for r in out], ['DUMP'])
        self.assertEqual((out[0]['Side'], out[0]['ST_Rank'], out[0]['Session_Phase']), ('short', 1, 'regular'))
        frame = shorts.to_frame(out)
        self.assertEqual(list(frame.columns)[:3], ['ST_Rank', 'Side', 'Session_Day'])


class ShortValidationTests(unittest.TestCase):
    def pick(self):
        return {**row(), **shorts.short_plan(row()), 'Short_Score': 70, 'Ticker': 'DUMP'}

    def test_winning_short(self):
        from osa_sip.short_validate import simulate_short
        p = self.pick()
        b = bars({'09:30': (10.0, 10.25, 9.95, 10.2), '09:35': (10.2, 10.2, 9.5, 9.6), '09:40': (9.6, 9.6, 8.8, 8.9)})
        sim = simulate_short(p, b.tz_localize(None) if b.index.tz is not None else b, 1000)
        self.assertTrue(sim['Entered'])
        self.assertGreaterEqual(sim['Targets_Hit'], 1)
        self.assertGreater(sim['Net_Dollars'], 0)
        self.assertAlmostEqual(sim['Average_Entry'], p['Short_Entry'], places=2)
        self.assertGreater(sim['Net_Pct'], 0)

    def test_stopped_short_loses(self):
        from osa_sip.short_validate import simulate_short
        p = self.pick()
        b = bars({'09:30': (10.0, 10.5, 9.95, 10.4), '09:35': (10.4, 11.5, 10.3, 11.4)})
        sim = simulate_short(p, b.tz_localize(None) if b.index.tz is not None else b, 1000)
        self.assertTrue(sim['Stopped'])
        self.assertLess(sim['Net_Dollars'], 0)


class ShortTraderTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.tp = TradePaths(self.root)
        self.tp.create('virtual')
        reports = self.root / 'screeners' / 'sip' / 'reports'
        reports.mkdir(parents=True)
        plan = shorts.short_plan(row())
        pd.DataFrame([{**row(), **plan, 'Short_Score': 70, 'Side': 'short'}]).to_csv(
            reports / 'sip_daytrade_short_top10_regular.csv', index=False)
        self.plan = plan
        self.t = at('10:02')
        self.data = {}
        self.settings = TradeSettings(allow_short=True, max_position_dollars=2000, max_risk_per_trade=200)

    def tearDown(self):
        self.tmp.cleanup()

    def broker(self, **kw):
        return VirtualBroker(self.tp.mode_dir('virtual') / 'account.json', 10000.0, clock=lambda: self.t,
                             bars=lambda s: self.data.get(s, pd.DataFrame()), **dict(IDEAL, **kw))

    def trader(self, b, settings=None, mode='virtual'):
        return short_trader.ShortTrader(mode, settings or self.settings, self.tp, b, lambda: self.t,
                                        bars_loader=lambda s: self.data.get(s))

    def test_gates(self):
        b = self.broker()
        self.assertEqual(self.trader(b, TradeSettings()).gate(), 'allow_short is off')
        self.assertEqual(self.trader(b).gate(), '')
        (self.tp.mode_dir('virtual') / 'account.json').unlink()
        cash = self.broker(margin=False)
        self.assertIn('cash account trades long only', self.trader(cash).gate())

    def test_pdt_rule_on_live_under_25k(self):
        b = self.broker()
        for k in range(3):                       # 3 day trades this week in the live ledgers
            day = DAY - datetime.timedelta(days=k)
            path = self.tp.ledger_file('live', day)
            path.parent.mkdir(parents=True, exist_ok=True)
            recs = [{'event': 'placed', 'intent': {'client_order_id': f'b{k}', 'ticker': 'X', 'side': 'BUY'}},
                    {'event': 'placed', 'intent': {'client_order_id': f's{k}', 'ticker': 'X', 'side': 'SELL'}},
                    {'event': 'status', 'client_order_id': f'b{k}', 'status': 'FILLED'},
                    {'event': 'status', 'client_order_id': f's{k}', 'status': 'FILLED'}]
            path.write_text('\n'.join(json.dumps(r) for r in recs) + '\n')
        self.assertEqual(short_trader.day_trades(self.tp, 'live', DAY), 3)
        self.assertIn('pattern day trader', self.trader(b, mode='live').gate())

    def test_short_entry_cover_target_and_flatten(self):
        b = self.broker()
        b.update_prices({'DUMP': 10.0})
        self.data['DUMP'] = bars({'09:55': (10, 10, 10, 10)})
        out = self.trader(b).cycle()
        self.assertIn('entries DUMP', out)
        st = self.trader(b)
        entry = [o for o in st.orders().values() if o['purpose'] == 'entry'][0]
        self.assertEqual((entry['side'], entry['order_type'], entry['limit_price']), ('SHORT', 'LIMIT', self.plan['Short_Entry']))
        # the pop reaches the short entry: filled; the next cycle places the OCO cover pair
        self.data['DUMP'] = bars({'10:05': (10.1, 10.4, 10.0, 10.3), '10:10': (10.3, 10.3, 10.2, 10.25)})
        b._bars.clear()                          # a new run loads the bars again
        self.t = at('10:16')
        self.trader(b).cycle()
        st = self.trader(b)
        self.assertEqual(list(st.shorts().keys()), ['DUMP'])
        exits = [o for o in st.orders().values() if o['purpose'] == 'exit']
        self.assertEqual(sorted((o['side'], o['order_type']) for o in exits), [('BUY', 'LIMIT'), ('BUY', 'STOP_LOSS')])
        self.assertEqual(b.short_positions(), {'DUMP': st.shorts()['DUMP']})
        # the flatten covers it
        self.t = at('15:55')
        self.data['DUMP'] = bars({'10:05': (10.1, 10.4, 10.0, 10.3), '15:55': (10.0, 10.1, 9.9, 10.0)})
        b._bars.clear()
        print_out = self.trader(b).flatten()
        self.assertIn('covering DUMP', print_out)
        self.t = at('16:01')
        b._bars.clear()
        self.trader(b).cycle()
        self.assertEqual(self.trader(b).shorts(), {})
        self.assertEqual(b.short_positions(), {})
        led = short_trader.short_ledger_file(self.tp, 'virtual', DAY)
        self.assertTrue(all(json.loads(line).get('side') == 'short' for line in led.read_text().splitlines()
                            if json.loads(line)['event'] in ('placed', 'status', 'flattened')))

    def test_sub_dollar_short_at_the_order_tick(self):
        """11/14: short_plan rounded to 2 decimals and the short trader's orders too (0.0452 -> 0.05); both now at
        the order tick (strategy.px: 4 decimals under $1), so a sub-$1 short keeps cover < entry < stop."""
        p = shorts.short_plan(row(Ticker='PENY', Close=0.0452, Reference_Price=0.0452, ATR_14=0.002))
        self.assertEqual(p['Reference_Price'], 0.0452)
        self.assertEqual((p['Short_Entry'], p['Stop_Cover'], p['Cover_Target_1']), (0.0461, 0.0488, 0.0438))
        self.assertLess(p['Cover_Target_1'], p['Short_Entry'])
        self.assertLess(p['Short_Entry'], p['Stop_Cover'])
        self.assertEqual(shorts.short_plan(row())['Short_Entry'], 10.2)                # $1 up: 2 decimals
        b = self.broker()
        b.update_prices({'PENY': 0.0452})
        self.data['PENY'] = bars({'09:55': (0.0452, 0.0452, 0.0452, 0.0452)})
        intent = self.trader(b)._entry('PENY', {**p, 'Ticker': 'PENY'})
        self.assertEqual((intent.side, intent.limit_price), ('SHORT', 0.0461))           # not round(x, 2) = 0.05

    def test_watched_stop_after_hours(self):
        b = self.broker()
        st = self.trader(b)
        b.state['shorts']['DUMP'] = {'shares': 100, 'proceeds': 1020.0, 'held': 1530.0, 'borrow_fees': 0.0,
                                     'opened': '2026-10-29T10:00:00', 'charged': '2026-10-29'}
        st.ledger.append('placed', intent={'ticker': 'DUMP', 'client_order_id': 'e1', 'side': 'SHORT', 'purpose': 'entry',
                                           'order_type': 'LIMIT', 'quantity': 100}, side='short')
        st.ledger.append('status', client_order_id='e1', ticker='DUMP', status='FILLED', filled_qty=100, filled_price=10.2)
        st.ledger.append('short_levels', ticker='DUMP', Stop_Cover=self.plan['Stop_Cover'],
                         Cover_Target_1=self.plan['Cover_Target_1'])
        self.t = at('16:30')
        self.data['DUMP'] = bars({'16:20': (10.9, 11.0, 10.8, 11.0)})       # through the stop after hours
        self.trader(b).cycle()
        legs = [o for o in self.trader(b).orders().values() if 'xsv' in o['client_order_id']]
        self.assertEqual(len(legs), 1)
        self.assertEqual((legs[0]['side'], legs[0]['session']), ('BUY', 'ALL'))

    def test_off_means_nothing_runs(self):
        b = self.broker()
        out = self.trader(b, TradeSettings()).cycle()
        self.assertIn('allow_short is off', out)
        self.assertFalse([o for o in self.trader(b).orders().values()])


if __name__ == '__main__':
    unittest.main()
