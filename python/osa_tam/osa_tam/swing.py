# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
OSA TAM swing trades: the best 10 stocks to buy and hold for days, weeks, possibly months.

Candidates: the stock pool (python/osa_hold/osa_hold/universe.py): the 150 most traded US stocks by dollar
volume with a price of $10+, a market cap of $2B+, $20M+ of daily dollar volume and 220 daily bars, no ETFs.
Every stock is read on closed daily bars (16:00 ET). Watch list tickers get the same analysis under their
profile and never join the pool.

TAM swing score (0-100):
  trend 30       close above the 50 and 200 day averages with the 50 above the 200 (10, or 5 above the 200
                 only), 50 day average rising (5), ADX 20+ with +DI over -DI (5), close above the 21 day EMA
                 (5), 200 day average rising (5)
  momentum 25    30 day return against SPY (10), 90 day against SPY (5), MACD over its signal (5), RSI 50-70
                 (5; 45-50 or 70-75 get 3)
  setup 25       a pullback to the 21 day EMA (up to 1 ATR above it: 15, 1-2 ATR: 8) or a breakout over the
                 prior 55 day high in the last 5 days on rising volume (15); volume trend (5); a calmer range
                 than usual, ATR under 90% of its 50 day mean (5)
  room 20        ATRs up to the 52 week high (6+ or a new high: 20, 4+: 14, 2+: 8, less: 3)

Rating: BUY (trend up, score 55+, price within 1 ATR of the 21 day EMA: buy now), PULLBACK (the same, but
stretched: the entry waits lower, at the EMA), WATCH (overheated: RSI 80+ or 3.5 ATR over the EMA, or a
score under 55), AVOID (no uptrend: close under the 50 or 200 day average or the 50 day falling).

The plan (ATR = the 14 day average true range, capped so the stop is at most 25% under the entry; days are
trading days):
  entry       half the full size, between the 21 day EMA - 0.5 ATR and the price (BUY, buy by the 3rd daily
              close) or EMA + 0.75 ATR (PULLBACK, buy by the 7th)
  average down a quarter at entry - 1.75 ATR (or the 50 day average when it is near), a quarter at
              entry - 3 ATR; only before Sell 1
  stop        1 ATR under the second add (about 4 ATR under the entry); after Sell 1 it moves to break-even
  sell points Sell 1 entry + 2 ATR (or just under the prior 55 day high) sells a third; Sell 2 entry + 4 ATR
              (or just under the 52 week high) sells half of the rest; Sell 3 entry + 7 ATR sells the rest.
              Dates come from the stock's own trend speed (21 day EMA slope in ATRs a day, 0.15-0.6)
  time stop   sell if Sell 1 has not come within twice its expected days (10-45 trading days)
  max hold    Sell 3's date + 20 trading days, at most 126 (about 6 months)
