# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The C++ fits (cpp/bin/osa_regression_fit) beside the Python fits: the comparer and the switch.

The Python fits in this package stay the development version and the reference. The C++ fit reads a copy of
the inputs (its snapshot, $OSA_DATA/var/osa_regression_cpp/<model>/snapshot) and, in shadow, writes only
$OSA_DATA/var/osa_regression_cpp/<model>/ (corrections.json, history/, report/, last_fit.json). This module
fits the same snapshot in Python, at the C++ fit's own `generated` time, and compares the two:

    every field of corrections.json   numbers within TOLERANCE (1e-9, absolute), everything else equal
    the file's bytes                  json.dumps(indent=1, sort_keys=True) both ways: byte for byte expected
    the report                        <model>_regression.json and .html, byte for byte expected

Results: <shadow>/compare.json (the last), compare.txt (readable) and parity.jsonl (one line per compare).

The switch (default off: the Python fit writes the live corrections), first that is set:
    OSA_REGRESSION_FIT=python|cpp            the environment (the emergency switch)
    $OSA_DATA/var/osa_regression_cpp/fit.<model>   one word, python or cpp (osa_sip_regression_cpp.sh switch)
    else python
With cpp, automate/osa_sip_regression.sh fit runs the C++ fit with --live; a failed C++ fit writes nothing
and the last good corrections.json stays in force. The shadow compare runs either way unless parked
($OSA_DATA/var/osa_regression_cpp/shadow_parked or OSA_REGRESSION_SHADOW=off). OSA_REGRESSION=off still
turns every correction off where they are applied (apply.py): neither fit reads it.

    python3 -m osa_sip.regression.cpp_shadow compare --model sip [--data DIR]
    python3 -m osa_sip.regression.cpp_shadow engine --model sip            prints python or cpp
    python3 -m osa_sip.regression.cpp_shadow files A.json B.json           any two corrections files
Standard library only besides the fits themselves.
"""

from __future__ import annotations

import argparse
import datetime
import json
import math
import os
import sys
from pathlib import Path

from . import MODELS, report, store

TOLERANCE = 1e-9
PARITY_KEEP = 5000
ENGINES = ('python', 'cpp')


def shadow_dir(model: str, data_dir=None) -> Path:
    return Path(data_dir or store.default_data_dir()) / 'var' / 'osa_regression_cpp' / model


def engine(model: str, data_dir=None, env=None) -> tuple[str, str]:
    """(python|cpp, why): OSA_REGRESSION_FIT (a parity / dev hook), else python. The live corrections in osa_public
    are always the Python fit's (automate/osa_sip_regression.sh)."""
    env = os.environ if env is None else env
    v = env.get('OSA_REGRESSION_FIT', '').strip().lower()
    if v in ENGINES:
        return v, 'OSA_REGRESSION_FIT'
    return 'python', 'default'           # 11/23/2026: no fit.<model> switch file (osa_public fits in Python)


def parked(data_dir=None, env=None) -> bool:
    env = os.environ if env is None else env
    if env.get('OSA_REGRESSION_SHADOW', '').strip().lower() in ('off', '0', 'no', 'false'):
        return True
    return (Path(data_dir or store.default_data_dir()) / 'var' / 'osa_regression_cpp' / 'shadow_parked').exists()


def python_fit(model: str, data_dir, now: datetime.datetime, apis=('webull',)) -> dict:
    if model == 'sip':
        from . import sip_model
        return sip_model.fit(Path(data_dir), now=now)
    from . import trader_model
    return trader_model.fit(Path(data_dir), now=now, apis=tuple(apis))


def full_doc(model: str, doc: dict, host: str) -> dict:
    """What store.write writes, through JSON (tuples become lists), for a like-for-like compare."""
    return json.loads(json.dumps({'schema': store.SCHEMA, 'model': model, 'host': host, **doc}, default=str))


