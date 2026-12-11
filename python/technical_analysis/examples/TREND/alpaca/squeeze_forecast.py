#!/usr/bin/python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

# Trend forecast (ADX, SAR, MACD, SMA 50/200, EMA 9/20, VWAP, RSI) confirmed with options
# call / put volume and recent catalysts (options_catalyst_forecast.py), plus:
#
# - Gamma squeeze check from the option chain: Black-Scholes gamma for every contract,
#   gamma exposure by strike (call gamma minus put gamma, weighted by open interest), the
#   call wall (largest call open interest above price) and put wall (largest put open
#   interest below price), and a 0-5 gamma squeeze score.
# - Short squeeze check from yfinance short interest: short % of float, days to cover,
#   change from the prior month, plus price breakout, volume surge and recent catalyst
#   triggers, as a 0-6 short squeeze score.
#
# Short interest is reported twice a month by FINRA, so it can be up to a few weeks old.
# Which side of each option dealers hold is not public, so the gamma exposure shows where
# option gamma is concentrated, not whether dealers are long or short it.
#
# pip3 install yfinance pandas numpy matplotlib
#
# NOTICE: Output is a rules based estimate from public market data. It is not financial advice.

import argparse
import datetime
import os
import matplotlib
import numpy as np
import pandas as pd
import yfinance as yf

from multi_indicator_trend import (INTRADAY_INTERVALS, TIMESTAMP_FORMAT, COLOR_INK, COLOR_MUTED, COLOR_GRID,
                                   calculate_indicators, classify_trend, fetch_data, report, write_csv, save_chart)
from trend_forecast import add_trend_age, add_bar_actions, forecast, print_forecast, plot_forecast
from options_catalyst_forecast import (add_arguments, analyze_options, confirm_with_options, get_catalysts,
                                       print_options_and_catalysts, make_extra_draw)

COLOR_CALL_WALL = "#e87ba4"    # magenta
COLOR_PUT_WALL = "#1baf7a"     # aqua
COLOR_SQUEEZE = "#eda100"      # amber
COLOR_CALLS = "#2a78d6"        # call bars (blue)
COLOR_PUTS = "#eb6834"         # put bars (orange)

# ---------------------------------------------------------------- gamma

def bs_gamma(spot, strike, years, iv, rate):
    """Black-Scholes gamma (same for calls and puts)."""
    iv = np.where(iv > 0, iv, np.nan)
    years = np.maximum(years, 1 / 365)
    d1 = (np.log(spot / strike) + (rate + iv ** 2 / 2) * years) / (iv * np.sqrt(years))
    return np.exp(-d1 ** 2 / 2) / np.sqrt(2 * np.pi) / (spot * iv * np.sqrt(years))

