# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The candlestick-only core (candle_mode, broker/candles.py): book-pattern entries with the pattern's own stop and
target, 1,000 shares at a marketable limit, the price range, the 2 minute unfilled cancel, the time stop, exit
patterns tightening the stop, entry_type 'candle'. python3 -m unittest tests.test_candles
"""
import datetime
import sys
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

from osa_sip.broker import candles  # noqa: E402
from osa_sip.broker.settings import TradeSettings  # noqa: E402
from osa_sip.broker.trader import _pattern_use, entry_type  # noqa: E402
from test_broker import DAY  # noqa: E402
from test_plan_rules import at  # noqa: E402
from test_safety_exits import SafetyBase  # noqa: E402

# the pattern thread's samples (11/02): a book long and a bearish exit item
TNMG = {'name': 'abcd_bull', 'tf': '5m', 'direction': 'long', 'score': 0.6, 'use': 'entry', 'verdict': 'UNTESTED',
        'entry': 4.085, 'entry_rule': 'break_level', 'stop': 3.75, 'target': 4.755, 'reward_risk': 2.0,
        'book_ref': 'Aziz-HTDTL 2.1', 'rule_source': 'book', 'stop_rule': 'bar_low', 'target_rule': '2r',
        'pattern_stop': 3.9, 'time': 't1'}
XPER = {'name': 'bear_marubozu', 'tf': '1m', 'direction': 'short', 'score': -0.5, 'verdict': 'UNTESTED',
        'entry': None, 'stop': None, 'target': None, 'exit_trigger': 5.46, 'time': 't2'}


def cs(**over):
    return TradeSettings(**{'candle_mode': True, **over})


class PickTests(unittest.TestCase):
    def test_book_long_is_picked_with_its_own_levels(self):
        item = candles.pick([TNMG, XPER], 4.10, cs(), _pattern_use)
        self.assertIs(item, TNMG)
        lv = candles.levels(item, 4.10, cs())
        self.assertEqual(lv['Buy_Start'], round(4.10 * 1.005, 2))                    # marketable: last + 0.5 %
        self.assertEqual(lv['Stop_Exit'], 3.75)                                      # the book stop (wider than 3 %)
        self.assertEqual(lv['Sell_Target_1'], 4.75)                                  # 4.755 at the $0.01 tick
        self.assertEqual(lv['Sell_Target_1'], lv['Sell_Target_2'])

    def test_not_triggered_low_rr_bearish_and_book_only(self):
        self.assertIsNone(candles.pick([TNMG], 4.0, cs(), _pattern_use))             # under the entry 4.085
        self.assertIs(candles.pick([{**TNMG, 'entry_rule': 'close'}], 4.0, cs(), _pattern_use)['name'], 'abcd_bull')
        self.assertIsNone(candles.pick([{**TNMG, 'reward_risk': 1.2}], 4.1, cs(), _pattern_use))
        self.assertIsNone(candles.pick([XPER], 9.0, cs(), _pattern_use))              # no entry: never bought
        self.assertIsNone(candles.pick([{**TNMG, 'entry': None}], 9.0, cs(), _pattern_use))
        general = {**TNMG, 'rule_source': 'general'}
        self.assertIs(candles.pick([general], 4.1, cs(), _pattern_use), general)
        self.assertIsNone(candles.pick([general], 4.1, cs(candle_rule_source='book_only'), _pattern_use))
        self.assertIsNone(candles.pick([{**TNMG, 'book_ref': '', 'name': 'not_in_books'}], 4.1, cs(), _pattern_use))

    def test_book_entry(self):
        """design rule 11/02 "book only" = the entry pattern from the books: a general stop / target is fine, a general-only
        row is not."""
        s = cs(candle_rule_source='book_entry')
        mixed = {**TNMG, 'rule_source': 'entry book, stop general, target general'}
        self.assertIs(candles.pick([mixed], 4.1, s, _pattern_use), mixed)
        self.assertIs(candles.pick([TNMG], 4.1, s, _pattern_use), TNMG)
        self.assertIsNone(candles.pick([{**TNMG, 'rule_source': 'general'}], 4.1, s, _pattern_use))
        self.assertIsNone(candles.pick([{**TNMG, 'rule_source': 'entry general, stop book, target book'}], 4.1, s,
                                       _pattern_use))
        self.assertIsNone(candles.pick([mixed], 4.1, cs(candle_rule_source='book_only'), _pattern_use))

    def test_stop_floor_and_fallbacks(self):
        tight = {**TNMG, 'stop': 4.05}                                               # 1.5 % under the buy: 3 % floor
        self.assertEqual(candles.levels(tight, 4.10, cs())['Stop_Exit'], round(4.12 * 0.97, 2))
        lv = candles.levels({**TNMG, 'stop': None, 'pattern_stop': None, 'target': None}, 4.10, cs())
        self.assertEqual(lv['Stop_Exit'], round(4.12 * 0.8, 2))                      # no stop: -20 %
        self.assertEqual(lv['Sell_Target_1'], round(4.12 + 2 * (4.12 - lv['Stop_Exit']), 2))   # no target: 2R

    def test_a_gainers_only_row_has_a_price(self):
        """11/02 12:30: POM / FUTG / BYSI / WETO (Alpaca gainers rows: Price, no Close) were refused 'price None'."""
        from osa_sip.broker import planner
        r = candles.row({'Ticker': 'POM', 'Price': 2.1, 'Source': 'Alpaca SIP gainers'}, 'POM', TNMG, 4.1, cs(), '2026-11-02',
                        'regular')
        self.assertEqual((r['Close'], r['Reference_Price']), (4.1, 4.1))
        self.assertNotIn('price None', planner.eligible(r, TradeSettings(min_day_trade_score=0)) or '')

    def test_risk_capped_shares(self):
        row = {'Buy_Start': 4.12, 'Stop_Exit': 3.75}
        self.assertEqual(candles.shares(row, cs(max_risk_per_trade=500.0)), 1000)      # 1,351 at the risk: candle_shares
        self.assertEqual(candles.shares(row, cs(max_risk_per_trade=100.0)), int(100 // (4.12 - 3.75)))
        self.assertEqual(candles.shares(row, cs(max_risk_per_trade=0.0)), 1000)           # 0: off
        self.assertEqual(candles.shares(row, cs(max_risk_per_trade=1e12)), 1000)          # 1e12: off
        self.assertEqual(candles.shares({'Buy_Start': 4.12}, cs(max_risk_per_trade=100.0)), 1000)   # no stop: as before
        self.assertEqual(candles.risk_cap(cs(max_risk_per_trade=0.0)), candles.RISK_OFF)
        self.assertEqual(candles.risk_cap(cs(max_risk_per_trade=250.0)), 250.0)

    def test_price_range_and_entry_type(self):
        s = cs()
        self.assertIsNone(candles.in_range({'Close': 12.0}, s))
        self.assertEqual(candles.in_range({'Close': 0.02}, s), 0.02)
        self.assertEqual(entry_type({'Model': 'candle'}), 'candle')
        self.assertFalse(TradeSettings(candle_mode=True).live_settings().candle_mode)


class CandleCoreTests(SafetyBase):
    def core(self, items, when='10:26', **over):
        from osa_sip.broker import trader as tr
        over = {'candle_max_price': 100.0, **over}      # RUN trades near $12 (the core's default range ends at $10)
        trader = self.list_setup(at(when), self.spike_bars(), list_runner_min_gain_pct=0.0, candle_mode=True,
                                 max_total_exposure=1e6, max_open_positions=20, pattern_mode='all', tech_gate=True,
                                 **over)
        return trader, mock.patch.object(tr.pattern_signal_mod, 'pattern_checks', return_value=items)

    def test_entry_shares_levels_and_ledger(self):
        last = float(self.spike_bars()['Close'].iloc[-1])
        item = {**TNMG, 'entry': last - 0.05, 'stop': last * 0.9, 'target': last * 1.2}
        trader, patch = self.core([item])
        with patch:
            t = trader()
            t.cycle()
        lv = [r for r in t.ledger.records if r['event'] == 'entry_levels' and r['ticker'] == 'RUN']
        self.assertEqual(len(lv), 1, [r for r in t.ledger.records if r['event'] == 'refused'])
        self.assertEqual((lv[0]['model'], lv[0]['entry_type']), ('candle', 'candle'))
        self.assertEqual(lv[0]['candle']['Book_Ref'], 'Aziz-HTDTL 2.1')
        self.assertEqual(lv[0]['levels']['Stop_Exit'], round(last * 0.9, 2))
        placed = [r['intent'] for r in t.ledger.records if r['event'] == 'placed' and r['intent']['ticker'] == 'RUN']
        self.assertEqual([(p['leg'], p['quantity']) for p in placed], [('b1', 1000)])
        self.assertEqual(placed[0]['limit_price'], round(last * 1.005, 2))

    def test_max_risk_per_trade_caps_the_shares(self):
        """11/04-11/05: 1,000 shares went in whatever the stop (the risk key was 1e12 on the candle path). Now
        min(candle_shares, floor(max_risk_per_trade / (buy - stop))); 0 or 1e12 keeps candle_shares."""
        last = float(self.spike_bars()['Close'].iloc[-1])
        item = {**TNMG, 'entry': last - 0.05, 'stop': last * 0.9, 'target': last * 1.2}
        for risk in (500.0, 0.0, 1e12):
            trader, patch = self.core([item], max_risk_per_trade=risk)
            with patch:
                t = trader()
                t.cycle()
            lv = [r for r in t.ledger.records if r['event'] == 'entry_levels' and r['ticker'] == 'RUN']
            buy, stop = lv[0]['levels']['Buy_Start'], lv[0]['levels']['Stop_Exit']
            placed = [r['intent'] for r in t.ledger.records if r['event'] == 'placed' and r['intent']['ticker'] == 'RUN']
            want = int(500.0 // (buy - stop)) if risk == 500.0 else 1000
            self.assertLess(int(500.0 // (buy - stop)), 1000)
            self.assertEqual([p['quantity'] for p in placed], [want], risk)
            self.assertLessEqual(placed[0]['quantity'] * (buy - stop), risk if risk == 500.0 else 1e12)

    def test_over_the_broker_size_limit_is_refused_not_sent(self):
        """11/02 13:00-13:05: 1,000 BYSI / SEGG / GNTA over 1 % of the average daily volume were rejected by the virtual
        broker and tripped the reject storm kill: the trader refuses them before sending."""
        import types
        last = float(self.spike_bars()['Close'].iloc[-1])
        item = {**TNMG, 'entry': last - 0.05, 'stop': last * 0.9, 'target': last * 1.2}
        for adv, sent in ((50_000, False), (500_000, True)):
            trader, patch = self.core([item])
            with patch:
                t = trader()
                t.broker.model = types.SimpleNamespace(max_order_pct_adv=1.0)
                t.broker.average_daily_volume = lambda symbol, day, adv=adv: adv
                t.cycle()
            placed = [r for r in t.ledger.records if r['event'] == 'placed' and r['intent']['ticker'] == 'RUN']
            refused = [r['reason'] for r in t.ledger.records if r['event'] == 'refused' and r['ticker'] == 'RUN']
            self.assertEqual(bool(placed), sent, refused)
            if not sent:
                self.assertTrue(any(r.startswith('liquidity: 1,000 shares over 1% of the average daily volume 50,000')
                                    for r in refused), refused)
                self.assertFalse(any(r['event'] == 'reject' for r in t.ledger.records))

    def test_out_of_range_never_looked_at(self):
        trader, patch = self.core([TNMG], candle_max_price=5.0)       # RUN trades near 12
        with patch as pc:
            trader().cycle()
        pc.assert_not_called()

    def test_unfilled_buy_cancelled_after_two_minutes(self):
        last = float(self.spike_bars()['Close'].iloc[-1])
        item = {**TNMG, 'entry': last - 0.05, 'stop': last * 0.9, 'target': last * 1.2}
        trader, patch = self.core([item], candle_entry_pad_pct=0.0)
        with patch:
            trader().cycle()
            self.clock['t'] = at('10:29')
            t = trader()
            t.cycle()
        self.assertTrue([r for r in t.ledger.records if r['event'] == 'cancel_requested'
                         and 'candle buy unfilled' in (r.get('reason') or '')])

    def test_time_stop_sells(self):
        last = float(self.spike_bars()['Close'].iloc[-1])
        item = {**TNMG, 'entry': last - 0.05, 'stop': last * 0.7, 'target': last * 1.5}
        trader, patch = self.core([item], candle_max_hold_min=20.0, candle_entry_ttl_min=0.0)
        with patch:
            trader().cycle()
        day = datetime.datetime.combine(DAY, datetime.time(10, 25))
        flat = [(day + datetime.timedelta(minutes=5 * i), (last, last * 1.01, last * 0.98, last, 100000))
                for i in range(10)]
        self.data['RUN'] = self.spike_bars(flat)
        self.b._bars.clear()
        with mock.patch('osa_sip.broker.trader.pattern_signal_mod.pattern_checks', return_value=[]):
            for when in ('10:36', '10:50', '10:58'):
                self.clock['t'] = at(when)
                t = trader()
                t.cycle()
        exits = [r for r in t.ledger.records if r['event'] == 'plan_exit' and r['ticker'] == 'RUN']
        self.assertTrue(exits and 'time stop' in exits[-1]['reason'], [r['event'] for r in t.ledger.records][-12:])

    def test_off_is_the_list_as_before(self):
        trader = self.list_setup(at('10:26'), self.spike_bars(), list_runner_min_gain_pct=0.0)
        t = trader()
        t.cycle()
        lv = [r for r in t.ledger.records if r['event'] == 'entry_levels' and r['ticker'] == 'RUN']
        self.assertEqual(lv[0]['entry_type'], 'plan_limit')


if __name__ == '__main__':
    unittest.main()
