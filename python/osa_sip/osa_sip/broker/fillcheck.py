# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Fill check: every fill the broker reported, held against the 5 minute bars around it. Read only: it reads
the ledgers and bars and writes its own CSV files; it never places, changes or cancels an order and never
touches the kill switch.

For each fill (a ledger 'status' whose filled quantity went up):
  - the bars from the bar the order went in on up to the cycle that saw the fill (the fill happened in
    between): their low and high, and whether the fill price is inside that range
  - a buy limit filled over its limit, or a sell limit under it (a real limit order never does that:
    CLRO 2026-10-27, a 5.03 sell limit filled at 4.70)
  - when the price first traded through the order's price (a buy limit: a low under it; a sell limit: a
    high over it; a stop: a low at or under it), and how many minutes after that bar the fill was seen
    (IOVA 2026-10-29: buys priced at 16.29 seen filled at 07:05, hours after the price went through)
  - the gap in dollars: what the fill cost against the order's own price (or the bar range)

Cycles run every 5 minutes, so a fill is seen up to a cycle after it happened: only a lag past LATE_MIN
counts as late.
"""

from __future__ import annotations

import datetime
import logging
from pathlib import Path

import pandas as pd

from ..storage import atomic_write_csv
from .ledger import Ledger
from .webull_client import _f

log = logging.getLogger('osa_sip.broker.fillcheck')

MARKET_TZ = 'America/New_York'
BAR = pd.Timedelta(minutes=5)
TICK = 0.005                    # half a cent: prices within it are the same price
LATE_MIN = 15.0                 # a fill seen this long after the bar it could first fill in is late
COLUMNS = ['Day', 'Mode', 'Ticker', 'Leg', 'Purpose', 'Side', 'Type', 'Session', 'Placed', 'Seen', 'Shares',
           'Order_Price', 'Fill_Price', 'Bar_Low', 'Bar_High', 'In_Range', 'Through_At', 'Minutes_Late',
           'Gap_Per_Share', 'Gap_Dollars', 'Suspect', 'Flags']


def fills(ledger: Ledger) -> list[dict]:
    """The fills in a day's ledger, one per increase of an order's filled quantity, with the order's own
    terms and the time it went in."""
    placed, done, out = {}, {}, []
    for r in ledger.records:
        if r['event'] == 'placed':
            i = r.get('intent') or {}
            placed[i.get('client_order_id')] = {**i, 'placed': r['time'],
                                                'prices': [(r['time'], i.get('limit_price'), i.get('stop_price'))]}
        elif r['event'] == 'replaced' and r.get('client_order_id') in placed:
            o = placed[r['client_order_id']]
            for k in ('limit_price', 'stop_price', 'quantity'):
                if r.get(k) is not None:
                    o[k] = r[k]
            # the price in force from here on: a stop raised at 12:55 is late only after 12:55 (HELE 11/04)
            o['prices'] = o['prices'] + [(r['time'], o.get('limit_price'), o.get('stop_price'))]
        elif r['event'] == 'status':
            cid = r.get('client_order_id')
            qty = float(r.get('filled_qty') or 0)
            if cid not in placed or qty <= done.get(cid, 0.0) + 1e-9 or not _f(r.get('filled_price')):
                continue
            out.append({**placed[cid], 'seen': r['time'], 'shares': qty - done.get(cid, 0.0),
                        'fill_price': float(r['filled_price'])})
            done[cid] = qty
    return out


def _eastern(bars: pd.DataFrame) -> pd.DataFrame:
    if bars is None or getattr(bars, 'empty', True):
        return pd.DataFrame()
    idx = pd.DatetimeIndex(bars.index)
    idx = idx.tz_convert(MARKET_TZ).tz_localize(None) if idx.tz is not None else idx
    return bars.set_axis(idx).sort_index()


def _price_at(fill: dict, when: pd.Timestamp, key: str):
    """The order's limit_price / stop_price in force at `when` (its replace events), else the final one."""
    value = _f(fill.get(key))
    history = fill.get('prices')
    if not history:
        return value
    for at, limit, stop in history:
        if pd.Timestamp(at) <= when:
            value = _f(limit if key == 'limit_price' else stop)
    return value