def _num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def diff(py, cpp, tol: float = TOLERANCE, path: str = '') -> dict:
    """Field by field: {'fields', 'exact', 'within', 'differ': [...], 'type_notes': [...]}."""
    out = {'fields': 0, 'exact': 0, 'within': 0, 'differ': [], 'type_notes': []}

    def walk(a, b, p):
        if isinstance(a, dict) and isinstance(b, dict):
            for k in sorted(set(a) | set(b)):
                q = f"{p}.{k}" if p else str(k)
                if k not in a or k not in b:
                    out['fields'] += 1
                    out['differ'].append({'path': q, 'python': a.get(k, '<missing>'), 'cpp': b.get(k, '<missing>')})
                    continue
                walk(a[k], b[k], q)
            return
        if isinstance(a, list) and isinstance(b, list):
            if len(a) != len(b):
                out['fields'] += 1
                out['differ'].append({'path': p + '[len]', 'python': len(a), 'cpp': len(b)})
            for i, (x, y) in enumerate(zip(a, b)):
                walk(x, y, f"{p}[{i}]")
            return
        out['fields'] += 1
        if _num(a) and _num(b):
            if type(a) is not type(b):
                out['type_notes'].append({'path': p, 'python': type(a).__name__, 'cpp': type(b).__name__})
            fa, fb = float(a), float(b)
            if fa == fb or (math.isnan(fa) and math.isnan(fb)):
                out['exact'] += 1
            elif abs(fa - fb) <= tol:
                out['within'] += 1
            else:
                out['differ'].append({'path': p, 'python': a, 'cpp': b, 'delta': fb - fa})
            return
        if a == b and type(a) is type(b):
            out['exact'] += 1
        else:
            out['differ'].append({'path': p, 'python': a, 'cpp': b})

    walk(py, cpp, path)
    return out


def _read(path: Path) -> str | None:
    try:
        return path.read_text(encoding='utf-8')
    except OSError:
        return None


def compare(model: str, data_dir=None, shadow=None, snapshot=None, tol: float = TOLERANCE, apis=('webull',),
            write: bool = True) -> dict:
    """Fit the C++ fit's snapshot in Python and compare (see the module doc). The result dict is written
    to compare.json / compare.txt / parity.jsonl in the shadow folder unless write is False."""
    data = Path(data_dir or store.default_data_dir())
    sd = Path(shadow) if shadow else shadow_dir(model, data)
    snap = Path(snapshot) if snapshot else sd / 'snapshot'
    res = {'model': model, 'compared': store.stamp_now(), 'python': sys.version.split()[0], 'tolerance': tol,
           'snapshot': str(snap)}
    cpp_text = _read(sd / 'corrections.json')
    try:
        cpp = json.loads(cpp_text) if cpp_text is not None else None
    except ValueError:
        cpp = None
    if not isinstance(cpp, dict) or not cpp.get('generated'):
        res.update(result='no C++ fit', match=False)
        return _finish(res, sd, write)
    res['generated'] = cpp['generated']
    try:
        now = store.aware(datetime.datetime.fromisoformat(str(cpp['generated'])))
        doc = python_fit(model, snap, now, apis)
    except Exception as error:      # noqa: BLE001 - the Python fit failing on the snapshot is a result too
        res.update(result=f"Python fit failed: {type(error).__name__}: {error}", match=False)
        return _finish(res, sd, write)
    py_full = full_doc(model, doc, str(cpp.get('host', store.host())))
    py_text = json.dumps({'schema': store.SCHEMA, 'model': model, 'host': py_full['host'], **doc},
                         indent=1, sort_keys=True, default=str)
    d = diff(py_full, cpp, tol)
    res.update(fields=d['fields'], exact=d['exact'], within_tolerance=d['within'], differ=len(d['differ']),
               differences=d['differ'][:50], type_notes=d['type_notes'][:20], bytes_equal=py_text == cpp_text)
    rep_json = _read(sd / 'report' / f"{model}_regression.json")
    rep_html = _read(sd / 'report' / f"{model}_regression.html")
    py_rep_json = json.dumps(doc, indent=1, sort_keys=True, default=str)
    py_rep_html = report.render(model, doc, 'Applied automatically by every SIP run and SIP trader cycle '
                                            '(OSA_REGRESSION=off turns it off).')
    res['report_json_equal'] = rep_json == py_rep_json
    res['report_html_equal'] = rep_html == py_rep_html
    res['match'] = not d['differ'] and res['report_json_equal'] and res['report_html_equal']
    res['result'] = ('match' if res['match'] else
                     f"{len(d['differ'])} field(s) differ" if d['differ'] else 'fields match, report differs')
    return _finish(res, sd, write)


