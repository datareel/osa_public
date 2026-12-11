# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
scheduled_steps: one-shot OSA operations steps run by the system crontab (automate/osa_scheduled_steps.sh;
docs/automation/osa_scheduled_steps.md).

Why: on 11/11 an approved 03:30 paper-trading resume was lost because it lived in a chat session's in-memory
scheduler and the session restarted. A step queued here is a line in a durable file, and the every-minute cron
line runs it: nothing depends on any session staying up.

  osa_scheduled_steps.sh add --at "YYYY-MM-DD HH:MM" --step NAME [--args "..."] [--note TEXT] [--late-ok MIN]
                             [--timeout SEC] [--by NAME] [--dry-run]
  osa_scheduled_steps.sh list [--all] [--json]
  osa_scheduled_steps.sh cancel ID [--by NAME]
  osa_scheduled_steps.sh status [--json]
  osa_scheduled_steps.sh run [--dry-run]           cron, every minute

Files (the queue is DURABLE: $OSAetc is in the DRCM mirror and the backups, var/ is not):
  $OSAetc/osa_steps/steps.json              the queue (atomic replace, under the queue lock)
  $OSAetc/osa_steps/results/<id>.json|.log  each run's result (rc, start, end, status) and its stdout / stderr
  $OSAetc/osa_steps/results/<id>.summary.txt  a step's own summary (resume_paper / halt_paper write one)
  $OSAetc/osa_steps/runner.log              one line per event (added, ran, done, failed, missed, cancelled)
  $OSAetc/osa_steps/backups/                crontab backups the steps take before an edit
  $OSAvar/osa_steps/steps.lock, run.lock    the locks (node-local process state)
OSA_STEPS_DIR / OSA_STEPS_VAR / OSA_STEPS_LIBRARY override the three places (tests).

Rules:
  - a step runs ONCE: pending -> running -> done | failed. A failed step is never re-run automatically (queue
    it again by hand). A step found 'running' when no runner holds the run lock (the machine went down under it)
    is marked failed ('interrupted'), never re-run.
  - a step still pending more than GRACE_MIN (10) + its late_ok minutes past its time is NOT run late: it is
    marked 'missed' (the machine was down, cron was paused). late_ok comes from --late-ok, else the step
    script's '# STEP_LATE_OK=' line (resume_paper / halt_paper / preflight: 0, report: 30), else 0.
  - one runner at a time (run.lock, non-blocking: an overlapping minute exits at once); steps run one at a time,
    each under its timeout (--timeout, else '# STEP_TIMEOUT=', else 600 s): the whole process group gets SIGTERM,
    then SIGKILL 15 s later, and the step is failed (rc 124).
  - the DRCM node gate (DRTRADE_GATE) is asked by the wrapper before 'run': on a node it refuses (the standby)
    nothing runs and nothing is marked.

