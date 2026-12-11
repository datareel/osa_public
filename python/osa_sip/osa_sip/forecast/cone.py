# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The forecast cone of every pick of a SIP run, in Python (docs/automation/osa_sip_cone.md): the port of osa_prod's
cpp/bin/osa_sip_cone. osa_public is Python (osa_prod docs/DEVELOPMENT_MODEL.md); the C++ program stays in osa_prod,
and tests/test_forecast.py checks the two agree when osa_prod is built.

It only READS the run's files and writes only its own:

  reads   <data>/var/internal (else proc/internal)/screeners/sip/reports/sip_daytrade_top10_<phase>.csv + sip_daytrade_top10.csv
          <data>/proc/osa_forecast/inputs/<stamp>/bars_5m.csv          (the run's 5 minute bars, + SPY)
          <data>/var/osa_forecast/forecast_model.json, calibration.json (the fit; none = baseline)
  writes  <reports>/forecast/sip_forecast_<stamp>.json, sip_forecast_latest.json
          <reports>/forecast/charts/sip_forecast_<TICKER>_<phase>.png  (forecast/chart.py, matplotlib)
          <data>/proc/osa_forecast/<day>/forecasts.jsonl   (one line per pick: the database is built from it)
          <var>/osa_forecast/oodb/YYYY/MM/DD/  through cpp/bin/osa_forecast_db --once (the DataReel store program,
                                               public's own build), when it is built

A cone never blocks or changes a list: a time limit (--limit-sec, default 20) ends the process, every file is written
to a temp name and renamed, and the exit code is only logged by the run.
  0 done, 1 nothing to forecast (no list or no bars) or a write error, 2 bad arguments, 3 time limit

  osa_forecast.sh cone --stamp YYYYmmdd_HHMMSS --phase pre|regular|post [--data DIR] [--var DIR] [--model F]
                       [--calibration F] [--list F]... [--bars F] [--out DIR] [--no-charts] [--no-db] [--limit-sec N]
                       [--print]      (--print: the forecasts as JSON on stdout, nothing written)
"""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import signal
import subprocess
import sys

from . import spec

FDB_TIMEOUT = 10.0


def _on_alarm(signum, frame):
    os.write(2, b"osa_sip_cone: time limit reached, stopped\n")
    os._exit(3)


def _clean(v):
    """NaN / inf as null (nlohmann writes them so)."""
    if isinstance(v, float) and not spec.isnum(v):
        return None
    if isinstance(v, dict):
        return {k: _clean(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_clean(x) for x in v]
    return v


def _dump_doc(doc) -> str:
    """nlohmann's dump(1): keys sorted, one space indent, UTF-8 as is."""
    return json.dumps(_clean(doc), indent=1, sort_keys=True, ensure_ascii=False)


def _dump_line(doc) -> str:
    """nlohmann's dump(): compact, keys sorted."""
    return json.dumps(_clean(doc), separators=(',', ':'), sort_keys=True, ensure_ascii=False)


def write_atomic(path: str, text: str) -> bool:
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
    except OSError:
        pass
    tmp = f"{path}.tmp.{os.getpid()}"
    try:
        with open(tmp, 'w', encoding='utf-8', newline='') as fh:
            fh.write(text)
        os.rename(tmp, path)
        return True
    except OSError:
        try:
            os.remove(tmp)
        except OSError:
            pass
        return False


def append_locked(path: str, lines: str) -> bool:
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
    except OSError:
        return False
    ok = True
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        data = lines.encode('utf-8')
        off = 0
        while off < len(data):
            n = os.write(fd, data[off:])
            if n <= 0:
                ok = False
                break
            off += n
        os.fsync(fd)
    except OSError:
        ok = False
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)
    return ok


def sweep_tmp(d: str):
    """Leftover temp files of a run the time limit stopped."""
    if not os.path.isdir(d):
        return
    for root, _, files in os.walk(d):
        for f in files:
            if '.tmp.' in f:
                try:
                    os.remove(os.path.join(root, f))
                except OSError:
                    pass


def forecast_db_program() -> str:
    """cpp/bin/osa_forecast_db (public builds it: a DataReel store program), else one on PATH, else ''."""
    repo = os.environ.get('OSA_PUBLIC_REPO') or os.path.abspath(os.path.join(os.path.dirname(__file__), *['..'] * 4))
    prog = os.path.join(repo, 'cpp', 'bin', 'osa_forecast_db')
    if os.path.isfile(prog) and os.access(prog, os.X_OK):
        return prog
    import shutil
    return shutil.which('osa_forecast_db') or ''


def db_pass(data: str, var: str, timeout: float = FDB_TIMEOUT) -> str:
    """The new JSONL lines into the forecast object database: osa_forecast_db --once, bounded by `timeout` (a busy
    writer picks the lines up on its next pass). The note the summary line shows."""
    prog = forecast_db_program()
    if not prog:
        return "skipped (cpp/bin/osa_forecast_db is not built)"
    try:
        r = subprocess.run([prog, '--once', '--data', data, '--var', var], capture_output=True, text=True,
                           timeout=timeout)
    except subprocess.TimeoutExpired:
        return f"skipped (osa_forecast_db --once took over {timeout:g} s)"
    except OSError as e:
        return f"skipped ({e})"
    if r.returncode != 0:
        tail = (r.stderr or r.stdout or '').strip().splitlines()
        return f"skipped (exit {r.returncode}{': ' + tail[-1] if tail else ''})"
    import re
    m = re.search(r'(\d+) records added', r.stderr or '')
    return f"{m.group(1)} added" if m else "done"


def run(stamp: str, phase: str, data: str, var: str | None = None, model_path: str | None = None,
        cal_path: str | None = None, lists=None, bars_path: str | None = None, out_dir: str | None = None,
        charts: bool = True, use_db: bool = True, print_only: bool = False, log=None) -> int:
    """One run's cones (the C++ main(), step for step). The exit code."""
    log = log or (lambda m: print(m, file=sys.stderr, flush=True))
    day, now_min, _ = spec.parse_stamp(stamp)
    if not var:
        var = os.environ.get('OSAvar') or os.path.join(data, 'var')
    reports = os.path.join(spec.internal_root(data), 'screeners', 'sip', 'reports')
    lists = list(lists) if lists else spec.list_paths(data, phase)
    bars_path = bars_path or os.path.join(data, 'proc', 'osa_forecast', 'inputs', stamp, 'bars_5m.csv')
    model_path = model_path or os.path.join(spec.model_dir(data), 'forecast_model.json')
    cal_path = cal_path or os.path.join(spec.model_dir(data), 'calibration.json')
    out_dir = out_dir or os.path.join(reports, 'forecast')

    rows = spec.merged_rows(lists)                  # the session list's rows first, then the day list's others
    try:
        bars = spec.read_bars(bars_path) if os.path.exists(bars_path) else {}
    except OSError:
        bars = {}
    model = spec.usable_model(spec.load_json(model_path), day)
    calibration = spec.load_json(cal_path, {}) or {}
    spy = bars.get('SPY', [])
    fs = []                                         # (forecast, today's bars, row)
    for r in rows:
        b = bars.get(r['Ticker'])
        if not b:
            continue
        f = spec.evaluate(model, calibration, r, phase, b, spy, day, now_min)
        if f is not None:
            k = spec.origin_index(b, day, now_min)
            fs.append((f, spec.today_upto(b, day, k), r))
    arr = [f for f, _, _ in fs]
    if print_only:
        print(_dump_line(arr))
        return 0 if fs else 1
    if not rows or not bars:
        log(f"osa_sip_cone: {'no list rows' if not rows else 'no bars (' + bars_path + ')'}, nothing written")
        return 1
    sweep_tmp(out_dir)
    version = model.get('version', '') if model else 'baseline'
    doc = {'stamp': stamp, 'day': day, 'phase': phase, 'model_version': version,
           'model_fit_date': model.get('fit_date', '') if model else None, 'baseline': not model, 'picks': arr,
           'skipped': len(rows) - len(fs)}
    text = _dump_doc(doc) + "\n"
    ok = write_atomic(os.path.join(out_dir, f'sip_forecast_{stamp}.json'), text)
    ok = write_atomic(os.path.join(out_dir, 'sip_forecast_latest.json'), text) and ok
    lines = []
    for f in arr:                                   # the master copy
        j = dict(f)
        j.update({'type': 'forecast', 'id': f"{stamp}|{f['ticker']}|{phase}", 'day': day, 'stamp': stamp,
                  'event_time': f['origin_time'], 'model_version': version})
        lines.append(_dump_line(j) + "\n")
    ok = append_locked(os.path.join(data, 'proc', 'osa_forecast', day, 'forecasts.jsonl'), ''.join(lines)) and ok
    drawn = 0
    if charts and fs:
        from . import chart
        base = chart.BaseSpec.for_run(day, now_min)      # the shared layout, once per run
        cdir = os.path.join(out_dir, 'charts')
        os.makedirs(cdir, exist_ok=True)
        for f, today, r in fs:
            png = os.path.join(cdir, f"sip_forecast_{f['ticker']}_{phase}.png")
            tmp = f"{png}.tmp.{os.getpid()}"
            try:
                good = chart.draw_cone_chart(base, f, today, r, phase, tmp)
                if good:
                    os.rename(tmp, png)
                    drawn += 1
            except Exception as e:      # a chart never stops the run (as a cairo failure in C++)
                good = False
                log(f"osa_sip_cone: {f['ticker']} chart: {e}")
            if not good:
                try:
                    os.remove(tmp)
                except OSError:
                    pass
    db_note = db_pass(data, var) if use_db else "off"
    log(f"osa_sip_cone: {stamp} {phase}: {len(fs)} cones ({version}), {drawn} charts, db {db_note}"
        f"{'' if ok else ', WRITE ERRORS'}")
    return 0 if ok else 1


class _Parser(argparse.ArgumentParser):
    def error(self, message):           # bad arguments: exit 2, as the C++ step
        print(f"osa_sip_cone: {message}", file=sys.stderr)
        self.print_usage(sys.stderr)
        sys.exit(2)


def add_arguments(p, data_option: bool = True):
    p.add_argument('--stamp', default='')
    p.add_argument('--phase', default='')
    if data_option:
        p.add_argument('--data', default=None)
    p.add_argument('--var', default=None)
    p.add_argument('--model', default=None)
    p.add_argument('--calibration', default=None)
    p.add_argument('--list', action='append', default=None)
    p.add_argument('--bars', default=None)
    p.add_argument('--out', default=None)
    p.add_argument('--no-charts', action='store_true')
    p.add_argument('--no-db', action='store_true')
    p.add_argument('--limit-sec', type=int, default=20)
    p.add_argument('--print', action='store_true', dest='print_only')
    return p


def run_args(args) -> int:
    if args.limit_sec and args.limit_sec > 0:
        signal.signal(signal.SIGALRM, _on_alarm)
        signal.alarm(args.limit_sec)
    data = getattr(args, 'data', None) or os.environ.get('OSA_DATA') or ''
    try:
        spec.parse_stamp(args.stamp)
        good = len(args.stamp) >= 15 and args.phase in spec.SESSIONS and data
    except ValueError:
        good = False
    if not good:
        print("osa_sip_cone: --stamp YYYYmmdd_HHMMSS, --phase pre|regular|post and --data DIR are required",
              file=sys.stderr)
        return 2
    return run(args.stamp, args.phase, data, args.var, args.model, args.calibration, args.list, args.bars, args.out,
               charts=not args.no_charts, use_db=not args.no_db, print_only=args.print_only)


def main(argv=None) -> int:
    return run_args(add_arguments(_Parser(prog='osa_sip_cone', description='the forecast cone of a SIP run'))
                    .parse_args(argv))


if __name__ == '__main__':
    sys.exit(main())
