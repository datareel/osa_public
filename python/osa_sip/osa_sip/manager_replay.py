# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The clock replay of the process managers: the Python manager (osa_sip/manager.py, trader_manager.py,
regression/manager.py - the real classes and their real tick) and the C++ one (cpp/bin/osa_*_manager replay) run the
same scenario on a fake clock with fake children, side by side, and every tick's decision and every child start /
signal is compared.

    python3 -m osa_sip.manager_replay [--scenario NAME ...] [--out DIR] [--recorded-history FILE]

Only the clock, os.kill / os.killpg and subprocess.Popen are swapped inside the manager modules (proxies that forward
everything else), so the decisions are the managers' own. Each side gets its own scratch folders (state, data, logs,
var): nothing touches ~/osa_data, nothing real is started, no production lock is looked at.

A scenario: a day, the manager, the tick times, the children's run times (rules, the same format the C++ side reads:
{"tag", "from", "to", "seconds", "rc", "hang", "ignore_sigint", "fail", "touch"}) and events at given times (files
touched, ledger lines, commands, a manager crash and restart). Standard library only.
"""

from __future__ import annotations

import argparse
import contextlib
import datetime
import errno
import json
import math
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time as _time

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(os.path.dirname(HERE)))
sys.path.insert(0, os.path.dirname(HERE))
from osa_sip import prod_bin as _prod_bin  # noqa: E402

BIN = str(_prod_bin.prod_bin_dir())     # osa_prod's C++ managers (public runs the Python ones only)
BINARIES = {'sip': 'osa_sip_manager', 'trader': 'osa_sip_trader_manager', 'regression': 'osa_sip_regression_manager',
            'news': 'osa_news_manager'}


def binary(kind):
    return os.path.join(BIN, BINARIES[kind])


def built(kind):
    return os.access(binary(kind), os.X_OK)


# ----------------------------------------------------------------------------------------------------------------
# The fake clock and children (the same semantics as cpp/osa_managers/replay.cpp)
# ----------------------------------------------------------------------------------------------------------------
class FakeClock:
    def __init__(self, t):
        self.t = float(t)

    def time(self):
        return self.t

    def sleep(self, s):
        if s > 0:
            self.t += s

    def __call__(self):
        return self.t


class TimeProxy:
    """The `time` module of a manager module: time() and sleep() on the fake clock, the rest the real module."""

    def __init__(self, clock):
        self._clock = clock

    def time(self):
        return self._clock.t

    def sleep(self, s):
        self._clock.sleep(s)

    def __getattr__(self, name):
        return getattr(_time, name)


class FakeProc:
    def __init__(self, runner, pid, start, end_at, rc, ignore_sigint, touch):
        self.runner, self.pid, self.start, self.end_at, self.rc = runner, pid, start, end_at, rc
        self.ignore_sigint, self.touch = ignore_sigint, touch
        self.ignore = set()
        self.sig_rc = None
        self.done = False
        self.stdin = self.stdout = None

    def _finish_touch(self, t):
        if self.done:
            return
        self.done = True
        for rel in self.touch:
            p = os.path.join(self.runner.data, rel)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, 'a'):
                pass
            os.utime(p, (t, t))

    def poll(self):
        if self.sig_rc is not None:
            return self.sig_rc
        if self.runner.clock.t >= self.end_at:
            self._finish_touch(self.end_at)
            return self.rc
        return None

    def wait(self, timeout=None):
        if self.sig_rc is not None:
            return self.sig_rc
        if math.isfinite(self.end_at) and self.runner.clock.t < self.end_at:
            self.runner.clock.t = self.end_at
        r = self.poll()
        return -9 if r is None else r

    @property
    def returncode(self):
        return self.poll()

    def send_signal(self, sig):
        self.runner.deliver(self.pid, sig)


class FakeRunner:
    def __init__(self, clock, data, rules):
        self.clock, self.data, self.rules = clock, data, rules
        self.events = []
        self.next_pid = 900001
        self.kids = {}
        self.profile = ''           # the SIP run being launched (set around Manager.launch)

    def spawn(self, tag, argv=None):
        now = self.clock.t
        hit = None
        for r in self.rules:
            if tag.startswith(r.get('tag', '')) and r.get('from', -math.inf) <= now < r.get('to', math.inf):
                hit = r
                break
        hit = hit or {}
        if hit.get('fail'):
            self.events.append({'type': 'spawn_failed', 't': now, 'tag': tag})
            raise FileNotFoundError(errno.ENOENT, 'No such file or directory (replay rule)')
        end = math.inf if hit.get('hang') else now + float(hit.get('seconds', 1.0))
        p = FakeProc(self, self.next_pid, now, end, int(hit.get('rc', 0)), bool(hit.get('ignore_sigint')),
                     list(hit.get('touch') or []))
        p.ignore = set(int(x) for x in hit.get('ignore') or [])
        self.next_pid += 1
        self.kids[p.pid] = p
        ev = {'type': 'spawn', 't': now, 'tag': tag, 'pid': p.pid}
        if argv is not None:
            ev['argv'] = [str(a) for a in argv]
        self.events.append(ev)
        return p

    def deliver(self, pid, sig):
        p = self.kids.get(pid)
        if p is None or p.poll() is not None:
            raise ProcessLookupError(errno.ESRCH, 'No such process')
        if sig == 0:
            return
        self.events.append({'type': 'signal', 't': self.clock.t, 'pid': pid, 'sig': int(sig)})
        if sig == signal.SIGINT and p.ignore_sigint:
            return
        if int(sig) in p.ignore:
            return
        p.sig_rc = -int(sig)


class OsProxy:
    """A manager module's `os`: kill / killpg go to the fake children (never a real process), the rest is os."""

    def __init__(self, runner):
        self._runner = runner

    def killpg(self, pid, sig):
        self._runner.deliver(pid, sig)

    def kill(self, pid, sig):
        self._runner.deliver(pid, sig)

    def __getattr__(self, name):
        return getattr(os, name)


class SubprocessProxy:
    """A manager module's `subprocess`: Popen makes a fake child (tagged as the C++ side tags it)."""

    def __init__(self, runner):
        self._runner = runner

    def Popen(self, argv, **_kw):
        a = list(argv)
        if a and a[0] == 'bash' and 'osa_sip_run' in a:
            tag = 'sip_run:' + self._runner.profile
        elif a and a[0].endswith('osa_sip_night_list.sh'):
            tag = 'night_list'
        elif a and (a[0].endswith('osa_sip_manager.sh') or a[0].endswith(('osa_trader_manager.sh', 'osa_sip_trader_manager.sh'))):
            tag = 'dev_core'
        else:
            tag = 'other:' + os.path.basename(a[0] if a else '')
        return self._runner.spawn(tag, a)

    def run(self, *_a, **_kw):
        raise OSError('replay: no real command runs')

    def __getattr__(self, name):
        return getattr(subprocess, name)


@contextlib.contextmanager
def patched(module, **attrs):
    old = {k: getattr(module, k) for k in attrs}
    for k, v in attrs.items():
        setattr(module, k, v)
    try:
        yield
    finally:
        for k, v in old.items():
            setattr(module, k, v)


@contextlib.contextmanager
def environ(env):
    old = {k: os.environ.get(k) for k in env}
    os.environ.update(env)
    try:
        yield
    finally:
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


