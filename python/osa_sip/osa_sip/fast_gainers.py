# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The 5 minute gainer pickup (the winner funnel audit of 11/02-11/06: 26 of 95 clear winners were analyzed only after
their high, because the SIP runs every 15 / 30 minutes outside the open and close hours).

A light pass the SIP process manager starts every fast_gainers_every_min (5) minutes, 04:00-20:00, between the full
runs: the Alpaca SIP gainers scan only (alpaca_gainers.scan: ~12 snapshot requests + a few 1 minute bar pages,
no Finviz request, a few seconds). A NEW gainer is one of the scan's top `top` (the full run's gainer cut
daytrade_gainers, 40) by move, up at least `min_move` (0.10) with the scan's session $ volume floor, that the last full run did not
analyze (its input snapshot's symbols, reports/archive/inputs/<stamp>/manifest.json) and that has not woken a run
before in this session. When there is one, the pass writes <out>/wake.json and the manager starts a full run right
away (kind 'gainer-wake'): that run puts the new names through the normal gainers path (pipeline.select_symbols
analyzes the top daytrade_gainers, hold_gainer_slots gives the big movers the session list's gainer spots) and the
trader reads the lists as after any run.

Why a wake and not a partial run that analyzes only the new names: the full run's C++ part is ~16 s of a ~2.3 min
run and the lists are ranked over the whole analyzed pool, so a partial publish would need a second list builder in
C++ and in the Python shadow (and its parity check); the wake gives the same pickup time with no new list logic, and
runs only when a new gainer shows up.

    osa_sip_fast_gainers.py [--data-dir DIR] [--out DIR] [--top N] [--min-move F] [--log-level LEVEL]

Files in --out (default $OSA_SIP_MANAGER_DIR/fast_gainers): state.json (the last pass, the names that woke a run
per session) and wake.json (written only when a pass found new gainers; the manager reads its time).
"""
from __future__ import annotations

import datetime
import json
import logging
import os
import sys
import time
from pathlib import Path

log = logging.getLogger('osa_sip.fast_gainers')

DEFAULT_TOP = None              # None: the run's gainer cut, Settings.daytrade_gainers (40)
DEFAULT_MIN_MOVE = 0.10         # the capped replay of 11/02-11/06: 4 of 5 / 5 of 5 late winners caught at +10%
EXIT_OK, EXIT_ERROR = 0, 1


class ScanFailed(RuntimeError):
    """The Alpaca gainers scan failed: the pass failed (state.json ok false, exit 1)."""


def _read_json(path: Path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return default


def _write_json(path: Path, doc) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(doc, indent=1, default=str), encoding='utf-8')
    os.replace(tmp, path)


def last_run(inputs_dir: Path) -> tuple[str, set]:
    """(stamp, symbols) of the newest finished full run's input snapshot (a folder with READY and manifest.json);
    ('', set()) when there is none."""
    try:
        stamps = sorted((p.name for p in Path(inputs_dir).iterdir() if p.is_dir()), reverse=True)
    except OSError:
        return '', set()
    for stamp in stamps[:20]:
        folder = Path(inputs_dir) / stamp
        if not (folder / 'READY').exists():
            continue
        manifest = _read_json(folder / 'manifest.json', None)
        if isinstance(manifest, dict):
            return stamp, {str(s).upper() for s in manifest.get('symbols') or []}
    return '', set()


def new_gainers(rows: list, analyzed: set, woken: set, top: int = DEFAULT_TOP,
                min_move: float = DEFAULT_MIN_MOVE) -> list:
    """The scan rows (dicts with Ticker, Change; the scan already applied its $ volume and spread floors) among the
    top `top` by move that are up at least min_move, not analyzed by the last full run and not woken for before;
    biggest move first."""
    top = 40 if top is None else int(top)
    ranked = sorted((r for r in rows if r.get('Ticker') and r.get('Change') is not None),
                    key=lambda r: (-float(r['Change']), str(r['Ticker'])))[:max(0, top)]
    return [r for r in ranked if float(r['Change']) >= min_move
            and str(r['Ticker']).upper() not in analyzed and str(r['Ticker']).upper() not in woken]


def session_key(now: datetime.datetime, phase: str) -> str:
    return f"{now:%Y-%m-%d} {phase}"


def run(settings, paths, now: datetime.datetime, out: Path, top: int = DEFAULT_TOP,
        min_move: float = DEFAULT_MIN_MOVE, scan=None) -> dict:
    """One pass (see the module). Returns the state written to <out>/state.json. scan(settings, paths, now, phase)
    -> DataFrame (default alpaca_gainers.scan, for the tests)."""
    from . import alpaca_gainers
    from .report_movers import session_phase
    t0 = time.monotonic()
    top = int(settings.daytrade_gainers if top is None else top)
    out = Path(out)
    phase = session_phase(now)
    key = session_key(_eastern(now), phase)
    state = _read_json(out / 'state.json', {}) or {}
    woken_all = {k: v for k, v in (state.get('woken') or {}).items() if k[:10] == key[:10]}   # today's only
    woken = set(woken_all.get(key) or [])
    stamp, analyzed = last_run(Path(paths.archive) / 'inputs')
    frame = (scan or alpaca_gainers.scan)(settings, paths, now, phase)
    error = (getattr(frame, 'attrs', None) or {}).get('error') if frame is not None else 'no scan answer'
    if error:
        # a failed scan is a failed pass (exit 1, ERROR): never 'no new gainer' (11/07: every pass logged "scan
        # failed (No module named 'osa_news')" and exited 0, so no wake ever fired). last_ok stays the last success:
        # the process check FAILs when it is older than 15 minutes in 04:00-20:00 ET.
        took = round(time.monotonic() - t0, 2)
        log.error("fast gainers (%s): the Alpaca gainers scan failed: %s (%.1f s)", phase, error, took)
        failed = {**{k: v for k, v in state.items() if k != 'woken'},
                  'at': datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='seconds'),
                  'local': str(_eastern(now))[:19], 'phase': phase, 'ok': False, 'error': str(error)[:300],
                  'seconds': took, 'woken': woken_all}
        _write_json(out / 'state.json', failed)
        raise ScanFailed(str(error))
    rows = [] if frame is None or frame.empty else frame.to_dict(orient='records')
    fresh = new_gainers(rows, analyzed, woken, top, min_move)
    names = [str(r['Ticker']).upper() for r in fresh]
    took = round(time.monotonic() - t0, 2)
    doc = {'at': datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='seconds'),
           'local': str(_eastern(now))[:19], 'phase': phase, 'last_run': stamp, 'scanned_rows': len(rows),
           'top': top, 'min_move': min_move, 'new': names, 'seconds': took, 'ok': True, 'error': ''}
    doc['last_ok'] = doc['at']                  # the last successful pass (osa_sip_process_check.py reads it)
    if names:
        woken_all[key] = sorted(woken | set(names))
        _write_json(out / 'wake.json', {**doc, 'rows': [{'Ticker': r['Ticker'], 'Change': r['Change'],
                                                         'Price': r.get('Price'),
                                                         'Dollar_Volume': r.get('Dollar_Volume')} for r in fresh]})
        log.info("fast gainers (%s): %d new gainer(s) since run %s, waking a full run: %s (%.1f s)", phase,
                 len(names), stamp or '-', ', '.join(f"{r['Ticker']} {float(r['Change']) * 100:+.0f}%" for r in fresh),
                 took)
    else:
        log.info("fast gainers (%s): no new gainer in the top %d up >= %.0f%% since run %s (%d rows, %.1f s)",
                 phase, top, 100 * min_move, stamp or '-', len(rows), took)
    state = {**doc, 'woken': woken_all}
    _write_json(out / 'state.json', state)
    return state


def _eastern(now: datetime.datetime) -> datetime.datetime:
    """now in US Eastern (a naive now is taken as local time, which the wrapper sets to America/New_York)."""
    if now.tzinfo is None:
        return now
    try:
        from zoneinfo import ZoneInfo
        return now.astimezone(ZoneInfo('America/New_York')).replace(tzinfo=None)
    except Exception:       # noqa: BLE001 - no tz database: the local clock
        return now.astimezone().replace(tzinfo=None)


def default_out() -> Path:
    if os.environ.get('OSA_SIP_MANAGER_DIR'):
        base = os.environ['OSA_SIP_MANAGER_DIR']
    else:
        var = os.environ.get('OSAvar') or os.path.join(os.environ.get('OSA_DATA') or
                                                       os.path.expanduser('~/osa_data'), 'var')
        base = os.path.join(var, 'osa_sip_manager')
    return Path(base) / 'fast_gainers'


def main(argv=None) -> int:
    import argparse

    from .config import Paths, Settings
    p = argparse.ArgumentParser(description='The SIP 5 minute gainer pickup: one light pass')
    p.add_argument('--data-dir', default=os.environ.get('OSA_DATA') or str(Path.home() / 'osa_data'))
    p.add_argument('--out', default=None, help='state and wake files (default $OSA_SIP_MANAGER_DIR/fast_gainers)')
    p.add_argument('--top', type=int, default=DEFAULT_TOP,
                   help='the top N gainers by move looked at (default: the run\'s gainer cut, daytrade_gainers)')
    p.add_argument('--daytrade-gainers', type=int, default=None,
                   help='the run\'s gainer cut (the manager passes its extra_args value)')
    p.add_argument('--min-move', type=float, default=DEFAULT_MIN_MOVE, help='a new gainer is up at least this (0.10)')
    p.add_argument('--alpaca-gainers-min-price', type=float, default=None)
    p.add_argument('--alpaca-gainers-min-dollar-volume', type=float, default=None)
    p.add_argument('--core', default=None, help='taken by the wrapper (osa_core_env.sh); ignored here')
    p.add_argument('--log-level', default='INFO')
    args = p.parse_args(argv)
    paths = Paths(Path(args.data_dir))
    # stdout only: the manager appends it to logs/osa_sip_fast_gainers.log (a pass every 5 min: no per-run log files)
    logging.basicConfig(level=getattr(logging, args.log_level.upper(), logging.INFO), stream=sys.stdout,
                        format='%(asctime)s %(levelname)-7s [%(name)s] %(message)s', datefmt='%Y-%m-%d %H:%M:%S')
    settings = Settings()
    settings.alpaca_gainers = True
    if args.daytrade_gainers is not None:
        settings.daytrade_gainers = args.daytrade_gainers
    if args.alpaca_gainers_min_price is not None:
        settings.alpaca_gainers_min_price = args.alpaca_gainers_min_price
    if args.alpaca_gainers_min_dollar_volume is not None:
        settings.alpaca_gainers_min_dollar_volume = args.alpaca_gainers_min_dollar_volume
    try:
        run(settings, paths, datetime.datetime.now(), Path(args.out) if args.out else default_out(),
            args.top, args.min_move)
    except ScanFailed:
        return EXIT_ERROR               # logged (ERROR) and state.json written by run()
    except Exception:       # noqa: BLE001 - the manager logs the exit code; the next pass tries again
        log.exception("fast gainers: the pass failed")
        return EXIT_ERROR
    return EXIT_OK
