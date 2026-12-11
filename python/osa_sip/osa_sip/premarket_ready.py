# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
premarket_ready: the READ-ONLY 4 AM readiness preflight of OSA (automate/osa_premarket_ready.sh;
docs/automation/osa_premarket_ready.md), so the 04:00-20:00 paper trading day starts with confidence.

  osa_premarket_ready.sh [--json] [--no-write] [--no-remote] [--no-network] [--no-broker]
  osa_premarket_ready.sh --remedy [--dry-run]     by hand: a manager not alive (check 2) gets its own
                                                  crontab ensure line run once, then everything is checked again
  osa_premarket_ready.sh --record                 after each install, on EACH node: ~/.config/osa_ready/install_record.json
                                                  (node-local, outside osa_data: the DRCM mirror copies $OSAetc to AWS
                                                  with --delete, so a record there would be the workstation's; the md5
                                                  of every cpp/bin program, git HEAD, time) that check 3 compares

One PASS / WARN / FAIL row per check (18), a summary line; exit 0 when no FAIL, 1 a FAIL, 64 bad options.
The result goes to $OSAproc/admin/premarket_ready.json + .txt (proc_check.py shows it as a row); --no-write skips.

 1 crontab        no #HALT_ / #OSA_PAUSED# line, the OSA block markers, the ensure lines active; the three
                  readiness lines (22:00 / 02:30 / 03:30 --alert) active, else a WARN
 2 managers       SIP, trader paper, news (+ osa_ingest), regression sip / sip_trader, core engine feed / main /
                  market: alive, fresh heartbeats, the C++ build, no $OSAvar/osa_manager/*.fallback. The core
                  engine is DEV's (12/04/2026): $OSA_DEV_DATA/var/osa_core_engine (python/osa_devdb.py engine_dir),
                  never the main root's var/osa_core_engine, production's
 3 binaries       cpp/bin md5s == the install record
 4 git            HEAD == the latest osa-prod-* tag == <remote>/main (git ls-remote: nothing fetched), clean tree
 5 dev cores      exactly personal, candles, news_trader on; china_timing, claude_ai off
 6 paper config   no live switch on, TradeSettings.load_for_mode(paper) loads
 7 Webull paper   osa_trader.sh check --mode paper (read-only) succeeds; the 2FA token has > 24 h left
 8 Finviz token   present through the EPDB (osa_keys.sh finviz in a subshell, nothing echoed)
 9 calendar       the coming trading day: a full / half day, or not a trading day; the holiday list covers it
10 disk           > 10 GB free on the osa_data file system
11 news worker    cpp_worker.py RSS under 600 MB
12 step runner    no pending step (other than a read-only report) inside a no-switch window
13 data feeds     Yahoo / Finviz / Alpaca answer one HEAD request (no key sent)
14 last runs      the last SIP run and the last trader cycle finished ok
15 kill switches  trading/KILL and trading/KILL_paper not tripped
16 replication    gxObjRepl (gxrepl retired 11/19): the hub node $OSA_DATA/db/objrepl/hub (`objrepl check`), a spool
                  per database listed in flags/replicate, the active osa_objrepl.sh hub primary / send cron lines, the
                  hub running (hub.lock held), the newest check-remote result (standby equal; > 2 days old = FAIL);
                  AWS (ssh, read-only): checkout clean at the same HEAD, no paused (commented) osa_objrepl.sh apply
                  line and at least one active one, its cpp/bin == its install record. The DRCM backup skips the
                  hub / spool / cron rows (its copy is ~/osa_objrepl_hub).
17 C++ choice     on both nodes (AWS over ssh, read-only): no $OSAvar/osa_manager/*.fallback, and every manager whose
                  switch file $OSAetc/osa_manager/<name> says cpp has a <name>.choice starting with cpp (a .choice
                  with no switch file, the old osa_sip_trader_manager_dry_run.choice, is ignored)
18 program files  on both nodes: no running manager (SIP, trader, news, regression x2), core engine process,
                  osa_ingest or gxrepl whose program file changed under it: /proc/<pid>/exe '(deleted)' (replaced)
                  or the file's ctime after the process start (rewritten in place: 11/11 13:32 crashed every manager)
19 config sync    automate/osa_config_sync.sh diff (read-only): the manifest files (secrets database, key loaders,
                  unmirrored $OSAvar settings) are the same on both nodes; WARN with the sync command when not

Never prints a key, token or account id: the trader check's output and the keys are read into memory only.
Never stops, starts or signals anything, never edits the crontab or trading state (--remedy: only a manager's own
ensure line). Test hooks (automate/tests/run_osa_premarket_ready_tests.sh): OSA_READY_NOW, OSA_READY_CALENDAR_NOW (check 9 only), OSA_READY_TRADER,
OSA_READY_KEYS, OSA_READY_OBJREPL, OSA_OBJREPL_HUB, OSA_READY_PROC, OSA_READY_SSH_HOST (none: skip; default the peer: backup, or
primary-drcm on the DRCM backup), OSA_READY_HOSTNAME, OSA_READY_DRCM_CFG, OSA_READY_REMOTE,
OSA_READY_URLS, OSA_READY_REMEDY_WAIT, OSA_READY_BACKUP_DEV_DATA (the peer's DEV root, default ~/osa_public_data), OSA_READY_CORES_ON / _OFF (else <data>/etc/osa_ready/dev_cores, else
the built-in lineup).
"""

import argparse
import datetime
import glob
import hashlib
import json
import os
import re
import shlex
import socket
import subprocess
import sys
import time

from . import osa_ctl, trader_names

PASS, WARN, FAIL = 'PASS', 'WARN', 'FAIL'
GB = 1024 ** 3
DISK_MIN_GB = 10
RSS_MAX_MB = 600
TOKEN_MIN_HOURS = 24
HEARTBEAT_MAX = 180
BLOCK_BEGIN = '# >>> OSA crontab'
BLOCK_END = '# <<< OSA crontab'
# (label, the text of its every-minute crontab line)
ENSURE_LINES = (('SIP manager', 'osa_sip_manager.sh ensure'),
                ('trader paper', 'osa_trader_manager.sh --mode paper ensure'),
                ('news manager', 'osa_news_manager.sh ensure'),
                ('regression sip', 'osa_sip_regression_manager.sh --model sip ensure'),
                ('regression sip_trader', 'osa_sip_regression_manager.sh --model sip_trader ensure'),
                ('hold tam', 'osa_hold_manager.sh --model tam ensure'),
                ('hold fam', 'osa_hold_manager.sh --model fam ensure'),
                ('core engine', 'osa_core_engine.sh ensure'),
                ('step runner', 'osa_scheduled_steps.sh run'))     # gxrepl retired 11/19: replication is check 16
# the scheduled readiness runs themselves (osa_premarket_ready_cron.sh in the OSA block; 11/12 a queued one-off
# was missed): (label, minute, hour). Missing = a WARN in check 1, never a FAIL.
READY_LINES = (('22:00', '0', '22'), ('02:30', '30', '2'), ('03:30', '30', '3'))
READY_NEEDLES = ('osa_premarket_ready_cron.sh', 'osa_premarket_ready.sh --alert')
# check 2: (label, var/ folder, /proc cmdline needle, the manager switch file in etc/osa_manager, ensure label).
# switch '' = no switch file: the TAM / FAM hold managers (11/21/2026, as osa_prod's osa_ready.cpp MANAGERS). PROD runs
# them as C++ only (cpp/bin/osa_hold_manager); here they are the Python twin (python -m osa_hold.manager), so the
# Python build is the right one for those rows.
MANAGERS = (('SIP manager', 'osa_sip_manager', 'osa_sip_manager', 'osa_sip_manager', 'SIP manager'),
            ('trader paper', 'osa_sip_trader_manager/paper', 'osa_sip_trader_manager', 'osa_sip_trader_manager_paper',
             'trader paper'),
            ('news manager', 'osa_news_manager', 'osa_news_manager', 'osa_news_manager', 'news manager'),
            ('regression sip', 'osa_regression_manager/sip', 'osa_sip_regression_manager',
             'osa_sip_regression_manager_sip', 'regression sip'),
            ('regression sip_trader', 'osa_regression_manager/sip_trader', 'osa_sip_regression_manager',
             'osa_sip_regression_manager_sip_trader', 'regression sip_trader'),
            # the TAM / FAM process managers (osa_hold_manager.sh --model tam|fam ensure): DEV's
            # $OSA_DEV_DATA/var/osa_hold_manager/<model> (12/04/2026, manager_dir)
            ('hold tam', 'osa_hold_manager/tam', 'osa_hold', '', 'hold tam'),
            ('hold fam', 'osa_hold_manager/fam', 'osa_hold', '', 'hold fam'))
ENGINE_PROCS = ('feed', 'main', 'market')
CORES_ON = ('candles', 'personal', 'news_trader')
CORES_OFF = ('china_timing', 'claude_ai')
# steps that only read (a report): allowed inside a no-switch window
READ_ONLY_STEPS = ('report', 'preflight', 'premarket_ready')
URLS = (('Yahoo', 'https://query1.finance.yahoo.com/'), ('Finviz', 'https://finviz.com/robots.txt'),
        ('Alpaca', 'https://data.alpaca.markets/'))
REMOTE_REPO = '~/git/osa_public'
RECORD_NAME = 'osa_public_install_record.json'      # osa_prod: osa_prod_install_record.json
REMOTE_DATA = '~/osa_data'
REMOTE_DEV_DATA = '~/osa_public_data'      # DEV's root on the peer: its core engine's run/*.pid (12/04/2026)
SECRET_RX = re.compile(r'(?i)(token|secret|key|account|auth|password)[^ ,;:=]*\s*[=:]\s*\S+')


# ------------------------------------------------------------------------------------------------------------------
# the places
# ------------------------------------------------------------------------------------------------------------------
def data_dir():
    return os.environ.get('OSA_DATA') or os.environ.get('OSAdata') or os.path.expanduser('~/osa_data')


def sub_dir(env, name):
    return os.environ.get(env) or os.path.join(data_dir(), name)


def engine_root():
    """DEV's core engine folder (12/04/2026, python/osa_devdb.py engine_dir, where automate/osa_core_engine.sh keeps
    its run/<name>.pid, engine.off and <core>/heartbeat): $OSA_CORE_ENGINE_DIR, else $OSA_DEV_DATA/var/osa_core_engine;
    never the main root's var/osa_core_engine (production's engine)."""
    from .cores import registry
    return str(registry._devdb().engine_dir())


def manager_dir(var, sub):
    """A manager's state folder: the TAM / FAM hold managers' are DEV's (12/04/2026, python/osa_hold/osa_hold/manager.py
    default_root: $OSA_DEV_DATA/var/osa_hold_manager/<model>), the others' the main root's var."""
    if sub.startswith('osa_hold_manager/'):
        from .cores import registry
        return os.path.join(str(registry._devdb().dev_root()), 'var', sub)
    return os.path.join(var, sub)


def repo_dir():
    return os.environ.get('OSA_PUBLIC_REPO') or os.path.expanduser('~/git/osa_public')


# The install record is per node and lives outside osa_data: the DRCM mirror copies $OSAetc from the workstation
# to AWS with --delete (11/11: AWS's etc/osa_ready held the workstation's record, so its own builds "differed").
RECORD_HOME = os.path.join('~', '.config', 'osa_ready', RECORD_NAME)
LEGACY_RECORD = os.path.join('etc', 'osa_ready', 'install_record.json')     # under the data root (.35 / .36)


def host_name():
    return socket.gethostname().split('.')[0]


def record_path():
    return os.environ.get('OSA_READY_RECORD') or os.path.expanduser(RECORD_HOME)


def legacy_record_path():
    return os.path.join(sub_dir('OSAetc', 'etc'), 'osa_ready', 'install_record.json')


def read_own_record():
    """(record, path) of THIS node: the node-local record, else the old $OSAetc one when it names this host;
    (None, path) when there is none (a record another host wrote never counts)."""
    for path in (record_path(), legacy_record_path()):
        rec = osa_ctl.read_json(path)
        if isinstance(rec, dict) and rec.get('files') and (rec.get('host') or host_name()) == host_name():
            return rec, path
    return None, record_path()


def now_ts():
    t = os.environ.get('OSA_READY_NOW')
    if t:
        fmt = '%Y-%m-%d %H:%M:%S' if t.count(':') == 2 else '%Y-%m-%d %H:%M'
        return time.mktime(datetime.datetime.strptime(t, fmt).timetuple())
    return time.time()


def run(cmd, timeout=60, env=None, shell=False):
    """(rc, stdout + stderr text); rc 124 on a timeout, 127 when it cannot start. The output stays in memory."""
    try:
        p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                           universal_newlines=True, timeout=timeout, env=env, shell=shell)
        return p.returncode, p.stdout or ''
    except subprocess.TimeoutExpired:
        return 124, ''
    except OSError as error:
        return 127, str(error)


def scrub(text):
    """A detail line with anything that looks like key=value of a secret masked (belt and braces)."""
    return SECRET_RX.sub(lambda m: m.group(1) + '=***', text)


class Check:
    def __init__(self, num, name):
        self.num, self.name = num, name
        self.fails, self.warns, self.notes = [], [], []

    def fail(self, text):
        self.fails.append(text)

    def warn(self, text):
        self.warns.append(text)

    def note(self, text):
        self.notes.append(text)

    @property
    def level(self):
        return FAIL if self.fails else WARN if self.warns else PASS

    def detail(self):
        return scrub('; '.join(self.fails + self.warns + ([] if self.fails or self.warns else self.notes)))

    def as_dict(self):
        return {'num': self.num, 'check': self.name, 'level': self.level, 'detail': self.detail(),
                'fails': self.fails, 'warns': self.warns, 'notes': [scrub(n) for n in self.notes]}


# ------------------------------------------------------------------------------------------------------------------
# 1 crontab
# ------------------------------------------------------------------------------------------------------------------
def read_crontab():
    rc, out = run(['crontab', '-l'], timeout=20)
    return out if rc == 0 else None


def active_ensure_line(text, needle):
    """The active (not commented) every-minute crontab line that runs `needle`, else None. A trader manager needle
    also takes the wrapper's old name, never an osa_prod checkout's line (the same name since 11/21: trader_names)."""
    forms = trader_names.needle_forms(needle)
    trader = len(forms) > 1
    for line in (text or '').splitlines():
        s = line.strip()
        if s.startswith('* * * * *') and any(n in s for n in forms) and not (trader and trader_names.prod_line(s)):
            return s
    return None


def check_crontab(text):
    c = Check(1, 'crontab')
    if text is None:
        c.fail('crontab -l failed')
        return c
    lines = text.splitlines()
    halts = [l for l in lines if l.startswith('#HALT_')]
    paused = [l for l in lines if l.startswith('#OSA_PAUSED#')]
    if halts:
        c.fail('{} #HALT_ line(s)'.format(len(halts)))
    if paused:
        c.fail('{} #OSA_PAUSED# line(s) (osa_update.sh stop?)'.format(len(paused)))
    b = [i for i, l in enumerate(lines) if l.startswith(BLOCK_BEGIN)]
    e = [i for i, l in enumerate(lines) if l.startswith(BLOCK_END)]
    if len(b) != 1 or len(e) != 1 or b[0] > e[0]:
        c.fail('OSA block markers broken ({} begin, {} end)'.format(len(b), len(e)))
        block = lines
    else:
        block = lines[b[0]:e[0] + 1]
    missing = [label for label, needle in ENSURE_LINES if not active_ensure_line('\n'.join(block), needle)]
    if missing:
        c.fail('ensure line not active: ' + ', '.join(missing))
    c.note('markers ok, {} ensure lines active, no #HALT_ / #OSA_PAUSED#'.format(len(ENSURE_LINES)))
    times = active_ready_times(block)
    gone = [label for label, mm, hh in READY_LINES if (mm, hh) not in times]
    if gone:
        c.warn('readiness line not active: {} (osa_premarket_ready_cron.sh in osa_models_prod2.crontab)'.format(
            ', '.join(gone)))
    return c


def active_ready_times(block):
    """{(minute, hour)} of the active crontab lines that run osa_premarket_ready.sh --alert"""
    out = set()
    for line in block:
        s = line.strip()
        f = s.split()
        if s.startswith('#') or len(f) < 6 or not any(n in s for n in READY_NEEDLES):
            continue
        for mm in f[0].split(','):
            for hh in f[1].split(','):
                out.add((str(int(mm)) if mm.isdigit() else mm, str(int(hh)) if hh.isdigit() else hh))
    return out


# ------------------------------------------------------------------------------------------------------------------
# 2 managers
# ------------------------------------------------------------------------------------------------------------------
def hb_age(path, now):
    try:
        return now - os.path.getmtime(path)
    except OSError:
        return None


def manager_items(now):
    """[(label, ok, text)] of every manager / engine process (check 2 and the remedy)."""
    var, etc = sub_dir('OSAvar', 'var'), sub_dir('OSAetc', 'etc')
    out = []
    for label, sub, needle, switch, _ in MANAGERS:
        d = manager_dir(var, sub)
        pid = osa_ctl.lock_file_pid(os.path.join(d, 'manager.lock'), needle)
        chosen = ''
        if switch:
            try:
                with open(os.path.join(etc, 'osa_manager', switch), encoding='utf-8') as handle:
                    chosen = (handle.read().split() or [''])[0]
            except OSError:
                chosen = ''
        want = 'cpp' if switch else 'python'          # no switch file: a hold manager, the Python twin here
        problems = []
        if not pid:
            problems.append('not running')
        else:
            age = hb_age(os.path.join(d, 'heartbeat'), now)
            if age is None or age > HEARTBEAT_MAX:
                problems.append('heartbeat {}'.format(osa_ctl.age_text(age)))
            build = osa_ctl.proc_build(pid)
            if build != want:
                problems.append('runs the {} build'.format(build or 'unknown'))
        if switch and chosen != 'cpp':
            problems.append('switch file says {}'.format(chosen or 'nothing (Python)'))
        if label == 'news manager' and pid:
            kids = osa_ctl.read_json(os.path.join(d, 'children.json'), []) or []
            ing = [k for k in kids if isinstance(k, dict) and k.get('tag') == 'osa_ingest'
                   and osa_ctl.pid_alive(k.get('pid'))]
            if not ing:
                problems.append('no live osa_ingest child')
        out.append((label, not problems, '{}: {}'.format(label, ', '.join(problems)) if problems else
                    '{} pid {}'.format(label, pid)))
    engine = engine_root()
    if os.path.exists(os.path.join(engine, 'engine.off')):
        out.append(('core engine', False, 'core engine: engine.off is set'))
    else:
        bad = []
        for name in ENGINE_PROCS:
            pid = osa_ctl.engine_pid(engine, name)
            if not pid:
                bad.append('{} not running'.format(name))
            elif name == 'main':
                try:
                    with open(os.path.join(engine, 'main', 'heartbeat'), encoding='utf-8') as handle:
                        age = now - float(handle.read().split()[0])
                except (OSError, ValueError, IndexError):
                    age = None
                if age is None or age > HEARTBEAT_MAX:
                    bad.append('main heartbeat {}'.format(osa_ctl.age_text(age)))
        out.append(('core engine', not bad, 'core engine: ' + ', '.join(bad) if bad else 'core engine feed/main/market'))
    fb = sorted(os.path.basename(p) for p in glob.glob(os.path.join(var, 'osa_manager', '*.fallback')))
    out.append(('fallback', not fb, 'C++ fallback marker(s): ' + ', '.join(fb) if fb else 'no .fallback marker'))
    return out


def check_managers(now):
    c = Check(2, 'managers')
    items = manager_items(now)
    for label, ok, text in items:
        (c.note if ok else c.fail)(text)
    if not c.fails:
        c.notes = ['{} managers + core engine alive, C++ (hold: Python), heartbeats fresh, no .fallback'.format(len(MANAGERS))]
    c.items = items
    return c


# ------------------------------------------------------------------------------------------------------------------
# 3 binaries (and --record)
# ------------------------------------------------------------------------------------------------------------------
def md5_file(path):
    h = hashlib.md5()
    with open(path, 'rb') as handle:
        for block in iter(lambda: handle.read(1 << 20), b''):
            h.update(block)
    return h.hexdigest()


def bin_md5s(repo):
    d = os.path.join(repo, 'cpp', 'bin')
    out = {}
    for name in sorted(os.listdir(d)) if os.path.isdir(d) else []:
        p = os.path.join(d, name)
        if os.path.isfile(p) and not os.path.islink(p):
            out[name] = md5_file(p)
    return out


def git(repo, *args, timeout=30):
    rc, out = run(['git', '-C', repo] + list(args), timeout=timeout)
    return out.strip() if rc == 0 else None


def write_json_atomic(path, data, text=None):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = '{}.tmp.{}'.format(path, os.getpid())
    with open(tmp, 'w', encoding='utf-8') as handle:
        if text is None:
            json.dump(data, handle, indent=1)
            handle.write('\n')
        else:
            handle.write(text)
    os.replace(tmp, path)


def do_record(out):
    repo = repo_dir()
    files = bin_md5s(repo)
    if not files:
        out.write('ERROR - no programs in {}/cpp/bin\n'.format(repo))
        return 1
    path = record_path()
    if os.path.exists(path):
        os.makedirs(os.path.join(os.path.dirname(path), 'backups'), exist_ok=True)
        os.replace(path, os.path.join(os.path.dirname(path), 'backups', 'install_record.{}.json'.format(
            datetime.datetime.fromtimestamp(time.time()).strftime('%Y%m%d_%H%M%S'))))
    rec = {'about': 'osa_premarket_ready.sh --record after an install: check 3 compares cpp/bin with this',
           'time': datetime.datetime.fromtimestamp(time.time()).strftime('%Y-%m-%d %H:%M:%S'),
           'host': host_name(), 'repo': repo, 'git_head': git(repo, 'rev-parse', 'HEAD'),
           'files': files}
    write_json_atomic(path, rec)
    out.write('recorded {} programs of {}/cpp/bin at HEAD {} in {}\n'.format(
        len(files), repo, (rec['git_head'] or '?')[:7], path))
    return 0


def compare_record(rec, files, c, level_fail=True):
    want = rec.get('files') or {}
    changed = sorted(n for n in want if n in files and files[n] != want[n])
    gone = sorted(n for n in want if n not in files)
    new = sorted(n for n in files if n not in want)
    report = c.fail if level_fail else c.warn
    if changed:
        report('{} md5 differ: {}'.format(len(changed), ', '.join(changed[:6])))
    if gone:
        report('{} missing: {}'.format(len(gone), ', '.join(gone[:6])))
    if new:
        c.warn('{} not in the record: {}'.format(len(new), ', '.join(new[:6])))
    return not (changed or gone)


def check_binaries(repo):
    c = Check(3, 'binaries')
    rec, path = read_own_record()
    if rec is None:
        c.fail('no install record of {} in {} (run osa_premarket_ready.sh --record after the install)'.format(
            host_name(), path))
        return c
    files = bin_md5s(repo)
    compare_record(rec, files, c)
    head = git(repo, 'rev-parse', 'HEAD')
    if rec.get('git_head') and head and rec['git_head'] != head:
        c.warn('recorded at {} but HEAD is {} (re-run --record after an install)'.format(rec['git_head'][:7],
                                                                                          head[:7]))
    c.note('{} programs match the record of {}'.format(len(rec['files']), rec.get('time', '?')))
    return c


# ------------------------------------------------------------------------------------------------------------------
# 4 git
# ------------------------------------------------------------------------------------------------------------------
def tag_key(name):
    return [int(x) if x.isdigit() else x for x in re.split(r'[.\-]', name)]


def latest_prod_tag(lines):
    """(tag, commit) of the newest osa-prod-* tag in `git ls-remote` / `show-ref -d` lines (peeled when annotated)."""
    tags = {}
    for line in lines:
        parts = line.split()
        if len(parts) != 2 or not parts[1].startswith('refs/tags/osa-prod-'):
            continue
        name = parts[1][len('refs/tags/'):]
        if name.endswith('^{}'):
            tags[name[:-3]] = parts[0]
        else:
            tags.setdefault(name, parts[0])
    if not tags:
        return None, None
    best = max(tags, key=tag_key)
    return best, tags[best]


def server_remote(repo):
    """The git server's remote in repo: OSA_READY_REMOTE, else OSA_GIT_REMOTE, else origin, else the checkout's first
    remote, else origin."""
    for var in ('OSA_READY_REMOTE', 'OSA_GIT_REMOTE'):
        if os.environ.get(var):
            return os.environ[var]
    if git(repo, 'remote', 'get-url', 'origin'):
        return 'origin'
    names = (git(repo, 'remote') or '').split()
    return names[0] if names else 'origin'


def check_git(repo):
    c = Check(4, 'git')
    remote = server_remote(repo)
    head = git(repo, 'rev-parse', 'HEAD')
    if not head:
        c.fail('not a git checkout: {}'.format(repo))
        return c
    # osa_public's branch is master (as osa_prod's); an osa-prod-* tag is checked only when the repo has one
    branch = os.environ.get('OSA_READY_BRANCH') or 'master'
    rc, out = run(['git', '-C', repo, 'ls-remote', remote, 'refs/heads/' + branch, 'refs/tags/osa-prod-*'], timeout=45)
    lines = out.splitlines() if rc == 0 else []
    if rc != 0:
        c.warn('cannot reach {} (local refs used)'.format(remote))
        lines = (git(repo, 'show-ref', '-d') or '').splitlines()
        main = git(repo, 'rev-parse', '{}/{}'.format(remote, branch))
    else:
        main = next((l.split()[0] for l in lines if l.endswith('refs/heads/' + branch)), None)
    tag, tag_commit = latest_prod_tag(lines)
    if tag and tag_commit != head:
        c.fail('HEAD {} != {} ({})'.format(head[:7], tag, tag_commit[:7]))
    if not main:
        c.fail('no {}/{}'.format(remote, branch))
    elif main != head:
        c.fail('HEAD {} != {}/{} {}'.format(head[:7], remote, branch, main[:7]))
    dirty = git(repo, 'status', '--porcelain', '-uno')
    if dirty is None:
        c.fail('git status failed')
    elif dirty:
        c.fail('{} tracked file(s) changed'.format(len(dirty.splitlines())))
    c.note('HEAD {}{} == {}/{}, clean'.format(head[:7], ' == ' + tag if tag else '', remote, branch))
    c.head = head
    c.main = main
    return c


# ------------------------------------------------------------------------------------------------------------------
# 5 dev cores, 6 paper config
# ------------------------------------------------------------------------------------------------------------------
def env_list(name, default):
    v = os.environ.get(name)
    return tuple(sorted(v.split())) if v is not None else default


def lineup_file(name):
    """The expected dev core lineup from <data>/etc/osa_ready/dev_cores ('on: A B C' / 'off: D E', '#' comments), so a
    new lineup is a data change, not a code change; None for a list the file does not give (or no file)."""
    try:
        with open(os.path.join(data_dir(), 'etc', 'osa_ready', 'dev_cores'), encoding='utf-8') as handle:
            for line in handle:
                line = line.split('#', 1)[0].strip()
                if line.startswith(name + ':'):
                    return tuple(sorted(line[len(name) + 1:].split()))
    except OSError:
        pass
    return None


def check_cores():
    c = Check(5, 'dev cores')
    want_on = env_list('OSA_READY_CORES_ON', lineup_file('on') or CORES_ON)
    want_off = env_list('OSA_READY_CORES_OFF', lineup_file('off') or CORES_OFF)
    try:
        roots = osa_ctl.hr.core_roots(data_dir(), '--all')
    except SystemExit as error:
        c.fail(str(error))
        return c
    on = sorted(n for n, root, prod in roots if not prod and not os.path.exists(os.path.join(root, 'var', 'managers.off')))
    off = sorted(n for n, root, prod in roots if not prod and n not in on)
    for n in want_on:
        if n not in on:
            c.fail('{} is {}'.format(n, 'off' if n in off else 'not in the registry'))
    for n in want_off:
        if n in on:
            c.fail('{} is on (no managers.off)'.format(n))
    extra = [n for n in on if n not in want_on and n not in want_off]
    if extra:
        c.fail('unexpected core(s) on: ' + ', '.join(extra))
    c.note('on: {}; off: {}'.format(', '.join(on) or 'none', ', '.join(off) or 'none'))
    return c


def check_paper_config(repo):
    c = Check(6, 'paper config')
    # the live switches (12/10/2026: trading/live_switches.json; no compile-time flag): a live switch "on" is armed live
    try:
        with open(os.path.join(data_dir(), 'trading', 'live_switches.json'), encoding='utf-8') as h:
            sw = json.load(h).get('switches') or {}
    except (OSError, ValueError, AttributeError):
        sw = {}
    on = [b for b, v in sw.items() if isinstance(v, dict) and v.get('live') == 'on'] if isinstance(sw, dict) else []
    if on:
        c.fail('live switch on: ' + ' '.join(on))
    try:
        from pathlib import Path
        from .broker.settings import TradePaths, TradeSettings
        tp = TradePaths(Path(data_dir()))
        TradeSettings.load_for_mode(tp, 'paper')
        c.note('no live switch on; {} loads'.format(os.path.basename(str(tp.settings_source('paper')))))
    except Exception as error:      # noqa: BLE001 - any load error is the FAIL
        c.fail('paper settings do not load: {}'.format(str(error)[:160]))
    return c


# ------------------------------------------------------------------------------------------------------------------
# 7 Webull paper, 8 Finviz
# ------------------------------------------------------------------------------------------------------------------
MIGRATE_HINT = 'run automate/osa_webull_2fa_migrate.sh --dry-run, then without --dry-run'


def token_line(out):
    """(expires epoch or 0, status) from the trader's '2FA token: expires E status S' line (the token itself lives
    only in the encrypted key store and is never read here); 'off' when 2FA is off; None when no line."""
    if re.search(r'2FA token: off', out or ''):
        return 'off'
    m = re.search(r'2FA token: expires (\S*) status (\S*)', out or '')
    if not m:
        return None
    v = int(m.group(1)) if m.group(1).isdigit() else 0
    return (v / 1000.0 if v > 1e11 else float(v)), m.group(2)


TRADER_RETRY_SEC = 20
ID_RX = re.compile(r'(?i)\b(account|acct|id|user|app[ _]?key|token)\b[ :=#]*[\w-]+')
LONG_RX = re.compile(r'\b(?=[\w-]*\d)[\w-]{8,}\b')


def error_tail(text, lines=2, width=200):
    """The last lines of a failed command's output with anything id-like masked: key=value secrets, the word after
    account / id / token / key, and any 8+ character word holding a digit (account ids, keys, order ids)."""
    tail = [l.strip() for l in (text or '').splitlines() if l.strip()][-lines:]
    out = ' | '.join(LONG_RX.sub('***', ID_RX.sub(lambda m: m.group(1) + ' ***', scrub(l))) for l in tail)
    return out[:width]


def check_webull(repo, now, skip=False):
    c = Check(7, 'Webull paper')
    if skip:
        c.warn('skipped (--no-broker)')
        return c
    trader = os.environ.get('OSA_READY_TRADER') or os.path.join(repo, 'automate', 'osa_trader.sh')
    first = None
    for attempt in (1, 2):
        rc, out = run([trader, 'check', '--mode', 'paper'], timeout=180)
        pos = re.search(r', (\d+) positions, kill switch (.*)$', out, re.M)
        if rc == 0 and pos:
            break
        if first is None:
            first = (rc, out)
            # one retry: a check that meets a trader cycle (the 11/11 16:09 run: Webull's rate limit or the trader
            # lock) passes 20 s later
            time.sleep(float(os.environ.get('OSA_READY_TRADER_RETRY_SEC', str(TRADER_RETRY_SEC))))
    orders = re.search(r'open orders at [A-Za-z]+: (\d+)', out)
    if rc != 0 or not pos:
        c.fail('check --mode paper failed twice (rc {}, then rc {}){}; first error: {}'.format(
            first[0], rc, '' if pos else ', no account line', error_tail(first[1]) or 'no output'))
    else:
        if first is not None:
            c.note('the first check failed (rc {}), the retry passed'.format(first[0]))
        c.note('check ok: {} positions, {} open orders, kill switch {}'.format(
            pos.group(1), orders.group(1) if orders else '?', pos.group(2).strip()[:60]))
    plain = os.path.join(data_dir(), 'trading', 'webull', 'paper', 'token', 'token.txt')
    if os.path.lexists(plain) or 'ERROR_PLAIN_TOKEN' in (out or ''):
        c.fail('a plain 2FA token file is on disk (refused, tokens are kept only in the encrypted key store): '
               + MIGRATE_HINT)
    elif 'ERROR_LOAD_TOKEN' in (out or ''):
        c.fail('the encrypted key store could not be read for the 2FA token (osa-keys password missing?)')
    else:
        t = token_line(out)
        if t == 'off':
            c.note('2FA off for the paper app: nothing expires')
        elif t is None:
            c.note('no 2FA token line from the check')
        else:
            exp, status = t
            left = (exp - now) / 3600.0
            if not exp:
                c.fail('2FA token has no expiry')
            elif left <= TOKEN_MIN_HOURS:
                c.fail('2FA token expires in {:.1f} h (status {})'.format(left, status or '?'))
            else:
                c.note('2FA token {:.0f} h left (status {}, in the encrypted key store)'.format(left, status or '?'))
    if not c.fails:
        c.notes = ['; '.join(c.notes)]
    return c


def check_finviz(repo):
    c = Check(8, 'Finviz token')
    keys = os.environ.get('OSA_READY_KEYS') or os.path.join(repo, 'automate', 'osa_keys.sh')
    script = '( unset FINVIZ_AUTH_TOKEN; source {} finviz > /dev/null 2>&1; [ -n "${{FINVIZ_AUTH_TOKEN}}" ] ) > /dev/null 2>&1'.format(
        shlex.quote(keys))
    try:
        rc = subprocess.run(['bash', '-c', script], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            stdin=subprocess.DEVNULL, timeout=90).returncode
    except subprocess.TimeoutExpired:
        rc = 124
    if rc != 0:
        c.fail('FINVIZ_AUTH_TOKEN not loaded from the EPDB (osa_keys.sh finviz, rc {})'.format(rc))
    else:
        c.note('FINVIZ_AUTH_TOKEN loads from the EPDB (value not shown)')
    return c


# ------------------------------------------------------------------------------------------------------------------
# 9 calendar, 10 disk, 11 news worker, 12 step runner
# ------------------------------------------------------------------------------------------------------------------
def coming_day(now):
    """The trading day this run prepares: today before noon (the 02:30 / 03:30 runs), else tomorrow (22:00)."""
    t = datetime.datetime.fromtimestamp(now)
    return t.date() if t.hour < 12 else t.date() + datetime.timedelta(days=1)


def calendar_now(now):
    """The clock check 9 uses: OSA_READY_CALENDAR_NOW (tests: 'YYYY-mm-dd HH:MM', pins only the calendar so the
    baseline does not depend on the real weekday) else the run's own clock."""
    t = os.environ.get('OSA_READY_CALENDAR_NOW')
    if t:
        fmt = '%Y-%m-%d %H:%M:%S' if t.count(':') == 2 else '%Y-%m-%d %H:%M'
        return time.mktime(datetime.datetime.strptime(t, fmt).timetuple())
    return now


def check_calendar(now):
    c = Check(9, 'calendar')
    now = calendar_now(now)
    from . import manager as mgr
    from . import market_calendar
    try:
        config = mgr.load_config(mgr.Files(mgr.default_root()).config)
    except (ValueError, OSError) as error:
        c.fail('SIP manager config: {}'.format(error))
        return c
    day = coming_day(now)
    holidays = sorted(config.get('holidays') or [])
    if not holidays or holidays[-1] < day.isoformat():
        c.fail('the holiday list ends {} (before {})'.format(holidays[-1] if holidays else 'empty', day))
    table = market_calendar.merge(config.get('early_closes'))
    if day.weekday() not in config['days']:
        c.warn('{} {} is not a trading day (weekend)'.format(day, day.strftime('%a')))
    elif day.isoformat() in holidays:
        c.warn('{} {} is a market holiday'.format(day, day.strftime('%a')))
    else:
        close = market_calendar.close_minute(day, table)
        if close < market_calendar.REGULAR_CLOSE:
            c.note('{} {} is a HALF day: close {:02d}:{:02d}, extended end {:02d}:{:02d}'.format(
                day, day.strftime('%a'), close // 60, close % 60,
                market_calendar.extended_end_minute(day, table) // 60,
                market_calendar.extended_end_minute(day, table) % 60))
        else:
            c.note('{} {} is a full trading day (04:00-20:00)'.format(day, day.strftime('%a')))
    c.day = day.isoformat()
    return c


def check_disk():
    c = Check(10, 'disk')
    rc, out = run(['df', '-Pk', data_dir()], timeout=20)
    try:
        avail_kb = int(out.strip().splitlines()[-1].split()[3])
    except (IndexError, ValueError):
        c.fail('df failed (rc {})'.format(rc))
        return c
    gb = avail_kb * 1024.0 / GB
    (c.note if gb > DISK_MIN_GB else c.fail)('{:.1f} GB free on the osa_data file system{}'.format(
        gb, '' if gb > DISK_MIN_GB else ' (need over {} GB)'.format(DISK_MIN_GB)))
    return c


def check_news_db_writer(c):
    """11/13 vet: the news object database writer (osa_news_db --follow, kept by the news manager) down or in an exit 4
    loop is a WARN here, never a FAIL: it does not block trading (proc_check shows the FAIL row; osa_news_db_alert.py
    sends the alert)."""
    var = os.environ.get('OSAvar') or os.path.join(data_dir(), 'var')
    try:
        with open(os.path.join(var, 'osa_news_manager', 'state.json'), encoding='utf-8') as handle:
            ndb = (json.load(handle) or {}).get('news_db') or {}
    except (OSError, ValueError):
        return
    if not ndb or ndb.get('enabled') is False:
        return
    if ndb.get('last_exit') == 4 and not ndb.get('running'):
        c.warn('osa_news_db exited 4 (20 failed passes in a row): restarting with a backoff (does not block trading)')
    elif not ndb.get('running'):
        c.warn('osa_news_db not running (last exit {}): restarting (does not block trading)'.format(ndb.get('last_exit')))


def check_news_worker():
    c = Check(11, 'news worker')
    check_news_db_writer(c)
    proc = os.environ.get('OSA_READY_PROC') or '/proc'
    rc, out = run(['pgrep', '-f', 'osa_news/cpp_worker.py'], timeout=20)
    pids = [p for p in out.split() if p.isdigit()]
    if not pids:
        c.fail('cpp_worker.py not running')
        return c
    for pid in pids:
        try:
            with open(os.path.join(proc, pid, 'status'), encoding='utf-8') as handle:
                m = re.search(r'^VmRSS:\s*(\d+)\s*kB', handle.read(), re.M)
        except OSError:
            continue
        if not m:
            continue
        mb = int(m.group(1)) / 1024.0
        (c.note if mb < RSS_MAX_MB else c.fail)('cpp_worker.py pid {} RSS {:.0f} MB{}'.format(
            pid, mb, '' if mb < RSS_MAX_MB else ' (limit {} MB)'.format(RSS_MAX_MB)))
    if not c.notes and not c.fails:
        c.fail('cpp_worker.py RSS not readable')
    return c


def check_steps(now):
    c = Check(12, 'step runner')
    from . import scheduled_steps as ss
    try:
        q = ss.load_queue()
    except (ValueError, OSError) as error:
        c.fail('queue not readable: {}'.format(error))
        return c
    pending = sorted((s for s in q['steps'] if s.get('status') == 'pending'), key=lambda s: s['ts'])
    bad = []
    for s in pending:
        w = ss.in_no_switch(s['ts'])
        if w and s.get('step') not in READ_ONLY_STEPS:
            bad.append('step {} {} at {} is inside {}'.format(s.get('id'), s.get('step'), s.get('time'), w))
    for b in bad:
        c.fail(b)
    c.note('{} pending, none inside a no-switch window{}'.format(
        len(pending), (': ' + ', '.join('{} {}'.format(s['step'], s['time'][11:]) for s in pending[:5]))
        if pending else ''))
    return c


# ------------------------------------------------------------------------------------------------------------------
# 13 data feeds, 14 last runs, 15 kill switches
# ------------------------------------------------------------------------------------------------------------------
def urls():
    v = os.environ.get('OSA_READY_URLS')
    if v:
        return tuple(tuple(x.split('=', 1)) for x in v.split())
    return URLS


def check_feeds(skip=False):
    c = Check(13, 'data feeds')
    if skip:
        c.warn('skipped (--no-network)')
        return c
    got = []
    for name, url in urls():
        rc, out = run(['curl', '-sS', '-I', '-o', '/dev/null', '-m', '10', '-w', '%{http_code}', url], timeout=20)
        code = (out.strip().splitlines() or ['000'])[-1][-3:]
        if not code.isdigit() or code == '000':
            c.fail('{} not reachable (curl rc {})'.format(name, rc))
        elif code == '429':
            c.warn('{} HTTP 429 (rate limited)'.format(name))
        else:
            got.append('{} {}'.format(name, code))
    c.note('reachable: ' + ', '.join(got))
    return c


def check_last_runs(now):
    c = Check(14, 'last runs')
    var = sub_dir('OSAvar', 'var')
    sip = [h for h in osa_ctl.read_jsonl(os.path.join(var, 'osa_sip_manager', 'history.jsonl'), 400)
           if h.get('kind') and h.get('end')]
    cyc = [h for h in osa_ctl.read_jsonl(os.path.join(var, 'osa_sip_trader_manager', 'paper', 'history.jsonl'), 3000)
           if h.get('kind') == 'cycle']
    for label, rows, need_rc0 in (('SIP run', sip, False), ('trader cycle', cyc, True)):
        if not rows:
            c.fail('no {} in the history'.format(label))
            continue
        last = rows[-1]
        when = datetime.datetime.fromtimestamp(float(last.get('start') or 0)).strftime('%m-%d %H:%M')
        ok = last.get('result') == 'ok' and (not need_rc0 or last.get('rc') == 0)
        text = 'last {} {} {} {}'.format(label, when, last.get('kind'), last.get('result'))
        if not ok:
            c.fail(text + ' (rc {})'.format(last.get('rc')))
        else:
            c.note(text)
            if now - float(last.get('end') or 0) > 26 * 3600:
                c.warn('the last {} is over 26 h old'.format(label))
    return c


def check_kill():
    c = Check(15, 'kill switches')
    trading = os.path.join(data_dir(), 'trading')
    for name in ('KILL', 'KILL_paper'):
        p = os.path.join(trading, name)
        if os.path.exists(p):
            info = osa_ctl.read_json(p, {}) or {}
            c.fail('{} tripped ({})'.format(name, str(info.get('reason') or info.get('category') or 'manual')[:80]))
    c.note('trading/KILL and trading/KILL_paper clear')
    return c


# ------------------------------------------------------------------------------------------------------------------
# 16 replication
# ------------------------------------------------------------------------------------------------------------------
LAG_MAX = 100
SET_OK_MAX = 600


def remote_script(repo, data, dev_data=None):
    return ('cd {r} 2>/dev/null || {{ echo NOREPO; exit 0; }}; echo "HEAD $(git rev-parse HEAD)"; '
            'echo "DIRTY $(git status --porcelain -uno | wc -l)"; echo "GXREPL $(pgrep -x gxrepl | head -1)"; '
            'for f in cpp/bin/*; do [ -f "$f" ] && [ ! -L "$f" ] && echo "MD5 $(nice -n 19 md5sum < "$f" | cut -c1-32) '
            '${{f#cpp/bin/}}"; done; B=$(ls -d ~/backups/aws_cpp_bin_* 2>/dev/null | tail -1); '
            '[ -n "$B" ] && for f in "$B"/*; do [ -f "$f" ] && echo "BMD5 $(md5sum < "$f" | cut -c1-32) ${{f##*/}}"; done; '
            'for f in {d}/etc/osa_manager/*; do [ -f "$f" ] && echo "SW ${{f##*/}} $(head -c 40 "$f" | head -1)"; done; '
            'for f in {d}/var/osa_manager/*.choice; do [ -f "$f" ] && echo "CH ${{f##*/}} $(head -c 40 "$f" | head -1)"; done; '
            'for f in {d}/var/osa_manager/*.fallback; do [ -e "$f" ] && echo "FB ${{f##*/}}"; done; '
            'echo "BTIME $(awk \'/^btime/ {{print $2}}\' /proc/stat) $(getconf CLK_TCK)"; '
            'pe() {{ [ -n "$2" ] && [ -r /proc/$2/stat ] && grep -qa "$3" /proc/$2/cmdline 2>/dev/null || return; '
            'echo "EXE $1 $2 $(awk \'{{print $22}}\' /proc/$2/stat) $(stat -L -c %Z /proc/$2/exe 2>/dev/null || echo 0) '
            '$(readlink /proc/$2/exe)"; }}; '
            'for x in "SIP_manager osa_sip_manager osa_sip_manager" '
            '"trader_paper osa_sip_trader_manager/paper osa_sip_trader_manager" '
            '"news_manager osa_news_manager osa_news_manager" '
            '"regression_sip osa_regression_manager/sip osa_sip_regression_manager" '
            '"regression_sip_trader osa_regression_manager/sip_trader osa_sip_regression_manager"; do set -- $x; '
            'pe $1 "$(cat {d}/var/$2/manager.lock 2>/dev/null)" $3; done; '
            'for x in "hold_tam osa_hold_manager/tam osa_hold" "hold_fam osa_hold_manager/fam osa_hold"; do set -- $x; '
            'pe $1 "$(cat {e}/var/$2/manager.lock 2>/dev/null)" $3; done; '
            'for x in "feed market_feed" "main osa_core_eval" "market osa_market"; do set -- $x; '
            'pe engine_$1 "$(cat {e}/var/osa_core_engine/run/$1.pid 2>/dev/null)" $2; done; '
            'for p in $(pgrep -x osa_ingest); do pe osa_ingest $p osa_ingest; done; '
            'for p in $(pgrep -x gxrepl); do pe gxrepl $p gxrepl; done; '
            'echo "HOST $(hostname -s)"; '
            'echo "APPLIES $(crontab -l 2>/dev/null | grep -c \'^#.*osa_objrepl.sh apply\') '
            '$(crontab -l 2>/dev/null | grep -v \'^[[:space:]]*#\' | grep -c \'osa_objrepl.sh apply\')"; '
            'for R in ~/.config/osa_ready/{n} ~/.config/osa_ready/install_record.json '
            '{d}/etc/osa_ready/install_record.json; do '
            '[ -f "$R" ] && {{ echo "RECORD $R"; cat "$R"; echo; echo ENDRECORD; }}; done; true'
            ).format(r=repo, d=data, e=dev_data or REMOTE_DEV_DATA, n=RECORD_NAME)


