# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Finviz-polled intraday OHLC for the day trade top 10 - a Yahoo-free (or hot-backup) bars source.

A separate poller (automate/osa_sip_quote_poller.sh, every 5 minutes in market hours) downloads a
NARROWED Finviz Elite snapshot that still contains the current top 10 and appends one tick per
ticker to a daily store (screeners/sip/quotes/<date>.csv: Time, Ticker, Price, Volume). Finviz
cannot export individual tickers, so the snapshot is narrowed with a price-band filter built from
the top 10's own prices, with a broad-filter fallback that guarantees coverage.

Finviz gives a last price, not a bar, so a single 5 minute poll is one price point; real OHLC
appears when polls are aggregated (Open=first, High=max, Low=min, Close=last; per-bar Volume =
cumulative-volume delta). A bar built over a gap in the polls is forward-filled and flagged as
extrapolated, so the tables and charts can say so.

bars_source (Settings):
  yahoo   yfinance only (today's behaviour)
  auto    yfinance primary, these Finviz ticks as a hot backup per ticker when yfinance fails/empty
  finviz  these Finviz ticks only (no Yahoo); learned timing windows are skipped and gaps extrapolated
"""

from __future__ import annotations

import datetime
import logging
import os
import sys

import numpy as np
import pandas as pd

log = logging.getLogger('osa_sip.quotes')
MARKET_TZ = 'America/New_York'
TICK_COLUMNS = ['Time', 'Ticker', 'Price', 'Volume']


def _python_dir() -> str:
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _market_now(now) -> pd.Timestamp:
    ts = pd.Timestamp(now)
    return ts.tz_localize(MARKET_TZ) if ts.tzinfo is None else ts.tz_convert(MARKET_TZ)


def store_file(paths, day) -> object:
    return paths.quotes / f"{day:%Y-%m-%d}.csv"


def read_top10(paths, day=None) -> list[dict]:
    """The current day trade top 10 tickers and reference prices (from sip_daytrade_top10.csv), plus the
    picks of today's session lists (sip_daytrade_top10_pre / _regular / _post.csv, the lists the trader
    trades in extended hours), each ticker once, or []."""
    day = day or datetime.date.today()
    out, seen = [], set()
    for name in ('sip_daytrade_top10.csv', 'sip_daytrade_top10_pre.csv', 'sip_daytrade_top10_regular.csv',
                 'sip_daytrade_top10_post.csv'):
        f = paths.reports / name
        if not f.exists():
            continue
        try:
            df = pd.read_csv(f)
        except Exception:
            continue
        if 'Ticker' not in df.columns:
            continue
        if name != 'sip_daytrade_top10.csv' and ('Session_Day' not in df.columns or
                                                 not (df['Session_Day'].astype(str).str[:10] == str(day)).any()):
            continue                            # a session list from an earlier day
        price_col = next((c for c in ('Reference_Price', 'Intraday_Last', 'Close') if c in df.columns), None)
        for _, r in df.iterrows():
            ticker = str(r['Ticker']).strip().upper()
            price = None
            if price_col and pd.notna(r.get(price_col)):
                try:
                    price = float(r[price_col])
                except (TypeError, ValueError):
                    price = None
            if ticker and ticker not in seen:
                seen.add(ticker)
                out.append({'Ticker': ticker, 'Price': price})
    return out


def price_band(top10: list[dict], pad: float) -> tuple | None:
    prices = [t['Price'] for t in top10 if t.get('Price')]
    if not prices:
        return None
    return (max(0.01, min(prices) * (1 - pad)), max(prices) * (1 + pad))


def _band_filter(band) -> list:
    return [f"sh_price_{band[0]:.2f}to{band[1]:.2f}"] if band else []


def _append(path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    header = not path.exists()
    pd.DataFrame(rows, columns=TICK_COLUMNS).to_csv(path, mode='a', header=header, index=False)


def _prune_quotes(paths, keep: int) -> None:
    files = sorted(paths.quotes.glob('*.csv'))
    for f in (files[:-keep] if keep > 0 else []):
        try:
            f.unlink()
        except OSError:
            pass


def poll(paths, settings, now=None, auth=None) -> int:
    """
    Download a narrowed Finviz snapshot that contains the current top 10 and append one tick per
    ticker to today's store. Returns the number of ticks written (0 when nothing to do).
    """
    now = now or datetime.datetime.now()
    top10 = read_top10(paths, now.date())
    if not top10:
        log.info("quote poll: no day trade top 10 on file yet, nothing to poll")
        return 0
    tickers = {t['Ticker'] for t in top10}
    auth = auth or settings.finviz_auth or os.environ.get('FINVIZ_AUTH_TOKEN', '')
    if not auth:
        log.warning("quote poll: no Finviz Elite token (FINVIZ_AUTH_TOKEN); cannot poll")
        return 0
    if _python_dir() not in sys.path:
        sys.path.insert(0, _python_dir())
    from get_market_data.finvizelite import client as fvz

    band = price_band(top10, settings.quote_band_pad)
    df = None
    if band:
        try:
            df = fvz.export_table('overview', auth, avg_volume=settings.finviz_avg_volume,
                                  extra_filters=_band_filter(band), sleep=settings.finviz_sleep)
        except Exception as error:
            log.warning("quote poll: narrowed download failed (%s); falling back to the broad filter", error)
    have = set(df['Ticker'].astype(str).str.upper()) if df is not None and not df.empty else set()
    if tickers - have:   # the price-band filter dropped some of the ten: a broad download guarantees coverage
        try:
            df = fvz.export_table('overview', auth, avg_volume=settings.finviz_avg_volume, sleep=settings.finviz_sleep)
        except Exception as error:
            log.warning("quote poll: broad download failed: %s", error)
    if df is None or df.empty:
        return 0
    df = df.copy()
    df['Ticker'] = df['Ticker'].astype(str).str.upper()
    hit = df[df['Ticker'].isin(tickers)]
    stamp = _market_now(now)
    rows = []
    for _, r in hit.iterrows():
        price = fvz.parse_number(r.get('Price'))
        vol = fvz.parse_number(r.get('Volume'))
        if price == price and price > 0:                 # a real last price
            rows.append({'Time': stamp.isoformat(), 'Ticker': r['Ticker'], 'Price': round(float(price), 4),
                         'Volume': 0.0 if vol != vol else float(vol)})
    if not rows:
        log.warning("quote poll: none of the top 10 were in the snapshot")
        return 0
    _append(store_file(paths, stamp.date()), rows)
    _prune_quotes(paths, getattr(settings, 'quote_keep_days', 15))
    missing = tickers - {row['Ticker'] for row in rows}
    log.info("quote poll: wrote %d of %d top-10 ticks at %s%s", len(rows), len(tickers),
             stamp.strftime('%H:%M'), f" (missing {', '.join(sorted(missing))})" if missing else '')
    return len(rows)


def _read_ticks(paths, day, ticker: str) -> pd.DataFrame:
    f = store_file(paths, day)
    if not f.exists():
        return pd.DataFrame(columns=['Price', 'Volume'])
    try:
        df = pd.read_csv(f)
    except Exception:
        return pd.DataFrame(columns=['Price', 'Volume'])
    df = df[df['Ticker'].astype(str).str.upper() == ticker.upper()]
    if df.empty:
        return pd.DataFrame(columns=['Price', 'Volume'])
    idx = pd.DatetimeIndex(pd.to_datetime(df['Time'], utc=True)).tz_convert(MARKET_TZ)
    return pd.DataFrame({'Price': pd.to_numeric(df['Price'], errors='coerce').to_numpy(),
                         'Volume': pd.to_numeric(df['Volume'], errors='coerce').to_numpy()},
                        index=idx).sort_index()


def finviz_bars(paths, ticker: str, now, settings, days: int = 1, interval_min: int = 5) -> tuple:
    """OHLC bars for `ticker` from the quote ticks of the last `days`. Returns (bars, extrapolated)."""
    now_m = _market_now(now)
    frames = [t for d in range(days) for t in [_read_ticks(paths, (now_m - pd.Timedelta(days=d)).date(), ticker)]
              if not t.empty]
    if not frames:
        return pd.DataFrame(), False
    ticks = pd.concat(frames).sort_index()
    ticks = ticks[~ticks.index.duplicated(keep='last')]
    rule = f"{interval_min}min"
    price = ticks['Price']
    bars = pd.DataFrame({
        'Open': price.resample(rule, label='left', closed='left').first(),
        'High': price.resample(rule, label='left', closed='left').max(),
        'Low': price.resample(rule, label='left', closed='left').min(),
        'Close': price.resample(rule, label='left', closed='left').last(),
    }).dropna(subset=['Close'])
    if bars.empty:
        return pd.DataFrame(), False
    cum = ticks['Volume'].resample(rule, label='left', closed='left').last().reindex(bars.index)
    bars['Volume'] = cum.diff().clip(lower=0).fillna(0.0)
    extrapolated = False
    if len(bars) >= 2:                                    # forward-fill gaps between the first and last bar
        full = pd.date_range(bars.index[0], bars.index[-1], freq=rule)
        if len(full) > len(bars):
            bars = bars.reindex(full)
            bars[['Open', 'High', 'Low', 'Close']] = bars[['Open', 'High', 'Low', 'Close']].ffill()
            bars['Volume'] = bars['Volume'].fillna(0.0)
            extrapolated = True
    return bars, extrapolated


def _interval_min(interval) -> int:
    digits = ''.join(ch for ch in str(interval) if ch.isdigit())
    return int(digits) if digits else 5


def resolve_bars(symbol: str, provider, paths, settings, now) -> tuple:
    """
    (bars, source, extrapolated) for `symbol`, honouring settings.bars_source:
      yahoo  -> the provider (Alpaca SIP, Yahoo backup); auto -> the provider, then the Finviz store on
      failure/empty; finviz -> the store. The source is the frame's (alpaca_sip or yahoo).
    """
    mode = getattr(settings, 'bars_source', 'auto')
    period, interval = settings.intraday_period, settings.intraday_interval
    if mode in ('yahoo', 'auto'):
        try:
            bars = provider.history(symbol, period, interval, prepost=True)
            if bars is not None and not getattr(bars, 'empty', True):
                return bars, getattr(bars, 'attrs', {}).get('source') or 'yahoo', False     # alpaca_sip | yahoo
        except Exception as error:
            if mode == 'yahoo':
                raise
            log.warning("%s: yfinance bars failed (%s); using the Finviz hot backup", symbol, error)
        if mode == 'yahoo':
            return pd.DataFrame(), 'yahoo', False
    if paths is None:
        return pd.DataFrame(), 'finviz', False
    bars, extrapolated = finviz_bars(paths, symbol, now, settings, days=1, interval_min=_interval_min(interval))
    return bars, 'finviz (extrapolated)' if extrapolated else 'finviz', extrapolated