def analyze_gamma(contracts, df, trend, price, rate, near_days):
    """
    Gamma squeeze score from the option contracts (0-5, one point each):
      1. calls dominate: call volume at least 2x put volume
      2. short dated upside bets: half or more of call volume is out of the money and expires within near_days
      3. unusual call buying: a quarter or more of call volume is above open interest
      4. a call wall sits within 10% above the price (dealer hedging can pull price toward it)
      5. price is already moving up: bullish trend or a 5 bar gain
    Returns (summary dict, strike level DataFrame).
    """
    if contracts.empty:
        return {'Gamma_Squeeze_Score': np.nan, 'Gamma_Squeeze_Risk': 'Unavailable'}, pd.DataFrame()

    today = pd.Timestamp.now().normalize()
    c = contracts.copy()
    c['Days'] = (pd.to_datetime(c['Expiration']) - today).dt.days.clip(lower=0)
    c['Gamma'] = bs_gamma(price, c['strike'], c['Days'] / 365, c['impliedVolatility'], rate)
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
    call_wall = above.loc[above['Call_openInterest'].idxmax(), 'Strike'] if len(above) and above['Call_openInterest'].max() > 0 else np.nan
    put_wall = below.loc[below['Put_openInterest'].idxmax(), 'Strike'] if len(below) and below['Put_openInterest'].max() > 0 else np.nan
    net_gex = by_strike['Net_GEX'].sum()
    call_gex = by_strike['Call_GEX'].sum()
    call_share = call_gex / (call_gex - by_strike['Put_GEX'].sum()) if call_gex else 0.0

    gain_5 = df['Close'].iloc[-1] / df['Close'].iloc[-6] - 1 if len(df) > 6 else 0
    checks = {
        'Calls dominate (call volume >= 2x puts)': call_vol >= 2 * max(put_vol, 1),
        f'Short dated OTM calls >= 50% of call volume (<= {near_days} days)': call_vol > 0 and near_otm_calls / call_vol >= 0.5,
        'Unusual call volume >= 25% of call volume': call_vol > 0 and unusual_calls / call_vol >= 0.25,
        'Call wall within 10% above price': call_wall == call_wall and call_wall <= price * 1.10,
        'Price moving up (bullish trend or 5 bar gain)': trend == 'Bullish' or gain_5 > 0,
    }
    score = int(sum(checks.values()))
    risk = 'High' if score >= 4 else 'Moderate' if score == 3 else 'Low'
    summary = {
        'Gamma_Squeeze_Score': score, 'Gamma_Squeeze_Risk': risk,
        'Gamma_Checks_Passed': '; '.join(k for k, v in checks.items() if v),
        'Call_Wall': call_wall, 'Put_Wall': put_wall,
        'Net_GEX': round(net_gex, 0), 'Call_Gamma_Share': round(call_share, 3),
        'Gamma_Concentration': 'Call heavy' if call_share >= 0.6 else 'Put heavy' if call_share <= 0.4 else 'Balanced',
        'Near_OTM_Call_Volume': int(near_otm_calls), 'Unusual_Call_Volume_Gamma': int(unusual_calls),
    }
    return summary, by_strike

# ---------------------------------------------------------------- short interest

def analyze_short_interest(info, df, trend, catalysts, news_days):
    """
    Short squeeze score (0-6, one point each):
      1. short interest is 15% or more of the float
      2. short interest is 25% or more of the float
      3. days to cover is 5 or more
      4. price breakout: close above the prior 20 bar high, or a new uptrend
      5. volume surge: last volume 1.5x or more of the 20 bar average
      6. a news catalyst in the last news_days days
    """
    def num(key):
        v = info.get(key)
        return float(v) if isinstance(v, (int, float)) and v == v else None

    shares_short, prior = num('sharesShort'), num('sharesShortPriorMonth')
    float_shares, avg_volume = num('floatShares'), num('averageVolume')
    short_pct = num('shortPercentOfFloat')
    if short_pct is None and shares_short and float_shares:
        short_pct = shares_short / float_shares
    days_to_cover = num('shortRatio')
    if days_to_cover is None and shares_short and avg_volume:
        days_to_cover = shares_short / avg_volume
    change = shares_short / prior - 1 if shares_short and prior else None
    as_of = info.get('dateShortInterest')
    as_of = pd.to_datetime(as_of, unit='s').strftime('%Y-%m-%d') if isinstance(as_of, (int, float)) else ''

    if short_pct is None:
        return {'Short_Squeeze_Score': np.nan, 'Short_Squeeze_Risk': 'Unavailable'}

    last = df.iloc[-1]
    prior_high = df['High'].iloc[-21:-1].max()
    volume_ratio = last['Volume'] / df['Volume'].iloc[-21:-1].mean() if df['Volume'].iloc[-21:-1].mean() else np.nan
    news = catalysts[catalysts['Type'] == 'News'] if not catalysts.empty else catalysts
    checks = {
        'Short interest >= 15% of float': short_pct >= 0.15,
        'Short interest >= 25% of float': short_pct >= 0.25,
        'Days to cover >= 5': days_to_cover is not None and days_to_cover >= 5,
        'Price breakout (above 20 bar high or new uptrend)': last['Close'] > prior_high or
            (trend == 'Bullish' and last['Trend_Age'] <= 5),
        'Volume surge (>= 1.5x 20 bar average)': volume_ratio == volume_ratio and volume_ratio >= 1.5,
        f'News catalyst in the last {news_days} days': len(news) > 0,
    }
    score = int(sum(checks.values()))
    risk = 'High' if score >= 5 else 'Moderate' if score >= 3 else 'Low'
    return {
        'Short_Squeeze_Score': score, 'Short_Squeeze_Risk': risk,
        'Short_Checks_Passed': '; '.join(k for k, v in checks.items() if v),
        'Shares_Short': shares_short, 'Shares_Short_Prior_Month': prior,
        'Short_Interest_Change': round(change, 4) if change is not None else np.nan,
        'Short_Percent_Of_Float': round(short_pct, 4), 'Days_To_Cover': round(days_to_cover, 2) if days_to_cover else np.nan,
        'Float_Shares': float_shares, 'Short_Interest_Date': as_of,
        'Volume_Ratio_20': round(volume_ratio, 2) if volume_ratio == volume_ratio else np.nan,
        'Breakout_Level': prior_high,
    }

