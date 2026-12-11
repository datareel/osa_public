# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The book / tape reads (broker/depth.py, memory only): the depth cap fallback and its (in-process) memory, the upgrade
once the API returns more than one level, each in-memory field on synthetic books and tapes, the wall / spoof tracker
on snapshot sequences (absorbed by prints, pulled with no prints, walking away, flickering), never blocking or
raising, the rate window and budget (WebullBroker._try_call), the trader's entry line (Alpaca tape fields only) and
held samples (no lines), and the journal scorecard (Alpaca tape fields only; old book fields and depth_wall lines
ignored). The non-display guarantees and book_narrative: tests/test_depth_nondisplay.py.
Offline: python3 -m unittest tests.test_depth_shadow (from python/osa_sip)
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent.parent / 'osa_news'))

from osa_sip import journal  # noqa: E402
from osa_sip.broker import depth  # noqa: E402
from osa_sip.broker.apis import webull  # noqa: E402
from osa_sip.broker.base import BrokerError, EndpointLimiter, RateBudget  # noqa: E402

T0 = 1793700000.0                   # an epoch on 2026-11-03 (ET)
CAP_ERR = 'depth: HTTP Status: 417, Code: ILLEGAL_PARAMETER, Msg: depth not more than 1, RequestID: x'


def book(bid=10.00, ask=10.01, n=1, size=100, tick=0.01, walls=None):
    """A get_quotes body: n levels a side, `size` each, plus walls {price: size} (replacing that level's size)."""
    walls = walls or {}
    bids = [{'price': f"{bid - i * tick:.2f}", 'size': str(size)} for i in range(n)]
    asks = [{'price': f"{ask + i * tick:.2f}", 'size': str(size)} for i in range(n)]
    for lv in bids + asks:
        p = round(float(lv['price']), 2)
        if p in walls:
            lv['size'] = str(walls[p])
    return {'symbol': 'RUN', 'bids': bids, 'asks': asks}


class FakeDepthBroker:
    """Webull's depth / tick reads as the collector sees them: `max_levels` (1 = Nasdaq Basic: more is refused)."""

    def __init__(self, max_levels=1, n=20, walls=None, prints=None, tick_error=None):
        self.max_levels, self.n, self.walls = max_levels, n, walls or {}
        self.prints = prints or []
        self.tick_error = tick_error
        self.asked, self.tick_calls = [], 0
        self.depth_options = {'depth_shadow': True, 'depth_levels': 20}

    def depth_quote(self, symbol, depth):
        self.asked.append(depth)
        if depth > self.max_levels:
            raise BrokerError(CAP_ERR, 417, 'ILLEGAL_PARAMETER')
        return book(n=min(depth, self.n, self.max_levels), walls=self.walls)

    def ticks(self, symbol, count=200):
        self.tick_calls += 1
        if self.tick_error:
            raise self.tick_error
        return {'symbol': symbol, 'result': [{'time': str(int(t * 1000)), 'price': str(p), 'volume': str(v)}
                                             for t, p, v in self.prints]}


class Clock:
    def __init__(self, t=T0):
        self.t = t

    def __call__(self):
        return self.t


