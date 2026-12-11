# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Offline tests of the C++ regression fits (cpp/bin/osa_regression_fit) against the Python fits, which stay the
reference: python3 -m unittest tests.test_regression_cpp (from python/osa_sip). Skipped when the binary is
not built (cmake --build cpp/build --target osa_regression_fit).

  fixtures     seeded random inputs (NaN and string features, missing scores, partial fills, re-entries,
               open positions, every entry type, broker errors): the C++ file byte for byte the Python one
  shadow       writes only var/osa_regression_cpp/<model>/, the compare matches, the reports are equal
  live         the cut-over writes the live file that store.read / apply read; OSA_REGRESSION=off still off
  failure      a fit that fails (a ledger record without an event) leaves the last good corrections untouched
  real data    a read-only copy of ~/osa_data's inputs (scratch), and the last real fits replayed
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

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from osa_sip.regression import apply, cpp_replay, cpp_shadow, store  # noqa: E402

REPO = HERE.parents[2]
from osa_sip import prod_bin  # noqa: E402
BIN = prod_bin.prod_bin('osa_regression_fit')
REAL = Path(os.path.expanduser('~/osa_data'))
NOW = '2026-11-04T21:00:00-05:00'
built = unittest.skipUnless(os.access(BIN, os.X_OK), f"{BIN} not built")


def run(*args, check=True):
    r = subprocess.run([str(BIN), *map(str, args)], capture_output=True, text=True, timeout=120)
    if check and r.returncode != 0:
        raise AssertionError(f"osa_regression_fit {args}: exit {r.returncode}\n{r.stderr}")
    return r


def cpp_dry(model, data, now=NOW):
    r = run('--model', model, '--data', data, '--no-snapshot', '--dry-run', '--now', now)
    return r.stdout.rsplit('\n', 2)[0]


def py_text(model, data, now=NOW):
    t = store.aware(datetime.datetime.fromisoformat(now))
    doc = cpp_shadow.python_fit(model, data, t)
    return json.dumps({'schema': store.SCHEMA, 'model': model, 'host': store.host(), **doc},
                      indent=1, sort_keys=True, default=str)


# ---------------------------------------------------------------- fixtures
TICKERS = [f"T{i}" for i in range(14)] + ['abc', 'XLAB']
DAYS = [f"2026-10-{d:02d}" for d in range(1, 31)] + [f"2026-11-{d:02d}" for d in range(1, 5)]


def learning_lines(rng, n_days):
    out = []
    for day in DAYS[-n_days:]:
        for rank, t in enumerate(rng.sample(TICKERS, rng.randint(3, 10)), 1):
            f = {'Day_Trade_Score': round(rng.uniform(20, 95), 1), 'Collapse_Risk': rng.choice(['High', 'Low', 'Moderate']),
                 'Warning_Count': rng.randint(0, 4), 'RVOL': rng.choice([round(rng.uniform(0, 300), 4), 0, -1, None]),
                 'ATR_Pct': round(rng.uniform(0, 0.4), 4), 'Runup_P70': round(rng.uniform(0, 0.3), 4),
                 'Gain_To_Peak_Pct': round(rng.uniform(0, 3), 4), 'Reward_Risk': rng.choice([round(rng.uniform(0, 5), 2), '2.5']),
                 'AH_Change': rng.choice([round(rng.uniform(-0.1, 0.1), 4), float('nan')]),
                 'PM_Change': rng.choice([round(rng.uniform(-0.1, 0.3), 4), None]),
                 'Earnings_Timing': float('nan')}
            if rng.random() < 0.3:
                f['Regression_Adj'] = round(rng.uniform(-5, 3), 1)
            entered = rng.random() < 0.7
            net = round(rng.uniform(-0.08, 0.15), 4) if entered else None
            r = {'session_day': day, 'ticker': t, 'rank': rank, 'features': f, 'entered': entered, 'net_pct': net,
                 'targets_hit': rng.randint(0, 4) if entered else 0, 'stopped': entered and rng.random() < 0.3,
                 'predicted_score': rng.choice([f['Day_Trade_Score'], None, float('nan')])}
            out.append(json.dumps(r))
    out.insert(3, '{"torn": ')
    out.append('')
    return out