Sell warnings (on daily closes): close under the 50 day average or a death cross (SELL), two closes under
the 21 day EMA (TRIM; SELL after Sell 1), RSI 80+ or 4 ATR over the EMA (TRIM), a MACD cross down (WATCH;
TRIM after RSI 70+), Parabolic SAR above the price (WATCH), SPY under its 50 day (WATCH) or 200 day (TRIM)
average, earnings within 5 trading days (WATCH: a gap can jump the stop).
"""

from __future__ import annotations

import math
import sys
from dataclasses import dataclass
from pathlib import Path

import pandas as pd

_PYTHON = Path(__file__).resolve().parents[2]
if str(_PYTHON / 'osa_hold') not in sys.path:
    sys.path.insert(0, str(_PYTHON / 'osa_hold'))

from osa_hold.data import DataError  # noqa: E402
from osa_hold.htmlkit import esc, num, pct  # noqa: E402
from osa_hold.market_days import close_time, et, next_close, trading_days_between  # noqa: E402
from osa_hold.params import Params  # noqa: E402
from osa_hold.run import HoldModel  # noqa: E402
from osa_hold.universe import PoolSettings, stock_pool  # noqa: E402

from .indicators import calculate_indicators  # noqa: E402

MARKET = 'SPY'


@dataclass
class TamSettings:
    pool: int = 150                    # the most traded stocks considered
    pool_source: str = 'auto'
    min_price: float = 10.0
    min_market_cap: float = 2e9
    min_dollar_volume: float = 20e6
    history_days: int = 600            # calendar days of daily bars
    min_bars: int = 220
    top: int = 10
    min_score: float = 55.0
    buy_days: int = 3                  # BUY: daily closes to get the entry
    pullback_days: int = 7             # PULLBACK: daily closes to get the entry
    max_hold_days: int = 126           # trading days
    max_stop_pct: float = 0.25         # the stop is at most this far under the entry
    earnings_days: int = 5             # earnings this close is a WATCH warning
    cooldown_days: int = 3
    keep_runs: int = 60


# The TAM core's parameters and their built-in values (osa_prod cpp/osa_hold/tam_model.h tam_param_defaults, the same
# names and numbers): the TamSettings fields, then the rule numbers of analyze / levels / warnings. A core's
# params.json (osa_hold/params.py) goes over them at the start of every run.
TAM_PARAM_DEFAULTS = {
    'pool': 150, 'min_price': 10.0, 'min_market_cap': 2e9, 'min_dollar_volume': 20e6, 'history_days': 600,
    'min_bars': 220, 'top': 10, 'min_score': 55.0, 'buy_days': 3, 'pullback_days': 7, 'max_hold_days': 126,
    'max_stop_pct': 0.25, 'earnings_days': 5, 'cooldown_days': 3, 'keep_runs': 60,
    'hot_rsi': 80, 'hot_ext_atr': 3.5, 'buy_max_ext_atr': 1.0,
    'entry_max_ext_atr': 0.75, 'entry_low_ema_atr': 0.5, 'entry_low_atr': 1.25, 'entry_low_fallback_atr': 0.75,
    'add1_atr': 1.75, 'add2_atr': 3.0, 'add_gap_atr': 1.0, 'stop_under_add2_atr': 1.0,
    'sell1_atr': 2.0, 'sell2_atr': 4.0, 'sell3_atr': 7.0, 'sell1_part': 0.3333333333333333, 'sell2_part': 0.5,
    'speed_min': 0.15, 'speed_max': 0.6, 'entry_weight': 0.5, 'add_weight': 0.25,
    'warn_rsi_hot': 80, 'warn_blowoff_ext_atr': 4.0,
}


def _clamp(x, lo, hi):
    return max(lo, min(hi, x))


def _ret(close: pd.Series, days: int) -> float:
    if len(close) <= days:
        return float('nan')
    return float(close.iloc[-1] / close.iloc[-1 - days] - 1)


def indicators(daily: pd.DataFrame) -> pd.DataFrame:
    df = calculate_indicators(daily, intraday=False)
    df['EMA_21'] = df['Close'].ewm(span=21, adjust=False).mean()
    df['Dollar_Volume'] = df['Close'] * df['Volume']
    return df


def next_earnings(root: Path | None) -> dict:
    """{ticker: next earnings date} from the detailed OSA TAM summary (all_stocks), when it has them."""
    if root is None:
        return {}
    path = root / 'all_stocks' / 'summary_reports' / 'all_stocks_summary.csv'
    try:
        df = pd.read_csv(path, usecols=['Ticker', 'Next_Earnings'], dtype=str)
    except (OSError, ValueError):
        return {}
    out = {}
    for t, d in zip(df['Ticker'], df['Next_Earnings']):
        try:
            day = pd.Timestamp(d)
        except (TypeError, ValueError):
            continue
        if not pd.isna(day):            # a blank cell reads as NaN, which becomes NaT, not an error
            out[str(t)] = day.date()
    return out


class TamModel(HoldModel):
    key = 'tam'
    product = 'OSA TAM'
    product_long = 'Open Stock Analysis Technical Analysis Model'
    title = 'Swing trades'
    noun = 'swing trades'
    card_label = 'swing'
    description = ('OSA TAM: the best 10 stock swing trades to buy and hold for days, weeks or months, each with '
                   'an entry, average-down levels, sell points with dates and sell warnings.')
    score_help = ('TAM swing score 0-100: trend 30, momentum against SPY 25, setup (pullback or breakout) 25, room '
                  'to the 52 week high 20.')
    watchlist_text = ('Swing trade plans (days to months) for every stock of the list: an entry with a buy-by time, '
                      'average-down levels, sell points with dates, a stop and the sell warnings.')
    plan_ratings = ('BUY', 'PULLBACK')
    weekly_stop = False
    table_columns = [('Product', 'Ticker', 'ticker'), ('Score', 'Score', 'score'), ('Rating', 'Rating', 'badge'),
                     ('Price', 'Price', 'price'), ('Change_30d', '30d', 'spct'), ('RS_30', '30d vs SPY', 'spct'),
                     ('RSI_14', 'RSI', 'dec1'), ('ADX_14', 'ADX', 'dec1'), ('ATR_Pct', 'ATR / day', 'pct'),
                     ('Ext_ATR', 'ATRs over EMA 21', 'dec1'), ('Dollar_Volume', '$ volume', 'big')]

    def __init__(self, settings: TamSettings | None = None, root: Path | None = None):
        self.s = settings or TamSettings()
        self.history_days, self.min_bars, self.top = self.s.history_days, self.s.min_bars, self.s.top
        self.keep_runs = self.s.keep_runs
        self.root = root
        self.prm = Params(TAM_PARAM_DEFAULTS)
        self.P = self.prm.get

    param_defaults = TAM_PARAM_DEFAULTS

    def use_params(self, prm: Params) -> None:
        """A core's params over the built-in values: the settings fields and the rule numbers (osa_prod
        TamModel::use_params); the command line's options go over them afterwards."""
        self.prm, self.P = prm, prm.get
        self.s = prm.settings_over(self.s)
        self.history_days, self.min_bars, self.top = self.s.history_days, self.s.min_bars, self.s.top
        self.keep_runs = self.s.keep_runs

    # ------------------------------------------------------------------ market
    def context(self, data) -> dict:
        ctx = {}
        try:
            spy, price = data.daily(MARKET, self.history_days)
            b = indicators(spy)
            last = b.iloc[-1]
            ctx['spy'] = {'close': float(last['Close']), 'sma50': float(last['SMA_50']),
                          'sma200': float(last['SMA_200']), 'ret30': _ret(b['Close'], 30),
                          'ret90': _ret(b['Close'], 90), 'price': price, 'time': close_time(b.index[-1]).isoformat()}
        except DataError as error:
            ctx['spy'] = None
            ctx['spy_error'] = str(error)
        ctx['earnings'] = {k: v.isoformat() for k, v in next_earnings(self.root).items()}
        return ctx

    def universe(self, data, ctx) -> list[tuple[str, dict]]:
        s = self.s
        pool, source = stock_pool(self.root or Path('.'), PoolSettings(
            pool=s.pool, rank_by='dollar_volume', min_price=s.min_price, min_market_cap=s.min_market_cap,
            min_dollar_volume=s.min_dollar_volume, source=s.pool_source))
        ctx['pool_source'] = source
        return [(r['Ticker'], {'Pool_Rank': r.get('Pool_Rank'), 'Dollar_Volume': r.get('Dollar_Volume'),
                               'Market_Cap': r.get('Market_Cap'), 'Name': r.get('Company') or '',
                               'Sector': r.get('Sector') or ''}) for r in pool.to_dict(orient='records')]

    # ------------------------------------------------------------------ one stock
    def analyze(self, ticker, daily, price, snap, ctx, now) -> dict:
        df = indicators(daily)
        last, prev = df.iloc[-1], df.iloc[-2]
        close, atr = float(last['Close']), float(last['ATR_14'])
        if not atr or atr != atr:
            raise DataError("no ATR yet")
        ema21, sma50, sma200 = float(last['EMA_21']), float(last['SMA_50']), float(last['SMA_200'])
        if sma200 != sma200:
            raise DataError("no 200 day average yet")
        spy = ctx.get('spy') or {}
        r30, r90 = _ret(df['Close'], 30), _ret(df['Close'], 90)
        rs30 = (1 + r30) / (1 + spy['ret30']) - 1 if spy and r30 == r30 else float('nan')
        rs90 = (1 + r90) / (1 + spy['ret90']) - 1 if spy and r90 == r90 else float('nan')
        sma50_slope = float(df['SMA_50'].iloc[-1] / df['SMA_50'].iloc[-21] - 1) if len(df) > 21 else float('nan')
        sma200_slope = float(df['SMA_200'].iloc[-1] / df['SMA_200'].iloc[-31] - 1) if len(df) > 231 else float('nan')
        ext = (close - ema21) / atr
        high55 = float(df['High'].iloc[-60:-5].max()) if len(df) > 60 else float('nan')
        high52w = float(df['High'].iloc[-253:-1].max())
        breakout = bool(high55 == high55 and (df['Close'].iloc[-5:] > high55).any())
        dv = df['Dollar_Volume']
        vol_trend = float(dv.iloc[-20:].mean() / dv.iloc[-60:].mean()) if len(df) >= 60 else float('nan')
        atr_ratio = float(atr / df['ATR_14'].iloc[-50:].mean())
        slope_atr = float((df['EMA_21'].iloc[-1] - df['EMA_21'].iloc[-11]) / 10 / atr) if len(df) > 11 else 0.0
        trend_up = close > sma50 and close > sma200 and sma50_slope > 0

        pts = {}
        pts['trend'] = ((10 if close > sma50 > sma200 else 5 if close > sma200 else 0)
                        + (5 if sma50_slope > 0 else 0)
                        + (5 if last['ADX_14'] >= 20 and last['Plus_DI'] > last['Minus_DI'] else 0)
                        + (5 if close > ema21 else 0) + (5 if sma200_slope > 0 else 0))
        rsi = float(last['RSI_14'])
        pts['momentum'] = ((10 * _clamp((rs30 + 0.03) / 0.15, 0, 1) if rs30 == rs30 else 5)
                           + (5 * _clamp((rs90 + 0.05) / 0.25, 0, 1) if rs90 == rs90 else 2.5)
                           + (5 if last['MACD'] > last['MACD_Signal'] else 0)
                           + (5 if 50 <= rsi <= 70 else 3 if 45 <= rsi < 50 or 70 < rsi <= 75 else 0))
        pullback = 15 if trend_up and -0.5 <= ext <= 1.0 else 8 if trend_up and 1.0 < ext <= 2.0 else 0
        brk = 15 if breakout and vol_trend >= 1.2 else 0
        pts['setup'] = (max(pullback, brk) + (5 if vol_trend >= 1.2 else 3 if vol_trend >= 1.0 else 0)
                        + (5 if atr_ratio <= 0.9 else 0))
        room = (high52w - close) / atr
        pts['room'] = 20 if close >= high52w or room >= 6 else 14 if room >= 4 else 8 if room >= 2 else 3
        score = round(sum(pts.values()), 1)

        P = self.P
        hot = rsi >= P('hot_rsi') or ext >= P('hot_ext_atr')
        if not trend_up:
            rating = 'AVOID'
            no_plan = ('No uptrend: ' + ', '.join(x for x, bad in (
                ('close under the 50 day average', close <= sma50), ('close under the 200 day average', close <= sma200),
                ('50 day average falling', not sma50_slope > 0)) if bad))
        elif hot:
            rating, no_plan = 'WATCH', f"Overheated (RSI {rsi:.0f}, {ext:.1f} ATR over the 21 day EMA): wait for a reset"
        elif score < self.s.min_score:
            rating, no_plan = 'WATCH', f"Uptrend, but the score {score:.0f} is under {self.s.min_score:.0f}"
        else:
            rating, no_plan = ('BUY' if (price - ema21) / atr <= P('buy_max_ext_atr') else 'PULLBACK'), ''

        reasons = []
        if close > sma50 > sma200:
            reasons.append('above the 50 and 200 day averages')
        if rs30 == rs30:
            reasons.append(f"30d {rs30:+.0%} vs SPY")
        if breakout:
            reasons.append('broke the 55 day high')
        if pullback == 15:
            reasons.append('pulled back to the 21 day EMA')
        if vol_trend >= 1.2:
            reasons.append(f"volume up {vol_trend - 1:.0%}")
        reasons.append(f"{room:.1f} ATR to the 52 week high" if close < high52w else 'at a 52 week high')

        macd_cross = None
        for back in range(1, 4):
            a, b = df.iloc[-back], df.iloc[-back - 1]
            if a['MACD'] < a['MACD_Signal'] and b['MACD'] >= b['MACD_Signal']:
                macd_cross = back
                break
        earnings = (ctx.get('earnings') or {}).get(ticker)
        return {
            'Product': ticker, 'Name': snap.get('Name') or '', 'Score': score, 'Rating': rating,
            'No_Plan': no_plan, 'Reasons': '; '.join(reasons), 'Price': float(price), 'Close': close,
            'Change_30d': r30, 'Change_90d': r90, 'RS_30': rs30, 'RS_90': rs90, 'RSI_14': rsi,
            'ADX_14': float(last['ADX_14']), 'ATR': atr, 'ATR_Pct': atr / close, 'EMA_21': ema21, 'SMA_50': sma50,
            'SMA_200': sma200, 'Ext_ATR': ext, 'High_55': high55, 'High_52W': high52w, 'Breakout': breakout,
            'Volume_Trend': vol_trend, 'ATR_Ratio': atr_ratio, 'Trend_Speed': slope_atr,
            'Pool_Rank': snap.get('Pool_Rank'), 'Dollar_Volume': snap.get('Dollar_Volume') or float(dv.iloc[-20:].mean()),
            'Sector': snap.get('Sector') or '', 'Next_Earnings': earnings or '',
            'Trend_Points': pts['trend'], 'Momentum_Points': round(pts['momentum'], 1), 'Setup_Points': pts['setup'],
            'Room_Points': pts['room'], 'Bars': len(df),
            '_last': {'time': close_time(df.index[-1]).isoformat(), 'close': close, 'prev_close': float(prev['Close']),
                      'ema21': ema21, 'prev_ema21': float(prev['EMA_21']), 'sma50': sma50, 'sma200': sma200,
                      'rsi': rsi, 'rsi_max10': float(df['RSI_14'].iloc[-10:].max()), 'ext': ext,
                      'macd_cross': macd_cross, 'sar': int(last['SAR_Trend']), 'prev_sar': int(prev['SAR_Trend'])},
        }

    # ------------------------------------------------------------------ the plan
    def levels(self, row: dict, now) -> dict:
        s, price, atr, P = self.s, row['Price'], row['ATR'], self.P
        ema = row['EMA_21']
        entry = price if (price - ema) / atr <= P('entry_max_ext_atr') else ema + P('entry_max_ext_atr') * atr
        a = min(atr, s.max_stop_pct * entry / 4.0)          # the stop sits about 4 ATR under the entry
        low = max(ema - P('entry_low_ema_atr') * a, entry - P('entry_low_atr') * a)
        if low >= entry:
            low = entry - P('entry_low_fallback_atr') * a
        add1 = entry - P('add1_atr') * a
        if entry - 2.5 * a <= row['SMA_50'] <= entry - 1.25 * a:
            add1 = row['SMA_50']
        add2 = min(add1 - P('add_gap_atr') * a, entry - P('add2_atr') * a)
        stop = add2 - P('stop_under_add2_atr') * a
        t1 = entry + P('sell1_atr') * a
        if entry + 1.5 * a <= row['High_55'] <= entry + 3 * a:
            t1 = row['High_55'] * 0.995
        t2 = entry + P('sell2_atr') * a
        if entry + 3.5 * a <= row['High_52W'] <= entry + 6 * a:
            t2 = row['High_52W'] * 0.995
        t3 = entry + P('sell3_atr') * a
        speed = _clamp(row.get('Trend_Speed') or 0, P('speed_min'), P('speed_max'))
        d1 = int(_clamp(math.ceil((t1 - entry) / a / speed), 3, 35))
        d2 = int(_clamp(math.ceil((t2 - entry) / a / speed), d1 + 2, 70))
        d3 = int(_clamp(math.ceil((t3 - entry) / a / speed), d2 + 3, 110))
        time_stop = int(_clamp(2 * d1, 10, 45))
        buy_days = s.buy_days if row['Rating'] == 'BUY' else s.pullback_days
        notes = []
        if row.get('Next_Earnings'):
            notes.append(f"Next earnings {row['Next_Earnings']}: an earnings gap can open past the stop.")
        return {
            'entry_low': low, 'entry_high': entry, 'entry_by': next_close(now, buy_days), 'entry_weight': P('entry_weight'),
            'adds': [('Average down 1', add1, P('add_weight')), ('Average down 2', add2, P('add_weight'))],
            'stop': stop, 'stop_rule': 'low', 'stop_text': 'a trade at or under it sells everything',
            'targets': [('Sell 1', t1, P('sell1_part'), next_close(now, d1)), ('Sell 2', t2, P('sell2_part'), next_close(now, d2)),
                        ('Sell 3', t3, 1.0, next_close(now, d3))],
            'time_stop': next_close(now, time_stop),
            'time_stop_text': 'sell everything if Sell 1 has not been reached by then',
            'max_hold': next_close(now, min(d3 + 20, s.max_hold_days)),
            'breakeven_after': 1, 'notes': notes,
            'cooldown_days': s.cooldown_days,
        }

    # ------------------------------------------------------------------ sell warnings
    def warnings(self, row: dict, plan: dict | None, ctx: dict, now) -> list[dict]:
        x = row['_last']
        t, c = x['time'], x['close']
        sold_one = bool(plan and any(tg['hit'] for tg in plan['targets']))
        out = []

        def add(code, level, text, when=None):
            out.append({'code': code, 'level': level, 'text': text, 'time': when or t, 'price': c})

        if c < x['sma50']:
            add('below_sma50', 'SELL', f"Daily close {c:.2f} under the 50 day average {x['sma50']:.2f}: the swing "
                                       "trend is broken")
        if x['sma50'] < x['sma200']:
            add('death_cross', 'SELL', '50 day average under the 200 day average (death cross)')
        if c < x['ema21'] and x['prev_close'] < x['prev_ema21']:
            if sold_one:
                add('below_ema21', 'SELL', 'Two daily closes under the 21 day EMA after Sell 1: sell the rest')
            else:
                add('below_ema21', 'TRIM', 'Two daily closes under the 21 day EMA: momentum is fading')
        if x['rsi'] >= self.P('warn_rsi_hot'):
            add('rsi_hot', 'TRIM', f"RSI {x['rsi']:.0f}: overbought, take some profit")
        if x['ext'] >= self.P('warn_blowoff_ext_atr'):
            add('blowoff', 'TRIM', f"{x['ext']:.1f} ATR over the 21 day EMA: a blow-off move, take some profit")
        if x['macd_cross']:
            hot = x['rsi_max10'] >= 70
            add('macd_down', 'TRIM' if hot else 'WATCH',
                'MACD crossed under its signal' + (' after RSI 70+' if hot else ''))
        if x['sar'] < 0:
            add('sar_down', 'WATCH', 'Parabolic SAR is above the price')
        spy = ctx.get('spy')
        if spy and row['Product'] != MARKET:
            if spy['close'] < spy['sma200']:
                add('market_weak', 'TRIM', 'SPY closed under its 200 day average: market risk')
            elif spy['close'] < spy['sma50']:
                add('market_weak', 'WATCH', 'SPY closed under its 50 day average')
        earnings = row.get('Next_Earnings')
        day = pd.Timestamp(earnings) if earnings else pd.NaT
        if not pd.isna(day):
            if et(now).date() <= day.date() and trading_days_between(now, day) <= self.s.earnings_days:
                add('earnings', 'WATCH', f"Earnings on {day:%a %b %d}: a gap can jump the stop", et(now))
        return out

    # ------------------------------------------------------------------ page text
    def facts(self, row: dict) -> list[str]:
        return [f"30d {pct(row.get('Change_30d'), 1, signed=True)}",
                f"vs SPY {pct(row.get('RS_30'), 1, signed=True)}", f"RSI {num(row.get('RSI_14')) or 0:.0f}",
                f"ATR {pct(row.get('ATR_Pct'), 1)} a day",
                f"pool rank {int(row['Pool_Rank'])}" if num(row.get('Pool_Rank')) else 'watch list stock']

    def market_html(self, ctx: dict) -> str:
        parts = []
        spy = ctx.get('spy')
        if spy:
            trend = ('above its 50 and 200 day averages' if spy['close'] > spy['sma50'] and spy['close'] > spy['sma200']
                     else 'under its 200 day average' if spy['close'] < spy['sma200'] else 'under its 50 day average')
            parts.append(f'<span class="osa-session">SPY {esc(trend)}</span>')
            parts.append(f'<span class="osa-session">SPY 30d {pct(spy["ret30"], 1, signed=True)}</span>')
        return f'<div class="osa-stats">{"".join(parts)}</div>' if parts else ''

    def intro_html(self) -> str:
        return ('<p class="osa-sub">The best 10 swing trades among the most traded US stocks: buy and hold for days, '
                'weeks, possibly months. Each stock has a <b>plan</b> that keeps its levels and dates until it closes: '
                'buy half of the full size in the <b>entry zone</b> by the buy-by time, <b>average down</b> a quarter '
                'at each lower level (only before Sell 1), <b>sell</b> a third at Sell 1, half the rest at Sell 2 and '
                'the rest at Sell 3, each with the date it is expected around, and sell everything at the <b>stop</b>, '
                'the <b>time stop</b> or a <b>SELL warning</b>. Plans are followed hour by hour through the session, '
                'so every buy, sell and warning shows the time it happened. Daily signals use the 16:00 ET close. The '
                'full size is what you would put into the trade in total. After Sell 1 the stop moves to break-even. '
                'Expected dates follow each stock\'s own trend speed, in trading days.</p>')

    def notes_html(self) -> str:
        return (f'<p class="osa-note">{esc(self.score_help)} Rating: BUY (in an uptrend and near the 21 day EMA: '
                'buy now), PULLBACK (in an uptrend but stretched: the entry waits at the EMA), WATCH (overheated or '
                'a low score), AVOID (no uptrend). Warnings: SELL sells what is left now, TRIM takes some profit, '
                'WATCH is a heads up. After a stop or a sell signal a stock sits out for '
                f'{self.s.cooldown_days} days. Not financial advice.</p>')
