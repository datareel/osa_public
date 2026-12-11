# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""OSA patterns: candles, setups, chart patterns, labels, the JSONL store, collect, study and the signal API."""

import datetime
import gzip
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from osa_sip.patterns import bars, book, candles, catalog, chart, collect, context, detect, outcome, setups, signal, store, study  # noqa: E402

for _name in ('FINVIZ_AUTH_TOKEN', 'APCA_API_KEY_ID', 'APCA_API_SECRET_KEY'):
    os.environ.pop(_name, None)

ET = 'America/New_York'
DAY = datetime.date(2026, 10, 20)


def frame(points, start='2026-10-20 09:30', freq='1min', volume=1000.0):
    idx = pd.date_range(start, periods=len(points), freq=freq, tz=ET)
    df = pd.DataFrame(points, columns=['Open', 'High', 'Low', 'Close'], index=idx, dtype=float)
    df['Volume'] = volume
    return df


def synth(n=960, seed=1, start='2026-10-20 04:00', p0=5.0, drift=0.0):
    rng = np.random.default_rng(seed)
    idx = pd.date_range(start, periods=n, freq='1min', tz=ET)
    r = rng.normal(drift, 0.004, n)
    r[n // 3:n // 3 + 30] += 0.004
    c = p0 * np.exp(np.cumsum(r))
    o = np.r_[p0, c[:-1]]
    h = np.maximum(o, c) * (1 + np.abs(rng.normal(0, 0.002, n)))
    l = np.minimum(o, c) * (1 - np.abs(rng.normal(0, 0.002, n)))
    v = rng.integers(1000, 50000, n).astype(float)
    return pd.DataFrame({'Open': o, 'High': h, 'Low': l, 'Close': c, 'Volume': v}, index=idx)


def downtrend(n=8, p=10.0, step=0.1):
    pts = []
    for _ in range(n):
        pts.append((p, p + 0.02, p - step - 0.02, p - step))
        p -= step
    return pts, p


def uptrend(n=8, p=10.0, step=0.1):
    pts = []
    for _ in range(n):
        pts.append((p, p + step + 0.02, p - 0.02, p + step))
        p += step
    return pts, p


class CatalogTest(unittest.TestCase):
    def test_names_unique_and_detectors_known(self):
        self.assertEqual(len(catalog.BY_NAME), len(catalog.PATTERNS))
        names = set(candles.detect(synth(50)).keys())
        self.assertTrue(names <= set(catalog.BY_NAME), names - set(catalog.BY_NAME))
        recs = catalog.records()
        self.assertTrue(all(r['key'].startswith('pattern:') for r in recs))
        self.assertGreaterEqual(len([p for p in catalog.PATTERNS if p.family == 'candle']), 45)

    def test_every_detected_name_is_in_the_catalog(self):
        recs = detect.detect_frame(synth(), 'T', '1m', DAY, 5.0, 5.2, 4.8)
        self.assertTrue(recs)
        for r in recs:
            self.assertIn(r['pattern'], catalog.BY_NAME)
            self.assertEqual(r['direction'], catalog.get(r['pattern']).direction)


class CandleTest(unittest.TestCase):
    def test_hammer_after_a_decline(self):
        pts, p = downtrend()
        pts.append((p, p + 0.01, p - 0.40, p + 0.05))          # small body at the top, long lower shadow
        hit = candles.detect(frame(pts))
        self.assertTrue(hit['hammer'][-1])
        self.assertFalse(hit['hanging_man'][-1])

    def test_bull_and_bear_engulfing(self):
        pts, p = downtrend()
        pts.append((p, p + 0.02, p - 0.12, p - 0.10))         # red
        pts.append((p - 0.12, p + 0.10, p - 0.14, p + 0.05))  # green engulfing it
        self.assertTrue(candles.detect(frame(pts))['bull_engulfing'][-1])
        pts, p = uptrend()
        pts.append((p, p + 0.12, p - 0.02, p + 0.10))
        pts.append((p + 0.12, p + 0.14, p - 0.10, p - 0.05))
        self.assertTrue(candles.detect(frame(pts))['bear_engulfing'][-1])

    def test_doji_inside_and_morning_star(self):
        pts, p = downtrend()
        pts.append((p, p + 0.05, p - 0.30, p - 0.28))          # long red
        q = p - 0.36
        pts.append((q, q + 0.03, q - 0.03, q + 0.002))         # doji star below it
        pts.append((q + 0.01, q + 0.40, q, q + 0.38))          # green over the red's midpoint
        hit = candles.detect(frame(pts))
        self.assertTrue(hit['doji'][-2])
        self.assertTrue(hit['morning_doji_star'][-1])
        pts = [(10, 11, 9, 10.5), (10.2, 10.8, 9.5, 10.4)]
        self.assertTrue(candles.detect(frame(pts * 3))['inside_bar'][1])

    def test_no_pattern_on_flat_bars(self):
        hit = candles.detect(frame([(5, 5, 5, 5)] * 20))
        self.assertFalse(any(v.any() for v in hit.values()))


class SetupTest(unittest.TestCase):
    def _run(self, df, prev_close=None, prev_high=None):
        ctx = context.frame_context(df, True, prev_close)
        return setups.detect(df, ctx, 1, prev_close, prev_high, None)

    def test_red_to_green(self):
        pts = [(9.8, 9.85, 9.75, 9.8)] * 10 + [(9.8, 10.2, 9.79, 10.1)] + [(10.1, 10.2, 10.0, 10.15)] * 3
        hits = self._run(frame(pts), prev_close=10.0)
        self.assertIn('red_to_green', [h.name for h in hits])

    def test_bull_flag(self):
        pts = [(10, 10.02, 9.98, 10)] * 10
        p = 10.0
        for _ in range(5):                                   # pole +5%
            pts.append((p, p + 0.11, p - 0.01, p + 0.10))
            p += 0.10
        top = p
        for _ in range(4):                                   # flag drifting down, inside the upper half
            pts.append((p, p + 0.01, p - 0.06, p - 0.05))
            p -= 0.05
        pts.append((p, top + 0.10, p - 0.01, top + 0.05))    # break
        df = frame(pts)
        df.iloc[10:15, df.columns.get_loc('Volume')] = 5000.0
        df.iloc[15:19, df.columns.get_loc('Volume')] = 1000.0
        names = [h.name for h in self._run(df)]
        self.assertTrue({'bull_flag', 'bull_pennant'} & set(names), names)

    def test_vwap_reclaim_and_premarket_high(self):
        pre = [(10, 10.3, 9.9, 10.2)] + [(10.0, 10.05, 9.6, 9.7)] * 10
        reg = [(9.7, 9.75, 9.65, 9.7)] * 6 + [(9.7, 10.5, 9.7, 10.45)]
        df = pd.concat([frame(pre, '2026-10-20 08:00'), frame(reg, '2026-10-20 09:30')])
        names = [h.name for h in self._run(df, prev_close=9.0)]
        self.assertIn('vwap_reclaim', names)
        self.assertIn('premarket_high_break', names)
        self.assertIn('gap_and_go', names)


class ChartTest(unittest.TestCase):
    def test_zigzag_confirms_after_the_extreme(self):
        h = np.array([10, 11, 12, 11, 10, 11, 12, 13], float)
        l = h - 0.2
        piv = chart.zigzag(h, l, np.zeros(len(h)), 5.0, 0)
        for p in piv:
            self.assertGreater(p.confirmed, p.i)

    def _legs(self, prices, steps=6):
        pts = []
        for a, b in zip(prices, prices[1:]):
            for k in range(steps):
                x0 = a + (b - a) * k / steps
                x1 = a + (b - a) * (k + 1) / steps
                pts.append((x0, max(x0, x1) + 0.01, min(x0, x1) - 0.01, x1))
        return frame(pts)

    def test_double_bottom_and_abcd(self):
        df = self._legs([12, 10, 11.5, 10.02, 12.2])
        ctx = context.frame_context(df, True, None)
        names = [h.name for h in chart.detect(df, ctx, '5m')]
        self.assertIn('double_bottom', names)
        df = self._legs([12, 10, 11.0, 10.4, 11.5])            # A 10, B 11, C 10.4 (60%), break of B
        ctx = context.frame_context(df, True, None)
        self.assertIn('abcd_bull', [h.name for h in chart.detect(df, ctx, '5m')])

    def test_abcd_reversal_at_d(self):
        df = self._legs([11, 10, 11.0, 10.4, 11.5])         # A 10, B 11, C 10.4, D 11.5: CD = 1.1 x AB
        last = df['Close'].iat[-1]
        tail = frame([(last, last + 0.01, last - 0.05, last - 0.04), (last - 0.04, last - 0.03, last - 0.3, last - 0.25)],
                     start=str((df.index[-1] + pd.Timedelta(minutes=1)).tz_localize(None)))
        df = pd.concat([df, tail])
        ctx = context.frame_context(df, True, None)
        self.assertIn('abcd_bear_reversal', [h.name for h in chart.detect(df, ctx, '5m')])


class OutcomeTest(unittest.TestCase):
    def test_target_before_stop(self):
        df = frame([(10, 10, 10, 10), (10, 10.35, 9.9, 10.3), (10.3, 10.8, 10.2, 10.7)])
        lab = outcome.label(df, 0, 1, len(df), 9.5, 1)
        self.assertEqual(lab['labels']['t3_s3'], 1)
        self.assertEqual(lab['labels']['t5_s3'], 1)
        self.assertEqual(lab['labels']['t7_s10'], 1)
        self.assertEqual(lab['min_to_t3'], 1)
        self.assertEqual(lab['t5_pstop'], 1)

    def test_same_bar_counts_as_stop_and_short_side(self):
        df = frame([(10, 10, 10, 10), (10, 10.4, 9.6, 10)])
        self.assertEqual(outcome.label(df, 0, 1, 2)['labels']['t3_s3'], -1)
        df = frame([(10, 10, 10, 10), (10, 10.05, 9.6, 9.65)])
        lab = outcome.label(df, 0, -1, 2)
        self.assertEqual(lab['labels']['t3_s3'], 1)
        self.assertEqual(lab['side'], 'short')

    def test_no_later_bars(self):
        self.assertIsNone(outcome.label(frame([(10, 10, 10, 10)]), 0, 1, 1))


class StoreCollectStudyTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ['OSA_PATTERNS_DIR'] = str(Path(self.tmp.name) / 'patterns')

    def tearDown(self):
        os.environ.pop('OSA_PATTERNS_DIR', None)
        self.tmp.cleanup()

    def test_append_unique(self):
        p = store.day_file('detections', '2026-10-20')
        self.assertEqual(store.append_unique(p, [{'key': 'a'}, {'key': 'b'}]), 2)
        self.assertEqual(store.append_unique(p, [{'key': 'a'}, {'key': 'c'}]), 1)
        with open(p, 'a') as fh:
            fh.write('{"key": "torn"')
        self.assertEqual(store.append_unique(p, [{'key': 'd'}]), 1)
        self.assertEqual([r['key'] for r in store.read(p)], ['a', 'b', 'c', 'd'])

    def test_day_tickers(self):
        rep = Path(self.tmp.name) / 'reports'
        (rep / 'archive' / 'history').mkdir(parents=True)
        pd.DataFrame({'Ticker': ['AAA', 'BBB'], 'Session_Day': ['2026-10-20'] * 2}).to_csv(
            rep / 'archive' / 'sip_daytrade_top10_20261020_091500.csv', index=False)
        pd.DataFrame({'Ticker': ['CCC', 'DDD', 'AAA'], 'Change': ['25%', '1%', '30%'], 'Source': ['', '', '']}).to_csv(
            rep / 'archive' / 'history' / 'sip_candidates_20261020_091500.csv', index=False)
        pd.DataFrame({'Ticker': ['ZZZ']}).to_csv(rep / 'archive' / 'sip_daytrade_top10_20261021_091500.csv', index=False)
        got = collect.day_tickers(rep, DAY)
        self.assertEqual(got, {'AAA': 'list', 'BBB': 'list', 'CCC': 'gainers'})

    def _minute(self, seed):
        df = synth(seed=seed, start='2026-10-18 20:00', n=1440, drift=0.0002)
        return df.assign(Trades=10.0, VWAP=df['Close'])

    def test_collect_then_study_then_signal(self):
        days = [datetime.date(2026, 10, 19) + datetime.timedelta(days=k) for k in range(4)]
        for k, day in enumerate(days):
            minute = {}
            for j, t in enumerate(('AAA', 'BBB', 'CCC')):
                df = self._minute(10 * k + j)
                df.index = df.index + pd.Timedelta(days=k)
                minute[t] = df
            daily = {t: frame([(5, 5.2, 4.8, 5.0)] * 30, start='2026-09-15', freq='1D').tz_localize(None)
                     for t in minute}
            counts = collect.collect_day(day, {'AAA': 'list', 'BBB': 'list', 'CCC': 'gainers'}, daily=daily,
                                         minute=minute, now=datetime.datetime(2026, 10, 25, 21, 0))
            self.assertGreater(counts['detections'], 100)
            self.assertGreater(counts['outcomes'], 100)
            self.assertEqual(counts['candles'], 3 * 5)       # 5 session candles each
            again = collect.collect_day(day, {'AAA': 'list', 'BBB': 'list', 'CCC': 'gainers'}, daily=daily,
                                        minute=minute, now=datetime.datetime(2026, 10, 25, 21, 0))
            self.assertEqual(again['detections'], 0)         # written once
        det = store.read(store.day_file('detections', '2026-10-20'))
        r = det[0]
        for k in ('key', 'ticker', 'tf', 'time', 'pattern', 'pattern_id', 'direction', 'strength', 'features', 'universe'):
            self.assertIn(k, r)
        out = store.read(store.day_file('outcomes', '2026-10-20'))
        self.assertIn('labels', out[0])
        self.assertEqual(out[0]['det_key'], 'det:' + out[0]['key'][4:])
        cand = store.read(store.day_file('candles', '2026-10-20'))
        self.assertEqual({c['session'] for c in cand}, {'overnight', 'pre', 'regular', 'post', 'day'})
        res = study.run(('2026-10-19', '2026-10-20'), ('2026-10-21', '2026-10-22'), min_fit=10, min_test=5,
                        out_dir=Path(self.tmp.name) / 'study')
        self.assertTrue(res['rows'])
        self.assertTrue((Path(self.tmp.name) / 'study' / 'pattern_study.html').exists())
        doc = json.loads((store.root() / 'edges.json').read_text())
        self.assertIn('edges', doc)
        allow = json.loads((store.root() / 'edge_patterns.json').read_text())
        self.assertEqual(len(allow['patterns']), len(doc['edges']))
        # the signal: off by default, an edge row makes basis 'edge'
        df = self._minute(3)
        df = df[df.index.date == datetime.date(2026, 10, 20)].iloc[:400]
        sig = signal.pattern_signal(df, '1m', 'AAA', edges={})
        self.assertFalse(sig['Pattern_Enabled'])
        self.assertIn(sig['Pattern_Basis'], ('none', 'catalog'))
        names = sig['Pattern_Names'].split(',') if sig['Pattern_Names'] else []
        if names:
            p = names[0]
            d = catalog.direction(p) or 1
            edges = {(p, '1m', d, 'all'): {'phase': 'all', 'test_ev_lift': 1.0}}
            sig2 = signal.pattern_signal(df, '1m', 'AAA', edges=edges)
            self.assertEqual(sig2['Pattern_Basis'], 'edge')
            self.assertFalse(sig2['Pattern_Enabled'])          # OSA_PATTERN_SIGNAL not on
            os.environ['OSA_PATTERN_SIGNAL'] = 'on'
            try:
                self.assertTrue(signal.pattern_signal(df, '1m', 'AAA', edges=edges)['Pattern_Enabled'])
            finally:
                os.environ.pop('OSA_PATTERN_SIGNAL')

    def test_pattern_checks_interface(self):
        df = self._minute(5)
        got = signal.pattern_checks('AAA', '2026-10-20', '11:00', bars=df)
        self.assertIsInstance(got, list)
        for r in got:
            self.assertEqual(set(r) >= {'name', 'tf', 'direction', 'score', 'stop', 'target', 'verdict', 'entry',
                                        'entry_rule', 'stop_rule', 'target_rule', 'reward_risk', 'book_ref',
                                        'rule_source', 'exit_trigger', 'pattern_stop', 'pattern_target'}, True)
            if r['entry'] is not None and r['stop'] is not None:
                self.assertLess(r['stop'], r['entry'])
                self.assertGreaterEqual(r['reward_risk'], 1.0)
            if r['name'] not in book.RULES:
                self.assertEqual(r['book_ref'], '')
            self.assertEqual(r['verdict'], 'UNTESTED')
            self.assertLessEqual(abs(r['score']), 0.5)
            self.assertLessEqual(pd.Timestamp(r['time']), pd.Timestamp('2026-10-20 11:00', tz=ET))
        (store.root()).mkdir(parents=True, exist_ok=True)
        if got:
            r = got[0]
            d = 1 if r['direction'] != 'short' else -1
            (store.root() / 'edge_patterns.json').write_text(json.dumps({'patterns': [
                {'pattern': r['name'], 'tf': r['tf'], 'direction': d, 'phase': 'all', 'test_ev_lift': 1.0}]}))
            again = signal.pattern_checks('AAA', '2026-10-20', '11:00', bars=df)
            self.assertIn('EDGE', [x['verdict'] for x in again])
        self.assertEqual(signal.pattern_checks('AAA', '2026-10-20', '11:00', bars='not a frame'), [])

    def test_book_levels(self):
        h = np.array([11.0, 10.4, 10.3, 10.2, 10.25])
        l = np.array([10.1, 10.0, 9.9, 9.6, 9.7])
        rec = {'pattern': 'hammer', 'direction': 1, 'price': 10.2, 'level': None, 'features': {}}
        lv = book.levels(rec, h, l, 4)
        self.assertEqual(lv['entry'], 10.26)               # the hammer's high + a tick
        self.assertEqual(lv['stop'], 9.69)                 # its low - a tick
        self.assertEqual(lv["target_rule"], "prior_high")  # 11.0 >= entry + 1R
        self.assertEqual(lv["target"], 11.0)
        self.assertIn('Aziz-HTDTL', lv['book_ref'])
        flag = book.levels({'pattern': 'bull_flag', 'direction': 1, 'price': 10.2, 'level': 10.25,
                            'pattern_stop': 9.9, 'pattern_target': 11.5, 'features': {}}, h, l, 4)
        self.assertEqual((flag['entry'], flag['stop'], flag['target'], flag['target_rule']), (10.26, 9.9, 11.5, 'measured'))
        small = book.levels({'pattern': 'bull_flag', 'direction': 1, 'price': 10.2, 'level': 10.25,
                             'pattern_stop': 9.9, 'pattern_target': 10.4, 'features': {}}, h, l, 4)
        self.assertEqual(small['target_rule'], '2r')       # measured move under 1R
        bad = book.levels({'pattern': 'bull_flag', 'direction': 1, 'price': 10.2, 'level': 10.25,
                           'pattern_stop': 10.5, 'features': {}}, h, l, 4)
        self.assertEqual((bad['stop'], bad['stop_rule']), (9.69, 'bar_low'))   # invalid stop -> the bar low
        star = book.levels({'pattern': 'shooting_star', 'direction': -1, 'price': 10.2, 'features': {}}, h, l, 4)
        self.assertEqual((star['entry'], star['exit_trigger']), (None, 9.69))
        self.assertTrue(star['book_ref'])
        none = book.levels({'pattern': 'three_white_soldiers', 'direction': 1, 'price': 10.2, 'features': {}}, h, l, 4)
        self.assertEqual((none['book_ref'], none['entry']), ('', None))
        self.assertIsNone(book.levels({'pattern': 'inverted_hammer', 'direction': 1, 'price': 10.2, 'features': {}},
                                      h, l, 4, general=False)['entry'])
        gen = book.levels({'pattern': 'inverted_hammer', 'direction': 1, 'price': 10.2, 'features': {}}, h, l, 4,
                          general=True)
        self.assertEqual((gen['rule_set'], gen['book_ref'], gen['entry'], gen['stop'], gen['target_rule']),
                         ('general', '', 10.26, 9.69, '2r'))
        self.assertEqual(lv['rule_set'], 'book')
        self.assertFalse(set(book.GENERAL) & set(book.RULES))
        for name in book.GENERAL:
            self.assertIn(name, catalog.BY_NAME)
        for name, rule in book.RULES.items():
            self.assertIn(name, catalog.BY_NAME)
            self.assertEqual(len(rule[4]), 3)

    def test_known_only_filter(self):
        rep = Path(self.tmp.name) / 'reports'
        (rep / 'archive').mkdir(parents=True)
        pd.DataFrame({'Ticker': ['AAA'], 'Session_Day': ['2026-10-20']}).to_csv(
            rep / 'archive' / 'sip_daytrade_top10_20261020_110000.csv', index=False)
        pd.DataFrame({'Ticker': ['AAA'], 'Session_Day': ['2026-10-20']}).to_csv(
            rep / 'archive' / 'sip_daytrade_top10_20261020_140000.csv', index=False)
        df = pd.DataFrame({'day': ['2026-10-20'] * 4, 'ticker': ['AAA', 'AAA', 'BBB', 'AAA'],
                           'tf': ['1m', '1m', '1m', '1d'],
                           'time': ['2026-10-20T10:59:00-04:00', '2026-10-20T11:00:00-04:00',
                                    '2026-10-20T09:00:00-04:00', '2026-10-20']})
        got = study.known_filter(df, rep)
        self.assertEqual(list(got.index), [1, 2, 3])        # AAA before its 11:00 listing is dropped

    def test_checks_on_few_bars(self):
        df = frame([(1.0, 1.05, 0.98, 1.04), (1.04, 1.10, 1.03, 1.09), (1.09, 1.2, 1.08, 1.18)])
        df['Volume'] = [1000, 1000, 9000]
        chk = signal.candle_checks(df)
        self.assertEqual(chk['higher_lows'], 'pass')
        self.assertIn(chk['vwap'], ('pass', 'fail'))
        self.assertEqual(signal.candle_checks(df.iloc[:2])['vwap'], 'na')

    def test_fetch_and_candles_cache(self):
        rows = [{'t': '2026-10-20T13:30:00Z', 'o': 1, 'h': 1.1, 'l': 0.9, 'c': 1.05, 'v': 100, 'n': 3, 'vw': 1.0},
                {'t': '2026-10-20T13:31:00Z', 'o': 1.05, 'h': 1.2, 'l': 1.0, 'c': 1.15, 'v': 200, 'n': 5, 'vw': 1.1}]
        got = bars.minute_bars(['AAA'], DAY, fetch=lambda s, a, b: {'AAA': rows})
        self.assertEqual(len(got['AAA']), 2)
        again = bars.minute_bars(['AAA'], DAY, fetch=lambda s, a, b: self.fail('cached'))
        self.assertEqual(len(again['AAA']), 2)
        five = bars.resample(got['AAA'], 5)
        self.assertEqual(len(five), 1)
        self.assertAlmostEqual(five['High'].iat[0], 1.2)

    def test_nightly_run_caches_todays_candles(self):
        """The 20:25 ET collect is for today: once 20:00 ET has passed the day is finished and the 1 minute candles
        are cached (they were not, from 11/02 on, when the cache needed day < today)."""
        import datetime, tempfile
        from unittest import mock
        rows = [{'t': '2026-10-20T13:30:00Z', 'o': 1, 'h': 1.1, 'l': 0.9, 'c': 1.05, 'v': 100, 'n': 3, 'vw': 1.0}]
        utc = datetime.timezone.utc
        during = datetime.datetime(2026, 10, 20, 19, 0, tzinfo=utc)        # 15:00 ET the same day
        nightly = datetime.datetime(2026, 10, 21, 0, 25, tzinfo=utc)       # 20:25 ET the same day
        self.assertFalse(bars.day_finished(DAY, during))
        self.assertTrue(bars.day_finished(DAY, nightly))
        self.assertTrue(bars.day_finished(DAY, datetime.datetime(2026, 10, 21, 14, 0, tzinfo=utc)))
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict('os.environ', {'OSA_PATTERNS_DIR': tmp}):
            bars.minute_bars(['BBB'], DAY, fetch=lambda s, a, b: {'BBB': rows}, now=during)
            self.assertFalse(bars.cache_path(DAY, 'BBB').exists())
            bars.minute_bars(['BBB'], DAY, fetch=lambda s, a, b: {'BBB': rows}, now=nightly)
            self.assertTrue(bars.cache_path(DAY, 'BBB').exists())
            again = bars.minute_bars(['BBB'], DAY, fetch=lambda s, a, b: self.fail('cached'), now=nightly)
            self.assertEqual(len(again['BBB']), 1)


class LookAheadTest(unittest.TestCase):
    def test_detections_do_not_change_with_later_bars(self):
        df = synth(seed=7)
        full = detect.detect_frame(df, 'T', '1m', DAY, 5.0, 5.2, 4.8)
        cut = 500
        part = detect.detect_frame(df.iloc[:cut], 'T', '1m', DAY, 5.0, 5.2, 4.8)
        early_full = sorted((r['key'], r['features']['vwap_dist'], r['level']) for r in full if r['bar'] < cut)
        early_part = sorted((r['key'], r['features']['vwap_dist'], r['level']) for r in part)
        self.assertEqual(early_full, early_part)


if __name__ == '__main__':
    unittest.main()
