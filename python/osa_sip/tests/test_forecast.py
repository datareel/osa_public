# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The forecast cone (osa_sip/forecast): python3 -m unittest tests.test_forecast (from python/osa_sip)

Synthetic days (random walks whose drift depends on a list column, so the model has something to learn) in a temp
data root; never the real data. The cone itself is Python (forecast/cone.py, chart.py). The database tests need
public's own cpp/bin/osa_forecast_db (the DataReel store program: cmake --build cpp/build --target osa_forecast_db);
the parity tests against the C++ cone need osa_prod's build ($OSA_PROD_REPO/cpp/bin/osa_sip_cone, osa_sip.prod_bin);
each is skipped without its program.
"""

import csv
import datetime
import json
import math
import os
import random
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from osa_sip import prod_bin  # noqa: E402
from osa_sip.forecast import fit, score, spec  # noqa: E402

REPO = HERE.parent.parent.parent
FDB = REPO / 'cpp' / 'bin' / 'osa_forecast_db'         # public's DataReel store program
HAVE_FDB = FDB.exists()
PROD_CONE = prod_bin.prod_bin('osa_sip_cone')          # osa_prod's C++ cone: the parity reference only
HAVE_PROD_CONE = prod_bin.built('osa_sip_cone')


def cone(*args, env=None):
    """The Python cone (osa_sip.forecast.cone), as osa_forecast.sh cone runs it."""
    return subprocess.run([sys.executable, '-m', 'osa_sip.forecast.cone', *map(str, args)], capture_output=True,
                          text=True, timeout=60, cwd=str(HERE.parent), env=env)


def png_size(path):
    with open(path, 'rb') as fh:
        head = fh.read(24)
    assert head[:8] == b'\x89PNG\r\n\x1a\n', path
    return int.from_bytes(head[16:20], 'big'), int.from_bytes(head[20:24], 'big')

LIST_COLS = ['Ticker', 'Session_Phase', 'Day_Trade_Score', 'Session_Score', 'Buy_Start', 'Entry_Window',
             'Peak_Window', 'Sell_Target_1', 'Sell_Target_2', 'Sell_Target_3', 'Stop_Exit', 'Entry_Style', 'RVOL',
             'PM_Change', 'AH_Change', 'Change', 'ATR_Pct', 'Regression_Adj', 'Entry_Note']


def weekdays(n, start=datetime.date(2026, 10, 12)):
    out, d = [], start
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d.isoformat())
        d += datetime.timedelta(days=1)
    return out


class SynthDay:
    """One day: 12 tickers + SPY, 5 minute bars 4:00-20:00; a ticker's drift is -fade sigma a bar per unit of
    log1p(RVOL) above 1 (what the model should learn; fade 0 = a pure random walk, where the baseline is best); lists at 8:00 (pre), 10:00, 12:00 (regular), 17:00
    (post)."""

    fade = 0.3          # drift per bar, in sigmas, per unit of log1p(RVOL) above 1

    def __init__(self, day, seed, fade=None):
        self.day = day
        fade = self.fade if fade is None else fade
        rnd = random.Random(seed)
        self.tickers = [f"T{i:02d}" for i in range(12)]
        self.info = {}
        self.bars = {}
        for t in self.tickers + ['SPY']:
            p = rnd.uniform(3, 40) if t != 'SPY' else 600.0
            rvol = rnd.uniform(0.5, 8.0)
            sig = rnd.uniform(0.004, 0.012) if t != 'SPY' else 0.0012
            drift = -fade * sig * (math.log1p(rvol) - 1.0)
            bars = []
            for m in range(240, 1200, 5):
                if t != 'SPY' and m < 570 and rnd.random() < 0.15:
                    continue                     # thin pre-market: some bars missing
                s = sig * (1.6 if m < 570 or m >= 960 else 1.0)
                o = p
                c = o * math.exp(drift + s * rnd.gauss(0, 1))
                h = max(o, c) * math.exp(abs(s * rnd.gauss(0, 0.5)))
                low = min(o, c) * math.exp(-abs(s * rnd.gauss(0, 0.5)))
                bars.append((m, o, h, low, c, rnd.randint(100, 50000)))
                p = c
            self.bars[t] = bars
            self.info[t] = dict(rvol=rvol, sig=sig)

    def price_at(self, t, minute):
        last = None
        for b in self.bars[t]:
            if b[0] + 5 <= minute:
                last = b[4]
        return last

    def write_bars(self, path, upto=None, extra_open_bar=False):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'w', newline='') as fh:
            w = csv.writer(fh)
            w.writerow(['symbol', 'time_et', 'open', 'high', 'low', 'close', 'volume', 'final'])
            for t, bars in self.bars.items():
                for (m, o, h, low, c, v) in bars:
                    if upto is not None and m + 5 > upto:
                        if extra_open_bar and m < upto:
                            w.writerow([t, f"{self.day} {spec.hhmm(m)}", o, h * 1.5, low, c * 1.3, v, 0])
                        continue
                    w.writerow([t, f"{self.day} {spec.hhmm(m)}", o, h, low, c, v, 1])

    def list_rows(self, minute, phase):
        rows = []
        for t in self.tickers:
            p = self.price_at(t, minute)
            if p is None:
                continue
            inf = self.info[t]
            atr = inf['sig'] * math.sqrt(78) * 100
            rows.append({'Ticker': t, 'Session_Phase': phase, 'Day_Trade_Score': 60, 'Session_Score': 45,
                         'Buy_Start': round(p * 0.995, 4), 'Entry_Window': '09:45-10:30', 'Peak_Window': '10:30-11:15',
                         'Sell_Target_1': round(p * (1 + 2 * inf['sig'] * 3), 4),
                         'Sell_Target_2': round(p * (1 + 4 * inf['sig'] * 3), 4),
                         'Sell_Target_3': round(p * (1 + 6 * inf['sig'] * 3), 4),
                         'Stop_Exit': round(p * (1 - 2 * inf['sig'] * 3), 4), 'Entry_Style': 'scale_in',
                         'RVOL': round(inf['rvol'], 3), 'PM_Change': '3.5%', 'AH_Change': '', 'Change': '2.1',
                         'ATR_Pct': round(atr, 3), 'Regression_Adj': -1.5, 'Entry_Note': 'dip, then "reclaim", VWAP'})
        return rows


def write_list(path, rows):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w', newline='') as fh:
        w = csv.DictWriter(fh, fieldnames=LIST_COLS)
        w.writeheader()
        w.writerows(rows)


def stamp_of(day, minute):
    return day.replace('-', '') + f"_{minute // 60:02d}{minute % 60:02d}00"


def build_root(root, n_days=10, fade=None):
    """Archived lists + per-day bars for n_days synthetic days."""
    days = weekdays(n_days)
    arch = os.path.join(root, 'screeners', 'sip', 'reports', 'archive')
    bdir = os.path.join(root, 'proc', 'osa_forecast', 'bars')
    synth = {}
    for i, d in enumerate(days):
        sd = SynthDay(d, 1000 + i, fade)
        synth[d] = sd
        sd.write_bars(os.path.join(bdir, f'{d}.csv'))
        for minute, phase in ((480, 'pre'), (600, 'regular'), (720, 'regular'), (1020, 'post')):
            kind = '' if phase == 'regular' else f'_{phase}'
            write_list(os.path.join(arch, f'sip_daytrade_top10{kind}_{stamp_of(d, minute)}.csv'),
                       sd.list_rows(minute, phase))
    return days, synth


class ForecastTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix='osa_forecast_test_')
        cls.root = os.path.join(cls.tmp, 'data')
        cls.days, cls.synth = build_root(cls.root, 10)
        cls.samples = fit.collect([os.path.join(cls.root, 'screeners', 'sip', 'reports', 'archive')],
                                  [os.path.join(cls.root, 'proc', 'osa_forecast', 'bars')])
        cls.model, cls.cal = fit.fit_with_holdout(cls.samples, cls.days[-1])
        cls.mdir = os.path.join(cls.root, 'var', 'osa_forecast')
        fit.write_model(cls.model, os.path.join(cls.mdir, 'forecast_model.json'))
        fit.write_model(cls.cal, os.path.join(cls.mdir, 'calibration.json'))

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    # ------------------------------------------------ the next day's run: inputs as osa_sip_run writes them
    def run_inputs(self, minute=630, phase='regular', open_bar=False, seed=77):
        day = (datetime.date.fromisoformat(self.days[-1]) + datetime.timedelta(days=3)).isoformat()
        sd = SynthDay(day, seed)
        stamp = stamp_of(day, minute)
        sd.write_bars(os.path.join(self.root, 'proc', 'osa_forecast', 'inputs', stamp, 'bars_5m.csv'), upto=minute,
                      extra_open_bar=open_bar)
        rep = os.path.join(self.root, 'proc', 'internal', 'screeners', 'sip', 'reports')
        write_list(os.path.join(rep, f'sip_daytrade_top10_{phase}.csv'), sd.list_rows(minute, phase)[:6])
        write_list(os.path.join(rep, 'sip_daytrade_top10.csv'), sd.list_rows(minute, 'regular'))
        return day, stamp, sd

    def model_today(self, day):
        m = dict(self.model)
        m['fit_date'] = day
        return m

    def test_samples_and_heads(self):
        self.assertGreater(len(self.samples), 1000)
        for sess in spec.SESSIONS:
            self.assertIn('quant', self.model['sessions'][sess])
        self.assertIn('t1_first', self.model['sessions']['regular'])
        # the fade: the median head leans down on relative volume
        coef = self.model['sessions']['regular']['quant']['30']['q50']
        self.assertLess(coef[1 + spec.FEATURES.index('rvol')], 0)

    def test_backtest_beats_baseline_and_covers(self):
        res = fit.backtest(self.samples, min_train_days=4)
        reg = [s for s in res['summary'] if s['session'] == 'regular' and s['horizon'] == 30][0]
        self.assertGreater(reg['n'], 300)
        self.assertGreater(reg['interval_skill'], 0.0)
        self.assertAlmostEqual(reg['cover80'], 0.8, delta=0.08)
        self.assertAlmostEqual(reg['cover50'], 0.5, delta=0.08)

    def test_selection_keeps_only_heads_that_beat_the_baseline(self):
        model, _ = fit.fit_selected(self.samples, self.days[-1])
        for key, sel in model['selection'].items():
            sess, h = key.split('/')
            if h == 't1_first':
                self.assertEqual(sel['kept'], 't1_first' in model['sessions'][sess])
                continue
            self.assertEqual(sel['kept'], h in model['sessions'][sess].get('quant', {}), key)
            if sel['kept']:
                self.assertGreater(sel['interval_skill'], 0)
        self.assertTrue(model['selection']['regular/30']['kept'])
        # a pure random walk: nothing to learn, so (almost) every quantile head goes and the cone is the baseline
        tmp = tempfile.mkdtemp(prefix='osa_forecast_rw_')
        try:
            root = os.path.join(tmp, 'data')
            days, _ = build_root(root, 8, fade=0.0)
            rw = fit.collect([os.path.join(root, 'screeners', 'sip', 'reports', 'archive')],
                             [os.path.join(root, 'proc', 'osa_forecast', 'bars')])
            m2, _ = fit.fit_selected(rw, days[-1])
            kept = [k for k, v in m2['selection'].items() if v['kept'] and not k.endswith('t1_first')]
            self.assertLessEqual(len(kept), 4, kept)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_quantiles_ordered_and_cut_at_the_bell(self):
        day, stamp, _ = self.run_inputs(minute=945)        # 15:45: 30 and 60 minutes cross 16:00
        out = spec.run_forecasts(self.root, stamp, 'regular', self.model_today(day))
        self.assertTrue(out)
        for f in out:
            self.assertFalse(f['horizons']['5']['cut'])
            self.assertFalse(f['horizons']['15']['cut'])
            self.assertTrue(f['horizons']['30']['cut'])
            self.assertTrue(f['horizons']['60']['cut'])
            n = f['horizons']['15']
            qs = [n[k] for k in spec.TAU_KEYS]
            self.assertEqual(qs, sorted(qs))
            self.assertIsNone(f['p_up_60'])
            self.assertEqual(f['window_min'], 15)

    def test_no_look_ahead(self):
        day, stamp, sd = self.run_inputs(minute=630)
        a = spec.run_forecasts(self.root, stamp, 'regular', self.model_today(day))
        # an open (non-final) bar and later bars in the file change nothing
        p = os.path.join(self.root, 'proc', 'osa_forecast', 'inputs', stamp, 'bars_5m.csv')
        sd.write_bars(p, upto=None)
        b = spec.run_forecasts(self.root, stamp, 'regular', self.model_today(day))
        sd.write_bars(p, upto=630, extra_open_bar=True)
        c = spec.run_forecasts(self.root, stamp, 'regular', self.model_today(day))
        self.assertEqual(json.dumps(a, sort_keys=True), json.dumps(b, sort_keys=True))
        self.assertEqual(json.dumps(a, sort_keys=True), json.dumps(c, sort_keys=True))

    def test_stale_model_is_baseline(self):
        day, stamp, _ = self.run_inputs()
        old = dict(self.model)
        old['fit_date'] = (datetime.date.fromisoformat(day) - datetime.timedelta(days=8)).isoformat()
        out = spec.run_forecasts(self.root, stamp, 'regular', old, {})
        self.assertTrue(all(f['baseline'] for f in out))
        self.assertTrue(all(f['p_t1_first'] is None for f in out))
        n = out[0]['horizons']['30']
        self.assertAlmostEqual(n['q50'], out[0]['origin_price'])

    def test_aci_converges(self):
        rnd = random.Random(5)
        cal = {}
        for _ in range(4000):
            z = rnd.gauss(0, 1.4)              # the bands assume 1.0: too narrow
            c = cal.get('regular', {}).get('30', {'c50': 1.0, 'c80': 1.0})
            in50 = int(abs(z) <= 0.6745 * c['c50'])
            in80 = int(abs(z) <= 1.2816 * c['c80'])
            score.update_calibration(cal, [{'session': 'regular', 'horizon': 30, 'in50': in50, 'in80': in80}])
        c = cal['regular']['30']
        self.assertAlmostEqual(c['c80'], 1.4, delta=0.2)
        self.assertAlmostEqual(c['c50'], 1.4, delta=0.2)

    def test_calibration_score(self):
        lines = [{'horizon': 30, 'in50': int(i % 2 == 0), 'in80': int(i % 5 != 0), 'interval': 2.0,
                  'base_interval': 2.6} for i in range(100)]
        s = score.calibration_score(lines)
        self.assertEqual(s['score'], 100.0)                # covers 50/80 exactly, 23% better: all 80 points
        bad = [dict(x, in80=0, in50=0, interval=3.0) for x in lines]
        self.assertEqual(score.calibration_score(bad)['score'], 0.0)

    # ------------------------------------------------ the cone step (Python), and its C++ twin in osa_prod
    def test_cone_print_matches_reference(self):
        for minute, phase in ((480, 'pre'), (630, 'regular'), (945, 'regular'), (1050, 'post')):
            day, stamp, _ = self.run_inputs(minute=minute, phase=phase, seed=minute)
            mpath = os.path.join(self.tmp, 'model_today.json')
            fit.write_model(self.model_today(day), mpath)
            cpath = os.path.join(self.mdir, 'calibration.json')
            py = spec.run_forecasts(self.root, stamp, phase, spec.load_json(mpath), spec.load_json(cpath))
            r = cone('--stamp', stamp, '--phase', phase, '--data', self.root, '--model', mpath, '--calibration', cpath,
                     '--print')
            self.assertEqual(r.returncode, 0, r.stderr)
            got = json.loads(r.stdout)
            self.assertTrue(py)
            self.assertEqual(len(py), len(got))
            for a, b in zip(py, got):
                self.assert_close(a, b, f"{phase} {a['ticker']}")

    @unittest.skipUnless(HAVE_PROD_CONE, f'osa_prod not built (no {PROD_CONE})')
    def test_cpp_parity(self):
        for minute, phase in ((480, 'pre'), (630, 'regular'), (945, 'regular'), (1050, 'post')):
            day, stamp, _ = self.run_inputs(minute=minute, phase=phase, seed=minute)
            mpath = os.path.join(self.tmp, 'model_today.json')
            fit.write_model(self.model_today(day), mpath)
            cpath = os.path.join(self.mdir, 'calibration.json')
            py = spec.run_forecasts(self.root, stamp, phase, spec.load_json(mpath), spec.load_json(cpath))
            r = subprocess.run([str(PROD_CONE), '--stamp', stamp, '--phase', phase, '--data', self.root, '--model',
                                mpath, '--calibration', cpath, '--print'], capture_output=True, text=True, timeout=30)
            cc = json.loads(r.stdout)
            self.assertEqual(len(py), len(cc), (phase, r.stderr))
            self.assertTrue(py)
            for a, b in zip(py, cc):
                self.assert_close(a, b, f"{phase} {a['ticker']}")

    @unittest.skipUnless(HAVE_PROD_CONE, f'osa_prod not built (no {PROD_CONE})')
    def test_cpp_parity_run_files(self):
        """A whole run (no database) by both: the same JSON documents and JSONL lines, the same charts' names and
        canvas size (the pixels differ only by the fonts and the antialiasing of the two renderers)."""
        for minute, phase in ((480, 'pre'), (630, 'regular'), (1050, 'post')):
            day, stamp, _ = self.run_inputs(minute=minute, phase=phase, seed=minute + 1)
            mpath = os.path.join(self.tmp, 'model_today.json')
            fit.write_model(self.model_today(day), mpath)
            docs, lines, charts = {}, {}, {}
            for who in ('py', 'cpp'):
                root = os.path.join(self.tmp, f'parity_{who}')
                shutil.rmtree(root, ignore_errors=True)
                shutil.copytree(self.root, root)
                args = ['--stamp', stamp, '--phase', phase, '--data', root, '--model', mpath, '--no-db']
                r = cone(*args) if who == 'py' else subprocess.run([str(PROD_CONE)] + args, capture_output=True,
                                                                   text=True, timeout=60)
                self.assertEqual(r.returncode, 0, (who, r.stderr))
                out = os.path.join(root, 'proc', 'internal', 'screeners', 'sip', 'reports', 'forecast')
                docs[who] = json.loads(Path(out, f'sip_forecast_{stamp}.json').read_text())
                jl = Path(root, 'proc', 'osa_forecast', day, 'forecasts.jsonl').read_text().splitlines()
                lines[who] = [json.loads(x) for x in jl if f'"stamp":"{stamp}"' in x]
                cdir = os.path.join(out, 'charts')
                charts[who] = {f: png_size(os.path.join(cdir, f)) for f in os.listdir(cdir)
                               if f.endswith(f'_{phase}.png')}
                shutil.rmtree(root, ignore_errors=True)
            self.assert_close(docs['py'], docs['cpp'], f'{phase} doc')
            self.assertTrue(lines['py'])
            self.assert_close(lines['py'], lines['cpp'], f'{phase} jsonl')
            self.assertTrue(charts['py'])
            self.assertEqual(charts['py'], charts['cpp'])

    def test_cone_charts_without_database(self):
        day, stamp, _ = self.run_inputs(minute=630, seed=21)
        mpath = os.path.join(self.tmp, 'model_today.json')
        fit.write_model(self.model_today(day), mpath)
        root = os.path.join(self.tmp, 'charts_root')
        shutil.copytree(self.root, root)
        try:
            r = cone('--stamp', stamp, '--phase', 'regular', '--data', root, '--model', mpath, '--no-db')
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn(' 12 cones', r.stderr)
            self.assertIn('12 charts, db off', r.stderr)
            cdir = os.path.join(root, 'proc', 'internal', 'screeners', 'sip', 'reports', 'forecast', 'charts')
            pngs = sorted(os.listdir(cdir))
            self.assertEqual(len(pngs), 12)
            self.assertEqual(png_size(os.path.join(cdir, pngs[0])), (1100, 620))
            self.assertFalse([f for f in pngs if '.tmp.' in f])
        finally:
            shutil.rmtree(root, ignore_errors=True)

    def assert_close(self, a, b, where):
        if isinstance(a, dict):
            self.assertEqual(sorted(a), sorted(b), where)
            for k in a:
                self.assert_close(a[k], b[k], f"{where}.{k}")
        elif isinstance(a, list):
            self.assertEqual(len(a), len(b), where)
            for x, y in zip(a, b):
                self.assert_close(x, y, where)
        elif isinstance(a, float) and not isinstance(a, bool):
            self.assertTrue(math.isclose(a, b, rel_tol=1e-6, abs_tol=1e-9), f"{where}: {a} != {b}")
        else:
            self.assertEqual(a, b, where)

    @unittest.skipUnless(HAVE_FDB, 'cpp/bin/osa_forecast_db not built (public: make -C cpp/build)')
    def test_cpp_forecast_reader_follows_a_gxrepl_swap(self):
        """11/13/2026 (gxrepl F7 review round 2): a long-lived forecast DayStore reader across a gxrepl swap of its
        day (new files, the old commit.bin left odd): it opens the day again and reads on."""
        import re
        import sys as _sys
        _sys.path.insert(0, str(REPO / 'cpp' / 'osa_ingest'))
        import gxrepl_swap_test as sw
        if not sw.probe():
            self.skipTest('no osa_day_reader_probe (a test tool: cmake --build B --target osa_day_reader_probe)')
        day, stamp, sd = self.run_inputs(minute=630, seed=11)
        fit.write_model(self.model_today(day), os.path.join(self.mdir, 'forecast_model.json'))
        root = os.path.join(self.tmp, 'swap_root')            # its own copy: the class's root stays as it was
        shutil.copytree(self.root, root)
        var = os.path.join(self.tmp, 'swap_var')
        try:
            r = cone('--stamp', stamp, '--phase', 'regular', '--data', root, '--var', var)
            self.assertEqual(r.returncode, 0, r.stderr)
            self._swap_read(sw, var, day)
        finally:
            shutil.rmtree(root, ignore_errors=True)
            shutil.rmtree(var, ignore_errors=True)

    def _swap_read(self, sw, var, day):
        import re
        d = sw.find_day_dir(Path(var), 'objects.gxd')
        self.assertTrue(d, 'no forecast day')
        last = sw.read_across_a_swap(self, ['store', 'forecast', d, day], d)
        m = re.match(r'objects (\d+) last ok reopens (\d+)$', last)
        self.assertTrue(m and int(m.group(1)) > 0 and int(m.group(2)) >= 1, last)

    @unittest.skipUnless(HAVE_FDB, 'cpp/bin/osa_forecast_db not built (public: make -C cpp/build)')
    def test_cone_run_outputs_database_and_score(self):
        day, stamp, sd = self.run_inputs(minute=630, seed=11)
        fit.write_model(self.model_today(day), os.path.join(self.mdir, 'forecast_model.json'))
        rep = os.path.join(self.root, 'proc', 'internal', 'screeners', 'sip', 'reports')
        before = {f: Path(rep, f).read_bytes() for f in os.listdir(rep) if f.endswith('.csv')}
        var = os.path.join(self.tmp, 'var')
        r = cone('--stamp', stamp, '--phase', 'regular', '--data', self.root, '--var', var)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('db 12 added', r.stderr)
        out = os.path.join(rep, 'forecast')
        doc = json.loads(Path(out, f'sip_forecast_{stamp}.json').read_text())
        self.assertEqual(doc, json.loads(Path(out, 'sip_forecast_latest.json').read_text()))
        self.assertEqual(len(doc['picks']), 12)
        self.assertFalse(doc['baseline'])
        charts = [f for f in os.listdir(os.path.join(out, 'charts')) if f.endswith('.png')]
        self.assertEqual(len(charts), 12)
        self.assertFalse([f for f in os.listdir(out) if '.tmp.' in f])
        # the lists are never written
        after = {f: Path(rep, f).read_bytes() for f in os.listdir(rep) if f.endswith('.csv')}
        self.assertEqual(before, after)
        jl = os.path.join(self.root, 'proc', 'osa_forecast', day, 'forecasts.jsonl')
        self.assertEqual(len(Path(jl).read_text().splitlines()), 12)
        # the object database has them, once
        q = subprocess.run([str(FDB), '--query', '--var', var, '--data', self.root, '--day', day, '--kind', 'forecast'],
                           capture_output=True, text=True, timeout=30)
        self.assertEqual(len(q.stdout.splitlines()), 12, q.stderr)
        again = subprocess.run([str(FDB), '--once', '--var', var, '--data', self.root], capture_output=True, text=True)
        self.assertIn('0 records added', again.stderr)
        q = subprocess.run([str(FDB), '--query', '--var', var, '--data', self.root, '--ticker', 'T03'],
                           capture_output=True, text=True, timeout=30)
        self.assertEqual(len(q.stdout.splitlines()), 1)
        # later bars arrive: the scorer scores every horizon and the plan odds, and the database gets the scores
        sd.write_bars(os.path.join(self.root, 'proc', 'osa_forecast', 'inputs', stamp_of(day, 760), 'bars_5m.csv'),
                      upto=760)
        res = score.score(self.root, day, var=var, ingest=False)
        self.assertEqual(res['new'], 12 * 5)
        self.assertEqual(score.score(self.root, day, var=var, ingest=False)['new'], 0)
        subprocess.run([str(FDB), '--once', '--var', var, '--data', self.root], capture_output=True, text=True)
        q = subprocess.run([str(FDB), '--query', '--var', var, '--data', self.root, '--kind', 'score'],
                           capture_output=True, text=True, timeout=30)
        self.assertEqual(len(q.stdout.splitlines()), 60)
        rep_ = json.loads(Path(self.root, 'proc', 'osa_forecast', 'forecast_scores.json').read_text())
        self.assertEqual(rep_['sessions']['regular']['today']['n'], 48)
        # a rebuild from the JSONL gives the same database
        subprocess.run([str(FDB), '--rebuild', '--var', var, '--data', self.root], capture_output=True, text=True)
        q2 = subprocess.run([str(FDB), '--query', '--var', var, '--data', self.root, '--kind', 'score'],
                            capture_output=True, text=True, timeout=30)
        self.assertEqual(sorted(q.stdout.splitlines()), sorted(q2.stdout.splitlines()))
        # typed objects, one POD per day: no JSON in the data file, every object with its narrative
        ddir = os.path.join(var, 'osa_forecast', 'oodb', day[:4], day[5:7], day[8:10])
        gxd = Path(ddir, 'objects.gxd').read_bytes()
        self.assertNotIn(b'"type"', gxd)
        self.assertNotIn(b'"horizons"', gxd)
        fq = subprocess.run([str(FDB), '--query', '--var', var, '--data', self.root, '--ticker', 'T03', '--kind',
                             'forecast'], capture_output=True, text=True, timeout=30)
        f = json.loads(fq.stdout.splitlines()[0])
        self.assertEqual(sorted(f['horizons']), ['15', '30', '5', '60'])
        self.assertTrue(f['narrative'].startswith('T03 regular '), f['narrative'])
        for s in q2.stdout.splitlines():
            self.assertTrue(json.loads(s)['narrative'].startswith(json.loads(s)['ticker'] + ' '))
        show = subprocess.run([str(FDB), '--show', day, '--var', var, '--data', self.root], capture_output=True,
                              text=True, timeout=30)
        self.assertEqual(show.returncode, 0, show.stderr)
        self.assertIn('ForecastDay: ' + day + ': 12 cones', show.stdout)
        self.assertIn('  ForecastSession: Regular session: 12 cones', show.stdout)
        self.assertEqual(show.stdout.count('ForecastHorizon: '), 12 * 4)
        self.assertEqual(show.stdout.count('Score: '), 60)
        chk = subprocess.run([str(FDB), '--check', day, '--var', var, '--data', self.root], capture_output=True, text=True)
        self.assertEqual(chk.returncode, 0, chk.stdout + chk.stderr)
        self.assertIn('sound', chk.stdout)
        # the text export: a round trip is byte-identical, and an import makes the same objects again
        rt = subprocess.run([str(FDB), '--roundtrip', day, '--var', var, '--data', self.root], capture_output=True,
                            text=True)
        self.assertEqual(rt.returncode, 0, rt.stderr)
        exp = os.path.join(self.tmp, 'exports')
        env = dict(os.environ, OSA_FORECAST_DB_TEST_EXPORTS=exp)
        ex = subprocess.run([str(FDB), '--export', day, '--var', var, '--data', self.root, '--out',
                             os.path.join(exp, day + '.txt')], capture_output=True, text=True, env=env)
        self.assertEqual(ex.returncode, 0, ex.stderr)
        text = Path(exp, day + '.txt').read_text()
        self.assertTrue(text.startswith(f'#osa-forecast-export 1 day={day} objects='))
        refused = subprocess.run([str(FDB), '--export', day, '--var', var, '--data', self.root, '--out',
                                  os.path.join(self.tmp, 'screeners', day + '.txt')], capture_output=True, text=True,
                                 env=env)
        self.assertNotEqual(refused.returncode, 0)
        var2 = os.path.join(self.tmp, 'var2')
        im = subprocess.run([str(FDB), '--import', day, '--from', os.path.join(exp, day + '.txt'), '--var', var2,
                             '--data', self.root], capture_output=True, text=True)
        self.assertEqual(im.returncode, 0, im.stderr)
        q3 = subprocess.run([str(FDB), '--query', '--var', var2, '--data', self.root, '--day', day],
                            capture_output=True, text=True, timeout=30)
        q4 = subprocess.run([str(FDB), '--query', '--var', var, '--data', self.root, '--day', day],
                            capture_output=True, text=True, timeout=30)
        self.assertEqual(len(q4.stdout.splitlines()), 72)
        self.assertEqual(q3.stdout, q4.stdout)
        Path(exp, day + '.txt').write_text(text.replace('T03', 'T99', 1))
        bad = subprocess.run([str(FDB), '--import', day, '--from', os.path.join(exp, day + '.txt'), '--var',
                              os.path.join(self.tmp, 'var3'), '--data', self.root], capture_output=True, text=True)
        self.assertNotEqual(bad.returncode, 0)
        self.assertIn('checksum', bad.stderr)

    def test_cone_no_inputs_and_bad_args(self):
        r = cone('--stamp', '20261110_093000', '--phase', 'regular', '--data', os.path.join(self.tmp, 'empty'))
        self.assertEqual(r.returncode, 1, r.stderr)
        r = cone('--stamp', 'x', '--phase', 'day', '--data', self.root)
        self.assertEqual(r.returncode, 2)
        r = cone('--stamp', '20261110_093000', '--phase', 'regular', '--data', self.root, '--bogus')
        self.assertEqual(r.returncode, 2)


if __name__ == '__main__':
    unittest.main()