Stdlib only, Python 3.6+ (RHEL 8, 9, 10 system python3).
"""

import argparse
import datetime
import fcntl
import json
import os
import re
import shlex
import signal
import socket
import subprocess
import sys
import time

from . import trader_names     # the trader wrappers' names (old and new) in crontab lines

GRACE_MIN = 10
DEFAULT_TIMEOUT = 600
WARN_DUE_MIN = 15
STATUSES = ('pending', 'running', 'done', 'failed', 'missed', 'cancelled')
# US Eastern windows no trading switch may happen in (the opens, closes and flattens): [start, end)
NO_SWITCH = (('03:50', '04:15'), ('09:25', '09:35'), ('15:50', '16:05'), ('19:45', '20:05'))   # a normal day
RUNNER_LINE = 'osa_scheduled_steps.sh run'


def _ensure_tz():
    if not os.environ.get('TZ'):
        os.environ['TZ'] = 'America/New_York'
        time.tzset()


def repo_dir():
    return os.environ.get('OSA_PUBLIC_REPO') or os.path.expanduser('~/git/osa_public')


def data_dir():
    return os.environ.get('OSAdata') or os.environ.get('OSA_DATA') or os.path.expanduser('~/osa_data')


def steps_dir(data=None):
    if os.environ.get('OSA_STEPS_DIR'):
        return os.environ['OSA_STEPS_DIR']
    etc = os.environ.get('OSAetc') if data is None else None
    return os.path.join(etc or os.path.join(data or data_dir(), 'etc'), 'osa_steps')


def var_dir():
    if os.environ.get('OSA_STEPS_VAR'):
        return os.environ['OSA_STEPS_VAR']
    return os.path.join(os.environ.get('OSAvar') or os.path.join(data_dir(), 'var'), 'osa_steps')


def library_dir():
    return os.environ.get('OSA_STEPS_LIBRARY') or os.path.join(repo_dir(), 'automate', 'osa_steps')


def now_ts():
    """The clock; OSA_STEPS_NOW="YYYY-MM-DD HH:MM[:SS]" (US Eastern) stands in for it in the tests."""
    fake = os.environ.get('OSA_STEPS_NOW')
    if fake:
        for fmt in ('%Y-%m-%d %H:%M:%S', '%Y-%m-%d %H:%M'):
            try:
                return time.mktime(datetime.datetime.strptime(fake, fmt).timetuple())
            except ValueError:
                pass
        raise SystemExit('ERROR - OSA_STEPS_NOW is not YYYY-MM-DD HH:MM[:SS]: {}'.format(fake))
    return time.time()


def parse_at(text):
    dt = datetime.datetime.strptime(text.strip(), '%Y-%m-%d %H:%M')
    return time.mktime(dt.timetuple())


def fmt_ts(ts, seconds=False):
    if ts is None:
        return '-'
    return datetime.datetime.fromtimestamp(ts).strftime('%Y-%m-%d %H:%M' + (':%S' if seconds else ''))


def in_no_switch(ts, table=None):
    """The no-switch window ts is in ('HH:MM-HH:MM'), or ''. The windows of ts's day: the close and flatten ones
    move with an early close (market_calendar.no_switch_windows; NO_SWITCH is the normal day)."""
    t = datetime.datetime.fromtimestamp(ts)
    from . import market_calendar
    return market_calendar.in_no_switch(t.date().isoformat(), t.strftime('%H:%M'), table)


# ------------------------------------------------------------------------------------------------------------------
# the step library
# ------------------------------------------------------------------------------------------------------------------
def step_names(lib=None):
    lib = lib or library_dir()
    try:
        return sorted(f[:-3] for f in os.listdir(lib) if f.endswith('.sh') and not f.startswith('_'))
    except OSError:
        return []


def step_meta(name, lib=None):
    """The '# STEP_<KEY>=value' lines of a step script: late_ok (min), timeout (s), no_switch (0/1), about."""
    meta = {'late_ok': 0, 'timeout': DEFAULT_TIMEOUT, 'no_switch': 0, 'about': ''}
    path = os.path.join(lib or library_dir(), name + '.sh')
    try:
        with open(path, encoding='utf-8') as handle:
            for line in handle:
                m = re.match(r'^# STEP_([A-Z_]+)=(.*)$', line.rstrip('\n'))
                if not m:
                    continue
                key, value = m.group(1).lower(), m.group(2).strip()
                if key in ('late_ok', 'timeout', 'no_switch'):
                    try:
                        meta[key] = int(value)
                    except ValueError:
                        pass
                elif key == 'about':
                    meta['about'] = value
    except OSError:
        return None
    return meta


# ------------------------------------------------------------------------------------------------------------------
# the queue
# ------------------------------------------------------------------------------------------------------------------
class Locked:
    """flock on a file in $OSAvar/osa_steps (blocking for the queue, non-blocking for the run)."""

    def __init__(self, name, block=True):
        self.path = os.path.join(var_dir(), name)
        self.block = block
        self.handle = None

    def __enter__(self):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        self.handle = open(self.path, 'a+')
        try:
            fcntl.flock(self.handle, fcntl.LOCK_EX | (0 if self.block else fcntl.LOCK_NB))
        except OSError:
            self.handle.close()
            self.handle = None
            return None
        self.handle.seek(0)
        self.handle.truncate()
        self.handle.write('{} {}\n'.format(os.getpid(), fmt_ts(time.time(), True)))
        self.handle.flush()
        return self

    def __exit__(self, *exc):
        if self.handle is not None:
            fcntl.flock(self.handle, fcntl.LOCK_UN)
            self.handle.close()
        return False


def queue_path(sdir=None):
    return os.path.join(sdir or steps_dir(), 'steps.json')


def load_queue(sdir=None):
    """The queue ({'version', 'next_id', 'steps'}); an empty one when there is no file. Raises ValueError on a
    file that is not a queue (never overwritten silently)."""
    path = queue_path(sdir)
    try:
        with open(path, encoding='utf-8') as handle:
            q = json.load(handle)
    except FileNotFoundError:
        return {'version': 1, 'next_id': 1, 'steps': []}
    if not isinstance(q, dict) or not isinstance(q.get('steps'), list):
        raise ValueError('{} is not a steps queue'.format(path))
    q.setdefault('next_id', 1 + max([int(s.get('id', 0)) for s in q['steps']] or [0]))
    return q


def write_json(path, data):
    """Atomic: a temp file in the same folder, fsync, rename."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = '{}.tmp.{}'.format(path, os.getpid())
    with open(tmp, 'w', encoding='utf-8') as handle:
        json.dump(data, handle, indent=1, sort_keys=False)
        handle.write('\n')
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, path)