class CollectorTests(unittest.TestCase):
    def setUp(self):
        self.mem = {}                                           # the process memory of these collectors
        self.clock = Clock()

    def col(self, broker, **kw):
        return depth.DepthCollector(broker, 20, clock=self.clock, trades=kw.pop('trades', None), memory=self.mem, **kw)

    def test_fallback_and_remembered_cap(self):
        b = FakeDepthBroker(max_levels=1)
        c = self.col(b)
        f, _w = c.sample('RUN', 10.0)
        self.assertEqual(b.asked, [20, 1])                      # refused at 20, then 1 at once
        self.assertEqual(f['depth_levels'], 1)
        self.assertEqual(f['spread_pct'], round(100 * 0.01 / 10.005, 4))
        self.assertIsNone(f['ask_wall'])                        # one level: no book fields
        self.assertEqual(self.mem['cap']['levels'], 1)
        # remembered (by another collector of the process too): 1 level only, for 30 minutes
        b.asked.clear()
        self.clock.t += 29 * 60
        self.col(b).sample('RUN', 10.0)
        self.assertEqual(b.asked, [1])
        # then asked again
        b.asked.clear()
        self.clock.t += 2 * 60
        self.col(b).sample('RUN', 10.0)
        self.assertEqual(b.asked, [20, 1])

    def test_auto_upgrade_when_levels_appear(self):
        b = FakeDepthBroker(max_levels=1)
        self.col(b).sample('RUN', 10.0)
        b.max_levels = 50                                       # TotalView switched on: no code change
        b.asked.clear()
        self.clock.t += 31 * 60
        f, _w = self.col(b).sample('RUN', 10.0)
        self.assertEqual(b.asked, [20])
        self.assertEqual(f['depth_levels'], 20)
        self.assertIsNotNone(f['bid_stack_depth'])
        self.assertIsNotNone(f['ask_wall'])
        self.assertNotIn('cap', self.mem)
        self.assertIn('l2_seen', self.mem)

    def test_other_refusal_is_not_a_cap(self):
        class B(FakeDepthBroker):
            def depth_quote(self, symbol, depth):
                self.asked.append(depth)
                raise BrokerError('depth: HTTP 403 MARKET_DATA_NOT_SUBSCRIBED', 403, 'X')
        b = B()
        f, w = self.col(b).sample('RUN', 10.0)
        self.assertEqual((b.asked, w), ([20], []))
        self.assertEqual(f, dict.fromkeys(depth.DEPTH_KEYS))

    def test_never_blocks_or_raises(self):
        class Boom(FakeDepthBroker):
            def depth_quote(self, symbol, depth):
                raise RuntimeError('socket')

        class Skip(FakeDepthBroker):
            def depth_quote(self, symbol, depth):
                self.asked.append(depth)
                return None                                     # the window had no room: skipped
        self.assertEqual(self.col(Boom()).sample('RUN', 10.0), (dict.fromkeys(depth.DEPTH_KEYS), []))
        s = Skip()
        c = self.col(s)
        self.assertEqual(c.sample('RUN', 10.0)[0], dict.fromkeys(depth.DEPTH_KEYS))
        self.assertEqual((s.asked, c.calls['skipped']), ([20], 1))
        self.assertEqual(self.col(FakeDepthBroker()).sample('RUN', 10.0)[0]['depth_levels'], 1)

    def test_ticks_refused_then_alpaca(self):
        b = FakeDepthBroker(tick_error=BrokerError('ticks: HTTP 403 NOT_SUBSCRIBED', 403, 'X'))
        got = []

        def trades(symbol, start, end):
            got.append(symbol)
            return [(end - 30, 10.0, 50), (end - 20, 10.0, 300)]
        c = self.col(b, trades=trades)
        f, _w = c.sample('RUN', 10.0)
        self.assertEqual((f['tape_source'], f['tape_odd_lot_share'], f['tape_avg_size']), ('alpaca', 0.5, 175.0))
        self.clock.t += 60
        self.col(b, trades=trades).sample('RUN', 10.0)
        self.assertEqual(b.tick_calls, 1)                       # get_tick not asked again for 30 min
        self.assertEqual(got, ['RUN', 'RUN'])

    def test_held_throttle(self):
        c = self.col(FakeDepthBroker())
        self.assertEqual(c.due_held(['A', 'B']), ['A', 'B'])
        c.sample('A', 10.0, kind='held')
        self.assertEqual(c.due_held(['A', 'B']), ['B'])
        self.clock.t += 61
        self.assertEqual(c.due_held(['A', 'B']), ['B', 'A'])    # stalest first
        self.assertEqual(len(c.due_held([f"S{i}" for i in range(10)])), depth.HELD_PER_PASS)

    def test_tape_shadow_is_alpaca_only(self):
        b = FakeDepthBroker()
        c = self.col(b, trades=lambda symbol, start, end: [(end - 30, 10.0, 50), (end - 20, 10.0, 300)])
        f = c.tape_shadow('RUN')
        self.assertEqual((f['tape_source'], f['tape_odd_lot_share']), ('alpaca', 0.5))
        self.assertEqual((b.asked, b.tick_calls), ([], 0))      # no Webull call
        self.assertEqual(self.col(b).tape_shadow('RUN'), dict.fromkeys(depth.TAPE_KEYS))