# ----------------------------------------------------------------------------------------------------------------
# One side's folders
# ----------------------------------------------------------------------------------------------------------------
class Side:
    def __init__(self, root, name, scenario):
        self.root = os.path.join(root, name)
        self.dir = os.path.join(self.root, 'mgr')
        self.data = os.path.join(self.root, 'data')
        self.var = os.path.join(self.data, 'var')
        self.logs = os.path.join(self.root, 'logs')
        self.repo = os.path.join(self.root, 'repo')
        for d in (self.dir, self.data, self.var, self.logs, os.path.join(self.repo, 'automate')):
            os.makedirs(d, exist_ok=True)
        cfg = scenario.get('config') or {}
        self.config = os.path.join(self.dir, 'config.json')
        with open(self.config, 'w') as f:
            json.dump(cfg, f)
        if scenario.get('history'):
            with open(os.path.join(self.dir, 'history.jsonl'), 'w') as f:
                for h in scenario['history']:
                    f.write(json.dumps(h, sort_keys=True) + '\n')
        if scenario.get('state'):
            with open(os.path.join(self.dir, 'state.json'), 'w') as f:
                json.dump(scenario['state'], f)
        for rel, doc in (scenario.get('files') or {}).items():
            p = os.path.join(self.data, rel)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, 'w') as f:
                f.write(doc if isinstance(doc, str) else json.dumps(doc))
            t0 = scenario['t0'] - 86400
            os.utime(p, (t0, t0))

    def env(self):
        return {'OSA_DATA': self.data, 'OSAdata': self.data, 'OSAvar': self.var, 'OSAlogs': self.logs,
                'OSAetc': os.path.join(self.data, 'etc'), 'OSA_PUBLIC_REPO': self.repo, 'FINVIZ_AUTH': '',
                # DEV's data root (its cores, its core engine's params, 12/04/2026) is the side's own root: a
                # replay never reads or writes the real $OSA_DEV_DATA, and it reads what the C++ side reads
                'OSA_DEV_DATA': self.data, 'OSA_CORE_ENGINE_DIR': '',
                'OSA_REGRESSION_CONFIG': self.config, 'HOME': os.environ.get('HOME', '/tmp'),
                'TZ': 'America/New_York',
                # osa_prod's managers send trouble alerts (mgr_core alert_trouble: a failed flatten, a refused gate,
                # 3 runs that scored nothing); in a replay they go nowhere, never to the real mail / push senders
                'OSA_ALERT_MAIL_CMD': '/bin/true', 'OSA_ALERT_PUSH_CMD': '/bin/true'}

    def apply(self, event, t, send):
        """An event of the scenario on this side's files (the same on both sides)."""
        kind = event['type']
        if kind in ('touch', 'write', 'ledger'):
            p = os.path.join(self.data, event['path'])
            os.makedirs(os.path.dirname(p), exist_ok=True)
            if kind == 'write':
                with open(p, 'w') as f:
                    f.write(event['text'] if isinstance(event.get('text'), str) else json.dumps(event.get('json')))
            elif kind == 'ledger':
                with open(p, 'a') as f:
                    for rec in event['records']:
                        f.write(json.dumps(rec) + '\n')
            else:
                with open(p, 'a'):
                    pass
            at = event.get('mtime', t)
            os.utime(p, (at, at))
        elif kind == 'command':
            send(self.dir, event['cmd'], **(event.get('kw') or {}))


# ----------------------------------------------------------------------------------------------------------------
# The Python side
# ----------------------------------------------------------------------------------------------------------------
class PythonSide:
    def __init__(self, manager, side, scenario):
        from . import manager as sipm
        self.kind, self.side, self.sc = manager, side, scenario
        self.sipm = sipm
        self.clock = FakeClock(scenario['t0'])
        self.runner = FakeRunner(self.clock, side.data, scenario.get('rules') or [])
        self.mgr = None
        self.lock = None

    def modules(self):
        from . import manager as sipm
        from . import trader_manager as tm
        from .regression import manager as rm
        return sipm, tm, rm

    @contextlib.contextmanager
    def active(self):
        sipm, tm, rm = self.modules()
        tp, op, sp = TimeProxy(self.clock), OsProxy(self.runner), SubprocessProxy(self.runner)
        with environ(self.side.env()), patched(sipm, time=tp, os=op, subprocess=sp), \
                patched(tm, time=tp, os=op, subprocess=sp), patched(rm, time=tp, os=op, subprocess=sp):
            yield

    def build(self):
        sipm, tm, rm = self.modules()
        if self.mgr is not None and getattr(self.mgr, 'lock_handle', None) is not None:
            self.mgr.lock_handle.close()
        files = sipm.Files(self.side.dir)
        if self.kind == 'sip':
            m = sipm.Manager(files, data_dir=self.side.data, repo=self.side.repo, auth_file='', log_dir=self.side.logs)
            m.gate_runner = lambda argv: 0
            orig = m.launch

            def launch(now, d, _orig=orig):
                self.runner.profile = d.profile if d.profile in m.config['profiles'] else m.config['profile_order'][0]
                return _orig(now, d)
            m.launch = launch
        elif self.kind == 'trader':
            def launcher(argv, out):
                return self.runner.spawn('trader:' + argv[1])
            m = tm.TraderManager(files, self.sc.get('mode', 'paper'), None, repo=self.side.repo, log_dir=self.side.logs,
                                 data=self.side.data, clock=self.clock, launcher=launcher, gate_runner=lambda a: 0,
                                 api=self.sc.get('api', 'webull'))
        else:
            def launcher(argv, out):
                return self.runner.spawn('fit')
            marker = bool(self.sc.get('failover_marker'))
            m = rm.RegressionManager(files, self.sc.get('model', 'sip'), self.side.config, repo=self.side.repo,
                                     data=self.side.data, clock=self.clock, launcher=launcher,
                                     host=self.sc.get('host', 'primary-host'), marker_exists=lambda p: marker,
                                     gate_runner=self.gate_runner())
        if not m.acquire():
            raise RuntimeError('python side: lock held')
        self.mgr = m

    def gate_runner(self):
        """The node gate: allows (0), or refuses (1) inside the scenario's gate_refuse windows. With gate_refuse in
        the scenario every call is an event (gate:<job>:<rc>), so both sides must ask it equally often."""
        windows = self.sc.get('gate_refuse')
        if windows is None:
            return lambda a: 0

        def run(argv):
            now = self.clock.t
            rc = 1 if any(a <= now < b for a, b in windows) else 0
            self.runner.events.append({'type': 'gate', 't': now, 'tag': f"gate:{argv[-1]}:{rc}"})
            return rc
        return run

    def tick(self, t):
        self.clock.t = max(self.clock.t, t)
        m = self.mgr
        out = {}
        if self.kind == 'sip':
            self.sipm.beat(m.files)
            try:
                m.tick(self.clock.t)
            except Exception as error:      # noqa: BLE001 - as serve(): logged, the next tick goes on
                out['tick_error'] = str(error)
            d = m.decision
            out['decision'] = None if d is None else {'action': d.action, 'reason': d.reason, 'profile': d.profile,
                                                      'kind': d.kind, **({'mark': d.mark} if d.mark else {})}
        elif self.kind == 'trader':
            m.tick(self.clock.t)
            c = m.child
            out['child'] = None if not c else {'kind': c['kind'], 'reason': c['reason'], 'start': c['start']}
        else:
            m.tick(self.clock.t)
            c = m.child
            out['active'], out['reason'] = m.active, m.reason
            out['child'] = None if not c else {'reason': c['reason'], 'start': c['start']}
        out['t'] = self.clock.t
        out['events'], self.runner.events = self.runner.events, []
        return out


