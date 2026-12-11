# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Offline parity tests of osa_prod's C++ process managers ($OSA_PROD_REPO/cpp/bin/osa_*_manager, default
~/git/osa_prod; osa_public runs only the Python managers) against the Python ones: python3 -m unittest
tests.test_manager_cpp (run from python/osa_sip). Skipped when osa_prod is not built.

  - the clock replay: the Python and C++ managers on the same fake clock and fake children (osa_sip/manager_replay.py),
    every tick's decision and every child start / signal equal (windows of the full scenarios, to keep it quick)
  - plan-only: gone from osa_prod (3088ad3, 11/20): every C++ manager refuses it (exit 64) and writes nothing
  - the real daemons in temporary folders with fake children: fork / exec, the run's process group, progress and
    history, the supervisor (crash restart, hang kill), ensure, stop; the trader manager's fast-worker pipe
  - hot_reload.proc_kind for the C++ binaries
Nothing here touches ~/osa_data or a real manager: every folder is temporary, every child a fake script.
"""

import datetime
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
# no test here sends a real alert: the Python and C++ managers' mail / text / push senders are stubbed
os.environ['OSA_ALERT_MAIL_CMD'] = os.environ['OSA_ALERT_PUSH_CMD'] = '/bin/true'
time.tzset()

from osa_sip import manager as m  # noqa: E402
from osa_sip import manager_replay as rp  # noqa: E402

REPO = rp.REPO
ALL_BUILT = all(rp.built(k) for k in ('sip', 'trader', 'regression', 'news'))
SKIP = unittest.skipUnless(ALL_BUILT, f'osa_prod not built ({rp.BIN}/osa_*_manager)')

for _name in ('FINVIZ_AUTH_TOKEN', 'WEBULL_PAPER_APP_KEY', 'WEBULL_PAPER_APP_SECRET', 'OSA_UPLOAD_KEY'):
    os.environ.pop(_name, None)


def windowed(sc, windows):
    """A scenario with only the ticks inside the windows ((day, 'HH:MM', 'HH:MM'), ...)."""
    keep = []
    for t in sc['ticks']:
        for day, a, b in windows:
            if rp._at(day, a) <= t <= rp._at(day, b):
                keep.append(t)
                break
    return dict(sc, ticks=keep)


def by_name(scenarios, name):
    return next(s for s in scenarios if s['name'] == name)


@SKIP
class ReplayTests(unittest.TestCase):
    """The Python manager and the C++ one decide the same at every tick."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    # The SIP scenarios include the fast gainers side job, the gainer-wake runs and the gainer-cut run-time scaling
    # (sip-fast-gainers-r2, ported to cpp/osa_managers/sip_manager.cpp on managers-cpp-prod 11/07); every child's
    # command line is compared too (manager_replay._norm_events).
    def check(self, sc):
        r = rp.run_scenario(sc, self.tmp.name)
        self.assertTrue(r['equal'], rp.summary([r]))
        self.assertGreater(r['ticks'], 0)
        return r

    def test_sip_day_anchors_and_cadence(self):
        fri = datetime.date(2026, 10, 23)
        sc = windowed(by_name(rp.sip_scenarios(), 'sip_normal_day'),
                      [(fri, '03:55', '05:00'), (fri, '09:00', '10:05'), (fri, '15:30', '16:35'), (fri, '19:50', '20:10')])
        r = self.check(sc)
        starts = {datetime.datetime.fromtimestamp(t).strftime('%H:%M:%S'): tag for t, tag in r['starts_py']}
        self.assertIn('09:30:00', starts)                 # the open run starts at exactly 9:30:00(.137)
        self.assertIn('16:00:00', starts)

    def test_sip_preopen_run_with_tight_estimates(self):
        """11/11: with the pre band estimates full 98 s, fast 373 s, slim 113 s and a 2 s tick, s_pre (09:27:52) was
        reached a tick late, nothing fit by 09:29:30 and there was no pre-open run. Now s_pre is one tick earlier: the
        pre-open full run starts before 09:30 (and is done by 09:29:30) in Python and in C++."""
        r = self.check(by_name(rp.sip_scenarios(), 'sip_preopen_tight'))
        day = datetime.date(2026, 11, 11)
        for side in ('starts_py', 'starts_cpp'):
            runs = [(t, tag) for t, tag in r[side] if tag.startswith('sip_run')]
            pre = [(t, tag) for t, tag in runs if rp._at(day, '09:16:00') < t < rp._at(day, '09:30:00')]
            self.assertEqual(len(pre), 1, (side, runs))
            t, tag = pre[0]
            self.assertEqual(tag, 'sip_run:full', side)
            self.assertLessEqual(t + 98, rp._at(day, '09:29:30'), side)
            self.assertGreaterEqual(t, rp._at(day, '09:27:40'), side)   # timed to D, not early
            self.assertIn(round(rp._at(day, '09:30:00') + 0.137, 3), [x for x, _ in runs], side)

    def test_sip_hung_failed_busy_manual_pause(self):
        r = self.check(by_name(rp.sip_scenarios(), 'sip_hung_and_failed'))
        self.assertEqual(r['signals_py'], 2)              # the 45 min limit and the open's preempt

    def test_sip_crash_restarts(self):
        self.check(by_name(rp.sip_scenarios(), 'sip_crash_restarts'))

    def test_sip_fast_gainers_day(self):
        fri = datetime.date(2026, 10, 23)
        sc = windowed(by_name(rp.sip_scenarios(), 'sip_fast_gainers_day'),
                      [(fri, '03:55', '05:20'), (fri, '07:30', '08:25'), (fri, '09:00', '09:35'), (fri, '11:00', '12:40'),
                       (fri, '13:25', '14:40'), (fri, '16:25', '17:30')])
        r = self.check(sc)
        self.assertGreater(r['fast_passes'], 10)
        self.assertGreater(r['wake_runs'], 3)            # gainer-wake runs started
        self.assertGreater(r['wake_held'], 0)            # ... and wakes held by the slot rule / the cap / the gap
        self.assertGreaterEqual(r['signals_py'], 1)      # the hung pass stopped at its 120 s limit

    def test_sip_fast_gainers_cut_rollback_and_off(self):
        fri = datetime.date(2026, 10, 23)
        r = self.check(windowed(by_name(rp.sip_scenarios(), 'sip_fast_gainers_cut_rollback'),
                                [(fri, '08:30', '09:35'), (fri, '15:20', '16:10')]))
        self.assertGreater(r['wake_runs'], 0)
        r = self.check(by_name(rp.sip_scenarios(), 'sip_fast_gainers_off'))
        self.assertEqual((r['fast_passes'], r['wake_runs']), (0, 0))

    def test_gainer_cut_estimate(self):
        """manager.gainer_cut / Estimator scaling, the values the C++ port copies (sip_manager.cpp gainer_cut)."""
        cfg = dict(m.DEFAULT_CONFIG)
        self.assertEqual(m.gainer_cut(cfg, 'full'), 40)
        self.assertEqual(m.gainer_cut(cfg, 'slim'), 5)
        self.assertEqual(m.gainer_cut(cfg, 'full', legacy=True), 20)
        self.assertEqual(m.gainer_cut(dict(cfg, extra_args=['--daytrade-gainers', '20']), 'slim'), 20)

    def test_sip_holiday_dst_night_list_params(self):
        for name in ('sip_holiday', 'sip_night_list', 'sip_model_params'):
            self.check(by_name(rp.sip_scenarios(), name))
        dst = datetime.date(2026, 11, 1)
        self.check(windowed(by_name(rp.sip_scenarios(), 'sip_dst_sunday'),
                            [(dst, '00:30', '04:30'), (dst, '09:00', '10:00')]))

    def test_trader_day(self):
        wed = datetime.date(2026, 11, 4)
        sc = by_name(rp.trader_scenarios(), 'trader_paper_day')
        sc = dict(sc, events=list(sc['events']) + [
            {'at': rp._at(wed, '12:31:10'), 'type': 'write', 'path': 'trading/trade_settings_paper.json',
             'json': {'news_overnight': False}}])
        r = self.check(windowed(sc, [(wed, '03:55', '04:20'), (wed, '09:25', '11:10'), (wed, '12:25', '13:05'),
                                     (wed, '15:45', '16:05'), (wed, '19:45', '20:00')]))
        reasons = [tag for _, tag in r['starts_py']]
        self.assertIn('trader:fast', reasons)
        self.assertIn('trader:flatten', reasons)

    def test_trader_hung_restarts_night_holiday(self):
        for name in ('trader_hung_and_restarts', 'trader_holiday_eve'):
            self.check(by_name(rp.trader_scenarios(), name))
        sun, mon = datetime.date(2026, 11, 1), datetime.date(2026, 11, 2)
        self.check(windowed(by_name(rp.trader_scenarios(), 'trader_night_dst'),
                            [(sun, '19:40', '23:00'), (mon, '03:50', '04:20')]))

    def test_regression(self):
        wed = datetime.date(2026, 11, 4)
        thu = wed + datetime.timedelta(days=1)
        sc = by_name(rp.regression_scenarios(), 'regression_day_and_night')
        self.check(windowed(sc, [(wed, '04:00', '14:00'), (wed, '16:30', '19:00'), (thu, '02:20', '03:00')]))
        for name in ('regression_backup_standby', 'regression_backup_failover'):
            self.check(by_name(rp.regression_scenarios(), name))

    def test_trader_holiday_and_normal_day(self):
        """3522265 in C++: no cycles, fast passes or flattens on a market holiday (the SIP manager's holidays); the
        normal day after runs as usual; an unreadable holiday list leaves the weekdays to decide."""
        thanks = datetime.date(2026, 11, 26)
        r = self.check(by_name(rp.trader_scenarios(), 'trader_holiday_and_normal_day'))
        on_day = [(t, tag) for t, tag in r['starts_py'] if datetime.datetime.fromtimestamp(t).date() == thanks]
        self.assertEqual(on_day, [])
        tags = {tag for _, tag in r['starts_py']}
        self.assertTrue({'trader:cycle', 'trader:fast', 'trader:flatten'} <= tags, tags)
        r = self.check(by_name(rp.trader_scenarios(), 'trader_holiday_list_unreadable'))
        self.assertIn('trader:cycle', [tag for _, tag in r['starts_py']])

    def test_sip_early_close_days(self):
        """Early closes (market_calendar.py): on 2026-11-27 and 2026-12-24 the close anchor run starts at 13:00:00
        and the after-hours close one at 17:00:00 (not 16:00 / 20:00), the same in Python and C++."""
        for name, day in (('sip_early_close_thanksgiving_friday', datetime.date(2026, 11, 27)),
                          ('sip_early_close_christmas_eve', datetime.date(2026, 12, 24))):
            r = self.check(by_name(rp.sip_scenarios(), name))
            # the SIP runs only: the daily jobs (sip_spike_fit 20:20, core_scoreboard, bounce_list, the screener AI
            # tick every 5 min) start after the close on purpose, the same in Python and C++ (r['equal'])
            starts = {datetime.datetime.fromtimestamp(t).strftime('%H:%M:%S') for t, tag in r['starts_py']
                      if tag.startswith('sip_run')}
            self.assertIn('13:00:00', starts, (name, sorted(starts)))
            self.assertIn('17:00:00', starts, (name, sorted(starts)))
            late = [x for x in starts if x > '17:00:30']
            self.assertEqual(late, [], name)

    def test_trader_early_close_days(self):
        """Early closes in the trader manager: flattens at 12:55 and 16:50, no 15:55 / 19:50 flatten, no cycle after
        16:45:02, no fast pass from 16:50; the same in Python and C++."""
        for name in ('trader_early_close_thanksgiving_friday', 'trader_early_close_christmas_eve'):
            r = self.check(by_name(rp.trader_scenarios(), name))
            hm = [(datetime.datetime.fromtimestamp(t).strftime('%H:%M:%S'), tag) for t, tag in r['starts_py']]
            flats = sorted(x[:5] for x, tag in hm if tag == 'trader:flatten')
            self.assertEqual(flats, ['12:55', '16:50'], (name, hm))
            self.assertEqual([x for x, tag in hm if tag == 'trader:cycle' and x > '16:45:30'], [], name)
            self.assertEqual([x for x, tag in hm if tag == 'trader:fast' and x >= '16:50:00'], [], name)
            self.assertIn('trader:fast', [tag for _, tag in hm])

    def test_regression_gate_on_backup(self):
        """4855240 in C++: the backup (placement primary, no failover marker) fits while the node gate allows; the
        gate is asked once per decision on both sides (every call is a replay event); the primary refused."""
        wed = datetime.date(2026, 11, 4)
        r = self.check(by_name(rp.regression_scenarios(), 'regression_backup_gate_standby'))
        fits = [t for t, tag in r['starts_py'] if tag == 'fit']
        self.assertTrue(fits)
        self.assertTrue(all(rp._at(wed, '09:30') <= t < rp._at(wed, '10:15') for t in fits), fits)
        r = self.check(by_name(rp.regression_scenarios(), 'regression_primary_gate_refused'))
        fits = [t for t, tag in r['starts_py'] if tag == 'fit']
        self.assertTrue(fits)
        self.assertFalse([t for t in fits if rp._at(wed, '09:20') <= t < rp._at(wed, '09:50')], fits)

    def test_news_schedule(self):
        r = rp.news_grid(self.tmp.name, days=[datetime.date(2026, 11, d) for d in (1, 2, 26)])
        self.assertTrue(r['equal'], rp.summary([r]))


