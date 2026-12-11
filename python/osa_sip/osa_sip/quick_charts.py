# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The 5 minute chart refresh between full SIP runs (design rule 2026-11-04: "not real time"), in Python: the twin of
osa_prod's `osa_sip_run --quick-charts` (cpp/osa_sip_run/sip_run_quick_charts.h).

    python3 -m osa_sip.quick_charts --data $OSA_DATA [--market DIR] [--now EPOCH]

Redraws every pick chart the last full run drew (its rows: var/osa_sip_run_cpp/chart_rows_<list>.json, written by
pipeline.write_daytrade_charts) from the market feed's stored minute bars ($OSAvar/osa_market/minute/<day>, the last 6
day folders) as closed 5 minute bars (04:00-20:00 ET), with the same file names and trade_chart.py's drawing.
The lists, levels and pages stay the full run's.

The minute store is a DataReel bar store: Python cannot read it, so the bars come from the store's own reader,
cpp/bin/osa_market --dump TICKER --minute DAY (public's build, the one C++ program allowed for the bar store). Its
prices are printed with 4 decimals. When osa_market is not built, the feeder's own files
($OSA_DATA/market/feed/<day>/bars.jsonl, the lines osa_market stores; the last line of a minute wins, as its upsert)
are read instead.

Prints "quick charts: N drawn, M without today's bars". Exit 0 when a chart was drawn, 3 when none.
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pandas as pd

ET = 'America/New_York'
REPO = Path(__file__).resolve().parents[3]
DAYS = 6
CHART_ROWS = 'chart_rows_'


def osa_market_bin() -> Path:
    home = os.environ.get('OSA_CPP_HOME')
    return Path(home) / 'bin' / 'osa_market' if home else REPO / 'cpp' / 'bin' / 'osa_market'


def _epoch(day: str, hhmm: str) -> int:
    t = pd.Timestamp(f"{day} {hhmm}").tz_localize(ET)
    return int(t.timestamp())


def parse_dump(text: str, ticker: str) -> list[tuple]:
    """osa_market --dump --minute lines -> [(ts, o, h, l, c, v)]:
    'SPY 2026-11-20 04:00 o 713.7900 h 714.9600 l 692.1500 c 712.8900 v 236564[ (provisional)]'."""
    out = []
    for line in text.splitlines():
        p = line.split()
        if len(p) < 13 or p[0] != ticker or p[3] != 'o':
            continue
        try:
            out.append((_epoch(p[1], p[2]), float(p[4]), float(p[6]), float(p[8]), float(p[10]), float(p[12])))
        except (ValueError, IndexError):
            continue
    return out


def read_store(market: Path, day: str, ticker: str, binary: Path | None = None) -> list[tuple] | None:
    """One day folder's minute bars of a ticker through osa_market --dump; None when the reader cannot answer."""
    binary = binary or osa_market_bin()
    if not (binary.is_file() and os.access(binary, os.X_OK)):
        return None
    var = Path(market).parent                       # osa_market --var V reads V/osa_market
    try:
        r = subprocess.run([str(binary), '--dump', ticker, '--minute', day, '--var', str(var)],
                           capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode != 0:
        return []                                   # no store for that day / the ticker not there: as the C++ skip
    return parse_dump(r.stdout, ticker)


def read_feed(data: Path, day: str, ticker: str) -> list[tuple]:
    """The feeder's own lines for that day (the fallback when osa_market is not built): last line of a minute wins."""
    f = Path(data) / 'market' / 'feed' / day / 'bars.jsonl'
    got = {}
    try:
        with open(f, encoding='utf-8') as fh:
            for line in fh:
                if f'"{ticker}"' not in line:
                    continue
                try:
                    j = json.loads(line)
                except ValueError:
                    continue
                if j.get('k') == 'm' and j.get('s') == ticker and isinstance(j.get('ts'), (int, float)):
                    got[int(j['ts'])] = (int(j['ts']), float(j['o']), float(j['h']), float(j['l']), float(j['c']),
                                         float(j['v']))
    except OSError:
        return []
    return [got[k] for k in sorted(got)]


def bucket(bars: list[tuple], now_s: float) -> pd.DataFrame:
    """Closed 5 minute bars, 04:00-20:00 ET (quick_bars): a bucket still forming (start + 300 > now) is left out; the
    first minute opens it, then high = max, low = min, close = the last, volume summed, in the order read."""
    buckets: dict = {}
    for ts, o, h, l, c, v in bars:
        ts = ts // 1000000 if ts > 100000000000 else ts
        k = ts - ts % 300
        if k + 300 > now_s:
            continue
        t = pd.Timestamp(k, unit='s', tz='UTC').tz_convert(ET)
        minute = t.hour * 60 + t.minute
        if minute < 240 or minute >= 1200:
            continue
        x = buckets.get(k)
        if x is None:
            buckets[k] = [o, h, l, c, v]
        else:
            x[1], x[2], x[3], x[4] = max(x[1], h), min(x[2], l), c, x[4] + v
    keys = sorted(buckets)
    idx = pd.DatetimeIndex(pd.to_datetime(keys, unit='s', utc=True).tz_convert(ET), name='Datetime')
    return pd.DataFrame({'Open': [buckets[k][0] for k in keys], 'High': [buckets[k][1] for k in keys],
                         'Low': [buckets[k][2] for k in keys], 'Close': [buckets[k][3] for k in keys],
                         'Volume': [buckets[k][4] for k in keys]}, index=idx)


def quick_bars(market: Path, data: Path, ticker: str, now_s: float, days: int = DAYS, binary: Path | None = None):
    folders = sorted(p.name for p in (Path(market) / 'minute').iterdir() if p.is_dir()) \
        if (Path(market) / 'minute').is_dir() else []
    folders = folders[-days:]
    rows = []
    for d in folders:
        got = read_store(Path(market), d, ticker, binary)
        if got is None:
            got = read_feed(data, d, ticker)
        rows.extend(got)
    return bucket(rows, now_s)


def quick_charts(data: Path, market: Path | None = None, now_s: float | None = None, dpi: int = 110,
                 binary: Path | None = None, out=sys.stdout) -> int:
    from . import trade_chart
    data = Path(data)
    market = Path(market) if market else data / 'var' / 'osa_market'
    now_s = time.time() if now_s is None else float(now_s)
    charts = data / 'screeners' / 'sip' / 'reports' / 'charts'
    var = data / 'var' / 'osa_sip_run_cpp'
    now = pd.Timestamp(int(now_s), unit='s', tz='UTC').tz_convert(ET)
    today = now.normalize()
    drawn = failed = 0
    files = sorted(var.glob(CHART_ROWS + '*.json')) if var.is_dir() else []
    for f in files:
        try:
            j = json.loads(f.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            continue
        if not isinstance(j, dict) or 'charts' not in j:
            continue
        phase = j.get('phase') or None
        for c in j['charts']:
            row = dict(c.get('row') or {})
            t, name, full = row.get('Ticker', ''), c.get('name', ''), c.get('full', '')
            if not t or not name:
                continue
            b = quick_bars(market, data, t, now_s, binary=binary)
            if b.empty or b.index[-1].normalize() != today:
                failed += 1
                continue
            try:
                charts.mkdir(parents=True, exist_ok=True)
                ok = trade_chart.trade_chart(row, b, now, phase, charts / name, charts / full, dpi)
            except Exception as error:  # noqa: BLE001 - one chart never stops the refresh
                print(f"{t}: chart failed: {type(error).__name__}: {error}", file=sys.stderr)
                ok = False
            if ok:
                drawn += 1
            else:
                failed += 1
    print(f"quick charts: {drawn} drawn, {failed} without today's bars", file=out)
    return 0 if drawn > 0 else 3


# ---- the rows file the full run writes (pipeline.write_daytrade_charts)

def _plain(v):
    try:
        import numpy as np
        if isinstance(v, np.generic):
            v = v.item()
    except ImportError:
        pass
    if isinstance(v, float) and v != v:
        return None
    if isinstance(v, (str, int, float, bool)) or v is None:
        return v
    if isinstance(v, (list, tuple)):
        return [_plain(x) for x in v]
    if isinstance(v, dict):
        return {str(k): _plain(x) for k, x in v.items() if not str(k).startswith('_')}
    if isinstance(v, (pd.Timestamp, datetime.datetime, datetime.date)):
        return v.isoformat()
    return str(v)


def chart_row(row: dict) -> dict:
    """A pick row as JSON (the run's private '_' keys, such as its bars frame, left out)."""
    return {str(k): _plain(v) for k, v in row.items() if not str(k).startswith('_')}


def write_rows(data: Path, phase: str | None, stamp: str, now, charts: list[dict]) -> Path | None:
    """var/osa_sip_run_cpp/chart_rows_<phase|day>.json: {phase, stamp, day (YYYYMMDD), charts [{name, full, row}]}."""
    if not charts:
        return None
    t = pd.Timestamp(now)
    t = t.tz_localize(ET) if t.tzinfo is None else t.tz_convert(ET)
    var = Path(data) / 'var' / 'osa_sip_run_cpp'
    var.mkdir(parents=True, exist_ok=True)
    f = var / f"{CHART_ROWS}{phase or 'day'}.json"
    tmp = f.with_suffix('.json.tmp')
    tmp.write_text(json.dumps({'phase': phase or '', 'stamp': stamp, 'day': t.year * 10000 + t.month * 100 + t.day,
                               'charts': charts}) + '\n', encoding='utf-8')
    os.replace(tmp, f)
    return f


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog='python3 -m osa_sip.quick_charts',
                                 description='Redraw the last full SIP run\'s pick charts from the stored minute bars')
    ap.add_argument('--data', type=Path, default=Path(os.environ.get('OSA_DATA') or '~/osa_data').expanduser())
    ap.add_argument('--market', type=Path, help='the bar store root (default <data>/var/osa_market)')
    ap.add_argument('--now', type=float, help='epoch seconds (default now)')
    ap.add_argument('--dpi', type=int, default=110)
    a = ap.parse_args(argv)
    return quick_charts(a.data, a.market, a.now, a.dpi)


if __name__ == '__main__':
    raise SystemExit(main())
