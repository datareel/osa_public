# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""Pure measurements on bars (no I/O): session runners, the same-window volume baseline, the volume after a news
item, building volume and the price path after a time. Bars are [t, o, h, l, c, v, n, vw] (bars.py)."""

from __future__ import annotations

import bisect

from . import calendar as cal


def window(bars: list, t0: int, t1: int) -> list:
    """The bars starting in [t0, t1)."""
    ts = [b[0] for b in bars]
    return bars[bisect.bisect_left(ts, t0):bisect.bisect_left(ts, t1)]


def last_close(bars: list, t: int, default=None):
    """The close of the last bar that ended by t (a bar starting before t - 59 s)."""
    ts = [b[0] for b in bars]
    i = bisect.bisect_left(ts, t - 59)
    return bars[i - 1][4] if i > 0 else default


def dollars(bars: list) -> float:
    return float(sum(b[5] * (b[7] or b[4]) for b in bars))


def session_move(bars: list, ref: float, t0: int, t1: int, pct: float, up: bool = True) -> dict | None:
    """A session's move from ref between t0 and t1 on minute bars: first +5 / +10 % (bar close), the peak (bar close;
    and the highest high), $ volume; a runner when the best close reaches pct (down: -pct for up False)."""
    w = window(bars, t0, t1)
    if not w or not ref or ref <= 0:
        return None
    sign = 1 if up else -1
    first5 = first10 = None
    best, best_t = None, None
    for b in w:
        m = sign * (b[4] / ref - 1) * 100
        if first5 is None and m >= 5:
            first5 = b[0]
        if first10 is None and m >= 10:
            first10 = b[0]
        if best is None or m > best:
            best, best_t = m, b[0]
    hi = max(b[2] for b in w) if up else min(b[3] for b in w)
    return {'ref': ref, 'first5': first5, 'first10': first10, 'peak_t': best_t, 'peak_pct': round(sign * best, 2),
            'extreme_pct': round((hi / ref - 1) * 100, 2), 'dollars': round(dollars(w)), 'volume': int(sum(b[5] for b in w)),
            'is_run': best >= pct}


def sessions(day: str, bars: list, prev_close, day_close, settings: dict) -> list:
    """The day's runners and dumps: [{'session', 'dir' (up / down), ...session_move}]."""
    b = cal.bounds(day)
    out = []
    reg = window(bars, b['open'], b['close'])
    open_ref = reg[0][1] if reg else None
    close_ref = day_close or (reg[-1][4] if reg else None)
    spec = [(cal.PRE, prev_close, b['pre'], b['open'], settings['pre_run_pct'], settings['pre_min_dollars']),
            (cal.REGULAR, open_ref, b['open'], b['close'], settings['regular_run_pct'], settings.get('regular_min_dollars', 1e5)),
            (cal.POST, close_ref, b['close'], b['end'], settings['post_run_pct'], settings.get('post_min_dollars', 1e5))]
    for name, ref, t0, t1, pct, min_usd in spec:
        for up in (True, False):
            m = session_move(bars, ref, t0, t1, pct, up)
            if m and m['is_run'] and m['dollars'] >= min_usd:
                m.update(session=name, dir='up' if up else 'down')
                out.append(m)
    return out


def profile(bars30_by_day: list) -> dict:
    """The same-window baseline: {bucket (30 min from 4:00 ET): average shares a minute} over the days given as
    [(day, bars30)], counting the days the symbol traded at all; 'days' = that count."""
    sums, n = {}, 0
    for day, bars in bars30_by_day:
        if not bars:
            continue
        n += 1
        pre = cal.bounds(day)['pre']
        for bar in bars:
            k = (bar[0] - pre) // 1800
            if 0 <= k < 32:
                sums[k] = sums.get(k, 0) + bar[5]
    out = {k: v / n / 30.0 for k, v in sums.items()} if n else {}
    out['days'] = n
    return out


