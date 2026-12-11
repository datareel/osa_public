# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The lean Python export gate (retire-python-prepass; inputs_cpp.lean_export, the switch py_export.<core>): on recorded
production snapshots, a live-shaped production run with the full Python export and the same run with the lean one
must publish the same files byte for byte, and the export time of each is measured.

Each snapshot runs through cli.production_cpp as shadows_off_check.run_side runs it (pool, inputs and regime cpp,
every Python check OFF as live since 11/09, no network: the snapshot answers, the C++ gather in replay mode):

    full    OSA_SIP_PY_EXPORT=full (today)
    lean    OSA_SIP_PY_EXPORT=lean

With --fallback two more runs force the C++ gather to fail (its wait() reports an error after the process ended), so
osa_sip_run publishes from the Python folder: the full export's folder vs the lean folder completed by
run_inputs.complete_export. They must publish the same files too (the fallback is unchanged by the lean export).

Compared: every file under the scratch data folders (shadows_off_check.compare: not the checks' records, scratch and
work folders, logs; gzip files on their content). Timing: production.jsonl export_sec (snapshot load + the Python
export) of each side.

    python3 -m osa_sip.prepass_check [--data-dir DIR] [--last N | --stamp STAMP ...] [--fallback] [--keep DIR] [--json]
    python3 -m osa_sip.prepass_check --inputs-only [--last N | --stamp STAMP ...] [--json]

--inputs-only (the cheap form, a few seconds a snapshot): the two things the published files depend on, byte for
byte. (1) The C++ gather (replay mode: the recorded news, hot list and profile table) run on the full and on the lean
Python folder writes the same folder: osa_sip_run publishes from it, so the same published files. (2) The lean folder
completed by run_inputs.complete_export equals the full export: the folder the fallback publishes from. Also times
the full and the lean export (the saving of a run).

