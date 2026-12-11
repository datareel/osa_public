# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Making a dev core the production core now, at the weekend or at a set time: the Python twin of osa_prod's
cpp/osa_cores/promote.h (registry.py main: promote --when, promotions, promote-cancel, promote-due).

  registry.py promote NAME --when now|weekend|"YYYY-MM-DD HH:MM" [--force] [--note TEXT] [--dry-run] [--skip-cpp-check]
  registry.py promotions                         the requests (pending, done, failed, cancelled, replaced)
  registry.py promote-cancel [NAME]              drop a pending request
  registry.py promote-due                        cron every minute: carry out a pending request whose time came

A request is kept in DEV's $OSA_DEV_DATA/cores/promotions.json. "weekend" = the coming Friday 20:05 ET (now when it is already
the weekend: Friday from 20:00, Saturday, Sunday). A promotion, when it runs:
  1. checks: a known core, valid as production; production flat today (no shares held, no working orders in the
     main root's ledgers) unless --force; never in the no-switch windows 03:50-04:15, 09:25-09:35, 15:50-16:05,
     19:45-20:05 (a scheduled one waits for the window to pass; up to 60 minutes late, then failed)
  2. stops the candidate's own SIP and virtual trader managers (production's keep running: no restart)
  3. carries the settings over (every replaced file kept as .bak_<stamp>):
       main trading/trade_settings_paper.json   -> cores/<old>/trading/  (the old production keeps its own)
       cores/<new>/trading/trade_settings_paper.json -> main trading/
       main var/osa_core_engine/main/params.json -> cores/<old>/var/osa_core_engine/<old>/params.json
       cores/<new>/var/osa_core_engine/<new>/params.json -> main (only when the candidate has its own)
       cores/<new>/core.json: role production, run_mode paper, data_mode independent (its options stay)
       cores/<old>/core.json: role dev, run_mode virtual, data_mode shadow, this node; var/managers.cpp
     the live settings (trade_settings_live.json) and the data (lists, ledgers, accounts) stay where they are
  4. switches the registry (registry.set_production: history time, from, to, forced, user, note)
  5. nothing restarts: the next trader command reads the new trade settings, the next SIP run the new core's options

DEV differences: DEV's cores, requests and lock are under $OSA_DEV_DATA/cores (registry.cores_dir), and "main" in
step 3 is DEV's own main root, $OSA_DEV_DATA (12/04/2026): the settings are carried there, never into production's
main root (production's files are only read when DEV has none of its own); the log is $OSA_DEV_DATA/logs. The
manager scripts are DEV's (automate/osa_sip_manager.sh, osa_trader_manager.sh;
OSA_CORE_SCRIPTS names another folder, as in PROD), and a core whose runs C++ will publish passes
runner.promote_check when the request is made (--skip-cpp-check skips it; registry.py main does that check).
OSA_CORE_TEST_NOW="YYYY-MM-DD HH:MM" (US Eastern) sets the clock, for tests only (as PROD).
Standard library only.
"""

import datetime
import fcntl
import json
import os
import re
import socket
import subprocess
import time

from . import registry
from .registry import CoreError

PROMOTIONS_FILE = 'promotions.json'
LOCK_FILE = 'promotions.lock'
WAIT_LIMIT_SEC = 3600            # a due request waits up to an hour for a flat production / a window to pass
KEEP = 50
# the no-switch windows on weekdays (minutes after midnight, US Eastern) and their names
NO_SWITCH = ((230, 255, '03:50-04:15 (the 04:00 runs)'), (565, 575, '09:25-09:35 (the open)'),
             (950, 965, '15:50-16:05 (the close and the 15:55 flatten)'),
             (1185, 1205, '19:45-20:05 (the 19:50 flatten)'))
WHEN_RE = re.compile(r'^(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2})$')


def _eastern():
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo('America/New_York')
    except ImportError:          # Python 3.6-3.8: the wrappers export TZ=America/New_York (naive local times)
        return None


def eastern_at(y, mo, d, h, mi):
    tz = _eastern()
    return datetime.datetime(y, mo, d, h, mi, tzinfo=tz) if tz else datetime.datetime(y, mo, d, h, mi)


def eastern_now(env=None):
    """Now in US Eastern; OSA_CORE_TEST_NOW = "YYYY-MM-DD HH:MM" (tests only) sets the clock."""
    env = os.environ if env is None else env
    tn = env.get('OSA_CORE_TEST_NOW')
    if tn:
        try:
            t = datetime.datetime.strptime(tn.strip(), '%Y-%m-%d %H:%M')
            return eastern_at(t.year, t.month, t.day, t.hour, t.minute)
        except ValueError:
            pass
    return registry.eastern_now()


def iso(t):
    """The time as PROD's Eastern::iso(false): seconds, with the offset."""
    return t.replace(microsecond=0).isoformat()