def baseline(prof: dict, day: str, t0: int, t1: int) -> float:
    """Expected shares in [t0, t1) from the profile (minute by minute)."""
    pre = cal.bounds(day)['pre']
    total, t = 0.0, t0 - t0 % 60
    while t < t1:
        total += prof.get((t - pre) // 1800, 0.0)
        t += 60
    return total


def news_volume(bars: list, prof: dict, day: str, t: int, price, settings: dict) -> dict:
    """Volume and price after a news item at epoch t (the bars from its minute on): per horizon h the shares,
    the ratio to the same-window baseline (floored at baseline_floor_usd_min dollars a minute), the ratio to the
    30 minutes before (per minute, same floor), $ volume, trade count, and the move from the price before t."""
    t0 = t - t % 60
    price = price or last_close(bars, t0) or 0
    floor_min = settings['baseline_floor_usd_min'] / price if price > 0 else 0.0
    pre30 = window(bars, t0 - 1800, t0)
    pre_rate = sum(b[5] for b in pre30) / 30.0
    out = {'price': price, 'pre30_volume': int(sum(b[5] for b in pre30)), 'pre30_dollars': round(dollars(pre30)),
           'baseline_days': prof.get('days', 0)}
    for h in settings['horizons']:
        w = window(bars, t0, t0 + h * 60)
        vol = sum(b[5] for b in w)
        base = baseline(prof, day, t0, t0 + h * 60)
        out[f'vol_{h}'] = int(vol)
        out[f'base_{h}'] = round(base, 1)
        out[f'rvol_{h}'] = round(vol / max(base, floor_min * h, 1e-9), 3) if price > 0 else None
        out[f'rpre_{h}'] = round((vol / h) / max(pre_rate, floor_min, 1e-9), 3) if price > 0 else None
        out[f'usd_{h}'] = round(dollars(w))
        out[f'trades_{h}'] = int(sum(b[6] for b in w))
        out[f'ret_{h}'] = round((w[-1][4] / price - 1) * 100, 2) if w and price else None
        out[f'maxup_{h}'] = round((max(b[2] for b in w) / price - 1) * 100, 2) if w and price else None
    return out


def path_after(bars: list, t: int, price, t_end: int, minutes=(5, 15, 30, 60)) -> dict:
    """The price path after t: returns at the minutes (last close by then), the max up / down in 60 minutes and to
    t_end (bar highs / lows), and the minutes to the first close >= +5 %."""
    t0 = t - t % 60
    price = price or last_close(bars, t0)
    out = {}
    if not price:
        return out
    for m in minutes:
        c = last_close(bars, t0 + m * 60 + 59)
        out[f'r{m}'] = round((c / price - 1) * 100, 2) if c else None
    for name, t1 in (('60', t0 + 3600), ('close', t_end)):
        w = window(bars, t0, t1)
        out[f'up_{name}'] = round((max(b[2] for b in w) / price - 1) * 100, 2) if w else None
        out[f'dn_{name}'] = round((min(b[3] for b in w) / price - 1) * 100, 2) if w else None
    lead = None
    for b in window(bars, t0, t_end):
        if b[4] >= price * 1.05:
            lead = round((b[0] - t) / 60.0, 1)
            break
    out['lead5_min'] = lead
    return out


def building(bars: list, prof: dict, day: str, t: int, session_start: int) -> dict:
    """At epoch t: the session's volume so far vs the same-time baseline, and the last 15 minutes' volume vs the 15
    before (acceleration)."""
    so_far = sum(b[5] for b in window(bars, session_start, t))
    base = baseline(prof, day, session_start, t)
    last = sum(b[5] for b in window(bars, t - 900, t))
    before = sum(b[5] for b in window(bars, t - 1800, t - 900))
    return {'cum_ratio': round(so_far / base, 2) if base > 0 else None,
            'accel_15': round(last / before, 2) if before > 0 else (None if not last else 99.0),
            'vol_15': int(last)}


def surges(bars: list, prof: dict, day: str, t0: int, t1: int, ref, ks=(3, 5, 10, 20), floor_usd_min: float = 2000.0,
           min_up_pct: float = 0.0) -> dict:
    """The first minute in [t0, t1) where the last 5 minutes' volume reached k times its same-window baseline
    (floored at floor_usd_min dollars a minute) with the price above ref by more than min_up_pct: {k: (epoch of the
    bar's end, % over ref then)}."""
    w = window(bars, t0, t1)
    out = {}
    if not w or not ref or ref <= 0:
        return out
    floor = floor_usd_min / ref
    for i, b in enumerate(w):
        lo = b[0] - 240
        vol = sum(x[5] for x in w[max(0, i - 4):i + 1] if x[0] >= lo)
        base = max(baseline(prof, day, b[0] - 240, b[0] + 60), floor * 5)
        up = (b[4] / ref - 1) * 100
        for k in ks:
            if k not in out and vol >= k * base and up > min_up_pct:
                out[k] = (b[0] + 60, round(up, 2))
        if len(out) == len(ks):
            break
    return out