def parse_remote(text):
    out = {'head': None, 'dirty': None, 'gxrepl': None, 'md5': {}, 'backup': {}, 'record': None, 'norepo': False,
           'switch': {}, 'choice': {}, 'fallback': [], 'reached': False, 'btime': None, 'procs': [],
           'host': None, 'records': [], 'applies_paused': None, 'applies_on': None}
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if line == 'NOREPO':
            out['norepo'] = True
        elif line.startswith(('SW ', 'CH ')):
            parts = line.split(None, 2)
            if len(parts) >= 2:
                key = 'switch' if parts[0] == 'SW' else 'choice'
                name = parts[1][:-len('.choice')] if key == 'choice' and parts[1].endswith('.choice') else parts[1]
                out[key][name] = (parts[2].split() or [''])[0] if len(parts) == 3 else ''
        elif line.startswith('BTIME '):
            parts = line.split()
            try:
                out['btime'] = (int(parts[1]), int(parts[2]))
            except (IndexError, ValueError):
                pass
        elif line.startswith('EXE '):
            parts = line.split(None, 5)
            if len(parts) == 6:
                out['procs'].append({'label': parts[1], 'pid': parts[2], 'ticks': parts[3], 'ctime': parts[4],
                                     'exe': parts[5]})
        elif line.startswith('FB '):
            out['fallback'].append(line[3:].strip())
        elif line.startswith('HEAD '):
            out['head'] = line[5:].strip() or None
        elif line.startswith('DIRTY '):
            out['dirty'] = int(line[6:].strip() or 0)
        elif line.startswith('GXREPL'):
            out['gxrepl'] = line[6:].strip() or None
        elif line.startswith('MD5 ') or line.startswith('BMD5 '):
            parts = line.split(None, 2)
            if len(parts) == 3:
                out['md5' if parts[0] == 'MD5' else 'backup'][parts[2]] = parts[1]
        elif line.startswith('HOST '):
            out['host'] = line[5:].strip() or None
        elif line.startswith('APPLIES '):
            parts = line.split()
            try:
                out['applies_paused'], out['applies_on'] = int(parts[1]), int(parts[2])
            except (IndexError, ValueError):
                pass
        elif line == 'RECORD' or line.startswith('RECORD '):
            end = next((j for j in range(i + 1, len(lines)) if lines[j] == 'ENDRECORD'), len(lines))
            try:
                rec = json.loads('\n'.join(lines[i + 1:end]))
            except ValueError:
                rec = None
            out.setdefault('records', []).append((line[7:].strip(), rec))
    return out


