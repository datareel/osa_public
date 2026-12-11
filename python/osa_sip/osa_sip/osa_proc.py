# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
osa_proc: what is running and what may run, DEV's side (the Python twin of osa_prod's cpp/bin/osa_proc and its
osa_proc.h rules). DEV (osa_public) jobs ask before a download, heavy work or a database write; the production SIP
manager answers (it reads $OSAvar/osa_proc/requests/<id>.json every tick and writes answers/<id>.json); when no SIP
manager runs, or it does not answer in --wait seconds, the same rules are answered here.

  python3 -m osa_sip.osa_proc status [--json]                   every OSA process (repo, job, core, pid, since, lock)
  python3 -m osa_sip.osa_proc may JOB [--repo REPO] [--json]    ALLOW / WAIT / DENY with the reasons, answered here
  python3 -m osa_sip.osa_proc ask JOB [--repo REPO] [--wait SEC] [--json]
                                                                the same question for the production SIP manager
  python3 -m osa_sip.osa_proc role                              this node's role (flags/node_role)
  --data DIR   the main data root (default $OSA_CORE_MAIN_DATA, $OSAdata, $OSA_DATA, ~/osa_data)
--repo defaults to osa_public. Exit: 0 ALLOW / status, 2 WAIT, 3 DENY, 64 usage. DEV never stops a process: stopping
DEV on a node that became PROD ("prod dev=stop") is the production SIP manager's job.

The rules (osa_prod osa_proc.h, may()):
  - the job's class from flags/jobs ("JOB CLASS [FOLDER ...]", CLASS download | heavy | dbwrite | light, or a comma
    list like download,heavy); a job not in the table is light
  - flags/node_role "prod dev=stop": DEV is refused (any repo but osa_prod is DEV)
  - download: only the repo named first in flags/primary_download downloads
  - each FOLDER: the repo must be named in flags/writers/<top folder> (no file: allowed)
  - dbwrite by DEV on a production database db/<name>: refused unless flags/dev_databases has "standalone <name>"
  - the same job (not light) already running in another repo: WAIT
  - heavy: WAIT while two other heavy jobs run (managers not counted) or the 1 minute load is over 12
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time

REPOS = (('/git/osa_prod_sip/', 'osa_prod (build clone)'), ('/git/osa_prod/', 'osa_prod'),
         ('/git/osa_public/', 'osa_public'))
LOAD_MAX = 12.0
RUNNERS = {'bash', 'sh', 'python', 'python3', 'nice', 'ionice', 'timeout', 'flock', 'env', 'setsid', 'nohup'}


def data_dir() -> str:
    return (os.environ.get('OSA_CORE_MAIN_DATA') or os.environ.get('OSAdata') or os.environ.get('OSA_DATA')
            or os.path.expanduser('~/osa_data'))


def _slurp(path: str) -> str | None:
    try:
        with open(path, encoding='utf-8', errors='replace') as handle:
            return handle.read()
    except OSError:
        return None


def flag_lines(path: str) -> tuple[list[list[str]], bool]:
    """The words of each line of a flag file (from a # to the end of the line is a comment), and whether it
    exists (osa_proc.h flag_lines)."""
    text = _slurp(path)
    if text is None:
        return [], False
    return [w for w in (line.split('#', 1)[0].split() for line in text.splitlines()) if w], True


def _job_lines(data: str) -> list[list[str]]:
    return flag_lines(os.path.join(data, 'flags', 'jobs'))[0]


def repo_of(text: str) -> str:
    for needle, name in REPOS:
        if needle in text:
            return name
    return ''


# ---------------------------------------------------------------- what is running
def lock_pid(path: str) -> int:
    """The pid in a held lock file, -1 when held with no pid in it, 0 when free or missing."""
    import fcntl
    try:
        fd = os.open(path, os.O_RDONLY | os.O_CLOEXEC)
    except OSError:
        return 0
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
            fcntl.flock(fd, fcntl.LOCK_UN)
            return 0
        except OSError:
            raw = os.read(fd, 31).decode('ascii', 'replace').strip()
            try:
                return int(raw.split()[0])
            except (ValueError, IndexError):
                return -1
    finally:
        os.close(fd)


def _find_locks(folder: str, depth: int, out: list) -> None:
    try:
        names = sorted(os.listdir(folder))
    except OSError:
        return
    for n in names:
        p = os.path.join(folder, n)
        if n.endswith('.lock'):
            out.append(p)
        elif depth > 0 and os.path.isdir(p):
            _find_locks(p, depth - 1, out)


