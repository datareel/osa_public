# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The 5 minute gainer pickup: osa_sip/fast_gainers.py (the light pass), manager.FastGainersJob (its schedule) and the
planner's gainer wake. Offline: python3 -m unittest tests.test_fast_gainers
"""

import datetime
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

import pandas as pd

os.environ['TZ'] = 'America/New_York'
time.tzset()

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from osa_sip import fast_gainers as fg  # noqa: E402
from osa_sip import manager as mgr  # noqa: E402
from osa_sip.config import Paths, Settings  # noqa: E402

THU = datetime.date(2026, 11, 5)


def at(hh, mm, day=THU):
    return mgr.at_time(day, f"{hh:02d}:{mm:02d}")


def snapshot(paths, stamp, symbols, ready=True):
    d = Path(paths.archive) / 'inputs' / stamp
    d.mkdir(parents=True)
    (d / 'manifest.json').write_text(json.dumps({'stamp': stamp, 'symbols': symbols}))
    if ready:
        (d / 'READY').write_text('ok')


class NewGainersTest(unittest.TestCase):
    ROWS = [{'Ticker': 'AAA', 'Change': 0.50}, {'Ticker': 'BBB', 'Change': 0.30}, {'Ticker': 'CCC', 'Change': 0.12},
            {'Ticker': 'DDD', 'Change': 0.08}, {'Ticker': 'EEE', 'Change': 0.25}]

    def test_top_move_and_not_analyzed(self):
        got = [r['Ticker'] for r in fg.new_gainers(self.ROWS, {'BBB'}, set(), top=20, min_move=0.10)]
        self.assertEqual(got, ['AAA', 'EEE', 'CCC'])           # biggest first, DDD under +10 %, BBB analyzed

    def test_top_cut_and_woken(self):
        got = [r['Ticker'] for r in fg.new_gainers(self.ROWS, set(), {'AAA'}, top=3, min_move=0.10)]
        self.assertEqual(got, ['BBB', 'EEE'])                  # top 3 = AAA BBB EEE; AAA woke a run already

    def test_last_run_skips_unfinished(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = Paths(Path(tmp))
            snapshot(paths, '20261105_100000', ['AAA'])
            snapshot(paths, '20261105_101500', ['BBB'], ready=False)       # still being written
            self.assertEqual(fg.last_run(Path(paths.archive) / 'inputs'), ('20261105_100000', {'AAA'}))
            self.assertEqual(fg.last_run(Path(tmp) / 'none'), ('', set()))


class GainerCutTest(unittest.TestCase):
    """One gainer cut (design rule 11/06: 40): the Python setting, proc_check's default, the C++ fallback and the fast
    pass agree; a rollback to 20 is one --daytrade-gainers in the manager's extra_args."""

    def test_one_setting(self):
        import re
        from osa_sip import proc_check
        cut = Settings().daytrade_gainers
        self.assertEqual(cut, 40)
        self.assertEqual(proc_check.DEFAULT_GAINERS, cut)
        from osa_sip import prod_bin
        header = prod_bin.prod_repo() / 'cpp' / 'osa_sip_run' / 'sip_run_select.h'      # osa_prod's C++ SIP run
        if not header.exists():
            self.skipTest(f'no osa_prod checkout ({header})')
        m = re.search(r'jnum\(st, "daytrade_gainers", (\d+)\)', header.read_text())
        self.assertEqual(int(m.group(1)), cut)

    def test_rollback_reaches_the_pass(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = dict(mgr.DEFAULT_CONFIG, extra_args=['--alpaca-gainers', '--daytrade-gainers', '20'])
            started = []
            j = mgr.FastGainersJob(cfg, '/repo', tmp, os.path.join(tmp, 'fg'), runner=started.append)
            j.tick(at(11, 0), in_window=True)
            self.assertEqual(started[0][1:5], ['--out', os.path.join(tmp, 'fg'), '--daytrade-gainers', '20'])

    def test_pass_uses_the_cut(self):
        rows = [{'Ticker': f'T{i:02d}', 'Change': 0.9 - i * 0.01} for i in range(45)]
        self.assertEqual(len(fg.new_gainers(rows, set(), set(), top=None)), 40)
        self.assertEqual(len(fg.new_gainers(rows, set(), set(), top=20)), 20)


class EstimateCutTest(unittest.TestCase):
    """History run times are scaled to today's gainer cut (20 -> 40 on 11/06: +1.24 s a name)."""

    def hist(self, cut=None, n=8, dur=140.0):
        out = []
        for k in range(1, n + 1):
            h = {'start': at(9, 0) - 86400 * k, 'duration': dur, 'profile': 'full', 'use_for_estimate': True}
            if cut is not None:
                h['gainer_cut'] = cut
            out.append(h)
        return out

    def test_manager_default_equals_settings(self):
        self.assertEqual(mgr.DEFAULT_GAINER_CUT, Settings().daytrade_gainers)

    def test_legacy_history_scaled_up(self):
        cfg = mgr.load_config()
        est = mgr.Estimator(cfg, self.hist())                  # pre-11/06 records: no gainer_cut = 20
        self.assertAlmostEqual(est.seconds('full', at(9, 0)), 140 + 20 * 1.24, places=1)
        est = mgr.Estimator(cfg, self.hist(cut=40))
        self.assertAlmostEqual(est.seconds('full', at(9, 0)), 140.0, places=1)

    def test_rollback_and_slim(self):
        cfg = mgr.load_config()
        cfg['extra_args'] = ['--daytrade-gainers', '20']
        est = mgr.Estimator(cfg, self.hist(cut=40))
        self.assertAlmostEqual(est.seconds('full', at(9, 0)), 140 - 20 * 1.24, places=1)
        cfg = mgr.load_config()                                # slim keeps its own --daytrade-gainers 5
        h = [dict(x, profile='slim') for x in self.hist()]
        self.assertAlmostEqual(mgr.Estimator(cfg, h).seconds('slim', at(9, 0)), 140.0, places=1)

    def test_pre_open_not_stopped_after_the_cut_change(self):
        """History at 20 (140 s); runs at 40 take 165 s: the pre-open run still finishes by 9:29:30."""
        cfg = mgr.load_config()
        runs = mgr.simulate(cfg, THU, lambda s, p: 165, history=self.hist(), start='09:00', end='09:31')
        pre = [r for r in runs if r['kind'] == 'pre-open']
        self.assertEqual(len(pre), 1)
        self.assertEqual(pre[0]['outcome'], 'ok')
        self.assertLessEqual(pre[0]['end'], at(9, 29) + 30)
        cfg['estimate_sec_per_gainer'] = 0                     # the old estimate: 25 s short of a run at 40
        self.assertLess(mgr.Estimator(cfg, self.hist()).seconds('full', at(9, 0)) + 20, 165)


class PassTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.paths = Paths(Path(self.tmp.name))
        self.out = Path(self.tmp.name) / 'fast_gainers'
        snapshot(self.paths, '20261105_100000', ['AAA', 'SPY'])
        self.frame = pd.DataFrame([{'Ticker': 'AAA', 'Change': 0.40, 'Price': 2.0},
                                   {'Ticker': 'NEW', 'Change': 0.35, 'Price': 1.1, 'Dollar_Volume': 900000},
                                   {'Ticker': 'LOW', 'Change': 0.04, 'Price': 5.0}])
        self.calls = []

    def tearDown(self):
        self.tmp.cleanup()

    def scan(self, settings, paths, now, phase):
        self.calls.append(phase)
        return self.frame

    def test_wake_once_per_session(self):
        now = datetime.datetime(2026, 11, 5, 10, 42)
        state = fg.run(Settings(), self.paths, now, self.out, scan=self.scan)
        self.assertEqual(state['new'], ['NEW'])
        self.assertEqual((self.calls, state['min_move']), (['regular'], 0.10))
        wake = json.loads((self.out / 'wake.json').read_text())
        self.assertEqual([r['Ticker'] for r in wake['rows']], ['NEW'])
        self.assertEqual(wake['last_run'], '20261105_100000')
        mtime = (self.out / 'wake.json').stat().st_mtime
        state = fg.run(Settings(), self.paths, now + datetime.timedelta(minutes=5), self.out, scan=self.scan)
        self.assertEqual(state['new'], [])                     # NEW woke a run already this session
        self.assertEqual((self.out / 'wake.json').stat().st_mtime, mtime)
        state = fg.run(Settings(), self.paths, datetime.datetime(2026, 11, 5, 16, 10), self.out, scan=self.scan)
        self.assertEqual(state['new'], ['NEW'])                # a new session (post) may wake for it again

    def test_no_wake_when_analyzed(self):
        self.frame = self.frame[self.frame['Ticker'] != 'NEW']
        state = fg.run(Settings(), self.paths, datetime.datetime(2026, 11, 5, 10, 42), self.out, scan=self.scan)
        self.assertEqual(state['new'], [])
        self.assertFalse((self.out / 'wake.json').exists())
        self.assertTrue((self.out / 'state.json').exists())

    def test_empty_scan(self):
        self.frame = pd.DataFrame()
        state = fg.run(Settings(), self.paths, datetime.datetime(2026, 11, 5, 5, 0), self.out, scan=self.scan)
        self.assertEqual((state['new'], state['phase']), ([], 'pre'))

    def test_failed_scan_fails_the_pass(self):
        # 11/07: the scan failed (No module named 'osa_news') and the pass logged 'no new gainer', exit 0
        ok = fg.run(Settings(), self.paths, datetime.datetime(2026, 11, 5, 10, 42), self.out, scan=self.scan)
        self.assertTrue(ok['ok'])
        self.assertEqual(ok['last_ok'], ok['at'])
        failed = pd.DataFrame()
        failed.attrs['error'] = "ModuleNotFoundError: No module named 'osa_news'"
        self.frame = failed
        with self.assertLogs('osa_sip.fast_gainers', 'ERROR'):
            with self.assertRaises(fg.ScanFailed):
                fg.run(Settings(), self.paths, datetime.datetime(2026, 11, 5, 10, 47), self.out, scan=self.scan)
        st = json.loads((self.out / 'state.json').read_text())
        self.assertEqual((st['ok'], st['last_ok']), (False, ok['last_ok']))      # the last success kept
        self.assertIn('osa_news', st['error'])
        self.assertEqual(st['woken'], ok['woken'])

    def test_main_exit_code_on_failed_scan(self):
        from unittest import mock
        failed = pd.DataFrame()
        failed.attrs['error'] = 'boom'
        with mock.patch('osa_sip.alpaca_gainers.scan', lambda *a, **k: failed):
            rc = fg.main(['--data-dir', self.tmp.name, '--out', str(self.out), '--log-level', 'CRITICAL'])
        self.assertEqual(rc, fg.EXIT_ERROR)

    def test_osa_news_importable_without_pythonpath(self):
        # the cron / manager environment: no PYTHONPATH; alpaca_gainers puts python/osa_news on sys.path itself
        import subprocess
        code = ("import sys; sys.path.insert(0, %r); import osa_sip.alpaca_gainers as a; a._news_bars(); print('ok')"
                % str(Path(__file__).resolve().parents[1]))
        env = {k: v for k, v in os.environ.items() if k != 'PYTHONPATH'}
        out = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True, env=env, cwd='/')
        self.assertEqual(out.stdout.strip(), 'ok', out.stderr)

    def test_old_days_dropped(self):
        self.out.mkdir()
        (self.out / 'state.json').write_text(json.dumps({'woken': {'2026-11-04 regular': ['NEW']}}))
        state = fg.run(Settings(), self.paths, datetime.datetime(2026, 11, 5, 10, 42), self.out, scan=self.scan)
        self.assertEqual(state['woken'], {'2026-11-05 regular': ['NEW']})


class JobTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.started = []

    def tearDown(self):
        self.tmp.cleanup()

    def job(self, **cfg):
        return mgr.FastGainersJob(dict(mgr.DEFAULT_CONFIG, **cfg), '/repo', self.tmp.name,
                                  os.path.join(self.tmp.name, 'fg'), runner=lambda argv: self.started.append(argv))

    def test_every_five_minutes_in_window(self):
        j = self.job(fast_gainers_args=['--min-move', '0.15'])
        self.assertFalse(j.tick(at(11, 0), in_window=False))
        self.assertTrue(j.tick(at(11, 0), in_window=True, last_run_start=at(10, 45)))
        self.assertEqual(self.started[0][0], '/repo/automate/osa_sip_fast_gainers.sh')
        self.assertEqual(self.started[0][-2:], ['--min-move', '0.15'])
        j.proc = None
        self.assertFalse(j.tick(at(11, 4), in_window=True, last_run_start=at(10, 45)))
        self.assertTrue(j.tick(at(11, 5), in_window=True, last_run_start=at(10, 45)))
        j.proc = None
        self.assertFalse(j.tick(at(11, 10), in_window=True, last_run_start=at(11, 8)))   # a run just scanned

    def test_off_and_wake_time(self):
        j = self.job(fast_gainers_enabled=False)
        self.assertFalse(j.tick(at(11, 0), in_window=True))
        self.assertEqual(j.wake_time(), 0.0)
        os.makedirs(j.out_dir)
        Path(j.wake_file()).write_text('{}')
        self.assertGreater(j.wake_time(), 0)


