# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Offline tests of the SIP process manager (osa_sip/manager.py): python3 -m unittest tests.test_manager
(run from python/osa_sip). Standard library only, like the manager. The planner tests simulate whole
trading days with a fake clock; the daemon tests launch a fake run script in a temporary folder.
"""

import datetime
import fcntl
import json
import os
import signal
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

os.environ['TZ'] = 'America/New_York'
os.environ['OSA_DRCM_NODE_FILE'] = '/nonexistent/drcm_node'     # not a DRCM node (there a missing gate fails closed)
time.tzset()

from osa_sip import manager as m  # noqa: E402

# Offline: the tests never reach a live data feed, the broker or the website with the user's own keys
for _name in ('FINVIZ_AUTH_TOKEN', 'WEBULL_PAPER_APP_KEY', 'WEBULL_PAPER_APP_SECRET', 'OSA_UPLOAD_KEY'):
    os.environ.pop(_name, None)

FRIDAY = datetime.date(2026, 10, 23)
SATURDAY = datetime.date(2026, 10, 24)


def T(hhmm, day=FRIDAY):
    if hhmm.count(':') == 2:
        h, mi, s = hhmm.split(':')
        return m.at_time(day, f"{h}:{mi}") + int(s)
    return m.at_time(day, hhmm)


def fixed(full=7.5, fast=5.0, slim=3.0, slow=()):
    """duration(start, profile): fixed minutes per profile; slow = [(from, to, minutes)] overrides."""
    mins = {'full': full, 'fast': fast, 'slim': slim}

    def duration(start, profile):
        for a, b, x in slow:
            if T(a) <= start < T(b):
                return x * 60
        return mins[profile] * 60
    return duration


def history(profile, minutes, n=8, at='11:00'):
    return [{'start': T(at) - 86400 * (i + 1), 'duration': minutes * 60, 'profile': profile,
             'use_for_estimate': True, 'gainer_cut': m.gainer_cut(m.DEFAULT_CONFIG, profile)} for i in range(n)]


class SimulatedDayTests(unittest.TestCase):

    def run_day(self, duration, config=None, hist=(), events=None, day=FRIDAY):
        return m.simulate(config or m.load_config(), day, duration, hist, events=events)

    def starts(self, runs):
        return {m.hms(r['start']): r for r in runs}

    def assert_no_overlap(self, runs):
        for a, b in zip(runs, runs[1:]):
            self.assertLessEqual(a['end'], b['start'], f"{m.hms(a['start'])} overlaps {m.hms(b['start'])}")

    def test_open_and_close_runs_start_exactly_on_time(self):
        runs = self.run_day(fixed(), hist=history('full', 7.5) + history('fast', 5) + history('slim', 3))
        self.assert_no_overlap(runs)
        s = self.starts(runs)
        for at, kind in (('09:30:00', 'open'), ('16:00:00', 'close'), ('20:00:00', 'after-hours close')):
            self.assertIn(at, s)
            self.assertEqual(s[at]['kind'], kind)
        # the open run must publish within 6 min: full (7.5) does not, fast (5) does
        self.assertEqual(s['09:30:00']['profile'], 'fast')
        self.assertEqual(s['16:00:00']['profile'], 'full')
        # nothing runs in the minute before the open or the close
        for r in runs:
            for anchor in ('09:30', '16:00'):
                self.assertFalse(r['start'] < T(anchor) - 30 < r['end'], m.hms(r['start']))

    def test_pre_open_run_finishes_right_before_the_open(self):
        runs = self.run_day(fixed(), hist=history('full', 7.5))
        pre = [r for r in runs if r['kind'] == 'pre-open']
        self.assertEqual(len(pre), 1)
        self.assertEqual(pre[0]['profile'], 'full')
        self.assertEqual(m.hms(pre[0]['end']), '09:29:30')
        close = [r for r in runs if r['kind'] == 'pre-close']
        self.assertEqual(m.hms(close[0]['end']), '15:59:30')
        # the cadence run before it shrinks to a faster profile so it is done before the pre-open run
        before = [r for r in runs if T('09:10') <= r['start'] < pre[0]['start']]
        self.assertTrue(all(r['end'] <= pre[0]['start'] for r in before))
        self.assertIn('fast', [r['profile'] for r in before])

    def test_slow_early_run_does_not_touch_the_open(self):
        runs = self.run_day(fixed(slow=[('05:00', '05:01', 36)]), hist=history('full', 7.5))
        self.assert_no_overlap(runs)
        s = self.starts(runs)
        self.assertEqual(m.hms(s['05:00:00']['end']), '05:36:00')
        self.assertIn('09:30:00', s)

    def test_run_slower_than_predicted_is_stopped_for_the_open(self):
        # every run starting 9:00-9:29 takes 20 min, far over the 7.5 min estimate
        runs = self.run_day(fixed(slow=[('09:00', '09:29', 20)]), hist=history('full', 7.5))
        stopped = [r for r in runs if r['outcome'] == 'stopped']
        self.assertEqual(len(stopped), 1)
        self.assertEqual(m.hms(stopped[0]['end']), '09:29:30')
        self.assertIn('open run must start', stopped[0]['stop_reason'])
        self.assertIn('09:30:00', self.starts(runs))
        self.assert_no_overlap(runs)

    def test_long_estimates_pick_faster_profiles(self):
        hist = history('full', 14) + history('fast', 7) + history('slim', 4)
        runs = self.run_day(fixed(14, 7, 4), hist=hist)
        s = self.starts(runs)
        self.assertEqual(s['09:30:00']['profile'], 'slim')     # only slim publishes within 6 min
        pre = [r for r in runs if r['kind'] == 'pre-open'][0]
        self.assertEqual(m.hms(pre['start']), '09:15:30')       # 9:29:30 - 14 min
        self.assert_no_overlap(runs)

    def test_back_to_back_after_the_open(self):
        runs = self.run_day(fixed(), hist=history('full', 7.5))
        hot = [r for r in runs if T('09:35') <= r['start'] < T('10:30')]
        gaps = [b['start'] - a['end'] for a, b in zip(hot, hot[1:])]
        self.assertTrue(gaps and max(gaps) <= 15, gaps)

    def test_no_runs_on_weekends_or_holidays(self):
        self.assertEqual(self.run_day(fixed(), day=SATURDAY), [])
        config = m.load_config()
        config['holidays'] = [FRIDAY.isoformat()]
        self.assertEqual(self.run_day(fixed(), config=config), [])

    def test_unexpected_long_run_hits_the_limit(self):
        runs = self.run_day(fixed(slow=[('12:00', '12:01', 90)]), hist=history('full', 7.5))
        r = self.starts(runs)['12:00:00']
        self.assertEqual(r['outcome'], 'stopped')
        self.assertIn('longer than 45', r['stop_reason'])


class PlannerTests(unittest.TestCase):

    def setUp(self):
        self.config = m.load_config()
        self.planner = m.Planner(self.config, m.Estimator(self.config, history('full', 7.5)))

    def test_pause_and_drain(self):
        self.assertEqual(self.planner.decide(T('11:00'), m.View(paused=True)).action, 'idle')
        self.assertEqual(self.planner.decide(T('11:00'), m.View(draining=True)).action, 'idle')
        self.assertEqual(self.planner.decide(T('11:00'), m.View()).action, 'start')

    def test_manual_run_waits_in_the_minute_before_the_open(self):
        v = m.View(request={'profile': 'auto'}, last_ok_start=T('09:22'), last_end=T('09:29:20'))
        self.assertEqual(self.planner.decide(T('09:29:40'), v).action, 'wait')
        d = self.planner.decide(T('09:30'), v)
        self.assertEqual((d.action, d.kind), ('start', 'open'))
        v = m.View(request={'profile': 'slim'})
        d = self.planner.decide(T('12:01'), v)
        self.assertEqual((d.action, d.profile, d.kind), ('start', 'slim', 'manual'))
        d = self.planner.decide(T('12:01', SATURDAY), m.View(request={'profile': 'auto'}))
        self.assertEqual((d.action, d.profile), ('start', 'full'))

    def test_failed_run_is_retried_after_a_pause(self):
        v = m.View(last_ok_start=T('10:45'), last_end=T('11:01'), last_result='failed')
        self.assertEqual(self.planner.decide(T('11:02'), v).action, 'wait')
        self.assertEqual(self.planner.decide(T('11:03:10'), v).action, 'start')

    def test_external_run_is_stopped_only_at_a_preempt_anchor(self):
        v = m.View(running={'start': T('09:20'), 'profile': '?', 'kind': 'external', 'external': True})
        self.assertEqual(self.planner.decide(T('09:28'), v).action, 'wait')
        self.assertEqual(self.planner.decide(T('09:29:31'), v).action, 'stop')
        self.config['stop_external'] = False
        self.assertEqual(self.planner.decide(T('09:29:31'), v).action, 'wait')
        v.running['start'] = T('11:00')
        self.assertEqual(self.planner.decide(T('12:30'), v).action, 'wait')   # no max-run limit on it

    def test_next_start(self):
        t, d = self.planner.next_start(T('09:23'), m.View(last_ok_start=T('09:15'), last_end=T('09:20'),
                                                          marks={'2026-10-23 09:30': T('09:22')},
                                                          last_result='ok'))
        # the pre-open run (9:22) is marked but the last good start is 9:15 -> it failed: retried
        self.assertIsNotNone(t)
        t, d = self.planner.next_start(T('20:10'), m.View(last_ok_start=T('20:00'), last_end=T('20:08')))
        self.assertEqual(m.hms(t), '04:00:00')
        self.assertEqual(m.local_day(t), FRIDAY + datetime.timedelta(days=3))   # Monday


class ConfigTests(unittest.TestCase):

    def test_example_config_matches_the_defaults(self):
        example = os.path.join(HERE, '..', '..', '..', 'automate', 'osa_sip_manager.config.example.json')
        self.assertEqual(m.load_config(example), m.DEFAULT_CONFIG)

    def test_partial_and_bad_configs(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, 'config.json')
            with open(path, 'w') as f:
                json.dump({'_comment': 'x', 'max_run_minutes': 30, 'default_minutes': {'full': 10}}, f)
            c = m.load_config(path)
            self.assertEqual(c['max_run_minutes'], 30)
            self.assertEqual(c['default_minutes'], {'full': 10, 'fast': 5.0, 'slim': 3.0})
            self.assertEqual(c['windows'], m.DEFAULT_CONFIG['windows'])
            with open(path, 'w') as f:
                json.dump({'max_run_minutse': 30}, f)
            with self.assertRaises(ValueError):
                m.load_config(path)


class EstimatorTests(unittest.TestCase):

    def setUp(self):
        self.config = m.load_config()

    def test_defaults_and_scaling(self):
        e = m.Estimator(self.config)
        self.assertEqual(e.seconds('full'), 8 * 60)
        e = m.Estimator(self.config, history('full', 10))
        self.assertAlmostEqual(e.seconds('fast'), 10 * 60 * 5 / 8)

    def test_one_outlier_is_ignored(self):
        h = history('full', 7) + [{'start': T('05:00'), 'duration': 36 * 60, 'profile': 'full',
                                   'use_for_estimate': True}]
        self.assertLess(m.Estimator(self.config, h).seconds('full', T('12:00')), 8 * 60)

    def test_same_session_band_is_preferred(self):
        h = history('full', 7, at='11:00') + history('full', 12, at='05:00')
        e = m.Estimator(self.config, h)
        self.assertAlmostEqual(e.seconds('full', T('06:00')), 12 * 60)
        self.assertAlmostEqual(e.seconds('full', T('13:00')), 7 * 60)

    def test_failed_runs_are_not_used(self):
        h = history('full', 7) + [{'start': T('09:00'), 'duration': 5, 'profile': 'full',
                                   'use_for_estimate': False}] * 10
        self.assertAlmostEqual(m.Estimator(self.config, h).seconds('full'), 7 * 60)


FAKE_RUN = textwrap.dedent('''\
    #!/bin/bash
    # A stand-in for run_osa_sip_model.sh: reports progress, sleeps, exits with $FAKE_RC
    echo "args: $*"
    echo "token: ${FINVIZ_AUTH_TOKEN:-none}" > "$FAKE_OUT"
    for i in 1 2 3; do
        printf '{"stage": "analyze", "done": %d, "total": 3, "time": %s}' $i "$(date +%s)" > "$OSA_SIP_PROGRESS_FILE"
        sleep ${FAKE_SLEEP:-0.2}
    done
    printf '{"stage": "upload", "time": %s}' "$(date +%s)" > "$OSA_SIP_PROGRESS_FILE"
    exit ${FAKE_RC:-0}
''')


class DaemonTests(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = self.tmp.name
        self.script = os.path.join(root, 'fake_run.sh')
        with open(self.script, 'w') as f:
            f.write(FAKE_RUN)
        os.chmod(self.script, 0o755)
        self.auth = os.path.join(root, 'finviz_auth')
        with open(self.auth, 'w') as f:
            f.write("export FINVIZ_AUTH_TOKEN='secret-token'\n")
        self.files = m.Files(os.path.join(root, 'mgr'))
        self.files.create()
        # no trading days, so only commands start runs
        with open(self.files.config, 'w') as f:
            json.dump({'run_script': self.script, 'days': [], 'tick_sec': 0.2, 'min_gap_sec': 0}, f)
        self.data = os.path.join(root, 'data')
        os.environ.update(FAKE_OUT=os.path.join(root, 'out.txt'), FAKE_RC='0', FAKE_SLEEP='0.2')

    def tearDown(self):
        self.tmp.cleanup()

    def manager(self):
        mgr = m.Manager(self.files, data_dir=self.data, repo=self.tmp.name, auth_file=self.auth,
                        log_dir=os.path.join(self.tmp.name, 'logs'))
        self.assertTrue(mgr.acquire())
        self.addCleanup(mgr.lock_handle.close)
        return mgr

    def until(self, mgr, done, timeout=20):
        deadline = time.time() + timeout
        while time.time() < deadline:
            mgr.tick(time.time())
            if done():
                return
            time.sleep(0.1)
        self.fail('timed out')

    def test_requested_run_records_history_and_progress(self):
        mgr = self.manager()
        m.send(self.files, 'run', profile='fast')
        mgr.tick(time.time())
        self.assertIsNotNone(mgr.proc)
        state = m.read_json(self.files.state)
        self.assertEqual(state['run']['profile'], 'fast')
        self.until(mgr, lambda: mgr.proc is None)
        h = m.read_history(self.files.history)
        self.assertEqual(len(h), 1)
        self.assertEqual((h[0]['result'], h[0]['rc'], h[0]['profile'], h[0]['kind']), ('ok', 0, 'fast', 'manual'))
        self.assertIn('analyze', h[0]['stages'])
        with open(os.environ['FAKE_OUT']) as f:
            self.assertEqual(f.read().strip(), 'token: secret-token')   # sourced in the child
        with open(h[0]['log']) as f:
            out = f.read()
        self.assertIn('--candidates 30', out)
        self.assertNotIn('secret-token', out)
        self.assertEqual(mgr.view.last_ok_start, h[0]['start'])

    def test_node_gate_refusal_starts_no_run(self):
        """A running manager asks the DRCM node gate before it starts a run (cron asks only at `ensure`)."""
        mgr = self.manager()
        gate = os.path.join(self.tmp.name, 'automate', 'drtrade_node_gate.sh')
        os.makedirs(os.path.dirname(gate))
        with open(gate, 'w') as f:
            f.write('#!/bin/sh\nexit 1\n')
        asked, answer = [], [1]
        mgr.gate_runner = lambda argv: asked.append(argv) or answer[0]
        m.send(self.files, 'run')
        mgr.tick(1000.0)
        self.assertIsNone(mgr.proc)                               # refused: nothing started
        self.assertEqual(asked, [[gate, 'osa_sip_manager']])
        self.assertIn('node gate', mgr.yielding)
        state = m.read_json(self.files.state)
        self.assertFalse(state['gate']['ok'])
        self.assertIn('NO RUNS ON THIS NODE', m.describe_status(state, os.getpid(), 1000.0))
        mgr.tick(1030.0)
        self.assertEqual(len(asked), 1)                           # one answer is used for gate_check_sec
        answer[0] = 0
        mgr.tick(1061.0)                                          # asked again: allowed, the wanted run starts
        self.assertEqual(len(asked), 2)
        self.assertIsNotNone(mgr.proc)
        self.until(mgr, lambda: mgr.proc is None)

    def test_no_gate_script_allows(self):
        mgr = self.manager()                                      # the repo (a temp dir) has no gate script
        mgr.gate_runner = lambda argv: self.fail('no gate to ask')
        m.send(self.files, 'run')
        mgr.tick(time.time())
        self.assertIsNotNone(mgr.proc)
        self.assertEqual(mgr.gate['reason'], 'no node gate')
        self.until(mgr, lambda: mgr.proc is None)

    def test_trouble_alert_quiet_time_and_bad_exits(self):
        """PROD mgr_core alert_trouble / record_bad_exit: one alert per 30 min per quiet file; bad exits counted."""
        sent, T0 = [], 1.8e9
        old = m.ALERT_SENDER
        m.ALERT_SENDER = lambda subject, body, short: sent.append(short)
        try:
            with tempfile.TemporaryDirectory() as tmp:
                files = m.Files(tmp)
                self.assertTrue(m.alert_trouble(files, 'hung', now=T0))
                self.assertFalse(m.alert_trouble(files, 'hung again', now=T0 + 500))           # inside 30 min
                self.assertTrue(m.alert_trouble(files, 'content', quiet_file='alert_content.json', now=T0 + 500))
                self.assertTrue(m.alert_trouble(files, 'hung later', now=T0 + 1801))
                self.assertEqual(len(sent), 3)
                self.assertEqual(m.record_bad_exit(files, 'exit 1', now=T0), 1)
                self.assertEqual(m.record_bad_exit(files, 'signal 9', now=T0 + 100), 2)
                self.assertEqual(m.record_bad_exit(files, 'exit 1', now=T0 + 1300), 1)   # 10 min window
        finally:
            m.ALERT_SENDER = old

    def test_drcm_node_without_gate_script_fails_closed(self):
        """PROD b2f4bad: on a DRCM node a missing gate script is still asked, so the gate refuses (no answer)."""
        with tempfile.TemporaryDirectory() as tmp:
            node = os.path.join(tmp, 'my_cluster_info.sh')
            self.assertEqual(m.gate_command('auto', tmp), [])
            open(node, 'w').close()
            old = os.environ['OSA_DRCM_NODE_FILE']
            os.environ['OSA_DRCM_NODE_FILE'] = node
            try:
                argv = m.gate_command('auto', tmp)
                self.assertEqual(argv, [os.path.join(tmp, 'automate', 'drtrade_node_gate.sh')])
                g = m.ask_gate(dict(m.GATE_UNASKED), 1000.0, argv, lambda a: m.run_gate(a, 5), 60, 'job')
                self.assertFalse(g['ok'])
                self.assertIn('no answer', g['reason'])
            finally:
                os.environ['OSA_DRCM_NODE_FILE'] = old

    def test_busy_and_failed_exit_codes(self):
        mgr = self.manager()
        for rc, result in (('3', 'busy'), ('1', 'failed')):
            os.environ['FAKE_RC'] = rc
            m.send(self.files, 'run')
            mgr.tick(time.time())
            self.until(mgr, lambda: mgr.proc is None)
            self.assertEqual(m.read_history(self.files.history)[-1]['result'], result)
        self.assertEqual(mgr.view.last_ok_start, 0)

    def test_stop_run_interrupts_the_whole_process_group(self):
        os.environ['FAKE_SLEEP'] = '30'
        mgr = self.manager()
        m.send(self.files, 'run')
        mgr.tick(time.time())
        pid = mgr.proc.pid
        time.sleep(0.5)
        m.send(self.files, 'stop-run')
        t0 = time.time()
        mgr.tick(time.time())
        self.assertLess(time.time() - t0, 8)
        self.assertIsNone(mgr.proc)
        self.assertFalse(m.alive(pid))
        self.assertEqual(m.read_history(self.files.history)[-1]['result'], 'stopped')

    def test_pause_and_stop_commands(self):
        mgr = self.manager()
        m.send(self.files, 'pause')
        m.send(self.files, 'run')
        mgr.tick(time.time())
        self.assertIsNone(mgr.proc)
        self.assertTrue(m.read_json(self.files.state)['paused'])
        m.send(self.files, 'stop', wait=0)
        mgr.tick(time.time())
        self.assertTrue(mgr.exit)

    def test_external_run_holding_the_lock_is_followed(self):
        lock_dir = os.path.join(self.data, 'screeners', 'sip')
        os.makedirs(lock_dir)
        with open(os.path.join(lock_dir, '.osa_sip.lock'), 'a+') as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            handle.write(str(os.getpid()))
            handle.flush()
            self.assertEqual(m.sip_lock_holder(self.data), os.getpid())
            mgr = self.manager()
            m.send(self.files, 'run')
            mgr.tick(time.time())
            self.assertIsNone(mgr.proc)                       # waits for the other run
            self.assertEqual(m.read_json(self.files.state)['external']['pid'], os.getpid())
        self.assertIsNone(m.sip_lock_holder(self.data))
        mgr.tick(time.time())
        self.assertIsNotNone(mgr.proc)
        self.until(mgr, lambda: mgr.proc is None)

    def test_command_line_daemon(self):
        env = dict(os.environ, OSA_SIP_MANAGER_DIR=self.files.root, OSA_DATA=self.data,
                   OSAlogs=os.path.join(self.tmp.name, 'logs'), FINVIZ_AUTH=self.auth,
                   OSA_PUBLIC_REPO=self.tmp.name)
        cli = [sys.executable, os.path.join(os.path.dirname(HERE), 'osa_sip_manager.py')]

        def run(*args):
            return subprocess.run(cli + list(args), env=env, stdout=subprocess.PIPE,
                                  stderr=subprocess.STDOUT, universal_newlines=True, timeout=120)
        self.assertEqual(run('status').returncode, 3)
        self.assertEqual(run('start').returncode, 0)
        try:
            self.assertEqual(run('ensure').returncode, 0)
            st = run('status')
            self.assertEqual(st.returncode, 0, st.stdout)
            self.assertIn('Manager: running', st.stdout)
            self.assertEqual(run('run', 'bogus').returncode, 64)
            self.assertEqual(run('run', 'slim').returncode, 0)
            deadline = time.time() + 20
            while time.time() < deadline and not m.read_history(self.files.history):
                time.sleep(0.2)
            self.assertEqual(m.read_history(self.files.history)[-1]['profile'], 'slim')
            self.assertIn('slim', run('history').stdout)
        finally:
            out = run('stop', '--wait', '5')
        self.assertEqual(out.returncode, 0, out.stdout)
        self.assertEqual(run('status').returncode, 3)
        self.assertIn('Simulated SIP schedule', run('plan', '--date', '2026-10-23').stdout)


class SupervisorTests(unittest.TestCase):
    """The built-in supervisor (started by `start` / `ensure`) and the cron `ensure` backstop."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.files = m.Files(os.path.join(self.tmp.name, 'mgr'))
        self.files.create()
        with open(self.files.config, 'w') as f:
            json.dump({'run_script': '/bin/true', 'days': [], 'tick_sec': 0.2, 'hang_sec': 2,
                       'supervisor_grace_sec': 1}, f)
        # the alerts go to a fake sender that writes what it gets to a file (never a real mail / text / push)
        self.sent = os.path.join(self.tmp.name, 'alerts.txt')
        fake = os.path.join(self.tmp.name, 'fake_alert.sh')
        with open(fake, 'w') as f:
            f.write(f'#!/bin/sh\n{{ echo "ARGS $*"; cat; echo; }} >> {self.sent}\n')
        os.chmod(fake, 0o755)
        self.env = dict(os.environ, OSA_SIP_MANAGER_DIR=self.files.root,
                        OSA_DATA=os.path.join(self.tmp.name, 'data'), OSAlogs=os.path.join(self.tmp.name, 'logs'),
                        OSA_ALERT_MAIL_CMD=fake, OSA_ALERT_PUSH_CMD=fake)
        self.cli = [sys.executable, os.path.join(os.path.dirname(HERE), 'osa_sip_manager.py')]
        self.orphans = []
        self.addCleanup(self.cleanup)

    def cleanup(self):
        self.run_cli('stop')
        for pid in (m.supervisor_pid(self.files), m.manager_pid(self.files)):
            if pid:
                os.kill(pid, signal.SIGKILL)
        for proc in self.orphans:          # only the children this test started
            if proc.poll() is None:
                proc.kill()
            proc.wait()
        self.tmp.cleanup()

    def fake_child(self, tag):
        """A child of 'the manager' in its own session, recorded in children.json as the manager would."""
        proc = subprocess.Popen(['sleep', '60'], start_new_session=True)
        self.orphans.append(proc)
        path = m.children_registry(self.files)
        doc = m.read_json(path, []) or []
        doc.append({'pid': proc.pid, 'pgid': proc.pid, 'start': m.proc_start(proc.pid), 'tag': tag, 'manager': 0})
        m.write_json(path, doc)
        return proc

    def alerts(self):
        try:
            with open(self.sent) as f:
                return f.read()
        except OSError:
            return ''

    def run_cli(self, *args):
        return subprocess.run(self.cli + list(args), env=self.env, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, universal_newlines=True, timeout=120)

    def wait_for(self, cond, timeout=15):
        deadline = time.time() + timeout
        while time.time() < deadline:
            value = cond()
            if value:
                return value
            time.sleep(0.2)
        self.fail('timed out')

    def gone(self, pid):
        if not m.alive(pid):
            return True
        with open(f'/proc/{pid}/stat') as stat:
            return stat.read().split()[2] == 'Z'

    def start(self):
        out = self.run_cli('ensure')
        self.assertEqual(out.returncode, 0, out.stdout)
        sup = self.wait_for(lambda: m.supervisor_pid(self.files))
        mgr = self.wait_for(lambda: m.manager_pid(self.files))
        return sup, mgr

    def test_crashed_manager_is_restarted_within_seconds(self):
        sup, first = self.start()
        self.assertEqual(self.run_cli('ensure').returncode, 0)     # healthy: left alone
        self.assertEqual(m.manager_pid(self.files), first)
        st = self.run_cli('status')
        self.assertIn(f'Supervisor: pid {sup}', st.stdout)
        t0 = time.time()
        os.kill(first, signal.SIGKILL)
        self.wait_for(lambda: (m.manager_pid(self.files) or first) != first and m.manager_pid(self.files))
        self.assertLess(time.time() - t0, 8)
        self.assertEqual(m.supervisor_pid(self.files), sup)

    def test_hung_manager_is_restarted_by_the_supervisor(self):
        sup, first = self.start()
        os.kill(first, signal.SIGSTOP)                               # hung: no heartbeat any more
        self.wait_for(lambda: (m.manager_pid(self.files) or first) != first and m.manager_pid(self.files),
                               timeout=20)
        self.assertTrue(self.gone(first))
        self.assertEqual(m.supervisor_pid(self.files), sup)
        with open(os.path.join(self.tmp.name, 'logs', 'osa_sip_manager.log')) as f:
            self.assertIn('is hung', f.read())

    def test_manager_waiting_on_the_disk_is_not_killed(self):
        """11/23/2026: the root filesystem's XFS log stalled > 2 min and the SIP manager was killed as hung while it
        only waited on the disk. A manager whose thread is in state D (a fake /proc, OSA_PROC_ROOT) gets more time;
        one that is stopped in state S is still killed."""
        proc_root = os.path.join(self.tmp.name, 'proc')
        self.env['OSA_PROC_ROOT'] = proc_root
        sup, first = self.start()

        def fake_state(state):
            d = os.path.join(proc_root, str(first), 'task', str(first))
            os.makedirs(d, exist_ok=True)
            with open(os.path.join(d, 'stat'), 'w') as f:
                f.write(f"{first} (osa_sip_manager) {state} 1 1 1\n")
        logf = os.path.join(self.tmp.name, 'logs', 'osa_sip_manager.log')

        def log_text():
            with open(logf) as f:
                return f.read()
        fake_state('D')
        os.kill(first, signal.SIGSTOP)
        time.sleep(6)                                                # 3 x hang_sec without a heartbeat
        self.assertEqual(m.manager_pid(self.files), first)
        os.kill(first, signal.SIGCONT)
        self.wait_for(lambda: 'the heartbeat is back after the disk wait' in log_text())
        self.assertIn('waits on the disk', log_text())
        self.assertNotIn('is hung', log_text())
        fake_state('S')
        os.kill(first, signal.SIGSTOP)
        # the disk grace of the last D sight runs out (15 s), then the usual kill (TERM, 10 s, KILL)
        self.wait_for(lambda: f'manager pid {first} is hung' in log_text(), timeout=30)
        self.wait_for(lambda: (m.manager_pid(self.files) or first) != first and m.manager_pid(self.files),
                      timeout=30)
        self.assertEqual(m.supervisor_pid(self.files), sup)

    def test_hung_manager_children_are_stopped_but_not_a_flatten(self):
        """PROD mgr_core supervise: the hung manager's children (children.json) are stopped before the new manager
        starts, except a running flatten; the supervisor beats while it restarts the manager."""
        sup, first = self.start()
        run = self.fake_child('sip_run:full')
        flatten = self.fake_child('trader:flatten')
        os.kill(first, signal.SIGSTOP)
        self.wait_for(lambda: (m.manager_pid(self.files) or first) != first and m.manager_pid(self.files),
                      timeout=20)
        self.wait_for(lambda: run.poll() is not None)
        self.assertIsNone(flatten.poll())                            # the flatten finishes on its own
        self.assertLess(m.heartbeat_age(self.files), 5)
        with open(os.path.join(self.tmp.name, 'logs', 'osa_sip_manager.log')) as f:
            log_text = f.read()
        self.assertIn(f"stopping the dead manager's child pid {run.pid} (sip_run:full)", log_text)
        self.assertIn(f"the dead manager's flatten pid {flatten.pid} keeps running", log_text)

    def test_crashed_manager_children_are_stopped(self):
        sup, first = self.start()
        run = self.fake_child('night_list')
        os.kill(first, signal.SIGKILL)
        self.wait_for(lambda: run.poll() is not None)
        self.wait_for(lambda: (m.manager_pid(self.files) or first) != first and m.manager_pid(self.files))

    def test_ensure_restarts_a_stuck_supervisor_and_manager(self):
        sup, first = self.start()
        os.kill(sup, signal.SIGSTOP)
        os.kill(first, signal.SIGSTOP)
        time.sleep(3.5)                                              # past hang_sec + supervisor_grace_sec
        self.assertIn('looks hung', self.run_cli('status').stdout)
        run = self.fake_child('sip_run:slim')
        out = self.run_cli('ensure')
        self.assertEqual(out.returncode, 0, out.stdout)
        self.assertIn('is hung', out.stdout)
        new_sup = self.wait_for(lambda: m.supervisor_pid(self.files))
        new_mgr = self.wait_for(lambda: m.manager_pid(self.files))
        self.assertNotEqual((new_sup, new_mgr), (sup, first))
        self.wait_for(lambda: self.gone(sup) and self.gone(first))
        # PROD ensure_or_start: the children stopped, 'hung (ensure)' recorded, one alert sent
        self.assertIsNotNone(run.poll())
        hows = [h.get('how') for h in m.read_history(os.path.join(self.files.root, 'exits.jsonl'))]
        self.assertIn('hung (ensure)', hows)
        self.assertIn('process check: the SIP manager had no heartbeat for', self.alerts())
        self.assertIn('ARGS --sms', self.alerts())

    def test_running_manager_is_adopted_by_a_new_supervisor(self):
        sup, mgr = self.start()
        os.kill(sup, signal.SIGKILL)
        self.wait_for(lambda: not m.supervisor_pid(self.files))
        self.assertIn('Supervisor: NOT RUNNING', self.run_cli('status').stdout)
        self.assertEqual(self.run_cli('ensure').returncode, 0)
        self.wait_for(lambda: m.supervisor_pid(self.files))
        time.sleep(1)
        self.assertEqual(m.manager_pid(self.files), mgr)             # the same manager, now watched

    def test_stop_stops_both_and_nothing_restarts(self):
        sup, mgr = self.start()
        left = self.fake_child('other:osa_fast_gainers.sh')
        out = self.run_cli('stop')
        self.assertEqual(out.returncode, 0, out.stdout)
        self.assertIn('Stopped 1 child process(es) the SIP manager left running', out.stdout)
        self.assertIsNotNone(left.poll())
        time.sleep(3)
        self.assertIsNone(m.manager_pid(self.files))
        self.assertIsNone(m.supervisor_pid(self.files))
        self.assertEqual(self.run_cli('status').returncode, 3)


