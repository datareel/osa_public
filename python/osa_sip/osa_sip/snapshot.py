# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Input snapshots: what one SIP run fetched, saved so a dev core in shadow mode (and the replay compare) can run
its own stages on exactly the same inputs, with no extra Finviz, Yahoo or Webull calls.

A production run records through RecordingProvider, a pass-through wrapper of its market data provider: every
history() answer (daily and 5 minute bars), every ticker's info / news / analyst grades / calendar the run read,
and the errors it got, plus the run's screened universe, its gainers screen, the symbols it analyzed, its time
and its settings. The wrapper hands the run the very objects the provider returned, so the run's outputs do not
change (tests/test_snapshot.py checks a recorded run against a plain one). At the end of the run the snapshot
is written to

    screeners/sip/reports/archive/inputs/<stamp>/snapshot.pkl.gz    the recorded inputs (pickle, gzip)
    screeners/sip/reports/archive/inputs/<stamp>/manifest.json      stamp, time, phase, symbols, sizes, side
    screeners/sip/reports/archive/inputs/<stamp>/READY              written last: a reader never sees half

and snapshots older than keep_days (default 7) are pruned. OSA_SNAPSHOTS=off in the environment records
nothing (an emergency switch); recording never fails a run (a write error is logged).

SnapshotProvider answers a later run from a snapshot: the recorded answer, or the recorded error, or DataError
for a call the production run never made (a dev core that analyzes more symbols than production gets no data
for the extra ones). Everything is tagged side 'long' (the short lists come later).
"""

from __future__ import annotations

import datetime
import gzip
import json
import logging
import os
import pickle
import shutil
from pathlib import Path

log = logging.getLogger('osa_sip.snapshot')

VERSION = 1
TICKER_FIELDS = ('info', 'news', 'upgrades_downgrades', 'calendar')
KEEP_DAYS = 7
STAMP_FORMAT = '%Y%m%d_%H%M%S'


def enabled(env=None) -> bool:
    env = os.environ if env is None else env
    return env.get('OSA_SNAPSHOTS', 'on').strip().lower() not in ('off', '0', 'no', 'false')


def inputs_dir(paths) -> Path:
    return Path(paths.archive) / 'inputs'


def _copy(value):
    """A private copy, so a caller changing what it got never changes the record."""
    if hasattr(value, 'copy') and callable(value.copy):
        try:
            return value.copy()
        except Exception:       # noqa: BLE001 - an object whose copy needs arguments: keep it as is
            return value
    return value


class RecordingTicker:
    """The provider's ticker, with every field the run reads recorded (first read)."""

    def __init__(self, ticker, record: dict):
        self._ticker = ticker
        self._record = record

    def __getattr__(self, name):
        if name not in TICKER_FIELDS:
            return getattr(self._ticker, name)
        if name in self._record:
            kind, value = self._record[name]
            if kind == 'error':
                raise value
            return value
        try:
            value = getattr(self._ticker, name)
        except Exception as error:
            self._record[name] = ('error', error)
            raise
        self._record[name] = ('ok', _copy(value))
        return value


class RecordingProvider:
    """A pass-through market data provider that records what the run asked for."""

    def __init__(self, provider):
        self._provider = provider
        self.history_calls: dict = {}       # (symbol, period, interval, prepost) -> ('ok', frame) | ('error', exc)
        self.tickers: dict = {}             # symbol -> {field: ('ok', value) | ('error', exc)}
        self.held: set = set()              # history keys answered from the record from now on (hold())

    def hold(self, symbol, period, interval, prepost=False) -> bool:
        """From now on history(symbol, period, interval, prepost) answers the recorded answer (a copy, or the
        recorded error) instead of asking the provider again. The C++ bar pool (pool_cpp.py) reads the analysis
        inputs before the Python analysis; without this the analysis asked again, and in the regular session
        today's daily bar had moved by then (the 11/09 09:30-09:40 pool differences). False when not recorded."""
        key = (symbol, period, interval, bool(prepost))
        if key not in self.history_calls:
            return False
        self.held.add(key)
        return True

    def __getattr__(self, name):            # anything else (throttle, prefetch, ...) passes through
        return getattr(self._provider, name)

    def history_many(self, symbols, period=None, interval='1d', start=None, chunk=40, prepost=False):
        """Bulk bars, each recorded as that symbol's own history() answer (a SIP run instead prefetches below
        the recorder, datacache.Prefetched, so only the bars it reads are recorded)."""
        out = self._provider.history_many(symbols, period=period, interval=interval, start=start, chunk=chunk,
                                          prepost=prepost)
        if start is None:
            for symbol, value in out.items():
                self.history_calls[(symbol, period, interval, bool(prepost))] = ('ok', _copy(value))
        return out

    def history(self, symbol, period, interval, prepost=False):
        key = (symbol, period, interval, bool(prepost))
        if key in self.held:
            kind, value = self.history_calls[key]
            if kind == 'error':
                raise value
            return _copy(value)
        try:
            value = self._provider.history(symbol, period, interval, prepost=prepost)
        except Exception as error:
            self.history_calls[key] = ('error', error)
            raise
        self.history_calls[key] = ('ok', _copy(value))
        return value

    def ticker(self, symbol):
        return RecordingTicker(self._provider.ticker(symbol), self.tickers.setdefault(symbol, {}))