# ---------------------------------------------------------------- decision

def squeeze_adjust(f, confirm, gamma, short):
    """Final action after squeeze risk, plus squeeze price targets."""
    action, notes = confirm['Final_Action'], []
    gamma_risk, short_risk = gamma.get('Gamma_Squeeze_Risk'), short.get('Short_Squeeze_Risk')
    squeeze_on = 'High' in (gamma_risk, short_risk)
    squeeze_watch = 'Moderate' in (gamma_risk, short_risk)

    if squeeze_on and action == 'SHORT SELL':
        action = 'HOLD'
        notes.append('squeeze risk is high - shorting held back')
    elif squeeze_on and f['Trend'] == 'Bullish' and action == 'SELL':
        action = 'HOLD'
        notes.append('squeeze risk is high - hold for the squeeze targets instead of selling early')
    elif squeeze_on and f['Trend'] == 'Sideways':
        notes.append(f"squeeze risk is high - watch for a break above {short.get('Breakout_Level', np.nan):.2f}")
    elif squeeze_on:
        notes.append('squeeze risk is high - expect larger and faster moves than the targets suggest')
    elif squeeze_watch:
        notes.append('moderate squeeze risk')

    # Squeeze targets (only when a squeeze is at least moderately likely):
    # the call wall, then a 3 ATR extension above the close
    targets = []
    if squeeze_on or squeeze_watch:
        targets = sorted({round(t, 2) for t in (gamma.get('Call_Wall', np.nan), f['Close'] + 3 * f['ATR_14'])
                          if t == t and t > f['Close']})
    return {'Squeeze_Final_Action': action, 'Squeeze_Note': '; '.join(notes),
            'Squeeze_Target_1': targets[0] if targets else np.nan,
            'Squeeze_Target_2': targets[1] if len(targets) > 1 else np.nan}

