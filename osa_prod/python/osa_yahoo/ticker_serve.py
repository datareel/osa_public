# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
osa_yahoo.ticker_serve: the per-ticker Yahoo reads of the OSA TAM detailed reports (cpp/bin/osa_tam_report analyze)
and of the OSA FAM company fundamentals (cpp/bin/osa_fam_hold), raw, as one child process for the run. Yahoo refuses plain HTTP clients, so the reads stay on yfinance; everything made from them (the
option contracts, the gamma, the catalysts, the slope) is C++ (cpp/osa_tam_report/tam_data.h).

One throttle for the whole run (request_delay seconds between the starts of two requests) and the retries with a
doubling back-off, as the TAM analyzer's YahooProvider / RetryingTicker.

  python -m osa_yahoo.ticker_serve
        line 1 on stdin: {"retries": 3, "wait": 2.0, "request_delay": 2.0} -> {"ready": true}
        then one JSON request per line, one JSON answer per line:
          {"op": "history", "symbol": S, "period": P, "interval": I}
                -> {"bars": {"tz", "index": ['YYYY-MM-DD HH:MM:SS'], "o", "h", "l", "c", "v", "v_dtype"}}
          {"op": "options", "symbol": S}                 -> {"expirations": [...]}
          {"op": "chain", "symbol": S, "expiration": E}  -> {"calls": frame, "puts": frame}
          {"op": "news" | "upgrades" | "calendar" | "info", "symbol": S}
                -> {"news": [...]} | {"upgrades": frame (reset_index)} | {"calendar": {...}} | {"info": {k: {"v", "t"}}}
          {"op": "profile", "symbol": S}                 -> {"info": {...the whole .info...}} (FAM)
          {"op": "splits", "symbol": S}                  -> {"splits": [["YYYY-MM-DD", ratio], ...]} (FAM)
          {"op": "balance" | "income", "symbol": S}
                -> {"statement": {"index": [labels], "rows": [[values, newest column first]]}} (FAM: Altman Z'')
          {"quit": true} ends it
        A failure answers {"error": "<message>", "type": "<exception class>"}. Every answer carries
        {"throttle": {"requests", "slept"}}. A frame is {"columns", "dtypes", "rows"}; NaN is null.