# ----------------------------------------------------------------------------------------------------------------
# The C++ side
# ----------------------------------------------------------------------------------------------------------------
class CppSide:
    def __init__(self, manager, side, scenario):
        self.kind, self.side, self.sc = manager, side, scenario
        args = [binary(manager)]
        if manager == 'trader':
            args += ['--mode', scenario.get('mode', 'paper')]
        elif manager == 'regression':
            args += ['--model', scenario.get('model', 'sip')]
        env = dict(os.environ, **side.env())
        self.proc = subprocess.Popen(args + ['replay'], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.DEVNULL, env=env, universal_newlines=True, bufsize=1)

    def call(self, msg):
        self.proc.stdin.write(json.dumps(msg) + '\n')
        self.proc.stdin.flush()
        line = self.proc.stdout.readline()
        if not line:
            raise RuntimeError('the C++ replay ended')
        out = json.loads(line)
        if out.get('error'):
            raise RuntimeError('C++ replay: ' + out['error'])
        return out

    def init(self):
        s = self.side
        msg = {'op': 'init', 'manager': self.kind, 'dir': s.dir, 'config': s.config if self.kind == 'regression' else '',
               'data': s.data, 'repo': s.repo, 'log_dir': s.logs, 'now': self.sc['t0'], 'rules': self.sc.get('rules') or [],
               'mode': self.sc.get('mode', 'paper'), 'api': self.sc.get('api', 'webull'),
               'model': self.sc.get('model', 'sip'), 'host': self.sc.get('host', 'primary-host'),
               'failover_marker': bool(self.sc.get('failover_marker')), 'env': s.env()}
        if self.sc.get('gate_refuse') is not None:
            msg['gate_refuse'] = self.sc['gate_refuse']
        return self.call(msg)

    def close(self):
        try:
            self.call({'op': 'quit'})
        except (RuntimeError, OSError, ValueError):
            pass
        try:
            self.proc.wait(5)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait(5)
        for f in (self.proc.stdin, self.proc.stdout):
            try:
                f.close()
            except OSError:
                pass


# ----------------------------------------------------------------------------------------------------------------
# Running a scenario
# ----------------------------------------------------------------------------------------------------------------
def _norm_events(evs, root=None):
    """(t, type, tag, signal, argv) of each event; argv (the SIP manager's children) with the side's scratch root
    as <root>, so both sides' command lines compare."""
    def argv(e):
        a = e.get('argv')
        if a is None:
            return None
        return tuple(x.replace(root, '<root>') if root else x for x in a)
    return [(round(e['t'], 6), e['type'], e.get('tag', ''), e.get('sig', 0), argv(e)) for e in evs]


def _norm_out(kind, o):
    if kind == 'sip':
        d = o.get('decision')
        return None if d is None else (d.get('action'), d.get('reason'), d.get('profile') or None, d.get('kind') or None)
    if kind == 'trader':
        c = o.get('child')
        return None if c is None else (c['kind'], c['reason'], round(c['start'], 6))
    c = o.get('child')
    return (o.get('active'), o.get('reason'), None if c is None else (c['reason'], round(c['start'], 6)))


def run_scenario(sc, workdir):
    """Runs one scenario on both sides. Returns the result dict (ticks, starts, differences)."""
    kind = sc['manager']
    root = tempfile.mkdtemp(prefix=f"replay_{sc['name']}_", dir=workdir)
    py_side, cpp_side = Side(root, 'py', sc), Side(root, 'cpp', sc)
    py = PythonSide(kind, py_side, sc)
    cpp = CppSide(kind, cpp_side, sc)
    sipm = py.sipm
    result = {'name': sc['name'], 'manager': kind, 'about': sc.get('about', ''), 'ticks': 0, 'decisions_equal': 0,
              'starts_py': [], 'starts_cpp': [], 'signals_py': 0, 'signals_cpp': 0, 'differences': [],
              'wake_runs': 0, 'wake_held': 0, 'fast_passes': 0}
    try:
        with py.active():
            py.build()
        cpp.init()
        events = sorted(sc.get('events') or [], key=lambda e: e['at'])
        ei = 0
        for t in sc['ticks']:
            while ei < len(events) and events[ei]['at'] <= t:
                e = events[ei]
                ei += 1
                if e['type'] == 'restart':
                    with py.active():
                        py.clock.t = max(py.clock.t, e['at'])
                        py.build()
                    cpp.call({'op': 'restart', 'now': e['at']})
                    continue
                for side in (py_side, cpp_side):
                    side.apply(e, e['at'], lambda d, c, **kw: sipm.send(sipm.Files(d), c, **kw))
            with py.active():
                po = py.tick(t)
            co = cpp.call({'op': 'tick', 'now': t})
            result['ticks'] += 1
            pe, ce = _norm_events(po['events'], py_side.root), _norm_events(co['events'], cpp_side.root)
            for e in po['events']:
                if e['type'] == 'spawn':
                    result['starts_py'].append((round(e['t'], 3), e['tag']))
                elif e['type'] == 'signal':
                    result['signals_py'] += 1
            if kind == 'sip':           # what the fast gainers did (Python's side; equal when the run is equal)
                d = po.get('decision') or {}
                if any(e['type'] == 'spawn' and e['tag'].startswith('sip_run') for e in po['events']) \
                        and d.get('kind') == 'gainer-wake':
                    result['wake_runs'] += 1
                if str(d.get('reason', '')).startswith('gainer wake held'):
                    result['wake_held'] += 1
                result['fast_passes'] += sum(1 for e in po['events'] if e['type'] == 'spawn' and e['tag'] == FG)
            for e in co['events']:
                if e['type'] == 'spawn':
                    result['starts_cpp'].append((round(e['t'], 3), e['tag']))
                elif e['type'] == 'signal':
                    result['signals_cpp'] += 1
            pn, cn = _norm_out(kind, po), _norm_out(kind, co)
            same = pe == ce and pn == cn and abs(po['t'] - co['t']) < 1e-6
            if same:
                result['decisions_equal'] += 1
            elif len(result['differences']) < 25:
                result['differences'].append({'t': t, 'at': datetime.datetime.fromtimestamp(t).strftime('%H:%M:%S'),
                                              'python': {'out': pn, 'events': pe, 'clock': po['t']},
                                              'cpp': {'out': cn, 'events': ce, 'clock': co['t']}})
    finally:
        cpp.close()
        if py.mgr is not None and getattr(py.mgr, 'lock_handle', None) is not None:
            py.mgr.lock_handle.close()
    result['equal'] = result['ticks'] == result['decisions_equal'] and result['starts_py'] == result['starts_cpp']
    if result['equal']:
        shutil.rmtree(root, ignore_errors=True)
    else:
        result['folder'] = root
    return result


# ----------------------------------------------------------------------------------------------------------------
# Scenarios
# ----------------------------------------------------------------------------------------------------------------
def _at(day, hms):
    parts = [int(x) for x in hms.split(':')] + [0]
    return _time.mktime(datetime.datetime.combine(day, datetime.time(parts[0], parts[1])).timetuple()) + parts[2]


def _ticks(day, start, end, step, fine=()):
    """Tick times: every `step` s from start to end, every second in the fine windows ((from, to) HH:MM:SS)."""
    out = set()
    t, stop = _at(day, start), _at(day, end)
    while t <= stop:
        out.add(round(t, 3))
        t += step
    for a, b in fine:
        t, stop = _at(day, a), _at(day, b)
        while t <= stop:
            out.add(round(t, 3))
            t += 1
    # a fraction of a second off the grid, like a real loop (the anchors then start at 9:30:00.xxx)
    return [x + 0.137 for x in sorted(out)]


def _sip_rules(minutes, day, slow=(), extra=()):
    rules = list(extra)
    for a, b, mins, rc in slow:
        rules.append({'tag': 'sip_run', 'from': _at(day, a), 'to': _at(day, b), 'seconds': mins * 60, 'rc': rc})
    for p, m in minutes.items():
        rules.append({'tag': f'sip_run:{p}', 'seconds': m * 60})
    rules.append({'tag': 'night_list', 'seconds': 40})
    return rules


