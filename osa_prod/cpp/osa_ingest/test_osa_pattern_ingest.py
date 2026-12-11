#!/usr/bin/env python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""cpp/bin/osa_pattern_ingest: the pattern JSONL (python osa_sip.patterns) into its DataReel OODB, once, again
(nothing doubled), the queries by ticker / pattern / tf / kind / day, a line appended later, and --rebuild.
    python3 cpp/osa_ingest/test_osa_pattern_ingest.py        (needs cpp/bin/osa_pattern_ingest built)"""

import datetime
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
BIN = REPO / 'cpp' / 'bin' / 'osa_pattern_ingest'
# The pattern job is the dev Python (osa_sip.patterns): the fixtures come from the dev checkout ($OSA_DEV_REPO,
# default ~/git/osa_public); osa_prod keeps only the C++ database
DEV_PYTHON = Path(os.environ.get('OSA_DEV_REPO', os.path.expanduser('~/git/osa_public'))) / 'python'
sys.path.insert(0, str(DEV_PYTHON / 'osa_sip'))

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

from osa_sip.patterns import collect, store  # noqa: E402


def synth(seed, start, n=1440):
    rng = np.random.default_rng(seed)
    idx = pd.date_range(start, periods=n, freq='1min', tz='America/New_York')
    r = rng.normal(0.0002, 0.004, n)
    c = 5 * np.exp(np.cumsum(r))
    o = np.r_[5, c[:-1]]
    h = np.maximum(o, c) * (1 + np.abs(rng.normal(0, 0.002, n)))
    l = np.minimum(o, c) * (1 - np.abs(rng.normal(0, 0.002, n)))
    v = rng.integers(1000, 50000, n).astype(float)
    return pd.DataFrame({'Open': o, 'High': h, 'Low': l, 'Close': c, 'Volume': v, 'Trades': 5.0, 'VWAP': c}, index=idx)


@unittest.skipUnless(BIN.exists(), 'cpp/bin/osa_pattern_ingest not built')
class PatternIngestTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.pat = Path(cls.tmp.name) / 'patterns'
        cls.var = Path(cls.tmp.name) / 'var'
        os.environ['OSA_PATTERNS_DIR'] = str(cls.pat)
        store.write_catalog()
        for k, day in enumerate((datetime.date(2026, 10, 20), datetime.date(2026, 10, 21))):
            minute = {t: synth(10 * k + j, f'{day - datetime.timedelta(days=1)} 20:00') for j, t in enumerate(('AAA', 'BBB'))}
            collect.collect_day(day, {'AAA': 'list', 'BBB': 'gainers'}, daily={}, minute=minute,
                                now=datetime.datetime(2026, 10, 25), with_baseline=False)

    @classmethod
    def tearDownClass(cls):
        os.environ.pop('OSA_PATTERNS_DIR', None)
        cls.tmp.cleanup()

    def run_bin(self, *args):
        return subprocess.run([str(BIN), '--patterns', str(self.pat), '--var', str(self.var), *args],
                              capture_output=True, text=True, timeout=300)

    def lines(self):
        n = 0
        for p in [self.pat / 'catalog.jsonl'] + sorted(self.pat.glob('*/????-??-??.jsonl')):
            n += sum(1 for _ in open(p))
        return n

    def query(self, *args):
        r = self.run_bin('--query', *args)
        self.assertEqual(r.returncode, 0, r.stderr)
        return [json.loads(x) for x in r.stdout.splitlines()]

    def test_1_once_again_query_rebuild(self):
        r = self.run_bin('--once')
        self.assertEqual(r.returncode, 0, r.stderr)
        total = self.lines()
        self.assertIn(f'{total} records added', r.stderr)
        r = self.run_bin('--once')
        self.assertIn('0 records added', r.stderr)
        aaa = self.query('--ticker', 'AAA')
        self.assertTrue(aaa and all(x['ticker'] == 'AAA' for x in aaa))
        det = self.query('--ticker', 'AAA', '--kind', 'detection', '--from', '2026-10-21', '--to', '2026-10-21')
        self.assertTrue(det and all(x['type'] == 'detection' and x['day'] == '2026-10-21' for x in det))
        want = sum(1 for p in self.pat.glob('detections/*.jsonl') for l in open(p)
                   if json.loads(l)['pattern'] == 'inside_bar' and json.loads(l)['tf'] == '5m')
        got = self.query('--pattern', 'inside_bar', '--tf', '5m', '--kind', 'detection')
        self.assertEqual(len(got), want)
        out = self.query('--kind', 'outcome', '--limit', '5')
        self.assertEqual(len(out), 5)
        self.assertIn('labels', out[0])
        cat = self.query('--kind', 'pattern')
        self.assertGreater(len(cat), 100)
        candles = self.query('--kind', 'candle', '--ticker', 'BBB')
        self.assertEqual(len(candles), 10)
        times = [x['time'] for x in self.query('--ticker', 'AAA', '--kind', 'candle')]
        self.assertEqual(times, sorted(times, key=lambda t: pd.Timestamp(t)))
        # a later line is picked up, then --rebuild makes the same database
        with open(self.pat / 'detections' / '2026-10-21.jsonl', 'a') as fh:
            fh.write(json.dumps({'type': 'detection', 'key': 'det:2026-10-21:ZZZ:1m:0930:hammer', 'day': '2026-10-21',
                                 'ticker': 'ZZZ', 'tf': '1m', 'time': '2026-10-21T09:30:00-04:00',
                                 'pattern': 'hammer', 'family': 'candle', 'source': 'osa'}) + '\n')
        r = self.run_bin('--once')
        self.assertIn('1 records added', r.stderr)
        self.assertEqual(len(self.query('--ticker', 'ZZZ')), 1)
        r = self.run_bin('--rebuild')
        self.assertIn(f'{total + 1} records added', r.stderr)
        st = self.run_bin('--stats')
        self.assertIn(f'{total + 1} records', st.stdout)

    def test_2_publish_to_db_and_read_fallback(self):
        """install 2026-11-02n: the finished database is published to <var>/../db/patterns (one folder swap);
        --query reads db/patterns, else var/osa_patterns."""
        db = Path(self.tmp.name) / 'db' / 'patterns'
        r = self.run_bin('--once')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue((db / 'patterns.gxd').is_file())                      # published by test 1 or now
        self.assertFalse((db / 'patterns.lock').exists())
        self.assertFalse([p for p in db.parent.glob('.*tmp*') if '.tmp-old-' not in p.name])   # no half-made copy
        n = len(self.query('--kind', 'pattern'))
        work = self.var / 'osa_patterns'
        hidden = Path(self.tmp.name) / 'work_hidden'
        work.rename(hidden)                                                   # the reader uses db/ alone
        try:
            self.assertEqual(len(self.query('--kind', 'pattern')), n)
        finally:
            hidden.rename(work)
        moved = Path(self.tmp.name) / 'db_hidden'
        db.rename(moved)                                                      # no db/ yet: the var fallback
        try:
            self.assertEqual(len(self.query('--kind', 'pattern')), n)
            r = self.run_bin('--publish')
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertTrue((db / 'patterns.gxd').is_file())
        finally:
            shutil.rmtree(db)
            moved.rename(db)
        r = self.run_bin('--once', '--no-publish')
        self.assertNotIn('published', r.stderr)


if __name__ == '__main__':
    unittest.main()
