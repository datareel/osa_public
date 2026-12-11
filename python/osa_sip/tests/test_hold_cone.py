# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The TAM / FAM class forecast cones in DEV (python/osa_forecast_classes/hold_cone.py, automate/osa_class_cone.sh tam|fam,
12/04/2026), the twin of osa_prod's hold_cone.py:
  parity   osa_prod's module (the copy in osa_prod/ of this checkout) and DEV's on the same scratch fixtures (a main
           root with the class's daily bars, its top 10 and a Level 2 read): the model, the cone document, its page
           and the charts are byte-equal (the run's stamp aside: the time each one ran)
  DEV root DEV's writes only under $OSA_DEV_DATA (the model, the cone, the page, the charts); a snapshot of the main
           root is the same after; an --out outside $OSA_DEV_DATA is refused before any work
  wrapper  osa_class_cone.sh tam|fam reads the main root ($OSAdata) and writes DEV's root; view-tam names DEV's page
Offline: no keys (no option chains), no Level 2 book read (osa_public has no osa_trader book-read).
python3 -m unittest tests.test_hold_cone (from python/osa_sip)
"""

import csv
import datetime
import hashlib
import json
import math
import os
import random
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
DEV_CONE = REPO / 'python' / 'osa_forecast_classes' / 'hold_cone.py'
PROD_CONE = REPO / 'osa_prod' / 'python' / 'osa_forecast_classes' / 'hold_cone.py'


def make_main(root: Path, cls: str, n_syms: int = 30, n_days: int = 420, seed: int = 7) -> None:
    """A main root with var/osa_hold/<cls>/bars_latest.json (daily bars), the class's top 10 and a Level 2 read."""
    rng = random.Random(seed)
    day = datetime.date(2025, 3, 3)
    days = []
    while len(days) < n_days:
        if day.weekday() < 5:
            days.append(day.isoformat())
        day += datetime.timedelta(days=1)
    bars, last = {}, {}
    for k in range(n_syms):
        sym = f'S{k:02d}'
        vol = 0.01 + 0.03 * (k % 7) / 6
        drift = (k % 5 - 2) * 0.0006
        c = 20.0 + k
        rows = []
        for d in days:
            o = c
            c = max(0.5, c * math.exp(drift + vol * rng.gauss(0, 1)))
            h = max(o, c) * (1 + abs(rng.gauss(0, vol / 2)))
            lo = min(o, c) * (1 - abs(rng.gauss(0, vol / 2)))
            rows.append([d, round(o, 4), round(h, 4), round(lo, 4), round(c, 4), rng.randint(10000, 900000)])
        bars[sym] = rows
        last[sym] = rows[-1][4]
    var = root / 'var' / 'osa_hold' / cls
    var.mkdir(parents=True)
    (var / 'bars_latest.json').write_text(json.dumps({'1d': bars}))
    reports = root / 'var' / 'internal' / 'screeners' / cls / 'reports'
    reports.mkdir(parents=True)
    cols = ['Ticker', 'Price', 'Status', 'Held', 'Stop', 'Sell_1', 'Sell_2', 'Sell_3', 'Entry_Low', 'Entry_High',
            'Average_Cost']
    with open(reports / f'{cls}_top10.csv', 'w', newline='') as f:
        w = csv.writer(f)
        w.writerow(cols)
        for k in range(10):
            sym, px = f'S{k:02d}', last[f'S{k:02d}']
            held = k in (1, 2)
            stop = px * (0.985 if k == 1 else 0.9)                     # S01 near its stop: a sale day
            w.writerow([sym, px, 'HOLD' if held else 'WATCH', 100 if held else '', round(stop, 4), round(px * 1.08, 4),
                        round(px * 1.15, 4), round(px * 1.25, 4), round(px * 0.97, 4), round(px * 1.01, 4),
                        round(px * 1.05, 4) if held else ''])
    l2 = root / 'proc' / 'osa_forecast' / datetime.date.today().isoformat()
    l2.mkdir(parents=True)
    (l2 / 'level2.jsonl').write_text(json.dumps({'ticker': 'S01', 'time': '10:00', 'full_book': 'sellers lead',
                                                 'imbalance': -0.3}) + '\n')


def tree(root: Path) -> dict:
    """{relative path: bytes} of every file."""
    return {str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob('*')) if p.is_file()}


def snapshot(root: Path) -> dict:
    return {str(p.relative_to(root)): (p.is_dir(), p.stat().st_mtime_ns, None if p.is_dir() else
                                       hashlib.sha256(p.read_bytes()).hexdigest()) for p in sorted(root.rglob('*'))}


class HoldConeTests(unittest.TestCase):

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.env = {k: v for k, v in os.environ.items()
                    if not k.startswith(('OSA', 'APCA', 'PYTHON', 'WEBULL'))}
        self.env.update(HOME=str(self.tmp), TZ='America/New_York', MPLBACKEND='Agg',
                        MPLCONFIGDIR=str(self.tmp / 'mpl'))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_cone(self, script, *args, env=None):
        r = subprocess.run(['python3', '-I', str(script), *args], env=env or self.env, capture_output=True, text=True,
                           timeout=600)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r

    @unittest.skipUnless(PROD_CONE.exists(), "no osa_prod copy of hold_cone.py in this checkout")
    def test_parity_with_osa_prod(self):
        """osa_prod's module writes into its --data root, DEV's into --out: the same files, byte for byte (the stamp
        of the run aside: <class>_forecast_<stamp>.json's name and the 'stamp' of the cone and its page)."""
        for cls in ('tam', 'fam'):
            with self.subTest(cls=cls):
                prod, main, dev = self.tmp / cls / 'prod', self.tmp / cls / 'main', self.tmp / cls / 'dev'
                make_main(prod, cls)
                shutil.copytree(prod, main)
                before = tree(main)
                rp = self.run_cone(PROD_CONE, '--class', cls, '--data', str(prod))
                rd = self.run_cone(DEV_CONE, '--class', cls, '--data', str(main), '--out', str(dev),
                                   env=dict(self.env, OSA_DEV_DATA=str(dev)))
                self.assertEqual(json.loads(rp.stdout), json.loads(rd.stdout))
                made = {k: v for k, v in tree(prod).items() if k not in before}      # what osa_prod's wrote
                got = tree(dev)
                stamp = json.loads(got[f'var/internal/screeners/{cls}/reports/forecast/{cls}_forecast_latest.json'])['stamp']
                pstamp = json.loads(made[f'var/internal/screeners/{cls}/reports/forecast/{cls}_forecast_latest.json'])['stamp']

                def norm(files, st):
                    out = {}
                    for k, v in files.items():
                        k = k.replace(st, 'STAMP')
                        out[k] = v.replace(st.encode(), b'STAMP')
                    return out
                p, d = norm(made, pstamp), norm(got, stamp)
                self.assertEqual(sorted(p), sorted(d))
                for k in p:
                    self.assertEqual(p[k], d[k], k)
                model = json.loads(d[f'var/osa_forecast/{cls}_model.json'])
                self.assertGreater(model['samples'], 5000)
                self.assertTrue(model['calibration'], 'the calibration was fitted')
                doc = json.loads(d[f'var/internal/screeners/{cls}/reports/forecast/{cls}_forecast_latest.json'])
                self.assertEqual(len(doc['picks']), 10)
                s01 = [x for x in doc['picks'] if x['ticker'] == 'S01'][0]
                self.assertEqual((s01['sale_day'], s01['level2_sell_day']['full_book']), ('loss', 'sellers lead'))
                self.assertEqual(tree(main), before)                  # DEV only read the main root

    def test_devs_root_only(self):
        main, dev = self.tmp / 'main', self.tmp / 'dev'
        make_main(main, 'tam', n_syms=12, n_days=300)
        before = snapshot(main)
        env = dict(self.env, OSA_DEV_DATA=str(dev), OSAdata=str(main))
        self.run_cone(DEV_CONE, '--class', 'tam', '--data', str(main), env=env)       # --out: $OSA_DEV_DATA
        self.assertTrue((dev / 'var/osa_forecast/tam_model.json').is_file())
        self.assertTrue((dev / 'var/internal/screeners/tam/reports/forecast/tam_forecast_latest.json').is_file())
        self.assertTrue((dev / 'var/internal/screeners/tam/reports/forecast/tam_cone.html').is_file())
        self.assertEqual(snapshot(main), before)
        r = subprocess.run(['python3', '-I', str(DEV_CONE), '--class', 'tam', '--data', str(main), '--out', str(main)],
                           env=env, capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 1)
        self.assertIn('ERROR - ', r.stderr)
        self.assertIn('a DEV twin writes only under', r.stderr)
        self.assertEqual(snapshot(main), before)                      # refused before any work

    def test_wrapper(self):
        """osa_class_cone.sh tam: the main root ($OSAdata) read, DEV's root written; view-tam names DEV's page."""
        main, dev = self.tmp / 'main', self.tmp / 'dev'
        env = dict(self.env, OSAdata=str(main), OSA_DEV_DATA=str(dev), OSA_CONE_NO_KEYS='1')
        subprocess.run(['bash', '-c', 'source "$1" > /dev/null', '-', str(REPO / 'bash/env/set_vars.sh')], env=env,
                       check=True)              # the main root's folders, as on a node
        make_main(main, 'fam', n_syms=12, n_days=300)
        before = snapshot(main)
        sh = str(REPO / 'automate' / 'osa_class_cone.sh')
        r = subprocess.run([sh, 'view-fam'], env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 1)
        self.assertIn(f'no {dev}/var/internal/screeners/fam/reports/forecast/fam_cone.html yet', r.stdout)
        r = subprocess.run([sh, 'fam'], env=env, capture_output=True, text=True, timeout=600)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(json.loads(r.stdout)['class'], 'fam')
        self.assertTrue((dev / 'var/internal/screeners/fam/reports/forecast/fam_cone.html').is_file())
        self.assertTrue((dev / 'var/osa_forecast/fam_model.json').is_file())
        self.assertEqual(snapshot(main), before)
        r = subprocess.run([sh, 'nope'], env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual((r.returncode, r.stdout.strip()), (64, 'usage: osa_class_cone.sh tam|fam|sip-fit|view-tam|view-fam'))

    def test_hold_agent_reads_devs_cone(self):
        """A hold core's agent (cores/hold_agent.py blank_context) reads DEV's class cone, else the main root's."""
        import sys
        from types import SimpleNamespace
        sys.path.insert(0, str(HERE.parent))
        from osa_sip.cores import hold_agent
        main, dev = self.tmp / 'main', self.tmp / 'dev'
        rel = Path('var/internal/screeners/tam/reports/forecast/tam_forecast_latest.json')
        for root, tag in ((main, 'main'), (dev, 'dev')):
            (root / rel).parent.mkdir(parents=True)
            (root / rel).write_text(json.dumps({'from': tag}))
        core = SimpleNamespace(root=str(dev / 'cores/hold/tam/ai'), main=str(main))
        env = {'OSA_DEV_DATA': str(dev)}
        self.assertEqual(hold_agent.blank_context({}, core, 'tam', None, env)['cone'], {'from': 'dev'})
        (dev / rel).unlink()
        self.assertEqual(hold_agent.blank_context({}, core, 'tam', None, env)['cone'], {'from': 'main'})


if __name__ == '__main__':
    unittest.main()