class ChildRegistryTests(unittest.TestCase):
    """PROD mgr_core children registry + kill_orphans in Python (sipm.register_child / kill_orphans)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, 'children.json')
        self.procs = []
        self.addCleanup(self.cleanup)

    def cleanup(self):
        m.set_child_registry('')
        for proc in self.procs:          # only what this test started
            if proc.poll() is None:
                proc.kill()
            proc.wait()
        self.tmp.cleanup()

    def spawn(self, argv):
        proc = subprocess.Popen(argv, start_new_session=True)
        self.procs.append(proc)
        return proc

    def test_register_is_a_no_op_without_a_registry(self):
        m.set_child_registry('')
        proc = self.spawn(['sleep', '30'])
        m.register_child(proc.pid, proc.pid, 'x')
        self.assertFalse(os.path.exists(self.path))

    def test_register_drops_gone_children(self):
        m.set_child_registry(self.path)
        a = self.spawn(['true'])
        a.wait()
        m.write_json(self.path, [{'pid': a.pid, 'pgid': a.pid, 'start': 12345, 'tag': 'old'}])
        b = self.spawn(['sleep', '30'])
        m.register_child(b.pid, b.pid, 'sip_run:full')
        doc = m.read_json(self.path)
        self.assertEqual([(e['pid'], e['tag'], e['manager']) for e in doc], [(b.pid, 'sip_run:full', os.getpid())])
        self.assertEqual(doc[0]['start'], m.proc_start(b.pid))

    def test_kill_orphans_stops_the_group_and_keeps_a_flatten(self):
        m.set_child_registry(self.path)
        # a shell whose background job outlives it (the group stays behind the leader)
        sh = self.spawn(['sh', '-c', 'sleep 60 & echo $! > ' + os.path.join(self.tmp.name, 'gc') + '; wait'])
        flat = self.spawn(['sleep', '60'])
        m.register_child(sh.pid, sh.pid, 'trader:cycle')
        m.register_child(flat.pid, flat.pid, m.FLATTEN_TAG)
        deadline = time.time() + 10
        while time.time() < deadline and not os.path.exists(os.path.join(self.tmp.name, 'gc')):
            time.sleep(0.05)
        time.sleep(0.2)
        with open(os.path.join(self.tmp.name, 'gc')) as f:
            gc = int(f.read())
        self.assertEqual(m.kill_orphans(self.path, wait=5), 1)
        sh.wait(timeout=10)
        deadline = time.time() + 10
        while time.time() < deadline and m.proc_start(gc) >= 0:
            time.sleep(0.1)
        self.assertEqual(m.proc_start(gc), -1)                      # the grandchild in its group too
        self.assertIsNone(flat.poll())                              # the flatten keeps running
        self.assertFalse(os.path.exists(self.path))
        self.assertEqual(m.kill_orphans(self.path), 0)              # nothing recorded: nothing to do

    def test_a_reused_pid_is_not_killed(self):
        proc = self.spawn(['sleep', '30'])
        m.write_json(self.path, [{'pid': proc.pid, 'pgid': proc.pid, 'start': m.proc_start(proc.pid) - 7,
                                  'tag': 'sip_run:slim'}])
        self.assertEqual(m.kill_orphans(self.path, wait=1), 0)
        self.assertIsNone(proc.poll())

    def test_kill_orphans_drains_the_fast_worker(self):
        # review dev.md 4: on stop the fast worker ends after its pass (its input closed): it is waited for, not killed
        from osa_sip import trader_manager as tm
        worker = self.spawn(['sh', '-c', 'sleep 1; exit 0'])
        cycle = self.spawn(['sleep', '60'])
        m.write_json(self.path, [
            {'pid': worker.pid, 'pgid': worker.pid, 'start': m.proc_start(worker.pid), 'tag': tm.FAST_WORKER_TAG},
            {'pid': cycle.pid, 'pgid': cycle.pid, 'start': m.proc_start(cycle.pid), 'tag': 'trader:cycle'}])
        t0 = time.time()
        self.assertEqual(m.kill_orphans(self.path, wait=5, drain=(tm.FAST_WORKER_TAG,), drain_wait=20), 1)
        self.assertLess(time.time() - t0, 15)
        self.assertEqual(worker.wait(timeout=10), 0)                # ended on its own
        self.assertEqual(cycle.wait(timeout=10), -signal.SIGTERM)  # a left-over cycle is still stopped

    def test_kill_orphans_stops_a_worker_that_does_not_drain(self):
        from osa_sip import trader_manager as tm
        worker = self.spawn(['sleep', '60'])
        m.write_json(self.path, [{'pid': worker.pid, 'pgid': worker.pid, 'start': m.proc_start(worker.pid),
                                  'tag': tm.FAST_WORKER_TAG}])
        self.assertEqual(m.kill_orphans(self.path, wait=5, drain=(tm.FAST_WORKER_TAG,), drain_wait=0.5), 1)
        self.assertEqual(worker.wait(timeout=10), -signal.SIGTERM)

    def test_kill_orphans_sigkills_a_child_that_ignores_sigterm(self):
        proc = self.spawn(['sh', '-c', 'trap "" TERM; while :; do sleep 0.1; done'])
        time.sleep(0.2)
        m.write_json(self.path, [{'pid': proc.pid, 'pgid': proc.pid, 'start': m.proc_start(proc.pid), 'tag': 'x'}])
        self.assertEqual(m.kill_orphans(self.path, wait=0.5), 1)
        self.assertEqual(proc.wait(timeout=10), -signal.SIGKILL)

    def test_restart_hung_cleanup_records_and_alert_text(self):
        files = m.Files(os.path.join(self.tmp.name, 'mgr'))
        files.create()
        sent = []
        old = m.ALERT_SENDER
        m.ALERT_SENDER = lambda subject, body, short: sent.append(short)
        try:
            reason = m.restart_hung_cleanup(files, 'news manager', 1234.4)
            self.assertEqual(reason, 'process check: the news manager had no heartbeat for 1234s: restarted')
            self.assertEqual(sent, [])                               # sent once the new manager is up
            m.ensure_alert(files, reason)
            m.ensure_alert(files, '')                                # nothing hung: no alert
        finally:
            m.ALERT_SENDER = old
        self.assertEqual(len(sent), 1)
        self.assertIn('manager trouble', sent[0])
        self.assertEqual([h['how'] for h in m.read_history(os.path.join(files.root, 'exits.jsonl'))], ['hung (ensure)'])


if __name__ == '__main__':
    unittest.main()
