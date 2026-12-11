# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Hot reload (osa_sip/hot_reload.py): parameters changed while the processes run are picked up at the next cycle /
tick with no restart, a bad file keeps the last good one, and osa_param_check says HOT or RESTART NEEDED.
python3 -m unittest tests.test_hot_reload (run from python/osa_sip). Offline: temp data folders, a virtual broker,
fake child processes; never the real ~/osa_data.
"""

import datetime
import io
import json
import os
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

os.environ['TZ'] = 'America/New_York'
time.tzset()

import pandas as pd  # noqa: E402

from osa_sip import hot_reload as hr  # noqa: E402
from osa_sip import manager as sipm  # noqa: E402
from osa_sip import toxicity  # noqa: E402
from osa_sip import trader_manager as tm  # noqa: E402
from osa_sip.broker import cli as trader_cli  # noqa: E402
from osa_sip.broker import pre_buy  # noqa: E402
from osa_sip.broker.settings import TradePaths  # noqa: E402

DAY = datetime.date(2026, 10, 29)        # a Thursday


def at(hhmm, day=DAY):
    h, m = (int(x) for x in hhmm.split(':'))
    return datetime.datetime.combine(day, datetime.time(h, m))


def write(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    text = data if isinstance(data, str) else json.dumps(data, indent=1)
    path.write_text(text)
    st = path.stat()                     # a fresh mtime even within the same clock tick
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))


class TraderCyclesTests(unittest.TestCase):
    """Consecutive trader cycles in ONE process (as the persistent fast worker runs its passes): a change to the
    trading profile between two cycles is applied by the second, with no restart."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        reports = self.root / 'screeners' / 'sip' / 'reports'
        reports.mkdir(parents=True)
        pd.DataFrame([{'Ticker': 'ABC', 'Session_Day': DAY.isoformat(), 'Day_Trade_Score': 80}]) \
            .to_csv(reports / 'sip_daytrade_top10.csv', index=False)
        self.profile = TradePaths(self.root).mode_settings_file('virtual')
        self.seen = []
        real = trader_cli.Trader
        seen = self.seen

        class Spy(real):
            def __init__(self, mode, settings, *a, **kw):
                seen.append(settings)
                super().__init__(mode, settings, *a, **kw)
        self.patch = mock.patch.object(trader_cli, 'Trader', Spy)
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        self.tmp.cleanup()

    def cycle(self, hhmm):
        out = io.StringIO()
        with redirect_stdout(out):
            rc = trader_cli.main(['cycle', '--mode', 'virtual', '--data-dir', str(self.root), '--log-level', 'ERROR'],
                                 env={}, gate=lambda c, m: (True, ''), bars_loader=lambda s: None,
                                 clock=lambda: at(hhmm))
        return rc, out.getvalue()

    def test_quota_toxicity_and_stop_settings_apply_at_the_next_cycle(self):
        write(self.profile, {'personal_quota_regular_target': 25, 'tox_points_cap_5m': 10.0, 'min_stop_pct': 0.0,
                             'pre_buy_profiles': {}})
        rc, out = self.cycle('10:02')
        self.assertEqual(rc, 0, out)
        s1 = self.seen[-1]
        self.assertEqual((s1.personal_quota_regular_target, s1.min_stop_pct), (25, 0.0))
        self.assertEqual(toxicity.points_from(s1)['cap_5m'], 10.0)
        # the edit, mid-run (the same process: no restart)
        write(self.profile, {'personal_quota_regular_target': 12, 'tox_points_cap_5m': 35.0, 'min_stop_pct': 2.5,
                             'pre_buy_profiles': {'runner': {'weights': {'align': 45}}}})
        rc, out = self.cycle('10:07')
        self.assertEqual(rc, 0, out)
        s2 = self.seen[-1]
        self.assertEqual(s2.personal_quota_regular_target, 12)                   # a quota setting
        self.assertEqual(toxicity.points_from(s2)['cap_5m'], 35.0)            # a toxicity weight
        self.assertEqual(s2.min_stop_pct, 2.5)                                # a stop setting
        self.assertEqual(pre_buy.profiles(s2.pre_buy_profiles)['runner']['weights']['align'], 45)   # a grid weight
        # the record says what changed, old -> new, and which process applied it
        recs = [r for r in hr.read_records(self.root) if r['source'] == 'trade_settings']
        last = recs[-1]
        self.assertTrue(last['ok'])
        self.assertEqual(last['pid'], os.getpid())
        self.assertEqual(last['process'], 'trader cycle (virtual)')
        self.assertEqual(last['changed']['personal_quota_regular_target'], [25, 12])
        self.assertEqual(last['changed']['tox_points_cap_5m'], [10.0, 35.0])
        self.assertEqual(last['changed']['min_stop_pct'], [0.0, 2.5])
        self.assertEqual(last['sha'], hr.file_sha(self.profile))

    def test_a_broken_edit_keeps_the_last_good_profile(self):
        write(self.profile, {'min_stop_pct': 1.5})
        self.assertEqual(self.cycle('10:02')[0], 0)
        write(self.profile, {'min_stop_pct': -3.0})                           # out of the catalog's range
        rc, out = self.cycle('10:07')
        self.assertEqual(rc, 0, out)                                          # the cycle still runs (exits managed)
        self.assertEqual(self.seen[-1].min_stop_pct, 1.5)                     # on the last good profile
        bad = hr.read_records(self.root)[-1]
        self.assertFalse(bad['ok'])
        self.assertIn('min_stop_pct', bad['error'])
        write(self.profile, {'personal_quota_force_until': '18:00'})             # refused by TradeSettings
        self.assertEqual(self.cycle('10:09')[0], 0)
        self.assertEqual(self.seen[-1].min_stop_pct, 1.5)
        write(self.profile, '{not json')
        self.assertEqual(self.cycle('10:12')[0], 0)
        self.assertEqual(self.seen[-1].min_stop_pct, 1.5)

    def test_no_last_good_copy_the_error_stands(self):
        write(self.profile, {'personal_quota_force_until': '18:00'})
        rc, out = self.cycle('10:02')
        self.assertEqual(rc, 2)
        self.assertIn('personal_quota_force_until', out)

    def test_an_unknown_key_warns_and_a_version_is_recorded(self):
        write(self.profile, {'params_version': 7, 'min_stop_pct': 1.0, 'a_setting_from_a_newer_version': True})
        with self.assertLogs('osa_sip.broker', 'WARNING') as logs:
            rc, out = self.cycle('10:02')
        self.assertEqual(rc, 0, out)
        self.assertIn('a_setting_from_a_newer_version', '\n'.join(logs.output))
        self.assertEqual((self.seen[-1].params_version, self.seen[-1].min_stop_pct), (7, 1.0))
        self.assertEqual(hr.read_records(self.root)[-1]['values']['params_version'], 7)


