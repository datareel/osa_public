# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
osa_yahoo.yahoo_child: the C++ trader's Yahoo reads (cpp/osa_trader/yahoo_child.h), one call per child process. Yahoo
answers plain HTTP clients with 429 (it wants yfinance's browser TLS and cookie / crumb), so the Yahoo reads stay on the
yfinance toolkit; this module needs nothing but yfinance and pandas. The answer is one JSON line on stdout:

  python -m osa_yahoo.yahoo_child yahoo_info TICKER          the quote summary as list row fields (the toxicity check)
  python -m osa_yahoo.yahoo_child bars SYMBOL PERIOD INTERVAL
        the Yahoo backup of the trader's bars, extended hours: {"bars": [[UTC epoch seconds, o, h, l, c, v], ...]}
  python -m osa_yahoo.yahoo_child slot SYMBOL PERIOD START [END]
        the news slots' 5 minute volumes, START <= time < END: {"rows": [[ISO time, volume], ...]}
  python -m osa_yahoo.yahoo_child news_bars SYMBOL TIMEOUT | news_options SYMBOL TODAY [NEAR_DAYS MAX_EXPIRIES] | news_runner_bars SYMBOL ... |
        news_info SYMBOL | news_daily START END TIMEOUT SYMBOL ...
        the news hot list's reads (cpp/osa_news_hot): the instant check's minute bars and option chain, the runner
        detector's 2 day bars, the facts cache's .info fields, the calibration's daily bars (NaN kept as NaN)
  python -m osa_yahoo.yahoo_child engine_info SYMBOL     the core engine feeder's profile fields (cpp/osa_market_feed)
  python -m osa_yahoo.yahoo_child hold_history INTERVAL START DELAY SYMBOL ...
        the TAM / FAM runs' daily / hourly bars (YahooProvider.history_many; cpp/osa_hold)
  python -m osa_yahoo.yahoo_child screen NAME COUNT
        the quotes of one Yahoo predefined screen (the SIP run's --source yahoo, cpp/osa_fetch screens): {"quotes": [...]}
  python -m osa_yahoo.yahoo_child day SYMBOL DAY INTERVAL
        YahooProvider.history_day: one calendar day's bars with the extended hours (the patterns collect's backup,
        cpp/osa_patterns): {"bars": [[UTC epoch seconds, o, h, l, c, v], ...]}

A failure answers {"error": "<Type>: <message>"} (exit 1). The same functions as osa_public's osa_sip/yahoo_child.py,
tox_flags.yahoo_fundamentals and get_market_data's YahooProvider.history (retries 3, back-off 2 s doubling).
"""

from __future__ import annotations

import datetime
import json
import logging
import math
import sys
import time

RETRIES, RETRY_WAIT, TIMEOUT = 3, 2.0, 30          # the SIP settings' retries / retry_wait, YahooProvider's timeout


class DataError(Exception):
    """Price history could not be downloaded or is unusable."""


def with_retries(action, what: str, retries: int, wait: float):
    """Runs action(), retrying with exponential back-off. Re-raises the last error."""
    attempt = 0
    while True:
        try:
            return action()
        except Exception:                   # noqa: BLE001 - network libraries raise many different types
            attempt += 1
            if attempt > retries:
                raise
            time.sleep(wait * 2 ** (attempt - 1))


def clean_history(raw):
    """Flattens multi-level columns and drops bars without prices."""
    import pandas as pd
    if raw is None or raw.empty:
        return pd.DataFrame()
    if isinstance(raw.columns, pd.MultiIndex):
        raw = raw.copy()
        raw.columns = raw.columns.get_level_values(0)
    missing = {'Open', 'High', 'Low', 'Close', 'Volume'} - set(raw.columns)
    if missing:
        raise DataError(f"price history is missing columns {sorted(missing)}")
    df = raw[['Open', 'High', 'Low', 'Close', 'Volume']].dropna(subset=['High', 'Low', 'Close']).copy()
    df['Volume'] = df['Volume'].fillna(0)
    return df[~df.index.duplicated(keep='last')].sort_index()


class YahooProvider:
    """YahooProvider.history: price bars through yfinance.download, cleaned, retried."""

    def __init__(self, retries: int = RETRIES, wait: float = RETRY_WAIT, timeout: int = TIMEOUT):
        import yfinance
        self._yf, self.retries, self.wait, self.timeout = yfinance, retries, wait, timeout

    def history(self, symbol: str, period: str, interval: str, prepost: bool = False):
        def download():
            raw = self._yf.download(symbol, period=period, interval=interval, auto_adjust=True, prepost=prepost,
                                    progress=False, threads=False, timeout=self.timeout)
            df = clean_history(raw)
            if df.empty:
                raise DataError(f"no price history returned for {symbol}")
            return df
        return with_retries(download, f"{symbol} price history", self.retries, self.wait)


def yahoo_fundamentals(ticker: str, today=None) -> dict:
    """Yahoo's quote summary (yfinance .info): EPS (TTM), the last split, the 52 week high, market cap, float,
    country, volume and the 3 month average volume, as list row fields."""
    import yfinance as yf
    logging.getLogger('yfinance').setLevel(logging.CRITICAL)
    info = yf.Ticker(ticker).info or {}
    out = {}
    for k, key in (('marketCap', 'Market_Cap'), ('floatShares', 'Float_Shares'), ('sharesOutstanding', 'Shares_Outstanding'),
                   ('fiftyTwoWeekHigh', 'High_52W'), ('trailingEps', 'EPS_TTM'), ('country', 'Country'),
                   ('regularMarketVolume', 'Volume'), ('averageDailyVolume3Month', 'Avg_Volume_3M'),
                   ('priceToBook', 'Price_To_Book'), ('lastSplitFactor', 'Last_Split_Factor'),
                   ('regularMarketPrice', 'Price_Now')):
        if info.get(k) not in (None, ''):
            out[key] = info[k]
    if info.get('lastSplitDate'):
        try:
            out['Last_Split_Date'] = datetime.datetime.fromtimestamp(int(info['lastSplitDate']),
                                                                     datetime.timezone.utc).date().isoformat()
        except (TypeError, ValueError, OSError):
            pass
    return {'ok': bool(out), 'fund': out, **({} if out else {'note': 'no Yahoo quote summary'})}


def _clean(v):
    """numpy scalars as plain numbers; NaN / inf as null (json.dumps would write NaN, which C++ reads as an error)."""
    if hasattr(v, 'item') and not isinstance(v, (str, bytes)):
        try:
            v = v.item()
        except Exception:                   # noqa: BLE001
            pass
    if isinstance(v, float) and not math.isfinite(v):
        return None
    if isinstance(v, dict):
        return {str(k): _clean(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_clean(x) for x in v]
    return v


def bars(symbol: str, period: str, interval: str, provider=None) -> dict:
    p = provider or YahooProvider()
    df = p.history(symbol, period, interval, prepost=True)
    out = []
    if df is not None and not getattr(df, 'empty', True):
        for ts, r in zip(df.index, df.itertuples()):
            out.append([ts.timestamp(), float(r.Open), float(r.High), float(r.Low), float(r.Close), float(r.Volume)])
    return {'bars': out}


def slot(symbol: str, period: str, start: str, end: str | None = None, yf=None) -> dict:
    if yf is None:
        import yfinance as yf
    lo = datetime.datetime.fromisoformat(start).astimezone(datetime.timezone.utc)
    hi = datetime.datetime.fromisoformat(end).astimezone(datetime.timezone.utc) if end else None
    df = yf.Ticker(symbol).history(period=period, interval='5m', prepost=True, timeout=10)
    if df is None or df.empty:
        return {'rows': None}
    rows = [(ts.to_pydatetime(), float(v or 0)) for ts, v in zip(df.index, df['Volume'])]
    return {'rows': [[t.isoformat(), v] for t, v in rows if t >= lo and (hi is None or t < hi)]}


# ---- the news hot list's Yahoo reads (cpp/osa_news_hot: osa_news bars.py, options.py, runners.py, facts.py,
# calibrate.py of osa_public). Their answers keep NaN as NaN (json.dumps' NaN; the C++ side reads Python's JSON), so a
# bar's missing volume counts as it does in Python.

def _iso(ts) -> str:
    """items.iso: an aware time as UTC 'YYYY-MM-DDTHH:MM:SSZ'."""
    return ts.astimezone(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def news_bars(symbol: str, timeout: float = 8) -> dict:
    """bars.yahoo_bars: today's 1 minute bars with the extended hours, in Alpaca's shape."""
    import yfinance as yf
    logging.getLogger('yfinance').setLevel(logging.CRITICAL)
    df = yf.Ticker(symbol).history(period='1d', interval='1m', prepost=True, timeout=timeout)
    if df is None or df.empty:
        return {'bars': []}
    out = []
    for ts, row in df.iterrows():
        out.append({'t': _iso(ts.to_pydatetime()), 'o': float(row['Open']), 'h': float(row['High']),
                    'l': float(row['Low']), 'c': float(row['Close']), 'v': float(row['Volume'] or 0)})
    return {'bars': out}


def news_options(symbol: str, today: str, near_days: int = 30, max_expiries: int = 3) -> dict:
    """options.yahoo_contracts: the contracts of the nearest expiries (within near_days), with the open interest."""
    import yfinance as yf
    logging.getLogger('yfinance').setLevel(logging.CRITICAL)
    day = datetime.date.fromisoformat(today)
    tk = yf.Ticker(symbol)
    out = []
    for exp in (tk.options or [])[:max_expiries]:
        d = datetime.date.fromisoformat(exp)
        if (d - day).days > near_days:
            break
        ch = tk.option_chain(exp)
        for typ, df in (('C', ch.calls), ('P', ch.puts)):
            for _, r in df.iterrows():
                out.append({'type': typ, 'expiry': d.isoformat(), 'strike': float(r['strike']),
                            'volume': float(r.get('volume') or 0) if r.get('volume') == r.get('volume') else 0.0,
                            'oi': float(r.get('openInterest') or 0) if r.get('openInterest') == r.get('openInterest')
                            else 0.0})
    return {'contracts': out}


def news_runner_bars(symbols: list) -> dict:
    """runners.yahoo_bars: 2 days of 1 minute bars with the extended hours of several symbols in one request:
    {symbol: [[UTC epoch seconds, open, high, low, close, volume], ...]} (rows without a close dropped)."""
    import yfinance as yf
    logging.getLogger('yfinance').setLevel(logging.CRITICAL)
    if not symbols:
        return {'bars': {}}
    df = yf.download(symbols, period='2d', interval='1m', prepost=True, group_by='ticker', progress=False,
                     threads=False, auto_adjust=False)
    out = {}
    for s in symbols:
        try:
            sub = df[s] if len(symbols) > 1 else df
            sub = sub.dropna(subset=['Close'])
        except (KeyError, TypeError):
            continue
        if sub is not None and not sub.empty:
            idx = sub.index
            idx = idx.tz_convert('America/New_York') if idx.tz is not None else idx.tz_localize('America/New_York')
            out[s] = [[t.timestamp(), float(o), float(h), float(lo), float(c), float(v)]
                      for t, o, h, lo, c, v in zip(idx, sub['Open'], sub['High'], sub['Low'], sub['Close'], sub['Volume'])]
    return {'bars': out}


INFO_KEYS = ('totalCash', 'operatingCashflow', 'floatShares', 'shortPercentOfFloat', 'marketCap', 'averageVolume',
             'sharesOutstanding', 'sector', 'industry', 'fullTimeEmployees')


def news_info(symbol: str) -> dict:
    """facts.yahoo_info's reads: the .info fields the facts cache keeps (the C++ side renames them)."""
    import yfinance as yf
    logging.getLogger('yfinance').setLevel(logging.CRITICAL)
    info = yf.Ticker(symbol).info or {}
    return {'info': {k: info[k] for k in INFO_KEYS if info.get(k) is not None}}


def news_daily(symbols: list, start: str, end: str, timeout: float = 20) -> dict:
    """calibrate.yahoo_daily for one request (at most 100 symbols): {symbol: [[YYYY-MM-DD, o, h, l, c], ...]}."""
    import yfinance as yf
    logging.getLogger('yfinance').setLevel(logging.CRITICAL)
    df = yf.download(symbols, start=start, end=end, interval='1d', group_by='ticker', auto_adjust=False,
                     progress=False, threads=True, timeout=timeout)
    out = {}
    for s in symbols:
        try:
            sub = df[s] if len(symbols) > 1 else df
            rows = []
            for ts, r in sub.dropna(subset=['Close']).iterrows():
                rows.append([ts.strftime('%Y-%m-%d'), float(r['Open']), float(r['High']), float(r['Low']),
                             float(r['Close'])])
            if rows:
                out[s] = rows
        except Exception:                   # noqa: BLE001
            continue
    return {'bars': out}


# the core engine feeder's profile fields (osa_sip.engine.INFO_FIELDS) for a ticker the Finviz table lacks
ENGINE_INFO_FIELDS = ('floatShares', 'sharesShort', 'shortPercentOfFloat', 'shortRatio', 'marketCap', 'longName',
                      'shortName', 'sector', 'industry')


def engine_info(symbol: str) -> dict:
    """The feeder's ticker.info read (Yahoo): {'info': {field: value}} of the engine's fields that are set."""
    import yfinance as yf
    logging.getLogger('yfinance').setLevel(logging.CRITICAL)
    info = yf.Ticker(symbol).info or {}
    return {'info': {k: info[k] for k in ENGINE_INFO_FIELDS if info.get(k) is not None}}


def hold_history(interval: str, start: str, symbols: list, request_delay: float = 2.0) -> dict:
    """The TAM / FAM runs' bars (get_market_data YahooProvider.history_many: 40 symbols a download, request_delay
    seconds apart, 3 retries, clean_history): {'bars': {symbol: [[time, o, h, l, c, v], ...]}, 'failed': [chunk
    errors]}; time is 'YYYY-MM-DD' for daily bars, else UTC epoch seconds. A symbol with no bars is left out."""
    import pandas as pd
    import yfinance as yf
    logging.getLogger('yfinance').setLevel(logging.CRITICAL)
    out, failed, last = {}, [], None
    symbols = list(dict.fromkeys(symbols))
    for i in range(0, len(symbols), 40):
        part = symbols[i:i + 40]

        def download(part=part):
            nonlocal last
            if last is not None and request_delay > 0:
                time.sleep(max(0.0, last + request_delay - time.monotonic()))
            last = time.monotonic()
            return yf.download(part, interval=interval, auto_adjust=True, group_by='ticker', progress=False,
                               threads=True, timeout=TIMEOUT, start=start)
        try:
            raw = with_retries(download, f"{len(part)} symbols price history", RETRIES, RETRY_WAIT)
        except Exception as error:          # noqa: BLE001 - one bad chunk never stops the others
            failed.append(f"{' '.join(part)}: {type(error).__name__}: {str(error)[:120]}")
            continue
        for symbol in part:
            try:
                frame = raw[symbol] if isinstance(raw.columns, pd.MultiIndex) else raw
            except KeyError:
                continue
            if frame is None or frame.empty or not {'Open', 'High', 'Low', 'Close', 'Volume'} <= set(frame.columns):
                continue
            df = frame[['Open', 'High', 'Low', 'Close', 'Volume']].dropna(subset=['High', 'Low', 'Close']).copy()
            df['Volume'] = df['Volume'].fillna(0)
            df = df[~df.index.duplicated(keep='last')].sort_index()
            rows = []
            for t, r in zip(df.index, df.itertuples(index=False)):
                ts = pd.Timestamp(t)
                key = ts.strftime('%Y-%m-%d') if interval == '1d' else int(ts.timestamp())
                rows.append([key, float(r[0]), float(r[1]), float(r[2]), float(r[3]), float(r[4])])
            if rows:
                out[symbol] = rows
    return {'bars': out, 'failed': failed}


def day(symbol: str, day_text: str, interval: str) -> dict:
    import yfinance as yf
    logging.getLogger('yfinance').setLevel(logging.CRITICAL)
    start = datetime.date.fromisoformat(day_text)
    end = start + datetime.timedelta(days=1)

    def download():
        raw = yf.download(symbol, start=str(start), end=str(end), interval=interval, auto_adjust=True,
                          prepost=True, progress=False, threads=False, timeout=TIMEOUT)
        return clean_history(raw)
    df = with_retries(download, f"{symbol} {start} intraday", RETRIES, RETRY_WAIT)
    out = []
    if df is not None and not df.empty:
        for ts, r in zip(df.index, df.itertuples()):
            out.append([ts.timestamp(), float(r.Open), float(r.High), float(r.Low), float(r.Close), float(r.Volume)])
    return {'bars': out}


def screen(name: str, count: int) -> dict:
    """The quotes of one Yahoo predefined screen (most_actives, day_gainers, ...): the SIP run's --source yahoo
    candidates (cpp/osa_fetch screens; osa_public universe.yahoo_screen). One request, no retry: a failed screen is
    left out by the caller."""
    import yfinance
    logging.getLogger('yfinance').setLevel(logging.CRITICAL)
    result = yfinance.screen(name, count=count)
    return {'quotes': (result or {}).get('quotes', [])}


NEWS_MODES = {'news_bars', 'news_options', 'news_runner_bars', 'news_info', 'news_daily', 'engine_info', 'hold_history'}


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    logging.disable(logging.CRITICAL)
    try:
        mode = argv[0] if argv else ''
        if mode == 'yahoo_info' and len(argv) == 2:
            out = yahoo_fundamentals(argv[1])
        elif mode == 'bars' and len(argv) == 4:
            out = bars(argv[1], argv[2], argv[3])
        elif mode == 'slot' and len(argv) in (4, 5):
            out = slot(argv[1], argv[2], argv[3], argv[4] if len(argv) == 5 else None)
        elif mode == 'news_bars' and len(argv) == 3:
            out = news_bars(argv[1], float(argv[2]))
        elif mode == 'news_options' and len(argv) in (3, 5):
            out = news_options(argv[1], argv[2], *(int(x) for x in argv[3:5]))
        elif mode == 'news_runner_bars':
            out = news_runner_bars(argv[1:])
        elif mode == 'news_info' and len(argv) == 2:
            out = news_info(argv[1])
        elif mode == 'hold_history' and len(argv) >= 5:
            out = hold_history(argv[1], argv[2], argv[4:], float(argv[3]))
        elif mode == 'day' and len(argv) == 4:
            out = day(argv[1], argv[2], argv[3])
        elif mode == 'engine_info' and len(argv) == 2:
            out = engine_info(argv[1])
        elif mode == 'screen' and len(argv) == 3:
            out = screen(argv[1], int(argv[2]))
        elif mode == 'news_daily' and len(argv) >= 5:
            out = news_daily(argv[4:], argv[1], argv[2], float(argv[3]))
        else:
            raise ValueError('usage: yahoo_child yahoo_info TICKER | bars SYMBOL PERIOD INTERVAL | slot SYMBOL PERIOD START [END]')
        sys.stdout.write(json.dumps(out if mode in NEWS_MODES else _clean(out)) + '\n')
        return 0
    except Exception as error:              # noqa: BLE001
        sys.stdout.write(json.dumps({'error': f"{type(error).__name__}: {str(error)[:200]}"}) + '\n')
        return 1


if __name__ == '__main__':
    sys.exit(main())
