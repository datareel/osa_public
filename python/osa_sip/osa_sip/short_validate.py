# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The short list's validation (shorts.py), kept apart from the long side's so its files and statistics never mix:

  validation/sip_validation_<day>_short.csv    each short pick replayed on the day's regular-session bars
  validation/learning_short.jsonl              one record per short pick (side "short"), like learning.jsonl
  validation/sip_confidence_short.json         the confidence model of the shorts (confidence.build)

A short is simulated as the mirror image of a long: the bars and the plan are reflected around the reference
price (a price x becomes 2 x reference - x), so the long simulation (validate.simulate) runs it unchanged - a
pop to the short entry becomes a dip to the buy, the cover stop above becomes a stop below, and the net dollars
come out as the short's (entry - cover) x shares. The net percent is then taken against the short entry.
The list replayed is the newest short list made for the day at or before 9:30 (else the day's first).
"""

from __future__ import annotations

import datetime
import json
import logging
import re

import pandas as pd

from . import confidence, validate
from .config import Paths
from .storage import atomic_write_csv, atomic_write_text

log = logging.getLogger('osa_sip.short_validate')

LEARNING_SHORT = 'learning_short.jsonl'
CONFIDENCE_SHORT = 'sip_confidence_short.json'
LIST_RE = re.compile(r'^sip_daytrade_short_top10_(\d{8})_(\d{6})\.csv$')


def find_short_list(paths: Paths, day: datetime.date) -> pd.DataFrame | None:
    found = []
    for folder in (paths.archive, paths.archive / 'history'):
        if folder.is_dir():
            for p in folder.glob('sip_daytrade_short_top10_*.csv'):
                m = LIST_RE.match(p.name)
                if m:
                    found.append((datetime.datetime.strptime(m.group(1) + m.group(2), '%Y%m%d%H%M%S'), p))
    cutoff = datetime.datetime.combine(day, datetime.time(9, 30))
    same_day = sorted(f for f in found if f[0].date() == day)
    before = [f for f in sorted(found) if f[0] <= cutoff and f[0].date() >= day - datetime.timedelta(days=4)]
    for when, path in (before[-1:] or same_day[:1]):
        try:
            frame = pd.read_csv(path)
        except (OSError, ValueError):
            return None
        frame = frame[frame['Session_Day'].astype(str) == day.isoformat()] if 'Session_Day' in frame else frame
        return frame.reset_index(drop=True)
    return None


def mirror(pick: dict, session: pd.DataFrame) -> tuple[dict, pd.DataFrame]:
    """The short as a long: plan and bars reflected around the reference price."""
    ref = float(pick.get('Reference_Price') or pick.get('Close'))
    f = lambda x: 2 * ref - float(x)      # noqa: E731
    plan = {'Buy_Start': f(pick['Short_Entry']), 'Add_Price': f(pick['Short_Add']), 'Stop_Exit': f(pick['Stop_Cover']),
            **{f'Sell_Target_{i}': f(pick[f'Cover_Target_{i}']) for i in range(1, 5)}}
    bars = pd.DataFrame({'Open': session['Open'].map(f), 'High': session['Low'].map(f),
                         'Low': session['High'].map(f), 'Close': session['Close'].map(f)}, index=session.index)
    return plan, bars


def simulate_short(pick: dict, session: pd.DataFrame, shares: int = 1000) -> dict:
    plan, bars = mirror(pick, session)
    sim = validate.simulate(plan, bars, shares)
    ref = float(pick.get('Reference_Price') or pick.get('Close'))
    for key in ('Average_Entry', 'Session_Open', 'Session_Close'):
        if sim.get(key) is not None:
            sim[key] = round(2 * ref - sim[key], 4)
    hi, lo = sim.get('Session_High'), sim.get('Session_Low')
    if hi is not None and lo is not None:
        sim['Session_High'], sim['Session_Low'] = round(2 * ref - lo, 4), round(2 * ref - hi, 4)
    if sim['Shares_Filled'] and sim.get('Average_Entry'):
        sim['Net_Pct'] = round(sim['Net_Dollars'] / (sim['Average_Entry'] * sim['Shares_Filled']), 4)
    sim['Max_Up_Pct'], sim['Max_Down_Pct'] = sim.get('Max_Down_Pct'), sim.get('Max_Up_Pct')
    return sim


def validate_shorts(paths: Paths, provider, day: datetime.date, shares: int = 1000) -> list[dict]:
    """Replay the day's short list; write its CSV, learning records and the short confidence model."""
    picks = find_short_list(paths, day)
    if picks is None or picks.empty:
        return []
    rows, records = [], []
    for pick in picks.to_dict(orient='records'):
        symbol = str(pick['Ticker'])
        try:
            session = validate.regular_session(provider.history_day(symbol, day, '5m'), day)
        except Exception as error:      # noqa: BLE001
            log.warning("%s: no bars for the short validation: %s", symbol, error)
            continue
        if session.empty:
            continue
        sim = simulate_short(pick, session, shares)
        outcome, why = validate.classify(sim)
        rows.append({'ST_Rank': pick.get('ST_Rank'), 'Side': 'short', 'Session_Day': day.isoformat(), 'Ticker': symbol,
                     'Short_Score': pick.get('Short_Score'), 'Squeeze_Risk': pick.get('Squeeze_Risk'),
                     'Outcome': outcome, 'Why': why, 'Hit_Target_1': bool(sim['Targets_Hit'] >= 1),
                     'Short_Entry': pick.get('Short_Entry'), 'Stop_Cover': pick.get('Stop_Cover'),
                     'Cover_Target_1': pick.get('Cover_Target_1'), **sim})
        records.append({'session_day': day.isoformat(), 'ticker': symbol, 'rank': pick.get('ST_Rank'), 'side': 'short',
                        'features': {'Short_Score': pick.get('Short_Score'), 'Squeeze_Risk': pick.get('Squeeze_Risk'),
                                     'RVOL': pick.get('RVOL'), 'ATR_Pct': pick.get('ATR_Pct'),
                                     'Reward_Risk': pick.get('Reward_Risk'),
                                     'Day_Trade_Score': pick.get('Short_Score'), 'Collapse_Risk': pick.get('Squeeze_Risk')},
                        'outcome': outcome, 'net_pct': sim['Net_Pct'], 'net_dollars': sim['Net_Dollars'],
                        'targets_hit': sim['Targets_Hit'], 'stopped': sim['Stopped'], 'entered': sim['Entered'],
                        'why': why, 'predicted_score': pick.get('Short_Score'), 'shares': shares})
    if rows:
        atomic_write_csv(pd.DataFrame(rows).round(4), paths.validation / f"sip_validation_{day.isoformat()}_short.csv")
        path = paths.validation / LEARNING_SHORT
        kept = [line for line in (path.read_text().splitlines() if path.exists() else [])
                if line.strip() and json.loads(line).get('session_day') != day.isoformat()]
        atomic_write_text(path, ''.join(line + '\n' for line in kept)
                          + ''.join(json.dumps(r, default=str) + '\n' for r in records))
        try:
            atomic_write_text(paths.validation / CONFIDENCE_SHORT,
                              json.dumps(dict(confidence.build(path), side='short'), indent=1, default=str))
        except Exception as error:      # noqa: BLE001 - the validation still stands
            log.warning("short confidence model not built: %s", error)
        log.info("validated %d short picks for %s", len(rows), day)
    return rows
