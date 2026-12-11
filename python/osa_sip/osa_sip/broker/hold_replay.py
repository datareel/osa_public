# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Replay of the hold trader (docs/automation/osa_hold_trader.md): the model's top 10 plans of past days traded in a fresh virtual
account on the days' 5 minute bars, with the cycles and stop watch passes the hold manager would run, so the
trader's own fills and results can be set beside the plan book's assumed fills.

  osa_hold_trader.sh replay --model tam|fam --from YYYY-MM-DD [--to YYYY-MM-DD] [--out DIR] [--core NAME]
                            [--bars-file FILE]

Reads (never writes) the core's plan book (screeners/<model>/reports/<model>_plans.json: levels are fixed at
issue and every close carries its time, so a plan is known as of each cycle), fetches the 5 minute bars once
(cached in DIR/bars.json, {ticker: [[ISO ET, open, high, low, close, volume], ...]}; Yahoo keeps about 60 days), or
reads them from --bars-file (the same format), and writes everything under DIR (default a new temp folder):
the replay's own data root (trading/<api>/virtual/hold_<model>/ book, ledgers and account), results.csv,
results.json and summary.txt. start_day is the replay's first day. osa_prod's cpp/bin/osa_hold_trader replay is
the C++ twin: the same files byte for byte on the same plan book and bars file
(osa_prod automate/tests/run_osa_hold_trader_tests.sh).
"""

from __future__ import annotations

import dataclasses
import datetime
import json
import tempfile
from pathlib import Path

from .hold import (BAR, CLOSE, OPEN, HoldPaths, HoldTrader, hhmm, load_plans, make_broker, naive_et)

CYCLE_EVERY = {'tam': datetime.timedelta(minutes=15), 'fam': datetime.timedelta(minutes=60)}


def trading_days(first: datetime.date, last: datetime.date) -> list[datetime.date]:
    import sys
    hold = Path(__file__).resolve().parents[3] / 'osa_hold'
    if str(hold) not in sys.path:
        sys.path.insert(0, str(hold))
    from osa_hold.market_days import is_trading_day
    out, d = [], first
    while d <= last:
        if is_trading_day(d):
            out.append(d)
        d += datetime.timedelta(days=1)
    return out


def schedule(model: str, day: datetime.date, settings) -> list[tuple[datetime.datetime, str]]:
    """[(time, 'cycle' | 'stops')] of one day: the cycles from entry_at every 15 min (TAM) / hourly (FAM) to
    cycle_until, and (TAM) a stop watch pass every 5 minutes from 09:35 to 15:55; FAM's Friday stop check rides
    the cycle at fam_stop_at."""
    out = []
    t = datetime.datetime.combine(day, hhmm(settings.entry_at))
    end = datetime.datetime.combine(day, hhmm(settings.cycle_until))
    while t <= end:
        out.append((t + datetime.timedelta(seconds=20), 'cycle'))
        t += CYCLE_EVERY[model]
    if model == 'fam':
        out.append((datetime.datetime.combine(day, hhmm(settings.fam_stop_at)) + datetime.timedelta(seconds=40),
                    'stops'))
    else:
        t = datetime.datetime.combine(day, datetime.time(9, 35))
        while t < datetime.datetime.combine(day, CLOSE):
            out.append((t + datetime.timedelta(seconds=10), 'stops'))
            t += BAR
    return sorted(out)


def bars_rows(frame) -> list:
    """5 minute bars -> [[naive ET ISO, open, high, low, close, volume], ...]."""
    if frame is None or getattr(frame, 'empty', True):
        return []
    idx = frame.index
    if idx.tz is not None:
        idx = idx.tz_convert('America/New_York').tz_localize(None)
    return [[t.isoformat(), float(r['Open']), float(r['High']), float(r['Low']), float(r['Close']),
             float(r['Volume'])] for t, (_, r) in zip(idx, frame.iterrows())]


def rows_frame(rows):
    """The reverse of bars_rows: a naive US Eastern 5 minute frame (None when there are no rows)."""
    import pandas as pd
    if not rows:
        return None
    return pd.DataFrame({'Open': [r[1] for r in rows], 'High': [r[2] for r in rows], 'Low': [r[3] for r in rows],
                         'Close': [r[4] for r in rows], 'Volume': [r[5] for r in rows]},
                        index=pd.DatetimeIndex([pd.Timestamp(r[0]) for r in rows]))


def read_bars_file(path: Path) -> dict:
    return {t: rows_frame(rows) for t, rows in json.loads(Path(path).read_text()).items()}


def fetch_bars(tickers, first: datetime.date, cache: Path, provider=None) -> dict:
    """{ticker: 5 minute bars} from the cache file, the missing ones downloaded once."""
    have = json.loads(cache.read_text()) if cache.exists() else {}
    want = [t for t in tickers if t not in have]
    if want:
        if provider is None:
            import sys
            py = Path(__file__).resolve().parents[3]
            if str(py) not in sys.path:
                sys.path.insert(0, str(py))
            from get_market_data.yfinance.provider import YahooProvider
            provider = YahooProvider(request_delay=1.0)
        got = provider.history_many(want, interval='5m', start=first - datetime.timedelta(days=3))
        for t in want:
            have[t] = bars_rows(got.get(t))
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps(have))
    return {t: rows_frame(have.get(t)) for t in tickers}


def replay(model: str, plans: list[dict], first: datetime.date, last: datetime.date, out: Path, settings,
           bars: dict, core: str = 'main', api: str = 'webull') -> tuple[HoldTrader, list[dict]]:
    """Run the days; returns (the trader, its results)."""
    import pandas as pd
    settings = dataclasses.replace(settings, start_day=first.isoformat())
    root = out / 'data'
    paths = HoldPaths(root, model, 'virtual', api, production=True)
    clock_t = [datetime.datetime.combine(first, OPEN)]
    clock = lambda: clock_t[0]      # noqa: E731

    naive = {}
    for sym, b in bars.items():
        if b is None or getattr(b, 'empty', True):
            continue
        b = b.copy()
        if b.index.tz is not None:
            b.index = b.index.tz_convert('America/New_York').tz_localize(None)
        naive[sym] = b.sort_index()

    def bars_until(symbol):          # the bars that exist at the clock's time (no look-ahead)
        b = naive.get(symbol)
        if b is None:
            return pd.DataFrame()
        return b.iloc[:b.index.searchsorted(clock_t[0])]

    broker = make_broker('virtual', paths, settings, core, bars=bars_until, clock=clock)
    trader = HoldTrader(model, paths, settings, broker, bars=bars_until, clock=clock, core=core,
                        plans=lambda: plans)
    for day in trading_days(first, last):
        for t, kind in schedule(model, day, settings):
            clock_t[0] = t
            trader._bars.clear()
            broker._bars.clear()
            if kind == 'cycle':
                trader.cycle(t)
            else:
                trader.stops(t)
    end = datetime.datetime.combine(last, CLOSE) + datetime.timedelta(minutes=5)
    clock_t[0] = end
    trader._bars.clear()
    broker._bars.clear()
    rows = trader.results({p['id']: p for p in plans}, end)
    return trader, rows


def summarize(model: str, rows: list[dict], trader: HoldTrader) -> str:
    taken = [r for r in rows if r['invested']]
    cash = trader.broker.cash_balances()
    held = trader.broker.positions()
    open_value = sum(r['open_value'] or 0 for r in rows)
    equity = cash['settled'] + (cash['unsettled'] or 0) + open_value
    start = trader.s.virtual_cash
    lines = [f"hold replay {model}: {len(rows)} plans taken, {len(taken)} with fills, "
             f"{sum(1 for r in rows if r['status'] == 'closed')} closed",
             f"virtual account: settled {cash['settled']:.2f}, unsettled {cash['unsettled']:.2f}, "
             f"held {', '.join(f'{k} {v}' for k, v in sorted(held.items())) or '-'}",
             f"equity {equity:.2f} ({equity - start:+.2f}, {(equity / start - 1) * 100:+.2f}%): realized "
             f"{sum(r['realized'] for r in rows):.2f}, open positions marked at {open_value:.2f}"]
    for r in rows:
        lines.append(f"  {r['ticker']:<6} {r['status']:<8} inv {r['invested']:>9.2f} real {r['realized']:>8.2f} "
                     f"open {r['open_value'] if r['open_value'] is not None else '-':>9} "
                     f"res {r['result_pct'] if r['result_pct'] is not None else '-':>7}% "
                     f"plan {r['plan_result_pct'] if r['plan_result_pct'] is not None else '-':>7}% "
                     f"({r['plan_status']}) {r['close_reason'][:50]}")
    return '\n'.join(lines) + '\n'


def main(args, core, settings, out) -> int:
    first = datetime.date.fromisoformat(args.first) if args.first else None
    if first is None:
        out.write("ERROR: replay needs --from YYYY-MM-DD\n")
        return 64
    last = datetime.date.fromisoformat(args.last) if args.last else datetime.date.today()
    folder = args.out or Path(tempfile.mkdtemp(prefix=f'hold_replay_{args.model}_'))
    folder.mkdir(parents=True, exist_ok=True)
    root = Path(core.root)
    plans = load_plans(root / 'screeners' / args.model / 'reports' / f'{args.model}_plans.json')
    start = datetime.datetime.combine(first, datetime.time(0, 0))
    plans = [p for p in plans if naive_et(p['issued']) >= start - datetime.timedelta(days=1)]
    if args.bars_file is not None:
        bars = read_bars_file(args.bars_file)
    else:
        bars = fetch_bars(sorted({p['product'] for p in plans}), first, folder / 'bars.json')
    trader, rows = replay(args.model, plans, first, last, folder, settings, bars, core.name, args.api)
    import csv
    if rows:
        with open(folder / 'results.csv', 'w', newline='') as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0]))
            w.writeheader()
            w.writerows(rows)
    (folder / 'results.json').write_text(json.dumps(rows, indent=1, default=str))
    text = summarize(args.model, rows, trader)
    (folder / 'summary.txt').write_text(text)
    out.write(text + f"written: {folder}\n")
    return 0
