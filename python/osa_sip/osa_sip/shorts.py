# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Short day trade picks: the day trade top list mirrored for the short side (design rule 2026-10-30: "all the models need
to include short selling"). A core turns it on with its list size (settings.short_top, the analyzer's --short-top,
core.json "lists": {"short_top": N}); 0 (the default) writes no short list, so a core's long lists and outputs are
exactly as before. Every row carries Side "short".

Levels, mirrored from the same daily profile the long plan uses (daytrade.daily_profile), from the reference price
(the latest pre-market or after-hours price, else the last close):
  Short entry   reference x (1 + run-up 50th percentile)   sell into the usual pop
  Short add     reference x (1 + run-up 70th percentile)   a higher pop to add into (never past the stop)
  Stop (cover)  reference x (1 + run-up 95th percentile), at least 0.25 ATR over the add
  Cover 1..4    reference x (1 - dip 40th / 75th / 90th percentile), the fourth 0.25 ATR under the third
Short score (0-100):
  move       25  the usual dip (75th percentile: 10% or more scores full)
  volume     15  relative volume (5x or more scores full)
  catalyst   15  offering / dilution news 15, other news 6
  momentum   15  a pre-market / after-hours drop (5% or more full); else a close near the day's low
  setup      10  the SIP short setup (SAR, MACD, trend, breakdown) when the stock's side is Short
  fade       10  fade-the-gap: overbought (RSI 75+) 5, a gap up of more than two average days 5
  price      10  $1-10 10, $10-20 7, $20-50 3
