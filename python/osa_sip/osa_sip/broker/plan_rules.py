# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Trading plan rules as trader options (the owner's Trading_Plan, 2026-10-30, for the personal core). Pure functions on
5 minute bars and the trade settings, no I/O. Every rule is off by default (broker/settings.py), so a core that
does not turn them on (Public) trades exactly as before.

  position_pct_of_capital / position_lot   position = capital x pct / price shares, round lots when it allows
  add_enabled false                        one buy at Buy_Start: no averaging down on a day trade
  entry_gate                               at / under VWAP (or at most entry_vwap_max_over_pct over it), RSI 14
                                           under entry_rsi_max and falling, and in an uptrend a red candle first
  pressure_exits                           no exit under target_min_pct but the stop or back to cost once it got
                                           there; a trailing stop from trail_from_pct (trail_pct under the high,
                                           trail_wide_pct from trail_wide_from_pct); from fade_from_pct (at least
                                           target_min_pct) sell when buyer pressure fades
  post_news_only, pre_blackout_start/end   after hours only on news; no pre-market buys in the 7:00 swings
  resting_breakeven_pct / _trail_from_pct  the stop itself raised to cost, then trailing the high (a resting stop
                                           order in the regular session, watched outside it)
  max_trades_per_day / max_tickers_scope   no new ticker once this many were bought (filled) today / this session

Buyer pressure is a proxy read from the bars we have (the plan reads level 2 and the tape, which we do not get):
up-bar vs down-bar volume, the volume trend, where the last bar closed in its range and the VWAP slope. Webull's
level 2 data (a paid OpenAPI subscription) could replace this read later.
"""

from __future__ import annotations

import datetime
import math

import pandas as pd

from .strategy import num, px

FADE_VOTES = 2          # buyer pressure has faded when this many of the reads say sellers


def bars_to(bars: pd.DataFrame | None, now: datetime.datetime) -> pd.DataFrame:
    """The bars up to now (naive Eastern index), else an empty frame."""
    if bars is None or getattr(bars, 'empty', True):
        return pd.DataFrame()
    df = bars
    if df.index.tz is not None:
        df = df.tz_convert('America/New_York').tz_localize(None)
    return df[df.index <= pd.Timestamp(now)]


def session_bars(bars: pd.DataFrame | None, now: datetime.datetime) -> pd.DataFrame:
    """Today's bars up to now (naive Eastern index), else an empty frame."""
    df = bars_to(bars, now)
    return df[df.index.date == now.date()] if not df.empty else df


def vwap(day: pd.DataFrame) -> pd.Series:
    """The session VWAP; bars without volume (Yahoo's extended hours) count each bar once."""
    typical = (day['High'] + day['Low'] + day['Close']) / 3
    vol = day['Volume'].fillna(0) if 'Volume' in day else pd.Series(0.0, index=day.index)
    if vol.sum() <= 0:
        vol = pd.Series(1.0, index=day.index)
    cum = vol.cumsum().replace(0, math.nan)
    return (typical * vol).cumsum() / cum


def rsi(close: pd.Series, length: int = 14) -> pd.Series:
    """Wilder's RSI."""
    delta = close.diff()
    gain = delta.clip(lower=0).ewm(alpha=1 / length, adjust=False).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1 / length, adjust=False).mean()
    rs = gain / loss.replace(0, math.nan)
    return (100 - 100 / (1 + rs)).fillna(100.0)


def entry_gate_reason(bars: pd.DataFrame | None, now: datetime.datetime, last: float | None, settings) -> str:
    """'' when the plan allows a buy now, else why not."""
    if not settings.entry_gate:
        return ''
    day = session_bars(bars, now)
    if len(day) < 3:
        return 'entry gate: not enough bars today'
    last = last if last is not None else float(day['Close'].iloc[-1])
    vw = num(vwap(day).iloc[-1])
    if vw and last > vw * (1 + settings.entry_vwap_max_over_pct / 100):
        return f"entry gate: {last:.2f} is over VWAP {vw:.2f} by more than {settings.entry_vwap_max_over_pct:g}%"
    r = rsi(bars_to(bars, now)['Close'].dropna())     # earlier days warm it up
    if len(r) >= 2:
        now_rsi, before = float(r.iloc[-1]), float(r.iloc[-2])
        if now_rsi >= settings.entry_rsi_max:
            return f"entry gate: RSI {now_rsi:.0f} not under {settings.entry_rsi_max:g}"
        if now_rsi > before:
            return f"entry gate: RSI {now_rsi:.0f} rising (wait for it to drop)"
    if settings.entry_red_candle and uptrend(day):
        bar = day.iloc[-1]
        if not bar['Close'] < bar['Open']:
            return 'entry gate: uptrend, waiting for a red candle'
    return ''


def uptrend(day: pd.DataFrame) -> bool:
    """EMA 9 over EMA 20 of today's closes, and the last close over its VWAP."""
    if len(day) < 3:
        return False
    close = day['Close']
    return bool(close.ewm(span=9, adjust=False).mean().iloc[-1] > close.ewm(span=20, adjust=False).mean().iloc[-1]
                and close.iloc[-1] > vwap(day).iloc[-1])


