# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The bot toolkit (osa_sip/bots: level map, event clock, group sync, regime tag, shadow resting orders; design rule 11/05
"Think like a BOT"). Shadow only. Offline: python3 -m unittest tests.test_bot_toolkit (python/osa_sip).
"""

import dataclasses
import datetime
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

from osa_sip.bots import levels as LV, live, replay, shadow as SH  # noqa: E402

DAY = datetime.date(2026, 11, 4)          # a Wednesday


def t(hh, mm, day=DAY):
    return datetime.datetime.combine(day, datetime.time(hh, mm))


def row(ts, o, h, l, c, v=1000.0):
    return {'ts': ts, 'o': o, 'h': h, 'l': l, 'c': c, 'v': v, 'vw': None}


def flat(ts, p, v=1000.0):
    return row(ts, p, p + 0.02, p - 0.02, p, v)


def path_day(prices: list, start=(9, 30), day=DAY) -> list:
    """1 minute rows from start, one (o, h, l, c) or a price per minute."""
    out = []
    for i, p in enumerate(prices):
        ts = t(*start, day) + datetime.timedelta(minutes=i)
        out.append(row(ts, *p) if isinstance(p, tuple) else flat(ts, p))
    return out


def one_map(levels=({'type': 'pdl', 'price': 100.0},), atr_d=4.0, atr5=0.3, sweeps=None, pdc=101.0, tk='AAA'):
    return {'day': str(DAY), 'tickers': {tk: {'pdc': pdc, 'atr_d': atr_d, 'atr5': atr5, 'levels': list(levels)}},
            'inverse': [], 'sweeps': sweeps or {}}


class LevelTests(unittest.TestCase):
    def test_et_rows(self):
        rows = LV.et_rows([{'t': '2026-11-04T14:30:00Z', 'o': 1, 'h': 2, 'l': 0.5, 'c': 1.5, 'v': 10, 'vw': 1.2},
                           {'t': 'bad'}])
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['ts'], t(9, 30))

    def test_rounds_and_is_round(self):
        self.assertEqual(LV.round_step(7.5, 180), 5.0)
        self.assertEqual(LV.round_step(2.0, 40), 0.5)
        self.assertEqual(LV.rounds(181, 5.0, 7.0), [175.0, 180.0, 185.0])
        self.assertTrue(LV.is_round(45.03))
        self.assertTrue(LV.is_round(44.98))
        self.assertTrue(LV.is_round(44.52))
        self.assertFalse(LV.is_round(44.37))

    def test_option_walls(self):
        c = [{'type': 'C', 'strike': 110, 'oi': 5000, 'volume': 1}, {'type': 'C', 'strike': 105, 'oi': 9000},
             {'type': 'P', 'strike': 95, 'oi': 7000}, {'type': 'P', 'strike': 40, 'oi': 99999}]
        w = LV.option_walls(c, 100.0)
        self.assertEqual(w['by'], 'oi')
        self.assertEqual(w['call_oi'][0], [105.0, 9000])
        self.assertEqual(w['put_oi'], [[95.0, 7000]])          # a strike 60 % away is not a level
        w = LV.option_walls([{'type': 'C', 'strike': 101, 'oi': 0, 'volume': 300}], 100.0)
        self.assertEqual(w['by'], 'volume')

    def test_sweeps_of_day(self):
        day = path_day([101, 100.5, (100.4, 100.4, 99.7, 99.8), (99.8, 100.3, 99.75, 100.2), 101])
        ev = LV.sweeps_of_day(day, [{'type': 'pdl', 'price': 100.0}])
        self.assertEqual(len(ev), 1)
        self.assertTrue(ev[0]['swept'])
        self.assertAlmostEqual(ev[0]['depth'], 0.3, places=4)
        down = path_day([101, 100.5] + [(99.8, 99.9, 99.0, 99.1)] * 12)
        ev = LV.sweeps_of_day(down, [{'type': 'pdl', 'price': 100.0}])
        self.assertFalse(ev[0]['swept'])

    def test_sweep_table_fallback_and_measured(self):
        few = [{'type': 'pdl', 'swept': True, 'depth': 0.3, 'atr_d': 4, 'atr5': 0.3}]
        tab = LV.sweep_table(few)
        self.assertEqual(tab['pdl']['source'], LV.DEFAULT_SWEEP['source'])
        self.assertIn('call_oi', tab)
        many = [{'type': 'round', 'swept': True, 'depth': 0.1 * i, 'atr_d': 4, 'atr5': 0.5} for i in range(1, 11)]
        tab = LV.sweep_table(many)
        self.assertEqual(tab['round']['source'], 'measured')
        self.assertAlmostEqual(tab['round']['median_usd'], 0.55, places=3)
        self.assertEqual(tab['round']['n'], 10)

    def test_ticker_levels_and_build(self):
        prior_day = DAY - datetime.timedelta(days=1)
        prior = path_day([100, 102, 99, 101], day=prior_day)
        pm = path_day([101.5, 103, 100.8], start=(8, 0))
        daily = [{'date': prior_day - datetime.timedelta(days=i), 'o': 100, 'h': 103, 'l': 98, 'c': 100}
                 for i in range(20, 0, -1)]
        e = LV.ticker_levels(prior, pm, daily, [prior], {'call_oi': [[110.0, 5]], 'put_oi': [[95.0, 7]]})
        types = {x['type'] for x in e['levels']}
        self.assertTrue({'pdh', 'pdl', 'pdc', 'pmh', 'pml', 'round', 'call_oi', 'put_oi'} <= types)
        self.assertEqual((e['pdh'], e['pdl'], e['pdc'], e['pmh'], e['pml']), (102.02, 98.98, 101, 103.02, 100.78))
        doc = LV.build(['AAA'], {'AAA': {prior_day: prior, DAY: pm}}, {'AAA': daily}, DAY, None, set(), 5, t(9, 20))
        self.assertIn('AAA', doc['tickers'])
        self.assertIn('all', doc['sweeps'])
        with mock.patch.object(LV, 'VAR_DIR', 'v'):
            import tempfile
            with tempfile.TemporaryDirectory() as d:
                LV.write_map(doc, d)
                self.assertEqual(LV.read_map(d, DAY)['day'], str(DAY))
                self.assertIsNone(LV.read_map(d, DAY + datetime.timedelta(days=1)))


class LiveTests(unittest.TestCase):
    def test_clock(self):
        c = live.clock(t(9, 58))
        self.assertEqual((c['window'], c['near'], c['next']), ('morning', 'ten', 'ten'))
        self.assertEqual(live.clock(t(15, 52))['window'], 'rebalance')
        self.assertEqual(live.expiry(datetime.date(2026, 11, 20)), 'monthly')
        self.assertEqual(live.expiry(datetime.date(2026, 12, 18)), 'quarterly')
        self.assertEqual(live.expiry(datetime.date(2026, 11, 6)), 'weekly')
        self.assertIsNone(live.expiry(DAY))

    def _run(self, low_at_end: bool, inverse=False):
        r = live.Running(100)
        for i in range(20):
            p = 100 - (i if low_at_end else -i) * 0.1
            if inverse:
                p = 100 + (i if low_at_end else -i) * 0.1
            r.feed(flat(t(9, 30) + datetime.timedelta(minutes=i), p))
        return r

    def test_group_sync_counts_inverse(self):
        run = {'A': self._run(True), 'B': self._run(True), 'SOXS': self._run(True, inverse=True),
               'C': self._run(False)}
        s = live.group_sync(run, {'SOXS'}, t(9, 50))
        self.assertEqual(s[0]['side'], 'low')
        self.assertEqual(s[0]['names'], ['A', 'B', 'SOXS'])
        self.assertEqual(live.group_sync(run, set(), t(9, 50)), [])          # not flipped: 2 lows, 2 highs
        self.assertEqual(live.group_sync(run, {'SOXS'}, t(9, 33)), [])        # the open is left out

    def test_regime(self):
        spy = live.Running(99.5)
        for i in range(10):
            spy.feed(flat(t(9, 30) + datetime.timedelta(minutes=i), 99.4 - i * 0.05))
        run = {'A': self._run(True), 'B': self._run(True)}
        g = live.regime(spy, run, set())
        self.assertEqual(g['spy_vs_vwap'], 'below')
        self.assertEqual(g['regime'], 'risk_off')
        crash = live.Running(100)
        crash.feed(flat(t(9, 30), 98))
        self.assertEqual(live.regime(crash, run, set())['regime'], 'crash')


class ShadowTests(unittest.TestCase):
    def test_off_round(self):
        self.assertEqual(SH.off_round(45.02), 44.92)
        self.assertEqual(SH.off_round(44.97), 44.92)
        self.assertEqual(SH.off_round(44.37), 44.37)

    def test_levels_of_the_order(self):
        eng = SH.Engine(one_map())
        lv = eng._build_levels('AAA')[0]
        # default sweep: overshoot 0.055 x $4 = 0.22, p75 0.15 x $4 = 0.60
        self.assertEqual((lv['buy'], lv['stop']), (99.78, 99.37))
        eng = SH.Engine(one_map(levels=({'type': 'round', 'price': 45.6},), atr_d=1.0))
        lv = eng._build_levels('AAA')[0]
        self.assertFalse(LV.is_round(lv['stop']))

    def _run(self, prices, m=None, pre=None):
        eng = SH.Engine(m or one_map())
        out = []
        for r in (pre or []) + path_day(prices):
            out += eng.feed_minute(r['ts'], {'AAA': r})
        return out, eng

    def test_fill_then_vwap_exit(self):
        prices = [101.5] * 30 + [101.0, 100.6, 100.3, (100.3, 100.3, 99.70, 99.9)] + [100.4, 100.9, 101.2, 101.6] * 3
        out, eng = self._run(prices)
        st = [r['stage'] for e, r in out if e == SH.EVENT]
        self.assertEqual(st[:3], ['rest', 'fill', 'exit'])
        fill = next(r for e, r in out if r.get('stage') == 'fill')
        self.assertEqual(fill['fill'], 99.78)
        self.assertIn('clock', fill)
        self.assertIn('regime', fill)
        ex = eng.trades[0]
        self.assertEqual(ex['why'], 'vwap')
        self.assertEqual(ex['shares'], int(2000 // 99.78))
        self.assertGreater(ex['pnl'], 0)

    def test_stop_then_trapped(self):
        prices = [101.5] * 30 + [101.0, 100.6, 100.3, (100.3, 100.3, 99.70, 99.9), (99.9, 99.9, 99.2, 99.3)] + \
                 [100.0, 100.8, 101.4, 101.8] * 3
        out, eng = self._run(prices)
        self.assertEqual(eng.trades[0]['why'], 'stop')
        self.assertEqual(eng.trades[0]['exit'], 99.37)
        self.assertTrue(any(r.get('stage') == 'trapped' for e, r in out))

    def test_no_rest_far_or_over_price(self):
        out, _ = self._run([110.0] * 40)            # 10 dollars over the level: out of reach
        self.assertFalse(any(r.get('stage') == 'rest' for e, r in out))
        out, _ = self._run([99.0] * 40)             # under the level: not a support
        self.assertFalse(any(r.get('stage') == 'rest' for e, r in out))

    def test_cancel_at_last_fill(self):
        eng = SH.Engine(one_map(), dataclasses.replace(SH.Params(), last_fill='09:40'))
        out = []
        for r in path_day([101.5] * 15):
            out += eng.feed_minute(r['ts'], {'AAA': r})
        st = [r['stage'] for e, r in out]
        self.assertEqual(st, ['rest', 'cancel'])

    def test_premarket_levels_added(self):
        pm = path_day([100.9, 101.0, 100.8], start=(8, 0))
        _, eng = self._run([101.5] * 10, one_map(levels=()), pm)
        types = {k for lv in eng.levels['AAA'] for k in lv['types']}
        self.assertEqual(types, {'pmh', 'pml'})

    def test_summarize(self):
        s = SH.summarize([{'pnl': 10}, {'pnl': -4}, {'pnl': -1}])
        self.assertEqual((s['n'], s['wins'], s['pnl'], s['worst']), (3, 1, 5, -4))

    def test_params_from_settings(self):
        from osa_sip.broker.settings import TradeSettings
        p = SH.Params.from_settings(dataclasses.replace(TradeSettings(), bot_size_usd=500.0))
        self.assertEqual(p.size_usd, 500.0)
        self.assertEqual(TradeSettings().bot_toolkit, 'auto')


class ReplayTests(unittest.TestCase):
    def test_day_map_and_run(self):
        prior_day = DAY - datetime.timedelta(days=1)
        m1 = {'AAA': {prior_day: path_day([100, 101, 100.5, 101.0], day=prior_day),
                      DAY: path_day([101.2, 101.4], start=(8, 0)) +
                      path_day([101.5] * 30 + [101.0, 100.6, (100.6, 100.6, 100.70, 100.8)] + [101.4] * 10)},
              'SPY': {prior_day: path_day([500] * 4, day=prior_day), DAY: path_day([501] * 45)}}
        daily = {'AAA': [{'date': prior_day - datetime.timedelta(days=i), 'o': 100, 'h': 103, 'l': 98, 'c': 100}
                         for i in range(15, -1, -1)]}
        doc = replay.day_map(['AAA'], set(), m1, daily, DAY)
        self.assertEqual(doc['spy']['pdc'], 500)
        self.assertEqual(doc['tickers']['AAA']['pmh'], 101.42)
        recs, eng = replay.run_day(doc, m1, DAY)
        text, summary = replay.report(recs, eng.trades)
        self.assertIn('Bot toolkit shadow replay', text)
        json.dumps(summary, default=str)


class TraderHookTests(unittest.TestCase):
    def test_auto_is_the_production_paper_trader_only(self):
        from osa_sip.broker.trader import Trader
        tr = Trader.__new__(Trader)
        tr.settings = __import__('osa_sip.broker.settings', fromlist=['TradeSettings']).TradeSettings()
        with mock.patch.dict('os.environ', {}, clear=False):
            import os
            os.environ.pop('OSA_CORE_MAIN_DATA', None)
            for mode, on in (('paper', True), ('live', False), ('dry_run', False), ('virtual', False)):
                tr.mode = mode
                self.assertEqual(tr._bot_on(), on, mode)
            tr.mode = 'paper'
            os.environ['OSA_CORE_MAIN_DATA'] = '/main'                   # a dev core
            self.assertFalse(tr._bot_on())
            tr.settings = dataclasses.replace(tr.settings, bot_toolkit='off')
            os.environ.pop('OSA_CORE_MAIN_DATA')
            self.assertFalse(tr._bot_on())

    def test_bot_shadow_lines_once_and_no_orders(self):
        from test_broker import Harness
        from osa_sip import bar_cache
        h = Harness(settings=dataclasses.replace(__import__('test_broker').v1_settings(), bot_toolkit='shadow'))
        try:
            day = datetime.date(2026, 10, 21)
            when = datetime.datetime.combine(day, datetime.time(10, 30))
            tr = h.trader(when)
            root = tr._cache_dir()
            m = one_map()
            m['day'] = str(day)
            LV.write_map(m, root)
            prices = [101.5] * 30 + [101.0, 100.6, 100.3, (100.3, 100.3, 99.70, 99.9)] + [100.4, 100.9, 101.2, 101.6] * 3
            bars = []
            for r in path_day(prices, day=day):
                z = r['ts'].replace(tzinfo=LV.ET).astimezone(LV.UTC)
                bars.append({'t': z.strftime('%Y-%m-%dT%H:%M:%SZ'), 'o': r['o'], 'h': r['h'], 'l': r['l'],
                             'c': r['c'], 'v': r['v'], 'vw': None})
            bar_cache.put(root, str(day), 'AAA', bars)
            with mock.patch.object(type(tr), '_cache_refresh', lambda self, tickers: None):
                tr._bot_shadow()
                n = len(tr.ledger.records)
                stages = [r['stage'] for r in tr.ledger.records if r['event'] == SH.EVENT]
                self.assertEqual(stages[:3], ['rest', 'fill', 'exit'])
                tr2 = h.trader(when)
                tr2._bot_shadow()
                self.assertEqual(len(tr2.ledger.records), n)                 # nothing logged twice
            self.assertEqual(tr2.ledger.state().placed, 0)                   # shadow: no order
        finally:
            h.close()


if __name__ == '__main__':
    unittest.main()
