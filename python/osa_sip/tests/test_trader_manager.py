# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Offline tests of the SIP trader process manager (osa_sip/trader_manager.py):
python3 -m unittest tests.test_trader_manager (run from python/osa_sip). A fake clock walks whole trading
days and fake child processes stand in for osa_trader.sh, so nothing reaches Webull.
"""

import datetime
import os
import signal
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

os.environ['TZ'] = 'America/New_York'
os.environ['OSA_DRCM_NODE_FILE'] = '/nonexistent/drcm_node'     # not a DRCM node (there a missing gate fails closed)
time.tzset()

from osa_sip import manager as sipm  # noqa: E402
from osa_sip import trader_manager as tm  # noqa: E402

for _name in ('FINVIZ_AUTH_TOKEN', 'WEBULL_PAPER_APP_KEY', 'WEBULL_PAPER_APP_SECRET', 'WEBULL_LIVE_APP_KEY',
              'WEBULL_LIVE_APP_SECRET', 'OSA_UPLOAD_KEY'):
    os.environ.pop(_name, None)

THURSDAY = datetime.date(2026, 10, 29)
SATURDAY = datetime.date(2026, 10, 31)


def T(hhmmss, day=THURSDAY):
    parts = [int(x) for x in hhmmss.split(':')] + [0]
    return datetime.datetime.combine(day, datetime.time(parts[0], parts[1], parts[2])).timestamp()


class FakeProc:
    """A child that ends `runs` seconds after it starts (None: never, until signalled)."""
    count = 0

    def __init__(self, clock, runs=1.0, rc=0):
        FakeProc.count += 1
        self.pid = 90000 + FakeProc.count
        self.clock, self.start, self.runs, self.rc = clock, clock(), runs, rc
        self.signals = []

    def poll(self):
        if self.signals:
            return -15
        if self.runs is not None and self.clock() - self.start >= self.runs:
            return self.rc
        return None

    def send_signal(self, sig):
        self.signals.append(sig)


class Harness:
    def __init__(self, open_tickers=lambda now: False, runs=1.0, gate_runner=None):
        self.tmp = tempfile.TemporaryDirectory()
        root = self.tmp.name
        self.now = T('03:59:00')
        self.started = []
        self.procs = []
        self.files = sipm.Files(os.path.join(root, 'state'))
        self.files.create()
        self.data = os.path.join(root, 'data')
        os.makedirs(os.path.join(self.data, 'screeners', 'sip', 'reports'))
        self.runs = runs

        def launcher(argv, out):
            p = FakeProc(lambda: self.now, self.runs)
            self.started.append((self.now, argv[1:]))
            self.procs.append(p)
            return p
        self.mgr = tm.TraderManager(self.files, 'paper', repo=root, log_dir=os.path.join(root, 'logs'),
                                    data=self.data, clock=lambda: self.now, launcher=launcher,
                                    gate_runner=gate_runner)
        self.mgr.something_open = open_tickers
        self.mgr._signal = lambda proc, sig: proc.send_signal(sig)
        self.mgr.config['fast_worker'] = False      # fast passes as processes here (FastWorkerTests: the worker)

    def step(self, until, every=1.0):
        while self.now < until:
            self.mgr.read_commands()
            self.mgr.reap(self.now)
            if (not self.mgr.child and not self.mgr.paused and not self.mgr.draining
                    and self.now - self.mgr.last_end >= self.mgr.config['child_gap_sec']):
                d = self.mgr.due(self.now)
                if d and self.mgr.gate_allows(self.now):
                    self.mgr.launch(self.now, *d)
                elif not d and self.mgr.flatten_ahead(self.now):
                    self.mgr.gate_allows(self.now)
            self.now += every

    def kinds(self, kind=None):
        return [(datetime.datetime.fromtimestamp(t).strftime('%H:%M:%S'), a[0]) for t, a in self.started
                if kind is None or a[0] == kind]

    def close(self):
        self.tmp.cleanup()


class SettingsChangeTests(unittest.TestCase):
    """A trade settings edit runs a cycle at once (the rule's Path import was missing: it never fired)."""

    def test_a_settled_settings_change_asks_for_a_cycle(self):
        from osa_sip.broker.settings import TradePaths
        h = Harness()
        try:
            src = Path(TradePaths(Path(h.data), h.mgr.api).settings_source('paper'))
            src.parent.mkdir(parents=True, exist_ok=True)
            src.write_text('{}\n')
            settle = h.mgr.config['list_settle_sec']
            os.utime(src, (h.now - 100, h.now - 100))
            self.assertFalse(h.mgr._settings_changed(h.now))            # the first look only notes it
            self.assertFalse(h.mgr._settings_changed(h.now))            # unchanged
            os.utime(src, (h.now - settle / 2, h.now - settle / 2))
            self.assertFalse(h.mgr._settings_changed(h.now))            # changed, not settled yet
            h.now += settle
            self.assertTrue(h.mgr._settings_changed(h.now))             # settled: a cycle now
            self.assertFalse(h.mgr._settings_changed(h.now + 5))        # once
        finally:
            h.close()


class ScheduleTests(unittest.TestCase):
    def test_grid(self):
        s = tm.Schedule(tm.load_config())
        self.assertIsNone(s.cycle_slot(T('04:00:01')))
        self.assertEqual(s.cycle_slot(T('04:00:02')), T('04:00:02'))
        self.assertEqual(s.cycle_slot(T('15:57:00')), T('15:50:02'))     # 15:55 is the flatten's minute
        self.assertEqual(s.next_cycle(T('15:52:00')), T('16:00:02'))
        self.assertIsNone(s.next_cycle(T('19:51:00')))
        self.assertIsNone(s.cycle_slot(T('10:00:05', SATURDAY)))
        self.assertFalse(s.fast_window(T('19:56:00')))

    def test_market_holidays_have_no_slots(self):
        day = datetime.datetime.fromtimestamp(T('10:00:05')).date().isoformat()
        s = tm.Schedule(tm.load_config(), lambda: (day,))
        self.assertIsNone(s.cycle_slot(T('10:00:05')))
        self.assertIsNone(s.next_cycle(T('10:00:05')))
        self.assertFalse(s.fast_window(T('10:00:05')))
        broken = tm.Schedule(tm.load_config(), lambda: 1 / 0)      # an unreadable list: the weekdays decide
        self.assertEqual(broken.cycle_slot(T('10:00:05')), T('10:00:02'))

    def test_config_overrides_and_rejects_unknown(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = os.path.join(tmp, 'config.json')
            with open(p, 'w') as handle:
                handle.write('{"fast_sec": 15, "timeouts": {"fast": 60}}')
            c = tm.load_config(p)
            self.assertEqual((c['fast_sec'], c['timeouts']['fast'], c['timeouts']['cycle']), (15, 60, 280))
            with open(p, 'w') as handle:
                handle.write('{"fast": 15}')
            with self.assertRaises(ValueError):
                tm.load_config(p)


class DayTests(unittest.TestCase):
    def test_a_quiet_day_is_the_cron_schedule(self):
        h = Harness()
        try:
            h.step(T('20:01:00'))
            cycles, flattens = h.kinds('cycle'), h.kinds('flatten')
            self.assertEqual(len(cycles), 189)                       # 4:00-19:45 every 5 min, not 15:55
            self.assertEqual((cycles[0][0], cycles[-1][0]), ('04:00:02', '19:45:02'))
            self.assertNotIn('15:55:02', [c[0] for c in cycles])
            self.assertEqual([f[0] for f in flattens], ['15:55:00', '19:50:00'])   # 19:50 since 11/13
            self.assertEqual(h.kinds('fast'), [])                    # nothing held: no fast passes
            hist = sipm.read_history(h.files.history)
            self.assertTrue(all(b['start'] - a['end'] >= 2.5 for a, b in zip(hist, hist[1:])))
            self.assertEqual(h.started[0][1], ['cycle', '--mode', 'paper'])
            self.assertEqual(h.started[[a[0] for _, a in h.started].index('flatten')][1],
                             ['flatten', '--scheduled', '--mode', 'paper'])
        finally:
            h.close()

    def test_fast_passes_while_something_is_open(self):
        h = Harness(open_tickers=lambda now: T('10:00:00') <= now < T('10:20:00'))
        try:
            h.step(T('10:30:00'))
            fast = [datetime.datetime.strptime(t, '%H:%M:%S') for t, _ in h.kinds('fast')]
            self.assertGreaterEqual(len(fast), 25)
            self.assertTrue(all((b - a).total_seconds() >= 30 for a, b in zip(fast, fast[1:])))
            cycles = {t for t, _ in h.kinds('cycle')}
            for f in fast:          # never within 10 s before a grid cycle
                nxt = h.mgr.schedule.next_cycle(datetime.datetime.combine(THURSDAY, f.time()).timestamp())
                self.assertGreater(nxt - datetime.datetime.combine(THURSDAY, f.time()).timestamp(), 10)
            self.assertIn('10:05:02', cycles)                        # cycles keep their slots
            self.assertFalse([t for t, _ in h.kinds('fast') if t >= '10:20:30'])
        finally:
            h.close()

    def test_a_new_list_starts_a_cycle(self):
        h = Harness()
        try:
            h.step(T('10:01:00'))
            path = os.path.join(h.data, 'screeners', 'sip', 'reports', 'sip_daytrade_top10.csv')
            with open(path, 'w') as handle:
                handle.write('Ticker\n')
            os.utime(path, (h.now, h.now))
            h.mgr.list_mtimes[path] = h.now - 600                  # it existed before, now rewritten
            h.step(T('10:02:00'))
            reasons = [h.mgr.last_result['reason']] if h.mgr.last_result else []
            self.assertIn('10:01:03', [t for t, _ in h.kinds('cycle')])
            self.assertEqual(reasons, ['new SIP list'])
            os.utime(path, (T('10:04:40'), T('10:04:40')))         # next grid cycle 22 s away: no extra one
            h.step(T('10:06:00'))
            self.assertEqual([t for t, _ in h.kinds('cycle') if t > '10:02'], ['10:05:02'])
        finally:
            h.close()

    def test_a_long_child_delays_but_never_overlaps(self):
        h = Harness(runs=400)                                      # every command hangs past its limit
        try:
            h.step(T('04:12:00'))
            self.assertTrue(h.procs[0].signals)                    # stopped after its 280 s limit
            self.assertEqual(h.procs[0].signals[0], signal.SIGTERM)
            starts = [t for t, _ in h.started]
            self.assertTrue(all(b - a >= 280 for a, b in zip(starts, starts[1:])))
            hist = sipm.read_history(h.files.history)
            self.assertEqual(hist[0]['result'], 'timeout')
        finally:
            h.close()

    def test_pause_and_run_by_hand(self):
        h = Harness()
        try:
            sipm.send(h.files, 'pause')
            h.step(T('04:20:00'))
            self.assertEqual(h.started, [])
            sipm.send(h.files, 'resume')
            sipm.send(h.files, 'run', kind='fast')
            h.step(T('04:20:05'))
            self.assertEqual(h.kinds('fast')[0][0], '04:20:00')
        finally:
            h.close()

    def test_a_restart_does_not_repeat_the_slot(self):
        h = Harness()
        try:
            h.step(T('15:56:00'))
            h.mgr.reap(h.now)
            again = tm.TraderManager(h.files, 'paper', repo=h.tmp.name, data=h.data, clock=lambda: h.now,
                                     launcher=lambda argv, out: FakeProc(lambda: h.now))
            again.something_open = lambda now: False
            self.assertIsNone(again.due(h.now))          # 15:50 cycle and 15:55 flatten already started
        finally:
            h.close()

    def test_last_line_skips_log_lines(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = os.path.join(tmp, 'out.log')
            with open(p, 'w') as handle:
                handle.write("--- old\nold summary\n")
                pos = handle.tell()
                handle.write("2026-10-29 10:00:01 INFO x\nentered RUN; holding 1\n2026-10-29 10:00:02 INFO y\nmanual: none\n")
            self.assertEqual(tm.last_line(p, pos), 'entered RUN; holding 1 | manual: none')


class NodeGateTests(unittest.TestCase):
    """The DRCM node gate is asked before each command, so one node trades an account."""

    def gated(self, answer):
        asked = []

        def runner(argv):
            asked.append((h.now, argv))
            return answer(h.now)
        h = Harness(gate_runner=runner)
        os.makedirs(os.path.join(h.tmp.name, 'automate'))
        gate = os.path.join(h.tmp.name, 'automate', 'drtrade_node_gate.sh')
        with open(gate, 'w') as handle:
            handle.write('#!/bin/bash\nexit 0\n')
        return h, asked, gate

    def test_no_gate_script_allows(self):
        h = Harness(gate_runner=lambda argv: 1)          # never called: the repo has no gate
        try:
            h.step(T('04:11:00'))
            self.assertEqual([k for _, k in h.kinds()], ['cycle', 'cycle', 'cycle'])
            self.assertEqual(h.mgr.gate['reason'], 'no node gate')
        finally:
            h.close()

    def test_a_refusal_starts_nothing_until_allowed(self):
        # the standby during a fail back: refused from 10:00 to 10:20, the workstation trades meanwhile
        h, asked, gate = self.gated(lambda now: 1 if T('10:00:00') <= now < T('10:20:00') else 0)
        try:
            h.now = T('09:55:00')
            h.step(T('10:31:00'))
            self.assertEqual([t for t, k in h.kinds('cycle')], ['09:55:02', '10:20:02', '10:25:02', '10:30:02'])
            self.assertEqual(asked[0][1], [gate, 'osa_sip_trader_manager_paper'])
            # asked at most once a gate_check_sec while something is due, not every second
            gaps = [b[0] - a[0] for a, b in zip(asked, asked[1:])]
            self.assertTrue(all(g >= 60 for g in gaps), gaps)
            self.assertTrue(h.mgr.gate['ok'])
        finally:
            h.close()

    def test_refused_state_and_status(self):
        h, asked, gate = self.gated(lambda now: 1)
        try:
            h.now = T('09:54:00')
            h.step(T('09:57:00'))
            self.assertEqual(h.kinds(), [])
            h.mgr.write_state(h.now)
            state = sipm.read_json(h.files.state, {})
            self.assertFalse(state['gate']['ok'])
            text = tm.describe_status(state, 123, 124, now=h.now)
            self.assertIn('NOT TRADING ON THIS NODE: refused (exit 1)', text)
        finally:
            h.close()

    def test_the_gate_is_asked_ahead_of_a_flatten(self):
        # a slow standby gate: the flatten still starts at 15:55:00 on an answer asked before it
        h, asked, gate = self.gated(lambda now: 0)
        try:
            h.now = T('15:52:00')
            h.step(T('15:56:00'))
            self.assertIn(('15:55:00', 'flatten'), h.kinds())
            before = [t for t, _ in asked if T('15:53:30') <= t < T('15:55:00')]
            self.assertTrue(before, [datetime.datetime.fromtimestamp(t).strftime('%H:%M:%S') for t, _ in asked])
            self.assertFalse([t for t, _ in asked if t == T('15:55:00')])
        finally:
            h.close()

    def test_a_gate_that_hangs_refuses(self):
        def runner(argv):
            raise tm.subprocess.TimeoutExpired(argv, 25)
        h = Harness(gate_runner=runner)
        try:
            h.mgr.config['gate'] = '/bin/true'
            h.now = T('09:54:00')
            h.step(T('09:57:00'))
            self.assertEqual(h.kinds(), [])
            self.assertIn('no answer', h.mgr.gate['reason'])
        finally:
            h.close()

    def test_the_real_gate_off_the_cluster_allows(self):
        repo = os.path.dirname(os.path.dirname(os.path.dirname(HERE)))
        script = os.path.join(repo, 'automate', 'drtrade_node_gate.sh')
        if not os.path.exists(script):
            self.skipTest('drtrade_node_gate.sh is not in this checkout')
        h = Harness()
        try:
            h.mgr.config['gate'] = script
            env = dict(os.environ, CFGFILE=os.path.join(h.tmp.name, 'none.sh'))
            h.mgr.gate_runner = lambda argv: tm.subprocess.run(argv, env=env, timeout=30).returncode
            self.assertTrue(h.mgr.gate_allows(h.now))
        finally:
            h.close()


if __name__ == '__main__':
    unittest.main()


class BrokerManagerTest(unittest.TestCase):
    """One trader manager per broker and mode, all in parallel (personal, 2026-10-30)."""

    def test_the_brokers_match_the_api_stack(self):
        from osa_sip.broker import apis
        self.assertEqual(tm.API_NAMES, apis.API_NAMES)

    def test_webull_keeps_its_names_and_commands(self):
        self.assertEqual((tm.unit_name('paper'), tm.unit_name('live', 'alpaca')), ('paper', 'alpaca_live'))
        h = Harness()
        try:
            h.mgr.launch(h.now, 'cycle', 'test')
            self.assertEqual(h.started[-1][1], ['cycle', '--mode', 'paper'])
            h.mgr.child = None
            h.mgr.api, h.mgr.unit = 'alpaca', 'alpaca_paper'
            h.mgr.launch(h.now, 'flatten', 'test')
            self.assertEqual(h.started[-1][1], ['flatten', '--scheduled', '--mode', 'paper', '--api', 'alpaca'])
            self.assertIn('osa_sip_trader_mgr_alpaca_paper_', h.mgr.child['out_path'])
        finally:
            h.close()

    def test_no_manager_for_a_framework_broker(self):
        import contextlib
        import io
        out = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(out):
            rc = tm.main(['--mode', 'paper', '--api', 'ibkr', '--dir', tmp, 'ensure'])
        self.assertEqual(rc, 1)
        self.assertIn('framework only', out.getvalue())


class ChildRegistryTests(unittest.TestCase):
    """PROD trader_manager.cpp tags + mgr_core kill_orphans: each command the manager starts is recorded in
    children.json as trader:<kind>; the orphan cleanup after a crash / hang stops a cycle but never a flatten."""

    def test_children_are_recorded_and_a_flatten_survives_the_cleanup(self):
        import subprocess
        h = Harness()
        real = []

        def launcher(argv, out):
            p = subprocess.Popen(['sleep', '60'], start_new_session=True)
            real.append(p)
            h.started.append((h.now, argv[1:]))
            return p
        h.mgr.launcher = launcher
        path = sipm.children_registry(h.files)
        sipm.set_child_registry(path)
        try:
            h.now = T('15:54:58')
            h.step(T('15:55:02'))
            self.assertIn(('15:55:00', 'flatten'), h.kinds())
            doc = sipm.read_json(path, [])
            tags = [e['tag'] for e in doc]
            self.assertIn('trader:flatten', tags)
            self.assertTrue(all(t.startswith('trader:') for t in tags), tags)
            flat = [p for p in real if any(e['pid'] == p.pid and e['tag'] == 'trader:flatten' for e in doc)][0]
            others = [p for p in real if p is not flat and p.poll() is None]
            self.assertEqual(sipm.kill_orphans(path, wait=5), len(others))
            self.assertIsNone(flat.poll())
            for p in others:
                self.assertIsNotNone(p.wait(timeout=10))
        finally:
            sipm.set_child_registry('')
            for p in real:
                if p.poll() is None:
                    p.kill()
                p.wait()
            h.close()
