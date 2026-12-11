# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Stock facts the news stack looks up without a request: price, average volume, market cap, float, short float,
ATR, RSI, the 20 / 50 / 200 day averages and the 52 week high / low, from the files OSA already writes:

  $OSA_DATA/var/stock_market_data/finvizelite_{ownership,technical,overview}_stock_table_*.csv
                                     the newest of each (the SIP universe download, every SIP run)
  $OSA_DATA/news/facts/facts.json    the nightly facts cache for the whole universe (osa_news.sh facts),
                                     merged under the screener tables (the tables are fresher)
  $OSA_DATA/screeners/sip/reports/sip_candidates.csv   the last SIP run (Close, Avg_Volume_20, Float_Shares)

Facts(data).get(symbol) -> dict (empty when the stock is in none of them). Standard library only; the files are
read once and again when a newer one appears (at most every reload_sec).
"""

from __future__ import annotations

import csv
import glob
import json
import os
import time

from . import paths
from .datapaths import pick


def market_data_dir(data) -> str:
    """The Finviz table downloads: var/stock_market_data, proc/stock_market_data until the 2026-11-02n migration."""
    return str(pick(os.path.join(data, 'var', 'stock_market_data'), os.path.join(data, 'proc', 'stock_market_data')))

TABLE = 'finvizelite_{}_stock_table_*.csv'      # in market_data_dir() (var/stock_market_data since 2026-11-02n)
COLUMNS = {
    'Price': 'price', 'Average Volume': 'avg_volume', 'Volume': 'volume', 'Market Cap': 'market_cap',
    'Shares Float': 'float_shares', 'Shares Outstanding': 'shares_outstanding', 'Short Float': 'short_float',
    'Short Ratio': 'short_ratio', 'Average True Range': 'atr', 'Relative Strength Index (14)': 'rsi',
    '20-Day Simple Moving Average': 'sma20_pct', '50-Day Simple Moving Average': 'sma50_pct',
    '200-Day Simple Moving Average': 'sma200_pct', '52-Week High': 'high52_pct', '52-Week Low': 'low52_pct',
    'Change': 'change', 'Gap': 'gap', 'Insider Ownership': 'insider_own', 'Institutional Ownership': 'inst_own',
    'Sector': 'sector', 'Industry': 'industry', 'Company': 'company', 'Country': 'country',
    # sip_candidates.csv
    'Close': 'price', 'Avg_Volume_20': 'avg_volume', 'Float_Shares': 'float_shares',
    'Short_Percent_Of_Float': 'short_float', 'ATR_14': 'atr', 'RSI_14': 'rsi', 'Company': 'company',
}
TEXT = {'sector', 'industry', 'company', 'country'}


def number(value):
    """'1.5%' -> 0.015, '12,345' -> 12345.0, '' -> None."""
    if value is None:
        return None
    text = str(value).strip().replace(',', '')
    if not text or text in ('-', 'nan', 'None'):
        return None
    try:
        return float(text[:-1]) / 100.0 if text.endswith('%') else float(text)
    except ValueError:
        return None


INFO_KEYS = {'totalCash': 'total_cash', 'operatingCashflow': 'operating_cash_flow', 'floatShares': 'float_shares',
             'shortPercentOfFloat': 'short_float', 'marketCap': 'market_cap', 'averageVolume': 'avg_volume',
             'sharesOutstanding': 'shares_outstanding', 'sector': 'sector', 'industry': 'industry',
             'fullTimeEmployees': 'employees'}      # employees: evidence (osa_sip/employees.py), no extra request


def _employees_dated(rec: dict, source: str, now: float) -> dict:
    """A count read now carries its own date and source (employees_as_of / employees_from), so a later read without
    one keeps the old count under its old date, not the row's new _as_of (osa_sip/employees.py reads them)."""
    if rec.get('employees') is not None:
        return {**rec, 'employees_as_of': now, 'employees_from': source}
    return rec


def runway(total_cash, operating_cash_flow):
    """Months of cash at the yearly operating cash burn; None when the company makes cash (or unknown)."""
    if not total_cash or operating_cash_flow is None or operating_cash_flow >= 0:
        return None
    return round(total_cash / (-operating_cash_flow / 12.0), 1)