# The peer over ssh (checks 16-18): from the workstation the backup node (ssh alias backup); on the DRCM backup (AWS, active after a
# takeover) the workstation. OSA_READY_SSH_HOST overrides; OSA_READY_HOSTNAME / OSA_READY_DRCM_CFG are test hooks.
WS_PEER = 'primary-drcm'
AWS_PEER = 'backup'      # the backup node's ssh alias (the owner 12/02: nodes are primary and backup)
BACKUP_HOST_DEFAULT = 'backup-host'   # 12/06: the backup node (AWS retired)
DRCM_CFG = '/etc/drcm/my_cluster_conf/my_cluster_info.sh'


DRCM_INFO_DIR = '/etc/drcm/my_cluster_info'


def drcm_backup_host(me=None):
    """BACKUP_FILESYSTEMS_HOST (short) as DRCM's shell sees it: my_cluster_conf/my_cluster_info.sh, then the node's own
    my_cluster_info/<host>.sh it sources (the last uncommented assignment wins, like bash), else the known AWS name"""
    me = me or socket.gethostname().split('.')[0]
    found = None
    for path in (os.environ.get('OSA_READY_DRCM_CFG') or DRCM_CFG,
                 os.path.join(os.environ.get('OSA_READY_DRCM_INFO_DIR') or DRCM_INFO_DIR, me + '.sh')):
        try:
            with open(path, encoding='utf-8', errors='replace') as handle:
                for line in handle:
                    m = re.match(r'^\s*(?:export\s+)?BACKUP_FILESYSTEMS_HOST=["\']?([^"\'\s]*)', line)
                    if m:
                        found = m.group(1).split('.')[0]
        except OSError:
            continue
    return found or BACKUP_HOST_DEFAULT