class FieldTests(unittest.TestCase):
    def test_l1(self):
        f = depth.l1_fields([(10.0, 200)], [(10.2, 500)], [])
        self.assertEqual((f['spread_pct'], f['top_of_book_imbalance'], f['tob_ask_heavy'], f['spread_wide']),
                         (round(100 * 0.2 / 10.1, 4), 2.5, True, True))
        self.assertIsNone(f['spread_trend'])
        self.assertEqual(depth.l1_fields([(10.0, 1)], [(10.2, 1)], [0.5, 0.6])['spread_trend'], 'widening')
        self.assertEqual(depth.l1_fields([(10.0, 1)], [(10.01, 1)], [0.5, 0.6])['spread_trend'], 'narrowing')
        self.assertEqual(depth.l1_fields([(10.0, 1)], [(10.05, 1)], [0.5, 0.5])['spread_trend'], 'steady')
        self.assertEqual(depth.l1_fields([], [(10, 1)], []), dict.fromkeys(depth.L1_KEYS))

    def test_tape(self):
        now = T0
        calm = [(now - 300 + i * 10, 10.0, 100 if i % 2 else 20) for i in range(24)]       # 4 min, 6 a minute
        f = depth.tape_fields(calm, now, 'webull')
        self.assertEqual((f['tape_odd_lot_share'], f['tape_avg_size'], f['tape_burst']), (0.5, 60.0, False))
        self.assertTrue(f['tape_odd_lot_heavy'])
        self.assertEqual(f['tape_prints_per_min'], round(24 / 5, 2))
        burst = calm + [(now - 50 + i, 10.0, 200) for i in range(40)]                      # 40 in the last minute
        self.assertTrue(depth.tape_fields(burst, now, 'webull')['tape_burst'])
        quiet = depth.tape_fields([(now - 4000, 10, 100)], now, 'webull')
        self.assertEqual((quiet['tape_prints_per_min'], quiet['tape_burst']), (0.0, False))
        # 200 prints in 40 s (the source's cap): the rate is over 40 s, not 5 min
        capped = [(now - 40 + i * 0.2, 10, 100) for i in range(200)]
        self.assertEqual(depth.tape_fields(capped, now, 'webull', capped=True)['tape_prints_per_min'], 300.0)
        self.assertEqual(depth.tape_fields(None, now, 'x'), dict.fromkeys(depth.TAPE_KEYS))

    def test_book_wall_stack_and_stop_liquidity(self):
        bids, asks = depth.parse_book(book(n=20, walls={10.05: 2000, 9.95: 700}))
        f = depth.book_fields(bids, asks, 10.0, stop=9.90, shares=500)
        avg = (19 * 100 + 2000) / 20
        self.assertEqual((f['ask_wall'], f['ask_wall_price'], f['ask_wall_x']), (True, 10.05, round(2000 / avg, 2)))
        self.assertEqual(f['bid_stack_depth'], 19 * 100 + 700)          # 10.00 .. 9.81, all within 2 %
        self.assertEqual(f['depth_liquidity_shares'], 10 * 100)          # 9.90 .. 9.81 (under the stop, within 2 %)
        self.assertFalse(f['thin_stop_liquidity'])
        self.assertTrue(depth.book_fields(bids, asks, 10.0, stop=9.90, shares=5000)['thin_stop_liquidity'])
        self.assertIsNone(depth.book_fields(bids, asks, 10.0, stop=9.0)['depth_liquidity_shares'])   # book too short
        flat = depth.book_fields(*depth.parse_book(book(n=20)), 10.0)
        self.assertEqual((flat['ask_wall'], flat['ask_wall_x']), (False, 1.0))
        one = depth.book_fields(*depth.parse_book(book(n=1)), 10.0)
        self.assertEqual((one['depth_levels'], one['ask_wall']), (1, None))


def snap(sym, now, price, ask_walls=None, bid_walls=None, prints=None, n=20):
    walls = {**(ask_walls or {}), **(bid_walls or {})}
    bids, asks = depth.parse_book(book(bid=price - 0.01, ask=price, n=n, walls=walls))
    return depth.track_walls(sym, bids, asks, prints, price, now)