def _picklable_error(error: Exception) -> Exception:
    try:
        pickle.dumps(error)
        return error
    except Exception:       # noqa: BLE001 - an exception that won't pickle is kept as its type and text
        from .marketdata import DataError
        return DataError(f"{type(error).__name__}: {error}")


from .config import settings_record  # noqa: E402 - the settings without the secrets (no token in a snapshot)


def build(recorder: RecordingProvider, now: datetime.datetime, phase: str, settings, universe, gainers,
          symbols: list, tickers: list) -> dict:
    import dataclasses
    clean = lambda rec: {k: ((kind, _picklable_error(v)) if kind == 'error' else (kind, v))   # noqa: E731
                         for k, (kind, v) in rec.items()}
    return {'version': VERSION, 'side': 'long', 'now': now, 'phase': phase,
            'settings': settings_record(settings), 'universe': universe, 'gainers': gainers,
            'symbols': list(symbols), 'tickers': list(tickers),
            'history': clean(recorder.history_calls),
            'ticker_fields': {s: clean(rec) for s, rec in recorder.tickers.items()}}


def write(paths, stamp: str, snap: dict, keep_days: int = KEEP_DAYS) -> Path | None:
    """Write the snapshot (READY last) and prune old ones. Never raises: returns None on a failure."""
    try:
        folder = inputs_dir(paths) / stamp
        tmp = folder.with_name('.' + stamp + '.tmp')
        if tmp.exists():
            shutil.rmtree(tmp)
        tmp.mkdir(parents=True)
        with gzip.open(tmp / 'snapshot.pkl.gz', 'wb', compresslevel=6) as f:
            pickle.dump(snap, f, protocol=4)
        manifest = {'version': VERSION, 'side': 'long', 'stamp': stamp, 'time': snap['now'].isoformat(),
                    'phase': snap['phase'], 'symbols': snap['symbols'], 'history_calls': len(snap['history']),
                    'tickers': len(snap['ticker_fields']),
                    'bytes': (tmp / 'snapshot.pkl.gz').stat().st_size}
        (tmp / 'manifest.json').write_text(json.dumps(manifest, indent=1))
        if folder.exists():
            shutil.rmtree(folder)
        os.replace(tmp, folder)
        (folder / 'READY').write_text(stamp + '\n')
        prune(paths, snap['now'], keep_days)
        return folder
    except Exception as error:      # noqa: BLE001 - a snapshot must never fail the run
        log.warning("input snapshot %s not written: %s", stamp, error)
        return None


def prune(paths, now: datetime.datetime, keep_days: int = KEEP_DAYS) -> None:
    root = inputs_dir(paths)
    if not root.is_dir():
        return
    cutoff = now - datetime.timedelta(days=keep_days)
    for folder in root.iterdir():
        try:
            when = datetime.datetime.strptime(folder.name.lstrip('.').replace('.tmp', ''), STAMP_FORMAT)
        except ValueError:
            continue
        if when < cutoff:
            shutil.rmtree(folder, ignore_errors=True)


def ready(paths_or_dir) -> list[Path]:
    """The complete snapshots (READY written), oldest first."""
    root = paths_or_dir if isinstance(paths_or_dir, Path) else inputs_dir(paths_or_dir)
    if not root.is_dir():
        return []
    return sorted((f for f in root.iterdir() if f.is_dir() and not f.name.startswith('.') and (f / 'READY').exists()),
                  key=lambda f: f.name)


def load(folder: Path) -> dict:
    with gzip.open(Path(folder) / 'snapshot.pkl.gz', 'rb') as f:
        snap = pickle.load(f)
    if snap.get('version') != VERSION:
        raise ValueError(f"snapshot {folder}: version {snap.get('version')} is not {VERSION}")
    return snap


