# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Parity of the C++ SIP run (cpp/bin/osa_sip_run) with the Python run (docs/automation/osa_sip_run_cpp.md).

For each production input snapshot (screeners/sip/reports/archive/inputs/<stamp>/), the snapshot is exported as a run
inputs folder (run_inputs.py), the C++ run reads it, and each C++ output is compared with what the Python run did on
the same inputs:

    select    selection.json symbols == the snapshot's analyzed symbols (same order); a difference that a stable
              gainers sort explains (pandas' quicksort orders equal changes either way) is 'tie_order', a match
    score     rows.jsonl / failed.json == pipeline.analyze_ticker on the snapshot (SnapshotProvider) for every
              analyzed symbol: every field of the Python row, numbers to 1e-9 relative, text exactly; the same
              symbols failed
    lists     daytrade.jsonl / session.jsonl == the day trade list and the session list of a shadow pipeline.run
              on the snapshot (its own data folder, the same regression corrections, no charts): same picks in the
              same order, every field of each Python pick (tuples as lists)
    csv       the C++ run's CSV files (<out>/data/...) byte for byte against the shadow run's (sip_candidates,
              sip_daytrade_top10, sip_daytrade_top10_<phase>, sip_movers_<phase>; public files and their var/internal
              twins); a difference names the file, line and column
    charts    with charts on both sides (a second shadow run): the same chart files (each pick's intraday chart, the
              summary and session timelines and their archive copies), PNG sizes within 4 px, the session click
              maps' rows and levels with every pixel within 4 px, and the CSV / HTML files (now naming each pick's
              Chart) byte for byte. Not in the default stages (one more shadow run per snapshot)
    cone      the forecast cone hand-off (compare_cone): the C++ run with OSA_SIP_CONE=on and osa_prod's osa_sip_cone
              against forecast/handoff.py + forecast/cone.py on the shadow run's lists: the cone inputs byte for
              byte, the log line, the cone's JSON / JSONL (numbers to 1e-6) and chart names. Needs lists; not in
              the default stages
    html      the HTML and the watch list byte for byte (sip_report.inc.html / .html / archive copy,
              sip_daytrade_<phase>.inc.html, sip_movers_<phase>.inc.html, watchlists/sip_daytrade_top10.txt)

    python3 -m osa_sip.run_parity [--last N | --stamp STAMP ...] [--keep DIR] [--json]

