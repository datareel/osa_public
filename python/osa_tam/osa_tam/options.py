# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Options confirmation (call / put volume) and the gamma squeeze check.

Options are a snapshot of today: there is no option history, so they confirm the
latest bar only. Which side of each option dealers hold is not public, so gamma
exposure shows where option gamma is concentrated, not whether dealers are long or short it.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from .marketdata import TickerData

UNAVAILABLE = {'Options_Bias': 'Unavailable'}


def analyze_options(ticker: TickerData, price: float, max_days: int, max_expirations: int,
                    unusual_min_volume: int, bullish_ratio: float, bearish_ratio: float) -> tuple[dict, pd.DataFrame]:
    """
    Call / put activity across the expirations within max_days:
    volume and open interest, put/call ratios, unusual contracts (volume above open
    interest and at least unusual_min_volume) and the at-the-money implied move.
    Returns (summary, contracts).
    """
    today = pd.Timestamp.now().normalize()
    expirations = [e for e in (ticker.options or ())
                   if 0 <= (pd.Timestamp(e) - today).days <= max_days][:max_expirations]
    if not expirations:
        return dict(UNAVAILABLE), pd.DataFrame()

    frames = []
    for expiration in expirations:
        chain = ticker.option_chain(expiration)
        for kind, table in (('Call', chain.calls), ('Put', chain.puts)):
            if table is None or len(table) == 0:
                continue
            table = table.copy()
            table.insert(0, 'Type', kind)
            table.insert(1, 'Expiration', expiration)
            frames.append(table)
    if not frames:
        return dict(UNAVAILABLE), pd.DataFrame()
    contracts = pd.concat(frames, ignore_index=True)
    for col in ('volume', 'openInterest', 'impliedVolatility', 'lastPrice', 'strike'):
        values = contracts[col] if col in contracts else pd.Series(0.0, index=contracts.index)
        contracts[col] = pd.to_numeric(values, errors='coerce').fillna(0)

    calls, puts = contracts[contracts['Type'] == 'Call'], contracts[contracts['Type'] == 'Put']
    call_vol, put_vol = calls['volume'].sum(), puts['volume'].sum()
    call_oi, put_oi = calls['openInterest'].sum(), puts['openInterest'].sum()
    pc_volume = put_vol / call_vol if call_vol else np.nan
    pc_oi = put_oi / call_oi if call_oi else np.nan

    contracts['Unusual'] = (contracts['volume'] > contracts['openInterest']) & \
                           (contracts['volume'] >= unusual_min_volume)
    unusual = contracts[contracts['Unusual']]
    unusual_calls = unusual.loc[unusual['Type'] == 'Call', 'volume'].sum()
    unusual_puts = unusual.loc[unusual['Type'] == 'Put', 'volume'].sum()

    # Implied move to the nearest expiration from at-the-money implied volatility
    nearest = contracts[contracts['Expiration'] == expirations[0]]
    atm = nearest.iloc[(nearest['strike'] - price).abs().argsort()[:4]]
    atm_iv = atm.loc[atm['impliedVolatility'] > 0, 'impliedVolatility'].mean()
    days = max((pd.Timestamp(expirations[0]) - today).days, 1)
    implied_move = price * atm_iv * np.sqrt(days / 365) if atm_iv == atm_iv else np.nan

    # Bias from the put/call volume ratio; unusual flow breaks a tie in the neutral zone
    if pc_volume != pc_volume:
        bias = 'Unavailable'
    elif pc_volume <= bullish_ratio:
        bias = 'Bullish'
    elif pc_volume >= bearish_ratio:
        bias = 'Bearish'
    elif unusual_calls > 2 * unusual_puts and unusual_calls > 0:
        bias = 'Bullish'
    elif unusual_puts > 2 * unusual_calls and unusual_puts > 0:
        bias = 'Bearish'
    else:
        bias = 'Neutral'

    summary = {
        'Options_Expirations': ', '.join(expirations),
        'Call_Volume': int(call_vol), 'Put_Volume': int(put_vol),
        'Call_Open_Interest': int(call_oi), 'Put_Open_Interest': int(put_oi),
        'Put_Call_Volume_Ratio': round(float(pc_volume), 3) if pc_volume == pc_volume else np.nan,
        'Put_Call_OI_Ratio': round(float(pc_oi), 3) if pc_oi == pc_oi else np.nan,
        'Unusual_Call_Volume': int(unusual_calls), 'Unusual_Put_Volume': int(unusual_puts),
        'ATM_Implied_Volatility': round(float(atm_iv), 4) if atm_iv == atm_iv else np.nan,
        'Implied_Move': float(implied_move), 'Implied_Move_Expiration': expirations[0],
        'Options_Bias': bias,
    }
    return summary, contracts


def confirm_with_options(f: dict, options: dict) -> dict:
    """Combines the technical action with the options bias."""
    trend, bias, action = f['Trend'], options.get('Options_Bias', 'Unavailable'), f['Action']
    if trend == 'Sideways':
        confirmation = 'N/A (sideways)'
        note = '' if bias in ('Neutral', 'Unavailable') else \
            f'options lean {bias.lower()} - watch for a breakout that way'
    elif bias == trend:
        confirmation, note = 'Confirmed', f'options flow agrees with the {trend.lower()} trend'
    elif bias in ('Bullish', 'Bearish'):
        confirmation, note = 'Conflicting', f'options flow is {bias.lower()} against a {trend.lower()} trend'
    else:
        confirmation, note = 'Unconfirmed', f'options flow is {bias.lower()}'

    final = action
    if confirmation == 'Conflicting' and action in ('BUY', 'SHORT SELL'):
        final = 'HOLD'
        note += f' - {action} held back until options agree'
    return {'Technical_Action': action, 'Options_Confirmation': confirmation,
            'Options_Action': final, 'Options_Note': note}


