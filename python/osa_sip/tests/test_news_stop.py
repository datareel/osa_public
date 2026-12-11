# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The news book's stops (broker/news_stop.py): start, ratchet, a closed bar's close only, never in a halt."""

import datetime
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

import pandas as pd  # noqa: E402

from osa_sip.broker import news_stop as N  # noqa: E402
from osa_sip.broker.settings import TradeSettings  # noqa: E402

DAY = datetime.date(2026, 10, 21)


def bars(rows):
    """{'HH:MM': (o, h, l, c)} 5 minute bars on DAY (naive US Eastern), volume 1000."""
    keys = sorted(rows)
    return pd.DataFrame([dict(zip(('Open', 'High', 'Low', 'Close'), rows[k]), Volume=1000) for k in keys],
                        index=pd.DatetimeIndex([datetime.datetime.combine(DAY, datetime.time(*map(int, k.split(':'))))
                                                for k in keys]))


def at(hhmm):
    return datetime.datetime.combine(DAY, datetime.time(*map(int, hhmm.split(':'))))


class NewsStopTests(unittest.TestCase):
    S = TradeSettings()

    def test_start(self):
        self.assertAlmostEqual(N.start_stop(10.0, 0.2, None, self.S), 9.4)          # 3 ATRs
        self.assertAlmostEqual(N.start_stop(10.0, 0.2, 9.6, self.S), 9.6)           # the pre-news base is higher
        self.assertAlmostEqual(N.start_stop(10.0, 0.01, None, self.S), 9.8)         # at least 2% under
        self.assertAlmostEqual(N.start_stop(10.0, 2.0, None, self.S), 7.5)          # at most 25% under
        self.assertAlmostEqual(N.start_stop(0.50, None, None, self.S), 0.49)        # no ATR: 2% under

    def test_ratchet(self):
        self.assertEqual(N.ratchet(9.4, 10.0, 10.3, 0.2, None, self.S), 9.4)        # under 2 ATRs: stays
        self.assertAlmostEqual(N.ratchet(9.4, 10.0, 12.0, 0.2, None, self.S), 11.4)  # trails 3 ATRs under the high
        self.assertAlmostEqual(N.ratchet(9.4, 10.0, 12.0, 0.2, 11.0, self.S), 11.0)  # never over VWAP
        self.assertEqual(N.ratchet(11.5, 10.0, 12.0, 0.2, None, self.S), 11.5)      # never lower

    def test_trigger_needs_a_closed_bar_close(self):
        b = bars({'10:00': (10, 10.2, 9.9, 10.1), '10:05': (10.1, 10.2, 9.0, 10.0)})   # a wick to 9.0
        self.assertFalse(N.triggered(N.closed(b, at('10:10')), 9.4))
        b2 = bars({'10:00': (10, 10.2, 9.9, 10.1), '10:05': (10.1, 10.1, 9.2, 9.3)})
        self.assertFalse(N.triggered(N.closed(b2, at('10:08')), 9.4))               # the bar is not closed yet
        self.assertTrue(N.triggered(N.closed(b2, at('10:10')), 9.4))

    def test_halt(self):
        b = bars({'10:00': (10, 10.2, 9.9, 10.1)})
        self.assertTrue(N.halted(b, at('10:06'), halt_open=True))
        self.assertFalse(N.halted(b, at('10:06'), halt_open=False))
        self.assertTrue(N.halted(b, at('10:30'), halt_open=False))                  # no new bar for 30 minutes

    def test_pre_news_base_and_atr(self):
        b = bars({'09:30': (10, 10.1, 9.7, 10), '09:35': (10, 10.2, 9.8, 10.1), '10:40': (10, 11, 9, 10)})
        self.assertEqual(N.pre_news_base(b, at('10:00')), 9.7)
        self.assertIsNone(N.pre_news_base(b, None))
        self.assertGreater(N.atr(b), 0)
        self.assertGreater(N.vwap(b), 9)


