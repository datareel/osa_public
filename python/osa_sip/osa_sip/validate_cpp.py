# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
osa_prod's day trade validation in C++ (osa_sip_validate, $OSA_PROD_REPO/cpp/bin; docs/automation/osa_sip_run_cpp.md)
driven from Python, as parity tooling. The Python validation (pipeline.run_validation + run_confidence: validate.py,
short_validate.py, report_validation.py, confidence.py) is osa_public's only runtime validation.

The parity hook (osa_sip_analyzer.py --validate): OSA_SIP_VALIDATE=cpp in the environment, else python (11/23/2026:
no validate.<core> switch file). With cpp, cli._run_tools runs the binary
with the resolved day, shares, clock and replay options; it writes every file the Python validation and confidence
refresh write. Exit 0 = validated, 10 = nothing validated (no list / no bars: the analyzer's exit 1), 130 = stopped
(cancel), anything else, a missing binary or a run past OSA_SIP_VALIDATE_TIMEOUT (3600 s) = the Python validation
runs in the same job (FALLBACK, logged). One line per use in <data>/var/osa_sip_run_cpp/validate_engine.jsonl.

The trader replay stays Python (the trader is Python by design): the binary runs it as a child process,
`python3 -m osa_sip.validate_cpp replay ...` (this module), which prints the ReplayResult the reports need as JSON.
The fill check (pipeline.check_fills, broker/fillcheck.py) is Python too: when the day has a paper or live ledger the
binary runs `python3 -m osa_sip.validate_cpp fills ...`, which writes the trader/fills CSVs and returns the rows.
Day bars the C++ Alpaca call could not answer come from `python3 -m osa_sip.validate_cpp bars ...` (the Python
provider: Alpaca, then Yahoo).

Recorded inputs (parity): the analyzer's --record DIR / --inputs DIR (and the binary's) write / read
  bars_day.jsonl     history_day(symbol, day, '5m') answers: {s, ts, o, h, l, c, v} lines, {s, error} or {s, empty}
  bars_replay.jsonl  the trader replay's and the fill check's history(symbol, period, '5m', prepost=True) answers,
                     the same lines
  meta.json

  python3 -m osa_sip.validate_cpp live --data $OSA_DATA --out SCRATCH --day YYYY-MM-DD [--trader-replay paper|off]
  python3 -m osa_sip.validate_cpp recorded CASE [CASE ...]