class PlannerWakeTest(unittest.TestCase):
    def planner(self):
        cfg = mgr.load_config()
        est = mgr.Estimator(cfg, [{'start': at(11, 0) - 86400 * k, 'duration': 140, 'profile': 'full',
                                   'use_for_estimate': True} for k in range(1, 9)])
        return mgr.Planner(cfg, est)

    def test_next_slot(self):
        p = self.planner()
        self.assertEqual(p.next_slot(at(11, 2)), at(11, 15))
        self.assertEqual(p.next_slot(at(3, 0)), at(4, 0))
        self.assertEqual(p.next_slot(at(9, 31)), at(9, 35))
        self.assertIsNone(p.next_slot(at(20, 5)))

    def test_wake_starts_a_run(self):
        p = self.planner()
        v = mgr.View(last_ok_start=at(11, 0), last_end=at(11, 2), last_result='ok')
        self.assertEqual(p.decide(at(11, 6), v).action, 'wait')
        v.gainer_wake = at(11, 5, ) + 30
        d = p.decide(at(11, 6), v)
        self.assertEqual((d.action, d.kind), ('start', 'gainer-wake'))
        d = p.decide(at(11, 12), v)                            # the 11:15 slot is 3 min away: wait for it
        self.assertEqual(d.action, 'wait')
        v.gainer_wake = at(10, 59)                             # older than the last good run: done
        self.assertEqual(p.decide(at(11, 6), v).action, 'wait')

    def test_cap_and_gap(self):
        p = self.planner()
        v = mgr.View(last_ok_start=at(11, 0), last_end=at(11, 2), last_result='ok', gainer_wake=at(11, 5) + 30)
        v.wake_starts = [at(11, 1)]
        d = p.decide(at(11, 6), v)                             # 5 min after the last wake run: under the 8 min gap
        self.assertEqual(d.action, 'wait')
        self.assertTrue(d.reason.startswith(mgr.WAKE_HELD + 'gap'), d.reason)
        v.wake_starts = [at(10, 10), at(10, 25), at(10, 40), at(10, 55)]
        d = p.decide(at(11, 6), v)
        self.assertTrue(d.reason.startswith(mgr.WAKE_HELD + 'cap: 4'), d.reason)
        v.wake_starts = [at(10, 0), at(10, 25), at(10, 40), at(10, 55)]   # 10:00 is over an hour ago
        self.assertEqual(p.decide(at(11, 6), v).kind, 'gainer-wake')
        d = p.decide(at(11, 12), v)
        self.assertTrue(d.reason.startswith(mgr.WAKE_HELD + 'the 11:15 cadence run'), d.reason)

    def test_simulated_cap(self):
        """A wake every 5 minutes all day: at most 4 wake runs in any hour, 8+ min apart."""
        cfg = mgr.load_config()
        events = {}
        for k in range(0, 16 * 12):
            t = at(4, 0) + k * 300 + 60
            events[t] = [lambda v, t=t: setattr(v, 'gainer_wake', t)]
        runs = mgr.simulate(cfg, THU, lambda s, p: 140, events=events)
        wakes = [r['start'] for r in runs if r['kind'] == 'gainer-wake']
        self.assertGreater(len(wakes), 10)
        self.assertTrue(all(b - a >= 8 * 60 for a, b in zip(wakes, wakes[1:])))
        self.assertTrue(all(sum(1 for w in wakes if t <= w < t + 3600) <= 4 for t in wakes))

    def test_held_log(self):
        with tempfile.TemporaryDirectory() as tmp:
            j = mgr.FastGainersJob(dict(mgr.DEFAULT_CONFIG), '/repo', tmp, os.path.join(tmp, 'fg'),
                                   runner=lambda argv: None)
            os.makedirs(j.out_dir)
            Path(j.wake_file()).write_text(json.dumps({'rows': [{'Ticker': 'NEW', 'Change': 0.31}]}))
            with self.assertLogs('osa_sip.manager', 'INFO') as logs:
                j.note_held(at(11, 6), 'gap: last wake run at 11:01, 8 min apart')
                j.note_held(at(11, 6) + 2, 'gap: last wake run at 11:01, 8 min apart')       # once per wake + reason
                j.note_held(at(11, 9), 'cap: 4 wake runs in the last hour (max 4), next at 11:40')
            self.assertEqual(len(logs.output), 2)
            self.assertIn('NEW +31%', logs.output[0])
            held = [json.loads(x) for x in Path(j.out_dir, 'held.jsonl').read_text().splitlines()]
            self.assertEqual([h['reason'][:3] for h in held], ['gap', 'cap'])
            self.assertEqual(held[0]['rows'], [{'Ticker': 'NEW', 'Change': 0.31}])

    def test_wake_respects_the_open(self):
        p = self.planner()
        v = mgr.View(last_ok_start=at(9, 0), last_end=at(9, 3), last_result='ok', gainer_wake=at(9, 23))
        d = p.decide(at(9, 24), v)                             # the pre-open run (done by 9:29:30) comes first
        self.assertNotEqual(d.kind, 'gainer-wake')

    def test_simulated_day(self):
        """A wake at 12:05 and 13:20 adds two runs to the 15 minute midday cadence, nothing else moves."""
        cfg = mgr.load_config()
        base = mgr.simulate(cfg, THU, lambda s, p: 140)
        def wake(t):
            def set_wake(v):
                v.gainer_wake = t
            return set_wake
        events = {at(12, 5): [wake(at(12, 5))], at(13, 20): [wake(at(13, 20))]}
        runs = mgr.simulate(cfg, THU, lambda s, p: 140, events=events)
        kinds = [r['kind'] for r in runs]
        self.assertEqual(kinds.count('gainer-wake'), 2)
        self.assertEqual(len(runs), len(base) + 2)
        woke = [datetime.datetime.fromtimestamp(r['start']).strftime('%H:%M') for r in runs if r['kind'] == 'gainer-wake']
        self.assertEqual(woke, ['12:05', '13:20'])


if __name__ == '__main__':
    unittest.main()
