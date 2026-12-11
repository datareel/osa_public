# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
the owner's 9 x 4 indicator checklist (osa_sip/mtf_matrix.py), StochRSI / Wilder ADX (indicators.py) and mtf_gate on
every entry path: python3 -m unittest tests.test_mtf_matrix
"""
import datetime
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

from osa_sip import indicators as I  # noqa: E402
from osa_sip import mtf_matrix as M  # noqa: E402
from osa_sip.broker.settings import TradeSettings  # noqa: E402


def walk(n, seed=1, drift=0.0, start='2026-10-27 04:00', freq='1min'):
    """Random-walk 1 minute bars (naive Eastern) over the 04:00-20:00 sessions."""
    rng = np.random.default_rng(seed)
    idx = pd.date_range(start, periods=n * 3, freq=freq)
    idx = idx[(idx.hour >= 4) & (idx.hour < 20)][:n]
    c = 10 * np.exp(np.cumsum(rng.normal(drift, 0.002, len(idx))))
    o = np.r_[c[0], c[:-1]]
    h = np.maximum(o, c) * (1 + rng.uniform(0, 0.002, len(idx)))
    lo = np.minimum(o, c) * (1 - rng.uniform(0, 0.002, len(idx)))
    return pd.DataFrame({'Open': o, 'High': h, 'Low': lo, 'Close': c, 'Volume': rng.integers(100, 1000, len(idx))},
                        index=idx)


class WilderTests(unittest.TestCase):
    def test_rsi_by_hand(self):
        # n=2, closes 1 2 3 2 3: changes +1 +1 -1 +1; first averages 1 / 0 -> 100; then 0.5 / 0.5 -> 50;
        # then 0.75 / 0.25 -> 75
        r = I.rsi_wilder(pd.Series([1.0, 2, 3, 2, 3]), 2)
        self.assertTrue(np.isnan(r.iloc[1]))
        self.assertEqual([round(x, 6) for x in r.iloc[2:]], [100.0, 50.0, 75.0])

    def test_adx_by_hand(self):
        # n=2: TR 1.5 2 2.5 3; +DM 1 1 0 2; -DM 0 0 1 0.
        # i=2: TR2 3.5, +DM2 2, -DM2 0 -> +DI 57.1429, -DI 0, DX 100
        # i=3: TR2 4.25, +DM2 1, -DM2 1 -> +DI = -DI = 23.5294, DX 0; ADX(first) = (100 + 0) / 2 = 50
        # i=4: TR2 5.125, +DM2 2.5, -DM2 0.5 -> +DI 48.7805, -DI 9.7561, DX 66.6667; ADX (50 + 66.6667) / 2 = 58.3333
        h = pd.Series([10.0, 11, 12, 11, 13])
        lo = pd.Series([9.0, 10, 10, 9, 11])
        c = pd.Series([9.5, 10.5, 11.5, 10, 12])
        adx, pdi, mdi = I.adx_di(h, lo, c, 2)
        self.assertAlmostEqual(pdi.iloc[2], 57.142857, 5)
        self.assertAlmostEqual(mdi.iloc[2], 0.0)
        self.assertAlmostEqual(pdi.iloc[3], 23.529412, 5)
        self.assertAlmostEqual(mdi.iloc[3], 23.529412, 5)
        self.assertTrue(np.isnan(adx.iloc[2]))
        self.assertAlmostEqual(adx.iloc[3], 50.0, 6)
        self.assertAlmostEqual(pdi.iloc[4], 48.780488, 5)
        self.assertAlmostEqual(mdi.iloc[4], 9.756098, 5)
        self.assertAlmostEqual(adx.iloc[4], 58.333333, 5)

    def test_stoch_rsi_bounds_and_flat(self):
        b = walk(400)
        k, d = I.stoch_rsi(b['Close'])
        self.assertTrue(np.isnan(k.iloc[14 + 13 + 1]))          # RSI 14, stoch 14, K 3: first K at bar 30
        self.assertFalse(np.isnan(k.iloc[30]))
        self.assertTrue(((k.dropna() >= 0) & (k.dropna() <= 100)).all())
        flat_k, _ = I.stoch_rsi(pd.Series([5.0] * 60))
        self.assertTrue((flat_k.dropna() == 50.0).all())        # a zero RSI range reads 50

    def test_against_pandas_ta(self):
        try:
            import pandas_ta as ta  # noqa: F401
        except Exception:           # noqa: BLE001 - only a reference
            self.skipTest('pandas_ta not installed')
        b = walk(1500, seed=7).reset_index(drop=True)
        r = I.rsi_wilder(b['Close'])
        ref = ta.rsi(b['Close'], length=14)
        self.assertLess((r - ref).abs().iloc[300:].max(), 0.01)
        a, p, m = I.adx_di(b['High'], b['Low'], b['Close'])
        ref = ta.adx(b['High'], b['Low'], b['Close'], length=14)
        self.assertLess((p - ref['DMP_14']).abs().iloc[300:].max(), 0.05)
        self.assertLess((m - ref['DMN_14']).abs().iloc[300:].max(), 0.05)
        self.assertLess((a - ref['ADX_14']).abs().iloc[300:].max(), 0.05)
        k, d = I.stoch_rsi(b['Close'])
        ref = ta.stochrsi(b['Close'], length=14, rsi_length=14, k=3, d=3)
        self.assertLess((k - ref.iloc[:, 0]).abs().iloc[300:].max(), 0.1)
        self.assertLess((d - ref.iloc[:, 1]).abs().iloc[300:].max(), 0.1)


class MatrixTests(unittest.TestCase):
    def m60(self, drift):
        return walk(1200, seed=3, drift=drift, start='2026-07-01 04:00', freq='60min').pipe(
            lambda b: b[b.index < '2026-10-27'])

    def test_up_and_down_trends(self):
        up = M.matrix(walk(3000, drift=0.0006), self.m60(0.004), '2026-10-30 12:00')
        dn = M.matrix(walk(3000, drift=-0.0006), self.m60(-0.004), '2026-10-30 12:00')
        for tf in M.TFS:
            self.assertEqual(len(up[tf]['c']), 9)
        self.assertEqual(up['5m']['l'], 'bull')
        self.assertEqual(dn['5m']['l'], 'bear')
        self.assertGreaterEqual(up['align'], 3)
        self.assertGreaterEqual(dn['bear'], 3)
        self.assertIn('align', M.text(up))
        self.assertEqual(len(M.grid(up)), 12)

    def test_labels(self):
        self.assertEqual(M.label(6, 9), 'bull')
        self.assertEqual(M.label(5, 9), 'neutral')
        self.assertEqual(M.label(4, 9), 'neutral')
        self.assertEqual(M.label(3, 9), 'bear')
        self.assertEqual(M.label(4, 6), 'bull')
        self.assertEqual(M.label(2, 6), 'bear')
        self.assertEqual(M.label(4, 4), 'na')                 # fewer than MIN_CHECKS counted

    def test_no_look_ahead(self):
        b = walk(3000, seed=5)
        t = pd.Timestamp('2026-10-29 11:07:30')
        a = M.matrix(b, None, t, values=True)
        later = b.copy()
        later.loc[later.index >= '2026-10-29 11:07', ['Open', 'High', 'Low', 'Close']] *= 3     # the bar still open at T
        bb = M.matrix(later, None, t, values=True)
        self.assertEqual(a, bb)
        fr = M.frames(b, None, t)
        self.assertLessEqual(fr['1m'].index[-1], pd.Timestamp('2026-10-29 11:06'))
        self.assertEqual(fr['5m'].index[-1], pd.Timestamp('2026-10-29 11:00'))
        self.assertEqual(fr['15m'].index[-1], pd.Timestamp('2026-10-29 10:45'))
        self.assertEqual(fr['4h'].index[-1], pd.Timestamp('2026-10-29 04:00'))

    def test_gate_thresholds(self):
        def mk(*labels):
            return {tf: {'s': 0, 'n': 9, 'l': lab, 'c': '0' * 9} for tf, lab in zip(M.TFS, labels)}
        self.assertTrue(M.gate(mk('bear', 'bear', 'bear', 'bull'), 3, False))
        self.assertEqual(M.gate(mk('bear', 'bear', 'neutral', 'bull'), 3, True), '')
        self.assertTrue(M.gate(mk('bull', 'bear', 'bull', 'bear'), 3, True))          # 4h and 5m both bear
        self.assertEqual(M.gate(mk('bull', 'bear', 'bull', 'bear'), 3, False), '')
        self.assertEqual(M.gate(mk('bear', 'bear', 'bear', 'bull'), 0, True), '')     # 0: only the 4h + 5m rule
        self.assertTrue(M.gate(mk('bear', 'bear', 'bull', 'bull'), 2, False))
        self.assertEqual(M.gate(mk('na', 'na', 'na', 'na'), 1, True), '')            # no data never refuses
        self.assertEqual(M.gate(M.na('down'), 1, True), '')
        self.assertEqual(M.gate(None, 1, True), '')

    def test_for_ticker_fails_open_and_memoizes(self):
        import tempfile
        calls = []

        def broken(*a, **k):
            calls.append(1)
            raise OSError('no network')
        with tempfile.TemporaryDirectory() as d:
            m = M.for_ticker('ZZZ', pd.Timestamp('2026-10-29 11:00'), d, bars_many=broken, cache_fetch=broken)
            self.assertEqual(m['align'], 0)
            self.assertTrue(all(m[tf]['l'] == 'na' for tf in M.TFS))
            self.assertIn('err', m)
            n = len(calls)
            M.for_ticker('ZZZ', pd.Timestamp('2026-10-29 11:00:40'), d, bars_many=broken, cache_fetch=broken)
            self.assertEqual(len(calls), n)                     # the same minute: memoized

    def test_settings_default_off_and_catalogued(self):
        s = TradeSettings()
        self.assertFalse(s.mtf_gate)
        self.assertFalse(s.mtf_matrix_record)
        self.assertEqual((s.mtf_gate_bear_tfs, s.mtf_gate_4h_5m), (3, True))
        from osa_sip import settings_catalog as C
        names = {x.name for g in C.TRADE_GROUPS for x in g.settings} if hasattr(C, 'TRADE_GROUPS') else None
        if names is not None:
            self.assertTrue({'mtf_gate', 'mtf_gate_bear_tfs', 'mtf_gate_4h_5m', 'mtf_matrix_record'} <= names)


BEAR = {'t': '', 'v': 1, 'align': 0, 'bear': 4,
        **{tf: {'s': 1, 'n': 9, 'l': 'bear', 'c': '100000000'} for tf in M.TFS}}
BULL = {'t': '', 'v': 1, 'align': 4, 'bear': 0,
        **{tf: {'s': 8, 'n': 9, 'l': 'bull', 'c': '111111110'} for tf in M.TFS}}


def borrow(cls):
    """An instance of another test case with its setUp done (its own tests are not collected here)."""
    class C(cls):
        def runTest(self):
            pass
    c = C()
    c.setUp()
    return c


class GatePathTests(unittest.TestCase):
    """mtf_gate on every automated entry path: with the gate on and a bearish checklist no buy is placed and the
    refusal carries the grid; with it off the same driver places the buy (so the driver does reach the order).
    Covered: the list (plan_limit), a news play, a runner (pullback), the candle core, the night news trader; the
    personal / news_trader cores are this Trader with their own settings. Not gated: the manual ticket window (a
    human's order, ManualTrader) and short entries (ShortTrader sells)."""

    def check(self, run):
        with mock.patch.object(M, 'for_ticker', return_value=BULL):
            recs, ticker = run(False)
        self.assertTrue(self._buys(recs, ticker), f"driver placed nothing: {[r for r in recs if r['event'] == 'refused']}")
        with mock.patch.object(M, 'for_ticker', return_value=BEAR):
            recs, ticker = run(True)
        self.assertEqual(self._buys(recs, ticker), [])
        ref = [r for r in recs if r['event'] == 'refused' and r.get('ticker') == ticker
               and str(r.get('reason')).startswith('step2 mtf')]
        self.assertTrue(ref, [r for r in recs if r['event'] == 'refused'])
        self.assertEqual(ref[0]['mtf']['4h']['l'], 'bear')
        self.assertEqual(ref[0]['step'], 2)
        # toxicity_mode 'gate': step 1 first, and alone: a toxicity refusal never computes the grid
        from osa_sip.broker import pre_buy
        from osa_sip.broker.trader import Trader
        grid = mock.Mock(return_value=BEAR)
        with mock.patch.object(pre_buy, 'pre_buy_toxicity', return_value=('late 10-K', {'flags': ['late_filing']})), \
                mock.patch.object(M, 'for_ticker', grid), mock.patch.object(Trader, '_tox_info', return_value=False):
            recs, ticker = run(True)
        self.assertEqual(self._buys(recs, ticker), [])
        ref = [r for r in recs if r['event'] == 'refused' and r.get('ticker') == ticker]
        self.assertTrue(ref and ref[0]['reason'] == 'step1 toxicity: late 10-K' and ref[0]['step'] == 1, ref)
        self.assertFalse(grid.called)
        # toxicity_mode 'info' (the default): the same flag is a toxicity_shadow line and step 2 decides
        with mock.patch.object(pre_buy, 'pre_buy_toxicity', return_value=('late 10-K', {'flags': ['late_filing']})), \
                mock.patch.object(M, 'for_ticker', return_value=BEAR):
            recs, ticker = run(True)
        self.assertEqual(self._buys(recs, ticker), [])
        ref = [r for r in recs if r['event'] == 'refused' and r.get('ticker') == ticker]
        self.assertFalse([r for r in ref if str(r.get('reason')).startswith('step1')], ref)
        self.assertTrue([r for r in recs if r['event'] == 'toxicity_shadow' and r.get('ticker') == ticker
                         and r['reason'] == 'toxicity flag: late 10-K'], ticker)

    @staticmethod
    def _buys(recs, ticker):
        return [r for r in recs if r['event'] == 'placed' and r['intent']['ticker'] == ticker
                and r['intent']['purpose'] == 'entry' and r['intent']['side'] == 'BUY']

    def drivers(self, score=False):
        """The path drivers, each run(on) -> (records, ticker); score=True turns pre_buy_mode 'score' on instead of
        mtf_gate."""
        from test_broker import at, plan_row, v1_settings
        from test_news_trading import NEWS, NewsBookTests
        from test_plan_rules import RunnerHodTests, at as at2, runner_bars
        from test_candles import TNMG, CandleCoreTests
        from test_night import WED, Night, et, settings
        over = (lambda on: {'pre_buy_mode': 'score' if on else 'vetoes'}) if score else (lambda on: {'mtf_gate': on})
        out = []
        for ticker in ('AAA', 'NEWS'):
            def news(on, ticker=ticker):
                c = borrow(NewsBookTests)
                try:
                    c.h.settings = v1_settings(news_max_position_dollars=3000.0, news_max_risk_per_trade=1e6,
                                               news_size_factor=1.0, **over(on))
                    c.h.write([plan_row(Ticker='AAA'), plan_row(Ticker='NEWS', DT_Rank=2, **NEWS)])
                    c.h.trader(at(10, 0)).cycle()
                    return c.records(at(10, 0)), ticker
                finally:
                    c.tearDown()
            out.append(news)

        def runner(on):
            case = borrow(RunnerHodTests)
            try:
                t = case.trader_setup(runner_entry='pullback', tech_gate=False, max_total_exposure=1e6,
                                      max_open_positions=20, max_position_dollars=5000.0, **over(on))()
                case.data['RUN'] = runner_bars()
                case.clock['t'] = at2('10:31')
                t.cycle()
                return t.ledger.records, 'RUN'
            finally:
                case.doCleanups()
        out.append(runner)

        def candle(on):
            case = borrow(CandleCoreTests)
            try:
                last = float(case.spike_bars()['Close'].iloc[-1])
                item = {**TNMG, 'entry': last - 0.05, 'stop': last * 0.9, 'target': last * 1.2}
                trader, patch = case.core([item], **over(on))
                with patch:
                    t = trader()
                    t.cycle()
                return t.ledger.records, 'RUN'
            finally:
                case.doCleanups()
        out.append(candle)

        def night(on):
            case = borrow(Night)
            try:
                case.settings = settings(**over(on))
                case.news()
                case.broker.quote = {'NITE': 5.0}
                when = et(WED, 21, 0)
                case.trader(when).night_cycle()
                return case.records(when), 'NITE'
            finally:
                case.tearDown()
        out.append(night)
        return out

    def test_list_plan_limit_and_news_play(self):
        from test_broker import at, plan_row, v1_settings
        from test_news_trading import NEWS, NewsBookTests
        for ticker in ('AAA', 'NEWS'):
            def run(on, ticker=ticker):
                c = borrow(NewsBookTests)
                try:
                    c.h.settings = v1_settings(news_max_position_dollars=3000.0, news_max_risk_per_trade=1e6,
                                               news_size_factor=1.0, mtf_gate=on)
                    c.h.write([plan_row(Ticker='AAA'), plan_row(Ticker='NEWS', DT_Rank=2, **NEWS)])
                    c.h.trader(at(10, 0)).cycle()
                    return c.records(at(10, 0)), ticker
                finally:
                    c.tearDown()
            with self.subTest(ticker):
                self.check(run)

    def test_runner(self):
        from test_plan_rules import RunnerHodTests, at, runner_bars

        def run(on):
            case = borrow(RunnerHodTests)
            try:
                t = case.trader_setup(runner_entry='pullback', tech_gate=False, mtf_gate=on, max_total_exposure=1e6,
                                      max_open_positions=20, max_position_dollars=5000.0)()
                case.data['RUN'] = runner_bars()
                case.clock['t'] = at('10:31')
                t.cycle()
                return t.ledger.records, 'RUN'
            finally:
                case.doCleanups()
        self.check(run)

    def test_candle_core(self):
        from test_candles import TNMG, CandleCoreTests
        from osa_sip.broker import trader as tr

        def run(on):
            case = borrow(CandleCoreTests)
            try:
                last = float(case.spike_bars()['Close'].iloc[-1])
                item = {**TNMG, 'entry': last - 0.05, 'stop': last * 0.9, 'target': last * 1.2}
                trader, patch = case.core([item], mtf_gate=on)
                with patch:
                    t = trader()
                    t.cycle()
                return t.ledger.records, 'RUN'
            finally:
                case.doCleanups()
        self.check(run)

    def test_night(self):
        from test_night import WED, Night, et, settings

        def run(on):
            case = borrow(Night)
            try:
                case.settings = settings(mtf_gate=on)
                case.news()
                case.broker.quote = {'NITE': 5.0}
                when = et(WED, 21, 0)
                case.trader(when).night_cycle()
                return case.records(when), 'NITE'
            finally:
                case.tearDown()
        self.check(run)

    def test_place_is_the_choke_point(self):
        """A buy built by any path that skips _enter's check is still refused in Trader._place; exits pass."""
        from test_broker import Harness, at, v1_settings
        from osa_sip.broker import planner
        h = Harness()
        try:
            h.settings = v1_settings(mtf_gate=True)
            h.write([])
            t = h.trader(at(10, 0))
            buy = planner.OrderIntent('ZZZ', 'b1', 'BUY', 'LIMIT', 10, planner.client_order_id(t.day, 'ZZZ', 'b1'),
                                      limit_price=5.0)
            sell = planner.OrderIntent('YYY', 'xs', 'SELL', 'LIMIT', 10, planner.client_order_id(t.day, 'YYY', 'xs'),
                                       limit_price=5.0, purpose='exit')
            with mock.patch.object(M, 'for_ticker', return_value=BEAR):
                t._place([buy, sell], preview=False)
            placed = [r['intent']['ticker'] for r in t.ledger.records if r['event'] == 'placed']
            self.assertEqual(placed, ['YYY'])
            ref = [r for r in t.ledger.records if r['event'] == 'refused']
            self.assertEqual((ref[0]['ticker'], ref[0]['at']), ('ZZZ', 'place'))
            self.assertIn('4 of 4 timeframes bearish', ref[0]['reason'])
        finally:
            h.close()

    def test_record_on_the_entry_line(self):
        from test_broker import at, plan_row, v1_settings
        from test_news_trading import NewsBookTests
        c = borrow(NewsBookTests)
        try:
            c.h.settings = v1_settings(mtf_matrix_record=True)
            c.h.write([plan_row(Ticker='AAA')])
            with mock.patch.object(M, 'for_ticker', return_value=BULL):
                c.h.trader(at(10, 0)).cycle()
            lv = [r for r in c.records(at(10, 0)) if r['event'] == 'entry_levels']
            self.assertEqual(lv[0]['mtf']['align'], 4)
        finally:
            c.tearDown()



class DisplayTests(unittest.TestCase):
    def test_loss_review_records_it(self):
        from test_loss_review import LossReviewTest
        from osa_sip import loss_review as LR
        c = borrow(LossReviewTest)
        try:
            def bars_many(symbols, start, end, feed='sip', timeout=60, timeframe='1Day', adjustment='split'):
                n = 300 if timeframe == '1Day' else 900
                step = '1D' if timeframe == '1Day' else '1h'
                idx = pd.date_range(end - datetime.timedelta(days=299 if timeframe == '1Day' else 40), periods=n,
                                    freq=step, tz='UTC')
                return {s: [{'t': t.strftime('%Y-%m-%dT%H:%M:%SZ'), 'o': 1.0, 'h': 1.05, 'l': 0.95, 'c': 1.0,
                             'v': 1000} for t in idx] for s in symbols}
            with mock.patch.dict(os.environ, {'OSAvar': str(Path(c.tmp.name) / 'var'), 'OSA_DEV_DATA': c.tmp.name}):
                recs = LR.review(c.data, '2026-11-02', fetch=c.fetch, now=datetime.datetime(2026, 11, 2, 21, 0),
                                 log=lambda *a: None, htf_fetch=bars_many)
            m = recs[0]['mtf_entry']
            self.assertTrue(m.get('na') or set(M.TFS) <= set(m), m)
            self.assertIn('Indicator checklist at entry', (Path(c.tmp.name) / 'journal' / 'losses' / '2026-11-02.md').read_text())
        finally:
            c.tearDown()

    def test_journal_detail_pane_and_packet_text(self):
        from osa_sip import journal_view as J
        from osa_sip import journal_export as X
        trip = {'ticker': 'AAA', 'account': 'paper', 'entry_type': 'plan_limit', 'result': 'Loss', 'net': -5.0,
                'net_pct': -0.01, 'shares': 10, 'avg_buy': 1.0, 'avg_sell': 0.99, 'plan': {}, 'review': {}, 'mtf': BULL}
        text = ''.join(t for t, _ in J.detail_lines(trip))
        self.assertIn('Indicator checklist at entry', text)
        self.assertIn('stochrsi', text)
        self.assertIn('align 4/4', X._mtf_text(BULL))
        self.assertEqual(X._mtf_text({}), '-')



class NoCatalystTests(unittest.TestCase):
    def b5(self, spike_vol=50000, wick=True):
        idx = pd.date_range('2026-11-02 08:00', periods=40, freq='5min')
        b = pd.DataFrame({'Open': 1.0, 'High': 1.02, 'Low': 0.99, 'Close': 1.01, 'Volume': 1000.0}, index=idx)
        t = idx[30]
        b.loc[t, ['Open', 'High', 'Low', 'Close', 'Volume']] = [1.0, 1.5 if wick else 1.1, 0.98, 1.1, spike_vol]
        return b

    def test_spike_fade(self):
        from osa_sip.broker import pre_buy as P
        self.assertIn('distribution spike', P.spike_fade(self.b5(), 1.2))
        self.assertEqual(P.spike_fade(self.b5(), 1.45), '')                  # not faded 5 %
        self.assertEqual(P.spike_fade(self.b5(spike_vol=5000), 1.2), '')      # 5x, not 10x
        self.assertEqual(P.spike_fade(self.b5(wick=False), 1.0), '')          # no long upper wick

    def test_rule(self):
        from osa_sip.broker import pre_buy as P
        fresh = {'fresh_headline_24h': True}
        self.assertIn('< $1', P.no_catalyst_reason({}, 0.9))                  # missing info: no headline
        self.assertEqual(P.no_catalyst_reason(fresh, 0.9), '')
        self.assertIn('dilution flag atm', P.no_catalyst_reason({'flags': ['atm']}, 3.0))
        self.assertEqual(P.no_catalyst_reason({}, 3.0), '')
        # turnover alone never refuses; with no headline and a late filing or a bearish grid it does
        self.assertEqual(P.no_catalyst_reason({}, 3.0, turnover_pct=3700), '')
        self.assertIn('turnover 37.0x float', P.no_catalyst_reason({'flags': ['late_filing']}, 3.0, turnover_pct=3700))
        self.assertIn('grid 2/4', P.no_catalyst_reason({}, 3.0, turnover_pct=3700, grid={'bear': 2}))
        self.assertEqual(P.no_catalyst_reason(fresh, 3.0, turnover_pct=3700, grid={'bear': 4}), '')
        self.assertEqual(P.no_catalyst_reason({'flags': ['late_filing']}, 3.0, turnover_pct=400), '')

    def test_runner_path_wired_and_default_off(self):
        from test_plan_rules import RunnerHodTests, at, runner_bars
        from osa_sip.broker import trader as tr
        self.assertFalse(TradeSettings().no_catalyst_distribution_block)
        self.assertFalse(TradeSettings().mover_boost)
        for on in (False, True):
            case = borrow(RunnerHodTests)
            try:
                t = case.trader_setup(runner_entry='pullback', tech_gate=False, max_total_exposure=1e6,
                                      max_open_positions=20, max_position_dollars=5000.0,
                                      no_catalyst_distribution_block=on)()
                case.data['RUN'] = runner_bars()
                case.clock['t'] = at('10:31')
                with mock.patch.object(tr.Trader, '_no_catalyst_reason', return_value='no catalyst: test') as m:
                    t.cycle()
                self.assertEqual(m.called, on)
                ref = [r for r in t.ledger.records if r['event'] == 'refused' and r['reason'] == 'no catalyst: test']
                self.assertEqual(bool(ref), on)
                if on:
                    self.assertEqual(ref[0]['step'], 3)
            finally:
                case.doCleanups()

    def test_mover_order_within_ties(self):
        from osa_sip.broker import trader as tr
        plan = [{'Ticker': 'A', 'Day_Trade_Score': 50}, {'Ticker': 'B', 'Day_Trade_Score': 50},
                {'Ticker': 'C', 'Day_Trade_Score': 40}, {'Ticker': 'D', 'Day_Trade_Score': 40}]
        turn = {'A': 10.0, 'B': 900.0, 'C': None, 'D': 50.0}
        fake = mock.Mock()
        fake._turnover = lambda t, r: turn[t]
        self.assertEqual([r['Ticker'] for r in tr.Trader._mover_order(fake, plan)], ['B', 'A', 'D', 'C'])



class ScoreModeTests(unittest.TestCase):
    def test_score_reason_parts_veto_switch(self):
        from osa_sip.broker import pre_buy as P
        comps = {c: None for c in P.COMPONENTS}
        comps.update(align=-1 / 3, grid_4h=1.0, grid_1m=-0.5, extended=-1.0, mover=0.4)
        prof = {'enabled': ['align', 'grid_4h', 'grid_1m', 'extended', 'mover'],
                'weights': {'align': 30, 'grid_4h': 18, 'grid_1m': 16, 'extended': 10, 'mover': 10}, 'threshold': 55}
        why = P.score_reason(comps, prof)
        self.assertTrue(why.startswith('score 44 < 55: '), why)        # 50 - 10 + 18 - 8 - 10 + 4
        for part in ('4h +18', 'align -10', '1m -8', 'extended -10', 'mover +4'):
            self.assertIn(part, why)
        self.assertEqual(P.score_reason(comps, {**prof, 'threshold': 40}), '')
        self.assertTrue(P.score_reason(comps, {**prof, 'threshold': 40, 'vetoes': ['extended']}).startswith('veto extended'))
        sw = {**prof, 'threshold': 40, 'vetoes': ['extended'], 'switches': {'sub1': {'off': ['extended']}}}
        self.assertEqual(P.score_reason(comps, sw, {'sub1': True}), '')    # the switch turns the veto off

    def test_profiles_defaults_merge_and_validation(self):
        from osa_sip.broker import pre_buy as P
        self.assertEqual(set(P.DEFAULT_PROFILES), set(P.PROFILE_TYPES))
        self.assertEqual(P.validate_profiles(P.DEFAULT_PROFILES), '')
        merged = P.profiles({'runner': {'threshold': 60, 'weights': {'grid_4h': 5}}})
        self.assertEqual(merged['runner']['threshold'], 60)
        self.assertEqual(merged['runner']['weights'], {'align': 30, 'grid_4h': 5})
        self.assertEqual(merged['plan_limit'], P.DEFAULT_PROFILES['plan_limit'])
        self.assertTrue(P.DEFAULT_PROFILES['plan_limit']['exits']['all_in_all_out'])
        for bad in ([], {'swing': {}}, {'runner': {'weights': {'nope': 1}}}, {'runner': {'threshold': 'x'}},
                    {'runner': {'enabled': ['zzz']}}, {'runner': {'switches': {'moon': {}}}}, {'runner': {'foo': 1}}):
            self.assertTrue(P.validate_profiles(bad), bad)
        self.assertEqual([P.profile_type(e) for e in ('news_slot', 'runner_hod', 'list_runner_wide', 'candle',
                                                      'night_news', 'plan_limit', 'news_pick')],
                         ['news_play', 'runner', 'runner', 'candle', 'night', 'plan_limit', 'news_play'])

    def test_settings_load_and_catalog_json_kind(self):
        import json as J
        import tempfile
        from osa_sip import settings_catalog as C
        from osa_sip.broker.settings import TradeConfigError
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / 's.json'
            f.write_text(J.dumps({'pre_buy_mode': 'score', 'pre_buy_profiles': {'runner': {'threshold': 60}}}))
            s = TradeSettings.load(f)
            self.assertEqual((s.pre_buy_mode, s.pre_buy_profiles['runner']['threshold']), ('score', 60))
            f.write_text(J.dumps({'pre_buy_profiles': {'runner': {'weights': {'nope': 1}}}}))
            with self.assertRaises(TradeConfigError):
                TradeSettings.load(f)
            f.write_text(J.dumps({'pre_buy_mode': 'maybe'}))
            with self.assertRaises(TradeConfigError):
                TradeSettings.load(f)
        self.assertEqual(C.json_check('pre_buy_profiles', {'runner': {'threshold': 50}}), '')
        self.assertIn('unknown entry type', C.json_check('pre_buy_profiles', {'swing': {}}))
        from osa_sip import settings_store
        spec = next(x for g in C.TRADER_GROUPS for x in g.settings if x.key == 'pre_buy_profiles')
        self.assertEqual(spec.kind, 'json')
        errs = []
        settings_store._check_value(spec, {'swing': {}}, errs)
        self.assertTrue(errs)

    def test_min_align_fails_open(self):
        mk = lambda *ls: {**{tf: {'s': 0, 'n': 9, 'l': l, 'c': '0' * 9} for tf, l in zip(M.TFS, ls)},
                          'align': sum(1 for l in ls if l == 'bull')}
        self.assertTrue(M.gate(mk('bull', 'bull', 'neutral', 'neutral'), 0, False, 3))
        self.assertEqual(M.gate(mk('bull', 'bull', 'bull', 'neutral'), 0, False, 3), '')
        self.assertEqual(M.gate(mk('bull', 'bull', 'na', 'neutral'), 0, False, 3), '')   # na counts as bull

    def test_score_mode_refuses_on_every_path_with_parts(self):
        from osa_sip.broker import trader as tr
        sc = {'type': 'x', 'score': 40.0, 'threshold': 50, 'veto': '', 'parts': [('align', -10.0)], 'components': {},
              'reason': 'score 40 < 50: align -10', 'daily_bearish': None, 'exits': {}}
        with mock.patch.object(tr.Trader, '_score_info', return_value=sc):
            for run in GatePathTests().drivers(score=True):
                recs, ticker = run(True)
                ref = [r for r in recs if r['event'] == 'refused' and r.get('ticker') == ticker]
                self.assertTrue(ref and ref[0]['reason'] == 'step2 score 40 < 50: align -10', ref)
                self.assertEqual(ref[0]['pre_buy']['parts'], [['align', -10.0]] if isinstance(ref[0]['pre_buy']['parts'][0], list) else [('align', -10.0)])
                self.assertFalse(GatePathTests._buys(recs, ticker))

    def test_shadow_and_daily_bearish(self):
        from osa_sip.broker import pre_buy as P
        m = {'5m': {'val': {'ema20': 9.8, 'sma50': 9.0}}}
        sh = P.shadow(m, 10.0, 600.0)
        self.assertEqual(sh['pullback_to_ma'], {'ma': 'ema20_5m', 'level': 9.8, 'dist_pct': 2.0})
        self.assertTrue(sh['turnover_quick_exit'])
        self.assertTrue(M.daily_bearish({'D': {'c': '000000000'}}))
        self.assertFalse(M.daily_bearish({'D': {'c': '011111111'}}))
        self.assertIsNone(M.daily_bearish({}))


class OverrideTests(unittest.TestCase):
    def test_cli_set_list_clear_learn(self):
        import io
        import tempfile
        from contextlib import redirect_stdout
        from osa_sip.broker import overrides as O
        from osa_sip.broker.settings import TradePaths
        with tempfile.TemporaryDirectory() as d:
            with redirect_stdout(io.StringIO()) as out:
                O.main(['--data', d, 'set', 'weto', 'block', '--minutes', '60', '--reason', 'no news'])
                O.main(['--data', d, 'list'])
            self.assertIn('WETO: block until', out.getvalue())
            mdir = TradePaths(Path(d)).mode_dir('paper')
            self.assertEqual(O.load(mdir)['WETO']['actor'], 'personal')
            self.assertEqual(O.load(mdir, datetime.datetime.now() + datetime.timedelta(hours=2)), {})   # expired
            self.assertTrue(O.clear(d, mdir, 'WETO'))
            cases = (Path(d) / 'news' / 'learn_cases' / 'overrides.jsonl').read_text().splitlines()
            self.assertEqual([__import__('json').loads(c)['label'] for c in cases], ['block', 'clear'])
            with self.assertRaises(ValueError):
                O.set_override(d, mdir, 'X', 'buy', 10)

    def test_block_and_allow_in_the_trader(self):
        from test_broker import at, plan_row, v1_settings
        from test_news_trading import NewsBookTests
        from osa_sip.broker import overrides as O
        for action in ('block', 'allow'):
            c = borrow(NewsBookTests)
            try:
                c.h.settings = v1_settings(mtf_gate=True)
                c.h.write([plan_row(Ticker='AAA')])
                t = c.h.trader(at(10, 0))
                O.set_override(c.h.data if hasattr(c.h, 'data') else t.paths.data_dir, t.paths.mode_dir(t.mode), 'AAA',
                               action, 600, 'test', now=datetime.datetime(2026, 10, 21, 9, 0))
                with mock.patch.object(M, 'for_ticker', return_value=BEAR):
                    c.h.trader(at(10, 0)).cycle()
                recs = c.records(at(10, 0))
                buys = GatePathTests._buys(recs, 'AAA')
                ov = [r for r in recs if r['event'] == 'override']
                self.assertEqual((ov[0]['action'], ov[0]['actor']), (action, 'personal'))
                if action == 'block':
                    self.assertFalse(buys)
                    self.assertTrue(any(str(r.get('reason')).startswith('override block') for r in recs
                                        if r['event'] == 'refused'))
                else:
                    self.assertTrue(buys)            # allow: the bearish grid is skipped
            finally:
                c.tearDown()


if __name__ == '__main__':
    unittest.main()


class Step1WiringTests(unittest.TestCase):
    """install-m: step 1 of the shared pre-buy check is the tox-flags check (headlines + SEC filings, hard flags) when
    toxicity_hard_flags is on; off or live: the no-op hook."""
    def test_step1_calls_tox_flags(self):
        import types
        from osa_sip.broker import pre_buy, trader as tr
        from osa_sip.broker.settings import TradeSettings
        fake = types.SimpleNamespace(mode='paper', now=datetime.datetime(2026, 11, 2, 11, 9),
                                     settings=TradeSettings(toxicity_hard_flags=True),
                                     _news_root=lambda: '/nonexistent', _borrow_status=lambda t: None)
        hit = ('hard flags late_filing', {'hard_flags': ['late_filing']})
        with mock.patch.object(tr.tox_flags, 'pre_buy_toxicity', return_value=hit) as tf, \
                mock.patch.object(pre_buy, 'pre_buy_toxicity', return_value=('', {})) as noop:
            self.assertEqual(tr.Trader._tox_step1(fake, 'WETO', {'Close': 0.99}), hit)
            tf.assert_called_once()
            noop.assert_not_called()
            fake.settings = TradeSettings(toxicity_hard_flags=False)
            self.assertEqual(tr.Trader._tox_step1(fake, 'WETO', {}), ('', {}))
            fake.settings, fake.mode = TradeSettings(toxicity_hard_flags=True), 'live'
            self.assertEqual(tr.Trader._tox_step1(fake, 'WETO', {}), ('', {}))
            self.assertEqual(tf.call_count, 1)