def epoch(t):
    return t.timestamp()


def promotions_path(main):
    return os.path.join(registry.cores_dir(main), PROMOTIONS_FILE)


def load_promotions(main):
    """The requests: [] when there is no file or it can't be read (as PROD)."""
    path = promotions_path(main)
    try:
        with open(path) as f:
            data = json.load(f)
    except (OSError, ValueError):
        return []
    return data if isinstance(data, list) else []


def save_promotions(main, data):
    os.makedirs(registry.check_dev_write(registry.cores_dir(main)), exist_ok=True)
    registry._atomic_write(promotions_path(main), json.dumps(data, indent=1, sort_keys=True) + '\n')


def when_at(when, now):
    """--when now | immediate | weekend | "YYYY-MM-DD HH:MM" (US Eastern) -> the time it runs at."""
    if when in ('now', 'immediate'):
        return now
    if when == 'weekend':
        wd = now.weekday()                       # Monday 0 .. Friday 4, Saturday 5, Sunday 6
        if wd >= 5 or (wd == 4 and now.hour >= 20):
            return now                           # already the weekend
        fri = now.date() + datetime.timedelta(days=4 - wd)
        return eastern_at(fri.year, fri.month, fri.day, 20, 5)
    m = WHEN_RE.match(when or '')
    try:
        at = eastern_at(*(int(x) for x in m.groups())) if m else None
    except ValueError:
        at = None
    if at is None:
        raise CoreError('--when takes now, weekend or "YYYY-MM-DD HH:MM" (US Eastern), not {!r}'.format(when))
    if epoch(at) < epoch(now) - 60:
        raise CoreError("--when {} is in the past".format(when))
    return at


def no_switch_window(t):
    """'' outside the no-switch windows (weekdays), else which one."""
    if t.weekday() >= 5:
        return ''
    m = t.hour * 60 + t.minute
    for lo, hi, name in NO_SWITCH:
        if lo <= m < hi:
            return name
    return ''


def short_host(env=None):
    env = os.environ if env is None else env
    return (env.get('DRTRADE_GATE_HOST') or socket.gethostname()).split('.')[0]


def logs_file(main, env=None):
    """DEV's $OSA_DEV_DATA/logs/osa_core_promote.log (never the main root's logs)."""
    logs = registry.check_dev_write(os.path.join(registry.dev_data_dir(env), 'logs'), env)
    os.makedirs(logs, exist_ok=True)
    return os.path.join(logs, 'osa_core_promote.log')


def scripts_dir(env=None):
    """The folder of the manager scripts: OSA_CORE_SCRIPTS, else this repository's automate/."""
    env = os.environ if env is None else env
    here = os.path.dirname(os.path.abspath(__file__))
    return env.get('OSA_CORE_SCRIPTS') or os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(
        os.path.dirname(here)))), 'automate')


def run_child(argv, log, limit_sec=300, env=None):
    """argv with its output appended to log, waited for (limit_sec); the exit code (-1 when it could not run or
    ran past the limit)."""
    try:
        with open(log, 'a') as out:
            return subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                                  timeout=limit_sec, env=None if env is None else dict(env)).returncode
    except (OSError, subprocess.SubprocessError):
        return -1


def _read_text(path):
    with open(path) as f:
        return f.read()


def _remember(undo, path):
    """undo: a list of (path, the text before or None when it did not exist) for rollback()."""
    if undo is not None:
        undo.append((path, _read_text(path) if os.path.exists(path) else None))


def rollback(undo, notes):
    """Put every file in undo back as it was (newest first): a promotion that fails part way leaves nothing half
    applied (review dev.md 6). Returns how many files could not be put back."""
    bad = 0
    for path, before in reversed(undo):
        try:
            if before is None:
                if os.path.exists(path):
                    os.remove(path)
            else:
                registry._atomic_write(path, before)
            notes.append('rolled back {}'.format(path))
        except OSError as error:
            bad += 1
            notes.append('ROLLBACK FAILED for {}: {}'.format(path, error))
    return bad