def _sip_history(day, n=8, minutes=None):
    """n days of cadence runs before `day`; `minutes` ({profile: minutes}) also adds pre band (before 9:30) runs of
    those lengths, which the estimator uses for the pre-open timing."""
    rows = [('full', 7.5, '11:00'), ('fast', 5.0, '11:20'), ('slim', 3.0, '11:40')]
    if minutes:
        rows += [(p, minutes[p], at) for p, at in (('full', '08:00'), ('fast', '08:15'), ('slim', '08:30'))]
    out = []
    for i in range(n):
        for p, m, at in rows:
            s = _at(day - datetime.timedelta(days=i + 1), at)
            out.append({'start': s, 'end': s + m * 60, 'duration': m * 60, 'profile': p, 'kind': 'cadence',
                        'result': 'ok', 'rc': 0, 'use_for_estimate': True})
            if minutes:     # at today's cut: the estimate is the run time as given (no gainer cut scaling)
                from osa_sip import manager as _m
                out[-1]['gainer_cut'] = _m.gainer_cut(_m.DEFAULT_CONFIG, p)
    return out


# The fast gainers pass (FastGainersJob): its child tag, and the wake file it writes (in the manager folder, which is
# <side>/mgr next to <side>/data, the folder a rule's touch paths are relative to)
FG = 'other:osa_sip_fast_gainers.sh'
WAKE = '../mgr/fast_gainers/wake.json'
WAKE_ROWS = {'rows': [{'Ticker': 'AEHL', 'Change': 0.93}, {'Ticker': 'LABT', 'Change': 1.0}, {'Ticker': 'XYZ'}]}


def _wake_rules(day, windows, seconds=35):
    """Fast gainers passes that start inside the windows ((HH:MM[:SS], HH:MM[:SS]), ...) find new gainers."""
    return [{'tag': FG, 'from': _at(day, a), 'to': _at(day, b), 'seconds': seconds, 'touch': [WAKE]} for a, b in windows]


def recorded_wakes(gainers_dir, day, top=40, min_move=0.10):
    """Gainer wake windows of a recorded day from its Finviz gainers exports (a COPY of
    var/osa_sip/finviz_gainers/<day>/overview_HHMMSS.csv, one per SIP run): a name in the top `top` by change, up
    min_move or more, that is in the next run's export but was not in the previous one's (and has not woken a run
    that day) wakes the passes between the two exports - what the 5 minute pass would have found first.
    [(from, to, names)]."""
    import csv
    folder = os.path.join(gainers_dir, str(day))
    try:
        names = sorted(n for n in os.listdir(folder) if n.startswith('overview_') and n.endswith('.csv'))
    except OSError:
        return []
    exports = []
    for n in names:
        hhmmss = n[len('overview_'):-4]
        rows = []
        try:
            with open(os.path.join(folder, n), newline='') as f:
                for r in csv.DictReader(f):
                    try:
                        ch = float(str(r.get('Change') or '').rstrip('%')) / 100.0
                    except ValueError:
                        continue
                    if r.get('Ticker'):
                        rows.append((r['Ticker'].upper(), ch))
        except OSError:
            continue
        if not rows:
            continue
        rows.sort(key=lambda x: (-x[1], x[0]))
        t = _at(day, f"{hhmmss[:2]}:{hhmmss[2:4]}:{hhmmss[4:6]}")
        exports.append((t, {k for k, c in rows[:top] if c >= min_move}))
    out, woken = [], set()
    for (t0, a), (t1, b) in zip(exports, exports[1:]):
        new = b - a - woken
        if new:
            out.append((t0 + 30, t1, sorted(new)))
            woken |= new
    return out


SIP_FINE = (('03:59:50', '04:00:30'), ('09:05:00', '09:31:30'), ('15:35:00', '16:01:30'), ('19:58:00', '20:01:30'))