class TraderNewsStopTests(unittest.TestCase):
    def test_watched_stop_on_a_close_not_a_wick(self):
        from test_broker import Harness, plan_row, v1_settings
        from test_news_trading import NEWS
        h = Harness()
        try:
            h.settings = v1_settings(news_max_position_dollars=1000.0, news_max_risk_per_trade=1e6)
            h.write([plan_row(Ticker='NEWS', **NEWS)])
            h.trader(at('10:00')).cycle()
            t = h.trader(at('10:01'))
            for o in t.ledger.state().open_orders('NEWS', 'entry'):
                t.ledger.append('status', client_order_id=o['client_order_id'], ticker='NEWS', status='FILLED',
                                filled_qty=o['quantity'], filled_price=o['limit_price'])
            wick = bars({'10:00': (9.8, 9.9, 9.7, 9.8), '10:05': (9.8, 9.9, 8.0, 9.7)})
            t = h.trader(at('10:11'), bars_loader=lambda s: wick)
            state = t.ledger.state()
            t._manage_news('NEWS', state.held()['NEWS'], state, {}, {'NEWS': 9.7})
            recs = t.ledger.records
            stop = [r for r in recs if r['event'] == 'stop_level' and r.get('book') == 'news'][-1]['stop_price']
            self.assertLess(stop, 9.7)
            self.assertFalse([r for r in recs if r['event'] == 'placed' and r['intent']['leg'] == 'xs'])
            exits = [r for r in recs if r['event'] == 'placed' and r['intent']['purpose'] == 'exit']
            self.assertEqual(exits[0]['intent']['order_type'], 'LIMIT')          # a cap only, no resting stop
            drop = bars({'10:00': (9.8, 9.9, 9.7, 9.8), '10:05': (9.8, 9.9, 7.0, 7.1)})   # under the 25% cap stop
            t = h.trader(at('10:16'), bars_loader=lambda s: drop)
            state = t.ledger.state()
            t._manage_news('NEWS', state.held()['NEWS'], state, {}, {'NEWS': 7.1})
            reasons = [r.get('reason', '') for r in t.ledger.records if r['event'] == 'cancel_requested'] + \
                [r['intent'].get('leg') for r in t.ledger.records if r['event'] == 'placed']
            self.assertTrue(any('news stop' in str(x) for x in reasons) or 'xs' in reasons, reasons)
        finally:
            h.close()


    def _held(self, **over):
        from test_broker import Harness, plan_row, v1_settings
        from test_news_trading import NEWS
        h = Harness()
        self.addCleanup(h.close)
        h.settings = v1_settings(news_max_position_dollars=1000.0, news_max_risk_per_trade=1e6, **over)
        h.write([plan_row(Ticker='NEWS', **NEWS)])
        h.trader(at('10:00')).cycle()
        t = h.trader(at('10:01'))
        for o in t.ledger.state().open_orders('NEWS', 'entry'):
            t.ledger.append('status', client_order_id=o['client_order_id'], ticker='NEWS', status='FILLED',
                            filled_qty=o['quantity'], filled_price=o['limit_price'])
        return h

    def test_resting_stop_in_the_regular_session(self):
        """11/02 WETO: a news position had a target only; now 9:30-16:00 a STOP_LOSS rests at the watched stop and
        follows it up."""
        h = self._held()
        flat = bars({'10:00': (9.8, 9.9, 9.7, 9.8), '10:05': (9.8, 9.9, 9.6, 9.8)})
        t = h.trader(at('10:11'), bars_loader=lambda s: flat)
        state = t.ledger.state()
        t._manage_news('NEWS', state.held()['NEWS'], state, {}, {'NEWS': 9.8})
        stop = [r for r in t.ledger.records if r['event'] == 'stop_level' and r.get('book') == 'news'][-1]['stop_price']
        legs = {r['intent']['order_type']: r['intent'] for r in t.ledger.records
                if r['event'] == 'placed' and r['intent']['purpose'] == 'exit'}
        self.assertEqual(set(legs), {'LIMIT', 'STOP_LOSS'})
        self.assertEqual(legs['STOP_LOSS']['stop_price'], stop)
        self.assertEqual(legs['STOP_LOSS']['quantity'], legs['LIMIT']['quantity'])
        up = bars({'10:00': (9.8, 9.9, 9.7, 9.8), '10:05': (9.8, 12.5, 9.8, 12.4), '10:10': (12.4, 12.6, 12.3, 12.5)})
        t = h.trader(at('10:16'), bars_loader=lambda s: up)
        state = t.ledger.state()
        t._manage_news('NEWS', state.held()['NEWS'], state, {}, {'NEWS': 12.5})
        raised = [r for r in t.ledger.records if r['event'] == 'stop_level' and r.get('book') == 'news'][-1]['stop_price']
        self.assertGreater(raised, stop)
        rep = [r for r in t.ledger.records if r['event'] == 'replaced' and r.get('stop_price')]
        self.assertEqual(rep[-1]['stop_price'], raised)

    def test_quiet_tape_never_raises_the_stop_over_the_market(self):
        """11/02 WETO 14:00: hours after the 1.04 high a quiet tape shrank the ATR, the trail (high - 3 ATR, under
        VWAP) rose to 0.9652 with the market at 0.847 and the position was sold at 0.85. The trail uses the ATR at the
        high, and a raise never lands at or over the last close."""
        h = self._held()
        rows = {'10:00': (9.8, 9.9, 9.7, 9.8), '10:05': (9.8, 12.5, 9.8, 12.4), '10:10': (12.4, 12.4, 10.1, 10.2)}
        for k in range(20):                     # 10:15 .. 11:50: a flat, quiet tape just over the cost
            m = 15 + 5 * k
            rows[f"{10 + m // 60}:{m % 60:02d}"] = (10.05, 10.08, 10.02, 10.05)
        quiet = bars(rows)
        t = h.trader(at('11:56'), bars_loader=lambda s: quiet)
        state = t.ledger.state()
        t._manage_news('NEWS', state.held()['NEWS'], state, {}, {'NEWS': 10.05})
        stops = [r['stop_price'] for r in t.ledger.records if r['event'] == 'stop_level' and r.get('book') == 'news']
        self.assertLess(stops[-1], 10.05)
        sells = [r for r in t.ledger.records if r['event'] == 'placed' and r['intent']['leg'] == 'xs']
        self.assertEqual(sells, [])
        self.assertFalse([r for r in t.ledger.records if r['event'] == 'ext_stop'])

    def test_off_is_a_limit_only(self):
        h = self._held(news_resting_stop=False)
        flat = bars({'10:00': (9.8, 9.9, 9.7, 9.8), '10:05': (9.8, 9.9, 9.6, 9.8)})
        t = h.trader(at('10:11'), bars_loader=lambda s: flat)
        state = t.ledger.state()
        t._manage_news('NEWS', state.held()['NEWS'], state, {}, {'NEWS': 9.8})
        kinds = [r['intent']['order_type'] for r in t.ledger.records if r['event'] == 'placed' and r['intent']['purpose'] == 'exit']
        self.assertEqual(kinds, ['LIMIT'])


if __name__ == '__main__':
    unittest.main()
