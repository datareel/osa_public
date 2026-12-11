# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
osa_ctl: one READ-ONLY look at the running OSA (automate/osa_ctl.sh; docs/automation/osa_hot_update.md).

  osa_ctl.sh stats  [--core NAME | --all] [--json]   per core: manager pids and up since, last cycle (time, rc),
                                                     cycle durations today (avg / max), overruns, trades today vs
                                                     the quota (by session, forced / organic), open positions,
                                                     P&L today, the last error line
  osa_ctl.sh params [--core NAME] [--diff] [--json]  the effective trading profile: each value and where it comes
                                                     from (default / the core's file), the version and last reload;
                                                     --diff: only what differs from main paper; and the core
                                                     engine's params of the core (all HOT: the next pass)
  osa_ctl.sh check  [--json] [--no-keys]             processes, feed ages (SIP bars, list, Webull quotes),
                                                     clock sync, disk, db/ freshness, paused cron, live switches
                                                     (report only), pending restart-needed, a stuck stop / update,
                                                     programs (cpp/bin) replaced under a running process,
                                                     the scheduled steps (osa_scheduled_steps.sh: upcoming,
                                                     missed / failed in 24 h = FAIL),
                                                     the core engine (feeder / bar store writer / evaluators,
                                                     heartbeats, params refused, the SIP bridge mode, the bar
                                                     store's last commit, the last parity report); --no-keys
                                                     leaves out the API key rows (osa_keys.sh is not sourced)
  osa_ctl.sh jobs   [--json]                         what every OSA process runs now and for how long (with the
                                                     safe-to-abort / must-finish class osa_update.sh stop uses)
  osa_ctl.sh settings-check FILE [KEY=VALUE ...]     the preflight step's paper settings rows (LEVEL<TAB>detail): FILE
                                                     parses as a JSON object, every key is a trade setting (the
                                                     TradeSettings catalog; '_' comments allowed), each KEY has the
                                                     VALUE (parsed as JSON, else a string); always exit 0
  osa_ctl.sh settings-migrate FILE --dry-run|--run   the one-shot rename of the old quota keys (the old *_quota*
                                                     names -> personal_quota*) in one trade settings file (PROD
                                                     osa_ctl settings-migrate)

Everything here only READS: no lock is taken (a manager's pid comes from its lock file and /proc), no file is
written, no process is signalled, no broker or network call is made. Safe during market hours. The one exception
is settings-migrate --run: it rewrites the one FILE it is given (the old file kept as FILE.bak_before_settings_migrate).
osa_prod's C++ twin (cpp/osa_ops/osa_ctl.cpp) has the same commands and rows; neither has rows about the C++ runner's
Python shadow.
Exit codes: 0 fine, 1 a WARN / FAIL in check (stats / params / jobs: always 0 unless an error), 64 bad options.
"""

import argparse
import dataclasses
import datetime
import glob
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import time

from . import hot_reload as hr

# osa_update.sh SAFE_ABORT_JOBS (kept the same: a test compares them)
SAFE_ABORT = ('osa_sip_validate.sh', 'osa_sip_screener.sh', 'run_osa_sip_model.sh', 'osa_patterns.sh',
              'osa_pattern_ingest.sh', 'osa_sip_session_scores.sh', 'osa_outcome_labels.sh', 'osa_sip_regression.sh',
              'highrisk_screener.sh', 'top10_screener.sh', 'osa_sip_night_list.sh', 'osa_news_learn.sh',
              'osa_sip_analyzer.py', 'osa_sip_regression.py')


def main_data():
    return hr.main_data_dir()


def repo_dir():
    return os.environ.get('OSA_PUBLIC_REPO') or os.path.expanduser('~/git/osa_public')


def read_json(path, default=None):
    try:
        with open(path, encoding='utf-8') as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return default


def read_jsonl(path, limit=None):
    out = []
    try:
        with open(path, encoding='utf-8') as handle:
            lines = handle.readlines()
    except OSError:
        return out
    for line in lines[-limit:] if limit else lines:
        try:
            out.append(json.loads(line))
        except ValueError:
            pass
    return out


def pid_alive(pid):
    try:
        os.kill(int(pid), 0)
        return True
    except (OSError, ValueError, TypeError):
        return False


def lock_file_pid(path, needle):
    """The pid written in a manager's lock file when that process runs and is the manager (read-only: no flock)."""
    try:
        with open(path, encoding='utf-8') as handle:
            pid = int(handle.read().strip() or 0)
    except (OSError, ValueError):
        return None
    if not pid or not pid_alive(pid):
        return None
    try:
        with open('/proc/{}/cmdline'.format(pid), 'rb') as handle:
            if needle.encode() not in handle.read():
                return None
    except OSError:
        return None
    return pid


def proc_build(pid):
    """'cpp' when the pid runs a C++ manager binary (cpp/bin/osa_*), 'python' for a Python one, None otherwise."""
    if not pid:
        return None
    try:
        exe = os.readlink('/proc/{}/exe'.format(pid))
    except OSError:
        return None
    if '/cpp/bin/osa_' in exe:
        return 'cpp'
    return 'python' if 'python' in os.path.basename(exe) else None


def hm(ts):
    return datetime.datetime.fromtimestamp(float(ts)).strftime('%H:%M:%S') if ts else '-'


def age_text(sec):
    if sec is None:
        return '-'
    sec = int(sec)
    return '{}s'.format(sec) if sec < 120 else '{}m'.format(sec // 60) if sec < 7200 else '{:.1f}h'.format(sec / 3600)


def cores(which):
    """[(name, root, production)]: --core NAME, --all (every core), or None (every core)."""
    return hr.core_roots(main_data(), which if which and which != '--all' else '--all')


def trader_mode_of(root, production):
    if production:
        return 'paper'
    m = read_json(os.path.join(root, 'core.json'), {}) or {}
    return 'paper' if m.get('run_mode') == 'paper' else 'virtual'


def last_error(paths):
    rx = re.compile(r'^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d,?\d* *(ERROR|CRITICAL)')
    best = ''
    for p in paths:
        try:
            with open(p, encoding='utf-8', errors='replace') as handle:
                for line in handle.readlines()[-3000:]:
                    if rx.match(line) and line[:19] > best[:19]:
                        best = line.strip()
        except OSError:
            pass
    return best[:240]


# ------------------------------------------------------------------------------------------------------------------
# stats
# ------------------------------------------------------------------------------------------------------------------
def core_stats(name, root, production, now=None):
    now = now or time.time()
    mode = trader_mode_of(root, production)
    var = os.path.join(root, 'var')
    tm_dir = os.path.join(var, 'osa_sip_trader_manager', mode)
    sip_dir = os.path.join(var, 'osa_sip_manager')
    out = {'core': name, 'mode': mode, 'production': production,
           'off': (not production) and os.path.exists(os.path.join(var, 'managers.off'))}
    for key, d, needle in (('trader_manager', tm_dir, 'osa_sip_trader_manager'),
                           ('sip_manager', sip_dir, 'osa_sip_manager')):
        pid = lock_file_pid(os.path.join(d, 'manager.lock'), needle)
        st = read_json(os.path.join(d, 'state.json'), {}) or {}
        out[key] = {'pid': pid, 'build': proc_build(pid), 'up_since': hm(st.get('started')) if pid else None,
                    'heartbeat_age': (round(now - os.path.getmtime(os.path.join(d, 'heartbeat')))
                                      if os.path.exists(os.path.join(d, 'heartbeat')) else None)}
    day0 = datetime.datetime.combine(datetime.date.fromtimestamp(now), datetime.time()).timestamp()
    hist = [h for h in read_jsonl(os.path.join(tm_dir, 'history.jsonl'), 3000) if float(h.get('start') or 0) >= day0]
    cycles = [h for h in hist if h.get('kind') == 'cycle']
    last = cycles[-1] if cycles else None
    durs = [float(h.get('duration') or 0) for h in cycles]
    out['cycles'] = {'today': len(cycles), 'last': hm(last['start']) if last else None,
                     'last_rc': last.get('rc') if last else None, 'last_result': last.get('result') if last else None,
                     'avg_sec': round(sum(durs) / len(durs), 1) if durs else None,
                     'max_sec': round(max(durs), 1) if durs else None,
                     'overruns': sum(1 for h in hist if h.get('result') == 'timeout'),
                     'failed': sum(1 for h in hist if h.get('rc') not in (0, None))}
    # the ledger: trades today, quota, open positions, P&L (read only: Ledger reads the file)
    try:
        from pathlib import Path
        from .broker.ledger import Ledger
        from .broker.settings import TradePaths, TradeSettings
        tp = TradePaths(Path(root))
        led = Ledger(tp.ledger_file(mode, datetime.date.fromtimestamp(now)))
        state = led.state()
        held = state.held()
        try:
            s = TradeSettings.load_for_mode(tp, mode)
        except Exception:       # noqa: BLE001
            s = TradeSettings()
        entries = state.entries() if hasattr(state, 'entries') else {}
        trades = {'entries': len(entries) if hasattr(entries, '__len__') else None}
        if s.personal_quota:
            from .broker import personal_quota as dq
            for session, target in (('pre', s.personal_quota_pre_max), ('regular', s.personal_quota_regular_target),
                                    ('post', None)):
                got = dq.session_entries(led.records, state, session)
                trades[session] = {'n': len(got), 'quota': target, 'forced': sum(1 for e in got if e['forced']),
                                   'organic': sum(1 for e in got if not e['forced'])}
        out['trades'] = trades
        out['open_positions'] = {t: getattr(h, 'shares', None) for t, h in held.items()}
        out['pnl_today'] = round(state.day_pnl(), 2)
    except Exception as error:      # noqa: BLE001 - stats never fail on one core's ledger
        out['trades'] = {'error': str(error)[:120]}
    logs = os.path.join(root, 'logs')
    out['last_error'] = last_error(glob.glob(os.path.join(logs, 'osa_sip_trader_manager_*.log')) +
                                   glob.glob(os.path.join(logs, 'osa_sip_manager.log')))
    return out


def print_stats(rows, out):
    for r in rows:
        tmg, sip, c = r['trader_manager'], r['sip_manager'], r['cycles']
        out.write('core {} ({}{}{})\n'.format(r['core'], r['mode'], ', production' if r['production'] else '',
                                             ', OFF (managers.off)' if r['off'] else ''))
        out.write('  trader manager  pid {}{} up since {}  heartbeat {}\n'.format(
            tmg['pid'] or '-', ' [{}]'.format(tmg['build']) if tmg.get('build') else '', tmg['up_since'] or '-',
            age_text(tmg['heartbeat_age'])))
        out.write('  SIP manager     pid {}{} up since {}\n'.format(
            sip['pid'] or '-', ' [{}]'.format(sip['build']) if sip.get('build') else '', sip['up_since'] or '-'))
        out.write('  cycles today    {}  last {} rc {} ({})  avg {} max {}  overruns {}  failed {}\n'.format(
            c['today'], c['last'] or '-', '-' if c['last_rc'] is None else c['last_rc'], c['last_result'] or '-',
            age_text(c['avg_sec']), age_text(c['max_sec']),
            c['overruns'], c['failed']))
        t = r.get('trades') or {}
        q = ' '.join('{} {}/{} (forced {}, organic {})'.format(k, v['n'], v['quota'] if v['quota'] is not None
                                                                else '-', v['forced'], v['organic'])
                     for k, v in t.items() if isinstance(v, dict))
        out.write('  trades today    {}{}\n'.format(t.get('entries', t.get('error', '-')),
                                                    ('  quota: ' + q) if q else ''))
        op = r.get('open_positions') or {}
        out.write('  open positions  {}   P&L today {}\n'.format(
            ', '.join('{} {}'.format(k, v) for k, v in op.items()) or 'none',
            '${:,.2f}'.format(r['pnl_today']) if r.get('pnl_today') is not None else '-'))
        out.write('  last error      {}\n'.format(r['last_error'] or 'none'))


# ------------------------------------------------------------------------------------------------------------------
# params
# ------------------------------------------------------------------------------------------------------------------
def effective_params(root, mode='paper'):
    """{key: {value, source}} of a core's trading profile: 'default' or the file's name."""
    from pathlib import Path
    from .broker.settings import TradePaths, TradeSettings
    tp = TradePaths(Path(root))
    path = str(tp.settings_source(mode))
    file_values = hr._read_values(path)
    defaults = dataclasses.asdict(TradeSettings())
    out = {}
    for k, v in defaults.items():
        if k in file_values:
            out[k] = {'value': file_values[k], 'source': os.path.relpath(path, root)}
        else:
            out[k] = {'value': v, 'source': 'default'}
    return path, out


def params(which, diff_only, out, as_json):
    main = main_data()
    rows = []
    _, prod = effective_params(main)
    for name, root, production in cores(which):
        path, eff = effective_params(root)
        last = hr._last_loaded(root, path)
        version = eff.get('params_version', {}).get('value')
        info = {'core': name, 'file': path, 'params_version': version,
                'last_reload': last.get('at') if last else None, 'last_reload_by': last.get('process') if last else None,
                'pending': bool(last) and last.get('sha') != hr.file_sha(path), 'params': {}}
        for k, v in sorted(eff.items()):
            main_v = prod.get(k, {}).get('value')
            differs = json.dumps(v['value'], sort_keys=True, default=str) != json.dumps(main_v, sort_keys=True,
                                                                                         default=str)
            if diff_only and (production or not differs):
                continue
            info['params'][k] = dict(v, main=main_v, differs=differs)
        info['engine'] = engine_params(main, name, production)
        rows.append(info)
    if as_json:
        out.write(json.dumps(rows, indent=1, default=str) + '\n')
        return 0
    for r in rows:
        out.write('core {}  {}  version {}  last reload {} by {}{}\n'.format(
            r['core'], r['file'], r['params_version'], r['last_reload'] or '-', r['last_reload_by'] or '-',
            '  (EDITED since: picked up at the next cycle)' if r['pending'] else ''))
        for k, v in r['params'].items():
            out.write('  {:<36} {:<28} {:<40}{}\n'.format(k, hr.short(v['value'], 28), v['source'],
                                                         '  main: ' + hr.short(v['main'], 30) if v['differs'] else ''))
        e = r.get('engine')
        if e:
            out.write('  core engine ({}): {}  version in use {}  every key {}{}\n'.format(
                e['engine_core'], e['file'], e['running_version'], e['effect'],
                '  REFUSED: ' + e['error'] if e['error'] else ''))
            for k, v in e['params'].items():
                out.write('    {:<34} {:<28} {}{}\n'.format(k, hr.short(v['value'], 28), v['source'],
                                                          '  (unknown: kept, not used)' if k in e['unknown_keys'] else ''))
            if not e['params']:
                out.write('    (no params file: the built-in rules, osa_core_engine.sh params {} --show)\n'.format(
                    e['engine_core']))
    return 0


# ------------------------------------------------------------------------------------------------------------------
# the core engine (automate/osa_core_engine.sh): read only, from its pid / status / heartbeat files
# ------------------------------------------------------------------------------------------------------------------
ENGINE_NEEDLES = ('osa_market', 'osa_core_eval', 'market_feed')
# osa_bar_store.h MarketCommit (packed): magic, version, generation, records, upserts, heartbeat_us, last_bar_us, pid
COMMIT = struct.Struct('<IIQQQqqi')


def engine_pid(engine, name):
    """The pid of a running engine process (its run/<name>.pid names it and /proc agrees), else None."""
    try:
        with open(os.path.join(engine, 'run', name + '.pid'), encoding='utf-8') as handle:
            pid = int(handle.read().strip() or 0)
    except (OSError, ValueError):
        return None
    if not pid or not pid_alive(pid):
        return None
    try:
        with open('/proc/{}/cmdline'.format(pid), 'rb') as handle:
            cmd = handle.read()
        with open('/proc/{}/status'.format(pid), encoding='utf-8') as handle:
            if re.search(r'^State:\s*Z', handle.read(), re.M):
                return None
    except OSError:
        return None
    return pid if any(n.encode() in cmd for n in ENGINE_NEEDLES) else None


def bar_store_commit(main):
    """(heartbeat epoch, last bar epoch, records, writer pid) of the bar store's daily commit block, else None."""
    var = os.path.dirname(hr.engine_root(main))
    try:
        with open(os.path.join(var, 'osa_market', 'daily', 'commit.bin'), 'rb') as handle:
            head = handle.read(COMMIT.size)
        _magic, _version, _gen, records, _upserts, hb_us, last_us, pid = COMMIT.unpack(head)
    except (OSError, struct.error):
        return None
    return hb_us / 1e6 if hb_us > 0 else None, last_us / 1e6 if last_us > 0 else None, records, pid


def engine_bridge_mode(engine):
    try:
        with open(os.path.join(engine, 'sip_engine_mode'), encoding='utf-8') as handle:
            m = (handle.read(20).split() or ['off'])[0].strip().lower()
    except OSError:
        m = 'off'
    return m if m in ('off', 'shadow', 'use') else 'off'


def engine_state(main, now=None):
    """Everything osa_ctl reports about the engine (None when it was never set up on this node)."""
    now = now or time.time()
    engine = hr.engine_root(main)
    if not os.path.isdir(engine):
        return None
    out = {'dir': engine, 'off': os.path.exists(os.path.join(engine, 'engine.off')),
           'bridge': engine_bridge_mode(engine), 'bridge_env': os.environ.get('OSA_SIP_ENGINE') or None,
           'processes': {}, 'cores': {}}
    for name in ('feed', 'market'):
        out['processes'][name] = engine_pid(engine, name)
    for core in hr.engine_cores(main):
        d = os.path.join(engine, core)
        st = read_json(os.path.join(d, 'status.json'), {}) or {}
        try:
            with open(os.path.join(d, 'heartbeat'), encoding='utf-8') as handle:
                hb = now - float(handle.read().split()[0])
        except (OSError, ValueError, IndexError):
            hb = None
        try:
            rows_age = now - os.path.getmtime(os.path.join(d, 'rows.jsonl'))
        except OSError:
            rows_age = None
        out['cores'][core] = {'pid': engine_pid(engine, core), 'heartbeat_age': hb, 'rows_age': rows_age,
                              'off': os.path.exists(os.path.join(d, 'eval.off')),
                              'rows': st.get('rows'), 'failed': st.get('failed'), 'complete': st.get('complete'),
                              'params_version': st.get('params_version'), 'params_error': st.get('params_error') or '',
                              'params_unknown_keys': st.get('params_unknown_keys') or [],
                              'params_file': os.path.join(d, 'params.json')}
    c = bar_store_commit(main)
    out['store'] = None if c is None else {
        'heartbeat_age': None if c[0] is None else now - c[0], 'last_bar_age': None if c[1] is None else now - c[1],
        'records': c[2], 'writer_pid': c[3]}
    reports = glob.glob(os.path.join(main, 'screeners', 'sip', 'engine', 'engine_parity_*.json'))
    if reports:
        last = max(reports, key=os.path.getmtime)
        rep = read_json(last, {}) or {}
        checked, matched = int(rep.get('checked') or 0), int(rep.get('matched') or 0)
        out['parity'] = {'file': last, 'age': now - os.path.getmtime(last), 'checked': checked, 'matched': matched,
                         'mismatches': checked - matched, 'skipped': rep.get('skipped'), 'used': rep.get('used'),
                         'inputs_differ': rep.get('inputs_differ'), 'bars_differ': rep.get('bars_differ'),
                         'basis': rep.get('basis') or 'resident'}
    else:
        out['parity'] = None
    return out


def engine_checks(main, now, trading, add):
    e = engine_state(main, now)
    if e is None:
        add(True, 'core engine: not set up on this node ($OSAvar/osa_core_engine)', '', info=True)
        return
    mode = e['bridge_env'] or e['bridge']
    add(True, 'core engine: SIP bridge {}{}'.format(mode, ' (OSA_SIP_ENGINE here)' if e['bridge_env'] else ''), '',
        info=True)
    if e['off']:
        add(True, 'core engine: off (engine.off: ensure starts nothing)', '', info=True)
    need = trading and not e['off']
    for name in ('feed', 'market'):
        pid = e['processes'][name]
        add(bool(pid) or not need, 'core engine {}: {}'.format(name, 'pid {}'.format(pid) if pid else 'not running'),
            'the cron ensure line starts it within a minute (osa_core_engine.sh status)')
    for core, c in sorted(e['cores'].items()):
        if c['off']:
            add(True, 'core engine evaluator {}: off (eval.off; core-update?)'.format(core), '', info=True)
            continue
        add(bool(c['pid']) or not need, 'core engine evaluator {}: {}'.format(
            core, 'pid {}'.format(c['pid']) if c['pid'] else 'not running'), 'osa_core_engine.sh status')
        if c['pid']:
            hb = c['heartbeat_age']
            add(hb is not None and hb <= 180, 'core engine evaluator {}: heartbeat {}'.format(core, age_text(hb)),
                'over 180 s: ensure restarts it')
        if c['params_error']:
            add(False, 'core engine evaluator {}: params REFUSED'.format(core),
                '{} (the last good params, version {}, stay in use)'.format(c['params_error'][:120],
                                                                          c['params_version']))
        if c['params_unknown_keys']:
            add(True, 'core engine evaluator {}: unknown params keys {}'.format(core, ', '.join(
                c['params_unknown_keys'])), '', info=True)
    s = e['store']
    if s is None:
        add(not need, 'core engine bar store: no daily store yet', 'osa_core_engine.sh start market')
    else:
        add(not need or (s['heartbeat_age'] is not None and s['heartbeat_age'] <= 120),
            'core engine bar store writer heartbeat {} ({} bars)'.format(age_text(s['heartbeat_age']), s['records']),
            'the writer beats every 5 s')
        add(not need or (s['last_bar_age'] is not None and s['last_bar_age'] <= 900),
            'core engine bar store last bar {} old'.format(age_text(s['last_bar_age'])),
            'over 15m in trading hours: is the feeder running?')
    p = e['parity']
    if p is None:
        add(mode == 'off', 'core engine parity: no report yet', 'the bridge is {}: a SIP run writes one'.format(mode),
            info=mode == 'off')
    else:
        add(p['mismatches'] == 0, 'core engine parity {} old: {} of {} match on {} ({} skipped, {} inputs differ, '
            '{} bars differ, {} taken)'.format(age_text(p['age']), p['matched'], p['checked'],
                                              p.get('basis', 'resident').replace('_', ' '), p['skipped'],
                                              p['inputs_differ'], p.get('bars_differ') or 0, p['used']),
            '{} mismatch(es): {}'.format(p['mismatches'], p['file']))
        if mode != 'off':
            add(not trading or p['age'] <= 1800, 'core engine parity report age {}'.format(age_text(p['age'])),
                'over 30m in trading hours with the bridge {}'.format(mode))


def engine_params(main, name, production):
    """The core engine's params of an OSA core: {file, version, error, params {key: {value, source}}} or None."""
    e = engine_state(main)
    ecore = hr.engine_core(name, production)
    if e is None or ecore not in e['cores']:
        return None
    c = e['cores'][ecore]
    values = hr._read_values(c['params_file'])
    return {'engine_core': ecore, 'file': c['params_file'], 'running_version': c['params_version'],
            'error': c['params_error'], 'unknown_keys': c['params_unknown_keys'],
            'effect': '{} - {}'.format(hr.HOT, hr.SOURCES['engine_params']['when']),
            'params': {k: {'value': v, 'source': os.path.basename(c['params_file'])} for k, v in sorted(values.items())}}


# ------------------------------------------------------------------------------------------------------------------
# check
# ------------------------------------------------------------------------------------------------------------------
def trading_window(now=None):
    t = datetime.datetime.fromtimestamp(now or time.time())
    return t.weekday() < 5 and datetime.time(4, 0) <= t.time() < datetime.time(20, 0)


def newest_mtime(pattern):
    best = None
    for p in glob.glob(pattern, recursive=True):
        try:
            m = os.path.getmtime(p)
        except OSError:
            continue
        best = m if best is None or m > best else best
    return best


def run_checks(now=None, crontab_text=None, procs=None, keys=True):
    """[(level PASS/WARN/FAIL/INFO, name, detail)]."""
    now = now or time.time()
    main, repo = main_data(), repo_dir()
    trading = trading_window(now)
    res = []

    def add(ok, name, detail='', warn=True, info=False):
        res.append(('INFO' if info else 'PASS' if ok else ('WARN' if warn else 'FAIL'), name, detail))
    # processes, per core
    for name, root, production in cores('--all'):
        st = core_stats(name, root, production, now)
        if st['off']:
            add(True, 'core {}: off (managers.off)'.format(name), '', info=True)
            continue
        for k in ('trader_manager', 'sip_manager'):
            ok = bool(st[k]['pid'])
            add(ok or not trading, 'core {}: {} running'.format(name, k.replace('_', ' ')),
                '' if ok else 'not running')
        hb = st['trader_manager']['heartbeat_age']
        if st['trader_manager']['pid']:
            add(hb is not None and hb <= 180, 'core {}: trader manager heartbeat {}'.format(name, age_text(hb)))
        if st['cycles']['last_rc'] not in (0, None):
            add(False, 'core {}: last cycle rc {}'.format(name, st['cycles']['last_rc']), st['cycles']['last'])
    # feeds (production's data root)
    day = datetime.date.fromtimestamp(now).isoformat()
    for label, pattern, limit in (
            ('SIP bars (var/osa_sip/cache)', os.path.join(main, 'var', 'osa_sip', 'cache', '**', '*'), 900),
            ('SIP day trade list', os.path.join(main, 'screeners', 'sip', 'reports', 'sip_daytrade_top10.csv'), 900),
            ('Webull quotes (screeners/sip/quotes)', os.path.join(main, 'screeners', 'sip', 'quotes', day + '.csv'),
             900),
            ('Alpaca gainers scan (screeners/sip/gainers, the cockpit)',
             os.path.join(main, 'screeners', 'sip', 'gainers', 'alpaca_gainers.json'), 900),
            ('news database (db/news/store)', os.path.join(main, 'db', 'news', 'store', '**', '*.jsonl'), 1800)):
        m = newest_mtime(pattern)
        age = None if m is None else now - m
        add(not trading or (age is not None and age <= limit), '{} {} old'.format(label, age_text(age)),
            'over {} in trading hours'.format(age_text(limit)) if trading else '')
    engine_checks(main, now, trading, add)
    # the Finviz hot picks feed and the standing Finviz check (finviz_picks.py: its state file only)
    try:
        from . import finviz_picks
        for level, name, detail in finviz_picks.status(main, now):
            res.append((level, name, detail))
    except Exception as error:      # noqa: BLE001 - a report row only
        add(True, 'Finviz check: status not read ({})'.format(error), '', info=True)
    # the 5 minute gainer pickup and the Finviz profile table (feed_health.py, the same rows as proc_check)
    try:
        from . import feed_health
        res.extend(feed_health.fast_gainers_rows(os.path.join(main, 'var', 'osa_sip_manager', 'fast_gainers'), now,
                                                 trading))
        res.extend(feed_health.profile_rows(main, now, trading))
    except Exception as error:      # noqa: BLE001 - a report row only
        add(True, 'feed health: not read ({})'.format(error), '', info=True)
    # the Python checks beside the C++ parts (shadow_checks.py): an off check is a switch (INFO), its parity report
    # (pool_parity / inputs_parity / regime parity / fit compare) stops on purpose
    try:
        from . import shadow_checks
        res.extend(shadow_checks.status_rows(main))
    except Exception as error:      # noqa: BLE001 - a report row only
        add(True, 'shadow checks: not read ({})'.format(error), '', info=True)
    # the API keys load from the secrets database (osa_keys.sh; names only, never values)
    if keys:
        from . import keys_check
        for ok, name, detail in keys_check.check(repo):
            add(ok, name, detail, warn=False)
    # clock, disk
    try:
        sync = subprocess.run(['timedatectl', 'show', '-p', 'NTPSynchronized', '--value'], stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, universal_newlines=True, timeout=10).stdout.strip()
        add(sync == 'yes', 'clock synchronized (NTP)', sync or 'unknown')
    except (OSError, subprocess.SubprocessError):
        add(True, 'clock: timedatectl not available', '', info=True)
    for p in (main,):
        try:
            du = shutil.disk_usage(p)
            pct = 100.0 * du.used / du.total
            add(pct < 85, 'disk {} {:.0f}% used'.format(p, pct), 'over 85%')
        except OSError:
            pass
    # cron paused, the live switches, stuck stop / update
    if crontab_text is None:
        try:
            crontab_text = subprocess.run(['crontab', '-l'], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                          universal_newlines=True, timeout=10).stdout
        except (OSError, subprocess.SubprocessError):
            crontab_text = ''
    paused = [line for line in crontab_text.splitlines() if line.startswith('#OSA_PAUSED')]
    add(not paused, 'crontab: no OSA_PAUSED line', '{} paused line(s)'.format(len(paused)))
    # the scheduled one-shot steps (scheduled_steps.py: upcoming steps, WARN when one is due within 15 min and its
    # preconditions look wrong, FAIL for a step missed or failed in the last 24 h)
    try:
        from . import scheduled_steps
        res.extend(scheduled_steps.status_rows(now=now, crontab_text=crontab_text, data=main))
    except Exception as error:      # noqa: BLE001 - a report row only
        add(True, 'scheduled steps: not read ({})'.format(error), '', info=True)
    # the live switches (trading/live_switches.json, 12/10/2026): report only
    try:
        with open(os.path.join(main, 'trading', 'live_switches.json')) as handle:
            sw = json.load(handle).get('switches') or {}
    except (OSError, ValueError, AttributeError):
        sw = {}
    live = ['{} {}'.format(b, v['live']) for b, v in (sw.items() if isinstance(sw, dict) else [])
            if isinstance(v, dict) and isinstance(v.get('live'), str) and v['live'] != 'off']
    add(True, 'live switches: {} (report only)'.format(', '.join(live) or 'all off'), '', info=True)
    state = os.path.join(main, 'var', 'osa_update')
    for f, what in (('paused', 'osa_update.sh stop: cron paused'), ('stopped.list', 'jobs waiting for start'),
                    ('engine.stopped', 'core engine stopped by osa_update.sh, waiting for start')):
        p = os.path.join(state, f)
        if os.path.exists(p) and os.path.getsize(p) > 0:
            age = now - os.path.getmtime(p)
            add(age < 1800, '{} for {}'.format(what, age_text(age)), 'a stuck stop? osa_update.sh status / start')
    for p in glob.glob(os.path.join(state, 'core_update.*')):
        age = now - os.path.getmtime(p)
        add(age < 900, 'core-update {} running for {}'.format(p.rsplit('.', 1)[1], age_text(age)),
            'interrupted? see osa_update.sh --help (CORE UPDATE)')
    # pending restart-needed: long-running processes holding code that matters to them
    for r in hr.stale(repo, procs):
        add(False, 'core {}: {} pid {} holds old code ({})'.format(r['core'] or 'public', r['kind'], r['pid'],
                                                                   r['effect']),
            r.get('fix') or ('osa_update.sh core-update --core {}'.format(r['core']) if r['effect'] == hr.CORE
                             else 'full osa_update.sh stop / start'))
    # programs replaced under a running process (osa_prod osa_ctl.cpp program_rows)
    res.extend(program_rows(repo))
    # studies (automate/osa_study.sh): one row per running study, WARN past 6 h, unlimited or unguarded
    res.extend(study_rows(now))
    return res


DELETED = ' (deleted)'


def program_rows(repo=None, proc='/proc'):
    """[(FAIL, name, detail)] for each process running a program of <repo>/cpp/bin that was replaced after the process
    started: the file deleted (an rm / mv over it), or changed in place (its ctime after the start; an in-place cp
    crashes the process at its next page-in). osa_prod osa_ctl.cpp program_rows, for osa_public's cpp/bin. Read only:
    /proc/<pid>/exe and /proc/<pid>/stat."""
    bindir = os.path.join(os.path.realpath(os.path.join(repo or repo_dir(), 'cpp', 'bin')), '')
    btime = 0
    try:
        with open(os.path.join(proc, 'stat'), encoding='utf-8') as handle:
            for line in handle:
                if line.startswith('btime'):
                    btime = int(line.split()[1])
    except (OSError, ValueError, IndexError):
        pass
    hz = os.sysconf('SC_CLK_TCK')
    rows = []
    try:
        pids = sorted((n for n in os.listdir(proc) if n.isdigit()), key=int)
    except OSError:
        return rows
    for n in pids:
        try:
            exe = os.readlink(os.path.join(proc, n, 'exe'))
        except OSError:
            continue
        deleted = exe.endswith(DELETED) and len(exe) > len(DELETED)
        path = exe[:-len(DELETED)] if deleted else exe
        if bindir not in path:
            continue
        try:
            with open(os.path.join(proc, n, 'stat'), encoding='utf-8', errors='replace') as handle:
                fields = handle.read().rsplit(')', 1)[1].split()
            start = btime + float(fields[19]) / hz
        except (OSError, ValueError, IndexError):
            continue
        base = os.path.basename(path)
        if deleted:
            rows.append(('FAIL', 'pid {} {}: its program was replaced after the start (deleted)'.format(n, base),
                         'restart it (one manager at a time, between cycles)'))
            continue
        try:
            ctime = os.stat(path).st_ctime
        except OSError:
            continue
        if int(ctime) > start + 2:
            rows.append(('FAIL', 'pid {} {}: its program changed {} after its start'.format(
                n, base, datetime.datetime.fromtimestamp(int(ctime)).strftime('%m/%d %H:%M:%S')),
                'an in-place copy? restart it'))
    return rows


# ------------------------------------------------------------------------------------------------------------------
# settings-check (osa_prod osa_ctl.cpp settings_check): the preflight step's paper settings rows
# ------------------------------------------------------------------------------------------------------------------
def _compact(value):
    return json.dumps(value, separators=(',', ':'), sort_keys=True)


def settings_check(path, expects=(), out=sys.stdout):
    """LEVEL<TAB>detail lines: FILE parses as a JSON object, every key is a trade setting (TradeSettings, the same
    469 keys as osa_prod's settings_defaults.h; a key starting with '_' is a comment), each KEY=VALUE matches (VALUE
    parsed as JSON, else the text). Always 0: the caller counts the FAIL lines."""
    try:
        with open(path, encoding='utf-8') as handle:
            text = handle.read()
    except OSError:
        out.write('FAIL\tnot readable: {}\n'.format(path))
        return 0
    try:
        data = json.loads(text)
    except ValueError:
        out.write('FAIL\tnot readable: not JSON\n')
        return 0
    if not isinstance(data, dict):
        out.write('FAIL\tnot a JSON object\n')
        return 0
    from .broker.settings import TradeSettings
    known = {f.name for f in dataclasses.fields(TradeSettings)}
    unknown = sorted(k for k in data if k not in known and (not k or k[0] != '_'))
    if unknown:
        out.write('FAIL\tunknown key(s): {}\n'.format(', '.join(unknown[:8])))
    for x in expects:
        k, _, v = x.partition('=')
        try:
            want = json.loads(v)
        except ValueError:
            want = v
        got = data[k] if k in data else '<missing>'
        same = _compact(got) == _compact(want)
        out.write('{}\t{} = {}{}\n'.format('PASS' if same else 'FAIL', k, _compact(got),
                                            '' if same else ' (expected {})'.format(_compact(want))))
    if not unknown:
        out.write('PASS\t{} key(s), all in the settings catalog\n'.format(len(data)))
    return 0


STUDY_MAX_AGE = 6 * 3600


def study_rows(now=None):
    """[(level, name, detail)] for the studies under $OSA_STUDY_ROOT (~/osa_data_studies) that have not ended.
    Reads only study.json + guard.json (the guard writes them every 10 s): no podman / systemctl call."""
    now = now or time.time()
    root = os.environ.get('OSA_STUDY_ROOT') or os.path.join(os.path.expanduser('~'), 'osa_data_studies')
    rows = []
    for f in sorted(glob.glob(os.path.join(root, '*', 'study.json'))):
        st = read_json(f, {}) or {}
        if st.get('ended'):
            continue
        name = os.path.basename(os.path.dirname(f))
        g = read_json(os.path.join(os.path.dirname(f), 'guard.json'), {}) or {}
        age = now - float(st.get('started') or now)
        state = g.get('state') or '?'
        if state in ('exited', 'stopped'):
            continue
        problems = []
        if age > STUDY_MAX_AGE:
            problems.append('running over 6 h')
        if not g.get('limited'):
            problems.append('NOT limited (cgroup cpu/memory/pids)')
        if now - float(g.get('checked') or 0) > 120:
            problems.append('guard not updating (unguarded? osa_study.sh stop {})'.format(name))
        text = 'study {}: {}, cpu {}%, mem {}M, age {} ({}, {} cpus, {})'.format(
            name, state, g.get('cpu_pct', '?'), int(float(g.get('mem_bytes') or 0)) // 1048576, age_text(age),
            st.get('backend') or '?', st.get('cpus', '?'), st.get('memory', '?'))
        rows.append(('WARN' if problems else 'INFO', text, '; '.join(problems)))
    return rows


# ------------------------------------------------------------------------------------------------------------------
# jobs
# ------------------------------------------------------------------------------------------------------------------
def jobs(now=None, procs=None):
    now = now or time.time()
    out = []
    for p in (hr.processes(repo_dir()) if procs is None else procs):
        names = [os.path.basename(a) for a in p['argv'][:3]]
        script = next((n for n in names if n.endswith(('.sh', '.py'))), names[0] if names else '?')
        if p['kind'] == 'engine_feed':
            script = 'osa_sip.market_feed'
        python_eval = p['kind'] == 'engine_eval' and 'osa_sip.osa_core_eval' in p['argv'][:4]
        if python_eval:                 # the Python evaluator (python -m osa_sip.osa_core_eval)
            script = 'osa_core_eval'
        i = names.index(script) if script in names else (2 if p['kind'] == 'engine_feed' or python_eval else 0)
        cls = ('long-running' if hr.PROCESSES.get(p['kind'], (False,))[0]
               else 'safe-to-abort' if script in SAFE_ABORT else 'must-finish')
        if p['kind'] in hr.ENGINE_KINDS:
            cls = 'engine daemon'   # long-running, safe to abort (osa_update.sh stop: osa_core_engine.sh stop)
        out.append({'pid': p['pid'], 'kind': p['kind'], 'script': script,
                    'core': ('engine:' + p['core']) if p['kind'] == 'engine_eval' else (p['core'] or 'public'),
                    'args': ' '.join(p['argv'][i + 1:])[:120], 'age_sec': round(now - p['start']) if p['start'] else None,
                    'class': cls})
    # what each manager says it runs (its state.json child / run)
    for name, root, production in cores('--all'):
        for d in glob.glob(os.path.join(root, 'var', 'osa_sip_trader_manager', '*', 'state.json')) + \
                [os.path.join(root, 'var', 'osa_sip_manager', 'state.json')]:
            st = read_json(d, {}) or {}
            c = st.get('child') or st.get('run')
            if c and not st.get('stopped') and c.get('start'):
                out.append({'pid': c.get('pid'), 'core': name, 'kind': 'manager child',
                            'script': os.path.basename(os.path.dirname(d)), 'args': '{} ({})'.format(
                                c.get('kind') or c.get('profile') or '', c.get('reason') or ''),
                            'age_sec': round(now - float(c['start'])), 'class': 'running now'})
    return sorted(out, key=lambda j: (j['core'], -(j['age_sec'] or 0)))


def build_parser():
    p = argparse.ArgumentParser(prog='osa_ctl.sh', description='Read-only OSA status (see the module docstring).')
    sub = p.add_subparsers(dest='cmd')
    s = sub.add_parser('stats')
    g = s.add_mutually_exclusive_group()
    g.add_argument('--core')
    g.add_argument('--all', action='store_true')
    s.add_argument('--json', action='store_true')
    q = sub.add_parser('params')
    q.add_argument('--core')
    q.add_argument('--diff', action='store_true')
    q.add_argument('--json', action='store_true')
    c = sub.add_parser('check')
    c.add_argument('--json', action='store_true')
    c.add_argument('--no-keys', action='store_true', help='leave out the API key rows (osa_keys.sh not sourced)')
    j = sub.add_parser('jobs')
    j.add_argument('--json', action='store_true')
    m = sub.add_parser('settings-migrate')
    m.add_argument('file')
    g = m.add_mutually_exclusive_group(required=True)
    g.add_argument('--dry-run', action='store_true')
    g.add_argument('--run', action='store_true')
    k = sub.add_parser('settings-check')
    k.add_argument('file')
    k.add_argument('expects', nargs='*', metavar='KEY=VALUE')
    return p


# ------------------------------------------------------------------------------------------------------------------
# settings-migrate (PROD cpp/osa_ops/osa_ctl.cpp settings_migrate)
# ------------------------------------------------------------------------------------------------------------------
OLD_QUOTA = 'doug' + 'g_quota'          # the old prefix (spelled out once, here, as PROD)
NEW_QUOTA = 'personal_quota'


def _compact(v):
    return json.dumps(v, separators=(',', ':'), sort_keys=True)


def settings_migrate(path, run, out=sys.stdout):
    """The old quota keys (OLD_QUOTA, OLD_QUOTA_*) renamed to personal_quota, personal_quota_* in one settings file.
    Only the top level keys are renamed, in the file's own text (its order, layout and values stay as written); the
    result must parse to the same settings under the new names. A file that already has a new name next to its old
    one is refused. Exit 0 done (or nothing to do), 1 refused or failed. --dry-run prints the renames only."""
    try:
        with open(path) as f:
            text = f.read()
    except OSError:
        out.write('FAIL\tnot readable: {}\n'.format(path))
        return 1
    try:
        data = json.loads(text)
    except ValueError:
        data = None
    if not isinstance(data, dict):
        out.write('FAIL\tnot a JSON object: {}\n'.format(path))
        return 1
    renames = {}
    for k in data:
        if k.startswith(OLD_QUOTA):
            rest = k[len(OLD_QUOTA):]
            if not rest or rest[0] == '_':
                renames[k] = NEW_QUOTA + rest
    if not renames:
        out.write('PASS\t{}: no old quota keys, nothing to do\n'.format(path))
        return 0
    for old, new in sorted(renames.items()):
        if new in data:
            out.write('FAIL\t{} has both {} and {}: fix it by hand\n'.format(path, old, new))
            return 1
    # rename in the text: a key is a quoted name followed by ':' (a string value is never followed by one); the
    # re-parse below proves only the top level keys moved
    n = [0]

    def sub(m):
        if m.group(1) in renames:
            n[0] += 1
            return '"{}"{}'.format(renames[m.group(1)], m.group(3))
        return m.group(0)
    new_text = re.sub(r'"(' + OLD_QUOTA + r'(_[A-Za-z0-9_]*)?)"(\s*:)', sub, text)
    want = {renames.get(k, k): v for k, v in data.items()}
    try:
        back = json.loads(new_text)
    except ValueError:
        back = None
    if back is None or _compact(back) != _compact(want) or n[0] != len(renames):
        out.write('FAIL\t{}: the renamed text does not read back as the same settings (nothing written)\n'.format(path))
        return 1
    for old, new in sorted(renames.items()):
        out.write('{}\t{} -> {}\n'.format('RENAME' if run else 'WOULD', old, new))
    if not run:
        out.write('PASS\t{}: {} key(s) to rename (dry run: nothing written; --run writes it)\n'.format(
            path, len(renames)))
        return 0
    bak, tmp = path + '.bak_before_settings_migrate', path + '.settings_migrate.tmp'
    if os.path.exists(bak):
        out.write('FAIL\t{} exists: an earlier migration\'s copy (nothing written)\n'.format(bak))
        return 1
    try:
        mode = os.stat(path).st_mode & 0o7777
    except OSError:
        mode = None
    try:
        with open(bak, 'w') as f:
            f.write(text)
    except OSError:
        out.write('FAIL\tcannot write {} (nothing changed)\n'.format(bak))
        return 1
    try:
        with open(tmp, 'w') as f:
            f.write(new_text)
        if mode is not None:
            os.chmod(tmp, mode)
        os.replace(tmp, path)
    except OSError:
        try:
            os.remove(tmp)
        except OSError:
            pass
        out.write('FAIL\tcannot replace {} (nothing changed)\n'.format(path))
        return 1
    out.write('PASS\t{}: {} key(s) renamed (old file kept as {})\n'.format(path, len(renames), bak))
    return 0


def main(argv=None, out=sys.stdout):
    try:
        args = build_parser().parse_args(argv)
    except SystemExit as e:
        return 64 if e.code else 0
    if args.cmd == 'settings-migrate':
        return settings_migrate(args.file, args.run, out)
    if args.cmd == 'stats':
        rows = [core_stats(n, r, p) for n, r, p in cores(args.core)]
        if args.json:
            out.write(json.dumps(rows, indent=1, default=str) + '\n')
        else:
            print_stats(rows, out)
        return 0
    if args.cmd == 'params':
        return params(args.core, args.diff, out, args.json)
    if args.cmd == 'check':
        res = run_checks(keys=not args.no_keys)
        if args.json:
            out.write(json.dumps([{'level': a, 'check': b, 'detail': c} for a, b, c in res], indent=1) + '\n')
        else:
            for a, b, c in res:
                out.write('{:<4}  {}{}\n'.format(a, b, (': ' + c) if c and a in ('WARN', 'FAIL') else ''))
            n = {k: sum(1 for r in res if r[0] == k) for k in ('PASS', 'WARN', 'FAIL')}
            out.write('== {} pass, {} warn, {} fail\n'.format(n['PASS'], n['WARN'], n['FAIL']))
        return 1 if any(r[0] in ('WARN', 'FAIL') for r in res) else 0
    if args.cmd == 'settings-check':
        return settings_check(args.file, args.expects, out)
    if args.cmd == 'jobs':
        rows = jobs()
        if args.json:
            out.write(json.dumps(rows, indent=1) + '\n')
        else:
            for r in rows:
                out.write('{:<12} {:<7} {:>7}  {:<14} {:<16} {} {}\n'.format(
                    r['core'], str(r['pid'] or '-'), age_text(r['age_sec']), r['class'], r['kind'], r['script'],
                    r['args']))
            if not rows:
                out.write('(no OSA process running)\n')
        return 0
    build_parser().print_help(out)
    return 64


if __name__ == '__main__':
    sys.exit(main())
