# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The day trade bar pool in C++ (design rule 11/06: "port all remaining python code"; OSA_PORT_INVENTORY_1107.md priority 1).

Until this switch, every production run analyzed every selected stock in Python (analyze_ticker) and ran
daytrade.build before the C++ publish, only because daytrade.build's bar pool is what asks for the intraday bars
(settings.intraday_period / interval, with extended hours) that go into the run's snapshot. With the pool in C++:

  1. the run's partial snapshot (screens, daily bars, news, profile fields: everything but the intraday bars) is
     exported as a run inputs folder (run_inputs.export_snapshot, as the publish does);
  2. `osa_sip_run --stage pool` scores the stocks and runs the day trade build's pool part: pool.json, the tickers
     whose intraday bars the run reads, in daytrade.build's order;
  3. the run asks the provider for those bars (osa_fetch bars when fetch.<core> = cpp, Python fetchers as their
     fallback), records them, writes the snapshot and publishes with C++ at once;
  4. the Python analysis and daytrade.build then run as the shadow check: their bar_pool is compared with the C++
     pool (pool_parity.jsonl). On a difference the snapshot is written again with every bar Python read, and the
     run's outputs are published by Python from it (runner.publish_cpp_late: the automatic fallback).

The switch (read at each run): OSA_SIP_POOL=python|shadow|cpp, else the file <data>/var/osa_sip_run_cpp/pool.<core>,
else python (today's path, unchanged). shadow: today's path plus the C++ pool computed and compared (nothing changes
in what is published). Any error or a run past OSA_SIP_POOL_TIMEOUT (20 s) = the Python path for that run, logged.
Rollback: `echo python > $OSAvar/osa_sip_run_cpp/pool.public` (the next run).

The pool check off (shadow_checks.py, design rule 11/09 "all python shadows are off"): with pool = cpp and the file
$OSAvar/osa_sip_run_cpp/pool_check.off (or OSA_SIP_POOL_CHECK=off), a run whose C++ publish succeeded with the Python
shadow parked skips step 4 entirely (no analyze_ticker, no daytrade.build, no pool_parity.jsonl line); the run's rows
for the Finviz check are read from the C++ published sip_candidates.csv (published_results). A C++ pool error or
timeout, a failed C++ publish, or C++ rows that cannot be read = the Python path as before. Rollback: rm the file.
"""
from __future__ import annotations

import datetime
import json
import logging
import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

log = logging.getLogger(__name__)

MODES = ('python', 'shadow', 'cpp')
PARITY_FILE = 'pool_parity.jsonl'


def _var(paths) -> Path:
    return Path(paths.root) / 'var' / 'osa_sip_run_cpp'


def mode(paths, core: str | None = None, env=None) -> tuple[str, str]:
    """(mode, why)."""
    env = os.environ if env is None else env
    v = env.get('OSA_SIP_POOL', '').strip().lower()
    if v in MODES:
        return v, 'OSA_SIP_POOL'
    f = _var(paths) / f"pool.{core or env.get('OSA_CORE') or 'public'}"
    try:
        v = f.read_text().strip().lower()
        if v in MODES:
            return v, str(f)
        log.warning("%s: '%s' is not python, shadow or cpp; ignored", f, v)
    except OSError:
        pass
    return 'python', 'default'


def _binary() -> Path:
    from .run_parity import BINARY
    return BINARY


def read_inputs(provider, settings, symbols: list) -> dict:
    """What analyze_ticker reads of each symbol, read once through the run's recorder (so the snapshot holds it):
    the daily bars, then (with min_bars of them) the profile and the news. The Python analysis reads the same
    recorded answers again (the daily bars held by the recorder: hold), so nothing is fetched twice and both pools
    are built from the same bars. In the regular session today's daily bar moves from one read to the next: a
    second download 20-30 s later fed the Python check other bars than the C++ pool's (the 11/09 09:30-09:40 pool
    differences)."""
    t0 = time.time()
    n = short = 0
    hold = getattr(provider, 'hold', None)
    for symbol in symbols:
        try:
            df = provider.history(symbol, settings.history, '1d')
        except Exception:               # noqa: BLE001 - recorded as the error the analysis will see
            if hold is not None:
                hold(symbol, settings.history, '1d')
            continue
        if hold is not None:
            hold(symbol, settings.history, '1d')
        if df is None or len(df) < settings.min_bars:
            short += 1
            continue
        t = provider.ticker(symbol)
        for field in ('info', 'news'):
            try:
                getattr(t, field)
            except Exception:           # noqa: BLE001 - recorded
                pass
        n += 1
    return {'read': n, 'short': short, 'read_sec': round(time.time() - t0, 3)}


def compute(recorder, now: datetime.datetime, phase: str, settings, universe, gainers, symbols: list, tickers: list,
            paths, news_hot=(), picks=(), binary: Path | None = None, timeout: float | None = None,
            provider=None) -> dict:
    """The C++ bar pool from what the run has read so far. {'pool', 'requests', 'sec'} or {'error'}; never raises.
    provider: the run's (recording) provider; the analysis inputs are read through it first (read_inputs)."""
    from . import run_inputs, snapshot
    from .run_shadow import held_now
    t0 = time.time()
    reads = {}
    if provider is not None:
        try:
            reads = read_inputs(provider, settings, symbols)
        except Exception as error:      # noqa: BLE001
            return {'error': f"inputs not read: {type(error).__name__}: {error}", 'sec': round(time.time() - t0, 3)}
    binary = binary or _binary()
    timeout = timeout or float(os.environ.get('OSA_SIP_POOL_TIMEOUT', 20))
    work = Path(tempfile.mkdtemp(prefix='sip_pool_', dir=_scratch(paths)))
    try:
        snap = snapshot.build(recorder, now, phase, settings, universe, gainers, symbols, tickers)
        snap['news_hot'], snap['picks'] = list(news_hot or []), list(picks or [])
        real = getattr(paths, '_real', paths)
        with held_now(now):
            inputs = run_inputs.export_snapshot(snap, work / 'inputs', all_stocks=real.all_stocks, data_dir=real.root)
        r = subprocess.run([str(binary), '--inputs', str(inputs), '--out', str(work / 'out'), '--stage', 'pool'],
                           capture_output=True, text=True, timeout=max(1.0, timeout - (time.time() - t0)))
        if r.returncode != 0:
            return {'error': f"osa_sip_run --stage pool: exit {r.returncode}: {(r.stderr or '').strip()[:300]}",
                    'sec': round(time.time() - t0, 3)}
        doc = json.loads((work / 'out' / 'pool.json').read_text())
        return {'pool': list(doc.get('pool') or []), 'requests': list(doc.get('requests') or []),
                'period': doc.get('period'), 'interval': doc.get('interval'), 'sec': round(time.time() - t0, 3),
                **reads}
    except Exception as error:      # noqa: BLE001 - the Python path then
        return {'error': f"{type(error).__name__}: {error}", 'sec': round(time.time() - t0, 3)}
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _scratch(paths) -> str:
    d = _var(getattr(paths, '_real', paths)) / 'pool_work'
    try:
        d.mkdir(parents=True, exist_ok=True)
        return str(d)
    except OSError:
        return tempfile.gettempdir()


