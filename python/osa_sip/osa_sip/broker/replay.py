# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Trader replay: re-runs one past trading day through the real trader, cycle by cycle, so the validation
shows what the trader itself would have done (its sizing, caps, refusal gates, entry modes, exits, the
extended-hours sessions and the end of day flatten), not a fixed-share replay of the plan.

How a day is replayed:
  - one Trader run every 5 minutes at the cron times, each a new Trader as cron runs it, with the
    mode's own settings: a cycle 4:00-19:50, the scheduled flatten at 15:55 and 19:55
  - the lists it reads are the archived SIP runs (blended and per session) that were already WRITTEN
    at that cycle's time (the archived file's modification time, else its run stamp + 5 minutes)
  - its bars are the day's real 5 minute bars (regular + extended) cut to the bars that had closed
  - orders fill against the bars from the cycle that placed them on (ReplayBroker): a buy limit once
    the low trades under it, a sell limit once the high trades over it (a touch alone is no fill: the
    queue ahead may take it), a stop when the low reaches it, a market order at the bar's open; a bar that touches both legs of an OCO pair counts as the stop (pessimistic).
    Outside 9:30-16:00 only session-ALL limit orders fill, as at the broker, and pessimistically
    (ext_fill_price: no fills on wicks, stop and flatten sells a bar late). A limit order priced more
    than PRICE_BAND_PCT through the last price (a sell far under it, a buy far over it) is rejected the
    way the broker rejects it (OPENAPI_ORDER_RISK_RULE_PRICE_AGGRESSIVE), so the trader handles it as it
    does in the paper account: a refused order is a per-ticker 'reject' that never counts toward the kill
    switch's error streak (only a reject storm on several tickers trips it).
  - the AGBRF goal history comes from the mode's real ledgers of the days before

Everything is written to a scratch trading folder: the real ledgers, kill switches and locks are only
read. A day the mode did not trade from the start (a kill switch cleared during the day) can be
replayed from that time with active_from. Differences that remain against the paper account: other
broker rejections and errors, partial fills and queue position, and fills inside a bar.
"""

from __future__ import annotations

import datetime
import json
import logging
import re
import shutil
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

import pandas as pd

from . import report, risk
from .ledger import Ledger
from .settings import TradePaths, TradeSettings
from .trader import Trader
from .base import BrokerError, DryRunBroker, _f

log = logging.getLogger('osa_sip.broker.replay')

MARKET_TZ = 'America/New_York'
BAR = datetime.timedelta(minutes=5)
CYCLE_SECOND = 10                      # cron starts the cycle on the minute; it runs a few seconds later
WRITE_LAG = datetime.timedelta(minutes=5)   # a list without a usable file time counts as written 5 min in
PRICE_BAND_PCT = 10.0                  # the broker's "order price is too deviated" rule (assumed band)
LIST_RE = re.compile(r'^sip_daytrade_top10(?:_(pre|regular|post))?_(\d{8})_(\d{6})\.csv$')


FLATTEN_TIMES = (datetime.time(15, 55), datetime.time(19, 55))   # the cron flatten --scheduled lines (normal day)


def close_minute(day: datetime.date) -> int:
    """The day's regular close minute: 960, or the early close (780 on 11/27; PROD replay.h 11/20)."""
    from .. import market_calendar
    return market_calendar.close_minute(day)