def check_fill(fill: dict, bars: pd.DataFrame) -> dict:
    """One fill against its bars (5 minute, US Eastern naive or tz aware). Returns the COLUMNS row (less
    Day and Mode)."""
    placed = pd.Timestamp(fill['placed'])
    seen = pd.Timestamp(fill['seen'])
    price, side, kind = fill['fill_price'], fill.get('side'), fill.get('order_type')
    limit, stop = _f(fill.get('limit_price')), _f(fill.get('stop_price'))
    order_price = limit if kind == 'LIMIT' else stop if kind == 'STOP_LOSS' else None
    row = {'Ticker': fill.get('ticker'), 'Leg': fill.get('leg'), 'Purpose': fill.get('purpose'), 'Side': side,
           'Type': kind, 'Session': fill.get('session'), 'Placed': str(placed)[11:19], 'Seen': str(seen)[11:19],
           'Shares': int(round(fill['shares'])), 'Order_Price': order_price, 'Fill_Price': price,
           'Bar_Low': None, 'Bar_High': None, 'In_Range': None, 'Through_At': '', 'Minutes_Late': None,
           'Gap_Per_Share': 0.0, 'Gap_Dollars': 0.0, 'Suspect': False, 'Flags': ''}
    flags, gap = [], 0.0
    bad = +1 if side == 'BUY' else -1           # a higher price is worse for a buy, a lower one for a sell
    if kind == 'LIMIT' and limit is not None and bad * (price - limit) > TICK:
        flags.append(f"{'over the buy' if side == 'BUY' else 'under the sell'} limit {limit:.2f}")
        gap = abs(price - limit)
    b = _eastern(bars)
    window = b[(b.index >= placed.floor('5min')) & (b.index < seen)] if not b.empty else b
    if not b.empty and window.empty:            # seen in the bar it went in on
        window = b[(b.index >= placed.floor('5min')) & (b.index <= seen.floor('5min'))]
    if not window.empty:
        lo, hi = float(window['Low'].min()), float(window['High'].max())
        row.update(Bar_Low=round(lo, 4), Bar_High=round(hi, 4), In_Range=lo - TICK <= price <= hi + TICK)
        if not row['In_Range']:
            off = lo - price if price < lo else price - hi
            flags.append(f"{'under' if price < lo else 'over'} the bars' range {lo:.2f}-{hi:.2f}")
            if bad * (price - (lo if price < lo else hi)) > 0:  # outside on the bad side only costs money
                gap = max(gap, off)
        # each bar against the price in force by the end of that bar (a replace moves the order's price)
        key = 'limit_price' if kind == 'LIMIT' else 'stop_price' if kind == 'STOP_LOSS' else None
        ends = [min(ts + BAR, seen) for ts in window.index]
        at = [_price_at(fill, end, key) if key else None for end in ends]
        if kind == 'LIMIT' and limit is not None:
            hit = [p is not None and (lo_ < p - 1e-9 if side == 'BUY' else hi_ > p + 1e-9)
                   for p, lo_, hi_ in zip(at, window['Low'], window['High'])]
        elif kind == 'STOP_LOSS' and stop is not None:
            hit = [p is not None and lo_ <= p + 1e-9 for p, lo_ in zip(at, window['Low'])]
        else:
            hit = [True] + [False] * (len(window) - 1)
        through = window[hit]
        if through.empty:
            reached = True
            if kind == 'LIMIT' and limit is not None:
                reached = any(p is not None and (lo_ <= p + TICK if side == 'BUY' else hi_ >= p - TICK)
                              for p, lo_, hi_ in zip(at, window['Low'], window['High']))
            if not reached:
                flags.append('filled although the bars never reached its price')
        else:
            first = through.index[0]
            late = max(0.0, (seen - (first + BAR)).total_seconds() / 60)
            row.update(Through_At=str(first)[11:16], Minutes_Late=round(late, 1))
            if late > LATE_MIN:
                flags.append(f"seen {late:.0f} min after the price went through")
    else:
        flags.append('no bars')
    row.update(Gap_Per_Share=round(gap, 4), Gap_Dollars=round(gap * row['Shares'], 2),
               Suspect=any(f != 'no bars' for f in flags), Flags='; '.join(flags))
    return row


