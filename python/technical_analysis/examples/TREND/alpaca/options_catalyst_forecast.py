#!/usr/bin/python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

# Trend forecast (ADX, SAR, MACD, SMA 50/200, EMA 9/20, VWAP, RSI) confirmed with options
# call / put volume and annotated with recent catalysts, all from yfinance.
#
# - Options: call and put volume / open interest across the nearest expirations, put/call
#   ratios, unusual contracts (volume above open interest) and the options implied move.
#   The options bias confirms the price trend, or turns a new BUY / SHORT SELL into HOLD
#   when the options flow points the other way.
# - Catalysts: recent news headlines (tagged by type), analyst upgrades / downgrades,
#   the next earnings date and the ex-dividend date.
#
# Options and catalysts are a snapshot of today: yfinance has no history for them, so they
# confirm the latest bar only.
#
# pip3 install yfinance pandas numpy matplotlib
#
# NOTICE: Output is a rules based estimate from public market data. It is not financial advice.

import argparse
import datetime
import os
import re
import matplotlib
import numpy as np
import pandas as pd
import yfinance as yf

from multi_indicator_trend import (INTRADAY_INTERVALS, TIMESTAMP_FORMAT, COLOR_INK, calculate_indicators,
                                   classify_trend, fetch_data, report, write_csv)
from trend_forecast import (add_trend_age, add_bar_actions, forecast, print_forecast, plot_forecast)

COLOR_CATALYST = "#6250d6"     # news / analyst markers (violet)
COLOR_EARNINGS = "#000000"     # upcoming earnings line
COLOR_MOVE = "#2a78d6"         # options implied move band (blue)

# Keyword tags for news headlines (a headline can get several)
CATALYST_TAGS = {
    'Earnings':    r'earnings|quarter|q[1-4]\b|revenue|eps|results|profit',
    'Guidance':    r'guidance|outlook|forecast|raises|lowers|cuts',
    'Analyst':     r'upgrade|downgrade|price target|initiat|overweight|underweight|outperform|neutral rating',
    'M&A':         r'acqui|merger|buyout|takeover|deal to buy|to be bought',
    'Regulatory':  r'fda|sec\b|approval|antitrust|regulator|probe|investigation|ftc|doj',
    'Legal':       r'lawsuit|sues|settle|court|verdict',
    'Capital':     r'offering|buyback|repurchase|dividend|split|debt|notes due',
    'Product':     r'launch|unveil|release|partnership|contract|order',
    'Management':  r'\bceo\b|\bcfo\b|resign|appoint|steps down|executive',
    'Short squeeze': r'short squeeze|short sellers?|short interest|squeez',
}

# ---------------------------------------------------------------- options

def analyze_options(ticker, price, max_days, max_expirations, unusual_min_volume,
                    bullish_ratio, bearish_ratio):
    """
    Call / put activity across the expirations within max_days.
    Returns (summary dict, contracts DataFrame).
    """
    today = pd.Timestamp.now().normalize()
    expirations = [e for e in (ticker.options or ())
                   if 0 <= (pd.Timestamp(e) - today).days <= max_days][:max_expirations]
    if not expirations:
        return {'Options_Bias': 'Unavailable'}, pd.DataFrame()

    frames = []
    for expiration in expirations:
        chain = ticker.option_chain(expiration)
        for kind, table in (('Call', chain.calls), ('Put', chain.puts)):
            table = table.copy()
            table.insert(0, 'Type', kind)
            table.insert(1, 'Expiration', expiration)
            frames.append(table)
    contracts = pd.concat(frames, ignore_index=True)
    for col in ('volume', 'openInterest', 'impliedVolatility', 'lastPrice', 'strike'):
        contracts[col] = pd.to_numeric(contracts.get(col), errors='coerce').fillna(0)

    calls, puts = contracts[contracts['Type'] == 'Call'], contracts[contracts['Type'] == 'Put']
    call_vol, put_vol = calls['volume'].sum(), puts['volume'].sum()
    call_oi, put_oi = calls['openInterest'].sum(), puts['openInterest'].sum()
    pc_volume = put_vol / call_vol if call_vol else np.nan
    pc_oi = put_oi / call_oi if call_oi else np.nan

    # Unusual activity: today's volume is above the open interest and above a minimum size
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
    if np.isnan(pc_volume):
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
        'Put_Call_Volume_Ratio': round(pc_volume, 3), 'Put_Call_OI_Ratio': round(pc_oi, 3),
        'Unusual_Call_Volume': int(unusual_calls), 'Unusual_Put_Volume': int(unusual_puts),
        'ATM_Implied_Volatility': round(atm_iv, 4) if atm_iv == atm_iv else np.nan,
        'Implied_Move': implied_move, 'Implied_Move_Expiration': expirations[0],
        'Options_Bias': bias,
    }
    return summary, contracts

