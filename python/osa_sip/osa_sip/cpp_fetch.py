# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
osa_prod's C++ data fetchers (osa_fetch; $OSA_PROD_REPO/cpp/bin/osa_fetch, osa_sip.prod_bin) from Python: dev and parity
tooling only (fetch_parity.py, driver_snapshot.py, the parity tests). osa_public's SIP run fetches in Python
(11/23/2026: the fetch.<core> / OSA_SIP_FETCH / fetch_source switch is gone from the run; Settings.fetch_source stays
only because osa_prod's driver settings header is generated from Settings).

  bars     CppBars wraps a market data provider: history_many(period=..., interval 1d / 1m / 5m / 15m / 30m) asks
           osa_fetch bars (Alpaca SIP; the same frames as AlpacaFirstProvider: fetch_parity bars); a symbol it does
           not return, a start= request, another interval, an error or a timeout goes to the wrapped provider.
  universe cpp_universe() runs osa_fetch screens --universe-only and reads the frame back.
  gainers  cpp_gainers() runs osa_fetch screens --gainers-only and writes the scan's side files from its answer the
           way alpaca_gainers.scan does.
The pure Python helpers (frame_from_lines, _read_frame, write_scan_side_files) read osa_fetch's file formats, which the
recorded inputs and the replays use too.
"""

from __future__ import annotations

import dataclasses
import json
import logging
import os
import subprocess
import tempfile
import time
from pathlib import Path

import pandas as pd

log = logging.getLogger('osa_sip.cpp_fetch')

from . import prod_bin

REPO = Path(__file__).resolve().parents[3]
BINARY = prod_bin.prod_bin('osa_fetch')          # osa_prod's build (public builds no fetcher)
SOURCES = ('cpp', 'python')
CPP_INTERVALS = ('1d', '1m', '5m', '15m', '30m')
BARS_TIMEOUT = 300
SCREENS_TIMEOUT = 600
ET = 'America/New_York'


def available(binary: Path = BINARY) -> bool:
    return binary.exists() and os.access(binary, os.X_OK)


# ---- bars ----

def frame_from_lines(lines: list, interval: str) -> pd.DataFrame:
    """osa_fetch bars lines of one symbol -> the frame AlpacaFirstProvider builds (to_frame / _frame, tagged)."""
    if not lines:
        return pd.DataFrame()
    df = pd.DataFrame({'Open': [float(x['o']) for x in lines], 'High': [float(x['h']) for x in lines],
                       'Low': [float(x['l']) for x in lines], 'Close': [float(x['c']) for x in lines],
                       'Volume': [int(x['v']) for x in lines]})
    if interval == '1d':
        df.index = pd.DatetimeIndex(pd.to_datetime([x['d'] for x in lines]).astype('datetime64[s]'), name='Date')
    else:
        t = pd.to_datetime([int(x['ts']) for x in lines], unit='s', utc=True).tz_convert(ET)
        df.index = pd.DatetimeIndex(t.astype(f'datetime64[s, {ET}]'), name='Datetime')
    df.columns.name = 'Price'
    df.attrs['source'] = 'alpaca_sip'
    df.attrs['fallback'] = ''
    return df


def cpp_history_many(symbols, period, interval, prepost, now=None, binary: Path = BINARY,
                     timeout: float = BARS_TIMEOUT) -> tuple[dict, dict]:
    """({symbol: frame}, tail {missing, error}); raises on a failed run."""
    cmd = [str(binary), 'bars', '--period', str(period), '--interval', interval, '--symbols', ','.join(symbols)]
    if now is not None:
        cmd += ['--now', str(int(now))]
    if prepost:
        cmd.append('--prepost')
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if r.returncode != 0:
        raise RuntimeError(f"osa_fetch bars exit {r.returncode}: {(r.stderr or '').strip()[:200]}")
    lines = [json.loads(x) for x in r.stdout.splitlines() if x.strip()]
    if not lines or 'missing' not in lines[-1]:
        raise RuntimeError('osa_fetch bars: no summary line')
    per: dict = {}
    for x in lines[:-1]:
        per.setdefault(x['s'], []).append(x)
    return {s: frame_from_lines(v, interval) for s, v in per.items()}, lines[-1]


class CppBars:
    """Wraps the market data provider: history_many through osa_fetch bars, the provider for the rest."""

    def __init__(self, provider, binary: Path = BINARY, clock=None):
        self._provider, self._binary, self._clock = provider, binary, clock
        self.cpp_stats = {'cpp_symbols': 0, 'python_symbols': 0, 'fallbacks': 0}

    def __getattr__(self, name):
        return getattr(self._provider, name)

    def history_many(self, symbols, period=None, interval='1d', start=None, chunk=40, prepost=False):
        symbols = list(dict.fromkeys(symbols))
        if start is not None or interval not in CPP_INTERVALS or not symbols:
            return self._provider.history_many(symbols, period=period, interval=interval, start=start, chunk=chunk,
                                               prepost=prepost)
        t0 = time.time()
        try:
            now = self._clock() if self._clock else None
            got, tail = cpp_history_many(symbols, period or '1y', interval, prepost, now, self._binary)
        except Exception as error:      # noqa: BLE001 - the Python provider is the fallback
            self.cpp_stats['fallbacks'] += 1
            log.warning("C++ bars %s %s: %s - the Python provider for all %d symbols", period, interval, error,
                        len(symbols))
            return self._provider.history_many(symbols, period=period, interval=interval, start=start, chunk=chunk,
                                               prepost=prepost)
        out = {s: f for s, f in got.items() if s in symbols and not f.empty}
        rest = [s for s in symbols if s not in out]
        if tail.get('error'):
            log.warning("C++ bars %s %s: %s", period, interval, str(tail['error'])[:200])
        if rest:
            out.update(self._provider.history_many(rest, period=period, interval=interval, start=start, chunk=chunk,
                                                   prepost=prepost))
        self.cpp_stats['cpp_symbols'] += len(symbols) - len(rest)
        self.cpp_stats['python_symbols'] += len(rest)
        try:
            self._provider._count('alpaca_sip', n=len(symbols) - len(rest))
        except Exception:               # noqa: BLE001 - a counter only
            pass
        log.info("C++ bars %s %s%s: %d of %d symbols in %.1f s%s", period, interval, ' +ext' if prepost else '',
                 len(symbols) - len(rest), len(symbols), time.time() - t0,
                 f"; {len(rest)} through the Python provider" if rest else '')
        return {s: out[s] for s in symbols if s in out}


# ---- screens ----

def _read_frame(csv: Path, dtypes: Path) -> pd.DataFrame:
    """A screen CSV back as the frame pandas held: the floats parsed round trip (pd.to_numeric's parser is not
    exact), text columns as pandas' str dtype."""
    text = csv.read_text()
    if not text.strip():
        return pd.DataFrame()
    dt = json.loads(dtypes.read_text()) if dtypes.exists() else {}
    kinds = {c: ('float64' if t.startswith('float') else 'int64' if t.startswith('int') else
                 'boolean' if t == 'bool' else 'str') for c, t in dt.items()}
    df = pd.read_csv(csv, keep_default_na=False, na_values=[''], dtype={c: k for c, k in kinds.items() if k != 'boolean'},
                     float_precision='round_trip')
    for c, k in kinds.items():
        if k == 'boolean' and c in df.columns:
            df[c] = df[c].astype(bool)
    return df


def _run_screens(settings, paths, now, phase: str, flag: str | None, binary: Path = BINARY,
                 timeout: float = SCREENS_TIMEOUT) -> dict:
    """osa_fetch screens [--universe-only | --gainers-only]: {'universe', 'gainers', 'scan'} (frames, the scan's
    answer or None); raises on a failed run."""
    from .var_paths import sip_cache
    with tempfile.TemporaryDirectory(prefix='osa_fetch_screens_') as tmp:
        tmp = Path(tmp)
        d = dataclasses.asdict(settings) if dataclasses.is_dataclass(settings) else dict(settings)
        d.pop('finviz_auth', None)                      # the token goes through the environment only
        (tmp / 'settings.json').write_text(json.dumps(d, default=str))
        env = dict(os.environ)
        if getattr(settings, 'finviz_auth', ''):
            env['FINVIZ_AUTH_TOKEN'] = settings.finviz_auth
        cmd = [str(binary), 'screens', '--phase', phase, '--settings', str(tmp / 'settings.json'),
               '--market-dir', str(paths.market_data), '--asset-cache',
               str(sip_cache(paths.root) / 'alpaca_assets.json'), '--out', str(tmp / 'out'),
               '--now', str(int(now.timestamp()))] + ([flag] if flag else [])
        if flag != '--universe-only':
            try:                                    # the raw gainers exports, as universe._archive_gainers keeps them
                from .universe import GAINERS_ARCHIVE, GAINERS_ARCHIVE_OLD
                from .var_paths import pick
                cmd += ['--gainers-archive', str(pick(Path(paths.root) / GAINERS_ARCHIVE, Path(paths.root) / GAINERS_ARCHIVE_OLD))]
            except Exception:               # noqa: BLE001 - the archive is a debugging aid
                pass
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=env)
        if r.returncode != 0:
            raise RuntimeError(f"osa_fetch screens exit {r.returncode}: {(r.stderr or '').strip()[:200]}")
        info = json.loads((tmp / 'out' / 'screens.json').read_text())
        for line in info.get('log') or []:
            log.info("C++ screens: %s", line)
        out = {'universe': _read_frame(tmp / 'out' / 'universe.csv', tmp / 'out' / 'universe_dtypes.json'),
               'gainers': _read_frame(tmp / 'out' / 'gainers.csv', tmp / 'out' / 'gainers_dtypes.json')}
        scan_file = tmp / 'out' / 'alpaca_scan.json'
        out['scan'] = json.loads(scan_file.read_text()) if scan_file.exists() else None
    return out


