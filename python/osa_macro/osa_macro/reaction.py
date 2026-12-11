# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The market reaction to a release, from 1 minute bars (Alpaca SIP rows: t ISO UTC, o, h, l, c, v).

moves(rows, at)     {1: %, 5: %, 15: %}: the price k minutes after the release vs the last price before it (the close
                    of the last bar that started before `at`); the price at at + k = the close of the bar that started
                    at at + k - 1 (or the last bar before that, when the minute had no trade)
window_stats(...)   the high-low range (percent of the base) in the N minutes after a time, and whether a long bought
                    at the base with a stop d % under it was stopped in that window (stop-out rates of the study)

`at` is a naive US Eastern datetime; bar times are converted from UTC with the America/New_York zone, so a release
after a DST change is still matched to the right bars (tests/test_macro.py, the 2026-11-04 / 03-11 cases).
"""

from __future__ import annotations

import datetime as dt

try:
    from zoneinfo import ZoneInfo
    ET = ZoneInfo('America/New_York')
except ImportError:                     # pragma: no cover - Python < 3.9
    ET = None

HORIZONS = (1, 5, 15)


def et_naive(t: str) -> dt.datetime:
    """An Alpaca bar time (ISO, UTC 'Z') -> naive US Eastern."""
    s = str(t).replace('Z', '+00:00')
    d = dt.datetime.fromisoformat(s)
    if d.tzinfo is None:
        d = d.replace(tzinfo=dt.timezone.utc)
    if ET is None:                      # pragma: no cover
        import pandas as pd
        return pd.Timestamp(d).tz_convert('America/New_York').tz_localize(None).to_pydatetime()
    return d.astimezone(ET).replace(tzinfo=None)


def _series(rows) -> list:
    out = []
    for r in rows or []:
        try:
            out.append((et_naive(r['t']), float(r['o']), float(r['h']), float(r['l']), float(r['c'])))
        except (KeyError, TypeError, ValueError):
            continue
    out.sort(key=lambda x: x[0])
    return out


def base_price(series, at: dt.datetime):
    before = [b for b in series if b[0] < at]
    return before[-1][4] if before else None


def price_at(series, t: dt.datetime):
    """The last close of a bar that started before t (the price at t)."""
    before = [b for b in series if b[0] < t]
    return before[-1][4] if before else None


def moves(rows, at: dt.datetime, horizons=HORIZONS, max_gap_min: float = 30.0) -> dict:
    """{k: percent move k minutes after at}; {} when there is no bar in the max_gap_min before at (no base)."""
    s = _series(rows)
    before = [b for b in s if b[0] < at]
    if not before or (at - before[-1][0]).total_seconds() / 60 > max_gap_min:
        return {}
    base = before[-1][4]
    out = {}
    for k in horizons:
        p = price_at(s, at + dt.timedelta(minutes=k))
        if p is not None and base:
            out[k] = round((p / base - 1) * 100, 4)
    return out


def window_stats(rows, at: dt.datetime, minutes: int, stops_pct=(1.0, 2.0, 3.0, 5.0)) -> dict | None:
    """{'range_pct', 'up_pct', 'down_pct', 'stopped': {d: bool}} for the `minutes` after at, vs the price at at."""
    s = _series(rows)
    base = base_price(s, at)
    if not base:
        return None
    win = [b for b in s if at <= b[0] < at + dt.timedelta(minutes=minutes)]
    if not win:
        return None
    hi, lo = max(b[2] for b in win), min(b[3] for b in win)
    return {'base': base, 'range_pct': round((hi - lo) / base * 100, 4), 'up_pct': round((hi / base - 1) * 100, 4),
            'down_pct': round((lo / base - 1) * 100, 4),
            'stopped': {d: lo <= base * (1 - d / 100) for d in stops_pct}}


def reaction_of(rows_by_symbol: dict, at: dt.datetime, horizon: int = 15) -> dict:
    """{'moves': {sym: {1, 5, 15}}, 'step', 'score', 'confidence'}: the reaction scale at `horizon` minutes."""
    from . import scale
    mv = {sym: moves(rows, at) for sym, rows in (rows_by_symbol or {}).items()}
    at_h = {sym: m.get(horizon) for sym, m in mv.items() if m.get(horizon) is not None}
    step, score, conf = scale.reaction_step(at_h)
    return {'moves': {s: {str(k): v for k, v in m.items()} for s, m in mv.items() if m},
            'step': step, 'score': score, 'confidence': conf, 'horizon_min': horizon,
            'at': at.isoformat(timespec='minutes')}