def text_report(res: dict) -> str:
    lines = [f"SIP regression C++ shadow: {res['model']}  ({res.get('compared')}, Python {res.get('python')})",
             f"  C++ fit:   {res.get('generated', '-')}   snapshot {res.get('snapshot')}",
             f"  result:    {res.get('result')}"]
    if 'fields' in res:
        lines += [f"  fields:    {res['fields']} compared, {res['exact']} exact, {res['within_tolerance']} within "
                  f"{res['tolerance']:g}, {res['differ']} differ",
                  f"  file:      {'byte for byte equal' if res.get('bytes_equal') else 'bytes differ (values compared above)'}",
                  f"  report:    json {'equal' if res.get('report_json_equal') else 'DIFFERS'}, "
                  f"html {'equal' if res.get('report_html_equal') else 'DIFFERS'}"]
        for x in res.get('differences') or []:
            lines.append(f"    {x['path']}: python {x['python']!r}  cpp {x['cpp']!r}"
                         + (f"  (delta {x['delta']:.3g})" if 'delta' in x else ''))
        for x in res.get('type_notes') or []:
            lines.append(f"    type {x['path']}: python {x['python']}, cpp {x['cpp']}")
    return '\n'.join(lines) + '\n'


def _finish(res: dict, sd: Path, write: bool) -> dict:
    if not write:
        return res
    sd.mkdir(parents=True, exist_ok=True)
    for name, text in (('compare.json', json.dumps(res, indent=1, sort_keys=True, default=str)),
                       ('compare.txt', text_report(res))):
        tmp = sd / f".{name}.{os.getpid()}.tmp"
        tmp.write_text(text, encoding='utf-8')
        os.replace(tmp, sd / name)
    line = {k: res.get(k) for k in ('compared', 'generated', 'result', 'match', 'fields', 'exact',
                                    'within_tolerance', 'differ', 'bytes_equal', 'report_json_equal',
                                    'report_html_equal', 'python')}
    path = sd / 'parity.jsonl'
    with open(path, 'a', encoding='utf-8') as f:
        f.write(json.dumps(line, default=str) + '\n')
    try:
        rows = path.read_text(encoding='utf-8').splitlines()
        if len(rows) > PARITY_KEEP:
            tmp = sd / f".parity.{os.getpid()}.tmp"
            tmp.write_text('\n'.join(rows[-PARITY_KEEP:]) + '\n', encoding='utf-8')
            os.replace(tmp, path)
    except OSError:
        pass
    return res


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description='SIP regression models: the C++ fit beside the Python fit')
    sub = p.add_subparsers(dest='command', required=True)
    c = sub.add_parser('compare', help='fit the C++ snapshot in Python and compare')
    c.add_argument('--model', choices=MODELS, required=True)
    c.add_argument('--data', default=None)
    c.add_argument('--shadow', default=None, help='the C++ fit folder (default var/osa_regression_cpp/<model>)')
    c.add_argument('--snapshot', default=None)
    c.add_argument('--tol', type=float, default=TOLERANCE)
    c.add_argument('--apis', default='webull')
    c.add_argument('--no-write', action='store_true')
    c.add_argument('--json', action='store_true')
    e = sub.add_parser('engine', help='which fit writes the live corrections: python or cpp')
    e.add_argument('--model', choices=MODELS, required=True)
    e.add_argument('--data', default=None)
    f = sub.add_parser('files', help='compare two corrections files field by field')
    f.add_argument('python_file')
    f.add_argument('cpp_file')
    f.add_argument('--tol', type=float, default=TOLERANCE)
    args = p.parse_args(argv)
    if args.command == 'engine':
        name, why = engine(args.model, args.data)
        print(f"{name} ({why}){' shadow parked' if parked(args.data) else ''}")
        return 0
    if args.command == 'files':
        a = json.loads(Path(args.python_file).read_text(encoding='utf-8'))
        b = json.loads(Path(args.cpp_file).read_text(encoding='utf-8'))
        d = diff(a, b, args.tol)
        print(f"{d['fields']} fields: {d['exact']} exact, {d['within']} within {args.tol:g}, {len(d['differ'])} differ")
        for x in d['differ'][:50]:
            print(f"  {x['path']}: {x['python']!r} vs {x['cpp']!r}")
        return 0 if not d['differ'] else 1
    res = compare(args.model, args.data, args.shadow, args.snapshot, args.tol, tuple(args.apis.split(',')),
                  write=not args.no_write)
    print(json.dumps(res, indent=1, default=str) if args.json else text_report(res), end='' if not args.json else '\n')
    return 0 if res.get('match') else 1


if __name__ == '__main__':
    sys.exit(main())