def cpp_universe(settings, paths, now, phase: str = 'regular', binary: Path = BINARY, timeout: float = SCREENS_TIMEOUT):
    """The universe frame from osa_fetch screens --universe-only; raises on any failure."""
    uni = _run_screens(settings, paths, now, phase, '--universe-only', binary, timeout)['universe']
    if uni.empty:
        raise RuntimeError('osa_fetch screens: an empty universe')
    return uni


def cpp_screens_both(settings, paths, now, phase: str, binary: Path = BINARY, timeout: float = SCREENS_TIMEOUT):
    """The universe and the session's gainers in ONE osa_fetch screens call: the movers pass and the gainers screen
    share one Finviz export (12 requests a run instead of 24; not after hours). (universe, finish) where finish()
    writes the scan's side files and returns the gainers frame, at the run's gainers step. Raises on a failure."""
    out = _run_screens(settings, paths, now, phase, None, binary, timeout)
    if out['universe'].empty:
        raise RuntimeError('osa_fetch screens: an empty universe')

    def finish():
        scan = out['scan']
        if scan is not None and not scan.get('error') and (scan.get('seen') or scan.get('losers')):
            write_scan_side_files(settings, paths, now, phase, scan)
        elif scan is not None and scan.get('error'):
            log.warning("C++ gainers: the Alpaca scan failed (%s): the Finviz gainers only", scan['error'])
        return out['gainers']
    return out['universe'], finish


