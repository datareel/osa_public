# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""Technical indicators and the bullish / bearish / sideways trend classification."""

from __future__ import annotations

import numpy as np
import pandas as pd

# Indicator votes that make up the trend score (+1 bullish, -1 bearish, 0 neutral or no data)
VOTE_COLUMNS = ['Vote_SAR', 'Vote_MACD', 'Vote_SMA', 'Vote_EMA', 'Vote_VWAP', 'Vote_RSI', 'Vote_DI']
INDICATOR_COLUMNS = ['SMA_50', 'SMA_200', 'EMA_9', 'EMA_20', 'VWAP', 'PSAR', 'SAR_Trend',
                     'MACD', 'MACD_Signal', 'MACD_Hist', 'RSI_14', 'ADX_14', 'Plus_DI', 'Minus_DI', 'ATR_14']


def calculate_indicators(df: pd.DataFrame, intraday: bool = False) -> pd.DataFrame:
    """Adds ADX/+DI/-DI, Parabolic SAR, MACD, SMA 50/200, EMA 9/20, VWAP, RSI 14 and ATR 14."""
    df = df.copy()
    high, low, close, volume = df['High'], df['Low'], df['Close'], df['Volume']

    # Moving averages
    df['SMA_50'] = close.rolling(window=50).mean()
    df['SMA_200'] = close.rolling(window=200).mean()
    df['EMA_9'] = close.ewm(span=9, adjust=False).mean()
    df['EMA_20'] = close.ewm(span=20, adjust=False).mean()

    # VWAP: intraday bars use the session VWAP (resets every day); daily or longer bars use a
    # rolling 20 bar VWAP since there is no session to anchor to
    typical_price = (high + low + close) / 3
    vol = volume.replace(0, np.nan)
    if intraday:
        session = df.index.date
        df['VWAP'] = (typical_price * vol).groupby(session).cumsum() / vol.groupby(session).cumsum()
    else:
        df['VWAP'] = (typical_price * vol).rolling(window=20, min_periods=1).sum() / \
            vol.rolling(window=20, min_periods=1).sum()
        df.loc[df.index[:19], 'VWAP'] = np.nan

    # MACD (12, 26, 9)
    ema_fast = close.ewm(span=12, adjust=False).mean()
    ema_slow = close.ewm(span=26, adjust=False).mean()
    df['MACD'] = ema_fast - ema_slow
    df['MACD_Signal'] = df['MACD'].ewm(span=9, adjust=False).mean()
    df['MACD_Hist'] = df['MACD'] - df['MACD_Signal']

    # RSI 14 (Wilder smoothing)
    delta = close.diff()
    avg_gain = delta.clip(lower=0).ewm(alpha=1 / 14, adjust=False).mean()
    avg_loss = (-delta.clip(upper=0)).ewm(alpha=1 / 14, adjust=False).mean()
    rs = avg_gain / avg_loss.replace(0, np.nan)
    df['RSI_14'] = (100 - 100 / (1 + rs)).where(avg_loss != 0, 100.0)

    # ADX, +DI, -DI and ATR (Wilder smoothing, 14)
    up_move = high.diff()
    down_move = -low.diff()
    plus_dm = np.where((up_move > down_move) & (up_move > 0), up_move, 0.0)
    minus_dm = np.where((down_move > up_move) & (down_move > 0), down_move, 0.0)
    prev_close = close.shift(1)
    true_range = pd.concat([high - low, (high - prev_close).abs(), (low - prev_close).abs()], axis=1).max(axis=1)
    atr = true_range.ewm(alpha=1 / 14, adjust=False).mean()
    df['ATR_14'] = atr
    atr_safe = atr.replace(0, np.nan)
    df['Plus_DI'] = 100 * pd.Series(plus_dm, index=df.index).ewm(alpha=1 / 14, adjust=False).mean() / atr_safe
    df['Minus_DI'] = 100 * pd.Series(minus_dm, index=df.index).ewm(alpha=1 / 14, adjust=False).mean() / atr_safe
    di_sum = (df['Plus_DI'] + df['Minus_DI']).replace(0, np.nan)
    dx = 100 * (df['Plus_DI'] - df['Minus_DI']).abs() / di_sum
    df['ADX_14'] = dx.ewm(alpha=1 / 14, adjust=False).mean()

    # Parabolic SAR
    df['PSAR'], df['SAR_Trend'] = calculate_psar(high.to_numpy(float), low.to_numpy(float), close.to_numpy(float))

    # Blank the warm-up bars where the smoothed indicators are not reliable yet
    df.loc[df.index[:19], ['EMA_20']] = np.nan
    df.loc[df.index[:33], ['MACD', 'MACD_Signal', 'MACD_Hist']] = np.nan
    df.loc[df.index[:13], ['RSI_14', 'ATR_14']] = np.nan
    df.loc[df.index[:27], ['ADX_14', 'Plus_DI', 'Minus_DI']] = np.nan
    return df