def confirm_with_options(f, options):
    """Combines the technical action with the options bias."""
    trend, bias, action = f['Trend'], options.get('Options_Bias', 'Unavailable'), f['Action']
    if trend == 'Sideways':
        confirmation = 'N/A (sideways)'
        note = '' if bias in ('Neutral', 'Unavailable') else f'options lean {bias.lower()} - watch for a breakout that way'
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
            'Final_Action': final, 'Options_Note': note}

# ---------------------------------------------------------------- catalysts

def to_market_time(value, tz):
    """
    Parses a timestamp into US Eastern market time, then into the price data's time zone
    (naive if the price data is naive). Epoch numbers are UTC; text with a zone is converted;
    plain dates and times without a zone are taken as US Eastern already.
    """
    if value is None or value == '':
        return pd.NaT
    if isinstance(value, (int, float)):
        ts = pd.to_datetime(value, unit='s', utc=True)
    else:
        ts = pd.to_datetime(str(value), errors='coerce')
        if ts is pd.NaT:
            return pd.NaT
    ts = ts.tz_convert('America/New_York') if ts.tzinfo is not None else ts.tz_localize('America/New_York')
    return ts.tz_convert(tz) if tz is not None else ts.tz_localize(None)

def tag_headline(title):
    tags = [name for name, pattern in CATALYST_TAGS.items() if re.search(pattern, title, re.IGNORECASE)]
    return ', '.join(tags) or 'General'

def get_catalysts(ticker, tz, news_days, analyst_days):
    """Recent news, analyst rating changes and upcoming earnings / dividend dates."""
    now = to_market_time(pd.Timestamp.now(tz='UTC').isoformat(), tz)
    rows = []

    # News: yfinance has returned two layouts, so read both
    for item in (ticker.news or []):
        content = item.get('content', item)
        title = content.get('title') or ''
        when = to_market_time(content.get('pubDate') or content.get('displayTime') or
                              item.get('providerPublishTime'), tz)
        provider = content.get('provider')
        source = provider.get('displayName') if isinstance(provider, dict) else item.get('publisher', '')
        url = (content.get('canonicalUrl') or {}).get('url') if isinstance(content.get('canonicalUrl'), dict) \
            else item.get('link', '')
        if title and when is not pd.NaT and (now - when).days <= news_days:
            rows.append({'Timestamp': when, 'Type': 'News', 'Tags': tag_headline(title),
                         'Detail': title, 'Source': source, 'URL': url})

    # Analyst upgrades / downgrades
    try:
        grades = ticker.upgrades_downgrades
    except Exception:
        grades = None
    if isinstance(grades, pd.DataFrame) and not grades.empty:
        grades = grades.reset_index()
        for _, g in grades.iterrows():
            when = to_market_time(str(g.get('GradeDate')), tz)
            if when is not pd.NaT and (now - when).days <= analyst_days:
                detail = f"{g.get('Firm', '')}: {g.get('Action', '')} {g.get('FromGrade', '') or ''} -> {g.get('ToGrade', '')}"
                rows.append({'Timestamp': when, 'Type': 'Analyst', 'Tags': 'Analyst',
                             'Detail': detail.replace('  ', ' '), 'Source': g.get('Firm', ''), 'URL': ''})

    # Upcoming earnings and ex-dividend dates
    next_earnings = pd.NaT
    try:
        calendar = ticker.calendar
    except Exception:
        calendar = None
    if isinstance(calendar, pd.DataFrame):
        calendar = calendar.iloc[:, 0].to_dict() if not calendar.empty else {}
    if isinstance(calendar, dict):
        earnings = calendar.get('Earnings Date')
        earnings = earnings if isinstance(earnings, (list, tuple)) else [earnings]
        upcoming = [to_market_time(str(d), tz) for d in earnings if d is not None]
        upcoming = [d for d in upcoming if d is not pd.NaT and d >= now.normalize()]
        if upcoming:
            next_earnings = min(upcoming)
            rows.append({'Timestamp': next_earnings, 'Type': 'Earnings (upcoming)', 'Tags': 'Earnings',
                         'Detail': f"Next earnings report {next_earnings:%Y-%m-%d}", 'Source': 'yfinance calendar', 'URL': ''})
        ex_div = calendar.get('Ex-Dividend Date')
        if ex_div is not None:
            when = to_market_time(str(ex_div), tz)
            if when is not pd.NaT and abs((when - now).days) <= max(news_days, 30):
                rows.append({'Timestamp': when, 'Type': 'Ex-dividend', 'Tags': 'Capital',
                             'Detail': f"Ex-dividend date {when:%Y-%m-%d}", 'Source': 'yfinance calendar', 'URL': ''})

    # Numbered oldest first; the same numbers mark the catalysts on the chart
    catalysts = pd.DataFrame(rows, columns=['Timestamp', 'Type', 'Tags', 'Detail', 'Source', 'URL'])
    catalysts = catalysts.sort_values('Timestamp').reset_index(drop=True)
    catalysts.insert(0, 'Number', range(1, len(catalysts) + 1))
    return catalysts, next_earnings