def peer():
    """(ssh host, this node is the DRCM backup)"""
    me = (os.environ.get('OSA_READY_HOSTNAME') or socket.gethostname()).split('.')[0]
    on_backup = me == drcm_backup_host(me)
    host = os.environ.get('OSA_READY_SSH_HOST') or (WS_PEER if on_backup else AWS_PEER)
    return host, on_backup


def objrepl_cron(text):
    """(hub primary line active, send line active) in a crontab text."""
    hub = send = False
    for line in (text or '').splitlines():
        t = line.strip()
        if not t or t.startswith('#'):
            continue
        hub = hub or 'osa_objrepl.sh hub primary' in t
        send = send or 'osa_objrepl.sh send' in t
    return hub, send


def lock_held(path):
    """True when another process holds an flock on path (osa_objrepl.sh hub primary holds hub.lock)."""
    import fcntl
    try:
        fd = os.open(path, os.O_RDONLY | os.O_CLOEXEC)
    except OSError:
        return False
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.flock(fd, fcntl.LOCK_UN)
        return False
    except OSError:
        return True
    finally:
        os.close(fd)


def check_replication(repo, now, local_head, skip_remote=False, main=None, crontab_text=None):
    """Check 16: the gxObjRepl hub (gxrepl retired 11/19; osa_prod osa_ready check 16). Each database's writer spools
    its commits to db/objrepl/spool/NAME, `osa_repl_hub primary` puts them in db/objrepl/hub and streams that one
    node to the AWS standby, and check-remote compares the standby's dumps every day."""
    c = Check(16, 'replication')
    c.gx_pid = None
    host, on_backup = peer()
    data = data_dir()
    hub = os.path.join(data, 'db', 'objrepl', 'hub')
    hub_note = ''
    if not on_backup:          # the standby keeps no primary hub node or spools (its copy is ~/osa_objrepl_hub)
        if not os.path.exists(os.path.join(hub, 'objrepl.conf')):
            c.fail('no hub node ({}/objrepl.conf): nothing replicates'.format(hub))
        else:
            rc, out = run([os.environ.get('OSA_READY_OBJREPL') or os.path.join(repo, 'cpp', 'bin', 'objrepl'),
                           'check', hub], timeout=30)
            first = (out.splitlines() or [''])[0].strip()
            if rc == 0 and first.startswith('OK'):
                hub_note = 'hub ' + first[3:93]
            elif first.startswith('WARN'):
                c.warn('hub: ' + first[:120])
                hub_note = 'hub WARN'
            else:
                c.fail('hub: ' + (first[:120] if first else 'objrepl check rc {}'.format(rc)))
        no_spool = []
        try:
            with open(os.path.join(data, 'flags', 'replicate'), encoding='utf-8', errors='replace') as handle:
                for line in handle:
                    line = line.split('#', 1)[0].strip()
                    if line.startswith('db/') and not os.path.exists(
                            os.path.join(data, 'db', 'objrepl', 'spool', line[3:])):
                        no_spool.append(line[3:])
        except OSError:
            pass
        if no_spool:
            c.warn('listed in flags/replicate without a spool yet: ' + ', '.join(no_spool))
    hub_line, send_line = objrepl_cron(read_crontab() if crontab_text is None else crontab_text)
    if not on_backup:
        if not hub_line:
            c.fail('no active osa_objrepl.sh hub primary cron line: nothing reaches the standby')
        if not send_line:
            c.fail('no active osa_objrepl.sh send cron line (learning / forecast days)')
        hubdir = os.environ.get('OSA_OBJREPL_HUB') or os.path.expanduser('~/osa_objrepl_hub')
        if hub_line and not lock_held(os.path.join(hubdir, 'hub.lock')):
            c.fail('osa_repl_hub primary is not running ({}/hub.lock free)'.format(hubdir))
    # the last check-remote: each database's dump on the standby against the primary's
    checks = sorted(glob.glob(os.path.join(data, 'logs', 'osa_objrepl_check_remote_*.json')))
    remote_note = 'no check-remote result yet'
    doc = osa_ctl.read_json(checks[-1]) if checks else None
    if isinstance(doc, dict):
        diff = [d.get('db') or '?' for d in doc.get('databases') or [] if isinstance(d, dict) and not d.get('equal')]
        day = doc.get('day') or '?'
        if diff:
            c.warn('check-remote {}: standby differs for {}'.format(day, ', '.join(diff)))
        try:
            if now - os.stat(checks[-1]).st_mtime > 2 * 86400:
                c.fail('check-remote: the newest result ({}) is more than two days old: the standby comparison is '
                       'not running'.format(day))
        except OSError:
            pass
        remote_note = 'check-remote {}{}'.format(day, ': standby equal' if not diff else ': {} differ'.format(len(diff)))
    c.note('{}, hub primary {}, {}'.format(hub_note or 'hub ?', 'on' if hub_line else 'off', remote_note))
    if skip_remote or host == 'none':
        c.warn('AWS side skipped')
        return c
    rc, out = run(['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=15', host,
                   remote_script(os.environ.get('OSA_READY_BACKUP_REPO') or os.environ.get('OSA_READY_AWS_REPO') or REMOTE_REPO,
                                 os.environ.get('OSA_READY_BACKUP_DATA') or os.environ.get('OSA_READY_AWS_DATA') or REMOTE_DATA,
                                 os.environ.get('OSA_READY_BACKUP_DEV_DATA'))], timeout=90)
    who = 'peer ({})'.format(host) if on_backup else 'AWS'      # the workstation, seen from the backup
    r = parse_remote(out) if rc == 0 else None
    c.remote = r if r is not None and r['head'] else None
    if r is None or (not r['head'] and not r['norepo']):
        if on_backup:       # this node runs the jobs (gated cron): the workstation down is the failover itself
            c.warn('peer {} unreachable (failover?) over ssh (rc {})'.format(host, rc))
        else:
            c.fail('AWS ({}) not reachable over ssh (rc {})'.format(host, rc))
        return c
    if r['norepo']:
        c.fail('{} has no checkout'.format(who))
        return c
    # the standby applies what the hub streams: paused (commented) apply lines mean its databases are not updated
    if not on_backup and (r.get('applies_paused') or 0) > 0:
        c.fail('{}: {} database apply line(s) paused in its crontab ({} active): the standby databases are not '
               'updated'.format(who, r['applies_paused'], r.get('applies_on') or 0))
    elif not on_backup and r.get('applies_on') == 0:
        c.fail('{}: no active osa_objrepl.sh apply line: the standby databases are not updated'.format(who))
    want, what = (main, server_remote(repo) + '/' + (os.environ.get('OSA_READY_BRANCH') or 'master')) if main else \
        (local_head, 'the workstation')
    if want and r['head'] != want:
        c.fail('{} HEAD {} != {} {}'.format(who, (r['head'] or '?')[:7], what, want[:7]))
    if r['dirty']:
        c.fail('{} checkout: {} tracked file(s) changed'.format(who, r['dirty']))
    # AWS's OWN record only: the first one that names AWS's host (a mirrored copy of the workstation's never counts)
    r['record'] = next((rec for _, rec in r['records'] if isinstance(rec, dict) and rec.get('files') and
                        (rec.get('host') or r['host']) == r['host']), None)
    if r['record'] is not None:
        sub = Check(0, '')
        compare_record(r['record'], r['md5'], sub)
        for f in sub.fails:
            c.fail(who + ' cpp/bin: ' + f)
        for w in sub.warns:
            c.warn(who + ' cpp/bin: ' + w)
        what = 'its install record'
    else:
        diff = sorted(n for n, m in r['backup'].items() if r['md5'].get(n) != m)
        if diff:
            c.fail(who + ' cpp/bin differs from its rebuilt backup: ' + ', '.join(diff[:6]))
        other = [rec.get('host') for _, rec in r['records'] if isinstance(rec, dict) and rec.get('host')]
        c.warn('no install record of AWS ({}): run osa_premarket_ready.sh --record on AWS{}; {} rebuilt programs '
               'checked against ~/backups/aws_cpp_bin_*'.format(
                   r['host'] or '?', ' (ignored the mirrored record of {})'.format(', '.join(other)) if other else '',
                   len(r['backup'])))
        what = 'its rebuilt backup'
    c.note('{}: HEAD {} clean, applies {} active / {} paused, {} programs match {}'.format(
        who, (r['head'] or '?')[:7], r.get('applies_on'), r.get('applies_paused'), len(r['md5']), what))
    return c