Exit 0 when every compared snapshot matches, 1 when one differs, 2 when none could be compared.
"""

from __future__ import annotations

import argparse
import functools
import os
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from . import run_inputs, snapshot
from .config import Paths, default_data_dir

REPO = Path(__file__).resolve().parents[3]
from . import prod_bin  # noqa: E402
BINARY = prod_bin.prod_bin('osa_sip_run')
if str(REPO / 'python') not in sys.path:           # snapshots pickle get_market_data errors
    sys.path.append(str(REPO / 'python'))


def run_cpp(inputs: Path, out: Path, binary: Path = BINARY, stage: str = 'score', charts: bool = False) -> subprocess.CompletedProcess:
    """The C++ run on an inputs folder; without charts (the shadow reference draws none) unless charts=True."""
    return subprocess.run([str(binary), '--inputs', str(inputs), '--out', str(out), '--stage', stage]
                          + ([] if charts else ['--no-charts']), capture_output=True, text=True, timeout=300)


def compare_select(snap: dict, out: Path) -> dict:
    got = json.loads((out / 'selection.json').read_text())
    want = list(snap['symbols'])
    res = {'stage': 'select', 'match': got['symbols'] == want, 'n': len(want)}
    if not res['match']:
        import types
        from .pipeline import select_symbols
        st = types.SimpleNamespace(**{**{'source': '', 'candidates': 50, 'daytrade_gainers': 10, 'news_hot': True},
                                      **(snap.get('settings') or {})})
        universe, gainers = snap['universe'], snap['gainers']
        screened = {r['Ticker']: r for r in universe.to_dict(orient='records')} if not universe.empty else {}
        stable = select_symbols(list(snap.get('tickers') or []), universe, gainers, list(snap.get('news_hot') or []),
                                screened, st, snap.get('phase', ''), sort_kind='stable', picks=snap.get('picks'))
        if stable == got['symbols']:
            res.update(match=True, tie_order=True)
    if not res['match']:
        res['missing'] = [s for s in want if s not in got['symbols']]
        res['extra'] = [s for s in got['symbols'] if s not in want]
        res['same_set'] = not res['missing'] and not res['extra']
        first = next((i for i, (a, b) in enumerate(zip(got['symbols'], want)) if a != b), min(len(want), len(got['symbols'])))
        res['first_diff'] = {'index': first, 'cpp': got['symbols'][first:first + 5], 'python': want[first:first + 5]}
    if got.get('phase') != snap.get('phase'):
        res['match'] = False
        res['phase'] = {'cpp': got.get('phase'), 'python': snap.get('phase')}
    return res


def _plain(v):
    if hasattr(v, 'item') and not isinstance(v, (str, bytes)):
        try:
            return v.item()
        except (ValueError, AttributeError):
            return v
    return v


def python_rows(snap: dict, paths, symbols: list | None = None) -> tuple[dict, dict]:
    """pipeline.analyze_ticker for every analyzed symbol of the snapshot, as a shadow run scores them (symbols: the
    stable selection when it differs from the recorded one only by the order of equal changes)."""
    import dataclasses
    import types
    import pandas as pd
    from . import pipeline
    from .config import Settings
    from .marketdata import DataError
    known = {f.name for f in dataclasses.fields(Settings)}
    settings = Settings(**{k: v for k, v in (snap.get('settings') or {}).items() if k in known})
    universe, gainers = snap['universe'], snap['gainers']
    screened = {r['Ticker']: r for r in universe.to_dict(orient='records')} if not universe.empty else {}
    st = types.SimpleNamespace(**dataclasses.asdict(settings))
    pipeline.select_symbols(list(snap.get('tickers') or []), universe, gainers, list(snap.get('news_hot') or []),
                            screened, st, snap.get('phase', ''), sort_kind='stable', picks=snap.get('picks'))
    provider = snapshot.SnapshotProvider(snap)
    rows, failed = {}, {}
    for symbol in (snap['symbols'] if symbols is None else symbols):
        try:
            rows[symbol] = pipeline.analyze_ticker(symbol, provider, settings, paths, screened.get(symbol, {}),
                                                   snap['now'])
        except DataError as error:
            failed[symbol] = str(error)
        except Exception as error:      # noqa: BLE001 - as the run: one bad ticker never stops it
            failed[symbol] = f"{type(error).__name__}: {error}"
    return rows, failed


def compare_score(snap: dict, out: Path, paths, rel: float = 1e-9, symbols: list | None = None) -> dict:
    from .engine import _same
    py_rows, py_failed = python_rows(snap, paths, symbols)
    cpp_rows = {}
    for line in (out / 'rows.jsonl').read_text().splitlines():
        if line.strip():
            r = json.loads(line)
            cpp_rows[r['Ticker']] = r
    cpp_failed = json.loads((out / 'failed.json').read_text())
    diffs = {}
    for sym, py in py_rows.items():
        cpp = cpp_rows.get(sym)
        if cpp is None:
            diffs[sym] = {'_row': 'missing in C++', 'cpp_failed': cpp_failed.get(sym)}
            continue
        bad = {k: [_plain(v), cpp.get(k)] for k, v in py.items() if not _same(_plain(v), cpp.get(k), rel, rel)}
        extra = sorted(set(cpp) - set(py))
        if extra:
            bad['_extra_fields'] = extra
        if bad:
            diffs[sym] = bad
    for sym in cpp_rows:
        if sym not in py_rows:
            diffs[sym] = {'_row': 'C++ only', 'python_failed': py_failed.get(sym)}
    res = {'stage': 'score', 'match': not diffs, 'rows': len(py_rows), 'failed': len(py_failed)}
    if diffs:
        res['diff_rows'] = len(diffs)
        res['diffs'] = dict(list(diffs.items())[:5])
        fields = {}
        for d in diffs.values():
            for k in d:
                fields[k] = fields.get(k, 0) + 1
        res['diff_fields'] = fields
    return res


def python_lists(snap: dict, corrections: dict, work: Path, all_stocks: Path | None = None, charts: bool = False) -> dict:
    """The shadow run's day trade list and session list (pipeline.run on the snapshot, in work/data)."""
    import dataclasses
    from unittest import mock
    from . import daytrade, pipeline
    from .config import Paths, Settings
    known = {f.name for f in dataclasses.fields(Settings)}
    settings = Settings(**{k: v for k, v in (snap.get('settings') or {}).items() if k in known})
    got = {}
    real_build = daytrade.build

    def build(*a, **kw):
        keep, day, label = real_build(*a, **kw)
        extras = kw.get('extras') if 'extras' in kw else (a[6] if len(a) > 6 else None)
        got.update(keep=keep, session=(extras or {}).get('session'), phase=(extras or {}).get('phase'),
                   session_day=day.isoformat(), label=label, bar_pool=(extras or {}).get('bar_pool'))
        return keep, day, label
    doc = {k: v for k, v in corrections.items() if k != 'sip_caps'}
    shadow = Paths(work / 'data')
    if all_stocks is not None and Path(all_stocks).is_dir() and not shadow.all_stocks.exists():
        shadow.all_stocks.parent.mkdir(parents=True, exist_ok=True)
        shadow.all_stocks.symlink_to(Path(all_stocks).resolve())      # the TAM report links (read only)
    real_quotes = Paths(Path(all_stocks).parent).quotes if all_stocks is not None else None
    if real_quotes is not None and real_quotes.is_dir() and not shadow.quotes.exists():
        shadow.quotes.parent.mkdir(parents=True, exist_ok=True)
        shadow.quotes.symlink_to(real_quotes.resolve())                 # the Finviz quote store fallback (read only)
    real_select = pipeline.select_symbols

    def select_stable(*a, **kw):        # equal changes in the C++ run's (stable) order: the same symbols on both sides
        kw['sort_kind'] = 'stable'
        return real_select(*a, **kw)
    with mock.patch.object(daytrade, 'build', build), mock.patch.object(pipeline, 'select_symbols', select_stable), \
            mock.patch.object(daytrade.regression, 'sip_corrections', lambda *a, **k: json.loads(json.dumps(doc))), \
            mock.patch.object(pipeline, 'write_daytrade_charts', pipeline.write_daytrade_charts if charts else lambda *a, **k: None), \
            mock.patch.dict('os.environ', {'OSA_SNAPSHOTS': 'off', 'OSA_UPLOAD': '0'}):
        pipeline.run([], settings, shadow, snapshot.SnapshotProvider(snap), snap=snap)
    return got


