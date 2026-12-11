# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Replay the real fits: each fit kept in var/osa_regression/<model>/history/ is fitted again, in C++ and in
Python, on its inputs as they stood at its time, and the three are compared.

The inputs are rebuilt read-only from the data folder into a scratch folder (never the data folder):
  ledgers                  trading/<api>/<mode>/<day>.jsonl, the days up to the fit, records up to its time
                           (the ledgers are append-only, in time order)
  sip_session_scores.json  the days up to the fit, a session kept only once it was final by the fit's time
                           (its `updated`; final sessions never change after)
  learning.jsonl           the session days validated by the fit's time (16:35 the same day)
That is exact for the ledgers and the final sessions, an approximation for the validation's timing and for
sessions that were still open (the trader model reads their trades for missed winners): so the replay
reports C++ against Python on every rebuilt snapshot (the port's parity) apart from C++ and Python against
the real fit (how well the inputs could be rebuilt; older fits were also made by older code).

    python3 -m osa_sip.regression.cpp_replay --data ~/osa_data --scratch DIR [--model sip] [--last N]
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

from .. import prod_bin
from . import MODELS, store
from .cpp_shadow import TOLERANCE, diff, full_doc, python_fit

VALIDATED_AT = datetime.time(16, 35)


def _local_naive(t: datetime.datetime) -> datetime.datetime:
    return store.aware(t).astimezone().replace(tzinfo=None)


def rebuild(data: Path, out: Path, at: datetime.datetime, model: str, apis=('webull',)) -> None:
    """The fit's inputs as they stood at `at` (aware), copied into `out` (cleared first)."""
    data, out = Path(data).resolve(), Path(out).resolve()
    if out == data or data in out.parents:
        raise ValueError(f"the scratch folder {out} is inside the data folder {data}")
    local = _local_naive(at)
    stamp = local.isoformat(timespec='seconds')
    if out.exists():
        shutil.rmtree(out)
    v_in, v_out = data / 'screeners' / 'sip' / 'validation', out / 'screeners' / 'sip' / 'validation'
    v_out.mkdir(parents=True)
    src = v_in / 'learning.jsonl'
    if src.exists():
        keep = []
        for line in src.read_text(encoding='utf-8').splitlines():
            try:
                day = datetime.date.fromisoformat(json.loads(line).get('session_day'))
            except (ValueError, TypeError, AttributeError):
                keep.append(line)
                continue
            if day < local.date() or (day == local.date() and local.time() >= VALIDATED_AT):
                keep.append(line)
        (v_out / 'learning.jsonl').write_text(''.join(x + '\n' for x in keep), encoding='utf-8')
    src = v_in / 'sip_session_scores.json'
    if src.exists():
        doc = json.loads(src.read_text(encoding='utf-8'))
        days = {}
        for day, d in (doc.get('days') or {}).items():
            if day > str(local.date()):
                continue
            d = dict(d)
            sessions = {}
            for phase, s in (d.get('sessions') or {}).items():
                if s.get('status') == 'final' and str(s.get('updated', '')) <= stamp.replace('T', ' ')[:16]:
                    sessions[phase] = s
            d['sessions'] = sessions
            days[day] = d
        doc['days'] = days
        (v_out / 'sip_session_scores.json').write_text(json.dumps(doc), encoding='utf-8')
    if model != 'sip_trader':
        return
    for api in apis:
        for mode in ('paper', 'live'):
            d = data / 'trading' / api / mode
            if not d.is_dir():
                continue
            o = out / 'trading' / api / mode
            o.mkdir(parents=True)
            for p in sorted(d.glob('*.jsonl')):
                try:
                    day = datetime.date.fromisoformat(p.stem)
                except ValueError:
                    continue
                if day > local.date():
                    continue
                lines = []
                for line in p.read_text(encoding='utf-8').splitlines():
                    try:
                        t = json.loads(line).get('time')
                    except (ValueError, AttributeError):
                        continue        # a torn line: the ledger skips it too
                    if t is None or str(t) <= stamp:
                        lines.append(line)
                if day < local.date() or lines:
                    (o / p.name).write_text(''.join(x + '\n' for x in lines), encoding='utf-8')


def cpp_fit(binary: str, model: str, snap: Path, generated: str, apis=('webull',)) -> dict | None:
    r = subprocess.run([binary, '--model', model, '--data', str(snap), '--no-snapshot', '--dry-run',
                        '--now', generated, '--apis', ','.join(apis)], capture_output=True, text=True, timeout=120)
    if r.returncode != 0:
        return None
    text = r.stdout.rsplit('\n', 2)[0]                  # the document, then the summary line
    return json.loads(text)


def replay(data: Path, scratch: Path, binary: str, models=MODELS, last: int | None = None, tol=TOLERANCE,
           apis=('webull',), log=print) -> dict:
    out = {}
    for model in models:
        hist = sorted((store.model_dir(model, data) / 'history').glob('*.json'))
        if last:
            hist = hist[-last:]
        counts = {'fits': 0, 'cpp_eq_python': 0, 'cpp_eq_real': 0, 'python_eq_real': 0, 'cpp_failed': 0,
                  'python_failed': 0, 'port_differences': []}
        for path in hist:
            try:
                real = json.loads(path.read_text(encoding='utf-8'))
                at = store.aware(datetime.datetime.fromisoformat(str(real['generated'])))
            except (OSError, ValueError, KeyError):
                continue
            counts['fits'] += 1
            snap = Path(scratch) / f"replay_{model}"
            rebuild(data, snap, at, model, apis)
            cpp = cpp_fit(binary, model, snap, str(real['generated']), apis)
            try:
                py = full_doc(model, python_fit(model, snap, at, apis), str(real.get('host')))
            except Exception:           # noqa: BLE001
                py = None
            if cpp is not None:
                cpp['host'] = real.get('host')          # the replay runs here; the real fit ran on its own host
            if cpp is None:
                counts['cpp_failed'] += 1
            if py is None:
                counts['python_failed'] += 1
            if cpp is None or py is None:
                if (cpp is None) == (py is None):
                    counts['cpp_eq_python'] += 1        # both refuse the same inputs
                continue
            d = diff(py, cpp, tol)
            if not d['differ']:
                counts['cpp_eq_python'] += 1
            else:
                counts['port_differences'].append({'fit': path.name, 'differ': d['differ'][:5]})
            counts['cpp_eq_real'] += not diff(real, cpp, tol)['differ']
            counts['python_eq_real'] += not diff(real, py, tol)['differ']
        log(f"{model}: {counts['fits']} real fits replayed: C++ = Python on {counts['cpp_eq_python']}, "
            f"C++ = the real fit on {counts['cpp_eq_real']}, Python = the real fit on {counts['python_eq_real']} "
            f"(C++ failed {counts['cpp_failed']}, Python failed {counts['python_failed']})")
        out[model] = counts
    return out


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description='Replay the real regression fits in C++ and Python')
    p.add_argument('--data', default=str(store.default_data_dir()))
    p.add_argument('--scratch', required=True)
    p.add_argument('--binary', default=str(prod_bin.prod_bin('osa_regression_fit')))     # osa_prod's build
    p.add_argument('--model', choices=MODELS, default=None)
    p.add_argument('--last', type=int, default=None)
    p.add_argument('--json', default=None, help='write the counts here')
    args = p.parse_args(argv)
    if not os.access(args.binary, os.X_OK):
        print(f"ERROR - {args.binary} is not built", file=sys.stderr)
        return 2
    res = replay(Path(args.data), Path(args.scratch), args.binary, (args.model,) if args.model else MODELS, args.last)
    if args.json:
        Path(args.json).write_text(json.dumps(res, indent=1, default=str), encoding='utf-8')
    return 0 if all(not r['port_differences'] for r in res.values()) else 1


if __name__ == '__main__':
    sys.exit(main())