def save_queue(q, sdir=None):
    write_json(queue_path(sdir), q)


def event(text, sdir=None):
    """One line in the durable runner log, and on stdout (the cron log)."""
    line = '{} {}'.format(fmt_ts(now_ts(), True), text)
    print(line)
    try:
        os.makedirs(sdir or steps_dir(), exist_ok=True)
        with open(os.path.join(sdir or steps_dir(), 'runner.log'), 'a', encoding='utf-8') as handle:
            handle.write(line + '\n')
    except OSError:
        pass


def find(q, sid):
    for s in q['steps']:
        if str(s.get('id')) == str(sid):
            return s
    return None


def who():
    return os.environ.get('OSA_STEPS_BY') or os.environ.get('SUDO_USER') or os.environ.get('USER') or 'unknown'


# ------------------------------------------------------------------------------------------------------------------
# commands
# ------------------------------------------------------------------------------------------------------------------
def cmd_add(args):
    _ensure_tz()
    names = step_names()
    if args.step not in names:
        print('ERROR - no step {} in {} (steps: {})'.format(args.step, library_dir(), ', '.join(names) or 'none'))
        return 64
    try:
        ts = parse_at(args.at)
    except ValueError:
        print('ERROR - --at must be "YYYY-MM-DD HH:MM" (US Eastern): {}'.format(args.at))
        return 64
    meta = step_meta(args.step)
    now = now_ts()
    if ts < now - 60:
        print('ERROR - {} is in the past (now {}); a step is never queued to run late'.format(args.at, fmt_ts(now)))
        return 1
    window = in_no_switch(ts)
    if meta['no_switch'] and window:
        print('ERROR - {} at {} is inside the no-switch window {} ET; the step would refuse. Pick another time.'
              .format(args.step, args.at, window))
        return 1
    try:
        step_args = shlex.split(args.args or '')
    except ValueError as error:
        print('ERROR - --args: {}'.format(error))
        return 64
    if '--dry-run' in step_args:
        print('NOTE  - the step gets --dry-run: it will only show what it would do')
    record = {'id': None, 'time': fmt_ts(ts), 'ts': ts, 'step': args.step, 'args': step_args,
              'note': args.note or '', 'added_by': args.by or who(), 'added': fmt_ts(now, True),
              'late_ok': args.late_ok if args.late_ok is not None else meta['late_ok'],
              'timeout': args.timeout if args.timeout is not None else meta['timeout'],
              'status': 'pending'}
    with Locked('steps.lock'):
        try:
            q = load_queue()
        except ValueError as error:
            print('ERROR - {}'.format(error))
            return 1
        dup = [s for s in q['steps'] if s['status'] == 'pending' and s['step'] == args.step
               and abs(s['ts'] - ts) < 60 and s.get('args') == step_args]
        if dup and not args.allow_duplicate:
            print('ERROR - the same step is already queued: id {} at {} (--allow-duplicate to add it anyway)'
                  .format(dup[0]['id'], dup[0]['time']))
            return 1
        record['id'] = q['next_id']
        if args.dry_run:
            print('DRY RUN - would queue:')
            print(json.dumps(record, indent=1))
            return 0
        q['next_id'] += 1
        q['steps'].append(record)
        save_queue(q)
    event('added {} {} at {} ET by {}{}{}'.format(record['id'], args.step, record['time'], record['added_by'],
                                                  (' args ' + ' '.join(step_args)) if step_args else '',
                                                  (' note: ' + record['note']) if record['note'] else ''))
    print('queued step {}: {} at {} ET (missed if not started by {} ET)'.format(
        record['id'], args.step, record['time'], fmt_ts(ts + 60 * (GRACE_MIN + record['late_ok']))))
    return 0


