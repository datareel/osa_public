# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The SIP run's inputs gather in C++ (cpp/bin/osa_sip_inputs; docs/automation/osa_sip_run_cpp.md, "Inputs gather in
C++"), beside the Python gather (run_inputs.export_snapshot), with a diff report. The Python gather and run are not
changed: this module only calls the C++ program and reads the two folders.

    the switch (first that is set):  OSA_SIP_INPUTS=python|shadow|cpp   (environment: emergency / tests)
                                     <data>/var/osa_sip_run_cpp/inputs.<core>   (one word, read at each run)
                                     else python (today: nothing runs)

    python   as today: osa_sip_run publishes from the Python folder, the C++ gather does not run.
    shadow   after the Python gather, osa_sip_inputs writes $OSAvar/osa_sip_run_cpp/inputs_shadow/<stamp> (a scratch
             folder, never published) while osa_sip_run publishes from the Python folder; each file is then diffed
             against Python's: one line per run in $OSAvar/osa_sip_run_cpp/inputs_parity.jsonl (stamp, seconds each
             side, per file match / first differing line and field) and inputs_parity_latest.txt (human readable).
    cpp      the same, but osa_sip_run publishes from the C++ folder (the Python folder is still built and diffed);
             a C++ gather that fails or runs past the budget = the Python folder, logged.
             The diff off (shadow_checks.py): <data>/var/osa_sip_run_cpp/inputs_diff.off or OSA_SIP_INPUTS_DIFF=off
             = no diff and no inputs_parity.jsonl line; the Python folder is still built (the C++ gather reads it) and
             is still the fallback. production.jsonl inputs_gather.diff says 'off'. Rollback: rm the file.