# ------------------------------------------------------------------------------------------------------------------
# 17 C++ choice (both nodes)
# ------------------------------------------------------------------------------------------------------------------
def first_word(path):
    try:
        with open(path, encoding='utf-8', errors='replace') as handle:
            return (handle.read(200).split() or [''])[0]
    except OSError:
        return None


def local_choices():
    """(switch {name: first word}, choice {name: first word}, [fallback marker names]) of this node."""
    etc, var = os.path.join(sub_dir('OSAetc', 'etc'), 'osa_manager'), os.path.join(sub_dir('OSAvar', 'var'), 'osa_manager')
    sw = {os.path.basename(p): first_word(p) or '' for p in glob.glob(os.path.join(etc, '*')) if os.path.isfile(p)}
    ch = {os.path.basename(p)[:-len('.choice')]: first_word(p) or ''
          for p in glob.glob(os.path.join(var, '*.choice'))}
    fb = sorted(os.path.basename(p) for p in glob.glob(os.path.join(var, '*.fallback')))
    return sw, ch, fb


def choice_problems(sw, ch, fb):
    out = ['.fallback: ' + ', '.join(fb)] if fb else []
    for name in sorted(n for n, w in sw.items() if w == 'cpp'):
        if not (ch.get(name) or '').startswith('cpp'):
            out.append('{}.choice is {} (switch says cpp)'.format(
                name, repr(ch[name]) if name in ch else 'missing'))
    return out


