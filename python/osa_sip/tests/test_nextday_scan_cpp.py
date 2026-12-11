# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The C++ next-day scan (cpp/bin/osa_sip_nextday) against nextday_scan.py, which stays the reference:
python3 -m unittest tests.test_nextday_scan_cpp (from python/osa_sip). Skipped when the binary is not built
(cmake --build cpp/build --target osa_sip_nextday).

  constants   the rule tables (universe groups, points, columns, odds, ratings) equal
  synthetic   seeded recorded inputs (daily / 5 minute bars, OPRA chains, news store, candidates with tied scores,
              premium list, Finviz check, odds.json): scan and review on both sides through --inputs, every output
              file byte for byte (watch list CSV + JSON, archive CSV, learning.jsonl, summary.json) and stdout
  recorded    $OSA_NEXTDAY_RECORDINGS (a folder of recorded scans: <name>/rec (a --record folder) + <name>/base (the
              data folder the scan read), e.g. the 11/02-11/06 close / after recordings): the same, byte for byte
  switch      engine(): env, the switch file, the default; main() with cpp: the C++ outputs, Python not run; a missing
              binary, a failing binary and a timeout: the Python scan / review runs (the fallback), one engine line each
"""

import datetime
import json
import os
import random
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from osa_sip import nextday_scan as nd  # noqa: E402

BIN = nd.CPP_BINARY
SCRIPT = HERE.parent / 'osa_sip_nextday_scan.py'
built = unittest.skipUnless(os.access(BIN, os.X_OK), f"{BIN} not built")
ENV = dict(os.environ, TZ='America/New_York', OSA_SIP_NEXTDAY='python', PYTHONHASHSEED='0')
ENV.pop('APCA_API_KEY_ID', None)
ENV.pop('APCA_API_SECRET_KEY', None)
OUTPUTS = ['screeners/sip/nextday/nextday_watchlist.csv', 'screeners/sip/nextday/nextday_watchlist.json',
           'screeners/sip/validation/nextday/learning.jsonl', 'screeners/sip/validation/nextday/summary.json']


def run_py(args):
    return subprocess.run([sys.executable, str(SCRIPT)] + [str(a) for a in args], env=ENV, capture_output=True,
                          text=True, timeout=600)


def run_cpp(args):
    return subprocess.run([str(BIN)] + [str(a) for a in args], env=ENV, capture_output=True, text=True, timeout=600)


def outputs(root: Path) -> dict:
    out = {}
    for p in sorted(Path(root).rglob('*')):
        rel = str(p.relative_to(root))
        if p.is_file() and (rel.startswith('screeners/sip/nextday') or rel.startswith('screeners/sip/validation/nextday')):
            out[rel] = p.read_bytes()
    return out


def first_diff(a: bytes, b: bytes) -> str:
    la, lb = a.decode(errors='replace').splitlines(), b.decode(errors='replace').splitlines()
    for i, (x, y) in enumerate(zip(la, lb)):
        if x != y:
            return f"line {i + 1}:\n  py  {x[:300]}\n  cpp {y[:300]}"
    return f"lengths {len(la)} / {len(lb)}"


def compare_runs(test, base: Path, args: list, label: str):
    """Runs Python and C++ with the same arguments on two copies of `base`; asserts every output equal."""
    with tempfile.TemporaryDirectory() as tmp:
        py, cp = Path(tmp) / 'py', Path(tmp) / 'cpp'
        shutil.copytree(base, py)
        shutil.copytree(base, cp)
        a = run_py(args[:1] + ['--data-dir', py] + args[1:])
        b = run_cpp(args[:1] + ['--data-dir', cp] + args[1:])
        test.assertEqual(a.returncode, 0, f"{label} python: {a.stderr[-2000:]}")
        test.assertEqual(b.returncode, 0, f"{label} cpp: {b.stderr[-2000:]}")
        oa, ob = outputs(py), outputs(cp)
        test.assertEqual(sorted(oa), sorted(ob), label)
        for k in oa:
            test.assertTrue(oa[k] == ob[k], f"{label} {k}: {first_diff(oa[k], ob[k])}")
        test.assertEqual(a.stdout, b.stdout, label)
        return len(oa)


# ------------------------------------------------------------------------------------------------- synthetic inputs
def trading_days(end: datetime.date, n: int) -> list:
    out, d = [], end
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d -= datetime.timedelta(days=1)
    return out[::-1]


def et_ts(day: datetime.date, minute: int) -> int:
    import zoneinfo
    t = datetime.datetime.combine(day, datetime.time(minute // 60, minute % 60), zoneinfo.ZoneInfo('America/New_York'))
    return int(t.timestamp())


def synthetic_case(seed: int, root: Path, rec: Path, day: datetime.date):
    """A data folder (premium list, candidates, Finviz check, news store, odds) and a recording (bars, OPRA, meta)."""
    rng = random.Random(seed)
    root.mkdir(parents=True)
    rec.mkdir(parents=True)
    names = [f"S{i:02d}" for i in range(30)]
    prem = rng.sample(names[:12] + ['NVDA', 'AMD', 'MU', 'COIN', 'TSLA'], 8)
    if rng.random() < 0.2:
        prem.append(prem[0])                                          # a duplicate in the premium list
    (root / 'var' / 'osa_sip_run_cpp').mkdir(parents=True)
    if rng.random() > 0.1:
        (root / 'var' / 'osa_sip_run_cpp' / 'premium_effective.json').write_text(json.dumps({'selected': prem}))
    rep = root / 'screeners' / 'sip' / 'reports'
    rep.mkdir(parents=True)
    cand = rng.sample(names, 25) + ['TIE1', 'TIE2', 'TIE3']
    lines = ['Ticker,Company,Close,SIP_Score']
    for s in cand:
        score = rng.choice([50.0, 60.0, 66.0, 66.0, 70.0]) if s.startswith('TIE') or rng.random() < 0.5 else \
            round(rng.uniform(10, 100), 1)
        close = '' if rng.random() < 0.05 else f"{rng.choice([3.5, rng.uniform(5, 300)]):.2f}"
        sc = '' if rng.random() < 0.05 else repr(score)
        lines.append(f'{s},"{s} Corp, Inc.",{close},{sc}')
    (rep / 'sip_candidates.csv').write_text('\n'.join(lines) + '\n')
    fv = root / 'screeners' / 'sip' / 'validation' / 'finviz_check'
    fv.mkdir(parents=True)
    with open(fv / f"{day.strftime('%Y%m%d')}.jsonl", 'w') as fh:
        for s in rng.sample(names + ['FV1', 'FV2'], 8):
            fh.write(json.dumps({'ticker': s, 'tradable': rng.random() > 0.2, 'price': rng.choice([None, 2.0, 12.5, 40.0]),
                                 'side': rng.choice(['gainer', 'loser'])}) + '\n')
        fh.write('not json\n')
    ld = root / 'screeners' / 'sip' / 'validation' / 'nextday'
    ld.mkdir(parents=True)
    if rng.random() < 0.3:
        (ld / 'odds.json').write_text(json.dumps({'R5': dict(n=12, days=7, up=0.5833333333333334, run5=0.41, fp=0.2),
                                                  'R1': dict(n=3.0, days=2, up=1.0, run5=0.0, fp=0.0)}))
    # every symbol the universe can hold
    uni = set(prem) | set(nd.LEVERAGED) | set(cand) | {'FV1', 'FV2', 'SPY', 'QQQ', 'SMH'} | set(names)
    daily, intra, opra = [], [], {}
    for s in sorted(uni):
        if rng.random() < 0.05 and s != 'SPY':
            continue                                                   # no bars at all
        n = rng.choice([260, 260, 220, 120, 60, 30, 24])
        days = trading_days(day if rng.random() > 0.05 or s == 'SPY' else day - datetime.timedelta(days=1), n)
        px = rng.uniform(4, 400)
        vol = rng.choice([2e5, 3e6, 4e7])
        crash = rng.random() < 0.5
        closes = {}
        for i, d in enumerate(days):
            drift = rng.choice([-0.12, -0.08, -0.2]) if crash and i >= n - 3 else rng.gauss(0.001, 0.02)
            o = round(px * (1 + rng.gauss(0, 0.01)), 2)
            c = round(px * (1 + drift), 2)
            h = round(max(o, c) * (1 + abs(rng.gauss(0, 0.01))), 2)
            low = round(min(o, c) * (1 - abs(rng.gauss(0, 0.01))), 2) if not (crash and i == n - 1) else c
            if rng.random() < 0.01:
                h = low = o = c                                         # a flat bar (loc 0.5)
            v = int(vol * rng.uniform(0.3, 3 if i == n - 1 else 1.5))
            daily.append(dict(k='d', s=s, d=d.isoformat(), o=o, h=h, l=low, c=c, v=v))
            closes[d] = c
            px = max(c, 0.5)
        if days[-1] != day or rng.random() < 0.1:
            continue
        # 5 minute bars of the day (pre-market, regular, after hours; some without after hours or regular bars)
        ah = rng.random() > 0.3
        reg = rng.random() > 0.05
        last = closes[day]
        p0 = last * rng.uniform(0.95, 1.1)
        for m in range(240, 1200, 5):
            if (570 <= m < 960 and not reg) or (m >= 960 and not ah):
                continue
            frac = (m - 240) / 960
            p = round(p0 + (last - p0) * min(1.0, frac * 1.3) + rng.gauss(0, last * 0.003), 4)
            if m >= 960:
                p = round(last * (1 + rng.choice([-0.03, 0.01, 0.03, 0.06]) * (m - 955) / 240), 4)
            hi, lo = round(p * 1.002, 4), round(p * 0.998, 4)
            v = int(rng.uniform(100, 5000) * (4 if m >= 930 and m < 960 else 1))
            intra.append(dict(k='m', s=s, ts=et_ts(day, m), o=p, h=hi, l=lo, c=p, v=v))
        # OPRA chains for every expiry of the last 11 sessions
        for d in sorted(closes)[-11:]:
            exp = nd.next_expiry(d)
            key = f"{s}|{exp.isoformat()}"
            if key in opra or rng.random() < 0.1:
                continue
            chain = {}
            ref = closes[d]
            g = nd._strike_grid(ref)
            for k in range(-6, 7):
                strike = round(ref / g) * g + k * g
                if strike <= 0:
                    continue
                for kind in 'CP':
                    name = nd.occ(s, exp, kind, strike)
                    bars = []
                    for dd in sorted(closes)[-14:]:
                        if rng.random() < 0.3:
                            continue
                        b = {'t': f"{dd.isoformat()}T05:00:00Z", 'v': rng.choice([10, 300, 1500, 25000]),
                             'c': round(rng.uniform(0.05, 9), 2), 'o': 1.0, 'n': 3}
                        r = rng.random()
                        if r < 0.7:
                            b['vw'] = round(rng.uniform(0.05, 9), 4)
                        elif r < 0.8:
                            b['vw'] = 0
                        bars.append(b)
                    if bars:
                        chain[name] = bars
            items = list(chain.items())
            rng.shuffle(items)                                          # the answer's order is kept
            opra[key] = dict(items)
    with open(rec / 'bars_1y_1d.jsonl', 'w') as fh:
        for x in daily:
            fh.write(json.dumps(x) + '\n')
    with open(rec / 'bars_5m.jsonl', 'w') as fh:
        for x in intra:
            fh.write(json.dumps(x) + '\n')
    (rec / 'opra.json').write_text(json.dumps(opra))
    (rec / 'meta.json').write_text(json.dumps({'keys': rng.random() > 0.15}))
    # the news store: the day and the next, times in and out of the window, duplicate ids, every rating
    store = root / 'db' / 'news' / 'store'
    ratings = list(nd.RATING) + ['', None, 'odd', 3]
    for d in (day, day + datetime.timedelta(days=1)):
        (store / d.isoformat()).mkdir(parents=True)
        with open(store / d.isoformat() / 'news.jsonl', 'w') as fh:
            for i in range(60):
                t = datetime.datetime.combine(d, datetime.time(rng.randint(0, 23), rng.randint(0, 59)))
                rec_ = {'id': rng.choice([f"id{i}", f"id{i % 7}", None]), 'time': t.strftime('%Y-%m-%dT%H:%M:%SZ'),
                        'rating': rng.choice(ratings)}
                syms = rng.sample(sorted(uni), rng.randint(0, 3))
                if rng.random() < 0.5:
                    rec_['subjects'] = syms
                    rec_['symbols'] = ['SPY']
                elif rng.random() < 0.5:
                    rec_['subjects'] = []
                    rec_['symbols'] = syms
                if rng.random() < 0.05:
                    del rec_['time']
                fh.write(json.dumps(rec_) + '\n')
            fh.write('{broken\n')


def review_case(seed: int, root: Path, rec: Path, day: datetime.date):
    """A learning.jsonl with picks of several days (some reviewed already, repeats, an empty rule) and the bars."""
    rng = random.Random(seed)
    ld = root / 'screeners' / 'sip' / 'validation' / 'nextday'
    ld.mkdir(parents=True)
    rec.mkdir(parents=True)
    days = trading_days(day, 6)
    lines, bars, ticks = [], [], [f"T{i}" for i in range(12)]
    for d in days[:-1]:
        for t in rng.sample(ticks, 6):
            close = round(rng.uniform(5, 200), 2)
            pick = dict(kind='nextday_pick', day=d.isoformat(), phase=rng.choice(['close', 'after']), stamp='x', ticker=t,
                        rank=1, score=rng.choice([60, 41.3, 0.0]), rule=rng.choice(['R6', 'R8', 'R5', 'R1', 'down', '']),
                        pick_kind='setup', signals=sorted(rng.sample(list(nd.POINTS), 3)), close=close,
                        levels=dict(entry_close=close, entry_flush=round(close * 0.96, 2), entry_reclaim=close, stop=1,
                                    target_1=close, target_2=close))
            lines.append(json.dumps(pick))
            if rng.random() < 0.2:
                lines.append(json.dumps(pick))                          # the same pick twice
    for t in ticks:
        if rng.random() < 0.1:
            continue                                                    # no bars for the ticker
        px = rng.uniform(5, 200)
        for d in trading_days(day, 22):
            o = round(px * rng.uniform(0.9, 1.1), 2)
            bars.append(dict(k='d', s=t, d=d.isoformat(), o=o, h=round(o * 1.05, 2), l=round(o * 0.93, 2),
                             c=round(o * rng.uniform(0.95, 1.05), 2), v=1000))
    (ld / 'learning.jsonl').write_text('\n'.join(lines) + '\n\n')
    with open(rec / 'bars_1mo_1d.jsonl', 'w') as fh:
        for x in bars:
            fh.write(json.dumps(x) + '\n')
    (rec / 'meta.json').write_text(json.dumps({'day': day.isoformat()}))


@built
class Constants(unittest.TestCase):
    def test_tables(self):
        c = json.loads(run_cpp(['constants']).stdout)
        self.assertEqual(c['LEVERAGED'], nd.LEVERAGED)
        self.assertEqual(set(c['WIDE_BAND']), nd.WIDE_BAND)
        self.assertEqual(c['GROUPS'], nd.GROUPS)
        self.assertEqual(c['POINTS'], nd.POINTS)
        self.assertEqual((c['DEPTH_POINTS'], c['AH_POINTS'], c['MAX_POINTS']), (nd.DEPTH_POINTS, nd.AH_POINTS, nd.MAX_POINTS))
        self.assertEqual((c['OPTIONS_MAX'], c['OPRA_BARS'], c['MIN_PRICE'], c['MIN_DOLLAR_VOL'], c['LIST_SIZE']),
                         (nd.OPTIONS_MAX, nd.OPRA_BARS, nd.MIN_PRICE, nd.MIN_DOLLAR_VOL, nd.LIST_SIZE))
        self.assertEqual(c['COLUMNS'], nd.COLUMNS)
        self.assertEqual(tuple(c['SETUP_RULES']), nd.SETUP_RULES)
        self.assertEqual(c['DEFAULT_ODDS'], nd.DEFAULT_ODDS)
        self.assertEqual(c['RATING'], nd.RATING)


@built
class Synthetic(unittest.TestCase):
    SEEDS = int(os.environ.get('OSA_NEXTDAY_SEEDS', '24'))

    def test_scan(self):
        files = 0
        for seed in range(self.SEEDS):
            day = datetime.date(2026, 11, 2) + datetime.timedelta(days=seed % 5)
            with tempfile.TemporaryDirectory() as tmp:
                base, rec = Path(tmp) / 'base', Path(tmp) / 'rec'
                synthetic_case(seed, base, rec, day)
                phase = 'after' if seed % 2 else 'close'
                now = f"{day.isoformat()}T{'20:00:00' if phase == 'after' else '16:05:00.250000'}"
                args = ['scan', '--now', now, '--inputs', rec] + (['--phase', phase] if seed % 3 else []) + \
                    (['--no-options'] if seed % 7 == 3 else [])
                files += compare_runs(self, base, args, f"seed {seed}")
        self.assertGreater(files, self.SEEDS)

    def test_review(self):
        for seed in range(self.SEEDS):
            day = datetime.date(2026, 11, 9)
            with tempfile.TemporaryDirectory() as tmp:
                base, rec = Path(tmp) / 'base', Path(tmp) / 'rec'
                review_case(seed, base, rec, day)
                compare_runs(self, base, ['review', '--day', day.isoformat(), '--inputs', rec], f"review seed {seed}")
                # a second review the next day: the earlier outcomes are read back, nothing is scored twice
                compare_runs(self, base, ['review', '--day', '2026-11-10', '--inputs', rec], f"review seed {seed} again")

    def test_scan_then_review(self):
        """The learning records a C++ scan writes are what the review reads (both sides)."""
        day = datetime.date(2026, 11, 5)
        with tempfile.TemporaryDirectory() as tmp:
            base, rec = Path(tmp) / 'base', Path(tmp) / 'rec'
            synthetic_case(5, base, rec, day)
            self.assertEqual(run_cpp(['scan', '--data-dir', base, '--now', '2026-11-05T20:00', '--inputs', rec]).returncode, 0)
            lines = [json.loads(x) for x in (nd.learn_dir(base) / 'learning.jsonl').read_text().splitlines()]
            self.assertTrue(lines and all(x['kind'] == 'nextday_pick' for x in lines))
            bars = [json.loads(x) for x in (rec / 'bars_1y_1d.jsonl').read_text().splitlines()]
            nxt = []
            for b in bars:
                if b['d'] == day.isoformat():
                    nxt.append(dict(b, d='2026-11-06', o=b['c'] * 1.02, h=b['c'] * 1.08, l=b['c'] * 0.97))
            with open(rec / 'bars_1mo_1d.jsonl', 'w') as fh:
                for b in bars + nxt:
                    fh.write(json.dumps(b) + '\n')
            compare_runs(self, base, ['review', '--day', '2026-11-06', '--inputs', rec], 'scan then review')


@built
class Recorded(unittest.TestCase):
    """$OSA_NEXTDAY_RECORDINGS/<name>/{base,rec,args.json}: scans / reviews recorded on live data."""

    def test_recordings(self):
        top = os.environ.get('OSA_NEXTDAY_RECORDINGS')
        if not top or not Path(top).is_dir():
            self.skipTest('OSA_NEXTDAY_RECORDINGS not set')
        n = 0
        for case in sorted(Path(top).iterdir()):
            if not (case / 'args.json').exists():
                continue
            args = json.loads((case / 'args.json').read_text()) + ['--inputs', case / 'rec']
            compare_runs(self, case / 'base', args, case.name)
            n += 1
        self.assertGreater(n, 0)


class Switch(unittest.TestCase):
    def test_engine(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(nd.engine(tmp, {}), ('python', 'default'))
            f = Path(tmp) / 'var' / 'osa_sip_run_cpp' / 'nextday.public'
            f.parent.mkdir(parents=True)
            f.write_text('cpp\n')
            self.assertEqual(nd.engine(tmp, {}), ('python', 'default'))     # 11/23/2026: the switch file is not read
            self.assertEqual(nd.engine(tmp, {'OSA_SIP_NEXTDAY': 'cpp'})[0], 'cpp')      # the parity hook
            self.assertEqual(nd.engine(tmp, {'OSA_SIP_NEXTDAY': 'python'}), ('python', 'OSA_SIP_NEXTDAY'))
            f.write_text('bogus')
            self.assertEqual(nd.engine(tmp, {}), ('python', 'default'))
            (f.parent / 'nextday.dev1').write_text('cpp')
            self.assertEqual(nd.engine(tmp, {'OSA_CORE': 'dev1'})[0], 'python')

    def _main(self, root, binary, extra_env=None, argv=None):
        calls = []
        env = dict(os.environ, OSA_SIP_NEXTDAY='cpp', **(extra_env or {}))
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(nd, 'CPP_BINARY', Path(binary)), \
                mock.patch.object(nd, 'scan', lambda *a, **k: calls.append('scan') or []), \
                mock.patch.object(nd, 'review', lambda *a, **k: calls.append('review') or {'reviewed': 0, 'days': 0, 'by_rule': {}}):
            rc = nd.main(argv or ['scan', '--data-dir', str(root), '--phase', 'after'])
        lines = [json.loads(x) for x in (Path(root) / 'var' / 'osa_sip_run_cpp' / 'nextday_engine.jsonl').read_text().splitlines()]
        return rc, calls, lines[-1]

    def test_fallbacks(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # missing binary
            rc, calls, line = self._main(root, root / 'none')
            self.assertEqual((rc, calls, line['ok'], line['published']), (0, ['scan'], False, 'python'))
            self.assertIn('no binary', line['error'])
            # failing binary
            bad = root / 'bad.sh'
            bad.write_text('#!/bin/sh\necho "$@" > "$(dirname "$0")/bad.args"\nexit 1\n')
            bad.chmod(0o755)
            rc, calls, line = self._main(root, bad)
            self.assertEqual((rc, calls, line['error'], line['published']), (0, ['scan'], 'exit 1', 'python'))
            self.assertEqual((root / 'bad.args').read_text().split(), ['scan', '--data-dir', str(root), '--phase', 'after'])
            # review falls back too
            rc, calls, line = self._main(root, bad, argv=['review', '--data-dir', str(root), '--day', '2026-11-09'])
            self.assertEqual((rc, calls, line['command']), (0, ['review'], 'review'))
            # timeout
            slow = root / 'slow.sh'
            slow.write_text('#!/bin/sh\nsleep 5\n')
            slow.chmod(0o755)
            rc, calls, line = self._main(root, slow, {'OSA_SIP_NEXTDAY_TIMEOUT': '0.5'})
            self.assertEqual((rc, calls, line['published']), (0, ['scan'], 'python'))
            self.assertIn('timeout', line['error'])
            # a working binary: Python's scan does not run
            good = root / 'good.sh'
            good.write_text('#!/bin/sh\nexit 0\n')
            good.chmod(0o755)
            rc, calls, line = self._main(root, good)
            self.assertEqual((rc, calls, line['ok'], line['published']), (0, [], True, 'cpp'))
            # replay is never sent to C++
            with mock.patch.dict(os.environ, {'OSA_SIP_NEXTDAY': 'cpp'}), mock.patch.object(nd, 'CPP_BINARY', bad), \
                    mock.patch.object(nd, 'replay', lambda *a, **k: {}):
                self.assertEqual(nd.main(['replay', '--data-dir', str(root), '--start', '2026-11-02', '--end', '2026-11-03']), 0)

    @built
    def test_real_binary_fails_then_python(self):
        """The real binary on a folder it cannot read (no meta.json in --inputs): exit 1, Python runs."""
        with tempfile.TemporaryDirectory() as tmp:
            r = run_cpp(['scan', '--data-dir', tmp, '--inputs', Path(tmp) / 'missing'])
            self.assertEqual(r.returncode, 1)
            self.assertIn('failed', r.stderr)
            self.assertEqual(run_cpp(['scan']).returncode, 2)
            self.assertEqual(run_cpp(['scan', '--data-dir', tmp, '--phase', 'noon']).returncode, 2)


if __name__ == '__main__':
    unittest.main()