def sip_scenarios(recorded=None, gainers=None):
    out = []
    fri = datetime.date(2026, 10, 23)
    base = {'manager': 'sip', 'config': {'gate': '', 'night_list_enabled': False}}
    out.append(dict(base, name='sip_normal_day', about='a whole Friday: anchors, pre-open / pre-close, cadence',
                    t0=_at(fri, '03:55'), ticks=_ticks(fri, '03:55', '20:45', 2, SIP_FINE),
                    rules=_sip_rules({'full': 7.5, 'fast': 5, 'slim': 3}, fri), history=_sip_history(fri)))
    out.append(dict(base, name='sip_hung_and_failed', about='a hung run (stopped at 45 min), a run into the open '
                    '(stopped 30 s before), failed and busy exits, a manual run, pause / resume',
                    t0=_at(fri, '03:55'), ticks=_ticks(fri, '03:55', '11:00', 2, SIP_FINE),
                    rules=_sip_rules({'full': 7.5, 'fast': 5, 'slim': 3}, fri,
                                     slow=(('05:00', '05:10', 0, 0),),
                                     extra=[{'tag': 'sip_run', 'from': _at(fri, '05:00'), 'to': _at(fri, '05:10'),
                                             'hang': True},
                                            {'tag': 'sip_run', 'from': _at(fri, '06:30'), 'to': _at(fri, '06:31'),
                                             'seconds': 60, 'rc': 1},
                                            {'tag': 'sip_run', 'from': _at(fri, '07:15'), 'to': _at(fri, '07:16'),
                                             'seconds': 2, 'rc': 3},
                                            {'tag': 'sip_run', 'from': _at(fri, '09:20'), 'to': _at(fri, '09:26'),
                                             'seconds': 14 * 60}]),
                    history=_sip_history(fri),
                    events=[{'at': _at(fri, '08:02:00'), 'type': 'command', 'cmd': 'run', 'kw': {'profile': 'slim'}},
                            {'at': _at(fri, '10:40:00'), 'type': 'command', 'cmd': 'pause'},
                            {'at': _at(fri, '10:50:00'), 'type': 'command', 'cmd': 'resume'}]))
    out.append(dict(base, name='sip_crash_restarts', about='the manager crashes and restarts from its files at '
                    '09:10, 09:29:45 (inside the open preempt lead), 15:59:50 and during a run',
                    t0=_at(fri, '08:55'), ticks=_ticks(fri, '08:55', '16:20', 2, SIP_FINE),
                    rules=_sip_rules({'full': 7.5, 'fast': 5, 'slim': 3}, fri), history=_sip_history(fri),
                    events=[{'at': _at(fri, '09:10:00'), 'type': 'restart'},
                            {'at': _at(fri, '09:29:45'), 'type': 'restart'},
                            {'at': _at(fri, '12:03:00'), 'type': 'restart'},
                            {'at': _at(fri, '15:59:50'), 'type': 'restart'}]))
    hol = datetime.date(2026, 11, 26)
    out.append(dict(base, name='sip_holiday', about='Thanksgiving (in the holidays list): no runs',
                    config={'gate': '', 'night_list_enabled': False, 'holidays': ['2026-11-26']},
                    t0=_at(hol, '03:55'), ticks=_ticks(hol, '03:55', '20:45', 10),
                    rules=_sip_rules({'full': 7.5, 'fast': 5, 'slim': 3}, hol), history=_sip_history(hol)))
    # early closes (market_calendar.py, the built-in NYSE list): the close anchor at 13:00, the after-hours close at
    # 17:00, the 15:00-16:00 five minute window at 12:00-13:00, the after-hours windows from 13:00 to 17:00
    early_fine = (('03:59:50', '04:00:30'), ('09:05:00', '09:31:30'), ('12:35:00', '13:01:30'),
                  ('16:58:00', '17:01:30'))
    for name, day in (('sip_early_close_thanksgiving_friday', datetime.date(2026, 11, 27)),
                      ('sip_early_close_christmas_eve', datetime.date(2026, 12, 24))):
        out.append(dict(base, name=name, about=f'{day}: a 13:00 close (NYSE early close): anchors 09:30 / 13:00 / '
                        '17:00, the pre-close run timed to 12:59:30',
                        t0=_at(day, '03:55'), ticks=_ticks(day, '03:55', '20:45', 2, early_fine),
                        rules=_sip_rules({'full': 7.5, 'fast': 5, 'slim': 3}, day), history=_sip_history(day)))
    dst = datetime.date(2026, 11, 1)
    out.append(dict(base, name='sip_dst_sunday', about='the fall-back DST Sunday with every day active (the clock '
                    'goes 01:59:59 EDT -> 01:00:00 EST): anchors and cadence on a 25 hour day',
                    config={'gate': '', 'night_list_enabled': False, 'days': [0, 1, 2, 3, 4, 5, 6]},
                    t0=_at(dst, '00:30'), ticks=[x for x in _ticks(dst, '00:30', '20:45', 2, SIP_FINE)],
                    rules=_sip_rules({'full': 7.5, 'fast': 5, 'slim': 3}, dst), history=_sip_history(dst)))
    out.append(dict(base, name='sip_night_list', about='the night list: Thursday 20:00 to Friday 04:00, a news wake',
                    config={'gate': ''}, t0=_at(datetime.date(2026, 10, 22), '19:50'),
                    ticks=_ticks(datetime.date(2026, 10, 22), '19:50', '23:59', 5)
                    + _ticks(fri, '00:00', '04:10', 5),
                    rules=_sip_rules({'full': 7.5, 'fast': 5, 'slim': 3}, fri),
                    history=_sip_history(datetime.date(2026, 10, 22)),
                    events=[{'at': _at(datetime.date(2026, 10, 22), '21:07:00'), 'type': 'touch',
                             'path': 'news/hot/trader_wake'}]))
    out.append(dict(base, name='sip_model_params', about='a live model params change asks for a run now (and a bad '
                    'file is refused)', t0=_at(fri, '10:40'), ticks=_ticks(fri, '10:40', '11:40', 2),
                    rules=_sip_rules({'full': 7.5, 'fast': 5, 'slim': 3}, fri), history=_sip_history(fri),
                    events=[{'at': _at(fri, '10:51:00'), 'type': 'write', 'path': 'var/osa_core_engine/main/params.json',
                             'json': {'version': 2, 'sar_fresh': 12}},
                            {'at': _at(fri, '11:05:00'), 'type': 'write', 'path': 'var/osa_core_engine/main/params.json',
                             'json': {'version': 3, 'sar_fresh': 500}},
                            {'at': _at(fri, '11:21:00'), 'type': 'write', 'path': 'var/osa_core_engine/main/params.json',
                             'json': {'version': 4, 'sar_fresh': 12, 'sip': {'dt_rsi_penalty': 9}}}]))
    fg_rules = ([{'tag': FG, 'from': _at(fri, '07:35'), 'to': _at(fri, '07:50'), 'hang': True},
                 {'tag': FG, 'from': _at(fri, '08:05'), 'to': _at(fri, '08:20'), 'fail': True}]
                + _wake_rules(fri, (('04:05', '05:10'), ('06:00', '06:45'), ('09:00', '09:22'), ('10:40', '13:10'),
                                    ('15:10', '15:52'), ('16:31', '19:40')))
                + [{'tag': FG, 'seconds': 30}] + _sip_rules({'full': 7.5, 'fast': 5, 'slim': 3}, fri))
    out.append(dict(base, name='sip_fast_gainers_day', about='the 5 minute gainer pickup on a whole Friday: passes, '
                    'gainer wakes before the open / the close / after hours, the hourly cap and the gap, a hung pass '
                    '(120 s limit), a pass that cannot start, pause, a config reload of the cap, crash restarts',
                    t0=_at(fri, '03:55'), ticks=_ticks(fri, '03:55', '20:45', 2, SIP_FINE), rules=fg_rules,
                    history=_sip_history(fri), files={WAKE: WAKE_ROWS},
                    events=[{'at': _at(fri, '11:31:00'), 'type': 'restart'},
                            {'at': _at(fri, '12:20:00'), 'type': 'command', 'cmd': 'run'},
                            {'at': _at(fri, '13:30:00'), 'type': 'command', 'cmd': 'pause'},
                            {'at': _at(fri, '13:45:00'), 'type': 'command', 'cmd': 'resume'},
                            {'at': _at(fri, '14:00:00'), 'type': 'write', 'path': '../mgr/config.json',
                             'json': {'gate': '', 'night_list_enabled': False, 'fast_gainers_max_wakes_per_hour': 2,
                                      'fast_gainers_min_wake_gap_min': 12, 'fast_gainers_quiet_min': 3}},
                            {'at': _at(fri, '17:02:00'), 'type': 'restart'}]))
    cut_hist = _sip_history(fri)
    for i, h in enumerate(cut_hist):
        if i % 2:
            h['gainer_cut'] = 40
    out.append(dict(base, name='sip_fast_gainers_cut_rollback', about='the gainer cut rolled back to 20 in extra_args '
                    '(history runs at 40 timed shorter, the pass gets --daytrade-gainers 20), fast_gainers_args, '
                    'a 3 minute pass cadence, wakes into the open and the close',
                    config={'gate': '', 'night_list_enabled': False, 'extra_args': ['--daytrade-gainers', '20'],
                            'fast_gainers_args': ['--min-move', '0.15'], 'fast_gainers_every_min': 3},
                    t0=_at(fri, '08:30'), ticks=_ticks(fri, '08:30', '10:40', 2, SIP_FINE)
                    + _ticks(fri, '15:00', '16:40', 2, SIP_FINE),
                    rules=_wake_rules(fri, (('08:31', '10:30'), ('15:01', '16:30')))
                    + _sip_rules({'full': 7.5, 'fast': 5, 'slim': 3}, fri), history=cut_hist, files={WAKE: WAKE_ROWS}))
    out.append(dict(base, name='sip_fast_gainers_off', about='fast_gainers_enabled false: no passes, a fresh wake file '
                    'is ignored',
                    config={'gate': '', 'night_list_enabled': False, 'fast_gainers_enabled': False},
                    t0=_at(fri, '10:30'), ticks=_ticks(fri, '10:30', '11:30', 2),
                    rules=_sip_rules({'full': 7.5, 'fast': 5, 'slim': 3}, fri), history=_sip_history(fri),
                    events=[{'at': _at(fri, '10:50:00'), 'type': 'touch', 'path': WAKE}]))
    # 11/11 (no pre-open run 09:16:37-09:30:01): the pre band estimates of that day (full 98 s, fast 373 s, slim
    # 113 s: the leaner profiles are SLOWER before the open), plain 2 s ticks (no fine windows, so the tick lands
    # just after s_pre the way the real loop did). The pre-open run must start before 09:30 and finish by 09:29:30.
    wed = datetime.date(2026, 11, 11)
    tight = {'full': 98 / 60, 'fast': 373 / 60, 'slim': 113 / 60}
    out.append(dict(base, name='sip_preopen_tight', about='11/11 pre band run times (full 98 s, fast 373 s, slim '
                    '113 s), 2 s ticks: the pre-open run starts one tick before s_pre would miss it',
                    t0=_at(wed, '08:55'), ticks=_ticks(wed, '08:55', '09:45', 2),
                    rules=_sip_rules(tight, wed), history=_sip_history(wed, minutes=tight)))
    if recorded:
        out.extend(recorded_scenarios(recorded, gainers=gainers))
    return out