class WallTrackerTests(unittest.TestCase):
    def test_absorbed_by_prints(self):
        sym = {}
        self.assertEqual(snap(sym, T0, 10.00, {10.05: 3000}, prints=[]), [])
        self.assertEqual(len(sym['walls']), 1)
        # the price runs into it; 2,800 shares print at 10.05 and the wall is gone: real
        done = snap(sym, T0 + 30, 10.06, prints=[(T0 + 10, 10.05, 1500), (T0 + 20, 10.05, 1300)])
        self.assertEqual(len(done), 1)
        d = done[0]
        self.assertEqual((d['side'], d['label'], d['gone'], d['price'], d['filled'], d['partial']),
                         ('ask', 'real', 'filled', 10.05, 2800.0, True))
        self.assertEqual(d['lifetime_s'], 0.0)
        absorbed, pulled = depth.recent_ask_walls(sym, T0 + 31)
        self.assertEqual((absorbed, pulled), (True, False))
        s = depth.spoof_fields(sym, T0 + 31)
        self.assertEqual((s['spoof_suspect_ask'], s['book_reliability'], s['book_unreliable']), (False, 1.0, False))

    def test_pulled_with_no_prints(self):
        sym = {}
        snap(sym, T0, 10.00, {10.05: 3000}, prints=[])
        snap(sym, T0 + 30, 10.02, {10.05: 3000}, prints=[(T0 + 25, 10.02, 100)])   # still there, 3 ticks away
        done = snap(sym, T0 + 60, 10.03, prints=[(T0 + 50, 10.03, 100)])          # 2 ticks away: gone, no prints
        self.assertEqual([(d['label'], d['gone'], d['filled'], d['closest_ticks']) for d in done],
                         [('spoof', 'cancelled', 0.0, 2.0)])
        self.assertEqual(done[0]['lifetime_s'], 30.0)
        self.assertEqual(depth.recent_ask_walls(sym, T0 + 61), (False, True))
        s = depth.spoof_fields(sym, T0 + 61)
        self.assertEqual((s['spoof_suspect_ask'], s['spoof_suspect_bid'], s['pulled_walls_10m'],
                          s['wall_cancel_ratio'], s['book_reliability'], s['book_unreliable']),
                         (True, False, 1, depth.RATIO_CAP, 0.0, True))
        s = depth.spoof_fields(sym, T0 + 60 + depth.RECENT_SEC + 1)        # out of the 10 minutes
        self.assertEqual((s['spoof_suspect_ask'], s['pulled_walls_10m']), (False, 0))

    def test_bid_spoof(self):
        sym = {}
        snap(sym, T0, 10.00, bid_walls={9.95: 4000}, prints=[])
        done = snap(sym, T0 + 30, 9.98, prints=[(T0 + 20, 9.97, 100)])     # 2 ticks over the 9.95 bid: pulled
        self.assertEqual([(d['side'], d['label']) for d in done], [('bid', 'spoof')])
        self.assertTrue(depth.spoof_fields(sym, T0 + 31)['spoof_suspect_bid'])

    def test_walking_away(self):
        sym = {}
        snap(sym, T0, 10.00, {10.06: 3000}, prints=[])
        # the price comes up; the wall moves up a few cents with it (re-posted farther), no prints at 10.06
        self.assertEqual(snap(sym, T0 + 30, 10.03, {10.08: 3000}, prints=[(T0 + 20, 10.03, 100)]), [])
        w = sym['walls'][0]
        self.assertEqual((w['price'], w['origin'], w['walked']), (10.08, 10.06, 1))
        self.assertTrue(depth.spoof_fields(sym, T0 + 31)['spoof_suspect_ask'])     # an active walking wall
        snap(sym, T0 + 60, 10.05, {10.09: 3000}, prints=[(T0 + 50, 10.05, 100)])
        self.assertEqual(sym['walls'][0]['walked'], 2)
        # then it goes with the market still far and no prints: spoof (it walked)
        done = snap(sym, T0 + 90, 10.03, prints=[])
        self.assertEqual([(d['label'], d['walked'], d['origin'], d['price']) for d in done],
                         [('spoof', 2, 10.06, 10.09)])

    def test_flicker_and_far_cancel(self):
        sym = {}
        snap(sym, T0, 10.00, {10.15: 3000}, prints=[])             # far (15 ticks)
        self.assertEqual(snap(sym, T0 + 30, 10.00, prints=[]), [])  # gone, market far: watched for a flicker
        self.assertTrue(sym['walls'][0]['absent'])
        snap(sym, T0 + 60, 10.00, {10.15: 3000}, prints=[])         # back: a flicker
        self.assertEqual(sym['walls'][0]['flicker'], 1)
        snap(sym, T0 + 90, 10.00, prints=[])
        snap(sym, T0 + 120, 10.00, {10.15: 3000}, prints=[])
        self.assertEqual(sym['walls'][0]['flicker'], 2)
        self.assertTrue(depth.spoof_fields(sym, T0 + 121)['spoof_suspect_ask'])
        # a plain far cancel (never back): unknown after the flicker window
        sym = {}
        snap(sym, T0, 10.00, {10.15: 3000}, prints=[])
        snap(sym, T0 + 30, 10.00, prints=[])
        done = snap(sym, T0 + 30 + depth.FLICKER_SEC + 1, 10.00, prints=[])
        self.assertEqual([(d['label'], d['gone']) for d in done], [('unknown', 'cancelled')])

    def test_partial_fill_then_pulled_is_real(self):
        sym = {}
        snap(sym, T0, 10.00, {10.03: 3000}, prints=[])
        snap(sym, T0 + 30, 10.02, {10.03: 2600}, prints=[(T0 + 20, 10.03, 400)])
        done = snap(sym, T0 + 60, 10.02, prints=[])
        self.assertEqual([(d['label'], d['gone'], d['partial'], d['filled']) for d in done],
                         [('real', 'cancelled', True, 400.0)])

    def test_median_threshold_and_unknown_tape(self):
        bids, asks = depth.parse_book(book(n=10, walls={10.03: 250}))
        self.assertEqual(depth.large_levels(asks, asks[0][0]), [])          # 2.5x the median: not large
        self.assertEqual(depth.large_levels(asks[:2], asks[0][0]), [])      # fewer than 3 levels
        sym = {}
        snap(sym, T0, 10.00, {10.03: 3000}, prints=None)
        done = snap(sym, T0 + 30, 10.02, prints=None)                       # no tape: can't call it pulled
        self.assertEqual(done, [])
        self.assertTrue(sym['walls'][0]['absent'])

    def test_stale(self):
        sym = {}
        snap(sym, T0, 10.00, {10.05: 3000}, prints=[])
        done = snap(sym, T0 + depth.STALE_SEC + 1, 10.00, prints=[])
        self.assertEqual([(d['gone'], d['label']) for d in done], [('stale', 'unknown')])
        self.assertEqual(depth.spoof_fields(sym, T0 + depth.STALE_SEC + 2)['book_reliability'], None)

    def test_collector_records_walls(self):
        with tempfile.TemporaryDirectory() as tmp:
            clock = Clock()
            b = FakeDepthBroker(max_levels=50, walls={10.05: 3000})
            c = depth.DepthCollector(b, 20, clock=clock, trades=None, memory={})
            c.sample('RUN', 10.0)
            b.walls = {}
            b.prints = [(T0 + 10, 10.05, 3000)]
            clock.t += 30
            f, walls = c.sample('RUN', 10.0)
            self.assertEqual([(w['ticker'], w['label']) for w in walls], [('RUN', 'real')])
            self.assertTrue(f['wall_absorbed'])
            self.assertEqual(list(Path(tmp).iterdir()), [])     # nothing written


