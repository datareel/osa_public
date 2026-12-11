# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The technical confirmation gate (design rule 2026-11-01: "news puts it on the map but there has to be technical reasons to
justify the rating"). Every pick on every list (pre-market, day, after hours, overnight, the news hot picks and news
slots) and every trader entry must pass it, whatever the news says.

Checks, each 'pass', 'fail' or 'na' (no data: neither passes nor fails):
  vwap         the last price is at or above the session's VWAP
  hold         the session's gains are held: the last price keeps tech_min_hold of the move from the session
               open to its high (a stock that is down on the session fails)
  rvol         real relative volume: the session's volume so far is at least tech_min_rvol x the median of the same
               window on the stock's earlier days (from its 5 minute bars), else the daily RVOL column
  higher_lows  the session's last bars (up to an hour) in three parts: each part's low at or above the one before
               (tech_low_slack tolerance)
  extension    not overextended: the move from the last regular close is at most tech_max_adr x the average daily
               range (ADR_Pct, else ATR_Pct)
  rsi          the daily RSI_14 is at most tech_max_rsi
  trend        the daily trend (Direction) is not Bearish

The gate passes when every check with data passes (a check with no data is neutral) and at least tech_min_data
checks have data; with fewer it is refused as 'insufficient technical data'. tech_required lists the checks that
count (all by default). The verdict, the
check states and a short public reason text are the row's Tech_* columns (TECH_COLUMNS); the reason text is what
the public pages show in place of any news signal. The thresholds are SIP settings (config.Settings) and trade
settings (broker/settings.TradeSettings) of the same names; DEFAULTS holds the shared defaults.
"""

from __future__ import annotations

import datetime

import numpy as np
import pandas as pd

MARKET_TZ = 'America/New_York'
CHECKS = ('vwap', 'hold', 'rvol', 'higher_lows', 'extension', 'rsi', 'trend')
DEFAULTS = {
    'tech_gate': True,
    'tech_min_rvol': 1.5,
    'tech_min_hold': 0.5,
    'tech_max_adr': 5.0,
    'tech_max_rsi': 85.0,
    'tech_low_slack': 0.002,
    'tech_min_bars': 6,
    'tech_min_coverage': 0.5,
    'tech_min_data': 3,
    'tech_required': list(CHECKS),
}
HOLD_NOISE = 0.005                  # a session gain under 0.5 % is noise, not a gain to hold
TECH_COLUMNS = ['Tech_Pass', 'Tech_Passed', 'Tech_Checks', 'Tech_Reasons', 'Tech_Refusal']
SPANS = {'pre': (4 * 60, 9 * 60 + 30), 'regular': (9 * 60 + 30, 16 * 60), 'post': (16 * 60, 20 * 60)}


def setting(settings, key):
    return getattr(settings, key, DEFAULTS[key]) if settings is not None else DEFAULTS[key]


def _f(v):
    try:
        v = float(v)
    except (TypeError, ValueError):
        return None
    return None if v != v else v


def _market(bars: pd.DataFrame) -> pd.DataFrame:
    idx = bars.index
    idx = idx.tz_localize(MARKET_TZ) if idx.tz is None else idx.tz_convert(MARKET_TZ)
    return bars.set_axis(idx)


def session_bars(bars, phase: str, now: datetime.datetime) -> tuple[pd.DataFrame | None, pd.DataFrame | None, float | None]:
    """(this phase's latest session bars up to now, all bars, the last regular close before that session)."""
    if bars is None or getattr(bars, 'empty', True) or phase not in SPANS:
        return None, None, None
    try:
        bars = _market(bars)
        t = pd.Timestamp(now)
        t = t.tz_localize(MARKET_TZ) if t.tzinfo is None else t.tz_convert(MARKET_TZ)
    except Exception:
        return None, None, None
    step = pd.Timedelta(minutes=5)          # a bar is stamped at its start: only closed bars count
    if len(bars) > 2:
        diffs = bars.index.to_series().diff().dropna()
        step = min(diffs.median(), pd.Timedelta(minutes=60)) if not diffs.empty else step
    bars = bars[bars.index + step <= t]
    lo, hi = SPANS[phase]
    minutes = bars.index.hour * 60 + bars.index.minute
    span = bars[(minutes >= lo) & (minutes < hi)]
    if span.empty:
        return None, bars, None
    day = t.normalize()                     # today's session only (04:00 before a bar closes: no data, not yesterday's)
    session = span[span.index.normalize() == day]
    if session.empty:
        return None, bars, None
    regular = bars[(minutes >= SPANS['regular'][0]) & (minutes < SPANS['regular'][1])]
    before = regular[regular.index < session.index[0]]
    prev_close = float(before['Close'].iloc[-1]) if not before.empty else None
    return session, bars, prev_close


def _rvol(session: pd.DataFrame, bars: pd.DataFrame, phase: str):
    """The session's volume so far against the median of the same window (same minutes) on earlier days."""
    vol = float(session['Volume'].sum()) if 'Volume' in session else 0.0
    if vol <= 0:
        return None
    lo = SPANS[phase][0]
    end = session.index[-1].hour * 60 + session.index[-1].minute
    minutes = bars.index.hour * 60 + bars.index.minute
    window = bars[(minutes >= lo) & (minutes <= end) & (bars.index.normalize() < session.index[0].normalize())]
    if window.empty:
        return None
    daily = window.groupby(window.index.normalize())['Volume'].sum()
    daily = daily[daily > 0]
    if daily.empty:
        return None
    return vol / float(daily.median())


def _higher_lows(lows: np.ndarray, slack: float, min_bars: int = 6):
    """The session's lows in three parts: the latest part's low holds at or above the earliest part's low (a
    pullback inside the session is fine, a breakdown under its early low is not). None under min_bars bars."""
    if len(lows) < max(min_bars, 3):
        return None
    parts = np.array_split(lows, 3)
    return float(parts[-1].min()) >= float(parts[0].min()) * (1 - slack)


def evaluate(row: dict, phase: str, settings=None, now: datetime.datetime | None = None, bars=None,
             last: float | None = None, path: list[float] | None = None, base: float | None = None) -> dict:
    """
    The checks for one pick in a session phase ('pre', 'regular', 'post' or 'night'): from its 5 minute bars
    (bars, else row['_bars']), or for the night (no bars) from `path` (tonight's quotes) and `base` (the 8 PM
    close). Returns the Tech_* columns plus Tech_Detail (check -> (state, value)) for the GUIs.
    """
    now = now or datetime.datetime.now(datetime.timezone.utc)
    bars = row.get('_bars') if bars is None else bars
    detail = {c: ('na', None) for c in CHECKS}
    move = None
    if phase == 'night':
        quotes = [q for q in (path or []) if _f(q)]
        if quotes:
            last = last if last is not None else quotes[-1]
            if base:
                move = last / base - 1
                detail['hold'] = _hold(base, max(quotes), last, settings)
            hl = _higher_lows(np.array(quotes, dtype=float), setting(settings, 'tech_low_slack'),
                              setting(settings, 'tech_min_bars'))
            if hl is not None:
                detail['higher_lows'] = ('pass' if hl else 'fail', None)
        if move is None:
            move = _f(row.get('Session_Move'))
        prev_close = base
    else:
        session, allbars, prev_close = session_bars(bars, phase, now)
        n = 0 if session is None else len(session)
        lo, hi = SPANS[phase]
        if n:
            end = session.index[-1].hour * 60 + session.index[-1].minute + 5
            slots = max(1.0, (min(end, hi) - lo) / 5)
            coverage = n / slots
        enough = n >= setting(settings, 'tech_min_bars')
        dense = enough and coverage >= setting(settings, 'tech_min_coverage')
        if n:
            close = session['Close'].astype(float)
            last = last if last is not None else float(close.iloc[-1])
            vol = session['Volume'].astype(float) if 'Volume' in session else pd.Series(0.0, index=session.index)
            typical = (session['High'].astype(float) + session['Low'].astype(float) + close) / 3
            vwap = float((typical * vol).sum() / vol.sum()) if vol.sum() > 0 else float(typical.mean())
            if dense:                       # thin or early sessions: VWAP / lows are noise, 'na'
                detail['vwap'] = ('pass' if last >= vwap else 'fail', vwap)
            start, high = float(session['Open'].iloc[0]), float(session['High'].max())
            ref = prev_close if prev_close and phase != 'regular' else start
            if enough or phase != 'regular':  # pre / post measure from the last close: a move is a move
                detail['hold'] = _hold(ref, high, last, settings)
            rv = _rvol(session, allbars, phase)
            if rv is not None:
                detail['rvol'] = ('pass' if rv >= setting(settings, 'tech_min_rvol') else 'fail', rv)
            hl = _higher_lows(session['Low'].astype(float).to_numpy(), setting(settings, 'tech_low_slack'),
                              setting(settings, 'tech_min_bars')) if dense else None
            if hl is not None:
                detail['higher_lows'] = ('pass' if hl else 'fail', None)
            if prev_close:
                move = last / prev_close - 1
        # the RVOL column (the day so far against the 20 day average) once the session has run tech_min_bars bars:
        # at the open it is near 0 for every stock
        if detail['rvol'][0] == 'na' and phase == 'regular' and enough and _f(row.get('RVOL')) is not None:
            rv = _f(row.get('RVOL'))
            detail['rvol'] = ('pass' if rv >= setting(settings, 'tech_min_rvol') else 'fail', rv)
        if move is None:
            move = _f(row.get('Session_Move')) if phase != 'regular' else _f(row.get('Change'))
    adr = _f(row.get('ADR_Pct')) or _f(row.get('ATR_Pct'))
    if adr and adr > 0 and move is not None:
        mult = max(move, 0.0) / adr
        detail['extension'] = ('pass' if mult <= setting(settings, 'tech_max_adr') else 'fail', mult)
    rsi = _f(row.get('RSI_14'))
    if rsi is not None:
        detail['rsi'] = ('pass' if rsi <= setting(settings, 'tech_max_rsi') else 'fail', rsi)
    direction = row.get('Direction')
    if isinstance(direction, str) and direction and direction != 'Warmup':      # Bullish / Bearish / Sideways / Mixed
        detail['trend'] = ('fail' if direction == 'Bearish' else 'pass', direction)
    return verdict(detail, settings)


def _hold(ref: float, high: float, last: float, settings):
    """The 'hold' check: the share of the session's gain (ref -> high) the last price keeps. Under
    HOLD_NOISE of gain there is nothing to hold: 'na' while the price is within HOLD_NOISE of ref, a fail under it."""
    if not ref:
        return ('na', None)
    if (high - ref) / ref < HOLD_NOISE:
        return ('fail', -1.0) if last / ref - 1 < -HOLD_NOISE else ('na', None)
    held = (last - ref) / (high - ref)
    return ('pass' if held >= setting(settings, 'tech_min_hold') else 'fail', held)


def verdict(detail: dict, settings=None) -> dict:
    required = set(setting(settings, 'tech_required'))
    failed = [c for c in CHECKS if detail[c][0] == 'fail' and c in required]
    passed = [c for c in CHECKS if detail[c][0] == 'pass']
    known = [c for c in CHECKS if detail[c][0] != 'na']
    need = int(setting(settings, 'tech_min_data'))
    ok = not failed and len(known) >= need
    refusal = ''
    if failed:
        refusal = 'technical check failed: ' + ', '.join(_fail_text(c, detail[c][1], settings) for c in failed)
    elif not ok:
        refusal = f"insufficient technical data ({len(known)} of {need} checks have data)"
    return {'Tech_Pass': bool(ok), 'Tech_Passed': f"{len(passed)}/{len(known)}",
            'Tech_Checks': ';'.join(f"{c}={detail[c][0]}" for c in CHECKS),
            'Tech_Reasons': reasons(detail, settings), 'Tech_Refusal': refusal, 'Tech_Detail': detail}


def reasons(detail: dict, settings=None) -> str:
    """The public reason text: the confirmed checks in plain words, e.g. 'Above VWAP, RVOL 4.2x, higher lows'."""
    out = []
    for c in CHECKS:
        state, value = detail[c]
        if state != 'pass':
            continue
        if c == 'vwap':
            out.append('Above VWAP')
        elif c == 'hold':
            out.append('holding gains')
        elif c == 'rvol':
            out.append(f"RVOL {value:.1f}x" if value is not None else 'RVOL up')
        elif c == 'higher_lows':
            out.append('higher lows')
        elif c == 'extension':
            out.append(f"room to {setting(settings, 'tech_max_adr'):g}x ADR ({value:.1f}x now)")
        elif c == 'rsi':
            out.append(f"RSI {value:.0f}")
        elif c == 'trend':
            out.append('daily trend up' if value == 'Bullish' else 'daily trend not bearish')
    text = ', '.join(out)
    return text[:1].upper() + text[1:] if text else 'No technical confirmation yet'


def _fail_text(c: str, value, settings) -> str:
    if c == 'vwap':
        return f"under VWAP {value:.2f}" if value else 'under VWAP'
    if c == 'hold':
        return f"gave back the session's gains (holds {max(value, -1):.0%})" if value is not None else 'gains not held'
    if c == 'rvol':                     # no value: the candles' own RVOL check (broker/trader.py _candle_fill)
        return f"RVOL {value:.1f}x < {setting(settings, 'tech_min_rvol'):g}x" if value is not None else 'low RVOL'
    if c == 'higher_lows':
        return 'lower lows'
    if c == 'extension':
        return f"extended {value:.1f}x ADR > {setting(settings, 'tech_max_adr'):g}x"
    if c == 'rsi':
        return f"RSI {value:.0f} > {setting(settings, 'tech_max_rsi'):g}"
    if c == 'trend':
        return 'daily trend bearish'
    return c


def apply(row: dict, phase: str, settings=None, now=None, **kw) -> bool:
    """Evaluate and store the Tech_* columns on the row; True when the gate is off or the row passes."""
    out = evaluate(row, phase, settings, now, **kw)
    row.update(out)
    return (not setting(settings, 'tech_gate')) or out['Tech_Pass']


def gate(rows: list[dict], phase: str, settings, now, log, label: str) -> list[dict]:
    """The rows that pass (all of them, with their Tech_* columns, when the gate is off); refusals logged."""
    keep = []
    for r in rows:
        if 'Tech_Pass' not in r or r.get('_tech_phase', phase) != phase:
            r.update(evaluate(r, phase, settings, now))
            r['_tech_phase'] = phase
        if r['Tech_Pass'] or not setting(settings, 'tech_gate'):
            keep.append(r)
        else:
            log.info("  %s %s refused: %s (%s)", label, r.get('Ticker'), r['Tech_Refusal'], r['Tech_Checks'])
    return keep


def daily_reads(df) -> dict:
    """RSI_14, ADR_Pct and the daily trend (Direction) from daily bars, for picks no SIP analysis has read (the
    overnight list's candidates): the same indicators and trend vote as the analyzer (indicators.py)."""
    out = {}
    if df is None or getattr(df, 'empty', True) or len(df) < 30:
        return out
    try:
        from .daytrade import daily_profile
        from .indicators import calculate_indicators, classify_trend
        d = classify_trend(calculate_indicators(df))
        last = d.iloc[-1]
        rsi = _f(last.get('RSI_14'))
        if rsi is not None:
            out['RSI_14'] = rsi
        trend = last.get('Trend')
        if trend in ('Bullish', 'Bearish', 'Sideways'):
            out['Direction'] = trend
        adr = _f(daily_profile(df).get('ADR_Pct'))
        if adr:
            out['ADR_Pct'] = adr
    except Exception:           # noqa: BLE001 - no reads: those checks are 'na'
        pass
    return out