def recorded_scenarios(path, days=60, gainers=None):
    """The recorded days of a SIP manager history (a copy of history.jsonl): each run starts and runs as long as it
    did that day (by start time and profile), with the history before the day as the learned run times."""
    with open(path) as f:
        hist = [json.loads(line) for line in f if line.strip()]
    by_day = {}
    for h in hist:
        by_day.setdefault(datetime.date.fromtimestamp(h['start']), []).append(h)
    out = []
    for day in sorted(by_day)[-days:]:
        if day.weekday() >= 5:
            continue
        before = [h for h in hist if h['start'] < _at(day, '00:00')]
        rules = []
        for h in by_day[day]:
            rules.append({'tag': f"sip_run:{h['profile']}", 'from': h['start'] - 300, 'to': h['start'] + 300,
                          'seconds': h['duration'], 'rc': h['rc'] if h.get('result') != 'stopped' else 0})
        for p in ('full', 'fast', 'slim'):
            d = sorted(h['duration'] for h in by_day[day] if h['profile'] == p) or [300.0]
            rules.append({'tag': f'sip_run:{p}', 'seconds': d[len(d) // 2]})
        sc = {'manager': 'sip', 'name': f'sip_recorded_{day}', 'about': f'the recorded day {day}: its run times '
              'by start and profile, the history before it', 'config': {'gate': '', 'night_list_enabled': False},
              't0': _at(day, '03:55'), 'ticks': _ticks(day, '03:55', '20:45', 2, SIP_FINE), 'rules': rules,
              'history': before[-2000:]}
        out.append(sc)
        wakes = recorded_wakes(gainers, day) if gainers else []
        if wakes:
            # the same day with the gainer wakes its recorded gainers exports show (recorded_wakes)
            wrules = [{'tag': FG, 'from': a, 'to': b, 'seconds': 35, 'touch': [WAKE]} for a, b, _n in wakes]
            out.append(dict(sc, name=f'sip_recorded_wakes_{day}', rules=wrules + [{'tag': FG, 'seconds': 30}] + rules,
                            about=f'the recorded day {day} with its {len(wakes)} gainer wake windows from the '
                            'recorded gainers exports', files={WAKE: WAKE_ROWS}))
    return out


TRADER_FINE = (('03:59:50', '04:00:30'), ('09:29:00', '09:31:00'), ('15:49:00', '16:01:00'), ('19:49:00', '20:01:00'))


def _ledger_rec(event, t, **kw):
    return dict(time=datetime.datetime.fromtimestamp(t).isoformat(timespec='seconds'), event=event, **kw)


def trader_scenarios():
    out = []
    wed = datetime.date(2026, 11, 4)
    ledger = f"trading/webull/paper/{wed}.jsonl"
    intent = {'client_order_id': 'o1', 'ticker': 'ABCD', 'side': 'BUY', 'purpose': 'entry', 'order_type': 'LIMIT',
              'quantity': 100, 'limit_price': 2.5}
    sell = {'client_order_id': 'o2', 'ticker': 'ABCD', 'side': 'SELL', 'purpose': 'exit', 'order_type': 'LIMIT',
            'quantity': 100, 'limit_price': 2.9}
    rules = [{'tag': 'trader:cycle', 'seconds': 9}, {'tag': 'trader:fast', 'seconds': 4},
             {'tag': 'trader:flatten', 'seconds': 12}, {'tag': 'trader:night', 'seconds': 7}]
    lists = 'screeners/sip/reports/sip_daytrade_top10_regular.csv'
    events = [
        {'at': _at(wed, '09:35:10'), 'type': 'ledger', 'path': ledger,
         'records': [_ledger_rec('placed', _at(wed, '09:35:10'), intent=intent, order_id='w1')]},
        {'at': _at(wed, '09:41:00'), 'type': 'ledger', 'path': ledger,
         'records': [_ledger_rec('status', _at(wed, '09:41:00'), client_order_id='o1', status='FILLED', filled_qty=100,
                                 filled_price=2.5)]},
        {'at': _at(wed, '11:02:00'), 'type': 'ledger', 'path': ledger,
         'records': [_ledger_rec('placed', _at(wed, '11:02:00'), intent=sell, order_id='w2'),
                     _ledger_rec('status', _at(wed, '11:02:00'), client_order_id='o2', status='FILLED', filled_qty=100,
                                 filled_price=2.9)]},
        {'at': _at(wed, '09:31:40'), 'type': 'touch', 'path': lists},
        {'at': _at(wed, '10:12:20'), 'type': 'touch', 'path': lists},
        {'at': _at(wed, '10:14:40'), 'type': 'touch', 'path': lists},      # within 45 s of the 10:15 cycle
        {'at': _at(wed, '13:00:00'), 'type': 'command', 'cmd': 'run', 'kw': {'kind': 'fast'}},
        {'at': _at(wed, '14:00:00'), 'type': 'command', 'cmd': 'pause'},
        {'at': _at(wed, '14:12:00'), 'type': 'command', 'cmd': 'resume'},
    ]
    base = {'manager': 'trader', 'mode': 'paper', 'config': {'gate': '', 'fast_worker': False}}
    out.append(dict(base, name='trader_paper_day', about='a whole Wednesday: cycles every 5 min + 2 s, new lists, fast '
                    'passes while held, flatten 15:55 / 19:50, pause / resume, a manual fast pass',
                    t0=_at(wed, '03:55'), ticks=_ticks(wed, '03:55', '20:05', 1), rules=rules, events=events,
                    files={'trading/trade_settings_paper.json': {'news_overnight': False}}))
    hang_rules = [{'tag': 'trader:cycle', 'from': _at(wed, '10:00'), 'to': _at(wed, '10:01'), 'hang': True},
                  {'tag': 'trader:cycle', 'from': _at(wed, '11:00'), 'to': _at(wed, '11:01'), 'hang': True, 'ignore': [15]},
                  {'tag': 'trader:fast', 'from': _at(wed, '12:00'), 'to': _at(wed, '12:10'), 'hang': True},
                  {'tag': 'trader:flatten', 'from': _at(wed, '19:50'), 'to': _at(wed, '19:51'), 'seconds': 400},
                  {'tag': 'trader:cycle', 'from': _at(wed, '10:30'), 'to': _at(wed, '10:31'), 'seconds': 5, 'rc': 1}] + rules
    out.append(dict(base, name='trader_hung_and_restarts', about='a hung cycle (SIGTERM at 280 s, SIGKILL 15 s later), '
                    'a failed cycle, crashes and restarts at 10:02, 15:54:30, 15:55:20 (inside the flatten) and 19:56',
                    t0=_at(wed, '09:55'), ticks=_ticks(wed, '09:55', '20:00', 1), rules=hang_rules,
                    events=[{'at': _at(wed, '10:02:00'), 'type': 'restart'},
                            {'at': _at(wed, '15:54:30'), 'type': 'restart'},
                            {'at': _at(wed, '15:55:20'), 'type': 'restart'},
                            {'at': _at(wed, '19:56:00'), 'type': 'restart'}],
                    files={'trading/trade_settings_paper.json': {'news_overnight': False}}))
    sun = datetime.date(2026, 11, 1)
    mon = datetime.date(2026, 11, 2)
    night_events = [
        {'at': _at(sun, '21:00:00'), 'type': 'ledger', 'path': f"trading/webull/paper/night/{sun}.jsonl",
         'records': [_ledger_rec('placed', _at(sun, '21:00:00'), intent=intent, order_id='n1')]},
        {'at': _at(sun, '21:30:00'), 'type': 'ledger', 'path': f"trading/webull/paper/night/{sun}.jsonl",
         'records': [_ledger_rec('status', _at(sun, '21:30:00'), client_order_id='o1', status='CANCELLED')]},
        {'at': _at(sun, '22:10:00'), 'type': 'touch', 'path': 'news/hot/trader_wake'},
    ]
    out.append(dict(base, name='trader_night_dst', about='the overnight session on the DST Sunday evening 20:00 -> '
                    'Monday 04:00 (news_overnight on): night slots, night fast passes while working, a news wake, '
                    'then Monday morning cycles',
                    t0=_at(sun, '19:40'), ticks=_ticks(sun, '19:40', '23:59', 1) + _ticks(mon, '00:00', '04:20', 1),
                    rules=rules, events=night_events,
                    files={'trading/trade_settings_paper.json': {'news_overnight': True}}))
    hol_eve = datetime.date(2026, 11, 25)
    out.append(dict(base, name='trader_holiday_eve', about='the night before Thanksgiving (no night session: the '
                    'morning is a holiday from the SIP manager holidays) and the holiday morning (no cycles: the '
                    'trader schedule skips the SIP manager holidays since 3522265)',
                    t0=_at(hol_eve, '19:45'), ticks=_ticks(hol_eve, '19:45', '23:59', 2)
                    + _ticks(datetime.date(2026, 11, 26), '00:00', '04:30', 2), rules=rules,
                    files={'trading/trade_settings_paper.json': {'news_overnight': True},
                           'etc/osa_sip_manager/config.json': {'holidays': ['2026-11-26']}}))
    thanks, fri = datetime.date(2026, 11, 26), datetime.date(2026, 11, 27)
    hol_ledger = f"trading/webull/paper/{fri}.jsonl"
    hol_events = [{'at': _at(thanks, '09:31:40'), 'type': 'touch', 'path': lists},     # a list on the holiday: no cycle
                  {'at': _at(fri, '09:31:40'), 'type': 'touch', 'path': lists},
                  {'at': _at(fri, '09:35:10'), 'type': 'ledger', 'path': hol_ledger,
                   'records': [_ledger_rec('placed', _at(fri, '09:35:10'), intent=intent, order_id='w1')]},
                  {'at': _at(fri, '09:41:00'), 'type': 'ledger', 'path': hol_ledger,
                   'records': [_ledger_rec('status', _at(fri, '09:41:00'), client_order_id='o1', status='FILLED',
                                           filled_qty=100, filled_price=2.5)]}]
    hol_ticks = (_ticks(thanks, '03:55', '10:30', 2) + _ticks(thanks, '15:45', '16:05', 2)
                 + _ticks(fri, '03:55', '10:30', 2) + _ticks(fri, '15:45', '16:05', 2))
    out.append(dict(base, name='trader_holiday_and_normal_day', about='Thanksgiving (in the SIP manager holidays): '
                    'no cycles, fast passes or flattens, a new list ignored; then the normal Friday after: cycles, '
                    'the new list, fast passes while held, the 15:55 flatten',
                    t0=_at(thanks, '03:55'), ticks=hol_ticks, rules=rules, events=hol_events,
                    files={'trading/trade_settings_paper.json': {'news_overnight': False},
                           # the Friday after is a normal day here (null: off the built-in early close list)
                           'etc/osa_sip_manager/config.json': {'holidays': ['2026-11-26'],
                                                               'early_closes': {'2026-11-27': None}}}))
    for name, day in (('trader_early_close_thanksgiving_friday', datetime.date(2026, 11, 27)),
                      ('trader_early_close_christmas_eve', datetime.date(2026, 12, 24))):
        led = f"trading/webull/paper/{day}.jsonl"
        ev = [{'at': _at(day, '09:31:40'), 'type': 'touch', 'path': lists},
              {'at': _at(day, '09:35:10'), 'type': 'ledger', 'path': led,
               'records': [_ledger_rec('placed', _at(day, '09:35:10'), intent=intent, order_id='w1')]},
              {'at': _at(day, '09:41:00'), 'type': 'ledger', 'path': led,
               'records': [_ledger_rec('status', _at(day, '09:41:00'), client_order_id='o1', status='FILLED',
                                       filled_qty=100, filled_price=2.5)]}]
        out.append(dict(base, name=name, about=f'{day}: a 13:00 close: cycles to 16:45, flattens at 12:55 and 16:50 '
                        '(not 15:55 / 19:50), fast passes end at 16:50',
                        t0=_at(day, '03:55'), ticks=_ticks(day, '03:55', '10:00', 2) + _ticks(day, '12:40', '20:05', 2),
                        rules=rules, events=ev,
                        files={'trading/trade_settings_paper.json': {'news_overnight': False},
                               'etc/osa_sip_manager/config.json': {'holidays': ['2026-11-26', '2026-12-25']}}))
    out.append(dict(base, name='trader_holiday_list_unreadable', about='Thanksgiving with an unreadable SIP manager '
                    'config: the weekdays decide (cycles run)',
                    t0=_at(thanks, '03:55'), ticks=_ticks(thanks, '03:55', '04:30', 2), rules=rules,
                    files={'trading/trade_settings_paper.json': {'news_overnight': False},
                           'etc/osa_sip_manager/config.json': '{"holidays": ["2026-11-26"'}))
    return out


def regression_scenarios():
    out = []
    wed = datetime.date(2026, 11, 4)
    model = 'sip'
    touch = [f'var/osa_regression/{model}/corrections.json']
    rules = [{'tag': 'fit', 'from': _at(wed, '13:00'), 'to': _at(wed, '13:06'), 'seconds': 30, 'rc': 1},
             {'tag': 'fit', 'from': _at(wed + datetime.timedelta(days=1), '02:30'),
              'to': _at(wed + datetime.timedelta(days=1), '02:40'), 'hang': True, 'ignore': [15]},
             {'tag': 'fit', 'seconds': 40, 'touch': touch}]
    learn = 'screeners/sip/validation/learning.jsonl'
    events = [{'at': _at(wed, f'{h:02d}:17:00'), 'type': 'touch', 'path': learn} for h in range(5, 21, 2)]
    events += [{'at': _at(wed, '16:44:00'), 'type': 'command', 'cmd': 'run'},
               {'at': _at(wed, '17:30:00'), 'type': 'restart'},
               {'at': _at(wed, '18:00:00'), 'type': 'command', 'cmd': 'pause'},
               {'at': _at(wed, '18:20:00'), 'type': 'command', 'cmd': 'resume'}]
    # primary_host is named: the default differs by design (osa_public's is the placeholder 'primary-host', osa_prod's
    # the production workstation's name), and the replay compares the placement logic, not the deployment default
    base = {'manager': 'regression', 'model': model, 'config': {'gate': '', 'primary_host': 'primary-host'},
            'files': {learn: '{}\n', 'screeners/sip/validation/sip_session_scores.json': '{}'}}
    out.append(dict(base, name='regression_day_and_night', about='input changes, refit_hours, a failed fit, a manual '
                    'run, a restart, pause / resume, the 02:30 nightly fit that hangs (stopped at fit_timeout_sec)',
                    t0=_at(wed, '04:00'), ticks=_ticks(wed, '04:00', '23:59', 1)
                    + _ticks(wed + datetime.timedelta(days=1), '00:00', '03:30', 1), rules=rules, events=events))
    out.append(dict(base, name='regression_backup_standby', about='the backup node with placement primary: standby, '
                    'then fitting while the DRCM failover marker exists', host='ip-172-31-46-68',
                    t0=_at(wed, '09:00'), ticks=_ticks(wed, '09:00', '11:00', 1), rules=rules))
    out.append(dict(base, name='regression_backup_failover', about='the backup with the failover marker: fits',
                    host='ip-172-31-46-68', failover_marker=True, t0=_at(wed, '09:00'),
                    ticks=_ticks(wed, '09:00', '11:00', 1), rules=rules, events=events[:3]))
    gate = dict(base['config'], gate='/fake/drtrade_node_gate.sh')
    out.append(dict(base, name='regression_backup_gate_standby', about='the backup, placement primary, no failover '
                    'marker (a planned DRCM standby of the primary): standby while the node gate refuses, fitting '
                    'while it allows (4855240), standby again; the gate asked once per decision',
                    host='ip-172-31-46-68', config=gate, t0=_at(wed, '09:00'), ticks=_ticks(wed, '09:00', '11:00', 1),
                    rules=rules, events=events[:3],
                    gate_refuse=[[_at(wed, '09:00'), _at(wed, '09:30')], [_at(wed, '10:15'), _at(wed, '11:01')]]))
    out.append(dict(base, name='regression_primary_gate_refused', about='the primary, placement primary: fits while '
                    'the node gate allows, "node gate: refused" while it refuses',
                    config=gate, t0=_at(wed, '09:00'), ticks=_ticks(wed, '09:00', '11:00', 1), rules=rules,
                    events=events[:3], gate_refuse=[[_at(wed, '09:20'), _at(wed, '09:50')]]))
    return out


# ----------------------------------------------------------------------------------------------------------------
# The news schedule: the same functions over a grid of times
# ----------------------------------------------------------------------------------------------------------------
def news_grid(workdir, days=None):
    from importlib import import_module
    news_path = os.path.join(REPO, 'python', 'osa_news')
    if news_path not in sys.path:
        sys.path.insert(0, news_path)
    root = tempfile.mkdtemp(prefix='replay_news_', dir=workdir)
    data = os.path.join(root, 'data')
    var = os.path.join(data, 'var')
    os.makedirs(os.path.join(var, 'osa_sip_manager'), exist_ok=True)
    os.makedirs(os.path.join(data, 'trading'), exist_ok=True)
    with open(os.path.join(var, 'osa_sip_manager', 'config.json'), 'w') as f:
        json.dump({'holidays': ['2026-11-26', '2026-12-25']}, f)
    with open(os.path.join(data, 'trading', 'trade_settings_paper.json'), 'w') as f:
        json.dump({'news_overnight': True}, f)
    cfgp = os.path.join(root, 'news_config.json')
    with open(cfgp, 'w') as f:
        json.dump({'holidays': ['2026-11-27']}, f)
    days = days or [datetime.date(2026, 11, d) for d in (1, 2, 4, 6, 7, 25, 26, 27)]
    times = []
    for d in days:
        t = _at(d, '00:00')
        while t < _at(d + datetime.timedelta(days=1), '00:00'):
            times.append(t + 0.5)
            t += 60
    apis = {'finviz': {'poll_sec': 120, 'slow_poll_sec': 1800}, 'sec': {'poll_sec': 60, 'slow_poll_sec': 600},
            'google': {'poll_sec': 900, 'slow_poll_sec': 3600}, 'polygon': {'poll_sec': None, 'slow_poll_sec': None},
            'yahoo': {'poll_sec': 300, 'slow_poll_sec': 240}}
    env = {'OSA_DATA': data, 'OSAvar': var, 'OSAetc': os.path.join(data, 'etc'), 'TZ': 'America/New_York'}
    res = subprocess.run([binary('news'), 'news-grid'], input=json.dumps(
        {'config': cfgp, 'var': var, 'data': data, 'times': times, 'apis': apis, 'env': env}),
        stdout=subprocess.PIPE, universal_newlines=True, env=dict(os.environ, **env), timeout=120)
    cpp = json.loads(res.stdout)
    with environ(env):
        nm = import_module('osa_news.manager')

        class Api:
            def __init__(self, name, s):
                self.NAME, self.settings = name, s
        config = nm.load_config(cfgp)
        diffs = []
        for row in cpp:
            ts = row['t']
            py = {'trading_day': nm.trading_day(config, ts), 'fast_window': nm.in_fast_window(config, ts),
                  'night': nm.in_night(config, ts), 'poll_fast': nm.poll_fast(config, ts, data)}
            iv = {}
            for name, s in apis.items():
                fast = py['poll_fast']
                i = nm.interval(Api(name, s), fast, config)
                b1 = min(i * 2 ** 1, max(config['error_backoff_max_sec'], i))
                b4 = min(i * 2 ** 4, max(config['error_backoff_max_sec'], i))
                iv[name] = [i, b1, b4]
            c = {k: row[k] for k in ('trading_day', 'fast_window', 'night', 'poll_fast')}
            if c != py or row['interval'] != iv:
                diffs.append({'t': ts, 'python': dict(py, interval=iv), 'cpp': row})
    shutil.rmtree(root, ignore_errors=True)
    return {'name': 'news_schedule_grid', 'manager': 'news', 'about': 'fast window, overnight session, holidays (both '
            'lists), the DST Sunday, intervals and backoff of 5 APIs, every minute of 8 days', 'ticks': len(cpp),
            'decisions_equal': len(cpp) - len(diffs), 'differences': diffs[:25], 'equal': not diffs,
            'starts_py': [], 'starts_cpp': [], 'signals_py': 0, 'signals_cpp': 0}


def all_scenarios(recorded=None, gainers=None):
    return sip_scenarios(recorded, gainers) + trader_scenarios() + regression_scenarios()


def summary(results):
    lines = []
    for r in results:
        starts = len(r['starts_py'])
        lines.append(f"{'EQUAL' if r['equal'] else 'DIFFER':<7} {r['name']:<28} ticks {r['ticks']:>6}, equal "
                     f"{r['decisions_equal']:>6}, starts py {starts:>4} / cpp {len(r['starts_cpp']):>4}, signals py "
                     f"{r['signals_py']} / cpp {r['signals_cpp']}"
                     + (f", fast passes {r['fast_passes']}, wake runs {r['wake_runs']}, held ticks {r['wake_held']}"
                        if r.get('fast_passes') or r.get('wake_runs') else '') + f"  {r.get('about', '')}")
        for d in r['differences'][:3]:
            lines.append(f"        first differences at {d.get('at', d.get('t'))}: python {d['python']} | cpp {d['cpp']}")
    return '\n'.join(lines)


def main(argv=None):
    p = argparse.ArgumentParser(prog='manager_replay', description='Clock replay: the Python and C++ managers side by side')
    p.add_argument('--scenario', action='append', default=[], help='run only these (name or prefix); default all')
    p.add_argument('--recorded-history', default=None,
                   help='a COPY of a SIP manager history.jsonl: also replay its last recorded weekdays')
    p.add_argument('--recorded-gainers', default=None,
                   help='a COPY of var/osa_sip/finviz_gainers: also replay each recorded day with its gainer wakes')
    p.add_argument('--out', default=None, help='write the results here (JSON)')
    p.add_argument('--workdir', default=None, help='scratch folder (default a temporary one)')
    args = p.parse_args(argv)
    os.environ['TZ'] = 'America/New_York'
    _time.tzset()
    missing = [k for k in ('sip', 'trader', 'regression', 'news') if not built(k)]
    if missing:
        print(f"ERROR - not built: {', '.join(binary(k) for k in missing)} (cmake --build cpp/build)")
        return 1
    work = args.workdir or tempfile.mkdtemp(prefix='osa_manager_replay_')
    results = []
    for sc in all_scenarios(args.recorded_history, args.recorded_gainers):
        if args.scenario and not any(sc['name'].startswith(s) for s in args.scenario):
            continue
        t = _time.time()
        r = run_scenario(sc, work)
        r['seconds'] = round(_time.time() - t, 1)
        results.append(r)
        print(summary([r]), flush=True)
    if not args.scenario or any('news'.startswith(s) or s.startswith('news') for s in args.scenario):
        r = news_grid(work)
        results.append(r)
        print(summary([r]), flush=True)
    if args.out:
        with open(args.out, 'w') as f:
            json.dump(results, f, indent=1, default=str)
    return 0 if all(r['equal'] for r in results) else 2


if __name__ == '__main__':
    sys.exit(main())