def print_squeeze(ticker_symbol, gamma, short, decision):
    print(f"--- Gamma squeeze check for {ticker_symbol} ---")
    if gamma.get('Gamma_Squeeze_Risk') == 'Unavailable':
        print("  No options data")
    else:
        print(f"  Score {gamma['Gamma_Squeeze_Score']}/5 -> {gamma['Gamma_Squeeze_Risk'].upper()}"
              f"  ({gamma['Gamma_Checks_Passed'] or 'no checks passed'})")
        print(f"  Call wall {gamma['Call_Wall']:.2f} | put wall {gamma['Put_Wall']:.2f} | "
              f"gamma {gamma['Gamma_Concentration'].lower()} ({gamma['Call_Gamma_Share']:.0%} calls, "
              f"net {gamma['Net_GEX']:,.0f} $ per 1% move)")
    print(f"--- Short squeeze check for {ticker_symbol} ---")
    if short.get('Short_Squeeze_Risk') == 'Unavailable':
        print("  No short interest data")
    else:
        change = short['Short_Interest_Change']
        print(f"  Score {short['Short_Squeeze_Score']}/6 -> {short['Short_Squeeze_Risk'].upper()}"
              f"  ({short['Short_Checks_Passed'] or 'no checks passed'})")
        print(f"  Short {short['Short_Percent_Of_Float']:.1%} of float, {short['Days_To_Cover']} days to cover"
              + (f", {change:+.1%} vs prior month" if change == change else '')
              + (f" (as of {short['Short_Interest_Date']})" if short['Short_Interest_Date'] else ''))
    targets = [f"{decision[k]:.2f}" for k in ('Squeeze_Target_1', 'Squeeze_Target_2') if decision[k] == decision[k]]
    if targets:
        print(f"  Squeeze targets: {', '.join(targets)}")
    print(f"SQUEEZE-ADJUSTED ACTION: {decision['Squeeze_Final_Action']}"
          + (f"  ({decision['Squeeze_Note']})" if decision['Squeeze_Note'] else ''))

def plot_gamma(ticker_symbol, by_strike, price, gamma, short, outdir, show, generated, file_stamp, prefix=''):
    """Second chart: open interest and gamma exposure by strike around the price."""
    import matplotlib.pyplot as plt
    if by_strike.empty:
        return
    near = by_strike[(by_strike['Strike'] >= price * 0.7) & (by_strike['Strike'] <= price * 1.3)]
    if near.empty:
        near = by_strike
    width = float(np.median(np.diff(near['Strike']))) * 0.8 if len(near) > 1 else 1.0

    fig, (ax1, ax2) = plt.subplots(2, 1, figsize=(14, 9), sharex=True)
    ax1.bar(near['Strike'], near['Call_openInterest'], width=width, color=COLOR_CALLS, label='Call open interest')
    ax1.bar(near['Strike'], -near['Put_openInterest'], width=width, color=COLOR_PUTS, label='Put open interest')
    ax1.axhline(0, color=COLOR_MUTED, linewidth=0.8)
    ax1.set_ylabel('Open interest (puts below zero)')
    ax2.bar(near['Strike'], near['Net_GEX'] / 1e6, width=width,
            color=np.where(near['Net_GEX'] >= 0, COLOR_CALLS, COLOR_PUTS))
    ax2.axhline(0, color=COLOR_MUTED, linewidth=0.8)
    ax2.set_ylabel('Net gamma exposure, calls - puts\n($M per 1% move)')
    ax2.set_xlabel('Strike')

    for ax in (ax1, ax2):
        ax.axvline(price, color=COLOR_INK, linewidth=1.5, label=f'Price {price:.2f}')
        for level, color, name in ((gamma.get('Call_Wall'), COLOR_CALL_WALL, 'Call wall'),
                                   (gamma.get('Put_Wall'), COLOR_PUT_WALL, 'Put wall')):
            if level == level and level is not None:
                ax.axvline(level, color=color, linewidth=1.5, linestyle='--', label=f'{name} {level:.2f}')
        ax.grid(True, color=COLOR_GRID, linewidth=0.6)
        for side in ('top', 'right'):
            ax.spines[side].set_visible(False)
    ax1.legend(loc='upper right', ncol=1, frameon=True, framealpha=0.9, edgecolor=COLOR_GRID, fontsize=8)

    short_text = ('short interest unavailable' if short.get('Short_Squeeze_Risk') == 'Unavailable' else
                  f"short {short['Short_Percent_Of_Float']:.1%} of float, {short['Days_To_Cover']} days to cover, "
                  f"short squeeze {short['Short_Squeeze_Risk']} ({short['Short_Squeeze_Score']}/6)")
    ax1.set_title(f"{ticker_symbol} options positioning  |  Generated: {generated}\n"
                  f"Gamma squeeze {gamma.get('Gamma_Squeeze_Risk')} ({gamma.get('Gamma_Squeeze_Score')}/5), "
                  f"gamma {gamma.get('Gamma_Concentration', 'n/a').lower()}\n{short_text}",
                  loc='left', fontsize=10, color=COLOR_INK)
    save_chart(fig, os.path.join(outdir, f"{ticker_symbol}_{prefix}gamma_{file_stamp}.png"), show)