# ---------------------------------------------------------------- gamma

def bs_gamma(spot, strike, years, iv, rate):
    """Black-Scholes gamma (the same for calls and puts)."""
    iv = np.where(np.asarray(iv) > 0, iv, np.nan)
    years = np.maximum(years, 1 / 365)
    strike = np.where(np.asarray(strike) > 0, strike, np.nan)
    with np.errstate(divide='ignore', invalid='ignore'):
        d1 = (np.log(spot / strike) + (rate + iv ** 2 / 2) * years) / (iv * np.sqrt(years))
        return np.exp(-d1 ** 2 / 2) / np.sqrt(2 * np.pi) / (spot * iv * np.sqrt(years))


def analyze_gamma(contracts: pd.DataFrame, df: pd.DataFrame, trend: str, price: float, rate: float,
                  near_days: int) -> tuple[dict, pd.DataFrame]:
    """
    Gamma squeeze score (0-5, one point each):
      1. calls dominate: call volume at least 2x put volume
      2. short dated upside bets: half or more of call volume is out of the money and expires within near_days
      3. unusual call buying: a quarter or more of call volume is above open interest
      4. a call wall sits within 10% above the price (dealer hedging can pull price toward it)
      5. price is already moving up: bullish trend or a 5 bar gain
    Returns (summary, gamma by strike).
    """
    if contracts.empty:
        return {'Gamma_Squeeze_Score': np.nan, 'Gamma_Squeeze_Risk': 'Unavailable'}, pd.DataFrame()

    today = pd.Timestamp.now().normalize()
    c = contracts.copy()
    c['Days'] = (pd.to_datetime(c['Expiration']) - today).dt.days.clip(lower=0)
    c['Gamma'] = bs_gamma(price, c['strike'].to_numpy(float), c['Days'].to_numpy(float) / 365,
                          c['impliedVolatility'].to_numpy(float), rate)
    # Gamma exposure in dollars per 1% move, calls positive and puts negative
    sign = np.where(c['Type'] == 'Call', 1, -1)
    c['GEX'] = sign * c['Gamma'].fillna(0) * c['openInterest'] * 100 * price ** 2 * 0.01
    contracts['Gamma'] = c['Gamma']
    contracts['GEX'] = c['GEX']

    calls, puts = c[c['Type'] == 'Call'], c[c['Type'] == 'Put']
    call_vol, put_vol = calls['volume'].sum(), puts['volume'].sum()
    near_otm_calls = calls[(calls['strike'] > price) & (calls['Days'] <= near_days)]['volume'].sum()
    unusual_calls = calls[calls['volume'] > calls['openInterest']]['volume'].sum()

    by_strike = c.pivot_table(index='strike', columns='Type', values=['openInterest', 'volume', 'GEX'],
                              aggfunc='sum', fill_value=0)
    by_strike.columns = [f"{t}_{v}" for v, t in by_strike.columns]
    for col in ('Call_openInterest', 'Put_openInterest', 'Call_volume', 'Put_volume', 'Call_GEX', 'Put_GEX'):
        if col not in by_strike:
            by_strike[col] = 0.0
    by_strike['Net_GEX'] = by_strike['Call_GEX'] + by_strike['Put_GEX']
    by_strike = by_strike.reset_index().rename(columns={'strike': 'Strike'})

    above = by_strike[by_strike['Strike'] > price]
    below = by_strike[by_strike['Strike'] < price]
    call_wall = float(above.loc[above['Call_openInterest'].idxmax(), 'Strike']) \
        if len(above) and above['Call_openInterest'].max() > 0 else np.nan
    put_wall = float(below.loc[below['Put_openInterest'].idxmax(), 'Strike']) \
        if len(below) and below['Put_openInterest'].max() > 0 else np.nan
    net_gex = by_strike['Net_GEX'].sum()
    call_gex = by_strike['Call_GEX'].sum()
    call_share = call_gex / (call_gex - by_strike['Put_GEX'].sum()) if call_gex else 0.0

    gain_5 = df['Close'].iloc[-1] / df['Close'].iloc[-6] - 1 if len(df) > 6 else 0
    checks = {
        'Calls dominate (call volume >= 2x puts)': call_vol >= 2 * max(put_vol, 1),
        f'Short dated OTM calls >= 50% of call volume (<= {near_days} days)':
            call_vol > 0 and near_otm_calls / call_vol >= 0.5,
        'Unusual call volume >= 25% of call volume': call_vol > 0 and unusual_calls / call_vol >= 0.25,
        'Call wall within 10% above price': call_wall == call_wall and call_wall <= price * 1.10,
        'Price moving up (bullish trend or 5 bar gain)': trend == 'Bullish' or gain_5 > 0,
    }
    score = int(sum(bool(v) for v in checks.values()))
    risk = 'High' if score >= 4 else 'Moderate' if score == 3 else 'Low'
    summary = {
        'Gamma_Squeeze_Score': score, 'Gamma_Squeeze_Risk': risk,
        'Gamma_Checks_Passed': '; '.join(k for k, v in checks.items() if v),
        'Call_Wall': call_wall, 'Put_Wall': put_wall,
        'Net_GEX': round(float(net_gex), 0), 'Call_Gamma_Share': round(float(call_share), 3),
        'Gamma_Concentration': 'Call heavy' if call_share >= 0.6 else 'Put heavy' if call_share <= 0.4 else 'Balanced',
        'Near_OTM_Call_Volume': int(near_otm_calls),
    }
    return summary, by_strike
