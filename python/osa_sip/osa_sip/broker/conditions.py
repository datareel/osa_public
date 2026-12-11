# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Positions by market conditions and capital: how many positions the trader may hold right now.

    slots = round(position_slots_max x market factor x score factor), at most what the settled cash pays for

Market factor: SPY's (market_symbol) trend in the current session, from its 5 minute bars:
    Bullish   last above the session VWAP and not down on the prior close     market_factor_bullish (1.0)
    Bearish   last under the session VWAP and down 0.5% or more               market_factor_bearish (0.3)
    Neutral   anything else, or no bars                                       market_factor_neutral (0.6)
Score factor: how the day trade lists did lately in this session (pre / regular / post): the average of the
last score_days final session scores (validation/sip_session_scores.json), else the confidence level
(sip_confidence.json): >= score_good 1.0, >= score_fair score_factor_fair, under it score_factor_poor.

Pure functions except the two JSON reads. Rules based; not financial advice.
"""

from __future__ import annotations

import datetime
import json
import math
from dataclasses import dataclass
from pathlib import Path

import pandas as pd

BEARISH_CHANGE = -0.5         # % from the prior close a Bearish read needs as well as being under VWAP


@dataclass
class Slots:
    slots: int
    market: str
    market_factor: float
    score: float | None
    score_source: str
    score_factor: float
    by_capital: int | None

    def why(self) -> str:
        score = f"{self.score:.0f} ({self.score_source})" if self.score is not None else 'none yet'
        cap = f", cash pays for {self.by_capital}" if self.by_capital is not None else ''
        return (f"{self.slots} positions: market {self.market} x{self.market_factor:g}, "
                f"session score {score} x{self.score_factor:g}{cap}")

    def record(self) -> dict:
        return {'slots': self.slots, 'market': self.market, 'market_factor': self.market_factor,
                'score': self.score, 'score_source': self.score_source, 'score_factor': self.score_factor,
                'by_capital': self.by_capital}


def _session_mask(index: pd.DatetimeIndex, phase: str) -> pd.Series:
    minutes = index.hour * 60 + index.minute
    start, end = {'pre': (240, 570), 'regular': (570, 960), 'post': (960, 1200)}.get(phase, (240, 1200))
    return (minutes >= start) & (minutes < end)


def market_trend(bars: pd.DataFrame | None, now: datetime.datetime, phase: str | None) -> str:
    """'Bullish' / 'Neutral' / 'Bearish' for the index ETF's current session (Neutral without bars)."""
    if bars is None or getattr(bars, 'empty', True) or not phase:
        return 'Neutral'
    from .. import intraday
    day = intraday.today_session(bars, now)
    idx = day.index.tz_localize(None) if day.index.tz is not None else day.index
    day = day.set_axis(idx)[lambda d: d.index <= pd.Timestamp(now)]
    session = day[_session_mask(day.index, phase)]
    if session.empty:
        return 'Neutral'
    full = intraday._market_index(bars)
    full = full.set_axis(full.index.tz_localize(None) if full.index.tz is not None else full.index)
    before = full[(full.index < session.index[0]) & _session_mask(full.index, 'regular')]
    prior_close = float(before['Close'].iloc[-1]) if not before.empty else float(session['Open'].iloc[0])
    typical = (session['High'] + session['Low'] + session['Close']) / 3
    volume = session['Volume'].clip(lower=0) if 'Volume' in session else pd.Series(1.0, index=session.index)
    vwap = float((typical * volume).sum() / volume.sum()) if volume.sum() > 0 else float(typical.mean())
    last = float(session['Close'].iloc[-1])
    change = (last / prior_close - 1) * 100 if prior_close else 0.0
    if last > vwap and change >= 0:
        return 'Bullish'
    if last < vwap and change <= BEARISH_CHANGE:
        return 'Bearish'
    return 'Neutral'


def session_score(validation_dir: Path, phase: str | None, days: int) -> tuple[float | None, str]:
    """(average of the last `days` final scores of this session, 'session scores'), else
    (the confidence level, 'confidence'), else (None, '')."""
    try:
        store = json.loads((Path(validation_dir) / 'sip_session_scores.json').read_text(encoding='utf-8'))
        scores = []
        for day in sorted(store.get('days', {}), reverse=True):
            s = (store['days'][day].get('sessions') or {}).get(phase or 'regular') or {}
            if s.get('status') == 'final' and s.get('score') is not None:
                scores.append(float(s['score']))
            if len(scores) >= days:
                break
        if scores:
            return round(sum(scores) / len(scores), 1), f"last {len(scores)} {phase or 'regular'} sessions"
    except (OSError, ValueError, AttributeError, TypeError):
        pass
    try:
        conf = json.loads((Path(validation_dir) / 'sip_confidence.json').read_text(encoding='utf-8'))
        score = (conf.get('confidence') or {}).get('score')
        if score is not None:
            return float(score), 'confidence level'
    except (OSError, ValueError, AttributeError, TypeError):
        pass
    return None, ''


def market_factor(trend: str, settings) -> float:
    return {'Bullish': settings.market_factor_bullish,
            'Bearish': settings.market_factor_bearish}.get(trend, settings.market_factor_neutral)


def score_factor(score: float | None, settings) -> float:
    if score is None:
        return settings.score_factor_unknown
    if score >= settings.score_good:
        return 1.0
    if score >= settings.score_fair:
        return settings.score_factor_fair
    return settings.score_factor_poor


def position_slots(settings, trend: str, score: float | None, score_source: str, open_now: int,
                   spendable: float | None) -> Slots:
    """
    Positions allowed now (held + working + new). `open_now` = positions held or working already, which
    keep their slot; `spendable` = settled cash a new buy may still use (None: not limited by cash here).
    """
    mf, sf = market_factor(trend, settings), score_factor(score, settings)
    slots = int(math.floor(settings.position_slots_max * mf * sf + 0.5))
    by_capital = None
    if spendable is not None and settings.max_position_dollars > 0:
        by_capital = open_now + int(spendable // settings.max_position_dollars)
        slots = min(slots, by_capital)
    return Slots(max(0, min(slots, settings.position_slots_max)), trend, mf, score, score_source, sf, by_capital)
