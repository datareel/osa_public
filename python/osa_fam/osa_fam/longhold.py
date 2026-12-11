# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
OSA FAM long holds: the best 10 stocks to buy and hold for months or years.

Candidates: the stock pool (python/osa_hold/osa_hold/universe.py) ranked by market cap: the 120 largest US
stocks with a price of $5+, a market cap of $10B+, $10M+ of daily dollar volume and 300 daily bars, no ETFs.
Each is read on closed daily bars (16:00 ET) and weekly bars (the week's last close), and its company
fundamentals are scored by the FAM fundamentals score (scoring.py, the same checks as the company reports).
Watch list tickers get the same analysis under their profile and never join the pool.

FAM long hold score (0-100):
  fundamentals 50  the FAM fundamentals score (profitability, valuation, financial health, growth, analyst view;
                   0-100) halved
  value 20         under the 5 year high (10-35%: 10, within 10%: 6, 35-55%: 6, more: 2) and the price against
                   its 200 day average (0.95 or less: 10, 1.05: 8, 1.15: 6, 1.3: 3, more: 0)
  health 30        close over the 200 day average (8), the 50 week average rising (6), weekly RSI 40-65 (6; 35-75:
                   3), a year against SPY (even or better: 6, within -15%: 3), a rising 3 year trend line (4)

Rating: AVOID (a toxic asset, fundamentals under 40 or a score under 45), WATCH (limited fundamentals data,
overheated: 1.5x the 200 day average or a weekly RSI of 80+, a downtrend under a falling 50 week average, or a
score under 60), BUY (price within 1.15x its 200 day average: accumulate now), ACCUMULATE (a good company but
stretched: the zone waits near the 200 day average).

The plan (days are trading days):
  entry        half the full size: from 7% under the price up to the price (BUY, buy by the 10th daily close),
               or 0.97-1.1x the 200 day average (ACCUMULATE, by the 40th)
  average down a quarter at 12% under the entry (or just over the 1 year low when it is 8-25% under), a quarter
               at 24% under (or just over the 2 year low when it is 20-40% under); only before Sell 1
  stop         15% under the second add, on a WEEKLY close (the week's last trading day): the thesis is broken
  sell points  Sell 1 at the 52 week high or the mean analyst target, whichever is higher (1.2x-1.6x the
               entry), sells a quarter; Sell 2 (1.3x Sell 1, at least 1.8x the entry) sells a third of the rest;
               Sell 3 (1.35x Sell 2, at least 2.5x the entry) sells half of the rest; the last quarter rides until
               a sell warning or the max hold. Dates follow the stock's 3 year trend pace (8-40% a year)
  reviews      every quarter (63 trading days, about each earnings report); max hold 5 years
Sell warnings: two weekly closes under the 50 week average (TRIM; SELL once Sell 1 is done), 1.45x the 200
day average (TRIM) or 1.8x (SELL), weekly RSI 85+ (TRIM), a death cross in the last 10 days (WATCH), the
fundamentals score down 15 points since the plan (WATCH), 25 (TRIM) or under 40 (SELL), a toxic asset
(SELL), SPY under its 200 day average (WATCH).

Fundamentals are cached in ~/osa_data/var/osa_fam/fundamentals/<TICKER>.json for fund_max_age_hours, and
after each full run the company report of every stock on the page (and on the watch lists) is written to
~/osa_data/fam/<TICKER>/<TICKER>.html, which the cards link to.
"""

from __future__ import annotations

import json
import logging
import math
import os
import sys
import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

_PYTHON = Path(__file__).resolve().parents[2]
for _p in (_PYTHON / 'osa_hold', _PYTHON):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from osa_hold.data import DataError, weekly_bars  # noqa: E402
from osa_hold.htmlkit import big, clean_for_json, esc, num, pct  # noqa: E402
from osa_hold.market_days import close_time, next_close  # noqa: E402
from osa_hold.params import Params  # noqa: E402
from osa_hold.run import HoldModel  # noqa: E402
from osa_hold.storage import atomic_write_text  # noqa: E402
from osa_hold.universe import PoolSettings, stock_pool  # noqa: E402

from .config import TIMESTAMP_FORMAT, Paths, Settings  # noqa: E402
from .toxic import TOXIC  # noqa: E402

log = logging.getLogger('osa_fam.longhold')

MARKET = 'SPY'


@dataclass
class FamSettings:
    pool: int = 120                    # the largest stocks considered
    pool_source: str = 'auto'
    min_price: float = 5.0
    min_market_cap: float = 10e9
    min_dollar_volume: float = 10e6
    history_days: int = 1900           # calendar days of daily bars (5 years for the high and the trend)
    min_bars: int = 300
    top: int = 10
    min_score: float = 60.0
    buy_days: int = 10
    accumulate_days: int = 40
    max_hold_days: int = 1260          # trading days (5 years)
    review_days: int = 63              # a quarter
    cooldown_days: int = 14
    keep_runs: int = 60
    min_coverage: float = 0.5          # share of the fundamentals points that need data
    fund_max_age_hours: float = 72.0   # cached company fundamentals this old are reused
    split_calendar: bool = True        # read the Nasdaq split calendar (toxic asset check)
    request_delay: float = 2.0


# The FAM core's parameters and their built-in values (osa_prod cpp/osa_hold/fam_model.h fam_param_defaults, the same
# names and numbers): the FamSettings fields, then the rule numbers of levels / warnings. A core's params.json
# (osa_hold/params.py) goes over them at the start of every run. min_coverage, split_calendar and request_delay are
# not parameters (osa_prod keeps them fixed).
FAM_PARAM_DEFAULTS = {
    'pool': 120, 'min_price': 5.0, 'min_market_cap': 10e9, 'min_dollar_volume': 10e6, 'history_days': 1900,
    'min_bars': 300, 'top': 10, 'min_score': 60.0, 'buy_days': 10, 'accumulate_days': 40, 'max_hold_days': 1260,
    'review_days': 63, 'cooldown_days': 14, 'keep_runs': 60, 'fund_max_age_hours': 72.0,
    'buy_zone_low': 0.93, 'accumulate_entry_sma200': 1.1, 'accumulate_low_sma200': 0.97, 'accumulate_low_entry': 0.95,
    'add1_entry': 0.88, 'add2_add1': 0.88, 'add2_entry': 0.76, 'stop_add2': 0.85,
    'sell1_min': 1.2, 'sell1_max': 1.6, 'sell2_sell1': 1.3, 'sell2_min': 1.8, 'sell3_sell2': 1.35, 'sell3_min': 2.5,
    'pace_min': 0.08, 'pace_max': 0.4, 'entry_weight': 0.5, 'add_weight': 0.25,
    'sell1_part': 0.25, 'sell2_part': 0.3333333333333333, 'sell3_part': 0.5,
    'warn_stretched_trim': 1.45, 'warn_stretched_sell': 1.8, 'warn_weekly_rsi': 85, 'warn_fund_floor': 40,
    'warn_fund_drop_watch': 15, 'warn_fund_drop_trim': 25,
}


def _clamp(x, lo, hi):
    return max(lo, min(hi, x))


def _f(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return float('nan')


def rsi(close: pd.Series, n: int = 14) -> pd.Series:
    delta = close.diff()
    gain = delta.clip(lower=0).ewm(alpha=1 / n, adjust=False).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1 / n, adjust=False).mean()
    rs = gain / loss.replace(0, np.nan)
    return (100 - 100 / (1 + rs)).where(loss != 0, 100.0)


def trend_cagr(close: pd.Series, bars: int = 756) -> float:
    """The yearly growth of a straight line fitted to log prices over the last `bars` trading days.

    The least squares slope in closed form, summed in order in long double (x86 80 bit), as osa_prod's
    cpp/osa_hold/fam_model.h trend_cagr does, so the two are equal to the last bit (numpy.polyfit's LAPACK solve
    differed from it by ~1e-13 relative, which showed in the CSV files and the plan books)."""
    c = close.iloc[-bars:]
    c = c[c > 0]
    if len(c) < 120:
        return float('nan')
    ld = np.longdouble
    n, sx, sy, sxx, sxy = ld(len(c)), ld(0), ld(0), ld(0), ld(0)
    for i, v in enumerate(c.to_numpy(float).tolist()):
        x, y = ld(i), ld(math.log(v))
        sx += x
        sy += y
        sxx += x * x
        sxy += x * y
    slope = float((n * sxy - sx * sy) / (n * sxx - sx * sx))
    return float(math.exp(slope * 252) - 1)


class FamModel(HoldModel):
    key = 'fam'
    product = 'OSA FAM'
    product_long = 'Open Stock Analysis Fundamental Analysis Model'
    title = 'Long holds'
    noun = 'long holds'
    card_label = 'long hold'
    news_days = 30               # a long hold: a month of news
    description = ('OSA FAM: the best 10 stocks to buy and hold for months or years, each with an accumulation '
                   'zone, average-down levels, sell points with dates and sell warnings.')
    score_help = ('FAM long hold score 0-100: company fundamentals 50 (profitability, valuation, financial health, '
                  'growth, analyst view), value 20 (under the 5 year high, price against the 200 day average), '
                  'health 30 (200 day and 50 week averages, weekly RSI, a year vs SPY, trend line).')
    watchlist_text = ('Long hold plans (months to years) for every stock of the list: an accumulation zone with a '
                      'buy-by time, average-down levels, sell points with dates, a weekly-close stop and the sell '
                      'warnings.')
    plan_ratings = ('BUY', 'ACCUMULATE')
    weekly_stop = True
    table_columns = [('Product', 'Ticker', 'ticker'), ('Score', 'Score', 'score'), ('Rating', 'Rating', 'badge'),
                     ('Price', 'Price', 'price'), ('Fund_Score', 'Fundamentals', 'int'),
                     ('Market_Cap', 'Market cap', 'big'), ('From_High', 'From 5y high', 'spct'),
                     ('To_SMA200', 'Price / 200d', 'dec2'), ('Forward_PE', 'Fwd P/E', 'dec1'),
                     ('RS_1y', '1y vs SPY', 'spct'), ('Weekly_RSI', 'Weekly RSI', 'dec1'),
                     ('Trend_CAGR', 'Trend / yr', 'spct')]

    def __init__(self, settings: FamSettings | None = None, root: Path | None = None):
        self.s = settings or FamSettings()
        self.history_days, self.min_bars, self.top = self.s.history_days, self.s.min_bars, self.s.top
        self.keep_runs = self.s.keep_runs
        self.root = root
        self.elite_downloader = None      # the tests pass fakes
        self.split_downloader = None
        self.no_fund_fetch = False        # --no-fund-fetch: the fundamentals cache only (osa_prod osa_fam_hold)
        self.write_reports = True         # --no-reports: no company report pages after the run
        self.include_etfs = False         # --include-etfs: ETFs and funds analyzed too (osa_prod osa_fam_hold)
        self.funds: dict = {}             # ticker -> {'row', 'checks', 'signals'} of this run
        self._sources = None
        self.prm = Params(FAM_PARAM_DEFAULTS)
        self.P = self.prm.get

    param_defaults = FAM_PARAM_DEFAULTS

    def use_params(self, prm: Params) -> None:
        """A core's params over the built-in values (osa_prod FamModel::use_params); the command line's options go
        over them afterwards."""
        self.prm, self.P = prm, prm.get
        self.s = prm.settings_over(self.s)
        self.history_days, self.min_bars, self.top = self.s.history_days, self.s.min_bars, self.s.top
        self.keep_runs = self.s.keep_runs

    # ------------------------------------------------------------------ settings of the company reports
    def fam_settings(self) -> Settings:
        return Settings(request_delay=self.s.request_delay, min_coverage=self.s.min_coverage,
                        finviz_auth=os.environ.get('FINVIZ_AUTH_TOKEN', ''), split_calendar=self.s.split_calendar,
                        include_etfs=self.include_etfs)

    def cache_dir(self) -> Path:
        root = self.root or Path('.')          # var/osa_fam/fundamentals; proc/ until the 2026-11-02n migration
        new, old = root / 'var' / 'osa_fam' / 'fundamentals', root / 'proc' / 'osa_fam' / 'fundamentals'
        return new if new.exists() or not old.exists() else old

    # ------------------------------------------------------------------ market
    def context(self, data) -> dict:
        ctx = {}
        try:
            spy, price = data.daily(MARKET, self.history_days)
            c = spy['Close']
            sma200 = c.rolling(200).mean()
            ctx['spy'] = {'close': float(c.iloc[-1]), 'sma200': float(sma200.iloc[-1]),
                          'ret1y': float(c.iloc[-1] / c.iloc[-253] - 1) if len(c) > 253 else None,
                          'price': price, 'time': close_time(spy.index[-1]).isoformat()}
        except DataError as error:
            ctx['spy'] = None
            ctx['spy_error'] = str(error)
        return ctx

    def universe(self, data, ctx) -> list[tuple[str, dict]]:
        s = self.s
        pool, source = stock_pool(self.root or Path('.'), PoolSettings(
            pool=s.pool, rank_by='market_cap', min_price=s.min_price, min_market_cap=s.min_market_cap,
            min_dollar_volume=s.min_dollar_volume, source=s.pool_source))
        ctx['pool_source'] = source
        return [(r['Ticker'], {'Pool_Rank': r.get('Pool_Rank'), 'Dollar_Volume': r.get('Dollar_Volume'),
                               'Market_Cap': r.get('Market_Cap'), 'Name': r.get('Company') or '',
                               'Sector': r.get('Sector') or ''}) for r in pool.to_dict(orient='records')]

    # ------------------------------------------------------------------ fundamentals
    def _cached(self, ticker: str) -> dict | None:
        path = self.cache_dir() / f"{ticker.replace('^', 'IDX_')}.json"
        try:
            got = json.loads(path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return None
        if time.time() - float(got.get('epoch', 0)) > self.s.fund_max_age_hours * 3600:
            return None
        return got

    def prepare(self, data, symbols, ctx) -> None:
        """The company fundamentals of every stock: from the cache when fresh, else the company profile."""
        want = [t for t in symbols if t not in self.funds and t != MARKET]
        missing = []
        for t in want:
            got = self._cached(t)
            if got is not None:
                self.funds[t] = got
            else:
                missing.append(t)
        if not missing:
            return
        self.fetch_funds(data.provider, data.now, missing, cached=len(want) - len(missing))

    def fetch_funds(self, provider, now, tickers, cached=None) -> dict:
        """Reads the company fundamentals of these tickers (the run-wide sources once, then each company) into
        self.funds and the cache; returns the ones that failed, {ticker: {'fund': True} | {'error': text}} (osa_prod
        FamModel::fetch_funds). With no_fund_fetch nothing is read: every ticker is {'error': 'not read'}."""
        from .pipeline import SkippedFund, company_fundamentals, load_sources
        failed = {}
        if self.no_fund_fetch:
            for t in tickers:
                self.funds[t] = failed[t] = {'error': 'not read'}
            return failed
        if cached is not None:
            log.info("company fundamentals: %d from the cache, %d to read", cached, len(tickers))
        settings = self.fam_settings()
        now = pd.Timestamp(now).to_pydatetime().replace(tzinfo=None)
        if self._sources is None:
            self._sources = load_sources(settings, now, self.elite_downloader, self.split_downloader)
        elite, calendar = self._sources
        generated = now.strftime(TIMESTAMP_FORMAT)
        for t in tickers:
            try:
                row, checks, signals = company_fundamentals(t, provider, settings, now, generated,
                                                            elite.get(t), calendar)
            except SkippedFund:
                self.funds[t] = failed[t] = {'fund': True}
                continue
            except Exception as error:   # the stock is skipped in analyze()
                self.funds[t] = failed[t] = {'error': f"{type(error).__name__}: {error}"}
                log.warning("%s: no company fundamentals (%s)", t, error)
                continue
            got = clean_for_json({'epoch': time.time(), 'row': row, 'checks': checks, 'signals': signals})
            self.funds[t] = got
            try:
                atomic_write_text(self.cache_dir() / f"{t.replace('^', 'IDX_')}.json",
                                  json.dumps(got, default=str, allow_nan=False))
            except OSError as error:
                log.warning("%s: fundamentals cache not written (%s)", t, error)
                self.funds[t] = failed[t] = {'error': f"OSError: {error}"}      # osa_prod: the stock is skipped
        return failed

    # ------------------------------------------------------------------ one stock
    def analyze(self, ticker, daily, price, snap, ctx, now) -> dict:
        got = self.funds.get(ticker) or {}
        if got.get('fund'):
            raise DataError('an ETF or fund: no company fundamentals')
        if 'row' not in got:
            raise DataError(f"no company fundamentals ({got.get('error', 'not read')})")
        f = got['row']
        c = daily['Close']
        n = len(daily)
        sma200 = c.rolling(200).mean()
        sma50 = c.rolling(50).mean()
        if sma200.iloc[-1] != sma200.iloc[-1]:
            raise DataError('no 200 day average yet')
        close = float(c.iloc[-1])
        weekly = weekly_bars(daily, now)
        w_sma50 = weekly['Close'].rolling(50).mean()
        w50 = float(w_sma50.iloc[-1]) if len(w_sma50) else float('nan')
        w50_prev = float(w_sma50.iloc[-5]) if len(w_sma50) > 5 else float('nan')
        w_rsi = rsi(weekly['Close'])
        weekly_rsi = float(w_rsi.iloc[-1]) if len(w_rsi) > 15 else float('nan')
        high5y = float(daily['High'].iloc[-1260:].max())
        high52w = float(daily['High'].iloc[-252:].max())
        low1y = float(daily['Low'].iloc[-252:].min())
        low2y = float(daily['Low'].iloc[-504:].min())
        from_high = price / high5y - 1
        to200 = price / float(sma200.iloc[-1])
        ret1y = float(c.iloc[-1] / c.iloc[-253] - 1) if n > 253 else float('nan')
        spy1y = (ctx.get('spy') or {}).get('ret1y')
        rs1y = (1 + ret1y) / (1 + spy1y) - 1 if spy1y is not None and ret1y == ret1y else float('nan')
        cagr = trend_cagr(c)
        fund = _f(f.get('FAM_Score'))
        fund_rating = f.get('FAM_Rating') or ''
        toxic = fund_rating == TOXIC

        pts = {'fundamentals': round(fund / 2, 1) if fund == fund else 0.0}
        dd = -from_high
        pts['high'] = 10 if 0.10 <= dd <= 0.35 else 6 if dd < 0.10 else 6 if dd <= 0.55 else 2
        pts['average'] = (10 if to200 <= 0.95 else 8 if to200 <= 1.05 else 6 if to200 <= 1.15 else 3
                          if to200 <= 1.3 else 0)
        rising50w = w50 == w50 and w50_prev == w50_prev and w50 > w50_prev
        pts['health'] = ((8 if close > sma200.iloc[-1] else 0) + (6 if rising50w else 0)
                         + (6 if 40 <= weekly_rsi <= 65 else 3 if 35 <= weekly_rsi <= 75 else 0)
                         + ((6 if rs1y >= 0 else 3 if rs1y >= -0.15 else 0) if rs1y == rs1y else 3)
                         + (4 if cagr == cagr and cagr > 0 else 0))
        score = round(sum(pts.values()), 1)

        downtrend = w50 == w50 and close < w50 and not rising50w
        if toxic:
            rating, no_plan = 'AVOID', f"Toxic asset: {f.get('Toxic_Reasons') or 'reverse split and distress'}"
        elif fund == fund and fund < 40:
            rating, no_plan = 'AVOID', f"Fundamentals score {fund:.0f}: {fund_rating.lower()} fundamentals"
        elif score < 45:
            rating, no_plan = 'AVOID', f"Score {score:.0f}: weak fundamentals, value or health"
        elif fund_rating == 'Limited data':
            rating, no_plan = 'WATCH', 'Limited fundamentals data: not enough to hold for years'
        elif to200 >= 1.5 or weekly_rsi >= 80:
            rating, no_plan = 'WATCH', (f"Overheated ({to200:.2f}x the 200 day average, weekly RSI {weekly_rsi:.0f}): "
                                        'wait for it to cool off')
        elif downtrend:
            rating, no_plan = 'WATCH', ('Still in a downtrend (under a falling 50 week average): wait for a weekly '
                                        'close over it')
        elif score < self.s.min_score:
            rating, no_plan = 'WATCH', f"Score {score:.0f} is under {self.s.min_score:.0f}"
        else:
            rating, no_plan = ('BUY' if to200 <= 1.15 else 'ACCUMULATE'), ''

        reasons = []
        if fund == fund:
            reasons.append(f"fundamentals {fund:.0f}/100 ({fund_rating.lower()})")
        reasons.append(f"{dd:.0%} under its 5 year high" if dd >= 0.03 else 'at its 5 year high')
        reasons.append(f"{to200:.2f}x the 200 day average")
        if rs1y == rs1y:
            reasons.append(f"1y {rs1y:+.0%} vs SPY")
        if cagr == cagr:
            reasons.append(f"trend {cagr:+.0%} a year")
        if f.get('Toxic_Status') and not toxic:
            reasons.append(f"{f['Toxic_Status']}: {f.get('Toxic_Reasons') or ''}".strip(': '))

        cross = None
        for back in range(1, 11):
            if n > back + 1 and sma50.iloc[-back] < sma200.iloc[-back] and sma50.iloc[-back - 1] >= sma200.iloc[-back - 1]:
                cross = back
                break
        last_week = (close_time(weekly.index[-1]).isoformat(), float(weekly['Close'].iloc[-1])) if len(weekly) \
            else (None, None)
        below_w50 = bool(len(weekly) >= 2 and w50 == w50 and weekly['Close'].iloc[-1] < w_sma50.iloc[-1]
                         and weekly['Close'].iloc[-2] < w_sma50.iloc[-2])
        target = _f(f.get('Target_Mean'))
        return {
            'Product': ticker, 'Name': f.get('Company') or snap.get('Name') or '', 'Score': score, 'Rating': rating,
            'No_Plan': no_plan, 'Reasons': '; '.join(reasons), 'Price': float(price), 'Close': close,
            'Fund_Score': fund, 'Fund_Rating': fund_rating, 'Coverage': _f(f.get('Coverage')),
            'Toxic_Status': f.get('Toxic_Status') or '', 'Market_Cap': _f(f.get('Market_Cap')) if
            _f(f.get('Market_Cap')) == _f(f.get('Market_Cap')) else snap.get('Market_Cap'),
            'Forward_PE': _f(f.get('Forward_PE')), 'Target_Mean': target, 'Sector': f.get('Sector') or snap.get('Sector') or '',
            'High_5Y': high5y, 'High_52W': high52w, 'From_High': from_high, 'To_SMA200': to200,
            'SMA_200': float(sma200.iloc[-1]), 'SMA_50': float(sma50.iloc[-1]), 'Week_SMA_50': w50,
            'Weekly_RSI': weekly_rsi, 'Change_1y': ret1y, 'RS_1y': rs1y, 'Trend_CAGR': cagr, 'Low_1y': low1y,
            'Low_2y': low2y, 'Pool_Rank': snap.get('Pool_Rank'),
            'Fundamentals_Points': pts['fundamentals'], 'Value_Points': pts['high'] + pts['average'],
            'Health_Points': pts['health'], 'Bars': n,
            '_last': {'time': close_time(daily.index[-1]).isoformat(), 'close': close, 'to200': close / sma200.iloc[-1],
                      'weekly_rsi': weekly_rsi, 'cross': cross, 'week_time': last_week[0], 'week_close': last_week[1],
                      'below_w50': below_w50, 'w50': w50, 'fund': fund, 'toxic': toxic},
        }

    # ------------------------------------------------------------------ the plan
    def levels(self, row: dict, now) -> dict:
        s, price, P = self.s, row['Price'], self.P
        if row['Rating'] == 'BUY':
            entry, low, days = price, price * P('buy_zone_low'), s.buy_days
        else:
            entry = min(price, row['SMA_200'] * P('accumulate_entry_sma200'))
            low, days = min(row['SMA_200'] * P('accumulate_low_sma200'), entry * P('accumulate_low_entry')), s.accumulate_days
        add1 = entry * P('add1_entry')
        if entry * 0.75 <= row['Low_1y'] * 1.02 <= entry * 0.92:
            add1 = row['Low_1y'] * 1.02
        add2 = min(add1 * P('add2_add1'), entry * P('add2_entry'))
        if entry * 0.6 <= row['Low_2y'] * 1.02 <= entry * 0.8 and row['Low_2y'] * 1.02 < add1 * 0.92:
            add2 = row['Low_2y'] * 1.02
        stop = add2 * P('stop_add2')
        target = row.get('Target_Mean')
        first = max(row['High_52W'], target if target == target and target else 0)
        s1 = _clamp(first, entry * P('sell1_min'), entry * P('sell1_max'))
        s2 = max(s1 * P('sell2_sell1'), entry * P('sell2_min'))
        s3 = max(s2 * P('sell3_sell2'), entry * P('sell3_min'))
        cagr = row.get('Trend_CAGR')
        pace = _clamp(cagr if cagr == cagr and cagr is not None else 0.1, P('pace_min'), P('pace_max'))

        def days_to(target_price):
            return math.log(target_price / entry) / math.log(1 + pace) * 252

        d1 = int(_clamp(days_to(s1), 40, 504))
        d2 = int(_clamp(days_to(s2), d1 + 40, 756))
        d3 = int(_clamp(days_to(s3), d2 + 60, s.max_hold_days - 20))
        return {
            'entry_low': low, 'entry_high': entry, 'entry_by': next_close(now, days), 'entry_weight': P('entry_weight'),
            'adds': [('Average down 1', add1, P('add_weight')), ('Average down 2', add2, P('add_weight'))],
            'stop': stop, 'stop_rule': 'weekly_close',
            'stop_text': "a weekly close (the week's last trading day, 16:00 ET) under it sells everything: the "
                         'thesis is broken',
            'targets': [('Sell 1', s1, P('sell1_part'), next_close(now, d1)), ('Sell 2', s2, P('sell2_part'), next_close(now, d2)),
                        ('Sell 3', s3, P('sell3_part'), next_close(now, d3))],
            'runner': ('The last quarter rides until a SELL warning (2 weekly closes under the 50 week average after '
                       'Sell 1, 1.8x the 200 day average, broken fundamentals) or the max hold.'),
            'time_stop': None, 'max_hold': next_close(now, s.max_hold_days),
            'reviews': [next_close(now, s.review_days * i) for i in range(1, 5)],
            'breakeven_after': None, 'cooldown_days': s.cooldown_days,
            'notes': ['Review the company after each quarterly report: the fundamentals score is checked every run.'],
            'meta': {'fund': row.get('Fund_Score'), 'pace': pace},
        }

    # ------------------------------------------------------------------ sell warnings
    def warnings(self, row: dict, plan: dict | None, ctx: dict, now) -> list[dict]:
        x = row['_last']
        t, c = x['time'], x['close']
        sold_one = bool(plan and any(tg['hit'] for tg in plan['targets']))
        out = []

        def add(code, level, text, when=None, price=None):
            out.append({'code': code, 'level': level, 'text': text, 'time': when or t, 'price': price or c})

        if x['below_w50'] and x['week_time'] is not None:
            add('below_w50', 'SELL' if sold_one else 'TRIM',
                'Two weekly closes under the 50 week average' + (': sell the rest' if sold_one else ': the long trend '
                                                                 'is turning down'), x['week_time'], x['week_close'])
        P = self.P
        if x['to200'] >= P('warn_stretched_sell'):
            add('stretched', 'SELL', f"{x['to200']:.2f}x the 200 day average: a blow-off zone")
        elif x['to200'] >= P('warn_stretched_trim'):
            add('stretched', 'TRIM', f"{x['to200']:.2f}x the 200 day average: overheated, take some profit")
        if x['weekly_rsi'] >= P('warn_weekly_rsi'):
            add('weekly_rsi', 'TRIM', f"Weekly RSI {x['weekly_rsi']:.0f}: overbought")
        if x['cross']:
            add('death_cross', 'WATCH', '50 day average crossed under the 200 day average (death cross)')
        if x.get('toxic'):
            add('toxic', 'SELL', 'Toxic asset: a reverse split with severe financial distress or delisting risk')
        fund, fund0 = num(x.get('fund')), num(((plan or {}).get('meta') or {}).get('fund'))
        if fund is not None and fund < P('warn_fund_floor'):
            add('fundamentals', 'SELL', f"Fundamentals score fell to {fund:.0f}: the company no longer qualifies")
        elif fund is not None and fund0 is not None and fund0 - fund >= P('warn_fund_drop_watch'):
            drop = fund0 - fund
            add('fundamentals', 'TRIM' if drop >= P('warn_fund_drop_trim') else 'WATCH',
                f"Fundamentals score down {drop:.0f} points since the plan ({fund0:.0f} to {fund:.0f})")
        spy = ctx.get('spy')
        if spy and spy.get('sma200') and spy['close'] < spy['sma200'] and row['Product'] != MARKET:
            add('market_weak', 'WATCH', 'SPY closed under its 200 day average: a weak market')
        return out

    # ------------------------------------------------------------------ the company reports
    def after_run(self, runner, tickers) -> None:
        """Writes the FAM company report of every stock on the page and on the watch lists (fam/<TICKER>),
        and merges the top 10 and open plan stocks (never the watch list stocks) into the fundamentals summary."""
        if not self.write_reports:      # --no-reports
            return
        from .htmlkit import CSS_FILE as FAM_CSS, stylesheet_text as fam_css
        from .pipeline import write_company, write_summary
        res = runner.result
        paths = Paths(runner.root)
        paths.create()
        atomic_write_text(paths.css / FAM_CSS, fam_css())
        settings = self.fam_settings()
        stamp = runner.now.strftime('%Y%m%d_%H%M%S')
        rows = []
        for t in dict.fromkeys(tickers):
            got = self.funds.get(t) or {}
            if 'row' not in got:
                continue
            try:
                rows.append(write_company(dict(got['row']), got['checks'], got['signals'], paths, settings, stamp))
            except Exception as error:   # the plan pages do not depend on it
                log.warning("%s: company report not written (%s)", t, error)
        public = set(res.picks) | set((res.book or {}).get('active', {}))
        rows = [r for r in rows if r['Ticker'] in public]       # watch list tickers stay under their profile
        if rows:
            write_summary(paths, rows, stamp, res.generated, settings, replace=True)
        log.info("company reports: %d written", len(rows))

    # ------------------------------------------------------------------ page text
    def facts(self, row: dict) -> list[str]:
        fund = num(row.get('Fund_Score'))
        frm = num(row.get('From_High'))
        return [f"fundamentals {fund:.0f}/100" if fund is not None else 'no fundamentals',
                f"cap {big(row.get('Market_Cap'))}",
                f"{pct(-frm if frm is not None else None, 0)} under its 5y high",
                f"{num(row.get('To_SMA200')) or 0:.2f}x the 200 day",
                f"1y vs SPY {pct(row.get('RS_1y'), 0, signed=True)}"]

    def market_html(self, ctx: dict) -> str:
        parts = []
        spy = ctx.get('spy')
        if spy:
            where = 'above' if spy['close'] >= spy['sma200'] else 'under'
            parts.append(f'<span class="osa-session">SPY {where} its 200 day average</span>')
            if spy.get('ret1y') is not None:
                parts.append(f'<span class="osa-session">SPY 1y {pct(spy["ret1y"], 0, signed=True)}</span>')
        return f'<div class="osa-stats">{"".join(parts)}</div>' if parts else ''

    def intro_html(self) -> str:
        return ('<p class="osa-sub">The best 10 long holds among the largest US companies: buy and hold for months or '
                'years. Each stock has a <b>plan</b> that keeps its levels and dates until it closes: buy half of the '
                'full size in the <b>accumulation zone</b> by the buy-by time, <b>average down</b> a quarter at each '
                'lower level (only before Sell 1), <b>sell</b> a quarter at Sell 1, a third of the rest at Sell 2 and '
                'half of the rest at Sell 3, each with the date it is expected around, and let the last quarter ride '
                'until a <b>SELL warning</b>. The <b>stop</b> is a weekly close (the week\'s last trading day, 16:00 '
                'ET), so a single bad day does not shake you out; when a week closes under it, the thesis is broken. '
                'Review the company on each review date (about each quarterly report). Plans are followed hour by hour '
                'through the session, so every buy, sell and warning shows the time it happened. Expected dates follow '
                'each stock\'s long-term trend pace, in trading days.</p>')

    def notes_html(self) -> str:
        return (f'<p class="osa-note">{esc(self.score_help)} Rating: BUY (accumulate now), ACCUMULATE (a good company, '
                'but stretched: the zone waits near the 200 day average), WATCH (limited data, overheated, a downtrend '
                'or a low score), AVOID (weak fundamentals or a toxic asset). Open the fundamentals report of a stock '
                'for every check. Warnings: SELL sells what is left now, TRIM takes some profit, WATCH is a heads up. '
                f'After a stop or a sell signal a stock sits out for {self.s.cooldown_days} days. Not financial '
                'advice.</p>')

