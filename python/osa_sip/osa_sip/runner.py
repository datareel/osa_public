# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The C++ publish of a SIP run (docs/automation/osa_sip_run_cpp.md, "C++ as production"), as dev and parity tooling.

osa_public's SIP runs are always published by Python (11/23/2026: the OSA_SIP_RUNNER / runner.<core> / manifest
"runner" choice is gone; cli.main runs pipeline.run). What stays here is osa_prod's C++ publish driven from Python
(cli.production_cpp: the Python run into a shadow folder, osa_prod's osa_sip_run writing from its snapshot, every
file compared), which shadows_off_check.py and the parity tests run against osa_prod's build
($OSA_PROD_REPO/cpp/bin/osa_sip_run, osa_sip.prod_bin); without that build they say so and skip.
"""

from __future__ import annotations

import datetime
import json
import logging
import os
import shutil
import subprocess
import time
from pathlib import Path

from .config import Paths

log = logging.getLogger('osa_sip.runner')

RUNNERS = ('python', 'cpp')


NO_SCORE_RC = 4        # osa_sip_run --stage html: no stock was scored, nothing published


def binary_ok() -> bool:
    from .run_parity import BINARY
    return BINARY.exists() and os.access(BINARY, os.X_OK)


def root(env=None, paths: Paths | None = None) -> Path:
    """<data>/var/osa_sip_run_cpp for a run's data folder ($OSAvar/osa_sip_run_cpp in production), else from the env."""
    if paths is not None:
        return Path(paths.root) / 'var' / 'osa_sip_run_cpp'
    from .run_shadow import shadow_dir
    return shadow_dir(env)


def python_only(settings, env=None) -> str:
    """Why a run must be published by Python whatever the runner says ('' = C++ can publish it)."""
    from . import engine, snapshot
    env = os.environ if env is None else env
    if getattr(settings, 'short_top', 0) > 0:
        return 'short lists (short_top) are not in the C++ run'
    if getattr(settings, 'show_swing_lists', False):
        return 'the swing lists (show_swing_lists) are not in the C++ run'
    if not snapshot.enabled(env):
        return 'input snapshots are off (OSA_SNAPSHOTS): C++ publishes from the run snapshot'
    try:
        if engine.mode() == 'use':
            return 'the core engine bridge is in use mode (its rows are scored by Python)'
    except Exception:       # noqa: BLE001
        pass
    if not binary_ok():
        return "osa_prod's osa_sip_run is not built"
    return ''


class ShadowPaths(Paths):
    """The data folder with the SIP run's own output folders (reports, archive, charts, watch lists, css) moved under
    `shadow`; the quote store, the validation folder and everything outside screeners/sip stay the real ones."""

    def __init__(self, real: Paths, shadow: Path):
        super().__init__(real.root)
        object.__setattr__(self, '_real', real)
        object.__setattr__(self, '_shadow', Path(shadow))

    @property
    def sip(self) -> Path:
        return self._shadow / 'screeners' / 'sip'

    @property
    def quotes(self) -> Path:
        return self._real.quotes

    @property
    def validation(self) -> Path:
        return self._real.validation


def _held_now(when):
    from .run_shadow import held_now
    return held_now(when)


# the Python shadow's file (full: the shadow folder is internal) for each published file (the internal twin / archive)
def compared_files(stamp: str, phase: str) -> list[tuple[str, str]]:
    rep = 'screeners/sip/reports'
    out = []
    for name in ('sip_candidates.csv', 'sip_daytrade_top10.csv', f'sip_daytrade_top10_{phase}.csv', f'sip_movers_{phase}.csv'):
        out.append((f'var/internal/{rep}/{name}', f'{rep}/{name}'))
    for name in (f'sip_candidates_{stamp}.csv', f'sip_daytrade_top10_{stamp}.csv', f'sip_daytrade_top10_{phase}_{stamp}.csv',
                 f'sip_universe_{stamp}.csv', f'sip_report_{stamp}.html'):
        out.append((f'{rep}/archive/{name}', f'{rep}/archive/{name}'))
    for name in ('sip_report.inc.html', 'sip_report.html', f'sip_daytrade_{phase}.inc.html', f'sip_movers_{phase}.inc.html'):
        out.append((f'{rep}/{name}', f'{rep}/{name}'))
    out.append(('screeners/sip/watchlists/sip_daytrade_top10.txt', 'screeners/sip/watchlists/sip_daytrade_top10.txt'))
    return out