# ----------------------------------------------------------------------------------------------------------------
@SKIP
class PlanOnlyTests(unittest.TestCase):
    """The plan-only follower (a C++ manager beside a live Python manager, logging the retro decision of each Python
    start) is gone from osa_prod: its 11/20 cleanup (3088ad3, 'the managers' plan-only shadow mode ... and
    plan_follow removed') took it out with the old Python managers it shadowed. What is left to check: every C++
    manager refuses plan-only as a usage error (exit 64) and writes nothing, not beside a Python manager's folder
    either. The decisions themselves are compared tick by tick in ReplayTests."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.py = os.path.join(self.tmp.name, 'py')
        self.plan = os.path.join(self.tmp.name, 'plan')
        os.makedirs(self.py)
        m.write_json(os.path.join(self.py, 'state.json'), {'pid': os.getpid(), 'updated': time.time()})
        self.env = dict(os.environ, OSA_DATA=os.path.join(self.tmp.name, 'data'), OSAvar=os.path.join(self.tmp.name, 'var'),
                        OSAlogs=os.path.join(self.tmp.name, 'logs'), TZ='America/New_York',
                        OSA_ALERT_MAIL_CMD='/bin/true', OSA_ALERT_PUSH_CMD='/bin/true')

    def tearDown(self):
        self.tmp.cleanup()

    def refused(self, args, plan_dir):
        before = sorted(os.listdir(self.py))
        res = subprocess.run(args + ['plan-only', '--py-dir', self.py, '--plan-dir', plan_dir, '--tick', '0.1', 'once'],
                             env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True,
                             timeout=60)
        self.assertEqual(res.returncode, 64, res.stdout + res.stderr)
        self.assertEqual(sorted(os.listdir(self.py)), before)
        self.assertFalse(os.path.exists(self.plan), 'plan-only wrote a plan folder')
        for name in ('data', 'var'):
            self.assertFalse(os.path.exists(os.path.join(self.tmp.name, name)), f'plan-only wrote {name}/')

    def test_plan_only_is_refused_by_every_manager(self):
        for args in ([rp.binary('sip')], [rp.binary('trader'), '--mode', 'paper'],
                     [rp.binary('regression'), '--model', 'sip'], [rp.binary('news')]):
            with self.subTest(manager=os.path.basename(args[0])):
                self.refused(args, self.plan)

    def test_plan_dir_must_not_be_the_python_folder(self):
        self.refused([rp.binary('sip')], self.py)


# ----------------------------------------------------------------------------------------------------------------
FAKE_RUN = textwrap.dedent('''\
    #!/bin/bash
    # A stand-in for run_osa_sip_model.sh: a grandchild in its process group, progress, a sleep, exit $FAKE_RC
    echo "args: $*"
    echo "token: ${FINVIZ_AUTH_TOKEN:-none}" > "$FAKE_DIR/out.txt"
    sleep 300 &
    gc=$!
    echo $gc >> "$FAKE_DIR/grandchildren"
    secs=$(cat "$FAKE_DIR/sleep" 2>/dev/null || echo 0.3)
    printf '{"stage": "analyze", "done": 1, "total": 2, "time": %s}' "$(date +%s)" > "$OSA_SIP_PROGRESS_FILE"
    sleep $secs
    printf '{"stage": "upload", "time": %s}' "$(date +%s)" > "$OSA_SIP_PROGRESS_FILE"
    kill $gc 2>/dev/null
    exit ${FAKE_RC:-0}
''')

FAKE_TRADER = textwrap.dedent('''\
    #!/bin/bash
    # A stand-in for osa_trader.sh: the persistent fast worker (JSON lines on stdin / stdout) and the commands
    if [ "$1" == "fast-worker" ]; then
        echo $$ >> "$FAKE_DIR/workers"
        while read -r line; do
            id=$(echo "$line" | tr -dc '0-9')
            echo "{\\"id\\": $id, \\"rc\\": 0, \\"out\\": \\"fast pass $id\\"}"
        done
        exit 0
    fi
    echo "$* gated=${OSA_NODE_GATED}" >> "$FAKE_DIR/calls"
    echo "2026-11-04 10:00:00 INFO a log line"
    echo "summary of $1"
    exit 0
''')


def wait_for(pred, timeout=60, step=0.1):
    deadline = time.time() + timeout
    while time.time() < deadline:
        v = pred()
        if v:
            return v
        time.sleep(step)
    return None


def alive(pid):
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    try:                                # a zombie is gone for us
        with open(f'/proc/{pid}/stat') as f:
            return f.read().split(')')[-1].split()[0] != 'Z'
    except OSError:
        return False


def file_pid(path):
    try:
        with open(path) as f:
            return int(f.read().strip() or 0)
    except (OSError, ValueError):
        return 0


@SKIP
class DaemonTests(unittest.TestCase):
    """The C++ managers for real, in temporary folders, with fake children."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        r = self.tmp.name
        self.repo = os.path.join(r, 'repo')
        os.makedirs(os.path.join(self.repo, 'automate'))
        self.fake = os.path.join(r, 'fake')
        os.makedirs(self.fake)
        # a clean environment (earlier tests in the same process may have left OSA_* variables behind)
        base = {k: os.environ[k] for k in ('PATH', 'HOME', 'LANG', 'USER', 'LOGNAME') if k in os.environ}
        self.env = dict(base, OSA_DATA=os.path.join(r, 'data'), OSAdata=os.path.join(r, 'data'),
                        OSAvar=os.path.join(r, 'data', 'var'), OSAlogs=os.path.join(r, 'logs'),
                        OSAetc=os.path.join(r, 'data', 'etc'), OSA_PUBLIC_REPO=self.repo, OSA_REPO=self.repo,
                        FAKE_DIR=self.fake, TZ='America/New_York',
                        # the C++ managers' trouble alerts (crash / hang restarts): never the real mail / push senders
                        OSA_ALERT_MAIL_CMD='/bin/true', OSA_ALERT_PUSH_CMD='/bin/true')
        for k in ('OSA_CORE', 'OSA_CORE_MAIN_DATA', 'OSA_SIP_MANAGER_DIR', 'OSA_TRADER_MANAGER_DIR'):
            self.env.pop(k, None)
        self.dirs = []

    def tearDown(self):
        for args in self.dirs:
            subprocess.run(args + ['stop', '--wait', '0'], env=self.env, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=120)
        for pid in self.grandchildren():
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
        self.tmp.cleanup()

    def grandchildren(self):
        try:
            with open(os.path.join(self.fake, 'grandchildren')) as f:
                return [int(x) for x in f.read().split()]
        except OSError:
            return []

    def run_cmd(self, args, *more, check=True):
        res = subprocess.run(args + list(more), env=self.env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             universal_newlines=True, timeout=180)
        if check:
            self.assertEqual(res.returncode, 0, res.stdout)
        return res

    def test_sip_manager_daemon(self):
        d = os.path.join(self.tmp.name, 'mgr')
        os.makedirs(d)
        script = os.path.join(self.tmp.name, 'fake_run.sh')
        with open(script, 'w') as f:
            f.write(FAKE_RUN)
        os.chmod(script, 0o755)
        auth = os.path.join(self.tmp.name, 'finviz_auth')
        with open(auth, 'w') as f:
            f.write("export FINVIZ_AUTH_TOKEN='secret-token'\n")
        self.env['FINVIZ_AUTH'] = auth
        with open(os.path.join(d, 'config.json'), 'w') as f:
            json.dump({'run_script': script, 'days': [], 'tick_sec': 0.2, 'min_gap_sec': 0, 'night_list_enabled': False,
                       'gate': '', 'hang_sec': 3, 'supervisor_grace_sec': 2, 'stop_grace_sec': 1}, f)
        files = m.Files(d)
        args = [rp.binary('sip'), '--dir', d]
        self.dirs.append(args)
        out = self.run_cmd(args, 'start').stdout
        self.assertIn('Started the SIP manager', out)
        mgr = wait_for(lambda: file_pid(files.lock))
        sup = file_pid(files.sup_lock)
        self.assertTrue(mgr and sup and mgr != sup)
        st = json.loads(self.run_cmd(args, 'status', '--json').stdout)
        self.assertTrue(st['manager_running'])
        # a requested run: fork / exec, the key loader sourced in the child, progress, history
        self.run_cmd(args, 'run', 'fast')
        hist = wait_for(lambda: m.read_history(files.history))
        self.assertEqual((hist[0]['result'], hist[0]['profile'], hist[0]['kind']), ('ok', 'fast', 'manual'))
        self.assertIn('analyze', hist[0]['stages'])
        with open(os.path.join(self.fake, 'out.txt')) as f:
            self.assertEqual(f.read().strip(), 'token: secret-token')
        with open(hist[0]['log']) as f:
            log = f.read()
        self.assertIn('--candidates 30', log)
        self.assertNotIn('secret-token', log)
        # stop-run stops the run's whole process group (its grandchild too)
        with open(os.path.join(self.fake, 'sleep'), 'w') as f:
            f.write('60')
        self.run_cmd(args, 'run', 'slim')
        self.assertTrue(wait_for(lambda: (m.read_json(files.state) or {}).get('run')))
        gc = wait_for(lambda: len(self.grandchildren()) >= 2 and self.grandchildren()[-1])
        self.assertTrue(alive(gc))
        self.run_cmd(args, 'stop-run')
        hist = wait_for(lambda: len(m.read_history(files.history)) >= 2 and m.read_history(files.history))
        self.assertEqual(hist[-1]['result'], 'stopped')
        self.assertTrue(wait_for(lambda: not alive(gc), 10), 'the grandchild survived stop-run')
        os.unlink(os.path.join(self.fake, 'sleep'))
        # a crash: the supervisor starts a new manager within seconds
        os.kill(mgr, signal.SIGKILL)
        mgr2 = wait_for(lambda: file_pid(files.lock) not in (0, mgr) and m.manager_pid(files) and file_pid(files.lock))
        self.assertTrue(mgr2, 'no restart after a crash')
        # a hang (no heartbeat for hang_sec): the supervisor kills it and starts another
        os.kill(mgr2, signal.SIGSTOP)
        mgr3 = wait_for(lambda: file_pid(files.lock) not in (0, mgr2) and m.manager_pid(files) and file_pid(files.lock), 40)
        self.assertTrue(mgr3, 'the hung manager was not replaced')
        self.assertEqual(file_pid(files.sup_lock), sup)
        # ensure on a healthy manager changes nothing
        wait_for(lambda: (m.heartbeat_age(files) or 99) < 1)
        self.run_cmd(args, 'ensure')
        self.assertEqual((file_pid(files.lock), file_pid(files.sup_lock)), (mgr3, sup))
        # ensure with no supervisor and no manager starts both
        out = self.run_cmd(args, 'stop', '--wait', '0').stdout
        self.assertIn('Stopped the SIP manager', out)
        self.assertFalse(m.manager_pid(files) or m.supervisor_pid(files))
        self.assertTrue(os.path.exists(files.stopped))
        self.run_cmd(args, 'ensure')
        self.assertTrue(wait_for(lambda: m.manager_pid(files) and m.supervisor_pid(files)))

    def test_trader_manager_daemon_fast_worker(self):
        # osa_prod's trader manager keeps the fast worker pipe only for the Python trader's wrapper
        # (automate/osa_sip_trader.sh): with the C++ trader (automate/osa_trader.sh) each fast pass is its own run
        # (osa_prod a2f2568, trader_manager.cpp worker_wanted). The pipe is checked here on osa_sip_trader.sh, the
        # C++ trader's runs in test_trader_manager_cpp_trader_fast_runs.
        d = os.path.join(self.tmp.name, 'tmgr')
        os.makedirs(d)
        wrapper = os.path.join(self.repo, 'automate', 'osa_sip_trader.sh')
        with open(wrapper, 'w') as f:
            f.write(FAKE_TRADER)
        os.chmod(wrapper, 0o755)
        with open(os.path.join(d, 'config.json'), 'w') as f:
            json.dump({'gate': '', 'fast_worker': True, 'day_start': '23:58', 'last_cycle': '23:59', 'fast_end': '23:59',
                       'flatten_times': [], 'night_cycles': False, 'child_gap_sec': 0.2}, f)
        files = m.Files(d)
        args = [rp.binary('trader'), '--mode', 'paper', '--dir', d]
        self.dirs.append(args)
        self.assertIn('Started the trader manager (paper)', self.run_cmd(args, 'start').stdout)
        self.assertTrue(wait_for(lambda: m.manager_pid(files)))
        self.run_cmd(args, 'run', 'fast')
        h = wait_for(lambda: m.read_history(files.history))
        self.assertEqual((h[0]['kind'], h[0]['result'], h[0]['summary']), ('fast', 'ok', 'fast pass 1'))
        worker = h[0]['worker']
        self.run_cmd(args, 'run', 'fast')
        h = wait_for(lambda: len(m.read_history(files.history)) >= 2 and m.read_history(files.history))
        self.assertEqual((h[1]['summary'], h[1]['worker']), ('fast pass 2', worker))   # the same worker, its pipe
        self.run_cmd(args, 'run', 'cycle')
        h = wait_for(lambda: len(m.read_history(files.history)) >= 3 and m.read_history(files.history))
        self.assertEqual((h[2]['kind'], h[2]['result'], h[2]['summary']), ('cycle', 'ok', 'summary of cycle'))
        with open(os.path.join(self.fake, 'calls')) as f:
            self.assertIn('cycle --mode paper gated=1', f.read())
        st = m.read_json(files.state)
        self.assertEqual(st['fast_worker']['pid'], worker)
        self.assertIn('Stopped the trader manager (paper)', self.run_cmd(args, 'stop', '--wait', '30').stdout)
        self.assertTrue(wait_for(lambda: not alive(worker), 20), 'the fast worker outlived the manager')

    def test_trader_manager_cpp_trader_fast_runs(self):
        # osa_prod with its C++ trader (automate/osa_trader.sh): fast_worker on starts no worker; each fast pass is
        # one osa_trader.sh fast run (osa_prod a2f2568)
        d = os.path.join(self.tmp.name, 'tmgr')
        os.makedirs(d)
        wrapper = os.path.join(self.repo, 'automate', 'osa_trader.sh')
        with open(wrapper, 'w') as f:
            f.write(FAKE_TRADER)
        os.chmod(wrapper, 0o755)
        with open(os.path.join(d, 'config.json'), 'w') as f:
            json.dump({'gate': '', 'fast_worker': True, 'day_start': '23:58', 'last_cycle': '23:59', 'fast_end': '23:59',
                       'flatten_times': [], 'night_cycles': False, 'child_gap_sec': 0.2}, f)
        files = m.Files(d)
        args = [rp.binary('trader'), '--mode', 'paper', '--dir', d]
        self.dirs.append(args)
        self.assertIn('Started the trader manager (paper)', self.run_cmd(args, 'start').stdout)
        self.assertTrue(wait_for(lambda: m.manager_pid(files)))
        for n in (1, 2):
            self.run_cmd(args, 'run', 'fast')
            h = wait_for(lambda: len(m.read_history(files.history)) >= n and m.read_history(files.history))
            self.assertEqual((h[n - 1]['kind'], h[n - 1]['result'], h[n - 1]['summary']), ('fast', 'ok', 'summary of fast'))
            self.assertFalse(h[n - 1].get('worker'), h[n - 1])
        with open(os.path.join(self.fake, 'calls')) as f:
            self.assertEqual(f.read().count('fast --mode paper gated=1'), 2)
        self.assertFalse(os.path.exists(os.path.join(self.fake, 'workers')), 'a fast worker started')
        self.assertFalse((m.read_json(files.state) or {}).get('fast_worker'))
        self.assertIn('Stopped the trader manager (paper)', self.run_cmd(args, 'stop', '--wait', '30').stdout)

    def test_trader_manager_waits_out_a_gxrepl_shared_hold(self):
        # gxrepl holds manager.lock shared across a copy or a derived index rebuild (it is in the var sets'
        # writer_lock lists): a manager starting then waits for it, and never counts it as a bad exit / fallback
        import fcntl
        d = os.path.join(self.tmp.name, 'tmgr')
        os.makedirs(d)
        wrapper = os.path.join(self.repo, 'automate', 'osa_trader.sh')
        with open(wrapper, 'w') as f:
            f.write(FAKE_TRADER)
        os.chmod(wrapper, 0o755)
        with open(os.path.join(d, 'config.json'), 'w') as f:
            json.dump({'gate': '', 'fast_worker': False, 'day_start': '23:58', 'last_cycle': '23:59',
                       'fast_end': '23:59', 'flatten_times': [], 'night_cycles': False, 'child_gap_sec': 0.2}, f)
        files = m.Files(d)
        marker = os.path.join(self.tmp.name, 'data', 'var', 'osa_manager', 'tmgr.fallback')
        self.env.update(OSA_MANAGER_FALLBACK_FILE=marker, OSA_MANAGER_LOCK_WAIT='3')
        args = [rp.binary('trader'), '--mode', 'paper', '--dir', d]
        self.dirs.append(args)
        os.makedirs(os.path.dirname(files.lock), exist_ok=True)

        def hold(sec):
            fd = os.open(files.lock, os.O_RDWR | os.O_CREAT, 0o664)
            fcntl.flock(fd, fcntl.LOCK_SH)
            return fd, time.time() + sec

        # 1. a short hold (the usual rebuild): start waits it out and the manager starts
        import threading
        fd, _ = hold(2)
        t0 = time.time()
        threading.Timer(2, os.close, [fd]).start()
        res = self.run_cmd(args, 'start')
        self.assertIn('Started the trader manager (paper)', res.stdout)
        self.assertGreater(time.time() - t0, 1.5)
        self.assertTrue(wait_for(lambda: m.manager_pid(files)))
        self.assertIn('Stopped the trader manager (paper)', self.run_cmd(args, 'stop', '--wait', '30').stdout)
        self.assertTrue(wait_for(lambda: not m.manager_pid(files), 20))
        # 2. a hold longer than the wait: exit 75 (no fallback, no bad exit); the supervisor tries again and
        #    the manager starts once gxrepl lets go
        fd, _ = hold(20)
        res = self.run_cmd(args, 'start', check=False)
        self.assertEqual(res.returncode, 75, res.stdout)
        self.assertIn('held shared', res.stdout)
        time.sleep(4)
        os.close(fd)
        self.assertTrue(wait_for(lambda: m.manager_pid(files), 90), 'no manager after the hold ended')
        self.assertFalse(os.path.exists(marker), 'a shared hold wrote the fallback marker')
        exits = os.path.join(d, 'cpp_exits.jsonl')
        self.assertFalse(os.path.exists(exits) and open(exits).read().strip(), 'a shared hold counted as a bad exit')

    def test_backup_node_guard(self):
        # 11/12 incident: on the DRCM backup a manager starts only when the node gate says yes, or (the gate has no
        # answer) DRCM failed over AND the primary does not answer ssh; an explicit refusal never starts it. It stops
        # itself (with its supervisor, releasing manager.lock) once the gate has refused for a while. On the primary
        # the guard makes no call at all.
        d = os.path.join(self.tmp.name, 'tmgr')
        os.makedirs(d)
        wrapper = os.path.join(self.repo, 'automate', 'osa_trader.sh')
        with open(wrapper, 'w') as f:
            f.write(FAKE_TRADER)
        os.chmod(wrapper, 0o755)
        t = self.tmp.name
        answer, probe_answer, calls = (os.path.join(t, n) for n in ('gate_answer', 'probe_answer', 'gate_calls'))
        gate = os.path.join(t, 'fake_gate.sh')
        with open(gate, 'w') as f:
            f.write('#!/bin/bash\necho "${OSA_GATE_ASKER:-manager}" >> %s\na=$(cat %s)\n'
                    '[ "$a" = hang ] && exec sleep 30\nexit $a\n' % (calls, answer))
        os.chmod(gate, 0o755)
        failover = os.path.join(t, 'osa_oca_failover')

        def say(x, probe='255', failed_over=True):
            with open(answer, 'w') as f:
                f.write(x)
            with open(probe_answer, 'w') as f:
                f.write(probe)
            if failed_over:
                open(failover, 'w').close()
            elif os.path.exists(failover):
                os.unlink(failover)

        def guard_calls():
            try:
                return open(calls).read().split().count('backup_guard')
            except OSError:
                return 0
        with open(os.path.join(d, 'config.json'), 'w') as f:
            json.dump({'gate': gate, 'fast_worker': False, 'day_start': '23:58', 'last_cycle': '23:59',
                       'fast_end': '23:59', 'flatten_times': [], 'night_cycles': False, 'child_gap_sec': 0.2}, f)
        files = m.Files(d)
        marker = os.path.join(t, 'data', 'var', 'osa_manager', 'tmgr.fallback')
        self.env.update(OSA_NODE_ROLE='backup', OSA_BACKUP_GATE_TIMEOUT='2', OSA_BACKUP_GATE_CHECK_SEC='1',
                        OSA_BACKUP_REFUSED_STOP_SEC='4', OSA_MANAGER_FALLBACK_FILE=marker,
                        OSA_BACKUP_FAILOVER_FILE=failover, OSA_BACKUP_PROBE_TIMEOUT='2',
                        OSA_BACKUP_PRIMARY_PROBE='a=$(cat %s); [ "$a" = hang ] && exec sleep 30; exit $a' % probe_answer)
        args = [rp.binary('trader'), '--mode', 'paper', '--dir', d]
        self.dirs.append(args)

        def not_started(why):
            res = self.run_cmd(args, 'start')
            self.assertIn('not started: this node is the DRCM backup', res.stdout, why)
            self.assertFalse(m.manager_pid(files) or m.supervisor_pid(files), why)
            return res.stdout

        def started_then_stopped(why):
            res = self.run_cmd(args, 'start')
            self.assertIn('Started the trader manager (paper)', res.stdout, why)
            self.assertTrue(wait_for(lambda: m.manager_pid(files)), why)
            self.run_cmd(args, 'stop', '--wait', '30')
            self.assertTrue(wait_for(lambda: not m.manager_pid(files) and not m.supervisor_pid(files), 30), why)
        # 0. the role from the DRCM cluster info (a bash include, as the node gate reads it): this host as the backup
        info = os.path.join(t, 'cluster_info.sh')
        with open(info, 'w') as f:
            f.write('H=$(hostname -s)\nexport PRIMARY_FILESYSTEMS_HOST=otherhost\nexport BACKUP_FILESYSTEMS_HOST=$H\n')
        say('1')
        e = dict(self.env, DRTRADE_CLUSTER_INFO=info)
        e.pop('OSA_NODE_ROLE')
        res = subprocess.run(args + ['start'], env=e, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             universal_newlines=True, timeout=60)
        self.assertEqual(res.returncode, 0, res.stdout)
        self.assertIn('not started: this node is the DRCM backup', res.stdout)
        # 1. the start decision on the backup (gate x DRCM failover state x primary probe)
        say('1', probe='255', failed_over=True)
        not_started('an explicit refusal never starts, even with DRCM failed over and the primary silent')
        say('hang', failed_over=False)
        self.assertIn('DRCM has not failed over', not_started('no answer and no failover crontab'))
        say('hang', probe='0', failed_over=True)
        self.assertIn('the primary still answers ssh', not_started('no answer, failed over, the primary answers'))
        say('hang', probe='255', failed_over=True)
        started_then_stopped('no answer, failed over, the primary refuses ssh: start')
        say('hang', probe='hang', failed_over=True)
        started_then_stopped('no answer, failed over, the primary probe hangs (half dead): start')
        # 2. allowed: it starts; a gate with no answer while it runs is not counted
        say('0')
        self.assertIn('Started the trader manager (paper)', self.run_cmd(args, 'start').stdout)
        mgr = wait_for(lambda: m.manager_pid(files))
        self.assertTrue(mgr)
        say('hang')
        time.sleep(8)
        self.assertEqual(m.manager_pid(files), mgr, 'a gate with no answer stopped the manager')
        # 3. refused for OSA_BACKUP_REFUSED_STOP_SEC: the manager and its supervisor stop, the lock is free
        say('1')
        self.assertTrue(wait_for(lambda: not m.manager_pid(files) and not m.supervisor_pid(files), 40),
                        'the backup manager did not stop after the gate refused')
        self.assertFalse(os.path.exists(marker), 'the backup stop wrote a fallback marker')
        with open(os.path.join(t, 'logs', 'osa_sip_trader_manager_paper.log')) as f:
            self.assertIn('refused for', f.read())
        # 4. the primary (from the cluster info: the backup is another host): a strict no-op. A refusing gate, no
        #    failover file: the manager starts, runs, is never stopped, and the guard calls nothing (the manager's
        #    own gate calls are not the guard's).
        with open(info, 'w') as f:
            f.write('export PRIMARY_FILESYSTEMS_HOST=$(hostname -s)\nexport BACKUP_FILESYSTEMS_HOST=otherhost\n')
        self.env.pop('OSA_NODE_ROLE')
        self.env['DRTRADE_CLUSTER_INFO'] = info
        say('1', failed_over=False)
        before = guard_calls()
        logf = os.path.join(t, 'logs', 'osa_sip_trader_manager_paper.log')
        guard_on = open(logf).read().count('backup node guard on')
        self.assertIn('Started the trader manager (paper)', self.run_cmd(args, 'start').stdout)
        self.assertTrue(wait_for(lambda: m.manager_pid(files)))
        time.sleep(7)
        self.assertTrue(m.manager_pid(files), 'the guard stopped a manager on the primary')
        self.assertEqual(guard_calls(), before, 'the guard called the gate on the primary')
        self.assertEqual(open(logf).read().count('backup node guard on'), guard_on, 'the guard switched on on the primary')

    def test_regression_manager_status_json(self):
        d = os.path.join(self.tmp.name, 'rmgr')
        os.makedirs(d)
        cfg = os.path.join(self.tmp.name, 'reg.json')
        with open(cfg, 'w') as f:
            json.dump({'gate': '', 'primary_host': 'not-this-host', 'check_sec': 1}, f)
        args = [rp.binary('regression'), '--model', 'sip', '--dir', d, '--config', cfg]
        self.dirs.append(args)
        self.run_cmd(args, 'start')
        files = m.Files(d)
        st = wait_for(lambda: (m.read_json(files.state) or {}).get('reason') not in (None, 'starting')
                      and m.read_json(files.state))
        res = json.loads(self.run_cmd(args, 'status', '--json').stdout)
        for k in ('manager_running', 'active', 'now', 'host', 'last_fit', 'reason'):     # what a peer reads over ssh
            self.assertIn(k, res)
        self.assertFalse(res['active'])
        self.assertEqual(st['reason'], 'standby: the primary fits (placement primary)')

    def test_dev_core_and_news_refusals(self):
        res = self.run_cmd([rp.binary('sip'), '--core', 'personal', 'status'], check=False)
        self.assertEqual(res.returncode, 64)
        res = self.run_cmd([rp.binary('news'), '--core', 'personal', 'start'], check=False)   # runs for real since 11/09
        self.assertEqual(res.returncode, 64)