def check_choice(remote):
    """remote: parse_remote() of AWS, or None when the ssh part was skipped / failed (check 16 reports why)."""
    c = Check(17, 'C++ choice')
    sw, ch, fb = local_choices()
    for p in choice_problems(sw, ch, fb):
        c.fail('ws ' + p)
    n_ws = sum(1 for w in sw.values() if w == 'cpp')
    if not n_ws:
        c.warn('ws: no manager switch file says cpp')
    if remote is None:
        c.warn('AWS side not read (see check 16)')
        c.note('ws: {} C++ managers chose cpp, no .fallback'.format(n_ws))
        return c
    for p in choice_problems(remote['switch'], remote['choice'], remote['fallback']):
        c.fail('AWS ' + p)
    n_aws = sum(1 for w in remote['switch'].values() if w == 'cpp')
    c.note('ws {} / AWS {} C++ managers chose cpp, no .fallback on either'.format(n_ws, n_aws))
    return c


# ------------------------------------------------------------------------------------------------------------------
# 18 program files (both nodes)
# ------------------------------------------------------------------------------------------------------------------
SLACK_SEC = 2.0


def boot_and_tick(proc):
    try:
        with open(os.path.join(proc, 'stat'), encoding='utf-8') as handle:
            btime = next(int(l.split()[1]) for l in handle if l.startswith('btime'))
    except (OSError, StopIteration, ValueError, IndexError):
        btime = 0
    return btime, os.sysconf('SC_CLK_TCK')