# ---------------------------------------------------------------- run

def add_squeeze_arguments(parser):
    """Options shared by every squeeze script on top of add_arguments()."""
    parser.add_argument("--near-days", type=int, default=14,
                        help="Options expiring within this many days count as short dated (default: 14)")
    parser.add_argument("--rate", type=float, default=0.04,
                        help="Risk free rate used for option gamma (default: 0.04)")
    return parser

def run(args, fetch_prices=fetch_data, make_ticker=yf.Ticker, source='yfinance', prefix=''):
    """
    Runs the full forecast for every ticker in args.tickers.
    fetch_prices(ticker, period, interval) returns OHLCV bars; make_ticker(ticker) returns an object
    with the yfinance Ticker attributes used here (options, option_chain, news, upgrades_downgrades,
    calendar, info). prefix is added to the output file names.
    """
    if args.no_show:
        matplotlib.use("Agg")
    os.makedirs(args.outdir, exist_ok=True)

    intraday = args.interval in INTRADAY_INTERVALS
    period = args.period or ('7d' if args.interval == '1m' else '60d' if intraday else '5y')
    now = datetime.datetime.now()
    generated = now.strftime(TIMESTAMP_FORMAT)
    file_stamp = now.strftime('%Y%m%d_%H%M%S')
    print(f"Run started: {generated} | data from {source}")

    summaries = []
    for ticker_symbol in args.tickers:
        print(f"\nFetching data for {ticker_symbol}...")
        try:
            df = fetch_prices(ticker_symbol, period, args.interval)
        except Exception as error:
            print(f"Price history download failed for {ticker_symbol}: {error}")
            continue
        if len(df) < 60:
            print(f"Not enough data returned for {ticker_symbol}.")
            continue
        df = classify_trend(calculate_indicators(df, intraday), args.adx_threshold, args.score_threshold,
                            args.confirm_bars)
        df = add_bar_actions(add_trend_age(df), args.fresh_bars)
        report(ticker_symbol, df)
        f, future = forecast(df, args.interval, intraday, args.horizon, args.fresh_bars)
        print_forecast(ticker_symbol, f, args.horizon)

        ticker = make_ticker(ticker_symbol)
        try:
            options, contracts = analyze_options(ticker, f['Close'], args.option_days, args.max_expirations,
                                                 args.unusual_volume, args.bullish_pc, args.bearish_pc)
        except Exception as error:
            print(f"Options download failed for {ticker_symbol}: {error}")
            options, contracts = {'Options_Bias': 'Unavailable'}, pd.DataFrame()
        try:
            catalysts, next_earnings = get_catalysts(ticker, df.index.tz, args.news_days, args.analyst_days)
        except Exception as error:
            print(f"Catalyst download failed for {ticker_symbol}: {error}")
            catalysts = pd.DataFrame(columns=['Number', 'Timestamp', 'Type', 'Tags', 'Detail', 'Source', 'URL'])
            next_earnings = pd.NaT
        try:
            info = ticker.info or {}
        except Exception as error:
            print(f"Short interest download failed for {ticker_symbol}: {error}")
            info = {}

        confirm = confirm_with_options(f, options)
        print_options_and_catalysts(ticker_symbol, options, confirm, catalysts, next_earnings, f)
        gamma, by_strike = analyze_gamma(contracts, df, f['Trend'], f['Close'], args.rate, args.near_days)
        short = analyze_short_interest(info, df, f['Trend'], catalysts, args.news_days)
        decision = squeeze_adjust(f, confirm, gamma, short)
        print_squeeze(ticker_symbol, gamma, short, decision)

        summaries.append({'Ticker': ticker_symbol, 'Interval': args.interval, 'Source': source,
                          'Generated': generated, **f,
                          **confirm, **decision, **gamma, **short, **options,
                          'Next_Earnings': '' if next_earnings is pd.NaT else next_earnings.strftime('%Y-%m-%d'),
                          'Catalyst_Count': len(catalysts),
                          'Latest_Catalyst': '' if catalysts.empty else catalysts.iloc[-1]['Detail']})

        write_csv(ticker_symbol, df, args.outdir, file_stamp, extra_columns=['Trend_Age', 'Action'],
                  name=f'{prefix}squeeze_forecast_bars')
        for frame, label in ((contracts, 'options'), (by_strike, 'gamma_by_strike')):
            if not frame.empty:
                path = os.path.join(args.outdir, f"{ticker_symbol}_{prefix}{label}_{file_stamp}.csv")
                frame.round(6).to_csv(path, index=False)
                print(f"CSV written: {path}")
        catalyst_file = os.path.join(args.outdir, f"{ticker_symbol}_{prefix}catalysts_{file_stamp}.csv")
        out = catalysts.copy()
        out['Timestamp'] = out['Timestamp'].map(lambda t: t.strftime(TIMESTAMP_FORMAT))
        out.to_csv(catalyst_file, index=False)
        print(f"CSV written: {catalyst_file}")

        # Price chart: squeeze-adjusted action in the title, walls and squeeze targets as extra levels
        notes = '; '.join(n for n in (confirm['Options_Note'], decision['Squeeze_Note']) if n)
        chart_f = {**f, 'Action': decision['Squeeze_Final_Action'],
                   'Reason': f['Reason'] + (f"; {notes}" if notes else '')}
        title = (f"Options P/C volume {options.get('Put_Call_Volume_Ratio', float('nan')):.2f} -> "
                 f"{options.get('Options_Bias')} ({confirm['Options_Confirmation']})  |  "
                 f"Gamma squeeze {gamma.get('Gamma_Squeeze_Risk')}  |  Short squeeze {short.get('Short_Squeeze_Risk')}"
                 + ('' if next_earnings is pd.NaT else f"  |  Earnings {next_earnings:%Y-%m-%d}"))
        extra_levels = [('Call wall', gamma.get('Call_Wall'), COLOR_CALL_WALL),
                        ('Put wall', gamma.get('Put_Wall'), COLOR_PUT_WALL),
                        ('Squeeze T1', decision['Squeeze_Target_1'], COLOR_SQUEEZE),
                        ('Squeeze T2', decision['Squeeze_Target_2'], COLOR_SQUEEZE)]
        # A squeeze target that equals the call wall is only drawn once
        extra_levels = [lv for i, lv in enumerate(extra_levels)
                        if not (lv[0].startswith('Squeeze') and lv[1] == gamma.get('Call_Wall'))]
        plot_forecast(ticker_symbol, df, chart_f, future, args.outdir, not args.no_show, args, intraday,
                      generated, file_stamp, extra_levels=extra_levels, file_label=f'{prefix}squeeze_forecast',
                      extra_title=title, extra_draw=make_extra_draw(f, options, catalysts, next_earnings))
        plot_gamma(ticker_symbol, by_strike, f['Close'], gamma, short, args.outdir, not args.no_show,
                   generated, file_stamp, prefix)

    if summaries:
        summary_file = os.path.join(args.outdir, f"{prefix}squeeze_trend_forecast_summary_{file_stamp}.csv")
        pd.DataFrame(summaries).round(4).to_csv(summary_file, index=False)
        print(f"\nSummary CSV written: {summary_file}")

# --- Execution Example ---
if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Trend forecast confirmed with options and catalysts, "
                                                 "plus gamma squeeze and short squeeze checks (yfinance).")
    add_squeeze_arguments(add_arguments(parser))
    args = parser.parse_args()
    run(args)