def _deep_same(a, b, rel) -> bool:
    from .engine import _same
    a = _plain(a)
    if isinstance(a, (list, tuple)):
        return isinstance(b, list) and len(a) == len(b) and all(_deep_same(x, y, rel) for x, y in zip(a, b))
    if isinstance(a, dict):
        return isinstance(b, dict) and set(a) == set(b) and all(_deep_same(a[k], b[k], rel) for k in a)
    return _same(a, b, rel, rel)


def compare_rows(name: str, py: list, cpp: list, rel: float = 1e-9) -> dict:
    res = {'stage': name, 'picks': len(py), 'cpp_picks': len(cpp)}
    pt, ct = [r['Ticker'] for r in py], [r['Ticker'] for r in cpp]
    diffs = {}
    if pt != ct:
        res['order'] = {'python': pt, 'cpp': ct}
    for r in py:
        c = next((x for x in cpp if x['Ticker'] == r['Ticker']), None)
        if c is None:
            continue
        bad = {k: [_plain(v) if not isinstance(v, (list, tuple, dict)) else str(v)[:200], c.get(k)]
               for k, v in r.items() if not k.startswith('_') and not _deep_same(v, c.get(k), rel)}
        extra = sorted(set(c) - {k for k in r if not k.startswith('_')})
        if extra:
            bad['_extra_fields'] = extra
        if bad:
            diffs[r['Ticker']] = bad
    res['match'] = pt == ct and not diffs
    if diffs:
        res['diff_rows'] = len(diffs)
        res['diffs'] = dict(list(diffs.items())[:4])
        fields = {}
        for d in diffs.values():
            for k in d:
                fields[k] = fields.get(k, 0) + 1
        res['diff_fields'] = fields
    return res


def compare_lists(snap: dict, out: Path, corrections: dict, work: Path, all_stocks=None, py: dict | None = None) -> list:
    py = py if py is not None else python_lists(snap, corrections, work, all_stocks)
    read = lambda f: [json.loads(x) for x in (out / f).read_text().splitlines() if x.strip()] \
        if (out / f).exists() else []   # noqa: E731
    res = [compare_rows('lists:day', py.get('keep') or [], read('daytrade.jsonl'))]
    session = py.get('session')
    res.append(compare_rows('lists:session', session or [], read('session.jsonl')))
    meta = json.loads((out / 'lists.json').read_text()) if (out / 'lists.json').exists() else {}
    if meta.get('session_day') != py.get('session_day') or meta.get('has_session') != (session is not None):
        res.append({'stage': 'lists:meta', 'match': False, 'python': {k: py.get(k) for k in ('session_day', 'phase')},
                    'cpp': meta})
    return res


CONE_DOCS = ('bars_5m.csv', 'windows.json')


def _cone_close(a, b, rel=1e-6) -> bool:
    """The cone's documents: numbers to rel (the cone tests' tolerance), everything else exactly."""
    import math
    if isinstance(a, dict) and isinstance(b, dict):
        return sorted(a) == sorted(b) and all(_cone_close(a[k], b[k], rel) for k in a)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(_cone_close(x, y, rel) for x, y in zip(a, b))
    if isinstance(a, float) and isinstance(b, (int, float)) and not isinstance(b, bool):
        return math.isclose(a, b, rel_tol=rel, abs_tol=1e-9)
    if isinstance(b, float) and isinstance(a, int) and not isinstance(a, bool):
        return math.isclose(a, b, rel_tol=rel, abs_tol=1e-9)
    return a == b


def _wait_log(log: Path, stamp: str, sec: float = 60.0) -> str:
    import time
    end = time.time() + sec
    while time.time() < end:
        if log.exists():
            line = next((x for x in log.read_text().splitlines() if x.startswith(stamp + ' ')), '')
            if line:
                return line
        time.sleep(0.2)
    return ''


