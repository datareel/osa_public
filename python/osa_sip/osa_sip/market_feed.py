# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The market bar feeder of the core engine (docs/automation/osa_core_engine.md): keeps the bars and per-ticker
inputs of the SIP symbols flowing to the C++ side.

Every poll (default 60 s):
  - symbols: the last SIP run's analyzed tickers (screeners/sip/reports/sip_candidates.csv), its movers
    (sip_movers_{pre,regular,post}.csv) plus
    $OSA_DATA/market/inputs/extra_symbols.txt and --symbols, then the fixed index funds
    (settings.market_index_symbols, default SPY QQQ SOXX; OSA_MARKET_INDEX_SYMBOLS=A,B | off; --index-symbols):
    their daily and intraday bars ride in the same bulk requests (no inputs are fetched for them);
  - bars: once a day per symbol the daily history (settings.history, final bars), then each poll the last few days
    (today's bar provisional) in bulk, through the same provider as the SIP run (Alpaca SIP first, Yahoo backup);
    a bar is written only when it changed, as a JSON line in $OSA_DATA/market/feed/<day>/bars.jsonl, which
    cpp/bin/osa_market --follow upserts into the DataReel bar store;
  - minute bars: settings.intraday_interval bars with extended hours (the whole settings.intraday_period on the
    first poll of a day, then today's), as "k":"m" lines in the same feed file (final once the bar's interval ended);
  - inputs: every --inputs-every seconds, and at once when a SIP run saved a newer Finviz profile table, the
    profile fields and news counts each symbol's analysis reads
    (engine.inputs_entry, the same caches and news stack as the SIP run; a ticker the profile table and the run's
    same-day info cache lack: the market reader's engine_info first, yfinance the backup, as osa_prod), written whole to
    $OSA_DATA/market/inputs/inputs.json, which the evaluators re-read when it changes.

SIGTERM / SIGINT stop it between steps (a bulk request in flight finishes first).
"""

from __future__ import annotations

import argparse
import datetime
import json
import logging
import os
import signal
import sys
import time
from pathlib import Path

import pandas as pd

from . import datacache, engine
from .catalysts import empty_catalysts, get_catalysts
from .config import Paths, Settings, default_data_dir

log = logging.getLogger('osa_market_feed')
ET = 'America/New_York'


class Stop(Exception):
    pass


class Feeder:
    def __init__(self, paths: Paths, provider, settings: Settings | None = None, extra: list[str] | None = None,
                 clock=time.time, recent_days: int = 5):
        self.paths, self.provider, self.settings = paths, provider, settings or Settings()
        self.extra = [s.strip().upper() for s in (extra or []) if s.strip()]
        self.clock = clock
        self.recent_days = recent_days
        self.root = paths.root / 'market'
        self.inputs_dir = self.root / 'inputs'
        self.state_path = self.root / 'feed' / 'state.json'
        self.stop = False
        self.written: dict = {}          # (symbol, day) -> (o, h, l, c, v, final) last written
        self.written_m: dict = {}        # (symbol, bar start UTC s) -> (o, h, l, c, v, final) last written
        self.minutes_day = None          # the day whose whole intraday period was fetched
        self.index = index_symbols(self.settings)
        self.index_only: set = set()     # index funds the SIP lists do not hold themselves (bars only, no inputs)
        self.state = self._load_state()

    # -- bookkeeping
    def _load_state(self) -> dict:
        try:
            return json.loads(self.state_path.read_text())
        except (OSError, ValueError):
            return {'backfilled': {}}

    def _save_state(self) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.state_path.with_suffix('.tmp')
        tmp.write_text(json.dumps(self.state, indent=1, sort_keys=True) + '\n')
        os.replace(tmp, self.state_path)

    def today(self) -> datetime.date:
        return pd.Timestamp(self.clock(), unit='s', tz='UTC').tz_convert(ET).date()

    def check(self) -> None:
        if self.stop:
            raise Stop()

    # -- symbols
    def symbols(self) -> list[str]:
        out = []
        cand = self.paths.reports / 'sip_candidates.csv'
        try:
            out += [str(t).strip().upper() for t in pd.read_csv(cand, usecols=['Ticker'])['Ticker'] if str(t).strip()]
        except (OSError, ValueError, KeyError):
            log.warning("no SIP candidates file %s yet", cand)
        for phase in ('pre', 'regular', 'post'):
            movers = self.paths.reports / f'sip_movers_{phase}.csv'
            try:
                out += [str(t).strip().upper() for t in pd.read_csv(movers, usecols=['Ticker'])['Ticker']
                        if str(t).strip()]
            except (OSError, ValueError, KeyError):
                pass
        try:
            out += [s.strip().upper() for s in (self.inputs_dir / 'extra_symbols.txt').read_text().split()
                    if s.strip() and not s.startswith('#')]
        except OSError:
            pass
        out += self.extra
        out = list(dict.fromkeys(out))
        self.index_only = {s for s in self.index if s not in out}
        return out + [s for s in self.index if s in self.index_only]   # last: the lists' chunks stay the same

    # -- bars
    def _feed_file(self) -> Path:
        d = self.root / 'feed' / self.today().isoformat()
        d.mkdir(parents=True, exist_ok=True)
        return d / 'bars.jsonl'

    def write_bars(self, frames: dict) -> int:
        """Appends the bars that changed since last written; returns how many."""
        today = self.today()
        lines = []
        for sym, df in frames.items():
            if df is None or df.empty:
                continue
            for ix, r in zip(df.index, df.itertuples()):
                day = ix.date() if hasattr(ix, 'date') else pd.Timestamp(ix).date()
                vals = (float(r.Open), float(r.High), float(r.Low), float(r.Close),
                        float(r.Volume) if r.Volume == r.Volume else 0.0)
                if any(v != v for v in vals[:4]):
                    continue
                final = day < today
                key = (sym, day.isoformat())
                if self.written.get(key) == vals + (final,):
                    continue
                self.written[key] = vals + (final,)
                lines.append(json.dumps({'k': 'd', 's': sym, 'd': day.isoformat(), 'o': vals[0], 'h': vals[1],
                                         'l': vals[2], 'c': vals[3], 'v': vals[4], 'f': 1 if final else 0}))
        if lines:
            with open(self._feed_file(), 'a') as handle:   # whole lines, one write: the reader never sees half a bar
                handle.write('\n'.join(lines) + '\n')
        return len(lines)

    def backfill(self, symbols: list[str]) -> int:
        """The daily history of every symbol not backfilled today (the store gets final bars)."""
        day = self.today().isoformat()
        todo = [s for s in symbols if self.state['backfilled'].get(s) != day]
        n = 0
        for i in range(0, len(todo), 200):
            self.check()
            chunk = todo[i:i + 200]
            frames = self.provider.history_many(chunk, period=self.settings.history, interval='1d')
            n += self.write_bars(frames)
            for s in chunk:
                if s in frames:
                    self.state['backfilled'][s] = day
            self._save_state()
        if todo:
            log.info("backfilled %d of %d symbols (%d bars)", sum(1 for s in todo if self.state['backfilled'].get(s) == day),
                     len(todo), n)
        return n

    def recent(self, symbols: list[str]) -> int:
        """The last few days of every symbol in bulk (today's bar provisional, yesterday's turns final)."""
        start = self.today() - datetime.timedelta(days=self.recent_days)
        n = 0
        for i in range(0, len(symbols), 200):
            self.check()
            frames = self.provider.history_many(symbols[i:i + 200], interval='1d', start=start.isoformat())
            n += self.write_bars(frames)
        return n

    def write_minutes(self, frames: dict, step_sec: int) -> int:
        """Appends the intraday bars that changed since last written ("k":"m", ts = bar start in UTC seconds; a bar
        is final once its interval has ended); returns how many."""
        now = self.clock()
        lines = []
        for sym, df in frames.items():
            if df is None or df.empty:
                continue
            for ix, r in zip(df.index, df.itertuples()):
                t = pd.Timestamp(ix)
                t = t.tz_localize(ET) if t.tzinfo is None else t
                ts = int(t.timestamp())
                vals = (float(r.Open), float(r.High), float(r.Low), float(r.Close),
                        float(r.Volume) if r.Volume == r.Volume else 0.0)
                if any(v != v for v in vals[:4]):
                    continue
                final = ts + step_sec <= now
                key = (sym, ts)
                if self.written_m.get(key) == vals + (final,):
                    continue
                self.written_m[key] = vals + (final,)
                lines.append(json.dumps({'k': 'm', 's': sym, 'ts': ts, 'o': vals[0], 'h': vals[1], 'l': vals[2],
                                         'c': vals[3], 'v': vals[4], 'f': 1 if final else 0}))
        if lines:
            with open(self._feed_file(), 'a') as handle:
                handle.write('\n'.join(lines) + '\n')
        return len(lines)

    def minutes(self, symbols: list[str]) -> int:
        """The intraday bars (settings.intraday_interval, extended hours) the day trade lists read: the whole
        settings.intraday_period on the first poll of a day, then from today on."""
        interval = self.settings.intraday_interval
        digits = ''.join(ch for ch in str(interval) if ch.isdigit())
        step = (int(digits) if digits else 5) * (3600 if str(interval).endswith('h') else 60)
        today = self.today()
        whole = self.minutes_day != today
        if whole:
            self.written_m = {k: v for k, v in self.written_m.items() if k[1] >= self.clock() - 10 * 86400}
        n = 0
        for i in range(0, len(symbols), 200):
            self.check()
            chunk = symbols[i:i + 200]
            if whole:
                frames = self.provider.history_many(chunk, period=self.settings.intraday_period, interval=interval,
                                                    prepost=True)
            else:
                frames = self.provider.history_many(chunk, interval=interval, start=today.isoformat(), prepost=True)
            n += self.write_minutes(frames, step)
        if whole:
            self.minutes_day = today
        return n

    # -- inputs
    def inputs(self, symbols: list[str]) -> int:
        """inputs.json: the profile fields and news counts of every symbol (the same caches as the SIP run)."""
        out, tz = {}, 'America/New_York'
        for sym in symbols:
            if sym in self.index_only:
                continue                 # an index fund is in the feed for its bars only
            self.check()
            ticker = self.provider.ticker(sym)
            try:
                info = ticker.info or {}
            except Exception as error:      # noqa: BLE001 - a missing profile leaves its fields out
                log.debug("%s profile unavailable: %s", sym, error)
                info = {}
            try:
                news, _ = get_catalysts(ticker, tz, self.settings.news_days, 0, log=log, analyst=False,
                                        calendar=False)
            except Exception as error:      # noqa: BLE001
                log.debug("%s news unavailable: %s", sym, error)
                news = empty_catalysts()
            out[sym] = engine.inputs_entry(info, news)
        self.inputs_dir.mkdir(parents=True, exist_ok=True)
        body = {'updated': datetime.datetime.now().isoformat(timespec='seconds'), 'symbols': out}
        tmp = self.inputs_dir / '.inputs.json.tmp'
        tmp.write_text(json.dumps(body, default=str) + '\n')
        os.replace(tmp, self.inputs_dir / 'inputs.json')
        return len(out)

    def profile_refreshed(self) -> bool:
        """True when the provider's Finviz profile tables were reloaded from a newer file (profile_source)."""
        from .profile_source import FinvizProfileProvider
        if not isinstance(self.provider, FinvizProfileProvider):
            return False
        try:
            if self.provider.refresh():
                log.info("newer Finviz profile table: inputs refreshed now")
                return True
        except Exception as error:      # noqa: BLE001 - the old tables stay
            log.warning("profile refresh failed: %s", error)
        return False

    # -- the loop
    def poll(self, with_inputs: bool) -> dict:
        syms = self.symbols()
        t = time.time()
        out = {'symbols': len(syms), 'backfill': self.backfill(syms), 'recent': self.recent(syms),
               'minutes': self.minutes(syms)}
        if with_inputs:
            out['inputs'] = self.inputs(syms)
        out['sec'] = round(time.time() - t, 1)
        return out

    def run(self, every: float, inputs_every: float, once: bool = False) -> None:
        last_inputs = 0.0
        while not self.stop:
            start = time.time()
            try:
                # a newer Finviz profile table (a SIP run saved one) refreshes the inputs at once, so the engine
                # scores with the profile the next run reads
                due = start - last_inputs >= inputs_every or self.profile_refreshed()
                out = self.poll(due)
                if due:
                    last_inputs = start
                log.info("poll: %s", out)
            except Stop:
                break
            except Exception:               # noqa: BLE001 - the feeder must keep going
                log.exception("poll failed")
            if once:
                break
            while not self.stop and time.time() - start < every:
                time.sleep(0.25)
        log.info("feeder stopped")


def index_symbols(settings: Settings) -> list[str]:
    """The index funds the store always keeps: OSA_MARKET_INDEX_SYMBOLS (A,B or off) else the setting."""
    env = os.environ.get('OSA_MARKET_INDEX_SYMBOLS')
    if env is not None:
        raw = [] if env.strip().lower() in ('', 'off', 'none', '0') else env.split(',')
    else:
        raw = list(getattr(settings, 'market_index_symbols', ()) or ())
    return list(dict.fromkeys(s.strip().upper() for s in raw if s and s.strip()))


def reader_info(provider) -> bool:
    """ticker.info as osa_prod's osa_market_feed info_of reads it: the market reader's `engine_info SYMBOL` first
    (Finviz Elite through the market reader, get_market_data/alpaca_reader.py), yfinance the backup (free data feeds: the other way round;
    market_reader.py). The Finviz profile row (profile_source finviz) and the SIP run's same-day info cache still come
    first (the wrappers above it). True when the provider's Yahoo side takes it (ReaderFirstYahoo)."""
    from get_market_data.alpaca.provider import ReaderFirstYahoo
    yahoo = provider if isinstance(provider, ReaderFirstYahoo) else getattr(provider, 'yahoo', None)
    if isinstance(yahoo, ReaderFirstYahoo):         # OSA_MARKET_DATA=yahoo: the provider; else AlpacaFirstProvider's
        yahoo.info_mode = 'engine_info'
        return True
    return False


def keep_info_cache_read_only(caching) -> None:
    """The feeder reads the SIP run's same-day info cache but never writes it (osa_market_feed: the engine_info
    answer has the engine's fields only; the run's cache keeps the whole info). News is cached as before."""
    put = caching.cache.put
    caching.cache.put = lambda kind, symbol, value: None if kind == 'info' else put(kind, symbol, value)


def make_provider(paths: Paths, settings: Settings):
    """The SIP run's provider stack (marketdata + disk cache + news stack), as cli.main builds it."""
    from .marketdata import make_provider as mp
    provider = mp(retries=settings.retries, wait=settings.retry_wait, request_delay=settings.request_delay)
    reader_info(provider)
    if datacache.cache_enabled():
        provider = datacache.CachingProvider(provider, datacache.cache_dir(paths))
        keep_info_cache_read_only(provider)
    from . import news_source
    provider = news_source.NewsStackProvider(      # OSA_SIP_NEWS=yahoo | off: no news (as PROD)
        provider, paths.root,
        cache=datacache.DiskCache(datacache.cache_dir(paths)) if datacache.cache_enabled() else None)
    from . import profile_source
    # the feeder only reads the profile tables the SIP runs save (refresh picks a newer one up): it never downloads
    # one (11/09 00:22:57: started without the Finviz token it ran the free script, exit 64, profile_state ok=false)
    return profile_source.wrap(provider, settings, paths, allow_download=False)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description='OSA core engine bar feeder (see docs/automation/osa_core_engine.md)')
    ap.add_argument('--data-dir', type=Path)
    ap.add_argument('--every', type=float, default=60, help='seconds between bar polls (default 60)')
    ap.add_argument('--inputs-every', type=float, default=900, help='seconds between input refreshes (default 900)')
    ap.add_argument('--symbols', default='', help='extra symbols, comma separated')
    ap.add_argument('--once', action='store_true', help='one poll (bars and inputs), then exit')
    ap.add_argument('--index-symbols', default=None,
                    help='index funds always kept in the store, comma separated, or off (default SPY,QQQ,SOXX)')
    ap.add_argument('--log-level', default='INFO')
    args = ap.parse_args(argv)
    logging.basicConfig(level=getattr(logging, args.log_level.upper(), logging.INFO),
                        format='%(asctime)s %(levelname)s %(name)s: %(message)s')
    paths = Paths(args.data_dir.expanduser() if args.data_dir else default_data_dir())
    settings = Settings()
    if args.index_symbols is not None:
        settings.market_index_symbols = tuple(
            () if args.index_symbols.strip().lower() in ('', 'off') else args.index_symbols.split(','))
    feeder = Feeder(paths, make_provider(paths, settings), settings, extra=args.symbols.split(','))

    def on_signal(*_):
        feeder.stop = True
    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)
    feeder.run(args.every, 0 if args.once else args.inputs_every, once=args.once)
    return 0


if __name__ == '__main__':
    sys.exit(main())