def cpp_gainers(settings, paths, now, phase: str, binary: Path = BINARY, timeout: float = SCREENS_TIMEOUT):
    """The session's gainers frame from osa_fetch screens --gainers-only, with the scan's side files written; raises
    on a failed run (the caller falls back to pipeline.session_gainers)."""
    out = _run_screens(settings, paths, now, phase, '--gainers-only', binary, timeout)
    scan = out['scan']
    if scan is not None and not scan.get('error') and (scan.get('seen') or scan.get('losers')):
        write_scan_side_files(settings, paths, now, phase, scan)
    elif scan is not None and scan.get('error'):
        log.warning("C++ gainers: the Alpaca scan failed (%s): the Finviz gainers only", scan['error'])
    return out['gainers']


SEEN_KEYS = ('Ticker', 'Company', 'Price', 'Change', 'Dollar_Volume', 'Spread_Pct', 'Exchange', 'Passed')
LOSER_KEYS = ('Rank', 'Ticker', 'Company', 'Price', 'Change', 'Reference_Close', 'Volume', 'Dollar_Volume', 'Spread_Pct',
              'Exchange', 'Passed')


def _ordered(row: dict, keys) -> dict:
    """A row in alpaca_gainers' key order (the C++ JSON objects are sorted by key)."""
    return {**{k: row.get(k) for k in keys if k in row}, **{k: v for k, v in row.items() if k not in keys}}


def write_scan_side_files(settings, paths, now, phase: str, scan: dict) -> None:
    """alpaca_gainers.scan's side effects from the C++ scan's answer (best effort, as there)."""
    from . import alpaca_gainers, toxicity
    import pandas as _pd
    local = _pd.Timestamp(now).tz_localize(ET) if _pd.Timestamp(now).tzinfo is None else _pd.Timestamp(now).tz_convert(ET)
    today = local.strftime('%Y-%m-%d')
    bars = scan.get('bars') or {}
    if getattr(settings, 'bar_cache', True):
        try:
            from . import bar_cache
            bar_cache.put_many(paths.root, today, bars)
            bar_cache.prune(paths.root, today)
        except Exception as error:      # noqa: BLE001
            log.warning("C++ gainers: bar cache not updated (%s)", error)
    alpaca_gainers.write_snapshot(paths, now, phase, int(scan.get('scanned') or 0),
                                  [_ordered(r, SEEN_KEYS) for r in scan.get('seen') or []], settings)
    losers = scan.get('losers') or []
    if losers:
        rows = []
        for r in losers:
            r = _ordered(r, LOSER_KEYS)
            r['Toxicity'] = toxicity.score(r)[0]
            rows.append(r)
        alpaca_gainers.write_losers(paths, now, phase, int(scan.get('scanned') or 0), rows, settings)