def compare(data: Path, shadow: Path, stamp: str, phase: str) -> dict:
    files = {}
    for pub, sh in compared_files(stamp, phase):
        a, b = data / pub, shadow / sh
        if not a.exists() and not b.exists():
            continue
        name = Path(pub).name if 'internal' not in pub else 'internal/' + Path(pub).name
        if not a.exists() or not b.exists():
            files[name] = {'match': False, 'cpp': a.exists(), 'python': b.exists()}
            continue
        x, y = a.read_bytes(), b.read_bytes()
        if pub.endswith('.html') or pub.endswith('.txt'):          # public text: <article> as <div> (storage.public_text)
            import re
            y = re.sub(rb'<(/?)article\b', rb'<\1div', y)
        files[name] = {'match': x == y}
        if x != y:
            from .run_shadow import _first_diff
            files[name].update(_first_diff(y, x))
    return files


# the input gather's own side files under screeners/sip that the C++ run does not write: the Alpaca SIP gainers
# scan's cockpit files (alpaca_gainers.json, the losers files, their day history). The Python shadow writes them under
# its shadow folder; they go to production at once, before the C++ publish (and whatever the publish does).
GATHER_SIDE_DIRS = ('gainers', 'losers')


def copy_gather_side_files(paths: Paths, shadow: ShadowPaths) -> int:
    """Copies the shadow's gainers / losers files that are newer than production's (each file atomically)."""
    n = 0
    for d in GATHER_SIDE_DIRS:
        src, dst = Path(shadow.sip) / d, Path(paths.sip) / d
        if not src.is_dir():
            continue
        for f in src.rglob('*'):
            if not f.is_file() or f.name.startswith('.'):
                continue
            out = dst / f.relative_to(src)
            try:
                if out.exists() and out.stat().st_mtime >= f.stat().st_mtime:
                    continue
                out.parent.mkdir(parents=True, exist_ok=True)
                tmp = out.with_name(f".{out.name}.{os.getpid()}.tmp")
                shutil.copy2(f, tmp)
                os.replace(tmp, out)
                n += 1
            except OSError as error:
                log.warning("gather side file %s not copied: %s", f, error)
    return n


SHADOW_PARKED_FILE = 'shadow_parked'


def shadow_parked(env=None, paths: Paths | None = None) -> bool:
    """The routine Python shadow is parked (design rule 11/04: "park the python shadow as it will only be for DEV work"): once
    the C++ publish succeeded, the Python run stops right after its input gather (no shadow outputs, no parity). A
    failed C++ publish still lets the Python run go on and the Python fallback publish (on demand, as before).
    OSA_SIP_SHADOW=parked|run in the environment wins; else the file <var>/osa_sip_run_cpp/shadow_parked (park:
    `touch` it; rollback: remove it; the next run reads it). Needs publish first (the default)."""
    env = os.environ if env is None else env
    v = env.get('OSA_SIP_SHADOW', '').strip().lower()
    if v in ('parked', 'park', 'off'):
        return True
    if v in ('run', 'on'):
        return False
    try:
        return (root(env, paths) / SHADOW_PARKED_FILE).exists()
    except Exception:               # noqa: BLE001
        return False


def publish_first(env=None) -> bool:
    """Publish first, shadow after (design rule 11/04 plan): C++ publishes as soon as the inputs are read, the Python
    shadow's outputs and the parity follow. OSA_SIP_PUBLISH_FIRST=off (or the file <var>/osa_sip_run_cpp/publish_last)
    keeps the old order."""
    env = os.environ if env is None else env
    if env.get('OSA_SIP_PUBLISH_FIRST', 'on').strip().lower() in ('off', '0', 'no', 'false'):
        return False
    try:
        return not (root(env) / 'publish_last').exists()
    except Exception:               # noqa: BLE001
        return True


