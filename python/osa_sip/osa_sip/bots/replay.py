# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The bot toolkit replay (shadow only): the level map of each day built as the 09:20 refresh would have (the sessions
before it + its pre-market; no options: past open interest is not kept), then the shadow engine over that day's 1
minute bars. Reports the rests, fills, win rate, P&L at the engine's size ($2,000), the worst trade and the worst day,
per regime (the regime tag at the fill), per day, per level type, and the trapped stops.

    python -m osa_sip.bots.replay --from 2026-11-02 --to 2026-11-06 --cache DIR --out DIR [--data ~/osa_data]

The bars are fetched once (Alpaca SIP, one request per day) into --cache (bars.json) and read from there after.
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
from pathlib import Path

from . import levels as LV
from . import shadow as SH


def _dump_m1(m1: dict) -> dict:
    return {tk: {str(d): [{**r, 'ts': r['ts'].isoformat()} for r in rows] for d, rows in per.items()}
            for tk, per in m1.items()}


def _load_m1(doc: dict) -> dict:
    return {tk: {datetime.date.fromisoformat(d): [{**r, 'ts': datetime.datetime.fromisoformat(r['ts'])} for r in rows]
                 for d, rows in per.items()} for tk, per in doc.items()}


def load_bars(cache: Path, tickers: list, start: datetime.date, end: datetime.date) -> tuple[dict, dict]:
    f = cache / 'bars.json'
    if f.exists():
        doc = json.loads(f.read_text())
        if set(tickers) <= set(doc.get('tickers', [])) and doc.get('start') <= str(start) and doc.get('end') >= str(end):
            daily = {tk: [{**r, 'date': datetime.date.fromisoformat(r['date'])} for r in rows]
                     for tk, rows in doc['daily'].items()}
            return _load_m1(doc['m1']), daily
    m1 = LV.fetch_m1(tickers, start, end)
    daily = LV.fetch_daily(tickers, end, days=(end - start).days + 45)
    cache.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps({'tickers': tickers, 'start': str(start), 'end': str(end), 'm1': _dump_m1(m1),
                             'daily': {tk: [{**r, 'date': str(r['date'])} for r in rows] for tk, rows in daily.items()}}))
    return m1, daily


def day_map(tickers: list, inverse: set, m1: dict, daily: dict, day: datetime.date, lookback: int = 5) -> dict:
    """The map as the 09:20 refresh of `day` would have built it (no options)."""
    seen = {tk: {d: (rows if d < day else LV.pre(rows)) for d, rows in per.items() if d <= day}
            for tk, per in m1.items()}
    doc = LV.build(tickers, seen, daily, day, None, inverse, lookback,
                   datetime.datetime.combine(day, datetime.time(9, 20), LV.ET))
    spy = seen.get('SPY') or {}
    prior = sorted(d for d in spy if d < day and LV.rth(spy[d]))
    if prior:
        doc['spy'] = {'pdc': LV.rth(spy[prior[-1]])[-1]['c']}
    return doc


def run_day(doc: dict, m1: dict, day: datetime.date, params: SH.Params | None = None) -> tuple[list, SH.Engine]:
    eng = SH.Engine(doc, params)
    per = {tk: m1[tk][day] for tk in list(doc['tickers']) + ['SPY'] if tk in m1 and day in m1[tk]}
    out = []
    for ts, rows in SH.minutes(per, datetime.datetime.combine(day, datetime.time(4, 0)),
                               datetime.datetime.combine(day, datetime.time(16, 0))):
        out += eng.feed_minute(ts, rows)
    return out, eng


def _table(title: str, groups: dict, rests: dict | None = None) -> list:
    L = [f"\n### {title}\n", '| group | rests | fills | wins | win % | P&L | avg | worst trade | best trade |',
         '|---|---|---|---|---|---|---|---|---|']
    for k in sorted(groups):
        s = SH.summarize(groups[k])
        L.append(f"| {k} | {(rests or {}).get(k, '')} | {s['n']} | {s['wins']} | "
                 f"{'' if s['win_pct'] is None else s['win_pct']} | {s['pnl']:+.2f} | "
                 f"{'' if s['avg'] is None else format(s['avg'], '+.2f')} | {'' if s['worst'] is None else s['worst']} | "
                 f"{'' if s['best'] is None else s['best']} |")
    return L