# ---------------------------------------------------------------- output

def print_options_and_catalysts(ticker_symbol, options, confirm, catalysts, next_earnings, f):
    print(f"--- Options for {ticker_symbol} ({options.get('Options_Expirations', 'none')}) ---")
    if options.get('Options_Bias') == 'Unavailable':
        print("  No options data available")
    else:
        print(f"  Calls: volume {options['Call_Volume']:,}  open interest {options['Call_Open_Interest']:,}")
        print(f"  Puts:  volume {options['Put_Volume']:,}  open interest {options['Put_Open_Interest']:,}")
        print(f"  Put/call ratio: volume {options['Put_Call_Volume_Ratio']:.2f}, open interest "
              f"{options['Put_Call_OI_Ratio']:.2f} -> {options['Options_Bias'].upper()}")
        print(f"  Unusual volume (above open interest): calls {options['Unusual_Call_Volume']:,}, "
              f"puts {options['Unusual_Put_Volume']:,}")
        if not np.isnan(options['Implied_Move']):
            print(f"  Implied move to {options['Implied_Move_Expiration']}: +/-{options['Implied_Move']:.2f} "
                  f"(IV {options['ATM_Implied_Volatility']:.0%}) -> {f['Close'] - options['Implied_Move']:.2f} "
                  f"to {f['Close'] + options['Implied_Move']:.2f}")
    print(f"Options confirmation: {confirm['Options_Confirmation']}"
          + (f" ({confirm['Options_Note']})" if confirm['Options_Note'] else ''))
    print(f"FINAL ACTION: {confirm['Final_Action']}  (technical action: {confirm['Technical_Action']})")

    print(f"--- Recent catalysts for {ticker_symbol} ---")
    if catalysts.empty:
        print("  None found")
    for _, c in catalysts.iloc[::-1].head(12).iterrows():   # newest first
        print(f"  #{c['Number']:<3}{c['Timestamp']:%Y-%m-%d %H:%M} | {c['Type']:<19} | {c['Tags']:<20} | {c['Detail'][:80]}")
    if next_earnings is not pd.NaT and f['Expected_End']:
        end = pd.Timestamp(f['Expected_End'])
        end = end.tz_localize(next_earnings.tz) if next_earnings.tz is not None and end.tz is None else end
        if next_earnings <= end:
            print(f"  Warning: earnings on {next_earnings:%Y-%m-%d} fall inside the projected trend window - "
                  f"the trend projection is less reliable across an earnings report")