Exit 0 when every snapshot matches, 1 when one differs or fails, 2 when none could be run.
"""
from __future__ import annotations

import argparse
import json
import shutil
import statistics
import sys
import tempfile
from pathlib import Path
from unittest import mock

from . import shadows_off_check as soc
from . import snapshot
from .config import Paths, default_data_dir

FULL = {**soc.OFF_ENV, 'OSA_SIP_PY_EXPORT': 'full'}
LEAN = {**soc.OFF_ENV, 'OSA_SIP_PY_EXPORT': 'lean'}


def _record(root: Path) -> dict:
    try:
        return json.loads((root / 'var' / 'osa_sip_run_cpp' / 'production.jsonl').read_text().splitlines()[-1])
    except (OSError, ValueError, IndexError):
        return {}


def forced_gather_failure():
    """The C++ gather reports a failure once its process ended (the Python folder is then published)."""
    from . import inputs_cpp
    real = inputs_cpp.Gather.wait

    def wait(self):
        real(self)
        if not self.error:
            self.error = 'forced failure (prepass_check --fallback)'
        return False
    return mock.patch.object(inputs_cpp.Gather, 'wait', wait)


def side(folder: Path, root: Path, real: Path, env: dict, fail: bool = False) -> dict:
    if fail:
        with forced_gather_failure():
            out = soc.run_side(folder, root, real, env)
    else:
        out = soc.run_side(folder, root, real, env)
    rec = _record(root)
    out['export_sec'] = rec.get('export_sec')
    out['py_export'] = rec.get('py_export')
    out['published_from'] = (rec.get('inputs_gather') or {}).get('published_from')
    return out


def pair(folder: Path, real: Path, work: Path, fail: bool) -> dict:
    tag = 'fb_' if fail else ''
    a = side(folder, work / f'{tag}full' / 'data', real, FULL, fail)
    b = side(folder, work / f'{tag}lean' / 'data', real, LEAN, fail)
    rec = {'full': a, 'lean': b, **soc.compare(work / f'{tag}full' / 'data', work / f'{tag}lean' / 'data')}
    want_from = 'python' if fail else 'cpp'
    for name, s in (('full', a), ('lean', b)):
        if s.get('error') or s.get('published') != 'cpp':
            rec['match'] = False
            rec.setdefault('problem', []).append(f"{name}: published {s.get('published')} {s.get('error') or s.get('why') or ''}")
        if s.get('published_from') != want_from:
            rec['match'] = False
            rec.setdefault('problem', []).append(f"{name}: published from {s.get('published_from')}, not {want_from}")
    if not str(b.get('py_export') or '').startswith('lean'):
        rec['match'] = False
        rec.setdefault('problem', []).append(f"lean side ran {b.get('py_export')}")
    if fail and 'completed' not in str(b.get('py_export') or ''):
        rec['match'] = False
        rec.setdefault('problem', []).append(f"lean fallback not completed: {b.get('py_export')}")
    return rec


def _tree(folder: Path) -> dict:
    return {p.relative_to(folder).as_posix(): p.read_bytes() for p in sorted(Path(folder).rglob('*')) if p.is_file()}


def inputs_one(folder: Path, real: Path, work: Path) -> dict:
    """--inputs-only: full vs lean export, the C++ gather on each, the completed lean folder (see the module doc)."""
    import time
    from . import inputs_cpp, run_inputs
    from .runner import _held_now
    paths = Paths(real)
    snap = snapshot.load(folder)
    rec = {'stamp': folder.name}
    sec = {}
    for side, lean in (('full', False), ('lean', True)):
        t = time.time()
        with _held_now(snap['now']):
            run_inputs.export_snapshot(snap, work / side / 'python', all_stocks=paths.all_stocks, data_dir=paths.root,
                                       lean=lean)
        sec[side] = round(time.time() - t, 3)
    rec['export_full_sec'], rec['export_lean_sec'] = sec['full'], sec['lean']
    outs = {}
    for side in ('full', 'lean'):
        req = inputs_cpp.request(snap, work / side / 'python', paths, replay=True, work=work / side, news='recorded')
        g = inputs_cpp.Gather(req, work / side / 'cpp', timeout=120)
        g.wait()
        if g.error:
            rec.update(match=False, error=f"{side} gather: {g.error}")
            return rec
        outs[side] = _tree(g.out)
    rec['gather_files'] = len(outs['full'])
    rec['gather_differ'] = sorted(n for n in set(outs['full']) | set(outs['lean'])
                                  if outs['full'].get(n) != outs['lean'].get(n))[:20]
    with _held_now(snap['now']):
        run_inputs.complete_export(snap, work / 'lean' / 'python', all_stocks=paths.all_stocks, data_dir=paths.root)
    a, b = _tree(work / 'full' / 'python'), _tree(work / 'lean' / 'python')
    rec['fallback_files'] = len(a)
    rec['fallback_differ'] = sorted(n for n in set(a) | set(b) if a.get(n) != b.get(n))[:20]
    rec['match'] = not rec['gather_differ'] and not rec['fallback_differ'] and rec['gather_files'] > 0
    return rec


def check_one(folder: Path, real: Path, work: Path, fallback: bool = False) -> dict:
    import logging
    was = logging.root.manager.disable
    logging.disable(logging.WARNING)
    rec = {'stamp': folder.name}
    try:
        rec.update(pair(folder, real, work, False))
        if fallback:
            rec['fallback'] = pair(folder, real, work, True)
            rec['match'] = bool(rec.get('match')) and bool(rec['fallback'].get('match'))
    except Exception as error:      # noqa: BLE001 - one unreadable snapshot never stops the rest
        import traceback
        rec.update(match=False, error=f"{type(error).__name__}: {error}", trace=traceback.format_exc()[-1500:])
    finally:
        logging.disable(was)
    return rec


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description='The lean Python export vs the full one: the same published files')
    ap.add_argument('--data-dir', type=Path)
    ap.add_argument('--last', type=int, default=0)
    ap.add_argument('--stamp', action='append', default=[])
    ap.add_argument('--fallback', action='store_true', help='also force the C++ gather to fail on both sides')
    ap.add_argument('--keep', type=Path, help="keep each snapshot's data folders under DIR/<stamp>")
    ap.add_argument('--json', action='store_true')
    ap.add_argument('--inputs-only', action='store_true', help='the cheap check: gather outputs + completed folder')
    args = ap.parse_args(argv)
    from . import run_parity            # noqa: F401 - python/ on sys.path for the snapshots' pickled errors
    real = (args.data_dir.expanduser() if args.data_dir else default_data_dir()).resolve()
    folders = snapshot.ready(Paths(real))
    if args.stamp:
        folders = [f for f in folders if f.name in set(args.stamp)]
    elif args.last:
        folders = folders[-args.last:]
    if not folders:
        print('no recorded snapshot', file=sys.stderr)
        return 2
    if not run_parity.BINARY.exists():
        print(f"{run_parity.BINARY} not built", file=sys.stderr)
        return 2
    if args.inputs_only:
        import logging
        logging.disable(logging.WARNING)
        ok, fx, lx = 0, [], []
        for folder in folders:
            work = Path(tempfile.mkdtemp(prefix='prepass_inputs_'))
            try:
                rec = inputs_one(folder, real, work)
            except Exception as error:      # noqa: BLE001
                rec = {'stamp': folder.name, 'match': False, 'error': f"{type(error).__name__}: {error}"}
            finally:
                shutil.rmtree(work, ignore_errors=True)
            ok += bool(rec.get('match'))
            if rec.get('export_full_sec') is not None:
                fx.append(rec['export_full_sec'])
                lx.append(rec['export_lean_sec'])
            print(json.dumps(rec) if args.json else
                  f"{rec['stamp']}: {'SAME' if rec.get('match') else 'DIFFERS'} gather {rec.get('gather_files')} files "
                  f"{rec.get('gather_differ') or ''}, completed {rec.get('fallback_files')} files "
                  f"{rec.get('fallback_differ') or ''}; export full {rec.get('export_full_sec')} s, lean "
                  f"{rec.get('export_lean_sec')} s {rec.get('error') or ''}", flush=True)
        summary = {'snapshots': len(folders), 'same': ok}
        if fx:
            summary.update(export_full_median_sec=round(statistics.median(fx), 3),
                           export_lean_median_sec=round(statistics.median(lx), 3),
                           export_saving_median_sec=round(statistics.median([a - b for a, b in zip(fx, lx)]), 3))
        print(json.dumps(summary) if args.json else f"{ok} of {len(folders)} snapshots: same gather and fallback folders; {summary}")
        return 0 if ok == len(folders) else 1
    ok, full_x, lean_x, full_s, lean_s = 0, [], [], [], []
    for folder in folders:
        work = (args.keep / folder.name) if args.keep else Path(tempfile.mkdtemp(prefix='prepass_check_'))
        if work.exists() and args.keep:
            shutil.rmtree(work)
        try:
            rec = check_one(folder, real, work, args.fallback)
        finally:
            if not args.keep:
                shutil.rmtree(work, ignore_errors=True)
        ok += bool(rec.get('match'))
        f, l_ = rec.get('full') or {}, rec.get('lean') or {}
        if f.get('export_sec') is not None and l_.get('export_sec') is not None:
            full_x.append(f['export_sec'])
            lean_x.append(l_['export_sec'])
            full_s.append(f['sec'])
            lean_s.append(l_['sec'])
        if args.json:
            print(json.dumps(rec, default=str), flush=True)
        else:
            fb = rec.get('fallback') or {}
            print(f"{rec['stamp']}: {'SAME' if rec.get('match') else 'DIFFERS'} {rec.get('equal')}/{rec.get('files')} "
                  f"files; export full {f.get('export_sec')} s, lean {l_.get('export_sec')} s"
                  + (f"; fallback {'SAME' if fb.get('match') else 'DIFFERS'} {fb.get('equal')}/{fb.get('files')}"
                     if args.fallback else '')
                  + (f"; {rec.get('error') or ''} {rec.get('problem') or ''} {rec.get('differ') or ''} "
                     f"{rec.get('only_on') or ''} {rec.get('only_off') or ''} {fb.get('problem') or ''} "
                     f"{fb.get('differ') or ''}" if not rec.get('match') else ''),
                  flush=True)
    summary = {'snapshots': len(folders), 'same': ok}
    if full_x:
        summary.update(export_full_median_sec=round(statistics.median(full_x), 3),
                       export_lean_median_sec=round(statistics.median(lean_x), 3),
                       export_saving_median_sec=round(statistics.median([a - b for a, b in zip(full_x, lean_x)]), 3),
                       run_full_median_sec=round(statistics.median(full_s), 2),
                       run_lean_median_sec=round(statistics.median(lean_s), 2))
    print(json.dumps(summary) if args.json else f"{ok} of {len(folders)} snapshots publish the same files; {summary}")
    return 0 if ok == len(folders) else 1


if __name__ == '__main__':
    raise SystemExit(main())
