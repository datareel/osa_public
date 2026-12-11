# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The TAM / FAM process manager (osa_hold/manager.py, osa_prod hold_manager.cpp): the schedule, holidays, early
closes, catch-up windows, by-hand runs, the node gate (fail closed), time limits and the history. Offline: fake
children and a fake clock; every file in a temporary folder."""

import datetime
import json
import os
import shutil
import signal
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..'))
sys.path.insert(0, os.path.join(HERE, '..', '..', 'osa_sip'))

os.environ['TZ'] = 'America/New_York'
time.tzset()

from osa_hold import manager as M  # noqa: E402
from osa_sip import manager as sipm  # noqa: E402


def ts(day, hhmm, sec=0):
    h, m = (int(x) for x in hhmm.split(':'))
    return datetime.datetime.combine(datetime.date.fromisoformat(day), datetime.time(h, m, sec)).timestamp()


class FakeProc:
    n = 1000

    def __init__(self):
        FakeProc.n += 1
        self.pid, self.rc, self.signals = FakeProc.n, None, []

    def poll(self):
        return self.rc

    def send_signal(self, sig):
        self.signals.append(sig)


class ManagerTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        for k, v in (('OSA_DATA', self.dir), ('OSAdata', self.dir), ('OSA_DEV_DATA', self.dir),
                     ('OSAvar', self.dir / 'var'),
                     ('OSAetc', self.dir / 'etc'), ('OSAlogs', self.dir / 'logs')):
            os.environ[k] = str(v)
        os.environ.pop('OSA_HOLD_MANAGER_CONFIG', None)
        self.now = ts('2026-11-23', '09:00')        # a Monday
        self.launched, self.gate_rc, self.holidays = [], 0, {}
        self.mgr = self.make('tam')

    def tearDown(self):
        if self.mgr.lock_handle:
            self.mgr.lock_handle.close()
        shutil.rmtree(self.dir, ignore_errors=True)

    def make(self, model, config=None):
        # DEV's cores list ($OSA_DEV_DATA/etc/osa_hold_manager/<model>.json, 12/04/2026): no file is no cores, so a
        # test without a config gets a list of main only (the built-in schedule)
        path = self.dir / 'etc' / 'osa_hold_manager' / f'{model}.json'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(config if config is not None else {'cores': ['main']}))

        def launcher(argv, out, env):
            p = FakeProc()
            self.launched.append((argv, env.get('OSA_REPO'), p))
            return p
        m = M.HoldManager(sipm.Files(str(self.dir / 'var' / 'osa_hold_manager' / model)), model, str(path),
                          repo='/repo', clock=lambda: self.now, launcher=launcher,
                          gate_runner=lambda argv: self.gate_rc, holiday=lambda d: self.holidays.get(d.isoformat(), ''))
        m.config['gate'] = ''                       # no gate script unless a test asks for one
        self.assertTrue(m.acquire())
        return m

    def tick(self, at=None, day='2026-11-23'):
        if at:
            self.now = ts(day, at)
        self.mgr.tick(self.now)

    def finish(self, rc=0):
        self.runs()[-1][2].rc = rc
        self.mgr.tick(self.now)

    def runs(self):
        """The launched runs, the class cones aside (osa_class_cone.sh after an ok main full / follow run)."""
        return [x for x in self.launched if not x[0][0].endswith('/osa_class_cone.sh')]

    def cones(self):
        return [x[0] for x in self.launched if x[0][0].endswith('/osa_class_cone.sh')]

    def test_default_schedules(self):
        tam, fam = M.default_config('tam'), M.default_config('fam')
        self.assertEqual(tam['full'], ['03:00', '20:30'])
        self.assertEqual(tam['after_close_follow'], ['16:10'])
        self.assertEqual(fam['full'], ['21:30'])
        self.assertEqual(fam['follow'][0], '10:50')
        self.assertEqual(fam['after_close_follow'], ['16:20'])
        slots = M.day_slots(tam, datetime.date(2026, 11, 23), {})
        self.assertEqual(slots[0], ('full', '03:00'))
        self.assertEqual(slots[-2:], [('follow', '16:10'), ('full', '20:30')])

    def test_early_close_moves_the_after_close_follow(self):
        day = datetime.date(2026, 11, 27)
        table = {'2026-11-27': 13 * 60}
        self.assertIn(('follow', '13:10'), M.day_slots(M.default_config('tam'), day, table))
        self.assertIn(('follow', '13:20'), M.day_slots(M.default_config('fam'), day, table))

    def test_full_and_follow_runs_once_each(self):
        self.tick('10:36')
        self.assertEqual(len(self.launched), 1)          # 03:00 is past its 180 min window: skipped
        argv, repo, _ = self.launched[0]
        self.assertEqual(argv, ['/repo/automate/run_osa_tam_model.sh', '--follow'])
        self.assertEqual(repo, '/repo')
        self.tick('10:37')
        self.assertEqual(len(self.launched), 1)          # one child at a time
        self.finish(2)                                   # 2 = done with failed stocks: ok
        self.tick('10:38')
        self.assertEqual(len(self.runs()), 1)            # 10:35 is done
        self.assertEqual(self.cones(), [['/repo/automate/osa_class_cone.sh', 'tam']])   # the class cone after it
        hist = sipm.read_history(self.mgr.files.history, 10)
        self.assertEqual((hist[-1]['kind'], hist[-1]['at'], hist[-1]['result']), ('follow', '10:35', 'ok'))
        # a restart reads today's runs back: 10:35 is not run again
        self.mgr.lock_handle.close()
        self.mgr = self.make('tam')
        self.tick('10:39')
        self.assertEqual(len(self.runs()), 1)

    def test_catch_up_window(self):
        self.tick('11:10')                               # 10:35 is 35 min late (follow window 30): skipped
        self.assertEqual(self.launched, [])
        self.tick('11:36')
        self.assertEqual(len(self.launched), 1)
        self.finish()
        self.tick('23:20')                              # 20:30 full, 170 min late: inside 180
        self.assertEqual(self.launched[-1][0], ['/repo/automate/run_osa_tam_model.sh'])

    def test_no_run_on_a_holiday_or_weekend(self):
        self.holidays['2026-11-26'] = 'a market holiday (NYSE rules)'
        self.tick('10:36', day='2026-11-26')
        self.assertEqual(self.launched, [])
        self.assertIn('holiday', self.mgr.reason)
        self.tick('10:36', day='2026-11-28')            # Saturday
        self.assertEqual(self.mgr.reason, 'not a run day')

    def test_market_holiday_rules(self):
        self.assertIn('NYSE', M.market_holiday(datetime.date(2026, 11, 26)))   # Thanksgiving
        self.assertEqual(M.market_holiday(datetime.date(2026, 11, 27)), '')
        cfg = self.dir / 'etc' / 'osa_sip_manager' / 'config.json'
        cfg.parent.mkdir(parents=True, exist_ok=True)
        cfg.write_text(json.dumps({'holidays': ['2026-11-27']}))
        self.assertIn('SIP manager list', M.market_holiday(datetime.date(2026, 11, 27)))

    def test_no_follow_after_an_early_close(self):
        self.mgr.config['early_closes'] = {'2026-11-27': '13:00'}
        self.tick('12:36', day='2026-11-27')
        self.assertEqual(self.launched[-1][0][-1], '--follow')      # 12:35 runs (before the close)
        self.finish()
        # the after-close follow moves to 13:10 and runs (osa_prod hold_manager Slot.after_close, release gate review
        # fix 5: due() skipped it before, so it never ran on a 13:00 close); the regular follows at 13:35 ... 15:35 do not
        self.tick('13:11', day='2026-11-27')
        self.assertEqual(len(self.runs()), 2)
        self.assertEqual(self.runs()[-1][0][-1], '--follow')
        self.finish()
        for at in ('13:36', '14:36', '15:36', '16:11'):
            self.tick(at, day='2026-11-27')
        self.assertEqual(len(self.runs()), 2)
        self.tick('20:31', day='2026-11-27')
        self.assertEqual(self.runs()[-1][0], ['/repo/automate/run_osa_tam_model.sh'])     # the full run does

    def test_early_close_slot_flags(self):
        day, table = datetime.date(2026, 11, 27), {'2026-11-27': 13 * 60}
        slots = M.day_slots(M.default_config('tam'), day, table, after_close=True)
        self.assertIn(('follow', '13:10', True), slots)
        self.assertFalse(M.early_close_skip('follow', '13:10', True, 13 * 60))
        self.assertTrue(M.early_close_skip('follow', '13:35', False, 13 * 60))
        self.assertFalse(M.early_close_skip('full', '20:30', False, 13 * 60))

    def test_by_hand_and_dev_cores(self):
        self.mgr.config['cores'] = ['main', 'dev1']
        sipm.send(self.mgr.files, 'run', core='dev1')
        self.tick('09:30')
        self.assertEqual(self.launched[-1][0], ['/repo/automate/run_osa_tam_model.sh', '--core', 'dev1'])
        self.finish()
        self.tick('10:36')
        self.assertEqual(self.launched[-1][0][1:], ['--follow'])
        self.finish()
        self.tick('10:37')
        self.assertEqual(self.launched[-1][0][1:], ['--follow', '--core', 'dev1'])

    def test_class_cone_after_an_ok_main_run(self):
        """osa_prod's hold_manager.cpp class_cone: after an ok full or follow run of main (not a dev core, not a failed
        run) automate/osa_class_cone.sh <model> starts, one at a time, never waited for; its output in DEV's logs."""
        self.mgr.config['cores'] = ['main', 'dev1']
        sipm.send(self.mgr.files, 'run', core='dev1')
        self.tick('09:30')
        self.finish()
        self.tick('09:31')
        self.assertEqual(self.cones(), [])                               # a dev core's run: no class cone
        self.tick('10:36')
        self.finish(1)                                                   # main's follow failed: no class cone
        self.tick('10:37')
        self.assertEqual(self.cones(), [])
        self.finish()                                                    # dev1's follow
        sipm.send(self.mgr.files, 'run')
        self.tick('10:38')
        self.finish()                                                    # main's full run by hand: ok
        self.assertEqual(self.cones(), [['/repo/automate/osa_class_cone.sh', 'tam']])
        cone = [x for x in self.launched if x[0][0].endswith('/osa_class_cone.sh')][0]
        self.assertEqual(cone[1], '/repo')                               # OSA_REPO
        self.assertTrue((self.dir / 'logs' / 'osa_class_cone_tam_20261123.log').is_file())   # DEV's logs
        sipm.send(self.mgr.files, 'follow')
        self.tick('10:39')
        self.finish()                                                    # the cone still runs: not started again
        self.assertEqual(len(self.cones()), 1)
        cone[2].rc = 0
        sipm.send(self.mgr.files, 'follow')
        self.tick('10:40')
        self.finish()
        self.assertEqual(len(self.cones()), 2)                           # done: the next ok main run starts one

    def test_pause_resume(self):
        sipm.send(self.mgr.files, 'pause')
        self.tick('10:36')
        self.assertEqual((self.launched, self.mgr.reason), ([], 'paused'))
        sipm.send(self.mgr.files, 'resume')
        self.tick('10:37')
        self.assertEqual(len(self.launched), 1)

    def test_node_gate_fails_closed(self):
        gate = self.dir / 'automate' / 'drtrade_node_gate.sh'
        gate.parent.mkdir(parents=True)
        gate.write_text('#!/bin/sh\nexit 0\n')
        gate.chmod(0o755)
        self.mgr.repo, self.mgr.config['gate'] = str(self.dir), 'auto'
        self.gate_rc = 1
        self.tick('10:36')
        self.assertEqual(self.launched, [])
        self.assertTrue(self.mgr.reason.startswith('node gate'))
        self.gate_rc = 0
        self.now += 30                                   # rechecked after gate_check_sec (60 s) only
        self.mgr.tick(self.now)
        self.assertEqual(self.launched, [])
        self.now += 31
        self.mgr.tick(self.now)
        self.assertEqual(len(self.launched), 1)

    def test_time_limit_kills_the_run(self):
        self.tick('10:36')
        proc = self.launched[0][2]
        self.now += 901
        self.mgr.tick(self.now)
        self.assertEqual(proc.signals, [signal.SIGTERM])
        self.now += 16
        self.mgr.tick(self.now)
        self.assertEqual(proc.signals, [signal.SIGTERM, signal.SIGKILL])
        proc.rc = -9
        self.mgr.tick(self.now)
        self.assertEqual(sipm.read_history(self.mgr.files.history, 1)[-1]['result'], 'timeout')

    def test_config_checks(self):
        for bad, why in (({'nope': 1}, 'unknown settings'), ({'full': ['25:00']}, 'HH:MM'),
                         ({'cores': 'main'}, 'cores'), ({'cores': ['a b']}, 'bad core name'),
                         ({'hang_sec': 'x'}, 'number')):
            path = self.dir / 'bad.json'
            path.write_text(json.dumps(bad))
            with self.assertRaises(M.ConfigError) as ctx:
                M.load_config('tam', str(path))
            self.assertIn(why, str(ctx.exception))
        path = self.dir / 'ok.json'
        path.write_text(json.dumps({'_comment': 'x', 'full': ['20:45'], 'cores': ['main', 'dev1']}))
        c = M.load_config('fam', str(path))
        self.assertEqual((c['full'], c['cores'], c['follow'][0]), (['20:45'], ['main', 'dev1'], '10:50'))

    def test_state_file(self):
        self.tick('10:36')
        state = json.loads(Path(self.mgr.files.state).read_text())
        self.assertEqual((state['model'], state['child']['at'], state['reason']), ('tam', '10:35', 'running follow (core main)'))
        self.assertIn('Running: follow 10:35', M.describe_status(state, 1, 2, self.now))

    # ---- the hold trader (broker/hold.py): off by default, cycles and stop watch passes when a mode is set ----
    def test_trader_off_by_default_and_the_schedule_unchanged(self):
        for model in ('tam', 'fam'):
            c = M.default_config(model)
            self.assertEqual(c['trader_mode'], 'off')
            slots = M.day_slots(c, datetime.date(2026, 11, 23), {})
            self.assertEqual({k for k, _ in slots}, {'full', 'follow'})
        self.tick('09:41')
        self.assertEqual(self.launched, [])

    def test_trader_slots_and_their_commands(self):
        self.mgr.lock_handle.close()
        self.mgr = self.make('tam', {'trader_mode': 'virtual', 'cores': ['main', 'dev1'], 'upload_min': 0})
        self.mgr.config['gate'] = ''
        c = self.mgr.config
        self.assertEqual(c['trader_cycle'][:3], ['09:40', '09:50', '10:05'])
        self.assertEqual((c['trader_cycle'][-1], c['trader_stops'][0], c['trader_stops'][-1]), ('15:50', '09:35', '16:00'))
        self.tick('09:36')
        self.assertEqual(self.launched[-1][0], ['/repo/automate/osa_hold_trader.sh', 'stops', '--model', 'tam',
                                                '--mode', 'virtual'])
        self.finish()
        self.tick('09:36')
        self.assertEqual(self.launched[-1][0][-2:], ['--core', 'dev1'])
        self.finish(3)                                   # 3: another trader run active (busy)
        self.assertEqual(sipm.read_history(self.mgr.files.history, 1)[-1]['result'], 'busy')
        self.tick('09:41')
        self.assertEqual(self.launched[-1][0][1], 'stops')          # 09:40: the light stop watch first, then the cycle
        self.assertEqual(self.mgr.reason, 'waiting for the stop watch')
        fam = M.default_config('fam')
        self.assertEqual(fam['trader_cycle'], ['09:40', '10:35', '11:35', '12:35', '13:35', '14:35', '15:35', '15:50'])
        self.assertEqual(fam['trader_stops'], ['15:51'])

    def test_trader_mode_checks_and_early_close(self):
        for bad in ('paper', 'live', 'x'):
            path = self.dir / 'bad.json'
            path.write_text(json.dumps({'trader_mode': bad}))
            with self.assertRaises(M.ConfigError):
                M.load_config('tam', str(path))
        self.mgr.lock_handle.close()
        self.mgr = self.make('tam', {'trader_mode': 'dry_run', 'early_closes': {'2026-11-27': '13:00'}})
        self.mgr.config['gate'] = ''
        self.tick('13:06', day='2026-11-27')
        self.assertEqual(self.launched, [])              # no trader pass at or after an early close

    def test_agent_points_for_the_dev_cores_only(self):
        for bad in ([['nope', '09:15']], [['entry_review']], [['entry_review', '9:x']]):
            path = self.dir / 'bad.json'
            path.write_text(json.dumps({'agent_points': bad}))
            with self.assertRaises(M.ConfigError):
                M.load_config('tam', str(path))
        self.assertEqual(M.default_config('tam')['agent_points'], [])
        self.mgr.lock_handle.close()
        self.mgr = self.make('tam', {'trader_mode': 'virtual', 'cores': ['main', 'claude_ai'], 'upload_min': 0,
                                     'agent_points': [['entry_review', '09:15']], 'trader_stops': []})
        self.mgr.config['gate'] = ''
        self.tick('09:16')
        self.assertEqual(self.launched[-1][0], ['/repo/automate/osa_hold_trader.sh', 'agent', '--model', 'tam',
                                                '--mode', 'virtual', '--point', 'entry_review', '--core', 'claude_ai'])
        self.finish()
        self.tick('09:17')
        self.assertEqual(len(self.launched), 1)          # not for main
        state = json.loads(Path(self.mgr.files.state).read_text())
        self.assertEqual(state['next'], {'kind': 'cycle', 'at': '09:40'})

    def test_trader_main_false_trades_the_dev_cores_only(self):
        """osa_prod 4a273e9: trader_main false: main gets no cycle / stops pass, the dev (AI) cores do."""
        self.assertIs(M.default_config('tam')['trader_main'], True)
        path = self.dir / 'bad.json'
        path.write_text(json.dumps({'trader_main': 'no'}))
        with self.assertRaises(M.ConfigError):
            M.load_config('tam', str(path))
        self.mgr.lock_handle.close()
        self.mgr = self.make('tam', {'trader_mode': 'virtual', 'trader_main': False, 'cores': ['main', 'claude_ai'],
                                     'upload_min': 0, 'trader_cycle': ['10:00'], 'trader_stops': ['09:36']})
        self.mgr.config['gate'] = ''
        self.tick('09:37')
        self.assertEqual(self.launched[-1][0], ['/repo/automate/osa_hold_trader.sh', 'stops', '--model', 'tam',
                                                '--mode', 'virtual', '--core', 'claude_ai'])
        self.finish()
        self.tick('10:01')
        self.assertEqual(self.launched[-1][0], ['/repo/automate/osa_hold_trader.sh', 'cycle', '--model', 'tam',
                                                '--mode', 'virtual', '--core', 'claude_ai'])
        self.finish()
        self.tick('10:02')
        self.assertEqual(len(self.launched), 2)          # never for main
        self.assertFalse(M.skip_core({'trader_main': True}, 'cycle', 'main'))
        self.assertTrue(M.skip_core({}, 'agent:entry_review', 'main'))
        self.assertFalse(M.skip_core({'trader_main': False}, 'full', 'main'))

    # ---- SIP first, the light jobs, the uploads, the agent after a run ----
    def remake(self, config, **kw):
        self.mgr.lock_handle.close()
        self.mgr = self.make('tam', config)
        for k, v in kw.items():
            setattr(self.mgr, k, v)
        self.mgr.config['gate'] = ''

    def test_yield_windows_hold_back_heavy_runs(self):
        self.remake({'follow': ['09:30'], 'after_close_follow': []})
        self.tick('09:31')
        self.assertEqual(self.launched, [])
        self.assertIn("SIP's open / close", self.mgr.reason)
        self.tick('09:41')                               # 11 min late, inside the 30 min catch-up window
        self.assertEqual(self.launched[-1][0], ['/repo/automate/run_osa_tam_model.sh', '--follow'])
        path = self.dir / 'bad.json'
        path.write_text(json.dumps({'yield_windows': [['09:25']]}))
        with self.assertRaises(M.ConfigError):
            M.load_config('tam', str(path))

    def test_a_full_run_waits_for_sips_run_lock(self):
        held = [True]
        self.remake({}, sip_lock=lambda: held[0])
        self.tick('20:31')
        self.assertEqual(self.launched, [])
        self.assertEqual(self.mgr.reason, "waiting for SIP's run lock")
        held[0] = False
        self.tick('20:40')
        self.assertEqual(self.launched[-1][0], ['/repo/automate/run_osa_tam_model.sh'])

    def test_the_stop_watch_runs_beside_a_follow_run_and_uploads_after(self):
        os.environ.pop('OSA_UPLOAD', None)
        self.remake({'trader_mode': 'virtual', 'trader_cycle': [], 'trader_stops': ['10:40', '10:45', '10:50']})
        self.tick('10:36')
        self.assertEqual(self.launched[-1][0][-1], '--follow')
        self.tick('10:41')
        self.assertEqual(self.launched[-1][0][1], 'stops')            # light, beside the running follow
        self.launched[-1][2].rc = 0
        self.tick('10:42')
        self.assertEqual(self.launched[-1][0], ['/repo/automate/osa_admin_upload.sh', 'osa_hold_trader'])
        self.launched[-1][2].rc = 0
        self.tick('10:46')
        self.assertEqual(self.launched[-1][0][1], 'stops')
        self.launched[-1][2].rc = 0
        self.tick('10:47')
        self.assertEqual(self.launched[-1][0][1], 'stops')            # no upload again within upload_min
        state = json.loads(Path(self.mgr.files.state).read_text())
        self.assertEqual((state['child']['kind'], state['light']), ('follow', None))
        os.environ['OSA_UPLOAD'] = '0'
        self.assertFalse(self.mgr.uploads())
        os.environ.pop('OSA_UPLOAD')

    def test_a_cycle_waits_for_the_stop_watch(self):
        self.remake({'trader_mode': 'virtual', 'trader_cycle': ['10:00'], 'trader_stops': ['09:59'], 'upload_min': 0})
        self.tick('09:59')
        self.assertEqual(self.launched[-1][0][1], 'stops')
        self.tick('10:00')
        self.assertEqual(len(self.launched), 1)
        self.assertEqual(self.mgr.reason, 'waiting for the stop watch')
        self.finish()
        self.tick('10:01')
        self.assertEqual(self.launched[-1][0][1], 'cycle')

    def test_pick_review_after_a_full_run_and_warning_review_after_a_follow(self):
        dev = self.dir / 'cores' / 'hold' / 'tam' / 'claude_ai'
        (dev / 'trading' / 'webull' / 'virtual' / 'hold_tam').mkdir(parents=True)
        (dev / 'trading' / 'hold_settings_tam.json').write_text(json.dumps({'agent': {'enabled': True}}))
        self.remake({'trader_mode': 'virtual', 'cores': ['main', 'claude_ai'], 'trader_cycle': [], 'trader_stops': [],
                     'upload_min': 0})
        self.tick('20:31')
        self.finish()                                      # main's full run: no agent
        self.tick('20:31')
        self.assertEqual(self.launched[-1][0][-2:], ['--core', 'claude_ai'])
        self.finish()
        self.tick('20:32')
        self.assertEqual(self.launched[-1][0], ['/repo/automate/osa_hold_trader.sh', 'agent', '--model', 'tam', '--mode',
                                                'virtual', '--point', 'pick_review', '--core', 'claude_ai'])
        self.finish()
        self.assertEqual(sipm.read_history(self.mgr.files.history, 1)[-1]['at'], 'after a run')
        (dev / 'trading' / 'webull' / 'virtual' / 'hold_tam' / 'book.json').write_text(json.dumps(
            {'positions': {'p1': {'plan_id': 'p1', 'shares': 5}}}))
        (dev / 'screeners' / 'tam' / 'reports').mkdir(parents=True)
        (dev / 'screeners' / 'tam' / 'reports' / 'tam_plans.json').write_text(json.dumps(
            {'active': {'p1': {'id': 'p1', 'warnings': {'TRIM': {'level': 'TRIM'}}}}, 'closed': []}))
        self.tick('10:36', day='2026-11-24')
        self.finish()
        self.tick('10:36', day='2026-11-24')
        self.finish()                                      # the dev core's follow run: a warning on a held plan
        self.tick('10:37', day='2026-11-24')
        self.assertEqual(self.launched[-1][0][self.launched[-1][0].index('--point') + 1], 'warning_review')

    def test_only_the_agent_point_gets_the_agent_key(self):
        """12/11 D3: the manager holds the AI keys privately (osa_sip/ai_keys.py take); an agent point of an AI hold core
        gets its agent's one key (agent.key_env), every other child (runs, trader passes, the class cone) none.
        Made-up values only."""
        from unittest import mock
        from osa_sip import ai_keys
        dev = self.dir / 'cores' / 'hold' / 'tam' / 'gem'
        (dev / 'trading').mkdir(parents=True)
        (dev / 'trading' / 'hold_settings_tam.json').write_text(json.dumps(
            {'agent': {'enabled': True, 'key_env': 'GEMINI_API_KEY'}}))
        envs = []
        self.mgr.launcher = lambda argv, out, env: envs.append((argv[1], env)) or FakeProc()
        clean = {k: v for k, v in os.environ.items() if k not in ai_keys.DEFAULT_NAMES}
        with mock.patch.dict(os.environ, dict(clean, GEMINI_API_KEY='FAKE-GEM-0001', ANTHROPIC_API_KEY='FAKE-ANT-0001'),
                             clear=True), mock.patch.dict(ai_keys._held, {}, clear=True):
            ai_keys.take()
            self.assertNotIn('GEMINI_API_KEY', os.environ)
            for kind in ('agent:pick_review', 'full', 'cycle'):
                self.mgr.launch(self.now, kind, 'by hand', 'gem', 'test')
                self.mgr.child = self.mgr.light = None
            self.mgr.launch(self.now, 'agent:pick_review', 'by hand', 'main', 'test')     # main: no agent on
        got = {(k, i): e for i, (k, e) in enumerate(envs)}
        agent_env = got[('agent', 0)]
        self.assertEqual(agent_env.get('GEMINI_API_KEY'), 'FAKE-GEM-0001')
        self.assertNotIn('ANTHROPIC_API_KEY', agent_env)
        for (k, i), e in got.items():
            if i:
                self.assertFalse(set(ai_keys.DEFAULT_NAMES) & set(e), (k, i))
            self.assertEqual(e.get('OSA_REPO'), '/repo')