def make_extra_draw(f, options, catalysts, next_earnings):
    """Chart additions: catalyst markers, upcoming earnings line and the options implied move band."""
    def draw(axes, df, extended, x_end):
        ax = axes[0]
        n = len(df)

        # Past catalysts: violet triangles under the price, numbered to match the CSV order
        past = catalysts[(catalysts['Type'] != 'Earnings (upcoming)') & (catalysts['Timestamp'] >= df.index[0])
                         & (catalysts['Timestamp'] <= df.index[-1] + pd.Timedelta(days=1))]
        y_low = ax.get_ylim()[0]
        last_x, stack = None, 0
        for _, c in past.iterrows():
            x = min(int(df.index.searchsorted(c['Timestamp'])), n - 1)
            # Stack the numbers of catalysts that land close together so they stay readable
            stack = stack + 1 if last_x is not None and x - last_x <= max(n // 60, 2) else 0
            last_x = x
            ax.axvline(x, color=COLOR_CATALYST, linewidth=0.6, alpha=0.5)
            ax.scatter([x], [y_low], marker='^', s=60, color=COLOR_CATALYST, zorder=6, clip_on=False)
            ax.annotate(str(c['Number']), (x, y_low), xytext=(0, 8 + 9 * stack), textcoords='offset points', ha='center',
                        fontsize=7, color=COLOR_CATALYST)
        if len(past):
            ax.scatter([], [], marker='^', color=COLOR_CATALYST, label='Catalyst (see CSV)')

        # Upcoming earnings inside the visible future zone
        if next_earnings is not pd.NaT:
            x = int(extended.searchsorted(next_earnings))
            if n <= x <= x_end:
                for a in axes:
                    a.axvline(x, color=COLOR_EARNINGS, linewidth=1, linestyle='--')
                ax.text(x, ax.get_ylim()[1], f" Earnings {next_earnings:%Y-%m-%d}", fontsize=8,
                        color=COLOR_EARNINGS, va='top', rotation=90)

        # Options implied move band from today to the nearest expiration
        move = options.get('Implied_Move', np.nan)
        if move == move and move:
            x_exp = int(extended.searchsorted(pd.Timestamp(options['Implied_Move_Expiration']).tz_localize(
                extended.tz) if extended.tz is not None else pd.Timestamp(options['Implied_Move_Expiration'])))
            x_exp = max(x_exp, n)
            # The expected move grows with the square root of time, so the band is a widening cone,
            # cut off at the chart edge when the expiration is further out
            xs = np.linspace(n - 1, min(x_exp, x_end), 40)
            spread = move * np.sqrt((xs - (n - 1)) / (x_exp - (n - 1)))
            ax.fill_between(xs, f['Close'] - spread, f['Close'] + spread, color=COLOR_MOVE, alpha=0.12,
                            linewidth=0, label=f"Options implied move +/-{move:.2f} by {options['Implied_Move_Expiration']}")
        ax.legend(loc='lower right', bbox_to_anchor=(1, 1), ncol=5, frameon=False, fontsize=8)
    return draw

def add_arguments(parser):
    """Command line options shared with squeeze_forecast.py."""
    parser.add_argument("tickers", nargs="*", default=["SPY"], help="Ticker symbols (default: SPY)")
    parser.add_argument("--interval", default="1d",
                        help="Bar size: 1m, 2m, 5m, 15m, 30m, 1h, 90m, 1d, 1wk (default: 1d)")
    parser.add_argument("--period", default=None,
                        help="yfinance history period (default: 5y for daily, 60d intraday, 7d for 1m)")
    parser.add_argument("--option-days", type=int, default=45,
                        help="Use option expirations within this many days (default: 45)")
    parser.add_argument("--max-expirations", type=int, default=6,
                        help="Maximum number of option expirations to download (default: 6)")
    parser.add_argument("--unusual-volume", type=int, default=500,
                        help="Minimum contract volume to count as unusual when above open interest (default: 500)")
    parser.add_argument("--bullish-pc", type=float, default=0.7,
                        help="Put/call volume ratio at or below this is bullish (default: 0.7)")
    parser.add_argument("--bearish-pc", type=float, default=1.0,
                        help="Put/call volume ratio at or above this is bearish (default: 1.0)")
    parser.add_argument("--news-days", type=int, default=7, help="Days of news to include (default: 7)")
    parser.add_argument("--analyst-days", type=int, default=30,
                        help="Days of analyst upgrades / downgrades to include (default: 30)")
    parser.add_argument("--adx-threshold", type=float, default=20,
                        help="ADX below this value is treated as sideways (default: 20)")
    parser.add_argument("--score-threshold", type=int, default=3,
                        help="Votes needed for a bullish or bearish call (default: 3)")
    parser.add_argument("--confirm-bars", type=int, default=3,
                        help="Bars a new trend must hold before the label changes (default: 3)")
    parser.add_argument("--fresh-bars", type=int, default=5,
                        help="A trend this many bars old or younger counts as new: BUY / SHORT SELL (default: 5)")
    parser.add_argument("--horizon", type=int, default=5,
                        help="Bars ahead used for the chance-of-continuing figure (default: 5)")
    parser.add_argument("--plot-bars", type=int, default=300,
                        help="Number of most recent bars drawn on the chart (default: 300)")
    parser.add_argument("--outdir", default=".", help="Directory for the CSV and PNG files (default: .)")
    parser.add_argument("--no-show", action="store_true", help="Save the charts without opening a window")
    return parser

# --- Execution Example ---
if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Trend forecast confirmed with options call / put volume "
                                                 "and annotated with recent catalysts (yfinance).")
    add_arguments(parser)
    args = parser.parse_args()

    if args.no_show:
        matplotlib.use("Agg")
    os.makedirs(args.outdir, exist_ok=True)

    intraday = args.interval in INTRADAY_INTERVALS
    period = args.period or ('7d' if args.interval == '1m' else '60d' if intraday else '5y')
    now = datetime.datetime.now()
    generated = now.strftime(TIMESTAMP_FORMAT)
    file_stamp = now.strftime('%Y%m%d_%H%M%S')
    print(f"Run started: {generated}")

    summaries = []
    for ticker_symbol in args.tickers:
        print(f"\nFetching data for {ticker_symbol}...")
        df = fetch_data(ticker_symbol, period, args.interval)
        if len(df) < 60:
            print(f"Not enough data returned for {ticker_symbol}.")
            continue
        df = classify_trend(calculate_indicators(df, intraday), args.adx_threshold, args.score_threshold,
                            args.confirm_bars)
        df = add_bar_actions(add_trend_age(df), args.fresh_bars)
        report(ticker_symbol, df)
        f, future = forecast(df, args.interval, intraday, args.horizon, args.fresh_bars)
        print_forecast(ticker_symbol, f, args.horizon)

        ticker = yf.Ticker(ticker_symbol)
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

        confirm = confirm_with_options(f, options)
        print_options_and_catalysts(ticker_symbol, options, confirm, catalysts, next_earnings, f)
        summaries.append({'Ticker': ticker_symbol, 'Interval': args.interval, 'Generated': generated, **f,
                          **confirm, **options,
                          'Next_Earnings': '' if next_earnings is pd.NaT else next_earnings.strftime('%Y-%m-%d'),
                          'Catalyst_Count': len(catalysts),
                          'Latest_Catalyst': '' if catalysts.empty else catalysts.iloc[-1]['Detail']})

        write_csv(ticker_symbol, df, args.outdir, file_stamp, extra_columns=['Trend_Age', 'Action'],
                  name='options_forecast_bars')
        if not contracts.empty:
            options_file = os.path.join(args.outdir, f"{ticker_symbol}_options_{file_stamp}.csv")
            contracts.to_csv(options_file, index=False)
            print(f"CSV written: {options_file}")
        catalyst_file = os.path.join(args.outdir, f"{ticker_symbol}_catalysts_{file_stamp}.csv")
        out = catalysts.copy()
        out['Timestamp'] = out['Timestamp'].map(lambda t: t.strftime(TIMESTAMP_FORMAT))
        out.to_csv(catalyst_file, index=False)
        print(f"CSV written: {catalyst_file}")

        # Chart: the final action goes in the title, catalysts and the implied move on the price panel
        chart_f = {**f, 'Action': confirm['Final_Action'],
                   'Reason': f['Reason'] + (f"; {confirm['Options_Note']}" if confirm['Options_Note'] else '')}
        title = (f"Options: P/C volume {options.get('Put_Call_Volume_Ratio', float('nan')):.2f} -> "
                 f"{options.get('Options_Bias')} ({confirm['Options_Confirmation']})"
                 + ('' if next_earnings is pd.NaT else f"  |  Next earnings {next_earnings:%Y-%m-%d}"))
        plot_forecast(ticker_symbol, df, chart_f, future, args.outdir, not args.no_show, args, intraday,
                      generated, file_stamp, file_label='options_forecast', extra_title=title,
                      extra_draw=make_extra_draw(f, options, catalysts, next_earnings))

    if summaries:
        summary_file = os.path.join(args.outdir, f"options_trend_forecast_summary_{file_stamp}.csv")
        pd.DataFrame(summaries).round(4).to_csv(summary_file, index=False)
        print(f"\nSummary CSV written: {summary_file}")
