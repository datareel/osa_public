# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Offline tests of the trader replay (osa_sip/broker/replay.py) and its place in the validation:
python3 -m unittest tests.test_replay (from python/osa_sip). No network: synthetic bars and lists.
"""

from __future__ import annotations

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

from osa_sip.broker import replay  # noqa: E402
from osa_sip.broker.settings import TradeSettings  # noqa: E402
from osa_sip.broker.webull_client import BrokerError  # noqa: E402

DAY = datetime.date(2026, 10, 21)       # a Wednesday


def order(**over) -> dict:
    o = {'client_order_id': 'x', 'symbol': 'RUN', 'order_type': 'LIMIT', 'side': 'BUY', 'quantity': '10',
         'limit_price': '9.80', 'support_trading_session': 'CORE', 'status': 'SUBMITTED', 'filled_qty': 0}
    o.update(over)
    return o


def bar(o, h, low, c):
    return pd.Series({'Open': o, 'High': h, 'Low': low, 'Close': c, 'Volume': 1000})


def day_bars(dips: dict, base: float = 10.0) -> pd.DataFrame:
    """5 minute bars 4:00-20:00 of DAY and the 10 weekdays before, flat at `base` except the bars in
    `dips` ({'HH:MM': (open, high, low, close)} on DAY)."""
    rows, index = [], []
    days = pd.bdate_range(end=pd.Timestamp(DAY), periods=11)
    for d in days:
        for t in pd.date_range(d + pd.Timedelta(hours=4), d + pd.Timedelta(hours=19, minutes=55), freq='5min'):
            key = t.strftime('%H:%M')
            if d.date() == DAY and key in dips:
                o, h, low, c = dips[key]
            else:
                o, h, low, c = base, base + 0.02, base - 0.02, base
            rows.append({'Open': o, 'High': h, 'Low': low, 'Close': c, 'Volume': 5000})
            index.append(t)
    return pd.DataFrame(rows, index=pd.DatetimeIndex(index).tz_localize('America/New_York'))


def plan_row(**over) -> dict:
    row = {'DT_Rank': 1, 'Session_Day': str(DAY), 'Session_Phase': 'regular', 'Ticker': 'RUN',
           'Day_Trade_Score': 70.0, 'Reference_Price': 10.0, 'Close': 10.0, 'Entry_Style': 'Full size',
           'Buy_Start': 9.8, 'Add_Price': 9.5, 'Stop_Exit': 9.2, 'Sell_Target_1': 10.4, 'Sell_Target_2': 10.8,
           'Reward_Risk': 2.0, 'Direction': 'Bullish', 'ATR_14': 0.5}
    row.update(over)
    return row


class FillTests(unittest.TestCase):
    def test_limits_need_a_trade_through_the_price(self):
        self.assertIsNone(replay.fill_price(order(), bar(10, 10.1, 9.8, 10), True))       # a touch only
        self.assertEqual(replay.fill_price(order(), bar(10, 10.1, 9.7, 10), True), 9.8)
        self.assertEqual(replay.fill_price(order(), bar(9.6, 9.9, 9.5, 9.7), True), 9.6)  # gapped under: the open
        sell = order(side='SELL', limit_price='10.40')
        self.assertIsNone(replay.fill_price(sell, bar(10, 10.4, 9.9, 10), True))
        self.assertEqual(replay.fill_price(sell, bar(10.5, 10.6, 10.3, 10.5), True), 10.5)

    def test_stops_and_sessions(self):
        stop = order(side='SELL', order_type='STOP_LOSS', limit_price=None, stop_price='9.20')
        self.assertEqual(replay.fill_price(stop, bar(9.5, 9.6, 9.2, 9.3), True), 9.2)
        self.assertEqual(replay.fill_price(stop, bar(9.0, 9.1, 8.9, 9.0), True), 9.0)
        # outside 9:30-16:00 only session-ALL limit orders fill
        self.assertIsNone(replay.fill_price(stop, bar(9.0, 9.1, 8.9, 9.0), False))
        self.assertIsNone(replay.fill_price(order(), bar(10, 10.1, 9.5, 10), False))
        self.assertEqual(replay.fill_price(order(support_trading_session='ALL'), bar(10, 10.1, 9.5, 10), False), 9.8)

    def test_honest_extended_hours_fills(self):
        ext = dict(support_trading_session='ALL')
        wick = bar(10.0, 10.1, 9.5, 10.0)                                    # traded through on a wick only
        self.assertIsNone(replay.ext_fill_price(order(**ext), wick, 1))
        self.assertEqual(replay.ext_fill_price(order(**ext), bar(9.7, 9.9, 9.6, 9.8), 1), 9.8)   # opened under
        sell = order(side='SELL', limit_price='10.40', **ext)
        self.assertIsNone(replay.ext_fill_price(sell, bar(10.0, 10.6, 10.0, 10.5), 1))
        self.assertEqual(replay.ext_fill_price(sell, bar(10.5, 10.6, 10.4, 10.5), 1), 10.4)
        # a watched-stop sell: a bar late, at the lower of its limit and that bar's open (CLRO 10/27)
        xs = order(client_order_id='osa261027CLROxsv1', side='SELL', limit_price='5.03', **ext)
        self.assertIsNone(replay.ext_fill_price(xs, bar(4.99, 5.0, 4.48, 4.66), 1))
        self.assertEqual(replay.ext_fill_price(xs, bar(4.70, 4.71, 4.51, 4.58), 2), 4.70)
        fl = order(client_order_id='osa261028PACBflv1', side='SELL', limit_price='2.72', **ext)
        self.assertEqual(replay.ext_fill_price(fl, bar(2.75, 2.75, 2.75, 2.75), 2), 2.72)
        self.assertIsNone(replay.ext_fill_price(order(), bar(9.0, 9.0, 9.0, 9.0), 2))   # CORE: no fill
        # the broker uses it outside 9:30-16:00 unless honest_ext is off
        store = replay.BarStore(lambda s: day_bars({'16:30': (10.0, 10.0, 9.5, 10.0)}), DAY)
        for honest, status in ((True, 'SUBMITTED'), (False, 'FILLED')):
            broker = replay.ReplayBroker(10000.0, honest_ext=honest)
            broker.place([order(client_order_id='b', **ext)])
            broker.advance(store, datetime.datetime(2026, 10, 21, 16, 30, 10), datetime.datetime(2026, 10, 21, 16, 35, 10))
            self.assertEqual(broker.orders['b']['status'], status)

    def test_price_rule_rejects_far_through_limits(self):
        far = order(side='SELL', limit_price='2.17')
        self.assertIn('under the last', replay.price_rejection(far, 2.86, 10.0))
        self.assertEqual(replay.price_rejection(order(side='SELL', limit_price='2.80'), 2.86, 10.0), '')
        self.assertIn('over the last', replay.price_rejection(order(limit_price='12.00'), 10.0, 10.0))
        self.assertEqual(replay.price_rejection(order(order_type='STOP_LOSS', limit_price=None), 10.0, 10.0), '')
        broker = replay.ReplayBroker(10000.0)
        broker.update_prices({'RUN': 2.86})
        with self.assertRaises(BrokerError) as caught:
            broker.place([far])
        self.assertIn('PRICE_AGGRESSIVE', caught.exception.code)

    def test_oca_pair_counts_the_stop_first(self):
        store = replay.BarStore(lambda s: day_bars({'10:05': (10.0, 10.5, 9.1, 9.5)}), DAY)
        broker = replay.ReplayBroker(10000.0)
        broker.place([order(client_order_id='t', side='SELL', limit_price='10.40'),
                      order(client_order_id='s', side='SELL', order_type='STOP_LOSS', limit_price=None,
                            stop_price='9.20')], 'combo')
        broker.advance(store, datetime.datetime(2026, 10, 21, 10, 0, 10), datetime.datetime(2026, 10, 21, 10, 10, 10))
        self.assertEqual(broker.orders['s']['status'], 'FILLED')
        self.assertEqual(broker.orders['t']['status'], 'CANCELLED')

    def test_bars_are_cut_to_what_had_closed(self):
        store = replay.BarStore(lambda s: day_bars({}), DAY)
        cut = store.until('RUN', datetime.datetime(2026, 10, 21, 9, 35, 10))
        self.assertEqual(cut.index[-1], pd.Timestamp('2026-10-21 09:30'))
        window = store.between('RUN', datetime.datetime(2026, 10, 21, 9, 35, 10), datetime.datetime(2026, 10, 21, 9, 40, 10))
        self.assertEqual(list(window.index), [pd.Timestamp('2026-10-21 09:35')])


class ReplayDayTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data = Path(self.tmp.name)
        self.archive = self.data / 'screeners' / 'sip' / 'reports' / 'archive'
        self.archive.mkdir(parents=True)
        self.settings = TradeSettings(tech_gate=False, extended_hours=False, max_position_dollars=1000.0, max_risk_per_trade=100.0,
                                      goal_enabled=False)

    def tearDown(self):
        self.tmp.cleanup()

    def write_list(self, stamp: str, rows: list[dict], phase: str = '', written: datetime.datetime | None = None):
        name = f"sip_daytrade_top10_{phase + '_' if phase else ''}{stamp}.csv"
        path = self.archive / name
        pd.DataFrame(rows).to_csv(path, index=False)
        if written:
            os.utime(path, (written.timestamp(), written.timestamp()))
        return path

    def run_day(self, dips, **kw):
        bars = day_bars(dips)
        return replay.replay_day(self.data, DAY, lambda s: bars, settings=self.settings, **kw)

    def test_list_write_time(self):
        self.write_list('20261021_093002', [plan_row()], written=datetime.datetime(2026, 10, 21, 9, 35, 6))
        self.write_list('20261021_090000', [plan_row()], written=datetime.datetime(2026, 10, 22, 1, 0))  # touched
        versions = replay.list_versions(self.data / 'screeners' / 'sip' / 'reports', DAY)
        self.assertEqual([v.written for v in versions],
                         [datetime.datetime(2026, 10, 21, 9, 5), datetime.datetime(2026, 10, 21, 9, 35, 6)])

    def test_no_fill_from_the_opening_bar(self):
        """The WING case: the only dip under the buy price is in the 9:30 bar, before the first entry cycle."""
        self.write_list('20261021_090000', [plan_row()], written=datetime.datetime(2026, 10, 21, 9, 7))
        result = self.run_day({'09:30': (10.0, 10.1, 9.5, 10.0)})
        self.assertEqual(result.trades, [])

    def test_dollar_sized_trade_to_target(self):
        self.write_list('20261021_090000', [plan_row()], written=datetime.datetime(2026, 10, 21, 9, 7))
        result = self.run_day({'10:00': (10.0, 10.0, 9.7, 9.8), '11:00': (10.0, 10.6, 10.0, 10.5)})
        self.assertEqual(len(result.trades), 1, result.refused)
        t = result.trades[0]
        self.assertEqual(t['Ticker'], 'RUN')
        self.assertLessEqual(t['Cost'], self.settings.max_position_dollars + 0.01)   # dollars, not 1000 shares
        self.assertEqual(t['Shares'], 102)                                           # $1000 / 9.80
        self.assertEqual(t['Result'], 'Win')
        self.assertAlmostEqual(t['Net'], 102 * (10.4 - 9.8), places=2)

    def test_refusal_gates_apply(self):
        self.write_list('20261021_090000', [plan_row(Direction='Bearish')], written=datetime.datetime(2026, 10, 21, 9, 7))
        result = self.run_day({'10:00': (10.0, 10.0, 9.7, 9.8)})
        self.assertEqual(result.trades, [])
        self.assertEqual(result.refused.get('RUN'), 'daily direction is bearish')

    def test_a_list_written_later_is_not_seen_earlier(self):
        self.write_list('20261021_120000', [plan_row()], written=datetime.datetime(2026, 10, 21, 12, 7))
        result = self.run_day({'10:00': (10.0, 10.0, 9.7, 9.8)})
        self.assertEqual(result.trades, [])                     # the dip came before the list existed

    def test_active_from_and_scratch_folder(self):
        self.write_list('20261021_090000', [plan_row()], written=datetime.datetime(2026, 10, 21, 9, 7))
        kill = self.data / 'trading' / 'KILL_paper'
        kill.parent.mkdir(parents=True)
        kill.write_text(json.dumps({'reason': 'real kill'}))     # the real kill switch never stops the replay
        result = self.run_day({'10:00': (10.0, 10.0, 9.7, 9.8)}, active_from=datetime.time(10, 30))
        self.assertEqual(result.trades, [])
        result = self.run_day({'10:00': (10.0, 10.0, 9.7, 9.8)})
        self.assertEqual(len(result.trades), 1)
        self.assertEqual(sorted(p.name for p in (self.data / 'trading').iterdir()), ['KILL_paper'])

    def test_open_at_the_end_is_marked_at_the_last_price(self):
        self.write_list('20261021_090000', [plan_row()], written=datetime.datetime(2026, 10, 21, 9, 7))
        broker_place = replay.ReplayBroker.place

        def no_flatten(self, orders, combo_id=None):          # a flatten that never goes in
            if any(o['client_order_id'].endswith('flv1') for o in orders):
                raise BrokerError('place: refused', 417, 'TEST')
            return broker_place(self, orders, combo_id)
        replay.ReplayBroker.place = no_flatten
        try:
            result = self.run_day({'10:00': (10.0, 10.0, 9.7, 9.8)})
        finally:
            replay.ReplayBroker.place = broker_place
        t = result.trades[0]
        self.assertTrue(t['Result'].startswith('Open'))
        self.assertAlmostEqual(t['Net'], 102 * (10.0 - 9.8), places=2)


class ValidationPageTests(unittest.TestCase):
    def test_trader_columns_and_page(self):
        from osa_sip import validate
        from osa_sip.report_validation import render_validation
        result = replay.ReplayResult(day=DAY, lists=3, refused={'DOWN': 'daily direction is bearish'},
                                     unfilled={'WING'})
        result.trades = [{'Day': str(DAY), 'Ticker': 'RUN', 'Session': 'Day', 'Entry': 'full', 'Exit_Mode': 'split',
                          'Result': 'Win', 'Net': 61.2, 'Net_Pct': 0.06, 'Shares': 102, 'Cost': 999.6,
                          'Avg_Buy': 9.8, 'Avg_Sell': 10.4, 'Exits': 'T1'}]
        result.total = {'Trades': 1, 'Wins': 1, 'Win_Rate': 1.0, 'Net': 61.2, 'Orders': 3, 'Note': 'flattened'}
        rows = [{'Ticker': t, 'DT_Rank': i + 1, 'Net_Dollars': 100.0, 'Net_Pct': 0.01, 'Entered': True,
                 'Average_Entry': 10.0, 'Shares_Filled': 1000} for i, t in
                enumerate(['RUN', 'WING', 'DOWN'])]
        validate.add_trader_columns(rows, result)
        self.assertEqual([r['Trader_Net'] for r in rows], [61.2, 0.0, 0.0])
        self.assertEqual(rows[1]['Trader_Result'], 'not traded: entry orders never filled')
        self.assertEqual(rows[2]['Trader_Result'], 'not traded: daily direction is bearish')
        total = validate.summary(rows, 1000)
        html = render_validation(DAY, rows, total, 1000, 'now', [], result)
        self.assertIn('Trader replay net: 61.20', html)
        self.assertIn('Net on 1,000 shares each: 300.00', html)
        self.assertLess(html.index('Trader replay net'), html.index('Plan check'))
        plain = render_validation(DAY, rows, total, 1000, 'now', [], None)     # without the replay: as before
        self.assertNotIn('Trader replay', plain)
        self.assertNotIn('Trader $', plain)


if __name__ == '__main__':
    unittest.main()