The lean Python export (retire-python-prepass, 11/10): OSA_SIP_PY_EXPORT=full|lean, else the file
<data>/var/osa_sip_run_cpp/py_export.<core> (one word), else full (today). lean takes effect only when the gather
is cpp, its binary is built and the diff is off (lean_export): the Python folder is then written without inputs.json
and corrections.json (run_inputs.LEAN_SKIPS: the per-symbol profile / news fields and the corrections, which the C++
gather builds itself; it reads only the Python folder's screens and bars). A C++ gather that fails, runs past its
budget or does not start = the two files written into the Python folder (run_inputs.complete_export, byte for byte
the full export's) before osa_sip_run publishes from it: the fallback is unchanged. production.jsonl
inputs_gather.py_export says which ran. Rollback: `echo full > $OSAvar/osa_sip_run_cpp/py_export.public` (or rm it).

The C++ gather never fails or delays a run beyond OSA_SIP_INPUTS_TIMEOUT (10 s; in shadow it runs while osa_sip_run
publishes): every error is caught and logged in the record. The diff is a REPORT (design rule 11/04), not a gate: where the
two differ because of what each side can see (a news item that arrived between the two reads, a hot list entry that
aged out) the record says which file and field. The profile fields the Finviz table lacks come from the registered
Python feeds the C++ gather runs (osa_sip/feeds: the yahoo fallback): OFF by default; on with OSA_SIP_INPUTS_FEEDS=on
or the file $OSAvar/osa_sip_run_cpp/feeds.on (OSA_SIP_INPUTS_FEEDS=off wins).

Replay (recorded production snapshots, read-only; outputs in a scratch folder):

    python3 -m osa_sip.inputs_cpp replay [--last N | --stamp STAMP ...] [--publish] [--keep DIR] [--json]

exports each snapshot with Python, gathers it in C++ from the same files (the snapshot's recorded hot list, news
published by the run's time + 2 min, the profile table of the run's time), diffs the folders and with --publish runs
osa_sip_run on both and compares every published CSV / HTML file.
"""

from __future__ import annotations

import argparse
import datetime
import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

log = logging.getLogger('osa_sip.inputs_cpp')

REPO = Path(__file__).resolve().parents[3]
from . import prod_bin  # noqa: E402
BINARY = prod_bin.prod_bin('osa_sip_inputs')
MODES = ('python', 'shadow', 'cpp')
FILES = ('meta.json', 'universe.csv', 'universe_dtypes.json', 'gainers.csv', 'gainers_dtypes.json', 'news_hot.json',
         'picks.json',
         'bars.jsonl', 'bar_errors.json', 'bar_sources.json', 'bar_naive.json', 'corrections.json', 'inputs.json')
TIMEOUT = 10.0
KEEP_SHADOW = 20
REPLAY_NEWS_LAG_SEC = 120           # a replay keeps the news published up to the run's time + this (the run read later)
REPLAY_PROFILE_LAG_SEC = 30         # the profile table as of this long after the run's start (when the run read it)
REPLAY_PROFILE_UNTIL_SEC = 600      # a table written later than this after the run is a later run's


def available(binary: Path | None = None) -> bool:
    binary = binary or BINARY
    return binary.exists() and os.access(binary, os.X_OK)


def feeds_on(paths, env=None) -> bool:
    """The profile feeds (feeds.json, the Yahoo fallback by default): OSA_SIP_INPUTS_FEEDS=on|off, else the switch
    file <data>/var/osa_sip_run_cpp/feeds.on; off without either."""
    env = os.environ if env is None else env
    v = env.get('OSA_SIP_INPUTS_FEEDS', '').strip().lower()
    if v in ('off', '0', 'no', 'false'):
        return False
    if v in ('on', '1', 'yes', 'true'):
        return True
    try:
        return (Path(paths.root) / 'var' / 'osa_sip_run_cpp' / 'feeds.on').exists()
    except (AttributeError, TypeError):
        return False


def mode(root: Path | None, core: str | None = None, env=None) -> tuple[str, str]:
    """(mode, why). root: <data>/var/osa_sip_run_cpp."""
    env = os.environ if env is None else env
    v = env.get('OSA_SIP_INPUTS', '').strip().lower()
    if v in MODES:
        return v, 'OSA_SIP_INPUTS'
    if root is not None:
        f = Path(root) / f"inputs.{core or env.get('OSA_CORE') or 'public'}"
        try:
            v = f.read_text().strip().lower()
            if v in MODES:
                return v, str(f)
            log.warning("%s: '%s' is not python, shadow or cpp; ignored", f, v)
        except OSError:
            pass
    return 'python', 'default'


EXPORT_MODES = ('full', 'lean')


def export_mode(root: Path | None, core: str | None = None, env=None) -> tuple[str, str]:
    """('full' | 'lean', why): the switch of the Python export beside a cpp gather. root: <data>/var/osa_sip_run_cpp."""
    env = os.environ if env is None else env
    v = env.get('OSA_SIP_PY_EXPORT', '').strip().lower()
    if v in EXPORT_MODES:
        return v, 'OSA_SIP_PY_EXPORT'
    if root is not None:
        f = Path(root) / f"py_export.{core or env.get('OSA_CORE') or 'public'}"
        try:
            v = f.read_text().strip().lower()
            if v in EXPORT_MODES:
                return v, f"switch {f.name}"
            log.warning("%s: '%s' is not full or lean; ignored", f, v)
        except OSError:
            pass
    return 'full', 'default'


def lean_export(paths, env=None) -> tuple[bool, str]:
    """(lean, why): True only when the switch says lean AND the gather is cpp with its binary built AND the diff is
    off (a diff needs Python's whole folder). Never raises (an error = the full export)."""
    try:
        root = Path(paths.root) / 'var' / 'osa_sip_run_cpp'
        m, why = export_mode(root, env=env)
        if m != 'lean':
            return False, why
        if mode(root, env=env)[0] != 'cpp':
            return False, f"lean ({why}) needs the cpp gather: full"
        if not available():
            return False, f"lean ({why}): osa_sip_inputs not built: full"
        if not diff_off(root, env):
            return False, f"lean ({why}): the inputs diff is on: full"
        return True, why
    except Exception as error:          # noqa: BLE001 - the full export, as before
        return False, f"lean switch not read ({type(error).__name__}: {error}): full"


def _jsonable(value):
    from .run_inputs import _jsonable as j
    return j(value)


def _now_epoch(now: datetime.datetime) -> float:
    import pandas as pd
    t = pd.Timestamp(now)
    t = t.tz_localize('America/New_York') if t.tzinfo is None else t
    return t.timestamp()


def recorded_news(snap: dict) -> dict:
    """{symbol: news database items} from the news a run recorded (news_source.as_yahoo's layout back to the
    database's: time, title, tags, apis, rating, kind, subjects); a recorded error = no news, as get_catalysts reads it."""
    out = {}
    for sym, fields in (snap.get('ticker_fields') or {}).items():
        kind, items = (fields or {}).get('news') or (None, None)
        if kind is None:
            continue
        rows = []
        for i in (items if kind == 'ok' and isinstance(items, list) else []):
            if not isinstance(i, dict) or not isinstance(i.get('providerPublishTime'), (int, float)):
                continue
            t = datetime.datetime.fromtimestamp(int(i['providerPublishTime']), datetime.timezone.utc)
            row = {'time': t.strftime('%Y-%m-%dT%H:%M:%SZ'), 'title': i.get('title') or '',
                   'tags': list(i.get('tags') or []), 'apis': list(i.get('apis') or []),
                   'rating': i.get('rating') or '', 'kind': i.get('kind', 'news')}
            if isinstance(i.get('subjects'), list):
                row['subjects'] = list(i['subjects'])     # the gather keeps only the symbol's own (news_db.h split_subjects)
            rows.append(row)
        out[sym] = rows
    return out


def infos_of(snap: dict) -> dict:
    return {s: (f.get('info') or (None, None)) for s, f in (snap.get('ticker_fields') or {}).items()}


def replay_profile_table(snap: dict, paths, window: float = REPLAY_PROFILE_UNTIL_SEC):
    """Of the Finviz profile tables written from finviz_max_age before the run to `window` s after it, the one the
    run's recorded Finviz fields come from (most symbols equal; the newest on a tie); None without such fields."""
    import re
    import pandas as pd
    from .profile_source import info_row
    rec = {s: v for s, (kind, v) in infos_of(snap).items()
           if kind == 'ok' and isinstance(v, dict) and v.get('profileSource') == 'finviz'}
    if not rec:
        return None
    epoch = _now_epoch(snap['now'])
    age = float((snap.get('settings') or {}).get('finviz_max_age', 0.5)) * 3600
    pat = re.compile(r'^finviz(?:finance|elite)_profile_stock_table_\d{8}_\d{6}_(\d+)\.csv$')
    best = None
    for f in Path(paths.market_data).iterdir() if Path(paths.market_data).is_dir() else []:
        m = pat.match(f.name)
        if not m or not (epoch - age - window <= int(m.group(1)) <= epoch + window):
            continue
        try:
            df = pd.read_csv(f, keep_default_na=False, na_values=[''], dtype=str)
        except Exception:       # noqa: BLE001
            continue
        rows = {}
        for r in df.to_dict('records'):
            sym = str(r.get('Ticker') or '').strip().upper()
            if sym in rec and sym not in rows:
                rows[sym] = r
        score = sum(1 for sym, r in rows.items() if info_row(r) == rec[sym])
        key = (score, int(m.group(1)))
        if best is None or key > best[0]:
            best = (key, f)
    return best[1] if best else None


def request(snap: dict, py_folder: Path, paths, settings=None, replay: bool = False, work: Path | None = None,
            env=None, news: str = 'db', cache_write: bool = False) -> dict:
    """The C++ gather's request for a run: the run's time, phase, tickers and settings (the snapshot's), the screens
    and bars as the run read them (the Python folder's files: the C++ fetchers' formats), and the sources the C++
    gather reads itself (news database, hot list, profile table, corrections, TAM reports)."""
    env = os.environ if env is None else env
    from . import news_source, profile_source
    from .regression import apply as regression
    py_folder = Path(py_folder)
    now = snap['now']
    req = {'now': now.isoformat(), 'stamp': now.strftime('%Y%m%d_%H%M%S'), 'phase': snap.get('phase') or '',
           'tickers': list(snap.get('tickers') or []), 'settings': snap.get('settings') or {},
           'universe': str(py_folder / 'universe.csv'), 'gainers': str(py_folder / 'gainers.csv'),
           'bars_dir': str(py_folder),
           'news_data': env.get('OSA_CORE_MAIN_DATA') or str(paths.root), 'news_mode': news_source.mode(env),
           'data': str(paths.root), 'regression': regression.enabled(env), 'all_stocks': str(paths.all_stocks),
           'market_dir': str(paths.market_data)}
    # the hot picks the run read at its time (picks.py), live and in a replay: both gathers record the same picks
    pf = Path(work or py_folder.parent) / 'picks_entries.json'
    pf.write_text(json.dumps(list(snap.get('picks') or []), default=_jsonable))
    req['picks_entries'] = str(pf)
    if replay:
        epoch = _now_epoch(now)
        finviz = any(kind == 'ok' and isinstance(v, dict) and v.get('profileSource') == 'finviz'
                     for kind, v in infos_of(snap).values())
        req['profile'] = 'finviz' if finviz else 'yahoo'
        req['profile_at'] = epoch + REPLAY_PROFILE_LAG_SEC
        req['profile_until'] = epoch + REPLAY_PROFILE_UNTIL_SEC
        req['news_until_ns'] = int((epoch + REPLAY_NEWS_LAG_SEC) * 1e9)
        hot = Path(work or py_folder.parent) / 'hot_entries.json'
        hot.write_text(json.dumps(list(snap.get('news_hot') or []), default=_jsonable))
        req['hot_entries'] = str(hot)
        if news == 'recorded':              # the news the run recorded in place of today's database
            f = Path(work or py_folder.parent) / 'news_items.json'
            f.write_text(json.dumps(recorded_news(snap), default=_jsonable))
            req['news_items'] = str(f)
        # no network in a replay: the Yahoo info the run recorded (tickers without a Finviz profile), and the profile
        # table the run read (of the tables written around its time, the one its recorded fields come from)
        yinfo = {s: v for s, (kind, v) in infos_of(snap).items()
                 if kind == 'ok' and isinstance(v, dict) and v and v.get('profileSource') != 'finviz'}
        f = Path(work or py_folder.parent) / 'yahoo_info.json'
        f.write_text(json.dumps(yinfo, default=_jsonable))
        req.update(yahoo='recorded', yahoo_file=str(f), feeds_off=True)
        table = replay_profile_table(snap, paths)
        if table is not None:
            req['profile_table'] = str(table)
    else:
        req['profile'] = profile_source.mode(settings, env=env, paths=paths)
        # the profile feeds (feeds/): the registry, the yahoo fallback when there is none; the run's python
        req['feeds_file'] = str(Path(paths.root) / 'var' / 'osa_sip_run_cpp' / 'feeds.json')
        req['repo'] = str(REPO)
        req['feed_python'] = env.get('OSA_PYTHON') or sys.executable
        req['cache_write'] = bool(cache_write)
        if not feeds_on(paths, env):
            req['feeds_off'] = True             # no feed runs (the emergency switch; tests)
        # the run's direct news fetch of the symbols the news manager does not cover (NewsStackProvider's cache: the
        # SIP disk cache of the run's data folder; none with OSA_SIP_CACHE=off, as the run)
        from . import datacache
        req['news_cache'] = str(datacache.cache_dir(paths)) if datacache.cache_enabled() else ''
    return req


class Gather:
    """One C++ gather started in the background (subprocess); wait() within the budget, never raises."""

    def __init__(self, req: dict, out: Path, binary: Path | None = None, timeout: float | None = None, env=None):
        binary = binary or BINARY
        env = os.environ if env is None else env
        self.out, self.t0 = Path(out), time.time()
        self.timeout = timeout or float(env.get('OSA_SIP_INPUTS_TIMEOUT', TIMEOUT))
        self.error, self.summary, self.sec, self.proc = '', {}, None, None
        try:
            if self.out.exists():
                shutil.rmtree(self.out)
            self.out.mkdir(parents=True)
            rq = self.out.parent / f".{self.out.name}.request.json"
            rq.write_text(json.dumps(req, default=_jsonable))
            self._req = rq
            self.proc = subprocess.Popen([str(binary), '--request', str(rq), '--out', str(self.out)],
                                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                         start_new_session=True)       # its own group: stopped whole on the budget
        except Exception as error:      # noqa: BLE001 - the run goes on with the Python folder
            self.error = f"not started: {type(error).__name__}: {error}"

    def wait(self) -> bool:
        if self.proc is None:
            return False
        if self.sec is not None:
            return not self.error
        try:
            left = max(0.1, self.timeout - (time.time() - self.t0))
            out, err = self.proc.communicate(timeout=left)
            if self.proc.returncode != 0:
                self.error = f"exit {self.proc.returncode}: {(err or '').strip()[:300]}"
            else:
                self.summary = json.loads(out.strip().splitlines()[-1]) if out.strip() else {}
        except subprocess.TimeoutExpired:
            try:
                os.killpg(self.proc.pid, 9)
            except OSError:
                self.proc.kill()
            try:
                self.proc.communicate(timeout=2)
            except Exception:           # noqa: BLE001 - never waits longer
                pass
            self.error = f"past the {self.timeout:g} s budget: stopped"
        except Exception as error:      # noqa: BLE001
            self.error = f"{type(error).__name__}: {error}"
        self.sec = round(time.time() - self.t0, 3)
        try:
            self._req.unlink()
        except Exception:               # noqa: BLE001
            pass
        return not self.error


# ---- the diff ----

def _first_line_diff(a: bytes, b: bytes) -> dict:
    la, lb = a.decode('utf-8', 'replace').split('\n'), b.decode('utf-8', 'replace').split('\n')
    i = next((k for k, (x, y) in enumerate(zip(la, lb)) if x != y), min(len(la), len(lb)))
    out = {'line': i + 1, 'lines': [len(la), len(lb)]}
    if i < len(la) and i < len(lb):
        x, y = la[i], lb[i]
        j = next((k for k, (p, q) in enumerate(zip(x, y)) if p != q), min(len(x), len(y)))
        out.update(col=j, python=x[max(0, j - 50):j + 50], cpp=y[max(0, j - 50):j + 50])
        if i > 0 and la[0].count(',') >= 1 and not la[0].startswith('{'):      # a CSV: the column's name
            import csv
            import io
            try:
                head = next(csv.reader(io.StringIO(la[0])))
                ra, rb = next(csv.reader(io.StringIO(x))), next(csv.reader(io.StringIO(y)))
                k = next((n for n, (p, q) in enumerate(zip(ra, rb)) if p != q), None)
                if k is not None and k < len(head):
                    out['field'] = head[k]
            except Exception:           # noqa: BLE001
                pass
    return out


def _json_path_diff(a, b, path='') -> tuple[str, object, object] | None:
    if isinstance(a, dict) and isinstance(b, dict):
        if list(a) != list(b):
            for k in list(a) + [k for k in b if k not in a]:
                if k not in a or k not in b:
                    return (f"{path}/{k}", a.get(k, '<missing>'), b.get(k, '<missing>'))
            return (f"{path} (key order)", list(a)[:20], list(b)[:20])
        for k in a:
            d = _json_path_diff(a[k], b[k], f"{path}/{k}")
            if d:
                return d
        return None
    if isinstance(a, list) and isinstance(b, list):
        for i, (x, y) in enumerate(zip(a, b)):
            d = _json_path_diff(x, y, f"{path}[{i}]")
            if d:
                return d
        if len(a) != len(b):
            return (f"{path} (length)", len(a), len(b))
        return None
    if type(a) is not type(b) or a != b:
        if isinstance(a, float) and isinstance(b, float) and a != a and b != b:
            return None
        return (path or '/', a, b)
    return None


def _short(v, n=120):
    s = json.dumps(v, default=str) if not isinstance(v, str) else v
    return s if len(s) <= n else s[:n] + '...'


def diff_inputs(a: dict, b: dict) -> dict:
    """inputs.json: the symbols on each side and, per field, how many symbols differ (first example)."""
    out = {'symbols': [len(a), len(b)]}
    only_py, only_cpp = [s for s in a if s not in b], [s for s in b if s not in a]
    if only_py:
        out['only_python'] = only_py[:20]
    if only_cpp:
        out['only_cpp'] = only_cpp[:20]
    if [s for s in a if s in b] != [s for s in b if s in a]:
        out['order'] = True
    fields, first = {}, None
    for s in a:
        if s not in b:
            continue
        x, y = a[s], b[s]
        for k in list(x) + [k for k in y if k not in x]:
            vx, vy = x.get(k, '<missing>'), y.get(k, '<missing>')
            same = vx == vy or (isinstance(vx, float) and isinstance(vy, float) and vx != vx and vy != vy)
            if not same or type(vx) is not type(vy):
                fields[k] = fields.get(k, 0) + 1
                if first is None:
                    first = {'symbol': s, 'field': k, 'python': _short(vx), 'cpp': _short(vy)}
        if not fields and list(x) != list(y):
            fields['(key order)'] = fields.get('(key order)', 0) + 1
    if fields:
        out['fields'] = fields
        out['first'] = first
    return out


def diff_file(name: str, a: Path, b: Path) -> dict:
    if not a.exists() or not b.exists():
        return {'match': False, 'python': a.exists(), 'cpp': b.exists()}
    x, y = a.read_bytes(), b.read_bytes()
    if x == y:
        return {'match': True}
    res = {'match': False, 'bytes': [len(x), len(y)]}
    try:
        if name == 'inputs.json':
            res.update(diff_inputs(json.loads(x), json.loads(y)))
        elif name.endswith('.json'):
            d = _json_path_diff(json.loads(x), json.loads(y))
            if d:
                res.update(path=d[0], python=_short(d[1]), cpp=_short(d[2]))
            else:
                res['format_only'] = True           # equal values, other bytes
        if 'path' not in res and 'symbols' not in res:
            res.update(_first_line_diff(x, y))
    except Exception as error:          # noqa: BLE001 - a report only
        res['diff_error'] = f"{type(error).__name__}: {error}"
    return res


def stable_selection(py: Path) -> list:
    """pipeline.select_symbols on the Python folder's screens with a stable gainers sort (the C++ select's order;
    pandas' default quicksort orders equal changes either way)."""
    import types
    from .cpp_fetch import _read_frame
    from .pipeline import select_symbols
    py = Path(py)
    meta = json.loads((py / 'meta.json').read_text())
    uni = _read_frame(py / 'universe.csv', py / 'universe_dtypes.json')
    gainers = _read_frame(py / 'gainers.csv', py / 'gainers_dtypes.json')
    hot = json.loads((py / 'news_hot.json').read_text())
    picks = json.loads((py / 'picks.json').read_text()) if (py / 'picks.json').exists() else []
    screened = {r['Ticker']: r for r in uni.to_dict(orient='records')} if not uni.empty else {}
    st = types.SimpleNamespace(**meta.get('settings') or {})
    return select_symbols(list(meta.get('tickers') or []), uni, gainers, hot, screened, st, meta.get('phase', ''),
                          sort_kind='stable', picks=picks)


def diff_folders(py: Path, cpp: Path) -> dict:
    out = {name: diff_file(name, Path(py) / name, Path(cpp) / name) for name in FILES}
    f = out.get('inputs.json') or {}
    if not f.get('match') and (f.get('only_python') or f.get('only_cpp') or f.get('order')):
        try:                            # a gainers tie Python's quicksort broke the other way: 'tie_order'
            keys = list(json.loads((Path(cpp) / 'inputs.json').read_text()))
            have = set(keys)
            f['tie_order'] = [s for s in stable_selection(py) if s in have] == keys
        except Exception as error:      # noqa: BLE001
            f['tie_order_error'] = f"{type(error).__name__}: {error}"
    return out


# ---- the record ----

def report_text(rec: dict) -> str:
    lines = [f"C++ inputs gather {rec.get('mode')} - run {rec.get('stamp')} ({rec.get('time')})",
             f"  Python gather {rec.get('python_sec')} s, C++ gather {rec.get('cpp_sec')} s"
             + (f" (inside: {rec['cpp_inside_sec']} s)" if rec.get('cpp_inside_sec') is not None else ''),
             f"  published from: {rec.get('published_from', 'python')}"]
    if rec.get('error'):
        lines.append(f"  C++ gather FAILED: {rec['error']}")
    files = rec.get('files') or {}
    if files:
        lines.append(f"  files: {rec.get('matched')} of {rec.get('compared')} equal")
        for name, f in files.items():
            if f.get('match'):
                lines.append(f"    = {name}")
                continue
            detail = {k: v for k, v in f.items() if k != 'match'}
            lines.append(f"    X {name}: {json.dumps(detail, default=str)[:600]}")
    s = rec.get('summary') or {}
    if s:
        keep = {k: s[k] for k in ('symbols', 'entries', 'hot', 'profile', 'profile_table', 'corrections',
                                  'corrections_file', 'news_symbols', 'news_ties', 'fed_profile', 'feeds') if k in s}
        keep['no_profile'] = len(s.get('no_profile') or [])
        lines.append(f"  C++ side: {json.dumps(keep, default=str)}")
    return '\n'.join(lines) + '\n'


def record(rec: dict, root: Path) -> None:
    """One line in inputs_parity.jsonl, the latest report as text. Never raises."""
    try:
        root = Path(root)
        root.mkdir(parents=True, exist_ok=True)
        with open(root / 'inputs_parity.jsonl', 'a') as h:
            h.write(json.dumps(rec, default=str) + '\n')
        tmp = root / '.inputs_parity_latest.txt.tmp'
        tmp.write_text(report_text(rec))
        os.replace(tmp, root / 'inputs_parity_latest.txt')
    except Exception as error:          # noqa: BLE001
        log.warning("inputs parity record not written: %s", error)


def prune(shadow_root: Path, keep: int = KEEP_SHADOW) -> None:
    try:
        dirs = sorted(d for d in Path(shadow_root).iterdir() if d.is_dir() and not d.name.startswith('.'))
        for d in dirs[:-keep]:
            shutil.rmtree(d, ignore_errors=True)
    except OSError:
        pass


# ---- the runner's hooks (runner.publish_cpp_early) ----

def begin(paths, snap: dict, py_folder: Path, settings, python_sec: float | None = None, env=None):
    """After the Python gather: the C++ gather started (shadow / cpp) or None (python, or nothing to start).
    Never raises."""
    try:
        root = Path(paths.root) / 'var' / 'osa_sip_run_cpp'
        m, why = mode(root, env=env)
        if m == 'python':
            return None
        if not available():
            log.warning("inputs gather %s (%s): osa_prod's osa_sip_inputs is not built; Python only", m, why)
            return None
        stamp = snap['now'].strftime('%Y%m%d_%H%M%S')
        # cpp mode: the feeds may write their caches (as the Python run would); a shadow only reads them
        g = Gather(request(snap, py_folder, paths, settings, env=env, cache_write=(m == 'cpp')),
                   root / 'inputs_shadow' / stamp, env=env)
        g.mode, g.why, g.stamp, g.root, g.py_folder, g.python_sec = m, why, stamp, root, Path(py_folder), python_sec
        g.env = env
        return g
    except Exception as error:          # noqa: BLE001 - the run goes on with the Python folder
        log.warning("inputs gather not started: %s", error)
        return None


def diff_off(root: Path, env=None, why: bool = False):
    """The diff of a cpp gather with the Python export is off (shadow_checks 'inputs': the file
    <var>/osa_sip_run_cpp/inputs_diff.off or OSA_SIP_INPUTS_DIFF=off). The Python export still runs: the C++ gather
    reads its universe, gainers and bars files. root: <data>/var/osa_sip_run_cpp. why=True: the reason text."""
    from . import shadow_checks
    state, reason = shadow_checks.check('inputs', Path(root).parent.parent, env)
    return reason if why else state == 'off'


def folder_for_publish(g, py_folder: Path) -> Path:
    """The folder osa_sip_run publishes from: the C++ one in cpp mode when it was written, else Python's."""
    if g is None or g.mode != 'cpp':
        return py_folder
    if g.wait():
        g.published_from = 'cpp'
        return g.out
    g.published_from = 'python'
    log.warning("inputs gather cpp: %s; published from the Python folder", g.error)
    return py_folder


def complete_if_lean(py_folder: Path, publish_from: Path, snap: dict, paths) -> str | None:
    """Before osa_sip_run publishes: a lean Python folder it would publish from (the C++ gather failed, timed out or
    never started) gets its inputs.json / corrections.json first (run_inputs.complete_export). Returns what was done
    ('completed', 'completed in N s') or None (nothing to do). Raises when the folder cannot be completed: the caller
    then publishes the Python outputs (its fallback), never a folder without the scored inputs."""
    from . import run_inputs
    if Path(publish_from) != Path(py_folder) or not run_inputs.is_lean(py_folder):
        return None
    t = time.time()
    from .runner import _held_now
    with _held_now(snap['now']):
        run_inputs.complete_export(snap, py_folder, all_stocks=paths.all_stocks, data_dir=paths.root)
    log.warning("inputs gather cpp failed: the lean Python folder completed (%.2f s) and published", time.time() - t)
    return f"completed in {time.time() - t:.2f} s"


def finish(g) -> dict | None:
    """After the publish: wait (within the budget), diff with Python's folder, record. Never raises."""
    if g is None:
        return None
    try:
        g.wait()
        rec = {'stamp': g.stamp, 'time': datetime.datetime.now().isoformat(timespec='seconds'), 'mode': g.mode,
               'switch': g.why, 'python_sec': g.python_sec, 'cpp_sec': g.sec,
               'published_from': getattr(g, 'published_from', 'python')}
        if g.summary:
            rec['cpp_inside_sec'] = g.summary.get('seconds')
            rec['summary'] = g.summary
        if g.error:
            rec['error'] = g.error
        elif g.mode == 'cpp' and diff_off(g.root, getattr(g, 'env', None)):
            # the diff off (shadow_checks 'inputs'): the C++ folder published, no compare, no inputs_parity line
            rec['diff'] = 'off'
            prune(g.root / 'inputs_shadow')
            log.info("inputs gather cpp: C++ %s s, Python export %s s%s; diff off (%s)", g.sec, g.python_sec,
                     ' (lean)' if getattr(g, 'lean', False) else '', diff_off(g.root, getattr(g, 'env', None), why=True))
            return rec
        else:
            files = diff_folders(g.py_folder, g.out)
            rec['files'] = files
            rec['matched'], rec['compared'] = sum(1 for f in files.values() if f['match']), len(files)
            bad = [n for n, f in files.items() if not f['match'] and n != 'bars.jsonl']
            if bad:                     # Python's differing files kept beside the C++ ones for a look
                (g.out / 'python').mkdir(exist_ok=True)
                for n in bad:
                    if (g.py_folder / n).exists():
                        shutil.copy2(g.py_folder / n, g.out / 'python' / n)
        record(rec, g.root)
        prune(g.root / 'inputs_shadow')
        lvl = logging.INFO if rec.get('matched') == rec.get('compared') and not g.error else logging.WARNING
        log.log(lvl, "inputs gather %s: C++ %s s, Python %s s; %s", g.mode, g.sec, g.python_sec,
                g.error or f"{rec['matched']} of {rec['compared']} files equal")
        return rec
    except Exception as error:          # noqa: BLE001
        log.warning("inputs gather parity failed: %s", error)
        return None


# ---- replay on recorded snapshots ----

def widened_table(table: Path | None, extra: Path, out: Path) -> Path:
    """The run's profile table plus the rows of `extra` (a wider export) for the tickers it lacks: what the widened
    profile export (every listing, no volume floor) would have given that run, its other rows unchanged."""
    import pandas as pd
    read = lambda f: pd.read_csv(f, keep_default_na=False, na_values=[''], dtype=str)   # noqa: E731
    base = read(table) if table is not None else pd.DataFrame(columns=['Ticker'])
    more = read(extra)
    have = set(base['Ticker'].astype(str).str.strip().str.upper())
    add = more[~more['Ticker'].astype(str).str.strip().str.upper().isin(have)]
    pd.concat([base, add], ignore_index=True).to_csv(out, index=False)
    return out


def replay_one(folder: Path, paths, work: Path, publish: bool = False, binary: Path | None = None, news: str = 'db',
               profile_extra: Path | None = None) -> dict:
    """One recorded snapshot: Python export vs C++ gather (both from files only), optionally the published outputs."""
    from . import run_inputs, run_parity, snapshot
    from .run_shadow import held_now
    snap = snapshot.load(folder)
    stamp = snap['now'].strftime('%Y%m%d_%H%M%S')
    work.mkdir(parents=True, exist_ok=True)
    t = time.time()
    with held_now(snap['now']):
        py = run_inputs.export_snapshot(snap, work / 'python', all_stocks=paths.all_stocks, data_dir=paths.root)
    py_sec = round(time.time() - t, 3)
    req = request(snap, py, paths, replay=True, work=work, news=news)
    if profile_extra is not None:               # the widened profile export for this run
        req['profile_table'] = str(widened_table(Path(req['profile_table']) if req.get('profile_table') else None,
                                                 Path(profile_extra), work / 'profile_widened.csv'))
        req['profile'] = 'finviz'
    g = Gather(req, work / 'cpp', binary=binary, timeout=120)
    g.wait()
    rec = {'stamp': stamp, 'phase': snap.get('phase'), 'news': news, 'python_sec': py_sec, 'cpp_sec': g.sec,
           'cpp_inside_sec': (g.summary or {}).get('seconds'), 'summary': g.summary}
    if g.error:
        rec['error'] = g.error
        return rec
    files = diff_folders(py, g.out)
    rec['files'] = files
    rec['matched'], rec['compared'] = sum(1 for f in files.values() if f['match']), len(files)
    rec['checks'] = sanity(g.out, snap)
    if publish:
        outs = {}
        for side, inp in (('python', py), ('cpp', g.out)):
            r = run_parity.run_cpp(inp, work / f"out_{side}", stage='html')
            outs[side] = r.returncode
            if r.returncode != 0:
                rec.setdefault('publish_error', {})[side] = (r.stderr or '').strip()[:300]
        rec['publish'] = {'exit': outs}
        if all(v == 0 for v in outs.values()):
            a, b = work / 'out_python' / 'data', work / 'out_cpp' / 'data'
            names = sorted(str(p.relative_to(a)) for p in a.rglob('*') if p.is_file())
            same = [n for n in names if (b / n).exists() and (a / n).read_bytes() == (b / n).read_bytes()]
            rec['publish'].update(files=len(names), equal=len(same),
                                  differ=[n for n in names if n not in same][:20])
    return rec


def sanity(folder: Path, snap: dict | None = None) -> dict:
    """The C++ folder on its own: every file there and readable, counts and required fields, values in range."""
    folder = Path(folder)
    out, bad = {}, []
    for n in FILES:
        if not (folder / n).exists():
            bad.append(f"{n} missing")
    try:
        meta = json.loads((folder / 'meta.json').read_text())
        for k in ('stamp', 'now', 'now_ns', 'now_wall_ns', 'phase', 'tickers', 'settings'):
            if k not in meta:
                bad.append(f"meta.json: no {k}")
        if meta.get('phase') not in ('pre', 'regular', 'post'):
            bad.append(f"meta.json: phase {meta.get('phase')}")
        if 'finviz_auth' in (meta.get('settings') or {}):
            bad.append('meta.json: a secret in the settings')
        inputs = json.loads((folder / 'inputs.json').read_text())
        out['entries'] = len(inputs)
        need = ('news_count', 'tagged_news_count', 'latest_news', 'news_tags', 'news_newest_ns', 'news_naive',
                'news_sources', 'news_rating', 'earnings_ts', 'tam_report')
        for s, e in inputs.items():
            miss = [k for k in need if k not in e]
            if miss:
                bad.append(f"inputs.json {s}: no {', '.join(miss)}")
                break
            for k in ('marketCap', 'floatShares'):
                if k in e and not (isinstance(e[k], (int, float)) and e[k] >= 0):
                    bad.append(f"inputs.json {s}: {k} {e[k]}")
            if 'shortPercentOfFloat' in e and not (0 <= e['shortPercentOfFloat'] < 5):
                bad.append(f"inputs.json {s}: shortPercentOfFloat {e['shortPercentOfFloat']}")
            if e['news_count'] < e['tagged_news_count'] or e['news_count'] < 0:
                bad.append(f"inputs.json {s}: news counts {e['news_count']} / {e['tagged_news_count']}")
            if e['news_newest_ns'] is not None and abs(e['news_newest_ns'] - meta['now_ns']) > 30 * 86400e9:
                bad.append(f"inputs.json {s}: newest news {e['news_newest_ns']} far from now")
        if snap is not None:
            want = [s for s in snap.get('symbols') or []]
            got = [s for s in want if s in inputs]
            out['symbols_with_entries'] = f"{len(got)} of {len(want)}"
        n = 0
        with open(folder / 'bars.jsonl') as h:
            for line in h:
                b = json.loads(line)
                n += 1
                if not (b['l'] is None or b['h'] is None or b['l'] <= b['h']):
                    bad.append(f"bars.jsonl line {n}: low over high")
                    break
        out['bar_lines'] = n
    except Exception as error:          # noqa: BLE001
        bad.append(f"{type(error).__name__}: {error}")
    out['ok'] = not bad
    if bad:
        out['problems'] = bad[:20]
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog='python3 -m osa_sip.inputs_cpp')
    sub = ap.add_subparsers(dest='cmd', required=True)
    r = sub.add_parser('replay', help='C++ gather vs Python export on recorded production snapshots (read-only)')
    r.add_argument('--last', type=int, default=5)
    r.add_argument('--stamp', action='append', default=[])
    r.add_argument('--data', default=None, help='the OSA data folder (default $OSA_DATA or ~/osa_data); read only')
    r.add_argument('--publish', action='store_true', help='also run osa_sip_run on both folders and compare outputs')
    r.add_argument('--keep', default=None, help='keep the folders here (default: a temporary folder, removed)')
    r.add_argument('--news', choices=('db', 'recorded'), default='db',
                   help="db: today's news database (items the run's time + 2 min had; the database keeps 400 a symbol, "
                        "so an older run's may have rolled out); recorded: the news items the run itself recorded")
    r.add_argument('--profile-extra', default=None,
                   help='a wider profile export: its rows for the tickers the run\'s table lacks are added (what the '
                        'widened export would have given; the published differences are those tickers\' new fields)')
    r.add_argument('--json', action='store_true')
    args = ap.parse_args(argv)
    from . import run_parity  # noqa: F401 - python/ on sys.path for the snapshots' pickled errors
    from . import snapshot
    from .config import Paths, default_data_dir
    paths = Paths(Path(args.data) if args.data else default_data_dir())
    folders = snapshot.ready(paths)
    if args.stamp:
        folders = [f for f in folders if f.name in args.stamp]
    else:
        folders = folders[-args.last:]
    if not available():
        print("osa_prod's osa_sip_inputs is not built", file=sys.stderr)
        return 2
    keep = Path(args.keep) if args.keep else None
    base = keep or Path(tempfile.mkdtemp(prefix='osa_inputs_replay_'))
    recs = []
    try:
        for f in folders:
            try:
                rec = replay_one(f, paths, base / f.name, args.publish, news=args.news,
                                 profile_extra=Path(args.profile_extra) if args.profile_extra else None)
            except Exception as error:      # noqa: BLE001
                rec = {'stamp': f.name, 'error': f"{type(error).__name__}: {error}"}
            recs.append(rec)
            if args.json:
                print(json.dumps(rec, default=str))
            else:
                print(report_text({**rec, 'mode': 'replay', 'time': ''}).rstrip())
                if rec.get('checks'):
                    print(f"  checks: {json.dumps(rec['checks'])}")
                if rec.get('publish'):
                    print(f"  published outputs: {json.dumps(rec['publish'])}")
    finally:
        if keep is None:
            shutil.rmtree(base, ignore_errors=True)
    ok = [r for r in recs if not r.get('error') and r.get('matched') == r.get('compared')]
    if not args.json:
        print(f"{len(ok)} of {len(recs)} snapshots: every input file equal")
    return 0 if recs and len(ok) == len(recs) else (2 if not recs else 1)


if __name__ == '__main__':
    sys.exit(main())
