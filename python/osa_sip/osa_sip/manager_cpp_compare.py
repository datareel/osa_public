# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The plan-only comparer: what the C++ manager (cpp/bin/osa_*_manager plan-only) said it would start on a day, against
what the Python manager really started that day (its history.jsonl and log), as a report.

    python3 -m osa_sip.manager_cpp_compare --manager sip [--day YYYY-MM-DD] [--plan-dir D] [--py-dir D] [--log F]
                                           [--out DIR] [--json]
    --manager sip | trader[:paper] | regression[:sip] | news

Every Python start is MATCHED when the follower's retro decision for that second is the same start (kind, reason,
profile), or a live C++ start with the same kind and reason is within --tolerance seconds; EXPLAINED when it is a run
command the follower cannot see (a `run` by hand, a news wake, model params) and the log shows it; else MISSING (with
why: the follower was not running, or the C++ decision differed). Every live C++ start with no Python start near it is
EXTRA (unless the node gate refused it, or Python was paused / draining then). SIP also counts stops and the "next run"
predictions that differed; news compares each API's next poll time; regression each check.

Reads only: the plan folder, the Python manager's history.jsonl and log (no lock, no state change). Writes the report
to --out (default the plan folder): compare_<day>.txt and compare_<day>.json. Exit 0 = no unexplained difference,
2 = differences, 1 = nothing to compare. Standard library only.
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
import re
import sys


def var_dir():
    return os.environ.get('OSAvar') or os.path.join(os.environ.get('OSA_DATA') or os.path.expanduser('~/osa_data'), 'var')


def log_dir():
    return os.environ.get('OSAlogs') or os.path.join(os.environ.get('OSA_DATA') or os.path.expanduser('~/osa_data'), 'logs')


def defaults(manager):
    """(plan dir, python state dir, python log) of a manager name: sip, trader:<unit>, regression:<model>, news."""
    kind, _, sub = manager.partition(':')
    v = var_dir()
    if kind == 'sip':
        return (os.path.join(v, 'osa_sip_manager_cpp_plan'), os.environ.get('OSA_SIP_MANAGER_DIR') or
                os.path.join(v, 'osa_sip_manager'), os.path.join(log_dir(), 'osa_sip_manager.log'))
    if kind == 'trader':
        unit = sub or 'paper'
        return (os.path.join(v, 'osa_sip_trader_manager_cpp_plan', unit), os.path.join(v, 'osa_sip_trader_manager', unit),
                os.path.join(log_dir(), f'osa_sip_trader_manager_{unit}.log'))
    if kind == 'regression':
        model = sub or 'sip'
        return (os.path.join(v, 'osa_regression_manager_cpp_plan', model), os.path.join(v, 'osa_regression_manager', model),
                os.path.join(log_dir(), f'osa_sip_regression_manager_{model}.log'))
    if kind == 'news':
        return (os.path.join(v, 'osa_news_manager_cpp_plan'), os.path.join(v, 'osa_news_manager'),
                os.path.join(log_dir(), 'osa_news_manager.log'))
    raise ValueError(f"unknown manager {manager}")


def read_jsonl(path):
    out = []
    try:
        with open(path, encoding='utf-8') as handle:
            for line in handle:
                try:
                    out.append(json.loads(line))
                except ValueError:
                    pass
    except OSError:
        pass
    return out


def day_bounds(day):
    a = datetime.datetime.combine(day, datetime.time(0, 0)).timestamp()
    b = datetime.datetime.combine(day + datetime.timedelta(days=1), datetime.time(0, 0)).timestamp()
    return a, b


def hms(t):
    return datetime.datetime.fromtimestamp(t).strftime('%H:%M:%S') if t else '-'


LOG_TIME = re.compile(r'^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d) ')


def log_commands(path, day):
    """[(time, text)] of the 'command: ...' lines of the Python manager's log on the day."""
    out = []
    for p in (path + '.1', path):
        try:
            with open(p, encoding='utf-8', errors='replace') as handle:
                for line in handle:
                    m = LOG_TIME.match(line)
                    if not m or ' command: ' not in line:
                        continue
                    t = datetime.datetime.strptime(m.group(1), '%Y-%m-%d %H:%M:%S')
                    if t.date() == day:
                        out.append((t.timestamp(), line.split(' command: ', 1)[1].strip()))
        except OSError:
            pass
    return out