def calculate_psar(high, low, close, init_af=0.02, af_step=0.02, max_af=0.2):
    """Parabolic SAR (Wilder). Returns the SAR values and the trend (1 = up, -1 = down)."""
    n = len(close)
    psar = np.full(n, np.nan)
    trend_list = np.zeros(n, dtype=int)
    if n == 0:
        return psar, trend_list

    trend = 1 if n > 1 and close[1] >= close[0] else -1
    sar = low[0] if trend == 1 else high[0]
    ep = high[0] if trend == 1 else low[0]
    af = init_af
    psar[0], trend_list[0] = sar, trend

    for i in range(1, n):
        sar = sar + af * (ep - sar)
        if trend == 1:
            sar = min(sar, low[i - 1], low[i - 2] if i >= 2 else low[i - 1])
            if low[i] < sar:
                trend, sar, ep, af = -1, ep, low[i], init_af
            elif high[i] > ep:
                ep, af = high[i], min(af + af_step, max_af)
        else:
            sar = max(sar, high[i - 1], high[i - 2] if i >= 2 else high[i - 1])
            if high[i] > sar:
                trend, sar, ep, af = 1, ep, high[i], init_af
            elif low[i] < ep:
                ep, af = low[i], min(af + af_step, max_af)
        psar[i], trend_list[i] = sar, trend
    return psar, trend_list


def vote(a, b):
    """+1 when a > b, -1 when a < b, 0 when equal or either value is missing."""
    return np.sign(a - b).fillna(0).astype(int)


def classify_trend(df: pd.DataFrame, adx_threshold: float = 20, score_threshold: int = 3,
                   confirm_bars: int = 3) -> pd.DataFrame:
    """
    Labels every bar Bullish, Bearish or Sideways.
    - Each indicator votes +1 (bullish) or -1 (bearish): SAR below/above price, MACD above/below
      its signal, SMA 50 above/below SMA 200, EMA 9 above/below EMA 20, close above/below VWAP,
      RSI above/below 50, +DI above/below -DI. Score = sum of the votes (-7 to +7).
    - ADX below adx_threshold means no trend strength: Sideways.
    - Otherwise Score >= +score_threshold is Bullish, <= -score_threshold Bearish, else Sideways.
    - Raw_Trend is that per-bar call; Trend only changes once a new call holds for confirm_bars bars.
    """
    df['Vote_SAR'] = df['SAR_Trend'].astype(int)
    df['Vote_MACD'] = vote(df['MACD'], df['MACD_Signal'])
    df['Vote_SMA'] = vote(df['SMA_50'], df['SMA_200'])
    df['Vote_EMA'] = vote(df['EMA_9'], df['EMA_20'])
    df['Vote_VWAP'] = vote(df['Close'], df['VWAP'])
    df['Vote_RSI'] = vote(df['RSI_14'], 50)
    df['Vote_DI'] = vote(df['Plus_DI'], df['Minus_DI'])
    df['Score'] = df[VOTE_COLUMNS].sum(axis=1)

    trend = np.where(df['Score'] >= score_threshold, 'Bullish',
                     np.where(df['Score'] <= -score_threshold, 'Bearish', 'Sideways'))
    trend = np.where(df['ADX_14'] < adx_threshold, 'Sideways', trend)
    df['Raw_Trend'] = np.where(df['ADX_14'].isna(), 'Warmup', trend)

    # Confirmation filter so the label does not flip back and forth around the thresholds
    raw = df['Raw_Trend'].tolist()
    confirmed: list[str] = []
    for i, label in enumerate(raw):
        window = raw[max(0, i - confirm_bars + 1):i + 1]
        if not confirmed or label == 'Warmup' or (len(window) == confirm_bars and len(set(window)) == 1):
            confirmed.append(label)
        elif confirmed[-1] == 'Warmup':
            confirmed.append('Sideways')
        else:
            confirmed.append(confirmed[-1])
    df['Trend'] = confirmed
    df['Trend_Change'] = (df['Trend'] != df['Trend'].shift(1)) & (df['Trend'] != 'Warmup')
    return df


def latest_readings(df: pd.DataFrame) -> list[dict]:
    """Latest value and vote of every indicator, for the reports."""
    last = df.iloc[-1]
    labels = {1: 'Bullish', -1: 'Bearish', 0: 'Neutral'}

    rows = [
        ('Parabolic SAR', _one(last['PSAR']), 'below price' if last['SAR_Trend'] == 1 else 'above price',
         'Vote_SAR'),
        ('MACD (12, 26, 9)', _pair(last['MACD'], last['MACD_Signal']), 'MACD / signal', 'Vote_MACD'),
        ('SMA 50 / SMA 200', _pair(last['SMA_50'], last['SMA_200']), 'golden / death cross state', 'Vote_SMA'),
        ('EMA 9 / EMA 20', _pair(last['EMA_9'], last['EMA_20']), 'short term momentum', 'Vote_EMA'),
        ('VWAP', _one(last['VWAP']), 'close vs VWAP', 'Vote_VWAP'),
        ('RSI 14', _one(last['RSI_14']), 'above / below 50', 'Vote_RSI'),
        ('+DI / -DI', _pair(last['Plus_DI'], last['Minus_DI']), 'directional movement', 'Vote_DI'),
    ]
    out = [{'Indicator': name, 'Value': value, 'Meaning': meaning, 'Vote': labels[int(last[col])]}
           for name, value, meaning, col in rows]
    out.append({'Indicator': 'ADX 14', 'Value': _one(last['ADX_14']), 'Meaning': 'trend strength',
                'Vote': 'Trending' if last['ADX_14'] == last['ADX_14'] and last['ADX_14'] >= 20 else 'Weak'})
    return out


