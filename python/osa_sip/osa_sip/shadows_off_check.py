# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The shadows-off gate (shadow_checks.py): on recorded production snapshots, a live-shaped production run with every
Python check ON and the same run with every check OFF must publish the same files byte for byte (the checks must not
change what is published), and the run time of each is measured.

Dev / parity tooling: it drives osa_prod's C++ publish ($OSA_PROD_REPO/cpp/bin, osa_sip.prod_bin; exit 2 when that is
not built). Each snapshot is run twice through cli.production_cpp (the code path of osa_prod's production run: the Python input gather
into the shadow folder, the C++ bar pool, the C++ inputs gather, osa_sip_run publishing, the parked shadow, the
market regime, then the Finviz check fed from the run's rows), each in its own scratch data folder:

    on    pool = cpp, inputs = cpp, regime = cpp, every check on (today's production)
    off   the same with OSA_SIP_POOL_CHECK / OSA_SIP_INPUTS_DIFF / OSA_REGIME_CHECK = off

No network: the snapshot answers every data call (SnapshotProvider), the screens / hot list / picks are the
snapshot's, the C++ inputs gather runs in replay mode (the recorded news, hot list and profile table), the Finviz
check reads the snapshot's gainers / losers tables (finviz_picks.recorded_tables). The live data folder is only read
(the snapshots, the regime file and the day's SPY 1 minute bars are copied into the scratch folders).

Compared: every file under the scratch data folders, except the checks' own records (production.jsonl,
pool_parity.jsonl, inputs_parity*, market_regime/parity.jsonl), scratch / work folders (inputs_shadow, pool_work,
production, the Python shadow folder) and logs. A gzip file is compared on its content (its header holds a time).

    python3 -m osa_sip.shadows_off_check [--data-dir DIR] [--last N | --stamp STAMP ...] [--keep DIR] [--json]

Exit 0 when every snapshot matches, 1 when one differs or fails, 2 when none could be run.
"""
from __future__ import annotations

import argparse
import dataclasses
import gzip
import json
import os
import shutil
import statistics
import sys
import tempfile
import time
from pathlib import Path
from unittest import mock

from . import snapshot
from .config import Paths, Settings, default_data_dir

SKIP_FILES = {'var/osa_sip_run_cpp/production.jsonl', 'var/osa_sip_run_cpp/pool_parity.jsonl',
              'var/osa_sip_run_cpp/inputs_parity.jsonl', 'var/osa_sip_run_cpp/inputs_parity_latest.txt',
              'var/market_regime/parity.jsonl'}
SKIP_DIRS = ('var/osa_sip_run_cpp/inputs_shadow/', 'var/osa_sip_run_cpp/pool_work/', 'var/osa_sip_run_cpp/production/',
             'var/osa_sip_run_cpp/python/', 'logs/')
OFF_ENV = {'OSA_SIP_POOL_CHECK': 'off', 'OSA_SIP_INPUTS_DIFF': 'off', 'OSA_REGIME_CHECK': 'off'}
ON_ENV = {'OSA_SIP_POOL_CHECK': 'on', 'OSA_SIP_INPUTS_DIFF': 'on', 'OSA_REGIME_CHECK': 'on'}


def seed(root: Path, real: Path, snap: dict) -> None:
    """The scratch data folder: the regime file and config, the day's SPY 1 minute bars, links to the TAM reports and
    the quote store (read only), as copies of the live folder's."""
    paths, rpaths = Paths(root), Paths(real)
    for sub in ('regime.json', 'config.json'):
        f = real / 'var' / 'market_regime' / sub
        if f.exists():
            (root / 'var' / 'market_regime').mkdir(parents=True, exist_ok=True)
            shutil.copy2(f, root / 'var' / 'market_regime' / sub)
    day = snap['now'].strftime('%Y-%m-%d')
    for base in ('var', 'proc'):
        f = real / base / 'osa_sip' / 'cache' / 'bars1m' / day / 'SPY.json'
        if f.exists():
            d = root / base / 'osa_sip' / 'cache' / 'bars1m' / day
            d.mkdir(parents=True, exist_ok=True)
            shutil.copy2(f, d / 'SPY.json')
    for mine, theirs in ((paths.all_stocks, rpaths.all_stocks), (paths.quotes, rpaths.quotes)):
        if Path(theirs).is_dir() and not Path(mine).exists():
            Path(mine).parent.mkdir(parents=True, exist_ok=True)
            Path(mine).symlink_to(Path(theirs).resolve(), target_is_directory=True)


def held_mtimes(public, when):
    """public.py stamps the public pages and charts with the CSV files' mtimes (the publish's wall clock): the CSVs
    are set to the run's time before each public write, so two runs of one snapshot minutes apart stamp the same
    'Updated' times. (var/osa_sip_public_status.json 'written' is the wall clock: compared without it.)"""
    import contextlib
    t = when.timestamp()

    def wrap(real):
        def f(reports, *a, **k):
            for c in Path(reports).glob('*.csv'):
                try:
                    os.utime(c, (t, t))
                except OSError:
                    pass
            return real(reports, *a, **k)
        return f
    stack = contextlib.ExitStack()
    for name in ('write_from_csv', 'write_report_pages'):
        stack.enter_context(mock.patch.object(public, name, wrap(getattr(public, name))))
    return stack


def run_side(folder: Path, root: Path, real: Path, checks: dict, inputs: str = 'python') -> dict:
    """One live-shaped production run of the snapshot into root. {'sec', 'pipeline_sec', 'checks', 'error'}."""
    from . import cli, finviz_picks, inputs_cpp, pipeline, public, runner
    snap = snapshot.load(folder)
    seed(root, real, snap)
    known = {f.name for f in dataclasses.fields(Settings)}
    settings = Settings(**{k: v for k, v in (snap.get('settings') or {}).items() if k in known})
    settings.finviz_auth = ''
    paths = Paths(root)
    env = {'OSA_REGRESSION': 'off', 'OSA_UPLOAD': '0', 'OSA_SIP_POOL': 'cpp', 'OSA_SIP_INPUTS': inputs,
           'OSA_REGIME_ENGINE': 'cpp', 'OSA_SIP_SHADOW': 'parked', 'OSA_SIP_ENGINE': 'off', 'OSA_SIP_CACHE': 'off',
           'OSA_SIP_PUBLISH_FIRST': 'on', 'OSA_SIP_EARLY_UPLOAD': 'off', 'OSA_SIP_INPUTS_FEEDS': 'off',
           'OSA_CORE_MAIN_DATA': str(root), 'OSA_DATA': str(root), 'OSA_SIP_INPUTS_TIMEOUT': '120',
           'OSA_FINVIZ_CHECK': 'on', 'OSA_FINVIZ_PICKS': 'off', **checks}
    real_request = inputs_cpp.request

    def replay_request(snap_, py_folder, paths_, settings_=None, **kw):     # no network: the recorded inputs
        kw.pop('cache_write', None)
        kw.pop('replay', None)
        kw['news'] = 'recorded'
        return real_request(snap_, py_folder, paths_, settings_, replay=True, **kw)
    drop = [k for k in ('OSAvar', 'OSAdata', 'OSA_PUBLIC_REPO', 'OSA_CORE') if k in os.environ]
    saved = {k: os.environ.pop(k) for k in drop}
    out = {}
    try:
        with mock.patch.dict(os.environ, env), runner._held_now(snap['now']), \
                mock.patch.object(pipeline, 'build_universe', lambda *a, **k: snap['universe']), \
                mock.patch.object(pipeline, 'session_gainers', lambda *a, **k: snap['gainers']), \
                mock.patch.object(pipeline, 'read_news_hot', lambda *a, **k: list(snap.get('news_hot') or [])), \
                mock.patch.object(pipeline, 'read_picks', lambda *a, **k: list(snap.get('picks') or [])), \
                mock.patch.object(inputs_cpp, 'request', replay_request), \
                held_mtimes(public, snap['now']), \
                mock.patch.object(finviz_picks, 'fetch_tables', lambda *a, **k: finviz_picks.recorded_tables(snap)):
            t0 = time.time()
            result = cli.production_cpp(list(snap.get('tickers') or []), settings, paths,
                                        snapshot.SnapshotProvider(snap), snap['now'])
            out['pipeline_sec'] = round(time.time() - t0, 3)
            if not result.results.empty:
                finviz_picks.after_run(paths, settings, result, snap['now'], fetch=lambda url: None)
            out['sec'] = round(time.time() - t0, 3)
    finally:
        os.environ.update(saved)
    try:
        rec = json.loads((root / 'var' / 'osa_sip_run_cpp' / 'production.jsonl').read_text().splitlines()[-1])
        out['published'] = rec.get('published')
        out['checks'] = rec.get('checks')
        out['why'] = rec.get('why')
    except (OSError, ValueError, IndexError) as error:
        out['error'] = f"no production record: {error}"
    return out


def _content(p: Path) -> bytes:
    data = p.read_bytes()
    if p.name == 'osa_sip_public_status.json':     # its 'written' times are the wall clock
        try:
            doc = json.loads(data)
            for v in doc.values() if isinstance(doc, dict) else ():
                if isinstance(v, dict):
                    v.pop('written', None)
            return json.dumps(doc, sort_keys=True).encode()
        except ValueError:
            pass
    if p.suffix == '.gz':
        try:
            return gzip.decompress(data)
        except OSError:
            pass
    return data


def published(root: Path) -> dict:
    files = {}
    for p in sorted(root.rglob('*')):
        if p.is_symlink() or not p.is_file():
            continue
        rel = p.relative_to(root).as_posix()
        if rel in SKIP_FILES or any(rel.startswith(d) for d in SKIP_DIRS):
            continue
        files[rel] = p
    return files


FINVIZ_DIR = 'screeners/sip/validation/finviz_check/'
FINVIZ_TEXT = ('reason',)       # the analyzed-not-listed row's text: the SIP score of the row it was fed


def finviz_compare(a: Path, b: Path) -> dict:
    """The Finviz check's lines: every field equal but the reason text (on: the Python analysis rows; off: the C++
    published rows, which the lists were built from). {'lines', 'fields_equal', 'reason_differs': [...]}."""
    la = [json.loads(x) for x in a.read_text().splitlines() if x.strip()]
    lb = [json.loads(x) for x in b.read_text().splitlines() if x.strip()]
    out = {'lines': [len(la), len(lb)], 'fields_equal': len(la) == len(lb), 'reason_differs': []}
    for x, y in zip(la, lb):
        if {k: v for k, v in x.items() if k not in FINVIZ_TEXT} != {k: v for k, v in y.items() if k not in FINVIZ_TEXT}:
            out['fields_equal'] = False
        elif x.get('reason') != y.get('reason'):
            out['reason_differs'].append(f"{x.get('ticker')}: {x.get('reason')} | {y.get('reason')}")
    return out


def compare(a: Path, b: Path) -> dict:
    fa, fb = published(a), published(b)
    only_a, only_b = sorted(set(fa) - set(fb)), sorted(set(fb) - set(fa))
    differ, finviz = [], {}
    for n in sorted(set(fa) & set(fb)):
        if _content(fa[n]) == _content(fb[n]):
            continue
        if n.startswith(FINVIZ_DIR) and n.endswith('.jsonl'):
            finviz[n] = finviz_compare(fa[n], fb[n])
            if finviz[n]['fields_equal']:
                continue
        differ.append(n)
    return {'files': len(fa), 'equal': len(set(fa) & set(fb)) - len(differ), 'differ': differ[:20],
            'only_on': only_a[:20], 'only_off': only_b[:20], 'finviz': finviz,
            'match': not (differ or only_a or only_b)}


def check_one(folder: Path, real: Path, work: Path, inputs: str = 'python') -> dict:
    import logging
    was = logging.root.manager.disable          # restored on the way out (a test run in the same process logs on)
    logging.disable(logging.WARNING)
    rec = {'stamp': folder.name}
    try:
        rec['on'] = run_side(folder, work / 'on' / 'data', real, ON_ENV, inputs)
        rec['off'] = run_side(folder, work / 'off' / 'data', real, OFF_ENV, inputs)
        rec.update(compare(work / 'on' / 'data', work / 'off' / 'data'))
        for side in ('on', 'off'):
            if rec[side].get('error') or rec[side].get('published') != 'cpp':
                rec['match'] = False
                rec.setdefault('problem', []).append(f"{side}: published {rec[side].get('published')} "
                                                     f"{rec[side].get('error') or rec[side].get('why') or ''}")
        off = (rec['off'].get('checks') or {})
        if (off.get('pool') or {}).get('ran') != 'off':
            rec['match'] = False
            rec.setdefault('problem', []).append(f"off side: the pool check ran ({off.get('pool')})")
    except Exception as error:      # noqa: BLE001 - one unreadable snapshot never stops the rest
        import traceback
        rec.update(match=False, error=f"{type(error).__name__}: {error}", trace=traceback.format_exc()[-1500:])
    finally:
        logging.disable(was)
    return rec


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description='Python checks off vs on: the same published files (shadow_checks.py)')
    ap.add_argument('--data-dir', type=Path)
    ap.add_argument('--last', type=int, default=0)
    ap.add_argument('--stamp', action='append', default=[])
    ap.add_argument('--keep', type=Path, help='keep each snapshot\'s two data folders under DIR/<stamp>')
    ap.add_argument('--json', action='store_true')
    ap.add_argument('--inputs', default='python', choices=['cpp', 'python'],
                    help="the inputs gather (default python; cpp: osa_prod's osa_sip_inputs)")
    args = ap.parse_args(argv)
    from . import runner
    if not runner.binary_ok():          # the whole check drives osa_prod's C++ publish (osa_sip_run)
        print(f"osa_prod's osa_sip_run is not built ($OSA_PROD_REPO/cpp/bin): nothing to check", file=sys.stderr)
        return 2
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
    ok, on_sec, off_sec = 0, [], []
    for folder in folders:
        work = (args.keep / folder.name) if args.keep else Path(tempfile.mkdtemp(prefix='shadows_off_'))
        if work.exists() and args.keep:
            shutil.rmtree(work)
        try:
            rec = check_one(folder, real, work, args.inputs)
        finally:
            if not args.keep:
                shutil.rmtree(work, ignore_errors=True)
        ok += bool(rec.get('match'))
        if rec.get('on', {}).get('sec') is not None and rec.get('off', {}).get('sec') is not None:
            on_sec.append(rec['on']['sec'])
            off_sec.append(rec['off']['sec'])
        if args.json:
            print(json.dumps(rec, default=str), flush=True)
        else:
            print(f"{rec['stamp']}: {'SAME' if rec.get('match') else 'DIFFERS'} {rec.get('equal')}/{rec.get('files')} "
                  f"files; on {rec.get('on', {}).get('sec')} s, off {rec.get('off', {}).get('sec')} s"
                  + (f"; {rec.get('error') or ''} {rec.get('problem') or ''} {rec.get('differ') or ''} "
                     f"{rec.get('only_on') or ''} {rec.get('only_off') or ''}" if not rec.get('match') else ''),
                  flush=True)
    summary = {'snapshots': len(folders), 'same': ok}
    if on_sec:
        summary.update(on_median_sec=round(statistics.median(on_sec), 2), off_median_sec=round(statistics.median(off_sec), 2),
                       saving_median_sec=round(statistics.median([a - b for a, b in zip(on_sec, off_sec)]), 2))
    print(json.dumps(summary) if args.json else f"{ok} of {len(folders)} snapshots publish the same files; {summary}")
    return 0 if ok == len(folders) else 1


if __name__ == '__main__':
    raise SystemExit(main())