def buyer_pressure(day: pd.DataFrame, n: int = 6, fade_votes: int = FADE_VOTES, volume_dry: float = 0.6,
                   close_range: float = 0.4) -> dict:
    """The proxy read of the last n bars: each read 'buyers', 'sellers' or None (unknown), and faded when
    FADE_VOTES or more say sellers."""
    out = {'up_volume': None, 'volume_trend': None, 'close_in_range': None, 'vwap_slope': None, 'faded': False}
    if day is None or len(day) < 3:
        return out
    tail = day.iloc[-n:]
    vol = tail['Volume'].fillna(0) if 'Volume' in tail else pd.Series(0.0, index=tail.index)
    if vol.sum() > 0:
        up = vol[tail['Close'] >= tail['Open']].sum()
        out['up_volume'] = 'buyers' if up >= vol.sum() / 2 else 'sellers'
        half = max(1, len(tail) // 2)
        recent, before = vol.iloc[-half:].mean(), vol.iloc[:-half].mean() if len(tail) > half else math.nan
        if before == before and before > 0:
            # volume drying up on the way down, or heavier volume on red bars: sellers
            out['volume_trend'] = ('sellers' if recent < volume_dry * before or
                                   (recent > before and tail['Close'].iloc[-1] < tail['Open'].iloc[-1]) else 'buyers')
    bar = day.iloc[-1]
    rng = bar['High'] - bar['Low']
    if rng > 0:
        out['close_in_range'] = 'buyers' if (bar['Close'] - bar['Low']) / rng >= close_range else 'sellers'
    vw = vwap(day)
    if len(vw) >= 4 and vw.iloc[-4] == vw.iloc[-4]:
        out['vwap_slope'] = 'buyers' if vw.iloc[-1] >= vw.iloc[-4] and bar['Close'] >= vw.iloc[-1] else 'sellers'
    votes = [v for k, v in out.items() if k != 'faded']
    out['faded'] = sum(1 for v in votes if v == 'sellers') >= fade_votes
    return out


def pressure_exit(avg_cost: float, last: float, high: float | None, day: pd.DataFrame, settings) -> str:
    """'' to hold, else why to sell now (pressure_exits). The resting stop still covers the downside; this
    adds the breakeven rule (back to cost once target_min_pct was reached), the trailing stop from trail_from_pct
    of the high (trail_pct under it, trail_wide_pct from trail_wide_from_pct) and the buyer pressure fade from
    fade_from_pct."""
    if not settings.pressure_exits or not avg_cost or last is None:
        return ''
    gain = (last / avg_cost - 1) * 100
    best = max(high or last, last)
    best_gain = (best / avg_cost - 1) * 100
    if best_gain >= settings.target_min_pct and last <= avg_cost:
        return f"back to cost {avg_cost:.2f} after reaching +{best_gain:.1f}%"
    if best_gain >= settings.trail_from_pct:
        wide = settings.trail_wide_from_pct > 0 and best_gain >= settings.trail_wide_from_pct
        pct = settings.trail_wide_pct if wide else settings.trail_pct
        trail = best * (1 - pct / 100)
        if last <= trail:
            return f"trailing stop {trail:.2f} ({pct:g}% under the high {best:.2f})"
    if gain < max(settings.target_min_pct, settings.fade_from_pct):
        return ''
    read = buyer_pressure(day, settings.pressure_bars, int(getattr(settings, 'pressure_fade_votes', FADE_VOTES)),
                          getattr(settings, 'pressure_volume_dry', 0.6), getattr(settings, 'pressure_close_range', 0.4))
    if read['faded']:
        sellers = ', '.join(k for k, v in read.items() if v == 'sellers')
        return f"buyer pressure faded at +{gain:.1f}% ({sellers})"
    return ''


def ratchet_stop(avg_cost: float, high: float | None, settings) -> float | None:
    """The stop the plan raises the position's stop to (never lowers it), or None: to cost (+ the pad) once the high
    reached resting_breakeven_pct, and from resting_trail_from_pct trail_pct (trail_wide_pct from
    trail_wide_from_pct) under the high. A resting stop order at the broker in the regular session, so it
    triggers between the trader's passes; outside 9:30-16:00 the trader watches it."""
    if not avg_cost or high is None:
        return None
    best = (high / avg_cost - 1) * 100
    out = None
    if settings.resting_breakeven_pct > 0 and best >= settings.resting_breakeven_pct:
        out = avg_cost * (1 + settings.resting_breakeven_pad_pct / 100)
    if settings.resting_trail_from_pct > 0 and best >= settings.resting_trail_from_pct:
        wide = settings.trail_wide_from_pct > 0 and best >= settings.trail_wide_from_pct
        out = max(out or 0.0, high * (1 - (settings.trail_wide_pct if wide else settings.trail_pct) / 100))
    return px(out) if out else None


def position_cap(settings, capital: float | None) -> float | None:
    """The plan's position cap in dollars (position_pct_of_capital of the day's capital), else None."""
    if settings.position_pct_of_capital <= 0 or not capital:
        return None
    return capital * settings.position_pct_of_capital / 100


def runner_dollars(runner_position_dollars: float, cut: float, cap: float | None) -> float:
    """A runner's position dollars: runner_position_dollars times the list limit's own cuts (never more than 1:
    extended hours, a losing session, the owner), and never over the plan's % of capital (cap)."""
    dollars = runner_position_dollars * max(0.0, min(1.0, cut))
    return min(dollars, cap) if cap is not None and cap > 0 else dollars


def round_lot(shares: int, lot: int) -> int:
    """Round down to whole lots once the position is at least one lot."""
    if lot > 0 and shares >= lot:
        return shares - shares % lot
    return shares


def in_blackout(start: str, end: str, now: datetime.datetime) -> bool:
    """now from start to end (HH:MM; the same time or malformed: never)."""
    try:
        start, end = (datetime.datetime.strptime(str(t).strip(), '%H:%M').time() for t in (start, end))
    except ValueError:
        return False
    return start <= now.time() < end


def has_news(row: dict) -> bool:
    return bool((num(row.get('News_Count')) or 0) > 0 or str(row.get('Latest_News') or '').strip()
                not in ('', 'nan', 'None'))


def session_reason(row: dict, phase: str | None, now: datetime.datetime, settings, traded: int) -> str:
    """The plan's session and trade-count rules: '' or why no new entry. traded: tickers bought (filled) in
    the scope (max_tickers_scope: today, or this session)."""
    if settings.max_trades_per_day > 0 and traded >= settings.max_trades_per_day:
        where = 'this session' if settings.max_tickers_scope == 'session' else 'today'
        return f"{traded} tickers bought {where} (max_trades_per_day {settings.max_trades_per_day})"
    if phase == 'pre' and in_blackout(settings.pre_blackout_start, settings.pre_blackout_end, now):
        return f"pre-market blackout {settings.pre_blackout_start}-{settings.pre_blackout_end}"
    if phase == 'post' and settings.post_news_only and not has_news(row):
        return 'after hours: no news or catalyst'
    return ''


def _closes(bars: pd.DataFrame) -> pd.Series:
    return bars['Close'].astype(float)


def momentum_fade(bars5: pd.DataFrame, min_move_pct: float = 15.0, decline_bars: int = 3) -> str:
    """'' or why a buy now would chase a fading spike (design rule 11/02 WETO: bought at the top of a 0.78 -> 1.06 run with
    the MACD histogram already shrinking): after a min_move_pct+ move inside the last 60 minutes (12 closed 5 minute
    bars, low to the high after it), the 5 minute MACD (12 / 26 / 9) histogram fell decline_bars bars in a row, or
    the MACD line crossed under its signal in that hour."""
    if bars5 is None or len(bars5) < 30:
        return ''
    last = bars5.iloc[-12:]
    hi_at = last['High'].astype(float).idxmax()
    lo = float(last.loc[:hi_at, 'Low'].astype(float).min())
    move = (float(last.loc[hi_at, 'High']) / lo - 1) * 100 if lo > 0 else 0.0
    if move < min_move_pct:
        return ''
    c = _closes(bars5)
    macd = c.ewm(span=12, adjust=False).mean() - c.ewm(span=26, adjust=False).mean()
    sig = macd.ewm(span=9, adjust=False).mean()
    hist = (macd - sig).values
    if len(hist) > decline_bars and all(hist[-i] < hist[-i - 1] for i in range(1, decline_bars + 1)):
        return f"momentum fading: up {move:.0f}% in the hour, the 5m MACD histogram down {decline_bars} bars"
    below = (macd < sig).values[-12:]
    if below[-1] and not below.all():
        return f"momentum fading: up {move:.0f}% in the hour, the 5m MACD crossed under its signal"
    return ''


def extended_wait(bars5: pd.DataFrame, last: float, max_ext_pct: float = 12.0, near_pct: float = 1.0) -> str:
    """'' or why to wait: the price more than max_ext_pct over the 5 minute SMA50 buys only within near_pct of the
    5 minute EMA20 or the session VWAP, whichever is higher (a pullback, not the top of the range)."""
    if bars5 is None or len(bars5) < 50 or not last:
        return ''
    c = _closes(bars5)
    sma50 = float(c.iloc[-50:].mean())
    if last <= sma50 * (1 + max_ext_pct / 100):
        return ''
    ema20 = float(c.ewm(span=20, adjust=False).mean().iloc[-1])
    day = bars5[bars5.index.date == bars5.index[-1].date()]
    vol = day['Volume'].astype(float).fillna(0)
    typical = (day['High'].astype(float) + day['Low'].astype(float) + day['Close'].astype(float)) / 3
    vwap = float((typical * vol).sum() / vol.sum()) if vol.sum() > 0 else ema20
    anchor = max(ema20, vwap)
    if last <= anchor * (1 + near_pct / 100):
        return ''
    return (f"extended {100 * (last / sma50 - 1):.0f}% over the 5m SMA50: waiting for a pullback to "
            f"{anchor:.4g} (EMA20 / VWAP)")
