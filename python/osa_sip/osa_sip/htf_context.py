# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Higher-timeframe context (design rule 11/02, WETO: a news buy at 0.99 into the 1.00-1.06 resistance of a long daily
downtrend; its 4 hour chart was still bullish that day): the 4 hour bias, the daily trend and the nearest
resistance / support, for the news / runner entry rule htf_resistance_block, the loss review and the trade packets.

  4h bias     bullish when 2 of 3 hold: (a) the 4h Parabolic SAR under the price, (b) the close over the 4h EMA20 AND
              the 4h MA50, (c) the last 4h bar's volume >= 2x its 20 bar average with a close over its open; bearish
              when 2 of 3 hold the other way (SAR over the price; close under both; the big volume bar closing down);
              else neutral. The 3 components are recorded.
  daily trend context only: the price against the daily SMA50 / SMA200 and their 5 day slopes.
  levels      prior swing highs / lows (a high over the 2 bars each side, a low under them) and congestion (3+ bar
              highs or lows within 1.5 % of each other) on the daily and 4 hour bars of the last 60 trading days;
              the nearest resistance at or over the price (a level the price is less than 1 % over counts: an
              unconfirmed breakout) and the nearest support under it, with their % distance.
  rule        htf_blocks(ctx, pct): the 4h bias bearish AND the price within pct % under the nearest resistance (or
              less than 1 % over it). A bullish or neutral 4h never blocks.