def _boot_time(proc='/proc') -> float:
    for line in (_slurp(os.path.join(proc, 'stat')) or '').splitlines():
        if line.startswith('btime '):
            return float(line.split()[1])
    return 0.0


def _proc_start(pid: int, boot: float, proc='/proc') -> float:
    s = _slurp(os.path.join(proc, str(pid), 'stat')) or ''
    r = s.rfind(')')
    if r < 0:
        return 0.0
    f = s[r + 2:].split()
    try:
        return boot + float(f[19]) / os.sysconf('SC_CLK_TCK')
    except (IndexError, ValueError):
        return 0.0


def job_name(argv: list[str]) -> str:
    """The job: the first repo program (cpp/bin/...) or script (.sh / .py) on the command line, '' for a helper."""
    for a in argv:
        for w in a.split():
            if repo_of(w) and '/cpp/bin/' in w:
                return w.rsplit('/', 1)[-1]
    for a in argv:
        for w in a.split():
            if len(w) > 3 and w.endswith(('.sh', '.py')) and '/.claude/' not in w and 'snapshot-' not in w:
                return w.rsplit('/', 1)[-1][:-3]
    if argv and repo_of(argv[0]):
        return argv[0].rsplit('/', 1)[-1]
    return ''


def running(data: str | None = None, proc: str = '/proc', held: list | None = None) -> list[dict]:
    """Every OSA process: {'pid', 'repo', 'name', 'cmd', 'lock', 'core', 'started'}."""
    data = data or data_dir()
    locks: list[str] = []
    _find_locks(os.path.join(data, 'var'), 3, locks)
    try:
        for c in sorted(os.listdir(os.path.join(data, 'cores'))):
            if os.path.isdir(os.path.join(data, 'cores', c, 'var')):
                _find_locks(os.path.join(data, 'cores', c, 'var'), 3, locks)
    except OSError:
        pass
    lock_of: dict[int, str] = {}
    for path in locks:
        p = lock_pid(path)
        if p == 0:
            continue
        rel = os.path.relpath(path, data)
        if p > 0:
            lock_of[p] = (lock_of[p] + ' ' + rel) if p in lock_of else rel
        if held is not None:
            held.append({'lock': rel, 'pid': p if p > 0 else None})
    boot, me, out = _boot_time(proc), os.getpid(), []
    try:
        pids = [int(n) for n in os.listdir(proc) if n.isdigit()]
    except OSError:
        pids = []
    for pid in sorted(pids):
        if pid == me:
            continue
        raw = _slurp(os.path.join(proc, str(pid), 'cmdline'))
        if not raw:
            continue
        argv = [a for a in raw.split('\0') if a]
        cmd = ' '.join(argv)
        try:
            exe = os.readlink(os.path.join(proc, str(pid), 'exe'))
        except OSError:
            exe = ''
        try:
            cwd = os.readlink(os.path.join(proc, str(pid), 'cwd'))
        except OSError:
            cwd = ''
        repo = repo_of(cmd) or repo_of(exe + '/') or repo_of(cwd + '/')
        if not repo and pid not in lock_of:
            continue
        name = job_name(argv)
        if not name and pid not in lock_of:
            continue                                # a helper (tee, sleep, a shell in a repo folder)
        name = name or (argv[0].rsplit('/', 1)[-1] if argv else '?')
        lock = lock_of.get(pid, '')
        core = ''
        where = lock[6:] if lock.startswith('cores/') else (cmd[cmd.find('/cores/') + 7:] if '/cores/' in cmd else '')
        if where:
            core = where.split('/', 1)[0]
        for kv in (_slurp(os.path.join(proc, str(pid), 'environ')) or '').split('\0'):
            if kv.startswith('OSA_CORE=') and len(kv) > 9:
                core = kv[9:]
        out.append({'pid': pid, 'repo': repo, 'name': name, 'cmd': cmd[:300], 'lock': lock, 'core': core,
                    'started': _proc_start(pid, boot, proc)})
    return out


# ---------------------------------------------------------------- the rules
def job_of(data: str, job: str) -> tuple[set, list, bool]:
    classes, folders, listed = set(), [], False
    for w in _job_lines(data):
        if w[0] != job:
            continue
        listed = True
        if len(w) > 1:
            classes |= {c for c in w[1].split(',') if c}
        folders += w[2:]
    return classes or {'light'}, folders, listed