NOTICE: Output is a rules based estimate from past bars. It is not financial advice.
"""

from __future__ import annotations

import argparse
import datetime
import json
import logging
import math
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

log = logging.getLogger('osa_sip.validate_cpp')

REPO = Path(__file__).resolve().parents[3]
from . import prod_bin  # noqa: E402
CPP_BINARY = prod_bin.prod_bin('osa_sip_validate')
ENGINES = ('python', 'cpp')
DAY_BARS_BUDGET = 60.0     # seconds a symbol for the day bars backup (PROD osa_sip_validate python_bars)
EXIT_NOTHING = 10
EXIT_CANCELLED = 130
ET = 'America/New_York'


# ------------------------------------------------------------------------------------------------- the switch
def engine(data_root, env=None) -> tuple[str, str]:
    """(engine, why): OSA_SIP_VALIDATE (a parity / dev hook: osa_prod's binary), else python (11/23/2026: no switch file)."""
    env = os.environ if env is None else env
    v = env.get('OSA_SIP_VALIDATE', '').strip().lower()
    if v in ENGINES:
        return v, 'OSA_SIP_VALIDATE'
    return 'python', 'default'


def cpp_args(paths, day: datetime.date, shares: int, now: datetime.datetime, trader_mode: str | None,
             active_from: datetime.time | None, lookback: int, request_delay: float, record=None, inputs=None) -> list:
    out = ['--data', str(paths.root), '--day', day.isoformat(), '--shares', str(shares),
           '--now', now.isoformat(timespec='microseconds'), '--trader-replay', trader_mode or 'off',
           '--confidence-lookback', str(lookback), '--request-delay', repr(float(request_delay)),
           '--python', sys.executable]
    if active_from:
        out += ['--replay-from', active_from.strftime('%H:%M')]
    if record:
        out += ['--record', str(record)]
    if inputs:
        out += ['--inputs', str(inputs)]
    return out


def run_cpp(args: list, binary=None, timeout: float | None = None) -> tuple[int | None, str]:
    """The binary's exit code when it is one the analyzer accepts (0, 10, 130), else (None, why): the fallback."""
    binary = Path(binary or CPP_BINARY)
    timeout = timeout or float(os.environ.get('OSA_SIP_VALIDATE_TIMEOUT') or 3600)
    if not (binary.exists() and os.access(binary, os.X_OK)):
        return None, f'no binary {binary}'
    sys.stdout.flush()
    sys.stderr.flush()
    for h in logging.getLogger().handlers:
        h.flush()
    try:
        r = subprocess.run([str(binary)] + [str(a) for a in args], timeout=timeout)
    except subprocess.TimeoutExpired:
        return None, f'timeout after {timeout:.0f} s'
    except OSError as error:
        return None, f'{type(error).__name__}: {error}'
    if r.returncode in (0, EXIT_NOTHING, EXIT_CANCELLED):
        return r.returncode, ''
    return None, f'exit {r.returncode}'


def engine_line(data_root, line: dict) -> None:
    try:
        d = Path(data_root) / 'var' / 'osa_sip_run_cpp'
        d.mkdir(parents=True, exist_ok=True)
        with open(d / 'validate_engine.jsonl', 'a') as fh:
            fh.write(json.dumps(line) + '\n')
    except OSError:
        pass


def dispatch(paths, day, shares, now, trader_mode, active_from, lookback, request_delay, record=None, inputs=None):
    """cli._run_tools' hook: the analyzer exit code when the C++ validation ran (0 / 1 / 130), else None (Python)."""
    name, why = engine(paths.root)
    if name != 'cpp':
        return None
    t0 = time.time()
    rc, error = run_cpp(cpp_args(paths, day, shares, now, trader_mode, active_from, lookback, request_delay,
                                 record, inputs))
    from . import cancel
    engine_line(paths.root, dict(at=datetime.datetime.now().isoformat(timespec='seconds'), day=day.isoformat(),
                                 engine='cpp', why=why, ok=rc is not None, rc=rc, error=error,
                                 seconds=round(time.time() - t0, 1), published='cpp' if rc is not None else 'python'))
    if rc is None:
        if cancel.requested():
            return EXIT_CANCELLED
        log.warning("validation %s: the C++ validation failed (%s): the Python validation (FALLBACK)", day, error)
        return None
    return {0: 0, EXIT_NOTHING: 1, EXIT_CANCELLED: EXIT_CANCELLED}[rc]


# ------------------------------------------------------------------------------- recorded inputs (providers)
def frame_lines(symbol: str, df) -> list[dict]:
    import pandas as pd
    if df is None or getattr(df, 'empty', True):
        return [{'s': symbol, 'empty': True}]
    idx = df.index
    if not isinstance(idx, pd.DatetimeIndex):
        idx = pd.DatetimeIndex(idx)
    idx = idx.tz_localize(ET) if idx.tz is None else idx.tz_convert(ET)
    out = []
    for t, o, h, low, c, v in zip(idx, df['Open'], df['High'], df['Low'], df['Close'], df['Volume']):
        # a bar with a null / NaN price is skipped, a null volume is 0 (PROD osa_sip_validate recheck 11/20)
        try:
            prices = [float(o), float(h), float(low), float(c)]
        except (TypeError, ValueError):
            continue
        if any(x != x or x in (math.inf, -math.inf) for x in prices):
            continue
        try:
            vol = 0 if v is None or v != v else int(v)
        except (TypeError, ValueError):
            vol = 0
        out.append({'s': symbol, 'ts': int(t.timestamp()), 'o': prices[0], 'h': prices[1], 'l': prices[2],
                    'c': prices[3], 'v': vol})
    if not out:
        return [{'s': symbol, 'empty': True}]
    return out


def _frame(lines: list):
    import pandas as pd
    from .cpp_fetch import frame_from_lines
    bars = [x for x in lines if 'ts' in x]
    return frame_from_lines(bars, '5m') if bars else pd.DataFrame()


class Recorder:
    """The provider, with every history_day / history answer written to the recording folder."""

    def __init__(self, provider, folder: Path):
        self._p, self._dir = provider, Path(folder)
        self._dir.mkdir(parents=True, exist_ok=True)
        self._seen: set = set()
        # one answer a symbol in the folder, also across processes (the C++'s replay and fills children both
        # record history answers): a symbol already in a file is not appended again
        for name in ('bars_day.jsonl', 'bars_replay.jsonl'):
            p = self._dir / name
            if p.exists():
                for x in p.read_text().splitlines():
                    if x.strip():
                        self._seen.add((name, json.loads(x)['s']))

    def __getattr__(self, name):
        return getattr(self._p, name)

    def _write(self, name: str, lines: list) -> None:
        key = (name, lines[0]['s'])
        if key in self._seen:                       # one answer a symbol (the replay reads the first)
            return
        self._seen.add(key)
        with open(self._dir / name, 'a') as fh:
            for x in lines:
                fh.write(json.dumps(x) + '\n')

    def history_day(self, symbol, day, interval='5m'):
        try:
            df = self._p.history_day(symbol, day, interval)
        except Exception as error:      # noqa: BLE001 - recorded, then raised as before
            self._write('bars_day.jsonl', [{'s': symbol, 'error': f"{type(error).__name__}: {error}"[:300]}])
            raise
        self._write('bars_day.jsonl', frame_lines(symbol, df))
        return df

    def history(self, symbol, period, interval, prepost=False):
        try:
            df = self._p.history(symbol, period, interval, prepost=prepost)
        except Exception as error:      # noqa: BLE001
            self._write('bars_replay.jsonl', [{'s': symbol, 'error': f"{type(error).__name__}: {error}"[:300]}])
            raise
        self._write('bars_replay.jsonl', frame_lines(symbol, df))
        return df


class Replayer:
    """A provider that answers from a recording folder (an error line raises, a symbol never asked is empty)."""

    def __init__(self, folder: Path):
        self._dir = Path(folder)
        self._day = self._load('bars_day.jsonl')
        self._replay = self._load('bars_replay.jsonl')

    def _load(self, name: str) -> dict:
        out: dict = {}
        p = self._dir / name
        if p.exists():
            for x in p.read_text().splitlines():
                if x.strip():
                    r = json.loads(x)
                    out.setdefault(r['s'], []).append(r)
        return out

    def _answer(self, table: dict, symbol: str):
        from .marketdata import DataError
        lines = table.get(symbol, [])
        err = next((x['error'] for x in lines if 'error' in x), None)
        if err is not None and not any('ts' in x for x in lines):
            raise DataError(err)
        return _frame(lines)

    def history_day(self, symbol, day, interval='5m'):
        return self._answer(self._day, symbol)

    def history(self, symbol, period, interval, prepost=False):
        return self._answer(self._replay, symbol)


def provider_for(request_delay: float, record=None, inputs=None):
    """The analyzer's validation provider, recorded or replayed."""
    if inputs:
        return Replayer(Path(inputs))
    from .config import Settings
    from .marketdata import make_provider
    p = make_provider(retries=Settings().retries, wait=Settings().retry_wait, request_delay=request_delay)
    return Recorder(p, Path(record)) if record else p


# ------------------------------------------------------------------------------------------ the children
def _jsonable(o):
    if hasattr(o, 'item'):
        return o.item()
    if isinstance(o, (set, frozenset)):
        return sorted(o)
    if isinstance(o, (datetime.date, datetime.datetime, datetime.time, Path)):
        return str(o)
    return str(o)


def replay_child(a) -> int:
    """The trader replay of a day (validate.replay_trader) as JSON in --out: what the C++ reports need."""
    from . import validate
    from .config import Paths
    now = datetime.datetime.fromisoformat(a.now) if a.now else datetime.datetime.now()
    active = datetime.datetime.strptime(a.replay_from, '%H:%M').time() if a.replay_from else None
    provider = provider_for(a.request_delay, a.record, a.inputs)
    doc: dict
    try:
        r = validate.replay_trader(Paths(Path(a.data)), provider, datetime.date.fromisoformat(a.day), a.mode, active, now,
                                   work_dir=getattr(a, 'work_dir', '') or None,
                                   settings_file=getattr(a, 'settings_file', '') or None)
        doc = {'ok': True, 'lists': r.lists, 'trades': r.trades, 'total': r.total, 'refused': r.refused,
               'unfilled': sorted(r.unfilled), 'missing': list(r.missing), 'cycles': r.cycles}
    except Exception as error:      # noqa: BLE001 - the validation still stands without it (as in Python)
        log.exception("trader replay of %s failed: %s", a.day, error)
        doc = {'ok': False, 'error': f"{type(error).__name__}: {error}"[:500]}
    text = json.dumps(doc, default=_jsonable)
    if a.out:
        Path(a.out).write_text(text)
    else:
        print(text)
    return 0


def fills_child(a) -> int:
    """The day's fill check (pipeline.check_fills: paper and live, where their ledgers have the day) as JSON in --out,
    {'ok': True, 'fills': [[mode, rows], ...]} in the order Python renders them. Writes the trader/fills CSVs as the
    Python validation does."""
    from .config import Paths
    from .pipeline import check_fills
    now = datetime.datetime.fromisoformat(a.now) if a.now else datetime.datetime.now()
    provider = provider_for(a.request_delay, a.record, a.inputs)
    try:
        out = check_fills(Paths(Path(a.data)), provider, datetime.date.fromisoformat(a.day), now)
        doc = {'ok': True, 'fills': [[mode, rows] for mode, rows in out.items()]}
    except Exception as error:      # noqa: BLE001 - the validation still stands without it (as in Python)
        log.exception("fill check of %s failed: %s", a.day, error)
        doc = {'ok': False, 'error': f"{type(error).__name__}: {error}"[:500]}
    text = json.dumps(doc, default=_jsonable)
    if a.out:
        Path(a.out).write_text(text)
    else:
        print(text)
    return 0


def bars_child(a) -> int:
    """history_day(symbol, day, '5m') of each symbol through the Python provider, as lines in --out."""
    provider = provider_for(a.request_delay, a.record, a.inputs)
    day = datetime.date.fromisoformat(a.day)
    from . import marketdata  # noqa: F401 - python/ on sys.path
    from get_market_data import market_reader as MR
    lines = []
    for s in [x for x in a.symbols.split(',') if x]:
        if not MR.is_ticker(s):         # never passed on to a child (PROD: refused before the shell)
            lines.append({'s': s, 'error': 'ValueError: not a ticker'})
            continue
        try:
            # one budget a symbol for every source (Alpaca, the market reader, yfinance), as PROD's day bars backup
            df = MR.bounded(lambda s=s: provider.history_day(s, day, '5m'), DAY_BARS_BUDGET, 'day bars')
            lines += frame_lines(s, df)
        except MR.ChildError as error:  # '<Type>: <message>' (TimeoutError past the budget)
            lines.append({'s': s, 'error': str(error)[:300]})
        except Exception as error:      # noqa: BLE001 - the pick counts as missing
            lines.append({'s': s, 'error': f"{type(error).__name__}: {error}"[:300]})
    text = ''.join(json.dumps(x) + '\n' for x in lines)
    if a.out:
        Path(a.out).write_text(text)
    else:
        sys.stdout.write(text)
    return 0


# ------------------------------------------------------------------------------------------ parity tools
def outputs(root: Path) -> dict:
    """Every file the validation writes (the folders it owns), path -> bytes."""
    out = {}
    root = Path(root)
    for p in sorted((root / 'screeners/sip/trader').glob('sip_trader_fills_*.csv')):   # the fill check's
        out[str(p.relative_to(root))] = p.read_bytes()
    for top in ('screeners/sip/validation', 'screeners/sip/css', 'var/internal/screeners/sip/validation',
                'proc/internal/screeners/sip/validation', 'screeners/sip/trader/fills'):
        base = root / top
        if not base.is_dir():
            continue
        for p in sorted(base.rglob('*')):
            rel = str(p.relative_to(root))
            if p.is_file() and '/finviz_check/' not in rel and '/nextday/' not in rel and \
                    not rel.endswith('sip_session_scores.json') and 'sip_session_scores' not in rel:
                out[rel] = p.read_bytes()
    return out


def diff_outputs(a: dict, b: dict, ignore_stamps: bool = False) -> list[str]:
    import re
    norm = (lambda k: re.sub(r'_\d{8}_\d{6}\.csv$', '_<stamp>.csv', k)) if ignore_stamps else (lambda k: k)
    na, nb = {norm(k): v for k, v in a.items()}, {norm(k): v for k, v in b.items()}
    bad = []
    for k in sorted(set(na) | set(nb)):
        if k not in na or k not in nb:
            bad.append(f"{k}: only on {'C++' if k in nb else 'Python'}")
        elif na[k] != nb[k]:
            la, lb = na[k].decode(errors='replace').splitlines(), nb[k].decode(errors='replace').splitlines()
            i = next((i for i, (x, y) in enumerate(zip(la, lb)) if x != y), min(len(la), len(lb)))
            bad.append(f"{k}: line {i + 1} differs ({len(la)} / {len(lb)} lines)"
                       + (f"\n      py  {la[i][:240]}\n      cpp {lb[i][:240]}" if i < min(len(la), len(lb)) else ''))
    return bad


def copy_inputs(data: Path, base: Path, day: datetime.date) -> int:
    """What the validation and the trader replay read, from data to base (copy2: the list file times matter)."""
    data, n = Path(data), 0
    first, last = (day - datetime.timedelta(days=5)).strftime('%Y%m%d'), day.strftime('%Y%m%d')
    import re
    stamp = re.compile(r'_(\d{8})_\d{6}\.csv$')
    for folder in ('screeners/sip/reports/archive', 'screeners/sip/reports/archive/history'):
        src = data / folder
        if not src.is_dir():
            continue
        for p in src.iterdir():
            m = stamp.search(p.name)
            if p.is_file() and p.name.startswith('sip_daytrade_') and m and first <= m.group(1) <= last:
                (base / folder).mkdir(parents=True, exist_ok=True)
                shutil.copy2(p, base / folder / p.name)
                n += 1
    for rel in ('screeners/sip/reports/sip_daytrade_top10.csv',):
        if (data / rel).is_file():
            (base / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(data / rel, base / rel)
            n += 1
    val = data / 'screeners' / 'sip' / 'validation'
    (base / 'screeners/sip/validation/archive').mkdir(parents=True, exist_ok=True)
    for p in val.glob('*'):
        if p.is_file():
            shutil.copy2(p, base / 'screeners/sip/validation' / p.name)
            n += 1
    for p in (val / 'archive').glob('*') if (val / 'archive').is_dir() else []:
        if p.is_file():
            shutil.copy2(p, base / 'screeners/sip/validation/archive' / p.name)
            n += 1
    for twin in ('var/internal/screeners/sip/validation', 'proc/internal/screeners/sip/validation'):
        if (data / twin).is_dir():
            (base / twin).mkdir(parents=True, exist_ok=True)
            for p in (data / twin).glob('*'):
                if p.is_file():
                    shutil.copy2(p, base / twin / p.name)
                    n += 1
    # the trader's settings and the mode's ledgers (the replay reads them)
    if (data / 'trading').is_dir():
        shutil.copytree(data / 'trading', base / 'trading', symlinks=True, dirs_exist_ok=True,
                        ignore=shutil.ignore_patterns('*.lock', 'token*', '*.env', 'level2*', 'depth*'))
    for rel in ('etc', 'var/osa_sip_run_cpp', 'var/market_regime', 'var/osa_regression', 'news/hot'):
        if (data / rel).is_dir():
            shutil.copytree(data / rel, base / rel, symlinks=True, dirs_exist_ok=True,
                            ignore=shutil.ignore_patterns('*.lock', 'python', 'production', 'inputs_shadow', '*.jsonl'))
    return n


def _analyzer(base: Path, day: str, extra: list, env: dict) -> tuple[int, float, str]:
    t0 = time.time()
    env = dict(env, OSA_DATA=str(base), OSAdata=str(base))
    r = subprocess.run([sys.executable, str(Path(__file__).resolve().parents[1] / 'osa_sip_analyzer.py'),
                        '--data-dir', str(base), '--validate', day] + extra, env=env, capture_output=True, text=True)
    return r.returncode, time.time() - t0, (r.stderr or '')[-2000:]


def live(a) -> int:
    out, data = Path(a.out), Path(a.data).resolve()
    if out.resolve() == data or data in out.resolve().parents:
        print('error: --out must not be inside --data', file=sys.stderr)
        return 2
    if out.exists() and any(out.iterdir()):
        print(f'error: {out} is not empty', file=sys.stderr)
        return 2
    day = datetime.date.fromisoformat(a.day)
    base = out / 'base'
    n = copy_inputs(data, base, day)
    for name in ('py', 'cpp', 'cpp_replay'):
        shutil.copytree(base, out / name, symlinks=True)
    env = dict(os.environ, TZ=ET, OSA_UPLOAD='0', OSA_SIP_VALIDATE='python')
    now = a.now or datetime.datetime.now().replace(microsecond=0).isoformat()
    extra = ['--trader-replay', a.trader_replay, '--now-for-tests', now]
    rp, tp, ep = _analyzer(out / 'py', a.day, extra + ['--record', str(out / 'rec_py')], env)
    rc, tc, ec = _analyzer(out / 'cpp', a.day, extra + ['--record', str(out / 'rec_cpp')], dict(env, OSA_SIP_VALIDATE='cpp'))
    rr, tr, er = _analyzer(out / 'cpp_replay', a.day, extra + ['--inputs', str(out / 'rec_py')],
                           dict(env, OSA_SIP_VALIDATE='cpp'))
    po = outputs(out / 'py')
    bad_replay = diff_outputs(po, outputs(out / 'cpp_replay'))
    bad_live = diff_outputs(po, outputs(out / 'cpp'))
    print(f"validation parity {a.day} (trader replay {a.trader_replay}) in {out} ({n} input files copied)")
    for label, code, sec, err in (('Python live', rp, tp, ep), ('C++ live', rc, tc, ec), ('C++ on Python inputs', rr, tr, er)):
        print(f"  {label:22} exit {code}  {sec:6.1f} s")
        if code not in (0, 1):
            print(f"    {err}")
    engine_log = out / 'cpp' / 'var' / 'osa_sip_run_cpp' / 'validate_engine.jsonl'
    if engine_log.exists():
        print(f"  C++ engine: {engine_log.read_text().splitlines()[-1]}")
    ok_replay = not bad_replay and rp == rr
    print(f"  {'PASS' if ok_replay else 'FAIL'} C++ = Python on the same inputs: {len(po) - len(bad_replay)} of {len(po)} files")
    for x in bad_replay:
        print(f"      {x}")
    print(f"  {'PASS' if not bad_live else 'DIFF'} C++ live fetch = Python live fetch: {len(po) - len(bad_live)} of {len(po)} files")
    for x in bad_live:
        print(f"      {x}")
    return 0 if ok_replay else 1


def recorded(a) -> int:
    import tempfile
    env = dict(os.environ, TZ=ET, OSA_UPLOAD='0')
    bad = 0
    for d in a.dirs:
        case = Path(d)
        args = json.loads((case / 'args.json').read_text())
        with tempfile.TemporaryDirectory() as tmp:
            py, cp = Path(tmp) / 'py', Path(tmp) / 'cpp'
            shutil.copytree(case / 'base', py, symlinks=True)
            shutil.copytree(case / 'base', cp, symlinks=True)
            rp, _, ep = _analyzer(py, args[0], args[1:] + ['--inputs', str(case / 'rec')], dict(env, OSA_SIP_VALIDATE='python'))
            rc, tc, ec = _analyzer(cp, args[0], args[1:] + ['--inputs', str(case / 'rec')], dict(env, OSA_SIP_VALIDATE='cpp'))
            po = outputs(py)
            diff = diff_outputs(po, outputs(cp))
            lv = diff_outputs(outputs(case / 'live'), outputs(cp)) if (case / 'live').is_dir() else None
            eng = cp / 'var' / 'osa_sip_run_cpp' / 'validate_engine.jsonl'
            published = json.loads(eng.read_text().splitlines()[-1])['published'] if eng.exists() else '?'
            ok = rp == rc and not diff and not lv and published == 'cpp'
            bad += not ok
            print(f"{'PASS' if ok else 'FAIL'} {case.name}: {len(po) - len(diff)} of {len(po)} files byte-equal"
                  f"{'' if lv is None else f', live run {len(po) - len(lv)} of {len(po)}'} (exit {rp} / {rc}, "
                  f"published {published}, {tc:.1f} s)")
            for x in diff + (lv or []):
                print(f"    {x}")
            if rc not in (0, 1):
                print(f"    {ec}")
    return 1 if bad else 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description='the C++ validation: Python children and parity tools')
    sub = ap.add_subparsers(dest='cmd', required=True)
    for name in ('replay', 'bars', 'fills'):
        p = sub.add_parser(name)
        p.add_argument('--data', '--data-dir', dest='data', default='')    # --data-dir: osa_trader replay | fills
        p.add_argument('--day', required=True)
        p.add_argument('--out', default='')
        p.add_argument('--request-delay', type=float, default=2.0)
        p.add_argument('--record', default='')
        p.add_argument('--inputs', default='')
        if name == 'replay':
            p.add_argument('--mode', default='paper')
            p.add_argument('--replay-from', default='')
            p.add_argument('--now', default='')
            p.add_argument('--work-dir', default='')
            p.add_argument('--settings-file', default='')
        elif name == 'fills':
            p.add_argument('--now', default='')
        else:
            p.add_argument('--symbols', required=True)
    lv = sub.add_parser('live')
    lv.add_argument('--data', required=True)
    lv.add_argument('--out', required=True)
    lv.add_argument('--day', required=True)
    lv.add_argument('--trader-replay', default='paper', choices=('paper', 'live', 'off'))
    lv.add_argument('--now', default='')
    rc = sub.add_parser('recorded')
    rc.add_argument('dirs', nargs='+')
    a = ap.parse_args(argv)
    if a.cmd in ('replay', 'bars', 'fills'):
        logging.basicConfig(level=logging.WARNING, format='%(asctime)s %(levelname)s %(name)s: %(message)s',
                            stream=sys.stderr)
        sys.path.insert(0, str(REPO / 'python'))
        return {'replay': replay_child, 'bars': bars_child, 'fills': fills_child}[a.cmd](a)
    return live(a) if a.cmd == 'live' else recorded(a)


if __name__ == '__main__':
    sys.exit(main())