def compare_cone(snap: dict, inputs: Path, work: Path, binary: Path, corrections: dict, all_stocks=None,
                 py: dict | None = None, model_dir: Path | None = None, data_dir: Path | None = None) -> list:
    """The forecast cone hand-off (forecast/handoff.py against osa_prod's sip_run_cone.h): the C++ run (--stage html,
    OSA_SIP_CONE=on) writes the cone inputs and starts osa_prod's osa_sip_cone beside it; the Python side writes the
    same two files from the shadow run's lists and the snapshot's bar answers and starts forecast/cone.py through
    the same waiter. Compared: bars_5m.csv and windows.json byte for byte (a JSON compare to 1e-9 names a number
    that differs only in its last digits), the log line, and the cone's JSON document, JSONL lines (numbers to 1e-6)
    and chart names. model_dir: forecast_model.json / calibration.json copied into both data folders (else the
    baseline cone)."""
    from .forecast import handoff
    stamp = snap['now'].strftime(snapshot.STAMP_FORMAT)
    py = py if py is not None else python_lists(snap, corrections, work, all_stocks)
    cdir, pdata = work / 'cone_cpp', work / 'data'
    for root in (cdir / 'data', pdata):
        if model_dir is not None:
            for name in ('forecast_model.json', 'calibration.json'):
                if (Path(model_dir) / name).is_file():
                    (root / 'var' / 'osa_forecast').mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(Path(model_dir) / name, root / 'var' / 'osa_forecast' / name)
    (cdir / 'data' / 'logs').mkdir(parents=True, exist_ok=True)     # a data folder has logs/ (the waiter's log)
    env = {**os.environ, 'OSA_SIP_CONE': 'on'}
    r = subprocess.run([str(binary), '--inputs', str(inputs), '--out', str(cdir), '--stage', 'html', '--no-charts'],
                       capture_output=True, text=True, timeout=300, env=env)
    if r.returncode != 0:
        return [{'stage': 'cone', 'match': False, 'error': (r.stderr or r.stdout).strip()[:400]}]
    st = snap.get('settings') or {}
    phase = py.get('phase') or snap.get('phase')
    picks = [('day', x) for x in py.get('keep') or []] + [(phase, x) for x in py.get('session') or []]
    lines = handoff.run_lines(snap.get('history') or {}, st, snap['now'], data_dir)
    proc = handoff.forecast_cone(pdata, stamp, phase, picks, lines, str(st.get('intraday_interval') or '5m'),
                                 run_inputs._ns(snap['now']) / 1e9, env={'OSA_SIP_CONE': 'on'})
    if proc is not None:
        proc.wait(timeout=120)
    res = []
    cin, pin = cdir / 'data' / 'proc' / 'osa_forecast' / 'inputs' / stamp, pdata / 'proc' / 'osa_forecast' / 'inputs' / stamp
    for name in CONE_DOCS:
        a, b = pin / name, cin / name
        e = {'stage': f'cone:{name}', 'match': a.exists() and b.exists() and a.read_bytes() == b.read_bytes()}
        if not e['match']:
            e.update(python_exists=a.exists(), cpp_exists=b.exists())
            if a.exists() and b.exists():
                if name.endswith('.json'):
                    ja, jb = json.loads(a.read_text()), json.loads(b.read_text())
                    # a pick's own number 1 ulp apart (the lists stage compares the rows to 1e-9): the hand-off wrote
                    # the row it was given; a match noted 'last_digit', the same keys in the same order
                    ulp = _cone_close(ja, jb, 1e-12) and [list(x) for x in ja] == [list(x) for x in jb]
                    e.update(match=ulp, last_digit=ulp, close_1e_9=_cone_close(ja, jb, 1e-9),
                             lines_differ=sum(x != y for x, y in zip(a.read_text().splitlines(),
                                                                       b.read_text().splitlines())))
                la, lb = a.read_text().splitlines(), b.read_text().splitlines()
                e['lines'] = [len(la), len(lb)]
                first = next((i for i, (x, y) in enumerate(zip(la, lb)) if x != y), min(len(la), len(lb)))
                e['first_diff'] = [first + 1, la[first] if first < len(la) else None, lb[first] if first < len(lb) else None]
        else:
            e['lines'] = len(a.read_text().splitlines())
        res.append(e)
    clog = _wait_log(cdir / 'data' / 'logs' / 'osa_sip_cone.log', stamp)
    plog = _wait_log(pdata / 'logs' / 'osa_sip_cone.log', stamp, 5)
    res.append({'stage': 'cone:log', 'match': bool(clog) and clog == plog, 'python': plog, 'cpp': clog})
    out = Path('var') / 'internal' / 'screeners' / 'sip' / 'reports' / 'forecast'     # (the cone: var/internal)
    docs = {}
    for who, root in (('py', pdata), ('cpp', cdir / 'data')):
        f = root / out / f'sip_forecast_{stamp}.json'
        docs[who] = json.loads(f.read_text()) if f.exists() else None
    e = {'stage': 'cone:document', 'match': docs['py'] is not None and docs['cpp'] is not None
         and _cone_close(docs['py'], docs['cpp'])}
    if docs['py'] is not None:
        e['cones'] = len(docs['py'].get('forecasts') or docs['py'].get('picks') or [])
    if not e['match']:
        e.update(python_exists=docs['py'] is not None, cpp_exists=docs['cpp'] is not None)
    res.append(e)
    jl = {}
    for who, root in (('py', pdata), ('cpp', cdir / 'data')):
        jl[who] = [json.loads(x) for f in sorted((root / 'proc' / 'osa_forecast').glob('*/forecasts.jsonl'))
                   for x in f.read_text().splitlines() if f'"stamp":"{stamp}"' in x.replace(' ', '')]
    res.append({'stage': 'cone:jsonl', 'lines': len(jl['py']), 'cpp_lines': len(jl['cpp']),
                'match': len(jl['py']) == len(jl['cpp']) and _cone_close(jl['py'], jl['cpp'])})
    charts = {}
    for who, root in (('py', pdata), ('cpp', cdir / 'data')):
        d = root / out / 'charts'
        charts[who] = sorted(p.name for p in d.glob('*.png')) if d.is_dir() else []
    res.append({'stage': 'cone:charts', 'charts': len(charts['py']), 'match': charts['py'] == charts['cpp'],
                **({} if charts['py'] == charts['cpp'] else {'python': charts['py'], 'cpp': charts['cpp']})})
    return res


