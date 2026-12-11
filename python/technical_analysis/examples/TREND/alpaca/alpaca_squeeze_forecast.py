#!/usr/bin/python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

# Alpaca Markets version of squeeze_forecast.py: trend (ADX, SAR, MACD, SMA 50/200, EMA 9/20,
# VWAP, RSI), duration projection, buy / hold / sell / short sell targets, options confirmation,
# gamma squeeze, catalysts and short squeeze checks.
#
# Data from Alpaca:
#   - price bars:          Market Data API  /v2/stocks/{symbol}/bars
#   - option volume, IV:   Market Data API  /v1beta1/options/snapshots/{symbol}
#   - option open interest: Trading API     /v2/options/contracts
#   - news:                Market Data API  /v1beta1/news
# Alpaca has no short interest, earnings calendar or analyst ratings, so those come from
# yfinance when it is installed (turn that off with --no-yfinance).
#
# Keys are read from --key-id / --secret-key or the APCA_API_KEY_ID / APCA_API_SECRET_KEY
# environment variables (Alpaca's standard names). Keep them out of source files.
#   export APCA_API_KEY_ID=your_key_id
#   export APCA_API_SECRET_KEY=your_secret_key
#
# The free plan uses the IEX stock feed (one exchange, so volumes are lower than the
# whole market) and the "indicative" options feed (delayed). Paid plans can use
# --feed sip and --options-feed opra.
#
# pip3 install requests pandas numpy matplotlib yfinance
#
# NOTICE: Output is a rules based estimate from public market data. It is not financial advice.

import argparse
import os
from collections import namedtuple
import pandas as pd
import requests

from options_catalyst_forecast import add_arguments
from squeeze_forecast import add_squeeze_arguments, run

DATA_URL = "https://data.alpaca.markets"
TIMEFRAMES = {'1m': '1Min', '5m': '5Min', '15m': '15Min', '30m': '30Min', '60m': '1Hour', '1h': '1Hour',
              '1d': '1Day', '1wk': '1Week', '1mo': '1Month'}
OptionChain = namedtuple('OptionChain', 'calls puts')

