# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Bot toolkit context (shadow only): the event clock, the running session numbers of a ticker, the group-sync
detector and the market regime tag. Pure, no I/O; fed one closed 1 minute bar at a time (naive Eastern rows from
levels.et_rows), so the trader and the replay share it.

Event clock (design rule 11/05 "later: an event clock"): the known flow times as context fields on every record
  open 09:30 (open drive to 09:45), 10:00 (the economic releases / the first reversal), noon (lunch lull 12:00-13:00),
  14:00 (FOMC days, the afternoon turn), 15:50 (the 3x ETF rebalance into the close), close 16:00; expiry: every
  Friday is a weekly expiry, the third Friday the monthly, in Mar / Jun / Sep / Dec the quarterly ("quad witching").

Group sync: the crowded group (the premium names + the selected 3x ETFs; an inverse ETF counts the other way: its new
session high is the group's low) - min_names or more making a new session low (or high) within window_min minutes
of each other is the signal (forced selling / a sweep across the group: the bots' flush). The first skip_open_min
minutes are left out (every name makes a new low then).

Regime (at each record): SPY vs its session VWAP, the group breadth (the share of the group over its VWAP, inverse
ETFs flipped), the crash-day flag (SPY down crash_spy_pct from the prior close, or the group's median day change
down crash_group_pct). Label: 'crash' | 'risk_off' (SPY under VWAP and breadth < 0.4) | 'risk_on' (over VWAP and
breadth > 0.6) | 'mixed'.
"""

from __future__ import annotations

import datetime

OPEN, CLOSE = datetime.time(9, 30), datetime.time(16, 0)
FLOW_TIMES = (('open', datetime.time(9, 30)), ('ten', datetime.time(10, 0)), ('noon', datetime.time(12, 0)),
              ('two', datetime.time(14, 0)), ('rebalance_3x', datetime.time(15, 50)), ('close', datetime.time(16, 0)))
NEAR_MIN = 5


def _minutes(t: datetime.time) -> int:
    return t.hour * 60 + t.minute


def expiry(day: datetime.date) -> str | None:
    """'quarterly' | 'monthly' | 'weekly' | None (Fridays; a Friday holiday moves nothing here)."""
    if day.weekday() != 4:
        return None
    if 15 <= day.day <= 21:
        return 'quarterly' if day.month in (3, 6, 9, 12) else 'monthly'
    return 'weekly'


def clock(now: datetime.datetime) -> dict:
    """The event clock fields at now (naive Eastern): window ('premarket' | 'open_drive' | 'morning' | 'lunch' |
    'afternoon' | 'power_hour' | 'rebalance' | 'after'), the nearest flow time within NEAR_MIN minutes ('near'),
    the next flow time and the minutes to it, the expiry kind of the day."""
    m = _minutes(now.time())
    if m < _minutes(OPEN):
        window = 'premarket'
    elif m < 9 * 60 + 45:
        window = 'open_drive'
    elif m < 12 * 60:
        window = 'morning'
    elif m < 13 * 60:
        window = 'lunch'
    elif m < 15 * 60:
        window = 'afternoon'
    elif m < 15 * 60 + 50:
        window = 'power_hour'
    elif m < 16 * 60:
        window = 'rebalance'
    else:
        window = 'after'
    near, nxt = None, None
    for name, t in FLOW_TIMES:
        d = m - _minutes(t)
        if abs(d) <= NEAR_MIN and (near is None or abs(d) < abs(near[1])):
            near = (name, d)
        if d < 0 and nxt is None:
            nxt = (name, -d)
    return {'window': window, 'near': near[0] if near else None, 'near_min': near[1] if near else None,
            'next': nxt[0] if nxt else None, 'min_to_next': nxt[1] if nxt else None, 'expiry': expiry(now.date())}


class Running:
    """One ticker's regular session so far: VWAP, session high / low and when they were set, the last close,
    the prior close (for the day change)."""

    def __init__(self, prior_close: float | None = None):
        self.prior_close = prior_close
        self.pv = self.v = 0.0
        self.high = self.low = None
        self.high_at = self.low_at = None
        self.last = None
        self.first = None
        self.bars = 0

    def vwap(self) -> float | None:
        return self.pv / self.v if self.v > 0 else self.last

    def feed(self, r: dict) -> None:
        if not (OPEN <= r['ts'].time() < CLOSE):
            return
        tp = r['vw'] if r.get('vw') else (r['h'] + r['l'] + r['c']) / 3
        self.pv += tp * r['v']
        self.v += r['v']
        if self.high is None or r['h'] > self.high:
            self.high, self.high_at = r['h'], r['ts']
        if self.low is None or r['l'] < self.low:
            self.low, self.low_at = r['l'], r['ts']
        if self.first is None:
            self.first = r['o']
        self.last = r['c']
        self.bars += 1

    def change(self) -> float | None:
        base = self.prior_close or self.first
        return (self.last / base - 1) if base and self.last else None


def group_sync(run: dict, inverse: set, now: datetime.datetime, min_names: int = 3, window_min: int = 3,
               skip_open_min: int = 5) -> list[dict]:
    """[{'side': 'low' | 'high', 'names': [...], 'n'}] for each side where min_names or more of the group (run =
    {ticker: Running}, now = the end of the last closed bar) set their session extreme in the last window_min
    minutes (an inverse ETF's high counts as a low and the other way)."""
    if now.time() < (datetime.datetime.combine(now.date(), OPEN) +
                     datetime.timedelta(minutes=skip_open_min)).time():
        return []
    since = now - datetime.timedelta(minutes=window_min)
    out = []
    for side in ('low', 'high'):
        names = []
        for tk, r in run.items():
            flip = tk in inverse
            at = (r.high_at if flip else r.low_at) if side == 'low' else (r.low_at if flip else r.high_at)
            if at is not None and at >= since and r.bars > skip_open_min:
                names.append(tk)
        if len(names) >= min_names:
            out.append({'side': side, 'names': sorted(names), 'n': len(names)})
    return out


def regime(spy: Running | None, run: dict, inverse: set, crash_spy_pct: float = 1.5,
           crash_group_pct: float = 4.0) -> dict:
    """The regime tag (module doc)."""
    out = {'spy_vs_vwap': None, 'spy_vwap_pct': None, 'spy_day_pct': None, 'breadth': None, 'group_day_pct': None,
           'crash_day': False, 'regime': 'unknown'}
    if spy is not None and spy.last and spy.vwap():
        out['spy_vwap_pct'] = round((spy.last / spy.vwap() - 1) * 100, 2)
        out['spy_vs_vwap'] = 'above' if spy.last >= spy.vwap() else 'below'
        ch = spy.change()
        out['spy_day_pct'] = round(ch * 100, 2) if ch is not None else None
    over, changes = [], []
    for tk, r in run.items():
        if not r.last or not r.vwap():
            continue
        flip = tk in inverse
        above = r.last >= r.vwap()
        over.append(above != flip)
        ch = r.change()
        if ch is not None:
            changes.append(-ch if flip else ch)
    if over:
        out['breadth'] = round(sum(over) / len(over), 2)
    if changes:
        changes.sort()
        out['group_day_pct'] = round(changes[len(changes) // 2] * 100, 2)
    out['crash_day'] = bool((out['spy_day_pct'] is not None and out['spy_day_pct'] <= -crash_spy_pct) or
                            (out['group_day_pct'] is not None and out['group_day_pct'] <= -crash_group_pct))
    if out['crash_day']:
        out['regime'] = 'crash'
    elif out['spy_vs_vwap'] == 'below' and (out['breadth'] or 0) < 0.4:
        out['regime'] = 'risk_off'
    elif out['spy_vs_vwap'] == 'above' and (out['breadth'] or 0) > 0.6:
        out['regime'] = 'risk_on'
    elif out['spy_vs_vwap'] is not None:
        out['regime'] = 'mixed'
    return out