def early_upload(paths: Paths, env=None):
    """The SIP lists to the website right after an early C++ publish (screeners/sip/reports, no archive), in the
    background through automate/osa_upload.sh (its retries and timeouts); the run's full upload at its end still
    runs. Only under the screener wrapper (OSA_PUBLIC_REPO set) and unless OSA_UPLOAD=0 / OSA_SIP_EARLY_UPLOAD=off.
    The Popen, or None."""
    env = dict(os.environ if env is None else env)
    repo = env.get('OSA_PUBLIC_REPO')
    if not repo or env.get('OSA_UPLOAD', '1') == '0' or \
            env.get('OSA_SIP_EARLY_UPLOAD', 'on').strip().lower() in ('off', '0', 'no', 'false'):
        return None
    script = Path(repo) / 'automate' / 'osa_upload.sh'
    if not script.exists():
        return None
    log_file = Path(paths.root) / 'logs' / 'osa_sip_early_upload.log'
    try:
        log_file.parent.mkdir(parents=True, exist_ok=True)
        out = open(log_file, 'a')
        cmd = ['bash', '-c', 'source "$1" && osa_upload "$2" screeners/sip --exclude=archive', 'osa_early_upload',
               str(script), str(paths.reports)]
        p = subprocess.Popen(cmd, stdout=out, stderr=subprocess.STDOUT, env=env, start_new_session=True)
        out.close()
        log.info("runner cpp: early upload of the lists started (pid %d, log %s)", p.pid, log_file)
        return p
    except Exception as error:      # noqa: BLE001 - the run's own upload at its end still runs
        log.warning("early upload not started: %s", error)
        return None


def publish_cpp(paths: Paths, shadow: ShadowPaths, result, settings, binary: Path | None = None,
                timeout: float | None = None) -> dict:
    """After the Python shadow run: its snapshot to production, osa_sip_run publishes, parity; Python on failure."""
    return publish_cpp_late(paths, shadow, result, settings, publish_cpp_early(paths, shadow, result, settings, binary,
                                                                               timeout))


def publish_cpp_late(paths: Paths, shadow: ShadowPaths, result, settings, rec: dict) -> dict:
    """The second half of a C++ publish, once the Python shadow run wrote its outputs: the Python fallback when the
    C++ publish did not happen, else the run's settings record and the parity with the shadow's files."""
    pending = rec.pop('_pending', None)
    snap, work = rec.pop('_snap', None), rec.pop('_work', None)
    if pending == 'no_score':
        if getattr(result, 'results', None) is None or result.results.empty:
            if work is not None:
                shutil.rmtree(work, ignore_errors=True)
            return rec                          # Python scored nothing too: a finished run with nothing published
        # the Python shadow scored stocks the C++ run did not: publish Python's (the fallback), and say so
        rec.update(published='python', no_score=False, why=f"C++ scored no stock, Python did: {rec.get('why')}")
        pending = 'replay'
    fb = getattr(result, 'pool_fallback', None)
    if fb is not None and Path(fb).exists():    # the C++ bar pool differed from Python's (pool_cpp.py)
        from . import snapshot
        try:
            dest = snapshot.inputs_dir(paths) / Path(fb).name
            if dest.exists():
                shutil.rmtree(dest)
            os.replace(fb, dest)                # the snapshot with every bar the Python analysis read
            snap = snapshot.load(dest)
        except Exception as error:      # noqa: BLE001 - replay what there is
            log.warning("pool fallback snapshot: %s", error)
        rec.update(published='python', why='the C++ bar pool differed from the Python one', pool_fallback=True)
        if work is not None:
            shutil.rmtree(work, ignore_errors=True)
        if snap is not None:
            _fallback(paths, snap, settings, rec)
        return rec
    if rec.get('published') == 'python':
        if pending == 'copy':
            _fallback_copy(paths, shadow, result, settings, rec)
        elif pending == 'replay' and snap is not None:
            _fallback(paths, snap, settings, rec)
        return rec
    try:                                        # the run's settings record (pipeline._write_settings) into production
        used = shadow.archive / 'settings' / f"{result.stamp}.json"
        if used.exists():
            (paths.archive / 'settings').mkdir(parents=True, exist_ok=True)
            shutil.copy2(used, paths.archive / 'settings' / used.name)
    except OSError:
        pass
    try:                                        # the scan's side files again (written before the outputs)
        rec['side_files'] = rec.get('side_files', 0) + copy_gather_side_files(paths, shadow)
    except Exception:               # noqa: BLE001
        pass
    if rec.get('shadow') == 'parked':           # no Python outputs to compare: the run stopped after its gather
        if work is not None:
            shutil.rmtree(work, ignore_errors=True)
        if rec.get('early'):
            rec['published_ahead_sec'] = round(time.time() - rec.pop('_published_at', time.time()), 1)
        return rec
    files = compare(paths.root, shadow._shadow, result.stamp, (snap or {}).get('phase'))
    rec['files'] = files
    rec['matched'], rec['compared'] = sum(1 for f in files.values() if f['match']), len(files)
    rec['parity'] = rec['matched'] == rec['compared']
    if work is not None:
        shutil.rmtree(work / 'inputs', ignore_errors=True)
        if rec['parity']:
            shutil.rmtree(work, ignore_errors=True)
    if rec.get('early'):
        rec['published_ahead_sec'] = round(time.time() - rec.pop('_published_at', time.time()), 1)
    return rec