def recorded_intraday(snap: dict) -> list:
    """The intraday bar requests the run recorded (resolve_bars: settings.intraday_period / interval, prepost), in
    the order they were made."""
    st = snap.get('settings') or {}
    period, interval = st.get('intraday_period', '5d'), st.get('intraday_interval', '5m')
    return [k[0] for k in (snap.get('history') or {}) if isinstance(k, tuple) and len(k) == 4
            and k[1] == period and k[2] == interval and k[3]]


def compare_pool(snap: dict, inputs: Path, work: Path, binary: Path, corrections: dict, all_stocks=None,
                 py: dict | None = None) -> dict:
    """The C++ bar pool (osa_sip_run --stage pool: the tickers whose intraday bars the run requests) against
    daytrade.build's bar_pool on the same snapshot; the snapshot's recorded requests are reported beside it
    (a run recorded with older code may have asked for a different pool)."""
    out = work / 'pool_out'
    r = run_cpp(inputs, out, binary, 'pool')
    if r.returncode != 0 or not (out / 'pool.json').exists():
        return {'stage': 'pool', 'match': False, 'error': (r.stderr or r.stdout).strip()[:400]}
    cpp = json.loads((out / 'pool.json').read_text())
    if py is None:
        py = python_lists(snap, corrections, work / 'pool_py', all_stocks)
    pp = list(py.get('bar_pool') or [])
    st = snap.get('settings') or {}
    want = pp if st.get('intraday', True) and st.get('bars_source', 'auto') in ('yahoo', 'auto') else []
    res = {'stage': 'pool', 'pool': len(pp), 'cpp_pool': len(cpp.get('pool') or []),
           'match': cpp.get('pool') == pp and cpp.get('requests') == want}
    rec = recorded_intraday(snap)
    res['recorded'] = len(rec)
    res['recorded_same'] = sorted(rec) == sorted(cpp.get('requests') or [])
    if not res['match']:
        res['python'], res['cpp'] = pp, cpp.get('pool')
    if not res['recorded_same']:
        res['recorded_only'] = sorted(set(rec) - set(cpp.get('requests') or []))[:20]
        res['cpp_only'] = sorted(set(cpp.get('requests') or []) - set(rec))[:20]
    return res


def frozen_now():
    """pd.Timestamp.now held at one moment for a whole check: catalysts.get_catalysts keeps news_days of news back
    from the wall clock, so the export and the Python reference must read the news at the same now."""
    from unittest import mock
    import pandas as pd
    fixed = pd.Timestamp.now(tz='UTC')
    local = pd.Timestamp.now() - pd.Timestamp.now(tz='UTC').tz_localize(None)     # this machine's UTC offset

    def now(tz=None):
        return fixed.tz_localize(None) + local.round('min') if tz is None else fixed.tz_convert(tz)
    return mock.patch.object(pd.Timestamp, 'now', staticmethod(now))


CSV_FILES = ('sip_candidates.csv', 'sip_daytrade_top10.csv', 'sip_daytrade_top10_{phase}.csv', 'sip_movers_{phase}.csv')


def _tie_only(ra: list, rb: list) -> bool:
    """Two movers files with the same Change sequence whose rows (Rank aside) differ only in the order of equal
    changes, or, for the group of equal changes cut by the top N at the end, in which of them made the list."""
    if len(ra) != len(rb) or not ra or 'Change' not in ra[0] or ra[0] != rb[0]:
        return False
    ci, ri = ra[0].index('Change'), ra[0].index('Rank') if 'Rank' in ra[0] else None
    if [x[ci] for x in ra[1:]] != [x[ci] for x in rb[1:]]:
        return False
    last = ra[-1][ci] if len(ra) > 1 else None
    def by_change(rows):
        out = {}
        for x in rows[1:]:
            out.setdefault(x[ci], []).append(tuple(v for i, v in enumerate(x) if i != ri))
        return {k: sorted(v) for k, v in out.items()}
    ga, gb = by_change(ra), by_change(rb)
    return all(ga[k] == gb[k] for k in ga if k != last)