class DevCoresListTests(unittest.TestCase):
    """12/04/2026: DEV's hold manager reads only DEV's own cores list ($OSA_DEV_DATA/etc/osa_hold_manager/<model>.json),
    never production's ($OSAetc/...); none (or an empty one) is no hold cores: one clear line, nothing runs, start and
    ensure exit 0, never a "no core" failure."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.main, self.dev = self.tmp / 'main', self.tmp / 'dev'
        self.old = {k: os.environ.get(k) for k in ('OSA_DATA', 'OSAdata', 'OSA_DEV_DATA', 'OSAvar', 'OSAetc', 'OSAlogs',
                                                   'OSA_HOLD_MANAGER_CONFIG')}
        for k, v in (('OSA_DATA', self.main), ('OSAdata', self.main), ('OSA_DEV_DATA', self.dev),
                     ('OSAvar', self.dev / 'var'), ('OSAetc', self.main / 'etc'), ('OSAlogs', self.dev / 'logs')):
            os.environ[k] = str(v)
        os.environ.pop('OSA_HOLD_MANAGER_CONFIG', None)
        prod = self.main / 'etc' / 'osa_hold_manager' / 'tam.json'      # production's list: its cores are not DEV's
        prod.parent.mkdir(parents=True)
        prod.write_text(json.dumps({'cores': ['main', 'claude_code_ai'], 'trader_mode': 'virtual'}))

    def tearDown(self):
        for k, v in self.old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_config_file_is_devs_only(self):
        self.assertEqual(M.config_file('tam'), str(self.dev / 'etc' / 'osa_hold_manager' / 'tam.json'))
        self.assertEqual(M.load_config('tam', M.config_file('tam'))['cores'], [])

    def test_no_list_start_and_ensure_skip_with_one_line(self):
        import contextlib
        import io
        for cmd in ('start', 'ensure'):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = M.main(['--model', 'tam', '--dir', str(self.dev / 'var' / 'osa_hold_manager' / 'tam'), cmd])
            self.assertEqual(rc, 0)
            self.assertEqual(out.getvalue().strip().splitlines(), [
                'INFO - no DEV hold cores for tam: osa_hold_core.sh init tam NAME to make one '
                f'({self.dev}/etc/osa_hold_manager/tam.json): the hold manager is not started'])
        self.assertFalse((self.main / 'var').exists())

    def test_an_empty_list_runs_nothing_and_logs_once(self):
        path = self.dev / 'etc' / 'osa_hold_manager' / 'tam.json'
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({'cores': []}))
        launched = []
        mgr = M.HoldManager(sipm.Files(str(self.dev / 'var' / 'osa_hold_manager' / 'tam')), 'tam', str(path),
                            repo='/repo', clock=lambda: ts('2026-11-23', '20:31'),
                            launcher=lambda argv, out, env: launched.append(argv),
                            gate_runner=lambda argv: 0, holiday=lambda d: '')
        mgr.config['gate'] = ''
        self.assertTrue(mgr.acquire())
        try:
            with self.assertLogs('osa_hold.manager', level='WARNING') as logs:
                self.assertTrue(mgr.note_no_cores())
                self.assertTrue(mgr.note_no_cores())
                mgr.tick(ts('2026-11-23', '20:31'))
            self.assertEqual(len(logs.output), 1)
            self.assertIn('no DEV hold cores for tam: osa_hold_core.sh init tam NAME to make one', logs.output[0])
            self.assertEqual((launched, mgr.reason), ([], 'no DEV hold cores'))
        finally:
            mgr.lock_handle.close()


class DevStateLogsTests(unittest.TestCase):
    """12/04/2026: DEV's hold manager keeps its state ($OSA_DEV_DATA/var/osa_hold_manager/<model>) and its logs
    ($OSA_DEV_DATA/logs: the manager's log and each run's output) in DEV's root, never the main root's $OSAvar /
    $OSAlogs (production's); a command that writes refuses a state folder outside $OSA_DEV_DATA. A snapshot of the
    main root (paths, mtimes, bytes) is the same after."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.main, self.dev = self.tmp / 'main', self.tmp / 'dev'
        keys = ('OSA_DATA', 'OSAdata', 'OSA_DEV_DATA', 'OSAvar', 'OSAetc', 'OSAlogs', 'OSA_HOLD_MANAGER_CONFIG')
        self.old = {k: os.environ.get(k) for k in keys}
        for k, v in (('OSA_DATA', self.main), ('OSAdata', self.main), ('OSA_DEV_DATA', self.dev),
                     ('OSAvar', self.main / 'var'), ('OSAetc', self.main / 'etc'), ('OSAlogs', self.main / 'logs')):
            os.environ[k] = str(v)
        os.environ.pop('OSA_HOLD_MANAGER_CONFIG', None)
        for d in ('var/osa_hold_manager/tam', 'logs', 'etc/osa_hold_manager'):      # production's, as on a node
            (self.main / d).mkdir(parents=True)
        (self.main / 'var/osa_hold_manager/tam/history.jsonl').write_text(json.dumps(
            {'day': '2026-11-23', 'kind': 'full', 'at': '03:00', 'core': 'prodonly', 'start': ts('2026-11-23', '03:00'),
             'duration': 1.0, 'result': 'ok'}) + '\n')
        self.cfg = self.dev / 'etc' / 'osa_hold_manager' / 'tam.json'
        self.cfg.parent.mkdir(parents=True)
        self.cfg.write_text(json.dumps({'cores': ['main']}))

    def tearDown(self):
        for k, v in self.old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(self.tmp, ignore_errors=True)

    def snapshot(self):
        return {str(q.relative_to(self.main)): (q.is_dir(), q.stat().st_mtime_ns, None if q.is_dir() else q.read_bytes())
                for q in sorted(self.main.rglob('*'))}

    def test_defaults_are_devs(self):
        self.assertEqual(M.default_root('tam'), str(self.dev / 'var' / 'osa_hold_manager' / 'tam'))
        self.assertEqual(M.log_dir(), str(self.dev / 'logs'))

    def test_a_run_writes_only_devs_root(self):
        before = self.snapshot()
        launched = []

        def launcher(argv, out, env):
            launched.append(argv)
            return FakeProc()
        mgr = M.HoldManager(sipm.Files(M.default_root('tam')), 'tam', clock=lambda: ts('2026-11-23', '03:00'),
                            repo='/repo', launcher=launcher, gate_runner=lambda argv: 0, holiday=lambda d: '')
        mgr.config['gate'] = ''
        self.assertTrue(mgr.acquire())
        try:
            mgr.tick(ts('2026-11-23', '03:00'))
            self.assertEqual(launched, [['/repo/automate/run_osa_tam_model.sh']])
            mgr.child['proc'].rc = 0
            mgr.tick(ts('2026-11-23', '03:05'))
        finally:
            mgr.lock_handle.close()
        state = self.dev / 'var' / 'osa_hold_manager' / 'tam'
        self.assertTrue((state / 'state.json').is_file())
        self.assertEqual(json.loads((state / 'history.jsonl').read_text().splitlines()[-1])['kind'], 'full')
        self.assertTrue((self.dev / 'logs' / 'osa_hold_mgr_tam_20261123.log').is_file())
        self.assertTrue((self.dev / 'var' / 'hot_reload').is_dir())         # its settings record: DEV's
        self.assertEqual(self.snapshot(), before)               # nothing new or changed under the main root

    def test_a_state_folder_outside_dev_is_refused(self):
        import contextlib
        import io
        before = self.snapshot()
        prod = str(self.main / 'var' / 'osa_hold_manager' / 'tam')
        for cmd in ('start', 'ensure', 'pause', 'stop', 'run'):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = M.main(['--model', 'tam', '--dir', prod, cmd])
            self.assertEqual(rc, 1, cmd)
            self.assertEqual(len(out.getvalue().strip().splitlines()), 1, out.getvalue())
            self.assertTrue(out.getvalue().startswith('ERROR - ') and '$OSA_DEV_DATA' in out.getvalue(), out.getvalue())
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(M.main(['--model', 'tam', '--dir', prod, 'history']), 0)   # read only: allowed
        self.assertIn('core prodonly', out.getvalue())
        self.assertEqual(self.snapshot(), before)


if __name__ == '__main__':
    unittest.main()