def cmd_cancel(args):
    with Locked('steps.lock'):
        try:
            q = load_queue()
        except ValueError as error:
            print('ERROR - {}'.format(error))
            return 1
        s = find(q, args.id)
        if s is None:
            print('ERROR - no step {}'.format(args.id))
            return 1
        if s['status'] != 'pending':
            print('ERROR - step {} is {}: only a pending step can be cancelled'.format(args.id, s['status']))
            return 1
        s['status'] = 'cancelled'
        s['cancelled'] = fmt_ts(now_ts(), True)
        s['cancelled_by'] = args.by or who()
        save_queue(q)
    event('cancelled {} {} (was at {}) by {}'.format(s['id'], s['step'], s['time'], s['cancelled_by']))
    return 0


def print_table(steps, out=sys.stdout):
    out.write('{:>4}  {:<16}  {:<13}  {:<9}  {:<10}  {}\n'.format('ID', 'TIME (ET)', 'STEP', 'STATUS', 'BY', 'ARGS / NOTE'))
    for s in steps:
        extra = ' '.join(s.get('args') or [])
        if s.get('note'):
            extra = (extra + '  # ' if extra else '# ') + s['note']
        if s.get('reason'):
            extra += '  [{}]'.format(s['reason'])
        out.write('{:>4}  {:<16}  {:<13}  {:<9}  {:<10}  {}\n'.format(
            s['id'], s['time'], s['step'], s['status'], (s.get('added_by') or '')[:10], extra))
    if not steps:
        out.write('(no steps)\n')


def cmd_list(args):
    try:
        q = load_queue()
    except ValueError as error:
        print('ERROR - {}'.format(error))
        return 1
    now = now_ts()
    steps = q['steps'] if args.all else [s for s in q['steps'] if s['status'] in ('pending', 'running')
                                         or s['ts'] >= now - 7 * 86400]
    steps = sorted(steps, key=lambda s: (s['ts'], s['id']))
    if args.json:
        print(json.dumps(steps, indent=1))
    else:
        print_table(steps)
    return 0