def publish_cpp_early(paths: Paths, shadow: ShadowPaths, result, settings, binary: Path | None = None,
                      timeout: float | None = None) -> dict:
    """The C++ publish from the run's snapshot (all inputs read): osa_sip_run into production and the public copies.
    A failure only marks the record (_pending): publish_cpp_late runs the Python fallback once the shadow is done."""
    from . import run_inputs, run_parity, snapshot
    t0 = time.time()
    rec = {'stamp': result.stamp, 'runner': 'cpp', 'time': datetime.datetime.now().isoformat(timespec='seconds')}
    try:                                        # the cockpit's gainers / losers files from the input gather
        rec['side_files'] = copy_gather_side_files(paths, shadow)
    except Exception as error:      # noqa: BLE001 - never stops the publish
        log.warning("gather side files: %s", error)
    folder = result.snapshot
    if folder is None or not Path(folder).exists():
        rec.update(published='python', why='no input snapshot (OSA_SNAPSHOTS off or not written)', _pending='copy')
        return rec
    dest = snapshot.inputs_dir(paths) / Path(folder).name
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        shutil.rmtree(dest)
    os.replace(folder, dest)                    # READY moves with it: the dev cores see a complete snapshot
    snap = snapshot.load(dest)
    snapshot.prune(paths, snap['now'])
    work = root(paths=paths) / 'production' / result.stamp
    if work.exists():
        shutil.rmtree(work)
    t_export = time.time()
    from . import inputs_cpp
    # the lean Python export (inputs_cpp.lean_export: py_export.<core> = lean with the cpp gather and its diff off): no
    # inputs.json / corrections.json, which the C++ gather builds itself; completed below if the gather fails
    lean, lean_why = inputs_cpp.lean_export(paths)
    try:
        with _held_now(snap['now']):
            inputs = run_inputs.export_snapshot(snap, work / 'inputs', all_stocks=paths.all_stocks, data_dir=paths.root,
                                                lean=lean)
    except Exception as error:      # noqa: BLE001 - the Python outputs go out instead
        rec.update(published='python', why=f"inputs not exported: {type(error).__name__}: {error}", _pending='replay',
                   _snap=snap)
        return rec
    t1 = time.time()
    py_export = 'lean' if lean else f"full ({lean_why})"
    # the C++ inputs gather (inputs_cpp.py): off unless var/osa_sip_run_cpp/inputs.<core> / OSA_SIP_INPUTS says shadow
    # (a scratch folder diffed with Python's) or cpp (osa_sip_run publishes from it); never fails the run
    try:
        gather = inputs_cpp.begin(paths, snap, inputs, settings, python_sec=round(t1 - t_export, 3))
        if gather is not None:
            gather.lean = lean
        publish_from = inputs_cpp.folder_for_publish(gather, inputs)
    except Exception as error:      # noqa: BLE001 - the Python folder, as before
        log.warning("inputs gather: %s", error)
        gather, publish_from = None, inputs
    if lean:                                    # never publish from a lean folder: complete it first (the fallback)
        try:
            done = inputs_cpp.complete_if_lean(inputs, publish_from, snap, paths)
            if done:
                py_export = f"lean, {done} (the C++ gather failed)"
        except Exception as error:  # noqa: BLE001 - the Python outputs go out instead
            rec.update(published='python', why=f"lean inputs not completed: {type(error).__name__}: {error}",
                       _pending='replay', _snap=snap, py_export=py_export)
            return rec
    binary = binary or run_parity.BINARY
    timeout = timeout or float(os.environ.get('OSA_SIP_RUN_TIMEOUT', 120))
    cmd = [str(binary), '--inputs', str(publish_from), '--out', str(work / 'out'), '--stage', 'html', '--data',
           str(paths.root)]
    if not getattr(settings, 'charts', True):
        cmd.append('--no-charts')
    rc = None
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        rc = r.returncode
        ok, why = r.returncode == 0, (r.stderr or '').strip()[:400]
    except (OSError, subprocess.TimeoutExpired) as error:
        ok, why = False, f"{type(error).__name__}: {error}"
    if gather is not None:
        g = inputs_cpp.finish(gather) or {}
        rec['inputs_gather'] = {k: g.get(k) for k in ('mode', 'published_from', 'cpp_sec', 'python_sec', 'matched',
                                                     'compared', 'error', 'diff') if k in g}
    rec['py_export'] = py_export                # the Python export beside the gather: full (why) / lean / lean, completed
    rec.update(export_sec=round(t1 - t0, 2), cpp_sec=round(time.time() - t1, 2))
    if not ok and rc == NO_SCORE_RC:            # finished, nothing scored: nothing published (PROD driver exit 5)
        rec.update(published='none', no_score=True, _pending='no_score', _snap=snap,
                   why=f"no stock was scored: nothing published (the trader keeps the last published list): {why}")
        return rec
    if not ok:
        rec.update(published='python', why=f"osa_sip_run failed: {why}", _pending='replay', _snap=snap)
        return rec
    rec['published'] = 'cpp'
    try:                                        # the premium regime of the published lists (daytrade.premium_regime)
        meta = json.loads((work / 'out' / 'lists.json').read_text())
        if meta.get('premium_regime'):
            rec['premium_regime'] = meta['premium_regime']
            (log.warning if 'SPY no bars' in meta['premium_regime'] and 'no closed bar yet' not in meta['premium_regime'] else log.info)(
                "runner cpp: premium regime: %s", meta['premium_regime'])
    except (OSError, ValueError):
        pass
    try:                                        # the open website's copies (no vendor data): public.py
        from . import public
        if public.enabled():
            status = paths.root / 'var' / public.STATUS_FILE
            rec['public'] = (public.write_from_csv(paths.reports, status_file=status)
                             + public.write_report_pages(paths.reports, status_file=status))
    except Exception as error:      # noqa: BLE001 - the run is published; the public copy waits for the next run
        rec['public_error'] = f"{type(error).__name__}: {error}"
        log.exception("public fragments not written")
    rec.update(_snap=snap, _work=work, _published_at=time.time())
    return rec