minus squeeze and trend risk: short interest of 20% of the float or more, or a float under 10M shares (a squeeze),
and a bullish daily trend. A short that is hard to borrow is the broker's call (virtual: hard-to-borrow list).
Not financial advice: rules based estimates from past behavior.
"""

from __future__ import annotations

import datetime
import math

import pandas as pd

from .daytrade import DILUTION_RE, _f, _steps, next_session, tick_round

SIDE = 'short'
CSV_COLUMNS = ['ST_Rank', 'Side', 'Session_Day', 'Session_Phase', 'Ticker', 'Company', 'Short_Score', 'Squeeze_Risk',
               'Short_Entry', 'Short_Add', 'Stop_Cover', 'Average_Short', 'Cover_Target_1', 'Cover_Target_2',
               'Cover_Target_3', 'Cover_Target_4', 'Reward_Risk', 'Risk_From_Average_Pct', 'Reference_Price',
               'Close', 'Change', 'RVOL', 'ATR_Pct', 'ATR_14', 'RSI_14', 'Direction', 'Short_Warnings', 'Reasons',
               'ST_Move', 'ST_Volume', 'ST_Catalyst', 'ST_Momentum', 'ST_Setup', 'ST_Fade', 'ST_Price', 'ST_Penalty']


def short_score(row: dict) -> dict:
    """The short score parts, its penalty and warnings for one analyzed stock."""
    ext = [v for v in (_f(row.get('PM_Change')), _f(row.get('AH_Change'))) if v is not None]
    drop = min(ext) if ext else None
    price = _f(row.get('Reference_Price')) or _f(row.get('Close')) or 0
    headline = f"{row.get('Latest_News') or ''} {row.get('News_Tags') or ''}"
    rsi = _f(row.get('RSI_14'))
    adr = _f(row.get('ADR_Pct'))
    up_move = max([v for v in ext + [_f(row.get('Change'))] if v is not None], default=None)
    parts = {
        'ST_Move': _steps(_f(row.get('Dip_P75')), [(0.10, 25), (0.07, 20), (0.05, 14), (0.03, 8), (0, 3)]),
        'ST_Volume': _steps(_f(row.get('RVOL')), [(5, 15), (3, 12), (2, 9), (1.5, 5)]),
        'ST_Catalyst': 15.0 if DILUTION_RE.search(headline) else (6.0 if row.get('News_Count') else 0.0),
        'ST_Momentum': (_steps(-drop, [(0.05, 15), (0.02, 10), (0.000001, 5)]) if drop is not None and drop < 0
                        else (8.0 if (_f(row.get('Close_Location')) or 1) <= 0.2 else
                              4.0 if (_f(row.get('Close_Location')) or 1) <= 0.4 else 0.0)),
        'ST_Setup': round(10 * (_f(row.get('Setup_Score')) or 0) / 40, 1) if row.get('Side') == 'Short' else 0.0,
        'ST_Fade': (5.0 if rsi is not None and rsi >= 75 else 0.0)
                   + (5.0 if up_move is not None and adr and up_move >= 2 * adr else 0.0),
        'ST_Price': 10.0 if 1 <= price < 10 else 7.0 if 10 <= price < 20 else 3.0 if 20 <= price < 50 else 0.0,
    }
    warnings, penalty = [], 0
    si = _f(row.get('Short_Percent_Of_Float')) or 0
    flt = _f(row.get('Float_Shares')) or 1e12
    if si >= 0.20 or flt < 10e6:
        warnings.append(f"Squeeze risk (short interest {si:.0%} of the float, float {flt / 1e6:.0f}M): a short can "
                        "be run over fast; small size, firm stop")
        penalty += 12
    if row.get('Direction') == 'Bullish':
        warnings.append('The daily trend is bullish: only a quick fade, no holding')
        penalty += 10
    total = max(0.0, sum(parts.values()) - penalty)
    risk = 'High' if penalty >= 12 or len(warnings) >= 2 else 'Moderate' if warnings else 'Low'
    return {'Short_Score': round(total, 1), 'ST_Penalty': float(penalty), **parts, 'Squeeze_Risk': risk,
            'Short_Warnings': warnings}


def short_plan(row: dict) -> dict:
    """Short entry, add, cover stop and the four cover targets (see the module notes)."""
    p0 = _f(row.get('Reference_Price')) or _f(row.get('Close'))
    if not p0:
        return {}
    atr = _f(row.get('ATR_14')) or 0
    get = lambda k: max(_f(row.get(k)) or 0.0, 0.0)   # noqa: E731
    entry = p0 * (1 + get('Runup_P50'))
    add = max(p0 * (1 + get('Runup_P70')), entry + 0.1 * atr)
    stop = max(p0 * (1 + get('Runup_P95')), add + 0.25 * atr)
    covers = [p0 * (1 - get('Dip_P40')), p0 * (1 - get('Dip_P75')), p0 * (1 - get('Dip_P90'))]
    covers[0] = min(covers[0], entry - 0.25 * atr)               # Cover 1 always under the entry
    for i in (1, 2):
        covers[i] = min(covers[i], covers[i - 1] - 0.1 * atr)
    covers.append(covers[2] - 0.25 * atr)
    covers = [max(c, 0.01) for c in covers]
    avg = (entry + add) / 2
    risk = stop - avg
    return {'Reference_Price': tick_round(p0), 'Short_Entry': tick_round(entry), 'Short_Add': tick_round(add),
            'Stop_Cover': tick_round(stop), 'Average_Short': tick_round(avg),          # the order tick, as the longs
            **{f'Cover_Target_{i + 1}': tick_round(c) for i, c in enumerate(covers)},
            'Risk_From_Average_Pct': round(stop / avg - 1, 4) if avg else math.nan,
            'Reward_Risk': round((avg - covers[1]) / risk, 2) if risk > 0 else math.nan}


def build(rows: list[dict], settings, now: datetime.datetime, phase: str, log=None) -> list[dict]:
    """The short top list (settings.short_top best, Short_Score settings.short_min_score or more), best first.
    Empty when short_top is 0."""
    top = int(getattr(settings, 'short_top', 0) or 0)
    if top <= 0:
        return []
    floor = getattr(settings, 'short_min_score', 40.0)
    session_day, _ = next_session(now)
    out = []
    for src in rows:
        price = _f(src.get('Reference_Price')) or _f(src.get('Close')) or 0
        if price < settings.min_price:
            continue
        r = {k: v for k, v in src.items() if not str(k).startswith('_')}
        r.update(short_score(r))
        r.update(short_plan(r))
        if not r.get('Short_Entry') or r['Short_Score'] < floor:
            continue
        out.append(r)
    out.sort(key=lambda r: (-r['Short_Score'], r['Ticker']))
    out = out[:top]
    for i, r in enumerate(out, 1):
        r.update(ST_Rank=i, Side=SIDE, Session_Day=session_day.isoformat(), Session_Phase=phase)
        if log:
            log.info("  short %2d %-7s score %5.1f  short %.2f / %.2f  stop %.2f  cover %.2f %.2f  squeeze %s", i,
                     r['Ticker'], r['Short_Score'], r['Short_Entry'], r['Short_Add'], r['Stop_Cover'],
                     r['Cover_Target_1'], r['Cover_Target_2'], r['Squeeze_Risk'])
    return out


def to_frame(rows: list[dict]) -> pd.DataFrame:
    frame = pd.DataFrame(rows)
    if frame.empty:
        return pd.DataFrame(columns=CSV_COLUMNS)
    for col in ('Short_Warnings',):
        if col in frame:
            frame[col] = frame[col].apply(lambda v: ' | '.join(v) if isinstance(v, list) else v)
    return frame[[c for c in CSV_COLUMNS if c in frame.columns]]
