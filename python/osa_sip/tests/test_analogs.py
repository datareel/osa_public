# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""OSA setup analogs prototype: the vector (no look-ahead), the corpus files, the exact search's filters and a
walk-forward study on synthetic days where a planted volume shape decides the outcome."""

import datetime
import os
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from osa_sip import analogs  # noqa: E402
from osa_sip.analogs import corpus, search, study, vector  # noqa: E402
from osa_sip.patterns import bars, outcome  # noqa: E402

ET = 'America/New_York'


def synth(day: datetime.date, seed: int, motif: str = '', at: int = 400, p0: float = 5.0) -> pd.DataFrame:
    """04:00-20:00 1 minute bars. motif 'up': a quiet 20 bar ramp on heavy volume, then +8% over 60 bars;
    'down': the same ramp on light volume, then -6%."""
    rng = np.random.default_rng(seed)
    n = 960
    idx = pd.date_range(f'{day.isoformat()} 04:00', periods=n, freq='1min', tz=ET)
    r = rng.normal(0, 0.002, n)
    vol = rng.uniform(800, 1200, n)
    if motif:
        r[at - 20:at] = 0.0015
        vol[at - 20:at] = 6000 if motif == 'up' else 300
        r[at + 1:at + 61] += (0.08 if motif == 'up' else -0.06) / 60
    c = p0 * np.exp(np.cumsum(r))
    o = np.r_[p0, c[:-1]]
    h = np.maximum(o, c) * (1 + np.abs(rng.normal(0, 0.0005, n)))
    lo = np.minimum(o, c) * (1 - np.abs(rng.normal(0, 0.0005, n)))
    return pd.DataFrame({'Open': o, 'High': h, 'Low': lo, 'Close': c, 'Volume': vol}, index=idx)


class Env(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old = {k: os.environ.get(k) for k in ('OSA_PATTERNS_DIR', 'OSA_ANALOGS_DIR')}
        os.environ['OSA_PATTERNS_DIR'] = os.path.join(self.tmp.name, 'patterns')
        os.environ['OSA_ANALOGS_DIR'] = os.path.join(self.tmp.name, 'analogs')
        analogs._CACHE.clear()

    def tearDown(self):
        for k, v in self.old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.tmp.cleanup()


class VectorTest(unittest.TestCase):
    def test_width_and_no_lookahead(self):
        day = datetime.date(2026, 10, 20)
        df = synth(day, 1)
        fv = vector.FrameVectors(df, prev_close=5.0)
        i = 500
        v = fv.at(i)
        self.assertEqual(v.shape, (vector.width(),))
        self.assertEqual(v.dtype, np.float32)
        later = df.copy()
        later.iloc[i + 1:, :4] *= 1.3                  # change every later bar
        later.iloc[i + 1:, 4] *= 9
        v2 = vector.FrameVectors(later, prev_close=5.0).at(i)
        np.testing.assert_allclose(v, v2, rtol=1e-6, atol=1e-6)

    def test_too_early_has_no_vector(self):
        df = synth(datetime.date(2026, 10, 20), 2)
        fv = vector.FrameVectors(df)
        self.assertIsNone(fv.at(vector.MIN_BARS - 2))
        self.assertIsNotNone(fv.at(vector.MIN_BARS + 5))

    def test_blocks_are_scaled(self):
        df = synth(datetime.date(2026, 10, 20), 3)
        v = vector.FrameVectors(df).at(600)
        for name, sl in vector.block_slices().items():
            w = vector.SPEC['blocks'][name]
            self.assertLessEqual(float(np.linalg.norm(v[sl])), w * vector.CLIP + 1e-4)


class CorpusSearchTest(Env):
    def _write_days(self, days, per_day=6, motif_every=2):
        seed = 0
        for d in days:
            for t in range(per_day):
                seed += 1
                motif = ('up' if (t // motif_every) % 2 == 0 else 'down') if t % motif_every == 0 else ''
                bars.write_cached(d, f'T{t}', synth(d, seed, motif, at=300 + 7 * t))

    def test_build_and_load(self):
        days = [datetime.date(2026, 10, 19) + datetime.timedelta(days=j) for j in range(3)]
        self._write_days(days, per_day=3)
        now = datetime.datetime(2026, 11, 1, 21, 0)
        r = corpus.build_day(days[0].isoformat(), now=now)
        self.assertGreater(r['rows'], 100)
        self.assertEqual(r['tickers'], 3)
        again = corpus.build_day(days[0].isoformat(), now=now)
        self.assertEqual(again['skipped'], 'exists')
        not_done = corpus.build_day('2026-11-01', now=datetime.datetime(2026, 11, 1, 15, 0))
        self.assertEqual(not_done['skipped'], 'day not complete')
        for d in days[1:]:
            corpus.build_day(d.isoformat(), now=now)
        data = corpus.load_days(corpus.corpus_days('2026-10-01', '2026-10-31'))
        self.assertEqual(len(set(data['day'])), 3)
        self.assertEqual(data['X'].shape[1], vector.width())
        self.assertEqual(data['labels'].shape[1], len(outcome.PAIRS))
        self.assertTrue(set(np.unique(data['phase'])) <= {0, 1, 2})

    def test_search_filters(self):
        rng = np.random.default_rng(0)
        X = rng.normal(size=(300, vector.width())).astype(np.float32)
        h = {'X': X, 'phase': np.repeat(np.array([0, 1, 2], np.int8), 100),
             'day': np.asarray(['2026-10-20'] * 150 + ['2026-10-21'] * 150),
             'ticker': np.asarray([f'S{j % 7}' for j in range(300)]),
             'labels': np.zeros((300, 9), np.int8), 'rets': np.zeros((300, 7), np.float32)}
        ix = search.Index(h)
        q = X[[10, 120, 250]]
        idx, dist = ix.query(q, 5)
        self.assertEqual(list(idx[:, 0]), [10, 120, 250])         # itself first, distance 0
        self.assertAlmostEqual(float(dist[0, 0]), 0.0, places=3)
        idx, _ = ix.query(q, 5, phase=np.array([0, 1, 2]))
        self.assertTrue((h['phase'][idx[0]] == 0).all() and (h['phase'][idx[2]] == 2).all())
        idx, _ = ix.query(q, 5, before_day='2026-10-21')
        self.assertTrue((h['day'][idx[idx >= 0]] < '2026-10-21').all())
        idx, _ = ix.query(q[:1], 5, exclude_ticker='S3')
        self.assertTrue((h['ticker'][idx[0]] != 'S3').all())
        idx, _ = ix.query(q[:1], 5, phase=2, before_day='2026-10-21')     # phase 2 is all on 10/21
        self.assertTrue((idx == -1).all())

    def test_study_finds_planted_shape(self):
        days = [datetime.date(2026, 10, 1) + datetime.timedelta(days=j) for j in range(12)]
        self._write_days(days, per_day=8, motif_every=1)
        now = datetime.datetime(2026, 11, 1, 21, 0)
        for d in days:
            corpus.build_day(d.isoformat(), now=now, every=1)
        out = Path(self.tmp.name) / 'study'
        s = study.run('2026-10-01', '2026-10-08', '2026-10-31', k=20, pair='t5_s3', per_day=3000,
                      min_history=1000, out_dir=out)
        self.assertTrue((out / 'report.md').exists() and (out / 'predictions.csv.gz').exists())
        full = s['results']['regular']['full']          # the motif fires in the regular session
        rand = s['results']['regular']['random']
        self.assertGreater(full['auc_win'], 0.6)
        self.assertGreater(full['auc_win'], rand['auc_win'] + 0.05)
        self.assertLess(abs(rand['auc_win'] - 0.5), 0.1)
        self.assertLess(abs(s['results']['all']['random']['auc_win'] - 0.5), 0.1)   # pooled within phases

    def test_analogs_for(self):
        days = [datetime.date(2026, 10, 1) + datetime.timedelta(days=j) for j in range(4)]
        self._write_days(days, per_day=4, motif_every=1)
        now = datetime.datetime(2026, 11, 1, 21, 0)
        for d in days:
            corpus.build_day(d.isoformat(), now=now)
        day = datetime.date(2026, 10, 6)
        df = synth(day, 99, 'up', at=400)
        out = analogs.analogs_for(df, 400, day, 'ZZZ', k=10)
        self.assertEqual(out['Analog_N'], 10)
        for key in ('Analog_Win', 'Analog_Fade', 'Analog_EV', 'Analog_Phase'):
            self.assertIn(key, out)
        self.assertEqual(analogs.analogs_for(df, 2, day, 'ZZZ'), {})


class ShadowTest(Env):
    def test_shadow_fields(self):
        days = [datetime.date(2026, 10, 1) + datetime.timedelta(days=j) for j in range(4)]
        CorpusSearchTest._write_days(self, days, per_day=4, motif_every=1)
        now = datetime.datetime(2026, 11, 1, 21, 0)
        for d in days:
            corpus.build_day(d.isoformat(), now=now)
        day = datetime.date(2026, 10, 6)
        df = synth(day, 5, 'up', at=400).iloc[:401]
        df.index = df.index.tz_localize(None)                  # the trader's bars are naive Eastern
        out = analogs.shadow_fields(df, day, 'ZZZ', max_rows=500)
        self.assertEqual(set(out), set(analogs.SHADOW_KEYS))
        self.assertEqual(out['analog_n'], 50)
        self.assertEqual(len(analogs.history('2026-09-16', '2026-10-05', max_rows=500)), 500)
        none = analogs.shadow_fields(None, day, 'ZZZ')
        self.assertTrue(all(v is None for v in none.values()))
        self.assertFalse(analogs.shadow_enabled({}))
        self.assertTrue(analogs.shadow_enabled({'OSA_ANALOGS_SHADOW': 'on'}))


class TraderHookTest(Env):
    """The broker/trader.py hook (_analogs_shadow): off by default, and on or off it only reads the cached bars and
    returns shadow fields; it never touches the broker, the ledger or an order, and never raises."""

    def _fake(self):
        from unittest import mock
        fake = mock.MagicMock(name='trader')
        fake._cache_dir.return_value = self.tmp.name
        fake.now = datetime.datetime(2026, 10, 6, 10, 41)
        return fake

    def test_off_by_default(self):
        from unittest import mock
        from osa_sip.broker.trader import Trader
        os.environ.pop('OSA_ANALOGS_SHADOW', None)
        fake = self._fake()
        with mock.patch('osa_sip.mtf_matrix.today_bars') as tb:
            self.assertEqual(Trader._analogs_shadow(fake, 'ZZZ', {'Prev_Close': 5.0}), {})
            tb.assert_not_called()
        self.assertEqual(fake.mock_calls, [])                  # not even the cache dir: nothing read

    def test_on_reads_only(self):
        from unittest import mock
        from osa_sip.broker.trader import Trader
        days = [datetime.date(2026, 10, 1) + datetime.timedelta(days=j) for j in range(4)]
        CorpusSearchTest._write_days(self, days, per_day=4, motif_every=1)
        for d in days:
            corpus.build_day(d.isoformat(), now=datetime.datetime(2026, 11, 1, 21, 0))
        df = synth(datetime.date(2026, 10, 6), 5, 'up', at=400).iloc[:401]
        df.index = df.index.tz_localize(None)
        fake = self._fake()
        with mock.patch.dict(os.environ, {'OSA_ANALOGS_SHADOW': 'on'}), \
                mock.patch('osa_sip.mtf_matrix.today_bars', return_value=df):
            out = Trader._analogs_shadow(fake, 'ZZZ', {'Prev_Close': '5.0'})
        self.assertEqual(set(out), set(analogs.SHADOW_KEYS))
        self.assertEqual(fake.mock_calls, [mock.call._cache_dir()])   # no broker / ledger / order call
        with mock.patch.dict(os.environ, {'OSA_ANALOGS_SHADOW': 'on'}), \
                mock.patch('osa_sip.mtf_matrix.today_bars', side_effect=RuntimeError('boom')):
            self.assertEqual(Trader._analogs_shadow(fake, 'ZZZ', {}), {})

    def test_hook_source_has_no_order_calls(self):
        import inspect
        from osa_sip.broker.trader import Trader
        src = inspect.getsource(Trader._analogs_shadow)
        for word in ('broker', 'ledger', 'submit', 'place', 'cancel', 'replace', 'order', 'intent', 'refuse('):
            self.assertNotIn(word, src.split('"""')[-1], word)  # the code after the docstring


if __name__ == '__main__':
    unittest.main()