def node_role(data: str | None = None) -> dict:
    lines, exists = flag_lines(os.path.join(data or data_dir(), 'flags', 'node_role'))
    role = lines[0][0] if lines else 'prod'
    return {'role': role, 'dev_stop': any('dev=stop' in ln for ln in lines), 'flag': exists}


def _hm(t: float) -> str:
    return time.strftime('%m/%d %H:%M', time.localtime(t)) if t else '?'


def _load1() -> float:
    try:
        return float((_slurp('/proc/loadavg') or '0').split()[0])
    except (ValueError, IndexError):
        return 0.0


def may(data: str, job: str, repo: str, procs: list[dict], load_max: float = LOAD_MAX, load=None) -> dict:
    """ALLOW / WAIT / DENY for a job of a repo, with every reason (osa_prod osa_proc.h may())."""
    classes, folders, listed = job_of(data, job)
    answer, reasons = 'ALLOW', []

    def worse(a):
        nonlocal answer
        if a == 'DENY' or (a == 'WAIT' and answer == 'ALLOW'):
            answer = a
    reasons.append(f"{job} is {','.join(sorted(classes))}" + ('' if listed else ' (not in flags/jobs)'))
    role = node_role(data)
    if not repo.startswith('osa_prod') and role['role'] == 'prod' and role['dev_stop']:
        worse('DENY')
        reasons.append('DENY: this node is PROD (flags/node_role: prod dev=stop): DEV does not run here')
    else:
        reasons.append(f"node role {role['role']}" + ('' if role['flag'] else ' (no flags/node_role)') +
                       ((', DEV stopped' if role['dev_stop'] else ', DEV allowed beside PROD')
                        if role['role'] == 'prod' else ''))
    if 'download' in classes:
        w, _ = flag_lines(os.path.join(data, 'flags', 'primary_download'))
        who = w[0][0] if w else ''
        if not who:
            reasons.append('no primary_download flag: allowed')
        elif who != repo:
            worse('DENY')
            reasons.append(f"DENY: {who} runs the primary data download (flags/primary_download); {repo} reads its data")
        else:
            reasons.append(f"{repo} runs the primary data download")
    tops = []
    for f0 in folders:
        f = f0.split('/', 1)[0]                      # flags/writers/ is per top-level folder
        if f in tops:
            continue
        tops.append(f)
        w, exists = flag_lines(os.path.join(data, 'flags', 'writers', f))
        if exists and not any(repo in ln for ln in w):
            worse('DENY')
            reasons.append(f"DENY: {repo} may not write {f}/ (flags/writers/{f})")
        else:
            reasons.append(f"{repo} may write {f}/" + ('' if exists else ' (no flag file)'))
    if 'dbwrite' in classes and repo == 'osa_public':
        w, _ = flag_lines(os.path.join(data, 'flags', 'dev_databases'))
        for f in folders:
            if not (f.startswith('db/') or f == 'db'):
                continue
            name = f[3:]
            if any(len(ln) >= 2 and ln[0] == 'standalone' and ln[1] == name for ln in w):
                reasons.append(f"dev builds its standalone copy of {name} in its own root (flags/dev_databases)")
            else:
                worse('DENY')
                reasons.append(f"DENY: dev reads production's {f} read only (flags/dev_databases); add \"standalone "
                               f"{name}\" for a test copy")
    others = [{'pid': p['pid'], 'repo': p['repo'], 'since': _hm(p['started'])} for p in procs
              if p['name'] == job and p['repo'] and p['repo'] != repo]
    if others and 'light' not in classes:
        worse('WAIT')
        reasons.append(f"WAIT: {job} is already running in {others[0]['repo']} (pid {others[0]['pid']} since "
                       f"{others[0]['since']})")
    if 'heavy' in classes:
        heavy = {w[0] for w in _job_lines(data) if len(w) > 1 and 'heavy' in w[1]}
        busy = sorted({f"{p['name']}@{p['repo']}" for p in procs if p['name'] in heavy and p['name'] != job
                       and not p['name'].endswith('_manager')})
        lv = _load1() if load is None else load
        if len(busy) >= 2:
            worse('WAIT')
            reasons.append(f"WAIT: {len(busy)} heavy jobs are running (at most two): " + ' '.join(busy))
        if lv > load_max:
            worse('WAIT')
            reasons.append(f"WAIT: the 1 minute load is {lv:.1f} (over {load_max:.0f})")
    return {'answer': answer, 'job': job, 'repo': repo, 'reasons': reasons, 'same_job_running': others,
            'checked': time.time()}