def yahoo_info(symbol: str) -> dict:
    import yfinance as yf
    import logging
    logging.getLogger('yfinance').setLevel(logging.CRITICAL)
    info = yf.Ticker(symbol).info or {}
    out = {key: info[k] for k, key in INFO_KEYS.items() if info.get(k) is not None}
    if out:
        out['runway_months'] = runway(out.get('total_cash'), out.get('operating_cash_flow'))
    return out


def _save(path: str, cache: dict, clock) -> None:
    """facts.json written whole (a temporary file renamed over it), so a reader or a Ctrl-C never sees half."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, 'w', encoding='utf-8') as handle:
        json.dump({'updated': clock(), 'symbols': cache}, handle)
    os.replace(tmp, path)


def build_cache(data=None, symbols=None, max_symbols: int = 1500, rate_per_min: float = 300, fam_max_age_h: float = 72,
                info=yahoo_info, log=None, clock=time.time, sleep=time.sleep, fresh_hours: float = 20,
                save_every: int = 100, progress=None, workers: int = 6, runway_max_cap: float = 2e9,
                max_minutes: float = 30, request_timeout: float = 30) -> dict:
    """The nightly facts cache, $OSA_DATA/news/facts/facts.json: what the screener tables cannot give, the cash
    runway (cash, operating cash flow, months of cash at the yearly burn), for each symbol (default: the screener
    tables' universe plus the news manager's watch list). Price, volume, float, short float and market cap come from
    the Finviz Elite tables each SIP run downloads (Facts reads them, fresher than this cache), so Yahoo is asked
    only for the runway, and only for small companies (market cap under runway_max_cap, or unknown): a large
    company's runway does not move its stock on news. From the FAM fundamentals cache when it is younger than
    fam_max_age_h, else Yahoo: `workers` requests at once, at most rate_per_min a minute in all. Symbols it cannot
    read keep their last cached facts.

    The file is saved every save_every symbols, and a symbol whose facts are younger than fresh_hours is skipped
    (0 = refresh them all), so a run stopped half way (Ctrl-C, a reboot) resumes where it was. progress(text) gets
    a line at the start and after every save.

    Bounded: a Yahoo request still unanswered after request_timeout seconds counts as failed (its thread is left),
    and after max_minutes the run saves what it has and stops (stats['timed_out']; the CLI then exits at once, so a
    stuck request never holds the process). One run at a time (news/facts/facts.lock): a second one raises
    FactsBusy."""
    import concurrent.futures
    import fcntl
    import threading
    data = data or paths.data_dir()
    os.makedirs(os.path.join(paths.news_root(data), 'facts'), exist_ok=True)
    lock = open(os.path.join(paths.news_root(data), 'facts', 'facts.lock'), 'w')
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        lock.close()
        raise FactsBusy('another facts run is running (news/facts/facts.lock)')
    try:
        return _build(data, symbols, max_symbols, rate_per_min, fam_max_age_h, info, log, clock, sleep, fresh_hours,
                      save_every, progress, workers, runway_max_cap, max_minutes, request_timeout,
                      concurrent.futures, threading)
    finally:
        lock.close()


class FactsBusy(RuntimeError):
    pass


def _build(data, symbols, max_symbols, rate_per_min, fam_max_age_h, info, log, clock, sleep, fresh_hours,
           save_every, progress, workers, runway_max_cap, max_minutes, request_timeout, concurrent, threading):
    data = data or paths.data_dir()
    found = Facts(data)
    found.load()
    if symbols is None:
        symbols = list(found.all())
        try:
            with open(os.path.join(paths.news_root(data), 'watch.json'), encoding='utf-8') as handle:
                symbols += list((json.load(handle).get('symbols') or {}))
        except (OSError, ValueError):
            pass
    symbols = [s.upper() for s in dict.fromkeys(symbols) if s and not s.startswith('^')]
    stats = {'symbols': 0, 'fam': 0, 'yahoo': 0, 'failed': 0, 'fresh': 0, 'large': 0, 'timed_out': False}
    if runway_max_cap:
        small = []
        for s in symbols:
            cap = found.get(s).get('market_cap')
            if cap is not None and cap >= runway_max_cap:
                stats['large'] += 1
            else:
                small.append(s)
        symbols = small
    symbols = symbols[:max_symbols]
    stats['symbols'] = len(symbols)
    path = os.path.join(paths.news_root(data), 'facts', 'facts.json')
    try:
        with open(path, encoding='utf-8') as handle:
            cache = json.load(handle).get('symbols') or {}
    except (OSError, ValueError):
        cache = {}
    from .check import fam_dir as _fam_dir, fam_fundamentals
    fam_dir = _fam_dir(data)
    gap = 60.0 / rate_per_min if rate_per_min else 0
    started = clock()
    say = progress or (lambda text: None)
    if fresh_hours:
        stale = [s for s in symbols if clock() - float((cache.get(s) or {}).get('_as_of') or 0) >= fresh_hours * 3600]
        stats['fresh'] = len(symbols) - len(stale)
    else:
        stale = symbols
    yahoo = []
    for s in stale:
        fam = os.path.join(fam_dir, f"{s}.json")
        if os.path.exists(fam) and clock() - os.path.getmtime(fam) < fam_max_age_h * 3600:
            rec = fam_fundamentals(data, s)
            if rec:
                cache[s] = {**cache.get(s, {}), **_employees_dated(rec, 'fam', clock()), '_from': 'fam',
                            '_as_of': clock()}
                stats['fam'] += 1
                continue
        yahoo.append(s)
    say(f"facts: {len(symbols)} symbols (runway: {stats['large']} large companies left out), {stats['fresh']} fresh "
        f"(younger than {fresh_hours:g} h), {stats['fam']} from FAM, {len(yahoo)} to read from Yahoo with "
        f"{max(1, workers)} at once")
    pace = threading.Lock()
    slot = [clock()]
    began = {}                              # future -> when its request started (the per-request timeout)

    def paced(s, box):
        if gap:                             # one start every `gap` seconds across all the workers
            with pace:
                wait, slot[0] = slot[0] - clock(), max(slot[0], clock()) + gap
            if wait > 0:
                sleep(wait)
        box.append(time.monotonic())
        return info(s)

    def finish(s, rec):
        nonlocal done
        if rec:
            cache[s] = {**cache.get(s, {}), **_employees_dated(rec, 'yahoo', clock()), '_from': 'yahoo',
                        '_as_of': clock()}
            stats['yahoo'] += 1
        else:
            stats['failed'] += 1
        done += 1
        if save_every and done % save_every == 0 and done < len(yahoo):
            _save(path, cache, clock)
            rate = (clock() - started) / done
            say(f"facts: {done}/{len(yahoo)} read (yahoo {stats['yahoo']}, failed {stats['failed']}), saved; "
                f"about {rate * (len(yahoo) - done) / 60:.1f} min left")

    done = 0
    abandoned = False
    deadline = time.monotonic() + max_minutes * 60 if max_minutes else None
    pool = concurrent.ThreadPoolExecutor(max_workers=max(1, workers))
    try:
        futures = {}
        for s in yahoo:
            box = []
            futures[pool.submit(paced, s, box)] = s
            began[s] = box
        pending = set(futures)
        while pending:
            now = time.monotonic()
            if deadline is not None and now >= deadline:
                stats['timed_out'] = True
                say(f"facts: stopped after {max_minutes:g} min, {len(pending)} not read (the next run reads them)")
                break
            ready, pending = concurrent.wait(pending, timeout=1.0, return_when=concurrent.FIRST_COMPLETED)
            for fut in ready:
                s = futures[fut]
                try:
                    rec = fut.result()
                except Exception as error:      # noqa: BLE001 - keep the last facts
                    rec = {}
                    if log:
                        log.debug("%s: no facts (%s)", s, error)
                finish(s, rec)
            if request_timeout:
                now = time.monotonic()
                stuck = {f for f in pending if began[futures[f]] and now - began[futures[f]][0] > request_timeout}
                abandoned = abandoned or bool(stuck)
                for fut in stuck:           # its thread is left; the answer, if it ever comes, is not used
                    if log:
                        log.debug("%s: no answer in %ss", futures[fut], request_timeout)
                    finish(futures[fut], {})
                pending -= stuck
    except BaseException:
        pool.shutdown(wait=False, cancel_futures=True)
        _save(path, cache, clock)           # what was read so far is kept (a Ctrl-C resumes from it)
        raise
    # a request left behind (timed out) keeps its thread: never wait for it
    pool.shutdown(wait=not (stats['timed_out'] or abandoned), cancel_futures=True)
    _save(path, cache, clock)
    say(f"facts: done, {done} read from Yahoo in {(clock() - started) / 60:.1f} min")
    return stats


def newest(pattern: str):
    files = glob.glob(pattern)
    return max(files, key=os.path.getmtime) if files else None


class Facts:
    def __init__(self, data=None, reload_sec: float = 300, clock=time.time):
        self.data = data or paths.data_dir()
        self.reload_sec, self.clock = reload_sec, clock
        self._facts = {}
        self._sources = None
        self._loaded = 0.0

    def files(self) -> list:
        out = [os.path.join(paths.news_root(self.data), 'facts', 'facts.json')]
        out.append(os.path.join(self.data, 'screeners', 'sip', 'reports', 'sip_candidates.csv'))
        for name in ('overview', 'technical', 'ownership'):
            out.append(newest(os.path.join(market_data_dir(self.data), TABLE.format(name))))
        return [f for f in out if f and os.path.exists(f)]

    def sec_names(self) -> dict:
        """{ticker: company} from the SEC ticker list the sec API keeps (db/news/sec/company_tickers.json,
        before the migration news/sec)."""
        path = os.path.join(paths.sec_root(self.data), 'company_tickers.json')
        try:
            with open(path, encoding='utf-8') as handle:
                doc = json.load(handle)
        except (OSError, ValueError):
            return {}
        rows = doc.values() if isinstance(doc, dict) else doc
        return {str(r.get('ticker', '')).upper(): r.get('title', '') for r in rows if isinstance(r, dict)}

    def company(self, symbol: str) -> str:
        """The company's name: the screener tables / SIP candidates, else the SEC ticker list."""
        name = self.get(symbol).get('company')
        if name:
            return name
        if getattr(self, '_sec', None) is None:
            self._sec = self.sec_names()
        return self._sec.get(symbol.upper(), '')

    def load(self) -> None:
        files = self.files()
        sources = [(f, os.path.getmtime(f)) for f in files]
        self._loaded = self.clock()
        if sources == self._sources:
            return
        facts = {}
        for f in files:                     # later files win: the cache, then SIP, then the screener tables
            if f.endswith('.json'):
                try:
                    with open(f, encoding='utf-8') as handle:
                        for sym, rec in (json.load(handle).get('symbols') or {}).items():
                            facts.setdefault(sym.upper(), {}).update(rec)
                except (OSError, ValueError, AttributeError):
                    continue
                continue
            try:
                with open(f, newline='', encoding='utf-8') as handle:
                    for row in csv.DictReader(handle):
                        sym = (row.get('Ticker') or '').strip().upper()
                        if not sym:
                            continue
                        rec = facts.setdefault(sym, {})
                        for col, key in COLUMNS.items():
                            if col in row and row[col] not in (None, ''):
                                v = row[col].strip() if key in TEXT else number(row[col])
                                if v is not None and v != '':
                                    rec[key] = v
                        rec['_as_of'] = os.path.getmtime(f)
            except (OSError, csv.Error, UnicodeDecodeError):
                continue
        self._facts, self._sources = facts, sources

    def get(self, symbol: str) -> dict:
        if self._sources is None or self.clock() - self._loaded > self.reload_sec:
            self.load()
        return dict(self._facts.get(symbol.upper(), {}))

    def all(self) -> dict:
        if self._sources is None:
            self.load()
        return self._facts