def report(records: list, trades: list) -> tuple[str, dict]:
    rests = [r for e, r in records if e == SH.EVENT and r['stage'] == 'rest']
    fills = [r for e, r in records if e == SH.EVENT and r['stage'] == 'fill']
    trapped = [r for e, r in records if e == SH.EVENT and r['stage'] == 'trapped']
    syncs = [r for e, r in records if e == SH.SYNC_EVENT]
    by = lambda key: {k: [t for t in trades if key(t) == k] for k in {key(t) for t in trades}}  # noqa: E731
    days = by(lambda t: t['fill_at'][:10])
    worst_day = min(((k, sum(t['pnl'] for t in v)) for k, v in days.items()), key=lambda kv: kv[1], default=None)
    tot = SH.summarize(trades)
    rest_by_day = {}
    for r in rests:
        rest_by_day[r['at'][:10]] = rest_by_day.get(r['at'][:10], 0) + 1
    L = ['## Bot toolkit shadow replay', '',
         f"Rests {len(rests)}, fills {len(fills)} ({100 * len(fills) / len(rests):.0f}% of rests), closed "
         f"{tot['n']}, wins {tot['wins']} ({tot['win_pct']}%), P&L {tot['pnl']:+.2f}, worst trade {tot['worst']}, "
         f"worst day {worst_day[0]} {worst_day[1]:+.2f}, trapped stops {len(trapped)}, group syncs "
         f"{sum(1 for s in syncs if s['side'] == 'low')} low / {sum(1 for s in syncs if s['side'] == 'high')} high"
         if rests and trades else f"Rests {len(rests)}, fills {len(fills)}, no closed trades"]
    L += _table('By regime at the fill', by(lambda t: t.get('regime_at_fill') or 'unknown'))
    L += _table('By day', days, rest_by_day)
    L += _table('By level type (the merged level\'s first type)', by(lambda t: t['types'][0]))
    L += _table('By exit', by(lambda t: t['why']))
    L += _table('By window at the fill', by(lambda t: SH.live.clock(datetime.datetime.fromisoformat(t['fill_at']))['window']))
    L += _table('Group low sync in the 5 minutes before the fill',
                by(lambda t: 'sync<=5m' if _sync_before(t, syncs) else 'no sync'))
    worst = sorted(trades, key=lambda t: t['pnl'])[:5]
    L += ['\n### Worst 5 trades\n', '| ticker | level | fill at | fill | exit | why | P&L | regime |', '|---|---|---|---|---|---|---|---|']
    L += [f"| {t['ticker']} | {t['key']} | {t['fill_at'][:16]} | {t['fill']} | {t['exit']} | {t['why']} | "
          f"{t['pnl']:+.2f} | {t.get('regime_at_fill')} |" for t in worst]
    summary = {'total': tot, 'rests': len(rests), 'fills': len(fills), 'trapped': len(trapped),
               'worst_day': worst_day,
               'by_regime': {k: SH.summarize(v) for k, v in by(lambda t: t.get('regime_at_fill') or 'unknown').items()},
               'by_day': {k: SH.summarize(v) for k, v in days.items()}}
    return '\n'.join(L) + '\n', summary


def _sync_before(t: dict, syncs: list) -> bool:
    at = datetime.datetime.fromisoformat(t['fill_at'])
    return any(s['side'] == 'low' and 0 <= (at - datetime.datetime.fromisoformat(s['at'])).total_seconds() <= 360
               for s in syncs)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog='python -m osa_sip.bots.replay', description='Bot toolkit shadow replay')
    ap.add_argument('--from', dest='start', required=True)
    ap.add_argument('--to', dest='end', required=True)
    ap.add_argument('--data', type=Path, default=Path(os.environ.get('OSA_DATA') or '~/osa_data').expanduser(),
                    help='the group (premium + 3x ETF lists) is read here')
    ap.add_argument('--tickers', help='comma list instead of the group')
    ap.add_argument('--cache', type=Path, required=True)
    ap.add_argument('--out', type=Path, required=True)
    ap.add_argument('--lookback', type=int, default=5)
    ap.add_argument('--size', type=float, default=2000.0)
    ap.add_argument('--stop-mult', type=float, default=1.0, help='x the p75 sweep depth for the stop (variants)')
    ap.add_argument('--exit-cents', type=float, default=20.0, help='sell this many cents under VWAP (variants)')
    a = ap.parse_args(argv)
    start, end = datetime.date.fromisoformat(a.start), datetime.date.fromisoformat(a.end)
    tickers, inverse = LV.group(a.data)
    if a.tickers:
        tickers = [x.strip().upper() for x in a.tickers.split(',') if x.strip()]
    fetch_from = start - datetime.timedelta(days=int(a.lookback * 1.6) + 4)
    m1, daily = load_bars(a.cache, sorted(set(tickers) | {'SPY'}), fetch_from, end)
    params = SH.Params(size_usd=a.size, stop_mult=a.stop_mult, exit_vwap_cents=a.exit_cents)
    records, trades, maps = [], [], {}
    d = start
    while d <= end:
        if d.weekday() < 5 and any(d in per for per in m1.values()):
            doc = day_map(tickers, inverse, m1, daily, d, a.lookback)
            maps[str(d)] = doc
            rec, eng = run_day(doc, m1, d, params)
            records += rec
            trades += eng.trades
        d += datetime.timedelta(days=1)
    text, summary = report(records, trades)
    a.out.mkdir(parents=True, exist_ok=True)
    (a.out / 'replay.md').write_text(text)
    (a.out / 'replay.json').write_text(json.dumps({'summary': summary, 'tickers': tickers,
                                                   'inverse': sorted(inverse)}, indent=1, default=str))
    with open(a.out / 'records.jsonl', 'w') as f:
        for e, r in records:
            f.write(json.dumps({'event': e, **r}, default=str) + '\n')
    (a.out / 'maps.json').write_text(json.dumps(maps, indent=1, default=str))
    print(text)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
