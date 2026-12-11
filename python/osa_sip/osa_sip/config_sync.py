# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""Manual config sync between the two cluster nodes (design rule 2026-11-11: "a config file manual sync that include the
password database so we can mirror all configs, dat files, and anything else not part of the 2 way rsync or
database replication"; "the manual sync need to work from AWS to workstation in the event AWS is the primary for
an extended time").

Runs on either node, same manifest (automate/osa_config_sync.manifest), same node-specific exclusions ('never').
The SOURCE is the active node: the one whose drtrade_node_gate.sh says yes (the DRCM primary, or AWS during a
fail over). --from here|peer|workstation|aws overrides; syncing FROM the standby onto the active node is refused
unless --force.

  osa_config_sync.sh diff [--from ...] [--json] [--quiet]     (default) per file: SAME / SOURCE_NEWER /
        TARGET_NEWER (the target changed after the source: a sync would lose it) / MISSING_TARGET /
        MISSING_SOURCE, with size, md5 and mtime of both sides
  osa_config_sync.sh sync [--from ...] [--only GLOB] [--run] [--force]
        dry run unless --run. Refused 04:00-20:00 on weekdays (to 17:00 on a 13:00 early close) and in the
        no-switch windows of the market calendar (03:50-04:15, 09:25-09:35, 15:50-16:05, 19:45-20:05; the close and
        after-hours ones move with an early close: 12:50-13:05 and 16:45-17:05 on a 13:00 close) unless --force. TARGET_NEWER files are skipped unless --force.
        Files go to the target as PATH.sync_new (mode kept), the target's file is copied to
        ~/backups/config_sync_<stamp>/PATH, then each staged file is renamed over its target; the files of a pair
        are staged together and renamed back to back (index first). After a sync that touched ~/.drsecrets the
        target runs drsecrets.sh check (variable names and set/missing only).
  (push = sync)