class AlpacaClient:
    def __init__(self, key_id, secret_key, trading_url, feed, options_feed):
        self.session = requests.Session()
        self.session.headers.update({'APCA-API-KEY-ID': key_id, 'APCA-API-SECRET-KEY': secret_key})
        self.trading_url, self.feed, self.options_feed = trading_url.rstrip('/'), feed, options_feed

    def get_pages(self, url, params, items_key, keyed=False):
        """
        GET every page of an Alpaca endpoint (they page with next_page_token).
        keyed=True for endpoints that return a dict keyed by symbol instead of a list.
        """
        params, items = dict(params), ({} if keyed else [])
        while True:
            response = self.session.get(url, params=params, timeout=30)
            if response.status_code != 200:
                raise RuntimeError(f"Alpaca {response.status_code}: {response.text[:200]}")
            payload = response.json()
            page = payload.get(items_key) or ({} if keyed else [])
            if keyed:
                items.update(page)
            else:
                items.extend(page)
            token = payload.get('next_page_token')
            if not token:
                return items
            params['page_token'] = token

    def bars(self, symbol, period, interval, extended_hours):
        """OHLCV bars as a DataFrame: naive dates for daily bars, US Eastern times for intraday."""
        if interval not in TIMEFRAMES:
            raise ValueError(f"Alpaca does not support the {interval} interval")
        now = pd.Timestamp.now(tz='UTC')
        start = period_start(now, period) or now - pd.DateOffset(years=5)
        bars = self.get_pages(f"{DATA_URL}/v2/stocks/{symbol}/bars",
                              {'timeframe': TIMEFRAMES[interval], 'start': start.isoformat(),
                               'limit': 10000, 'adjustment': 'all', 'feed': self.feed, 'sort': 'asc'}, 'bars')
        if not bars:
            return pd.DataFrame(columns=['Open', 'High', 'Low', 'Close', 'Volume'])
        df = pd.DataFrame(bars)
        df.index = pd.to_datetime(df.pop('t'), utc=True).dt.tz_convert('America/New_York')
        df = df.rename(columns={'o': 'Open', 'h': 'High', 'l': 'Low', 'c': 'Close', 'v': 'Volume'})
        df = df[['Open', 'High', 'Low', 'Close', 'Volume']].astype(float)
        if TIMEFRAMES[interval].endswith(('Day', 'Week', 'Month')):
            df.index = df.index.tz_localize(None).normalize()
        elif not extended_hours:
            minutes = df.index.hour * 60 + df.index.minute
            df = df[(minutes >= 9 * 60 + 30) & (minutes < 16 * 60)]   # regular session only, for VWAP
        df.index.name = None
        return df

    def option_contracts(self, symbol, max_days):
        """Option contracts with open interest (Trading API)."""
        today = pd.Timestamp.now(tz='America/New_York').normalize()
        return self.get_pages(f"{self.trading_url}/v2/options/contracts",
                              {'underlying_symbols': symbol, 'status': 'active', 'limit': 10000,
                               'expiration_date_gte': today.strftime('%Y-%m-%d'),
                               'expiration_date_lte': (today + pd.Timedelta(days=max_days)).strftime('%Y-%m-%d')},
                              'option_contracts')

    def option_snapshots(self, symbol, max_days):
        """Latest trade, daily bar, implied volatility and greeks for each option contract."""
        today = pd.Timestamp.now(tz='America/New_York').normalize()
        return self.get_pages(f"{DATA_URL}/v1beta1/options/snapshots/{symbol}",
                              {'feed': self.options_feed, 'limit': 1000,
                               'expiration_date_lte': (today + pd.Timedelta(days=max_days)).strftime('%Y-%m-%d')},
                              'snapshots', keyed=True)

    def news(self, symbol, days):
        start = pd.Timestamp.now(tz='UTC') - pd.Timedelta(days=days)
        return self.get_pages(f"{DATA_URL}/v1beta1/news",
                              {'symbols': symbol, 'start': start.isoformat(), 'limit': 50, 'sort': 'desc'}, 'news')

def period_start(end, period):
    """Start timestamp for a period such as 5y, 6mo, 60d or 2wk (None if it cannot be read)."""
    import re
    match = re.fullmatch(r'(\d+)(d|wk|mo|y)', period or '')
    if not match:
        return None
    n, unit = int(match.group(1)), match.group(2)
    return end - {'d': pd.DateOffset(days=n), 'wk': pd.DateOffset(weeks=n),
                  'mo': pd.DateOffset(months=n), 'y': pd.DateOffset(years=n)}[unit]

