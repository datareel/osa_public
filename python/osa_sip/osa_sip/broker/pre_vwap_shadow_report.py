# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The pre-market VWAP hold shadow report (list_runner_pre_vwap 'shadow', broker/pre_vwap_shadow.py): each ticker's
shadow records of a day replayed on that day's 1 minute bars with the runner HOD exits, the P&L per entry and the
day's total.

    python -m osa_sip.broker.pre_vwap_shadow_report --day YYYY-MM-DD [--mode paper] [--api webull] [--data DIR]
                                                    [--placeable-only] [--no-fetch] [--json]

Replay (the item 12 study's, grpB gB12): a record's buy fills when a minute bar of the 5 minutes from the record's
time trades at or under its entry (at the lower of the entry and that bar's open); no fill = the ticker's next record
(an update) is tried, at most one trade a ticker a day. From the next minute: the stop first (at the lower of the stop
and the bar's open), then the target (at the target, or the open when it gapped over), the time stop (time_stop_min
after the fill, out at the open of the first bar at or after it), else the last bar's close. P&L at the record's
shares, and at NORM dollars a trade for comparing with the study.

Bars, first found: $OSA_DATA/patterns/candles/<day>/<SYM>_1m.csv.gz, the shared bar cache
($OSA_DATA/var/osa_sip/cache/bars1m/<day>/<SYM>.json), else Alpaca SIP minute bars (osa_news.bars, keys from the
environment; --no-fetch skips it). Read only: writes nothing.
"""
from __future__ import annotations

import argparse
import datetime
import gzip
import json
import os
import sys
from pathlib import Path

import pandas as pd

from . import pre_vwap_shadow as pvs

ET = 'America/New_York'
NORM = 2000.0
FILL_WINDOW_MIN = 5


def _et_naive(ts) -> pd.Timestamp:
    t = pd.Timestamp(ts)
    if t.tzinfo is not None:
        t = t.tz_convert(ET).tz_localize(None)
    return t


def frame_of(rows: list) -> pd.DataFrame:
    """[{t, o, h, l, c, v}, ...] (the bar cache / Alpaca shape) as an ET naive minute frame."""
    if not rows:
        return pd.DataFrame(columns=['Open', 'High', 'Low', 'Close', 'Volume'])
    df = pd.DataFrame(rows)
    idx = pd.to_datetime(df['t'], utc=True).dt.tz_convert(ET).dt.tz_localize(None)
    out = pd.DataFrame({'Open': df['o'].astype(float).values, 'High': df['h'].astype(float).values,
                        'Low': df['l'].astype(float).values, 'Close': df['c'].astype(float).values,
                        'Volume': df.get('v', pd.Series(0, index=df.index)).astype(float).values},
                       index=pd.DatetimeIndex(idx))
    return out.sort_index()


def load_bars(data: Path, day: str, symbol: str, fetch: bool = True) -> tuple[pd.DataFrame | None, str]:
    """(the day's 1 minute bars, their source) or (None, 'none')."""
    p = Path(data) / 'patterns' / 'candles' / day / f"{symbol}_1m.csv.gz"
    if p.is_file():
        try:
            with gzip.open(p, 'rt') as h:
                df = pd.read_csv(h)
            idx = pd.to_datetime(df['Datetime'], utc=True).dt.tz_convert(ET).dt.tz_localize(None)
            out = df[['Open', 'High', 'Low', 'Close', 'Volume']].astype(float)
            out.index = pd.DatetimeIndex(idx)
            if len(out):
                return out.sort_index(), 'candles'
        except (OSError, ValueError, KeyError):
            pass
    try:
        from .. import bar_cache
        rows = bar_cache.read(data, day, symbol)
    except Exception:                       # noqa: BLE001
        rows = []
    if rows:
        return frame_of(rows), 'bar_cache'
    if fetch:
        try:
            py = Path(__file__).resolve().parents[3]
            for x in (str(py), str(py / 'osa_news')):
                if x not in sys.path:
                    sys.path.insert(0, x)
            from osa_news import bars as B
            d = datetime.date.fromisoformat(day)
            start = pd.Timestamp(datetime.datetime.combine(d, datetime.time(4, 0))).tz_localize(ET).to_pydatetime()
            end = pd.Timestamp(datetime.datetime.combine(d, datetime.time(20, 0))).tz_localize(ET).to_pydatetime()
            got = B.alpaca_bars_many([symbol], start, end, feed='sip', timeout=20) or {}
            if got.get(symbol):
                return frame_of(got[symbol]), 'alpaca'
        except Exception as error:          # noqa: BLE001 - never prints keys: the error class only
            print(f"{symbol}: Alpaca bars unavailable ({type(error).__name__})", file=sys.stderr)
    return None, 'none'


def replay_one(rec: dict, bars: pd.DataFrame) -> dict | None:
    """The trade of one record on minute bars, None when its buy does not fill in the FILL_WINDOW_MIN minutes."""
    entry, stop, target = float(rec['entry']), float(rec['stop']), rec.get('target')
    target = float(target) if target is not None else None
    t0 = _et_naive(rec['time'])
    win = bars[(bars.index >= t0) & (bars.index < t0 + pd.Timedelta(minutes=FILL_WINDOW_MIN))]
    fill = next(((m, min(entry, float(b['Open']))) for m, b in win.iterrows() if float(b['Low']) <= entry), None)
    if fill is None:
        return None
    at, price = fill
    minutes = float(rec.get('time_stop_min') or 0)
    end = at + pd.Timedelta(minutes=minutes) if minutes > 0 else None
    after = bars[bars.index > at]
    out, why, out_at = None, '', None
    for m, b in after.iterrows():
        if end is not None and m >= end:
            out, why, out_at = float(b['Open']), 'time stop', m
            break
        if float(b['Low']) <= stop:
            out, why, out_at = min(stop, float(b['Open'])), 'stop', m
            break
        if target is not None and float(b['High']) >= target:
            out, why, out_at = max(target, float(b['Open'])), 'target', m
            break
    if out is None:
        if after.empty:
            out, why, out_at = price, 'no bars after the fill', at
        else:
            out, why, out_at = float(after['Close'].iloc[-1]), 'last bar', after.index[-1]
    shares = int(rec.get('shares') or 0)
    return {'fill_time': str(at), 'fill': round(price, 4), 'exit_time': str(out_at), 'exit': round(out, 4), 'why': why,
            'shares': shares, 'pnl': round(shares * (out - price), 2), 'pct': round((out / price - 1) * 100, 2),
            'pnl_norm': round(NORM * (out / price - 1), 2)}


def replay_day(records: list[dict], bars_for, placeable_only: bool = False) -> dict:
    """{'rows': [one per ticker], 'total', 'total_norm', 'trades'}; bars_for(symbol) -> (frame or None, source)."""
    by = {}
    for r in sorted(records, key=lambda r: str(r.get('time'))):
        if r.get('entry') is None or r.get('stop') is None:
            continue
        if placeable_only and not r.get('would_place'):
            continue
        by.setdefault(r['ticker'], []).append(r)
    rows = []
    for ticker, recs in sorted(by.items(), key=lambda kv: str(kv[1][0].get('time'))):
        bars, source = bars_for(ticker)
        base = {'ticker': ticker, 'first_time': recs[0].get('time'), 'records': len(recs), 'bars': source,
                'would_refuse': recs[0].get('would_refuse') or {}}
        if bars is None or bars.empty:
            rows.append({**base, 'result': 'no bars'})
            continue
        trade = None
        for r in recs:
            trade = replay_one(r, bars)
            if trade:
                rows.append({**base, 'result': 'filled', 'time': r.get('time'), 'kind': r.get('kind'),
                             'entry': r['entry'], 'stop': r['stop'], 'target': r.get('target'), **trade})
                break
        if trade is None:
            rows.append({**base, 'result': 'no fill', 'entry': recs[-1]['entry']})
    filled = [r for r in rows if r['result'] == 'filled']
    return {'rows': rows, 'trades': len(filled), 'total': round(sum(r['pnl'] for r in filled), 2),
            'total_norm': round(sum(r['pnl_norm'] for r in filled), 2),
            'wins': sum(1 for r in filled if r['pnl_norm'] > 0)}


def render(day: str, path: Path, out: dict) -> str:
    lines = [f"Pre-market VWAP hold shadow {day}: {path}"]
    if not out['rows']:
        lines.append('  no shadow records')
    for r in out['rows']:
        gates = ', '.join(r.get('would_refuse') or {}) or '-'
        if r['result'] == 'filled':
            lines.append(f"  {r['ticker']:<6} {str(r['time'])[11:16]} {r['kind']:<6} buy {r['fill']:<8g} stop "
                         f"{r['stop']:<8g} tgt {r['target']!s:<8} out {r['exit']:<8g} {r['why']:<10} "
                         f"{r['shares']:>6} sh  P&L {r['pnl']:>9.2f}  ({r['pct']:+.2f}%, ${NORM:,.0f}: "
                         f"{r['pnl_norm']:+.2f})  would refuse: {gates}  [{r['bars']}]")
        else:
            lines.append(f"  {r['ticker']:<6} {str(r['first_time'])[11:16]} {r['result']} ({r['records']} record(s), "
                         f"bars {r['bars']})  would refuse: {gates}")
    lines.append(f"  day total: {out['trades']} trade(s), {out['wins']} won, P&L {out['total']:.2f} at the "
                 f"recorded size, {out['total_norm']:+.2f} at ${NORM:,.0f} a trade")
    return '\n'.join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog='python -m osa_sip.broker.pre_vwap_shadow_report', description=__doc__.split('\n')[1])
    ap.add_argument('--day', required=True, help='YYYY-MM-DD')
    ap.add_argument('--mode', default='paper')
    ap.add_argument('--api', default='webull')
    ap.add_argument('--data', default=os.environ.get('OSA_DATA') or os.environ.get('OSAdata') or
                    str(Path.home() / 'osa_data'))
    ap.add_argument('--file', help='a shadow file to read instead of the mode\'s day file')
    ap.add_argument('--placeable-only', action='store_true', help='only records no other gate would have refused')
    ap.add_argument('--no-fetch', action='store_true', help='no Alpaca bars: local files only')
    ap.add_argument('--json', action='store_true')
    a = ap.parse_args(argv)
    from .settings import TradePaths
    data = Path(a.data)
    path = Path(a.file) if a.file else pvs.path_for(TradePaths(data, api=a.api), a.mode, a.day)
    records = pvs.read(path)
    out = replay_day(records, lambda s: load_bars(data, a.day, s, fetch=not a.no_fetch), a.placeable_only)
    print(json.dumps({'day': a.day, 'file': str(path), **out}, indent=1, default=str) if a.json
          else render(a.day, path, out))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
