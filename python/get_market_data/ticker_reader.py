# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The per-ticker reads of the OSA TAM detailed reports and of the OSA FAM company fundamentals (the twin of osa_prod's
cpp/osa_hold/yahoo_serve.h and cpp/osa_fetch/data_feeds.h, with yfinance as DEV's reader).

The owner, 2026-11-20: "replace yfinance with Alpaca and Finviz"; "yfinance is the backup"; "we need the option to
switch between paid data feed and free ones".

One JSON-lines protocol (osa_prod python/osa_yahoo/ticker_serve.py), two readers:
  python  yfinance in this process (YfinanceReader: ticker_serve.py's Reader, the same answers). By default the only
          reader at run time, on both feeds.
  cpp     the paid reader (Alpaca SIP + OPRA, Finviz Elite, SEC EDGAR): with OSA_TICKER_READER=on (opt-in, as
          market_reader's OSA_MARKET_READER=on) the Python port osa_ticker_reader.py in this process (PortReader;
          osa_public is Python, osa_prod docs/DEVELOPMENT_MODEL.md); otherwise osa_prod's C++ program for the parity
          runs only: OSA_YAHOO_SOURCE=cpp (or a caller handing in a reader) runs it from $OSA_TICKER_READER (a path),
          else $OSA_PROD_REPO/cpp/bin/osa_ticker_reader (default ~/git/osa_prod). Off (the default) no dev process
          downloads from Alpaca / Finviz Elite / SEC EDGAR for TAM / FAM.

The switch (data_feeds_mode): the first word of $OSA_DATA/flags/data_feeds that is not a comment, paid or free; a
missing file, an empty one or another word is paid; OSA_DATA_FEEDS=paid|free overrides it. Read again when the
flag file changes (a --follow run goes on for hours). With a cpp reader in the run (parity) the order is osa_prod's:

  feeds  first                     backup
  paid   cpp                       python, every op
  free   python                    cpp --feed free: balance / income (SEC EDGAR) only

The backup is asked when the first reader answers an error, does not answer (a hung or dead child is started again
once; after 3 requests in a row with no answer it gives up for the run) or answers empty (no upgrades, no
statement, no news, no expirations, a chain without one implied volatility, no upcoming earnings date, an empty
info / profile). Info and profile answers lacking the keys a score reads get those keys (only those) from one
backup request; the short interest trio comes from one source. The backup gets a short timeout
(OSA_YAHOO_BACKUP_TIMEOUT, 60 s) and one try: after it failed once it is not asked again in the run while the
first reader works. OSA_YAHOO_SOURCE=cpp|python forces one reader (no backup; cpp: osa_prod's, parity only).
Each answer's reader is logged (logger ticker_reader; OSA_YAHOO_SERVE_QUIET=1 drops the lines). Keys come only from
the environment (osa_prod's reader reads APCA_*, FINVIZ_AUTH_TOKEN, OSA_SEC_USER_AGENT itself); nothing here reads,
prints or passes them.

<PREFIX>_RECORD=DIR / <PREFIX>_REPLAY=DIR (OSA_TAM, OSA_FAM) record the raw answers per symbol as JSON lines, or
answer from osa_prod's recorded ones (the parity runs).

TickerReaderProvider gives the DEV provider interface (history, ticker -> options, option_chain, news,
upgrades_downgrades, calendar, info, splits, quarterly_balance_sheet, income_stmt); history_many and history_day
stay on yfinance (the hold plan bars: osa_prod's hold_history is yfinance too).

NOTICE: Rules based estimate from public market data. It is not financial advice.
"""

from __future__ import annotations

import datetime
import json
import logging
import math
import os
import queue
import subprocess
import threading
import time
import types
from pathlib import Path

import pandas as pd

log = logging.getLogger('ticker_reader')

REPO = Path(__file__).resolve().parents[2]
INFO_KEYS = ('sharesShort', 'sharesShortPriorMonth', 'floatShares', 'averageVolume', 'shortPercentOfFloat', 'shortRatio',
             'dateShortInterest')


# ----------------------------------------------------------------------------------------------- the feeds switch
def data_dir() -> str:
    for name in ('OSA_CORE_MAIN_DATA', 'OSA_DATA', 'OSAdata'):
        if os.environ.get(name):
            return os.environ[name]
    return os.path.expanduser('~/osa_data')


def read_mode_full(data: str | None = None) -> tuple[str, str, str]:
    """(mode, where it came from, an unrecognised word or '')."""
    env = os.environ.get('OSA_DATA_FEEDS')
    if env is not None:
        w = env.strip().lower()
        if w in ('paid', 'free'):
            return w, 'OSA_DATA_FEEDS', ''
        if env:
            return 'paid', 'OSA_DATA_FEEDS', env
    path = os.path.join(data or data_dir(), 'flags', 'data_feeds')
    try:
        with open(path, encoding='utf-8') as handle:
            for line in handle:
                words = line.split('#', 1)[0].split()
                if words:
                    w = words[0].lower()
                    return (w, path, '') if w in ('paid', 'free') else ('paid', path, words[0])
    except OSError:
        return 'paid', f"no {path}", ''
    return 'paid', f"{path} (empty)", ''


def data_feeds_mode(data: str | None = None) -> str:
    return read_mode_full(data)[0]


def flag_mtime(data: str | None = None):
    try:
        return os.stat(os.path.join(data or data_dir(), 'flags', 'data_feeds')).st_mtime
    except OSError:
        return -1


# ----------------------------------------------------------------------------------------------- JSON helpers
def clean(v):
    """JSON safe: NaN / inf -> None, numpy scalars -> Python, Timestamps and dates -> str() (ticker_serve.clean)."""
    import numpy as np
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


def unframe(f) -> pd.DataFrame | None:
    """{'columns', 'dtypes', 'rows'} -> a DataFrame with the dtypes given (dates parsed)."""
    if not isinstance(f, dict) or 'columns' not in f:
        return None
    df = pd.DataFrame(f.get('rows') or [], columns=f['columns'])
    for col, dt in zip(f['columns'], f.get('dtypes') or []):
        try:
            if dt.startswith('datetime64'):
                df[col] = pd.to_datetime(df[col], utc='UTC' in dt or '+' in dt)
            elif dt.startswith('float'):
                df[col] = df[col].astype('float64')
            elif dt.startswith('int') and not df[col].isna().any():
                df[col] = df[col].astype(dt)
            elif dt == 'bool' and not df[col].isna().any():
                df[col] = df[col].astype(bool)
        except (TypeError, ValueError):
            pass
    return df


# ----------------------------------------------------------------------------------------------- the readers
class YfinanceReader:
    """The yfinance reader in this process: osa_prod ticker_serve.Reader's answers, through DEV's YahooProvider
    (its throttle and retries)."""

    name = 'python'

    def __init__(self, provider=None, retries: int = 3, wait: float = 2.0, request_delay: float = 2.0):
        self._provider, self._args = provider, (retries, wait, request_delay)
        self.backup_off = self.given_up = False
        self.failed_in_row = 0

    @property
    def provider(self):
        if self._provider is None:
            from get_market_data.yfinance.provider import YahooProvider
            r, w, d = self._args
            self._provider = YahooProvider(retries=r, wait=w, request_delay=d)
        return self._provider

    def stop(self):
        pass

    def exchange(self, req: dict, wait: float = 0, tries: int = 1):
        try:
            return self.answer(req)
        except Exception as error:                  # noqa: BLE001 - one bad read never stops the run
            return {'error': str(error), 'type': type(error).__name__}

    def answer(self, req: dict) -> dict:
        op, symbol = req.get('op'), req.get('symbol', '')
        p = self.provider
        if op == 'history':
            df = p.history(symbol, req['period'], req['interval'])
            idx = pd.DatetimeIndex(df.index)
            return {'bars': {'tz': str(idx.tz) if idx.tz is not None else None,
                             'index': [t.strftime('%Y-%m-%d %H:%M:%S') for t in idx],
                             'o': clean(df['Open'].tolist()), 'h': clean(df['High'].tolist()),
                             'l': clean(df['Low'].tolist()), 'c': clean(df['Close'].tolist()),
                             'v': clean(df['Volume'].tolist()), 'v_dtype': str(df['Volume'].dtype)}}
        t = p.ticker(symbol)
        if op == 'options':
            return {'expirations': list(t.options or ())}
        if op == 'chain':
            c = t.option_chain(req['expiration'])
            return {'calls': None if c.calls is None else frame(c.calls),
                    'puts': None if c.puts is None else frame(c.puts)}
        if op == 'news':
            return {'news': clean(t.news or [])}
        if op == 'upgrades':
            g = t.upgrades_downgrades
            return {'upgrades': frame(g.reset_index()) if isinstance(g, pd.DataFrame) and not g.empty else None}
        if op == 'calendar':
            cal = t.calendar
            if isinstance(cal, pd.DataFrame):
                cal = cal.iloc[:, 0].to_dict() if not cal.empty else {}
            return {'calendar': clean(cal) if isinstance(cal, dict) else None}
        if op == 'info':
            info = t.info or {}
            return {'info': {k: {'v': clean(info.get(k)), 't': type(info.get(k)).__name__} for k in INFO_KEYS
                             if k in info}}
        if op == 'profile':
            return {'info': clean(t.info or {})}
        if op == 'splits':
            h = t.splits
            out = []
            if h is not None:
                for when, ratio in h.items():
                    d = when.date() if hasattr(when, 'date') else when
                    out.append([str(d), clean(ratio)])
            return {'splits': out}
        if op in ('balance', 'income'):
            df = t.quarterly_balance_sheet if op == 'balance' else t.income_stmt
            if df is None or getattr(df, 'empty', True):
                return {'statement': None}
            return {'statement': {'index': [str(i) for i in df.index],
                                  'rows': [clean(list(r)) for r in df.itertuples(index=False, name=None)]}}
        raise ValueError(f'unknown op {op!r}')


class ServeChild:
    """One JSON-lines child process (osa_ticker_reader): a line out, a line back, with a time limit."""

    def __init__(self):
        self.proc = None
        self.lines: queue.Queue = queue.Queue()

    def alive(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def start(self, argv) -> bool:
        self.kill()
        try:
            self.proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=None, text=True,
                                         bufsize=1, start_new_session=True)
        except OSError:
            self.proc = None
            return False
        self.lines = queue.Queue()
        out, q = self.proc.stdout, self.lines

        def pump():
            for line in out:
                q.put(line)
            q.put(None)
        threading.Thread(target=pump, daemon=True).start()
        return True

    def send(self, obj) -> bool:
        if not self.alive():
            return False
        try:
            self.proc.stdin.write(json.dumps(obj) + '\n')
            self.proc.stdin.flush()
            return True
        except (OSError, ValueError):
            return False

    def recv(self, wait: float):
        deadline = time.monotonic() + wait
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                return None
            try:
                line = self.lines.get(timeout=left)
            except queue.Empty:
                return None
            if line is None:
                return None
            line = line.strip()
            if not line:
                continue
            try:
                return json.loads(line)
            except ValueError:
                return None

    def kill(self):
        if self.proc is not None:
            try:
                os.killpg(self.proc.pid, 9)
            except OSError:
                pass
            try:
                self.proc.wait(timeout=5)
            except (subprocess.TimeoutExpired, OSError):
                pass
            for f in (self.proc.stdin, self.proc.stdout):
                try:
                    f.close()
                except (OSError, ValueError):
                    pass
        self.proc = None

    def stop(self):
        if self.alive():
            self.send({'quit': True})
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
        self.kill()


def reader_path() -> str:
    """osa_prod's C++ reader for the parity runs (OSA_YAHOO_SOURCE=cpp only): $OSA_TICKER_READER (a path; 'on' is the
    Python port's switch, not a path), else $OSA_PROD_REPO/cpp/bin/osa_ticker_reader (osa_sip.prod_bin; '' when not
    built)."""
    env = os.environ.get('OSA_TICKER_READER')
    if env and not port_on():
        return env
    prod = os.path.expanduser(os.environ.get('OSA_PROD_REPO') or '~/git/osa_prod')
    path = Path(prod) / 'cpp' / 'bin' / 'osa_ticker_reader'
    return str(path) if os.access(path, os.X_OK) else ''


class CppReader:
    """osa_ticker_reader as a child: restarted once when it dies or hangs, given up after 3 failed requests in a
    row."""

    name = 'cpp'

    def __init__(self, init: dict, feeds_fn, path_fn=reader_path):
        self.init, self.feeds_fn, self.path_fn = init, feeds_fn, path_fn
        self.child = ServeChild()
        self.failed_in_row = 0
        self.given_up = self.start_failed = self.backup_off = False
        self.starts = 0

    def launch(self, wait: float) -> bool:
        path = self.path_fn()
        if not path:
            self.start_failed = True
            return False
        self.starts += 1
        if not self.child.start([path, '--feed', self.feeds_fn()]):
            self.start_failed = True
            return False
        ok = self.child.send(self.init) and self.child.recv(wait)
        if not (isinstance(ok, dict) and ok.get('ready')):
            self.child.kill()
            self.start_failed = True
            return False
        self.start_failed = False
        return True

    def exchange(self, req: dict, wait: float, tries: int = 2):
        if self.given_up:
            return None
        for _ in range(tries):
            if not self.child.alive() and not self.launch(wait):
                continue
            if self.child.send(req):
                a = self.child.recv(wait)
                if a is not None:
                    self.failed_in_row = 0
                    return a
            self.child.kill()
        self.failed_in_row += 1
        if self.failed_in_row >= 3:
            self.given_up = True
        return None

    def stop(self):
        self.child.stop()


def port_on() -> bool:
    """OSA_TICKER_READER=on: the Python port of osa_ticker_reader (osa_ticker_reader.py) takes the C++ reader's place
    (opt-in, as market_reader's OSA_MARKET_READER=on: off, every read stays on yfinance and no dev process downloads
    from Alpaca / Finviz Elite / SEC EDGAR)."""
    from . import osa_ticker_reader
    return osa_ticker_reader.enabled()


class PortReader:
    """osa_ticker_reader.py in this process, in CppReader's place (the same answers as the binary's lines): one
    reader state per start (its throttle, caches and feed), dropped by stop() (a data feeds change starts a new one
    with the new feed). An answer is never None: a failure is an {"error", "type"} answer, as the binary's."""

    name = 'cpp'
    title = 'osa_ticker_reader.py (Alpaca / Finviz Elite / SEC EDGAR)'

    def __init__(self, init: dict, feeds_fn):
        self.init, self.feeds_fn = init, feeds_fn
        self.reader = None
        self.failed_in_row = 0
        self.given_up = self.start_failed = self.backup_off = False
        self.starts = 0

    def launch(self, wait: float = 0) -> bool:
        from . import osa_ticker_reader
        self.starts += 1
        self.reader = osa_ticker_reader.TickerReaderPort(dict(self.init), self.feeds_fn())
        self.start_failed = False
        return True

    def exchange(self, req: dict, wait: float = 0, tries: int = 2):
        if self.given_up:
            return None
        if self.reader is None:
            self.launch(wait)
        self.failed_in_row = 0
        return self.reader.handle(req)

    def stop(self):
        self.reader = None


# ----------------------------------------------------------------------------------------------- answer rules
def empty_answer(op: str, a: dict) -> bool:
    """An answer with nothing in it, which the backup may have (yahoo_serve.h empty_answer)."""
    def none(k):
        v = a.get(k)
        return v is None or (isinstance(v, (list, dict)) and not v)
    if op == 'upgrades':
        return none('upgrades') or not (a['upgrades'].get('rows') if isinstance(a['upgrades'], dict) else None)
    if op in ('balance', 'income'):
        return none('statement') or not (a['statement'].get('index') if isinstance(a['statement'], dict) else None)
    if op == 'news':
        return none('news')
    if op == 'options':
        return none('expirations')
    if op == 'calendar':
        return none('calendar') or 'Earnings Date' not in a['calendar']
    if op == 'profile':
        return none('info')
    if op == 'info':
        if none('info'):
            return True
        return not any(isinstance(v, dict) and v.get('v') is not None for v in a['info'].values())
    if op == 'chain':
        for k in ('calls', 'puts'):
            f = a.get(k)
            if not (isinstance(f, dict) and 'rows' in f and 'columns' in f):
                continue
            cols = f['columns']
            iv = cols.index('impliedVolatility') if 'impliedVolatility' in cols else None
            for r in f['rows']:
                if iv is None:
                    return False
                if isinstance(r, list) and iv < len(r) and isinstance(r[iv], (int, float)) and r[iv] > 0:
                    return False
        return True
    return False


FILL_GROUPS = {
    'info': [('sharesShort', 'sharesShortPriorMonth', 'dateShortInterest'), ('floatShares',), ('averageVolume',),
             ('shortPercentOfFloat',), ('shortRatio',)],
    'profile': [('currentPrice', 'regularMarketPrice', 'previousClose'), ('longName', 'shortName'),
                ('trailingEps', 'epsTrailingTwelveMonths'), ('forwardEps', 'epsForward'), ('forwardPE',),
                ('trailingPegRatio', 'pegRatio'), ('priceToBook',), ('bookValue',), ('enterpriseToEbitda',),
                ('returnOnEquity',), ('profitMargins',), ('revenueGrowth',),
                ('earningsGrowth', 'earningsQuarterlyGrowth'), ('freeCashflow',), ('operatingCashflow',),
                ('currentRatio',), ('totalCash',), ('totalDebt',), ('ebitda',), ('marketCap',), ('targetMeanPrice',),
                ('recommendationMean',), ('debtToEquity',), ('exchange',), ('industry',), ('quoteType',)],
}


def key_missing(op: str, m, k: str) -> bool:
    if not isinstance(m, dict) or m.get(k) is None:
        return True
    if op == 'info':
        return not isinstance(m[k], dict) or m[k].get('v') is None
    return isinstance(m[k], str) and not m[k]


def missing_groups(op: str, m) -> list[int]:
    out = []
    for i, g in enumerate(FILL_GROUPS.get(op, [])):
        miss = [key_missing(op, m, k) for k in g]
        if (any(miss) if op == 'info' and i == 0 else all(miss)):
            out.append(i)
    return out


def _key_of(req: dict) -> str:
    return ' '.join([req.get('op', '')] + [str(req[f]) for f in ('period', 'interval', 'expiration') if f in req])


def _sym_file(folder: str, symbol: str) -> Path:
    return Path(folder) / ((('IDX_' + symbol[1:]) if symbol.startswith('^') else symbol) + '.jsonl')


class TickerReader:
    """The two readers and the backup rules (yahoo_serve.h YahooServe)."""

    def __init__(self, retries: int = 3, wait: float = 2.0, request_delay: float = 2.0, env_prefix: str = '',
                 python_reader=None, cpp_reader=None):
        self.record = os.environ.get(f'{env_prefix}_RECORD', '') if env_prefix else ''
        self.replay = os.environ.get(f'{env_prefix}_REPLAY', '') if env_prefix else ''
        self.timeout = max(1.0, float(os.environ.get('OSA_YAHOO_SERVE_TIMEOUT') or 600))
        self.backup_timeout = min(max(1.0, float(os.environ.get('OSA_YAHOO_BACKUP_TIMEOUT') or 60)), self.timeout)
        self.quiet = os.environ.get('OSA_YAHOO_SERVE_QUIET', '') not in ('', '0')
        force = os.environ.get('OSA_YAHOO_SOURCE', '')
        self.force = force if force in ('cpp', 'python') else ''
        self.feeds_mtime = flag_mtime()
        mode, where, bad = read_mode_full()
        if bad:
            log.warning("data_feeds: '%s' in %s is not paid or free: paid", bad, where)
        self.feeds = mode
        init = {'retries': retries, 'wait': wait, 'request_delay': request_delay}
        self.python = python_reader or YfinanceReader(retries=retries, wait=wait, request_delay=request_delay)
        # osa_public is Python: no C++ child at run time. The paid reader is the Python port (osa_ticker_reader.py)
        # with OSA_TICKER_READER=on (opt-in); osa_prod's binary runs only when a caller hands one in (the parity tools
        # and tests) or OSA_YAHOO_SOURCE=cpp asks for it without the port (a parity run against osa_prod's build)
        if cpp_reader is not None:
            self.cpp = cpp_reader
        elif port_on():
            self.cpp = PortReader(init, lambda: self.feeds)
        else:
            self.cpp = CppReader(init, lambda: self.feeds) if self.force == 'cpp' else None
        self.replayed: dict = {}
        self._started = False
        if not self.quiet:
            log.info("data_feeds: %s (%s)", mode, where)

    def primary(self):
        if self.cpp is None:
            return self.python
        if self.force:
            return self.cpp if self.force == 'cpp' else self.python
        return self.python if self.feeds == 'free' else self.cpp

    def backup(self, op: str):
        if self.force or self.cpp is None:
            return None
        if self.feeds == 'free':
            return self.cpp if op in ('balance', 'income') else None
        return self.python

    def _start(self) -> None:
        """The first reader at the first request; a C++ reader that does not start leaves the yfinance one."""
        self._started = True
        p = self.primary()
        if p is self.cpp and not self.cpp.launch(self.timeout) and not self.force:
            self.cpp.given_up = True
            self.note('-', 'start', 'osa_ticker_reader did not start (not built or never ready): ticker_serve '
                                    '(yfinance) serves every read')

    def check_feeds(self) -> None:
        if self.force:
            return
        m = flag_mtime()
        if m == self.feeds_mtime:
            return
        self.feeds_mtime = m
        now = data_feeds_mode()
        if now == self.feeds:
            return
        self.note('-', 'feeds', f"data feeds {self.feeds} -> {now}")
        self.feeds = now
        for s in (x for x in (self.cpp, self.python) if x is not None):
            s.stop()
            s.given_up = s.backup_off = False
            s.failed_in_row = 0

    @staticmethod
    def label(s) -> str:
        if getattr(s, 'title', None):
            return s.title
        return 'osa_ticker_reader (Alpaca / Finviz Elite / SEC EDGAR)' if s.name == 'cpp' else 'ticker_serve (yfinance)'

    def note(self, symbol: str, key: str, text: str) -> None:
        if not self.quiet:
            log.info("%s %s: %s", symbol, key, text)

    def ask_backup(self, b, req: dict, first_gone: bool):
        if b.backup_off and not first_gone:
            return None
        a = b.exchange(req, self.timeout if first_gone else self.backup_timeout, 2 if first_gone else 1)
        if not first_gone and (not isinstance(a, dict) or 'error' in a):
            b.backup_off = True
            why = str(a['error']) if isinstance(a, dict) and 'error' in a else 'no answer'
            self.note('-', 'backup', f"{self.label(b)} failed ({why}): not asked again in this run")
        return a

    def ask(self, req: dict) -> dict:
        symbol, key, op = req.get('symbol', ''), _key_of(req), req.get('op', '')
        if self.replay:
            if symbol not in self.replayed:
                m = self.replayed[symbol] = {}
                try:
                    for line in _sym_file(self.replay, symbol).read_text(encoding='utf-8').splitlines():
                        if line.strip():
                            x = json.loads(line)
                            m[x['key']] = x['answer']
                except OSError:
                    pass
            ans = self.replayed[symbol].get(key, {'error': f"'{key}'", 'type': 'KeyError'})
        else:
            if not self._started:
                self._start()
            self.check_feeds()
            order = [self.primary()]
            b = self.backup(op)
            if b is not None and b is not order[0]:
                order.append(b)
            ans = empty_one = error_one = None
            why = []
            all_given_up = True
            for i, s in enumerate(order):
                first_gone = order[0].given_up
                if i > 0 and s.backup_off and not first_gone:
                    why.append(f"{s.name}: off after a failure")
                    continue
                a = s.exchange(req, self.timeout) if i == 0 else self.ask_backup(s, req, first_gone)
                if not s.given_up:
                    all_given_up = False
                if not isinstance(a, dict):
                    why.append(f"{s.name}: no answer")
                    continue
                got = dict(a)
                got.pop('throttle', None)
                if 'error' in got:
                    error_one = error_one or got
                    why.append(f"{s.name}: {got.get('type', '')} {got['error']}")
                    continue
                if empty_answer(op, got) and i + 1 < len(order):
                    empty_one = empty_one or got
                    why.append(f"{s.name}: empty")
                    continue
                ans = got
                self.note(symbol, key, self.label(s) + (f" (backup after {'; '.join(why)})" if why else ''))
                if i + 1 < len(order) and isinstance(ans.get('info'), dict):
                    self._fill(op, symbol, key, ans, order[i + 1], req, order[0].given_up)
                break
            if ans is None:
                if empty_one is not None:
                    ans = empty_one
                    self.note(symbol, key, f"empty from every reader ({'; '.join(why)})")
                elif error_one is not None:
                    ans = error_one
                    self.note(symbol, key, f"failed on every reader ({'; '.join(why)})")
                else:
                    self.note(symbol, key, f"no reader answered ({'; '.join(why)})")
                    raise RuntimeError('the Yahoo reader gave up (3 requests in a row with no answer)' if all_given_up
                                       else f"the Yahoo child stopped or did not answer within {self.timeout:.0f} s")
            if self.record:
                Path(self.record).mkdir(parents=True, exist_ok=True)
                with open(_sym_file(self.record, symbol), 'a', encoding='utf-8') as handle:
                    handle.write(json.dumps({'key': key, 'answer': ans}) + '\n')
        if 'error' in ans:
            raise RuntimeError(f"{ans.get('type', 'RuntimeError')}: {ans['error']}")
        return ans

    def _fill(self, op, symbol, key, ans, b, req, first_gone) -> None:
        """The score keys this reader lacks, from one backup request (only those keys)."""
        groups = missing_groups(op, ans['info'])
        if not groups or (b.backup_off and not first_gone):
            return
        f = self.ask_backup(b, req, False)
        if not (isinstance(f, dict) and 'error' not in f and isinstance(f.get('info'), dict)):
            self.note(symbol, key, f"missing score keys not filled ({self.label(b)})")
            return
        fi, filled = f['info'], []
        for gi in groups:
            g = FILL_GROUPS[op][gi]
            if op == 'info' and gi == 0 and any(key_missing(op, fi, k) for k in g):
                continue                         # the short interest: all three from the backup, or none
            for k in g:
                if not key_missing(op, fi, k):
                    ans['info'][k] = fi[k]
                    filled.append(k)
        self.note(symbol, key, f"keys from {self.label(b)}: {' '.join(filled)}" if filled
                  else f"no missing score key in {self.label(b)}")

    def stop(self) -> None:
        if self.cpp is not None:
            self.cpp.stop()
        self.python.stop()


# ----------------------------------------------------------------------------------------------- the provider
def bars_of(b: dict) -> pd.DataFrame:
    idx = pd.to_datetime(pd.Index(b.get('index') or []))
    if b.get('tz'):
        idx = idx.tz_localize(b['tz'])
    df = pd.DataFrame({'Open': b.get('o'), 'High': b.get('h'), 'Low': b.get('l'), 'Close': b.get('c'),
                       'Volume': b.get('v')}, index=idx).astype('float64')
    dt = b.get('v_dtype') or 'float64'
    if dt.startswith('int') and not df['Volume'].isna().any():
        df['Volume'] = df['Volume'].astype(dt)
    return df


class ReaderTicker:
    """yfinance Ticker's attributes, answered by the ticker reader."""

    def __init__(self, reader: TickerReader, symbol: str, info_op: str = 'info'):
        self.reader, self.symbol, self.info_op = reader, symbol, info_op

    def _ask(self, op, **kw):
        return self.reader.ask({'op': op, 'symbol': self.symbol, **kw})

    @property
    def options(self):
        return tuple(self._ask('options').get('expirations') or ())

    def option_chain(self, expiration: str):
        a = self._ask('chain', expiration=expiration)
        return types.SimpleNamespace(calls=unframe(a.get('calls')), puts=unframe(a.get('puts')))

    @property
    def news(self):
        return self._ask('news').get('news') or []

    @property
    def upgrades_downgrades(self):
        df = unframe(self._ask('upgrades').get('upgrades'))
        if df is None or df.empty:
            return pd.DataFrame()
        return df.set_index('GradeDate') if 'GradeDate' in df.columns else df

    @property
    def calendar(self):
        return self._ask('calendar').get('calendar') or {}

    @property
    def info(self):
        got = self._ask(self.info_op).get('info') or {}
        if self.info_op != 'info':
            return got
        out = {}
        for k, x in got.items():
            v = x.get('v') if isinstance(x, dict) else x
            if isinstance(x, dict) and x.get('t') == 'int' and isinstance(v, float) and v.is_integer():
                v = int(v)
            out[k] = v
        return out

    @property
    def splits(self):
        rows = self._ask('splits').get('splits') or []
        return pd.Series([r[1] for r in rows], index=pd.DatetimeIndex([pd.Timestamp(r[0]) for r in rows]),
                         name='Stock Splits', dtype='float64')

    def _statement(self, op):
        st = self._ask(op).get('statement')
        if not isinstance(st, dict) or not st.get('index'):
            return pd.DataFrame()
        return pd.DataFrame(st.get('rows') or [], index=st['index']).astype('float64', errors='ignore')

    @property
    def quarterly_balance_sheet(self):
        return self._statement('balance')

    @property
    def income_stmt(self):
        return self._statement('income')


class TickerReaderProvider:
    """The DEV provider interface on the ticker reader (history and ticker); history_many / history_day on yfinance.
    info_op 'info' (TAM: the short interest keys) or 'profile' (FAM: the whole profile)."""

    def __init__(self, retries: int = 3, wait: float = 2.0, request_delay: float = 2.0, env_prefix: str = '',
                 info_op: str = 'info', yahoo=None, reader: TickerReader | None = None):
        self._yahoo = yahoo
        self._args = (retries, wait, request_delay)
        self.reader = reader or TickerReader(retries, wait, request_delay, env_prefix,
                                             python_reader=YfinanceReader(yahoo, retries, wait, request_delay))
        self.info_op = info_op
        self.bulk_float_volume = True

    @property
    def yahoo(self):
        if self._yahoo is None:
            self._yahoo = self.reader.python.provider
        return self._yahoo

    def history(self, symbol: str, period: str, interval: str, prepost: bool = False) -> pd.DataFrame:
        from get_market_data.yfinance.provider import DataError
        if prepost:
            return self.yahoo.history(symbol, period, interval, prepost=True)
        try:
            a = self.reader.ask({'op': 'history', 'symbol': symbol, 'period': period, 'interval': interval})
        except RuntimeError as error:
            raise DataError(str(error)) from error
        df = bars_of(a.get('bars') or {})
        if df.empty:
            raise DataError(f"no price history returned for {symbol}")
        return df

    def history_many(self, *a, **kw):
        return self.yahoo.history_many(*a, **kw)

    def history_day(self, *a, **kw):
        return self.yahoo.history_day(*a, **kw)

    def ticker(self, symbol: str) -> ReaderTicker:
        return ReaderTicker(self.reader, symbol, self.info_op)

    def close(self) -> None:
        self.reader.stop()


def make_provider(retries: int = 3, wait: float = 2.0, request_delay: float = 2.0, env_prefix: str = '',
                  info_op: str = 'info'):
    """The provider of the TAM detailed reports and the FAM fundamentals: the ticker reader (yfinance in this process;
    osa_prod's C++ reader only for a parity run, OSA_YAHOO_SOURCE=cpp); OSA_TICKER_READER_OFF=1 keeps DEV's plain
    YahooProvider."""
    if os.environ.get('OSA_TICKER_READER_OFF', '') not in ('', '0'):
        from get_market_data.yfinance.provider import YahooProvider
        return YahooProvider(retries=retries, wait=wait, request_delay=request_delay)
    return TickerReaderProvider(retries, wait, request_delay, env_prefix, info_op)