def _hm(m: int) -> datetime.time:
    return datetime.time(m // 60, m % 60)


def flatten_times(day: datetime.date) -> tuple:
    """The scheduled flattens of the day: close - 5 and extended end - 5 (15:55 / 19:55, or 12:55 / 16:55 after a
    13:00 close)."""
    cm = close_minute(day)
    return (_hm(cm - 5), _hm(cm + 240 - 5))


def cycle_times(day: datetime.date) -> list[datetime.datetime]:
    """The cron run times of the day (US Eastern, naive): every 5 minutes 4:00 to 5 minutes before the extended
    end (19:55, or 16:55 after a 13:00 close)."""
    t = datetime.datetime.combine(day, datetime.time(4, 0)).replace(second=CYCLE_SECOND)
    end = datetime.datetime.combine(day, _hm(close_minute(day) + 240 - 5)).replace(second=CYCLE_SECOND)
    out = []
    while t <= end:
        out.append(t)
        t += BAR
    return out


def _eastern(bars: pd.DataFrame) -> pd.DataFrame:
    """The bars with a tz-naive US Eastern index, sorted."""
    if bars is None or bars.empty:
        return pd.DataFrame()
    idx = pd.DatetimeIndex(bars.index)
    idx = idx.tz_convert(MARKET_TZ).tz_localize(None) if idx.tz is not None else idx
    return bars.set_axis(idx).sort_index()


class BarStore:
    """Each symbol's bars, loaded once, served cut to the bars that had closed at the replay time."""

    def __init__(self, fetch, day: datetime.date, lookback_days: int = 21):
        self.fetch, self.day = fetch, day
        self.first = pd.Timestamp(day - datetime.timedelta(days=lookback_days))
        self.end = pd.Timestamp(day + datetime.timedelta(days=1))
        self.bars: dict = {}
        self.missing: set = set()

    def full(self, symbol: str) -> pd.DataFrame:
        if symbol not in self.bars:
            try:
                bars = _eastern(self.fetch(symbol))
            except Exception as error:
                log.warning("%s: no bars for the replay (%s)", symbol, error)
                bars = pd.DataFrame()
            if not bars.empty:
                bars = bars[(bars.index >= self.first) & (bars.index < self.end)]
            if bars.empty:
                self.missing.add(symbol)
            self.bars[symbol] = bars
        return self.bars[symbol]

    def until(self, symbol: str, now: datetime.datetime) -> pd.DataFrame:
        """The bars that had closed by `now` (start + 5 minutes <= now)."""
        bars = self.full(symbol)
        if bars.empty:
            return bars
        return bars.iloc[:bars.index.searchsorted(pd.Timestamp(now) - BAR, side='right')]

    def between(self, symbol: str, start: datetime.datetime, end: datetime.datetime) -> pd.DataFrame:
        """The bars that start in [start, end), both rounded down to the bar: a cycle a few seconds after
        9:35 and the next one at 9:40 give the 9:35 bar."""
        bars = self.full(symbol)
        if bars.empty:
            return bars
        first, last = pd.Timestamp(start).floor('5min'), pd.Timestamp(end).floor('5min')
        return bars.iloc[bars.index.searchsorted(first, side='left'):bars.index.searchsorted(last, side='left')]

    def loader(self, now: datetime.datetime):
        return lambda symbol: self.until(symbol, now)


class ReplayBroker(DryRunBroker):
    """
    The dry-run broker, filled from the bars instead of the cycle's last price: advance() walks the bars
    between two cycles over the orders that were working, in time order.
    """

    def __init__(self, cash: float, price_band_pct: float = PRICE_BAND_PCT, honest_ext: bool = True):
        super().__init__(cash)
        self.price_band_pct = price_band_pct
        self.honest_ext = honest_ext        # pessimistic pre-market / after-hours fills (ext_fill_price)

    def place(self, orders: list[dict], combo_id: str | None = None) -> dict:
        for o in orders:
            reason = price_rejection(o, self.prices.get(o['symbol']), self.price_band_pct)
            if reason:
                raise BrokerError(f"place: {reason}", 417, 'OPENAPI_ORDER_RISK_RULE_PRICE_AGGRESSIVE')
        return super().place(orders, combo_id)

    def _match(self) -> None:          # fills only happen in advance(), never on a status query
        pass

    def advance(self, store: BarStore, start: datetime.datetime, end: datetime.datetime) -> None:
        working = [o for o in self.orders.values() if o['status'] == 'SUBMITTED']
        for symbol in sorted({o['symbol'] for o in working}):
            for ts, bar in store.between(symbol, start, end).iterrows():
                mine = [o for o in self.orders.values() if o['symbol'] == symbol and o['status'] == 'SUBMITTED']
                if not mine:
                    break
                core = datetime.time(9, 30) <= ts.time() < _hm(close_minute(ts.date()))
                # stops first: a bar that reaches both legs of an OCO pair counts as the stop
                for o in sorted(mine, key=lambda o: o['order_type'] != 'STOP_LOSS'):
                    if o['status'] != 'SUBMITTED':
                        continue
                    if not core and self.honest_ext:
                        o['_ext_bars'] = o.get('_ext_bars', 0) + 1
                        price = ext_fill_price(o, bar, o['_ext_bars'])
                    else:
                        price = fill_price(o, bar, core)
                    if price is None:
                        continue
                    o.update(status='FILLED', filled_qty=float(o['quantity']), filled_price=round(price, 4))
                    if o.get('combo'):
                        for other in self.orders.values():
                            if other is not o and other.get('combo') == o['combo'] and other['status'] == 'SUBMITTED':
                                other['status'] = 'CANCELLED'


def price_rejection(order: dict, last: float | None, band_pct: float) -> str:
    """Why the broker would reject a limit order as priced too far through the last price, else ''."""
    limit = _f(order.get('limit_price'))
    if order.get('order_type') != 'LIMIT' or limit is None or not last or not band_pct:
        return ''
    if order['side'] == 'SELL' and limit < last * (1 - band_pct / 100):
        return f"{order['symbol']} sell limit {limit:.2f} is more than {band_pct:g}% under the last {last:.2f}"
    if order['side'] == 'BUY' and limit > last * (1 + band_pct / 100):
        return f"{order['symbol']} buy limit {limit:.2f} is more than {band_pct:g}% over the last {last:.2f}"
    return ''


def fill_price(order: dict, bar, core: bool) -> float | None:
    """The fill of one working order in one bar, or None. Outside 9:30-16:00 only session-ALL limits fill."""
    kind, side = order['order_type'], order['side']
    if not core and (kind != 'LIMIT' or order.get('support_trading_session', 'CORE') != 'ALL'):
        return None
    bopen, high, low = float(bar['Open']), float(bar['High']), float(bar['Low'])
    limit, stop = _f(order.get('limit_price')), _f(order.get('stop_price'))
    if kind == 'MARKET':
        return bopen
    if kind == 'LIMIT' and side == 'BUY' and limit is not None and low < limit:
        return min(limit, bopen)
    if kind == 'LIMIT' and side == 'SELL' and limit is not None and high > limit:
        return max(limit, bopen)
    if kind == 'STOP_LOSS' and stop is not None and low <= stop:
        return min(stop, bopen)
    return None


def urgent_sell(order: dict) -> bool:
    """A watched-stop sell (leg xs) or a flatten (fl): priced under the market to get out."""
    cid = order.get('client_order_id', '')
    return order['side'] == 'SELL' and ('xsv' in cid or 'flv' in cid)


def ext_fill_price(order: dict, bar, bars_seen: int) -> float | None:
    """
    Pre-market / after-hours fills, pessimistic, from the broker's paper fills of 10/26-10/29: a thin book
    fills where the market is, not on a wick.
      - a buy limit fills only when a bar OPENS at or under it, at the limit (no price improvement)
      - a target (sell limit) fills only when a bar opens at or over it, at the limit
      - a watched-stop or flatten sell fills on the bar after the one it went in on, at the lower of its
        limit and that bar's open (CLRO 10/27: limit 5.03, next open 4.70, paper 4.70; IOVA 10/29 14.65 /
        14.42 / 14.80; AXGN 10/28 42.08 / 43.45 / 42.25; GCTK 10/28 1.88 / 1.98 / 1.90; DIN 10/28 34.41 /
        34.76 / 34.60)
    bars_seen: the bars this order has been working in, this one included.
    """
    if order['order_type'] != 'LIMIT' or order.get('support_trading_session', 'CORE') != 'ALL':
        return None
    limit, bopen = _f(order.get('limit_price')), float(bar['Open'])
    if limit is None:
        return None
    if urgent_sell(order):
        return min(limit, bopen) if bars_seen >= 2 else None
    if order['side'] == 'BUY':
        return limit if bopen <= limit else None
    return limit if bopen >= limit else None


@dataclass
class ListVersion:
    phase: str                  # '' for the blended list, else pre / regular / post
    written: datetime.datetime
    path: Path


def list_versions(reports_dir: Path, day: datetime.date, days_before: int = 4) -> list[ListVersion]:
    """Every archived day trade list (blended and per session) of `day` and the days before, with the
    time it was written, oldest first. A copy in archive wins over the one in archive/history."""
    first = (day - datetime.timedelta(days=days_before)).strftime('%Y%m%d')
    last = day.strftime('%Y%m%d')
    found = {}
    for folder in (reports_dir / 'archive' / 'history', reports_dir / 'archive'):
        if not folder.is_dir():
            continue
        for path in folder.glob('sip_daytrade_top10_*.csv'):
            m = LIST_RE.match(path.name)
            if m and first <= m.group(2) <= last:
                found[path.name] = (m, path)
    out = []
    for m, path in found.values():
        stamp = datetime.datetime.strptime(m.group(2) + m.group(3), '%Y%m%d%H%M%S')
        try:
            mtime = datetime.datetime.fromtimestamp(path.stat().st_mtime)
        except OSError:
            mtime = None
        # the file time is the write time unless the file was copied or touched later
        written = mtime if mtime and stamp <= mtime <= stamp + datetime.timedelta(hours=1) else stamp + WRITE_LAG
        out.append(ListVersion(m.group(1) or '', written, path))
    return sorted(out, key=lambda v: v.written)


def stage_lists(versions: list[ListVersion], tpaths: TradePaths, now: datetime.datetime, staged: dict) -> None:
    """Put the lists the trader would have seen at `now` where it reads them (scratch folder). staged
    remembers what is in place, so a list is only copied when a newer one was written."""
    current = {}
    for v in versions:
        if v.written <= now:
            current[v.phase] = v
    for phase in ('', 'pre', 'regular', 'post'):
        target = tpaths.plan_file() if not phase else tpaths.session_plan_file(phase)
        v = current.get(phase)
        if v is None:
            target.unlink(missing_ok=True)
            staged.pop(phase, None)
        elif staged.get(phase) != v.path:
            shutil.copyfile(_present(v.path), target)
            staged[phase] = v.path


def _present(path) -> Path:
    """The list file where it is now: a SIP run's prune_runs moves an archived list to archive/history while a
    replay reads the archive (11/04 16:40: FileNotFoundError on sip_daytrade_top10_20261104_080013.csv)."""
    path = Path(path)
    if path.exists():
        return path
    moved = path.parent / 'history' / path.name
    return moved if moved.exists() else path


@dataclass
class ReplayResult:
    day: datetime.date
    trades: list = field(default_factory=list)      # report.day_trades rows
    total: dict = field(default_factory=dict)
    refused: dict = field(default_factory=dict)     # ticker -> last refusal reason
    unfilled: set = field(default_factory=set)      # tickers whose entry buys went in but never filled
    missing: list = field(default_factory=list)     # tickers without bars
    cycles: int = 0
    start_cash: float | None = None
    settings_file: str = ''
    lists: int = 0
    ledger_file: Path | None = None


def replay_day(data_dir: Path, day: datetime.date, fetch, mode: str = 'paper',
               settings: TradeSettings | None = None, work_dir: Path | None = None,
               active_from: datetime.time | None = None, honest_ext: bool = True) -> ReplayResult:
    """
    Replays `day` through the trader. data_dir is $OSA_DATA (read only: archived lists, the mode's
    settings and past ledgers); fetch(symbol) returns 5 minute bars with extended hours covering the
    day and the days before it. The replay ledger is kept in work_dir (a temporary folder when None).
    honest_ext: pessimistic pre-market / after-hours fills (ext_fill_price); False: the regular-hours rules.
    active_from: the first cycle that runs (the cycles before it do nothing, as with the kill switch on).
    """
    real = TradePaths(Path(data_dir))
    if settings is None:
        settings = TradeSettings.load_for_mode(real, mode)
    result = ReplayResult(day=day, settings_file=str(real.settings_source(mode)))
    versions = list_versions(Path(data_dir) / 'screeners' / 'sip' / 'reports', day)
    result.lists = sum(1 for v in versions if v.written.date() == day)
    if not any(v.written.date() == day for v in versions):
        log.warning("trader replay %s: no archived day trade lists for the day", day)
        return result

    own_tmp = work_dir is None
    work = Path(tempfile.mkdtemp(prefix='osa_sip_replay_')) if own_tmp else Path(work_dir)
    try:
        tpaths = TradePaths(work)
        tpaths.create(mode)
        tpaths.plan_file().parent.mkdir(parents=True, exist_ok=True)
        validation = Path(data_dir) / 'screeners' / 'sip' / 'validation'
        if validation.is_dir() and not (work / 'screeners' / 'sip' / 'validation').exists():
            (work / 'screeners' / 'sip' / 'validation').symlink_to(validation)   # position_slots reads it
        # the days before, for the AGBRF goal history (read from the real ledgers, copied)
        for past in sorted(real.mode_dir(mode).glob('*.jsonl')):
            try:
                if datetime.date.fromisoformat(past.stem) < day:
                    shutil.copyfile(past, tpaths.mode_dir(mode) / past.name)
            except ValueError:
                continue
        result.start_cash = _start_cash(real.ledger_file(mode, day)) or settings.dry_run_cash
        broker = ReplayBroker(result.start_cash, honest_ext=honest_ext)
        store = BarStore(fetch, day)
        # the replay's own kill switch (scratch folder), blind to OSA_TRADING_DISABLED in the environment
        kill = risk.KillSwitch(tpaths.mode_kill_file(mode), env={}, also=[tpaths.kill_file])

        broker_log = logging.getLogger('osa_sip.broker')
        level = broker_log.level
        broker_log.setLevel(logging.CRITICAL)   # its errors are in the replay ledger
        try:
            previous, staged = None, {}
            flattens = flatten_times(day)
            for now in cycle_times(day):
                if active_from and now.time() < active_from:
                    continue
                if previous is not None:
                    broker.advance(store, previous, now)
                stage_lists(versions, tpaths, now, staged)
                trader = Trader(mode, settings, tpaths, broker, tpaths.plan_file(), bars_loader=store.loader(now),
                                clock=lambda now=now: now, kill=kill, sleep=lambda s: None, session_plans=True)
                if now.time().replace(second=0) in flattens:
                    trader.scheduled_flatten()
                else:
                    trader.cycle()
                result.cycles += 1
                previous = now
            # the bars after the last cycle (the flatten's fills), recorded as the next status sync would
            close = datetime.datetime.combine(day, datetime.time(20, 0))
            broker.advance(store, previous, close)
            trader = Trader(mode, settings, tpaths, broker, tpaths.plan_file(), clock=lambda: close, kill=kill,
                            sleep=lambda s: None)
            trader._sync()
        finally:
            broker_log.setLevel(level)

        ledger = Ledger(tpaths.ledger_file(mode, day))
        daily_goal, _ = report.goals(settings)
        result.trades, result.total = report.day_trades(day, ledger, daily_goal)
        mark_open(result, store, datetime.datetime.combine(day, datetime.time(20, 0)),
                  {t: h.shares for t, h in ledger.state().held().items()})
        result.refused = {r['ticker']: r['reason'] for r in ledger.records if r['event'] == 'refused'}
        traded = {t['Ticker'] for t in result.trades}
        result.unfilled = {r['intent']['ticker'] for r in ledger.records if r['event'] == 'placed'
                           and r['intent'].get('purpose') == 'entry'} - traded
        result.missing = sorted(store.missing)
        if not own_tmp:
            result.ledger_file = tpaths.ledger_file(mode, day)
        return result
    finally:
        if own_tmp:
            shutil.rmtree(work, ignore_errors=True)


def mark_open(result: ReplayResult, store: BarStore, close: datetime.datetime, held: dict) -> None:
    """A position the replay still holds at the end (its flatten never filled) is marked at the last bar,
    so the day's net is not flattered by counting it at cost."""
    for t in result.trades:
        if t['Result'] != 'Open' or not held.get(t['Ticker']):
            continue
        bars = store.until(t['Ticker'], close + BAR)
        if bars.empty:
            continue
        last = float(bars['Close'].iloc[-1])
        t['Net'] = round(t['Net'] + held[t['Ticker']] * (last - t['Avg_Buy']), 2)
        t['Net_Pct'] = round(t['Net'] / t['Cost'], 5) if t['Cost'] else None
        t['Result'] = 'Open (marked at the last price)'
    result.total['Net'] = round(sum(t['Net'] for t in result.trades), 2)


def _start_cash(ledger_file: Path) -> float | None:
    """The settled cash the mode started the day with, from its real ledger."""
    try:
        for line in ledger_file.read_text(encoding='utf-8').splitlines():
            r = json.loads(line)
            if r.get('event') == 'start_of_day' and r.get('settled_cash'):
                return float(r['settled_cash'])
    except (OSError, ValueError):
        pass
    return None