# ----------------------------------------------------------------------------------------------------------------
ORPHAN_CHILD = textwrap.dedent("""\
    #!/bin/bash
    # A long child for the orphan tests: its pid, a grandchild in its process group, and (FAKE_LOCK) a lock it holds
    # like osa_ingest / osa_news_db do: a second copy beside a live one exits 3
    if [ "$1" == "fast-worker" ]; then
        while read -r line; do echo '{"id": 1, "rc": 0, "out": "x"}'; done
        exit 0
    fi
    if [ -n "$FAKE_LOCK" ]; then
        exec 9> "$FAKE_LOCK.$(basename "$0")"
        flock -n 9 || { echo "$(basename "$0") $$ locked" >> "$FAKE_DIR/locked"; exit 3; }
    fi
    echo "$$ $(basename "$0")" >> "$FAKE_DIR/children"
    sleep 600 &
    echo $! >> "$FAKE_DIR/grandchildren"
    wait
""")


def proc_cmd(pid):
    try:
        with open(f'/proc/{pid}/cmdline', 'rb') as f:
            return f.read().replace(b'\0', b' ').decode(errors='replace')
    except OSError:
        return ''


@SKIP
class OrphanTests(unittest.TestCase):
    """A manager that crashes (SIGKILL: no clean up at all) leaves no child behind: the supervisor stops the dead
    manager's children (their process groups) before the new manager starts its own (11/08: the C++ news manager's
    osa_ingest / osa_news_db kept their locks and every restarted twin exited 3)."""

    setUp = DaemonTests.setUp
    grandchildren = DaemonTests.grandchildren
    run_cmd = DaemonTests.run_cmd

    def tearDown(self):
        for pid in self.children():
            try:
                os.killpg(pid, signal.SIGKILL)
            except OSError:
                pass
        DaemonTests.tearDown(self)

    def write_exe(self, path, text=ORPHAN_CHILD):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'w') as f:
            f.write(text)
        os.chmod(path, 0o755)
        return path

    def hot_worker(self):
        # osa_prod's news manager starts the C++ hot list worker (OSA_NEWS_HOT_BIN, default <OSA_REPO>/cpp/bin/
        # osa_news_hot worker; osa_prod b505836): osa_prod's build when there is one, else osa_public's
        # cpp_worker.py, which speaks the same protocol
        prod = os.path.join(rp.BIN, 'osa_news_hot')
        if os.access(prod, os.X_OK):
            return prod
        return self.write_exe(os.path.join(self.tmp.name, 'hot_worker.sh'), '#!/bin/bash\nexec python3 %s\n' % os.path.join(
            REPO, 'python', 'osa_news', 'osa_news', 'cpp_worker.py'))

    def children(self):
        try:
            with open(os.path.join(self.fake, 'children')) as f:
                return [int(line.split()[0]) for line in f if line.strip()]
        except OSError:
            return []

    def crash_and_check(self, files, n_children):
        first = wait_for(lambda: len(self.children()) >= n_children and self.children()[:n_children], 60)
        self.assertTrue(first, 'the children did not start')
        gcs = wait_for(lambda: len(self.grandchildren()) >= n_children and self.grandchildren()[:n_children], 20)
        for pid in first + gcs:
            self.assertTrue(alive(pid))
        reg = m.read_json(os.path.join(files.root, 'children.json')) or []
        self.assertTrue({r['pid'] for r in reg} & set(first), reg)
        mgr = file_pid(files.lock)
        os.kill(mgr, signal.SIGKILL)
        self.assertTrue(wait_for(lambda: not any(alive(p) for p in first + gcs), 60),
                        f"orphans left: {[p for p in first + gcs if alive(p)]}")
        mgr2 = wait_for(lambda: file_pid(files.lock) not in (0, mgr) and file_pid(files.lock), 60)
        self.assertTrue(mgr2, 'no restart after the crash')
        return mgr2

    def test_sip_manager_crash_kills_its_run(self):
        d = os.path.join(self.tmp.name, 'mgr')
        os.makedirs(d)
        script = self.write_exe(os.path.join(self.tmp.name, 'fake_run.sh'))
        with open(os.path.join(d, 'config.json'), 'w') as f:
            json.dump({'run_script': script, 'days': [], 'tick_sec': 0.2, 'min_gap_sec': 0, 'night_list_enabled': False,
                       'gate': '', 'hang_sec': 30, 'supervisor_grace_sec': 2, 'stop_grace_sec': 1}, f)
        auth = os.path.join(self.tmp.name, 'finviz_auth')
        with open(auth, 'w') as f:
            f.write("export FINVIZ_AUTH_TOKEN=x\n")
        self.env['FINVIZ_AUTH'] = auth
        files = m.Files(d)
        args = [rp.binary('sip'), '--dir', d]
        self.dirs.append(args)
        self.run_cmd(args, 'start')
        self.assertTrue(wait_for(lambda: file_pid(files.lock)))
        self.run_cmd(args, 'run', 'slim')
        self.crash_and_check(files, 1)

    def test_trader_manager_crash_kills_its_command(self):
        d = os.path.join(self.tmp.name, 'tmgr')
        os.makedirs(d)
        self.write_exe(os.path.join(self.repo, 'automate', 'osa_trader.sh'))
        with open(os.path.join(d, 'config.json'), 'w') as f:
            json.dump({'gate': '', 'fast_worker': False, 'day_start': '23:58', 'last_cycle': '23:59',
                       'fast_end': '23:59', 'flatten_times': [], 'night_cycles': False, 'child_gap_sec': 0.2}, f)
        files = m.Files(d)
        args = [rp.binary('trader'), '--mode', 'paper', '--dir', d]
        self.dirs.append(args)
        self.run_cmd(args, 'start')
        self.assertTrue(wait_for(lambda: file_pid(files.lock)))
        self.run_cmd(args, 'run', 'cycle')
        self.crash_and_check(files, 1)

    def test_regression_manager_crash_kills_its_fit(self):
        d = os.path.join(self.tmp.name, 'rmgr')
        os.makedirs(d)
        self.write_exe(os.path.join(self.repo, 'automate', 'osa_sip_regression.sh'))
        cfg = os.path.join(self.tmp.name, 'reg.json')
        import socket
        with open(cfg, 'w') as f:
            json.dump({'gate': '', 'primary_host': socket.gethostname().split('.')[0], 'check_sec': 1}, f)
        files = m.Files(d)
        args = [rp.binary('regression'), '--model', 'sip', '--dir', d, '--config', cfg]
        self.dirs.append(args)
        self.run_cmd(args, 'start')
        self.assertTrue(wait_for(lambda: file_pid(files.lock)))
        self.run_cmd(args, 'run')
        self.crash_and_check(files, 1)

    def test_news_manager_crash_kills_ingest_and_news_db(self):
        d = os.path.join(self.tmp.name, 'nmgr')
        os.makedirs(d)
        for name in ('osa_ingest', 'osa_news_db'):
            self.write_exe(os.path.join(self.repo, 'cpp', 'bin', name))
        self.env.update(FAKE_LOCK=os.path.join(self.fake, 'lock'), OSA_NEWS_MANAGER_DIR=d,
                        OSA_NEWS_CPP_WORKER=os.path.join(REPO, 'python', 'osa_news', 'osa_news', 'cpp_worker.py'),
                        OSA_NEWS_HOT_BIN=self.hot_worker(),
                        OSA_NEWS_FAKE_HTTP=os.path.join(self.fake, 'no_routes.json'), OSA_UPLOAD='0')
        with open(os.path.join(d, 'config.json'), 'w') as f:
            json.dump({'apis': ['nasdaq_halts'], 'gate': '', 'stream_alpaca': False, 'ingest': True,
                       'news_db_enabled': True, 'check': False, 'runner_detector': False, 'wake_trader': False,
                       'wake_sip': False, 'queue_enabled': False}, f)
        files = m.Files(d)
        args = [rp.binary('news'), '--dir', d]
        self.dirs.append(args)
        self.run_cmd(args, 'ensure')
        self.assertTrue(wait_for(lambda: file_pid(files.lock)))
        worker = wait_for(lambda: (m.read_json(files.state) or {}).get('cpp', {}).get('worker_pid'), 60)
        self.crash_and_check(files, 2)
        self.assertTrue(worker and wait_for(lambda: not alive(worker), 30), 'the hot list worker outlived the manager')
        # the new manager's children start and keep their locks (no exit 3)
        self.assertTrue(wait_for(lambda: len(self.children()) >= 4, 60), self.children())
        time.sleep(2)
        self.assertFalse(os.path.exists(os.path.join(self.fake, 'locked')), open(os.path.join(self.fake, 'locked')).read()
                         if os.path.exists(os.path.join(self.fake, 'locked')) else '')
        self.assertTrue(all(alive(p) for p in self.children()[2:4]))


# ----------------------------------------------------------------------------------------------------------------
class ProcKindTests(unittest.TestCase):
    """hot_reload.proc_kind knows the C++ managers (osa_prod's) and the Python ones."""

    def test_proc_kind_knows_the_cpp_managers(self):
        from osa_sip import hot_reload
        self.assertEqual(hot_reload.proc_kind(['/x/cpp/bin/osa_sip_manager', 'ensure']), 'sip_manager')
        self.assertEqual(hot_reload.proc_kind(['/x/cpp/bin/osa_sip_trader_manager', '--mode', 'paper', 'start']),
                         'trader_manager')
        self.assertIsNone(hot_reload.proc_kind(['/x/cpp/bin/osa_sip_manager', 'plan-only', 'start']))
        self.assertEqual(hot_reload.proc_kind(['python3', '/x/osa_sip_manager.py', 'start']), 'sip_manager')


if __name__ == '__main__':
    unittest.main()