NOTICE: Rules based estimate from public market data. It is not financial advice.
"""

from __future__ import annotations

import datetime
import json
import logging
import math
import sys
import threading
import time

INFO_KEYS = ('sharesShort', 'sharesShortPriorMonth', 'floatShares', 'averageVolume', 'shortPercentOfFloat', 'shortRatio',
             'dateShortInterest')
log = logging.getLogger('osa_yahoo.ticker_serve')


class DataError(Exception):
    """Price history could not be downloaded or is unusable."""


class Throttle:
    """At least delay seconds between the starts of two requests (one for the run)."""

    def __init__(self, delay: float):
        self.delay, self._last, self.requests, self.slept = max(0.0, float(delay)), None, 0, 0.0
        self._lock = threading.Lock()

    def wait(self) -> None:
        with self._lock:
            now = time.monotonic()
            start = max(now, self._last + self.delay) if self._last is not None and self.delay > 0 else now
            self._last = start
            self.requests += 1
            remaining = start - now
            if remaining > 0:
                self.slept += remaining
        if remaining > 0:
            time.sleep(remaining)


def with_retries(action, what: str, retries: int, wait: float):
    attempt = 0
    while True:
        try:
            return action()
        except Exception as error:                  # noqa: BLE001 - network libraries raise many types
            attempt += 1
            if attempt > retries:
                raise
            delay = wait * 2 ** (attempt - 1)
            log.warning("%s failed (%s: %s), retry %d of %d in %.0fs", what, type(error).__name__, error, attempt,
                        retries, delay)
            time.sleep(delay)


def clean_history(raw):
    """Flattens multi-level columns and drops bars without prices (YahooProvider's clean_history)."""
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


def clean(v):
    """JSON safe: NaN / inf -> None, numpy scalars -> Python, Timestamps and dates -> str()."""
    import numpy as np
    import pandas as pd
    if isinstance(v, dict):
        return {str(k): clean(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [clean(x) for x in v]
    if v is None or v is pd.NaT:
        return None
    if isinstance(v, (bool, np.bool_)):
        return bool(v)
    if isinstance(v, (int, np.integer)):
        return int(v)
    if isinstance(v, (float, np.floating)):
        v = float(v)
        return None if math.isnan(v) or math.isinf(v) else v
    if isinstance(v, (pd.Timestamp, datetime.date, datetime.datetime)):
        return str(v)
    if isinstance(v, str):
        return v
    try:
        if pd.isna(v):
            return None
    except (TypeError, ValueError):
        pass
    return str(v)


def frame(df) -> dict:
    return {'columns': [str(c) for c in df.columns], 'dtypes': [str(t) for t in df.dtypes],
            'rows': [[clean(v) for v in row] for row in df.itertuples(index=False, name=None)]}


class Reader:
    def __init__(self, retries: int, wait: float, request_delay: float):
        import yfinance
        logging.getLogger('yfinance').setLevel(logging.CRITICAL)
        self.yf, self.retries, self.wait = yfinance, retries, wait
        self.throttle = Throttle(request_delay)
        self.tickers: dict = {}

    def _ticker(self, symbol):
        if symbol not in self.tickers:
            self.tickers = {symbol: self.yf.Ticker(symbol)}     # one ticker at a time: yfinance caches its answers
        return self.tickers[symbol]

    def _get(self, symbol, name):
        t = self._ticker(symbol)

        def fetch():
            self.throttle.wait()
            return getattr(t, name)
        return with_retries(fetch, f"{symbol} {name}", self.retries, self.wait)

    def answer(self, req: dict) -> dict:
        op, symbol = req.get('op'), req.get('symbol', '')
        if op == 'history':
            def download():
                self.throttle.wait()
                raw = self.yf.download(symbol, period=req['period'], interval=req['interval'], auto_adjust=True,
                                       prepost=False, progress=False, threads=False, timeout=30)
                df = clean_history(raw)
                if df.empty:
                    raise DataError(f"no price history returned for {symbol}")
                return df
            df = with_retries(download, f"{symbol} price history", self.retries, self.wait)
            idx = df.index
            return {'bars': {'tz': str(idx.tz) if idx.tz is not None else None,
                             'index': [t.strftime('%Y-%m-%d %H:%M:%S') for t in idx],
                             'o': clean(df['Open'].tolist()), 'h': clean(df['High'].tolist()),
                             'l': clean(df['Low'].tolist()), 'c': clean(df['Close'].tolist()),
                             'v': clean(df['Volume'].tolist()), 'v_dtype': str(df['Volume'].dtype)}}
        if op == 'options':
            return {'expirations': list(self._get(symbol, 'options') or ())}
        if op == 'chain':
            t = self._ticker(symbol)

            def fetch():
                self.throttle.wait()
                return t.option_chain(req['expiration'])
            c = with_retries(fetch, f"{symbol} option chain {req['expiration']}", self.retries, self.wait)
            return {'calls': None if c.calls is None else frame(c.calls),
                    'puts': None if c.puts is None else frame(c.puts)}
        if op == 'news':
            return {'news': clean(self._get(symbol, 'news') or [])}
        if op == 'upgrades':
            import pandas as pd
            g = self._get(symbol, 'upgrades_downgrades')
            return {'upgrades': frame(g.reset_index()) if isinstance(g, pd.DataFrame) and not g.empty else None}
        if op == 'calendar':
            import pandas as pd
            cal = self._get(symbol, 'calendar')
            if isinstance(cal, pd.DataFrame):
                cal = cal.iloc[:, 0].to_dict() if not cal.empty else {}
            return {'calendar': clean(cal) if isinstance(cal, dict) else None}
        if op == 'info':
            info = self._get(symbol, 'info') or {}
            return {'info': {k: {'v': clean(info.get(k)), 't': type(info.get(k)).__name__} for k in INFO_KEYS
                             if k in info}}
        if op == 'profile':
            return {'info': clean(self._get(symbol, 'info') or {})}
        if op == 'splits':
            h = self._get(symbol, 'splits')
            out = []
            if h is not None:
                for when, ratio in h.items():
                    d = when.date() if hasattr(when, 'date') else when
                    out.append([str(d), clean(ratio)])
            return {'splits': out}
        if op in ('balance', 'income'):
            df = self._get(symbol, 'quarterly_balance_sheet' if op == 'balance' else 'income_stmt')
            if df is None or getattr(df, 'empty', True):
                return {'statement': None}
            return {'statement': {'index': [str(i) for i in df.index],
                                  'rows': [clean(list(r)) for r in df.itertuples(index=False, name=None)]}}
        raise ValueError(f'unknown op {op!r}')


def serve(stdin, stdout) -> int:
    first = json.loads(stdin.readline() or '{}')
    reader = Reader(int(first.get('retries', 3)), float(first.get('wait', 2.0)), float(first.get('request_delay', 2.0)))
    stdout.write(json.dumps({'ready': True}) + '\n')
    stdout.flush()
    for line in stdin:
        if not line.strip():
            continue
        req = json.loads(line)
        if req.get('quit'):
            break
        try:
            out = reader.answer(req)
        except Exception as error:                  # noqa: BLE001 - one bad read never stops the run
            out = {'error': str(error), 'type': type(error).__name__}
        out['throttle'] = {'requests': reader.throttle.requests, 'slept': reader.throttle.slept}
        stdout.write(json.dumps(out, allow_nan=False) + '\n')
        stdout.flush()
    return 0


def main() -> int:
    logging.basicConfig(level=logging.INFO, stream=sys.stderr, format='%(asctime)s %(levelname)-7s [%(name)s] %(message)s',
                        datefmt='%Y-%m-%d %H:%M:%S')
    real = sys.stdout
    sys.stdout = sys.stderr                         # anything a library prints goes to the log
    return serve(sys.stdin, real)


if __name__ == '__main__':
    sys.exit(main())