class AlpacaTicker:
    """
    Presents Alpaca data with the yfinance Ticker attributes squeeze_forecast.run() reads:
    options, option_chain(), news, upgrades_downgrades, calendar and info.
    """
    def __init__(self, symbol, client, args, use_yfinance):
        self.symbol, self.client, self.args = symbol, client, args
        self._chain, self._yf = None, None
        if use_yfinance:
            try:
                import yfinance as yf
                self._yf = yf.Ticker(symbol)
            except ImportError:
                print("yfinance is not installed - short interest, earnings date and analyst ratings are skipped")

    def _load_chain(self):
        if self._chain is None:
            contracts = self.client.option_contracts(self.symbol, self.args.option_days)
            snapshots = self.client.option_snapshots(self.symbol, self.args.option_days)
            rows = []
            for c in contracts:
                snap = snapshots.get(c['symbol'], {})
                trade, bar, greeks = snap.get('latestTrade') or {}, snap.get('dailyBar') or {}, snap.get('greeks') or {}
                rows.append({'Kind': c['type'], 'Expiration': c['expiration_date'],
                             'contractSymbol': c['symbol'], 'strike': float(c['strike_price']),
                             'lastPrice': trade.get('p', c.get('close_price')),
                             'volume': bar.get('v', 0), 'openInterest': c.get('open_interest') or 0,
                             'impliedVolatility': snap.get('impliedVolatility') or 0,
                             'alpacaGamma': greeks.get('gamma')})
            self._chain = pd.DataFrame(rows)
            for col in ('lastPrice', 'volume', 'openInterest', 'impliedVolatility', 'alpacaGamma'):
                if col in self._chain:
                    self._chain[col] = pd.to_numeric(self._chain[col], errors='coerce')
        return self._chain

    @property
    def options(self):
        chain = self._load_chain()
        return tuple(sorted(chain['Expiration'].unique())) if not chain.empty else ()

    def option_chain(self, expiration):
        chain = self._load_chain()
        rows = chain[chain['Expiration'] == expiration].drop(columns=['Expiration'])
        calls = rows[rows['Kind'] == 'call'].drop(columns=['Kind']).reset_index(drop=True)
        puts = rows[rows['Kind'] == 'put'].drop(columns=['Kind']).reset_index(drop=True)
        return OptionChain(calls, puts)

    @property
    def news(self):
        # Flat layout that get_catalysts() already reads
        return [{'title': n.get('headline', ''), 'publisher': n.get('source') or n.get('author', ''),
                 'link': n.get('url', ''), 'pubDate': n.get('created_at')}
                for n in self.client.news(self.symbol, self.args.news_days)]

    @property
    def upgrades_downgrades(self):
        return self._yf.upgrades_downgrades if self._yf is not None else None

    @property
    def calendar(self):
        return self._yf.calendar if self._yf is not None else {}

    @property
    def info(self):
        return self._yf.info if self._yf is not None else {}

# --- Execution Example ---
if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Alpaca Markets trend forecast with options confirmation, "
                                                 "gamma squeeze, catalysts and short squeeze checks.")
    add_squeeze_arguments(add_arguments(parser))
    parser.add_argument("--key-id", default=os.getenv("APCA_API_KEY_ID"),
                        help="Alpaca API key id (default: APCA_API_KEY_ID env variable)")
    parser.add_argument("--secret-key", default=os.getenv("APCA_API_SECRET_KEY"),
                        help="Alpaca API secret key (default: APCA_API_SECRET_KEY env variable)")
    parser.add_argument("--trading-url", default=os.getenv("APCA_API_BASE_URL", "https://paper-api.alpaca.markets"),
                        help="Alpaca Trading API base URL, used for option open interest "
                             "(default: APCA_API_BASE_URL or the paper trading URL)")
    parser.add_argument("--feed", default="iex", choices=["iex", "sip"],
                        help="Stock data feed: iex (free) or sip (paid, whole market) (default: iex)")
    parser.add_argument("--options-feed", default="indicative", choices=["indicative", "opra"],
                        help="Options data feed: indicative (free, delayed) or opra (paid) (default: indicative)")
    parser.add_argument("--extended-hours", action="store_true",
                        help="Keep pre-market and after-hours bars for intraday intervals")
    parser.add_argument("--no-yfinance", action="store_true",
                        help="Do not use yfinance for short interest, earnings date and analyst ratings")
    args = parser.parse_args()

    if not args.key_id or not args.secret_key:
        parser.error("Alpaca keys missing: pass --key-id and --secret-key or set APCA_API_KEY_ID and APCA_API_SECRET_KEY")

    client = AlpacaClient(args.key_id, args.secret_key, args.trading_url, args.feed, args.options_feed)
    run(args,
        fetch_prices=lambda symbol, period, interval: client.bars(symbol, period, interval, args.extended_hours),
        make_ticker=lambda symbol: AlpacaTicker(symbol, client, args, not args.no_yfinance),
        source=f"Alpaca ({args.feed} stocks, {args.options_feed} options)" +
               ('' if args.no_yfinance else ' + yfinance short interest'),
        prefix='alpaca_')