def program_problem(label, pid, ticks, ctime, exe, btime, hz):
    """A text when a running process's program file changed under it, else None."""
    if not exe:
        return None
    if exe.endswith(' (deleted)'):
        return '{} pid {}: {} replaced after start (deleted)'.format(label, pid, os.path.basename(exe[:-10]))
    try:
        start = btime + int(ticks) / float(hz)
        ct = float(ctime)
    except (TypeError, ValueError, ZeroDivisionError):
        return None
    if btime and ct > start + SLACK_SEC:
        return '{} pid {}: {} changed {} after its start {}'.format(
            label, pid, os.path.basename(exe), datetime.datetime.fromtimestamp(ct).strftime('%m/%d %H:%M:%S'),
            datetime.datetime.fromtimestamp(start).strftime('%m/%d %H:%M:%S'))
    return None


def local_procs(gx_pid=None):
    """[(label, pid)] of the running OSA processes this check covers."""
    var = sub_dir('OSAvar', 'var')
    out = []
    for label, sub, needle, _, _ in MANAGERS:
        pid = osa_ctl.lock_file_pid(os.path.join(manager_dir(var, sub), 'manager.lock'), needle)
        if pid:
            out.append((label, pid))
            if label == 'news manager':
                for k in osa_ctl.read_json(os.path.join(var, sub, 'children.json'), []) or []:
                    if isinstance(k, dict) and k.get('tag') == 'osa_ingest' and osa_ctl.pid_alive(k.get('pid')):
                        out.append(('osa_ingest', int(k['pid'])))
    engine = engine_root()
    for name in ENGINE_PROCS:
        pid = osa_ctl.engine_pid(engine, name)
        if pid:
            out.append(('engine ' + name, pid))
    if gx_pid and osa_ctl.pid_alive(gx_pid):
        out.append(('gxrepl', int(gx_pid)))
    return out


def local_proc_facts(pid, proc='/proc'):
    """(start ticks, exe ctime, exe link) of a pid."""
    base = os.path.join(proc, str(pid))
    try:
        with open(os.path.join(base, 'stat'), encoding='utf-8') as handle:
            ticks = handle.read().rsplit(')', 1)[1].split()[19]
        exe = os.readlink(os.path.join(base, 'exe'))
    except (OSError, IndexError):
        return None
    try:
        ctime = os.stat(os.path.join(base, 'exe')).st_ctime
    except OSError:
        ctime = 0
    return ticks, ctime, exe


