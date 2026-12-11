# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The SIP trader's persistent fast pass worker (osa_sip/broker/fast_worker.py, trader_manager.FastWorker):
python3 -m unittest tests.test_fast_worker (run from python/osa_sip). A fake worker process speaks the pipe
protocol; nothing reaches Webull.
"""

import datetime
import io
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

os.environ['TZ'] = 'America/New_York'
os.environ['OSA_DRCM_NODE_FILE'] = '/nonexistent/drcm_node'     # not a DRCM node (there a missing gate fails closed)
time.tzset()

from osa_sip import manager as sipm  # noqa: E402
from osa_sip import trader_manager as tm  # noqa: E402
from osa_sip.broker import fast_worker  # noqa: E402

THURSDAY = datetime.date(2026, 10, 29)

# A stand-in worker: one reply per request line, as the plan in FAKE_PLAN says (sleep seconds, rc, out)
FAKE_WORKER = r'''
import json, os, sys, time
plan = json.loads(os.environ.get('FAKE_PLAN', '[]'))
log = os.environ.get('FAKE_LOG')
n = 0
for line in sys.stdin:
    req = json.loads(line)
    step = plan[n] if n < len(plan) else {}
    n += 1
    if log:
        with open(log, 'a') as f:
            f.write(json.dumps({'pid': os.getpid(), 'id': req['id']}) + '\n')
    time.sleep(step.get('sleep', 0))
    sys.stdout.write(json.dumps({'id': req['id'], 'rc': step.get('rc', 0), 'out': step.get('out', 'fast: ok'),
                                 'cpu': 0.01}) + '\n')
    sys.stdout.flush()
'''


def T(hhmmss, day=THURSDAY):
    h, m, s = (int(x) for x in hhmmss.split(':'))
    return datetime.datetime.combine(day, datetime.time(h, m, s)).timestamp()


class ManagerWorkerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = self.tmp.name
        self.script = os.path.join(root, 'fake_worker.py')
        with open(self.script, 'w') as f:
            f.write(FAKE_WORKER)
        self.log = os.path.join(root, 'worker.log')
        self.now = T('10:00:00')
        self.files = sipm.Files(os.path.join(root, 'state'))
        self.files.create()
        self.data = os.path.join(root, 'data')
        os.makedirs(os.path.join(self.data, 'screeners', 'sip', 'reports'))
        self.spawned = []
        self.plan = []
        self.head = ['a' * 40]

        def worker_launcher(argv, err):
            env = dict(os.environ, FAKE_PLAN=json.dumps(self.plan), FAKE_LOG=self.log)
            p = subprocess.Popen([sys.executable, self.script], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                 stderr=err, env=env, start_new_session=True)
            self.spawned.append((argv, p))
            return p

        def launcher(argv, out):
            raise AssertionError(f"a fast process was started: {argv}")
        self.mgr = tm.TraderManager(self.files, 'paper', repo=root, log_dir=os.path.join(root, 'logs'),
                                    data=self.data, clock=lambda: self.now, launcher=launcher,
                                    worker_launcher=worker_launcher)
        tm.repo_head = lambda repo: self.head[0]
        self.addCleanup(lambda: setattr(tm, 'repo_head', REPO_HEAD))

    def tearDown(self):
        for _, p in self.spawned:
            if p.poll() is None:
                p.kill()
            p.wait()
            for f in (p.stdin, p.stdout):
                try:
                    f.close()
                except (OSError, ValueError):
                    pass
        self.tmp.cleanup()

    def pass_(self, advance=0.0, wait=5.0):
        """Send one fast pass and reap it (waiting real time for the fake worker), the fake clock + advance."""
        self.mgr.launch(self.now, 'fast', 'something held or working')
        self.assertIsNotNone(self.mgr.child['worker'])
        deadline = time.time() + wait
        self.now += advance
        while self.mgr.child and time.time() < deadline:
            self.mgr.reap(self.now)
            time.sleep(0.01)
        return self.mgr.last_result

    def test_on_for_paper_off_for_live_by_default(self):
        self.assertTrue(self.mgr.worker_wanted())
        live = tm.TraderManager(self.files, 'live', repo=self.tmp.name, data=self.data, clock=lambda: self.now)
        self.assertFalse(live.worker_wanted())
        live.config['fast_worker'] = True
        self.assertTrue(live.worker_wanted())

    def test_one_worker_serves_many_passes(self):
        for _ in range(3):
            r = self.pass_()
            self.assertEqual((r['kind'], r['result'], r['summary']), ('fast', 'ok', 'fast: ok'))
            self.now += 30
        self.assertEqual(len(self.spawned), 1)
        argv = self.spawned[0][0]
        self.assertEqual(argv[1:], ['fast-worker', '--mode', 'paper'])
        self.assertTrue(argv[0].endswith('automate/osa_trader.sh'))
        h = sipm.read_history(self.files.history)
        self.assertEqual([x['result'] for x in h], ['ok'] * 3)
        self.assertEqual(len({x['worker'] for x in h}), 1)
        self.mgr.write_state(self.now)
        self.assertEqual(sipm.read_json(self.files.state)['fast_worker']['passes'], 3)

    def test_summary_like_a_process(self):
        self.plan = [{'out': '2026-10-29 10:00:00 INFO [x] a log line\nfast: 2 held, exits checked\n'}]
        self.assertEqual(self.pass_()['summary'], 'fast: 2 held, exits checked')

    def test_a_failed_pass_restarts_the_worker(self):
        self.plan = [{'rc': 1, 'out': 'BROKER ERROR: boom'}]
        r = self.pass_()
        self.assertEqual((r['result'], r['rc'], r['summary']), ('exit 1', 1, 'BROKER ERROR: boom'))
        self.assertIsNone(self.mgr.worker)
        self.plan = []                                     # the new worker's plan
        self.now += 30
        self.assertEqual(self.pass_()['result'], 'ok')
        self.assertEqual(len(self.spawned), 2)

    def test_overrun_kills_the_worker_and_the_next_pass_starts_a_new_one(self):
        self.plan = [{'sleep': 60}]
        self.mgr._signal = lambda proc, sig: os.killpg(proc.pid, sig)
        self.mgr.launch(self.now, 'fast', 'something held or working')
        first = self.mgr.child['worker'].proc
        self.now += 121
        self.mgr.reap(self.now)                          # over the limit: SIGTERM, still the child
        self.assertIsNotNone(self.mgr.child)
        deadline = time.time() + 10
        while self.mgr.child and time.time() < deadline:
            self.mgr.reap(self.now)
            time.sleep(0.02)
        r = self.mgr.last_result
        self.assertEqual(r['result'], 'timeout')
        self.assertIsNotNone(first.poll())
        self.assertIsNone(self.mgr.worker)
        self.plan = []
        self.now += 30
        self.assertEqual(self.pass_()['result'], 'ok')
        self.assertEqual(len(self.spawned), 2)

    def test_a_worker_that_dies_is_recorded_and_replaced(self):
        self.pass_()
        w = self.mgr.worker
        w.proc.kill()
        w.proc.wait()
        self.now += 30
        self.assertEqual(self.pass_()['result'], 'ok')     # found dead before the pass: a new one
        self.assertEqual(len(self.spawned), 2)
        self.mgr.launch(self.now, 'fast', 'x')
        self.mgr.worker.proc.kill()
        self.mgr.worker.proc.wait()
        self.mgr.child['worker'].buf = b''
        deadline = time.time() + 5
        while self.mgr.child and time.time() < deadline:
            self.mgr.reap(self.now)
            time.sleep(0.01)
        self.assertTrue(self.mgr.last_result['result'].startswith('exit'))
        self.assertIsNone(self.mgr.worker)

    def test_restarted_each_new_day_and_on_a_code_update(self):
        self.pass_()
        self.now += 86400                                  # Friday
        self.pass_()
        self.assertEqual(len(self.spawned), 2)
        self.head[0] = 'b' * 40                            # git pull
        self.now += 30
        self.pass_()
        self.assertEqual(len(self.spawned), 3)
        self.now += 30
        self.pass_()
        self.assertEqual(len(self.spawned), 3)
        old = [p for _, p in self.spawned[:2]]
        deadline = time.time() + 5
        while any(p.poll() is None for p in old) and time.time() < deadline:
            time.sleep(0.02)
        self.assertTrue(all(p.poll() is not None for p in old))     # the replaced workers ended

    def test_stopped_while_paused_and_when_the_manager_stops(self):
        self.pass_()
        w = self.mgr.worker.proc
        self.mgr.paused = True
        self.mgr.tick(self.now)
        self.assertIsNone(self.mgr.worker)
        self.assertIsNotNone(w.wait(timeout=5))
        self.mgr.paused = False
        self.now += 30
        self.pass_()
        w2 = self.mgr.worker.proc
        self.mgr.stop_requested = True
        self.mgr.tick(self.now)
        self.assertIsNone(self.mgr.worker)
        self.assertIsNotNone(w2.wait(timeout=5))

    def test_off_means_processes(self):
        self.mgr.config['fast_worker'] = False
        started = []
        self.mgr.launcher = lambda argv, out: started.append(argv) or subprocess.Popen(['true'])
        self.mgr.launch(self.now, 'fast', 'x')
        self.assertEqual(started[0][1:], ['fast', '--mode', 'paper'])
        self.assertIsNone(self.mgr.child['worker'])
        self.mgr.child['proc'].wait()

    def test_cycles_and_flattens_stay_processes(self):
        started = []
        self.mgr.launcher = lambda argv, out: started.append(argv) or subprocess.Popen(['true'])
        for kind in ('cycle', 'flatten'):
            self.mgr.launch(self.now, kind, 'x')
            self.assertIsNone(self.mgr.child['worker'])
            self.mgr.child['proc'].wait()
            self.mgr.child = None
        self.assertEqual([a[1] for a in started], ['cycle', 'flatten'])


REPO_HEAD = tm.repo_head


class ServeTests(unittest.TestCase):
    """fast_worker.serve: one CLI fast pass per request line, the reply on its own fd, clients kept."""

    def test_protocol(self):
        calls = []

        def fake_main(argv, client_cache=None):
            calls.append((list(argv), id(client_cache)))
            client_cache.setdefault('client', object())
            if len(calls) == 2:
                raise RuntimeError('broken')
            print('2026-10-29 10:00:00 INFO a log line')
            print('fast: 1 held')
            return 0 if len(calls) != 3 else 1
        r, w = os.pipe()
        stdin = io.StringIO('{"id": 1}\n{"id": 2}\n\n{"id": 3}\n')
        err = io.StringIO()
        old = sys.stderr
        sys.stderr = err
        try:
            fast_worker.serve(['--mode', 'paper'], stdin=stdin, reply_fd=w, main=fake_main)
        finally:
            sys.stderr = old
        os.close(w)
        with os.fdopen(r) as f:
            replies = [json.loads(x) for x in f.read().splitlines()]
        self.assertEqual([x['id'] for x in replies], [1, 2, 3])
        self.assertEqual([x['rc'] for x in replies], [0, 1, 1])
        self.assertIn('fast: 1 held', replies[0]['out'])
        self.assertIn('RuntimeError: broken', replies[1]['out'])
        self.assertEqual({a[0][0] for a in calls}, {'fast'})
        self.assertEqual(calls[0][0], ['fast', '--mode', 'paper'])
        self.assertEqual(len({c[1] for c in calls}), 1)           # the same client cache every pass
        self.assertIn('fast: 1 held', err.getvalue())               # what it printed also goes to the log


class EndToEndTests(unittest.TestCase):
    """The real entry point (osa_sip_trader.py fast-worker), dry run mode, empty ledger: two passes, one process."""

    def test_real_worker_dry_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = {k: v for k, v in os.environ.items() if not k.startswith(('WEBULL', 'OSA_CORE'))}
            env.update(OSA_NODE_GATED='1', OSA_DATA=tmp, HOME=tmp)
            p = subprocess.Popen([sys.executable, os.path.join(os.path.dirname(HERE), 'osa_sip_trader.py'),
                                  'fast-worker', '--mode', 'dry_run', '--data-dir', tmp],
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env)
            try:
                replies = []
                for i in (1, 2):
                    p.stdin.write((json.dumps({'id': i}) + '\n').encode())
                    p.stdin.flush()
                    replies.append(json.loads(p.stdout.readline()))
                p.stdin.close()
                self.assertEqual(p.wait(timeout=30), 0)
            finally:
                if p.poll() is None:
                    p.kill()
                p.stdout.close()
            self.assertEqual([r['id'] for r in replies], [1, 2])
            self.assertEqual([r['rc'] for r in replies], [0, 0])
            self.assertIn('nothing held or working', replies[1]['out'])


class RepoHeadTests(unittest.TestCase):
    def test_matches_git(self):
        repo = os.path.dirname(os.path.dirname(os.path.dirname(HERE)))
        try:
            want = subprocess.run(['git', '-C', repo, 'rev-parse', 'HEAD'], capture_output=True, text=True,
                                  timeout=10).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            self.skipTest('no git')
        if not want:
            self.skipTest('not a git checkout')
        self.assertEqual(REPO_HEAD(repo), want)
        self.assertEqual(REPO_HEAD('/nonexistent'), '')


if __name__ == '__main__':
    unittest.main()
