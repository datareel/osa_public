# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Parity of the C++ trader's setup analogs shadow (osa_prod cpp/osa_analogs/analogs.h history / analogs_for /
shadow_fields and cpp/osa_trader/trader_enter.inc analogs_shadow_at; cpp/bin/osa_trader_rules) with the Python
(osa_sip/analogs/__init__.py and broker/trader.py _analogs_shadow), which stays the development version and the
reference: python3 -m unittest tests.test_trader_analogs_cpp (from python/osa_sip).

A scratch pattern database of synthetic 1 minute candles and its analog corpus (built by the Python corpus.build_day,
read by both sides): the shadow fields at many bars (no vector yet, pre-market, regular, after hours), with and without
the same ticker in the corpus, several prior closes and row samples (max_rows: none, the Floyd draw, the tail
shuffle, more than the corpus), the 60 day fallback when the 20 day window has no corpus day, no corpus at all; the
sampled index itself (default_rng(11)); and the trader hook on a scratch bar cache (OSA_ANALOGS_SHADOW on and off,
the list row's Prev_Close as None, '', text, numbers); and the trader hook on the node's real bar cache and analog
corpus, read only (OSA_ANALOGS_REAL_DATA, default ~/osa_data; skipped without them). Every answer is compared exactly.
"""

from __future__ import annotations

import datetime
import math
import os
import random
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE.parent.parent))

from osa_sip import analogs, bar_cache  # noqa: E402
from osa_sip.analogs import corpus  # noqa: E402
from osa_sip.patterns import bars as pbars  # noqa: E402
from tests.test_analogs import synth  # noqa: E402
from tests.test_trader_plan_rules_cpp import BIN, _nan_none, run_cpp  # noqa: E402

CORPUS_DAYS = [datetime.date(2026, 10, 1) + datetime.timedelta(days=j) for j in range(9)]
CORPUS_DAYS = [d for d in CORPUS_DAYS if d.weekday() < 5]          # 7 days
TICKERS = 9                                                          # about 12,000 corpus rows
QUERY_DAYS = [datetime.date(2026, 10, 12),     # every corpus day in the 20 day window
              datetime.date(2026, 10, 6),      # some corpus days before it, some after (before_day filter)
              datetime.date(2026, 11, 20),     # none in the 20 days, some in the 60: the analogs_for fallback
              datetime.date(2026, 12, 31)]     # none at all
ENV_KEYS = ('OSA_PATTERNS_DIR', 'OSA_ANALOGS_DIR', 'OSA_ANALOGS_SHADOW')


def rows_of(df) -> list:
    return [[ts.strftime('%Y-%m-%dT%H:%M:%S'), float(r.Open), float(r.High), float(r.Low), float(r.Close), float(r.Volume)]
            for ts, r in zip(df.index, df.itertuples())]


def alpaca_rows(df) -> list:
    """The frame as the bar cache's Alpaca dicts (UTC times)."""
    idx = df.index.tz_localize('America/New_York') if df.index.tz is None else df.index
    return [{'t': ts.tz_convert('UTC').strftime('%Y-%m-%dT%H:%M:%SZ'), 'o': float(r.Open), 'h': float(r.High),
             'l': float(r.Low), 'c': float(r.Close), 'v': int(r.Volume), 'vw': float(r.Close)}
            for ts, r in zip(idx, df.itertuples())]


class AnalogsShadowParity(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        if not os.access(BIN, os.X_OK):
            raise AssertionError(f"{BIN} is not built: cmake --build cpp/build --target osa_trader_rules")
        cls.tmp = tempfile.TemporaryDirectory()
        cls.old = {k: os.environ.get(k) for k in ENV_KEYS}
        os.environ['OSA_PATTERNS_DIR'] = os.path.join(cls.tmp.name, 'patterns')
        os.environ['OSA_ANALOGS_DIR'] = os.path.join(cls.tmp.name, 'analogs')
        os.environ.pop('OSA_ANALOGS_SHADOW', None)
        seed = 0
        for d in CORPUS_DAYS:
            for t in range(TICKERS):
                seed += 1
                motif = ('up', 'down', '')[t % 3]
                pbars.write_cached(d, f'T{t}', synth(d, seed, motif, at=300 + 11 * t, p0=2.0 + t))
            corpus.build_day(d.isoformat(), now=datetime.datetime(2026, 11, 1, 21, 0))
        analogs._CACHE.clear()
        cls.n_rows = len(analogs.history(CORPUS_DAYS[0].isoformat(), CORPUS_DAYS[-1].isoformat()))

    @classmethod
    def tearDownClass(cls):
        for k, v in cls.old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        cls.tmp.cleanup()

    def compare(self, cases: list) -> int:
        """cases: (label, python callable, (fn, args)); every C++ answer equals the Python's."""
        got = run_cpp([c[2] for c in cases])
        self.assertEqual(len(got), len(cases))
        for (label, py, _), g in zip(cases, got):
            want = _nan_none(py())
            self.assertTrue(g.get('ok'), f"{label}: {g}")
            self.assertEqual(g['result'], want, label)
        return len(cases)

    def test_corpus_size(self):
        # the tail shuffle draw of numpy's choice needs a population over 10,000
        self.assertGreater(self.n_rows, 10000)

    def test_history_sample(self):
        first, last = CORPUS_DAYS[0].isoformat(), CORPUS_DAYS[-1].isoformat()
        cases = []
        for max_rows in (0, 50, 200, 241, 3000, self.n_rows - 1, self.n_rows, self.n_rows + 5):
            def py(m=max_rows):
                h = analogs.history(first, last, max_rows=m)
                return {'n': len(h), 'day': [str(x) for x in h.day], 'ticker': [str(x) for x in h.ticker],
                        'minute': [int(x) for x in h.h['minute']]}
            cases.append((f"history max_rows={max_rows}", py, ('analogs.history', {'first': first, 'last': last, 'max_rows': max_rows})))
        self.assertEqual(self.compare(cases), 8)

    def test_shadow_fields(self):
        r = random.Random(5)
        cases = []
        for day in QUERY_DAYS:
            for j in range(6):
                motif = r.choice(['up', 'down', ''])
                ticker = r.choice(['T3', 'T0', 'ZZZ', ''])
                df = synth(day, 900 + j, motif, at=r.randint(200, 800), p0=r.uniform(1, 30))
                df.index = df.index.tz_localize(None)
                for cut in (5, 12, 150, 330, 600, 900, 960):
                    part = df.iloc[:cut]
                    pc = r.choice([None, 0.0, float('nan'), float(part['Close'].iloc[0]) * r.uniform(0.7, 1.3)])
                    max_rows = r.choice([300000, 500, 3000, 0])
                    k = r.choice([50, 50, 10])
                    args = {'bars': rows_of(part), 'day': day.isoformat(), 'ticker': ticker, 'prev_close': pc, 'k': k,
                            'max_rows': max_rows}
                    cases.append((f"shadow {day} {ticker} cut {cut} pc {pc} rows {max_rows} k {k}",
                                  lambda part=part, day=day, ticker=ticker, pc=pc, k=k, m=max_rows:
                                  analogs.shadow_fields(part, day, ticker, pc, k=k, max_rows=m),
                                  ('analogs.shadow_fields', args)))
        cases.append(("shadow empty frame", lambda: analogs.shadow_fields(synth(QUERY_DAYS[0], 1).iloc[:0], QUERY_DAYS[0], 'T1'),
                      ('analogs.shadow_fields', {'bars': [], 'day': QUERY_DAYS[0].isoformat(), 'ticker': 'T1', 'prev_close': None})))
        n = self.compare(cases)
        answered = sum(1 for c in cases if c[1]()['analog_n'] is not None)
        self.assertGreater(answered, n // 3)            # most cases have an answer, and some have none
        self.assertLess(answered, n)
        for day, want in ((QUERY_DAYS[2], True), (QUERY_DAYS[3], False)):   # the 60 day fallback answers; no corpus does not
            got = [c[1]()['analog_n'] is not None for c in cases if c[0].startswith(f"shadow {day} ")]
            self.assertEqual(any(got), want, day)

    def test_analogs_for(self):
        r = random.Random(9)
        cases = []
        for day in QUERY_DAYS[:3]:
            df = synth(day, 77, 'up', at=420, p0=4.0)
            df.index = df.index.tz_localize(None)
            for i in (3, 9, 10, 100, 330, 421, 700, 959):
                ticker, pc, k = r.choice(['T4', 'QQQ']), r.choice([None, 3.9]), r.choice([50, 7])
                analogs._CACHE.clear()
                cases.append((f"analogs_for {day} bar {i} {ticker}",
                              lambda df=df, i=i, day=day, ticker=ticker, pc=pc, k=k: analogs.analogs_for(df, i, day, ticker, pc, k=k),
                              ('analogs.analogs_for', {'bars': rows_of(df), 'i': i, 'day': day.isoformat(), 'ticker': ticker,
                                                       'prev_close': pc, 'k': k})))
        self.compare(cases)

    def test_trader_hook(self):
        from osa_sip.broker.trader import Trader
        root = Path(self.tmp.name) / 'data'
        r = random.Random(21)
        day = QUERY_DAYS[0]
        frames = {}
        for t, sym in enumerate(('T2', 'ABC', 'XY')):
            df = synth(day, 400 + t, ('up', 'down', '')[t], at=350 + 40 * t, p0=3.0 + 2 * t)
            bar_cache.put(root, day.isoformat(), sym, alpaca_rows(df))
            frames[sym] = df
        cases = []
        for on in ('on', 'off', 'yes', ''):
            for sym in ('T2', 'ABC', 'XY', 'NONE'):
                for hm in ((4, 3), (4, 30), (9, 31), (10, 41), (15, 59), (19, 30), (20, 30)):
                    now = datetime.datetime(day.year, day.month, day.day, hm[0], hm[1], r.choice([0, 30]))
                    row = r.choice([{}, {'Prev_Close': None}, {'Prev_Close': ''}, {'Prev_Close': 'abc'}, {'Prev_Close': '5.0'},
                                    {'Prev_Close': 3.1}, {'Prev_Close': 0}, {'Prev_Close': math.nan}, {'Prev_Close': True}])

                    def py(sym=sym, now=now, row=row, on=on):
                        fake = mock.MagicMock(name='trader')
                        fake._cache_dir.return_value = root
                        fake.now = now
                        with mock.patch.dict(os.environ, {'OSA_ANALOGS_SHADOW': on}):
                            return Trader._analogs_shadow(fake, sym, row)
                    cases.append((f"trader {on} {sym} {now} {row}", py,
                                  ('trader.analogs_shadow', {'data_dir': str(root), 'ticker': sym, 'row': row,
                                                             'now': now.isoformat()})))
            os.environ['OSA_ANALOGS_SHADOW'] = on
            try:
                self.compare(cases)
            finally:
                os.environ.pop('OSA_ANALOGS_SHADOW', None)
            cases = []


REAL = Path(os.environ.get('OSA_ANALOGS_REAL_DATA', Path.home() / 'osa_data'))
REAL_TICKERS = int(os.environ.get('OSA_ANALOGS_REAL_TICKERS', '12'))


class RealDaysParity(unittest.TestCase):
    """The trader hook on the node's real data, read only: every day before today in the real bar cache with analog
    corpus days in the 60 days before it, REAL_TICKERS cached tickers a day (an even pick), entries at 4:30 to 19:30."""

    def test_real_days(self):
        if not os.access(BIN, os.X_OK):
            raise AssertionError(f"{BIN} is not built: cmake --build cpp/build --target osa_trader_rules")
        from osa_sip.broker.trader import Trader
        cache = bar_cache.root(REAL)
        corpus_dir = REAL / 'var' / 'osa_analogs'
        if not cache.is_dir() or not (corpus_dir / 'corpus').is_dir():
            self.skipTest(f"no real bar cache or analog corpus under {REAL}")
        old = {k: os.environ.get(k) for k in ENV_KEYS}
        os.environ['OSA_ANALOGS_DIR'] = str(corpus_dir)
        os.environ['OSA_ANALOGS_SHADOW'] = 'on'
        analogs._CACHE.clear()
        cases = []
        today = datetime.datetime.now(ZoneInfo('America/New_York')).date()
        try:
            for folder in sorted(p for p in cache.iterdir() if p.is_dir() and len(p.name) == 10):
                day = datetime.date.fromisoformat(folder.name)
                if day >= today:            # never today: its bar cache is still being written between the two sides
                    continue
                if not corpus.corpus_days((day - datetime.timedelta(days=60)).isoformat(), (day - datetime.timedelta(days=1)).isoformat()):
                    continue
                syms = sorted(p.stem for p in folder.glob('*.json'))
                pick = syms[::max(1, len(syms) // REAL_TICKERS)][:REAL_TICKERS]
                for sym in pick:
                    for hm in ((4, 30), (8, 0), (9, 45), (11, 0), (14, 30), (16, 15), (19, 30)):
                        now = datetime.datetime(day.year, day.month, day.day, *hm)
                        row = {'Prev_Close': None}

                        def py(sym=sym, now=now, row=row):
                            fake = mock.MagicMock(name='trader')
                            fake._cache_dir.return_value = REAL
                            fake.now = now
                            return Trader._analogs_shadow(fake, sym, row)
                        cases.append((f"real {sym} {now}", py, ('trader.analogs_shadow', {'data_dir': str(REAL), 'ticker': sym,
                                                                                        'row': row, 'now': now.isoformat()})))
            if not cases:
                self.skipTest('no real cached day has analog corpus days before it')
            got = run_cpp([c[2] for c in cases])
            answered = 0
            for (label, py, _), g in zip(cases, got):
                want = _nan_none(py())
                self.assertTrue(g.get('ok'), f"{label}: {g}")
                self.assertEqual(g['result'], want, label)
                answered += want.get('analog_n') is not None
            print(f"\nanalogs shadow on real data: {len(cases)} entries, {answered} answered, all equal", file=sys.stderr)
        finally:
            for k, v in old.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
            analogs._CACHE.clear()


if __name__ == '__main__':
    unittest.main()