def compare_csv(snap: dict, out: Path, work: Path) -> list:
    import csv
    import io
    res = []
    for name in CSV_FILES:
        name = name.format(phase=snap.get('phase'))
        for sub in ('screeners/sip/reports', 'var/internal/screeners/sip/reports'):
            py, cpp = work / 'data' / sub / name, out / 'data' / sub / name
            r = {'stage': f"csv:{'internal/' if 'internal' in sub else ''}{name}", 'match': True}
            if py.exists() != cpp.exists():
                r.update(match=False, python_exists=py.exists(), cpp_exists=cpp.exists())
            elif py.exists():
                a, b = py.read_bytes(), cpp.read_bytes()
                if a != b:
                    r['match'] = False
                    ra = list(csv.reader(io.StringIO(a.decode())))
                    rb = list(csv.reader(io.StringIO(b.decode())))
                    r['lines'] = [len(ra), len(rb)]
                    if ra and rb and ra[0] != rb[0]:
                        r['header'] = {'python_only': [c for c in ra[0] if c not in rb[0]],
                                       'cpp_only': [c for c in rb[0] if c not in ra[0]]}
                    elif 'movers' in name and _tie_only(ra, rb):
                        r.update(match=True, tie_order=True)        # equal changes in another order (quicksort)
                    else:
                        cols = {}
                        for i, (x, y) in enumerate(zip(ra[1:], rb[1:]), 2):
                            for c, u, v in zip(ra[0], x, y):
                                if u != v:
                                    cols.setdefault(c, {'line': i, 'python': u[:120], 'cpp': v[:120], 'n': 0})
                                    cols[c]['n'] += 1
                        r['cells'] = cols
            res.append(r)
    return res


ARCHIVE_FILES = ('screeners/sip/reports/archive/sip_candidates_{stamp}.csv',
                 'screeners/sip/reports/archive/sip_daytrade_top10_{stamp}.csv',
                 'screeners/sip/reports/archive/sip_daytrade_top10_{phase}_{stamp}.csv',
                 'screeners/sip/reports/archive/sip_universe_{stamp}.csv', 'screeners/sip/css/osa_sip.css')
HTML_FILES = ('screeners/sip/reports/sip_report.inc.html', 'screeners/sip/reports/sip_report.html',
              'screeners/sip/reports/archive/sip_report_{stamp}.html', 'screeners/sip/reports/sip_daytrade_{phase}.inc.html',
              'screeners/sip/reports/sip_movers_{phase}.inc.html', 'screeners/sip/watchlists/sip_daytrade_top10.txt')


def compare_html(snap: dict, out: Path, work: Path, tie_files=()) -> list:
    """tie_files: CSV names whose difference was only the order of equal changes (their HTML follows them)."""
    res = []
    stamp = snap['now'].strftime(snapshot.STAMP_FORMAT)
    for rel in HTML_FILES + ARCHIVE_FILES:
        rel = rel.format(phase=snap.get('phase'), stamp=stamp)
        py, cpp = work / 'data' / rel, out / 'data' / rel
        r = {'stage': f"html:{Path(rel).name}", 'match': True}
        if py.exists() != cpp.exists():
            r.update(match=False, python_exists=py.exists(), cpp_exists=cpp.exists())
        elif py.exists():
            a, b = py.read_text(), cpp.read_text()
            csv_twin = Path(rel).name.replace('.inc.html', '.csv')
            if a != b and csv_twin in tie_files:          # rendered from the same rows as its CSV
                r.update(tie_order=True)
            elif a != b:
                i = next((k for k, (x, y) in enumerate(zip(a, b)) if x != y), min(len(a), len(b)))
                r.update(match=False, at=i, sizes=[len(a), len(b)], python=a[max(0, i - 120):i + 120], cpp=b[max(0, i - 120):i + 120])
        res.append(r)
    return res


def _png_size(path: Path):
    import struct
    return struct.unpack('>II', path.read_bytes()[16:24])