def read_crontab():
    try:
        return subprocess.run(['crontab', '-l'], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              universal_newlines=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return None


def runner_line_active(crontab_text):
    return any(RUNNER_LINE in line and not line.lstrip().startswith('#') for line in crontab_text.splitlines())


def preconditions(s, crontab_text, data, now):
    """What looks wrong for a step about to run (shown as a WARN by osa_ctl check within 15 minutes)."""
    problems = []
    meta = step_meta(s['step'])
    if meta is None:
        return ['the step script {}.sh is not in {}'.format(s['step'], library_dir())]
    window = in_no_switch(s['ts'])
    if meta['no_switch'] and window:
        problems.append('its time is inside the no-switch window {} (it will refuse)'.format(window))
    if os.path.exists(os.path.join(os.environ.get('OSAvar') or os.path.join(data, 'var'), 'osa_update', 'paused')):
        problems.append('osa_update.sh has cron paused (the runner line will not run)')
    if crontab_text is not None:
        if not runner_line_active(crontab_text):
            problems.append('no active "{}" crontab line'.format(RUNNER_LINE))
        args = s.get('args') or []
        tag = args[args.index('--tag') + 1] if '--tag' in args and args.index('--tag') + 1 < len(args) else 'all'
        halt_re = re.compile(r'^#HALT_{}# '.format('[A-Za-z0-9_]+' if tag == 'all' else re.escape(tag)))
        halted = [l for l in crontab_text.splitlines() if halt_re.match(l)]
        if s['step'] == 'resume_paper' and not halted:
            problems.append('no #HALT_{}# crontab line to remove (already resumed?)'.format(
                '<tag>' if tag == 'all' else tag))
        if s['step'] == 'halt_paper' and not any(
                trader_names.trader_manager_line(l) and '--mode paper ensure' in l and not l.lstrip().startswith('#')
                for l in crontab_text.splitlines()):
            problems.append('no active paper trader ensure line to halt (already halted?)')
    return problems


def status_rows(now=None, crontab_text=None, data=None):
    """[(level PASS | WARN | FAIL | INFO, name, detail)] for osa_ctl.sh check and the process checker."""
    _ensure_tz()
    now = now if now is not None else now_ts()
    data = data or data_dir()
    sdir = steps_dir(data if not os.environ.get('OSAetc') else None)
    rows = []
    try:
        q = load_queue(sdir)
    except (ValueError, OSError) as error:
        return [('WARN', 'scheduled steps: queue not readable', str(error))]
    pending = sorted((s for s in q['steps'] if s['status'] == 'pending'), key=lambda s: s['ts'])
    for s in pending:
        mins = (s['ts'] - now) / 60.0
        when = 'in {:.0f} min'.format(mins) if mins >= 0 else '{:.0f} min late'.format(-mins)
        rows.append(('INFO', 'scheduled step {} {} at {} ET ({})'.format(s['id'], s['step'], s['time'], when),
                     s.get('note') or ''))
        if mins <= WARN_DUE_MIN:
            problems = preconditions(s, crontab_text, data, now)
            if problems:
                rows.append(('WARN', 'scheduled step {} {} due {}: preconditions'.format(s['id'], s['step'], when),
                             '; '.join(problems)))
    if pending and crontab_text is not None and not runner_line_active(crontab_text):
        rows.append(('WARN', 'scheduled steps: {} pending, no active "{}" crontab line'.format(len(pending), RUNNER_LINE),
                     'nothing will run them: merge automate/osa_models_prod2.crontab (osa_update.sh --crontab)'))
    for s in q['steps']:
        if s['status'] == 'running':
            started = s.get('start_ts') or s['ts']
            if now - started > int(s.get('timeout') or DEFAULT_TIMEOUT) + 300:
                rows.append(('WARN', 'scheduled step {} {} running for {:.0f} min'.format(
                    s['id'], s['step'], (now - started) / 60.0), 'past its timeout: a stuck runner?'))
    bad = [s for s in q['steps'] if s['status'] in ('missed', 'failed')
           and (s.get('end_ts') or s['ts']) >= now - 86400]
    for s in sorted(bad, key=lambda s: s['ts']):
        rows.append(('FAIL', 'scheduled step {} {} {} (at {} ET)'.format(s['id'], s['step'], s['status'], s['time']),
                     '{} - {}'.format(s.get('reason') or '', os.path.join(sdir, 'results', '{}.log'.format(s['id'])))))
    if not bad:
        rows.append(('PASS', 'scheduled steps: none missed or failed in 24 h',
                     '{} pending'.format(len(pending))))
    return rows


def cmd_status(args):
    _ensure_tz()
    now = now_ts()
    try:
        q = load_queue()
    except ValueError as error:
        print('ERROR - {}'.format(error))
        return 1
    rows = status_rows(now, read_crontab())
    pending = sorted((s for s in q['steps'] if s['status'] == 'pending'), key=lambda s: s['ts'])
    recent = sorted((s for s in q['steps'] if s['status'] != 'pending' and s['ts'] >= now - 86400),
                    key=lambda s: s['ts'])
    if args.json:
        print(json.dumps({'now': fmt_ts(now, True), 'dir': steps_dir(), 'pending': pending, 'last_24h': recent,
                          'rows': [{'level': a, 'check': b, 'detail': c} for a, b, c in rows]}, indent=1))
    else:
        print('queue {} (now {} ET)'.format(queue_path(), fmt_ts(now, True)))
        print('-- pending')
        print_table(pending)
        print('-- last 24 h')
        print_table(recent)
        print('-- check')
        for a, b, c in rows:
            print('{:<4}  {}{}'.format(a, b, (': ' + c) if c and a in ('WARN', 'FAIL') else ''))
    return 1 if any(r[0] in ('WARN', 'FAIL') for r in rows) else 0


def _kill_group(proc):
    for sig, wait in ((signal.SIGTERM, 15), (signal.SIGKILL, 5)):
        try:
            os.killpg(proc.pid, sig)
        except OSError:
            pass
        try:
            proc.wait(timeout=wait)
            return
        except subprocess.TimeoutExpired:
            continue


def execute(s, sdir):
    """Runs one step (already marked running). Returns (rc, status, reason, start, end)."""
    script = os.path.join(library_dir(), s['step'] + '.sh')
    results = os.path.join(sdir, 'results')
    os.makedirs(results, exist_ok=True)
    log_path = os.path.join(results, '{}.log'.format(s['id']))
    env = dict(os.environ, OSA_STEP_ID=str(s['id']), OSA_STEP_NAME=s['step'], OSA_STEP_RESULTS=results,
               OSA_STEP_TIME=s['time'])
    start = time.time()
    timeout = int(s.get('timeout') or DEFAULT_TIMEOUT)
    with open(log_path, 'a', encoding='utf-8') as log:
        log.write('=== step {} {} {} (queued for {} ET by {}) start {} timeout {} s\n'.format(
            s['id'], s['step'], ' '.join(s.get('args') or []), s['time'], s.get('added_by'),
            fmt_ts(start, True), timeout))
        log.flush()
        if not os.path.isfile(script):
            log.write('ERROR - no step script {}\n'.format(script))
            return 127, 'failed', 'no step script', start, time.time()
        try:
            proc = subprocess.Popen(['bash', script] + list(s.get('args') or []), stdout=log,
                                    stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, env=env,
                                    start_new_session=True)
        except OSError as error:
            log.write('ERROR - cannot start {}: {}\n'.format(script, error))
            return 126, 'failed', 'cannot start: {}'.format(error), start, time.time()
        try:
            rc = proc.wait(timeout=timeout)
            reason = '' if rc == 0 else 'exit {}'.format(rc)
        except subprocess.TimeoutExpired:
            _kill_group(proc)
            rc, reason = 124, 'timeout after {} s'.format(timeout)
        end = time.time()
        log.write('=== step {} end {} rc {} ({:.0f} s)\n'.format(s['id'], fmt_ts(end, True), rc, end - start))
    return rc, ('done' if rc == 0 else 'failed'), reason, start, end


def write_result(s, sdir, rc, start, end):
    results = os.path.join(sdir, 'results')
    summary = None
    try:
        with open(os.path.join(results, '{}.summary.txt'.format(s['id'])), encoding='utf-8') as handle:
            summary = handle.read()
    except OSError:
        pass
    write_json(os.path.join(results, '{}.json'.format(s['id'])), {
        'id': s['id'], 'step': s['step'], 'args': s.get('args') or [], 'time': s['time'], 'note': s.get('note', ''),
        'added_by': s.get('added_by'), 'status': s['status'], 'reason': s.get('reason', ''), 'rc': rc,
        'start': fmt_ts(start, True) if start else None, 'end': fmt_ts(end, True) if end else None,
        'host': socket.gethostname().split('.')[0], 'log': os.path.join(results, '{}.log'.format(s['id'])),
        'summary': summary})


def cmd_run(args):
    _ensure_tz()
    sdir = steps_dir()
    with Locked('run.lock', block=False) as held:
        if held is None:
            print('{} another runner holds {}: nothing done this minute'.format(
                fmt_ts(now_ts(), True), os.path.join(var_dir(), 'run.lock')))
            return 0
        failures = 0
        done_ids = set()
        while True:
            now = now_ts()
            with Locked('steps.lock'):
                try:
                    q = load_queue(sdir)
                except ValueError as error:
                    print('ERROR - {}'.format(error))
                    return 1
                changed = False
                for s in q['steps']:
                    if s['status'] == 'running' and not args.dry_run:
                        # we hold the run lock, so no runner is running it: the machine or the runner died under it
                        s['status'], s['reason'] = 'failed', 'interrupted (the runner stopped while it ran; not re-run)'
                        s['end'], s['end_ts'] = fmt_ts(now, True), now
                        write_result(s, sdir, None, s.get('start_ts'), now)
                        event('failed {} {}: {}'.format(s['id'], s['step'], s['reason']), sdir)
                        changed = True
                        failures += 1
                due = []
                for s in sorted(q['steps'], key=lambda s: (s['ts'], s['id'])):
                    if s['status'] != 'pending' or s['ts'] > now or s['id'] in done_ids:
                        continue
                    late_min = (now - s['ts']) / 60.0
                    allowed = GRACE_MIN + int(s.get('late_ok') or 0)
                    if late_min > allowed:
                        if args.dry_run:
                            print('DRY RUN - would mark step {} {} (at {}) missed: {:.0f} min late, window {} min'
                                  .format(s['id'], s['step'], s['time'], late_min, allowed))
                            continue
                        s['status'] = 'missed'
                        s['reason'] = 'not started within {} min of {} ET ({:.0f} min late): not run late'.format(
                            allowed, s['time'], late_min)
                        s['end'], s['end_ts'] = fmt_ts(now, True), now
                        write_result(s, sdir, None, None, None)
                        event('missed {} {}: {}'.format(s['id'], s['step'], s['reason']), sdir)
                        changed = True
                        failures += 1
                    else:
                        due.append(s)
                if args.dry_run:
                    for s in due:
                        print('DRY RUN - would run step {} {} {} (at {} ET, {:.0f} min late, timeout {} s)'.format(
                            s['id'], s['step'], ' '.join(s.get('args') or []), s['time'], (now - s['ts']) / 60.0,
                            s.get('timeout')))
                    if not due:
                        print('DRY RUN - no step due at {} ET'.format(fmt_ts(now)))
                    return 0
                step = due[0] if due else None
                if step is not None:
                    step['status'] = 'running'
                    step['start'], step['start_ts'] = fmt_ts(now, True), now
                    step['pid'], step['host'] = os.getpid(), socket.gethostname().split('.')[0]
                    changed = True
                if changed:
                    save_queue(q, sdir)
            if step is None:
                return 1 if failures else 0
            event('running {} {} {} (queued for {} ET by {})'.format(
                step['id'], step['step'], ' '.join(step.get('args') or []), step['time'], step.get('added_by')), sdir)
            rc, status, reason, start, end = execute(step, sdir)
            done_ids.add(step['id'])
            with Locked('steps.lock'):
                q = load_queue(sdir)
                s = find(q, step['id'])
                s['status'], s['reason'], s['rc'] = status, reason, rc
                s['end'], s['end_ts'] = fmt_ts(end, True), end
                s.pop('pid', None)
                save_queue(q, sdir)
            write_result(s, sdir, rc, start, end)
            event('{} {} {} rc {} ({:.0f} s){}'.format(status, s['id'], s['step'], rc, end - start,
                                                      (': ' + reason) if reason else ''), sdir)
            if status != 'done':
                failures += 1


def build_parser():
    p = argparse.ArgumentParser(prog='osa_scheduled_steps.sh', description='One-shot OSA operations steps (cron).')
    sub = p.add_subparsers(dest='cmd')
    a = sub.add_parser('add', help='queue a step')
    a.add_argument('--at', required=True, help='"YYYY-MM-DD HH:MM" US Eastern')
    a.add_argument('--step', required=True)
    a.add_argument('--args', default='', help='the step\'s arguments, one string (shell words)')
    a.add_argument('--note', default='')
    a.add_argument('--by', default='')
    a.add_argument('--late-ok', type=int, default=None, help='minutes it may start late beyond the 10 min grace')
    a.add_argument('--timeout', type=int, default=None, help='seconds')
    a.add_argument('--allow-duplicate', action='store_true')
    a.add_argument('--dry-run', action='store_true')
    l = sub.add_parser('list')
    l.add_argument('--all', action='store_true')
    l.add_argument('--json', action='store_true')
    c = sub.add_parser('cancel')
    c.add_argument('id')
    c.add_argument('--by', default='')
    s = sub.add_parser('status')
    s.add_argument('--json', action='store_true')
    r = sub.add_parser('run')
    r.add_argument('--dry-run', action='store_true')
    sub.add_parser('steps', help='the step library')
    return p


def main(argv=None):
    _ensure_tz()
    try:
        args = build_parser().parse_args(argv)
    except SystemExit as e:
        return 64 if e.code else 0
    if args.cmd == 'add':
        return cmd_add(args)
    if args.cmd == 'list':
        return cmd_list(args)
    if args.cmd == 'cancel':
        return cmd_cancel(args)
    if args.cmd == 'status':
        return cmd_status(args)
    if args.cmd == 'run':
        return cmd_run(args)
    if args.cmd == 'steps':
        for n in step_names():
            m = step_meta(n)
            print('{:<14} late_ok {:>3} min  timeout {:>5} s  {}{}'.format(
                n, m['late_ok'], m['timeout'], 'no-switch windows  ' if m['no_switch'] else '', m['about']))
        return 0
    build_parser().print_help()
    return 64


if __name__ == '__main__':
    sys.exit(main())