class SnapshotTicker:
    def __init__(self, symbol: str, fields: dict):
        self.symbol, self._fields = symbol, fields

    def __getattr__(self, name):
        if name.startswith('_'):
            raise AttributeError(name)
        if name in self._fields:
            kind, value = self._fields[name]
            if kind == 'error':
                raise value
            return _copy(value)
        from .marketdata import DataError
        raise DataError(f"{self.symbol}: {name} is not in the input snapshot")


class SnapshotProvider:
    """Answers history() and ticker() from a snapshot; never touches the network."""

    def __init__(self, snap: dict):
        self.snap = snap
        self.misses: list = []

    def history(self, symbol, period, interval, prepost=False):
        key = (symbol, period, interval, bool(prepost))
        hit = self.snap['history'].get(key)
        if hit is None:
            self.misses.append(key)
            from .marketdata import DataError
            raise DataError(f"{symbol}: {interval} bars ({period}) are not in the input snapshot")
        kind, value = hit
        if kind == 'error':
            raise value
        return _copy(value)

    def history_many(self, symbols, period=None, interval='1d', start=None, chunk=40, prepost=False):
        """The recorded bars of the symbols that have them (a bulk download leaves out the rest too)."""
        out = {}
        for symbol in dict.fromkeys(symbols):
            hit = self.snap['history'].get((symbol, period, interval, bool(prepost)))
            if hit is not None and hit[0] == 'ok' and hit[1] is not None:
                out[symbol] = _copy(hit[1])
        return out

    def history_day(self, symbol, day, interval='5m'):
        from .marketdata import DataError
        raise DataError(f"{symbol}: history_day is not in the input snapshot")

    def ticker(self, symbol):
        return SnapshotTicker(symbol, self.snap['ticker_fields'].get(symbol, {}))

    def bars(self, symbol):
        """The snapshot's 5 minute bars with extended hours for a symbol (the shadow trader's bar source), or
        None. The longest recorded period wins."""
        best = None
        for (s, period, interval, prepost), (kind, value) in self.snap['history'].items():
            if s == symbol and interval == '5m' and prepost and kind == 'ok' and value is not None:
                if best is None or len(value) > len(best):
                    best = value
        return _copy(best) if best is not None else None


def scrub_secrets(paths_or_dir, apply: bool = False) -> list:
    """Snapshots whose settings still hold a secret (SECRET_SETTINGS: the Finviz token, written before 2026-11-04):
    [(folder, has_secret)]. With apply, each such snapshot.pkl.gz is rewritten without it (temp file + rename; the
    snapshot otherwise unchanged). A dry run by default.

        python3 -m osa_sip.snapshot scrub [--apply]"""
    from .config import SECRET_SETTINGS
    out = []
    for folder in ready(paths_or_dir):
        path = Path(folder) / 'snapshot.pkl.gz'
        try:
            with gzip.open(path, 'rb') as f:
                snap = pickle.load(f)
        except Exception as error:      # noqa: BLE001 - an unreadable snapshot is reported, not changed
            out.append((folder, f"unreadable: {error}"))
            continue
        st = snap.get('settings') or {}
        hit = [k for k in SECRET_SETTINGS if st.get(k)]
        if not hit:
            continue
        out.append((folder, ', '.join(hit)))
        if apply:
            for k in SECRET_SETTINGS:
                st.pop(k, None)
            tmp = path.with_name('.' + path.name + '.tmp')
            with gzip.open(tmp, 'wb', compresslevel=6) as f:
                pickle.dump(snap, f, protocol=4)
            os.chmod(tmp, os.stat(path).st_mode & 0o777)
            os.replace(tmp, path)
    return out


if __name__ == '__main__':
    import sys as _sys
    _py = str(Path(__file__).resolve().parents[2])     # python/: snapshots pickle get_market_data error objects
    if _py not in _sys.path:
        _sys.path.append(_py)
    if len(_sys.argv) >= 2 and _sys.argv[1] == 'scrub':
        from .config import Paths, default_data_dir
        apply = '--apply' in _sys.argv
        found = scrub_secrets(Paths(default_data_dir()), apply)
        bad = [f for f, w in found if str(w).startswith('unreadable')]
        for folder, what in found:
            print(f"{'unreadable' if folder in bad else 'scrubbed' if apply else 'would scrub'} {Path(folder).name}: {what}")
        ok = len(found) - len(bad)
        print(f"{ok} snapshot(s) {'scrubbed' if apply else 'hold a secret (dry run: --apply rewrites them)'}"
              + (f"; {len(bad)} could not be read (not changed)" if bad else ''))
        _sys.exit(1 if bad else 0)
    else:
        print('python3 -m osa_sip.snapshot scrub [--apply]')