def compare_charts(snap: dict, inputs: Path, work: Path, binary: Path, corrections: dict, all_stocks) -> list:
    """Both runs with charts: chart files, sizes, click maps, and the files that name the charts."""
    pyw, out = work / 'charts_py', work / 'charts_cpp'
    python_lists(snap, corrections, pyw, all_stocks, charts=True)
    r = run_cpp(inputs, out, binary, 'html', charts=True)
    if r.returncode != 0:
        return [{'stage': 'charts', 'match': False, 'error': (r.stderr or r.stdout)[:300]}]
    res = []
    rel = 'screeners/sip/reports/charts'
    pyc = {p.name for p in (pyw / 'data' / rel).glob('*.png')}
    cpc = {p.name for p in (out / 'data' / rel).glob('*.png')}
    r = {'stage': 'charts:files', 'match': pyc == cpc, 'n': len(pyc)}
    if pyc != cpc:
        r.update(python_only=sorted(pyc - cpc), cpp_only=sorted(cpc - pyc))
    res.append(r)
    sizes = {}
    for name in sorted(pyc & cpc):
        a, b = _png_size(pyw / 'data' / rel / name), _png_size(out / 'data' / rel / name)
        if abs(a[0] - b[0]) > 4 or abs(a[1] - b[1]) > 4:
            sizes[name] = [a, b]
    res.append({'stage': 'charts:sizes', 'match': not sizes, **({'sizes': dict(list(sizes.items())[:5])} if sizes else {})})
    arc = 'screeners/sip/reports/archive/charts'
    pa = {p.name for p in (pyw / 'data' / arc).glob('*.png')}
    ca = {p.name for p in (out / 'data' / arc).glob('*.png')}
    res.append({'stage': 'charts:archive', 'match': pa == ca, **({'python_only': sorted(pa - ca), 'cpp_only': sorted(ca - pa)} if pa != ca else {})})
    for j in sorted((pyw / 'data' / 'var/internal' / rel).glob('*.json')):
        cj = out / 'data' / 'var/internal' / rel / j.name
        st = {'stage': f'charts:clickmap:{j.name}', 'match': True}
        if not cj.exists():
            st.update(match=False, cpp_exists=False)
        else:
            a, b = json.loads(j.read_text()), json.loads(cj.read_text())
            bad = []
            if abs(a['width'] - b['width']) > 4 or abs(a['height'] - b['height']) > 4:
                bad.append(['size', [a['width'], a['height']], [b['width'], b['height']]])
            if [x['ticker'] for x in a['rows']] != [x['ticker'] for x in b['rows']]:
                bad.append(['tickers', [x['ticker'] for x in a['rows']], [x['ticker'] for x in b['rows']]])
            for x, y in zip(a['rows'], b['rows']):
                for k in ('y0', 'y1'):
                    if abs(x[k] - y[k]) > 4:
                        bad.append([x['ticker'], k, x[k], y[k]])
                if [(l['name'], l['price']) for l in x['levels']] != [(l['name'], l['price']) for l in y['levels']]:
                    bad.append([x['ticker'], 'levels', x['levels'], y['levels']])
                else:
                    for l, m in zip(x['levels'], y['levels']):
                        if abs(l['x'] - m['x']) > 4:
                            bad.append([x['ticker'], l['name'], l['x'], m['x']])
            if bad:
                st.update(match=False, diffs=bad[:6])
        res.append(st)
    # the files that name the charts, byte for byte
    stamp = snap['now'].strftime(snapshot.STAMP_FORMAT)
    for name in CSV_FILES:
        for sub in ('screeners/sip/reports', 'var/internal/screeners/sip/reports'):
            p = f"{sub}/{name.format(phase=snap.get('phase'))}"
            a, b = pyw / 'data' / p, out / 'data' / p
            if a.exists() or b.exists():
                same = a.exists() and b.exists() and a.read_bytes() == b.read_bytes()
                res.append({'stage': f"charts:{'internal/' if 'internal' in sub else ''}{Path(p).name}", 'match': same})
    for p in HTML_FILES:
        p = p.format(phase=snap.get('phase'), stamp=stamp)
        a, b = pyw / 'data' / p, out / 'data' / p
        if a.exists() or b.exists():
            same = a.exists() and b.exists() and a.read_bytes() == b.read_bytes()
            res.append({'stage': f"charts:{Path(p).name}", 'match': same})
    return res


def check(folder: Path, work: Path, binary: Path = BINARY, paths=None, wanted=('select', 'score')) -> dict:
    with frozen_now():
        return _check(folder, work, binary, paths, wanted)


def _check(folder: Path, work: Path, binary: Path = BINARY, paths=None, wanted=('select', 'score')) -> dict:
    snap = snapshot.load(folder)
    inputs = run_inputs.export_snapshot(snap, work / 'inputs', all_stocks=paths.all_stocks if paths else None,
                                        data_dir=paths.root if paths else None)
    unrecorded = []
    if 'pool' in wanted:                    # requests the current pool makes that the run (older code) never made
        unrecorded = unrecorded_requests(snap, inputs, work, binary)
        if unrecorded:                      # replayed as failed requests on both sides (the run's miss path)
            inputs = run_inputs.export_snapshot(snap, work / 'inputs', all_stocks=paths.all_stocks if paths else None,
                                                data_dir=paths.root if paths else None)
    out = work / 'out'
    r = run_cpp(inputs, out, binary, 'html' if 'html' in wanted else 'csv' if 'csv' in wanted else 'lists' if 'lists' in wanted
                else 'score' if 'score' in wanted or 'pool' in wanted else 'select')
    if r.returncode != 0:
        return {'stamp': folder.name, 'ok': False, 'error': (r.stderr or r.stdout).strip()[:400]}
    stages = [compare_select(snap, out)]
    if 'score' in wanted:
        # 11/10/2026: a selection equal only by the order of equal changes (tie_order) scores the C++ run's (stable)
        # symbols: the recorded run's quicksort may have cut a different one of two equal gainers at the limit
        stable = json.loads((out / 'selection.json').read_text())['symbols'] if stages[0].get('tie_order') else None
        stages.append(compare_score(snap, out, paths, symbols=stable))
    py = None
    if 'pool' in wanted:
        corr = json.loads((inputs / 'corrections.json').read_text())
        py = python_lists(snap, corr, work, paths.all_stocks if paths else None) if 'lists' in wanted else None
        stages.append(compare_pool(snap, inputs, work, binary, corr, paths.all_stocks if paths else None, py=py))
    if 'lists' in wanted:
        if py is None and 'cone' in wanted:         # one shadow run for the lists and the cone
            py = python_lists(snap, json.loads((inputs / 'corrections.json').read_text()), work,
                              paths.all_stocks if paths else None)
        stages += compare_lists(snap, out, json.loads((inputs / 'corrections.json').read_text()), work,
                                paths.all_stocks if paths else None, py=py)
        if 'csv' in wanted:
            stages += compare_csv(snap, out, work)
        if 'html' in wanted:
            ties = {s['stage'].split(':', 1)[1] for s in stages if s.get('tie_order') and s['stage'].startswith('csv:')}
            stages += compare_html(snap, out, work, ties)
        if 'cone' in wanted:
            stages += compare_cone(snap, inputs, work, binary, json.loads((inputs / 'corrections.json').read_text()),
                                   paths.all_stocks if paths else None, py=py,
                                   model_dir=(paths.root / 'var' / 'osa_forecast') if paths else None,
                                   data_dir=paths.root if paths else None)
        if 'charts' in wanted:
            ties = {s['stage'].split(':', 1)[1] for s in stages if s.get('tie_order')}
            for st in compare_charts(snap, inputs, work, binary, json.loads((inputs / 'corrections.json').read_text()),
                                     paths.all_stocks if paths else None):
                if not st['match'] and st['stage'].split(':', 1)[1] in ties:
                    st.update(match=True, tie_order=True)
                stages.append(st)
    return {'stamp': folder.name, 'ok': all(s['match'] for s in stages), 'stages': stages,  # noqa: E501
            'tie_order': any(s.get('tie_order') for s in stages), 'unrecorded': unrecorded}  # noqa: E501