def fetch(pool: dict, provider, settings) -> dict:
    """The pool's intraday bars, as daytrade.build asks for them (datacache prefetch + one history call per ticker,
    recorded by the run's recorder; a failure is recorded too, as in the Python path)."""
    from . import datacache
    t0 = time.time()
    req = pool.get('requests') or []
    period, interval = settings.intraday_period, settings.intraday_interval
    got = failed = 0
    if req:
        try:
            datacache.prefetch(provider, req, period, interval, prepost=True)
        except Exception as error:      # noqa: BLE001 - each ticker asks on its own then
            log.warning("pool prefetch failed: %s", error)
        for t in req:
            try:
                bars = provider.history(t, period, interval, prepost=True)
                got += 0 if bars is None or getattr(bars, 'empty', True) else 1
            except Exception:           # noqa: BLE001 - recorded by the recorder, the list goes on (as resolve_bars)
                failed += 1
            hold = getattr(provider, 'hold', None)
            if hold is not None:        # daytrade.build then reads the bars the C++ publish used, not a later download
                hold(t, period, interval, prepost=True)
    return {'requested': len(req), 'with_bars': got, 'failed': failed, 'fetch_sec': round(time.time() - t0, 3)}


def compare(cpp: dict, python_pool) -> dict:
    py = list(python_pool or [])
    c = list(cpp.get('pool') or [])
    res = {'match': py == c, 'python': len(py), 'cpp': len(c)}
    if not res['match']:
        res['python_only'] = [t for t in py if t not in c][:20]
        res['cpp_only'] = [t for t in c if t not in py][:20]
        res['order_only'] = sorted(py) == sorted(c)
    return res


def check_mode(paths, env=None) -> tuple[str, str]:
    """('on' | 'off', why): the Python check of a C++ pool that published (shadow_checks 'pool')."""
    from . import shadow_checks
    return shadow_checks.check('pool', Path(getattr(paths, '_real', paths).root), env)


def published_results(paths, work=None):
    """(results, failed) of the run the C++ publish just wrote: the internal twin of its sip_candidates.csv (every
    column, as the Python shadow's own file; parity checks the two byte for byte) and osa_sip_run's failed.json in its
    work folder. None when the file cannot be read (the caller runs the Python check then)."""
    import pandas as pd
    from .storage import full_path
    real = getattr(paths, '_real', paths)
    try:
        df = pd.read_csv(full_path(real.reports / 'sip_candidates.csv'), keep_default_na=False, na_values=[''])
    except Exception as error:      # noqa: BLE001
        log.warning("C++ published rows not read: %s", error)
        return None
    if df.empty or 'Ticker' not in df.columns:
        return None
    failed = {}
    if work is not None:
        try:
            failed = dict(json.loads((Path(work) / 'out' / 'failed.json').read_text()))
        except (OSError, ValueError, TypeError):
            failed = {}
    return df, failed


def record(paths, rec: dict) -> None:
    try:
        f = _var(getattr(paths, '_real', paths)) / PARITY_FILE
        f.parent.mkdir(parents=True, exist_ok=True)
        with open(f, 'a') as fh:
            fh.write(json.dumps(rec, default=str) + '\n')
    except OSError as error:
        log.warning("pool parity not recorded: %s", error)