def _fallback(paths: Paths, snap: dict, settings, rec: dict) -> None:
    """The Python outputs published: pipeline.run replayed on the run's snapshot into the data folder."""
    from . import pipeline, snapshot
    t = time.time()
    try:
        with _held_now(snap['now']):
            pipeline.run([], settings, paths, snapshot.SnapshotProvider(snap), snap=snap)
        rec['fallback_sec'] = round(time.time() - t, 2)
    except Exception as error:      # noqa: BLE001 - logged; the run's exit code says it failed
        rec['fallback_error'] = f"{type(error).__name__}: {error}"
        log.exception("fallback publish failed")


def _fallback_copy(paths: Paths, shadow: ShadowPaths, result, settings, rec: dict) -> None:
    """No snapshot to replay: the Python run again on the real paths would fetch everything again, so the shadow's
    files are copied instead (their public versions written through storage, so the news scrub applies)."""
    import pandas as pd
    from .storage import atomic_write_csv, atomic_write_text
    rep, src = paths.reports, shadow.reports
    for f in src.glob('*'):
        if f.is_file():
            if f.suffix == '.csv':
                atomic_write_csv(pd.read_csv(f), rep / f.name)
            else:
                atomic_write_text(rep / f.name, f.read_text())
    rec['fallback'] = 'copied'


def publish_failed(rec: dict) -> str:
    """Why nothing was published ('' when something was): the C++ publish failed and its Python fallback failed too
    (fallback_error). The run then exits EXIT_FAILED (cli.main), so the SIP manager counts it failed and retries."""
    if rec.get('published') == 'python' and rec.get('fallback_error'):
        return f"C++ publish failed ({rec.get('why') or 'no reason'}) and the Python fallback failed: " \
               f"{rec['fallback_error']}"
    return ''