class Child:
    def __init__(self):
        self.pid = 4242

    def poll(self):
        return 0


class TraderManagerLoopTests(unittest.TestCase):
    """A running trader manager loop (tick after tick, one TraderManager object): its config and the core's on / off
    flag are applied on the next tick."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.main = os.path.join(self.tmp.name, 'main')
        self.core = os.path.join(self.main, 'cores', 'personal')
        os.makedirs(os.path.join(self.core, 'var'))
        self.files = sipm.Files(os.path.join(self.core, 'var', 'osa_sip_trader_manager', 'virtual'))
        self.files.create()
        self.config = os.path.join(self.tmp.name, 'config.json')
        write(self.config, {'fast_sec': 30})
        self.now = at('03:00').timestamp()
        self.env = mock.patch.dict(os.environ, {'OSA_CORE': 'personal', 'OSA_CORE_MAIN_DATA': self.main,
                                                'OSA_DEV_DATA': self.main})       # DEV's cores: main/cores here
        self.env.start()
        with mock.patch.object(tm.registry, 'resolve', side_effect=tm.registry.CoreError('test')):
            self.mgr = tm.TraderManager(self.files, 'virtual', config_path=self.config, repo=self.tmp.name,
                                        log_dir=os.path.join(self.tmp.name, 'logs'), data=self.core,
                                        clock=lambda: self.now, launcher=lambda argv, out: Child(),
                                        gate_runner=lambda argv: 0)

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def tick(self, n=1):
        for _ in range(n):
            self.mgr.tick(self.now)
            self.now += 1

    def test_config_change_applies_on_the_next_tick(self):
        self.tick()
        self.assertEqual(self.mgr.config['fast_sec'], 30)
        write(self.config, {'fast_sec': 12, 'cycle_min': 10})
        self.tick()
        self.assertEqual(self.mgr.config['fast_sec'], 12)
        self.assertEqual(self.mgr.schedule.c['cycle_min'], 10)
        rec = hr.read_records(self.core)[-1]
        self.assertEqual(rec['changed']['fast_sec'], [30, 12])
        self.assertEqual(rec['process'], 'trader_manager:virtual')

    def test_a_bad_config_keeps_the_last_good(self):
        write(self.config, {'fast_sec': 20})
        self.tick()
        write(self.config, {'fast_sec': 5, 'not_a_setting': 1})
        with self.assertLogs('osa_sip.trader_manager', 'ERROR') as logs:
            self.tick()
        self.assertEqual(self.mgr.config['fast_sec'], 20)
        self.assertIn('NOT reloaded', '\n'.join(logs.output))
        self.assertFalse(hr.read_records(self.core)[-1]['ok'])

    def test_the_core_off_flag_stops_the_manager_on_the_next_tick(self):
        self.tick(3)
        self.assertFalse(self.mgr.stop_requested)
        off = os.path.join(self.core, 'var', 'managers.off')
        with open(off, 'w') as handle:
            handle.write('off\n')
        self.tick()
        self.assertTrue(self.mgr.stop_requested)

    def test_news_overnight_is_reread_when_the_profile_changes(self):
        mgr = tm.TraderManager(self.files, 'paper', config_path=self.config, repo=self.tmp.name,
                               log_dir=os.path.join(self.tmp.name, 'logs'), data=self.core, clock=lambda: self.now,
                               launcher=lambda argv, out: Child(), gate_runner=lambda argv: 0)
        profile = TradePaths(Path(self.core)).mode_settings_file('paper')
        write(profile, {'news_overnight': False})
        self.assertFalse(mgr.night_wanted(self.now))
        write(profile, {'news_overnight': True})
        self.assertTrue(mgr.night_wanted(self.now + 1))       # no 60 s timer any more
        write(profile, '{broken')
        self.assertTrue(mgr.night_wanted(self.now + 2))       # the last good answer


class DevCoresOnOffTests(unittest.TestCase):
    def test_removing_the_off_flag_starts_the_core_within_a_tick(self):
        from osa_sip.cores import registry
        with tempfile.TemporaryDirectory() as main, mock.patch.dict(os.environ, {'OSA_DEV_DATA': main}):
            registry.init_core(main, 'personal', owner='t')
            m = registry.manifest_path(main, 'personal')
            data = json.loads(Path(m).read_text())
            data['node'] = 'here'
            write(m, data)
            off = os.path.join(main, 'cores', 'personal', 'var', 'managers.off')
            write(off, 'off')
            started = []
            dc = sipm.DevCores('trader', main, os.path.join(main, 'logs'), interval=0,
                               runner=lambda argv, env: started.append(argv), node='here')
            dc.tick(1.0, main)
            self.assertEqual(started, [])
            os.unlink(off)
            dc.tick(2.0, main)
            self.assertEqual(len(started), 1)


class ParamCheckTests(unittest.TestCase):
    """osa_param_check.sh: valid / invalid, HOT / RESTART NEEDED, and the picked-up confirmation."""

    def setUp(self):
        from osa_sip.cores import registry
        self.tmp = tempfile.TemporaryDirectory()
        self.main = self.tmp.name
        _dev = mock.patch.dict(os.environ, {'OSA_DEV_DATA': self.main})    # DEV's cores: main/cores here
        _dev.start()
        self.addCleanup(_dev.stop)
        registry.init_core(self.main, 'personal', owner='t')
        self.core = os.path.join(self.main, 'cores', 'personal')
        self.profile = os.path.join(self.core, 'trading', 'trade_settings_paper.json')
        write(self.profile, {'personal_quota_regular_target': 25})

    def tearDown(self):
        self.tmp.cleanup()

    def run_check(self, *argv):
        out = io.StringIO()
        args = hr.build_parser().parse_args(['check', '--data', self.main, '--repo', self.main, '--no-code'] +
                                            list(argv))
        args.procs = []
        rc = hr.check(args, out)
        return rc, out.getvalue()

    def test_a_valid_hot_change(self):
        rc, out = self.run_check('--core', 'personal', '--key', 'personal_quota_regular_target', '--value', '12')
        self.assertEqual(rc, 0, out)
        self.assertIn('valid', out)
        self.assertIn('hot', out)
        self.assertTrue(out.rstrip().endswith('RESTART NEEDED: none'))

    def test_an_invalid_value(self):
        rc, out = self.run_check('--core', 'personal', '--key', 'min_stop_pct', '--value', '"wide"')
        self.assertEqual(rc, 1, out)
        self.assertIn('INVALID', out)
        rc, out = self.run_check('--core', 'personal', '--key', 'personal_quota_force_until', '--value', '"17:00"')
        self.assertEqual(rc, 1, out)
        self.assertIn('personal_quota_force_until', out)
        rc, out = self.run_check('--core', 'personal', '--key', 'min_stop_pct', '--value', '-4')
        self.assertEqual(rc, 1, out)                               # the catalog's range
        self.assertIn('under the lowest', out)

    def test_an_unknown_key_warns(self):
        rc, out = self.run_check('--core', 'personal', '--key', 'no_such_setting', '--value', '1')
        self.assertEqual(rc, 0, out)
        self.assertIn('WARN: unknown key, the trader ignores it', out)

    def test_a_restart_key(self):
        rc, out = self.run_check('--core', 'personal', '--file', os.path.join(self.core, 'core.json'),
                                 '--key', 'run_mode', '--value', '"replay"')
        self.assertEqual(rc, 2, out)
        self.assertIn('core restart', out)
        self.assertIn('osa_update.sh core-update --core personal', out)
        self.assertTrue(out.rstrip().endswith('RESTART NEEDED: core personal'))

    def test_pending_edit_and_confirm(self):
        hr.note_trade_settings(self.core, self.profile, 'trader cycle (virtual)')   # what the last cycle loaded
        rc, out = self.run_check('--core', 'personal')
        self.assertIn('RESTART NEEDED: none', out)
        self.assertNotIn('personal_quota_regular_target', out)
        write(self.profile, {'personal_quota_regular_target': 12})
        rc, out = self.run_check('--core', 'personal')
        self.assertIn('25 -> 12', out)
        self.assertIn('pending since', out)
        # --confirm: the next cycle (simulated by a note after 0.3 s) loads it
        import threading
        threading.Timer(0.3, hr.note_trade_settings, (self.core, self.profile, 'trader cycle (virtual)')).start()
        rc, out = self.run_check('--core', 'personal', '--confirm', '--timeout', '10')
        self.assertEqual(rc, 0, out)
        self.assertRegex(out, r'applied at \d\d:\d\d:\d\d by trader cycle \(virtual\) pid \d+: '
                              r'personal_quota_regular_target 25 -> 12')
        rc, out = self.run_check('--core', 'personal', '--confirm', '--timeout', '1')
        self.assertIn('no pending edit', out)

    def test_confirm_times_out(self):
        hr.note_trade_settings(self.core, self.profile, 'trader cycle (virtual)')
        write(self.profile, {'personal_quota_regular_target': 9})
        rc, out = self.run_check('--core', 'personal', '--confirm', '--timeout', '0')
        self.assertEqual(rc, 4, out)
        self.assertIn('NOT confirmed', out)

    def test_a_code_change_classified_per_core(self):
        procs = [{'pid': 11, 'kind': 'trader_manager', 'core': 'personal', 'start': 100.0, 'argv': []},
                 {'pid': 12, 'kind': 'trader_manager', 'core': '', 'start': 100.0, 'argv': []},
                 {'pid': 13, 'kind': 'trader_run', 'core': '', 'start': 100.0, 'argv': []}]
        hist = [(50, 'a' * 40), (200, 'b' * 40)]
        with mock.patch.object(hr, 'changed_files', return_value=['python/osa_sip/osa_sip/broker/personal_quota.py',
                                                                  'docs/x.md']):
            rows = hr.stale('/repo', procs, hist)
        self.assertEqual([(r['pid'], r['effect']) for r in rows], [(11, hr.CORE)])   # production: not its code
        with mock.patch.object(hr, 'changed_files', return_value=['python/osa_sip/osa_sip/broker/trader.py']):
            rows = hr.stale('/repo', procs, hist)
        self.assertEqual([(r['pid'], r['effect']) for r in rows], [(11, hr.FULL), (12, hr.FULL)])
        with mock.patch.object(hr, 'changed_files', return_value=['docs/x.md']):
            self.assertEqual(hr.stale('/repo', procs, hist), [])

    def engine_files(self, started='2026-11-03T10:00:00', error=''):
        eng = os.path.join(self.main, 'var', 'osa_core_engine', 'personal')
        os.makedirs(eng, exist_ok=True)
        write(os.path.join(eng, 'params.json'), {'version': 2, 'min_score': 50})
        write(os.path.join(eng, 'status.json'), {'started': started, 'params_version': 2, 'params_error': error})
        return os.path.join(eng, 'params.json')

    def test_engine_params_are_hot(self):
        with mock.patch.dict(os.environ, {'OSA_DATA': self.main}):
            os.environ.pop('OSAvar', None)
            path = self.engine_files(started='2099-01-01T00:00:00')
            rc, out = self.run_check('--core', 'personal', '--file', path, '--key', 'min_score', '--value', '55')
            self.assertEqual(rc, 0, out)
            self.assertIn('engine_params', out)
            self.assertIn("evaluator's next pass", out)
            self.assertTrue(out.rstrip().endswith('RESTART NEEDED: none'))
            rc, out = self.run_check('--core', 'personal', '--file', path, '--key', 'new_rule', '--value', '1')
            self.assertIn('WARN: unknown key', out)
            rc, out = self.run_check('--core', 'personal')          # edited after the last pass started? not yet
            self.assertNotIn('engine_params', out)
            path = self.engine_files(started='2000-01-01T00:00:00')
            rc, out = self.run_check('--core', 'personal')          # edited since: pending, hot
            self.assertIn('pending since', out)
            self.assertTrue(out.rstrip().endswith('RESTART NEEDED: none'))
            self.engine_files(error='min_score out of range')
            rc, out = self.run_check('--core', 'personal')
            self.assertEqual(rc, 1, out)
            self.assertIn('INVALID: min_score out of range', out)

    def test_an_engine_binary_rebuilt_under_its_process_is_stale(self):
        procs = [{'pid': 21, 'kind': 'engine_eval', 'core': 'personal', 'start': 100.0, 'argv': [],
                  'exe': '/r/cpp/bin/osa_core_eval (deleted)'},
                 {'pid': 22, 'kind': 'engine_market', 'core': '', 'start': 100.0, 'argv': [],
                  'exe': '/r/cpp/bin/osa_market'},
                 {'pid': 23, 'kind': 'engine_feed', 'core': '', 'start': 100.0, 'argv': []}]
        hist = [(50, 'a' * 40), (200, 'b' * 40)]
        with mock.patch.object(hr, 'changed_files', return_value=['python/osa_sip/osa_sip/engine.py']):
            rows = hr.stale('/repo', procs, hist)
        got = {r['pid']: r for r in rows}
        self.assertEqual(sorted(got), [21, 23])                  # the market writer: same binary, a pull is not its
        self.assertEqual(got[21]['effect'], hr.CORE)
        self.assertIn('osa_core_engine.sh restart personal', got[21]['fix'])
        self.assertEqual(got[23]['effect'], hr.FULL)
        self.assertIn('restart feed', got[23]['fix'])


class StaleMappingTests(unittest.TestCase):
    """11/09 03:23: a commit that changed only cpp/osa_managers/news_*.cpp flagged every C++ manager and the engine
    feed "holds old code (full restart)". C++ processes: their own binary's change is the signal; Python
    processes: only files they can import (no cpp/)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = self.tmp.name
        files = {
            'python/osa_sip/osa_sip/__init__.py': '',
            'python/osa_sip/osa_sip/market_feed.py': 'from . import engine\n\ndef f():\n    from osa_sip import late\n',
            'python/osa_sip/osa_sip/engine.py': 'import json\n',
            'python/osa_sip/osa_sip/late.py': '',
            'python/osa_sip/osa_sip/apis/__init__.py':
                'import importlib\n\ndef load(n):\n    return importlib.import_module(f"{__name__}.{n}")\n',
            'python/osa_sip/osa_sip/apis/one.py': '',
            'python/osa_sip/osa_sip/unused.py': '',
            'python/osa_sip/osa_sip_manager.py': 'from osa_sip import apis\n',
            'python/osa_sip/osa_sip/dyn.py': 'import importlib\nimportlib.import_module(name)\n',
            'python/osa_sip/osa_sip_dyn.py': 'from osa_sip import dyn\n',
        }
        for rel, text in files.items():
            path = os.path.join(self.repo, rel)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, 'w') as h:
                h.write(text)
        self.hist = [(50, 'a' * 40), (200, 'b' * 40)]

    def tearDown(self):
        self.tmp.cleanup()

    def cpp(self, pid, name, kind, exe_suffix=''):
        exe = os.path.join(self.repo, 'cpp', 'bin', name)
        return {'pid': pid, 'kind': kind, 'core': '', 'start': 100.0, 'argv': [exe, 'start'], 'exe': exe + exe_suffix}

    def stale(self, procs, changed, mtimes):
        with mock.patch.object(hr, 'changed_files', return_value=changed):
            return hr.stale(self.repo, procs, self.hist, getmtime=lambda p: mtimes[os.path.basename(p)])

    def test_news_cpp_change_flags_no_cpp_manager_and_not_the_feed(self):
        procs = [self.cpp(1, 'osa_sip_manager', 'sip_manager'), self.cpp(2, 'osa_sip_trader_manager', 'trader_manager'),
                 self.cpp(3, 'osa_news_manager', 'news_manager'),
                 {'pid': 4, 'kind': 'engine_feed', 'core': '', 'start': 100.0, 'argv': ['python3', '-m',
                                                                                         'osa_sip.market_feed'],
                  'exe': '/usr/bin/python3.12'}]
        mtimes = {'osa_sip_manager': 90.0, 'osa_sip_trader_manager': 90.0, 'osa_news_manager': 95.0}
        rows = self.stale(procs, ['cpp/osa_managers/news_feed.cpp', 'cpp/osa_managers/news_stream.cpp'], mtimes)
        self.assertEqual(rows, [])
        # the news manager binary rebuilt after its start: only it
        mtimes['osa_news_manager'] = 300.0
        rows = self.stale(procs, ['cpp/osa_managers/news_feed.cpp'], mtimes)
        self.assertEqual([(r['pid'], r['effect']) for r in rows], [(3, hr.FULL)])
        self.assertIn('restart osa_news_manager', rows[0]['fix'])
        self.assertIn('binary rebuilt', rows[0]['fix'])

    def test_replaced_binary_is_stale(self):
        procs = [self.cpp(1, 'osa_sip_manager', 'sip_manager', ' (deleted)')]
        rows = self.stale(procs, [], {})
        self.assertEqual([r['pid'] for r in rows], [1])
        self.assertIn('replaced', rows[0]['fix'])

    def test_a_python_change_does_not_reach_a_cpp_manager(self):
        procs = [self.cpp(1, 'osa_sip_manager', 'sip_manager')]
        self.assertEqual(self.stale(procs, ['python/osa_sip/osa_sip/manager.py'], {'osa_sip_manager': 90.0}), [])

    def test_python_process_import_closure(self):
        feed = {'pid': 4, 'kind': 'engine_feed', 'core': '', 'start': 100.0,
                'argv': ['python3', '-m', 'osa_sip.market_feed'], 'exe': '/usr/bin/python3.12'}
        self.assertEqual(self.stale([feed], ['python/osa_sip/osa_sip/unused.py'], {}), [])
        for used in ('python/osa_sip/osa_sip/engine.py', 'python/osa_sip/osa_sip/late.py',
                     'python/osa_sip/osa_sip/__init__.py', 'automate/osa_core_engine.sh'):
            rows = self.stale([feed], [used, 'python/osa_sip/osa_sip/unused.py'], {})
            self.assertEqual([(r['pid'], r['files']) for r in rows], [(4, [used])], used)

    def test_package_loading_its_own_submodules(self):
        mgr = {'pid': 5, 'kind': 'sip_manager', 'core': 'personal', 'start': 100.0, 'exe': '/usr/bin/python3.12',
               'argv': ['python3', os.path.join(self.repo, 'python/osa_sip/osa_sip_manager.py'), 'ensure']}
        rows = self.stale([mgr], ['python/osa_sip/osa_sip/apis/one.py'], {})
        self.assertEqual([r['pid'] for r in rows], [5])
        self.assertEqual(self.stale([mgr], ['python/osa_sip/osa_sip/late.py'], {}), [])

    def test_computed_import_falls_back_to_every_python_file(self):
        mgr = {'pid': 6, 'kind': 'sip_manager', 'core': '', 'start': 100.0, 'exe': '/usr/bin/python3.12',
               'argv': ['python3', os.path.join(self.repo, 'python/osa_sip/osa_sip_dyn.py')]}
        self.assertIsNone(hr.import_closure(self.repo, 'python/osa_sip/osa_sip_dyn.py'))
        rows = self.stale([mgr], ['python/osa_sip/osa_sip/unused.py', 'cpp/osa_managers/sip_manager.cpp'], {})
        self.assertEqual([r['files'] for r in rows], [['python/osa_sip/osa_sip/unused.py']])

    def test_real_closure_covers_what_the_managers_import(self):
        repo = os.path.dirname(os.path.dirname(os.path.dirname(HERE)))
        for entry in ('python/osa_sip/osa_sip_manager.py', 'python/osa_sip/osa_sip_trader_manager.py',
                      'python/osa_sip/osa_sip/market_feed.py', 'python/osa_news/osa_news_manager.py'):
            closure = hr.import_closure(repo, entry)
            self.assertIsNotNone(closure, entry)
            self.assertIn(entry, closure)
        self.assertIn('python/osa_sip/osa_sip/manager.py', hr.import_closure(repo, 'python/osa_sip/osa_sip_manager.py'))
        self.assertIn('python/osa_sip/osa_sip/broker/trader.py',
                      hr.import_closure(repo, 'python/osa_sip/osa_sip_trader_manager.py'))