def check_programs(gx_pid, remote):
    c = Check(18, 'program files')
    btime, hz = boot_and_tick('/proc')
    procs = local_procs(gx_pid)
    for label, pid in procs:
        f = local_proc_facts(pid)
        if f:
            p = program_problem(label, pid, f[0], f[1], f[2], btime, hz)
            if p:
                c.fail('ws ' + p)
    if remote is None:
        c.warn('AWS side not read (see check 16)')
        c.note('ws: {} processes run the program they started with'.format(len(procs)))
        return c
    rb, rhz = remote['btime'] or (0, 100)
    for x in remote['procs']:
        if x['label'] in ('gxrepl', 'osa_ingest') and 'osa_public/cpp/bin/' not in x['exe']:
            continue                    # a test build elsewhere (~/wt/...): not an OSA process
        p = program_problem(x['label'].replace('_', ' '), x['pid'], x['ticks'], x['ctime'], x['exe'], rb, rhz)
        if p:
            c.fail('AWS ' + p)
    if not remote['btime']:
        c.warn('AWS boot time not read')
    c.note('ws {} / AWS {} processes run the program they started with'.format(
        len(procs), sum(1 for x in remote['procs'] if 'osa_public/cpp/bin/' in x['exe'] or
                        x['label'] not in ('gxrepl', 'osa_ingest'))))
    return c


# ------------------------------------------------------------------------------------------------------------------
# remedy, output, main
# ------------------------------------------------------------------------------------------------------------------
def crontab_env(text):
    env = dict(os.environ)
    for line in (text or '').splitlines():
        m = re.match(r'^([A-Z_][A-Z0-9_]*)=(.*)$', line.strip())
        if m:
            env[m.group(1)] = m.group(2).strip().strip('"')
    return env


def ensure_command(line):
    """The command of an every-minute crontab line (after the 5 schedule fields)."""
    return line.split(None, 5)[5]


def remedy(check2, crontab_text, dry_run, log):
    """Runs the own crontab ensure line, once, of each manager check 2 found not alive. Returns [text]."""
    done = []
    labels = [label for label, ok, _ in check2.items if not ok]
    if not labels:
        return done
    if os.path.exists(os.path.join(sub_dir('OSAvar', 'var'), 'osa_update', 'paused')):
        done.append('remedy: osa_update.sh has cron paused: no ensure run')
        return done
    env = crontab_env(crontab_text)
    ensure = dict((m[0], m[4]) for m in MANAGERS)
    ensure['core engine'] = 'core engine'
    needles = dict(ENSURE_LINES)
    for label in labels:
        if label not in ensure:
            done.append('remedy: {}: nothing to run (only a manager gets its ensure)'.format(label))
            continue
        line = active_ensure_line(crontab_text, needles[ensure[label]])
        if not line:
            done.append('remedy: {}: no active crontab ensure line (halted on purpose?): not run'.format(label))
            continue
        cmd = ensure_command(line)
        if dry_run:
            done.append('remedy: {}: DRY RUN would run its crontab ensure line'.format(label))
            continue
        log('remedy: {}: running its crontab ensure line once'.format(label))
        rc, _ = run(['bash', '-c', cmd], timeout=180, env=env)
        done.append('remedy: {}: ensure ran (rc {})'.format(label, rc))
    return done


def check_config_sync(repo, skip_remote=False):
    c = Check(19, 'config sync')
    if skip_remote or os.environ.get('OSA_READY_SSH_HOST') == 'none':
        c.note('skipped (no remote)')
        return c
    cmd = os.environ.get('OSA_READY_CONFIG_SYNC') or os.path.join(repo, 'automate', 'osa_config_sync.sh')
    if not os.path.exists(cmd):
        c.warn('{} missing'.format(cmd))
        return c
    rc, out = run([cmd, 'diff', '--quiet'], timeout=120)
    last = [l for l in out.splitlines() if l.startswith('== ')]
    if rc == 0:
        c.note((last[-1][3:] if last else 'all same'))
    elif rc == 1 and last:
        rows = [l.split()[1] for l in out.splitlines() if l.split() and l.split()[0] in
                ('SOURCE_NEWER', 'TARGET_NEWER', 'MISSING_TARGET')]
        c.warn('{}: {}{}; sync after 20:05: automate/osa_config_sync.sh sync --run'.format(
            last[-1][3:], ', '.join(rows[:4]), ' ...' if len(rows) > 4 else ''))
    else:
        c.warn('osa_config_sync.sh diff rc {}'.format(rc))
    return c


def run_all(args, now):
    repo = repo_dir()
    ct = read_crontab()
    checks = [check_crontab(ct), check_managers(now), check_binaries(repo)]
    g = check_git(repo)
    checks += [g, check_cores(), check_paper_config(repo), check_webull(repo, now, args.no_broker),
               check_finviz(repo), check_calendar(now), check_disk(), check_news_worker(), check_steps(now),
               check_feeds(args.no_network), check_last_runs(now), check_kill(),
               check_replication(repo, now, getattr(g, 'head', None), args.no_remote, getattr(g, 'main', None), ct)]
    rep = checks[-1]
    checks.append(check_choice(getattr(rep, 'remote', None)))
    checks.append(check_programs(getattr(rep, 'gx_pid', None), getattr(rep, 'remote', None)))
    checks.append(check_config_sync(repo, args.no_remote))
    return checks, ct


def render(checks, now, extra=()):
    lines = ['=== OSA premarket readiness {} ET on {}'.format(
        datetime.datetime.fromtimestamp(now).strftime('%Y-%m-%d %H:%M:%S'), socket.gethostname().split('.')[0])]
    for c in checks:
        lines.append('{:<4}  {:>2} {:<14} {}'.format(c.level, c.num, c.name, c.detail()))
    lines.extend(extra)
    lines.append(summary(checks))
    return '\n'.join(lines) + '\n'


def summary(checks):
    n = {k: sum(1 for c in checks if c.level == k) for k in (PASS, WARN, FAIL)}
    return '== {}: {} pass, {} warn, {} fail'.format('READY' if not n[FAIL] else 'NOT READY', n[PASS], n[WARN], n[FAIL])


def result_doc(checks, now, extra, before=None):
    doc = {'time': datetime.datetime.fromtimestamp(now).strftime('%Y-%m-%d %H:%M:%S'), 'ts': now,
           'host': socket.gethostname().split('.')[0], 'ready': not any(c.level == FAIL for c in checks),
           'summary': summary(checks), 'counts': {k: sum(1 for c in checks if c.level == k) for k in (PASS, WARN, FAIL)},
           'checks': [c.as_dict() for c in checks], 'remedy': list(extra)}
    if before is not None:
        doc['before_remedy'] = [c.as_dict() for c in before]
    return doc


def build_parser():
    p = argparse.ArgumentParser(prog='osa_premarket_ready.sh', description='Read-only OSA premarket readiness.')
    p.add_argument('--json', action='store_true', help='the result as JSON on stdout')
    p.add_argument('--record', action='store_true', help='write the install record (after an install)')
    p.add_argument('--remedy', action='store_true', help='02:30 run: a dead manager gets its ensure line once')
    p.add_argument('--dry-run', action='store_true', help='with --remedy: only show what it would run')
    p.add_argument('--no-write', action='store_true', help='do not write $OSAproc/admin/premarket_ready.*')
    p.add_argument('--no-remote', action='store_true', help='skip the AWS side of check 16')
    p.add_argument('--no-network', action='store_true', help='skip check 13')
    p.add_argument('--no-broker', action='store_true', help='skip the Webull check call of check 7')
    return p


def main(argv=None, out=sys.stdout):
    try:
        args = build_parser().parse_args(argv)
    except SystemExit as e:
        return 64 if e.code else 0
    if args.record:
        return do_record(out)
    now = now_ts()
    checks, ct = run_all(args, now)
    extra, before = [], None
    if args.remedy:
        two = checks[1]
        if two.level == FAIL:
            extra = remedy(two, ct, args.dry_run, lambda t: None)
            if any('ensure ran' in e for e in extra):
                wait = float(os.environ.get('OSA_READY_REMEDY_WAIT', '45'))
                deadline = time.time() + wait
                while True:
                    again = check_managers(now_ts())
                    if again.level != FAIL or time.time() >= deadline:
                        break
                    time.sleep(3)
                before = list(checks)
                checks = checks[:1] + [again] + checks[2:]
                extra.append('remedy: check 2 before {} ({}), after {}'.format(
                    before[1].level, before[1].detail(), again.level))
        else:
            extra = ['remedy: check 2 {}: nothing to do'.format(two.level)]
    text = render(checks, now, extra)
    doc = result_doc(checks, now, extra, before)
    if not args.no_write:
        admin = os.path.join(sub_dir('OSAproc', 'proc'), 'admin')
        try:
            write_json_atomic(os.path.join(admin, 'premarket_ready.json'), doc)
            write_json_atomic(os.path.join(admin, 'premarket_ready.txt'), None, text)
        except OSError as error:
            text += 'WARNING - result not written: {}\n'.format(error)
    out.write(json.dumps(doc, indent=1) + '\n' if args.json else text)
    return 0 if doc['ready'] else 1


if __name__ == '__main__':
    sys.exit(main())