def carry(src, dst, stamp, notes, undo=None):
    """Copy src over dst (dst kept as .bak_<stamp> when it exists); False when src is missing."""
    if not os.path.exists(src):
        return False
    registry.check_dev_write(dst)
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    _remember(undo, dst)
    if os.path.exists(dst):
        registry._atomic_write(dst + '.bak_' + stamp, _read_text(dst))
        notes.append('kept {}.bak_{}'.format(dst, stamp))
    registry._atomic_write(dst, _read_text(src))
    notes.append('copied {} -> {}'.format(src, dst))
    return True


def rewrite_manifest(main, name, changes, stamp, notes, undo=None):
    path = registry.manifest_path(main, name)
    _remember(undo, path)
    m = {}
    if os.path.exists(path):
        m = registry._read_json(path)
        if not isinstance(m, dict):
            m = {}
        registry._atomic_write(path + '.bak_' + stamp, _read_text(path))
    m['name'] = name
    m.update(changes)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    registry._atomic_write(path, json.dumps(m, indent=2, sort_keys=True) + '\n')
    notes.append('core.json of {}: {}'.format(name, json.dumps(changes, sort_keys=True)))


class PromoteResult(object):
    def __init__(self):
        self.done, self.retry, self.notes, self.why = False, False, [], ''


def run_promotion(main, name, force, note, scripts, log, now, dry=False, env=None):
    """Carry out a promotion now (the steps in the module docstring)."""
    r = PromoteResult()
    registry.check_name(name)
    reg = registry.load_registry(main)
    if name not in reg['cores']:
        r.why = 'unknown core {!r}'.format(name)
        return r
    old = reg['production']
    if name == old:
        r.why = '{} is already the production core'.format(name)
        return r
    try:
        registry.load_manifest(main, name, True)
    except CoreError as error:
        r.why = 'not valid as production: {}'.format(error)
        return r
    w = no_switch_window(now)
    if w:
        r.why, r.retry = 'inside the no-switch window ' + w, True
        return r
    open_now = registry.open_trading(main, now.date())
    if open_now and not force:
        r.why = ('the production root still trades today: ' + '; '.join('{}/{} {}'.format(*o) for o in open_now)
                 + ' (--force promotes anyway)')
        r.retry = True
        return r
    if dry:
        r.done = True
        r.notes.append('dry run: promote {} (production {}) would run now'.format(name, old))
        return r
    stamp = now.strftime('%Y%m%d_%H%M%S')

    def sh(argv):
        rc = run_child(argv, log, env=env)
        r.notes.append('{} {}: exit {}'.format(os.path.basename(argv[0]), ' '.join(argv[1:]), rc))
        return rc

    # 2. the candidate's own managers end (its SIP manager and both trader managers: a dev core with its own
    # paper account runs a paper one too); production's keep running (what they read is settings). A stop that
    # fails stops the promotion before anything changes (retried while the request may wait)
    failed = []
    for argv in ([os.path.join(scripts, 'osa_sip_manager.sh'), '--core', name, 'stop', '--wait', '120'],
                 [os.path.join(scripts, 'osa_trader_manager.sh'), '--core', name, '--mode', 'virtual', 'stop',
                  '--wait', '120'],
                 [os.path.join(scripts, 'osa_trader_manager.sh'), '--core', name, '--mode', 'paper', 'stop',
                  '--wait', '120']):
        if sh(argv) != 0:
            failed.append(' '.join(os.path.basename(a) if i == 0 else a for i, a in enumerate(argv)))
    if failed:
        r.why = "the candidate's managers did not all stop ({}): nothing changed".format('; '.join(failed))
        r.retry = True
        return r
    # 3. the settings; any error before the registry switch puts every file back (rollback) and fails the promotion
    undo = []
    try:
        cores = registry.cores_dir(main, env)
        newroot, oldroot = os.path.join(cores, name), os.path.join(cores, old)
        home = registry.dev_data_dir(env)       # DEV's own main root: production's main root is never written

        def main_file(rel):                     # DEV's main copy, else production's (read only)
            mine = os.path.join(home, rel)
            return mine if os.path.exists(mine) else os.path.join(main, rel)
        paper = os.path.join('trading', 'trade_settings_paper.json')
        params = os.path.join('var', 'osa_core_engine', 'main', 'params.json')
        carry(main_file(paper), os.path.join(oldroot, paper), stamp, r.notes, undo)
        carry(os.path.join(newroot, paper), os.path.join(home, paper), stamp, r.notes, undo)
        carry(main_file(params),
              os.path.join(oldroot, 'var', 'osa_core_engine', old, 'params.json'), stamp, r.notes, undo)
        if not carry(os.path.join(newroot, 'var', 'osa_core_engine', name, 'params.json'),
                     os.path.join(home, params), stamp, r.notes, undo):
            r.notes.append("model params: {} has none of its own, production's stay".format(name))
        rewrite_manifest(main, name, {'role': 'production', 'run_mode': 'paper', 'data_mode': 'independent'}, stamp,
                         r.notes, undo)
        rewrite_manifest(main, old, {'role': 'dev', 'run_mode': 'virtual', 'data_mode': 'shadow',
                                     'node': short_host(env)}, stamp, r.notes, undo)
        os.makedirs(os.path.join(oldroot, 'var'), exist_ok=True)
        marker = os.path.join(oldroot, 'var', 'managers.cpp')
        _remember(undo, marker)
        registry._atomic_write(marker, 'promoted away from production {}\n'.format(iso(now)))
        # 4. the registry
        _old, messages = registry.set_production(main, name, now=now, force=True, note=note)
    except Exception as error:          # noqa: BLE001 - disk full, permissions, a bad file: undo, then fail
        bad = rollback(undo, r.notes)
        r.why = 'failed while applying the settings ({}: {}); {}'.format(
            type(error).__name__, error, 'rolled back, production stays {}'.format(old) if not bad else
            '{} file(s) could NOT be rolled back (see the notes)'.format(bad))
        return r
    r.notes.extend(messages)
    r.done = True
    return r