def unrecorded_requests(snap: dict, inputs: Path, work: Path, binary: Path) -> list:
    """The C++ pool's intraday requests the snapshot has no answer for (a run recorded by older pool code): each is put
    in the snapshot as the failed request a replay makes of it (SnapshotProvider's miss: DataError), so the Python
    reference (resolve_bars: the Finviz quote store) and the C++ inputs (run_inputs.finviz_fallback) both see a failed
    request. Returns the tickers."""
    from .marketdata import DataError
    r = run_cpp(inputs, work / 'pool_probe', binary, 'pool')
    if r.returncode != 0 or not (work / 'pool_probe' / 'pool.json').exists():
        return []
    st = snap.get('settings') or {}
    period, interval = st.get('intraday_period', '5d'), st.get('intraday_interval', '5m')
    hist = snap.setdefault('history', {})
    out = []
    for t in json.loads((work / 'pool_probe' / 'pool.json').read_text()).get('requests') or []:
        key = (t, period, interval, True)
        if key not in hist:
            hist[key] = ('error', DataError(f"{t}: {interval} bars ({period}) are not in the input snapshot"))
            out.append(t)
    return out


def _one(folder: Path, binary: Path, paths, wanted, keep) -> dict:
    import logging
    logging.disable(logging.WARNING)            # the shadow runs' per-ticker warnings
    work = (keep / folder.name) if keep else Path(tempfile.mkdtemp(prefix='sip_parity_'))
    try:
        return check(folder, work, binary, paths, wanted)
    except Exception as error:      # noqa: BLE001 - one unreadable snapshot never stops the rest
        return {'stamp': folder.name, 'ok': False, 'error': f"{type(error).__name__}: {error}"}
    finally:
        if not keep:
            shutil.rmtree(work, ignore_errors=True)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description='C++ SIP run parity (docs/automation/osa_sip_run_cpp.md)')
    ap.add_argument('--data-dir', type=Path)
    ap.add_argument('--last', type=int, default=0, help='the last N snapshots (default: all)')
    ap.add_argument('--stamp', action='append', default=[], help='one snapshot stamp (repeatable)')
    ap.add_argument('--binary', type=Path, default=BINARY)
    ap.add_argument('--keep', type=Path, help='keep each snapshot\'s inputs and C++ outputs under DIR/<stamp>')
    ap.add_argument('--json', action='store_true', help='one JSON line per snapshot')
    ap.add_argument('--jobs', type=int, default=1, help='snapshots compared at once (forked workers, nice 10)')
    ap.add_argument('--stages', default='select,score,lists,csv,html', help='stages to compare (default select,score,lists,csv,html)')
    args = ap.parse_args(argv)
    paths = Paths(args.data_dir.expanduser() if args.data_dir else default_data_dir())
    folders = snapshot.ready(paths)
    if args.stamp:
        folders = [f for f in folders if f.name in set(args.stamp)]
    elif args.last:
        folders = folders[-args.last:]
    if not args.binary.exists():
        print(f"{args.binary} not built (cmake --build cpp/build --target osa_sip_run)", file=sys.stderr)
        return 2
    n = bad = ties = 0
    job = functools.partial(_one, binary=args.binary, paths=paths, wanted=tuple(args.stages.split(',')), keep=args.keep)
    if args.jobs > 1:
        import concurrent.futures
        import multiprocessing
        pool = concurrent.futures.ProcessPoolExecutor(max_workers=args.jobs, mp_context=multiprocessing.get_context('fork'),
                                                      initializer=os.nice, initargs=(10,))
        results = pool.map(job, folders)
    else:
        pool, results = None, map(job, folders)
    for res in results:
        n += 1
        bad += 0 if res['ok'] else 1
        ties += 1 if res.get('tie_order') else 0
        if args.json:
            print(json.dumps(res), flush=True)
        elif not res['ok']:
            print(f"{res['stamp']}: DIFF {json.dumps(res.get('error') or [s for s in res['stages'] if not s['match']])}")
    if pool is not None:
        pool.shutdown()
    if not args.json:
        print(f"{n} snapshots compared, {n - bad} match ({ties} only by the order of equal changes), {bad} differ")
    return 2 if n == 0 else (1 if bad else 0)


if __name__ == '__main__':
    sys.exit(main())