def coverage(plan):
    """[(from, to)] the follower was running, from its notes (started / stopped) and its entries."""
    spans, start, last = [], None, None
    for e in plan:
        t = e.get('t') or 0
        if e.get('type') == 'note' and 'follower started' in str(e.get('note')):
            if start is not None:
                spans.append((start, last or start))
            start = t
        elif e.get('type') == 'note' and 'follower stopped' in str(e.get('note')):
            if start is not None:
                spans.append((start, t))
            start = None
        last = max(last or 0, t)
    if start is not None:
        spans.append((start, max(last or start, datetime.datetime.now().timestamp())))
    return spans


def covered(spans, t):
    return any(a - 5 <= t <= b + 5 for a, b in spans)


def compare(manager, day, plan_dir, py_dir, log_path, tolerance=5.0):
    kind = manager.partition(':')[0]
    a, b = day_bounds(day)
    plan = [e for e in read_jsonl(os.path.join(plan_dir, f"plan_{day:%Y%m%d}.jsonl")) if a <= (e.get('t') or 0) < b]
    hist = [h for h in read_jsonl(os.path.join(py_dir, 'history.jsonl')) if a <= (h.get('start') or 0) < b]
    rep = {'manager': manager, 'day': str(day), 'plan_dir': plan_dir, 'py_dir': py_dir, 'plan_entries': len(plan),
           'python_starts': 0, 'matched': 0, 'matched_live': 0, 'explained': 0, 'missing': [], 'mismatched': [],
           'extra': [], 'stops': {}, 'next_differences': 0, 'polls': {}, 'checks': {}, 'coverage': [],
           'timing': {}}
    spans = coverage(plan)
    rep['coverage'] = [[hms(x), hms(y)] for x, y in spans]
    if not plan:
        rep['verdict'] = 'NO PLAN'
        return rep
    commands = log_commands(log_path, day)
    retro = [e for e in plan if e.get('type') == 'retro' and e.get('source') != 'night_list']
    live = [e for e in plan if e.get('type') == 'start']

    def key_py(h):
        return (h.get('kind'), h.get('reason'), h.get('profile') if kind == 'sip' else None)

    def key_cpp(c):
        return (c.get('kind'), c.get('reason'), c.get('profile') if kind == 'sip' else None)

    if kind == 'news':
        polls = [e for e in plan if e.get('type') == 'poll']
        by_api = {}
        for e in polls:
            s = by_api.setdefault(e.get('api'), {'polls': 0, 'compared': 0, 'equal': 0, 'lag_max': 0.0, 'lags': []})
            s['polls'] += 1
            if 'match' in e:
                s['compared'] += 1
                s['equal'] += bool(e['match'])
                if not e['match']:
                    rep['mismatched'].append({'t': hms(e['t']), 'api': e.get('api'), 'cpp': e.get('cpp'),
                                              'python': e.get('python')})
            if e.get('lag_sec') is not None:
                s['lags'].append(e['lag_sec'])
        for s in by_api.values():
            lags = sorted(s.pop('lags'))
            s['lag_median'] = lags[len(lags) // 2] if lags else None
            s['lag_max'] = lags[-1] if lags else None
        rep['polls'] = by_api
        rep['python_starts'] = len(hist)
        rep['matched'] = sum(s['equal'] for s in by_api.values())
        rep['verdict'] = 'EQUAL' if not rep['mismatched'] else 'DIFFER'
        return rep

    if kind == 'regression':
        checks = [e for e in plan if e.get('type') in ('check', 'retro')]
        rep['checks'] = {'checks': len(checks), 'equal': sum(1 for e in checks if e.get('match')),
                         'fits_python': sum(1 for e in checks if (e.get('python') or {}).get('fit')),
                         'fits_cpp': sum(1 for e in checks if (e.get('cpp') or {}).get('fit'))}
        for e in checks:
            if not e.get('match') and not e.get('explained'):
                rep['mismatched'].append({'t': hms(e['t']), 'cpp': e.get('cpp'), 'python': e.get('python')})
            elif not e.get('match'):
                rep['explained'] += 1
        rep['python_starts'] = len(hist)
        fit_starts = {round(h['start']) for h in hist}
        for e in checks:
            if (e.get('python') or {}).get('fit'):
                fit_starts.discard(round(e['t']))
        for t in sorted(fit_starts):
            if not covered(spans, t):
                continue
            rep['missing'].append({'t': hms(t), 'why': 'no check entry at this fit start'})
        rep['matched'] = rep['checks']['equal']
        rep['verdict'] = 'EQUAL' if not rep['mismatched'] and not rep['missing'] else 'DIFFER'
        return rep

    used_live = set()
    deltas = []
    for h in sorted(hist, key=lambda x: x['start']):
        s = h['start']
        rep['python_starts'] += 1
        r = next((e for e in retro if abs(e['t'] - s) < 0.01), None)
        lv = None
        for i, e in enumerate(live):
            if i not in used_live and abs(e['t'] - s) <= tolerance and key_cpp(e.get('cpp') or {}) == key_py(h):
                lv = i
                break
        if lv is not None:
            used_live.add(lv)
            deltas.append(live[lv]['t'] - s)
        if r is not None and r.get('match'):
            if r.get('explained'):
                rep['explained'] += 1
            else:
                rep['matched'] += 1
            continue
        if lv is not None:
            rep['matched_live'] += 1
            continue
        near = [c for t, c in commands if s - 600 <= t <= s + 2]
        if near and (h.get('kind') == 'manual' or h.get('reason') == 'asked for by hand'):
            rep['explained'] += 1
            continue
        item = {'t': hms(s), 'python': {k: h.get(k) for k in ('kind', 'profile', 'reason', 'result')}}
        if r is not None:
            item['cpp'] = r.get('cpp')
            item['why'] = 'the C++ decision for that second differed'
            rep['mismatched'].append(item)
        else:
            item['why'] = 'the follower was not running' if not covered(spans, s) else 'no C++ decision found'
            (rep['missing'] if covered(spans, s) else rep.setdefault('not_covered', [])).append(item)
    starts = sorted(h['start'] for h in hist)
    for i, e in enumerate(live):
        if i in used_live:
            continue
        if e.get('gate_refused'):
            continue
        if any(abs(s - e['t']) <= tolerance for s in starts):
            continue          # a start at that time with another reason: already counted as mismatched above
        rep['extra'].append({'t': hms(e['t']), 'cpp': e.get('cpp')})
    if deltas:
        deltas.sort()
        rep['timing'] = {'live_minus_python_median': round(deltas[len(deltas) // 2], 3),
                         'min': round(deltas[0], 3), 'max': round(deltas[-1], 3), 'n': len(deltas)}
    if kind == 'sip':
        stops_py = [h for h in hist if h.get('result') == 'stopped']
        stops_cpp = [e for e in plan if e.get('type') == 'stop']
        matched = sum(1 for h in stops_py if any(abs(e['t'] - h['end']) <= 30 for e in stops_cpp))
        rep['stops'] = {'python': len(stops_py), 'cpp': len(stops_cpp), 'matched': matched}
        rep['next_differences'] = sum(1 for e in plan if e.get('type') == 'next')
        nl = [e for e in plan if e.get('source') == 'night_list']
        rep['night_list'] = {'passes': len(nl), 'equal': sum(1 for e in nl if e.get('match'))}
    bad = rep['missing'] or rep['mismatched'] or rep['extra'] or rep['next_differences'] or \
        (rep['stops'] and rep['stops']['python'] != rep['stops']['matched'])
    rep['verdict'] = 'DIFFER' if bad else 'EQUAL'
    return rep


def text(rep):
    lines = [f"C++ {rep['manager']} manager, plan-only against the Python manager, {rep['day']}: {rep['verdict']}",
             f"  plan {rep['plan_dir']} ({rep['plan_entries']} entries), Python {rep['py_dir']}",
             f"  follower running: {', '.join(f'{a}-{b}' for a, b in rep['coverage']) or 'never'}",
             f"  Python starts {rep['python_starts']}: matched {rep['matched']} (retro), {rep['matched_live']} (live), "
             f"explained {rep['explained']}, mismatched {len(rep['mismatched'])}, missing {len(rep['missing'])}, "
             f"extra C++ starts {len(rep['extra'])}"]
    if rep.get('not_covered'):
        lines.append(f"  not compared (follower down): {len(rep['not_covered'])}")
    if rep.get('timing'):
        t = rep['timing']
        lines.append(f"  live C++ start - Python start: median {t['live_minus_python_median']} s "
                     f"(min {t['min']}, max {t['max']}, n {t['n']})")
    if rep.get('stops'):
        lines.append(f"  stops: Python {rep['stops']['python']}, C++ {rep['stops']['cpp']}, matched {rep['stops']['matched']}; "
                     f"next-run predictions that differed: {rep['next_differences']}")
    if rep.get('night_list'):
        lines.append(f"  night list passes: {rep['night_list']['passes']}, equal {rep['night_list']['equal']}")
    if rep.get('checks'):
        c = rep['checks']
        lines.append(f"  checks {c['checks']}, equal {c['equal']}, fits Python {c['fits_python']} / C++ {c['fits_cpp']}")
    for api, s in sorted((rep.get('polls') or {}).items()):
        lines.append(f"  {api:<12} polls {s['polls']:>4}, next due compared {s['compared']:>4}, equal {s['equal']:>4}, "
                     f"start lag median {s['lag_median']} s, max {s['lag_max']} s")
    for name in ('mismatched', 'missing', 'extra'):
        for item in rep[name][:40]:
            lines.append(f"  {name.upper():<10} {item}")
    return '\n'.join(lines)


def main(argv=None):
    p = argparse.ArgumentParser(prog='manager_cpp_compare', description='C++ plan-only manager vs the Python manager')
    p.add_argument('--manager', required=True, help='sip | trader[:UNIT] | regression[:MODEL] | news')
    p.add_argument('--day', default=None, help='YYYY-MM-DD (default today)')
    p.add_argument('--plan-dir', default=None)
    p.add_argument('--py-dir', default=None)
    p.add_argument('--log', default=None, help="the Python manager's log (for the run commands)")
    p.add_argument('--out', default=None, help='report folder (default the plan folder)')
    p.add_argument('--tolerance', type=float, default=5.0)
    p.add_argument('--json', action='store_true', help='print the JSON report instead of the text')
    args = p.parse_args(argv)
    if 'TZ' not in os.environ:
        os.environ['TZ'] = 'America/New_York'
    try:
        import time
        time.tzset()
    except AttributeError:
        pass
    plan_dir, py_dir, log_path = defaults(args.manager)
    plan_dir, py_dir, log_path = args.plan_dir or plan_dir, args.py_dir or py_dir, args.log or log_path
    day = datetime.datetime.strptime(args.day, '%Y-%m-%d').date() if args.day else datetime.date.today()
    rep = compare(args.manager, day, plan_dir, py_dir, log_path, args.tolerance)
    out = args.out or plan_dir
    try:
        os.makedirs(out, exist_ok=True)
        with open(os.path.join(out, f"compare_{day:%Y%m%d}.json"), 'w') as handle:
            json.dump(rep, handle, indent=1, default=str)
        with open(os.path.join(out, f"compare_{day:%Y%m%d}.txt"), 'w') as handle:
            handle.write(text(rep) + '\n')
    except OSError as error:
        print(f"WARNING - report not written to {out}: {error}", file=sys.stderr)
    print(json.dumps(rep, indent=1, default=str) if args.json else text(rep))
    return 1 if rep['verdict'] == 'NO PLAN' else 0 if rep['verdict'] == 'EQUAL' else 2


if __name__ == '__main__':
    sys.exit(main())
