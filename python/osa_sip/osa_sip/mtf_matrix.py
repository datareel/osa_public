# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
the owner's per-trade indicator checklist (11/02): 9 indicators on 4 timeframes, scored per timeframe, recorded on
every entry and, with mtf_gate on, checked right before any buy ("Before any trade, news or not, candle or not, we
need to check the technicals on the 1, 5, 15, and 4 hour charts").

  timeframes  1m (the cached 1 minute bars, bar_cache.py, plus the 3 prior trading days), 5m and 15m (resampled
              from those 1 minute bars), 4h (the split-adjusted 60 minute history of htf_context.fetch, today's hours
              rebuilt from the 1 minute bars, on the 04/08/12/16 grid). Only bars closed by T: no look-ahead.
  checks      a bullish point each: close over EMA9, EMA20, SMA50, SMA200, the session VWAP (resets each day; on the
              4h bars the day's VWAP of the 4h bars); Parabolic SAR (0.02 / 0.2) under the price; MACD (12, 26, 9)
              over its signal with the histogram rising; StochRSI (14, 14, 3, 3) K over D and K not over 80;
              ADX(14) over 20 with +DI over -DI. A check whose indicator is still warming up is 'na' (not counted).
  score       the bullish points of the counted checks, 'score/n'. label: bull when score >= 2/3 of n (6 of 9),
              bear when score <= 1/3 of n (3 of 9), neutral between; 'na' when fewer than MIN_CHECKS checks count.
  alignment   align = how many of the 4 timeframes are bull (bear = how many are bear).
  gate        mtf_gate (default off): refuse a buy when mtf_gate_bear_tfs or more timeframes are bear (0: that
              part off), or (mtf_gate_4h_5m) when the 4h AND the 5m are both bear. 'na' never counts as bear: no
              data, no refusal (fail open).

matrix(m1, m60, now) is pure. for_ticker() gets the bars (cached per ticker per minute) and never raises.
"""
from __future__ import annotations

import datetime
import json
import logging
import os
import time
from pathlib import Path

import numpy as np
import pandas as pd

from . import indicators as ind

log = logging.getLogger('osa_sip.mtf_matrix')

ET = 'America/New_York'
TFS = ('1m', '5m', '15m', '4h')       # the entry grid (align / bear / the gate count these)
DAILY = 'D'                          # the 5th timeframe: the daily, for hold / carry (daily_bearish)
CHECKS = ('ema9', 'ema20', 'sma50', 'sma200', 'vwap', 'sar', 'macd', 'stochrsi', 'adx')
BULL_FRAC = 2 / 3
BEAR_FRAC = 1 / 3
MIN_CHECKS = 5
PRIOR_DAYS = 3
FETCH_TIMEOUT = 6
VERSION = 1


# ---- the pure part ----

def _naive(df: pd.DataFrame | None) -> pd.DataFrame:
    if df is None or len(df) == 0:
        return pd.DataFrame(columns=['Open', 'High', 'Low', 'Close', 'Volume'], dtype=float,
                            index=pd.DatetimeIndex([]))
    df = df[['Open', 'High', 'Low', 'Close', 'Volume']].astype(float)
    if df.index.tz is not None:
        df = df.copy()
        df.index = df.index.tz_convert(ET).tz_localize(None)
    return df[~df.index.duplicated(keep='last')].sort_index()


def _now(now) -> pd.Timestamp:
    t = pd.Timestamp(now)
    return t.tz_convert(ET).tz_localize(None) if t.tzinfo is not None else t


AGG = {'Open': 'first', 'High': 'max', 'Low': 'min', 'Close': 'last', 'Volume': 'sum'}


def resample(m1: pd.DataFrame, minutes: int, now) -> pd.DataFrame:
    """Closed bars of `minutes` (midnight grid) from 1 minute bars: a bin still open at `now` is dropped."""
    if m1.empty:
        return m1
    b = m1.resample(f'{minutes}min', label='left', closed='left').agg(AGG).dropna(subset=['Close'])
    return b[b.index + pd.Timedelta(minutes=minutes) <= _now(now)]


def frames(m1, m60, now) -> dict:
    """{tf: closed OHLCV bars at `now`} (naive Eastern)."""
    t = _now(now)
    m1 = _naive(m1)
    m1 = m1[m1.index + pd.Timedelta(minutes=1) <= t]
    h = _naive(m60)
    h = h[h.index + pd.Timedelta(hours=1) <= t]
    if not m1.empty:                    # today's (and the cached days') hours from the 1 minute bars
        h1 = m1.resample('60min', label='left', closed='left').agg(AGG).dropna(subset=['Close'])
        h = pd.concat([h[h.index < h1.index[0]], h1]).sort_index()
    b4 = h.resample('4h', label='left', closed='left').agg(AGG).dropna(subset=['Close']) if not h.empty else h
    if not b4.empty:
        b4 = b4[b4.index + pd.Timedelta(hours=4) <= t]
    return {'1m': m1, '5m': resample(m1, 5, t), '15m': resample(m1, 15, t), '4h': b4}


def _gt(a, b):
    return None if a is None or b is None or a != a or b != b else bool(a > b)


def tf_checks(b: pd.DataFrame, intraday: bool = True) -> dict:
    """{'checks': {name: True | False | None}, 'values': {...}} on the last closed bar of b."""
    n = len(b)
    out = {k: None for k in CHECKS}
    if n < 3:
        return {'checks': out, 'values': {}, 'bars': n}
    df = ind.calculate_indicators(b, intraday=intraday)     # the daily: a rolling 20 bar VWAP
    last = df.iloc[-1]
    c = float(last['Close'])
    k, d = ind.stoch_rsi(b['Close'])
    adx, pdi, mdi = ind.adx_di(b['High'], b['Low'], b['Close'])
    v = {'close': c, 'ema9': last['EMA_9'] if n >= 9 else np.nan, 'ema20': last['EMA_20'], 'sma50': last['SMA_50'],
         'sma200': last['SMA_200'], 'vwap': last['VWAP'], 'sar': last['PSAR'] if n >= 5 else np.nan,
         'macd': last['MACD'], 'signal': last['MACD_Signal'], 'hist': last['MACD_Hist'],
         'hist_prev': df['MACD_Hist'].iloc[-2], 'k': k.iloc[-1], 'd': d.iloc[-1],
         'adx': adx.iloc[-1], 'pdi': pdi.iloc[-1], 'mdi': mdi.iloc[-1]}
    for name in ('ema9', 'ema20', 'sma50', 'sma200', 'vwap'):
        out[name] = _gt(c, v[name])
    out['sar'] = _gt(c, v['sar'])
    m, h = _gt(v['macd'], v['signal']), _gt(v['hist'], v['hist_prev'])
    out['macd'] = None if m is None or h is None else (m and h)
    kd = _gt(v['k'], v['d'])
    out['stochrsi'] = None if kd is None else (kd and v['k'] <= 80)
    a, di = _gt(v['adx'], 20), _gt(v['pdi'], v['mdi'])
    out['adx'] = None if a is None or di is None else (a and di)
    vals = {key: (None if x is None or x != x else round(float(x), 4)) for key, x in v.items()}
    return {'checks': out, 'values': vals, 'bars': n}


def label(score: int, counted: int) -> str:
    if counted < MIN_CHECKS:
        return 'na'
    if score >= BULL_FRAC * counted - 1e-9:
        return 'bull'
    if score <= BEAR_FRAC * counted + 1e-9:
        return 'bear'
    return 'neutral'


def matrix(m1, m60, now, values: bool = False, daily=None) -> dict:
    """The 9 x 4 checklist at `now`: {'t', 'v', '1m': {'s', 'n', 'l', 'c'}, ..., 'align', 'bear'}; 'c' is the 9
    checks in CHECKS order as '1' (bullish), '0' (not) or '-' (na)."""
    fr = frames(m1, m60, now)
    out = {'t': _now(now).strftime('%Y-%m-%dT%H:%M'), 'v': VERSION}
    for tf in TFS:
        try:
            r = tf_checks(fr[tf])
        except Exception as error:      # noqa: BLE001 - one timeframe's failure: that timeframe 'na'
            log.warning("mtf matrix %s: %s", tf, error)
            r = {'checks': {k: None for k in CHECKS}, 'values': {}, 'bars': 0}
        ch = r['checks']
        counted = [x for x in ch.values() if x is not None]
        score = sum(1 for x in counted if x)
        row = {'s': score, 'n': len(counted), 'l': label(score, len(counted)),
               'c': ''.join('-' if ch[k] is None else '1' if ch[k] else '0' for k in CHECKS)}
        if values:
            row['val'] = r['values']
        out[tf] = row
    if daily is not None and len(daily):
        d = _naive(daily)
        d = d[d.index.normalize() < _now(now).normalize()]         # closed days only (split adjusted)
        try:
            r = tf_checks(d, intraday=False)
            ch = r['checks']
            counted = [x for x in ch.values() if x is not None]
            score = sum(1 for x in counted if x)
            out[DAILY] = {'s': score, 'n': len(counted), 'l': label(score, len(counted)),
                          'c': ''.join('-' if ch[k] is None else '1' if ch[k] else '0' for k in CHECKS)}
            if values:
                out[DAILY]['val'] = r['values']
        except Exception as error:      # noqa: BLE001
            log.warning("mtf matrix daily: %s", error)
    out['daily_bearish'] = daily_bearish(out)
    out['align'] = sum(1 for tf in TFS if out[tf]['l'] == 'bull')
    out['bear'] = sum(1 for tf in TFS if out[tf]['l'] == 'bear')
    return out


def daily_bearish(m: dict | None):
    """The daily is bearish: the last daily close under the daily EMA20 AND the MA50, AND the SAR over it (personal
    11/02 WETO); None when unknown. Not a refusal: longs become session_only with a capped target (profile exits)."""
    c = ((m or {}).get(DAILY) or {}).get('c')
    if not c or len(c) < 6 or '-' in (c[1], c[2], c[5]):
        return None
    return c[1] == '0' and c[2] == '0' and c[5] == '0'


def compact(m: dict | None) -> dict:
    """The record without the indicator values (the entry line / refusal: scores, labels, the 9 checks)."""
    return {k: ({kk: vv for kk, vv in v.items() if kk != 'val'} if isinstance(v, dict) else v)
            for k, v in (m or {}).items()}


def na(reason: str = '') -> dict:
    """The record when nothing could be computed (fail open)."""
    return {'na': reason[:120] or 'no data', 'align': None, 'bear': None}


def text(m: dict | None) -> str:
    """One line: '1m 6/9 bull | 5m 4/9 neutral | 15m 2/9 bear | 4h 7/9 bull | align 2/4'."""
    if not m:
        return '-'
    if m.get('na'):
        return f"na ({m['na']})"
    return ' | '.join(f"{tf} {m[tf]['s']}/{m[tf]['n']} {m[tf]['l']}" for tf in TFS + (DAILY,) if tf in m) + \
        f" | align {m.get('align')}/4" + (' | daily bearish' if m.get('daily_bearish') else '')


def grid(m: dict | None) -> list[list[str]]:
    """[[check, 1m, 5m, 15m, 4h], ...] + the score and label rows, for the Word export and the journal app."""
    if not m or m.get('na'):
        return []
    tfs = TFS + ((DAILY,) if DAILY in m else ())
    rows = [['check'] + list(tfs)]
    for i, k in enumerate(CHECKS):
        rows.append([k] + [{'1': 'Y', '0': '.', '-': 'na'}[m[tf]['c'][i]] if tf in m else 'na' for tf in tfs])
    rows.append(['score'] + [f"{m[tf]['s']}/{m[tf]['n']}" if tf in m else '-' for tf in tfs])
    rows.append(['label'] + [m[tf]['l'] if tf in m else 'na' for tf in tfs])
    return rows


def gate(m: dict | None, bear_tfs: int = 3, both_4h_5m: bool = True, min_align: int = 0) -> str:
    """'' or why the buy is refused: bear_tfs+ timeframes bear (0: off), or the 4h and the 5m both bear, or fewer than
    min_align of the 4 timeframes bull (0: off; a timeframe without data counts as bull: fail open)."""
    if not m or m.get('na'):
        return ''
    scored = [tf for tf in TFS if (m.get(tf) or {}).get('l') not in (None, 'na')]
    if min_align and scored and (m.get('align') or 0) + (len(TFS) - len(scored)) < min_align:     # na counts for
        return f"mtf gate: {m.get('align') or 0} of 4 timeframes bullish (< {min_align}): {text(m)}"
    bears = [tf for tf in TFS if (m.get(tf) or {}).get('l') == 'bear']
    if bear_tfs and len(bears) >= bear_tfs:
        return f"mtf gate: {len(bears)} of 4 timeframes bearish ({', '.join(bears)}): {text(m)}"
    if both_4h_5m and '4h' in bears and '5m' in bears:
        return f"mtf gate: 4h and 5m bearish: {text(m)}"
    return ''


# ---- the bars (trader / tools) ----

def _prior_days(day: str, n: int = PRIOR_DAYS) -> list[str]:
    d, out = datetime.date.fromisoformat(day), []
    while len(out) < n:
        d -= datetime.timedelta(days=1)
        if d.weekday() < 5:
            out.append(d.isoformat())
    return sorted(out)


def _bars_many(timeout: float):
    from osa_news import bars as B

    def get(symbols, start, end=None, **kw):
        kw['timeout'] = min(float(kw.get('timeout') or timeout), timeout)
        return B.alpaca_bars_many(symbols, start, end, **kw)
    return get


def prior_m1(symbol: str, day: str, data_dir, bars_many=None) -> list:
    """The 1 minute bars of the PRIOR_DAYS trading days before `day` (04:00-20:00), one request per symbol per day,
    cached under $OSA_DATA/var/osa_sip/cache/mtf/<day>/<SYMBOL>.json."""
    from osa_sip.var_paths import sip_cache          # var/osa_sip/cache (proc/osa_sip/cache before 2026-11-02n)
    f = sip_cache(data_dir) / 'mtf' / day / f'{symbol}.json'
    try:
        return json.loads(f.read_text())
    except (OSError, ValueError):
        pass
    days = _prior_days(day)
    tz = __import__('zoneinfo').ZoneInfo(ET)
    d0, d1 = datetime.date.fromisoformat(days[0]), datetime.date.fromisoformat(day)
    get = bars_many or _bars_many(FETCH_TIMEOUT)
    got = get([symbol], datetime.datetime(d0.year, d0.month, d0.day, 4, tzinfo=tz),
              datetime.datetime(d1.year, d1.month, d1.day, 0, tzinfo=tz), feed='sip', timeout=FETCH_TIMEOUT)
    rows = got.get(symbol) or []
    try:
        f.parent.mkdir(parents=True, exist_ok=True)
        tmp = f.with_name(f.name + '.tmp')
        tmp.write_text(json.dumps(rows))
        os.replace(tmp, f)
    except OSError:
        pass
    return rows


def _rows_frame(rows: list) -> pd.DataFrame:
    if not rows:
        return _naive(None)
    df = pd.DataFrame([{'t': r['t'], 'Open': r['o'], 'High': r['h'], 'Low': r['l'], 'Close': r['c'],
                        'Volume': r.get('v') or 0} for r in rows])
    df.index = pd.to_datetime(df.pop('t'), utc=True).dt.tz_convert(ET).dt.tz_localize(None)
    return _naive(df)


_MEMO: dict = {}


def is_live(now) -> bool:
    """`now` within 10 minutes of the wall clock (a replay or a test clock never fetches the bar cache)."""
    return abs((pd.Timestamp.now(tz=ET).tz_localize(None) - _now(now)).total_seconds()) < 600


def for_ticker(symbol: str, now, data_dir, refresh: bool = True, bars_many=None, cache_fetch=None) -> dict:
    """The matrix of `symbol` at `now` from the bar cache (refreshed when stale), the prior days' cached 1 minute
    bars and the higher-timeframe 60 minute bars; memoized per symbol per minute. Never raises: na() on failure."""
    t = _now(now)
    key = (str(symbol).upper(), t.strftime('%Y-%m-%dT%H:%M'), str(data_dir))
    if key in _MEMO:
        return _MEMO[key]
    t0 = time.monotonic()
    sym, day = key[0], t.strftime('%Y-%m-%d')
    errors = []
    try:
        from . import bar_cache
        rows = bar_cache.read(data_dir, day, sym)
        hm = t.hour * 60 + t.minute
        last = pd.Timestamp(rows[-1]['t']).tz_convert(ET).tz_localize(None) if rows else None
        live = is_live(t)               # never for a replay or a test clock
        if refresh and live and 240 <= hm < 1200 and (last is None or (t - last).total_seconds() > bar_cache.MAX_AGE_SEC):
            if cache_fetch is None:
                get = bars_many or _bars_many(FETCH_TIMEOUT)

                def cache_fetch(syms, begin):
                    return get(syms, begin, None, feed='sip', timeout=FETCH_TIMEOUT)
            bar_cache.refresh(data_dir, [sym], t.tz_localize(ET), fetch=cache_fetch)
            rows = bar_cache.read(data_dir, day, sym)
    except Exception as error:          # noqa: BLE001
        rows, _ = [], errors.append(f"1m: {error}")
    try:
        prior = prior_m1(sym, day, data_dir, bars_many)
    except Exception as error:          # noqa: BLE001
        prior, _ = [], errors.append(f"prior: {error}")
    try:
        from . import htf_context
        dly, m60 = htf_context.fetch([sym], day, data_dir, bars_many=bars_many or _bars_many(FETCH_TIMEOUT))[sym]
    except Exception as error:          # noqa: BLE001
        dly, m60, _ = None, None, errors.append(f"60m: {error}")
    try:
        m1 = _rows_frame(list(prior) + list(rows))
        out = matrix(m1, m60, t, values=True, daily=dly)
    except Exception as error:          # noqa: BLE001
        out = na(f"{type(error).__name__}: {error}")
    if errors:
        out['err'] = '; '.join(errors)[:200]
    out['ms'] = int(1000 * (time.monotonic() - t0))
    if len(_MEMO) > 2000:
        _MEMO.clear()
    _MEMO[key] = out
    return out


def today_bars(data_dir, symbol: str, now) -> pd.DataFrame:
    """Today's cached 1 minute bars closed by `now` (bar_cache.py; no network), naive Eastern; empty when none."""
    try:
        from . import bar_cache
        t = _now(now)
        m1 = _rows_frame(bar_cache.read(data_dir, t.strftime('%Y-%m-%d'), str(symbol).upper()))
        return m1[m1.index + pd.Timedelta(minutes=1) <= t]
    except Exception:                   # noqa: BLE001
        return _naive(None)


def turnover_pct(m1_today: pd.DataFrame, float_shares) -> float | None:
    """100 x today's volume / float (the mover feature turnover_pct_float); None when either is unknown."""
    try:
        f = float(float_shares)
    except (TypeError, ValueError):
        return None
    if not f or f != f or f <= 0 or m1_today is None or m1_today.empty:
        return None
    return round(100 * float(m1_today['Volume'].sum()) / f, 1)