class PromotionLock(object):
    """cores/promotions.lock for a promote / promote-due / promote-cancel / registry-switch run (a second one waits
    up to 300 s; promote-due never waits: the next minute's run tries again)."""

    def __init__(self, main, tries=600, pause=0.5):
        self.main, self.tries, self.pause, self.fd = main, tries, pause, None

    def acquire(self):
        os.makedirs(registry.check_dev_write(registry.cores_dir(self.main)), exist_ok=True)
        try:
            self.fd = os.open(os.path.join(registry.cores_dir(self.main), LOCK_FILE),
                              os.O_CREAT | os.O_RDWR | getattr(os, 'O_CLOEXEC', 0), 0o644)
        except OSError:
            return False
        for i in range(self.tries):
            try:
                fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return True
            except OSError:
                if i + 1 < self.tries:
                    time.sleep(self.pause)
        return False

    def release(self):
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None


def request(main, name, when, force, note, now, dry, env=None, out=None):
    """promote NAME --when ...: run now (within 30 s) or record the request. Returns the exit code."""
    env = os.environ if env is None else env
    at = when_at(when, now)
    scripts = scripts_dir(env)
    if epoch(at) <= epoch(now) + 30:
        r = run_promotion(main, name, force, note, scripts, logs_file(main, env), now, dry, env)
        for n in r.notes:
            out.write(n + '\n')
        if not r.done:
            raise CoreError('promote {} refused: {}'.format(name, r.why))
        return 0
    if dry:
        out.write('dry run: promote {} would be scheduled for {}\n'.format(name, iso(at)))
        return 0
    p = load_promotions(main)
    for e in p:
        if e.get('status') == 'pending':
            e['status'], e['finished'] = 'replaced', iso(now)
    p.append({'core': name, 'when': when, 'at': iso(at), 'at_epoch': int(epoch(at)), 'force': bool(force),
              'note': note, 'requested': iso(now), 'user': registry._user(), 'status': 'pending'})
    del p[:-KEEP]
    save_promotions(main, p)
    out.write('promote {} scheduled for {} ({}; osa_core promote-due runs it)\n'.format(name, iso(at), when))
    return 0