def ask(job: str, repo: str = 'osa_public', data: str | None = None, wait: float = 15.0, procs=None,
        sleep=time.sleep, clock=time.monotonic) -> dict:
    """The production SIP manager's answer (request file -> answer file) when it runs, else the rules here."""
    data = data or data_dir()
    if lock_pid(os.path.join(data, 'var', 'osa_sip_manager', 'manager.lock')) == 0:
        a = may(data, job, repo, running(data) if procs is None else procs)
        a['by'] = 'osa_public osa_proc (the production SIP manager is not running)'
        return a
    base = os.path.join(data, 'var', 'osa_proc')
    rid = f"{int(time.time())}_{os.getpid()}"
    req = os.path.join(base, 'requests', rid + '.json')
    ans = os.path.join(base, 'answers', rid + '.json')
    os.makedirs(os.path.dirname(req), exist_ok=True)
    with open(req + '.tmp', 'w', encoding='utf-8') as handle:
        handle.write(json.dumps({'job': job, 'repo': repo, 'asked': time.time(), 'pid': os.getpid()}) + '\n')
    os.replace(req + '.tmp', req)
    until = clock() + wait
    while clock() < until:
        text = _slurp(ans)
        if text:
            try:
                a = json.loads(text)
            except ValueError:
                a = None
            if isinstance(a, dict):
                try:
                    os.unlink(ans)
                except OSError:
                    pass
                return a
        sleep(0.2)
    try:
        os.unlink(req)
    except OSError:
        pass
    a = may(data, job, repo, running(data) if procs is None else procs)
    a['by'] = f"osa_public osa_proc (the SIP manager did not answer in {int(wait)} s)"
    return a


def code_of(a: dict) -> int:
    return {'ALLOW': 0, 'WAIT': 2}.get(a.get('answer'), 3)


def _print_answer(a: dict, as_json: bool) -> None:
    if as_json:
        print(json.dumps(a, indent=1))
        return
    print(f"{a.get('answer', '?')} {a.get('job', '')} for {a.get('repo', '')}" +
          (f" (answered by {a['by']})" if a.get('by') else ''))
    for r in a.get('reasons') or []:
        print('  ' + r)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog='osa_proc.sh', description=__doc__.split('\n')[1])
    ap.add_argument('command', choices=['status', 'may', 'ask', 'role'])
    ap.add_argument('job', nargs='?')
    ap.add_argument('--repo', default='osa_public')
    ap.add_argument('--data', default=None)
    ap.add_argument('--wait', type=float, default=15.0)
    ap.add_argument('--json', action='store_true')
    try:
        a = ap.parse_args(argv)
    except SystemExit as error:
        return 0 if error.code == 0 else 64
    data = a.data or data_dir()
    if a.command == 'status':
        held: list = []
        procs = running(data, held=held)
        if a.json:
            print(json.dumps({'checked': time.time(), 'processes': procs, 'locks': held}, indent=1))
            return 0
        print(f"{'PID':<8} {'REPO':<22} {'NAME':<28} {'CORE':<12} {'SINCE':<12} LOCK")
        for p in procs:
            print(f"{p['pid']:<8} {p['repo']:<22} {p['name'][:28]:<28} {p['core']:<12} {_hm(p['started']):<12} {p['lock']}")
        return 0
    if a.command == 'role':
        r = node_role(data)
        print(r['role'] + ((' dev=stop' if r['dev_stop'] else ' dev=allow') if r['role'] == 'prod' else '') +
              ('' if r['flag'] else ' (no flags/node_role: the default)'))
        return 0
    if not a.job:
        print('usage: osa_proc.sh status|may JOB|ask JOB|role [--repo REPO] [--json] [--data DIR] [--wait SEC]',
              file=sys.stderr)
        return 64
    if a.command == 'may':
        ans = may(data, a.job, a.repo, running(data))
        ans['by'] = 'osa_public osa_proc'
    else:
        ans = ask(a.job, a.repo, data, a.wait)
    _print_answer(ans, a.json)
    return code_of(ans)


if __name__ == '__main__':
    raise SystemExit(main())