Only paths, sizes, md5s and times are printed or logged, never contents. Log: $OSAlogs/osa_config_sync.log.
Peer: OSA_CONFIG_SYNC_PEER, else backup (the backup node's ssh alias, 12/02) on the DRCM primary host and primary-drcm elsewhere.
Exit codes: 0 all same / sync ok, 1 differences (diff) or a failure, 3 refused, 64 usage.
Tests: OSA_CONFIG_SYNC_HOME / OSA_CONFIG_SYNC_PEER_HOME (a local folder plays the peer),
OSA_CONFIG_SYNC_ACTIVE=here|peer|both|none, OSA_CONFIG_SYNC_NOW="YYYY-mm-dd HH:MM".
"""

import argparse
import datetime
import fnmatch
import glob
import hashlib
import json
import os
import shlex
import socket
import subprocess
import sys

from . import market_calendar

try:
    from zoneinfo import ZoneInfo
    ET = ZoneInfo('America/New_York')
except Exception:  # pragma: no cover
    ET = None

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, '..', '..', '..'))
PRIMARY_HOST = 'primary-host'
CHANGED = ('SOURCE_NEWER', 'TARGET_NEWER', 'MISSING_TARGET')


def home():
    return os.environ.get('OSA_CONFIG_SYNC_HOME') or os.path.expanduser('~')


def now_et():
    s = os.environ.get('OSA_CONFIG_SYNC_NOW')
    if s:
        return datetime.datetime.strptime(s, '%Y-%m-%d %H:%M')
    return datetime.datetime.now(ET) if ET else datetime.datetime.now()


def this_host():
    return os.environ.get('OSA_CONFIG_SYNC_HOSTNAME') or socket.gethostname().split('.')[0]


def default_peer():
    if os.environ.get('OSA_CONFIG_SYNC_PEER'):
        return os.environ['OSA_CONFIG_SYNC_PEER']
    return 'backup' if this_host() == PRIMARY_HOST else 'primary-drcm'


# ---- sides: 'here' (this node) or 'peer' (over ssh, or a local folder in tests) -------------------------------

class Side(object):
    def __init__(self, name, host=None, base=None):
        self.name, self.host, self.base = name, host, base      # base: a local folder (here, or a test peer)

    @property
    def local(self):
        return self.base is not None

    def label(self):
        return 'here ({})'.format(this_host()) if self.name == 'here' else 'peer ({})'.format(self.host or self.base)

    def run(self, script, args=(), stdin=None, timeout=300, stdout=subprocess.PIPE, env_home=True, binary=False):
        """bash -c script args... on this side; stdin text or a file object"""
        if self.local:
            env = dict(os.environ, HOME=self.base) if env_home else None
            cmd = ['bash', '-c', script, 'osa_config_sync'] + list(args)
        else:
            env = None
            cmd = ['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=15', self.host,
                   'bash -c ' + shlex.quote(script) + ' osa_config_sync ' + ' '.join(shlex.quote(a) for a in args)]
        text = isinstance(stdin, str)
        return subprocess.run(cmd, input=stdin if text else None, stdin=None if text else stdin, stdout=stdout,
                              stderr=subprocess.PIPE, universal_newlines=not binary, timeout=timeout, env=env)


STAT = r'''
cd "$HOME" || exit 1
while IFS= read -r p; do
    if [ -f "$p" ]; then
        printf '%s\t%s %s\n' "$p" "$(md5sum < "$p" | cut -d' ' -f1)" "$(stat -c '%s %Y %a' "$p")"
    else
        printf '%s\t-\n' "$p"
    fi
done
'''

GATE = r'''
G="$HOME/git/osa_public/automate/drtrade_node_gate.sh"
[ -x "$G" ] || { echo unknown; exit 0; }
DRTRADE_GATE_LOG=/dev/null "$G" > /dev/null 2>&1 && echo active || echo standby
'''

TAR = r'''
cd "$HOME" || exit 1
exec tar -c -p -f - --transform 's/$/.sync_new/' "$@"
'''

APPLY = r'''
set -u
cd "$HOME" || exit 1
STAMP="$1"; shift
B="$HOME/backups/config_sync_$STAMP"
rc=0
mkdir -p "$B" && (umask 077; tar -x -p -f -) || exit 1
for g in "$@"; do
    IFS='|' read -r -a P <<< "$g"
    for p in "${P[@]}"; do
        [ -f "$p.sync_new" ] || { echo "MISSING_STAGED $p"; rc=1; continue 2; }
        if [ -f "$p" ]; then
            mkdir -p "$B/$(dirname "$p")" && cp -p "$p" "$B/$p" || { echo "BACKUP_FAILED $p"; rc=1; continue 2; }
        fi
    done
    for p in "${P[@]}"; do
        mkdir -p "$(dirname "$p")" && mv -f "$p.sync_new" "$p" && echo "SYNCED $p" || { echo "RENAME_FAILED $p"; rc=1; }
    done
done
echo "BACKUP $B"
exit $rc
'''

CHECK = r'''
D="$HOME/git/osa_public/automate/drsecrets.sh"
[ -x "$D" ] || { echo "no drsecrets.sh"; exit 1; }
"$D" check 2>&1
'''


def stats(side, rels):
    p = side.run(STAT, stdin='\n'.join(rels) + '\n', timeout=120)
    if p.returncode != 0:
        raise RuntimeError('{}: stat rc {}: {}'.format(side.label(), p.returncode, p.stderr.strip()[:200]))
    out = {}
    for line in p.stdout.splitlines():
        rel, _, rest = line.partition('\t')
        if rest == '-':
            out[rel] = None
        elif rest:
            m, s, t, mode = rest.split()
            out[rel] = {'md5': m, 'size': int(s), 'mtime': int(t), 'mode': mode}
    return out


def gate_state(side):
    forced = os.environ.get('OSA_CONFIG_SYNC_ACTIVE')
    if forced:
        return 'active' if forced in (side.name, 'both') else 'standby'
    try:
        p = side.run(GATE, timeout=60, env_home=False)
        return (p.stdout or 'unknown').strip() or 'unknown'
    except (subprocess.SubprocessError, OSError):
        return 'unknown'


# ---- manifest ---------------------------------------------------------------------------------------------------

def parse_manifest(path):
    entries, never = [], []
    with open(path) as f:
        for n, line in enumerate(f, 1):
            line = line.split('#', 1)[0].strip()
            if not line:
                continue
            w = line.split()
            if w[0] == 'never' and len(w) == 2:
                never.append(w[1])
            elif w[0] == 'file' and len(w) == 2:
                entries.append(('file', [w[1]]))
            elif w[0] == 'pair' and len(w) == 3:
                entries.append(('pair', w[1:]))
            else:
                raise ValueError('{} line {}: bad entry'.format(path, n))
    return entries, never


def is_never(rel, never):
    return any(fnmatch.fnmatch(rel, g) for g in never)


def list_glob(side, pattern):
    if side.local:
        return [os.path.relpath(f, side.base) for f in sorted(glob.glob(os.path.join(side.base, pattern)))
                if os.path.isfile(f)]
    p = side.run('cd "$HOME" && for f in ' + pattern + '; do [ -f "$f" ] && echo "$f"; done; true', timeout=60)
    return sorted(l for l in p.stdout.splitlines() if l)


def expand(entries, never, source, target):
    """groups of relative paths (globs expanded on both sides, so a file only the target has is seen)"""
    groups, refused = [], []
    for kind, paths in entries:
        if kind == 'pair':
            (refused.extend(paths) if any(is_never(p, never) for p in paths) else groups.append(('pair', list(paths))))
            continue
        p = paths[0]
        rels = sorted(set(list_glob(source, p)) | set(list_glob(target, p))) if any(c in p for c in '*?[') else [p]
        for rel in rels:
            (refused.append(rel) if is_never(rel, never) else groups.append(('file', [rel])))
    return groups, sorted(set(refused))


def compare(source, target, groups):
    rels = [r for _, paths in groups for r in paths]
    s, t = stats(source, rels), stats(target, rels)
    rows = []
    for kind, paths in groups:
        for r in paths:
            a, b = s.get(r), t.get(r)
            if a is None and b is None:
                continue
            if a is None:
                st = 'MISSING_SOURCE'
            elif b is None:
                st = 'MISSING_TARGET'
            elif a['md5'] == b['md5']:
                st = 'SAME'
            elif b['mtime'] > a['mtime']:
                st = 'TARGET_NEWER'
            else:
                st = 'SOURCE_NEWER'
            rows.append({'path': r, 'kind': kind, 'group': paths, 'state': st, 'source': a, 'target': b})
    # a pair is as new as its newest file: one TARGET_NEWER member holds the whole pair
    for r in rows:
        if r['kind'] == 'pair' and r['state'] == 'SOURCE_NEWER' and any(
                x['state'] == 'TARGET_NEWER' for x in rows if x['group'] == r['group']):
            r['state'] = 'TARGET_NEWER'
    return rows


def fmt_t(t):
    return datetime.datetime.fromtimestamp(t).strftime('%m-%d %H:%M') if t else '-'


def print_rows(rows, quiet=False):
    for r in rows:
        if quiet and r['state'] == 'SAME':
            continue
        a, b = r['source'] or {}, r['target'] or {}
        print('{:14s} {:56s} source {:>7} {} {}  target {:>7} {} {}'.format(
            r['state'], r['path'], a.get('size', '-'), (a.get('md5') or '-')[:8], fmt_t(a.get('mtime')),
            b.get('size', '-'), (b.get('md5') or '-')[:8], fmt_t(b.get('mtime'))))


def window_refusal(t, table=None):
    """11/21/2026 (as osa_prod's osa_config_sync.cpp window_refusal): the windows follow the market calendar
    (market_calendar.py, the built-in NYSE early closes with the SIP manager config's "early_closes" over them):
    the day's no-switch windows, and on a weekday the trading hours from 04:00 to the end of after hours (20:00, or
    17:00 on a 13:00 close)."""
    day, hm = t.strftime('%Y-%m-%d'), t.strftime('%H:%M')
    w = market_calendar.in_no_switch(day, hm, table)
    if w:
        return 'inside the no-switch window ' + w
    end = market_calendar.extended_end_minute(day, table)
    if t.weekday() < 5 and 240 <= t.hour * 60 + t.minute < end:
        return 'inside trading hours (04:00-{:02d}:{:02d} on a weekday)'.format(end // 60, end % 60)
    return None


def log(line):
    d = os.environ.get('OSAlogs') or os.path.join(home(), 'osa_data', 'logs')
    try:
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, 'osa_config_sync.log'), 'a') as f:
            f.write('{} {}\n'.format(datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S'), line))
    except OSError:
        pass


def do_sync(source, target, rows, run, force, stamp):
    groups, seen, held = [], set(), []
    for r in rows:
        key = tuple(r['group'])
        if key in seen:
            continue
        if r['state'] == 'TARGET_NEWER' and not force:
            held.append(' + '.join(r['group']))
            seen.add(key)
            continue
        if r['state'] in CHANGED:
            seen.add(key)
            have = [p for p in r['group'] if any(x['path'] == p and x['source'] for x in rows)]
            if len(have) == len(r['group']):
                groups.append(have)
            else:
                held.append(' + '.join(r['group']) + ' (incomplete on the source)')
    for h in held:
        print('HELD (target is newer, --force to overwrite) ' + h if 'incomplete' not in h else 'HELD ' + h)
    if not groups:
        print('nothing to sync from {} to {}'.format(source.label(), target.label()))
        return (1 if held and run else 0), []
    for g in groups:
        print('{} {}'.format('SYNC' if run else 'WOULD SYNC', ' + '.join(g)))
    if not run:
        print('dry run: add --run to sync {} group(s) from {} to {}'.format(len(groups), source.label(), target.label()))
        return 0, groups
    files = [p for g in groups for p in g]
    t = source.run(TAR, files, timeout=300, binary=True)                  # the tar stream
    staged = _Bytes(t.stdout)
    try:
        p = target.run(APPLY, [stamp] + ['|'.join(g) for g in groups], stdin=staged, timeout=300, binary=True)
    finally:
        staged.close()
    out = p.stdout.decode() if isinstance(p.stdout, bytes) else p.stdout
    for line in out.splitlines():
        print(line)
        log('sync {} -> {}: {}'.format(source.label(), target.label(), line))
    if p.returncode != 0 or t.returncode != 0:
        print('sync FAILED (tar rc {}, apply rc {})'.format(t.returncode, p.returncode))
        log('sync {} -> {}: FAILED tar {} apply {}'.format(source.label(), target.label(), t.returncode, p.returncode))
        return 1, groups
    return (1 if held else 0), groups


class _Bytes(object):
    """bytes passed as a subprocess stdin through a temporary file"""
    def __new__(cls, data):
        import tempfile
        f = tempfile.TemporaryFile()
        f.write(data or b'')
        f.seek(0)
        return f


def _check_states(side):
    """{(group, variable): set|missing} from drsecrets.sh check on a side (names only), or None"""
    p = side.run(CHECK, timeout=120, env_home=False)
    if p.returncode != 0:
        return None
    out = {}
    for line in p.stdout.splitlines():
        w = line.split()
        if len(w) >= 3 and w[-1] in ('set', 'missing', 'none'):
            out[(w[0], w[1])] = w[-1]
    return out


def drsecrets_check(target, source):
    """the target's drsecrets.sh check, compared with the source's: a variable set on the source and not on the
    target is a PROBLEM; one missing on both (a key never stored) is fine"""
    if os.environ.get('OSA_CONFIG_SYNC_PEER_HOME'):
        return 0
    t, s = _check_states(target), _check_states(source)
    if t is None:
        print('target drsecrets check: PROBLEM (drsecrets.sh check failed)')
        log('drsecrets check {}: failed'.format(target.label()))
        return 1
    bad = sorted('{} {}'.format(*k) for k, v in t.items() if v != 'set' and (s or {}).get(k) == 'set')
    both = sorted('{} {}'.format(*k) for k, v in t.items() if v != 'set' and (s or {}).get(k) != 'set')
    n_set = sum(1 for v in t.values() if v == 'set')
    line = '{} variables set on the target{}{}'.format(
        n_set, '; missing on both nodes (never stored): ' + ', '.join(both) if both else '',
        '; MISSING on the target only: ' + ', '.join(bad) if bad else '')
    print('target drsecrets check: {} ({})'.format('PROBLEM' if bad else 'OK', line))
    log('drsecrets check {}: {} {}'.format(target.label(), 'PROBLEM' if bad else 'OK', line))
    return 1 if bad else 0


def main(argv=None):
    ap = argparse.ArgumentParser(prog='osa_config_sync.sh', description=__doc__.split('\n')[0])
    ap.add_argument('command', nargs='?', default='diff', choices=['diff', 'sync', 'push'])
    ap.add_argument('--from', dest='src', choices=['here', 'peer', 'workstation', 'aws'],
                    help='the source node (default: the active node from the node gate)')
    ap.add_argument('--peer', default=default_peer())
    ap.add_argument('--manifest', default=os.environ.get('OSA_CONFIG_SYNC_MANIFEST') or
                    os.path.join(REPO, 'automate', 'osa_config_sync.manifest'))
    ap.add_argument('--only', action='append', default=[], help='sync only paths matching this glob')
    ap.add_argument('--run', action='store_true', help='sync: really copy (default: dry run)')
    ap.add_argument('--force', action='store_true',
                    help='sync: ignore the time window, a standby source, and overwrite newer target files')
    ap.add_argument('--json', action='store_true')
    ap.add_argument('--quiet', action='store_true', help='diff: only rows that are not SAME')
    a = ap.parse_args(argv)

    here = Side('here', base=home())
    peer_home = os.environ.get('OSA_CONFIG_SYNC_PEER_HOME')
    peer = Side('peer', base=peer_home) if peer_home else Side('peer', host=a.peer)
    states = {'here': gate_state(here), 'peer': gate_state(peer)}
    active = [n for n, s in states.items() if s == 'active']
    src = a.src
    if src in ('workstation', 'aws'):
        src = 'here' if (this_host() == PRIMARY_HOST) == (src == 'workstation') else 'peer'
    if src is None:
        if len(active) != 1:
            print('osa_config_sync: cannot tell the active node (here {}, peer {}): give --from'.format(
                states['here'], states['peer']), file=sys.stderr)
            return 3
        src = active[0]
    source, target = (here, peer) if src == 'here' else (peer, here)
    print('source {} [{}] -> target {} [{}]'.format(source.label(), states[source.name], target.label(),
                                                    states[target.name]))
    try:
        entries, never = parse_manifest(a.manifest)
        groups, refused = expand(entries, never, source, target)
        if a.only:
            groups = [g for g in groups if any(fnmatch.fnmatch(p, o) for p in g[1] for o in a.only)]
        rows = compare(source, target, groups)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as e:
        print('osa_config_sync: {}'.format(e), file=sys.stderr)
        return 1
    c = {}
    for r in rows:
        c[r['state']] = c.get(r['state'], 0) + 1
    line = '{} files: {} same, {} newer on the source, {} newer on the target, {} missing on the target, ' \
           '{} only on the target'.format(len(rows), c.get('SAME', 0), c.get('SOURCE_NEWER', 0),
                                          c.get('TARGET_NEWER', 0), c.get('MISSING_TARGET', 0),
                                          c.get('MISSING_SOURCE', 0))
    if a.command == 'diff':
        if a.json:
            print(json.dumps({'source': source.label(), 'target': target.label(), 'states': states, 'counts': c,
                              'rows': rows, 'never': refused}, default=str))
        else:
            print_rows(rows, a.quiet)
            if refused:
                print('node-specific (never synced): ' + ', '.join(refused))
            print('== ' + line)
        return 0 if sum(c.get(k, 0) for k in CHANGED) == 0 else 1
    if not a.force:
        why = window_refusal(now_et())
        if why:
            print('REFUSED - sync {}; run it after 20:05 or on the weekend, or add --force'.format(why))
            return 3
        if states[source.name] != 'active' and states[target.name] == 'active':
            print('REFUSED - the source is the standby and the target is the active node; add --force')
            return 3
    print_rows(rows, quiet=True)
    stamp = datetime.datetime.now().strftime('%Y%m%d_%H%M%S')
    rc, done = do_sync(source, target, rows, a.run, a.force, stamp)
    if a.run:
        log('sync {} -> {} by {}: {} group(s), rc {}'.format(source.label(), target.label(),
                                                              os.environ.get('USER', '?'), len(done), rc))
        if done and any(p.startswith('.drsecrets/') for g in done for p in g):
            rc = drsecrets_check(target, source) or rc
    return rc


if __name__ == '__main__':
    sys.exit(main())