def list_requests(main, out):
    p = load_promotions(main)
    if not p:
        out.write('no promotion requests\n')
        return 0
    for e in p:
        out.write('{:<9} {:<14} at {} ({}{}){}\n'.format(
            _s(e.get('status')), _s(e.get('core')), _s(e.get('at')), _s(e.get('when')),
            ', force' if e.get('force') else '',
            ' - ' + _s(e['result']) if 'result' in e else ''))
    return 0


def _s(v):
    return '' if v is None else v if isinstance(v, str) else json.dumps(v)


def cancel(main, name, now, out):
    p = load_promotions(main)
    n = 0
    for e in p:
        if e.get('status') == 'pending' and (not name or e.get('core') == name):
            e['status'], e['finished'] = 'cancelled', iso(now)
            n += 1
    save_promotions(main, p)
    out.write('{} pending promotion(s) cancelled\n'.format(n))
    return 0


def due(main, now, out, env=None):
    """Cron every minute: the first pending request whose time came is carried out (one a minute); one that cannot run
    yet (no-switch window, production not flat) waits up to WAIT_LIMIT_SEC, then fails."""
    env = os.environ if env is None else env
    p = load_promotions(main)
    t = epoch(now)
    scripts = scripts_dir(env)
    changed = False
    stamp = iso(now)
    for e in p:
        try:
            at = float(e.get('at_epoch'))
        except (TypeError, ValueError):
            continue
        if e.get('status') != 'pending' or at > t:
            continue
        name = _s(e.get('core'))
        try:
            r = run_promotion(main, name, bool(e.get('force')), _s(e.get('note')), scripts, logs_file(main, env), now,
                              env=env)
        except Exception as error:          # noqa: BLE001 - a bad request fails, the next minute goes on
            r = PromoteResult()
            r.why = str(error)
        for n in r.notes:
            out.write('{} {}\n'.format(stamp, n))
        if r.done:
            e.update(status='done', finished=stamp, result='promoted')
            changed = True
        elif r.retry and t - at < WAIT_LIMIT_SEC:
            if e.get('waiting') != r.why:
                e['waiting'] = r.why
                changed = True
            out.write('{} promote {} waits: {}\n'.format(stamp, name, r.why))
        else:
            e.update(status='failed', finished=stamp, result=r.why)
            changed = True
            out.write('{} promote {} FAILED: {}\n'.format(stamp, name, r.why))
        break                               # one promotion a minute
    if changed:
        save_promotions(main, p)
    return 0


MANAGER_NAME_RE = re.compile(r'^[A-Za-z0-9_]+$')


def managers(main, action, name, out, env=None):
    """managers stop|start|status NAME (PROD osa_core managers): stop = write var/managers.off and stop the core's
    SIP and trader managers; start = remove managers.off (the production managers start them within a minute);
    status = on / off. Returns the exit code."""
    env = os.environ if env is None else env
    reg = registry.load_registry(main)
    if not MANAGER_NAME_RE.match(name or '') or name not in reg['cores']:
        raise CoreError('no core {}'.format(name))
    if name == reg['production']:
        raise CoreError("{} is the production core (its managers are not a candidate's)".format(name))
    var = os.path.join(registry.cores_dir(main), name, 'var')
    off = registry.check_dev_write(os.path.join(var, 'managers.off'), env)
    if action == 'status':
        out.write('{}: {}\n'.format(name, 'off (managers.off)' if os.path.exists(off) else 'on'))
        return 0
    if action == 'stop':
        os.makedirs(var, exist_ok=True)
        with open(off, 'w') as f:
            f.write('managers off: osa_core managers stop ({})\n'.format(env.get('USER') or '?'))
        scripts = scripts_dir(env)
        rc = 0
        for argv in ([os.path.join(scripts, 'osa_sip_manager.sh'), '--core', name, 'stop'],
                     [os.path.join(scripts, 'osa_trader_manager.sh'), '--core', name, '--mode', 'virtual', 'stop'],
                     [os.path.join(scripts, 'osa_trader_manager.sh'), '--core', name, '--mode', 'paper', 'stop']):
            rc |= 1 if run_child(argv, os.devnull, env=env) else 0
        out.write('{}: managers.off written, its SIP and trader managers stopped{}\n'.format(
            name, ' (a stop reported an error)' if rc else ''))
        return 2 if rc else 0
    try:
        os.remove(off)
    except OSError:
        pass
    out.write('{}: managers.off removed; the production managers start its managers within a minute\n'.format(name))
    return 0