def check_day(ledger_file: Path, mode: str, fetch) -> list[dict]:
    """Every fill of one day's ledger, checked. fetch(symbol) -> 5 minute bars covering the day."""
    day = Path(ledger_file).stem
    cache, rows = {}, []
    for fill in fills(Ledger(Path(ledger_file))):
        t = fill.get('ticker')
        if t not in cache:
            try:
                bars = _eastern(fetch(t))
                cache[t] = bars[bars.index.normalize() == pd.Timestamp(day)] if not bars.empty else bars
            except Exception as error:      # noqa: BLE001 - a ticker without bars still gets its limit check
                log.warning("%s: no bars for the fill check (%s)", t, error)
                cache[t] = pd.DataFrame()
        rows.append({'Day': day, 'Mode': mode, **check_fill(fill, cache[t])})
    return rows


def summary(rows: list[dict]) -> dict:
    suspect = [r for r in rows if r['Suspect']]
    return {'fills': len(rows), 'suspect': len(suspect), 'gap': round(sum(r['Gap_Dollars'] for r in rows), 2),
            'late': sum(1 for r in rows if 'min after' in r['Flags']),
            'through_limit': sum(1 for r in rows if 'limit' in r['Flags']),
            'out_of_range': sum(1 for r in rows if "bars' range" in r['Flags'])}


def fills_dir(report_dir: Path) -> Path:
    return Path(report_dir) / 'fills'


def write_day(report_dir: Path, mode: str, day: str, rows: list[dict]) -> Path:
    """One day's checked fills (trader/fills/<mode>_<day>.csv) and the mode's all-days file
    (trader/sip_trader_fills_<mode>.csv) the trader page reads."""
    folder = fills_dir(report_dir)
    path = folder / f"{mode}_{day}.csv"
    atomic_write_csv(pd.DataFrame(rows, columns=COLUMNS), path)
    frames = [pd.read_csv(p) for p in sorted(folder.glob(f"{mode}_*.csv"))]
    every = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(columns=COLUMNS)
    atomic_write_csv(every, Path(report_dir) / f"sip_trader_fills_{mode}.csv")
    return path


def read_all(report_dir: Path, mode: str) -> list[dict]:
    """The mode's checked fills (all days), or [] before the first check."""
    try:
        df = pd.read_csv(Path(report_dir) / f"sip_trader_fills_{mode}.csv")
    except (OSError, ValueError):
        return []
    return df.where(pd.notna(df), None).to_dict('records')


def run(data_dir: Path, report_dir: Path, mode: str, days: list[str], fetch, api: str = 'webull') -> list[dict]:
    """Check the fills of `days` (YYYY-MM-DD) for one mode and write their files. Returns every row."""
    from .settings import TradePaths
    mode_dir = TradePaths(Path(data_dir), api).mode_dir(mode)
    out = []
    for day in days:
        ledger = mode_dir / f"{day}.jsonl"
        if not ledger.exists():
            continue
        rows = check_day(ledger, mode, fetch)
        write_day(report_dir, mode, day, rows)
        s = summary(rows)
        log.info("fill check %s %s: %d fills, %d suspect, gap %.2f", mode, day, s['fills'], s['suspect'], s['gap'])
        out += rows
    return out
