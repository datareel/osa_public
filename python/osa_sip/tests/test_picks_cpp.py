# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Parity of the C++ hot picks command (osa_prod cpp/osa_sip_jobs, cpp/bin/osa_sip_picks) with osa_sip/picks.py main():
random add / remove (by ticker and by id) / list / expire sequences from manual users and feed lines appended the
Python way, over sessions and days; the printed text, the exit codes, requests.jsonl and active.json are compared byte
for byte (the request id's random part fixed on both sides).

  OSA_SIP_PICKS_BIN=<build>/osa_sip_picks python3 -m unittest tests.test_picks_cpp      # python/osa_sip

NOTICE: Rules based automation from public market data. It is not financial advice.
"""

import contextlib
import datetime
import io
import os
import random
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))

from osa_sip import picks as PK  # noqa: E402

BIN = os.environ.get('OSA_SIP_PICKS_BIN') or os.path.expanduser('~/git/osa_prod/cpp/bin/osa_sip_picks')
SCALE = int(os.environ.get('OSA_SIP_JOBS_N') or 1)


class FakeUuid:
    hex = 'abc123ffffffffffffffffffffffffff'


class PicksParity(unittest.TestCase):
    def setUp(self):
        if not os.path.exists(BIN):
            self.skipTest(f"no C++ build at {BIN}")
        self.tmp = tempfile.mkdtemp(prefix='picks_cpp_')
        self.rng = random.Random(1118)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_py(self, root, argv, now):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(PK, 'eastern_now', lambda: now), mock.patch.object(PK.uuid, 'uuid4', lambda: FakeUuid()), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                rc = PK.main(['--data-dir', root] + argv)
            except SystemExit as e:
                rc = e.code
        return rc, out.getvalue(), err.getvalue()

    def run_cpp(self, root, argv, now):
        p = subprocess.run([BIN, '--data-dir', root, '--now', now.isoformat()] + argv, capture_output=True, text=True,
                           env=dict(os.environ, TZ='America/New_York', OSA_PICKS_TEST_ID='abc123'))
        return p.returncode, p.stdout, p.stderr

    def test_sequences(self):
        rng = self.rng
        tickers = ['AAPL', 'TSLA', 'GME', 'BRK.B', 'NVDA', 'XYZ']
        n = 0
        for case in range(8 * SCALE):
            roots = {s: os.path.join(self.tmp, f"{case}_{s}") for s in ('py', 'cpp')}
            now = datetime.datetime(2026, 11, 13 + rng.randint(0, 6), rng.randint(3, 21), rng.randint(0, 59), rng.randint(0, 59))
            ids = []
            for step in range(rng.randint(10, 40)):
                now += datetime.timedelta(minutes=rng.choice([1, 7, 60, 300, 900]))
                kind = rng.random()
                if kind < 0.45:
                    argv = ['add', rng.choice(tickers + ['bad sym', 'msft'])]
                    if rng.random() < 0.5:
                        argv += ['--reason', rng.choice(['news  run', 'gap up', 'x' * 400])]
                    if rng.random() < 0.5:
                        argv += ['--expires', rng.choice(['day', 'pre', 'regular', 'post', (now + datetime.timedelta(hours=3)).isoformat(timespec='minutes'), '2020-01-01T10:00', 'soon'])]
                    if rng.random() < 0.3:
                        argv += ['--size-factor', rng.choice(['0.5', '1', '2', '5', '0.05'])]
                    if rng.random() < 0.3:
                        argv += ['--sessions', rng.choice(['pre,regular', 'post', 'night', 'regular pre'])]
                    if rng.random() < 0.3:
                        argv += ['--priority', rng.choice(['0', '3', '9', '12'])]
                    if rng.random() < 0.2:
                        argv += ['--side', rng.choice(['short', 'long', 'sideways'])]
                    argv += ['--user', rng.choice(['personal', 'ann', 'x!y'])]
                    if rng.random() < 0.3:
                        argv.append('--json')
                elif kind < 0.6:
                    argv = ['remove'] + ([rng.choice(tickers)] if rng.random() < 0.7 or not ids else ['--id', rng.choice(ids)])
                    argv += ['--user', 'personal'] + (['--expires', 'regular'] if rng.random() < 0.3 else [])
                    if rng.random() < 0.2:
                        argv.append('--json')
                elif kind < 0.72:
                    # a feed line, appended the Python way to both
                    t = rng.choice(tickers)
                    try:
                        req = PK.make_request(t, rng.choice(['add', 'add', 'remove']), source='finviz:gainers', now=now)
                    except PK.PickError:
                        continue
                    for root in roots.values():
                        Path(root, 'picks').mkdir(parents=True, exist_ok=True)
                        with open(Path(root, 'picks', 'requests.jsonl'), 'a') as h:
                            h.write(__import__('json').dumps(req) + '\n')
                    continue
                elif kind < 0.9:
                    argv = ['list'] + (['--all'] if rng.random() < 0.4 else []) + (['--json'] if rng.random() < 0.3 else [])
                else:
                    argv = ['expire']
                py = self.run_py(roots['py'], argv, now)
                cpp = self.run_cpp(roots['cpp'], argv, now)
                py = tuple(x.replace(roots['py'], 'ROOT') if isinstance(x, str) else x for x in py)
                cpp = tuple(x.replace(roots['cpp'], 'ROOT') if isinstance(x, str) else x for x in cpp)
                self.assertEqual(py, cpp, (case, step, argv, str(now)))
                for f in ('requests.jsonl', 'active.json'):
                    a, b = Path(roots['py'], 'picks', f), Path(roots['cpp'], 'picks', f)
                    self.assertEqual(a.read_text() if a.exists() else None, b.read_text() if b.exists() else None, (case, step, f))
                if py[0] == 0 and argv[0] == 'add':
                    ids = [__import__('json').loads(l)['id'] for l in Path(roots['py'], 'picks', 'requests.jsonl').read_text().splitlines()]
                n += 1
        print(f"picks: {n} commands")


if __name__ == '__main__':
    unittest.main()