def session_scores(rng, n_days):
    days = {}
    for day in DAYS[-n_days:]:
        sessions = {}
        for phase in ('night', 'pre', 'regular', 'post'):
            trades = []
            for t in rng.sample(TICKERS, rng.randint(0, 8)):
                e = rng.random() < 0.7
                trades.append({'Ticker': t, 'Entered': e, 'Net_Pct': round(rng.uniform(-0.1, 0.12), 4) if e else None,
                               'Targets_Hit': rng.choice([0, 1, 2, 3.0]), 'Stopped': e and rng.random() < 0.4})
            sessions[phase] = {'phase': phase, 'status': rng.choice(['final', 'final', 'live']), 'trades': trades,
                               'updated': f"{day} 20:12"}
        days[day] = {'day': day, 'sessions': sessions}
    return {'days': days, 'updated': 'x'}


def stamp(day, minutes):
    return f"{day}T{minutes // 60:02d}:{minutes % 60:02d}:{(minutes * 7) % 60:02d}"


def ledger_lines(rng, day):
    out, oid = [], 0
    fill = rng.choice([0.2, 0.75])
    times = sorted(rng.randint(3 * 60, 21 * 60) for _ in range(rng.randint(2, 40)))
    for m in times:
        t = rng.choice(TICKERS)
        kind = rng.random()
        if kind < 0.15:
            out.append({'time': stamp(day, m), 'event': 'entry_mode', 'ticker': t, 'mode': 'limit',
                        'reads': {'Entry_State': rng.choice(['List runner x', 'Runner pullback', 'Plan (list runner: a)', ''])}})
        elif kind < 0.3:
            ev = rng.choice(['entry_levels', 'news_entry', 'slot_entry'])
            r = {'time': stamp(day, m), 'event': ev, 'ticker': t}
            if ev == 'entry_levels':
                r.update(rng.choice([{}, {'entry_type': 'candle'}, {'model': 'runner_hod'}, {'model': 'candle'},
                                     {'model': 'china_timing'}, {'levels': {'Model': 'runner_hod'}}]))
            elif ev == 'news_entry':
                r.update(rng.choice([{'book': 'news'}, {}, {'night': True}]))
            else:
                r['slot'] = rng.choice(['surge', 'news'])
            out.append(r)
        elif kind < 0.4:
            out.append({'time': stamp(day, m), 'event': 'error',
                        'message': rng.choice(['HTTP 400 Code: ORDER_REJECTED x', 'Connection reset', 'odd', 'Code: x Code: AB_C'])})
        else:
            oid += 1
            cid = f"{day}-{oid}"
            qty = rng.choice([10, 25, 100])
            buy = round(rng.uniform(1, 30), 2)
            out.append({'time': stamp(day, m), 'event': 'placed', 'order_id': oid,
                        'intent': {'client_order_id': cid, 'ticker': t, 'side': 'BUY', 'purpose': 'entry',
                                   'order_type': 'LIMIT', 'leg': 'e', 'quantity': qty, 'limit_price': buy}})
            if rng.random() < fill:
                part = rng.choice([qty, qty // 2])
                out.append({'time': stamp(day, m + 1), 'event': 'status', 'client_order_id': cid,
                            'status': 'PARTIAL_FILLED', 'filled_qty': part, 'filled_price': buy})
                if part < qty and rng.random() < 0.5:
                    out.append({'time': stamp(day, m + 2), 'event': 'status', 'client_order_id': cid,
                                'status': 'FILLED', 'filled_qty': float(qty), 'filled_price': buy})
                    part = qty
                if rng.random() < 0.8:
                    oid += 1
                    sid = f"{day}-{oid}"
                    out.append({'time': stamp(day, m + 3), 'event': 'placed', 'order_id': oid,
                                'intent': {'client_order_id': sid, 'ticker': t, 'side': 'SELL', 'purpose': 'exit',
                                           'order_type': 'LIMIT', 'leg': 'x1t', 'quantity': part, 'limit_price': buy}})
                    sold = rng.choice([part, part, part // 2])
                    out.append({'time': stamp(day, m + 4), 'event': 'status', 'client_order_id': sid,
                                'status': 'FILLED', 'filled_qty': str(sold),
                                'filled_price': round(buy * rng.uniform(0.9, 1.12), 4)})
    lines = [json.dumps(r) for r in out]
    lines.append('{"time": "x", "ev')                  # a torn last line
    return lines


def make_data(root: Path, seed: int, live_mode=True):
    rng = random.Random(seed)
    v = root / 'screeners' / 'sip' / 'validation'
    v.mkdir(parents=True, exist_ok=True)
    (v / 'learning.jsonl').write_text('\n'.join(learning_lines(rng, rng.randint(1, 34))), encoding='utf-8')
    (v / 'sip_session_scores.json').write_text(json.dumps(session_scores(rng, rng.randint(0, 34))), encoding='utf-8')
    for mode in ('paper', 'live') if live_mode else ('paper',):
        d = root / 'trading' / 'webull' / mode
        d.mkdir(parents=True, exist_ok=True)
        if mode == 'live' and seed % 3 == 0:
            continue                                    # an empty live folder: days 0, phases present
        for day in rng.sample(DAYS, rng.randint(1, 34)):
            (d / f"{day}.jsonl").write_text('\n'.join(ledger_lines(rng, day)) + '\n', encoding='utf-8')
        (d / 'manual.jsonl').write_text('{"event": "x"}\n', encoding='utf-8')
    return root


class Scratch(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()


@built
class FixtureParityTests(Scratch):
    def test_sip_fits_byte_for_byte(self):
        for seed in range(40):
            with self.subTest(seed=seed):
                data = make_data(self.root / f"s{seed}", seed)
                self.assertEqual(cpp_dry('sip', data), py_text('sip', data))

    def test_trader_fits_byte_for_byte(self):
        for seed in range(40):
            with self.subTest(seed=seed):
                data = make_data(self.root / f"t{seed}", seed, live_mode=seed % 2 == 0)
                self.assertEqual(cpp_dry('sip_trader', data), py_text('sip_trader', data))

    def test_feature_regression_active(self):
        # 30+ entered picks: the ridge regression's coefficients become points
        data = make_data(self.root / 'big', 5)
        rng = random.Random(9)
        (data / 'screeners/sip/validation/learning.jsonl').write_text('\n'.join(learning_lines(rng, 30)), encoding='utf-8')
        doc = json.loads(cpp_dry('sip', data))
        self.assertTrue(doc['phases']['regular']['features_active'])
        self.assertEqual(cpp_dry('sip', data), py_text('sip', data))

    def test_missed_winners_raise_the_buy_limits(self):
        day = '2026-11-03'
        v = self.root / 'screeners' / 'sip' / 'validation'
        v.mkdir(parents=True)
        trades = [{'Ticker': f"M{i}", 'Entered': True, 'Net_Pct': 0.05 + i / 1000, 'Targets_Hit': 1, 'Stopped': False}
                  for i in range(12)]
        (v / 'sip_session_scores.json').write_text(json.dumps(
            {'days': {day: {'sessions': {'pre': {'status': 'final', 'trades': trades}}}}}))
        lines = [json.dumps({'time': f"{day}T05:{i:02d}:00", 'event': 'placed',
                             'intent': {'client_order_id': f"c{i}", 'ticker': f"m{i}", 'side': 'BUY', 'purpose': 'entry',
                                        'order_type': 'LIMIT'}}) for i in range(12)]
        d = self.root / 'trading' / 'webull' / 'paper'
        d.mkdir(parents=True)
        (d / f"{day}.jsonl").write_text('\n'.join(lines) + '\n')
        doc = json.loads(cpp_dry('sip_trader', self.root))
        self.assertEqual(doc['apis']['webull']['paper']['phases']['pre']['entry_offset_pct'], 0.5)
        self.assertEqual(cpp_dry('sip_trader', self.root), py_text('sip_trader', self.root))

    def test_empty_and_missing_inputs(self):
        for model in ('sip', 'sip_trader'):
            self.assertEqual(cpp_dry(model, self.root), py_text(model, self.root))

    def test_times_carry_their_zone(self):
        data = make_data(self.root / 'tz', 1)
        for now in ('2026-11-05T02:00:00+00:00', '2026-11-04T21:00:00-05:00', '2026-07-01T09:30:00'):
            self.assertEqual(cpp_dry('sip', data, now), py_text('sip', data, now))
        doc = json.loads(cpp_dry('sip', data, '2026-07-01T09:30:00'))
        self.assertRegex(doc['generated'], r'[+-]\d\d:\d\d$')


@built
class ShadowTests(Scratch):
    def test_shadow_writes_only_its_folder_and_matches(self):
        data = make_data(self.root, 3)
        for model in ('sip', 'sip_trader'):
            run('--model', model, '--data', data)
            self.assertFalse((data / 'var' / 'osa_regression').exists())
            self.assertFalse((data / 'proc').exists())
            sd = cpp_shadow.shadow_dir(model, data)
            self.assertTrue((sd / 'corrections.json').exists())
            self.assertTrue((sd / 'report' / f"{model}_regression.html").exists())
            self.assertTrue(list((sd / 'history').glob('*.json')))
            res = cpp_shadow.compare(model, data)
            self.assertTrue(res['match'], res)
            self.assertTrue(res['bytes_equal'])
            self.assertIn('match', (sd / 'compare.txt').read_text())
            self.assertEqual(len((sd / 'parity.jsonl').read_text().splitlines()), 1)

    def test_compare_reports_a_difference(self):
        data = make_data(self.root, 4)
        run('--model', 'sip', '--data', data)
        p = cpp_shadow.shadow_dir('sip', data) / 'corrections.json'
        doc = json.loads(p.read_text())
        doc['phases']['regular']['score_offset'] += 0.01
        p.write_text(json.dumps(doc, indent=1, sort_keys=True))
        res = cpp_shadow.compare('sip', data)
        self.assertFalse(res['match'])
        self.assertTrue(any(d['path'] == 'phases.regular.score_offset' for d in res['differences']))

    def test_snapshot_refuses_a_foreign_folder(self):
        data = make_data(self.root / 'd', 2)
        foreign = self.root / 'mine'
        foreign.mkdir()
        (foreign / 'keep.txt').write_text('x')
        r = run('--model', 'sip', '--data', data, '--snapshot', foreign, check=False)
        self.assertEqual(r.returncode, 2)
        self.assertTrue((foreign / 'keep.txt').exists())

    def test_switch(self):
        self.assertEqual(cpp_shadow.engine('sip', self.root, env={})[0], 'python')
        f = self.root / 'var' / 'osa_regression_cpp' / 'fit.sip'
        f.parent.mkdir(parents=True)
        f.write_text('cpp\n')
        self.assertEqual(cpp_shadow.engine('sip', self.root, env={})[0], 'python')   # 11/23/2026: no switch file
        self.assertEqual(cpp_shadow.engine('sip', self.root, env={'OSA_REGRESSION_FIT': 'cpp'})[0], 'cpp')
        self.assertEqual(cpp_shadow.engine('sip_trader', self.root, env={})[0], 'python')
        self.assertEqual(cpp_shadow.engine('sip', self.root, env={'OSA_REGRESSION_FIT': 'python'})[0], 'python')
        self.assertFalse(cpp_shadow.parked(self.root, env={}))
        self.assertTrue(cpp_shadow.parked(self.root, env={'OSA_REGRESSION_SHADOW': 'off'}))


@built
class LiveTests(Scratch):
    def test_live_file_is_read_and_applied(self):
        data = make_data(self.root, 7)
        for model in ('sip', 'sip_trader'):
            run('--model', model, '--data', data, '--live')
            doc, why = store.read(model, data)
            self.assertEqual(why, '')
            self.assertEqual(doc['model'], model)
            self.assertTrue((data / 'proc' / 'admin' / 'osa_regression' / f"{model}_regression.html").exists())
            self.assertTrue((cpp_shadow.shadow_dir(model, data) / 'corrections.json').exists())
            self.assertTrue(cpp_shadow.compare(model, data)['match'])
        self.assertTrue(apply.sip_corrections(data, env={}))
        self.assertEqual(apply.sip_corrections(data, env={'OSA_REGRESSION': 'off'}), {})
        self.assertIn('off', apply.trader_corrections(data, 'paper', env={'OSA_REGRESSION': 'off'}).source)
        c = apply.trader_corrections(data, 'live', env={})
        for p in c.phases.values():                     # live without its own trades: risk-reducing parts only
            self.assertEqual(p.entry_offset_pct, 0.0)
            self.assertLessEqual(p.size_factor, 1.0)
            self.assertGreaterEqual(p.floor_raise, 0.0)

    def test_failed_fit_leaves_the_last_good_file(self):
        data = make_data(self.root, 8)
        run('--model', 'sip_trader', '--data', data, '--live')
        live = store.corrections_file('sip_trader', data)
        before = live.read_bytes()
        mtime = live.stat().st_mtime_ns
        bad = data / 'trading' / 'webull' / 'paper' / '2026-11-05.jsonl'
        bad.write_text('{"time": "2026-11-05T09:40:00", "no_event": 1}\n')
        r = run('--model', 'sip_trader', '--data', data, '--live', '--now', '2026-11-05T10:00:00-05:00', check=False)
        self.assertEqual(r.returncode, 2)
        self.assertEqual(live.read_bytes(), before)
        self.assertEqual(live.stat().st_mtime_ns, mtime)
        with self.assertRaises(KeyError):               # the Python fit refuses the same ledger
            cpp_shadow.python_fit('sip_trader', data, datetime.datetime.now().astimezone())
        last = json.loads((cpp_shadow.shadow_dir('sip_trader', data) / 'last_fit.json').read_text())
        self.assertEqual(last['rc'], 2)

    def test_history_kept_and_named(self):
        data = make_data(self.root, 9)
        run('--model', 'sip', '--data', data, '--live', '--now', '2026-11-04T09:05:07-05:00')
        self.assertTrue((store.model_dir('sip', data) / 'history' / '20261104_090507.json').exists())


def gate(data, model, extra_env=None):
    """automate/osa_sip_regression.sh fit with the switch at cpp (the gated cut-over), on a scratch data folder."""
    env = {k: v for k, v in os.environ.items() if not k.startswith('OSA')}
    env.update({'OSA_PUBLIC_REPO': str(REPO), 'OSAdata': str(data), 'OSA_REGRESSION_FIT': 'cpp',
                'OSA_PYTHON': sys.executable, 'APCA_API_KEY_ID': 'test-not-a-key', 'TZ': 'America/New_York'})
    env.update(extra_env or {})
    return subprocess.run(['bash', str(REPO / 'automate' / 'osa_sip_regression.sh'), 'fit', '--model', model],
                          capture_output=True, text=True, timeout=300, env=env)


def gate_lines(data):
    f = Path(data) / 'var' / 'osa_regression_cpp' / 'fit_gate.jsonl'
    return [json.loads(x) for x in f.read_text().splitlines()] if f.exists() else []


@built
class GateTests(Scratch):
    """osa_prod's osa_regression_fit --from-snapshot, and osa_public's wrapper (Python fit only since 11/23/2026)."""

    def test_from_snapshot_fits_the_snapshot_as_it_is(self):
        data = make_data(self.root, 11)
        run('--model', 'sip', '--data', data, '--now', NOW)
        sd = cpp_shadow.shadow_dir('sip', data)
        shadow = (sd / 'corrections.json').read_bytes()
        make_data(self.root, 12)                        # the inputs change after the shadow fit
        run('--model', 'sip', '--data', data, '--live', '--from-snapshot', sd / 'snapshot', '--now', NOW)
        self.assertEqual(store.corrections_file('sip', data).read_bytes(), shadow)
        r = run('--model', 'sip', '--data', data, '--live', '--from-snapshot', self.root / 'nope', check=False)
        self.assertEqual(r.returncode, 64)

    def test_the_wrapper_always_fits_in_python(self):
        """11/23/2026: osa_sip_regression.sh fit runs the Python fit only, whatever OSA_REGRESSION_FIT / fit.<model>
        / OSA_REGRESSION_FIT_CHECK say: no C++ live fit, no gate record, no C++ shadow fit after it."""
        data = make_data(self.root, 13)
        (data / 'var' / 'osa_regression_cpp').mkdir(parents=True, exist_ok=True)
        (data / 'var' / 'osa_regression_cpp' / 'fit.sip').write_text('cpp\n')
        for model, extra in (('sip', {}), ('sip_trader', {'OSA_REGRESSION_FIT_CHECK': 'off'})):
            r = gate(data, model, extra)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertTrue(r.stdout.strip().splitlines()[-1].startswith(f"{model} fit"), r.stdout)
            self.assertEqual(gate_lines(data), [])
            self.assertFalse((cpp_shadow.shadow_dir(model, data) / 'corrections.json').exists())
            doc, why = store.read(model, data)
            self.assertEqual(why, '')


@built
@unittest.skipUnless((REAL / 'screeners' / 'sip' / 'validation' / 'learning.jsonl').exists(), 'no ~/osa_data')
class RealDataTests(Scratch):
    def copy_inputs(self):
        """The fits' inputs only (validation files, dated ledgers), read-only from ~/osa_data."""
        v = self.root / 'screeners' / 'sip' / 'validation'
        v.mkdir(parents=True)
        for name in ('learning.jsonl', 'sip_session_scores.json'):
            if (REAL / 'screeners' / 'sip' / 'validation' / name).exists():
                shutil.copy2(REAL / 'screeners' / 'sip' / 'validation' / name, v / name)
        for mode in ('paper', 'live'):
            src = REAL / 'trading' / 'webull' / mode
            if src.is_dir():
                (self.root / 'trading' / 'webull' / mode).mkdir(parents=True)
                for p in src.glob('20*.jsonl'):
                    shutil.copy2(p, self.root / 'trading' / 'webull' / mode / p.name)
        return self.root

    def test_real_inputs_byte_for_byte(self):
        data = self.copy_inputs()
        for model in ('sip', 'sip_trader'):
            self.assertEqual(cpp_dry(model, data), py_text(model, data))

    def test_real_fits_replayed(self):
        res = cpp_replay.replay(REAL, self.root / 'scratch', str(BIN), last=int(os.environ.get('OSA_REPLAY_LAST', 15)),
                                log=lambda *_: None)
        for model, c in res.items():
            self.assertEqual(c['port_differences'], [], model)
            self.assertEqual(c['cpp_eq_python'], c['fits'], model)
            self.assertEqual(c['cpp_eq_real'], c['python_eq_real'], model)


if __name__ == '__main__':
    unittest.main()
