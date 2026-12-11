# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The C++ market regime (cpp/bin/osa_market_regime) against market_regime.py, which stays the reference:
python3 -m unittest tests.test_market_regime_cpp (from python/osa_sip). Skipped when the binary is not built
(cmake --build cpp/build --target osa_market_regime).

  compute     every cut-off of a daily bar series (synthetic: a bull run, a 12 % correction, a 30 % bear and the
              recovery; real: $OSA_REGIME_BARS, feed lines, e.g. SPY / QQQ / IWM 5 years) field for field, with the
              default and an edited config (thresholds, window, override, symbol)
  for-run     the intraday move from the 1 minute bar cache (fresh / stale / new high / state change / no file)
  switch      engine python|cpp, the gate writes the C++ record on a match and the Python one on an error
"""

import datetime
import json
import math
import os
import random
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from osa_sip import market_regime as mr  # noqa: E402

BIN = mr.cpp_binary()
built = unittest.skipUnless(os.access(BIN, os.X_OK), f"{BIN} not built")
GEN = '2026-11-06T20:25:00-05:00'


def synthetic(seed=1, n=900):
    rng = random.Random(seed)
    day = datetime.date(2023, 1, 2)
    px, out = 400.0, []
    for i in range(n):
        drift = 0.0007 if i < 300 else -0.0012 if i < 360 else 0.0009 if i < 450 else -0.0028 if i < 560 else 0.001
        px = round(px * (1 + drift + rng.gauss(0, 0.009)), 2)
        while day.weekday() >= 5:
            day += datetime.timedelta(days=1)
        out.append({'k': 'd', 's': 'SPY', 'd': day.isoformat(), 'c': px, 'o': px, 'h': px, 'l': px, 'v': 1.0})
        day += datetime.timedelta(days=1)
    return out


def lines(bars):
    return '\n'.join(json.dumps(b) for b in bars) + '\n'


class Scratch(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def cpp_compute(self, bars, cfg):
        bf, cf = self.root / 'b.jsonl', self.root / 'c.json'
        bf.write_text(lines(bars))
        cf.write_text(json.dumps(cfg))
        return mr._run_cpp(['compute', '--bars', str(bf), '--config', str(cf), '--generated', GEN])

    def check_series(self, bars, cfg_doc, step=1, start=60):
        cfg = mr.load_config(cfg_doc)
        n = 0
        bf, cf = self.root / 'b.jsonl', self.root / 'c.json'
        cf.write_text(json.dumps(cfg_doc))
        for cut in range(start, len(bars) + 1, step):
            part = bars[:cut]
            py = mr.compute(part, cfg, datetime.datetime.fromisoformat(GEN))
            bf.write_text(lines(part))
            cpp = mr._run_cpp(['compute', '--bars', str(bf), '--config', str(cf), '--generated', GEN])
            self.assertEqual(mr.diff(py, cpp), [], f"cut {cut}: {py} vs {cpp}")
            n += 1
        return n


@built
class ComputeTests(Scratch):
    def test_synthetic_every_cutoff(self):
        bars = synthetic()
        states = set()
        for cut in range(60, len(bars) + 1, 7):
            states.add(mr.compute(bars[:cut])['computed_state'])
        self.assertEqual(states, {'bull', 'correction', 'bear'})
        self.assertGreater(self.check_series(bars, {}, step=3), 250)

    def test_edited_config(self):
        bars = synthetic(2, 700)
        for doc in ({'correction_drawdown_pct': 5, 'bear_drawdown_pct': 12.5, 'high_sessions': 120},
                    {'override': 'bear'}, {'high_sessions': 20}, {'symbol': ' spy '}):
            self.check_series(bars, doc, step=37)

    def test_unsorted_duplicates_and_bad_rows(self):
        bars = synthetic(3, 300)
        mixed = bars[150:] + [{'k': 'd', 's': 'SPY', 'd': bars[10]['d'], 'c': 0}, {'k': 'd', 's': 'QQQ', 'd': '2024-01-02', 'c': 1}] + bars[:150]
        mixed.append({'k': 'd', 's': 'SPY', 'd': bars[20]['d'], 'c': bars[20]['c'] * 2})
        py = mr.compute([b for b in mixed if b['s'] == 'SPY'], mr.load_config({}), datetime.datetime.fromisoformat(GEN))
        self.assertEqual(mr.diff(py, self.cpp_compute(mixed, {})), [])

    def test_bad_config_refused(self):
        for doc in ({'high_sessions': 504.0}, {'bear_drawdown_pct': True}, {'correction_drawdown_pct': 30},
                    {'override': 'up'}, {'sip_mode': 'use'}):
            with self.assertRaises(ValueError):
                mr.load_config(doc)
            with self.assertRaises(RuntimeError):
                self.cpp_compute(synthetic(4, 100), doc)

    @unittest.skipUnless(os.environ.get('OSA_REGIME_BARS'), 'OSA_REGIME_BARS (real daily bars, feed lines) not set')
    def test_real_bars_every_cutoff(self):
        text = Path(os.environ['OSA_REGIME_BARS']).read_text()
        rows = [r for r in (json.loads(x) for x in text.splitlines() if x.strip()) if r.get('k') == 'd' and r.get('s')]
        total = 0
        for sym in sorted({r['s'] for r in rows}):
            bars = [r for r in rows if r['s'] == sym and r.get('k') == 'd']
            total += self.check_series(bars, {'symbol': sym}, step=1, start=200)
        print(f"\nreal bars: {total} cut-offs equal")


@built
class ForRunTests(Scratch):
    def setUp(self):
        super().setUp()
        self.data = self.root / 'data'
        (self.data / 'var' / 'market_regime').mkdir(parents=True)
        rec = mr.compute(synthetic(5, 600), mr.load_config({}), datetime.datetime.fromisoformat(GEN))
        mr.write(rec, self.data)
        self.rec = rec

    def cache(self, day, rows):
        d = self.data / 'var' / 'osa_sip' / 'cache' / 'bars1m' / day
        d.mkdir(parents=True, exist_ok=True)
        (d / 'SPY.json').write_text(json.dumps(rows))

    def both(self, now):
        py, _ = mr._for_run_python(self.data, now)
        nn = now if now.tzinfo else now.astimezone()
        cpp = mr._run_cpp(['for-run', '--data', str(self.data), '--now', nn.isoformat(timespec='seconds')])
        return py, cpp

    def test_no_cache_and_no_file(self):
        now = datetime.datetime(2026, 11, 6, 10, 0)
        py, cpp = self.both(now)
        self.assertEqual(mr.diff(py, cpp), [])
        (self.data / 'var' / 'market_regime' / 'regime.json').unlink()
        py, cpp = self.both(now)
        self.assertIsNone(py)
        self.assertIsNone(cpp)

    def test_live_prices(self):
        os.environ.setdefault('TZ', 'America/New_York')
        hi = self.rec['high_close']
        for i, (mult, age_min, t_kind) in enumerate([(0.99, 1, 'z'), (0.85, 3, 'ms'), (0.7, 10, 'off'), (1.05, 2, 's'),
                                                      (0.95, 16, 'z'), (0.79, 14, 'ms')]):
            now = datetime.datetime(2026, 11, 2 + i % 5, 9 + i, 31)
            ts = now.astimezone() - datetime.timedelta(minutes=age_min)
            t = {'z': ts.astimezone(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
                 'ms': int(ts.timestamp() * 1000), 's': int(ts.timestamp()),
                 'off': ts.isoformat()}[t_kind]
            self.cache(now.strftime('%Y-%m-%d'), [{'t': t, 'c': round(hi * mult, 2)}])
            py, cpp = self.both(now)
            self.assertEqual(mr.diff(py, cpp), [], (mult, age_min, t_kind, py, cpp))
        cfg = self.data / 'var' / 'market_regime' / 'config.json'
        cfg.write_text(json.dumps({'override': 'correction', 'bear_drawdown_pct': 15}))
        py, cpp = self.both(now)
        self.assertEqual(mr.diff(py, cpp), [])
        self.assertEqual(py['state'], 'correction')


@built
class SwitchTests(Scratch):
    def test_engine_and_gate(self):
        data = self.root / 'data'
        self.assertEqual(mr.engine(data, env={})[0], 'python')
        sw = data / 'var' / 'osa_sip_run_cpp' / 'regime.public'
        sw.parent.mkdir(parents=True)
        sw.write_text('cpp\n')
        self.assertEqual(mr.engine(data, env={})[0], 'python')      # 11/23/2026: the switch file is not read
        self.assertEqual(mr.engine(data, env={'OSA_REGIME_ENGINE': 'cpp'})[0], 'cpp')   # the parity hook
        self.assertEqual(mr.engine(data, env={'OSA_REGIME_ENGINE': 'python'})[0], 'python')
        rec = mr.compute(synthetic(6, 400), mr.load_config({}), datetime.datetime.fromisoformat(GEN))
        mr.write(rec, data)
        with mock.patch.dict(os.environ, {'OSA_REGIME_ENGINE': 'cpp'}):
            got = mr.for_run(data, datetime.datetime(2026, 11, 6, 10, 0))
            self.assertEqual(mr.diff(got, mr.read(data)), [])
            line = json.loads((data / 'var' / 'market_regime' / 'parity.jsonl').read_text().splitlines()[-1])
            self.assertEqual((line['published'], line['match']), ('cpp', True))
            with mock.patch.object(mr, 'cpp_binary', return_value=self.root / 'missing'):
                got = mr.for_run(data, datetime.datetime(2026, 11, 6, 10, 0))
            self.assertEqual(mr.diff(got, mr.read(data)), [])
            line = json.loads((data / 'var' / 'market_regime' / 'parity.jsonl').read_text().splitlines()[-1])
            self.assertEqual(line['published'], 'python')
            self.assertIn('not built', line['error'])

    def test_refresh_gate(self):
        data = self.root / 'data'
        bf = self.root / 'bars.jsonl'
        bf.write_text(lines(synthetic(7, 500)))
        last = datetime.date.fromisoformat(synthetic(7, 500)[-1]['d'])
        with mock.patch.dict(os.environ, {'OSA_REGIME_ENGINE': 'cpp'}):
            rec = mr.refresh(data, bf, now=datetime.datetime.combine(last, datetime.time(20, 25)).astimezone())
        line = json.loads((data / 'var' / 'market_regime' / 'parity.jsonl').read_text().splitlines()[-1])
        self.assertEqual((line['what'], line['published']), ('refresh', 'cpp'))
        self.assertEqual(mr.diff(rec, mr.read(data)), [])


if __name__ == '__main__':
    unittest.main()