def _one(v) -> str:
    return '-' if v != v else f"{float(v):.2f}"


def _pair(a, b) -> str:
    return f"{_one(a)} / {_one(b)}"


# ---- StochRSI and Wilder's ADX / +DI / -DI as stand-alone series (mtf_matrix.py) ----

def rsi_wilder(close: pd.Series, n: int = 14) -> pd.Series:
    """Wilder's RSI: the first average gain / loss is the simple mean of the first n changes, then
    avg = (prev * (n - 1) + x) / n. NaN for the first n bars."""
    c = pd.Series(close, dtype=float).reset_index(drop=True)
    d = c.diff()
    gain, loss = d.clip(lower=0).to_numpy(), (-d.clip(upper=0)).to_numpy()
    out = np.full(len(c), np.nan)
    if len(c) > n:
        ag, al = gain[1:n + 1].mean(), loss[1:n + 1].mean()
        for i in range(n, len(c)):
            if i > n:
                ag, al = (ag * (n - 1) + gain[i]) / n, (al * (n - 1) + loss[i]) / n
            out[i] = 100.0 if al == 0 else 100 - 100 / (1 + ag / al)
    return pd.Series(out, index=getattr(close, 'index', None))


def stoch_rsi(close: pd.Series, rsi_len: int = 14, stoch_len: int = 14, k: int = 3, d: int = 3):
    """StochRSI (14, 14, 3, 3): stoch = 100 x (RSI - min RSI over stoch_len) / (max - min) (50 when the range is
    0), K = its k bar SMA, D = K's d bar SMA. Returns (K, D)."""
    r = rsi_wilder(close, rsi_len)
    lo, hi = r.rolling(stoch_len).min(), r.rolling(stoch_len).max()
    rng = hi - lo
    st = (100 * (r - lo) / rng.where(rng != 0)).where(rng != 0, 50.0).where(hi.notna())
    kk = st.rolling(k).mean()
    return kk, kk.rolling(d).mean()


def adx_di(high: pd.Series, low: pd.Series, close: pd.Series, n: int = 14):
    """Wilder's ADX, +DI and -DI (New Concepts, 1978): TR / +DM / -DM summed over the first n bars after the first,
    then S = S - S / n + x; DI = 100 x DM_S / TR_S; DX = 100 x |+DI - -DI| / (+DI + -DI); the first ADX is the mean
    of the first n DX, then ADX = (ADX x (n - 1) + DX) / n. Returns (ADX, +DI, -DI); NaN through the warm-up
    (DI from bar n, ADX from bar 2n - 1)."""
    h, l, c = (np.asarray(x, dtype=float) for x in (high, low, close))
    m = len(c)
    pdi, mdi, adx = np.full(m, np.nan), np.full(m, np.nan), np.full(m, np.nan)
    idx = getattr(close, 'index', None)
    if m <= n:
        return pd.Series(adx, index=idx), pd.Series(pdi, index=idx), pd.Series(mdi, index=idx)
    up, dn = np.diff(h, prepend=np.nan), -np.diff(l, prepend=np.nan)
    pdm = np.where((up > dn) & (up > 0), up, 0.0)
    mdm = np.where((dn > up) & (dn > 0), dn, 0.0)
    tr = np.maximum.reduce([h - l, np.abs(h - np.roll(c, 1)), np.abs(l - np.roll(c, 1))])
    dx = np.full(m, np.nan)
    st, sp, sm = tr[1:n + 1].sum(), pdm[1:n + 1].sum(), mdm[1:n + 1].sum()
    for i in range(n, m):
        if i > n:
            st, sp, sm = st - st / n + tr[i], sp - sp / n + pdm[i], sm - sm / n + mdm[i]
        if st > 0:
            pdi[i], mdi[i] = 100 * sp / st, 100 * sm / st
            tot = pdi[i] + mdi[i]
            dx[i] = 0.0 if tot == 0 else 100 * abs(pdi[i] - mdi[i]) / tot
    first = 2 * n - 1
    if m > first and not np.isnan(dx[n:first + 1]).any():
        a = dx[n:first + 1].mean()
        adx[first] = a
        for i in range(first + 1, m):
            a = (a * (n - 1) + (0.0 if np.isnan(dx[i]) else dx[i])) / n
            adx[i] = a
    return pd.Series(adx, index=idx), pd.Series(pdi, index=idx), pd.Series(mdi, index=idx)