def record(rec: dict, paths: Paths | None = None) -> None:
    r = root(paths=paths)
    r.mkdir(parents=True, exist_ok=True)
    rec = {k: v for k, v in rec.items() if not k.startswith('_')}
    with open(r / 'production.jsonl', 'a') as h:
        h.write(json.dumps(rec, default=str) + '\n')
    rec = {k: v for k, v in rec.items() if not k.startswith('_')}
    lvl = logging.INFO if rec.get('published') == 'cpp' and (rec.get('parity') or rec.get('shadow') == 'parked') \
        else logging.WARNING
    if rec.get('published') == 'none':
        log.warning("runner cpp: nothing published%s", f" ({rec.get('why')})" if rec.get('why') else '')
        return
    log.log(lvl, "runner cpp: published by %s%s%s", 'C++' if rec.get('published') == 'cpp' else 'Python (FALLBACK)',
            f", Python shadow matched {rec.get('matched')} of {rec.get('compared')} files" if 'compared' in rec else
            (', Python shadow parked' if rec.get('shadow') == 'parked' else ''),
            f" ({rec.get('why')})" if rec.get('why') else '')
    if rec.get('files'):
        for name, f in rec['files'].items():
            if not f['match']:
                log.warning("  %s differs from the Python shadow: %s", name, json.dumps({k: v for k, v in f.items() if k != 'match'})[:400])


def promote_check(main: Path, name: str, runs: int = 5, env=None) -> tuple[bool, list[str]]:
    """Before a core whose runs will be published by C++ becomes production (personal: dev and testing in Python,
    production in C++): osa_sip_run on the core's last `runs` runs, with the core's own settings, must write what the
    core's Python run wrote (its archive copies). (ok, report lines)."""
    import dataclasses
    import tempfile
    from . import cli, run_inputs, run_parity, snapshot
    from .cores import registry
    from .run_shadow import compare as compare_files
    if not binary_ok():                 # the port it is checked against is osa_prod's (osa_sip.prod_bin)
        return False, [f"osa_prod's osa_sip_run is not built ({run_parity.BINARY}): build osa_prod, or --skip-cpp-check"]
    core = registry.resolve(name, env)
    parser = cli.build_parser()
    own = dataclasses.asdict(cli.settings_from(parser.parse_args(registry.analyzer_options(core.manifest))))
    cpaths, mpaths = Paths(Path(core.root)), Paths(Path(main))
    stamps = sorted(p.name[len('sip_candidates_'):-4] for p in cpaths.archive.glob('sip_candidates_*.csv'))[-runs:]
    if not stamps:
        return False, [f"{name}: no runs of its own to check (archive/sip_candidates_<stamp>.csv)"]
    report, ok = [], True
    for stamp in stamps:
        folder = next((d / stamp for d in (snapshot.inputs_dir(cpaths), snapshot.inputs_dir(mpaths))
                       if (d / stamp / 'READY').exists()), None)
        if folder is None:
            report.append(f"{stamp}: no input snapshot left (7 days kept)")
            continue
        snap = snapshot.load(folder)
        work = Path(tempfile.mkdtemp(prefix='osa_promote_'))
        try:
            used = cpaths.archive / 'settings' / f"{stamp}.json"        # what the core's run used (pipeline.run)
            try:
                settings = json.loads(used.read_text())
            except (OSError, ValueError):
                settings = own                  # its manager's runs: the analyzer defaults + the core's options
                report.append(f"{stamp}: the core's run settings were not recorded (runs before this check existed): "
                              "the defaults + the core's options")
            with _held_now(snap['now']):           # the core's own regression corrections and TAM links
                inputs = run_inputs.export_snapshot(snap, work / 'inputs', all_stocks=cpaths.all_stocks,
                                                    data_dir=cpaths.root, settings=settings)
            r = run_parity.run_cpp(inputs, work / 'out', stage='html', charts=bool(settings.get('charts', True)))
            if r.returncode != 0:
                ok = False
                report.append(f"{stamp}: osa_sip_run failed: {(r.stderr or '').strip()[:200]}")
                continue
            files = compare_files(cpaths, stamp, snap.get('phase'), work / 'out')
            bad = [k for k, v in files.items() if not v['match']]
            if bad:
                ok = False
                report.append(f"{stamp}: C++ differs from {name}'s Python run in {', '.join(bad)}")
            else:
                report.append(f"{stamp}: C++ = Python ({len(files)} files)")
        finally:
            shutil.rmtree(work, ignore_errors=True)
    return ok, report
