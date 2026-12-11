# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The SIP quote poller in C++ (osa_prod's osa_sip_quotes, the production twin of quotes.poll; this module and quotes.py
stay the development version and the reference).

  the switch   gone (11/23/2026: osa_public is Python; the wrapper always runs the Python job). This module is
               parity tooling against osa_prod's binary ($OSA_PROD_REPO/cpp/bin, osa_sip.prod_bin).
  replay       python3 -m osa_sip.quotes_cpp replay --data DIR --tables DIR --now ISO --out DIR: Python's poll on
               recorded Finviz exports (<band|broad>_<NASDAQ|NYSE|AMEX>.csv, as osa_sip_quotes --save-tables writes
               them), no network; the store goes under --out.
  check        python3 -m osa_sip.quotes_cpp check --data ~/osa_data --scratch DIR [--tables DIR]: copies the day
               trade lists (and today's quote file) from --data into DIR/cpp and DIR/python (read only), runs
               osa_sip_quotes once on DIR/cpp (live Finviz unless --tables; it saves what Finviz answered in
               DIR/tables), replays the same exports through Python on DIR/python and compares the two stores byte for
               byte. Never writes under --data. Refuses a live Finviz call 09:25-16:05 ET on weekdays (429s).
"""

from __future__ import annotations

import argparse
import datetime
import io
import os
import shutil
import subprocess
import sys
import urllib.parse
from pathlib import Path
from unittest import mock

ENGINES = ('python', 'cpp')
from . import prod_bin  # noqa: E402
BINARY = prod_bin.prod_bin('osa_sip_quotes')
EXCHANGE_OF = {'exch_nasd': 'NASDAQ', 'exch_nyse': 'NYSE', 'exch_amex': 'AMEX'}
REPORTS = ('sip_daytrade_top10.csv', 'sip_daytrade_top10_pre.csv', 'sip_daytrade_top10_regular.csv',
           'sip_daytrade_top10_post.csv')



def table_name(url: str) -> str:
    """The recorded file of one export URL: <band|broad>_<EXCHANGE>.csv."""
    q = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
    codes = (q.get('f') or [''])[0].split(',')
    kind = 'band' if any(c.startswith('sh_price_') for c in codes) else 'broad'
    ex = next((EXCHANGE_OF[c] for c in codes if c in EXCHANGE_OF), 'ALL')
    return f'{kind}_{ex}.csv'


class _Answer(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


def _recorded_opener(tables: Path):
    def opener(req, timeout=None):
        url = req.full_url if hasattr(req, 'full_url') else str(req)
        f = Path(tables) / table_name(url)
        if not f.exists():
            raise OSError(f'no recorded table {f.name}')
        return _Answer(f.read_bytes())
    return opener


def replay_python(data_root, tables, now: datetime.datetime, out_root=None) -> int:
    """quotes.poll on recorded exports (no network, no waits). Reads the lists under data_root, writes the store
    under out_root (default data_root)."""
    from . import quotes
    from .config import Paths, Settings

    class _P(Paths):
        @property
        def quotes(self):
            return Paths(Path(out_root or data_root)).quotes

    paths = _P(Path(data_root))
    settings = Settings(finviz_auth='recorded')
    with mock.patch('urllib.request.urlopen', _recorded_opener(Path(tables))), mock.patch('time.sleep'):
        return quotes.poll(paths, settings, now)


def run_cpp(data_root, now: str | None = None, tables=None, save_tables=None, binary=None, env=None,
            timeout: float = 900) -> subprocess.CompletedProcess:
    args = [str(binary or BINARY), '--data-dir', str(data_root)]
    if now:
        args += ['--now', now]
    if tables:
        args += ['--tables', str(tables)]
    if save_tables:
        args += ['--save-tables', str(save_tables)]
    return subprocess.run(args, capture_output=True, text=True, timeout=timeout, env=env)


def _copy_inputs(src: Path, dst: Path, day: datetime.date) -> None:
    rep = dst / 'screeners' / 'sip' / 'reports'
    rep.mkdir(parents=True, exist_ok=True)
    for name in REPORTS:
        f = src / 'screeners' / 'sip' / 'reports' / name
        if f.exists():
            shutil.copy2(f, rep / name)
    q = src / 'screeners' / 'sip' / 'quotes' / f'{day:%Y-%m-%d}.csv'
    if q.exists():
        (dst / 'screeners' / 'sip' / 'quotes').mkdir(parents=True, exist_ok=True)
        shutil.copy2(q, dst / 'screeners' / 'sip' / 'quotes' / q.name)


def _finviz_blocked(now: datetime.datetime) -> bool:
    return now.weekday() < 5 and datetime.time(9, 25) <= now.time() < datetime.time(16, 5)


def check(data_root: Path, scratch: Path, tables: Path | None = None, now: datetime.datetime | None = None,
          binary=None) -> dict:
    now = now or datetime.datetime.now()
    data_root, scratch = Path(data_root).resolve(), Path(scratch).resolve()
    if scratch == data_root or data_root in scratch.parents:
        raise SystemExit('--scratch must be outside --data')
    if tables is None and _finviz_blocked(now):
        raise SystemExit('refusing a live Finviz call 09:25-16:05 ET on a weekday (give --tables to replay)')
    for side in ('cpp', 'python'):
        _copy_inputs(data_root, scratch / side, now.date())
    saved = scratch / 'tables'
    iso = now.isoformat(timespec='microseconds')
    r = run_cpp(scratch / 'cpp', iso, tables=tables, save_tables=None if tables else saved, binary=binary)
    if r.returncode != 0:
        return {'match': False, 'error': f'osa_sip_quotes exit {r.returncode}', 'cpp_log': r.stderr[-2000:]}
    n = replay_python(scratch / 'python', tables or saved, now)
    name = f'{now:%Y-%m-%d}.csv'
    a, b = scratch / 'cpp' / 'screeners' / 'sip' / 'quotes' / name, scratch / 'python' / 'screeners' / 'sip' / 'quotes' / name
    ta = a.read_bytes() if a.exists() else b''
    tb = b.read_bytes() if b.exists() else b''
    out = {'now': iso, 'match': ta == tb, 'python_ticks': n, 'cpp_bytes': len(ta), 'python_bytes': len(tb),
           'cpp_log': r.stderr.strip().splitlines()[-1:] if r.stderr.strip() else [], 'store': str(a)}
    if ta != tb:
        la, lb = ta.decode().splitlines(), tb.decode().splitlines()
        out['first_diff'] = next(([i, x, y] for i, (x, y) in enumerate(zip(la, lb)) if x != y), [min(len(la), len(lb))])
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog='python -m osa_sip.quotes_cpp', description='The C++ quote poller: replay, check')
    sub = ap.add_subparsers(dest='cmd', required=True)
    r = sub.add_parser('replay')
    r.add_argument('--data', type=Path, required=True)
    r.add_argument('--tables', type=Path, required=True)
    r.add_argument('--now', required=True)
    r.add_argument('--out', type=Path)
    c = sub.add_parser('check')
    c.add_argument('--data', type=Path, default=Path(os.environ.get('OSA_DATA') or '~/osa_data').expanduser())
    c.add_argument('--scratch', type=Path, required=True)
    c.add_argument('--tables', type=Path)
    a = ap.parse_args(argv)
    import json
    import logging
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
    if a.cmd == 'replay':
        print(replay_python(a.data, a.tables, datetime.datetime.fromisoformat(a.now), a.out))
        return 0
    res = check(a.data, a.scratch, a.tables)
    print(json.dumps(res, indent=1))
    return 0 if res.get('match') else 1


if __name__ == '__main__':
    sys.exit(main())
