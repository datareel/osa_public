# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Parity of the C++ fast gainers pass (osa_prod cpp/osa_sip_jobs, cpp/bin/osa_sip_fast_gainers) with
osa_sip/fast_gainers.py: canned Alpaca gainers scans (rows, failures, nothing), the last full run's input snapshots,
passes across the pre / regular / post sessions and days; state.json, wake.json and the log lines are compared (the
times and seconds masked).

  OSA_SIP_FAST_GAINERS_BIN=<build>/osa_sip_fast_gainers python3 -m unittest tests.test_fast_gainers_cpp   # python/osa_sip

NOTICE: Rules based automation from public market data. It is not financial advice.
"""

import datetime
import json
import logging
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))

import pandas as pd  # noqa: E402

from osa_sip import fast_gainers as FG  # noqa: E402
from osa_sip.config import Paths, Settings  # noqa: E402

BIN = os.environ.get('OSA_SIP_FAST_GAINERS_BIN') or os.path.expanduser('~/git/osa_prod/cpp/bin/osa_sip_fast_gainers')
SCALE = int(os.environ.get('OSA_SIP_JOBS_N') or 1)
MASK = re.compile(r'"(at|last_ok|seconds)": [^,\n]+')


def masked(path):
    try:
        return MASK.sub(r'"\1": X', Path(path).read_text())
    except OSError:
        return '<missing>'


class FastGainersParity(unittest.TestCase):
    def setUp(self):
        if not os.path.exists(BIN):
            self.skipTest(f"no C++ build at {BIN}")
        self.tmp = tempfile.mkdtemp(prefix='fast_gainers_cpp_')
        self.rng = random.Random(1118)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_passes(self):
        rng = self.rng
        syms = [f"T{i:03d}" for i in range(120)] + ['AAPL', 'TSLA', 'GME']
        n_wakes = 0
        for case in range(6 * SCALE):
            roots = {s: os.path.join(self.tmp, f"{case}_{s}") for s in ('py', 'cpp')}
            for root in roots.values():
                os.makedirs(root)
            # input snapshots of the last full runs (some unfinished, some broken)
            stamps = []
            for k in range(rng.randint(0, 25)):
                stamp = f"202611{rng.randint(10, 18):02d}_{rng.randint(0, 23):02d}{rng.randint(0, 59):02d}00"
                stamps.append(stamp)
                analyzed = rng.sample(syms, rng.randint(0, 60))
                ready, broken = rng.random() < 0.8, rng.random() < 0.1
                for root in roots.values():
                    d = Path(root) / 'screeners/sip/reports/archive/inputs' / stamp
                    d.mkdir(parents=True, exist_ok=True)
                    if ready:
                        (d / 'READY').write_text('')
                    (d / 'manifest.json').write_text('{bad' if broken else json.dumps({'symbols': [s.lower() if rng.random() < 0.1 else s for s in analyzed]}))
            day = datetime.datetime(2026, 11, 16) + datetime.timedelta(days=rng.randint(0, 3))
            t = day.replace(hour=4, minute=rng.randint(0, 50))
            for step in range(rng.randint(8, 25)):
                t += datetime.timedelta(minutes=rng.choice([5, 5, 5, 40, 200]))
                r = rng.random()
                if r < 0.1:
                    scan = {'error': 'HTTPError: HTTP Error 429'}
                elif r < 0.15:
                    scan = None
                else:
                    rows = []
                    for s in rng.sample(syms, rng.randint(0, 60)):
                        rows.append({'Ticker': s, 'Company': s + ' Inc', 'Price': round(rng.uniform(0.5, 40), 4),
                                     'Change': rng.choice([round(rng.uniform(-0.1, 1.5), 4), 0.1, 0.25]),
                                     'Volume': float(rng.randint(0, 10 ** 7)), 'Dollar_Volume': rng.randint(0, 10 ** 8),
                                     'Spread_Pct': None, 'Reference_Close': 1.0, 'Exchange': 'NASDAQ', 'Source': 'Alpaca SIP gainers'})
                    scan = {'rows': rows}
                top = rng.choice([None, 10, 40])
                min_move = rng.choice([0.10, 0.25])
                scan_file = os.path.join(self.tmp, 'scan.json')
                Path(scan_file).write_text(json.dumps(scan))

                def fake(settings, paths, now, phase, scan=scan):
                    if scan is None:
                        return None
                    f = pd.DataFrame(scan.get('rows') or [])
                    if scan.get('error'):
                        f = pd.DataFrame()
                        f.attrs['error'] = scan['error']
                    return f
                out_py = os.path.join(roots['py'], 'out')
                records = []
                h = logging.Handler()
                h.emit = lambda rec: records.append(f"{rec.levelname} {rec.getMessage()}")
                FG.log.addHandler(h)
                FG.log.setLevel(logging.INFO)
                try:
                    FG.run(Settings(), Paths(Path(roots['py'])), t, Path(out_py), top, min_move, scan=fake)
                    rc_py = 0
                except FG.ScanFailed:
                    rc_py = 1
                finally:
                    FG.log.removeHandler(h)
                env = dict(os.environ, TZ='America/New_York', OSA_DATA=roots['cpp'])
                argv = [BIN, '--data-dir', roots['cpp'], '--out', os.path.join(roots['cpp'], 'out'), '--min-move', str(min_move),
                        '--scan-file', scan_file, '--now-us', str(int(pd.Timestamp(t).tz_localize('America/New_York').timestamp() * 1e6))]
                if top is not None:
                    argv += ['--top', str(top)]
                p = subprocess.run(argv, capture_output=True, text=True, env=env)
                lines = [re.sub(r'^\S+ \S+ (\S+)\s+\[osa_sip.fast_gainers\] ', r'\1 ', x) for x in p.stdout.splitlines()]
                strip = lambda xs: [re.sub(r'\([0-9.]+ s\)|[0-9.]+ s\)', 'X s)', x) for x in xs]
                self.assertEqual(rc_py, p.returncode, (case, step, p.stderr))
                self.assertEqual(strip(records), strip(lines), (case, step))
                for f in ('state.json', 'wake.json'):
                    self.assertEqual(masked(os.path.join(out_py, f)), masked(os.path.join(roots['cpp'], 'out', f)), (case, step, f))
                if os.path.exists(os.path.join(out_py, 'wake.json')):
                    n_wakes += 1
                    for root in roots.values():
                        os.unlink(os.path.join(root, 'out', 'wake.json'))
        print(f"fast gainers: {6 * SCALE} cases, {n_wakes} wakes")


if __name__ == '__main__':
    unittest.main()