class RateTests(unittest.TestCase):
    """The shadow reads take the endpoint window and the budget only when there is room NOW."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self.tmp.name)
        self.clock = Clock()

    def tearDown(self):
        self.tmp.cleanup()

    def broker(self, limits, budget=None):
        def nosleep(s):
            raise AssertionError(f"waited {s} s")
        creds = webull.Credentials(app_key='k' * 8, app_secret='s' * 8, host=webull.HOSTS['paper'])
        b = webull.WebullBroker(creds, 'paper', client=SimpleNamespace(), sleep=nosleep, budget=budget,
                                limiter=EndpointLimiter(self.folder, limits, clock=self.clock, sleep=nosleep))
        calls = []
        ok = lambda body: SimpleNamespace(status_code=200, json=lambda: body)   # noqa: E731
        b._market = SimpleNamespace(
            get_quotes=lambda s, c, depth=None, overnight_required=None: (calls.append(('q', depth)),
                                                                          ok(book(n=1)))[1],
            get_tick=lambda s, c, count=None: (calls.append(('t', count)), ok({'result': []}))[1])
        return b, calls

    def test_window_skips_without_waiting(self):
        b, calls = self.broker({'depth': (2, 60), 'ticks': (1, 60)})
        self.assertIsNotNone(b.depth_quote('RUN', 20))
        self.assertIsNotNone(b.depth_quote('RUN', 20))
        self.assertIsNone(b.depth_quote('RUN', 20))             # the window is full: skipped, no wait
        self.assertIsNotNone(b.ticks('RUN'))
        self.assertIsNone(b.ticks('RUN'))
        self.assertEqual(calls, [('q', 20), ('q', 20), ('t', '200')])
        self.clock.t += 61
        self.assertIsNotNone(b.depth_quote('RUN', 20))

    def test_budget_reserve_left_to_the_trader(self):
        budget = RateBudget(self.folder / 'budget.json', capacity=6, per_sec=0.0, reserve=3, clock=self.clock,
                            sleep=lambda s: None)
        b, calls = self.broker({}, budget)
        got = [b.depth_quote('RUN', 1) is not None for _ in range(4)]
        self.assertEqual(got, [True, True, False, False])       # 6 tokens, floor 4: two shadow reads
        self.assertAlmostEqual(budget.tokens(), 4.0)
        self.assertEqual(budget.take('cycle'), 0.0)             # the cycle still finds tokens at once

    def test_429_drains_and_raises(self):
        budget = RateBudget(self.folder / 'budget.json', clock=self.clock, sleep=lambda s: None)
        b, _calls = self.broker({}, budget)
        b._market.get_quotes = lambda *a, **k: SimpleNamespace(status_code=429, text='', headers={},
                                                               json=lambda: {'error_code': 'TOO_MANY_REQUESTS'})
        with self.assertRaises(BrokerError):
            b.depth_quote('RUN', 1)
        self.assertEqual(budget.tokens(), 0.0)

    def test_settings(self):
        self.assertEqual((webull.API_DEFAULTS['depth_levels'], webull.API_DEFAULTS['depth_shadow']), (20, True))
        lim = webull.endpoint_limits(webull.HOSTS['paper'])
        self.assertEqual((lim['depth'], lim['ticks']), (webull.QUOTE_LIMITS['sandbox'],) * 2)


def fake_trades(symbol, start, end):
    """Alpaca SIP trades for the trader tests (no network)."""
    return [(end - 30, 10.0, 50), (end - 20, 10.0, 300)]


class TraderDepthTests(unittest.TestCase):
    """On the entry line where the broker has depth reads: the Alpaca tape fields only; never a refusal, the same
    orders whatever happens."""

    def setUp(self):
        depth.reset_memory()
        self.patch = mock.patch.object(depth, 'alpaca_trades', fake_trades)
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        depth.reset_memory()

    def run_entry(self, depth_broker=None):
        from test_broker import Harness, at, plan_row
        h = Harness([plan_row()])
        try:
            if depth_broker is not None:
                for k in ('depth_quote', 'ticks', 'depth_options'):
                    setattr(h.broker, k, getattr(depth_broker, k))
            out = h.trader(at(10, 0)).cycle()
            recs = h.trader(at(10, 1)).ledger.records
            places = [c for c in h.broker.calls if c[0] == 'place']
            return out, recs, places
        finally:
            h.close()

    @staticmethod
    def entry_line(recs):
        return [r for r in recs if r['event'] == 'entry_levels' and r['ticker'] == 'RUN'][-1]

    def test_entry_line_and_never_blocks(self):
        base_out, base_recs, base = self.run_entry()
        self.assertFalse(set(depth.DEPTH_KEYS) & set(self.entry_line(base_recs)['shadow']))   # no depth reads
        fb = FakeDepthBroker(max_levels=50, walls={10.05: 3000})
        out, recs, places = self.run_entry(fb)
        self.assertEqual((out, places), (base_out, base))
        sh = self.entry_line(recs)['shadow']
        self.assertTrue(set(depth.TAPE_KEYS) <= set(sh))
        self.assertEqual(sh['tape_source'], 'alpaca')
        self.assertFalse(set(depth.NON_DISPLAY_KEYS) & set(sh))
        self.assertNotIn('book_narrative', self.entry_line(recs))
        self.assertEqual((fb.asked, fb.tick_calls), ([], 0))  # book_narrative off: no Webull book or tick read

        class Boom(FakeDepthBroker):
            def depth_quote(self, symbol, n):
                raise RuntimeError('socket')
        out, recs, places = self.run_entry(Boom())
        self.assertEqual((out, places), (base_out, base))
        self.assertFalse([r for r in recs if r['event'] == 'refused'])

    def test_live_and_off_have_no_collector(self):
        from test_broker import Harness, at
        h = Harness()
        try:
            fb = FakeDepthBroker()
            for k in ('depth_quote', 'ticks', 'depth_options'):
                setattr(h.broker, k, getattr(fb, k))
            t = h.trader(at(10, 0))
            self.assertIsNotNone(t._depth())
            t = h.trader(at(10, 0))
            t.mode = 'live'
            self.assertIsNone(t._depth())
            h.broker.depth_options = {'depth_shadow': False, 'depth_levels': 20}
            self.assertIsNone(h.trader(at(10, 0))._depth())
        finally:
            h.close()

    def test_held_samples(self):
        from test_broker import Harness, at
        h = Harness()
        try:
            fb = FakeDepthBroker()
            for k in ('depth_quote', 'ticks', 'depth_options'):
                setattr(h.broker, k, getattr(fb, k))
            held = {'RUN': SimpleNamespace(shares=50)}
            state = SimpleNamespace(held=lambda: held, stops={'RUN': 9.5})
            t = h.trader(at(10, 0))
            t.ledger.state = lambda: state
            t._prices = {'RUN': 10.0}
            t._depth_held()                                     # book_narrative off: no read
            self.assertEqual(fb.asked, [])
            h.settings.book_narrative = True
            t = h.trader(at(10, 0))
            t.ledger.state = lambda: state
            t._prices = {'RUN': 10.0}
            n = len(t.ledger.records)
            t._depth_held()
            t._depth_held()                                     # within the minute: not again
            self.assertEqual(fb.asked, [20, 1])                 # one sample (refused at 20, then 1)
            self.assertEqual(len(t.ledger.records), n)          # in memory only: no line
        finally:
            h.close()


class JournalDepthTests(unittest.TestCase):
    def test_scored_fields_ignore_the_book(self):
        from test_fuel_shadow import JournalShadowTests as J
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {'OSA_DEV_DATA': tmp}):
            data, out = Path(tmp) / 'data', Path(tmp) / 'out'      # DEV's root: the scorer writes only there
            day = '2026-11-02'
            # 11/03 style lines: the Webull book fields and Webull tape (not scored), and an Alpaca tape line
            lines = (J.trip(day, 'AAA', 10, 9, 100, {'spoof_suspect_ask': True, 'ask_wall': True, 'spread_pct': 0.4,
                                                     'tape_burst': True, 'tape_source': 'webull'}) +
                     J.trip(day, 'BBB', 10, 11, 100, {'tape_burst': True, 'tape_source': 'alpaca'}))
            lines.append({'time': f"{day}T09:30:00", 'event': 'depth_wall', 'ticker': 'AAA', 'side': 'ask',
                          'label': 'spoof', 'gone': 'cancelled', 'price': 10.05, 'origin': 10.05, 'max': 3000,
                          'filled': 0, 'lifetime_s': 30, 'walked': 0, 'flicker': 0, 'first': 1, 'end': 31})
            lines.append({'time': f"{day}T09:31:00", 'event': 'depth_sample', 'ticker': 'AAA', 'last': 10.0,
                          'shadow': {'spread_pct': 0.4, 'depth_levels': 20}})
            path = data / 'trading/webull/paper' / f"{day}.jsonl"
            path.parent.mkdir(parents=True)
            path.write_text(''.join(json.dumps(x) + '\n' for x in lines))
            card = journal.run(day, day, data, out, fetch=lambda syms, *a, **k: {s: [] for s in syms},
                               log=lambda *_: None, today='2026-11-03')
            by = {f['field']: f for f in card['shadow']['fields']}
            self.assertNotIn('spoof_suspect_ask', by)
            self.assertNotIn('ask_wall', by)
            self.assertEqual(by['tape_burst']['to_date']['flagged'], 1)        # BBB only: AAA's was Webull ticks
            self.assertEqual(by['tape_burst']['to_date']['trips'], 1)              # AAA: no scored field left
            self.assertNotIn('walls', card['shadow'])
            saved = (out / 'scorecard.json').read_text()
            for k in ('spread_pct', 'ask_wall', 'spoof_suspect_ask', 'depth_wall', 'depth_levels', 'walls'):
                self.assertNotIn(k, saved)


if __name__ == '__main__':
    unittest.main()
