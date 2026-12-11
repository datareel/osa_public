# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The virtual broker's session edge (broker/virtual.py, found 11/02): the news_trader core's 19:55:10 flatten placed 5
sells (WING, ACCO, FTFT, CERS, VCIG) that never filled - the virtual broker fills only from a 5 minute bar that starts
after the order, none does after 19:55:10 (the session ends at 20:00), the orders expired at 20:00 and the positions
were carried overnight. Now an urgent exit no 5 minute bar of its session can fill takes the 1 minute bars after it,
and when there are none either, it fills at the last bar's close less the slippage ('session_end_fill'). The same edge
at 09:29 (pre-market end) and 15:55. python3 -m unittest tests.test_session_edge (from python/osa_sip)
"""
import datetime
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

import pandas as pd  # noqa: E402

from osa_sip.broker.ledger import Ledger  # noqa: E402
from osa_sip.broker.virtual import VirtualBroker, at_session_edge  # noqa: E402
from test_virtual import IDEAL, Clock, order  # noqa: E402

DAY = datetime.date(2026, 11, 2)            # the Monday of the news_trader flatten
# the 19:55:10 flatten of 11/02 (ledger cores/news_trader/trading/webull/virtual/2026-11-02.jsonl): ticker, shares,
# the limit (last x (1 - ext_flatten_slippage_pct))
FLATTEN_1102 = (('WING', 2, 160.45), ('ACCO', 72, 3.97), ('FTFT', 2, 1.40), ('CERS', 557, 1.71), ('VCIG', 266, 2.33))


def t(hhmm: str, sec: int = 0) -> datetime.datetime:
    h, m = hhmm.split(':')
    return datetime.datetime.combine(DAY, datetime.time(int(h), int(m), sec))


def frame(start: str, closes, minutes: int, volume=50000) -> pd.DataFrame:
    """Bars from `start` every `minutes`, each opening at the close before it, tz-aware Eastern like the loaders."""
    idx, rows, prev = [], [], closes[0]
    for i, c in enumerate(closes):
        idx.append(t(start) + datetime.timedelta(minutes=minutes * i))
        rows.append({'Open': prev, 'High': max(prev, c) * 1.002, 'Low': min(prev, c) * 0.998, 'Close': c,
                     'Volume': volume})
        prev = c
    return pd.DataFrame(rows, index=pd.DatetimeIndex(idx).tz_localize('America/New_York'))


class SessionEdgeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / 'account.json'
        self.clock = Clock(t('19:55', 10))
        self.m5, self.m1 = {}, {}

    def broker(self, minute_bars=True, **kw):
        return VirtualBroker(self.path, 100000.0, bars=lambda s: self.m5.get(s, pd.DataFrame()), clock=self.clock,
                             ledger_dir=Path(self.tmp.name), bars1m=(lambda s: self.m1.get(s)) if minute_bars else None,
                             **{**IDEAL, **kw})

    def lines(self, event):
        path = Path(self.tmp.name) / f"{DAY:%Y-%m-%d}.jsonl"
        return [r for r in Ledger(path).records if r['event'] == event] if path.exists() else []

    def hold(self, b, symbol, shares, price):
        b.state['positions'][symbol] = {'shares': shares, 'cost': shares * price}

    def place_1102(self, minute_bars=True):
        """The five positions, their 5 minute bars up to the 19:55 bar (what the 19:55:10 process loaded) and, with
        minute_bars, their 1 minute bars to 19:59; the flatten sells at 19:55:10."""
        b = self.broker(minute_bars)
        for sym, qty, limit in FLATTEN_1102:
            last = round(limit / 0.995, 2)
            self.m5[sym] = frame('19:30', [last] * 6, 5)                     # 19:30 .. 19:55
            self.m1[sym] = frame('19:50', [last] * 10, 1)                    # 19:50 .. 19:59
            self.hold(b, sym, qty, last)
            b.update_prices({sym: last})
        self.clock.t = t('19:55', 10)
        b.place([order(f"osa261102{sym}flv1", side='SELL', qty=qty, limit=limit, session='ALL', symbol=sym)
                 for sym, qty, limit in FLATTEN_1102])
        return b

    def test_1102_flatten_fills_from_the_minute_bars(self):
        """The 11/02 case: before the fix every sell was CANCELLED at 20:00 (expired) and carried overnight."""
        b = self.place_1102()
        self.assertTrue(all(at_session_edge(o) for o in b.state['orders'].values()))
        self.clock.t = t('20:00', 3)                    # the sync that cancelled them on 11/02
        for sym, qty, limit in FLATTEN_1102:
            d = b.order(f"osa261102{sym}flv1")
            self.assertEqual(d['status'], 'FILLED', sym)
            self.assertLessEqual(d['filled_price'], limit)               # the lower of the limit and the 19:56 open
        self.assertEqual(b.positions(), {})
        self.assertEqual(len(self.lines('virtual_edge_fill')), 5)

    def test_flatten_fills_while_the_trader_waits(self):
        """The 19:57 sync of the flatten's wait already sees the 19:56 minute: filled before the session ends."""
        b = self.place_1102()
        self.clock.t = t('19:56', 30)
        self.assertEqual(b.order('osa261102WINGflv1')['status'], 'SUBMITTED')   # the 19:56 minute not closed yet
        self.clock.t = t('19:57', 1)
        d = b.order('osa261102WINGflv1')
        self.assertEqual(d['status'], 'FILLED')
        self.assertTrue(b.state['orders']['osa261102WINGflv1']['done_at'] <= t('19:57').isoformat())

    def test_no_minute_bars_session_end_fill(self):
        """No 1 minute bars at all: filled at 20:00 at the last bar's close less the slippage, logged."""
        b = self.place_1102(minute_bars=False)
        b.model.slippage_pct, b.slippage = 0.05, 0.0005
        self.clock.t = t('20:00', 3)
        d = b.order('osa261102CERSflv1')
        last = round(1.71 / 0.995, 2)
        self.assertEqual(d['status'], 'FILLED')
        self.assertAlmostEqual(d['filled_price'], round(last * (1 - 0.0005 * b.model.ext_slippage_mult), 4), places=4)
        ends = self.lines('session_end_fill')
        self.assertEqual(sorted(r['ticker'] for r in ends), sorted(s for s, _, _ in FLATTEN_1102))
        self.assertEqual(ends[0]['source'], '5m')
        self.assertEqual(b.state['orders']['osa261102CERSflv1']['note'], 'session_end_fill')
        self.assertEqual(b.positions(), {})

    def test_a_retry_after_the_session_still_expires(self):
        """The 20:01 retry: placed after its session ended, it is cancelled as before (never filled at 19:59)."""
        b = self.broker()
        self.m1['WING'] = frame('19:50', [161.25] * 10, 1)
        self.hold(b, 'WING', 2, 161.25)
        b.update_prices({'WING': 161.25})
        self.clock.t = t('20:01', 15)
        b.place([order('osa261102WINGflv2', side='SELL', qty=2, limit=160.45, session='ALL', symbol='WING')])
        self.assertEqual(b.order('osa261102WINGflv2')['status'], 'CANCELLED')
        self.assertEqual(b.positions(), {'WING': 2})

    def test_1555_market_flatten_without_its_bar(self):
        """15:55: a market flatten fills on the 15:55 bar; when that bar never came, at 16:00 at the last close."""
        b = self.broker(minute_bars=False)
        self.m5['ABC'] = frame('15:30', [10.0] * 5, 5)                   # 15:30 .. 15:50: no 15:55 bar
        self.hold(b, 'ABC', 100, 9.0)
        b.update_prices({'ABC': 10.0})
        self.clock.t = t('15:55', 10)
        b.place([order('osa261102ABCflv1', side='SELL', kind='MARKET', qty=100, symbol='ABC')])
        self.assertFalse(at_session_edge(b.state['orders']['osa261102ABCflv1']))    # its own bar may still come
        self.clock.t = t('16:00', 5)
        d = b.order('osa261102ABCflv1')
        self.assertEqual((d['status'], d['filled_price']), ('FILLED', 10.0))
        self.assertEqual(self.lines('session_end_fill')[0]['source'], '5m')

    def test_1556_watched_stop_uses_the_regular_minutes(self):
        """A watched-stop sell at 15:56 (session ALL): no regular 5 minute bar is left, so the 15:57 minute fills it."""
        b = self.broker()
        self.m1['ABC'] = frame('15:50', [10.0, 9.9, 9.8, 9.7, 9.6, 9.5, 9.4, 9.3, 9.2, 9.1], 1)
        self.hold(b, 'ABC', 100, 10.5)
        b.update_prices({'ABC': 9.5})
        self.clock.t = t('15:56', 20)
        b.place([order('osa261102ABCxsv1', side='SELL', qty=100, limit=9.40, session='ALL', symbol='ABC')])
        self.clock.t = t('15:58', 1)
        d = b.order('osa261102ABCxsv1')
        self.assertEqual((d['status'], d['filled_price']), ('FILLED', 9.4))     # the 15:57 minute traded 9.40-9.42

    def test_edge_minute_never_fills_a_sell_under_its_limit(self):
        """11/04: a limit sell never fills under its limit. The 15:57 minute opened 9.40 and never traded at the 9.45
        limit: no fill there (it used to fill at the 9.40 open); the walk-down or the session-end fallback sells it."""
        b = self.broker()
        self.m1['ABC'] = frame('15:50', [10.0, 9.9, 9.8, 9.7, 9.6, 9.5, 9.4, 9.3, 9.2, 9.1], 1)
        self.hold(b, 'ABC', 100, 10.5)
        b.update_prices({'ABC': 9.5})
        self.clock.t = t('15:56', 20)
        b.place([order('osa261102ABCxsv1', side='SELL', qty=100, limit=9.45, session='ALL', symbol='ABC')])
        self.clock.t = t('15:58', 1)
        self.assertEqual(b.order('osa261102ABCxsv1')['status'], 'SUBMITTED')

    def test_0929_premarket_end(self):
        """09:26: the last pre-market minutes fill it before the open (the 9:30 bar is another session)."""
        b = self.broker()
        self.m1['ABC'] = frame('09:20', [5.0, 5.0, 5.0, 5.0, 5.0, 5.0, 5.0, 4.98, 4.97, 4.96], 1)
        self.hold(b, 'ABC', 100, 5.2)
        b.update_prices({'ABC': 5.0})
        self.clock.t = t('09:26', 30)
        b.place([order('osa261102ABCxsv1', side='SELL', qty=100, limit=4.95, session='ALL', symbol='ABC')])
        self.assertTrue(at_session_edge(b.state['orders']['osa261102ABCxsv1']))
        self.clock.t = t('09:28', 2)
        d = b.order('osa261102ABCxsv1')
        self.assertEqual((d['status'], d['filled_price']), ('FILLED', 4.95))   # the lower of limit 4.95 and open 5.00

    def test_normal_orders_unchanged(self):
        """A target limit (not urgent) placed at 19:55:10 still just expires; an urgent sell at 19:30 still waits for
        the 5 minute bars."""
        b = self.broker()
        self.m1['ABC'] = frame('19:50', [5.0] * 10, 1)
        self.hold(b, 'ABC', 100, 4.0)
        b.update_prices({'ABC': 5.0})
        self.clock.t = t('19:55', 10)
        b.place([order('osa261102ABCx1v1t', side='SELL', qty=100, limit=6.0, session='ALL', symbol='ABC')])
        self.clock.t = t('20:00', 3)
        self.assertEqual(b.order('osa261102ABCx1v1t')['status'], 'CANCELLED')
        self.clock.t = t('19:30', 10)
        b2 = VirtualBroker(Path(self.tmp.name) / 'b2.json', 1000.0, bars=lambda s: pd.DataFrame(), clock=self.clock,
                           bars1m=lambda s: self.m1.get(s), **IDEAL)
        b2.state['positions']['ABC'] = {'shares': 1, 'cost': 4.0}
        b2.update_prices({'ABC': 5.0})
        b2.place([order('osa261102ABCflv1', side='SELL', qty=1, limit=4.9, session='ALL', symbol='ABC')])
        self.assertFalse(at_session_edge(b2.state['orders']['osa261102ABCflv1']))


if __name__ == '__main__':
    unittest.main()