4 hour bars are the 60 minute bars on the US session grid: 04:00-08:00, 08:00-12:00, 12:00-16:00, 16:00-20:00 ET.
htf_context() is pure (bars passed in); fetch() gets the daily (300 days) and 60 minute bars of several symbols in
one batched request each (Alpaca SIP), cached per day under $OSA_DATA/var/osa_sip/cache/htf/<day>/.
"""
from __future__ import annotations

import datetime
import json
import math
import os
import time
from pathlib import Path

import pandas as pd

ET = 'America/New_York'
CLUSTER_PCT = 1.5
BREAKOUT_PCT = 1.0
LOOKBACK_DAYS = 60
TODAY_TTL_SEC = 1800


def _psar(b: pd.DataFrame, af0: float = 0.02, step: float = 0.02, amax: float = 0.2):
    """(sar, 'up' | 'down') of the last bar (Wilder's Parabolic SAR)."""
    if b is None or len(b) < 3:
        return None, None
    hi, lo = b['High'].astype(float).values, b['Low'].astype(float).values
    up, af, ep, sar = True, af0, hi[0], lo[0]
    for i in range(1, len(b)):
        sar = sar + af * (ep - sar)
        if up:
            sar = min(sar, lo[i - 1], lo[i - 2] if i > 1 else lo[i - 1])
            if lo[i] < sar:
                up, sar, ep, af = False, ep, lo[i], af0
            elif hi[i] > ep:
                ep, af = hi[i], min(amax, af + step)
        else:
            sar = max(sar, hi[i - 1], hi[i - 2] if i > 1 else hi[i - 1])
            if hi[i] > sar:
                up, sar, ep, af = True, ep, hi[i], af0
            elif lo[i] < ep:
                ep, af = lo[i], min(amax, af + step)
    return float(sar), ('up' if up else 'down')


def _r(x, n=4):
    return None if x is None or (isinstance(x, float) and math.isnan(x)) else round(float(x), n)


def to_4h(m60: pd.DataFrame) -> pd.DataFrame:
    """60 minute bars (ET index) as 4 hour bars on the 04 / 08 / 12 / 16 grid (empty bins dropped)."""
    if m60 is None or m60.empty:
        return pd.DataFrame()
    b = m60.resample('4h', label='left', closed='left', origin='start_day').agg(
        {'Open': 'first', 'High': 'max', 'Low': 'min', 'Close': 'last', 'Volume': 'sum'})
    return b.dropna(subset=['Close'])


def bias_4h(b4: pd.DataFrame) -> dict:
    """{'bias', 'sar_below', 'above_mas', 'below_mas', 'vol_up', 'vol_down', 'sar', 'ema20', 'ma50', ...}."""
    if b4 is None or len(b4) < 5:
        return {'bias': 'unknown', 'bars': 0 if b4 is None else len(b4)}
    c = b4['Close'].astype(float)
    last = float(c.iloc[-1])
    sar, trend = _psar(b4.iloc[-120:])
    ema20 = float(c.ewm(span=20, adjust=False).mean().iloc[-1])
    ma50 = float(c.iloc[-50:].mean())
    vol = b4['Volume'].astype(float)
    avg = float(vol.iloc[-21:-1].mean()) if len(vol) > 1 else 0.0
    big = avg > 0 and float(vol.iloc[-1]) >= 2 * avg
    up_bar = float(b4['Close'].iloc[-1]) > float(b4['Open'].iloc[-1])
    down_bar = float(b4['Close'].iloc[-1]) < float(b4['Open'].iloc[-1])
    comp = {'sar_below': trend == 'up', 'above_mas': last > ema20 and last > ma50, 'vol_up': bool(big and up_bar),
            'sar_above': trend == 'down', 'below_mas': last < ema20 and last < ma50, 'vol_down': bool(big and down_bar)}
    bull = comp['sar_below'] + comp['above_mas'] + comp['vol_up']
    bear = comp['sar_above'] + comp['below_mas'] + comp['vol_down']
    bias = 'bullish' if bull >= 2 else 'bearish' if bear >= 2 else 'neutral'
    return {'bias': bias, **comp, 'sar': _r(sar), 'ema20': _r(ema20), 'ma50': _r(ma50), 'close': _r(last),
            'vol_ratio': _r(float(vol.iloc[-1]) / avg, 2) if avg else None, 'bars': len(b4)}


def daily_trend(d: pd.DataFrame, price: float) -> dict:
    if d is None or len(d) < 5:
        return {'trend': 'unknown'}
    c = d['Close'].astype(float)
    out = {}
    for n in (50, 200):
        if len(c) >= n:
            sma = c.rolling(n).mean()
            now, before = float(sma.iloc[-1]), float(sma.iloc[-6]) if len(sma.dropna()) > 5 else float('nan')
            out[f'sma{n}'] = _r(now)
            out[f'sma{n}_slope_pct'] = _r((now / before - 1) * 100, 2) if before and not math.isnan(before) else None
            out[f'above_sma{n}'] = price > now
    down = (out.get('sma50') is not None and not out.get('above_sma50') and (out.get('sma50_slope_pct') or 0) < 0) or \
        (out.get('sma200') is not None and not out.get('above_sma200') and (out.get('sma200_slope_pct') or 0) < 0)
    up = out.get('above_sma50') and (out.get('sma50_slope_pct') or 0) > 0
    out['trend'] = 'down' if down else 'up' if up else 'flat'
    return out


def _swings(b: pd.DataFrame, k: int = 2) -> tuple[list, list]:
    hi, lo = b['High'].astype(float).values, b['Low'].astype(float).values
    highs, lows = [], []
    for i in range(k, len(b) - k):
        if hi[i] == max(hi[i - k:i + k + 1]) and hi[i] > max(max(hi[i - k:i]), max(hi[i + 1:i + k + 1])):
            highs.append(hi[i])
        if lo[i] == min(lo[i - k:i + k + 1]) and lo[i] < min(min(lo[i - k:i]), min(lo[i + 1:i + k + 1])):
            lows.append(lo[i])
    return highs, lows


def _clusters(values: list, pct: float = CLUSTER_PCT, need: int = 3) -> list:
    """Levels where `need`+ values sit within pct % of each other (their mean)."""
    vs = sorted(v for v in values if v and v > 0)
    out, i = [], 0
    while i < len(vs):
        j = i
        while j + 1 < len(vs) and vs[j + 1] <= vs[i] * (1 + pct / 100):
            j += 1
        if j - i + 1 >= need:
            out.append(sum(vs[i:j + 1]) / (j - i + 1))
            i = j + 1
        else:
            i += 1
    return out


def levels(d: pd.DataFrame, b4: pd.DataFrame, price: float) -> dict:
    """The nearest resistance (a level at or over the price, or under it by less than BREAKOUT_PCT) and support."""
    cand = []
    for name, b in (('daily', d), ('4h', b4)):
        if b is None or b.empty:
            continue
        x = b.iloc[-LOOKBACK_DAYS:] if name == 'daily' else b.iloc[-LOOKBACK_DAYS * 4:]
        hs, ls = _swings(x)
        cand += [(v, f'{name} swing high') for v in hs] + [(v, f'{name} swing low') for v in ls]
        cand += [(v, f'{name} congestion') for v in _clusters(list(x['High'].astype(float)) + list(x['Low'].astype(float)))]
    above = [(v, k) for v, k in cand if v >= price * (1 - BREAKOUT_PCT / 100)]
    below = [(v, k) for v, k in cand if v < price * (1 - BREAKOUT_PCT / 100)]
    res = min(above, key=lambda x: x[0]) if above else None
    sup = max(below, key=lambda x: x[0]) if below else None
    return {'resistance': _r(res[0]) if res else None, 'resistance_kind': res[1] if res else None,
            'resistance_pct': _r((res[0] / price - 1) * 100, 2) if res else None,
            'support': _r(sup[0]) if sup else None, 'support_kind': sup[1] if sup else None,
            'support_pct': _r((sup[0] / price - 1) * 100, 2) if sup else None}


def htf_context(ticker: str, now, daily: pd.DataFrame, b4: pd.DataFrame, price: float) -> dict:
    """The context at `now` (no look-ahead: pass daily bars to the prior day plus today's partial, and 4h bars that
    closed before now; see clip())."""
    return {'ticker': ticker, 'at': str(now)[:19], 'price': _r(price), '4h': bias_4h(b4),
            'daily': daily_trend(daily, price), **levels(daily, b4, price)}


def htf_blocks(ctx: dict, pct: float = 5.0) -> str:
    """'' or why: a bearish 4h with the price within pct % under the nearest resistance (or less than 1 % over it)."""
    if not ctx or (ctx.get('4h') or {}).get('bias') != 'bearish':
        return ''
    d = ctx.get('resistance_pct')
    if d is None or d > pct:
        return ''
    where = f"{d:.1f}% under" if d >= 0 else f"{-d:.1f}% over (unconfirmed)"
    return (f"4h bearish ({'SAR over' if ctx['4h'].get('sar_above') else ''}"
            f"{', under EMA20/MA50' if ctx['4h'].get('below_mas') else ''}"
            f"{', volume down bar' if ctx['4h'].get('vol_down') else ''}) and {where} the "
            f"{ctx.get('resistance_kind')} {ctx.get('resistance')}").replace('(, ', '(')


def _frame(bars: list) -> pd.DataFrame:
    if not bars:
        return pd.DataFrame(columns=['Open', 'High', 'Low', 'Close', 'Volume'])
    df = pd.DataFrame([{'t': b['t'], 'Open': b['o'], 'High': b['h'], 'Low': b['l'], 'Close': b['c'], 'Volume': b['v']}
                       for b in bars])
    df.index = pd.to_datetime(df.pop('t'), utc=True).dt.tz_convert(ET)
    return df[~df.index.duplicated()].sort_index()


def clip(daily: pd.DataFrame, m60: pd.DataFrame, now) -> tuple[pd.DataFrame, pd.DataFrame]:
    """No look-ahead: the daily bars before today, plus today's partial (open .. the last closed 60m bar), and the
    4 hour bars closed by `now`."""
    now = pd.Timestamp(now)
    now = now.tz_localize(ET) if now.tzinfo is None else now.tz_convert(ET)
    h = m60[m60.index + pd.Timedelta(hours=1) <= now] if m60 is not None and not m60.empty else pd.DataFrame()
    b4 = to_4h(h)
    if not b4.empty:
        b4 = b4[b4.index + pd.Timedelta(hours=4) <= now]
    d = daily[daily.index.date < now.date()] if daily is not None and not daily.empty else pd.DataFrame()
    today = h[h.index.date == now.date()] if not h.empty else h
    if not today.empty:
        part = pd.DataFrame([{'Open': float(today['Open'].iloc[0]), 'High': float(today['High'].max()),
                              'Low': float(today['Low'].min()), 'Close': float(today['Close'].iloc[-1]),
                              'Volume': float(today['Volume'].sum())}],
                            index=[pd.Timestamp(now.date()).tz_localize(ET)])
        d = pd.concat([d, part])
    return d, b4


def fetch(symbols, day: str, data_dir=None, bars_many=None) -> dict:
    """{symbol: (daily frame, 60 minute frame)}: one batched request for each kind (Alpaca SIP), cached per day."""
    symbols = sorted(set(symbols))
    from osa_sip.var_paths import sip_cache          # var/osa_sip/cache (proc/osa_sip/cache before 2026-11-02n)
    root = sip_cache(Path(data_dir or os.environ.get('OSA_DATA') or Path.home() / 'osa_data')) / 'htf' / day
    out, need = {}, []
    today = datetime.date.today().isoformat()
    for s in symbols:
        f = root / f'{s}.json'
        try:
            if day >= today and time.time() - f.stat().st_mtime > TODAY_TTL_SEC:
                raise OSError('stale')      # today's bars: kept TODAY_TTL_SEC
            doc = json.loads(f.read_text())
            out[s] = (_frame(doc['daily']), _frame(doc['m60']))
        except (OSError, ValueError, KeyError):
            need.append(s)
    if need:
        if bars_many is None:
            from osa_news import bars as B
            bars_many = B.alpaca_bars_many
        d0 = datetime.datetime.fromisoformat(day)
        end = d0 + datetime.timedelta(days=1)
        # split adjusted: a reverse split must not read as a crash from a far higher price (WETO)
        daily = bars_many(need, d0 - datetime.timedelta(days=430), end, feed='sip', timeout=60, timeframe='1Day',
                          adjustment='split')
        m60 = bars_many(need, d0 - datetime.timedelta(days=95), end, feed='sip', timeout=60, timeframe='1Hour',
                        adjustment='split')
        for s in need:
            out[s] = (_frame(daily.get(s) or []), _frame(m60.get(s) or []))
            if True:                        # a finished day's bars for good, today's for TODAY_TTL_SEC
                try:
                    root.mkdir(parents=True, exist_ok=True)
                    (root / f'{s}.json').write_text(json.dumps({'daily': daily.get(s) or [], 'm60': m60.get(s) or []}))
                except OSError:
                    pass
    return out


def context_at(ticker: str, now, price: float, pair: tuple) -> dict:
    d, h = pair
    dc, b4 = clip(d, h, now)
    return htf_context(ticker, now, dc, b4, price)