class ClassifyTests(unittest.TestCase):
    def test_table(self):
        rows, worst = hr.classify(['python/osa_sip/osa_sip/broker/china_timing.py', 'docs/a.md'], 'china_timing')
        self.assertEqual(worst, hr.CORE_ONLY)
        rows, worst = hr.classify(['python/osa_sip/osa_sip/broker/china_timing.py'], 'personal')
        self.assertEqual(worst, hr.SHARED)                        # another core's own module
        for shared in ('python/osa_sip/osa_sip/broker/trader.py', 'python/osa_sip/osa_sip/broker/settings.py',
                       'python/osa_sip/osa_sip/trader_manager.py', 'automate/osa_update.sh', 'cpp/bin/osa_ingest',
                       'python/osa_news/osa_news/manager.py', 'something/new.py'):
            self.assertEqual(hr.classify_file(shared, 'personal')[0], hr.SHARED, shared)
        self.assertEqual(hr.classify(['python/osa_sip/tests/test_x.py'], 'personal')[1], hr.INERT)
        for engine_file in ('python/osa_sip/osa_sip/engine.py', 'python/osa_sip/osa_sip/market_feed.py',
                            'automate/osa_core_engine.sh',
                            'cpp/osa_market/osa_bar_store.h',
                            'python/osa_sip/osa_sip/osa_core_eval.py', 'automate/osa_core_eval.sh'):
            cls, why = hr.classify_file(engine_file, 'personal')
            self.assertEqual(cls, hr.SHARED, engine_file)
            self.assertIn('core engine', why)                     # said why, not just 'unknown'

    def test_every_source_has_its_fields(self):
        for name, s in hr.SOURCES.items():
            for key in ('title', 'paths', 'readers', 'within_sec', 'when', 'before', 'validate', 'restart'):
                self.assertIn(key, s, name)
            for k, (eff, why) in s['restart'].items():
                self.assertIn(eff, (hr.CORE, hr.FULL))


if __name__ == '__main__':
    unittest.main()
