# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The trader cycle: read the day trade plan, refresh the trend reads, sync our orders, place exits for what
we hold, enter new positions inside the entry window, and flatten at the end of the day.

Extended hours (settings.extended_hours, off by default): the day runs 4:00-20:00 ET in three sessions,
each traded from its own list (sip_daytrade_top10_pre / _regular / _post.csv) the way it trades:
  pre-market 4:00-9:30, after hours 16:00-20:00
      buys only inside the stock's learned low window for that session, at ext_size_factor of the
      regular size; every order is a LIMIT with support_trading_session ALL (Webull takes no market
      or stop order outside 9:30-16:00, and a resting stop would not trigger), so exits are limit
      sells at the targets and the stop is WATCHED: once the last price is at or under it, the
      targets are cancelled and a limit sell goes in ext_stop_slippage_pct under the last price
  regular 9:30-16:00
      as without extended hours: OCO target + stop pairs
  Positions carry across 9:30 and 16:00: at each boundary the exits are cancelled and re-placed in
  the new session's style, keeping the plan levels recorded at entry and any stop moved to cost.
  The day's flatten moves to ext_flatten_at (19:50), as limit sells from a sane price (broker/flatten_price.py:
  a fresh quote or last trade, a bid only inside a band) re-priced on a ladder to a final marketable limit by
  19:58:30; what is still held after it is an overnight carry (broker/carry.py), adopted and sold the next day.

One cycle runs per cron call (every 5 minutes). All state lives in the day's ledger, so a crash or a
re-run picks up where it left off, and the deterministic client_order_ids stop duplicate orders.
"""

from __future__ import annotations

import contextlib
import dataclasses
import datetime
import json
import logging
import os
import re
import time
from pathlib import Path

import pandas as pd

from .. import bar_cache, intraday, market_calendar, techcheck, tox_flags, toxicity
from . import agbrf, conditions, human, news_book, news_stop, plan_rules, planner, pre_buy, risk, runner, strategy
from . import carry, cone_gate, explosive, flatten_price, leveraged, order_guard
from . import macro_gate
from . import tradable as tradable_mod
from . import low_bounce as bounce_mod
from . import candles as candles_mod
from . import china_timing as china_mod
from . import personal_quota as quota_mod
from . import news_slots as news_slots_mod
from .ledger import OPEN_STATUSES, Ledger, LedgerWriteError, reject_key  # noqa: F401 - LedgerWriteError re-exported
from .settings import TradePaths, TradeSettings, pre_vwap_mode
from .strategy import num, px, tick
from ..regression.apply import TraderCorrections, trader_corrections
try:                                       # the candlestick patterns (osa_sip/patterns): optional, pattern_mode only
    from ..patterns import signal as pattern_signal_mod
except Exception:                          # noqa: BLE001 - missing or broken: pattern_mode does nothing
    pattern_signal_mod = None
from .base import AUTH, CANCEL_REFUSED_CODE, INFRA, RATE, REJECT, BrokerError, preview_orders

log = logging.getLogger('osa_sip.broker')

# The plan levels kept with the position, so exits still work if the ticker drops off a later top 10
# HTTP 429s that keep coming: RATE_WARN_COUNT or more within RATE_WARN_MINUTES log one rate_warning
RATE_WARN_MINUTES = 15
RATE_WARN_COUNT = 5
LEVEL_KEYS = ('Buy_Start', 'Add_Price', 'Stop_Exit', 'Sell_Target_1', 'Sell_Target_2', 'Reward_Risk', 'Direction',
              'Exit_Plan', 'Trail_Cap', 'Align_Bypass')        # Exit_Plan: explosive.RUNNER | PARTIAL (the trailed exits), else None
# The pattern timeframes on the cache's true 1 minute bars (2m and 5m aggregated from them, no extra fetch; personal
# 11/02 "one minute or 2 minute chart": WETO's shooting star was a 5 minute one). A timeframe without allowlist rows
# (2m) gives verdict UNTESTED / NEUTRAL, never EDGE.
CACHE_TFS = ('1m', '2m', '5m')
RUNNER_HOD = 'runner_hod'                  # the Model of a runner HOD break (broker/runner.py hod_levels)
VWAP_HOLD = 'List runner VWAP hold'      # the Entry_State of a pre-market runner VWAP hold (runner.vwap_hold)
READ_KEYS = ('Entry_Style', 'Intraday_Trend', 'Selloff_Type', 'Peak_Broken', 'Higher_Low', 'Entry_State',
             'Intraday_Last')


def read_plan(path) -> list[dict]:
    """The day trade top 10 rows, best first, or [] when the file is missing or unreadable."""
    try:
        df = pd.read_csv(path)
    except (OSError, ValueError):
        return []
    if 'Ticker' not in df.columns:
        return []
    if 'DT_Rank' in df.columns:
        df = df.sort_values('DT_Rank')
    rows = df.to_dict('records')
    for r in rows:
        r['Ticker'] = str(r['Ticker']).strip().upper()
    return rows


# Webull's refusal of a sell stop at or above the market price (the price is already through the stop)
STOP_THROUGH_CODE = 'STOP_PRICE_MUST_BE_LESS_THAN_MARKET_PRICE'
# the protective exits placed when the target + stop pair fails (_protect): a plain stop, a plain target
PROTECT_LEGS = ('ps', 'pt')

def _utc(value) -> datetime.datetime | None:
    """An ISO time string (a news item's UTC 'time') as an aware UTC datetime, else None."""
    try:
        t = datetime.datetime.fromisoformat(str(value).replace('Z', '+00:00'))
    except (TypeError, ValueError):
        return None
    return (t if t.tzinfo else t.replace(tzinfo=datetime.timezone.utc)).astimezone(datetime.timezone.utc)


def _ago(minutes: float) -> str:
    """Elapsed minutes as 'XmYYs', the seconds rounded down, so a time under the limit never reads as the limit
    (11/05 NTCL: "resumed 5.0 min ago (halt_guard_resume_min 5)" was 4.97 min)."""
    sec = int(max(0.0, float(minutes)) * 60)
    return f"{sec // 60}m{sec % 60:02d}s"


def _resume_time(item: dict) -> datetime.datetime | None:
    """The resumption time of a nasdaq_halts item (extra.resumed, else the title's 'resumed MM/DD/YYYY HH:MM:SS ET'),
    naive US Eastern; None when it has none or it cannot be read."""
    text = str((item.get('extra') or {}).get('resumed') or item.get('resumed') or '')
    if not text:
        m = re.search(r'resumed (\S+ \S+) ET', str(item.get('title', '')))
        text = m.group(1) if m else ''
    for fmt in ('%m/%d/%Y %H:%M:%S', '%m/%d/%Y %H:%M', '%Y-%m-%d %H:%M:%S', '%Y-%m-%d %H:%M'):
        try:
            return datetime.datetime.strptime(text.strip(), fmt)
        except ValueError:
            continue
    return None


def halt_order(items: list) -> list:
    """Halt items newest first; items with the same time (11/04 ARRY: 'halted (T1 news pending)', 'halted (T2 news
    released)' and 'halted (T3 ...), resumed 07:30' all at 11:55Z) put the one with a resumption first (the latest
    resumption first among those), so a resumed halt never reads as open."""
    def key(i):
        title = str(i.get('title', ''))
        resumed = 'resumed' in title
        when = _resume_time(i) if resumed else None
        return (str(i.get('time') or ''), resumed, when is not None, when or datetime.datetime.min)
    return sorted(items, key=key, reverse=True)


def _step_of(reason: str) -> int:
    """The pre-buy step a refusal came from: 1 toxicity, 2 the 4-chart grid, 3 the path's own rules."""
    r = str(reason or '')
    return 1 if r.startswith('step1 ') else 2 if r.startswith(('step2 ', 'override block')) else 3


def _flags_in(why: str) -> list:
    """The toxicity flag names in a step 1 / gate reason ('hard flags a, b (...)', 'distressed_post_spike_lock (...)',
    'china_small_cap: ...', 'toxicity 70 hard flags: atm 2026-..', 'toxicity 70 at or over 60', 'session only ...')."""
    import re
    w = str(why or '')
    m = re.match(r'hard flags ([\w, ]+)', w)
    if m:
        return [x.strip() for x in m.group(1).split(',') if x.strip()]
    for name in ('distressed_post_spike_lock', 'china_small_cap'):
        if w.startswith(name):
            return [name]
    if 'hard flags:' in w:
        return [p.strip().split(' ')[0] for p in w.split('hard flags:', 1)[1].split(';') if p.strip()]
    if w.startswith('session only'):
        return ['session_only']
    m = re.match(r'toxicity (\S+)', w)
    return [f"toxicity {m.group(1)}"] if m else ([w.split(':')[0]] if w else [])


# place_unknown (PROD trader_core.inc 11/20): a place that failed on a timeout / network / 5xx may be at the broker
# anyway. 'not found' becomes final only this many seconds after the failed place (the broker may not list it yet),
# and an exit pair's protective stop is deferred only while such a place is younger than this.
PLACE_UNKNOWN_WAIT_SEC = 900
# the flatten: a still-working exit sell of a held ticker is cancelled again for up to this many 2 s rounds (20 s)
FLATTEN_RECANCEL_ROUNDS = 10


class Trader:
    def __init__(self, mode: str, settings: TradeSettings, paths: TradePaths, broker, plan_file,
                 bars_loader=None, clock=None, kill=None, throttle: float = 0.0, sleep=time.sleep,
                 session_plans: bool = False, alert=None, sip_quotes=None, bars1m=None):
        self.mode, self.settings, self.paths, self.broker = mode, settings, paths, broker
        self.alert = alert                      # (mode, subject, text) -> None; None: default_alert (paper / live only)
        self._flat_steps: dict = {}             # flatten client_order_id -> its ladder step
        # symbols -> {symbol: {'price', 'time'}}: the Alpaca SIP last trades that confirm an extreme drop (data, never
        # a broker call); None: default_sip_quotes in paper / live, nothing in dry run / virtual / the tests
        self.bars1m = bars1m                    # symbol -> 1 minute bars with volume (None: the shared bar cache)
        self.sip_quotes = sip_quotes if sip_quotes is not None else (
            default_sip_quotes if mode in ('paper', 'live') else None)
        self._stale_logged: set = set()         # tickers whose stale flatten price was logged as an ERROR
        try:                                    # the module limits from the trade settings (prebuy_*, news slots)
            from . import news_slots, pre_buy as _pb
            _pb.configure(settings)
            news_slots.FLOOR_SHARES = float(getattr(settings, 'news_slot_floor_shares', 2000.0))
        except Exception:                       # noqa: BLE001 - the defaults stay
            pass
        self.plan_file = plan_file
        self._candle_passed = set()             # tickers the gate passed only on the candles (pattern_mode)
        self._pattern_warned = set()            # (ticker, pattern, tf, time) exit warnings already acted on
        self._vwap_warned = set()               # tickers whose pre-market VWAP hold check failed this cycle
        self.session_plans = session_plans      # with extended hours: trade the current session's own list
        self.bars_loader = bars_loader          # symbol -> 5 minute bars (regular + extended), or None
        self.clock = clock                      # -> naive datetime in US Eastern
        self.now = clock()
        if bars_loader is not None and self._cache_mode() == 'all':     # the shared cache first (bar_cache.py)
            self.bars_loader = self._cache_first(bars_loader)
        self.day = self.now.date()
        # an early close day (market_calendar.py, 13:00 close): every HH:MM setting keyed to the 16:00 close or the
        # 20:00 extended end moves (entry_end 12:30, flatten_at 12:55, post_entry_* 13:05-16:00, ext_flatten_at 16:55)
        self.settings = settings = market_calendar.shift_settings(settings, self.day)
        self.SESSION_ENDS = {k: market_calendar.shift_for(self.day, v) for k, v in type(self).SESSION_ENDS.items()}
        self.phase = risk.session_of(self.now)  # pre / regular / post / None
        self.ledger = Ledger(paths.ledger_file(mode, self.day), clock=clock)
        self.kill = kill or risk.KillSwitch(paths.mode_kill_file(mode), also=[paths.kill_file])
        self.news_kill = news_book.news_kill(paths, mode)     # the news book's own (broker/news_book.py)
        # the broker-layer order guard (order_guard.py): the mode's rolling order-rate counter, every process
        self.order_rate = order_guard.OrderRate(paths.mode_dir(mode), settings, mode, clock)
        self.throttle = throttle                # seconds between order queries (Webull: 2 per 2 s)
        self.sleep = sleep
        self._goal_history = None               # AGBRF history of the past days, read once per run
        self._infra_seen = False                # an infrastructure error this cycle (the streak counts it once)
        # a held ticker the flatten could not sell (its exit sell still working after the re-cancels): the run
        # exits 3 and the trader manager runs the flatten again (PROD flatten_incomplete)
        self.flatten_incomplete = False
        self._in_fast = False                   # inside fast_pass (its errors never count)
        self._prices: dict = {}                 # the cycle's last prices
        self.corrections = TraderCorrections(source='not loaded')   # the SIP trader regression's (each _cycle)
        self.human = human.HumanControls(source='not loaded')         # the owner's controls (each cycle / pass)
        self._human_selling: set = set()        # tickers a human sell_now is selling (no new exits for them)
        # The Claude_AI core's agent decisions (cores/agent.py): only for a core whose core.json turns the agent
        # on; they reach the trader as the most careful of the owner's and the agent's controls
        self._base_settings = settings
        self._agent_cfg = None
        self._own_trades = None             # an ai_trader core: (agent cfg, root); it trades only its agent's plans
        self.agent_target1: dict = {}
        try:
            from ..cores import agent as core_agent, registry
            core = registry.resolve()
            cfg = core_agent.agent_config(core.manifest)
            if cfg.get('own_trades') and mode in ('virtual', 'dry_run', 'paper', 'live'):
                self._own_trades = (cfg, core.root)
            # an ai_trader core (agent.own_trades) runs its agent in paper too, and as the production core
            if cfg['enabled'] and ((not core.production and mode in ('virtual', 'dry_run')) or
                                   (cfg.get('own_trades') and mode in ('virtual', 'dry_run', 'paper', 'live'))):
                self._agent_cfg = (cfg, core.root)
        except Exception as error:      # noqa: BLE001 - no agent then; the trader's own rules stand
            log.warning("agent config: %s", error)

    # ---- the AI core's hard limits file (12/11 decision D2) ----

    def ai_live_hard_path(self) -> Path:
        return Path(self.paths.data_dir) / 'etc' / 'live_safety_limits.json'

    def ai_core_name(self) -> str:
        """The core root <data>/cores/<name>: its name, else 'main'."""
        d = Path(os.path.normpath(str(self.paths.data_dir)))
        return d.name if d.parent.name == 'cores' else 'main'

    def ai_live_entry_refusal(self) -> str:
        """'' unless this is LIVE and <data>/etc/live_safety_limits.json is missing or not a JSON object: then every
        entry of the ai_trader core is refused with the reason (core, file, how to create it); nothing is clamped.
        Only the entry path asks: exits, stops, cancels and closes never come here. Virtual / paper / dry_run: ''."""
        mode = 'live' if str(self.mode).startswith('live') else str(self.mode)     # live_preview: as live
        if mode != 'live':
            return ''
        hard = self.ai_live_hard_path()
        return risk.ai_live_entry_refusal(mode, True, self.ai_core_name(), str(hard), risk.ai_live_hard_state(hard))

    # ---- commands ----

    @property
    def extended(self) -> bool:
        """True in the pre-market or after hours (or outside 4-20): no stop or market orders then."""
        return self.phase != 'regular'

    def cycle(self) -> str:
        """One 5 minute cycle. Returns a one-line summary."""
        self._vwap_warned = set()
        reset = self.kill.auto_reset(self.now)
        if reset:
            self.ledger.append('kill_reset', reason=reset)
            log.warning("Kill switch cleared on its own at the session start: %s", reset)
        reset = self.news_kill.auto_reset(self.now)
        if reset:
            self.ledger.append('news_kill_reset', reason=reset, book='news')
            log.warning("News kill switch cleared on its own at the session start: %s", reset)
        if self.now.weekday() >= 5:
            return 'weekend: nothing to do'
        manage_end, flatten_at = risk.end_times(self.settings)
        if self.now.time() >= risk.hhmm(flatten_at):
            return self._day_end_flatten()
        if self.now.time() >= risk.hhmm(manage_end):
            return 'after the manage window: waiting for flatten'
        try:                                    # the previous day's overnight carry: adopted and sold first
            carried = self._carry_pass()
        except BrokerError as error:
            return self._broker_error(error)
        if carried:
            return carried
        if not self.settings.extended_hours and self.now.time() < risk.hhmm(self.settings.regular_start):
            return 'before the regular session: nothing to do (extended hours are off)'
        try:
            return self._cycle()
        except BrokerError as error:
            return self._broker_error(error)

    def fast_pass(self) -> str:
        """
        The trader manager's pass between cycles (every 30 s): for what is held or working only, fresh
        prices (Webull quotes, else bars), order status and fills, exits for new fills, the watched stop
        and the broken-setup cancel. No new entries and no trend refresh: the 5 minute cycle does those.
        Its broker errors are recorded but never count toward the kill switch streak (that would make
        the streak 10 times faster); an authentication failure still trips it.
        """
        if self.now.weekday() >= 5:
            return 'weekend: nothing to do'
        manage_end, _ = risk.end_times(self.settings)
        if self.now.time() >= risk.hhmm(manage_end):
            return 'fast: after the manage window'
        self._tradability().fetch = False      # the fast pass never waits on a tradability lookup (cache only)
        state = self.ledger.state()
        tickers = sorted(set(state.held()) | {o['ticker'] for o in state.open_orders()})
        if not tickers:
            return 'fast: nothing held or working'
        self._cache_refresh(tickers)
        self._infra_seen = False
        self._in_fast = True                    # its sync's lookup errors never count toward the streak
        try:
            rows = {r['Ticker']: r for r in self._todays_plan()}
            prices, source = self._fast_prices(rows, tickers)
            self._prices = prices
            if hasattr(self.broker, 'update_prices'):
                self.broker.update_prices(prices, self.now)
            if self._stop_pressing(rows, prices):
                with self._protect_priority():  # a stop is hit or selling: its fills and sell never give way
                    self._sync()
            else:
                self._sync()
            self._human_pass(prices, rows)
            self._manage_exits(rows, prices)
            self._macro_pass()
            self._cancel_broken_entries(rows, prices)
            self._depth_held()                  # shadow only, after the pass's work; never waits or raises
        except BrokerError as error:
            if error.error_class == RATE:
                self._rate_limited(error, source='fast')
                if error.code == 'RATE_BUDGET':
                    return "fast: rate budget low, gave way to the cycle (the next pass tries again)"
                return f"fast: broker busy (rate limited), the next pass tries again: {error}"
            self.ledger.append('error', message=str(error), status=error.status, code=error.code,
                               error_class=error.error_class, counts=False, source='fast')
            log.error("Broker error (fast pass): %s", error)
            if error.error_class == AUTH and not self.kill.tripped():
                self.trip(f"authentication failed: {error}", category=risk.AUTH)
            return f"fast: broker error: {error}"
        state = self.ledger.state()
        return (f"fast: holding {len(state.held())}, open orders {len(state.open_orders())} "
                f"(prices from {source})")

    def _stop_pressing(self, rows: dict, prices: dict) -> bool:
        """A held ticker is at or under its stop, or its stop-out sell is working: the fast pass then syncs at the
        cycle's rate budget priority (_protect_priority), so the order sync before the stop-out never gives way."""
        state = self.ledger.state()
        for ticker in state.held():
            if [o for o in state.open_orders(ticker, 'exit') if o['leg'] == 'xs']:
                return True
            last = prices.get(ticker)
            stop = state.stops.get(ticker) or num(self._levels(ticker, rows).get('Stop_Exit'))
            if last is not None and stop is not None and last <= stop:
                return True
        return False

    def _fast_prices(self, rows: dict, tickers: list) -> tuple[dict, str]:
        """Webull quotes where the account has them, bars for the rest (which also refresh the reads)."""
        prices = {}
        quotes = getattr(self.broker, 'quotes', None)
        if quotes is not None:
            try:
                prices = quotes(tickers) or {}
            except BrokerError as error:
                log.warning("quotes failed (%s): using bars", error)
        missing = [t for t in tickers if t not in prices]
        if missing:
            prices.update({k: v for k, v in self._refresh(rows, missing).items() if k in missing})
        source = ('Webull quotes' if not missing else 'bars' if len(missing) == len(tickers)
                  else 'Webull quotes and bars')
        return prices, source

    def scheduled_flatten(self) -> str:
        """The cron flatten lines (15:55 and 19:50): flatten only at the day's own flatten time, so the
        15:55 line leaves extended-hours positions alone and the 19:50 line is a no-op without them."""
        if self.now.weekday() >= 5:
            return 'weekend: nothing to do'
        _, flatten_at = risk.end_times(self.settings)
        due = datetime.datetime.combine(self.day, risk.hhmm(flatten_at)) - datetime.timedelta(minutes=2)
        if self.now < due:
            return (f"scheduled flatten: not yet, the flatten is at {flatten_at} "
                    f"(extended hours {'on' if self.settings.extended_hours else 'off'})")
        return self._day_end_flatten()

    def _day_end_flatten(self) -> str:
        state = self.ledger.state()
        if state.flattened and not state.held() and not state.open_orders():
            return 'flattened for the day: nothing held or working'
        if state.flattened and self.now.time() >= datetime.time(19, 59) and self.extended:
            # the last minute / the first cycle after 20:00: the flatten sells expire at 20:00, so what is still
            # held now is carried overnight (an alarm, the carry file; the next day adopts it)
            try:
                snap = self._carry_check('after 20:00' if self.now.time() >= datetime.time(20, 0) else '19:59')
            except BrokerError as error:
                return self._broker_error(error)
            if snap:
                return f"flattened for the day; OVERNIGHT CARRY: {carry.describe(snap)}"
        return self.flatten()

    def flatten(self, reason: str = 'end of day') -> str:
        """Cancel every open order we own, then sell what we hold: a market order in the regular session,
        a limit order just under the last price outside it. Never touches other positions. Its broker
        calls run at the rate budget's flatten priority, also when a cycle trips the kill switch with a
        flatten."""
        before = getattr(self.broker, 'priority', None)
        if before is not None:
            self.broker.priority = 'flatten'
        try:
            return self._flatten(reason)
        finally:
            if before is not None:
                self.broker.priority = before

    def _flat_sync(self) -> None:
        """A sync inside the flatten: a broker error is logged and the flatten goes on (an auth error ends it)."""
        try:
            self._sync()
        except BrokerError as error:
            if error.error_class == AUTH:
                raise
            log.warning("flatten: sync failed (%s): going on", error)

    def _flat_cancel(self, o: dict, reason: str) -> None:
        """One order's cancel inside the flatten: its error (an exit that just filled: 'order not found') never
        stops the flatten of every other ticker (PROD 11/20); an auth error still ends it."""
        try:
            self._cancel(o, reason)
        except BrokerError as error:
            if error.error_class == AUTH:
                raise
            log.warning("flatten: cancel of %s %s failed (%s): going on", o.get('ticker'), o.get('client_order_id'),
                        error)

    def _flatten(self, reason: str) -> str:
        try:
            self._reconcile_open_orders()       # a failover: flatten what the synced ledger missed too
            self._flat_sync()
            for o in list(self.ledger.state().open_orders()):
                if o['purpose'] != 'flatten':
                    self._flat_cancel(o, reason)
            for _ in range(5):                   # wait for the cancels before selling the same shares
                self._flat_sync()
                if not [o for o in self.ledger.state().open_orders() if o['purpose'] != 'flatten']:
                    break
                self.sleep(2)
            state = self.ledger.state()
            # a ticker whose exit sell still works after the cancels is never sold twice (both could fill and oversell a
            # cash account; PROD 11/20): its exits are cancelled again, up to 20 s more; once they end it is sold. One
            # still covered at the end makes the flatten incomplete (exit 3: the trader manager runs it again, an alert)

            def covered_now(st) -> set:
                return {o['ticker'] for o in st.open_orders() if o['purpose'] != 'flatten' and o.get('side') == 'SELL'}

            covered = covered_now(state)
            for rnd in range(FLATTEN_RECANCEL_ROUNDS):
                if not covered & set(state.held()):
                    break
                if rnd % 5 == 0:
                    for o in [o for o in state.open_orders() if o['purpose'] != 'flatten' and o.get('side') == 'SELL'
                              and o['ticker'] in state.held()]:
                        self._flat_cancel(o, reason)
                self.sleep(2)
                self._flat_sync()
                state = self.ledger.state()
                covered = covered_now(state)
            held = state.held()
            skipped = sorted(t for t in held if t in covered)
            if skipped:
                self.flatten_incomplete = True
                log.error("flatten: an exit sell is still working for %s after 20 s of cancels: not sold now "
                          "(incomplete)", ', '.join(skipped))
                self._alert(f"OSA {self.mode}: flatten incomplete",
                            f"{self.day}: an exit sell is still working for {json.dumps(skipped)}; the flatten runs again")
            sold, working = self._sell_flatten({t: h for t, h in held.items() if t not in covered}, state, reason)
            self.ledger.append('flattened', reason=reason, sold=sold,
                               **({'exit_still_working': skipped} if skipped else {}))
            wait = until = None
            if reason == 'end of day' and self.extended and self.settings.ext_flatten_reprice:
                # the day's last flatten (19:50): the ladder runs to the final limit (19:58:30) and the sells get
                # 30 s more; the carry check then runs in this same child (~19:59), no later cycle is needed
                until = (self._final_due(self.now) + datetime.timedelta(seconds=30) - self.now).total_seconds()
                wait = int(min(max(self.settings.flatten_fill_wait, until), self.settings.ext_flatten_wait_max))
                # by the wall clock from the process start: the child ends inside the manager's 660 s
                until = self.now + datetime.timedelta(seconds=int(self.settings.ext_flatten_wait_max))
            unfilled = self._wait_for_flatten(wait, until)
            if reason == 'end of day':
                self._carry_check('after the flatten')
            if sold:
                head = ', '.join(sold)
            elif working:                       # 11/12: 'nothing held' while NTHI / MTRI flatten sells still worked
                head = f"nothing new to sell; still working: {', '.join(working)}"
            else:
                head = 'nothing held'
            return f"flatten ({reason}): " + head + \
                (f"; not filled yet: {', '.join(unfilled)}" if unfilled else '')
        except BrokerError as error:
            return self._broker_error(error)

    def _sell_flatten(self, held: dict, state, reason: str, limit_always: bool = False) -> tuple[list, list]:
        """Place the flatten sells of `held` (ticker -> Holding): a market order in the regular session, outside it a
        limit from the sane price (broker/flatten_price.py, ladder step 0). limit_always (an adopted carry): in the
        regular session too, a marketable limit (the ladder's final price from a fresh quote), never a bare market
        order. (sold, still working) lines."""
        sold, working = [], []
        todo = {}
        for ticker, h in sorted(held.items()):
            if state.open_orders(ticker, 'flatten'):
                working.append(ticker)
                continue
            todo[ticker] = h
        limited = self.extended or limit_always
        fps = self._flatten_prices(todo) if limited and self.settings.ext_flatten_reprice else {}
        first = 0 if self.extended else len(self.settings.ext_flatten_ladder_pct or [0])    # the open: the final
        for ticker, h in todo.items():
            version = 1 + sum(1 for o in state.orders.values() if o['ticker'] == ticker and o['purpose'] == 'flatten')
            if limited:
                fp = fps.get(ticker)
                limit = flatten_price.ladder_price(fp, first, self.settings)[0] if fp is not None else None
                if limit:
                    intent = planner.flatten_intent(ticker, h.shares, self.day, version, limit=limit)
                    self.ledger.append('flatten_price', ticker=ticker, step=first, limit=limit, reason=reason,
                                       client_order_id=intent.client_order_id, **fp.record())
                elif self.settings.ext_flatten_reprice:     # no price at all (not even the cost): never a blind limit
                    msg = f"{ticker}: no price for the flatten at all: nothing placed, sell it by hand"
                    log.error(msg)
                    self.ledger.append('flatten_no_price', ticker=ticker, shares=h.shares, reason=reason)
                    self._alert(f"OSA {self.mode}: flatten has no price for {ticker}", msg)
                    continue
                else:
                    intent = planner.flatten_intent(ticker, h.shares, self.day, version, self._last_price(ticker, h),
                                                    self.settings.ext_flatten_slippage_pct)
            else:
                intent = planner.flatten_intent(ticker, h.shares, self.day, version)
            if self._guard(ticker, self._place, [intent], preview=False):
                sold.append(f"{ticker} {h.shares}")
                if self._tox_info():        # the flatten of a flagged loser: its toxic_loss_exit line
                    self._guard(ticker, self._toxic_loss_due, ticker, h, self._last_price(ticker, h), 'flatten')
        return sold, working

    def _wait_for_flatten(self, wait: int | None = None, until: datetime.datetime | None = None) -> list[str]:
        """Sync the flatten sells until they are done or settings.flatten_fill_wait seconds pass, so their
        fills are in the ledger: after the 19:50 flatten no cycle runs to record them. A limit flatten is re-priced
        on the ladder meanwhile (_flatten_ladder). The time is the wall clock (the syncs' own time counts), never
        past `until`; a broker error in one pass is logged and the next pass goes on (an authentication failure
        stops it). Returns the tickers whose flatten sells are still working."""
        wait = self.settings.flatten_fill_wait if wait is None else wait
        start = self._flat_now()
        end = start + datetime.timedelta(seconds=wait)
        if until is not None:
            end = min(end, until)
        waited, step = 0, 10
        ladder = max(int(self.settings.ext_flatten_ladder_sec), step)
        next_step = ladder
        working = []
        while True:
            try:
                self._sync()
            except BrokerError as error:
                if error.error_class == AUTH:
                    raise
                log.warning("flatten wait: sync failed (%s): the next pass tries again", error)
            working = sorted({o['ticker'] for o in self.ledger.state().open_orders(purpose='flatten')})
            now = self._flat_now(waited)
            elapsed = (now - start).total_seconds()
            if not working or now >= end:
                if working:
                    log.warning("Flatten sells still working after %d s: %s", elapsed, ', '.join(working))
                return working
            if self.settings.ext_flatten_reprice and elapsed >= next_step:
                try:
                    self._flatten_ladder(elapsed)
                except BrokerError as error:
                    if error.error_class == AUTH:
                        raise
                    log.warning("flatten ladder: %s (the next step tries again)", error)
                while next_step <= elapsed:
                    next_step += ladder
            self.sleep(min(step, max(1, (end - now).total_seconds())))
            waited += min(step, max(1, (end - now).total_seconds()))

    def _flat_now(self, waited: float = 0) -> datetime.datetime:
        """Now inside the flatten wait: the clock, at least the start plus the seconds slept (a test's clock stands)."""
        try:
            clock = self.clock()
        except Exception:                       # noqa: BLE001
            clock = self.now
        return max(clock, self.now + datetime.timedelta(seconds=waited))

    def _final_due(self, when: datetime.datetime) -> datetime.datetime:
        """When the final marketable flatten limit must be in: the session end less the lead (after hours 20:00 - 90 s
        = 19:58:30; pre-market 9:30 - 90 s; a regular-session limit 16:00 - 30 s = 15:59:30), early closes moved."""
        close = market_calendar.close_minute(self.day)
        phase = risk.session_of(when)
        if phase == 'regular':
            end, lead = close, self.settings.flatten_final_lead_sec
        elif phase == 'pre':
            end, lead = 9 * 60 + 30, self.settings.ext_flatten_final_lead_sec
        else:
            end, lead = market_calendar.extended_end_minute(self.day), self.settings.ext_flatten_final_lead_sec
        return datetime.datetime.combine(self.day, datetime.time(end // 60, end % 60)) - \
            datetime.timedelta(seconds=int(lead))

    def _flatten_ladder(self, waited: float, final: bool = False) -> list[str]:
        """Re-price the working LIMIT flatten sells one ladder step: ext_flatten_ladder_pct under the sane bid each
        step, then the final marketable limit (also when the final is due). Never under the band floor."""
        state = self.ledger.state()
        orders = [o for o in state.open_orders(purpose='flatten') if o.get('order_type') == 'LIMIT']
        if not orders:
            return []
        now = self._flat_now(waited)
        due = now + datetime.timedelta(seconds=int(self.settings.ext_flatten_ladder_sec)) >= self._final_due(now)
        fps = self._flatten_prices({o['ticker']: state.holdings.get(o['ticker']) for o in orders}, now=now)
        out = []
        for o in orders:
            fp = fps.get(o['ticker'])
            if fp is None or not fp.reference:
                continue
            cid = o['client_order_id']
            # the step from the ledger's flatten_price lines (this sell's own; a second process goes on from there)
            k = max(max([r.get('step', 0) for r in self.ledger.records if r.get('event') == 'flatten_price'
                         and r.get('client_order_id') == cid] or [0]), self._flat_steps.get(cid, 0)) + 1
            if final or due:
                k = max(k, len(self.settings.ext_flatten_ladder_pct or [0]))
            limit, is_final = flatten_price.ladder_price(fp, k, self.settings)
            self._flat_steps[cid] = k
            cur = num(o.get('limit_price'))
            if not limit or (cur is not None and abs(limit - cur) < 1e-9):
                continue
            try:
                sent = self._replace(o, limit_price=limit)
            except BrokerError as error:
                self._sync()                    # refused because it filled / ended meanwhile: not a reject
                if not [x for x in self.ledger.state().open_orders(o['ticker'], 'flatten') if x['client_order_id'] == cid]:
                    log.info("%s: flatten re-price not needed: the sell is done (%s)", o['ticker'], error)
                    continue
                self._ticker_error(o['ticker'], error)
                continue
            if not sent:                        # the order guard refused it: no step was taken
                self._flat_steps[cid] = k - 1
                continue
            self.ledger.append('flatten_price', ticker=o['ticker'], step=k, final=is_final, limit=limit,
                               previous=cur, client_order_id=cid, **fp.record())
            log.warning("%s: flatten re-priced %s -> %s (%s, step %d%s)", o['ticker'], cur, limit, fp.source, k,
                        ', final' if is_final else '')
            out.append(f"{o['ticker']} {limit}")
        return out

    def _flatten_prices(self, held: dict, now: datetime.datetime | None = None) -> dict:
        """{ticker: FlattenPrice} for a limit flatten: the broker's quote (quote_details, bid and prior close when
        given), the bars, the dry run's price. A stale one logs an ERROR and alerts."""
        now = now or self._flat_now()
        tickers = sorted(held)
        quotes = {}
        fn = getattr(self.broker, 'quote_details', None)
        if fn is not None and tickers:
            try:
                quotes = fn(tickers) or {}
            except BrokerError as error:
                log.warning("flatten quotes failed (%s): the bars price the flatten", error)
        dry = getattr(self.broker, 'prices', {}) if fn is None else {}
        out, redo = {}, {}
        for t in tickers:
            bars = None
            if self.bars_loader is not None:
                try:
                    bars = self.bars_loader(t)
                except Exception as error:      # noqa: BLE001
                    log.warning("%s: no bars for the flatten (%s)", t, error)
            h = held.get(t)
            args = (t, now, self.settings, quotes.get(t), bars, (dry or {}).get(t), getattr(h, 'avg_cost', None))
            prior = flatten_price.regular_close(bars, now)
            out[t] = flatten_price.assess(*args, prior_close=prior)
            redo[t] = (args, prior)
        unconfirmed = [t for t, fp in out.items() if fp.unconfirmed]
        if unconfirmed:                         # extreme drops: ONE SIP call for all of them, plus the 1 minute bars
            sips = {}
            if self.sip_quotes is not None:
                try:
                    sips = self.sip_quotes(unconfirmed) or {}
                except Exception as error:      # noqa: BLE001 - no confirmation then: held at the floor
                    log.warning("SIP confirmation unavailable (%s)", error)
            for t in unconfirmed:
                m1 = self._bars_1m(t)
                if sips.get(t) or m1 is not None:
                    args, prior = redo[t]
                    out[t] = flatten_price.assess(*args, prior_close=prior, sip=sips.get(t), bars1m=m1)
        for t in tickers:
            fp = out[t]
            if fp.stale or fp.suspect or fp.real_drop:
                kind = 'STALE' if fp.stale else 'SUSPECT' if fp.suspect else 'REAL DROP'
                event = {'STALE': 'flatten_price_stale', 'SUSPECT': 'flatten_price_suspect',
                         'REAL DROP': 'flatten_price_real_drop'}[kind]
                msg = f"{t}: flatten price is {kind}: {fp.note}; floor {fp.floor}" + \
                    ('' if kind == 'REAL DROP' else ": held at the floor - sell by hand if the drop is real")
                (log.warning if (t, kind) in self._stale_logged else log.error)(msg)    # an ERROR once a run
                self._stale_logged.add((t, kind))
                if not any(r.get('event') == event and r.get('ticker') == t for r in self.ledger.records):
                    self.ledger.append(event, ticker=t, **fp.record())
                    self._alert(f"OSA {self.mode}: {kind.lower()} flatten price {t}", msg)
            elif fp.note:
                log.warning("%s: flatten price: %s", t, fp.note)
        return out

    def _bars_1m(self, ticker: str):
        """The ticker's 1 minute bars with volume (the injectable bars1m, else the shared bar cache): they confirm an
        extreme drop. None when there are none."""
        try:
            if self.bars1m is not None:
                return self.bars1m(ticker)
            if self._cache_mode() == 'off':
                return None
            return bar_cache.frame(self._cache_dir(), ticker, self.now)
        except Exception as error:              # noqa: BLE001
            log.warning("%s: no 1 minute bars to confirm the drop (%s)", ticker, error)
            return None

    def _alert(self, subject: str, text: str) -> None:
        """The injectable alert hook (Trader(alert=...)); never raises."""
        try:
            (self.alert or default_alert)(self.mode, subject, text)
        except Exception as error:              # noqa: BLE001 - an alert never stops the trader
            log.warning("alert failed: %s", error)

    # ---- the overnight carry (broker/carry.py) ----

    def _carry_check(self, stage: str) -> dict | None:
        """After the day's last flatten: anything the trader still holds or has working (ledger and broker) is an
        overnight_carry ledger line, an ERROR, an alert and carry_<date>.json. Once per change."""
        if not self.settings.carry_alarm:
            return None
        try:
            self._sync()
        except BrokerError as error:
            log.warning("carry check: sync failed (%s)", error)
        state = self.ledger.state()
        positions = None
        try:
            positions = self.broker.positions()
        except BrokerError as error:
            log.warning("carry check: positions unavailable (%s)", error)
        refs = {}                               # the last sane flatten reference of each ticker (marks the carry)
        for r in self.ledger.records:
            if r.get('event') == 'flatten_price' and r.get('reference'):   # never under the floor (a junk print)
                refs[r['ticker']] = max(float(r['reference']), float(r.get('floor') or 0.0))
        snap = carry.snapshot(state, positions, refs)
        self._unknown_positions(state, positions, stage)
        if not snap['held'] and not snap['working']:
            return None
        last = next((r for r in reversed(self.ledger.records) if r.get('event') == 'overnight_carry'), None)
        if last and last.get('held') == snap['held'] and last.get('working') == snap['working']:
            return snap
        self.ledger.append('overnight_carry', stage=stage, **snap)
        path = carry.write(self.paths.mode_dir(self.mode), self.day, self.mode, stage, snap,
                           self.clock().isoformat(timespec='seconds'))
        text = carry.describe(snap)
        log.error("OVERNIGHT CARRY (%s): %s (%s)", stage, text, path)
        self._alert(f"OSA {self.mode}: overnight carry", f"{self.day} {stage}: {text}")
        return snap

    def _unknown_positions(self, state, positions, stage: str) -> dict:
        """Broker positions this ledger does not hold (a lost 'placed' line, another book, an adoption that never
        matched): never sold blindly (the manual / short books share the account), but named once a day each with
        an alert (PROD trader_flatten.inc 11/20). Long shares only (a short book's are negative); more shares than
        this ledger holds counts too. The 'unknown_broker_positions' line: {ticker: {broker, ledger}}."""
        if not isinstance(positions, dict):
            return {}
        told = set()
        for r in self.ledger.records:
            if r.get('event') == 'unknown_broker_positions' and isinstance(r.get('positions'), dict):
                told.update(r['positions'])
        held = state.held()
        extra = {}
        for t, q in positions.items():
            q = num(q)
            if not q or q <= 0 or t in told:
                continue
            mine = float(held[t].shares) if t in held else 0.0
            if q > mine + 1e-9:
                extra[t] = {'broker': q, 'ledger': mine}
        if extra:
            self.ledger.append('unknown_broker_positions', stage=stage, positions=extra)
            log.error("broker positions not in the ledger (%s): %s", stage, extra)
            self._alert(f"OSA {self.mode}: broker positions not in the ledger",
                        f"{self.day} {stage}: {json.dumps(extra)} (not flattened by this trader: check the manual / "
                        "short books and the ledger)")
        return extra

    def _carry_pass(self) -> str:
        """The first cycles of a day: book the previous trading day's carry (adopted_carry), cancel its old osa<prev>
        orders and flatten it with the sane-price ladder, pre-market included. '' when there is nothing to do."""
        if not self.settings.carry_adopt or self.phase is None or self.mode == 'live':
            return ''                           # live: never adopted (the carry alarm only; personal sells by hand)
        if not any(r.get('event') == 'carry_checked' for r in self.ledger.records):
            self._carry_adopt()
        adopted = {r['ticker'] for r in self.ledger.records if r.get('event') == 'adopted_carry'}
        if not adopted:
            return ''
        self._sync()
        state = self.ledger.state()
        prefixes = carry.old_prefixes(self.ledger.records)
        for o in state.open_orders():
            if any(o['client_order_id'].startswith(p) for p in prefixes):
                self._cancel(o, 'overnight carry: the old day\'s order')
        held = {t: h for t, h in state.held().items() if t in adopted}
        if not held:
            return ''
        before = getattr(self.broker, 'priority', None)
        if before is not None:
            self.broker.priority = 'flatten'
        try:
            state = self.ledger.state()
            working = [t for t in held if state.open_orders(t, 'flatten')]
            if working:                         # a later cycle: re-price at the final step (fresh prices), no wait,
                repriced = self._flatten_ladder(0, final=True)      # and the cycle goes on (a carry that cannot
                log.warning("overnight carry: still working %s%s", ', '.join(sorted(working)),   # sell never
                            f", re-priced {', '.join(repriced)}" if repriced else '')            # blocks the day)
                return ''
            sold, _ = self._sell_flatten(held, state, 'overnight carry', limit_always=True)
            self.ledger.append('carry_flatten', sold=sold)
            # inside the cycle's 280 s: never past 200 s from the cycle's start, by the wall clock
            unfilled = self._wait_for_flatten(self.settings.carry_flatten_wait,
                                              until=self.now + datetime.timedelta(seconds=200))
            return f"overnight carry: flatten {', '.join(sold) or 'nothing placed'}" + \
                (f"; not filled yet: {', '.join(unfilled)}" if unfilled else '')
        finally:
            if before is not None:
                self.broker.priority = before

    def _carry_adopt(self) -> None:
        prev = carry.previous_day(self.paths.mode_dir(self.mode), self.day)
        found = carry.read(self.paths.mode_dir(self.mode), prev) if prev else None
        if prev and found is None:              # no carry file (no check ran): the previous ledger's end state
            prev_ledger = Ledger(self.paths.ledger_file(self.mode, prev))
            found = carry.snapshot(prev_ledger.state(), None)
            found['source'] = 'ledger'
        held = (found or {}).get('held') or {}
        positions = None
        if held:
            try:
                positions = self.broker.positions()
            except BrokerError as error:
                log.warning("carry adopt: positions unavailable (%s): the carry's shares stand", error)
        booked = []
        marks = {}
        fn = getattr(self.broker, 'quote_details', None)
        if held and fn is not None and not all(h.get('reference') for h in held.values()):
            try:                                # no 19:5x reference in the carry file: the prior close
                marks = {t: q.get('prev_close') for t, q in (fn(sorted(held)) or {}).items()}
            except BrokerError as error:
                log.warning("carry adopt: quotes failed (%s): the carry is marked at its cost", error)
        moved = self._carry_fills_since(found or {})
        others = self._other_books_held(prev) if held else {}
        for t, h in sorted(held.items()):
            shares = int(h.get('shares') or 0) + moved.get(t, 0)    # the old orders' fills after the check
            why = []
            if moved.get(t):
                why.append(f"{moved[t]:+d} filled after the carry check")
            if positions is not None:
                mine = int(positions.get(t, 0) or 0) - others.get(t, 0)       # the night / manual books' shares
                if others.get(t):
                    why.append(f"{others[t]} held by other books")
                shares = min(shares, mine)
            if shares <= 0:
                log.warning("carry adopt: %s: nothing of the carry is left in the account (%s)", t,
                            ', '.join(why) or 'sold by hand?')
                continue
            mark = h.get('reference') or marks.get(t) or h.get('avg_cost')
            self.ledger.append('adopted_carry', ticker=t, shares=shares, avg_cost=h.get('avg_cost'),
                               mark=mark, from_day=str(prev), source=found.get('source', 'carry file'),
                               note='; '.join(why))
            log.error("OVERNIGHT CARRY adopted: %s %d (from %s): flattening it with the sane-price ladder", t, shares,
                      prev)
            booked.append(f"{t} {shares}")
        self.ledger.append('carry_checked', from_day=str(prev) if prev else None, adopted=booked,
                           prefix=f"osa{prev:%y%m%d}" if prev and booked else None)
        if booked:
            self._alert(f"OSA {self.mode}: adopted the overnight carry", f"{self.day}: adopted {', '.join(booked)} "
                        f"from {prev}; flattening in the pre-market")
            self._reconcile_open_orders()       # the old day's working orders, under the widened prefix

    def _carry_fills_since(self, found: dict) -> dict:
        """{ticker: shares} the carry's working orders filled after the carry check (asked by client id): a sell's
        fill takes shares off the carry, a buy's adds them."""
        out = {}
        for o in found.get('working') or []:
            cid = o.get('client_order_id')
            if not cid:
                continue
            try:
                d = self.broker.order(cid) or {}
            except BrokerError as error:
                log.warning("carry adopt: %s lookup failed (%s): its fills after the check are not known", cid, error)
                continue
            if self.throttle:
                self.sleep(self.throttle)
            delta = int(round(float(d.get('filled_qty') or 0) - float(o.get('filled_qty') or 0)))
            if delta > 0:
                sign = -1 if str(o.get('side')).upper() == 'SELL' else 1
                out[o['ticker']] = out.get(o['ticker'], 0) + sign * delta
        return out

    def _other_books_held(self, prev) -> dict:
        """{ticker: shares} the account holds for the other books: the overnight news trader's ledger of the night that
        ended this morning (night_hours.evening_of: Sunday's evening on a Monday, the evening before a holiday's next
        day) and the manual tickets' bought shares."""
        out = {}
        try:
            from .night_hours import evening_of
            night = self.paths.night_ledger_file(self.mode, evening_of(self.now))   # the night that ended this morning
            if night.exists():
                for t, h in Ledger(night).state().held().items():
                    out[t] = out.get(t, 0) + int(h.shares)
        except Exception as error:              # noqa: BLE001
            log.warning("carry adopt: night ledger unreadable (%s)", error)
        try:
            from . import manual as manual_mod
            mp = manual_mod.ManualPaths(self.paths, self.mode)
            if mp.ledger_file.exists():
                for st in manual_mod.load_book(mp)[0]:
                    if st.ticket.side == 'BUY' and st.held > 0:
                        out[st.ticket.ticker] = out.get(st.ticket.ticker, 0) + int(st.held)
        except Exception as error:              # noqa: BLE001
            log.warning("carry adopt: manual book unreadable (%s)", error)
        return out

    def trip(self, reason: str, flatten: bool = False, category: str = risk.MANUAL) -> str:
        """Trip the kill switch: no new buys; cancel working entries; with flatten, exit everything. The
        category sets whether it clears on its own at the next pre-market start (risk.AUTO_RESET)."""
        reset_at = risk.auto_reset_at(category, self.mode, self.now)
        self.kill.trip(reason, self.now, category, reset_at)
        self.ledger.append('kill', reason=reason, category=category,
                           auto_reset_at=reset_at.isoformat(timespec='seconds') if reset_at else None)
        log.warning("KILL SWITCH (%s%s): %s", category,
                    f", auto reset {reset_at:%Y-%m-%d %H:%M}" if reset_at else ', clear by hand', reason)
        if flatten:
            return self.flatten(f"kill: {reason}")
        try:
            for o in self.ledger.state().open_orders(purpose='entry'):
                self._cancel(o, 'kill switch')
        except BrokerError as error:     # recorded, not re-tripped (the switch is already on)
            self.ledger.append('error', message=str(error), status=error.status, code=error.code)
            return f"kill switch tripped: {reason}; cancelling entries failed: {error}"
        return f"kill switch tripped: {reason}"

    def status(self) -> dict:
        state = self.ledger.state()
        return {'mode': self.mode, 'day': str(self.day), 'kill': self.kill.reason() or 'clear',
                'session': self.phase or 'closed', 'extended_hours': self.settings.extended_hours,
                'start_cash': state.start_cash, 'orders_today': state.placed,
                'open_orders': [(o['ticker'], o['leg'], o['side'], o['order_type'], o['quantity'], o['status'])
                                for o in state.open_orders()],
                'held': {t: (h.shares, round(h.avg_cost, 2)) for t, h in state.held().items()},
                'entry_modes': state.entry_modes, 'exit_modes': state.exit_modes,
                'day_pnl': round(state.day_pnl(), 2),
                'cash': self.cash_view(state),
                'goal': self.goal_plan(state, {}, record=False).summary() if self.settings.goal_enabled else 'off'}

    def goal_plan(self, state=None, prices=None, record: bool = True):
        """The AGBRF plan right now (None when goals are off). Recorded in the ledger when it changes."""
        if not self.settings.goal_enabled:
            return None
        state = state or self.ledger.state()
        if self._goal_history is None:
            past = agbrf.ledger_day_pnls(self.paths.mode_dir(self.mode), self.day)
            self._goal_history = agbrf.fold(past, self.day, self.settings)
        # an entry counts once it fills or while its buy is working; a buy cancelled unfilled gives it back.
        # The session caps count the entries placed in the current session.
        entries = state.entries()
        in_session = sum(1 for t in entries.values() if t and risk.session_of(datetime.datetime.fromisoformat(t))
                         == self.phase) if self.phase else 0
        gp = agbrf.plan(self.settings, self.day, self._goal_history, state.day_pnl(prices), len(entries),
                        self.phase, in_session)
        if record:
            last = next((r for r in reversed(self.ledger.records) if r['event'] == 'goal'), None)
            if last is None or (last.get('risk_per_trade'), last.get('stop')) != (gp.risk_per_trade, gp.stop):
                self.ledger.append('goal', **gp.record())
        return gp

    def goal_projection(self) -> str:
        """Today's AGBRF plan and the risk per trade grid for the rest of the period."""
        if not self.settings.goal_enabled:
            return 'AGBRF goals are off (goal_enabled false in trade_settings.json)'
        gp = self.goal_plan(record=False)
        return gp.summary() + '\n\n' + agbrf.format_projection(
            agbrf.projection(self.settings, self.day, self._goal_history))

    # ---- the cycle ----

    def _load_corrections(self) -> None:
        """The SIP trader regression's corrections for this mode and broker API (regression/apply.py),
        logged in the ledger when they change."""
        try:
            self.corrections = trader_corrections(self.paths.data_dir, self.mode, self.settings.api)
        except Exception as error:      # noqa: BLE001 - corrections must never stop a cycle
            log.warning("regression corrections unavailable: %s", error)
            self.corrections = TraderCorrections(source=f'none ({error})')
        seen = next((r for r in reversed(self.ledger.records) if r['event'] == 'corrections'), None)
        now = {'source': self.corrections.source, 'phases': self.corrections.summary()}
        # a refit with the same numbers (every few minutes while trading) is not a change
        if seen is None or seen.get('phases') != now['phases'] or not now['phases'] and seen.get('source') != now['source']:
            self.ledger.append('corrections', **now)
            log.info("regression corrections: %s %s", now['source'], now['phases'] or '')

    def _cone_doc(self):
        """The current run's cone document (sip_forecast_latest.json beside the list), read once per file change."""
        from ..storage import full_path
        path = full_path(cone_gate.cone_path(self.paths.data_dir / 'screeners' / 'sip' / 'reports'))
        try:
            mt = path.stat().st_mtime
        except OSError:
            return None
        memo = self.__dict__.get('_cone_memo')
        if memo and memo[0] == (str(path), mt):
            return memo[1]
        doc = cone_gate.read_doc(path)
        self.__dict__['_cone_memo'] = ((str(path), mt), doc)
        return doc

    def _cone_check(self, ticker: str, row: dict, intents: list) -> tuple[list, str, dict]:
        """The forecast cone's entry check (cone_gate.py): (intents, refusal, row). It may only refuse the entry,
        make its quantities smaller or move the row's Sell_Target_1 lower (still over the buy); one 'cone' ledger
        line per ticker, cone run and decision. Never raises."""
        mode = self.settings.cone_mode
        entry = None
        try:
            try:
                plan_mtime = self.plan_path().stat().st_mtime
            except OSError:
                plan_mtime = None
            entry = min((i.limit_price for i in intents if i.limit_price), default=None)
            d = cone_gate.decide(self._cone_doc(), ticker, row, entry, self.settings, self.now, str(self.day),
                                 self.phase or '', plan_mtime)
        except Exception as error:      # noqa: BLE001 - the cone never stops an entry decision by failing
            d = cone_gate.ConeDecision(cone_gate.NO_CONE, f"cone check failed: {type(error).__name__}: {error}")
        if not any(r.get('event') == 'cone' and r.get('ticker') == ticker and r.get('stamp') == d.stamp and
                   r.get('decision') == d.decision and r.get('mode') == mode for r in reversed(self.ledger.records)):
            self.ledger.append('cone', **d.record(ticker, mode))
            if d.decision in (cone_gate.SKIP, cone_gate.REDUCE, cone_gate.TIGHTEN):
                log.info("%s: %s%s", ticker, d.reason, '' if mode == 'on' else ' (shadow)')
        before = sum(i.quantity for i in intents)
        out, reason = cone_gate.apply(d, intents, mode)
        if sum(i.quantity for i in out) > before or len(out) > len(intents):    # the bound, checked again
            return intents, '', row
        if reason:
            return out, reason, row
        new = cone_gate.apply_row(d, row, entry, mode)
        t1, t1n, buy = num(row.get('Sell_Target_1')), num(new.get('Sell_Target_1')), entry or num(row.get('Buy_Start'))
        if new is not row and not (t1 and t1n and buy and buy < t1n < t1 and
                                   new.get('Stop_Exit') == row.get('Stop_Exit')):
            new = row                           # the bound, checked again: Sell 1 only lower, the stop untouched
        return out, reason, new

    def _similar_hook(self):
        """The process's similar-setups hook (osa_sip/similar.py hook_for: one per data root and window)"""
        hook = self.__dict__.get('_similar_hook_obj')
        if hook is None:
            from pathlib import Path
            from .. import similar
            root = self.paths.data_dir
            hook = similar.hook_for(exports=root / 'db' / 'learning' / 'export',
                                    annotations=root / 'journal' / 'losses' / 'annotations.jsonl',
                                    history=root / 'screeners' / 'sip' / 'reports' / 'archive' / 'history',
                                    cache_dir=Path(os.environ.get('OSAvar') or Path(root) / 'var') /
                                    'osa_similar' / 'setups',
                                    days=int(getattr(self.settings, 'similar_days', 5)))
            self.__dict__['_similar_hook_obj'] = hook
        return hook

    def _similar_gate(self, ticker: str, row: dict, last, intents: list, pre_cone: int, entry_settings=None,
                      fits=None) -> tuple:
        """similar_setups 'gate' (11/24): the nearest past setups' win rate refuses the entry or halves it
        (similar.gate); with the cone's cut the total never goes under half of pre_cone. One 'similar_gate' ledger
        line per ticker and decision. No answer yet (loading) or too few results: no effect. Never raises.
        boost (release gate decision 3, as the C++ similar_gate): planner.boost_intents, capped by the entry's own
        `entry_settings` (the per-entry max_position_dollars / max_risk_per_trade / share limits the unboosted size
        had), then `fits` (the cash / position / liquidity checks the unboosted entry passed) re-run on the boosted
        size; shrinks to fit, else the unboosted size. It was capped by the base max_position_dollars only, after the
        checks."""
        try:
            from .. import similar
            s = self.settings
            r = self._similar_hook().result(ticker, row, self.phase or '', last, self.now)
            if r is None:
                return intents, ''
            act, why = similar.gate(r.nearest, s.similar_gate_min, s.similar_skip_win_rate, s.similar_half_win_rate,
                                    s.similar_boost_win_rate)
            seen = self.__dict__.setdefault('_similar_gate_seen', {})
            if seen.get(ticker) != (act, why):
                seen[ticker] = (act, why)
                self.ledger.append('similar_gate', ticker=ticker, action=act, reason=why)
            if act == 'skip':
                return intents, why
            if act == 'half':
                now_q = sum(i.quantity for i in intents)
                f = max(0.5, 0.5 * pre_cone / now_q) if now_q else 1.0
                if f < 1.0:
                    out = []
                    for i in intents:
                        q = int(i.quantity * f)
                        if 0 < q <= i.quantity:
                            out.append(dataclasses.replace(i, quantity=q))
                    return out, ('' if out else why)
            if act == 'boost':
                es = entry_settings if entry_settings is not None else s
                gap = 0.0
                if intents and intents[0].session == 'ALL':
                    gap = float(getattr(es, 'ext_gap_risk_pct', 0) or 0)
                return planner.boost_intents(intents, float(s.similar_boost_factor), es, num(row.get('Stop_Exit')), gap,
                                             fits), ''
            return intents, ''
        except Exception as error:      # noqa: BLE001 - the gate fails open
            log.debug("similar gate: %s", error)
            return intents, ''

    def _similar_log(self, ticker: str, row: dict, last, decision: str) -> None:
        """similar_setups 'log' (osa_sip/similar.py): one 'similar' ledger line per ticker, decision and summary.
        A log line only, written when n, a win count or the top labels change (not on price / age); the past days load
        in the hook's background thread (no line until then), the decision only reads memory. Never raises."""
        try:
            hook = self._similar_hook()
            r = hook.result(ticker, row, self.phase or '', last, self.now)
            if r is None:
                return
            seen = self.__dict__.get('_similar_seen')
            if seen is None:                    # once per process: the lines already in today's ledger
                seen = {(x.get('ticker'), x.get('decision')): x.get('key') for x in self.ledger.records
                        if x.get('event') == 'similar'}
                self.__dict__['_similar_seen'] = seen
            if seen.get((ticker, decision)) == r.key:   # same n, win counts and labels: no new line
                return
            seen[(ticker, decision)] = r.key
            self.ledger.append('similar', ticker=ticker, decision=decision, key=r.key, reason=r.summary)
        except Exception as error:      # noqa: BLE001 - a log line never stops an entry decision
            log.debug("similar setups: %s", error)

    # ---- the macro event rule (macro_gate.py, TradeSettings macro_*; docs/automation/osa_macro.md) ----

    def _macro_mode(self) -> str:
        return getattr(self.settings, 'macro_mode', 'off') or 'off'

    def _macro(self):
        """The day's macro events, windows and readings (read once per trader run; an error = no events)."""
        m = self.__dict__.get('_macro_day')
        if m is None:
            m = macro_gate.MacroDay(self.settings, self.day)
            self.__dict__['_macro_day'] = m
            if m.error:
                log.warning("macro calendar not used: %s", m.error)
        return m

    def _macro_log(self, event: str, key: str, log_mode: str | None = None, **data) -> bool:
        """One macro line per key: 'on' = the ledger, else the shadow file (trading/<api>/<mode>/macro_shadow/
        <day>.jsonl; the ledger unchanged). False when the key was logged already. Never raises."""
        mode = log_mode or self._macro_mode()
        try:
            if mode == 'on':
                if any(r.get('event') == event and r.get('macro_key') == key for r in reversed(self.ledger.records)):
                    return False
                self.ledger.append(event, macro_key=key, **data)
                return True
            path = macro_gate.shadow_path(self.paths.mode_dir(self.mode), self.day)
            seen = self.__dict__.get('_macro_seen')
            if seen is None:
                seen = set()
                try:
                    for line in path.read_text().splitlines():
                        try:
                            r = json.loads(line)
                            seen.add((r.get('event'), r.get('macro_key')))
                        except ValueError:
                            continue
                except OSError:
                    pass
                self.__dict__['_macro_seen'] = seen
            if (event, key) in seen:
                return False
            path.parent.mkdir(parents=True, exist_ok=True)
            rec = {'time': self.now.isoformat(timespec='seconds'), 'event': event, 'macro_key': key, **data}
            with open(path, 'a') as f:
                f.write(json.dumps(rec, default=str) + '\n')
            seen.add((event, key))
            return True
        except Exception as error:      # noqa: BLE001 - a log line never stops a cycle
            log.warning("macro %s line not written: %s", event, error)
            return False

    def _macro_entry(self, ticker: str, row: dict, intents: list) -> tuple[list, str]:
        """The macro entry check: (intents, refusal). 'on': a blackout / rate-sensitive refusal or smaller
        quantities (never larger); 'shadow': the would-be decision logged, the intents unchanged."""
        mode = self._macro_mode()
        try:
            d = self._macro().entry(self.now, row, ticker)
        except Exception as error:      # noqa: BLE001 - never stops an entry decision by failing
            log.warning("%s: macro check failed: %s", ticker, error)
            return intents, ''
        if d.action == macro_gate.NONE:
            return intents, ''
        rs_mode = getattr(self.settings, 'macro_rate_sensitive', 'off')
        eff = mode if d.action != macro_gate.SKIP else ('on' if mode == 'on' and rs_mode == 'on' else 'shadow')
        shares = sum(i.quantity for i in intents)
        if d.action == macro_gate.SIZE:
            new = [dataclasses.replace(i, quantity=int(i.quantity * d.factor)) for i in intents]
            new = [i for i in new if i.quantity > 0]
            after = sum(i.quantity for i in new)
            self._macro_log('macro_size', f"{ticker}|{d.group}|{shares}", eff, **d.record(ticker, eff),
                            shares=shares, new_shares=after)
            if eff != 'on' or after > shares:
                return intents, ''
            if not new:
                return [], f"{d.reason}: 0 shares at x{d.factor:g}"
            log.info("%s: %s (%d -> %d sh)", ticker, d.reason, shares, after)
            return new, ''
        event = 'macro_pause' if d.action == macro_gate.BLOCK else 'macro_skip'
        if self._macro_log(event, f"{ticker}|{d.group}|{d.action}", eff, **d.record(ticker, eff), shares=shares):
            log.info("%s: %s%s", ticker, d.reason, '' if eff == 'on' else ' (shadow)')
        return (intents, '') if eff != 'on' else (intents, d.reason)

    def _macro_pass(self) -> None:
        """Each cycle and fast pass: the reading line once it is known, and the blackout's cancel of working
        buys (macro_cancel_working_buys). Never raises."""
        mode = self._macro_mode()
        if mode == 'off':
            return
        try:
            m = self._macro()
            for w in m.windows:
                r = m.readings.get(w.group)
                if r is not None and r.step is not None and self.now >= w.first:
                    self._macro_log('macro_surprise', f"{w.group}|{r.step}|{r.basis}", mode, group=w.group,
                                    step=r.step, label=r.label, basis=r.basis, confidence=r.confidence,
                                    reading=r.text(), data_step=r.data_step, reaction_step=r.reaction_step)
            w = m.cancel_due(self.now)
            if w is None:
                return
            for o in self.ledger.state().open_orders(purpose='entry'):
                why = f"macro: {w.tag()} blackout {w.start:%H:%M}-{w.end:%H:%M}: working buy cancelled"
                if self._macro_log('macro_cancel', f"{o['client_order_id']}|{w.group}", mode, ticker=o['ticker'],
                                   client_order_id=o['client_order_id'], group=w.group, reason=why,
                                   **({} if mode == 'on' else {'effect': 'none (shadow)'})) and mode == 'on':
                    self._guard(o['ticker'], self._cancel, o, why)
        except BrokerError:
            raise
        except Exception as error:      # noqa: BLE001
            log.warning("macro pass failed: %s", error)

    def _macro_exit(self, ticker: str, h, stop, last, open_exits: list):
        """macro_stop_mode for a held position: (stop, sold). tighten raises the watched stop (and the resting
        stop order in the regular session), never lowers it; flatten_before sells before the release."""
        mode = self._macro_mode()
        if mode == 'off' or getattr(self.settings, 'macro_stop_mode', 'hold') == 'hold':
            return stop, False
        try:
            got = self._macro().exit(self.now, float(h.avg_cost), stop, last)
        except Exception as error:      # noqa: BLE001
            log.warning("%s: macro exit check failed: %s", ticker, error)
            return stop, False
        if not got:
            return stop, False
        kind, level, why = got
        key = f"{ticker}|{kind}|{level}"
        if mode != 'on':
            self._macro_log('macro_stop', key, mode, ticker=ticker, action=kind, stop=stop, new_stop=level, last=last,
                            reason=why, effect='none (shadow)')
            return stop, False
        if kind == 'flatten':
            self._macro_log('macro_stop', key, mode, ticker=ticker, action=kind, stop=stop, last=last, reason=why)
            self.ledger.append('plan_exit', ticker=ticker, last=last, avg_cost=round(h.avg_cost, 4), reason=why)
            self._stop_out(ticker, open_exits, last, why)
            return stop, True
        if self._raise_ok(ticker, level, self._market_ref(ticker, last), stop, 'macro'):
            self._macro_log('macro_stop', key, mode, ticker=ticker, action=kind, stop=stop, new_stop=level, last=last,
                            reason=why)
            self.ledger.append('stop_level', ticker=ticker, stop_price=level, note=why)
            if not self.extended:
                for o in open_exits:            # the resting stop order follows
                    if o['order_type'] == 'STOP_LOSS' and (o.get('stop_price') or 0) < level - 0.005:
                        self._replace(o, stop_price=level)
            return level, False
        return stop, False

    def _load_regime(self) -> None:
        """The shared market regime (market_regime.py): recorded only (trader_mode record), a ledger line when the
        state changes. Never stops a cycle."""
        try:
            from .. import market_regime
            root = self.paths.data_dir
            if market_regime.read_config(root)['trader_mode'] == 'off':
                return
            rec = market_regime.read(root)
        except Exception as error:      # noqa: BLE001
            log.warning("market regime unavailable: %s", error)
            return
        self.market_regime = rec
        now = {'state': rec['state'] if rec else 'unknown',
               'drawdown_pct': round(float(rec['drawdown_pct']), 1) if rec else None,
               'high_date': rec.get('high_date') if rec else None}
        seen = next((r for r in reversed(self.ledger.records) if r['event'] == 'market_regime'), None)
        if seen is None or seen.get('state') != now['state']:
            self.ledger.append('market_regime', **now)
            log.info("market regime: %s", market_regime.describe(rec))

    def _cycle(self) -> str:
        self._infra_seen = False
        if getattr(self.settings, 'similar_setups', 'off') in ('log', 'gate'):
            try:                                # similar setups: start the background load now (never waits)
                self._similar_hook().prime(self.now.date())
            except Exception as error:  # noqa: BLE001
                log.debug("similar setups: %s", error)
        self._tradability().new_cycle()       # a lookup that failed last cycle is asked again (fetch on)
        self._load_corrections()
        self._load_regime()
        state = self.ledger.state()
        self._cache_refresh(sorted(set(state.held()) | {o['ticker'] for o in state.open_orders()}))
        if state.start_cash is None:
            self.ledger.append('start_of_day', settled_cash=self.broker.settled_cash())
        plan = self._todays_plan()
        listed = list(plan)                     # the session's list as written (the personal quota's candidates)
        rows = {r['Ticker']: r for r in plan}
        self._staff_prime(plan)                 # employees evidence: any file read here, never in the buy path
        self._crowdfunding_prime(plan)          # crowdfunding evidence: any file read here, never in the buy path
        state = self.ledger.state()
        watch = [t for t, r in rows.items() if not planner.eligible(r, self.settings)]
        watch += [t for t in list(state.held()) + [o['ticker'] for o in state.open_orders()] if t not in watch]
        prices = self._refresh(rows, watch)
        self._prices = prices
        if hasattr(self.broker, 'update_prices'):
            self.broker.update_prices(prices, self.now)
        self._reconcile_open_orders()           # a failover: orders the synced ledger missed (normally none)
        self._sync()
        state = self.ledger.state()
        positions = self.broker.positions() if state.held() else None
        book_on = news_book.enabled(self.settings)
        book = news_book.tickers(self.ledger.records) if book_on else set()
        trip, category = risk.auto_trip(state, self._trip_settings(), prices, positions, exclude=book)
        if trip and not self.kill.tripped():
            self.trip(trip, category=category)
        if book_on:
            self._news_risk(state, prices, book)
        self._human_pass(prices, rows)
        self._manage_exits(rows, prices)
        self._macro_pass()                      # macro events: the reading line, the blackout's buy cancels
        if self.settings.explosive_runner == 'shadow':
            self._explosive_shadow_follow()     # the shadow runners' would-be exits (no orders)
        if self._bot_on() and self.phase == 'regular':
            self._bot_shadow()                  # the bot toolkit's shadow book (osa_sip/bots; no orders)
        self._cancel_broken_entries(rows, prices)
        self._recheck_resting_entries(rows, prices)
        entered = []
        keep = self._quota_keep()               # the personal quota's forced buys: not cancelled by the entry window
        window = risk.entry_window(self.settings, self.phase)
        bridge = risk.bridge_open(self.settings, self.phase, self.now)
        regular_open = (bool(window) and risk.in_window(self.now, *window)) or bridge
        # the news book: 4:00-20:00 (pre-market and after hours with extended_hours), its own kill switch
        news_open = (book_on and self._news_open() and
                     (self.phase == 'regular' or (self.phase in ('pre', 'post') and self.settings.extended_hours)) and
                     (any(news_book.is_play(r) for r in plan) or
                      (self.settings.runner_detector and bool(self._detector_runners()))))
        if self.kill.tripped() and not news_open:
            note = f"kill switch: {self.kill.reason()}"
            # tripped by another process (kill --mode off, the every-mode KILL file): the working entry buys are
            # cancelled here too, not left resting until their TTLs (PROD trader_cycle.inc 11/20)
            for o in list(self.ledger.state().open_orders(purpose='entry')):
                try:
                    self._cancel(o, f"kill switch: {self.kill.reason()}")
                except BrokerError as error:
                    if error.error_class == AUTH:
                        raise
                    log.warning("%s: kill switch entry cancel failed (%s)", o.get('ticker'), error)
        elif self.human.paused(self.phase):
            note = self.human.paused(self.phase)
        elif not plan and not news_open and not self.settings.china_timing_mode:   # china: the gainers alone too
            note = 'no plan for today'
        elif (regular_open and not self.kill.tripped()) or news_open:
            note = ''
            gp = self.goal_plan(self.ledger.state(), prices) if regular_open and not self.kill.tripped() else None
            if gp and gp.stop:
                if gp.stop_kind != 'entries':   # a session's entry cap only blocks new entries
                    for o in self.ledger.state().open_orders(purpose='entry'):
                        if o['ticker'] not in book and o['ticker'] not in keep:
                            self._cancel(o, f"AGBRF: {gp.stop}")
                note = f"AGBRF: {gp.stop}"
            regular_ok = regular_open and not self.kill.tripped() and not (gp and gp.stop)
            if regular_ok or news_open:
                if self.settings.china_timing_mode and self.phase:  # the China timing core: its own plan
                    plan = self._china_plan(plan)
                    for r in plan:
                        prices.setdefault(r['Ticker'], r['Intraday_Last'])
                elif self.settings.candle_mode and self.phase:     # the candlestick-only core: the patterns' plan
                    plan = self._candle_plan(plan)
                    for r in plan:
                        prices.setdefault(r['Ticker'], r['Intraday_Last'])
                elif self.settings.runner_mode and self.phase:
                    runners = self._runner_plan(plan)
                    for r in runners:
                        prices.setdefault(r['Ticker'], r['Intraday_Last'])
                    if self.settings.runner_mode_merge:     # the runners next to the list (a runner row wins)
                        mine = {r['Ticker'] for r in runners}
                        plan = runners + [r for r in plan if r['Ticker'] not in mine]
                    else:
                        plan = runners
                elif news_open and self.settings.runner_detector and self.phase:
                    plan = plan + [r for r in self._runner_plan([]) if r['Ticker'] not in {p['Ticker'] for p in plan}]
                    for r in plan:
                        if r.get('Intraday_Last') is not None:
                            prices.setdefault(r['Ticker'], r['Intraday_Last'])
                if self.settings.low_bounce in ('shadow', 'on') and self.phase == 'regular' and regular_ok:
                    plan = self._low_bounce_plan(plan, prices)      # P6: premium names at a session-low bounce
                plan = [r for r in plan if (news_open and news_book.is_play(r)) or
                        (regular_ok and not (book_on and news_book.is_play(r)))]
                if bridge:                      # open_bridge 9:30..entry_start: only the Pre-market tab's rows
                    plan = [r for r in plan if r.get('Carried_From') == 'pre']
                self._tradability().prefetch([r['Ticker'] for r in plan])     # one batched lookup a cycle
                entered = self._enter(plan, prices)
                note = '; '.join(x for x in (note, 'entered ' + ', '.join(entered) if entered else 'no new entries') if x)
            if not regular_ok and not self.kill.tripped():
                for o in self.ledger.state().open_orders(purpose='entry'):
                    if o['ticker'] not in book and o['ticker'] not in keep and not (gp and gp.stop):
                        self._cancel(o, 'entry window closed')
        else:
            for o in self.ledger.state().open_orders(purpose='entry'):
                if o['ticker'] not in keep:
                    self._cancel(o, 'entry window closed')
            note = 'outside the entry window'
        if self._quota_on() and self.phase == 'regular':    # the personal core's quota: forced when behind the schedule
            forced, why = self._quota_force(listed, prices)
            if forced or why:
                note = '; '.join(x for x in (note, 'forced ' + ', '.join(forced) if forced else '', why) if x)
        self._depth_held()                      # shadow only: book / tape samples of the held names
        cash = self._track_cash()
        state = self.ledger.state()
        if self._infra_seen:                    # no cycle_ok: the streak keeps this cycle's error
            note += '; broker error this cycle'
            if state.error_streak >= self.settings.max_api_errors and not self.kill.tripped():
                self.trip(f"{state.error_streak} broker errors in a row", category=risk.INFRA)
        else:
            self.ledger.append('cycle_ok')
        state = self.ledger.state()
        return (f"{note}; holding {len(state.held())}, open orders {len(state.open_orders())}, "
                f"day P&L {state.day_pnl(prices):.2f}; {_cash_line(cash)}")

    # ---- human bias: the owner's controls (broker/human.py) ----

    def _load_human(self) -> None:
        """The owner's standing controls for today, logged in the ledger when they change."""
        try:
            self.human = human.HumanControls.load(self.paths.mode_dir(self.mode), self.day)
        except Exception as error:      # noqa: BLE001 - a bad file must never stop a cycle
            self.human = human.HumanControls(source=f'unreadable ({error})')
        seen = next((r for r in reversed(self.ledger.records) if r['event'] == 'human_controls'), None)
        if self.human.source.startswith('unreadable'):
            # a torn or bad file keeps the day's last good controls: a block or pause never lifts by accident
            log.warning("human controls %s: keeping the last good ones", self.human.source)
            self.human = human.HumanControls.from_summary((seen or {}).get('controls') or {}, self.day,
                                                          f"last good ({self.human.source})")
            return
        now = self.human.summary()
        if (seen is None and self.human.active()) or (seen is not None and seen.get('controls') != now):
            self.ledger.append('human_controls', controls=now, source=self.human.source)
            log.info("human controls: %s", now)

    def _load_agent(self, rows: dict | None) -> None:
        """The agent's valid decisions merged into the human controls, its entry caps into the settings (logged
        in the ledger when they change). A missing, late or invalid decision changes nothing (Public's)."""
        if self._agent_cfg is None:
            return
        from ..cores import agent as core_agent
        cfg, root = self._agent_cfg
        try:
            limits = {'entries': core_agent.entry_limits(self._base_settings), 'tickers': set(rows or ())}
            ac = core_agent.controls(root, self.now, cfg, limits, self.phase)
        except Exception as error:      # noqa: BLE001 - a bad decision file never stops a cycle
            log.warning("agent decisions unreadable: %s", error)
            return
        try:
            clamped = core_agent.clamp_entries(self._base_settings, ac)
        except Exception as error:      # noqa: BLE001 - a non-number cap never stops a cycle (PROD load_agent)
            log.warning("agent entry caps not applied: %s", error)
            clamped = self._base_settings
        self.human = core_agent.merge_human(self.human, ac)
        self.settings = clamped
        self.agent_target1 = ac.target1
        now = ac.summary()
        seen = next((r for r in reversed(self.ledger.records) if r['event'] == 'agent_controls'), None)
        if (seen or {}).get('controls') != now:
            self.ledger.append('agent_controls', controls=now,
                               decisions=[d.record() for d in ac.decisions if d.key != '-'])

    def _human_pass(self, prices: dict, rows: dict | None = None) -> None:
        """The owner's controls and one-shot commands, in every cycle and fast pass, after the order sync."""
        self._load_human()
        self._load_agent(rows)
        done = {r.get('id') for r in self.ledger.records if r['event'] == 'human'
                and r.get('status') in ('done', 'expired', 'refused')}
        started = {r.get('id'): r for r in self.ledger.records if r['event'] == 'human' and r.get('status') == 'started'}
        pending = human.pending_commands(self.paths.mode_dir(self.mode), done)
        # tickers a sell_now is selling: no new exits for them while it does (only while its file is there)
        self._human_selling = {c.ticker for c in pending if c.action == 'sell_now'}
        for cmd in pending:
            self._guard(cmd.ticker, self._human_command, cmd, prices, cmd.id in started, rows or {})
        self._human_selling -= {r['ticker'] for r in self.ledger.records if r['event'] == 'human'
                                and r.get('status') == 'done' and r.get('action') == 'sell_now'
                                and r.get('id') in {c.id for c in pending}}

    def _human_command(self, cmd: 'human.Command', prices: dict, started: bool, rows: dict) -> None:
        state = self.ledger.state()
        why = f"human: {cmd.action.replace('_', ' ')}" + (f" ({cmd.reason})" if cmd.reason else '')
        entries = state.open_orders(cmd.ticker, 'entry')
        why_not = cmd.expired(self.now, started)
        if why_not:
            self.ledger.append('human', id=cmd.id, ticker=cmd.ticker, action=cmd.action, reason=cmd.reason,
                               status='expired', requested_at=cmd.time, result=f"not done: {why_not}")
            log.warning("%s: human %s not done: %s", cmd.ticker, cmd.action, why_not)
            human.archive(cmd)
            return
        if not started:
            self.ledger.append('human', id=cmd.id, ticker=cmd.ticker, action=cmd.action, reason=cmd.reason,
                               status='started', requested_at=cmd.time)
            log.warning("%s: %s", cmd.ticker, why)
        if cmd.action in ('cancel_order', 'reprice_buy', 'raise_stop'):
            result, ok = self._human_order_command(cmd, state, prices, rows, why)
            self.ledger.append('human', id=cmd.id, ticker=cmd.ticker, action=cmd.action, order=cmd.order or None,
                               price=cmd.price, status='done' if ok else 'refused', result=result)
            if not ok:
                log.warning("%s: human %s refused: %s", cmd.ticker, cmd.action, result)
            human.archive(cmd)
            return
        for o in entries:
            self._cancel(o, why)
        if cmd.action == 'cancel_buys':
            self.ledger.append('human', id=cmd.id, ticker=cmd.ticker, action=cmd.action, status='done',
                               result=f"{len(entries)} working buys cancelled")
            human.archive(cmd)
            return
        # sell_now: the watched stop's marketable limit sell, once the exits are cancelled
        state = self.ledger.state()
        h = state.held().get(cmd.ticker)
        if h is None:
            if not state.open_orders(cmd.ticker):
                sold = state.holdings.get(cmd.ticker)
                self.ledger.append('human', id=cmd.id, ticker=cmd.ticker, action=cmd.action, status='done',
                                   result='sold' if sold is not None and sold.sold > 0 else 'nothing held')
                human.archive(cmd)
            return
        # never more than the broker holds: after a failover the ledger may not have the first node's sale yet
        broker_shares = int(self.broker.positions().get(cmd.ticker, 0) or 0)
        shares = min(h.shares, broker_shares)
        if shares <= 0:
            self.ledger.append('human', id=cmd.id, ticker=cmd.ticker, action=cmd.action, status='done',
                               result=f"nothing to sell at the broker (ledger holds {h.shares})")
            human.archive(cmd)
            return
        if [o for o in state.open_orders(cmd.ticker, 'exit') if o['leg'] == 'xs']:
            return                              # selling: _manage_ticker keeps the sell marketable
        last = prices.get(cmd.ticker) or self._last_price(cmd.ticker, h)
        if not last:
            log.warning("%s: human sell now: no last price yet, the next pass tries again", cmd.ticker)
            return
        self._stop_out(cmd.ticker, state.open_orders(cmd.ticker, 'exit'), last, why, shares=shares)

    def _human_order_command(self, cmd: 'human.Command', state, prices: dict, rows: dict, why: str) -> tuple[str, bool]:
        """One order or one trade: (what was done, True) or (why not, False). Never more risk: a buy only
        moves lower, a stop only moves up and stays under the last price."""
        if cmd.action in ('cancel_order', 'reprice_buy'):
            o = state.orders.get(cmd.order)
            if o is None or o['ticker'] != cmd.ticker:
                return f"no order {cmd.order} for {cmd.ticker}", False
            if o['purpose'] != 'entry' or o['side'] != 'BUY':
                return f"{o['leg']} is not an entry buy (exits are the trader's: use sell now or raise stop)", False
            if o['status'] not in OPEN_STATUSES:
                return f"{o['leg']} is {o['status'].lower()}, not working", False
            if cmd.action == 'cancel_order':
                self._cancel(o, why)
                return f"{o['leg']} cancelled", True
            old = o.get('limit_price') or 0
            if not cmd.price or o['order_type'] != 'LIMIT':
                return 'a limit buy and a price are needed', False
            if cmd.price >= old:
                return f"{cmd.price:.2f} is not under the limit {old:.2f} (a buy only moves lower)", False
            self._replace(o, limit_price=px(cmd.price))
            return f"{o['leg']} {old:.2f} -> {cmd.price:.2f}", True
        # raise_stop
        h = state.held().get(cmd.ticker)
        if h is None:
            return 'nothing held', False
        current = state.stops.get(cmd.ticker) or num(self._levels(cmd.ticker, rows).get('Stop_Exit')) or 0
        last = prices.get(cmd.ticker)
        if not cmd.price or cmd.price <= current:
            return f"{cmd.price or 0:.2f} is not above the stop {current:.2f} (a stop only moves up)", False
        if last is not None and cmd.price >= last:
            return f"{cmd.price:.2f} is not under the last price {last:.2f} (use sell now to sell)", False
        price = px(cmd.price)
        for o in state.open_orders(cmd.ticker, 'exit'):
            if o['order_type'] == 'STOP_LOSS':
                self._replace(o, stop_price=price)
        self.ledger.append('stop_level', ticker=cmd.ticker, stop_price=price, note=why)
        return f"stop {current:.2f} -> {price:.2f}", True

    def plan_path(self):
        """The list to trade now: with extended hours (and no --plan-file), the current session's own list
        (the blended list in the regular session until a session list exists), else the blended list."""
        if not (self.session_plans and self.settings.extended_hours and self.phase):
            return self.plan_file
        path = self.paths.session_plan_file(self.phase)
        if self.phase == 'regular' and not path.exists():
            return self.plan_file
        return path

    def _todays_plan(self) -> list[dict]:
        """The session's plan rows, and in the regular session until pre_list_carry_until today's pre-market list rows
        it lacks (Carried_From 'pre')."""
        rows = self._session_rows()
        if self._own_trades is not None:          # agent off or killed: no rows (cores/agent.py own_trade_rows)
            return self._own_trade_rows(rows)
        until = str(self.settings.pre_list_carry_until or '')
        bridge = risk.bridge_open(self.settings, self.phase, self.now) and self.session_plans
        if not bridge and (not until or self.phase != 'regular' or not self.session_plans or
                           self.now.time() >= datetime.time(*map(int, until.split(':')))):
            return rows
        pre = read_plan(self.paths.session_plan_file('pre'))
        if not pre or str(pre[0].get('Session_Day', ''))[:10] != str(self.day):
            return rows
        if bridge:                              # open_bridge 9:30..entry_start: every Pre-market tab row is carried
            mine = {r.get('Ticker') for r in pre}
            rows = [r for r in rows if r.get('Ticker') not in mine]
        have = {r.get('Ticker') for r in rows}
        extra = [{**r, 'Carried_From': 'pre'} for r in pre if r.get('Ticker') and r['Ticker'] not in have]
        if extra:
            log.info("pre-market list rows carried into the regular session until %s: %s", until,
                     ', '.join(r['Ticker'] for r in extra))
        return rows + extra

    def _own_trade_rows(self, rows: list[dict]) -> list[dict]:
        """An ai_trader core trades only its agent's own trade plan (cores/agent.py own_trade_rows): the list rows
        are the base of its tickers' rows, never traded on their own."""
        from ..cores import agent as core_agent
        cfg, root = self._own_trades
        try:
            return core_agent.own_trade_rows(root, self.now, cfg, self.phase, rows)
        except Exception as error:      # noqa: BLE001 - a bad trade plan never stops a cycle: no own trades then
            log.warning("agent trade plan unreadable: %s", error)
            return []

    def _session_rows(self) -> list[dict]:
        """The plan rows, or [] when the file is not for today's session (a stale plan never trades).
        At the open the regular list is still yesterday's until the 9:30 run writes it (about 9:35), so a
        stale regular list falls back to the blended list, which the pre-open run writes for today's
        regular session."""
        path = self.plan_path()
        rows = read_plan(path)
        if rows and self.phase == 'regular' and path != self.plan_file and \
                str(rows[0].get('Session_Day', ''))[:10] != str(self.day):
            blended = read_plan(self.plan_file)
            if blended and str(blended[0].get('Session_Day', ''))[:10] == str(self.day) and \
                    str(blended[0].get('Session_Phase') or 'regular') == 'regular':
                log.info("Regular list %s is for session %s: trading today's blended list %s until it is written",
                         path, str(rows[0].get('Session_Day', ''))[:10], self.plan_file)
                return blended
        if not rows:
            return []
        day = str(rows[0].get('Session_Day', ''))[:10]
        if day != str(self.day):
            log.warning("Plan %s is for session %s, not today %s: no new entries", path, day, self.day)
            return []
        phase = str(rows[0].get('Session_Phase') or '')
        if self.phase in ('pre', 'post') and phase != self.phase:
            log.warning("Plan %s is the %s list, not the %s one: no new entries", path, phase or 'blended', self.phase)
            return []
        return rows

    def low_since(self, ticker: str, since: datetime.datetime) -> float | None:
        """The lowest price of the ticker's bars that OPENED at or after `since` (the first entry placement), the
        cached true 1 minute bars when bar_cache_mode is on and they are fresh, else this cycle's bars. The bar
        holding `since` never counts: its low may have printed before the order went in (11/04 CMTG: placed
        10:03:09, cancelled 26 s later on the 10:00 5 minute bar's 1.62 low, printed before the buy). The same rule
        as the since-entry highs of the stop mechanics (_held_bars, 11/03): only bars from after the event. A bar
        still forming that opened after `since` counts (all of its trades came after the order); the last-price
        check covers the gap until the next bar opens."""
        day = None
        if self._cache_mode() != 'off':
            try:
                frame = bar_cache.frame(self._cache_dir(), ticker, self.now)
            except Exception:                   # noqa: BLE001 - no cache: this cycle's bars
                frame = None
            if frame is not None:
                frame = plan_rules.bars_to(frame, self.now)
                frame = frame[frame.index.date == self.now.date()]
                if not frame.empty:
                    day = frame
        if day is None:
            bars = getattr(self, '_bars', {}).get(ticker)
            if bars is None or getattr(bars, 'empty', True):
                return None
            day = intraday.today_session(bars, self.now)
        idx = day.index.tz_localize(None) if day.index.tz is not None else day.index
        recent = day[idx >= pd.Timestamp(since)]
        return float(recent['Low'].min()) if not recent.empty else None

    def _bought_tickers(self, settings) -> set:
        """Tickers with a filled (fully or partly) buy today, or this session (max_tickers_scope 'session'): a buy
        cancelled unfilled never counts."""
        state = self.ledger.state()
        first = {}
        for r in self.ledger.records:
            if r['event'] == 'status' and (r.get('filled_qty') or 0) > 0:
                o = state.orders.get(r.get('client_order_id'))
                if o and o['purpose'] == 'entry':
                    first.setdefault(o['ticker'], r['time'])
        if settings.max_tickers_scope == 'session':
            return {t for t, at in first.items()
                    if risk.session_of(datetime.datetime.fromisoformat(at)) == self.phase}
        return set(first)

    def _runner_plan(self, plan: list[dict]) -> list[dict]:
        """Runner mode: this session's biggest gainers that pulled back after a spike (broker/runner.py), from the
        session's movers list (written today) and its own list."""
        movers = []
        path = self.plan_file.parent / f'sip_movers_{self.phase}.csv'
        try:
            if path.exists() and datetime.date.fromtimestamp(path.stat().st_mtime) == self.day:
                movers = read_plan(path)
        except Exception as error:      # noqa: BLE001 - no movers list: the session list alone
            log.warning("runner: movers list %s unreadable (%s)", path, error)
        if self.settings.runner_entry == 'hod_break':
            why = self._runner_hod_closed()
            if why:
                log.info("runner HOD: %s", why)
                return []
        found = self._detector_runners() if self.settings.runner_detector else []
        rows, skipped = runner.plan_rows(runner.candidates(found + movers, plan), self._plan_bars, self.now, self.phase,
                                         self.settings, self.day)
        log.info("runner: %d pullback(s) to try (%s); %d skipped", len(rows),
                 ', '.join(f"{r['Ticker']} +{r['Runner_Gain_Pct']:.0f}%" for r in rows) or 'none', len(skipped))
        return rows

    def _pattern_on(self) -> bool:
        return str(self.settings.pattern_mode or 'off').lower() in ('all', 'edge')

    def _with_patterns(self, row: dict) -> dict:
        """pattern_mode 'all' / 'edge': the patterns on the row's recent 5 minute bars (patterns.signal.pattern_checks,
        pure: the trader's own bars, no fetch); 'edge' keeps only verdict EDGE. The summed scores (clipped to -1..1)
        x pattern_score_weight x 100 move the row's score; the names and the best long pattern's stop are recorded
        (the trader's stop is kept). 'off' or no module: the row unchanged."""
        s = self.settings
        mode = str(s.pattern_mode or 'off').lower()
        if mode not in ('all', 'edge') or pattern_signal_mod is None or not self.phase:
            return row
        bars = self._plan_bars(row['Ticker'])
        if bars is None or getattr(bars, 'empty', True):
            return row
        full = plan_rules.bars_to(bars, self.now)
        cached = self._pattern_frame(row['Ticker'])
        if cached is not None:                  # true 1 minute bars (the provider's are 5 minute)
            full = cached
        items = pattern_signal_mod.pattern_checks(row['Ticker'], self.now.date(), bars=full,
                                                  tfs=CACHE_TFS if cached is not None else ('5m',),
                                                  prev_close=num(row.get('Prev_Close')))
        if mode == 'edge':                  # the allowlist's entry patterns only (use=exit: _pattern_exit)
            items = [i for i in items if i.get('verdict') == 'EDGE' and _pattern_use(i) == 'entry']
        if not items:
            return row
        total = max(-1.0, min(1.0, sum(float(i.get('score') or 0) for i in items)))
        cap = s.pattern_score_weight * 100
        bump = round(total * cap, 2)
        longs = [i for i in items if i.get('direction') == 'long' and i.get('stop')]
        best = max(longs, key=lambda i: float(i.get('score') or 0)) if longs else None
        bearish = [f"{i['name']}@{i['tf']}" for i in items if i.get('direction') == 'short']
        out = {**row, 'Pattern_Bearish': ','.join(dict.fromkeys(bearish)),
               'Pattern_Names': ','.join(dict.fromkeys(f"{i['name']}@{i['tf']}" for i in items)),
               'Pattern_Signal': round(total, 3), 'Pattern_Score_Adj': bump,
               'Pattern_Stop': (best.get('pattern_stop', best.get('stop')) if best else None)}   # the detector's level
        for k in ('Day_Trade_Score', 'Session_Score'):
            if num(row.get(k)) is not None:
                out[k] = round(num(row.get(k)) + bump, 2)
        return out

    def _pattern_exit(self, ticker: str):
        """pattern_mode 'edge' and pattern_exit on: (action 'tighten' | 'exit', the stop level or None, why) for a new
        allowlisted use=exit pattern on the held stock's last closed 1 / 5 minute bars, else None. 'tighten': the stop
        to the last closed 1 minute bar's low. Each pattern acts once ('off': a pattern_warning line only)."""
        s = self.settings
        act = str(getattr(s, 'pattern_exit', 'off') or 'off').lower()
        mode = str(s.pattern_mode or 'off').lower()
        candle = ticker in self._model_entries(candles_mod.CANDLE)     # a candle trade: every exit pattern in 'all'
        if not (mode == 'edge' or (candle and mode == 'all')) or pattern_signal_mod is None or not self.phase:
            return None
        bars = self._plan_bars(ticker)
        if bars is None or getattr(bars, 'empty', True):
            return None
        full = plan_rules.bars_to(bars, self.now)
        closed = full[full.index + pd.Timedelta(minutes=1) <= pd.Timestamp(self.now)]
        if len(closed) < 3:
            return None
        cached = self._pattern_frame(ticker)
        if cached is not None:                  # true 1 minute bars: '1m' patterns on minutes, the low a minute's
            closed = cached[cached.index + pd.Timedelta(minutes=1) <= pd.Timestamp(self.now)]
            if len(closed) < 3:
                return None
        items = [i for i in pattern_signal_mod.pattern_checks(ticker, self.now.date(), bars=closed,
                                                              tfs=CACHE_TFS if cached is not None else ('1m', '5m'))
                 if (i.get('verdict') == 'EDGE' or mode == 'all') and _pattern_use(i) == 'exit'
                 and (mode == 'edge' or i.get('direction') == 'short')]
        new = [i for i in items if (ticker, i['name'], i['tf'], str(i.get('time'))) not in self._pattern_warned]
        if not new:
            return None
        for i in new:
            self._pattern_warned.add((ticker, i['name'], i['tf'], str(i.get('time'))))
        names = ','.join(dict.fromkeys(f"{i['name']}@{i['tf']}" for i in new))
        low = num(closed['Low'].iloc[-1])
        self.ledger.append('pattern_warning', ticker=ticker, patterns=names, action=act, low=low)
        if act == 'exit':
            return 'exit', None, f"exit pattern {names}"
        trig = max((num(i.get('exit_trigger')) for i in new if num(i.get('exit_trigger'))), default=None)
        if act == 'tighten' and trig:           # the pattern's own exit level (book rule): sold at once under it
            return 'tighten', px(trig), f"exit pattern {names}: stop to its exit trigger {trig:.4g}"
        if act == 'tighten' and low:
            return 'tighten', px(low), f"exit pattern {names}: stop to the last bar low {low:.4g}"
        return None

    def _chase_reason(self, ticker: str, last, base) -> str:
        """The chase checks (momentum_fade_block, extended_requires_pullback) on the ticker's closed 5 minute bars
        (the cache's minutes on the provider's grid when fresh, else the provider's); '' to buy."""
        bars = self._plan_bars(ticker)
        if bars is None or getattr(bars, 'empty', True):
            return ''
        full = plan_rules.bars_to(bars, self.now)
        b5 = full[full.index + pd.Timedelta(minutes=5) <= pd.Timestamp(self.now)]
        if base.momentum_fade_block:
            why = plan_rules.momentum_fade(b5, base.momentum_fade_move_pct, int(base.momentum_fade_decline_bars))
            if why:
                return why
        if base.extended_requires_pullback and last:
            return plan_rules.extended_wait(b5, float(last), base.extended_wait_ext_pct, base.extended_wait_near_pct)
        return ''

    def _with_session_volume(self, row: dict) -> dict:
        """A sub-$1 row (sub1_min_dollar_volume) without Session_Volume gets the session's shares from its bars (the
        list rows carry no volume column: 11/02 TLSA was refused at '$ volume 0'); unchanged when the bars have no
        volume (Yahoo's extended hours) or the check is off."""
        if (self.settings.sub1_min_dollar_volume or 0) <= 0 or row.get('Session_Volume') not in (None, ''):
            return row
        price = num(row.get('Reference_Price')) or num(row.get('Close'))
        if price is None or price >= 1 or not self.phase:
            return row
        try:
            full = plan_rules.bars_to(self._plan_bars(row['Ticker']), self.now)
            sess = runner.phase_bars(full[full.index.date == self.now.date()], self.phase)
            vol = float(sess['Volume'].fillna(0).sum()) if 'Volume' in sess else 0.0
        except Exception:                   # noqa: BLE001 - no bars: the check sees no volume and passes it
            return row
        return {**row, 'Session_Volume': vol} if vol > 0 else row

    def _fixed_exits(self, row: dict) -> dict:
        """entry_stop_pct / entry_target_pct > 0: the stop and every target a fixed % from the buy (Buy_Start)."""
        s = self.settings
        stop_pct, tgt_pct = float(s.entry_stop_pct or 0), float(s.entry_target_pct or 0)
        buy = num(row.get('Buy_Start'))
        if not buy or (stop_pct <= 0 and tgt_pct <= 0):
            return row
        out = dict(row)
        if stop_pct > 0:
            out['Stop_Exit'] = px(buy * (1 - stop_pct / 100))
        if tgt_pct > 0:
            for k in ('Sell_Target_1', 'Sell_Target_2', 'Sell_Target_3', 'Sell_Target_4'):
                out[k] = px(buy * (1 + tgt_pct / 100))
        stop, t1 = num(out.get('Stop_Exit')), num(out.get('Sell_Target_1'))
        if stop and t1 and buy > stop:
            out['Reward_Risk'] = round((t1 - buy) / (buy - stop), 2)
        return out

    def _leveraged_row(self, row: dict) -> tuple[dict, str]:
        """leveraged_mode 'on' (broker/leveraged.py): a leveraged sector ETF row read against its holdings (refused when
        too few agree) and sized by its catastrophe stop; other rows, off, or a failed read (fails open): unchanged."""
        s = self.settings
        try:
            if getattr(s, 'leveraged_mode', 'off') != 'on' or not self.phase:
                return row, ''
            got = leveraged.info(row.get('Ticker'))
            if not got:
                return row, ''
            _sector, direction, members = got
            votes = []
            for sym in members:
                full = plan_rules.bars_to(self._plan_bars(sym), self.now)
                if full is None or full.empty:
                    votes.append(None)
                    continue
                today = full[full.index.date == self.now.date()]
                before = full[full.index.date < self.now.date()]
                sess = runner.phase_bars(today, self.phase)
                if sess is None or sess.empty or before.empty:
                    votes.append(None)
                    continue
                votes.append(leveraged.agrees(float(sess['Close'].iloc[-1]), float(before['Close'].iloc[-1]),
                                              runner.session_vwap(sess), direction))
            why = leveraged.breadth_reason(votes, s)
            if why:
                return row, why
            return leveraged.sized_row(row, s), ''
        except Exception as error:      # noqa: BLE001 - the row as before
            log.debug("leveraged: %s", error)
            return row, ''

    def _confirm_row(self, row: dict, bars) -> tuple[dict, str] | None:
        """confirm_entry 'on' (settings.py): (the confirmation entry row, '') or (row, why not yet) for a plain list row
        in the regular session whose price ran confirm_min_run_pct+ over its Buy_Start; None when it does not apply
        (off, another session or time, a model row, no Buy_Start, the price not run away). Never raises."""
        s = self.settings
        try:
            if getattr(s, 'confirm_entry', 'off') != 'on' or self.phase != 'regular' or row.get('Model'):
                return None
            t = self.now.strftime('%H:%M')
            if not (s.regular_entry_not_before <= t < s.confirm_until):
                return None
            buy = num(row.get('Buy_Start'))
            full = plan_rules.bars_to(bars, self.now)
            today = full[full.index.date == self.now.date()]
            sess = runner.phase_bars(today, self.phase)
            if not buy or sess is None or sess.empty:
                return None
            last = float(sess['Close'].iloc[-1])
            if last < buy * (1 + s.confirm_min_run_pct / 100):
                return None
            read, why = runner.pullback_break(sess)
            if why:
                return row, why
            return {**row, **runner.confirm_levels(read, row, s), 'Entry_State': 'Confirmation break'}, ''
        except Exception as error:      # noqa: BLE001 - the plan row as before
            log.debug("confirm entry: %s", error)
            return None

    def _list_runner(self, row: dict) -> tuple[dict, str]:
        """(the row to trade, '') or (row, why not now) for a runner-type list row (list_runner_min_gain_pct): pre-market
        a session-high break with the runner HOD levels and rules (else 'waiting'); the regular session until
        list_runner_regular_until its stop list_runner_stop_mult x as far under the buy. Other rows unchanged."""
        s = self.settings
        only_runner = 'pre-market list row: only its runners carry into the regular session'
        carried_off = row.get('Carried_From') == 'pre'
        if s.list_runner_min_gain_pct <= 0 or not self.phase or row.get('Model') or \
                row.get('Runner_Gain_Pct') is not None:
            return row, (only_runner if carried_off else '')
        bars = self._plan_bars(row['Ticker'])
        if row.get('Carried_From') != 'pre':     # a plain list row that ran away from its limit: the confirmation entry
            crow = self._confirm_row(row, bars)
            if crow is not None:
                return crow
        gain = runner.session_gain(bars, self.now, self.phase)
        if gain is None or gain < s.list_runner_min_gain_pct:
            return row, (only_runner if row.get('Carried_From') == 'pre' else '')
        carried = row.get('Carried_From') == 'pre' and self.phase == 'regular'
        if carried and s.list_runner_pre != 'hod_break':
            return row, only_runner
        if (self.phase == 'pre' or carried) and s.list_runner_pre == 'hod_break':
            full = plan_rules.bars_to(bars, self.now)
            today = full[full.index.date == self.now.date()]
            # a carried pre-market runner: the day's high since 4:00, not the 9:30 one
            sess = today[today.index.time >= datetime.time(4, 0)] if carried else runner.phase_bars(today, self.phase)
            read, why = runner.hod_break(sess, s)
            vmode = pre_vwap_mode(getattr(s, 'list_runner_pre_vwap', 'off'))
            if why and self.phase == 'pre' and not carried and vmode != 'off' and \
                    gain >= s.list_runner_vwap_min_gain_pct:
                try:                                            # no HOD break: a pullback holding the VWAP
                    vread, vwhy = runner.vwap_hold(sess, s)
                    vlevels = runner.vwap_levels(vread, s) if not vwhy else None
                except Exception as error:      # noqa: BLE001 - the check is skipped, never fails the cycle
                    if row['Ticker'] not in self._vwap_warned:
                        self._vwap_warned.add(row['Ticker'])
                        log.warning("%s: pre-market VWAP hold check failed (%s, skipped): %s: %s", row['Ticker'],
                                    vmode, type(error).__name__, error)
                    vread, vlevels, vwhy = None, None, f"VWAP hold check failed ({type(error).__name__})"
                if not vwhy:
                    vrow = {**row, **vlevels, 'Runner_Gain_Pct': round(gain, 2),
                            'Entry_State': VWAP_HOLD}
                    if vmode == 'on':
                        return vrow, ''
                    # shadow: the old refusal stands (nothing below changes); _enter records the would-be entry
                    self._pre_vwap_hit = {'row': vrow, 'read': vread, 'gain': gain,
                                          'bar': str(sess.index[-1]) if len(sess) else ''}
                if vmode == 'on':
                    why = f"{why}; {vwhy}"
            if why:
                return row, f"list runner (+{gain:.0f}%): {why.replace('runner: ', '')}"
            return {**row, **runner.hod_levels(read, s), 'Runner_Gain_Pct': round(gain, 2),
                    'Entry_State': 'List runner HOD break'}, ''
        if self.phase == 'regular' and s.list_runner_stop_mult > 1 and \
                self.now.time() < datetime.time(*map(int, s.list_runner_regular_until.split(':'))):
            buy, stop = num(row.get('Buy_Start')), num(row.get('Stop_Exit'))
            if buy and stop and stop < buy:
                wide = buy - s.list_runner_stop_mult * (buy - stop)
                if s.list_runner_max_stop_pct > 0:      # never more than this under the buy (11/02 INLF: -55 %)
                    wide = max(wide, buy * (1 - s.list_runner_max_stop_pct / 100))
                return {**row, 'Stop_Exit': px(wide),
                        'Entry_State': f"{row.get('Entry_State') or ''} (list runner: stop x{s.list_runner_stop_mult:g})"}, ''
        return row, ''

    # ---- the shared 1 minute bar cache (bar_cache.py; bar_cache_mode off | patterns | all) ----
    def _cache_mode(self) -> str:
        mode = str(getattr(self.settings, 'bar_cache_mode', 'off') or 'off').lower()
        return mode if mode in ('patterns', 'all') else 'off'

    def _cache_dir(self):
        return self._news_root().parent         # the main data root (a dev core shares production's cache)

    def _cache_refresh(self, tickers: list) -> None:
        """Keeps the held / working tickers' minute bars warm: one batched request for the ones due."""
        if self._cache_mode() == 'off' or not tickers or not self.phase:
            return
        got = bar_cache.refresh(self._cache_dir(), tickers, self.now)
        if got.get('asked'):
            log.info("bar cache: %d of %d tickers refreshed in one request (%s)", got.get('written', 0),
                     len(got['asked']), ', '.join(got['asked'][:10]))

    def _pattern_frame(self, ticker: str):
        """The ticker's cached 1 minute bars (naive Eastern, up to now) for the pattern checks when bar_cache_mode
        is on and they are fresh, else None (the caller's bars: the provider's 5 minute bars, on which the '1m'
        patterns otherwise run)."""
        if self._cache_mode() == 'off' or pattern_signal_mod is None:
            return None
        f = bar_cache.frame(self._cache_dir(), ticker, self.now)
        if f is None:
            return None
        f = plan_rules.bars_to(f, self.now)
        return f if len(f) >= 3 else None

    def _cache_first(self, load):
        """bar_cache_mode 'all': a ticker's 5 minute bars from the cache (its minutes on the provider's grid) when
        they are fresh and hold the previous day too, else from the provider as before."""
        def get(symbol):
            f = bar_cache.frame5(self._cache_dir(), symbol, self.now)
            return f if f is not None else load(symbol)
        return get

    def _model_entries(self, model: str) -> set:
        """The tickers entered today with this model (their entry_levels lines carry it)."""
        return {r['ticker'] for r in self.ledger.records if r.get('event') == 'entry_levels'
                and (r.get('model') == model or (r.get('levels') or {}).get('Model') == model)}

    def _candle_plan(self, plan: list[dict]) -> list[dict]:
        """candle_mode: the list's rows and the Alpaca SIP gainers in the price range, each with a triggered long
        book pattern on its closed bars (broker/candles.py), best score first."""
        s = self.settings
        if pattern_signal_mod is None:
            return []
        why = self._candle_closed()
        if why:
            log.info("candles: %s", why)
            return []
        rows = {r['Ticker']: r for r in plan if r.get('Ticker')}
        for g in candles_mod.gainers(self._news_root().parent):
            rows.setdefault(g['Ticker'], {'Ticker': g['Ticker'], 'Price': g.get('Price'), 'Gainer_Change': g.get('Change'),
                                          'Source': 'Alpaca SIP gainers'})
        out, looked = [], 0
        for t, r in rows.items():
            if candles_mod.in_range(r, s) is None:
                continue
            bars = self._plan_bars(t)
            if bars is None or getattr(bars, 'empty', True):
                continue
            full = plan_rules.bars_to(bars, self.now)
            closed = full[full.index + pd.Timedelta(minutes=1) <= pd.Timestamp(self.now)]
            if len(closed) < 3:
                continue
            last = float(full['Close'].iloc[-1])
            if not (float(s.candle_min_price) <= last <= float(s.candle_max_price)):
                continue
            looked += 1
            cached = self._pattern_frame(t)
            if cached is not None:              # true 1 minute bars (the provider's are 5 minute)
                closed = cached[cached.index + pd.Timedelta(minutes=1) <= pd.Timestamp(self.now)]
            items = pattern_signal_mod.pattern_checks(t, self.now.date(), bars=closed,
                                                      tfs=CACHE_TFS if cached is not None else ('1m', '5m'))
            if str(s.pattern_mode or 'off').lower() == 'edge':
                items = [i for i in items if i.get('verdict') == 'EDGE']
            item = candles_mod.pick(items, last, s, _pattern_use)
            if item:
                out.append(candles_mod.row(r, t, item, last, s, self.day, self.phase))
        out.sort(key=lambda r: -float(r.get('Pattern_Signal') or 0))
        log.info("candles: %d triggered of %d in range (%s)", len(out), looked,
                 ', '.join(f"{r['Ticker']} {r['Pattern_Names']}" for r in out[:8]) or 'none')
        return out

    def _candle_closed(self) -> str:
        s = self.settings
        if s.candle_kill:
            return 'candle_kill is on: no new candle entries'
        n = len(self._model_entries(candles_mod.CANDLE))
        if s.candle_max_entries > 0 and n >= s.candle_max_entries:
            return f"{n} candle entries today (candle_max_entries {s.candle_max_entries})"
        return ''

    # ---- the China timing core (china_timing_mode, broker/china_timing.py) ----

    def _trip_settings(self):
        """The settings the automatic kill switch checks: in the China timing core the daily loss is the lower of
        max_daily_loss and china_timing_daily_loss_cap (the core is killed for the day there)."""
        s = self.settings
        if not getattr(s, 'china_timing_mode', False):
            return s
        return dataclasses.replace(s, max_daily_loss=china_mod.daily_cap(s) or s.max_daily_loss)

    def _china_closed(self) -> str:
        """Why no new China timing long may start now ('' when it may): its kill, the day's cap, the session room."""
        s = self.settings
        if s.china_timing_kill:
            return 'china_timing_kill is on: no new China timing entries'
        n = len(self._model_entries(china_mod.CHINA))
        if s.china_timing_max_entries > 0 and n >= s.china_timing_max_entries:
            return f"{n} China timing entries today (china_timing_max_entries {s.china_timing_max_entries})"
        return china_mod.session_room(self.now, self.phase, s, self.SESSION_ENDS)

    def _china_m1(self, ticker: str):
        """Today's closed 1 minute bars of the ticker from the shared bar cache (naive Eastern; empty when none)."""
        from .. import mtf_matrix
        return mtf_matrix.today_bars(self._cache_dir(), ticker, self.now)

    def _china_candidates(self, plan: list[dict]) -> dict:
        """{ticker: (row with the facts, China reason, facts)} of the list's rows and the Alpaca gainers that are
        China small caps at or over china_timing_min_price."""
        rows = {r['Ticker']: r for r in plan if r.get('Ticker')}
        for g in candles_mod.gainers(self._news_root().parent):
            rows.setdefault(g['Ticker'], {'Ticker': g['Ticker'], 'Price': g.get('Price'),
                                          'Gainer_Change': g.get('Change'), 'Source': 'Alpaca SIP gainers'})
        out = {}
        for t, r in rows.items():
            try:
                fx = china_mod.facts(self._news_root(), t)
                why, full = china_mod.china_of(r, fx)
            except Exception as error:      # noqa: BLE001 - a bad fact never stops a cycle
                log.warning("%s: china check failed (%s)", t, error)
                continue
            if not why:
                continue
            price = next((num(full.get(k)) for k in ('Intraday_Last', 'Price', 'Close', 'Reference_Price')
                          if num(full.get(k))), None)
            if price is not None and price < float(self.settings.china_timing_min_price or 0):
                continue
            out[t] = (full, why, fx)
        return out

    def _china_refuse(self, ticker: str, reason: str, row: dict | None = None, **extra) -> None:
        """One 'refused' line per ticker and reason a day (step 3: the core's own entry filter)."""
        if not any(r.get('event') == 'refused' and r.get('ticker') == ticker and r.get('reason') == reason
                   for r in self.ledger.records):
            self.ledger.append('refused', ticker=ticker, reason=reason, step=3, model=china_mod.CHINA,
                               **_tox(row or {}), **extra)

    def _china_plan(self, plan: list[dict]) -> list[dict]:
        """china_timing_mode: the China small caps of the list and the gainers whose grid has
        china_timing_min_aligned+ timeframes bullish and whose last price is over the VWAP, not locked by a
        no-catalyst / toxic first spike; their rows (Model 'china_timing') at the halt-risk size. With
        china_timing_short, the first_spike_short rows for the short trader (self.china_short_rows)."""
        s = self.settings
        self.china_short_rows = []
        why = self._china_closed()
        if why:
            log.info("china_timing: %s", why)
            return []
        cands = self._china_candidates(plan)
        if not cands:
            log.info("china_timing: no China small cap on the list or the gainers")
            return []
        from .. import mtf_matrix
        if mtf_matrix.is_live(self.now):        # the candidates' minute bars up to date in one batched request
            bar_cache.refresh(self._cache_dir(), sorted(cands), self.now)
        out = []
        for t, (full, china, fx) in sorted(cands.items()):
            m1 = self._china_m1(t)
            if m1 is None or len(m1) < 3:
                self._china_refuse(t, 'china_timing: no 1 minute bars', full)
                continue
            last = float(m1['Close'].iloc[-1])
            vw = china_mod.vwap(m1)
            info = {'country': fx.get('Country') or full.get('Country') or '',
                    'sector': fx.get('Sector') or full.get('Sector') or '',
                    'industry': fx.get('Industry') or full.get('Industry') or '', 'china': china,
                    'vwap': round(vw, 4) if vw else None, 'size_dollars': china_mod.effective_dollars(s),
                    'size_note': china_mod.sizing_note(s)}
            at = china_mod.spike(m1, full.get('Prev_Close'), full.get('Avg_Volume_3M'))
            if at is not None:
                kind = china_mod.spike_kind(china_mod.fresh_headline(self._news_root(), t, self.now),
                                            None if self._tox_info() else full.get('Toxicity'), s)
                if kind:
                    if s.china_timing_short:
                        sr = china_mod.short_row(t, m1, at, self.now, s, kind, info)
                        if sr:
                            self.china_short_rows.append(sr)
                    if s.china_timing_post_spike_lock:
                        self._china_refuse(t, f"china_timing: post-spike lock (first spike {pd.Timestamp(at):%H:%M}, "
                                              f"{kind}): no long for the rest of the day", full)
                        continue
            m = self._mtf(t)
            reason = china_mod.entry_reason(m, last, vw, s)
            if reason:
                self._china_refuse(t, reason, full, mtf=mtf_matrix.text(m))
                continue
            info['aligned'] = china_mod.aligned(m)
            info['mtf'] = mtf_matrix.text(m)
            out.append(china_mod.row(full, t, last, s, self.day, self.phase, info))
        log.info("china_timing: %d of %d China small caps pass (%s)", len(out), len(cands),
                 ', '.join(r['Ticker'] for r in out[:8]) or 'none')
        return out

    def _china_exit(self, ticker: str, h, last) -> str:
        """A held China timing long's exit now ('' when none): the hard max loss (the mental stop), the time stop,
        the first confirmed 1 minute reversal after the fill."""
        s = self.settings
        why = china_mod.mental_stop(h.avg_cost, last, s)
        if why:
            return why
        fill = self._entry_fill_time(ticker)
        if not fill:
            return ''
        held = china_mod.held_minutes(fill, self.now)
        if held is not None and s.china_timing_max_hold_min and held >= float(s.china_timing_max_hold_min):
            return f"china_timing time stop: held {held:.0f} min (china_timing_max_hold_min {s.china_timing_max_hold_min:g})"
        m1 = self._china_m1(ticker)
        if m1 is None or len(m1) < 3:
            return ''
        items = []
        if pattern_signal_mod is not None:
            items = pattern_signal_mod.pattern_checks(ticker, self.now.date(), bars=m1, tfs=('1m',), lookback=2)
        return china_mod.reversal(m1, datetime.datetime.fromisoformat(str(fill)), items)

    def _entry_fill_time(self, ticker: str):
        """The time of the first entry fill of the ticker today (its status line), or None."""
        return next((r['time'] for r in self.ledger.records if r.get('event') == 'status' and r.get('ticker') == ticker
                     and (r.get('filled_qty') or 0) > 0 and self._is_entry_order(r.get('client_order_id'))), None)

    def _runner_hod_entries(self) -> set:
        """The tickers bought today as runner HOD breaks (their entry_levels lines carry the model)."""
        return {r['ticker'] for r in self.ledger.records if r.get('event') == 'entry_levels'
                and (r.get('model') == RUNNER_HOD or (r.get('levels') or {}).get('Model') == RUNNER_HOD)}

    def _runner_hod_closed(self, row: dict | None = None) -> str:
        """Why no new runner HOD break may start now ('' when it may): the kill switch, the session, the day's cap.
        A pre-market list row carried into the regular session (pre_list_carry_until) counts as pre-market."""
        s = self.settings
        phase = 'pre' if row and row.get('Carried_From') == 'pre' else self.phase
        if s.runner_kill:
            return 'runner_kill is on: no new runner entries'
        if s.runner_sessions and phase not in s.runner_sessions:
            return f"not in runner_sessions ({', '.join(s.runner_sessions)})"
        n = len(self._runner_hod_entries())
        if s.runner_max_entries > 0 and n >= s.runner_max_entries:
            return f"{n} runner entries today (runner_max_entries {s.runner_max_entries})"
        return ''

    def _runner_hod_time_up(self, ticker: str) -> float | None:
        """Minutes a runner HOD position has been held when that reached runner_time_stop_min, else None."""
        candle = ticker in self._model_entries(candles_mod.CANDLE)
        bounce = ticker in self._model_entries(bounce_mod.LOW_BOUNCE)
        limit = float((self.settings.candle_max_hold_min if candle else self.settings.low_bounce_time_stop_min
                       if bounce else self.settings.runner_time_stop_min) or 0)
        if limit <= 0 or not (candle or bounce or ticker in self._runner_hod_entries()):
            return None
        first = next((r['time'] for r in self.ledger.records if r.get('event') == 'status' and r.get('ticker') == ticker
                      and (r.get('filled_qty') or 0) > 0 and self._is_entry_order(r.get('client_order_id'))), None)
        if not first:
            return None
        try:
            held = (self.now - datetime.datetime.fromisoformat(str(first))).total_seconds() / 60
        except ValueError:
            return None
        return held if held >= limit else None

    def _quota_time_stop(self, ticker: str, h, last) -> str:
        """personal_quota_forced_time_stop_min: '' or the quota_time_stop reason for a forced position held that long
        with no progress (personal_quota.time_stop_reason). The personal quota only; the ticker's latest entry line forced."""
        if int(getattr(self.settings, 'personal_quota_forced_time_stop_min', 0) or 0) <= 0 or not self._quota_on():
            return ''
        line = next((r for r in reversed(self.ledger.records) if r.get('event') == 'entry_levels'
                     and r.get('ticker') == ticker), None)
        if not line or not (line.get('quota') or {}).get('forced'):
            return ''
        start = str(line.get('time') or '')
        first = next((r['time'] for r in self.ledger.records if r.get('event') == 'status'
                      and r.get('ticker') == ticker and str(r.get('time') or '') >= start
                      and (r.get('filled_qty') or 0) > 0 and self._is_entry_order(r.get('client_order_id'))), None)
        try:
            held = (self.now - datetime.datetime.fromisoformat(str(first))).total_seconds() / 60 if first else None
        except ValueError:
            held = None
        lv = line.get('levels') or {}
        high = self._high_since_entry(ticker, self._plan_bars(ticker))
        high = max(x for x in (high, float(last)) if x is not None)
        return quota_mod.time_stop_reason(self.settings, held, h.avg_cost, num(lv.get('Buy_Start')),
                                          num(lv.get('Stop_Exit')), high)

    def _is_entry_order(self, coid) -> bool:
        o = self.ledger.state().orders.get(coid)
        return bool(o) and o.get('purpose') == 'entry'

    def _news_root(self):
        """$OSA_DATA/news of the main data root (a dev core shares production's news database)."""
        import os
        from pathlib import Path
        main = os.environ.get('OSA_CORE_MAIN_DATA')
        return (Path(main) if main else Path(self.paths.data_dir)) / 'news'

    def _detector_runners(self, max_age_sec: float = 180) -> list[dict]:
        """The news runner detector's runners ($OSA_DATA/news/hot/runners.json, python/osa_news runners.py) when it
        is fresh: rows with Ticker, Volume, Runner_Score and the news (News_Hot_Rating / _Title / _Time)."""
        path = self._news_root() / 'hot' / 'runners.json'
        try:
            doc = json.loads(path.read_text(encoding='utf-8'))
            if time.time() - float(doc.get('time') or 0) > max_age_sec:
                return []
            return [dict(r) for r in doc.get('runners') or [] if r.get('Ticker')]
        except Exception:                   # noqa: BLE001 - fail open: bad news data = no runners
            return []

    def _tech_reason(self, row: dict, ticker: str, last, settings) -> str:
        """The technical confirmation gate (techcheck.py) on the stock's live bars, news buys and runners included;
        no bars: the list's own verdict (a list row without one is not refused here)."""
        bars = self._plan_bars(ticker)
        if bars is None or getattr(bars, 'empty', True):
            listed = row.get('Tech_Pass')
            return (str(row.get('Tech_Refusal') or 'technical check failed on the list')
                    if listed is False or str(listed) == 'False' else '')
        out = techcheck.evaluate(row, self.phase, settings, self.now, bars=bars, last=last)
        self._tech_seen = getattr(self, '_tech_seen', {})
        self._tech_seen[ticker] = {'pass': bool(out['Tech_Pass']), 'reasons': out.get('Tech_Reasons'),
                                   'refusal': out.get('Tech_Refusal') or ''}
        mode = str(getattr(getattr(self, 'settings', None), 'pattern_mode', 'off') or 'off').lower()
        if not out['Tech_Pass'] and mode in ('all', 'edge') and pattern_signal_mod is not None:
            filled = self._candle_fill(out, ticker, bars, settings)
            if filled is not None and filled['Tech_Pass']:
                getattr(self, '_candle_passed', set()).add(ticker)   # passed only on the candles: a smaller position
                log.info("%s: technical gate passed on the candles (%s)", ticker, filled['Tech_Reasons'])
                return ''
        return '' if out['Tech_Pass'] else out['Tech_Refusal']

    def _htf_reason(self, ticker: str, last, base) -> str:
        """htf_resistance_block: '' or why (a bearish 4h within htf_resistance_pct under the nearest resistance); the
        context is kept for the entry line ('htf'). Fails open: no bars, no block."""
        from .. import htf_context
        try:
            pair = htf_context.fetch([ticker], self.now.date().isoformat(), self._news_root().parent)[ticker]
            price = float(last) if last else float(pair[1]['Close'].iloc[-1])
            ctx = htf_context.context_at(ticker, self.now, price, pair)
        except Exception as error:          # noqa: BLE001 - no context: no block
            log.warning("%s: higher timeframe context unavailable (%s)", ticker, error)
            return ''
        self._htf_seen = getattr(self, '_htf_seen', {})
        self._htf_seen[ticker] = ctx
        why = htf_context.htf_blocks(ctx, base.htf_resistance_pct)
        return f"higher timeframe: {why}" if why else ''

    # ---- the 9 x 4 indicator checklist (mtf_matrix.py): recorded on the entry line, mtf_gate refuses ----
    def _mtf_on(self) -> bool:
        s = self.settings
        return bool(getattr(s, 'mtf_matrix_record', False) or getattr(s, 'mtf_gate', False))

    def _mtf(self, ticker: str) -> dict:
        """The ticker's checklist now (memoized per minute in mtf_matrix); na on any failure, never raises."""
        from .. import mtf_matrix
        try:
            m = mtf_matrix.for_ticker(ticker, self.now, self._cache_dir())
        except Exception as error:          # noqa: BLE001 - fail open
            m = mtf_matrix.na(f"{type(error).__name__}: {error}")
        return m

    def _mtf_gate(self, ticker: str) -> str:
        """mtf_gate: '' or why the buy is refused (mtf_gate_bear_tfs+ timeframes bear, or the 4h and 5m both bear).
        Fails open: a timeframe without data is 'na' and never counts."""
        s = self.settings
        if not getattr(s, 'mtf_gate', False):
            return ''
        from .. import mtf_matrix
        return mtf_matrix.gate(self._mtf(ticker), int(getattr(s, 'mtf_gate_bear_tfs', 3) or 0),
                               bool(getattr(s, 'mtf_gate_4h_5m', True)), int(getattr(s, 'mtf_gate_min_align', 0) or 0))

    def _score_mode(self) -> bool:
        return str(getattr(self.settings, 'pre_buy_mode', 'vetoes') or 'vetoes').lower() == 'score'

    def _override(self, ticker: str) -> dict:
        """The ticker's manual override in force (broker/overrides.py), {} when none; the first use of each is a
        ledger line 'override' with its actor."""
        from . import overrides
        try:
            o = overrides.load(self.paths.mode_dir(self.mode), self.now).get(str(ticker).upper()) or {}
        except Exception:                   # noqa: BLE001
            return {}
        if o:
            seen = self.__dict__.setdefault('_override_seen', set())
            k = (str(ticker).upper(), o.get('set'), o.get('action'))
            if k not in seen and not any(r.get('event') == 'override' and r.get('ticker') == k[0] and
                                         r.get('set') == k[1] and r.get('action') == k[2] for r in self.ledger.records):
                self.ledger.append('override', ticker=k[0], **o)
            seen.add(k)
        return o

    def _pre_buy(self, ticker: str, row: dict | None, last=None, etype: str | None = None) -> str:
        """The shared pre-buy checks, in order (broker/pre_buy.py): step 1 the hard toxicity flags ('step1 toxicity:
        ...'; nothing else is computed), a manual override (block refuses; allow skips step 2), step 2 the 4-chart
        grid (pre_buy_mode 'vetoes': mtf_gate) or the entry type's weighted score (pre_buy_mode 'score': 'step2
        score 42 < 50: align -10, ...'). Memoized per ticker per minute; fails open."""
        key = (str(ticker).upper(), self.now.strftime('%Y-%m-%dT%H:%M'))
        memo = self.__dict__.setdefault('_pre_memo', {})
        if key in memo:
            return memo[key]
        try:
            why, info = self._tox_step1(ticker, dict(row or {}))
        except Exception as error:          # noqa: BLE001 - fail open
            log.warning("%s: pre-buy toxicity failed (%s)", ticker, error)
            why, info = '', {}
        info = info or {}
        self.__dict__.setdefault('_pre_info', {})[key[0]] = info
        if 'hard_flags' in info:            # the absolute flags only (late annual report, share increase, ATM, shelf)
            why = (f"hard flags {', '.join(map(str, info['hard_flags']))}" + (f" ({why})" if why else '')) \
                if info['hard_flags'] else ''
        if why and self._tox_info():        # toxicity_mode 'info': a shadow line, never a refusal
            self._tox_shadow(ticker, why, info, step=1)
            why = ''
        ov = self._override(ticker)
        if why:
            out = f"step1 toxicity: {why}"
        elif ov.get('action') == 'block':
            out = f"override block: {ov.get('reason') or 'manual'} (by {ov.get('actor')}, until {ov.get('until')})"
        elif ov.get('action') == 'allow':
            out = ''
        elif self._score_mode():
            out = self._score_reason(ticker, row, last, etype)
        else:
            g = self._mtf_gate(ticker)
            out = f"step2 mtf: {g[len('mtf gate: '):] if g.startswith('mtf gate: ') else g}" if g else ''
        if len(memo) > 5000:
            memo.clear()
        memo[key] = out
        return out

    def _profile(self, etype: str | None) -> tuple[str, dict]:
        ptype = pre_buy.profile_type(etype or 'plan_limit')
        return ptype, pre_buy.profiles(getattr(self.settings, 'pre_buy_profiles', None) or {}).get(ptype, {})

    def _score_info(self, ticker: str, row: dict | None, last, etype: str | None) -> dict:
        """The components, the score and the profile of one candidate (pre_buy_mode 'score'; also recorded on the
        entry line). Never raises."""
        from .. import htf_context, mtf_matrix
        ptype, prof = self._profile(etype)
        try:
            m = self._mtf(ticker)
            m1 = mtf_matrix.today_bars(self._cache_dir(), ticker, self.now)
            price = float(last) if last else (float(m1['Close'].iloc[-1]) if len(m1) else num((row or {}).get('Close')))
            b5 = mtf_matrix.resample(m1, 5, self.now) if len(m1) else None
            turn = self._turnover(ticker, row)
            ctx = None
            try:
                pair = htf_context.fetch([ticker], self.now.date().isoformat(), self._cache_dir())[ticker]
                ctx = htf_context.context_at(ticker, self.now, price, pair) if price else None
            except Exception:               # noqa: BLE001 - no higher timeframe component
                pass
            info = self.__dict__.get('_pre_info', {}).get(str(ticker).upper()) or {}
            if self._tox_info():            # toxicity_mode 'info': no toxicity / flag input in the score
                info = {k: v for k, v in info.items() if k not in ('toxicity', 'flags')}
                row = {**(row or {}), 'Toxicity': None}
            comps = pre_buy.components(m, row, info, price, b5, turn, ctx,
                                       htf_pct=getattr(self.settings, 'htf_resistance_pct', 5.0))
            sw = pre_buy.switch_context(m, price, turn, info, row)
            total, veto, parts = pre_buy.score(comps, prof, sw)
            return {'type': ptype, 'score': total, 'threshold': prof.get('threshold', pre_buy.BASE), 'veto': veto,
                    'parts': parts, 'components': comps, 'switches': [k for k, v in sw.items() if v],
                    'reason': pre_buy.score_reason(comps, prof, sw), 'daily_bearish': m.get('daily_bearish'),
                    'exits': prof.get('exits') or {}}
        except Exception as error:          # noqa: BLE001 - fail open
            log.warning("%s: pre-buy score failed (%s)", ticker, error)
            return {'type': ptype, 'na': str(error)[:120], 'reason': ''}

    def _score_reason(self, ticker: str, row: dict | None, last, etype: str | None) -> str:
        sc = self._score_info(ticker, row, last, etype)
        self.__dict__.setdefault('_score_seen', {})[str(ticker).upper()] = sc
        return f"step2 {sc['reason']}" if sc.get('reason') else ''

    def _entry_extras(self, ticker: str, row: dict, etype: str, full: bool | None = None,
                      shares: int | None = None) -> dict:
        """What the entry line carries besides the levels: the grid ('mtf'), the pre-buy score ('pre_buy': type,
        score, contributions, the profile's exits, the daily_bearish flag), the mover feature and the shadow-only
        rules (no trading effect; the fuel-left fields on every entry: _fuel_shadow; the Alpaca tape fields where the
        broker has depth reads: _depth_shadow) and, with book_narrative on, the book narrative (buckets only). Never
        raises."""
        out = {}
        fuel = self._fuel_shadow(ticker, full)
        fuel.update(self._depth_shadow(ticker))
        try:
            turn = self._turnover(ticker, row)
            out['mover'] = {'turnover_pct_float': turn}
            if self._mtf_on() or self._score_mode():
                from .. import mtf_matrix
                m = self._mtf(ticker)
                out['mtf'] = {**mtf_matrix.compact(m), 'turnover_pct_float': turn}
                sc = self.__dict__.get('_score_seen', {}).get(str(ticker).upper()) or \
                    self._score_info(ticker, row, self._prices.get(ticker), etype)
                out['pre_buy'] = {k: sc.get(k) for k in ('type', 'score', 'threshold', 'parts', 'components',
                                                          'daily_bearish', 'exits') if k in sc}
                out['shadow'] = pre_buy.shadow(m, self._prices.get(ticker), turn)
        except Exception as error:          # noqa: BLE001
            log.warning("%s: entry extras failed (%s)", ticker, error)
        out['shadow'] = {**(out.get('shadow') or {}), **fuel, **self._analogs_shadow(ticker, row)}
        out.update(self._book_narrative(ticker, self._prices.get(ticker), shares, 'BUY', 'entry',
                                        row.get('Stop_Exit')))
        out.update(self._staff_fields(ticker, row))
        out.update(self._crowdfunding_fields(ticker, row))
        return out

    def _staff_prime(self, plan) -> None:
        """At the cycle start: when a list row has no Employees columns (a list written before them), read the nightly
        facts cache and the Yahoo profile disk cache once a day (files only, no request) for _staff_fields. Never
        raises."""
        try:
            box = self.__dict__.setdefault('_emp_record', {})
            if box.get('day') == self.day or all('Employees' in r or 'Tiny_Staff' in r for r in plan or []):
                return
            import os
            from .. import employees
            main = os.environ.get('OSA_CORE_MAIN_DATA') or str(self.paths.data_dir)
            box.update(day=self.day, record=employees.read_record(main))
        except Exception as error:          # noqa: BLE001 - evidence only
            log.warning("employees record not read (%s)", error)

    def _staff_fields(self, ticker: str, row: dict) -> dict:
        """Employees as evidence (osa_sip/employees.py, design rule 11/14; never a gate): employees, employees_source,
        tiny_staff, tiny_lab on the entry line. From the list row's Employees columns, else the record _staff_prime
        read at the cycle start (memory only here: no file read in the buy path). Unknown = None. Never raises."""
        from .. import employees
        try:
            mx = employees.max_of(self.settings)
            if 'Employees' in (row or {}) or 'Tiny_Staff' in (row or {}):
                return employees.ledger_fields(row, ticker, None, mx)
            box = self.__dict__.get('_emp_record') or {}
            return employees.ledger_fields(row, ticker, box.get('record') if box.get('day') == self.day else None, mx)
        except Exception as error:          # noqa: BLE001 - evidence only
            log.warning("%s: employees fields failed (%s)", ticker, error)
            return {}

    def _crowdfunding_prime(self, plan) -> None:
        """At the cycle start: when a list row has no Crowdfunded_Origin column (a list written before it), read the
        nightly crowdfunding cache once a day (a file, no request) for _crowdfunding_fields. Never raises."""
        try:
            box = self.__dict__.setdefault('_cf_record', {})
            if box.get('day') == self.day or all('Crowdfunded_Origin' in r for r in plan or []):
                return
            import os
            from .. import crowdfunding
            main = os.environ.get('OSA_CORE_MAIN_DATA') or str(self.paths.data_dir)
            box.update(day=self.day, record=crowdfunding.read_record(main))
        except Exception as error:          # noqa: BLE001 - evidence only
            log.warning("crowdfunding record not read (%s)", error)

    def _crowdfunding_fields(self, ticker: str, row: dict) -> dict:
        """Crowdfunded origin as evidence (osa_sip/crowdfunding.py, design rule 11/14; never a gate): crowdfunded_origin,
        crowdfunding_forms, crowdfunding_first, crowdfunding_last on the entry line, from the list row's columns, else
        the record _crowdfunding_prime read at the cycle start (memory only here). Unknown = None. Never raises."""
        try:
            from .. import crowdfunding
            if 'Crowdfunded_Origin' in (row or {}):
                return crowdfunding.ledger_fields(row, ticker)
            box = self.__dict__.get('_cf_record') or {}
            return crowdfunding.ledger_fields(row, ticker, box.get('record') if box.get('day') == self.day else None)
        except Exception as error:          # noqa: BLE001 - evidence only
            log.warning("%s: crowdfunding fields failed (%s)", ticker, error)
            return {}

    # ---- explosive runner mode and the big gainer exit (broker/explosive.py) ----

    def _explosive_daily(self, ticker: str) -> tuple:
        """(the 20 day average daily volume, the previous daily close) from htf_context's cached daily bars (split
        adjusted; the score's own fetch), memoized per day; (None, None) without them."""
        key = (str(ticker).upper(), str(self.day))
        memo = self.__dict__.setdefault('_adv_memo', {})
        if key not in memo:
            try:
                from .. import htf_context
                daily, _ = htf_context.fetch([key[0]], self.now.date().isoformat(), self._cache_dir())[key[0]]
                memo[key] = (explosive.avg_daily_volume(daily, self.now.date()),
                             explosive.daily_close(daily, self.now.date()))
            except Exception as error:      # noqa: BLE001 - no daily bars: the row cannot qualify
                log.warning("%s: no daily bars for the explosive runner check (%s)", ticker, error)
                memo[key] = (None, None)
        return memo[key]

    def _explosive_check(self, row: dict, last=None) -> dict:
        """The qualifying reads ({'gain_pct', 'rvol', 'vwap', 'ema9', ...}) when the row is an explosive runner now
        (explosive_runner shadow / on, a session of explosive_sessions), else {}. Memoized per ticker per minute;
        never raises."""
        s = self.settings
        if s.explosive_runner not in ('shadow', 'on') or self.phase not in (s.explosive_sessions or []) or \
                row.get('Model') or row.get('Runner_Gain_Pct') is not None:
            return {}
        ticker = str(row.get('Ticker') or '').upper()
        key = (ticker, self.now.strftime('%Y-%m-%dT%H:%M'))
        memo = self.__dict__.setdefault('_explosive_memo', {})
        if key in memo:
            return memo[key]
        out = {}
        try:
            bars = self._plan_bars(ticker)
            etf = self._fast_etf(ticker)
            f = explosive.features(bars, self.now, None)
            if not f or f['gain_pct'] >= explosive.thresholds(s, etf)[0]:  # the cheap check first
                adv, close = self._explosive_daily(ticker)
                f = explosive.features(bars, self.now, adv, close)
            if f and f['gain_pct'] >= explosive.thresholds(s, etf)[0]:
                news = False
                try:
                    news = self.news_gate().qualifying(ticker) is not None
                except Exception:           # noqa: BLE001 - no news database: no news
                    pass
                miss = explosive.misses(f, s, self.phase, etf, news)
                if miss:
                    log.info("%s: explosive runner check +%.0f%%: %s", ticker, f['gain_pct'], '; '.join(miss))
                else:
                    out = {**f, 'etf': etf, 'news': news}
        except Exception as error:          # noqa: BLE001 - fail closed: no runner mode
            log.warning("%s: explosive runner check failed (%s)", ticker, error)
        memo[key] = out
        return out

    def _explosive_levels(self, f: dict, last) -> tuple[float, float, float]:
        s = self.settings
        entry = explosive.entry_price(float(last or f['close']), s)
        return entry, explosive.stop_level(f, entry, s), explosive.cap_level(entry, s)

    def _explosive_row(self, row: dict, f: dict, last) -> dict:
        """The row traded as an explosive runner: one buy near the last price, its own stop, the cap as the only
        target (no Target 1 sale) and the trailed exit plan."""
        entry, stop, cap = self._explosive_levels(f, last)
        out = {**row, 'Buy_Start': entry, 'Add_Price': entry, 'Stop_Exit': stop, 'Sell_Target_1': cap,
               'Sell_Target_2': cap, 'Reward_Risk': round((cap - entry) / (entry - stop), 2) if entry > stop else None,
               'Entry_Style': 'Full size', 'Exit_Plan': explosive.RUNNER, 'Trail_Cap': cap,
               'Entry_State': f"Explosive runner +{f['gain_pct']:.0f}% (volume {f.get('rvol')}x)"}
        if 'direction' in (self.settings.explosive_skip or []) and row.get('Direction') == 'Bearish':
            # the daily direction is yesterday's bar's trend (11/05 LABT +143 % at 09:40 refused 'daily direction
            # is bearish'): a trend-alignment gate like step 2, so it is skipped with it
            out.update(Direction='Runner', List_Direction=row.get('Direction'))
        return out

    def _tier_shares(self, row: dict, settings, own_model: bool) -> int:
        """tier_sizing on (never live): the share count of a buy at or under price_tier_max (tier_shares, or the first
        runner_ladder_shares step), capped by runner_max_volume_pct of the session volume; 0 = dollar sizing."""
        s = self.settings
        if getattr(s, 'tier_sizing', 'off') != 'on' or self.mode == 'live' or own_model:
            return 0
        buy, cap = num(row.get('Buy_Start')), float(getattr(s, 'price_tier_max', 0) or 10.0)
        if not buy or buy > cap:
            return 0
        ladder = [int(x) for x in (s.runner_ladder_shares or []) if int(x) > 0]
        shares = ladder[0] if ladder else int(s.tier_shares)
        vol = num(row.get('Session_Volume')) or num(row.get('Volume'))
        if vol and s.runner_max_volume_pct > 0:
            shares = min(shares, int(vol * s.runner_max_volume_pct / 100))
        return max(0, shares)

    def _low_bounce_plan(self, plan: list[dict], prices: dict) -> list[dict]:
        """P6 (broker/low_bounce.py): each premium-tier row down on the day whose last closed 5 minute bar is the first
        higher low after the session-low flush gets a 'low_bounce' ledger line; with low_bounce on it is traded as a
        low_bounce row (its own levels, first in the plan, the list row dropped). At most low_bounce_max_tries a name
        a day, none within low_bounce_no_entry_min of the flatten. Never raises."""
        s = self.settings
        cut = datetime.datetime.combine(self.now.date(), risk.hhmm(s.flatten_at)) - \
            datetime.timedelta(minutes=float(s.low_bounce_no_entry_min))
        if self.now >= cut:
            return plan
        premium = explosive.premium_names(self._cache_dir())
        seen = {(r.get('ticker'), r.get('bar')) for r in self.ledger.records if r.get('event') == 'low_bounce'}
        tries = {}
        for r in self.ledger.records:
            if r.get('event') == 'low_bounce':
                tries[r['ticker']] = tries.get(r['ticker'], 0) + 1
        state = self.ledger.state()
        busy = set(state.held()) | {o['ticker'] for o in state.open_orders(purpose='entry')}
        out = []
        for row in plan:
            ticker = str(row.get('Ticker') or '').upper()
            if row.get('Model') or not (explosive.premium_row(row) or ticker in premium) or ticker in busy:
                continue
            try:
                bars = self._plan_bars(ticker)
                day = bounce_mod.session5(bars, self.now)
                hit = bounce_mod.trigger(day)
                if not hit or (ticker, hit['bar']) in seen or tries.get(ticker, 0) >= int(s.low_bounce_max_tries):
                    continue
                last = num(prices.get(ticker)) or hit['close']
                pc = explosive.prev_close(bars, self.now) or self._explosive_daily(ticker)[1]
                if not pc or last >= pc:
                    continue                    # only a name down on the day
                lv = bounce_mod.levels(last, s, bounce_mod.rth_vwap(day))
            except Exception as error:          # noqa: BLE001
                log.warning("%s: low bounce check failed (%s)", ticker, error)
                continue
            self.ledger.append('low_bounce', ticker=ticker, mode=s.low_bounce, bar=hit['bar'], last=last,
                               prev_close=round(pc, 4), session_low=hit['session_low'], flush_high=hit['flush_high'],
                               entry=lv['Buy_Start'], target=lv['Sell_Target_1'], stop=lv['Stop_Exit'],
                               time_stop_min=s.low_bounce_time_stop_min)
            log.info("%s: low bounce (%s) at %s: buy %s, target %s, stop %s, session low %s", ticker, s.low_bounce,
                     hit['bar'], lv['Buy_Start'], lv['Sell_Target_1'], lv['Stop_Exit'], hit['session_low'])
            if s.low_bounce == 'on':
                out.append({**row, **lv, 'Model': bounce_mod.LOW_BOUNCE, 'Entry_Style': 'Full size',
                            'Entry_State': 'Session low bounce', 'Intraday_Last': last})
                self.__dict__.setdefault('_bounce_now', set()).add(ticker)
        if not out:
            return plan
        mine = {r['Ticker'] for r in out}
        return out + [r for r in plan if r.get('Ticker') not in mine]

    def _price_tier_reason(self, ticker: str, row: dict, last=None) -> str:
        """price_tier_max / price_tier_sessions: '' or 'price tier: over $10, not premium' for a buy over the cap in
        a covered session, unless the ticker is premium-tier or a fast 3x ETF."""
        s = self.settings
        cap = float(getattr(s, 'price_tier_max', 0) or 0)
        if cap <= 0 or not self.phase or (getattr(s, 'price_tier_sessions', 'all') == 'pre' and self.phase != 'pre'):
            return ''
        price = num(row.get('Buy_Start')) or num(last) or num(row.get('Reference_Price')) or num(row.get('Close'))
        if price is None or price <= cap:
            return ''
        if explosive.premium_row(row) or str(ticker).upper() in explosive.premium_names(self._cache_dir()) or \
                self._fast_etf(ticker):
            return ''
        exempt = [x.strip() for x in str(getattr(s, 'price_tier_exempt', '') or '').split(',') if x.strip()]
        if explosive.exempt_slot(row, exempt):  # a gainer / news / ETF / pick spot of the list (personal option 1)
            return ''
        return f"price tier: over ${cap:g}, not premium ({price:.2f})"

    def _shadowed(self, ticker: str, reason: str, skipped: list) -> str:
        """gate_shadow (personal 12/07: a rating is an input, never a filter by itself; the 30-day replay): a refusal that
        starts with one of its prefixes only logs (event gate_shadow) and the entry goes on to the next gates."""
        if not reason:
            return reason
        for g in getattr(self.settings, 'gate_shadow', None) or []:
            if isinstance(g, str) and g and reason.startswith(g):
                self.ledger.append('gate_shadow', ticker=ticker, reason=reason)
                skipped.append(reason + ' (shadow)')
                return ''
        return reason

    def _align_bypass(self, ticker: str, row: dict | None, why: str) -> bool:
        """align_bypass: True ('on') when the step 2 refusal of a list-spot / gainers-screen / news row would pass
        without its align component and the VWAP guard holds; 'shadow' writes the align_bypass line and returns False.
        One line per ticker, outcome and minute."""
        mode = getattr(self.settings, 'align_bypass', 'off')
        if mode not in ('shadow', 'on') or not str(why).startswith('step2 score') or not row:
            return False
        exempt = [x.strip() for x in str(getattr(self.settings, 'price_tier_exempt', '') or '').split(',') if x.strip()]
        why_row = explosive.exempt_slot(row, exempt + ['gainer', 'news', 'etf', 'pick', 'gainer_screen'])
        if not why_row:
            return False
        sc = self.__dict__.get('_score_seen', {}).get(str(ticker).upper()) or {}
        parts = dict(sc.get('parts') or [])
        align = float(parts.get('align', 0) or 0)
        score, th = sc.get('score'), sc.get('threshold')
        if score is None or th is None or sc.get('veto') not in (None, '', 'align'):
            return False
        without = round(float(score) - align, 1)
        if without < float(th):
            ok, guard = False, f"score without align {without:g} < {float(th):g}"
        else:
            ok, guard = explosive.vwap_guard(self._plan_bars(ticker), self.now, self.settings)
        key = (str(ticker).upper(), ok, self.now.strftime('%H:%M'))
        seen = self.__dict__.setdefault('_align_seen', set())
        if key not in seen:
            seen.add(key)
            self.ledger.append('align_bypass', ticker=ticker, mode=mode, passed=ok, spot=why_row, reason=why,
                               score=score, align=align, without_align=without, threshold=th, guard=guard)
        if ok and mode == 'on':
            self.__dict__.setdefault('_align_now', set()).add(ticker)
            return True
        return False

    def _step2_waived(self, ticker: str, why: str) -> bool:
        """A step 2 refusal of an explosive runner's buy (explosive_runner on, 'step2' in explosive_skip): the ticker
        qualified this cycle or its latest entry levels are the runner's; or an align bypass buy (align_bypass on:
        passed this cycle, or its entry levels carry Align_Bypass); or a low bounce buy (low_bounce on)."""
        if not str(why).startswith('step2 '):
            return False
        if getattr(self.settings, 'align_bypass', 'off') == 'on' and (
                ticker in self.__dict__.get('_align_now', set()) or self._levels(ticker, {}).get('Align_Bypass')):
            return True
        if ticker in self.__dict__.get('_bounce_now', set()) or (
                self.settings.low_bounce == 'on' and ticker in self._model_entries(bounce_mod.LOW_BOUNCE)):
            return True                         # a low bounce buy: mean reversion, no step 2
        if self.settings.explosive_runner != 'on' or 'step2' not in (self.settings.explosive_skip or []):
            return False
        if ticker in self.__dict__.get('_explosive_now', set()):
            return True
        return self._levels(ticker, {}).get('Exit_Plan') == explosive.RUNNER

    def _bot_on(self) -> bool:
        """bot_toolkit 'shadow', or 'auto' (the default) on the production core's paper trader only (no
        OSA_CORE_MAIN_DATA: not a dev core), so one ledger logs the bot toolkit lines."""
        mode = getattr(self.settings, 'bot_toolkit', 'off')
        if mode == 'auto':
            import os
            return self.mode == 'paper' and not os.environ.get('OSA_CORE_MAIN_DATA')
        return mode == 'shadow'

    def _bot_shadow(self) -> None:
        """bot_toolkit 'shadow' (osa_sip/bots/shadow.py): today's level map (var/osa_sip_run_cpp/level_map.json),
        the map's tickers + SPY kept in the bar cache, the shadow engine run over today's closed 1 minute bars, and
        the 'bot_shadow' / 'bot_group_sync' lines this ledger does not have yet (the engine is deterministic on the
        bars, so a new Trader every cycle logs each line once). No map for today: nothing. Never an order, never
        raises."""
        try:
            from ..bots import levels as bot_levels, shadow as bot_shadow
            doc = bot_levels.read_map(self._cache_dir(), self.day)
            if not doc or not doc.get('tickers'):
                return
            tickers = sorted(set(doc['tickers']) | {'SPY'})
            self._cache_refresh(tickers)
            per = {t: bot_levels.et_rows(bar_cache.read(self._cache_dir(), self.day, t)) for t in tickers}
            end = pd.Timestamp(self.now).floor('min').to_pydatetime().replace(tzinfo=None)
            eng = bot_shadow.Engine(doc, bot_shadow.Params.from_settings(self.settings))
            out = []
            for ts, rows in bot_shadow.minutes(per, datetime.datetime.combine(self.day, datetime.time(4, 0)),
                                               end):            # bars closed by now
                out += eng.feed_minute(ts, rows)
            ident = lambda e, r: (e, r.get('stage'), r.get('side'), r.get('ticker'), r.get('key'), r.get('at'))  # noqa: E731
            have = {ident(r['event'], r) for r in self.ledger.records
                    if r.get('event') in (bot_shadow.EVENT, bot_shadow.SYNC_EVENT)}
            for e, r in out:
                if ident(e, r) not in have:
                    self.ledger.append(e, **r)
        except Exception as error:          # noqa: BLE001
            log.warning("bot toolkit shadow failed (%s)", error)

    def _explosive_shadows(self, ticker: str | None = None) -> dict:
        """{ticker: the open runner_shadow record} (no runner_shadow_exit after it)."""
        out = {}
        for r in self.ledger.records:
            if r.get('event') == 'runner_shadow' and (ticker is None or r.get('ticker') == ticker):
                out[r['ticker']] = r
            elif r.get('event') == 'runner_shadow_exit' and (ticker is None or r.get('ticker') == ticker):
                out.pop(r['ticker'], None)
        return out

    def _explosive_shadow(self, ticker: str, row: dict, f: dict, last) -> None:
        """explosive_runner 'shadow': a runner_shadow line with the would-be buy, stop, size and exit plan (one open
        shadow per ticker, at most 2 a day). Never changes an order."""
        if self._explosive_shadows(ticker):
            return
        if sum(1 for r in self.ledger.records if r.get('event') == 'runner_shadow' and r.get('ticker') == ticker) >= 2:
            return
        s = self.settings
        entry, stop, cap = self._explosive_levels(f, last)
        sized = dataclasses.replace(s, max_position_dollars=s.max_position_dollars * max(0.0, s.explosive_size_factor))
        shares = planner.position_size([entry], stop, sized)
        self.ledger.append('runner_shadow', ticker=ticker, entry=entry, stop=stop, cap=cap, shares=shares,
                           session=self.phase, reads=f,
                           list_levels={k: row.get(k) for k in ('Buy_Start', 'Stop_Exit', 'Sell_Target_1')},
                           exit_plan=f"no Target 1; out on {s.explosive_trail_closes} 5m closes under EMA9, the "
                                     f"stop {stop} or the flatten; cap {cap}")
        log.info("%s: explosive runner (shadow): would buy %d at %s, stop %s", ticker, shares, entry, stop)

    def _explosive_shadow_follow(self) -> None:
        """Each open runner shadow: a runner_shadow_exit line once its stop, its EMA9 trail or the session's manage
        end would have sold it (price, why, P&L at the would-be size). Never raises."""
        try:
            opened = self._explosive_shadows()
        except Exception:                   # noqa: BLE001
            return
        n = int(self.settings.explosive_trail_closes)
        manage_end, _ = risk.end_times(self.settings)
        for ticker, r in opened.items():
            try:
                since = pd.Timestamp(datetime.datetime.fromisoformat(r['time']))
                if since.tzinfo is not None:
                    since = since.tz_convert('America/New_York').tz_localize(None)
                day = explosive.today(self._plan_bars(ticker), self.now)
                held = day[day.index >= since.floor('5min')] if not day.empty else day
                out = None
                count = 0
                for t, b in held.iterrows():
                    if float(b['Low']) <= r['stop']:
                        out = (t + pd.Timedelta(minutes=5), min(float(r['stop']), float(b['Open'])), 'stop')
                        break
                    count = count + 1 if float(b['Close']) < float(b['EMA9']) else 0
                    if count >= n:
                        out = (t + pd.Timedelta(minutes=5), float(b['Close']), f"{n} 5m closes under EMA9")
                        break
                if out is None and self.now.time() >= risk.hhmm(manage_end):
                    price = self._prices.get(ticker) if getattr(self, '_prices', None) else None
                    if price is None and not held.empty:
                        price = float(held['Close'].iloc[-1])
                    if price is not None:
                        out = (pd.Timestamp(self.now), float(price), 'flatten')
                if out is None:
                    continue
                at, price, why = out
                shares = int(r.get('shares') or 0)
                self.ledger.append('runner_shadow_exit', ticker=ticker, entry_time=r['time'], entry=r['entry'],
                                   exit=px(price), exit_time=at.isoformat(), why=why, shares=shares,
                                   pnl=round(shares * (price - r['entry']), 2),
                                   pct=round((price / r['entry'] - 1) * 100, 2) if r['entry'] else None)
            except Exception as error:      # noqa: BLE001
                log.warning("%s: runner shadow follow-up failed (%s)", ticker, error)

    # ---- list_runner_pre_vwap 'shadow' (11/10): the VWAP hold's would-be entries, no orders, no trader state ----
    @contextlib.contextmanager
    def _side_effect_free(self):
        """Runs the gate checks of a shadow record without leaving a trace: no ledger line (appends are dropped) and
        the trader's own memos / caches (its dict, set and list attributes) put back as they were, in place."""
        before = dict(self.__dict__)
        saved = {k: (v.copy() if isinstance(v, (dict, set)) else list(v)) for k, v in before.items()
                 if isinstance(v, (dict, set, list))}
        self.ledger.append = lambda event, **data: {}      # an instance attribute over Ledger.append
        try:
            yield
        finally:
            try:
                del self.ledger.append
            except AttributeError:
                pass
            for k in [k for k in self.__dict__ if k not in before]:
                del self.__dict__[k]
            for k, v in before.items():
                self.__dict__[k] = v
                if k in saved:
                    if isinstance(v, list):
                        v[:] = saved[k]
                    else:
                        v.clear()
                        v.update(saved[k])

    def _pre_vwap_size(self, row: dict, base, size: float):
        """(intents, settings) the VWAP hold would be bought with: the runner HOD sizing of _enter (runner_position_dollars
        cut by the extended hours factor, a losing session, the owner, step 1's cap and the plan's % of capital)."""
        state = self.ledger.state()
        st = base
        cuts = [st.ext_size_factor if self.extended else 1.0, size if size < 1 else 1.0, self.human.size(row['Ticker']),
                self._tox_size_factor(row['Ticker'])]
        for f in cuts:
            if f < 1:
                st = dataclasses.replace(st, max_risk_per_trade=st.max_risk_per_trade * f,
                                         max_position_dollars=st.max_position_dollars * f)
        cap = plan_rules.position_cap(st, state.start_cash)
        if cap is not None:
            st = dataclasses.replace(st, max_position_dollars=min(st.max_position_dollars, cap))
        cut = st.max_position_dollars / base.max_position_dollars if base.max_position_dollars > 0 else 1.0
        st = dataclasses.replace(st, max_position_dollars=st.runner_position_dollars * max(0.0, min(1.0, cut)))
        return planner.entry_intents(row, strategy.FULL, st, self.day, 'ALL' if self.extended else 'CORE'), st

    def _pre_vwap_gates(self, ticker: str, row: dict, last, intents, st, prices: dict, base) -> tuple[dict, dict]:
        """({gate: why} of the later checks that WOULD refuse the VWAP hold entry (none: it would have been placed),
        the news state), each read without side effects (_side_effect_free; settled cash from the ledger only, no
        broker call)."""
        out, news = {}, {}
        state = self.ledger.state()

        def check(name, fn):
            try:
                why = fn()
            except Exception as error:      # noqa: BLE001 - a shadow never stops a cycle
                why = f"check failed: {error}"
            if why:
                out[name] = str(why)

        with self._side_effect_free():
            check('kill', lambda: 'kill switch tripped' if self.kill.tripped() else '')
            check('traded', lambda: 'already traded today' if ticker in state.tickers_traded() else '')
            check('locked_out', lambda: 'broker refused it this session' if risk.locked_out(state, ticker, self.phase)
                  or state.ticker_rejects(ticker, self.phase, 'entry') else '')
            check('pre_buy', lambda: self._pre_buy(ticker, row, last, entry_type(row)))   # step 1 toxicity, step 2
            check('human', lambda: self.human.blocked(ticker))
            check('eligible', lambda: planner.eligible(row, base))
            check('news', lambda: self._gate_reason(ticker, 'long', self.phase, row))
            check('price_tier', lambda: self._price_tier_reason(ticker, row, last))
            if getattr(base, 'tech_gate', True) or base.news_tech_gate:
                check('tech', lambda: self._tech_reason(row, ticker, last, base))
            check('runner', lambda: self._runner_hod_closed(row))
            check('positions', lambda: '; '.join(risk.check_entry(intents, row, state, st, None, prices)))
            try:                            # the news gate without the VWAP hold's news-only exemption
                news['strict_gate'] = self.news_gate().reason(ticker, 'long', self.phase, news_only=True)
            except Exception as error:      # noqa: BLE001
                news['strict_gate'] = f"check failed: {error}"
        return out, news

    def _pre_vwap_shadow(self, ticker: str, hit: dict, prices: dict, base, size: float) -> None:
        """list_runner_pre_vwap 'shadow': one pre_vwap_shadow record of the would-be entry (the first of the session,
        then an update when the setup fires again on a later bar at other levels). Never raises, never orders."""
        from . import pre_vwap_shadow as pvs
        try:
            row, read = hit['row'], hit['read']
            path = pvs.path_for(self.paths, self.mode, self.day)
            last = prices.get(ticker)
            intents, st = self._pre_vwap_size(row, base, size)
            rec = pvs.make_record(ticker, self.now, self.phase, row, read, hit['gain'], hit.get('bar') or '', last,
                                  intents, self.settings)
            kind = pvs.kind_for(pvs.read(path, ticker=ticker, phase=self.phase), rec)
            if not kind:
                return
            gates, news = self._pre_vwap_gates(ticker, row, last, intents, st, prices, base)
            rec.update(kind=kind, would_refuse=gates, would_place=not gates,
                       news=pvs.news_state(row, gates.get('news', ''), news.get('strict_gate', ''),
                                           bool(getattr(self.settings, 'list_runner_vwap_news_exempt', True))),
                       toxicity=_tox(row))
            pvs.append(path, rec)
            log.info("%s: pre-market VWAP hold (shadow, %s): would buy %d at %s, stop %s, target %s%s", ticker, kind,
                     rec['shares'], rec['entry'], rec['stop'], rec['target'],
                     f" (would refuse: {', '.join(gates)})" if gates else '')
        except Exception as error:          # noqa: BLE001
            log.warning("%s: pre-market VWAP hold shadow failed (%s)", ticker, error)

    def _trail_due(self, ticker: str, mode: str, state) -> str:
        """'' or why a trailed position sells now: explosive_trail_closes 5m closes in a row under the EMA9 since the
        entry (an explosive runner from the buy; a big gainer only after its Target 1 filled)."""
        if mode == explosive.PARTIAL and not any(o['leg'] == 'x1t' and o['status'] == 'FILLED'
                                                 for o in state.orders.values() if o['ticker'] == ticker):
            return ''
        since = self._entry_fill_time(ticker)
        if not since:
            return ''
        n = int(self.settings.explosive_trail_closes)
        due = explosive.trail_due(self._plan_bars(ticker), self.now, datetime.datetime.fromisoformat(since), n)
        if not due:
            return ''
        what = 'explosive runner' if mode == explosive.RUNNER else 'big gainer rest'
        return f"{what}: {n} 5m closes under EMA9 (last {due['bar']} close {due['close']:.4g} < {due['ema9']:.4g})"

    def _trail_record(self, ticker: str) -> dict | None:
        """The exit_trail ledger line of the position's current round (exit_trail activation), else None."""
        start = self._round_start(ticker)
        for r in reversed(self.ledger.records):
            if r.get('event') == 'exit_trail' and r.get('ticker') == ticker:
                try:
                    at = datetime.datetime.fromisoformat(str(r['time']))
                except (KeyError, ValueError):
                    return None
                return r if start is None or at >= start else None
        return None

    def _exit_trail(self, ticker: str, h, state, levels: dict, mode: str, stop, last, runner: bool) -> dict | None:
        """exit_trail 'on' / 'partial' (settings.py): None while the position keeps its own exits, else
        {'mode', 'levels', 'since', 'risk', 'new'}: activated (an exit_trail + exit_mode line, the open exits cancelled
        for the re-placement as a cap + the stop) once the high since the buy is trail_activate_r x the risk over the
        buy, or at once for a runner-tagged entry."""
        s = self.settings
        kind = getattr(s, 'exit_trail', 'off')
        if kind not in ('on', 'partial'):
            return None
        avg = float(h.avg_cost)
        rec = self._trail_record(ticker)
        new = False
        if rec is None:
            if mode == explosive.RUNNER and levels.get('Exit_Plan') == explosive.RUNNER:
                return None                     # an explosive runner trails from the buy already
            init = num(levels.get('Stop_Exit')) or stop
            risk_ = avg - init if init else None
            if not risk_ or risk_ <= 0:
                return None
            peak = max([x for x in (last, self._high_since_entry(ticker, self._plan_bars(ticker))) if x] or [0])
            gain_r = (peak - avg) / risk_ if peak else 0.0
            if not runner and gain_r < float(s.trail_activate_r):
                return None
            first_hit = any(o['leg'] == 'x1t' and o['status'] == 'FILLED'
                            for o in state.orders.values() if o['ticker'] == ticker)
            to = explosive.PARTIAL if kind == 'partial' and not first_hit and h.shares >= 2 else explosive.RUNNER
            why = 'runner-tagged' if runner else f"high {peak:.4g} = +{gain_r:.2f}R (trail_activate_r {s.trail_activate_r:g})"
            rec = self.ledger.append('exit_trail', ticker=ticker, mode=to, risk=round(risk_, 6), peak=peak,
                                     avg_cost=round(avg, 4), stop=init, reason=why)
            self.ledger.append('exit_mode', ticker=ticker, mode=to, note=f"exit_trail: {why}")
            log.info("%s: exit trail on (%s): the fixed target / time stop off", ticker, why)
            for o in state.open_orders(ticker, 'exit'):
                if o['leg'] not in ('xs',):
                    self._cancel(o, 'exit trail: the fixed target / time stop off, re-placed as a cap + the stop')
            new = True
        cap = num(levels.get('Trail_Cap')) or explosive.cap_level(avg, s)
        return {'mode': rec.get('mode') or explosive.RUNNER, 'levels': {**levels, 'Trail_Cap': cap},
                'since': rec.get('time'), 'risk': float(rec.get('risk') or 0), 'new': new}

    def _guarded_trail(self, ticker: str, h, state, levels: dict, mode: str, stop, last, runner: bool) -> dict | None:
        """_exit_trail that never stops the exits: a problem is logged and the position keeps its own exits."""
        try:
            return self._exit_trail(ticker, h, state, levels, mode, stop, last, runner)
        except BrokerError:
            raise
        except Exception as error:          # noqa: BLE001
            log.warning("%s: exit trail check failed (%s): the position keeps its own exits", ticker, error)
            return None

    def _big_gainer_plan(self, row: dict, qualified: bool) -> dict:
        """big_gainer_exit on: a row up big_gainer_min_gain_pct on the day (or a qualified runner in shadow) gets the
        partial exit plan (big_gainer_t1_frac at Target 1, the rest trailed with the cap), else unchanged."""
        s = self.settings
        if s.big_gainer_exit != 'on':
            return row
        buy, t1 = num(row.get('Buy_Start')), num(row.get('Sell_Target_1'))
        if not buy or not t1:
            return row
        try:
            bars = self._plan_bars(row['Ticker'])
            gain = explosive.gain_pct(bars, self.now, None)
            if gain is None:                # no previous close in the bars: the daily bars', else the screen's
                gain = explosive.gain_pct(bars, self.now, row, self._explosive_daily(row['Ticker'])[1])
        except Exception:                   # noqa: BLE001
            gain = None
        if not qualified and (gain is None or gain < s.big_gainer_min_gain_pct):
            return row
        return {**row, 'Exit_Plan': explosive.PARTIAL, 'Trail_Cap': explosive.cap_level(buy, s),
                'Big_Gainer_Pct': gain}

    def _raise_trail_stop(self, ticker: str, high: float, k: float, risk_: float, stop, last, open_exits: list,
                          what: str):
        """The trailing stop (the high since the buy - k x the risk): raised (never lowered) when the raise is safe
        (_raise_ok); a stop_level line, and in the regular session the resting stop order follows. The stop now."""
        raised = px(high - k * risk_)
        if (stop is None or raised > stop + 0.005) and \
                self._raise_ok(ticker, raised, self._market_ref(ticker, last), stop, what):
            self.ledger.append('stop_level', ticker=ticker, stop_price=raised, note=f"{what}: high {high:.4g} - {k:g}R")
            stop = raised
            if not self.extended:
                for o in open_exits:        # the resting stop order follows
                    if o['order_type'] == 'STOP_LOSS' and (o.get('stop_price') or 0) < raised - 0.005:
                        self._replace(o, stop_price=raised)
        return stop

    def _book_gate(self, ticker: str, row: dict, intents: list, state) -> str:
        """The 11/23 book rules gates (settings.py): max_losses_per_day, no_reentry_after_stop, max_stop_pct and
        min_entry_reward_risk. A refusal reason, '' when the buy may go on (also without the levels it needs)."""
        s = self.settings
        lost = [t for t, h in state.holdings.items() if h.bought > 0 and h.shares == 0 and h.realized < 0]
        if s.max_losses_per_day > 0 and len(lost) >= s.max_losses_per_day:
            return f"{len(lost)} losing trades today (max_losses_per_day {s.max_losses_per_day})"
        if s.no_reentry_after_stop and ticker in lost:
            return f"{ticker} closed at a loss today (no_reentry_after_stop)"
        if not (s.max_stop_pct > 0 or s.min_entry_reward_risk > 0):
            return ''
        buys = [(i.quantity, i.limit_price) for i in intents if i.limit_price and i.quantity > 0]
        stop = num(row.get('Stop_Exit'))
        if not buys or not stop:
            return ''
        avg = sum(q * p for q, p in buys) / sum(q for q, _ in buys)
        if avg <= stop:
            return ''
        dist = (avg - stop) / avg * 100
        if s.max_stop_pct > 0 and dist > s.max_stop_pct:
            return f"stop {stop:.4g} is {dist:.1f}% under the average buy {avg:.4g} (max_stop_pct {s.max_stop_pct:g})"
        t1 = num(row.get('Sell_Target_1'))
        tname = 'Target 1'
        # SIP review 12/07 rank 14: a news play measures its reward to Target 2 (the catalyst's measured move)
        if planner.news_pick(row) and getattr(s, 'news_entry_rr_target', 't2') == 't2':
            t2 = num(row.get('Sell_Target_2'))
            if t2 and (not t1 or t2 > t1):
                t1, tname = t2, 'Target 2 (news)'
        if s.min_entry_reward_risk > 0 and t1:
            rr = (t1 - avg) / (avg - stop)
            if rr < s.min_entry_reward_risk:
                return f"reward:risk {rr:.2f} to {tname} {t1:.4g} (min_entry_reward_risk {s.min_entry_reward_risk:g})"
        return ''

    def _rules_gate(self, ticker: str, row: dict, last, etype: str) -> str:
        """The 11/09 rules replay gates (settings.py): entry_types_off, regular_entry_not_before (+ _exempt) and
        big_day_gain_pct (+ _pullback_pct / _vwap_ok). A refusal reason, '' when the buy may go on (also when a
        check has no data or fails: the gate never blocks on an error)."""
        s = self.settings
        types = lambda v: {x.strip() for x in str(v or '').split(',') if x.strip()}
        if etype in types(getattr(s, 'entry_types_off', '')):
            return f"entry type {etype} off (entry_types_off)"
        until = str(getattr(s, 'regular_entry_not_before', '09:30') or '09:30')
        if self.phase == 'regular' and until > '09:30' and risk.in_window(self.now, '09:30', until) and \
                etype not in types(getattr(s, 'regular_entry_not_before_exempt', '')):
            return f"no new regular-session {etype} entry before {until} (regular_entry_not_before)"
        limit = float(getattr(s, 'big_day_gain_pct', 0) or 0)
        if limit <= 0:
            return ''
        try:
            bars = self._plan_bars(ticker)
            day = explosive.today(bars, self.now)
            if day.empty:
                return ''
            pc = self._explosive_daily(ticker)[1] or explosive.prev_close(bars, self.now)   # split-adjusted first
            price = float(last) if last else float(day['Close'].iloc[-1])
            high = max(float(day['HOD'].iloc[-1]), price)
            if not pc or (high / pc - 1) * 100 <= limit:
                return ''
            off = (1 - price / high) * 100
            if off >= float(s.big_day_gain_pullback_pct):
                return ''
            vwap = float(day['VWAP'].iloc[-1])
            if getattr(s, 'big_day_gain_vwap_ok', False) and price < vwap:
                return ''
            return (f"big day gain: high {high:.4g} is +{(high / pc - 1) * 100:.0f}% over the previous close {pc:.4g}, "
                    f"the price {price:.4g} only {off:.1f}% under it (big_day_gain_pullback_pct "
                    f"{s.big_day_gain_pullback_pct:g})")
        except Exception as error:          # noqa: BLE001 - no data: never blocks
            log.warning("%s: big day gain check failed (%s)", ticker, error)
            return ''

    def _discipline(self, ticker: str, row: dict, last, intents, etype: str) -> str:
        """entry_discipline (broker/entry_discipline.py, design rule 11/12 NSPR): R1 ext_toxic (pre-market / after hours)
        and R2 the VWAP discipline on a buy that passed every other check. 'shadow': one discipline_shadow ledger line
        per rule {rule, would, reasons, numbers} (again only when the verdict changes), '' always. 'on': the same
        lines and the refusal. 'off': nothing. Never raises; an error allows."""
        mode = str(getattr(self.settings, 'entry_discipline', 'off') or 'off').strip().lower()
        if mode not in ('shadow', 'on') or not self.phase:
            return ''
        try:
            from . import entry_discipline as ed
            from .. import mtf_matrix
            m1 = mtf_matrix.today_bars(self._cache_dir(), ticker, self.now)
            price = min((i.limit_price for i in intents if i.limit_price), default=None)
            price = price if price is not None else last
            verdicts = ed.evaluate(row, self.phase, price, m1, self.now, self.settings)
            for v in verdicts:
                prior = next((r for r in reversed(self.ledger.records) if r.get('event') == 'discipline_shadow'
                              and r.get('ticker') == ticker and r.get('rule') == v['rule']), None)
                tags = ed.tags(v)
                if prior and prior.get('would') == v['would'] and prior.get('tags') == tags and \
                        prior.get('session') == self.phase:
                    continue
                self.ledger.append('discipline_shadow', ticker=ticker, mode=mode, session=self.phase,
                                   entry_type=etype, rule=v['rule'], would=v['would'], reasons=v['reasons'],
                                   tags=tags, enforce=bool(v.get('enforce')) and mode == 'on',
                                   numbers=v['numbers'])
            return ed.refusal(verdicts) if mode == 'on' else ''
        except Exception as error:          # noqa: BLE001 - the discipline never blocks on an error
            log.warning("%s: entry discipline failed (%s)", ticker, error)
            return ''

    def _theme_of(self, ticker: str, row: dict | None = None) -> str:
        """The ticker's theme for max_positions_per_theme: 'china_small_cap' (toxicity.china_small_cap on the row and
        its Finviz facts), 'fund' (Finviz industry Exchange Traded Fund), else the sector (the list row's Sector, else
        the Finviz facts', lower case, 'financial services' = 'financial'); '' when unknown (never refused). Memoized
        per ticker and day; never raises."""
        memo = self.__dict__.setdefault('_themes', {})
        key = (str(ticker).upper(), self.day)
        if memo.get(key):
            return memo[key]
        theme = ''
        try:
            fx = china_mod.facts(self._news_root(), ticker) or {}
            china, full = china_mod.china_of(row or {}, fx)
            if china:
                theme = 'china_small_cap'
            else:
                clean = lambda v: '' if str(v or '').strip().lower() in ('', 'nan', 'none', '-') else str(v).strip()
                industry = clean((row or {}).get('Industry')) or clean(fx.get('Industry'))
                sector = (clean((row or {}).get('Sector')) or clean(fx.get('Sector'))).lower()
                theme = 'fund' if industry.lower() == 'exchange traded fund' else \
                    {'financial services': 'financial'}.get(sector, sector)
        except Exception as error:          # noqa: BLE001 - no facts: no theme
            log.warning("%s: theme lookup failed (%s)", ticker, error)
        memo[key] = theme
        return theme

    def _theme_gate(self, ticker: str, row: dict, state) -> str:
        """max_positions_per_theme (11/11, the 11/02 crash-sync day): a buy of a new position is refused when that
        many positions of its theme (_theme_of) are already open or working (entry orders), like
        max_open_positions per theme. 0 = off; an add to a held ticker and an unknown theme always pass."""
        cap = int(getattr(self.settings, 'max_positions_per_theme', 0) or 0)
        if cap <= 0:
            return ''
        try:
            t = str(ticker).upper()
            held = {str(x).upper() for x in state.held()}
            if t in held:
                return ''
            theme = self._theme_of(ticker, row)
            if not theme:
                return ''
            others = held | {str(o['ticker']).upper() for o in state.open_orders(purpose='entry')}
            same = sorted(x for x in others - {t} if self._theme_of(x) == theme)
            if len(same) >= cap:
                return (f"theme cap: {len(same)} {theme} positions already open or working ({', '.join(same)}; "
                        f"max_positions_per_theme {cap})")
        except Exception as error:          # noqa: BLE001 - the gate never blocks on an error
            log.warning("%s: theme cap check failed (%s)", ticker, error)
        return ''

    def _vwap_ext_gate(self, ticker: str, buy: float | None = None) -> tuple[str, bool]:
        """vwap_ext_block_pct (11/03 loss review A): ('step3 vwap_ext X% > Y%', False) when the entry's VWAP extension
        (pre_buy.fuel_shadow vwap_ext_pct, the last closed 1 minute bar) is over the limit in 'block' mode, ('', True)
        in 'half' mode (the buy at half size), else ('', False). Off at 0; no bars never refuse. Memoized per ticker
        per minute.
        11/30/2026 "we never buy above VWAP": the price we pay counts, not only the last close (DOGZ: last close 0.09 %
        under the VWAP, the buy 0.445 2.9 % over it): `buy` (the row's Buy_Start) over the session VWAP by more than the
        limit refuses the same way ('step3 vwap_ext buy B X% over the VWAP V (> Y%)')."""
        limit = float(getattr(self.settings, 'vwap_ext_block_pct', 0) or 0)
        if limit <= 0:
            return '', False
        key = (str(ticker).upper(), self.now.strftime('%Y-%m-%dT%H:%M'))
        memo = self.__dict__.setdefault('_vwap_memo', {})
        if key not in memo:
            fs = self._fuel_shadow(ticker, None)
            memo[key] = fs.get('vwap_ext_pct')
            memo[key + ('vwap',)] = fs.get('vwap')
        half = getattr(self.settings, 'vwap_ext_block_mode', 'block') == 'half'
        vw = memo.get(key + ('vwap',))
        if buy and buy > 0 and vw and vw > 0 and buy > vw * (1 + limit / 100):
            if half:
                return '', True
            return (f"step3 vwap_ext buy {buy:.4g} {100 * (buy / vw - 1):.2f}% over the VWAP {vw:.4g} "
                    f"(> {limit:g}%)"), False
        ext = memo[key]
        if ext is None or ext <= limit:
            return '', False
        if half:
            return '', True
        return f"step3 vwap_ext {ext:.2f}% > {limit:g}%", False

    def _vwap_place_screen(self, intents: list) -> list:
        """12/01/2026 "Never buy above VWAP means all trades": the last check before any entry buy reaches the broker,
        whatever path made it (list, runner, bounce, news slot, confirm break, add), when the core has the rule
        (vwap_ext_block_pct > 0, mode block): a limit buy whose own price is over the session VWAP by more than the
        limit (a pullback limit under the VWAP passes even while the last close is over it), or a market buy whose last
        close is (_vwap_ext_gate), is dropped with every entry buy of that ticker and logged as refused ('at the order:
        never buy above VWAP'). The owner's manual tickets (osm...) are never screened; cores without the rule
        unchanged. A check that fails passes the buy."""
        limit = float(getattr(self.settings, 'vwap_ext_block_pct', 0) or 0)
        if limit <= 0 or getattr(self.settings, 'vwap_ext_block_mode', 'block') != 'block':
            return intents

        def screened(i):
            return (str(i.side).upper() == 'BUY' and i.purpose == 'entry'
                    and not str(i.client_order_id or '').startswith('osm'))
        refused = {}
        for i in intents:
            if not screened(i) or i.ticker in refused:
                continue
            why = ''
            try:
                lp = num(i.limit_price)
                if lp and lp > 0:
                    self._vwap_ext_gate(i.ticker, lp)               # fills the memo for this minute
                    vw = self._vwap_memo.get((str(i.ticker).upper(), self.now.strftime('%Y-%m-%dT%H:%M'), 'vwap'))
                    if vw and vw > 0 and lp > vw * (1 + limit / 100):
                        why = f"step3 vwap_ext buy {lp:.4g} {100 * (lp / vw - 1):.2f}% over the VWAP {vw:.4g}"
                else:
                    why = self._vwap_ext_gate(i.ticker)[0]
            except Exception as error:      # noqa: BLE001 - the screen never blocks on an error
                log.warning("%s: vwap place screen failed (%s)", i.ticker, error)
                why = ''
            if why:
                refused[i.ticker] = why
        if not refused:
            return intents
        for t, why in refused.items():
            log.warning("%s: %s: not placed (at the order: never buy above VWAP)", t, why)
            self.ledger.append('refused', ticker=t, reason=f"{why} (at the order: never buy above VWAP)", step=3)
        return [i for i in intents if not (i.ticker in refused and screened(i))]

    def _analogs_shadow(self, ticker: str, row: dict) -> dict:
        """The setup analogs shadow fields of an entry (osa_sip/analogs, OSA_ANALOGS_SHADOW=on): how the 50 past
        setups most like this one ended, from today's cached 1 minute bars closed by now. {} when off. Shadow only:
        never refuses, never changes an order. Never raises."""
        try:
            from .. import analogs
            if not analogs.shadow_enabled():
                return {}
            from .. import mtf_matrix
            m1 = mtf_matrix.today_bars(self._cache_dir(), ticker, self.now)
            pc = row.get('Prev_Close') if isinstance(row, dict) else None
            try:
                pc = float(pc) if pc not in (None, '') else None
            except (TypeError, ValueError):
                pc = None
            return analogs.shadow_fields(m1, self.now.date(), ticker, pc)
        except Exception as error:          # noqa: BLE001
            log.warning("%s: analogs shadow failed (%s)", ticker, error)
            return {}

    def _fuel_shadow(self, ticker: str, full: bool | None, max_stale_min: float | None = None) -> dict:
        """The fuel-left shadow fields of an entry (pre_buy.fuel_shadow: vwap_ext_gt8, full_size_after_peak and
        their inputs) from the cached 1 minute bars closed by now. Shadow only: never refuses, never changes an
        order; missing bars -> None fields. Never raises."""
        try:
            from .. import mtf_matrix
            m1 = mtf_matrix.today_bars(self._cache_dir(), ticker, self.now)
            return pre_buy.fuel_shadow(m1, self.now, full, max_stale_min)
        except Exception as error:          # noqa: BLE001
            log.warning("%s: fuel shadow failed (%s)", ticker, error)
            return dict.fromkeys(pre_buy.FUEL_KEYS)

    def _depth(self):
        """The book / tape collector (broker/depth.py; memory only, NON-DISPLAY), None where there is none: live
        (no depth reads on the live key), a broker without depth reads (virtual, the frameworks) or depth_shadow off.
        Made once a run; its state is the process's memory (depth.MEMORY)."""
        if '_depth_col' not in self.__dict__:
            col = None
            try:
                opts = getattr(self.broker, 'depth_options', None) or {}
                if self.mode != 'live' and hasattr(self.broker, 'depth_quote') and opts.get('depth_shadow'):
                    from .depth import DepthCollector
                    col = DepthCollector(self.broker, opts.get('depth_levels') or 20)
            except Exception as error:      # noqa: BLE001
                log.warning("depth shadow off (%s)", error)
            self._depth_col = col
        return self._depth_col

    def _depth_shadow(self, ticker: str, price=None, stop=None, shares=None, kind: str = 'entry') -> dict:
        """The tape shadow fields of one name from Alpaca SIP trades ({} without a collector). Never a Webull book
        or tick value: those are non-display (broker/depth.py). Shadow only. Never raises."""
        try:
            col = self._depth()
            if col is None:
                return {}
            return col.tape_shadow(ticker)
        except Exception as error:          # noqa: BLE001
            log.warning("%s: tape shadow failed (%s)", ticker, type(error).__name__)
            return {}

    def _book_narrative_on(self) -> bool:
        return bool(getattr(self.settings, 'book_narrative', False)) and self.mode != 'live'

    def _book_narrative(self, ticker: str, price, shares, side: str = 'BUY', kind: str = 'entry', stop=None,
                        gate: str = 'none', reasons=()) -> dict:
        """{'book_narrative': buckets} for an entry / exit line when the TradeSettings key book_narrative is on
        (never on live), else {} (and no book read). One book read, kept in memory; only the buckets
        (depth.narrative) leave it. depth_shadow off or no depth reads: every bucket 'unknown', book 'off'.
        Never raises."""
        if not self._book_narrative_on():
            return {}
        from . import depth
        try:
            col = self._depth()
            if col is None:
                return {'book_narrative': depth.unknown_narrative(kind, 'off', gate, reasons)}
            return {'book_narrative': col.book_narrative(ticker, price, shares, side, kind, stop, gate, reasons)}
        except Exception as error:          # noqa: BLE001
            log.warning("%s: book narrative failed (%s)", ticker, type(error).__name__)
            return {'book_narrative': depth.unknown_narrative(kind, 'none', gate, reasons)}

    def _depth_held(self) -> None:
        """With book_narrative on: an in-memory book sample of each held name due one (at most once a minute, a few a
        pass), after the pass's own work, so the wall tracker and the spread trend are warm at the exit. Writes
        nothing (non-display). Never raises."""
        try:
            if not self._book_narrative_on():
                return
            col = self._depth()
            if col is None:
                return
            state = self.ledger.state()
            held = state.held()
            for t in col.due_held(sorted(held)):
                h = held[t]
                stop = (state.stops or {}).get(t) if hasattr(state, 'stops') else None
                col.sample(t, self._prices.get(t), stop, getattr(h, 'shares', None), 'held')
        except Exception as error:          # noqa: BLE001
            log.warning("depth held samples failed (%s)", type(error).__name__)

    def _exit_narrative(self, order: dict, d: dict) -> dict:
        """{'book_narrative': ...} for a status line that records a new fill of a sell (stop, target, stop-out,
        flatten, plan exit: every purpose but 'entry'); else {}."""
        if not self._book_narrative_on() or order.get('purpose') == 'entry':
            return {}
        new = (d.get('filled_qty') or 0) - (order.get('filled_qty') or 0)
        if new <= 0:
            return {}
        return self._book_narrative(order['ticker'], (self.__dict__.get('_prices') or {}).get(order['ticker']), new,
                                    'SELL', 'exit')

    def _turnover(self, ticker: str, row: dict | None = None):
        """The mover feature turnover_pct_float: 100 x today's volume (the cached minute bars) / float (step 1's
        info 'float', else the row's Float_Shares); None when unknown. Never raises."""
        from .. import mtf_matrix
        info = self.__dict__.get('_pre_info', {}).get(str(ticker).upper()) or {}
        if info.get('turnover_pct') is not None:
            try:
                return float(info['turnover_pct'])
            except (TypeError, ValueError):
                pass
        fl = info.get('float') or (row or {}).get('Float_Shares')
        return mtf_matrix.turnover_pct(mtf_matrix.today_bars(self._cache_dir(), ticker, self.now), fl)

    def _mover_order(self, plan: list) -> list:
        """mover_boost: within a tie (the same Day_Trade_Score, else DT_Rank) the higher turnover_pct_float first;
        the list's order between ties is kept. Never gates."""
        def tie(r):
            return r.get('Day_Trade_Score') if r.get('Day_Trade_Score') not in (None, '') else r.get('DT_Rank')
        first = {}
        for i, r in enumerate(plan):
            first.setdefault(str(tie(r)), i)
        try:
            return sorted(plan, key=lambda r: (first[str(tie(r))], -(self._turnover(r['Ticker'], r) or 0.0)))
        except Exception:                   # noqa: BLE001 - the list's own order
            return plan

    def _no_catalyst_reason(self, ticker: str, row: dict, last) -> str:
        """no_catalyst_distribution_block (runner / pullback / news-runner paths): see broker/pre_buy.py."""
        from .. import mtf_matrix
        try:
            info = self.__dict__.get('_pre_info', {}).get(str(ticker).upper()) or {}
            price = float(last) if last else num(row.get('Close'))
            m1 = mtf_matrix.today_bars(self._cache_dir(), ticker, self.now)
            b5 = mtf_matrix.resample(m1, 5, self.now) if not m1.empty else None
            grid = self._mtf(ticker) if self._mtf_on() else None
            return pre_buy.no_catalyst_reason(info, price, b5, self._turnover(ticker, row), grid)
        except Exception as error:          # noqa: BLE001 - fail open
            log.warning("%s: no-catalyst check failed (%s)", ticker, error)
            return ''

    def _mtf_refusal(self, ticker: str, reason: str) -> dict:
        """The grid for a refusal record: {'mtf': ...} when step 2 refused, else {}."""
        if str(reason).startswith('step2 mtf'):
            from .. import mtf_matrix
            return {'mtf': mtf_matrix.compact(self._mtf(ticker))}
        if str(reason).startswith('step2 '):
            from .. import mtf_matrix
            sc = self.__dict__.get('_score_seen', {}).get(str(ticker).upper()) or {}
            return {'mtf': mtf_matrix.compact(self._mtf(ticker)),
                    'pre_buy': {k: sc.get(k) for k in ('type', 'score', 'threshold', 'veto', 'parts', 'components')}}
        return {}

    def _pre_buy_screen(self, intents: list) -> list:
        """The choke point: every buy that opens or adds to a position (purpose 'entry', side BUY) passes steps 1
        and 2 right before it is sent, whatever path built it. A refused ticker's buys are dropped and a 'refused'
        record carries the step (and the grid for step 2)."""
        out, seen = [], {}
        forcing = self.__dict__.get('_quota_forcing') or set()     # a personal quota forced buy: past the gates
        for i in intents:
            if i.purpose == 'entry' and str(i.side).upper() == 'BUY' and i.ticker not in forcing:
                if i.ticker not in seen:
                    why = seen[i.ticker] = self._pre_buy(i.ticker, None, self._prices.get(i.ticker))
                    if self._step2_waived(i.ticker, why):
                        why = seen[i.ticker] = ''       # an explosive runner's buy: step 2 does not apply
                    if why and not any(r.get('event') == 'refused' and r.get('ticker') == i.ticker and
                                       r.get('reason') == why for r in self.ledger.records[-200:]):
                        self.ledger.append('refused', ticker=i.ticker, reason=why, step=_step_of(why), at='place',
                                           **self._mtf_refusal(i.ticker, why))
                    if why:
                        log.info("%s: %s", i.ticker, why)
                if seen[i.ticker]:
                    continue
            out.append(i)
        return out

    def _candle_gate(self, ticker: str) -> str:
        """news_candle_gate: '' or the allowlisted use=exit (verdict EDGE) pattern on the last 2 closed 5 minute bars.
        (11/02 replay: on runner-type entries it refused net winners; shipped off.)"""
        if pattern_signal_mod is None:
            return ''
        bars = self._pattern_frame(ticker)
        if bars is None:
            b = self._plan_bars(ticker)
            if b is None or getattr(b, 'empty', True):
                return ''
            bars = plan_rules.bars_to(b, self.now)
        closed = bars[bars.index + pd.Timedelta(minutes=1) <= pd.Timestamp(self.now)]
        items = [i for i in pattern_signal_mod.pattern_checks(ticker, self.now.date(), bars=closed, tfs=('5m',),
                                                              lookback=2)
                 if i.get('verdict') == 'EDGE' and _pattern_use(i) == 'exit']
        return f"exit candle at entry: {','.join(i['name'] + '@5m' for i in items)}" if items else ''

    def _session_today(self, bars):
        full = plan_rules.bars_to(bars, self.now)
        return runner.phase_bars(full[full.index.date == self.now.date()], self.phase)

    def _candle_fill(self, out: dict, ticker: str, bars, settings) -> dict | None:
        """The gate's verdict with its 'na' checks filled from the candles (patterns.signal.pattern_checks), or None
        when the candles fill nothing. A check with data is never changed."""
        try:
            cached = self._pattern_frame(ticker)
            pc = pattern_signal_mod.candle_checks(self._session_today(cached if cached is not None else bars))
        except Exception as error:          # noqa: BLE001 - bad bars: no fill
            log.warning("%s: candle checks failed (%s)", ticker, error)
            return None
        detail = dict(out.get('Tech_Detail') or {})
        changed = [c for c in ('vwap', 'hold', 'rvol', 'higher_lows')
                   if detail.get(c, ('na', None))[0] == 'na' and pc.get(c) in ('pass', 'fail')]
        if not changed:
            return None
        for c in changed:
            detail[c] = (pc[c], None)
        filled = techcheck.verdict(detail, settings)
        filled['Tech_Reasons'] = '; '.join(filter(None, [filled['Tech_Reasons']] + list(pc.get('reasons') or [])))
        return filled

    def _plan_bars(self, ticker: str):
        """This run's bars of the ticker (loaded once when the pass had none) for the plan rules."""
        bars = getattr(self, '_bars', {}).get(ticker)
        if (bars is None or getattr(bars, 'empty', True)) and self.bars_loader is not None:
            try:
                bars = self.bars_loader(ticker)
            except Exception as error:      # noqa: BLE001 - no bars: the plan rules read nothing
                log.warning("%s: no bars for the plan rules (%s)", ticker, error)
                bars = None
            if not hasattr(self, '_bars'):
                self._bars = {}
            self._bars[ticker] = bars
        return bars

    def _round_start(self, ticker: str) -> datetime.datetime | None:
        """When the position's current round began: the time the first buy fill of the round was seen (a status
        line), after the last time the ticker was flat. A second round today (11/02 CLRO b3 at 13:21 after the 11:36
        stop out) never reads the first round's highs. None when nothing was bought today."""
        state = self.ledger.state()
        seen, pos, start = {}, 0.0, None
        for r in self.ledger.records:
            if r['event'] != 'status' or r.get('ticker') != ticker:
                continue
            o = state.orders.get(r.get('client_order_id'))
            if not o:
                continue
            q = float(r.get('filled_qty') or 0)
            d, seen[o['client_order_id']] = q - seen.get(o['client_order_id'], 0.0), q
            if d <= 0:
                continue
            if o.get('side') == 'BUY':
                if pos <= 1e-9:
                    start = datetime.datetime.fromisoformat(r['time'])
                pos += d
            else:
                pos = max(0.0, pos - d)
        return start

    def _held_bars(self, ticker: str, bars) -> pd.DataFrame:
        """The closed bars of the position's round that OPENED at or after its first fill was seen: a bar holding the
        fill may have printed its high / low before the shares were owned (11/02 FTFT: filled 13:01:58, the 13:00 bar's
        3.52 high was before the fill; the high after it was 3.45). The cached true 1 minute bars when bar_cache_mode
        is on and they are fresh, else the plan's bars (5 minutes). Empty when nothing qualifies yet."""
        since = self._round_start(ticker)
        if since is None:
            return pd.DataFrame()
        day, width = None, 5
        if self._cache_mode() != 'off':
            try:
                frame = bar_cache.frame(self._cache_dir(), ticker, self.now)
            except Exception:                   # noqa: BLE001 - no cache: the plan's bars
                frame = None
            if frame is not None:
                frame = plan_rules.bars_to(frame, self.now)
                frame = frame[frame.index.date == self.now.date()]
                if not frame.empty:
                    day, width = frame, 1
        if day is None:
            day = plan_rules.session_bars(bars, self.now)
        if day is None or day.empty:
            return pd.DataFrame()
        held = day[day.index >= pd.Timestamp(since)]
        return held[held.index + pd.Timedelta(minutes=width) <= pd.Timestamp(self.now)]   # closed bars only

    def _high_since_entry(self, ticker: str, bars) -> float | None:
        """The highest price since the position's round began (the trailing / breakeven stop's high): only bars that
        opened at or after the fill was seen (_held_bars), so a high printed before the shares were owned never
        counts."""
        held = self._held_bars(ticker, bars)
        return float(held['High'].max()) if not held.empty else None

    def _market_ref(self, ticker: str, last, bars=None) -> float | None:
        """The price a stop raise must stay under: the lower of the last price and the last closed bar's close
        (8df3688's news-stop rule, for every raise). None when neither is known."""
        closes = []
        day = plan_rules.session_bars(bars if bars is not None else self._plan_bars(ticker), self.now)
        if day is not None and not day.empty:
            done = day[day.index + pd.Timedelta(minutes=5) <= pd.Timestamp(self.now)]
            if not done.empty:
                closes.append(float(done['Close'].iloc[-1]))
        if last:
            closes.append(float(last))
        return min(closes) if closes else None

    def _raise_ok(self, ticker: str, raised: float, market, kept, source: str) -> bool:
        """True when a stop raise lands under the market. A raise at or over it (or with no price to check) is skipped
        and logged once (stop_raise_skipped): the old stop stays (11/02 CLRO 11:33: breakeven 6.05 over a 5.93 market
        sold at once; INLF: 0.3003 over a 0.2880 close stopped at cost)."""
        if market is not None and raised < market:
            return True
        last = next((r for r in reversed(self.ledger.records) if r['event'] == 'stop_raise_skipped'
                     and r.get('ticker') == ticker), None)
        if not last or last.get('stop_price') != raised or last.get('source') != source:
            self.ledger.append('stop_raise_skipped', ticker=ticker, stop_price=raised, market=market, kept=kept,
                               source=source)
            log.warning("%s: %s stop raise to %s skipped: at or over the market %s (the stop stays %s)", ticker, source,
                        raised, market, kept)
        return False

    def _cancel_broken_entries(self, rows: dict, prices: dict) -> None:
        """
        Cancel a stock's working buys once the setup is broken: its last price is at or under the stop,
        or it traded at or under the stop since the buys went in. Otherwise the buys keep resting and
        fill on the way down, already under the stop, and the stop sells them at once (IOVA 2026-10-29).
        Shares already bought keep their exits; the stock is not entered again today.
        """
        state = self.ledger.state()
        working = {}
        for o in state.open_orders(purpose='entry'):
            working.setdefault(o['ticker'], []).append(o)
        book = news_book.tickers(self.ledger.records) if news_book.enabled(self.settings) else set()
        for ticker, orders in working.items():
            stop = num(self._levels(ticker, rows).get('Stop_Exit'))
            raised = state.stops.get(ticker)
            if ticker in book and ticker not in state.held():
                raised = None                   # a news re-entry's round gets its own stop (_manage_news)
            if raised and (not stop or raised > stop):      # a raised stop (breakeven / trail) counts: 11/02 INLF's
                stop = raised                               # second chunk filled under its breakeven stop and sold
            if not stop:
                continue
            # a buy priced at or under the stop in force fills only under the stop, and the stop sells it at once
            # (11/02 INLF b2 0.2661 / CLRO b3 5.32 under their breakeven stops 0.3003 / 6.05, sold within minutes):
            # cancelled as soon as the stop reaches it, whatever the price does
            under = [o for o in orders if o.get('side', 'BUY') == 'BUY' and o.get('limit_price')
                     and stop >= o['limit_price'] - 1e-9]
            for o in under:
                why = f"stop {stop:.4g} at or above the buy {o['limit_price']:.4g}"
                log.warning("%s: %s %s: cancelled", ticker, o.get('leg'), why)
                self.ledger.append('entry_broken', ticker=ticker, stop=stop, leg=o.get('leg'),
                                   limit_price=o['limit_price'], reason=why)
                self._guard(ticker, self._cancel, o, f"setup broken: {why}")
            orders = [o for o in orders if o not in under]
            if not orders:
                continue
            placed = [datetime.datetime.fromisoformat(r['time']) for r in self.ledger.records
                      if r['event'] == 'placed' and r.get('intent', {}).get('ticker') == ticker
                      and r.get('intent', {}).get('purpose') == 'entry']
            last, low = prices.get(ticker), self.low_since(ticker, min(placed)) if placed else None
            if last is not None and last <= stop:
                why = f"last {last:.2f} at or under the stop {stop:.2f}"
            elif low is not None and low <= stop:
                why = f"traded at {low:.2f}, at or under the stop {stop:.2f}, since the buys went in"
            else:
                continue
            log.warning("%s: setup broken (%s): cancelling %d working buys", ticker, why, len(orders))
            self.ledger.append('entry_broken', ticker=ticker, stop=stop, last=last, low=low, reason=why)
            for o in orders:
                self._cancel(o, f"setup broken: {why}")
        self._cancel_average_down(prices)
        self._expire_ext_entries(prices)
        self._cancel_halted_entries()

    def _expire_ext_entries(self, prices: dict | None = None) -> None:
        """Cancel pre-market / after-hours buys (session ALL) still working settings.ext_entry_ttl_min after
        they went in: a buy resting for hours fills on the way down, long after its setup (IOVA 2026-10-29:
        placed 04:10, filled 07:05 under the stop). The stock is not entered again that day.
        Regular-session buys: regular_entry_ttl_min (with regular_entry_ttl_away_pct only when the last price ran
        more than that % over the limit) and regular_entry_ttl_hard_min (always); see _regular_expiry."""
        ttl = self.settings.ext_entry_ttl_min
        rttl = int(getattr(self.settings, 'regular_entry_ttl_min', 0) or 0)
        hard = int(getattr(self.settings, 'regular_entry_ttl_hard_min', 0) or 0)
        candle_set = self._model_entries(candles_mod.CANDLE)
        china_set = self._model_entries(china_mod.CHINA)
        if not ttl and not rttl and not hard and not self.settings.pre_entry_cancel_at_open and not candle_set \
                and not china_set:
            return
        forced = self._quota_forced() if rttl or hard else set()
        prices = prices or {}
        placed = {r['intent']['client_order_id']: datetime.datetime.fromisoformat(r['time'])
                  for r in self.ledger.records if r['event'] == 'placed' and r.get('intent', {}).get('purpose') == 'entry'}
        for o in self.ledger.state().open_orders(purpose='entry'):
            at = placed.get(o['client_order_id'])
            if at and o['ticker'] in candle_set and self.now - at >= datetime.timedelta(
                    minutes=float(self.settings.candle_entry_ttl_min or 0)) and self.settings.candle_entry_ttl_min:
                self._cancel(o, f"candle buy unfilled after {self.settings.candle_entry_ttl_min:g} min")
            elif at and o['ticker'] in china_set and self.settings.china_timing_entry_ttl_min and \
                    self.now - at >= datetime.timedelta(minutes=float(self.settings.china_timing_entry_ttl_min)):
                self._cancel(o, f"China timing buy unfilled after {self.settings.china_timing_entry_ttl_min:g} min")
            elif ttl and o.get('session') == 'ALL' and at and self.now - at >= datetime.timedelta(minutes=ttl):
                self._cancel(o, f"extended-hours buy still working after {ttl} min")
            elif (rttl or hard) and o.get('session', 'CORE') == 'CORE' and str(o.get('side', 'BUY')).upper() == 'BUY' \
                    and at and o['ticker'] not in candle_set | china_set | forced and \
                    self.now - at >= datetime.timedelta(minutes=min(x for x in (rttl, hard) if x)):
                # regular_entry_ttl_min (11/03 loss review B): a regular-session buy resting for an hour fills long
                # after its setup (CNSY 39 min through 3 halts, EBS 152 min, filled under its stop)
                why, extra = self._regular_expiry(o, self.now - at, rttl, hard, prices.get(o['ticker']))
                if not why:
                    continue
                log.warning("%s: %s %s: cancelled", o['ticker'], o.get('leg'), why)
                self.ledger.append('entry_expired', ticker=o['ticker'], leg=o.get('leg'), placed_at=at.isoformat(),
                                   ttl_min=rttl, reason=why, **extra)
                self._guard(o['ticker'], self._cancel, o, why)
            elif self.settings.pre_entry_cancel_at_open and o.get('session') == 'ALL' and at \
                    and at.time() < datetime.time(9, 30) and (self.phase == 'regular' or (
                        self.now.time() < datetime.time(9, 30) and self.now.hour * 60 + self.now.minute >=
                        570 - int(getattr(self.settings, 'pre_entry_cancel_before_open_min', 0) or 0))):
                self._cancel(o, 'pre-market buy still working at the open' if self.phase == 'regular'
                             else 'pre-market buy cancelled before the open')

    def _regular_expiry(self, o: dict, age: datetime.timedelta, rttl: int, hard: int, last) -> tuple[str, dict]:
        """('' or why, extra ledger fields) for a working regular-session entry buy of this age.
          regular_entry_ttl_hard_min  always cancelled past it;
          regular_entry_ttl_min       cancelled past it; with regular_entry_ttl_away_pct > 0 only when the last price
                                      is more than that % over the limit (no price or no limit: cancelled, as before)."""
        mins = age.total_seconds() / 60
        if hard and mins >= hard:
            return f"regular-session buy still working after {hard} min (hard limit)", {'hard_min': hard}
        if not rttl or mins < rttl:
            return '', {}
        away = float(getattr(self.settings, 'regular_entry_ttl_away_pct', 0) or 0)
        if away <= 0:
            return f"regular-session buy still working after {rttl} min", {}
        limit = num(o.get('limit_price'))
        if last is None or not limit:
            return (f"regular-session buy still working after {rttl} min (no price for the {away:g}% away test)",
                    {'away_pct': away})
        last = float(last)
        if last > limit * (1 + away / 100):
            return (f"regular-session buy still working after {rttl} min, the price {last:.4g} "
                    f"{100 * (last / limit - 1):.1f}% over the limit {limit:.4g} (> {away:g}%)",
                    {'away_pct': away, 'last': last, 'limit': limit})
        return '', {}

    def _refresh(self, rows: dict, tickers: list) -> dict:
        """Fresh intraday trend reads and last prices for the tickers we may trade or hold."""
        prices = {}
        self._bars = {}
        for t in tickers:
            row = rows.get(t)
            bars = None
            if self.bars_loader is not None:
                try:
                    bars = self.bars_loader(t)
                except Exception as error:
                    log.warning("%s: no fresh bars (%s); using the plan's reads", t, error)
            self._bars[t] = bars
            if row is not None and bars is not None and not getattr(bars, 'empty', True):
                row.update(intraday.analyze(bars, row, self.now, 'halfway', num(row.get('ATR_14'))))
                row['Higher_Low'] = strategy.higher_low(intraday.today_session(bars, self.now))
            elif bars is not None and not getattr(bars, 'empty', True):
                prices[t] = float(bars['Close'].iloc[-1])
            if row is not None and num(row.get('Intraday_Last')):
                prices[t] = num(row['Intraday_Last'])
        return prices

    # A day trader leg in a client order id after 'osa' + yymmdd + ticker: an entry chunk (b1, b2 ..: BUY) or a
    # versioned sell (x1v2t / x1v2s exit pairs, xsv3 watched stop sells, psv1 / ptv1 plain exits, flv1 flatten)
    _CID_BUY_LEG = re.compile(r'^b\d+$')
    _CID_SELL_LEG = re.compile(r'^(?P<name>[a-z]+\d*)v(?P<version>\d+)(?P<tail>[ts]?)$')

    def _reconcile_open_orders(self) -> list[str]:
        """
        Put back in the ledger the day trader's working orders the account has and the ledger lacks (personal's
        failover review, 2026-10-31): after a DRCM failover the backup's ledger is as of the last file sync, so
        an order the primary placed after it would get no sync, no exits for its fills and no flatten (its
        shares would even count as held outside the trader). Only today's 'osa' ids whose leg is one of this
        trader's own (an entry BUY, or a SELL exit / flatten, parsed against the order's own symbol) are adopted:
        a 'placed' record with adopted=True, so _sync follows them from here. Another book's order (the short
        trader's BUY exits and SHORT entries, the overnight trader's evening ids, the manual 'osm' tickets) or
        an id that cannot be parsed is only reported ('unknown_order', once a day each). OSA_RECONCILE=off skips.
        """
        if os.environ.get('OSA_RECONCILE', 'on') == 'off':
            return []
        try:                                    # a broker error here never ends the caller (a flatten goes on)
            self._adopt_unknown_places()
        except BrokerError as error:
            if error.error_class == AUTH:
                raise
            log.warning("place_unknown: lookup failed (%s): asked again next pass", error)
        if not hasattr(self.broker, 'open_order_details'):
            return []
        try:
            working = self.broker.open_order_details()
        except BrokerError as error:
            log.warning("reconcile: open orders list failed (%s): not checked this time", error)
            return []
        prefix = f"osa{self.day:%y%m%d}"
        # an adopted overnight carry (broker/carry.py): the old day's ids of its tickers too, to adopt and cancel
        old = carry.old_prefixes(self.ledger.records)
        state = self.ledger.state()
        reported = {r.get('client_order_id') for r in self.ledger.records if r['event'] == 'unknown_order'}
        adopted = []
        missing = {cid: d for cid, d in working.items()
                   if any(str(cid).startswith(p) for p in [prefix] + old) and cid not in state.orders
                   and d.get('status') in OPEN_STATUSES}
        # A working sell of a ticker the ledger holds no shares of: its buys filled after the sync and are no
        # longer in the open list. Ask for them by id first (b1 .. b4), so the sells have shares to belong to.
        for t in sorted({str(d.get('symbol') or '').upper() for d in missing.values()
                         if str(d.get('side') or '').upper() == 'SELL'}):
            if t and t not in state.held():
                adopted += self._adopt_filled_buys(t, prefix, state)
        state = self.ledger.state()
        for cid, d in sorted(missing.items()):
            p_used = next((p for p in [prefix] + old if cid.startswith(p)), prefix)
            intent = self._intent_from_open_order(cid, d, p_used, day_only=p_used != prefix)
            if intent is not None and intent[0].side == 'SELL' and intent[0].ticker not in state.held():
                intent = None                   # a sell with no shares in the ledger: left working at the broker
            if intent is None:
                if cid not in reported:
                    log.error("reconcile: working order %s (%s %s %s) is not in this ledger and was not adopted (another "
                              "book's order, or a sell of shares the ledger does not hold): left alone, check it by hand", cid, d.get('side'), d.get('symbol'),
                              d.get('quantity'))
                    self.ledger.append('unknown_order', client_order_id=cid,
                                       **{k: d.get(k) for k in ('symbol', 'side', 'order_type', 'quantity',
                                                                'limit_price', 'stop_price', 'status')})
                continue
            intent, version = intent
            self.ledger.append('placed', intent=intent.record(), order_id=d.get('order_id'), combo_order_id=None,
                               version=version, adopted=True, **self._slot_tag(intent.ticker))
            log.warning("reconcile: adopted %s %s %s x%d (working at the broker, missing from the ledger)",
                        intent.ticker, intent.leg, intent.order_type, intent.quantity)
            adopted.append(f"{intent.ticker} {intent.leg}")
        if adopted and hasattr(self.broker, 'invalidate_cache'):
            self.broker.invalidate_cache()
        return adopted

    def _place_unknown_pending(self, ticker: str | None = None, purpose: str | None = None,
                               max_age: float | None = None) -> list[dict]:
        """The place_unknown intents not yet resolved ({intent..., '_version', '_at'}), oldest first; with ticker /
        purpose only theirs, with max_age only those whose failed place is younger than max_age seconds."""
        resolved = {r.get('client_order_id') for r in self.ledger.records if r.get('event') == 'place_unknown_resolved'}
        now = self._clock_now()
        out = []
        for r in self.ledger.records:
            if r.get('event') != 'place_unknown' or not isinstance(r.get('intents'), list):
                continue
            for i in r['intents']:
                if not isinstance(i, dict) or not i.get('client_order_id') or i['client_order_id'] in resolved:
                    continue
                if ticker is not None and i.get('ticker') != ticker:
                    continue
                if purpose is not None and i.get('purpose') != purpose:
                    continue
                if max_age is not None and self._age_sec(r.get('time'), now) >= max_age:
                    continue
                out.append(dict(i, _version=r.get('version') if isinstance(r.get('version'), int) else 1,
                                _at=r.get('time')))
        return out

    def _clock_now(self) -> datetime.datetime:
        try:
            return self.clock()
        except Exception:                       # noqa: BLE001
            return self.now

    @staticmethod
    def _age_sec(stamp, now: datetime.datetime) -> float:
        """Seconds since a ledger 'time' stamp; very old when it is missing or unreadable."""
        try:
            return (now - datetime.datetime.fromisoformat(str(stamp)[:19])).total_seconds()
        except (TypeError, ValueError):
            return 1e9

    def _adopt_unknown_places(self) -> list[str]:
        """place_unknown (PROD trader_core.inc 11/20): each intent the ledger does not have is asked of the broker once a
        pass. Found (working or filled): adopted as placed (adopted=True) and synced, so it gets its exits and the
        flatten. Not found: resolved ('place_unknown_resolved', found False), but only PLACE_UNKNOWN_WAIT_SEC after the
        failed place (the broker may not show it yet); an infra / rate error on the lookup asks again next pass."""
        pending = self._place_unknown_pending()
        if not pending:
            return []
        state = self.ledger.state()
        now = self._clock_now()
        out, seen = [], set()
        for i in pending:
            version, at = i.pop('_version'), i.pop('_at')
            cid = i['client_order_id']
            if cid in seen:
                continue
            seen.add(cid)
            young = self._age_sec(at, now) < PLACE_UNKNOWN_WAIT_SEC
            if cid in state.orders:
                self.ledger.append('place_unknown_resolved', client_order_id=cid, found=True, how='already in the ledger')
                continue
            try:
                d = self.broker.order(cid)
            except BrokerError as error:
                if error.error_class == AUTH:
                    raise
                if error.error_class in (INFRA, RATE) or young:
                    continue                    # asked again next pass
                self.ledger.append('place_unknown_resolved', client_order_id=cid, found=False, how=str(error)[:120])
                continue
            if self.throttle:
                self.sleep(self.throttle)
            if not d or not d.get('order_id'):
                if young:
                    continue
                self.ledger.append('place_unknown_resolved', client_order_id=cid, found=False,
                                   how='the broker has no such order')
                continue
            self.ledger.append('placed', intent=i, order_id=d.get('order_id'), combo_order_id=d.get('combo_order_id'),
                               version=version, adopted=True)
            self.ledger.append('place_unknown_resolved', client_order_id=cid, found=True,
                               how='adopted after a failed place')
            log.warning("place_unknown: adopted %s %s (at the broker after a failed place)", i.get('ticker'), cid)
            out.append(f"{i.get('ticker')} {cid}")
        if out:
            self._sync()
        return out

    def _adopt_filled_buys(self, ticker: str, prefix: str, state) -> list[str]:
        """The ticker's entry buys of today the ledger lacks, found by id (b1 .. b4) at the broker: each one
        with a fill goes in as placed (adopted, filled quantity at its fill price), and _sync records the fill."""
        clean = re.sub(r'[^A-Z0-9]', '', ticker.upper())
        out = []
        for n in range(1, 5):
            cid = f"{prefix}{clean}b{n}"
            if cid in state.orders:
                continue
            try:
                d = self.broker.order(cid)
            except BrokerError as error:
                log.warning("reconcile: %s lookup failed (%s)", cid, error)
                continue
            if self.throttle:
                self.sleep(self.throttle)
            qty = int(d.get('filled_qty') or 0) if d else 0
            if not qty:
                continue
            intent = planner.OrderIntent(ticker, f"b{n}", 'BUY', 'LIMIT', qty, cid, limit_price=d.get('filled_price'),
                                         purpose='entry', session='CORE' if self.phase == 'regular' else 'ALL')
            self.ledger.append('placed', intent=intent.record(), order_id=d.get('order_id'), combo_order_id=None,
                               version=1, adopted=True, **self._slot_tag(ticker))
            log.warning("reconcile: adopted the filled buy %s %s x%d (missing from the ledger)", ticker, f"b{n}", qty)
            out.append(f"{ticker} b{n}")
        if out:
            self._sync()                        # the fills, so the working sells have shares to belong to
        return out

    # the day trader's own sell leg names: an old day's order (an adopted carry) is taken only with one of these,
    # never the overnight news trader's (nb1, nxtv / nxsv ...: the same osa<yymmdd> prefix) or the short trader's
    _DAY_SELL_NAMES = re.compile(r'^(fl|xs|ps|pt|x\d+)$')

    def _intent_from_open_order(self, cid: str, d: dict, prefix: str, day_only: bool = False):
        """(OrderIntent, version) for a working order with one of this trader's legs, else None. day_only (an old
        day's prefix): only the day trader's own legs (entry b<n>, sells fl / xs / ps / pt / x<n>)."""
        symbol = str(d.get('symbol') or '').upper()
        clean = re.sub(r'[^A-Z0-9]', '', symbol)
        side, otype, qty = str(d.get('side') or '').upper(), str(d.get('order_type') or '').upper(), d.get('quantity')
        if not clean or not cid.startswith(prefix + clean) or not qty or otype not in ('LIMIT', 'STOP_LOSS', 'MARKET'):
            return None
        suffix = cid[len(prefix + clean):]
        session = d.get('session') if d.get('session') in ('CORE', 'ALL') else ('CORE' if self.phase == 'regular' else 'ALL')
        common = dict(limit_price=d.get('limit_price'), stop_price=d.get('stop_price'), session=session)
        if side == 'BUY' and self._CID_BUY_LEG.match(suffix):
            return planner.OrderIntent(symbol, suffix, 'BUY', otype, int(qty), cid, purpose='entry', **common), 1
        m = self._CID_SELL_LEG.match(suffix)
        if side != 'SELL' or not m:
            return None
        name, version, tail = m.group('name'), int(m.group('version')), m.group('tail')
        if day_only and not self._DAY_SELL_NAMES.match(name):
            return None
        purpose = 'flatten' if name == 'fl' else 'exit'
        combo = {}
        if tail and str(d.get('combo_type') or '').upper() == 'OCO':
            combo = dict(combo_type='OCO', combo_id=planner.client_order_id(self.day, symbol, f"{name}v{version}"))
        return planner.OrderIntent(symbol, f"{name}{tail}", 'SELL', otype, int(qty), cid, purpose=purpose,
                                   **combo, **common), version

    def _sync(self) -> None:
        """Record status changes and fills of our open orders. Where the broker lists its working orders in
        one call, only the orders missing from that list (filled, cancelled or just placed) get a detail call."""
        orders = self.ledger.state().open_orders()
        working = None
        if orders and hasattr(self.broker, 'open_order_map'):
            try:
                working = self.broker.open_order_map()
            except BrokerError as error:
                log.warning("open orders list failed (%s): asking order by order", error)
        for o in orders:
            d = (working or {}).get(o['client_order_id'])
            if d is None:
                # one order's lookup error (a 429, a 5xx) never stops the sync of the others, nor the flatten after
                # it (PROD trader_core.inc 11/20); an auth error still ends the run
                try:
                    d = self.broker.order(o['client_order_id'])
                except BrokerError as error:
                    # an auth error ends the run; the rate budget giving way (RATE_BUDGET: not a broker answer)
                    # ends the pass so the fast pass yields to the cycle, as before
                    if error.error_class == AUTH or error.code == 'RATE_BUDGET':
                        raise
                    self._lookup_error(o, error)
                    continue
                if self.throttle:
                    self.sleep(self.throttle)
            if not d:
                continue
            if d.get('status') != o['status'] or (d.get('filled_qty') or 0) != (o.get('filled_qty') or 0):
                self.ledger.append('status', client_order_id=o['client_order_id'], ticker=o['ticker'], **d,
                                   **self._slot_tag(o['ticker']), **self._exit_narrative(o, d))
                if (d.get('filled_qty') or 0) != (o.get('filled_qty') or 0) and hasattr(self.broker, 'invalidate_cache'):
                    self.broker.invalidate_cache()      # a fill: positions and cash changed

    def _lookup_error(self, o: dict, error: BrokerError) -> None:
        """One order's failed status lookup in the sync: recorded as before (a 429 by _rate_limited, never counted; an
        infra error counts toward the streak once a cycle, never in a fast pass), and the sync goes on."""
        log.warning("%s: order %s lookup failed (%s): the next sync asks again", o['ticker'], o['client_order_id'], error)
        if error.error_class == RATE:
            self._rate_limited(error, ticker=o['ticker'], source='fast' if self._in_fast else None)
            return
        if self._in_fast:
            self.ledger.append('error', ticker=o['ticker'], message=str(error), status=error.status, code=error.code,
                               error_class=error.error_class, counts=False, source='fast')
            return
        self.ledger.append('error', ticker=o['ticker'], message=str(error), status=error.status, code=error.code,
                           error_class=INFRA, counts=not self._infra_seen)
        self._infra_seen = True

    def _manage_exits(self, rows: dict, prices: dict) -> None:
        """
        Exit orders for everything held: placed after fills, downgraded when the uptrend weakens, the stop
        moved to cost after Target 1 (split). Regular session: OCO target + stop pairs. Pre-market / after
        hours: limit targets only and a watched stop. A size change or a session boundary (wrong style)
        cancels the exits and re-places them in the same cycle once the cancels are confirmed. Each ticker
        on its own: a broker error on one never stops the others.
        """
        for ticker in list(self.ledger.state().held()):
            state = self.ledger.state()
            h = state.held().get(ticker)
            if h is None:
                continue
            if ticker in self._human_selling and not [o for o in state.open_orders(ticker, 'exit') if o['leg'] == 'xs']:
                continue                        # a human sell_now: its sell goes in once the cancels are done
            if state.open_orders(ticker, 'flatten'):
                continue                        # a flatten sell is working: no new exits beside it (they would
                #                                 sell shares the flatten already sold: personal core 2026-10-30)
            why = self._session_only_due(ticker, state)
            if why:
                self._guard(ticker, self._session_only_exit, ticker, h, state, rows, prices, why)
                continue
            self._guard(ticker, self._manage_ticker, ticker, h, state, rows, prices)

    def _manage_ticker(self, ticker: str, h, state, rows: dict, prices: dict) -> None:
        if news_book.enabled(self.settings) and ticker in news_book.tickers(self.ledger.records):
            self._manage_news(ticker, h, state, rows, prices)
            return
        levels = self._levels(ticker, rows)
        live = {**levels, **{k: v for k, v in rows.get(ticker, {}).items() if k in READ_KEYS}}
        china = ticker in self._model_entries(china_mod.CHINA)
        hod = ticker in self._runner_hod_entries() or ticker in self._model_entries(candles_mod.CANDLE) or china or \
            ticker in self._model_entries(bounce_mod.LOW_BOUNCE)
        # a runner HOD break / a candle trade / a China timing scalp: its own target / stop / time stop only
        mode = state.exit_modes.get(ticker)
        if mode in (explosive.RUNNER, explosive.PARTIAL) and levels.get('Exit_Plan') != mode and \
                getattr(self.settings, 'exit_trail', 'off') != 'off' and self._trail_record(ticker) is None and \
                any(r.get('event') == 'exit_trail' and r.get('ticker') == ticker for r in self.ledger.records):
            mode = None                     # a new round after a trailed one: its own exits until it activates again
        if mode is None:
            mode = strategy.exit_mode(live, self.settings.split_min_reward_risk)
            if self.settings.pressure_exits or hod:     # one exit: pressure sells it / the runner's fixed target
                mode = strategy.TARGET1
            plan = levels.get('Exit_Plan')
            if plan in (explosive.RUNNER, explosive.PARTIAL) and not hod and not self.settings.pressure_exits:
                mode = plan                     # the trailed exits (explosive runner / big gainer)
            if ticker in self.agent_target1 and mode != strategy.TARGET1:     # the agent: everything at Target 1
                mode = strategy.TARGET1
            self.ledger.append('exit_mode', ticker=ticker, mode=mode, reads=_reads(live))
        open_exits = state.open_orders(ticker, 'exit')
        stop = state.stops.get(ticker) or num(levels.get('Stop_Exit'))
        last = prices.get(ticker)
        stopping = [o for o in open_exits if o['leg'] == 'xs']
        if stopping:                        # the watched stop (or an exit fallback) fired: keep its sell marketable
            if last:
                price = px(last * (1 - self.settings.ext_stop_slippage_pct / 100))
                with self._protect_priority():
                    for o in stopping:
                        if (o.get('limit_price') or 0) > price + 0.005:
                            self._replace(o, limit_price=price)
            return
        if china and last:                  # the hard max loss, the time stop, the first reversal: out now
            why = self._china_exit(ticker, h, last)
            if why:
                self.ledger.append('plan_exit', ticker=ticker, last=last, avg_cost=round(h.avg_cost, 4),
                                   model=china_mod.CHINA, reason=why)
                self._stop_out(ticker, open_exits, last, why)
                return
        trail = self._guarded_trail(ticker, h, state, levels, mode, stop, last, hod and not china)
        if trail:                           # exit_trail: the EMA9 trail and the trailing stop, no fixed target
            mode, levels = trail['mode'], trail['levels']
            if trail['new']:
                state = self.ledger.state()
                h = state.held().get(ticker)
                if h is None:
                    return
                open_exits = state.open_orders(ticker, 'exit')
                if open_exits:
                    return                  # the cancels are not confirmed yet: re-placed next cycle
            n = int(self.settings.trail_closes)
            due = explosive.trail_due(self._plan_bars(ticker), self.now,
                                      datetime.datetime.fromisoformat(str(trail['since'])), n) if last else None
            if due:
                why = (f"exit trail: {n} 5m closes under EMA9 (last {due['bar']} close {due['close']:.4g} "
                       f"< {due['ema9']:.4g})")
                self.ledger.append('plan_exit', ticker=ticker, last=last, avg_cost=round(h.avg_cost, 4), reason=why,
                                   exit_plan='exit_trail')
                self._stop_out(ticker, open_exits, last, why)
                return
            k = float(self.settings.trail_stop_r or 0)
            high = self._high_since_entry(ticker, self._plan_bars(ticker)) if k > 0 and trail['risk'] > 0 else None
            if high:
                stop = self._raise_trail_stop(ticker, high, k, trail['risk'], stop, last, open_exits, 'exit trail')
        elif mode in (explosive.RUNNER, explosive.PARTIAL) and last is not None:
            why = self._trail_due(ticker, mode, state)
            if why:                         # the EMA9 trail: 2 5m closes under it (a big gainer after Target 1)
                self.ledger.append('plan_exit', ticker=ticker, last=last, avg_cost=round(h.avg_cost, 4), reason=why,
                                   exit_plan=mode)
                self._stop_out(ticker, open_exits, last, why)
                return
            k = float(getattr(self.settings, 'explosive_trail_stop_r', 0) or 0)
            if k > 0 and mode == explosive.RUNNER and levels.get('Exit_Plan') == explosive.RUNNER:
                # 11/09 NWGL: an explosive runner had only its EMA9 rule and the first stop (-15 %); it gave back
                # +2.7R in 12 minutes. explosive_trail_stop_r > 0: its stop trails the high since the buy too.
                init = num(levels.get('Stop_Exit'))
                risk_ = float(h.avg_cost) - init if init else 0.0
                high = self._high_since_entry(ticker, self._plan_bars(ticker)) if risk_ > 0 else None
                if high:
                    stop = self._raise_trail_stop(ticker, high, k, risk_, stop, last, open_exits,
                                                  'explosive runner trail')
        held_min = self._runner_hod_time_up(ticker) if hod and not china and not trail else None
        if held_min is not None and last:
            bounce = ticker in self._model_entries(bounce_mod.LOW_BOUNCE)
            self.ledger.append('plan_exit', ticker=ticker, last=last, avg_cost=round(h.avg_cost, 4),
                               model=bounce_mod.LOW_BOUNCE if bounce else RUNNER_HOD,
                               reason=(f"low bounce time stop: held {held_min:.0f} min "
                                       f"(low_bounce_time_stop_min {self.settings.low_bounce_time_stop_min:g})"
                                       if bounce else f"runner time stop: held {held_min:.0f} min "
                                       f"(runner_time_stop_min {self.settings.runner_time_stop_min:g})"))
            self._stop_out(ticker, open_exits, last, f"runner time stop ({held_min:.0f} min)")
            return
        why = self._quota_time_stop(ticker, h, last) if last and not hod else ''
        if why:                             # a stalled forced position gives its slot back (personal quota)
            self.ledger.append('plan_exit', ticker=ticker, last=last, avg_cost=round(h.avg_cost, 4),
                               model=quota_mod.FORCED_TYPE, reason=why)
            self._stop_out(ticker, open_exits, last, why)
            return
        if (not hod or self.settings.runner_trail) and \
                (self.settings.resting_breakeven_pct > 0 or self.settings.resting_trail_from_pct > 0):
            raised = plan_rules.ratchet_stop(h.avg_cost, self._high_since_entry(ticker, self._plan_bars(ticker)),
                                             self.settings)
            if raised is not None and (stop is None or raised > stop + 0.005) and \
                    self._raise_ok(ticker, raised, self._market_ref(ticker, last), stop, 'plan'):
                # a raise never lands at or over the market: it would sell at once (11/02 CLRO / INLF / FTFT)
                self.ledger.append('stop_level', ticker=ticker, stop_price=raised, note='plan: stop raised')
                stop = raised
                if not self.extended:
                    for o in open_exits:            # the resting stop order follows (Webull holds it)
                        if o['order_type'] == 'STOP_LOSS' and (o.get('stop_price') or 0) < raised - 0.005:
                            self._replace(o, stop_price=raised)
        be_r = float(getattr(self.settings, 'breakeven_at_r', 0) or 0)
        if be_r > 0:                        # the 11/09 rules replay C6: the stop to cost once the high is +be_r R
            init = num(levels.get('Stop_Exit'))
            risk_ = float(h.avg_cost) - init if init else 0.0
            high = self._high_since_entry(ticker, self._plan_bars(ticker)) if risk_ > 0 else None
            if high and high >= float(h.avg_cost) + be_r * risk_:
                be = px(float(h.avg_cost) * (1 + self.settings.resting_breakeven_pad_pct / 100))
                if (stop is None or be > stop + 0.005) and \
                        self._raise_ok(ticker, be, self._market_ref(ticker, last), stop, 'breakeven'):
                    self.ledger.append('stop_level', ticker=ticker, stop_price=be,
                                       note=f"breakeven: high {high:.4g} = +{(high - h.avg_cost) / risk_:.2f}R "
                                            f"(breakeven_at_r {be_r:g})")
                    stop = be
                    if not self.extended:
                        for o in open_exits:        # the resting stop order follows
                            if o['order_type'] == 'STOP_LOSS' and (o.get('stop_price') or 0) < be - 0.005:
                                self._replace(o, stop_price=be)
        if self._macro_mode() != 'off':     # macro events: tighten / flatten before the release
            stop, sold = self._macro_exit(ticker, h, stop, last, open_exits)
            if sold:
                return
        warn = self._pattern_exit(ticker) if last is not None else None
        if warn:                            # pattern_mode edge: a use=exit pattern on the held stock's last bars
            kind, level, why = warn
            if kind == 'exit' or (level is not None and last <= level):
                self.ledger.append('plan_exit', ticker=ticker, last=last, avg_cost=round(h.avg_cost, 4), reason=why)
                self._stop_out(ticker, open_exits, last, why)
                return
            if level is not None and (stop is None or level > stop + 0.005) and \
                    self._raise_ok(ticker, level, self._market_ref(ticker, last), stop, 'pattern'):
                self.ledger.append('stop_level', ticker=ticker, stop_price=level, note=f"pattern: {why}")
                stop = level
                if not self.extended:
                    for o in open_exits:            # the resting stop order follows (a normal stop, replaced)
                        if o['order_type'] == 'STOP_LOSS' and (o.get('stop_price') or 0) < level - 0.005:
                            self._replace(o, stop_price=level)
        if risk.locked_out(state, ticker, self.phase):  # no new exit orders: the stop watched, then the flatten
            if last is not None and stop is not None and last <= stop:
                self._stop_out(ticker, open_exits, last, f"watched stop {stop:.2f}: last {last:.2f}", stop=stop)
            return
        if last and state.fallback_pending(ticker, self.phase):
            self._stop_out(ticker, open_exits, last, 'exit refused: marketable sell')
            return
        if self.extended and last is not None and stop is not None and last <= stop:
            self._stop_out(ticker, open_exits, last, f"watched stop {stop:.2f}: last {last:.2f}", stop=stop)
            return
        if self.settings.pressure_exits and last is not None and not hod and not trail:
            bars = self._plan_bars(ticker)
            why = plan_rules.pressure_exit(h.avg_cost, last, self._high_since_entry(ticker, bars),
                                           plan_rules.session_bars(bars, self.now), self.settings)
            if why:
                self.ledger.append('plan_exit', ticker=ticker, last=last, avg_cost=round(h.avg_cost, 4), reason=why)
                self._stop_out(ticker, open_exits, last, why)
                return
        if open_exits and all(o['leg'] in PROTECT_LEGS for o in open_exits) and not self.extended and \
                self._protected_recently(ticker):
            return                              # the protective stop rests; the pair is tried again later
        covered = sum(o['quantity'] - (o.get('filled_qty') or 0) for o in open_exits
                      if o['order_type'] == 'LIMIT' or (o['order_type'] == 'STOP_LOSS' and o['leg'] == 'xrs'))
        has_stop = any(o['order_type'] == 'STOP_LOSS' for o in open_exits)
        # a capless runner (explosive.cap_off) has no limit for its runner shares: outside 9:30-16:00 those have no order
        capless = mode in (explosive.RUNNER, explosive.PARTIAL) and \
            explosive.cap_off(num(levels.get('Trail_Cap')), h.avg_cost)
        short_ok = capless and self.extended and covered < h.shares
        if open_exits and ((covered != h.shares and not short_ok) or has_stop == self.extended):
            why = (f"resize exits to {h.shares} shares" if covered != h.shares else
                   f"{self.phase or 'closed'} session: re-place the exits as "
                   + ('limit sells (no stop orders outside 9:30-16:00)' if self.extended else 'target + stop pairs'))
            for o in open_exits:
                self._cancel(o, why)
            state = self.ledger.state()
            h = state.held().get(ticker)
            if h is None or state.open_orders(ticker, 'exit'):
                return                      # not cancelled yet (or sold): re-place next cycle
            open_exits = []
        first_target_hit = any(o['leg'] == 'x1t' and o['status'] == 'FILLED'
                               for o in state.orders.values() if o['ticker'] == ticker)
        if not open_exits:
            if not self.extended and last is not None and stop is not None and last <= stop:
                # the market is already at or through the stop: Webull refuses a sell stop at or above the
                # market (OPENAPI_STOP_PRICE_MUST_BE_LESS_THAN_MARKET_PRICE, ACCO 2026-10-30 09:40), so sell
                # now with the marketable limit the stop would have become
                self._stop_out(ticker, [], last, f"stop {stop:.2f} at or above the market (last {last:.2f})",
                               stop=stop)
                return
            version = state.exit_versions.get(ticker, 0) + 1
            place_levels, place_mode = levels, mode
            if self.settings.pressure_exits:   # the resting target is only a cap; the stop is the plan's
                cap = px(h.avg_cost * (1 + self.settings.pressure_cap_pct / 100))
                place_levels, place_mode = {**levels, 'Sell_Target_1': cap}, strategy.TARGET1
            if mode == strategy.SPLIT and first_target_hit:    # re-placed after Target 1: the rest at Target 2
                place_levels = {**levels, 'Sell_Target_1': levels.get('Sell_Target_2')}
                place_mode = strategy.TARGET1
            cap = num(levels.get('Trail_Cap'))
            cap_leg = ''                    # the leg whose target is the cap, when the cap is off (no cap order)
            if mode == explosive.RUNNER or (mode == explosive.PARTIAL and first_target_hit):
                if cap:                     # no Target 1 sale: the cap rests, the trail / stop sell first
                    place_levels = {**levels, 'Sell_Target_1': cap}
                place_mode = strategy.TARGET1
                if capless:
                    cap_leg = 'x1'
            elif place_mode == explosive.PARTIAL and capless:
                cap_leg = 'x2'
            bump = self._target_bump(ticker)
            if bump:                            # a refused target: the targets a tick higher per refusal
                place_levels = {**place_levels, **{k: px(num(place_levels.get(k)) + bump * tick(num(place_levels.get(k))))
                                                   for k in ('Sell_Target_1', 'Sell_Target_2')
                                                   if num(place_levels.get(k)) is not None}}
            over = cap if place_mode == explosive.PARTIAL else None     # the trailed part rests at the cap
            frac = self.settings.big_gainer_t1_frac
            if self.extended:
                intents = planner.ext_exit_intents(ticker, h.shares, place_levels, place_mode, self.day, version,
                                                   target_override=over, first_frac=frac)
            else:
                intents = planner.exit_intents(ticker, h.shares, place_levels, place_mode, self.day, version,
                                               stop_price=stop, target_override=over, first_frac=frac)
            if cap_leg:
                intents = planner.drop_runner_cap(intents, cap_leg, self.day, version)
                if not intents:
                    return                  # outside 9:30-16:00 an all-runner position: the watched stop only
            if not intents and h.shares > 0:
                # held with no target / stop level (an adopted fill not in today's plan): no broker exit can be
                # placed; named once a day with an alert instead of nothing at all (PROD trader_exits.inc 11/20)
                if not any(r.get('event') == 'no_exit_levels' and r.get('ticker') == ticker for r in self.ledger.records):
                    self.ledger.append('no_exit_levels', ticker=ticker, shares=h.shares)
                    log.error("%s is held with no exit levels: no broker exit order; the flatten sells it", ticker)
                    self._alert(f"OSA {self.mode}: {ticker} is held with no exit levels",
                                f"{ticker} {h.shares} shares: no target or stop level, so no broker exit order; the "
                                "flatten sells it")
            with self._protect_priority():      # the exit pair after a fill never gives way to the rate budget
                try:
                    self._place(intents, version=version)
                except BrokerError as error:
                    if self.extended or stop is None or not self.settings.exit_protect_stop or \
                            error.error_class in (AUTH, RATE) or _stop_through(error) or _duplicate(error):
                        raise                   # a stop through the market sells, a duplicate reconciles (_rejected)
                    self._pair_failed(ticker, h.shares, stop, last, version, error, place_levels)
            return
        if mode == strategy.SPLIT and strategy.weakened(live):
            self.ledger.append('exit_mode', ticker=ticker, mode=strategy.TARGET1, reads=_reads(live),
                               note='uptrend weakened: Target 2 lowered')
            t1 = num(levels.get('Sell_Target_1'))
            new_limit = px(max(t1, prices.get(ticker) or t1))
            new_limit = risk.safe_target(new_limit, last, h.avg_cost, risk.band_pct(self.settings, self.extended))
            for o in open_exits:
                if o['leg'] == 'x2t' and o.get('limit_price') != new_limit:
                    self._replace(o, limit_price=new_limit)
        if mode == strategy.SPLIT and first_target_hit:
            avg = px(h.avg_cost)
            moves = [o for o in open_exits if o['order_type'] == 'STOP_LOSS' and (o.get('stop_price') or 0) < avg]
            if ((self.extended and (stop or 0) < avg) or moves) and \
                    not self._raise_ok(ticker, avg, self._market_ref(ticker, last), stop, 'target 1: to cost'):
                return                          # the market is at or under the cost: the old stop stays, tried again
            if self.extended and (stop or 0) < avg:
                self.ledger.append('stop_level', ticker=ticker, stop_price=avg, note='Target 1 filled: stop to cost')
            for o in moves:
                self._replace(o, stop_price=avg)   # after Target 1 the rest can't turn into a loss

    def _pair_failed(self, ticker: str, shares: int, stop: float, last, version: int, error: BrokerError,
                     levels: dict | None = None) -> None:
        """The target + stop pair failed in the regular session (an error or a refusal that is neither a stop through
        the market nor a duplicate): recorded (a refusal never counts toward the lockout or the reject storm and never
        sets off the exit fallback: the pair is the broker's problem, not the ticker's), and from the
        exit_protect_after-th failure this session a plain resting STOP_LOSS for every share goes in at the stop (and
        a plain limit target beside it with exit_protect_target), with an ALERT in the ledger (exit_protect). Before
        that the stop is watched (_manage_ticker sells at once at or under it) and the next pass tries the pair again.
        10/27 CLRO: every pair refused (OPENAPI_PARAM_ERR, invalid combo_type OCO), no stop all day, sold at 4.70
        against a 5.10 stop after 16:00."""
        session = self.phase or 'closed'
        if error.error_class == REJECT:
            o = error.order or {}
            self.ledger.append('reject', ticker=ticker, side=o.get('side'), order_type=o.get('order_type'),
                               price=o.get('price'), purpose='exit', leg=o.get('leg'), action=o.get('action'),
                               session=session, code=error.code, status=error.status, message=str(error),
                               counts=False, pair_failed=True)
            log.warning("%s: the broker refused the exit pair: %s", ticker, error)
        else:
            self._ticker_error(ticker, error)
        n = 1 + sum(1 for r in self.ledger.records if r['event'] == 'exit_pair_failed' and r.get('ticker') == ticker
                    and r.get('session') == session)
        self.ledger.append('exit_pair_failed', ticker=ticker, session=session, attempt=n, error=str(error)[:200])
        if n < max(1, int(self.settings.exit_protect_after or 1)):
            log.warning("ALERT %s: exit pair failed (%d of %d): the stop %.4g is watched, the pair is tried again",
                        ticker, n, self.settings.exit_protect_after, stop)
            return
        # a pair that timed out (infra) may be at the broker: it is kept as place_unknown and adopted next pass, and a
        # full size protective stop now could double the sell (PROD trader_exits.inc 11/20). Deferred only while a
        # place_unknown of this ticker's exit is unresolved and younger than 15 min (a failed preview, or a 5xx that
        # keeps coming, must not leave it unprotected all session)
        if error.error_class == INFRA and self._place_unknown_pending(ticker, 'exit', PLACE_UNKNOWN_WAIT_SEC):
            self.ledger.append('exit_protect_deferred', ticker=ticker,
                               reason='the exit pair timed out: asking the broker before any protective stop')
            log.warning("%s: the exit pair timed out: asking the broker before any protective stop", ticker)
            return
        self._protect(ticker, shares, stop, last, version, error, levels)

    def _protect(self, ticker: str, shares: int, stop: float, last, version: int, error: BrokerError,
                 levels: dict | None = None) -> None:
        """A plain STOP_LOSS sell for every share at the stop (sold at once when the market is already there), so the
        position never sits without a stop; with exit_protect_target a plain limit target at Target 1 too, placed on
        its own (a refusal of it never sells). ALERT in the ledger: exit_protect (alert True)."""
        target = num((levels or {}).get('Sell_Target_1')) if self.settings.exit_protect_target else None
        self.ledger.append('exit_protect', ticker=ticker, stop=stop, shares=shares, error=str(error)[:200], alert=True,
                           target=target)
        log.warning("ALERT %s: exit orders failed (%s): a plain stop at %.2f for %d shares", ticker, error, stop, shares)
        if last is not None and last <= stop:
            self._stop_out(ticker, [], last, f"exit orders failed and the stop {stop:.2f} is at or above the market",
                           stop=stop)
            return
        self._place([planner.OrderIntent(ticker, 'ps', 'SELL', 'STOP_LOSS', int(shares),
                                         planner.client_order_id(self.day, ticker, f"psv{version}"),
                                         stop_price=px(stop), purpose='exit')], version=version)
        if target and (last is None or target > last):
            self._guard(ticker, self._place, [planner.OrderIntent(
                ticker, 'pt', 'SELL', 'LIMIT', int(shares), planner.client_order_id(self.day, ticker, f"ptv{version}"),
                limit_price=px(target), purpose='exit')], version=version)

    def _exit_duplicate(self, ticker: str, error: BrokerError, session: str) -> None:
        """An exit order refused as a duplicate (Webull's OPENAPI_ORDER_RISK_RULE_DUPLICATE_ORDER_CHECK, or a client
        order id the broker already has) is treated as already placed, never as a refusal to sell (11/02 INO 08:02: the
        exit fallback read the second target's duplicate reject as a refused sell and sold all 4,912 shares a minute
        after the buy, -$295). Each order of the refused request the broker knows by its client order id is recorded as
        placed (reconciled, its status follows in _sync); the rest are twins of orders already working: the position
        is kept, the shares no stop covers get a plain stop and the targets go a tick higher next (_target_refused)."""
        o = error.order or {}
        intents = list(getattr(error, 'intents', None) or [])
        version = getattr(error, 'version', None) or self.ledger.state().exit_versions.get(ticker, 0) or 1
        found = []
        for i in intents:
            try:
                d = self.broker.order(i.client_order_id)
            except BrokerError as lookup:
                log.warning("%s: duplicate check of %s failed (%s)", ticker, i.client_order_id, lookup)
                d = {}
            if d and d.get('status') and i.client_order_id not in self.ledger.state().orders:
                self.ledger.append('placed', intent=i.record(), order_id=d.get('order_id'), combo_order_id=None,
                                   version=version, reconciled=True, **self._slot_tag(ticker))
                found.append(i.leg)
        self.ledger.append('exit_duplicate', ticker=ticker, leg=o.get('leg'), price=o.get('price'), session=session,
                           code=error.code, reconciled=found)
        log.warning("ALERT %s: exit %s at %s refused as a duplicate: %s", ticker, o.get('leg'), o.get('price'),
                    f"already at the broker ({', '.join(found)})" if found else 'a twin of a working order: kept')
        if intents and len(found) == len(intents):
            return                              # every order is at the broker: nothing else to do
        self._target_refused(ticker, o, session)

    def _target_refused(self, ticker: str, o: dict, session: str) -> None:
        """A refused target leg (11/02 INO: Webull's duplicate order check on the second target; the exit fallback
        then sold all 4,912 shares at 2.19): the legs already working stay, the shares no stop order covers get a
        plain STOP_LOSS at the stop (watched outside 9:30-16:00), and the next placement prices the targets one tick
        higher per refusal this session. Only a stop that cannot be placed sells."""
        state = self.ledger.state()
        h = state.held().get(ticker)
        self.ledger.append('target_refused', ticker=ticker, leg=o.get('leg'), price=o.get('price'), session=session)
        log.warning("ALERT %s: target %s at %s refused: the position is kept (stop covered), the target goes a tick "
                    "higher next", ticker, o.get('leg'), o.get('price'))
        if h is None or self.extended:
            return
        stop = state.stops.get(ticker) or num(self._levels(ticker, {}).get('Stop_Exit'))
        covered = sum(x['quantity'] - (x.get('filled_qty') or 0) for x in state.open_orders(ticker, 'exit')
                      if x['order_type'] == 'STOP_LOSS')
        rest = int(h.shares - covered)
        if rest <= 0 or not stop:
            return
        last = self._prices.get(ticker)
        if last is not None and last <= stop:
            self._guard(ticker, self._stop_out, ticker, state.open_orders(ticker, 'exit'), last,
                        f"stop {stop:.2f} at or above the market (last {last:.2f})", stop=stop)
            return
        version = state.exit_versions.get(ticker, 0) + 1
        self._guard(ticker, self._place, [planner.OrderIntent(
            ticker, 'ps', 'SELL', 'STOP_LOSS', rest, planner.client_order_id(self.day, ticker, f"psv{version}"),
            stop_price=px(stop), purpose='exit')], version=version)

    def _target_bump(self, ticker: str) -> int:
        """Target refusals of this ticker this session (each moves the next targets a tick higher)."""
        session = self.phase or 'closed'
        return sum(1 for r in self.ledger.records if r['event'] == 'target_refused' and r.get('ticker') == ticker
                   and r.get('session') == session)

    def _protected_recently(self, ticker: str) -> bool:
        since = (self.now - datetime.timedelta(minutes=self.settings.exit_protect_retry_min)).isoformat(timespec='seconds')
        return any(r['event'] == 'exit_protect' and r.get('ticker') == ticker and r.get('time', '') >= since
                   for r in self.ledger.records)

    @contextlib.contextmanager
    def _protect_priority(self):
        """A stop-out sell (and its cancels) and the exit pair right after a fill take the rate budget at the
        cycle's priority, also on a fast pass: they wait for a token (at most the budget's max_wait) and never
        give way (RateBudgetYield). 11/03: every watched-stop sell waited 27 s to 3 min 44 s for the next cycle
        (DTST, CNSY, ATHE, EBS, about $455). The rest of the fast pass still gives way."""
        before = getattr(self.broker, 'priority', None)
        if before == 'fast':
            self.broker.priority = 'cycle'
        try:
            yield
        finally:
            if before == 'fast':
                self.broker.priority = before

    def _stop_out(self, ticker: str, open_exits: list, last: float, why: str, stop: float | None = None,
                  shares: int | None = None) -> None:
        """Sell everything with a limit ext_stop_slippage_pct under the last price (marketable): the watched
        stop (pre-market / after hours, or a locked out ticker), or the fallback for a refused exit. The
        open exits are cancelled first; the sell goes in once the cancels are in (else next cycle). Runs at
        the cycle's rate budget priority (_protect_priority): a fast pass never gives way on a stop-out."""
        with self._protect_priority():
            self._stop_out_now(ticker, open_exits, last, why, stop, shares)

    def _stop_out_now(self, ticker: str, open_exits: list, last: float, why: str, stop: float | None,
                      shares: int | None) -> None:
        for o in open_exits:
            self._cancel(o, why)
        state = self.ledger.state()
        h = state.held().get(ticker)
        if h is None or state.open_orders(ticker, 'exit'):
            return                              # sell next cycle, once the targets are cancelled
        version = state.exit_versions.get(ticker, 0) + 1
        if stop is not None:
            self.ledger.append('ext_stop', ticker=ticker, last=last, stop=stop, session=self.phase)
            log.warning("%s: watched stop %.2f hit (last %.2f): selling %d with a limit order", ticker, stop, last,
                        h.shares)
        else:
            log.warning("%s: %s: selling %d with a limit order near the last price %.2f", ticker, why, h.shares, last)
        qty = h.shares if shares is None else min(shares, h.shares)
        self._place([planner.stop_out_intent(ticker, qty, last, self.settings.ext_stop_slippage_pct, self.day,
                                             version)], version=version)

    def _last_price(self, ticker: str, holding) -> float | None:
        """The latest price for a limit flatten: fresh bars, else the dry run's last price, else the cost."""
        if self.bars_loader is not None:
            try:
                bars = self.bars_loader(ticker)
                if bars is not None and not getattr(bars, 'empty', True):
                    return float(bars['Close'].iloc[-1])
            except Exception as error:
                log.warning("%s: no fresh price for the flatten (%s)", ticker, error)
        price = getattr(self.broker, 'prices', {}).get(ticker)
        if price:
            return float(price)
        log.warning("%s: no last price: the flatten limit is set from the average cost", ticker)
        return holding.avg_cost or None

    def position_slots(self, prices: dict) -> conditions.Slots:
        """Positions allowed now from market conditions and capital (settings.dynamic_positions)."""
        bars = None
        if self.bars_loader is not None:
            try:
                bars = self.bars_loader(self.settings.market_symbol)
            except Exception as error:
                log.warning("%s: no bars for the market read (%s): Neutral", self.settings.market_symbol, error)
        trend = conditions.market_trend(bars, self.now, self.phase)
        score, source = conditions.session_score(self.paths.data_dir / 'screeners' / 'sip' / 'validation',
                                                 self.phase, self.settings.score_days)
        state = self.ledger.state()
        open_now = len(set(state.held()) | {o['ticker'] for o in state.open_orders(purpose='entry')})
        slots = conditions.position_slots(self.settings, trend, score, source, open_now,
                                          risk.spendable_cash(state, self._cash()))
        last = next((r for r in reversed(self.ledger.records) if r['event'] == 'positions'), None)
        if last is None or last.get('slots') != slots.slots or last.get('market') != slots.market:
            self.ledger.append('positions', **slots.record())
            log.info("Positions by conditions: %s", slots.why())
        return slots

    def account_held_outside(self) -> set:
        """Tickers the account holds that the trader didn't buy (more shares than the ledger holds)."""
        try:
            positions = self.broker.positions()
        except BrokerError as error:
            log.warning("positions unavailable (%s): no account-held check this cycle", error)
            return set()
        held = self.ledger.state().held()
        return {t for t, q in positions.items() if q > (held[t].shares if t in held else 0) + 1e-9}

    # ---- news slots (broker/news_slots.py) ----
    def slot_kinds(self) -> dict:
        """{ticker: 'news' | 'surge'} of the tickers bought today in a news slot ('slot_entry' ledger lines)."""
        return {r['ticker']: r.get('slot', 'news') for r in self.ledger.records if r.get('event') == 'slot_entry'}

    def slot_tickers(self) -> set:
        return set(self.slot_kinds())

    def _slot_tag(self, ticker: str) -> dict:
        """The slot a ticker's orders and fills are marked with (only while news slots are on)."""
        if getattr(self.settings, 'news_slots', 0) <= 0:
            return {}
        return {'slot': self.slot_kinds().get(ticker, 'regular')}

    def _news_slot(self, row: dict, ticker: str, last, state, base) -> tuple:
        """(True, info) when the pick may take a free news slot, else (False, why not)."""
        from . import news_slots
        open_slots = [t for t in self.slot_tickers()
                      if t in state.held() or t in {o['ticker'] for o in state.open_orders(purpose='entry')}]
        if len(open_slots) >= base.news_slots:
            return False, f"all {base.news_slots} in use ({', '.join(sorted(open_slots))})"
        price = last if last is not None else num(row.get('Buy_Start'))
        why = news_slots.precheck(row, price, base)     # no bars fetched for a pick that can't qualify anyway
        if why:
            return False, why
        cache = self.__dict__.setdefault('_slot_bars', {})
        if ticker not in cache:                 # a cycle's lookups are capped in number and time (280 s a cycle)
            budget = self.__dict__.setdefault('_slot_budget', {'n': 0, 'start': time.monotonic()})
            spent = time.monotonic() - budget['start']
            if budget['n'] >= news_slots.LOOKUPS_PER_CYCLE or spent >= news_slots.CYCLE_BUDGET_SEC:
                return False, f"this cycle's {budget['n']} volume lookups used ({spent:.0f} s): next cycle"
            budget['n'] += 1
            cache[ticker] = news_slots.fetch_bars(ticker, self.now, self.paths.data_dir)
        bars, source = cache[ticker]
        return news_slots.qualifies(row, price, base, bars, self.now, source)

    def _hard_flags(self, row: dict, ticker: str, night: bool = False) -> tuple[dict, str]:
        """toxicity_hard_flags (paper / virtual, never live): (the row with the fundamentals and flags in its toxicity,
        why it is not bought or ''). A late filing, a share capital increase / reverse split, an ATM or a fresh shelf
        is a no-buy on every path; toxicity_no_buy: so is a score at or over toxicity_threshold; overnight: a
        session_only stock (tox_flags.pre_buy_toxicity)."""
        s = self.settings
        if self.mode == 'live':
            return row, ''
        if not getattr(s, 'toxicity_hard_flags', False):
            why, info = Trader._china_check(self, ticker, row)
            row = (info.get('row') or row) if why else row
        else:
            thr = float(s.toxicity_threshold) if getattr(s, 'toxicity_no_buy', False) else None
            row, why = tox_flags.gate(row, ticker, self.now, self._news_root(), getattr(self, 'tox_checker', None),
                                      threshold=thr, night=night, points=toxicity.points_from(s),
                                      borrow_fn=self._borrow_status,
                                      china_no_long=bool(getattr(s, 'china_small_cap_no_long', False)))
        if why and self._tox_info():        # toxicity_mode 'info': a shadow line, never a refusal
            self._tox_shadow(ticker, why, {'hard_flags': _flags_in(why), 'row': row}, step='night' if night else 'place')
            why = ''
        return row, why

    def _tox_step1(self, ticker: str, row: dict) -> tuple[str, dict]:
        """Step 1 of the pre-buy check: tox_flags.pre_buy_toxicity (the headline + SEC filing pull and the hard flags)
        when toxicity_hard_flags is on (paper / virtual), else the no-op hook."""
        s = self.settings
        if self.mode == 'live':
            return pre_buy.pre_buy_toxicity(ticker, row, self.now)
        if not getattr(s, 'toxicity_hard_flags', False):
            why, info = pre_buy.pre_buy_toxicity(ticker, row, self.now)
            china, extra = Trader._china_check(self, ticker, row)
            return (china, {**(info or {}), **extra}) if china else (why, info)
        thr = float(s.toxicity_threshold) if getattr(s, 'toxicity_no_buy', False) else None
        return tox_flags.pre_buy_toxicity(ticker, row, self.now, self._news_root(), getattr(self, 'tox_checker', None),
                                          threshold=thr, points=toxicity.points_from(s), borrow_fn=self._borrow_status,
                                          china_no_long=bool(getattr(s, 'china_small_cap_no_long', False)))

    def _china_check(self, ticker: str, row: dict) -> tuple[str, dict]:
        """Without toxicity_hard_flags (no pull), china_small_cap_no_long: ('china_small_cap: ...', info) for a China
        small cap by the row and the Finviz facts (toxicity.china_small_cap; no EDGAR address then), else ('', {})."""
        if self.mode == 'live' or not getattr(self.settings, 'china_small_cap_no_long', False):
            return '', {}
        try:
            full = tox_flags.enrich(row or {}, tox_flags.finviz_facts(self._news_root(), ticker), {})
            china = toxicity.china_small_cap(full)
        except Exception as error:          # noqa: BLE001 - fail open
            log.warning("%s: china check failed (%s)", ticker, error)
            china = ''
        if china:
            return f"china_small_cap: {china} (no long)", {'hard_flags': ['china_small_cap'], 'china_small_cap': china,
                                                           'row': full}
        return '', {}

    def _borrow_status(self, ticker: str):
        """Webull's shortable / easy-to-borrow (HTB) for the shorts watch list; None when the broker has no such call."""
        fn = getattr(self.broker, 'borrow_status', None)
        return (fn([ticker]) or {}).get(ticker) if fn else None

    # ---- toxicity_mode 'info' (design rule 11/05: "The toxic rule is for holding more than one day ... Not for trading
    # decisions"; "toxic need to used the decision to sell for a loss at the market close or after hours") ----
    def _tox_info(self) -> bool:
        """toxicity_mode 'info' (the default): toxicity never refuses, sizes or exits intraday; 'gate': the old rules."""
        return str(getattr(self.settings, 'toxicity_mode', 'info') or 'info').strip().lower() != 'gate'

    def _tox_shadow(self, ticker: str, why: str, info: dict | None = None, step=1) -> None:
        """The ledger line of a toxicity refusal that did not happen (toxicity_mode 'info'): event toxicity_shadow,
        reason 'toxicity flag: <why>', the flags; once per ticker, step and reason a day."""
        info = info or {}
        reason = f"toxicity flag: {why}"
        if any(r.get('event') == 'toxicity_shadow' and r.get('ticker') == ticker and r.get('step') == step
               and r.get('reason') == reason for r in self.ledger.records):
            return
        row = info.get('row') or {}
        flags = [str(f) for f in (info.get('hard_flags') or [])] or _flags_in(why)
        self.ledger.append('toxicity_shadow', ticker=ticker, step=step, reason=reason, flags=flags,
                           toxicity=info.get('toxicity', row.get('Toxicity')),
                           reasons=info.get('toxicity_reasons') or row.get('Toxicity_Reasons') or '',
                           session_only=info.get('session_only_reason') or row.get('Session_Only') or '',
                           session=self.phase, mode='info')

    def _tox_flags_of(self, ticker: str, last=None, check: bool = True) -> list:
        """The toxicity flags known for a held ticker: today's toxicity_shadow lines, its entry line's session_only and
        a score at or over toxicity_threshold, step 1's last answer; none known and check: one check now (ledgered)."""
        out = []
        add = lambda x: out.append(str(x)) if x and str(x) not in out else None     # noqa: E731
        thr = float(getattr(self.settings, 'toxicity_threshold', 60) or 60)
        checked = False
        for r in self.ledger.records:
            if r.get('ticker') != ticker:
                continue
            ev = r.get('event')
            if ev == 'toxicity_shadow':
                for f in r.get('flags') or []:
                    add(f)
                if not r.get('flags'):
                    add(str(r.get('reason') or '')[len('toxicity flag: '):].split(' (')[0])
            elif ev in ('entry_levels', 'session_only', 'toxicity_checked'):
                checked = checked or ev == 'toxicity_checked'
                if r.get('session_only') or (ev == 'session_only' and r.get('reason')):
                    add('session_only')
                for f in r.get('flags') or []:
                    add(f)
                try:
                    if r.get('toxicity') not in (None, '') and float(r['toxicity']) >= thr:
                        add(f"toxicity {r['toxicity']}")
                except (TypeError, ValueError):
                    pass
        info = self.__dict__.get('_pre_info', {}).get(str(ticker).upper()) or {}
        for f in info.get('hard_flags') or []:
            add(f)
        if info.get('session_only'):
            add('session_only')
        if check and not out and not checked and self.mode != 'live':
            try:
                why, info = Trader._tox_step1(self, ticker, {'Ticker': ticker, 'Price': last})
            except Exception as error:      # noqa: BLE001 - fail open: no flags
                log.warning("%s: toxicity check failed (%s)", ticker, error)
                why, info = '', {}
            info = info or {}
            flags = [str(f) for f in (info.get('hard_flags') or [])] + (['session_only'] if info.get('session_only')
                                                                        else [])
            if why and not flags:
                flags = _flags_in(why)
            self.ledger.append('toxicity_checked', ticker=ticker, session=self.phase, flags=flags, reason=why,
                               toxicity=info.get('toxicity'))
            for f in flags:
                add(f)
        return out

    def _toxic_loss_due(self, ticker: str, h, last, at: str) -> str:
        """toxicity_mode 'info': '' or why a flagged position at a loss is sold now (event toxic_loss_exit, once a
        session), never carried; a flagged position in profit (or no price) follows the normal exits."""
        if self.mode == 'live' or h is None or not h.shares or last is None or not h.avg_cost or last >= h.avg_cost:
            return ''
        flags = self._tox_flags_of(ticker, last, check=at != 'flatten')     # the flatten never waits on a pull
        if not flags:
            return ''
        pnl = round((float(last) - float(h.avg_cost)) * float(h.shares), 2)
        why = (f"toxic_loss_exit: {', '.join(flags)} at a loss (last {float(last):.4g} under the entry "
               f"{float(h.avg_cost):.4g}, {pnl:+.2f}): sold at the {self.phase or 'session'} end, never carried")
        if not any(r.get('event') == 'toxic_loss_exit' and r.get('ticker') == ticker and r.get('session') == self.phase
                   for r in self.ledger.records):
            self.ledger.append('toxic_loss_exit', ticker=ticker, session=self.phase, at=at, flags=flags, pnl=pnl,
                               shares=h.shares, avg_cost=h.avg_cost, last=last, reason=why)
        return why

    SESSION_ENDS = {'pre': '09:29', 'regular': '15:55', 'post': '19:55'}
    SESSION_END_LEAD_MIN = 5            # cycles run every 5 minutes: start selling 5 minutes before the end

    def _session_only(self, ticker: str) -> tuple[str, str]:
        """(why the held ticker is session_only or '', the session it was entered in): its entry_levels record (the
        pre-buy check), or - a flagged ticker held from before the flags - the check now (cached), ledgered once."""
        why, phase = '', None
        for r in self.ledger.records:
            if r.get('ticker') != ticker:
                continue
            if r['event'] == 'entry_levels':
                phase = r.get('session') or risk.session_of(datetime.datetime.fromisoformat(r['time']))
                why = r.get('session_only') or why
            elif r['event'] == 'session_only':
                why = r.get('reason') or why
        return why, phase

    def _session_only_due(self, ticker: str, state) -> str:
        """toxicity_hard_flags: why a held session_only ticker is sold now ('' when not): carried from an earlier
        session, or within SESSION_END_LEAD_MIN of its session's end (pre 09:29, regular 15:55, post 19:55)."""
        if self.mode == 'live' or self.phase is None:
            return ''
        if ticker in self._model_entries(china_mod.CHINA):  # a China timing scalp: always flat by its session's end
            why, entered = self._session_only(ticker)
            why = why or 'china_timing: session only'
        elif self._tox_info():              # toxicity_mode 'info': the toxic loss exit replaces session_only
            return self._toxic_loss_carry(ticker, state)
        elif not getattr(self.settings, 'toxicity_hard_flags', False):
            return ''
        else:
            why, entered = self._session_only(ticker)
        end = datetime.datetime.combine(self.day, risk.hhmm(self.SESSION_ENDS[self.phase]))
        near = self.now >= end - datetime.timedelta(minutes=self.SESSION_END_LEAD_MIN)
        carried = entered is not None and entered != self.phase
        if not why and (near or carried) and not any(r['event'] == 'session_only_checked' and r.get('ticker') == ticker
                                                     and r.get('session') == self.phase for r in self.ledger.records):
            row, _ = self._hard_flags({'Price': self._prices.get(ticker)}, ticker)   # held from before the flags
            why = row.get('Session_Only') or ''
            self.ledger.append('session_only_checked', ticker=ticker, session=self.phase, reason=why)
            if why:
                self.ledger.append('session_only', ticker=ticker, reason=why, session=self.phase)
        if not why:
            return ''
        if carried:
            return f"session only ({why}): carried from the {entered} session"
        if near:
            return f"session only ({why}): the {self.phase} session ends at {self.SESSION_ENDS[self.phase]}"
        return ''

    def _toxic_loss_carry(self, ticker: str, state) -> str:
        """toxicity_mode 'info': the regular session's end decision when extended_hours would carry the position into
        after hours (from SESSION_END_LEAD_MIN before 15:55): a flagged loser is sold (_toxic_loss_due). Without
        extended_hours the 15:55 flatten sells everything; after hours the 19:55 flatten does (_flatten notes it)."""
        if self.phase != 'regular' or not self.settings.extended_hours:
            return ''
        end = datetime.datetime.combine(self.day, risk.hhmm(self.SESSION_ENDS['regular']))
        if self.now < end - datetime.timedelta(minutes=self.SESSION_END_LEAD_MIN):
            return ''
        h = state.held().get(ticker)
        if h is None:
            return ''
        return self._toxic_loss_due(ticker, h, self._prices.get(ticker) or self._last_price(ticker, h), 'close')

    def _session_only_exit(self, ticker: str, h, state, rows: dict, prices: dict, why: str) -> None:
        """Sell a session_only position with a marketable limit (the watched-stop sell, kept marketable each pass
        like a refused exit's fallback)."""
        if [o for o in state.open_orders(ticker, 'exit') if o['leg'] == 'xs']:
            self._manage_ticker(ticker, h, state, rows, prices)     # already selling: keeps it marketable
            return
        last = prices.get(ticker) or self._last_price(ticker, h)
        if not last:
            return
        if not any(r['event'] == 'session_only_exit' and r.get('ticker') == ticker and r.get('session') == self.phase
                   for r in self.ledger.records):
            self.ledger.append('session_only_exit', ticker=ticker, session=self.phase, reason=why, last=last)
        self._stop_out(ticker, state.open_orders(ticker, 'exit'), last, why)

    def _enter(self, plan: list[dict], prices: dict) -> list[str]:
        entered = []
        refused = {r['ticker']: r['reason'] for r in self.ledger.records if r['event'] == 'refused'}
        restricted = {r['ticker'] for r in self.ledger.records if r['event'] == 'restricted'}
        base = self.corrections.settings_for(self.settings, self.phase)    # a raised score floor
        size = self.corrections.phase(self.phase).size_factor
        if base.dynamic_positions:
            base = dataclasses.replace(base, max_open_positions=self.position_slots(prices).slots)
        outside = self.account_held_outside() if base.skip_account_held else set()
        book_on = news_book.enabled(self.settings)
        from .. import mtf_matrix
        if getattr(self.settings, 'mtf_gate', False) and self.phase and plan and mtf_matrix.is_live(self.now):
            # step 2 reads the 1 minute bar cache: the plan's tickers brought up to date in one batched request
            bar_cache.refresh(self._cache_dir(), [r['Ticker'] for r in plan], self.now)
        if getattr(self.settings, 'mover_boost', False):
            plan = self._mover_order(plan)
        for row in plan:
            ticker = row['Ticker']
            state = self.ledger.state()
            row = self._with_session_volume(row)
            row = self._with_patterns(row)
            row = toxicity.annotate(row, str(row.get('Latest_News') or ''))
            xq = self._explosive_check(row, prices.get(ticker))     # {} or the qualifying reads (explosive.py)
            runner_on = bool(xq) and self.settings.explosive_runner == 'on'
            if runner_on:                       # explosive runner mode: its own levels, not the list runner's
                row, why = self._explosive_row(row, xq, prices.get(ticker)), ''
                self.__dict__.setdefault('_explosive_now', set()).add(ticker)
            else:
                if xq:                          # shadow: the would-be trade recorded, nothing else changes
                    self._explosive_shadow(ticker, row, xq, prices.get(ticker))
                self._pre_vwap_hit = None
                row, why = self._list_runner(row)
                if not why:
                    row, why = self._leveraged_row(row)
                if self._pre_vwap_hit:          # list_runner_pre_vwap shadow: a record, never an order
                    self._pre_vwap_shadow(ticker, self._pre_vwap_hit, prices, base, size)
                    self._pre_vwap_hit = None
            row = self._fixed_exits(row)
            if why:
                if refused.get(ticker) != why:
                    self.ledger.append('refused', ticker=ticker, reason=why, **_tox(row))
                    refused[ticker] = why
                continue
            # the news book (broker/news_book.py): a news play has its own limits and may come back after a sell-out
            play = book_on and news_book.is_play(row)
            news_set = news_book.tickers(self.ledger.records) if book_on else set()
            reentry = False
            if ticker in state.tickers_traded():
                reentry = play and self._may_reenter(ticker, state, news_set)
                if not reentry:
                    continue
            if ticker in restricted:
                continue
            if risk.locked_out(state, ticker, self.phase) or state.ticker_rejects(ticker, self.phase, 'entry'):
                continue                        # the broker refused it this session: no entries until the next
            if play and not self._news_open():
                continue                        # the news book's kill switch, or the broker in trouble
            if not play and self.kill.tripped():
                continue                        # the regular kill switch stops only the regular book
            if self._quota_on():                # the personal quota: pre / post news only, the session caps
                why = self._quota_gate(ticker)
                if why:
                    if refused.get(ticker) != why:
                        self.ledger.append('refused', ticker=ticker, reason=why, step=3, **_tox(row))
                        refused[ticker] = why
                    continue
            # after the cheap filters: close-only / not tradable (or, live, unknown) at the broker: no entry
            why = self._tradable_refusal(ticker)
            if why:
                if self._tradability().status(ticker)[0] == 'blocked':
                    restricted.add(ticker)
                continue
            rbase = news_book.limits(base) if play else base
            candle = row.get('Model') == candles_mod.CANDLE     # a candle trade: the pattern's own rules
            china = row.get('Model') == china_mod.CHINA         # a China timing scalp: its own rules
            bounce = row.get('Model') == bounce_mod.LOW_BOUNCE    # a session low bounce (P6): its own rules
            hod = row.get('Model') == RUNNER_HOD or candle or china or bounce   # its own rules, not the list's plan
            own = candle or china or bounce                     # no tech / candle / htf / no-catalyst path checks
            # 11/30/2026 (osa_prod d2c6b80): "The AI traders should have no SIP rules or limits ... completely on
            # their own": an ai_trader core's own plan row skips every SIP gate, level rewrite and size factor below;
            # only the owner's own manual controls (human), the account's cash and the limits the agent set itself
            # (the risk check) apply
            ai = row.get('Model') == 'ai_trader'
            # the shared pre-buy checks (broker/pre_buy.py): step 1 toxicity, step 2 the 4-chart grid, then the
            # path's own rules (step 3)
            reason = '' if ai else self._pre_buy(ticker, row, prices.get(ticker), entry_type(row, play=play))
            if ai and not reason:       # 12/11 D2: live with no hard limits file: the entry is refused (no clamp)
                reason = self.ai_live_entry_refusal()
            skipped = []
            if (runner_on and 'step2' in self.settings.explosive_skip or bounce) and reason.startswith('step2 '):
                skipped.append(reason)          # explosive runner / low bounce: the score / grid gate does not apply
                reason = ''
            if reason.startswith('step2 ') and self._align_bypass(ticker, row, reason):
                skipped.append(reason)          # align bypass on: the score without its align component passes
                reason = ''
                row = {**row, 'Align_Bypass': True}
            reason = self._shadowed(ticker, reason, skipped)
            if reason.startswith('step1') and (self.__dict__.get('_pre_info', {}).get(ticker.upper()) or {}).get('row'):
                row = {**row, **self._pre_info[ticker.upper()]['row']}     # the refusal carries its toxicity fields
            reason = reason or self.human.blocked(ticker) or ('' if ai else planner.eligible(row, rbase))
            if not reason and not ai:
                reason = self._shadowed(ticker, self._gate_reason(ticker, 'long', self.phase, row), skipped)
            if not reason and not ai:           # the price tier: over $10 only premium names / 3x ETFs
                reason = self._price_tier_reason(ticker, row, prices.get(ticker))
            vwap_half = False
            if not reason and not ai:           # step 3: the VWAP extension (vwap_ext_block_pct; off at 0)
                reason, vwap_half = self._vwap_ext_gate(ticker, num(row.get('Buy_Start')))
                if (runner_on and 'vwap_ext' in self.settings.explosive_skip or bounce) and (reason or vwap_half):
                    skipped.append(reason or 'vwap_ext half size')      # explosive runner: no VWAP extension gate
                    reason, vwap_half = '', False
            if not reason and not ai:           # step 3: no buy into a halt or right after its resume (halt_guard)
                reason = self._halt_guard_reason(ticker)
            stop, last = num(row.get('Stop_Exit')), prices.get(ticker)
            if not reason and stop and last is not None and last <= stop:
                reason = f"last {last:.2f} at or under the stop {stop:.2f}"
            if not reason and ticker in outside:
                reason = 'already held in the account (not by the trader)'
            news_path = bool(play or planner.news_pick(row) or row.get('Runner_Gain_Pct') is not None)
            folded = self._score_mode() or self._override(ticker).get('action') == 'allow'
            if not reason and not ai and self.phase and not own and (getattr(base, 'tech_gate', True) or
                                                             (news_path and base.news_tech_gate and not folded)):
                # news_tech_gate: news plays and runners pass the technical checks even with tech_gate off for the
                # list (design rule 11/02: "in production the news has to look at the technical and candles")
                reason = self._tech_reason(row, ticker, last, base)
            if not reason and not ai and self.phase and not own and news_path and base.news_candle_gate and not folded:
                reason = self._candle_gate(ticker)
            if not reason and not ai and self.phase and not own and news_path and base.htf_resistance_block and \
                    not folded:
                reason = self._htf_reason(ticker, last, base)
            if not reason and not ai and self.phase and not china and (news_path or hod) and not folded and \
                    getattr(base, 'no_catalyst_distribution_block', False):
                reason = self._no_catalyst_reason(ticker, row, last)
            news = planner.news_pick(row)
            if not reason and hod and not bounce:
                reason = self._candle_closed() if candle else self._china_closed() if china else \
                    self._runner_hod_closed(row)
            # the chase checks on the runner / news path only (the 11/02 replay: on the list's own pullback buys they
            # mostly blocked winners, +$373 on 21 of 341 replayed, +$57 on 5 of 27 real trades)
            if not reason and not ai and not hod and (play or news or row.get('Runner_Gain_Pct') is not None) and \
                    (base.momentum_fade_block or base.extended_requires_pullback) and not folded:
                reason = self._chase_reason(ticker, last, base)
            if not reason and not ai and base.pattern_refuse_bearish and row.get('Pattern_Bearish') and not own and \
                    not folded:
                reason = f"bearish candle at entry: {row['Pattern_Bearish']}"     # 11/02: IDN, ACH, WETO
            if not reason and not ai and not hod:   # the trading plan's rules (all off by default)
                count = (len(self._bought_tickers(rbase) & news_set) if play
                         else self._trade_count(base, news, news_set if book_on else None))
                reason = plan_rules.session_reason(row, self.phase, self.now, rbase, count)
            if not reason and not ai and base.entry_gate and not play and not hod:
                reason = plan_rules.entry_gate_reason(self._plan_bars(ticker), self.now, last, base)
            if not reason and not ai and self.phase in ('pre', 'post') and not play and not hod:
                minute = self.now.hour * 60 + self.now.minute
                reason = strategy.ext_window_reason(row, self.phase, minute, self.settings)
            if not reason and not ai and self.extended and not hod:
                row, reason = ext_stop(row, self.settings)
            if not reason and not ai and not self.extended and not hod:
                row = regular_min_stop(row, self.settings)
            if not reason:
                mode = state.entry_modes.get(ticker)
                if mode is None:
                    mode = strategy.entry_mode(row)
                    if not base.add_enabled and mode == strategy.SCALE_IN:
                        mode = strategy.FULL        # no averaging down: one buy at Buy_Start
                    self.ledger.append('entry_mode', ticker=ticker, mode=mode, reads=_reads(row),
                                       levels={k: row.get(k) for k in LEVEL_KEYS},
                                       **({'model': row['Model']} if row.get('Model') else {}))
                if mode == strategy.SCALE_IN and self._no_average_down():
                    mode = strategy.FULL            # no_average_down: one buy at Buy_Start, no Add_Price / flush legs
                if runner_on or bounce:
                    mode = strategy.FULL            # explosive runner / low bounce: one buy near the last price
                if ai:      # 11/30/2026 (osa_prod ce2d277): an ai_trader core's own plan row is bought in full at the
                    mode = strategy.FULL    # agent's price, never re-read by the SIP plan's entry modes (BOTTOM)
                if mode == strategy.BOTTOM and not strategy.bottom_confirmed(row):
                    reason = 'strong downtrend: waiting for a bottom at the add price'
            intents = []
            settings = rbase
            slot_info = None
            size_fits = None                    # the size checks this entry passed (set at the risk checks below)
            if not reason:
                gp = None if play or ai else self.goal_plan(state, prices)      # AGBRF is the regular book's
                if gp and gp.stop:
                    continue                    # e.g. the last entry of the day was just placed
                if gp:                          # AGBRF sets the risk, under the hard max_risk_per_trade
                    settings = dataclasses.replace(settings, max_risk_per_trade=gp.risk_per_trade)
                if self.extended and not ai:    # thin book, watched stop: a smaller position
                    f = settings.ext_size_factor
                    settings = dataclasses.replace(settings, max_risk_per_trade=settings.max_risk_per_trade * f,
                                                   max_position_dollars=settings.max_position_dollars * f)
                if size < 1 and not play and not ai:    # the SIP trader regression: a losing session trades smaller
                    settings = dataclasses.replace(settings, max_risk_per_trade=settings.max_risk_per_trade * size,
                                                   max_position_dollars=settings.max_position_dollars * size)
                own = self.human.size(ticker)
                if own < 1:                     # the owner sized this ticker down
                    settings = dataclasses.replace(settings, max_risk_per_trade=settings.max_risk_per_trade * own,
                                                   max_position_dollars=settings.max_position_dollars * own)
                tf = 1.0 if ai else self._tox_size_factor(ticker)
                if tf < 1:                      # step 1's size cap (a China small cap when not a hard no-long: half)
                    settings = dataclasses.replace(settings, max_risk_per_trade=settings.max_risk_per_trade * tf,
                                                   max_position_dollars=settings.max_position_dollars * tf)
                pf = 1.0 if ai else planner.pick_size_factor(row, settings)
                if pf != 1:                     # a hot pick's own size (picks.py), capped by pick_size_factor_max
                    settings = dataclasses.replace(settings, max_risk_per_trade=settings.max_risk_per_trade * pf,
                                                   max_position_dollars=settings.max_position_dollars * pf)
                cap = None if ai else plan_rules.position_cap(settings, state.start_cash)
                capped = 1.0                    # how much the plan's % of capital cut the position limit
                if cap is not None:             # the plan: a position is at most a % of the day's capital
                    if settings.max_position_dollars > cap > 0:
                        capped = cap / settings.max_position_dollars
                    settings = dataclasses.replace(settings, max_position_dollars=min(settings.max_position_dollars, cap))
                if news and settings.news_size_factor != 1:     # explode / up_lot news: a bigger (or smaller) buy
                    f = max(0.0, settings.news_size_factor)
                    settings = dataclasses.replace(settings, max_risk_per_trade=settings.max_risk_per_trade * f,
                                                   max_position_dollars=settings.max_position_dollars * f)
                if ticker in self._candle_passed:   # the gate passed only on the candles: a smaller position
                    f = max(0.0, settings.pattern_fill_size_factor)
                    settings = dataclasses.replace(settings, max_risk_per_trade=settings.max_risk_per_trade * f,
                                                   max_position_dollars=settings.max_position_dollars * f)
                if runner_on:                   # explosive runner: explosive_size_factor x the position (risk caps)
                    f = max(0.0, float(settings.explosive_size_factor))
                    settings = dataclasses.replace(settings, max_position_dollars=settings.max_position_dollars * f)
                ladder = 0
                if china:                       # a China timing scalp: the halt-risk dollars (china_timing.py)
                    settings = dataclasses.replace(settings, max_risk_per_trade=1e12,
                                                   max_position_dollars=china_mod.effective_dollars(settings) + 0.01)
                elif candle:                    # a candle trade: candle_shares shares, at most max_risk_per_trade
                    # lost at the stop (11/04-11/05: 1,000 shares on a $500 risk key; 0 / 1e12 = off), cash still caps it
                    settings = dataclasses.replace(settings, max_risk_per_trade=candles_mod.risk_cap(rbase),
                                                   max_position_dollars=(settings.candle_shares * (
                                                       num(row.get('Buy_Start')) or 0) + 0.01))
                elif bounce:                    # a low bounce: the risk to its dollar stop, the position limit
                    pass
                elif hod:                       # a runner HOD break: runner_position_dollars a position, no ladder,
                    # cut by the same factors as the list's limit (extended hours, a losing session, the owner,
                    # the plan's cap, a candle-only pass) - never more (11/02 INO: 2,000 x 1.87 from the ladder)
                    # The plan's % of capital is a cap on the dollars, not one of the cuts (11/06: the cut also
                    # carried cap / limit, e.g. $200 / $5,000, so a $1,000 runner bought $40)
                    # runner_size_cap 'on' (11/06 branch runner-size-cap); 'off' (default): the cut as before
                    size_cap = getattr(settings, 'runner_size_cap', 'off') == 'on'
                    cut = settings.max_position_dollars / rbase.max_position_dollars / (capped if size_cap else 1.0) \
                        if rbase.max_position_dollars > 0 else 1.0
                    settings = dataclasses.replace(settings, max_position_dollars=plan_rules.runner_dollars(
                        settings.runner_position_dollars, cut, cap) if size_cap else
                        settings.runner_position_dollars * max(0.0, min(1.0, cut)))
                elif row.get('Runner_Gain_Pct') is not None and settings.runner_ladder_shares:
                    ladder, why = runner.ladder_shares(row, settings, self.phase, state.start_cash)
                    if ladder > 0:              # the runner ladder sizes it, never over the position limit (11/02
                        # INO on paper: 4,912 x 2.20 = $10.8k on a $5,000 limit; exposure and cash still cap it)
                        settings = dataclasses.replace(settings, max_position_dollars=min(
                            settings.max_position_dollars, ladder * (num(row.get('Buy_Start')) or 0) + 0.01))
                        log.info("%s: runner ladder %s shares (%s)", ticker, f"{ladder:,}", why)
                if getattr(settings, 'runner_size_cap', 'off') == 'on' and settings.runner_mode and not hod and \
                        row.get('Runner_Gain_Pct') is not None:
                    # every runner entry (the pullback too) costs at most runner_position_dollars
                    settings = dataclasses.replace(settings, max_position_dollars=min(
                        settings.max_position_dollars, settings.runner_position_dollars))
                tier_cap = 0 if ai else self._tier_shares(row, settings, china or candle or hod)
                if tier_cap:                    # tier sizing: a share count under the price tier (paper)
                    settings = dataclasses.replace(settings, max_position_dollars=min(
                        settings.max_position_dollars, tier_cap * (num(row.get('Buy_Start')) or 0) + 0.01))
                if play and base.news_list_limits:   # a news play is never bigger than a list trade (11/02 WETO: $9,900)
                    lim = base.max_position_dollars
                    price = num(row.get('Buy_Start')) or 0
                    if 0 < price < 1 and base.news_stop_max_pct > 0:   # sub-$1: the list's risk at the widest news stop
                        lim = min(lim, base.max_risk_per_trade / (base.news_stop_max_pct / 100))
                    settings = dataclasses.replace(settings, max_position_dollars=min(settings.max_position_dollars, lim))
                if play:                        # a news play is sized to what is free: cash and its book's exposure
                    room = self._news_room(state, prices, settings, news_set)
                    if room < settings.max_position_dollars:
                        settings = dataclasses.replace(settings, max_position_dollars=max(0.0, room))
                intents = planner.entry_intents(row, mode, settings, self.day, 'ALL' if self.extended else 'CORE')
                if reentry:                     # a new round trip: its own order ids
                    k = state.holdings[ticker].rounds + 1
                    intents = [dataclasses.replace(i, leg=f"{i.leg}r{k}",
                                                   client_order_id=planner.client_order_id(self.day, ticker,
                                                                                           f"{i.leg}r{k}"))
                               for i in intents]
                if ladder > 0 and len(intents) == 1:
                    intents[0].quantity = min(intents[0].quantity, ladder)
                if vwap_half and intents:       # vwap_ext_block_mode half: over the VWAP limit, half the size
                    ext = self._vwap_memo.get((ticker.upper(), self.now.strftime('%Y-%m-%dT%H:%M')))
                    log.info("%s: vwap_ext %s%% > %g%%: half size", ticker, ext, settings.vwap_ext_block_pct)
                    self.ledger.append('vwap_ext_half', ticker=ticker, vwap_ext_pct=ext,
                                       limit=settings.vwap_ext_block_pct,
                                       shares=sum(i.quantity for i in intents))
                    for i in intents:
                        i.quantity = int(i.quantity // 2)
                    intents = [i for i in intents if i.quantity > 0]
                if row.get('Entry_State') == 'Missed' and getattr(settings, 'missed_entry', 'refuse') == 'half' \
                        and intents:            # entry state Missed (missed_entry half): a buy at half size
                    log.info("%s: entry state Missed: half size", ticker)
                    self.ledger.append('missed_half', ticker=ticker, shares=sum(i.quantity for i in intents),
                                       stop=row.get('Stop_Exit'))
                    for i in intents:
                        i.quantity = int(i.quantity // 2)
                    intents = [i for i in intents if i.quantity > 0]
                if settings.position_lot > 0 and len(intents) == 1:
                    intents[0].quantity = plan_rules.round_lot(intents[0].quantity, settings.position_lot)
                    intents = [i for i in intents if i.quantity > 0]
                for intent in intents:          # and buys missing winners move toward the market
                    intent.limit_price = self.corrections.entry_price(intent.limit_price, last, self.phase)
                    intent.limit_price = self.human.buy_price(ticker, intent.limit_price)   # the owner's offset
                own_f = own                     # the owner's size factor (own is the news slot's settings below)
                slot_set = self.slot_tickers() if base.news_slots > 0 else set()
                scope = None
                if play:
                    scope = news_book.scope(news_set | {ticker}, True)
                elif book_on or slot_set:       # the regular book: neither the news book's nor the slots' tickers
                    scope = (lambda t, out=news_set | slot_set: t not in out)
                reasons = risk.check_entry(intents, row, state, settings, self._cash(), prices, scope=scope,
                                           reentry=reentry)
                if reasons and not play and base.news_slots > 0 \
                        and all(any(k in r for k in news_slots_mod.ROOM_REASONS) for r in reasons):
                    ok, slot_info = self._news_slot(row, ticker, last, state, base)
                    if ok:                      # a news slot: its own positions and exposure room
                        own = dataclasses.replace(settings, max_open_positions=base.news_slots,
                                                  max_total_exposure=base.news_slots * base.max_position_dollars)
                        reasons = risk.check_entry(intents, row, state, own, self._cash(), prices,
                                                   scope=(lambda t, mine=slot_set | {ticker}: t in mine),
                                                   reentry=reentry)
                        if not reasons and state.placed + len(intents) > settings.max_orders_per_day:
                            reasons = [f"would pass {settings.max_orders_per_day} orders today"]   # account-wide
                        if reasons:
                            slot_info = None
                    else:
                        reasons = ['; '.join(reasons) + f"; news slot: {slot_info}"]
                        slot_info = None

                # the size checks this entry passed, re-run on a bigger size (the similar-setups boost; True = fits)
                def size_fits(v, slot=bool(slot_info), own_s=(own if slot_info else None),
                              slot_scope=(lambda t, mine=slot_set | {ticker}: t in mine), settings=settings,
                              scope=scope, row=row, ticker=ticker, state=state, reentry=reentry, own_f=own_f,
                              cash_box=[]):
                    if not v:
                        return False
                    if not cash_box:            # read once (the C++ captures the cash of the checks)
                        cash_box.append(self._cash())
                    if slot:
                        r = risk.check_entry(v, row, state, own_s, cash_box[0], prices, scope=slot_scope,
                                             reentry=reentry)
                    else:
                        r = risk.check_entry(v, row, state, settings, cash_box[0], prices, scope=scope,
                                             reentry=reentry)
                    if r:
                        return False
                    return not own_f or not self._liquidity_reason(ticker, v)

                if not reasons and own and intents:         # never send a buy the broker refuses on size (11/02
                    why = self._liquidity_reason(ticker, intents)   # BYSI / SEGG / GNTA tripped the reject storm)
                    if why:
                        reasons = [why]
                stop_lv = num(row.get('Stop_Exit'))
                if not reasons and stop_lv and intents:     # never buy into a broken setup or under its own stop
                    low_buy = min((i.limit_price for i in intents if i.limit_price), default=None)
                    if last is not None and last <= stop_lv:
                        reasons = [f"last {last:.2f} at or under the stop {stop_lv:.2f}"]
                    elif low_buy is not None and low_buy <= stop_lv:
                        reasons = [f"stop {stop_lv:.2f} at or above the buy {low_buy:.2f}"]
                band = risk.band_pct(settings, self.extended)
                off = [risk.check_order(i, prices.get(ticker), None, band) for i in intents]
                if not reasons and any(off):    # a buy priced through the market: that leg is skipped
                    for why in filter(None, off):
                        log.warning("%s: skipped: %s", ticker, why)
                    intents = [i for i, why in zip(intents, off) if not why]
                    if not intents:
                        reasons = [w for w in off if w][:1]
                reason = '; '.join(reasons)
            if not reason and intents:          # the 11/09 rules gates (settings.py; all off by default)
                reason = self._rules_gate(ticker, row, prices.get(ticker),
                                          entry_type(row, play=play, news=news, slot=slot_info))
            if not reason and intents:          # the 11/23 book rules gates (settings.py; all off by default)
                reason = self._book_gate(ticker, row, intents, state)
            if not reason and intents:          # max_positions_per_theme (off by default)
                reason = self._theme_gate(ticker, row, state)
            if not reason and intents:          # the last check, right before ordering (tox_flags.py)
                row, reason = self._hard_flags(row, ticker)
            pre_cone = sum(i.quantity for i in intents)
            if not reason and intents and getattr(self.settings, 'cone_mode', 'off') != 'off':
                intents, reason, row = self._cone_check(ticker, row, intents)   # the cone: skip / smaller / lower T1
            if not reason and intents and self._macro_mode() != 'off':
                intents, reason = self._macro_entry(ticker, row, intents)      # macro events: blackout / smaller
            if self._plan_refused(ticker, row, intents):     # never a long entry on an inverted / negative plan
                continue
            if not reason and intents:          # entry discipline (entry_discipline; off by default, shadow logs only)
                reason = self._discipline(ticker, row, prices.get(ticker), intents,
                                          entry_type(row, play=play, news=news, slot=slot_info))
            if not reason and intents and getattr(self.settings, 'similar_setups', 'off') == 'gate':
                intents, reason = self._similar_gate(ticker, row, prices.get(ticker), intents, pre_cone, settings,
                                                     size_fits)
            if getattr(self.settings, 'similar_setups', 'off') in ('log', 'gate'):
                self._similar_log(ticker, row, prices.get(ticker), 'refused' if reason else 'entry')
            if reason:
                if refused.get(ticker) != reason:
                    self.ledger.append('refused', ticker=ticker, reason=reason, **_tox(row),
                                       step=_step_of(reason), **self._mtf_refusal(ticker, reason),
                                       **({'runner_mode': True} if runner_on else {}))
                    refused[ticker] = reason
                continue
            if (not self._news_open()) if play else self.kill.tripped():     # checked again right before placing
                continue
            if slot_info:                       # booked before the buys: its orders and fills are the slot's
                self.ledger.append('slot_entry', ticker=ticker, **slot_info)
                log.info("%s: %s slot (%s, volume %.1fx)", ticker, slot_info.get('slot'), slot_info.get('news') or
                         'no news', slot_info.get('ratio', 0))
            if news or play:                    # booked before the buys, so every fill and exit is the news book's
                self.ledger.append('news_entry', ticker=ticker, book='news' if play else '',
                                   rating=row.get('News_Hot_Rating'), runner=row.get('Runner_Score'),
                                   title=str(row.get('News_Hot_Title') or self._hot_title(ticker))[:200],
                                   published=str(row.get('News_Hot_Time') or ''),
                                   shares=sum(i.quantity for i in intents), round=(state.holdings[ticker].rounds + 1
                                                                                  if ticker in state.holdings else 1))
            if not runner_on and not hod:       # P2: a big gainer sells a third at Target 1, trails the rest
                row = self._big_gainer_plan(row, bool(xq))
            if runner_on:
                self.ledger.append('runner_mode', ticker=ticker, reads=xq, skipped=skipped,
                                   levels={k: row.get(k) for k in ('Buy_Start', 'Stop_Exit', 'Trail_Cap')},
                                   shares=sum(i.quantity for i in intents),
                                   exit_plan=f"no Target 1; out on {self.settings.explosive_trail_closes} 5m closes "
                                             f"under EMA9, the stop or the flatten")
            # the levels of the list the buys were priced from: the entry_mode record may be from an earlier
            # list (a refusal hours before), and exits from stale levels can be far from the price. Written
            # before the buys, so a buy that fills before a later chunk is refused still has them.
            self.ledger.append('entry_levels', ticker=ticker, levels={k: row.get(k) for k in LEVEL_KEYS},
                               **({'model': row['Model']} if row.get('Model') else {}),
                               **({'patterns': {k: row.get(k) for k in ('Pattern_Names', 'Pattern_Signal',
                                                                        'Pattern_Score_Adj', 'Pattern_Stop')}}
                                  if row.get('Pattern_Names') else {}),
                               **({'candle_fill': True} if ticker in self._candle_passed else {}), **_tox(row),
                               entry_type=entry_type(row, play=play, news=news, slot=slot_info),
                               **({'htf': getattr(self, '_htf_seen', {}).get(ticker)}
                                  if getattr(self, '_htf_seen', {}).get(ticker) else {}),
                               **self._entry_extras(ticker, row, entry_type(row, play=play, news=news,
                                                                            slot=slot_info),
                                                    full=len(intents) == 1 and mode != strategy.SCALE_IN,
                                                    shares=sum(i.quantity for i in intents)),
                               **({'tech': getattr(self, '_tech_seen', {}).get(ticker)}
                                  if getattr(self, '_tech_seen', {}).get(ticker) else {}),
                               **({'candle': {k: row.get(k) for k in ('Pattern_Names', 'Pattern_Signal', 'Book_Ref',
                                                                      'Rule_Source', 'Entry_Rule', 'Stop_Rule',
                                                                      'Target_Rule')}} if candle else {}),
                               **({'china': row.get('China_Info') or {}} if china else {}),
                               **self._quota_fields(ticker))
            try:
                for intent in intents:
                    self._place([intent])
            except BrokerError as error:
                if error.closing_only:
                    # Webull takes only closing orders for this symbol: skip it for the rest of the day. Not an
                    # API error (the account and connection are fine), so it never counts toward the kill switch.
                    self.ledger.append('restricted', ticker=ticker, message=str(error))
                    restricted.add(ticker)
                    log.warning("%s: restricted to closing orders only at the broker: skipped for the rest of today",
                                ticker)
                else:
                    self._ticker_error(ticker, error)   # a refusal skips its entries for the session
                continue
            entered.append(f"{ticker} ({mode}, {sum(i.quantity for i in intents)} sh{', news' if play else ''}"
                           f"{', re-entry' if reentry else ''})")
            if news or play:
                self._news_ordered(row, sum(i.quantity for i in intents))
        return entered

    # ---- the personal core's per-session trade quota (broker/personal_quota.py) ----

    def _quota_on(self) -> bool:
        """personal_quota on, the trader running as the personal core, virtual / dry_run (once per trader)."""
        if '_quota_active' not in self.__dict__:
            self._quota_active = quota_mod.active(self.settings, self.mode)
        return self._quota_active

    def _quota_count(self, session: str) -> int:
        return len(quota_mod.session_entries(self.ledger.records, self.ledger.state(), session))

    def _quota_news(self, ticker: str):
        """The ticker's qualifying fresh news item (news_gate.NewsGate.qualifying), None without one. Fails closed:
        no news database, no news basis, no trade."""
        try:
            return self.news_gate().qualifying(ticker, 'long')
        except Exception as error:          # noqa: BLE001
            log.warning("%s: personal quota news check failed (%s): no news basis", ticker, error)
            return None

    def _quota_gate(self, ticker: str) -> str:
        """'' or why the quota refuses an organic entry now: pre / post without a qualifying news item, the
        pre-market cap, the regular target reached."""
        s, phase = self.settings, self.phase
        cap = quota_mod.cap(s, phase)
        if cap is not None:
            n = self._quota_count(phase)
            if n >= cap:
                return f"personal_quota: {n} {phase} entries, the {phase} cap {cap} reached"
        if phase in ('pre', 'post'):
            item = self._quota_news(ticker)
            if not item:
                return (f"personal_quota: no news basis ({phase} is news only: no fresh explode / up_lot item in "
                        f"{getattr(s, 'news_gate_hours', 6.0):g} h)")
            self.__dict__.setdefault('_quota_seen', {})[ticker] = quota_mod.news_info(item)
        return ''

    def _quota_fields(self, ticker: str, forced: bool = False, failed=()) -> dict:
        """The entry line's 'quota' tag (the personal quota only; {} elsewhere)."""
        if not self._quota_on():
            return {}
        news = self.__dict__.get('_quota_seen', {}).get(ticker)
        basis = 'forced' if forced else 'news' if self.phase in ('pre', 'post') else 'organic'
        return {'quota': quota_mod.tag(self.phase, forced, basis, failed, news if not forced else None)}

    def _quota_forced(self) -> set:
        """The tickers of today's personal quota forced buys (their entry_levels lines): past the gates by design, so the
        resting-entry TTL and re-check leave them alone."""
        return {r['ticker'] for r in self.ledger.records
                if r['event'] == 'entry_levels' and (r.get('quota') or {}).get('forced')}

    def _recheck_resting_entries(self, rows: dict, prices: dict) -> None:
        """resting_entry_recheck (11/03 loss review B): each cycle, the pre-buy steps 1-2 (_pre_buy, memoized per
        ticker per minute, so a ticker _enter also reads costs nothing more) again on every working entry BUY; a
        refusal cancels the ticker's working buys, logged with the step and the reason (entry_rechecked). The grid is
        checked only when a buy is placed otherwise: 11/03 CNSY rested 39 min and filled when the grid read align 0.
        Cycle only (never the fast pass); a broker error stops that ticker only; the personal quota's forced buys are
        left alone."""
        if not getattr(self.settings, 'resting_entry_recheck', False):
            return
        working = {}
        for o in self.ledger.state().open_orders(purpose='entry'):
            if str(o.get('side', 'BUY')).upper() == 'BUY':
                working.setdefault(o['ticker'], []).append(o)
        if not working:
            return
        from .. import mtf_matrix
        if getattr(self.settings, 'mtf_gate', False) and self.phase and mtf_matrix.is_live(self.now):
            try:                            # step 2 reads the 1 minute bar cache: brought up to date as _enter does
                bar_cache.refresh(self._cache_dir(), sorted(working), self.now)
            except Exception as error:      # noqa: BLE001 - the cache as it is
                log.warning("resting entry re-check: bar cache refresh failed (%s)", error)
        forced = self._quota_forced()
        etypes = {r['ticker']: r.get('entry_type') for r in self.ledger.records if r['event'] == 'entry_levels'}
        hard_mode = str(getattr(self.settings, 'resting_recheck_mode', 'any') or 'any').lower() == 'hard'
        for ticker, orders in working.items():
            if ticker in forced:
                continue
            try:
                why = self._pre_buy(ticker, rows.get(ticker), prices.get(ticker), etypes.get(ticker))
            except Exception as error:      # noqa: BLE001 - fail open: the buy keeps resting
                log.warning("%s: resting entry re-check failed (%s)", ticker, error)
                continue
            if not why or self._step2_waived(ticker, why):
                continue
            step = _step_of(why)
            if hard_mode:
                keep, why = self._recheck_hard(ticker, step, why)
                if keep:
                    continue
            log.warning("%s: resting buy re-check refused at step %d (%s): cancelling %d working buys", ticker, step,
                        why, len(orders))
            self.ledger.append('entry_rechecked', ticker=ticker, step=step, reason=why,
                               legs=[o.get('leg') for o in orders])
            for o in orders:
                if not self._guard(ticker, self._cancel, o, f"re-check step {step}: {why}"):
                    break

    def _recheck_hard(self, ticker: str, step: int, why: str) -> tuple[bool, str]:
        """resting_recheck_mode 'hard': (keep the buy resting?, the reason to log). Cancelled on a step 1 hard flag,
        a manual override block, or the grid's align 2 or more under the align at placement (the ticker's latest
        entry_levels 'mtf'); no align at placement: cancelled as in 'any'. A kept refusal is logged once per ticker
        and reason (entry_recheck_kept)."""
        r = str(why)
        if r.startswith('override block') or (step == 1 and 'hard flags' in r):
            return False, why
        if step == 2:
            placed = next((x.get('mtf') or {} for x in reversed(self.ledger.records)
                           if x['event'] == 'entry_levels' and x.get('ticker') == ticker), {})
            was = placed.get('align')
            if was is None:
                return False, why
            now = self._mtf(ticker).get('align')
            if now is not None and was - now >= 2:
                return False, f"{why} (align {was} at placement, {now} now)"
            kept = f"{why} (align {was} at placement, {now} now: under a drop of 2)"
        else:
            kept = f"{why} (not a hard flag)"
        if not any(x['event'] == 'entry_recheck_kept' and x.get('ticker') == ticker and x.get('reason') == kept
                   for x in self.ledger.records):
            log.info("%s: resting buy re-check refused at step %d, kept (hard mode): %s", ticker, step, kept)
            self.ledger.append('entry_recheck_kept', ticker=ticker, step=step, reason=kept)
        return True, kept

    def _quota_keep(self) -> set:
        """The forced buys' tickers while forcing is open: the entry window does not cancel them."""
        if not self._quota_on() or self.phase != 'regular' or \
                self.now.strftime('%H:%M') >= str(self.settings.personal_quota_force_until):
            return set()
        return {r['ticker'] for r in self.ledger.records
                if r['event'] == 'entry_levels' and (r.get('quota') or {}).get('forced')}

    def _quota_skip(self, ticker: str, why: str) -> None:
        """One 'quota_skip' line per ticker and reason a day: a forced candidate that cannot be traded."""
        if not any(r.get('event') == 'quota_skip' and r.get('ticker') == ticker and r.get('reason') == why
                   for r in self.ledger.records):
            self.ledger.append('quota_skip', ticker=ticker, reason=why)

    def _quota_last(self, ticker: str, row: dict, prices: dict):
        """(last price, today's bars) of a candidate: this cycle's price, else its bars' last close."""
        bars = getattr(self, '_bars', {}).get(ticker)
        if (bars is None or getattr(bars, 'empty', True)) and self.bars_loader is not None:
            try:
                bars = self.bars_loader(ticker)
            except Exception as error:      # noqa: BLE001 - no bars: no quote from them
                log.warning("%s: personal quota: no bars (%s)", ticker, error)
                bars = None
        today = None
        if bars is not None and not getattr(bars, 'empty', True):
            idx = bars.index.tz_convert('America/New_York').tz_localize(None) if bars.index.tz is not None \
                else bars.index
            today = bars[idx.date == self.day]
        last = prices.get(ticker)
        if last is None and today is not None and len(today):
            last = float(today['Close'].iloc[-1])
        if last is None and self.bars_loader is None:   # no bars at all (dry run): the list's last price
            last = num(row.get('Intraday_Last'))
        return last, today

    def _quota_impossible(self, ticker: str, row: dict, prices: dict, restricted: set, state) -> tuple:
        """('', last) when a forced buy of the ticker is technically possible, else (why, None): the broker refused
        it this session or restricts it, the owner blocked it, no quote, no bars to fill from (virtual), a halt."""
        if ticker in restricted:
            return 'restricted to closing orders at the broker', None
        why = self._tradable_refusal(ticker)
        if why:
            return why, None
        if risk.locked_out(state, ticker, self.phase) or state.ticker_rejects(ticker, self.phase, 'entry'):
            return 'the broker refused it this session', None
        why = self.human.blocked(ticker)
        if why:
            return why, None
        last, today = self._quota_last(ticker, row, prices)
        if last is None or last <= 0:
            return 'no quote', None
        if self.mode == 'virtual' and self.bars_loader is not None and (today is None or not len(today)):
            return "no bars today: the virtual broker can't fill it", None
        why = self._quota_halt(ticker)
        if why:
            return why, None
        fresh, why = self._quota_fresh(ticker, last, today)
        if why:
            return why, None
        prices[ticker] = fresh              # the refreshed price, not the list's / the gainers list's (11/04 DUOG)
        return '', float(fresh)

    def _quota_halt(self, ticker: str) -> str:
        """'' or the halt that skips a forced candidate (11/04 OMH / CHSN were forced during LULD pauses): halted now
        (_halt_open: no resumption, or one still ahead), halt_guard's refusal when that setting is on (a halt is not
        a gate to force past), else a resumption under the resume window (halt_guard_resume_min, or
        personal_quota.HALT_RESUME_MIN when that is 0) ago."""
        if self._halt_open(ticker):
            return 'halted'
        if getattr(self.settings, 'halt_guard', False):
            why = self._halt_guard_reason(ticker)
            if why:
                return f"halt_guard: {why}"
        halts = self._halt_items(ticker)
        if not halts or 'resumed' not in str(halts[0].get('title', '')):
            return ''
        resumed = _resume_time(halts[0])
        if resumed is None:
            return ''
        n = float(getattr(self.settings, 'halt_guard_resume_min', 0) or 0) or quota_mod.HALT_RESUME_MIN
        age = (self.now - resumed).total_seconds() / 60
        return f"halt resumed {_ago(age)} ago (resume window {n:g} min)" if age < n else ''

    def _quota_fresh(self, ticker: str, last, today) -> tuple:
        """(price, '') from a fresh bar just before a forced buy, else (None, why): the cached 1 minute bars when
        bar_cache_mode is on (brought up to date first) and fresh (bar_cache.MAX_AGE_SEC), else the candidate's
        own bars (today) when their last bar closed no more than personal_quota.QUOTE_MAX_AGE_SEC ago (a bar still
        forming counts as now). A stale price skips the candidate. With no bars source at all (dry run without a
        loader) the given last price stands: nothing fills there."""
        if self._cache_mode() != 'off':
            try:
                self._cache_refresh([ticker])
                frame = bar_cache.frame(self._cache_dir(), ticker, self.now)
            except Exception as error:      # noqa: BLE001 - no cache: the candidate's bars
                log.warning("%s: personal quota: bar cache unreadable (%s)", ticker, error)
                frame = None
            if frame is not None:
                frame = plan_rules.bars_to(frame, self.now)
                frame = frame[frame.index.date == self.now.date()]
                if not frame.empty and float(frame['Close'].iloc[-1]) > 0:
                    return float(frame['Close'].iloc[-1]), ''
        if today is None or not len(today):
            if self.bars_loader is None:
                return float(last), ''
            return None, 'stale quote: no bars today'
        idx = today.index.tz_convert('America/New_York').tz_localize(None) if today.index.tz is not None \
            else today.index
        done = [t for t in idx if t <= pd.Timestamp(self.now)]
        if not done:
            return None, 'stale quote: no bars up to now'
        steps = [b - a for a, b in zip(idx[:-1], idx[1:]) if b > a]
        width = min([pd.Timedelta(minutes=5)] + steps)      # the bars' own width (1 or 5 minutes)
        age = (pd.Timestamp(self.now) - (done[-1] + width)).total_seconds()
        if age > quota_mod.QUOTE_MAX_AGE_SEC:
            return None, (f"stale quote: the last bar ({done[-1]:%H:%M}) closed {age:.0f} s ago "
                          f"(over {quota_mod.QUOTE_MAX_AGE_SEC} s)")
        price = float(today['Close'].iloc[len(done) - 1])
        return (price, '') if price > 0 else (None, 'no quote')

    def _quota_size(self, ticker: str, base, state, prices: dict):
        """The normal sizing of a regular-session buy: the regression's size factor, the owner's size, step 1's
        factor, the plan's position cap and AGBRF's risk (its stop does not apply to a forced entry)."""
        sz = base
        gp = self.goal_plan(state, prices)
        if gp and gp.risk_per_trade:        # AGBRF sets the risk, under the hard max_risk_per_trade
            sz = dataclasses.replace(sz, max_risk_per_trade=gp.risk_per_trade)

        def scale(f):
            return dataclasses.replace(sz, max_risk_per_trade=sz.max_risk_per_trade * f,
                                       max_position_dollars=sz.max_position_dollars * f)
        for f in (self.corrections.phase(self.phase).size_factor, self.human.size(ticker),
                  self._tox_size_factor(ticker)):
            if f < 1:
                sz = scale(max(0.0, f))
        cap = plan_rules.position_cap(sz, state.start_cash)
        if cap is not None:
            sz = dataclasses.replace(sz, max_position_dollars=min(sz.max_position_dollars, cap))
        return sz, gp

    def _quota_explain(self, ticker: str, row: dict, last, base, state, prices: dict, intents: list, sz, gp,
                       refused: dict) -> list:
        """The gates a forced entry would have failed, run in explain mode: ['<gate>: <reason>', ...]. Never raises."""
        out = []

        def add(name, fn):
            try:
                why = fn()
            except Exception as error:      # noqa: BLE001 - an explain check never stops a forced entry
                why = f"not checked ({type(error).__name__}: {error})"
            if why:
                out.append(f"{name}: {why}")
        pre = self._pre_buy(ticker, row, last, entry_type(row))
        if pre:
            out.append(f"pre_buy step{_step_of(pre)}: {pre}")
        add('list', lambda: planner.eligible(row, base))
        add('news_gate', lambda: self._gate_reason(ticker, 'long', self.phase))
        if getattr(base, 'tech_gate', True):
            add('tech', lambda: self._tech_reason(row, ticker, last, base))
        if base.pattern_refuse_bearish and row.get('Pattern_Bearish'):
            out.append(f"pattern: bearish candle at entry: {row['Pattern_Bearish']}")
        add('plan_rules', lambda: plan_rules.session_reason(row, self.phase, self.now, base,
                                                            self._trade_count(base, planner.news_pick(row))))
        if base.entry_gate:
            add('entry_gate', lambda: plan_rules.entry_gate_reason(self._plan_bars(ticker), self.now, last, base))
        if gp and gp.stop:
            out.append(f"agbrf: {gp.stop}")
        add('risk', lambda: '; '.join(risk.check_entry(intents, row, state, sz, self._cash(), prices)))
        add('hard_flags', lambda: self._hard_flags(row, ticker)[1])
        if refused.get(ticker):
            out.append(f"refused_today: {refused[ticker]}")
        return out

    def _quota_force(self, listed: list, prices: dict) -> tuple:
        """The regular session's forced entries: while the session's entries are under the schedule's minimum, the
        best-ranked candidate not traded today is bought past the gates (only technical impossibilities skip one).
        Returns (entered, note)."""
        s = self.settings
        if self.kill.tripped():
            return [], ''
        if self.human.paused(self.phase):
            return [], ''
        if self.now.strftime('%H:%M') >= str(s.personal_quota_force_until):
            return [], ''
        done = self._quota_count('regular')
        need = quota_mod.required(s, self.now)
        if done >= need:
            return [], ''
        refused = {r['ticker']: r['reason'] for r in self.ledger.records if r['event'] == 'refused'}
        restricted = {r['ticker'] for r in self.ledger.records if r['event'] == 'restricted'}
        try:
            gainers = candles_mod.gainers(self._news_root().parent)
        except Exception:                   # noqa: BLE001 - the list alone
            gainers = []
        base = self.corrections.settings_for(s, self.phase)
        entered, note = [], ''
        ranked = quota_mod.ranked(listed, gainers)
        self._tradability().prefetch([c.get('Ticker') for c in ranked])    # one batched lookup a quota pass
        for cand in ranked:
            state = self.ledger.state()
            if done + len(entered) >= need:
                break
            busy = set(state.held()) | {o['ticker'] for o in state.open_orders(purpose='entry')}
            if len(busy) >= max(1, int(s.personal_quota_max_open or 1)):
                note = (f"personal_quota: behind ({done + len(entered)} of {need} due): waiting, "
                        f"{len(busy)} position(s) open or working")
                break
            ticker = str(cand['Ticker']).upper()
            if ticker in state.tickers_traded():
                continue
            row = toxicity.annotate(dict(cand, Ticker=ticker), str(cand.get('Latest_News') or ''))
            why, last = self._quota_impossible(ticker, row, prices, restricted, state)
            if why:
                self._quota_skip(ticker, why)
                continue
            prices.setdefault(ticker, last)
            row = quota_mod.forced_row(row, last, s)
            sz, gp = self._quota_size(ticker, base, state, prices)
            intents = planner.entry_intents(row, strategy.FULL, sz, self.day, 'CORE')
            if sz.position_lot > 0 and len(intents) == 1:
                intents[0].quantity = plan_rules.round_lot(intents[0].quantity, sz.position_lot)
                intents = [i for i in intents if i.quantity > 0]
            if not intents:
                self._quota_skip(ticker, 'the position size rounds to 0 shares')
                continue
            if self._plan_refused(ticker, row, intents):     # forced past the gates, never past the plan check
                self._quota_skip(ticker, 'invalid plan')
                continue
            cost = sum(i.quantity * (i.limit_price or 0) for i in intents)
            cash = risk.spendable_cash(state, self._cash())
            if cost > cash + 0.01:
                self._quota_skip(ticker, f"cash: cost {cost:.2f} over the settled cash available today {cash:.2f}")
                continue
            why = self._liquidity_reason(ticker, intents)
            if why:
                self._quota_skip(ticker, why)
                continue
            failed = self._quota_explain(ticker, row, last, base, state, prices, intents, sz, gp, refused)
            if self.kill.tripped():
                break
            if state.entry_modes.get(ticker) is None:
                self.ledger.append('entry_mode', ticker=ticker, mode=strategy.FULL, reads=_reads(row),
                                   levels={k: row.get(k) for k in LEVEL_KEYS})
            self.ledger.append('quota_force', ticker=ticker, due=need, done=done + len(entered),
                               rank=cand.get('Gainer_Rank') or cand.get('DT_Rank'),
                               source=cand.get('Source') or 'session list', score=cand.get('Day_Trade_Score'),
                               last=last, shares=sum(i.quantity for i in intents), failed_gates=failed)
            self.ledger.append('entry_levels', ticker=ticker, levels={k: row.get(k) for k in LEVEL_KEYS}, **_tox(row),
                               entry_type=quota_mod.FORCED_TYPE,
                               **self._entry_extras(ticker, row, quota_mod.FORCED_TYPE, full=True,
                                                    shares=sum(i.quantity for i in intents)),
                               **self._quota_fields(ticker, forced=True, failed=failed))
            n_placed = len(self.ledger.records)
            self.__dict__.setdefault('_quota_forcing', set()).add(ticker)
            try:
                for intent in intents:
                    self._place([intent])
            except BrokerError as error:
                if error.closing_only:
                    self.ledger.append('restricted', ticker=ticker, message=str(error))
                    restricted.add(ticker)
                else:
                    self._ticker_error(ticker, error)
                self._quota_skip(ticker, f"the broker refused the buy: {error}")
                continue
            finally:
                self._quota_forcing.discard(ticker)
            if not any(r['event'] == 'placed' and r['intent']['ticker'] == ticker
                       for r in self.ledger.records[n_placed:]):
                self._quota_skip(ticker, 'not placed (the order check refused the price)')
                continue
            log.warning("%s: personal quota FORCED entry (%d of %d due at %s): %s", ticker, done + len(entered) + 1,
                        need, self.now.strftime('%H:%M'), '; '.join(failed) or 'no gate failed')
            entered.append(f"{ticker} (forced, {sum(i.quantity for i in intents)} sh)")
        return entered, note

    def news_gate(self):
        """The cycle's news gate (broker/news_gate.py), made once."""
        if getattr(self, '_news_gate', None) is None:
            from .news_gate import NewsGate
            self._news_gate = NewsGate(self.paths.data_dir, self.settings, self.now.astimezone())
        return self._news_gate

    def _gate_reason(self, ticker: str, side: str, phase, row: dict | None = None) -> str:
        """The news gate's refusal, or ''. Fails open: a news database problem never blocks or stops a cycle. A
        pre-market VWAP hold entry (row Entry_State) is not held to news_only_sessions when list_runner_vwap_news_exempt."""
        try:
            etf = bool(getattr(self.settings, 'etf_news_only_exempt', False)) and self._fast_etf(ticker)
            vwap = bool(row and row.get('Entry_State') == VWAP_HOLD
                        and pre_vwap_mode(getattr(self.settings, 'list_runner_pre_vwap', 'off')) != 'off'
                        and getattr(self.settings, 'list_runner_vwap_news_exempt', True))
            return self.news_gate().reason(ticker, side, phase, news_only=not (etf or vwap))
        except Exception as error:          # noqa: BLE001
            log.warning("%s: news gate failed (%s): treated as no news", ticker, error)
            return ''

    def _fast_etf(self, ticker: str) -> bool:
        """One of the fast 3x ETFs the trader may trade (etf_policy's nightly effective list + the allowlist)."""
        return str(ticker).upper() in explosive.fast_etfs(self.now.astimezone(), self._cache_dir())

    def _trade_count(self, settings, news: bool, book=None) -> int:
        """Tickers bought in max_trades_per_day's scope. news_outside_trade_counts: a news pick sees 0 and the news
        picks bought are left out of everyone else's count. book: the news book's tickers, never counted here."""
        bought = self._bought_tickers(settings)
        if book:
            bought = bought - book
        if settings.news_outside_trade_counts:
            bought = set() if news else bought - self._news_tickers()
        return len(bought)

    def _news_risk(self, state, prices: dict, book: set) -> None:
        """The news book's daily loss (news_max_daily_loss on the news P&L) trips its own kill switch; the
        account-wide emergency floor (account_floor_pct) trips both and sells everything."""
        why = news_book.floor_breached(state, prices, self.settings)
        if why:
            if not self.news_kill.tripped():
                self._trip_news(why, risk.MANUAL)
            if not self.kill.tripped():
                self.trip(why, flatten=True, category=risk.MANUAL)
            return
        loss = news_book.pnl(state, prices, book, inside=True)
        if book and loss <= -abs(self.settings.news_max_daily_loss) and not self.news_kill.tripped():
            self._trip_news(f"news daily loss {loss:.2f} reached the {self.settings.news_max_daily_loss:.2f} limit",
                            risk.DAILY_LOSS)

    def _trip_news(self, reason: str, category: str) -> None:
        """The news book's kill switch: no new news buys, its working buys cancelled (regular trades go on)."""
        reset_at = risk.auto_reset_at(category, self.mode, self.now)
        self.news_kill.trip(reason, self.now, category, reset_at)
        self.ledger.append('news_kill', reason=reason, category=category, book='news',
                           auto_reset_at=reset_at.isoformat(timespec='seconds') if reset_at else None)
        log.warning("NEWS KILL SWITCH (%s): %s", category, reason)
        book = news_book.tickers(self.ledger.records)
        try:
            for o in self.ledger.state().open_orders(purpose='entry'):
                if o['ticker'] in book:
                    self._cancel(o, 'news kill switch')
        except BrokerError as error:
            self.ledger.append('error', message=str(error), status=error.status, code=error.code)

    def _manage_news(self, ticker: str, h, state, rows: dict, prices: dict) -> None:
        """A news book position (broker/news_stop.py): a limit cap only, and the trader's own watched stop -
        volatility based, raised as the runner climbs, set off only by a closed bar's close and never in a halt."""
        s = self.settings
        open_exits = state.open_orders(ticker, 'exit')
        last = prices.get(ticker)
        stopping = [o for o in open_exits if o['leg'] == 'xs']
        if stopping:                        # the stop fired: keep its sell marketable
            if last:
                price = px(last * (1 - s.ext_stop_slippage_pct / 100))
                for o in stopping:
                    if (o.get('limit_price') or 0) > price + strategy.tick(price) / 2:
                        self._replace(o, limit_price=price)
            return
        entry = next((r for r in reversed(self.ledger.records)
                      if r['event'] == 'news_entry' and r['ticker'] == ticker), {})
        rnd = h.rounds
        bars = news_stop.closed(self._plan_bars(ticker), self.now)
        today = bars[bars.index.date == self.now.date()] if not bars.empty else bars
        start = self._round_start(ticker) or \
            (datetime.datetime.fromisoformat(entry['time']) if entry.get('time') else None)
        since = pd.Timestamp(start) if start is not None else None
        # the stop is set off by a bar that closed after the fill; the high counts only from bars that OPENED at or
        # after it (11/02 FTFT: the bar holding the fill printed its high before the shares were owned)
        held_bars = today[today.index + pd.Timedelta(minutes=5) > since] if since is not None and not today.empty \
            else today
        high_bars = today[today.index >= since] if since is not None and not today.empty else today
        a = news_stop.atr(today if len(today) >= 5 else bars)
        mine = [r for r in self.ledger.records if r['event'] == 'stop_level' and r.get('ticker') == ticker
                and r.get('book') == 'news' and r.get('round') == rnd]
        stop = mine[-1]['stop_price'] if mine else None
        if stop is None:
            stop = px(news_stop.start_stop(h.avg_cost, a, news_stop.pre_news_base(bars, entry.get('published')), s,
                                           (self._levels(ticker, rows) or {}).get('Stop_Exit')))
            self.ledger.append('stop_level', ticker=ticker, stop_price=stop, book='news', round=rnd,
                               note=f"news stop: {s.news_stop_atr:g} ATR ({a or 0:.4f}) / pre-news base")
        high = float(high_bars['High'].max()) if not high_bars.empty else None
        a_high = a                          # the trail's ATR is the one at the high: a later quiet tape shrinks the
        if high is not None:                # ATR and would pull the stop up to the old high (11/02 WETO 14:00: 0.9652
            at = high_bars['High'].idxmax()     # from the 11:00 high 1.04 with the market at 0.847, a sell at 0.85)
            upto = today[today.index <= at]
            a_high = news_stop.atr(upto if len(upto) >= 5 else bars[bars.index <= at]) or a
        raised = px(news_stop.ratchet(stop, h.avg_cost, high, a_high, news_stop.vwap(today), s))
        close = float(held_bars['Close'].iloc[-1]) if not held_bars.empty else None
        market = min((p for p in (close, last) if p), default=None)
        if raised > stop + strategy.tick(stop) / 2 and not self._raise_ok(ticker, raised, market, stop, 'news'):
            raised = stop                   # a raise never lands at or over the last close / price (11/02 WETO)
        if raised > stop + strategy.tick(stop) / 2:
            self.ledger.append('stop_level', ticker=ticker, stop_price=raised, book='news', round=rnd,
                               note=f"news stop raised: high {high:.4f}")
            stop = raised
        if not news_stop.halted(today, self.now, self._halt_open(ticker)) and news_stop.triggered(held_bars, stop):
            close = float(held_bars['Close'].iloc[-1])
            self._stop_out(ticker, open_exits, last or close,
                           f"news stop {stop:.4f}: the {held_bars.index[-1]:%H:%M} bar closed at {close:.4f}", stop=stop)
            return
        resting = bool(s.news_resting_stop) and not self.extended    # 9:30-16:00: the stop rests at the broker too
        if open_exits and all(o['leg'] in PROTECT_LEGS for o in open_exits) and resting and \
                self._protected_recently(ticker):
            return                          # the exit pair failed: the plain stop rests, the pair is tried later
        covered = sum(o['quantity'] - (o.get('filled_qty') or 0) for o in open_exits if o['order_type'] == 'LIMIT')
        has_stop = any(o['order_type'] == 'STOP_LOSS' for o in open_exits)
        if open_exits and (covered != h.shares or (resting and not has_stop) or (has_stop and self.extended)):
            why = ('news exits re-sized' if covered != h.shares else
                   'news exits: the resting stop pair for the regular session' if resting else
                   'news exits: limit only outside 9:30-16:00')
            for o in open_exits:            # re-placed once the cancels are in
                self._cancel(o, why)
            return
        if not open_exits:
            version = state.exit_versions.get(ticker, 0) + 1
            cap = px(h.avg_cost * (1 + s.news_target_cap_pct / 100))
            levels = {**self._levels(ticker, rows), 'Sell_Target_1': cap, 'Sell_Target_2': cap}
            if resting and last is not None and last <= stop:
                self._stop_out(ticker, [], last, f"news stop {stop:.4f} at or above the market (last {last:.4f})",
                               stop=stop)
                return
            if resting:                     # a target + STOP_LOSS pair (OCO) at the watched stop: never without one
                intents = planner.exit_intents(ticker, h.shares, levels, strategy.TARGET1, self.day, version,
                                               stop_price=stop)
                try:
                    self._place(intents, version=version)
                except BrokerError as error:
                    if not s.exit_protect_stop or error.error_class in (AUTH, RATE) or _stop_through(error) or \
                            _duplicate(error):
                        raise
                    self._pair_failed(ticker, h.shares, stop, last, version, error, levels)
                return
            self._place(planner.ext_exit_intents(ticker, h.shares, levels, strategy.TARGET1, self.day, version),
                        version=version)
            return
        if resting:                         # the stop rose: the resting stop follows (a normal stop, replaced)
            for o in open_exits:
                if o['order_type'] == 'STOP_LOSS' and (o.get('stop_price') or 0) < stop - strategy.tick(stop) / 2:
                    self._replace(o, stop_price=stop)

    def _liquidity_reason(self, ticker: str, intents) -> str:
        """Why the buys are over the broker's order size limit (the virtual broker's max_order_pct_adv of the
        average daily volume), '' when they fit or the broker has no such limit."""
        pct = float(getattr(getattr(self.broker, 'model', None), 'max_order_pct_adv', 0) or 0)
        adv_of = getattr(self.broker, 'average_daily_volume', None)
        if pct <= 0 or adv_of is None:
            return ''
        try:
            adv = adv_of(ticker, self.now.date())
        except Exception as error:              # noqa: BLE001 - no volume known: the broker decides
            log.warning("%s: average daily volume unknown (%s)", ticker, error)
            return ''
        qty = max((int(i.quantity) for i in intents), default=0)
        if adv and qty > adv * pct / 100:
            return f"liquidity: {qty:,} shares over {pct:g}% of the average daily volume {adv:,.0f}"
        return ''

    def _halt_items(self, ticker: str) -> list:
        """The ticker's halt items (nasdaq_halts, kind 'halt') of the last 6 hours in the news database, newest first
        (halt_order); [] when there are none or the news cannot be read (fail open)."""
        try:
            from .news_gate import NewsGate
            gate = NewsGate(self.paths.data_dir, dataclasses.replace(self.settings, news_gate_hours=6.0),
                            self.now.astimezone())
            return halt_order([i for i in gate.fresh(ticker) if isinstance(i, dict) and i.get('kind') == 'halt'])
        except Exception as error:          # noqa: BLE001 - fail open: no halt known
            log.warning("%s: halt check failed (%s): no halt assumed", ticker, error)
            return []

    def _halt_open(self, ticker: str) -> bool:
        """The news database shows a halt of the ticker today without a resumption after it, or with a resumption
        still ahead (a LULD pause lists its resume time when it starts: 11/04 OMH halted 09:51:13, 'resumed
        10:01:13', was forced at 10:00:09)."""
        halts = self._halt_items(ticker)
        if not halts:
            return False
        if 'resumed' not in str(halts[0].get('title', '')):
            return True
        resumed = _resume_time(halts[0])
        return resumed is not None and resumed > self.now

    def _halt_guard_reason(self, ticker: str) -> str:
        """halt_guard (11/03 loss review D): '' or why no new buy now - the ticker is halted (_halt_open), or its last
        halt resumed under halt_guard_resume_min minutes ago (the resumption time of the nasdaq_halts item, US
        Eastern). 11/03 DTST: bought during its 10:10-10:15:29 LULD halt, filled at the resume and sold 2 minutes
        later (-$652). Fails open."""
        if not getattr(self.settings, 'halt_guard', False):
            return ''
        halts = self._halt_items(ticker)
        if not halts:
            return ''
        title = str(halts[0].get('title', ''))
        if 'resumed' not in title:
            return f"step3 halt: halted ({title[:80]})"
        n = float(getattr(self.settings, 'halt_guard_resume_min', 0) or 0)
        resumed = _resume_time(halts[0])
        if resumed is not None and resumed > self.now:
            return f"step3 halt: halted (resumes at {resumed:%H:%M:%S} ET)"
        if n <= 0 or resumed is None:
            return ''
        age = (self.now - resumed).total_seconds() / 60
        if age < n:
            return f"step3 halt: resumed {_ago(age)} ago (halt_guard_resume_min {n:g})"
        return ''

    def _cancel_halted_entries(self) -> None:
        """halt_guard: a working entry BUY whose ticker was halted after the buy went in is cancelled (11/03 CNSY
        rested through 3 LULD halts and filled on the way down). Fast pass and cycle; the personal quota's forced buys
        too (11/04: a halt is not a gate to force past)."""
        if not getattr(self.settings, 'halt_guard', False):
            return
        from zoneinfo import ZoneInfo
        working = {}
        for o in self.ledger.state().open_orders(purpose='entry'):
            if str(o.get('side', 'BUY')).upper() == 'BUY' and o.get('placed_at'):
                working.setdefault(o['ticker'], []).append(o)
        if not working:
            return
        for ticker, orders in working.items():
            halts = self._halt_items(ticker)
            if not halts:
                continue
            first = min(datetime.datetime.fromisoformat(o['placed_at']) for o in orders)
            since = first.replace(tzinfo=ZoneInfo('America/New_York')).astimezone(datetime.timezone.utc)
            new = [h for h in halts if _utc(h.get('time')) is not None and _utc(h.get('time')) >= since]
            if not new:
                continue
            why = f"halted after the buy went in ({str(new[0].get('title', ''))[:80]})"
            log.warning("%s: %s: cancelling %d working buys", ticker, why, len(orders))
            self.ledger.append('entry_halted', ticker=ticker, reason=why, legs=[o.get('leg') for o in orders])
            for o in orders:
                if not self._guard(ticker, self._cancel, o, f"halt guard: {why}"):
                    break

    def _news_room(self, state, prices: dict, settings, book: set) -> float:
        """Dollars a news play may still take: the settled cash free today and the news book's exposure room."""
        cash = risk.spendable_cash(state, self._cash())
        p = prices or {}
        used = sum(h.shares * (p.get(t) or h.avg_cost) for t, h in state.held().items() if t in book) + \
            sum(((o.get('quantity') or 0) - (o.get('filled_qty') or 0)) * (o.get('limit_price') or 0)
                for o in state.open_orders(purpose='entry') if o['ticker'] in book)
        cap = settings.max_total_exposure if state.start_cash is None else min(settings.max_total_exposure,
                                                                                 state.start_cash)
        return max(0.0, min(cash, cap - used) * 0.999)

    def _hot_title(self, ticker: str) -> str:
        """The newest hot list headline of the ticker (internal: the public SIP lists carry no news text), '' when
        there is none."""
        try:
            doc = json.loads((Path(self.paths.data_dir) / 'news' / 'hot' / 'hot_list.json').read_text(encoding='utf-8'))
            items = [e for e in (doc.get('items') or []) if str(e.get('symbol', '')).upper() == ticker]
            items.sort(key=lambda e: str(e.get('published') or ''), reverse=True)
            return str(items[0].get('title') or '') if items else ''
        except Exception:                       # noqa: BLE001 - only the ledger's note
            return ''

    def _news_open(self) -> bool:
        """May the news book enter now: its kill switch clear, and no broker trouble (an infra / auth / position
        mismatch trip of the regular switch)."""
        if self.news_kill.tripped():
            return False
        import os
        if os.environ.get('OSA_TRADING_DISABLED', '').strip() not in ('', '0') or (
                self.paths.kill_file.exists() and getattr(self.kill, 'path', None) != self.paths.kill_file):
            return False                    # trading/KILL (every mode) stops every book; KILL_<mode> is regular only
        # any trip of the main kill switch stops the news book too (PROD trader_enter.inc 11/20: a manual, daily loss,
        # order cap or broker-off trip let the news book keep entering)
        if self.kill.tripped():
            return False
        return True

    def _may_reenter(self, ticker: str, state, news_set: set) -> bool:
        """news_unlimited_trades: a news ticker sold out, with nothing working, under news_max_reentries rounds."""
        s = self.settings
        if not s.news_unlimited_trades or ticker not in news_set:
            return False
        h = state.holdings.get(ticker)
        if h is None or h.shares > 0 or state.open_orders(ticker):
            return False
        return not (s.news_max_reentries > 0 and h.rounds >= s.news_max_reentries)

    def _news_tickers(self) -> set:
        """Tickers bought today as news picks ('news_entry' ledger lines)."""
        return {r['ticker'] for r in self.ledger.records if r['event'] == 'news_entry'}

    def _news_ordered(self, row: dict, shares: int) -> None:
        """A news play's buy placed: its 'ordered' timing in the news hot list's events log
        ($OSA_DATA/news/hot/events.jsonl: seconds from the headline to the order)."""
        published = str(row.get('News_Hot_Time') or '')
        rec = {'rating': row.get('News_Hot_Rating')}
        try:
            pub = datetime.datetime.fromisoformat(published.replace('Z', '+00:00')) if published else None
            now = datetime.datetime.now(datetime.timezone.utc)
            events = self._news_root() / 'hot' / 'events.jsonl'
            if events.parent.is_dir():
                with open(events, 'a', encoding='utf-8') as handle:
                    handle.write(json.dumps({'event': 'ordered', 'symbol': row['Ticker'], 'rating': rec['rating'],
                                             'ordered': now.strftime('%Y-%m-%dT%H:%M:%SZ'), 'mode': self.mode,
                                             'shares': shares, 'ordered_sec': round((now - pub).total_seconds(), 1)
                                             if pub else None}) + '\n')
        except Exception as error:          # noqa: BLE001 - only a timing record: never stops the buy
            log.warning("news order timing not written: %s", error)

    def cash_view(self, state=None, broker_cash: dict | None = None) -> dict:
        """Settled and unsettled cash as the trader sees it: the broker's numbers (None when it doesn't
        report them) and the ledger's own, start-of-day settled cash less today's buys and working buys
        (what a new buy may still spend) and today's sale proceeds (unsettled until T+1)."""
        state = state or self.ledger.state()
        if broker_cash is None:
            try:
                broker_cash = self.broker.cash_balances()
            except BrokerError as error:
                log.warning("cash balances unavailable (%s): using the ledger only", error)
                broker_cash = {}
        settled = broker_cash.get('settled')
        r2 = lambda v: None if v is None else round(v, 2)
        return {'settled': r2(settled), 'unsettled': r2(broker_cash.get('unsettled')),
                'cash_balance': r2(broker_cash.get('cash_balance')),
                'start_settled': r2(state.start_cash), 'bought_today': r2(state.bought_cost()),
                'working_buys': r2(state.working_buy_cost()), 'sold_today': r2(state.sold_proceeds()),
                'spendable': r2(risk.spendable_cash(state, settled))}

    def _track_cash(self) -> dict:
        """The cycle's cash view, recorded in the ledger as a 'cash' line whenever it changes."""
        view = self.cash_view()
        last = next((r for r in reversed(self.ledger.records) if r['event'] == 'cash'), None)
        if last is None or {k: last.get(k) for k in view} != view:
            self.ledger.append('cash', **view)
        return view

    # ---- broker calls, each recorded in the ledger ----

    def _cash(self):
        try:
            return self.broker.settled_cash()
        except BrokerError as error:
            log.warning("settled cash unavailable (%s): using the ledger only", error)
            return None

    # ---- no_average_down (design rule 11/02: "I ended up holding and averaging down for months") ----
    def _no_average_down(self) -> bool:
        """no_average_down is on (paper / virtual; live untouched)."""
        return self.mode != 'live' and bool(getattr(self.settings, 'no_average_down', False))

    def _tox_size_factor(self, ticker: str) -> float:
        """Step 1's size factor for a ticker (tox_flags: 0.5 for a China small cap that is not a hard no-long)."""
        if self._tox_info():                # toxicity_mode 'info': never a size cut
            return 1.0
        info = self.__dict__.get('_pre_info', {}).get(str(ticker).upper()) or {}
        try:
            return max(0.0, min(1.0, float(info.get('size_factor', 1.0))))
        except (TypeError, ValueError):
            return 1.0

    def _add_flags(self, ticker: str) -> str:
        """'' or why the ticker is never added to: session only, toxicity at or over toxicity_threshold (its entry
        line), a hard flag, distressed or a China small cap (step 1's last answer for it). toxicity_mode 'info': ''."""
        if self._tox_info():
            return ''
        out = []
        why, _ = self._session_only(ticker)
        if why:
            out.append(f"session only ({why})")
        tox = None
        for r in self.ledger.records:
            if r.get('event') == 'entry_levels' and r.get('ticker') == ticker and r.get('toxicity') not in (None, ''):
                tox = r.get('toxicity')
        try:
            if tox is not None and float(tox) >= float(getattr(self.settings, 'toxicity_threshold', 60) or 60):
                out.append(f"toxicity {tox}")
        except (TypeError, ValueError):
            pass
        info = self.__dict__.get('_pre_info', {}).get(str(ticker).upper()) or {}
        if info.get('hard_flags'):
            out.append('hard flags ' + ', '.join(map(str, info['hard_flags'])))
        if (info.get('distressed') or {}).get('fired'):
            out.append('distressed')
        if info.get('china_small_cap') and not any('china' in x for x in out):
            out.append('china small cap')
        return '; '.join(out)

    def _add_reason(self, ticker: str, h, price, last) -> str:
        """no_average_down: '' when a buy at `price` may add to the held position h, else why not. Adds only into
        strength: the last price and the buy above the average entry, and never on a flagged ticker."""
        avg = h.avg_cost if h else 0.0
        flags = self._add_flags(ticker)
        if flags:
            return f"no_average_down: never add to a flagged ticker ({flags})"
        if not avg:
            return ''
        if last is None:
            return f"no_average_down: no last price to compare with the entry {avg:.4g}"
        if last < avg:
            return f"no_average_down: underwater (last {last:.4g} under the average entry {avg:.4g})"
        if price is not None and price < avg:
            return f"no_average_down: the buy {price:.4g} is under the average entry {avg:.4g}"
        return ''

    def _no_add_screen(self, intents: list) -> list:
        """no_average_down at the choke point: an entry buy of a ticker already held passes only _add_reason."""
        if not self._no_average_down() or not intents:
            return intents
        held = self.ledger.state().held()
        out = []
        for i in intents:
            h = held.get(i.ticker)
            if i.purpose == 'entry' and str(i.side).upper() == 'BUY' and h is not None and h.shares > 0:
                why = self._add_reason(i.ticker, h, i.limit_price, self._prices.get(i.ticker))
                if why:
                    self.ledger.append('refused', ticker=i.ticker, reason=why, step=3, at='place', leg=i.leg)
                    log.info("%s %s: %s", i.ticker, i.leg, why)
                    continue
            out.append(i)
        return out

    def _cancel_average_down(self, prices: dict) -> None:
        """no_average_down: the working buys of a held ticker are cancelled when the add would average down (the
        position underwater, the buy under the entry) or the ticker is flagged - a resting Add_Price / flush leg
        never fills on the way down."""
        if not self._no_average_down():
            return
        state = self.ledger.state()
        held = state.held()
        for o in state.open_orders(purpose='entry'):
            h = held.get(o['ticker'])
            if h is None or h.shares <= 0 or str(o.get('side') or 'BUY').upper() != 'BUY':
                continue
            last, price = prices.get(o['ticker']), o.get('limit_price')
            if (o.get('filled_qty') or 0) > 0 and price and h.avg_cost and price >= h.avg_cost * 0.999 \
                    and not self._add_flags(o['ticker']):
                continue                    # the rest of the buy that made the position: not an add under it
            why = self._add_reason(o['ticker'], h, price, last if last is not None else h.avg_cost)
            if why:
                self.ledger.append('no_average_down', ticker=o['ticker'], leg=o.get('leg'), reason=why)
                self._cancel(o, why)

    def _plan_refused(self, ticker: str, levels: dict, intents: list) -> bool:
        """The plan check before any long entry (planner.invalid_plan: 0 < stop < buy < Target 1, every buy limit
        between the stop and Target 1). A bad plan writes one 'invalid_plan' ledger line per ticker and reason a day,
        with the levels, and the entry is not sent. True when refused."""
        why = planner.invalid_plan(levels, intents)
        if not why:
            return False
        if not any(r.get('event') == 'invalid_plan' and r.get('ticker') == ticker and r.get('reason') == why
                   for r in self.ledger.records):
            self.ledger.append('invalid_plan', ticker=ticker, reason=why,
                               levels={k: (levels or {}).get(k) for k in LEVEL_KEYS},
                               buys=[i.limit_price for i in intents if i.side == 'BUY' and i.purpose == 'entry'])
            log.warning("%s: invalid plan, no entry: %s", ticker, why)
        return True

    def _plan_screen(self, intents: list) -> list:
        """The backstop in _place: a long entry buy whose ticker has an entry_levels line today is dropped when
        those levels fail the plan check (an entry path that skipped _plan_refused). Buys without levels (the
        night news buys: no list plan) and every sell pass."""
        out = []
        for i in intents:
            if i.side == 'BUY' and i.purpose == 'entry':
                lv = next((r.get('levels') for r in reversed(self.ledger.records)
                           if r.get('event') == 'entry_levels' and r.get('ticker') == i.ticker), None)
                if lv is not None and self._plan_refused(i.ticker, lv, [i]):
                    continue
            out.append(i)
        return out

    def _place(self, intents: list, preview: bool = True, version: int = 1) -> None:
        """Preview, then place. An OCO pair goes in one request with its client_combo_order_id. Before it is
        sent each order is checked (risk.check_order): a target under the average cost or priced through
        the market is moved (risk.safe_target), a buy is skipped; an order the broker already refused
        reject_resend_max times at the same price is never sent again."""
        if not intents:
            return
        intents = self._no_add_screen(self._pre_buy_screen(self._checked(self._plan_screen(intents))))
        intents = self._entry_buys_screen(intents)
        intents = self._tradable_screen(intents)
        intents = self._vwap_place_screen(intents)
        combos = {}
        for i in intents:
            combos.setdefault(i.combo_id or i.client_order_id, []).append(i)
        state = self.ledger.state()
        for combo, group in combos.items():
            key = next((k for k in map(_intent_key, group) if state.reject_count(k) >= self.settings.reject_resend_max),
                       None)
            if key:
                log.warning("%s: not resending %s %s at %s: the broker refused it %d times", key[0], key[1], key[2],
                            key[3], state.reject_count(key))
                continue
            combo_id = combo if group[0].combo_type == 'OCO' else None
            batch = [i.to_webull() for i in group]
            if self._guard_refused(group):
                continue
            placing = False
            try:
                if preview:
                    preview_orders(self.broker, batch, combo_id)
                placing = True
                res = self.broker.place(batch, combo_id)
            except BrokerError as error:
                if placing and error.error_class == INFRA:
                    # the place itself failed on a timeout / network / 5xx: the broker may have the order anyway
                    # (PROD 11/20). The intents are kept as place_unknown; _reconcile_open_orders asks the broker
                    # about each one and adopts it (placed, then synced), so a fill gets its stop and the flatten
                    try:
                        self.ledger.append('place_unknown', intents=[i.record() for i in group], version=version,
                                           error=str(error)[:200])
                    except Exception as e2:     # noqa: BLE001 - the error below is raised either way
                        log.warning("place_unknown not recorded: %s", e2)
                lead = next((i for i in group if i.order_type == 'LIMIT'), group[0])
                error.order = _order_info(lead, 'place')
                error.intents, error.version = list(group), version    # a duplicate reject reconciles them
                raise
            book = news_book.tickers(self.ledger.records) if news_book.enabled(self.settings) else set()
            for i in group:
                extra = {'book': 'news'} if i.ticker in book else {}
                extra.update(self._slot_tag(i.ticker))
                self.ledger.append('placed', intent=i.record(), order_id=(res or {}).get('order_id'),
                                   combo_order_id=(res or {}).get('combo_order_id'), version=version, **extra)
                log.info("Placed %s %s %s x%d %s", i.ticker, i.leg, i.order_type, i.quantity,
                         i.limit_price or i.stop_price or '')

    def _checked(self, intents: list) -> list:
        """The intents after the pre-send checks: exit targets moved to a safe price, buys out of band dropped."""
        state = self.ledger.state()
        band = risk.band_pct(self.settings, self.extended)
        out = []
        for i in intents:
            last = self._prices.get(i.ticker)
            h = state.held().get(i.ticker)
            why = risk.check_order(i, last, h.avg_cost if h else None, band)
            if not why:
                out.append(i)
            elif i.purpose == 'exit' and i.leg.endswith('t'):
                price = risk.safe_target(i.limit_price, last, h.avg_cost if h else None, band)
                self.ledger.append('order_check', ticker=i.ticker, leg=i.leg, reason=why, limit_price=i.limit_price,
                                   new_limit_price=price)
                log.warning("%s: %s: target moved to %.2f", i.ticker, why, price)
                out.append(dataclasses.replace(i, limit_price=price))
            elif i.purpose == 'entry':
                self.ledger.append('order_check', ticker=i.ticker, leg=i.leg, reason=why, limit_price=i.limit_price,
                                   new_limit_price=None)
                log.warning("%s: %s: not placed", i.ticker, why)
            else:
                out.append(i)                   # a stop-out or flatten sell: priced from the last price, always sent
        resting = {(o['ticker'], o.get('side'), o.get('order_type'), o.get('limit_price'), o.get('stop_price'),
                    o.get('quantity')) for o in state.open_orders()}
        return _no_twins(out, resting)

    # ---- the broker's per-symbol trade permission (tradable.py; design rule 11/14: "you cannot buy TNXP, only close") ----
    def _tradability(self) -> 'tradable_mod.Tradability':
        """The run's tradability view; never raises: a view that cannot be built is tradable.Unavailable (every
        status unknown: paper allows entries with the warning line, live refuses them; exits never look)."""
        tr = self.__dict__.get('_tradable_view')
        if tr is None:
            try:
                tr = tradable_mod.Tradability(self.broker, self.mode, self.paths.mode_dir(self.mode), self.day,
                                              clock=lambda: self.now)
            except Exception as error:      # noqa: BLE001
                log.warning("tradability check unavailable this run: %s", error)
                tr = tradable_mod.Unavailable(f"tradability check unavailable: {error}")
            self._tradable_view = tr
        return tr

    def _tradable_refusal(self, ticker: str) -> str:
        """'' when an entry in the ticker may go to the broker, else why not. A close-only / not-tradable status: a
        'restricted' ledger line (once a day; the ticker is then skipped like a closing-only reject). An unknown
        status: a 'tradable_unknown' warning line (once a day per ticker), allowed in paper, refused in live."""
        tr = self._tradability()
        kind, status = tr.status(ticker)
        if kind in ('off', 'open'):
            return ''
        t = str(ticker).upper()
        if kind == 'blocked':
            why = f"restricted at the broker: instrument status {status} ({tradable_mod.BLOCKED[status]})"
            if not any(r['event'] == 'restricted' and r.get('ticker') == t for r in self.ledger.records):
                self.ledger.append('restricted', ticker=t, message=why, status=status, source='instrument')
                log.warning("%s: %s: no entries today", t, why)
            return why
        refuse = tradable_mod.strict(self.mode)
        why = (f"tradability unknown at the broker ({'status ' + status if status else tr.error or 'no answer'})"
               f"{': refused (live)' if refuse else ': allowed (paper)'}")
        if not any(r['event'] == 'tradable_unknown' and r.get('ticker') == t for r in self.ledger.records):
            self.ledger.append('tradable_unknown', ticker=t, status=status, reason=why, refused=refuse)
            log.warning("%s: %s", t, why)
        return why if refuse else ''

    def _tradable_screen(self, intents: list) -> list:
        """The entry buys of tickers the broker takes no opening orders for (or, live, whose status is unknown) are
        dropped before they are sent; exits and stop-outs always go."""
        def entry_buy(i):
            return str(i.side).upper() == 'BUY' and i.purpose == 'entry'
        if not any(entry_buy(i) for i in intents):
            return intents                  # exits, stop-outs, flatten sells and covers: never looked at
        try:
            if not self._tradability().enabled:
                return intents
            refused = {i.ticker for i in intents if entry_buy(i) and self._tradable_refusal(i.ticker)}
        except Exception as error:          # noqa: BLE001 - unknown: live refuses the entry buys, paper sends them
            log.warning("tradability screen failed (%s): entry buys %s", error,
                        'refused (live)' if tradable_mod.strict(self.mode) else 'allowed (paper)')
            refused = {i.ticker for i in intents if entry_buy(i)} if tradable_mod.strict(self.mode) else set()
        return [i for i in intents if not (i.ticker in refused and entry_buy(i))]

    def _entry_buys_screen(self, intents: list) -> list:
        """One open entry a ticker (order_guard.entry_buys_refusal): the entry buys of this call, per ticker, against
        the working entry buys before it. A refused ticker's buys are all dropped (logged, no kill switch)."""
        calls = {}
        for i in intents:
            if str(i.side).upper() == 'BUY' and i.purpose == 'entry':
                calls[i.ticker] = calls.get(i.ticker, 0) + 1
        if not calls:
            return intents
        working = self.ledger.state().open_orders()
        refused = set()
        for t, n in calls.items():
            why = order_guard.entry_buys_refusal(self.settings, t, n, working)
            if why:
                refused.add(t)
                self._guard_refuse('place', t, why, trip=False)
        return [i for i in intents if not (i.ticker in refused and str(i.side).upper() == 'BUY'
                                           and i.purpose == 'entry')]

    def _guard_refused(self, group: list) -> bool:
        """The order guard before a place (order_guard.py): the position-count check for buys, then the order-rate
        cap. True when the group is not sent (logged, ledger 'order_guard'; a cap breach or a runaway trips the
        kill switch)."""
        buys = {}
        for i in group:
            if str(i.side).upper() == 'BUY' and i.purpose == 'entry':
                buys[i.ticker] = buys.get(i.ticker, 0) + 1
        if buys:
            state = self.ledger.state()
            why, runaway = order_guard.check_buys(self.broker, self.settings, self.mode, buys, state.open_orders(),
                                                  state.orders, per_ticker=False)
            if why:
                self._guard_refuse('place', group[0].ticker, why, trip=runaway)
                return True
        reducing = all(str(i.side).upper() == 'SELL' for i in group)
        why = self.order_rate.admit('place', len(group), reducing)
        if why:
            self._guard_refuse('place', group[0].ticker, why, trip=True)
            return True
        return False

    def _guard_refuse(self, action: str, ticker: str, why: str, trip: bool) -> None:
        self.ledger.append('order_guard', ticker=ticker, action=action, reason=why, trip=trip)
        log.error("ORDER GUARD %s %s: %s: not sent", ticker, action, why)
        if trip and not self.kill.tripped():
            self.trip(f"order guard: {why}", category=risk.ORDER_CAP)

    def _replace(self, order: dict, **change) -> bool:
        # moving a protective stop / target (an exit order) is risk-reducing like a sell or a cancel: the reserve to
        # twice the cap, so a buy storm at the cap still lets the trailing stops move (11/11 review)
        why = self.order_rate.admit('replace', 1, reducing=_protective(order))
        if why:
            self._guard_refuse('replace', order.get('ticker', ''), why, trip=True)
            return False
        try:
            self.broker.replace(order['client_order_id'], **change)
        except BrokerError as error:
            error.order = {**_order_info(order, 'replace'),
                           'price': change.get('limit_price', change.get('stop_price', _order_price(order)))}
            raise
        self.ledger.append('replaced', client_order_id=order['client_order_id'], ticker=order['ticker'], **change)
        return True

    def _cancel(self, order: dict, reason: str) -> None:
        why = self.order_rate.admit('cancel', 1, reducing=True)
        if why:
            self._guard_refuse('cancel', order.get('ticker', ''), why, trip=True)
            return
        try:
            res = self.broker.cancel(order['client_order_id'])
        except BrokerError as error:
            error.order = _order_info(order, 'cancel')
            raise
        final = res.get('final') if isinstance(res, dict) and res.get('cancel_refused') else None
        if final:                               # Webull 417 "can not be cancelled": it filled / ended already, the
            d = final                           # broker read its final status once (no reject, no second read)
            self.ledger.append('cancel_not_needed', client_order_id=order['client_order_id'], ticker=order['ticker'],
                               reason=reason, status=d.get('status'), code=CANCEL_REFUSED_CODE)
            log.info("%s: cancel %s %s not needed: it is %s already", order['ticker'], order.get('leg', ''),
                     order['client_order_id'], d.get('status'))
            if d.get('status') != order['status']:
                self.ledger.append('status', client_order_id=order['client_order_id'], ticker=order['ticker'], **d,
                                   **self._slot_tag(order['ticker']), **self._exit_narrative(order, d))
            return
        self.ledger.append('cancel_requested', client_order_id=order['client_order_id'], ticker=order['ticker'],
                           reason=reason)
        if self.throttle:
            self.sleep(self.throttle)
        # Kept on purpose: the cancel's confirmation (CANCELLED, or FILLED if it raced a fill) lets the same
        # cycle re-place exits; the per-endpoint limiter spaces these detail calls to Webull's 2 per 2 s
        d = self.broker.order(order['client_order_id'])     # record it now if the cancel was immediate
        if d and d.get('status') != order['status']:
            self.ledger.append('status', client_order_id=order['client_order_id'], ticker=order['ticker'], **d,
                               **self._slot_tag(order['ticker']), **self._exit_narrative(order, d))

    # ---- broker errors: per ticker, by class ----

    def _guard(self, ticker: str, fn, *args, **kw) -> bool:
        """Run one ticker's broker work. A refusal or an infrastructure error stops that ticker only (this
        cycle); an authentication failure stops the cycle. Any other error (not a broker error) stays with this
        ticker too: logged, and the next tickers' exits still run (PROD trader_core.inc 11/20). A ledger write
        failure (LedgerWriteError, a BaseException) is never caught here: it ends the run. True when it ran through."""
        try:
            fn(*args, **kw)
            return True
        except BrokerError as error:
            self._ticker_error(ticker, error)
            return False
        except Exception as error:              # noqa: BLE001 - one ticker's bug never stops the others
            log.exception("%s: ERROR (not a broker error, this ticker skipped this pass): %s", ticker, error)
            return False

    def _ticker_error(self, ticker: str, error: BrokerError) -> None:
        kind = error.error_class
        if kind == AUTH:
            raise error
        if kind == REJECT:
            self._rejected(ticker, error)
            return
        if kind == RATE:
            self._rate_limited(error, ticker=ticker)
            return
        self.ledger.append('error', ticker=ticker, message=str(error), status=error.status, code=error.code,
                           error_class=INFRA, counts=not self._infra_seen)
        self._infra_seen = True
        log.error("%s: broker error: %s", ticker, error)

    def _rate_limited(self, error: BrokerError, ticker: str | None = None, source: str | None = None) -> None:
        """HTTP 429 (or a rate limit code): recorded with its own class, never counted toward the kill
        switch streak and never blocking cycle_ok (the account and connection are fine, the trader only
        asked too often; the broker backs off and the rate budget slows the next calls). 429s that keep
        coming for RATE_WARN_MINUTES (RATE_WARN_COUNT or more in that time) log one rate_warning."""
        if error.code == 'RATE_BUDGET':         # a fast pass gave way to the cycle: not an answer from the broker
            log.info("%s", error)
            return
        extra = {k: v for k, v in (('ticker', ticker), ('source', source)) if v}
        self.ledger.append('error', message=str(error), status=error.status, code=error.code, error_class=RATE,
                           counts=False, **extra)
        log.warning("%sbroker busy (rate limited): %s", f"{ticker}: " if ticker else '', error)
        since = (self.now - datetime.timedelta(minutes=RATE_WARN_MINUTES)).isoformat(timespec='seconds')
        recent = [r for r in self.ledger.records if r.get('time', '') >= since]
        rates = [r for r in recent if r['event'] == 'error' and r.get('error_class') == RATE]
        if len(rates) >= RATE_WARN_COUNT and not any(r['event'] == 'rate_warning' for r in recent):
            self.ledger.append('rate_warning', count=len(rates), minutes=RATE_WARN_MINUTES, first=rates[0]['time'])
            log.warning("RATE LIMIT: %d HTTP 429 answers in the last %d minutes (first %s): the trader is "
                        "asking the broker too often", len(rates), RATE_WARN_MINUTES, rates[0]['time'])

    def _rejected(self, ticker: str, error: BrokerError) -> None:
        """
        The broker refused one order. Recorded as a 'reject' (never the error streak), then:
          - a refused exit is replaced once a session by a marketable limit sell near the last price
            (the watched-stop sell), so the position is not left without an exit
          - a refused entry skips the ticker's entries for the rest of the session (_enter)
          - ticker_reject_lockout refusals of the ticker in a session lock it out until the next session:
            no entries and no new exit orders (its stop is watched and the day-end flatten sells it)
          - refusals on reject_storm_tickers tickers within reject_storm_minutes trip the kill switch
        """
        o = error.order or {}
        session = self.phase or 'closed'
        # A stop at or above the market (the price moved through it between the read and the order) is not
        # a sign of a bad ticker or a broken account: recorded, never counted toward the ticker lockout or
        # the reject storm, and the exit fallback below sells at once
        through = STOP_THROUGH_CODE in (error.code or '') or STOP_THROUGH_CODE in str(error)
        self.ledger.append('reject', ticker=ticker, side=o.get('side'), order_type=o.get('order_type'),
                           price=o.get('price'), purpose=o.get('purpose'), leg=o.get('leg'),
                           action=o.get('action'), session=session, code=error.code, status=error.status,
                           message=str(error), **({'counts': False, 'stop_through': True} if through else {}))
        log.warning("%s: the broker refused %s %s %s %s at %s: %s", ticker, o.get('action', 'the order'),
                    o.get('side', ''), o.get('order_type', ''), o.get('leg', ''), o.get('price'), error)
        state = self.ledger.state()
        count = len(state.ticker_rejects(ticker, self.phase))
        if count >= self.settings.ticker_reject_lockout and not risk.locked_out(state, ticker, self.phase):
            self.ledger.append('lockout', ticker=ticker, session=session, rejects=count)
            log.warning("ALERT %s: %d refusals in the %s session: locked out until the next session (no entries, "
                        "stop watched, day-end flatten)", ticker, count, session)
            for w in state.open_orders(ticker, 'entry'):
                self._guard(ticker, self._cancel, w, 'ticker locked out')
        storm = risk.reject_storm(self.ledger.state(), self.now, self.settings)
        if storm and not self.kill.tripped():
            self.trip(storm, category=risk.REJECT_STORM)
        state = self.ledger.state()
        fb = state.fallbacks.get(ticker)
        if o.get('purpose') == 'exit' and o.get('action') == 'place' and not through and _duplicate(error) \
                and ticker in state.held():
            self._exit_duplicate(ticker, error, session)    # already placed: never a reason to sell (11/02 INO)
            return
        if o.get('purpose') == 'exit' and o.get('leg') == 'pt':
            return                              # the plain target beside a protective stop: the stop still rests
        if o.get('purpose') == 'exit' and o.get('action') == 'place' and o.get('leg') != 'xs' \
                and (through or not (fb and fb[0] == session)) and ticker in state.held():
            last = self._prices.get(ticker)
            self.ledger.append('exit_fallback', ticker=ticker, session=session, refused_price=o.get('price'),
                               last=last)
            log.warning("ALERT %s: exit %s at %s refused: selling at a marketable limit near the last price %s",
                        ticker, o.get('leg'), o.get('price'), last)
            if last:
                self._guard(ticker, self._stop_out, ticker, state.open_orders(ticker, 'exit'), last,
                            'exit refused: marketable sell')

    def _levels(self, ticker: str, rows: dict) -> dict:
        """The plan levels recorded when the position was entered (else when its entry mode was chosen,
        else today's row)."""
        for r in reversed(self.ledger.records):
            if r['event'] == 'entry_levels' and r['ticker'] == ticker and r.get('levels'):
                return dict(r['levels'])
        for r in reversed(self.ledger.records):
            if r['event'] == 'entry_mode' and r['ticker'] == ticker and r.get('levels'):
                return dict(r['levels'])
        return {k: rows.get(ticker, {}).get(k) for k in LEVEL_KEYS}

    def _broker_error(self, error: BrokerError) -> str:
        """A broker error that stopped the cycle (or the flatten). Infrastructure errors count toward the
        streak (once a cycle), an authentication failure trips at once, a refusal never counts."""
        kind = error.error_class
        if kind == RATE:                        # too many requests: slow down, never the kill switch
            self._rate_limited(error)
            return f"broker busy (rate limited): {error}"
        self.ledger.append('error', message=str(error), status=error.status, code=error.code, error_class=kind,
                           counts=kind != REJECT and not self._infra_seen)
        self._infra_seen = self._infra_seen or kind != REJECT
        log.error("Broker error: %s", error)
        state = self.ledger.state()
        if self.kill.tripped():
            pass
        elif kind == AUTH:
            self.trip(f"authentication failed: {error}", category=risk.AUTH)
        elif kind == INFRA and state.error_streak >= self.settings.max_api_errors:
            self.trip(f"{state.error_streak} broker errors in a row", category=risk.INFRA)
        return f"broker error: {error}"


def default_sip_quotes(symbols) -> dict:
    """{symbol: {'price', 'time'}}: the Alpaca SIP latest trades (osa_news.bars.alpaca_snapshots, the SIP data the
    bars and news use; market data, never a broker call). {} while osa_news has Alpaca paused or on any failure."""
    try:
        import sys
        from pathlib import Path
        here = Path(__file__).resolve().parents[3] / 'osa_news'
        if str(here) not in sys.path:
            sys.path.insert(0, str(here))
        from osa_news import bars
        if bars.alpaca_paused():
            return {}
        out = {}
        for sym, snap in bars.alpaca_snapshots(list(symbols), feed='sip', timeout=5).items():
            tr = (snap or {}).get('latestTrade') or {}
            if tr.get('p') and tr.get('t'):
                ts = pd.Timestamp(str(tr['t'])).timestamp()
                out[str(sym).upper()] = {'price': float(tr['p']), 'time': ts}
        return out
    except Exception as error:              # noqa: BLE001 - paused, so the next ladder steps make no call
        log.warning("SIP quotes failed: %s (Alpaca paused)", error)
        try:
            bars.pause_alpaca(f"flatten SIP quotes: {error}")
        except Exception:                   # noqa: BLE001
            pass
        return {}


def default_alert(mode: str, subject: str, text: str) -> None:
    """The trader's alert (a stale flatten price, an overnight carry): automate/osa_alert_push.sh and
    osa_alert_mail.sh, paper and live only (dry run, virtual and the tests never send). OSA_TRADER_ALERTS=off stops
    it. Fire and forget: started in the background (own session), never waited for, never raises."""
    if mode not in ('paper', 'live') or os.environ.get('OSA_TRADER_ALERTS', 'on') == 'off':
        return
    import subprocess
    from pathlib import Path
    repo = Path(os.environ.get('OSA_PUBLIC_REPO') or Path(__file__).resolve().parents[4])
    for argv in ([str(repo / 'automate' / 'osa_alert_push.sh')], [str(repo / 'automate' / 'osa_alert_mail.sh'), subject]):
        try:
            p = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                 text=True, start_new_session=True)
            p.stdin.write(f"{subject}: {text}")
            p.stdin.close()
        except Exception as error:          # noqa: BLE001
            log.warning("alert %s failed: %s", argv[0], error)


def _stop_through(error: BrokerError) -> bool:
    """Webull's refusal of a sell stop at or above the market (the price is already through the stop)."""
    return STOP_THROUGH_CODE in (error.code or '') or STOP_THROUGH_CODE in str(error)


def _duplicate(error: BrokerError) -> bool:
    """A duplicate order reject: Webull's duplicate order check (same details as a working order) or a client order
    id the broker already has (a retried request that went through)."""
    text = f"{error.code or ''} {error}".upper()
    return 'DUPLICATE' in text or ('CLIENT_ORDER_ID' in text and 'EXIST' in text)


def _order_price(o) -> float | None:
    get = o.get if isinstance(o, dict) else lambda k: getattr(o, k, None)
    return get('limit_price') if get('order_type') == 'LIMIT' else get('stop_price')


def _protective(order) -> bool:
    """True for a protective exit order (a stop or a target of a held position: purpose 'exit'), whose replace the
    order guard counts as risk-reducing; an entry buy's replace is not."""
    get = order.get if isinstance(order, dict) else lambda k: getattr(order, k, None)
    return get('purpose') in ('exit', 'flatten')        # a flatten re-price (the ladder) reduces risk too


def _order_info(o, action: str) -> dict:
    """What a refusal records about the order (an OrderIntent or a ledger order)."""
    get = o.get if isinstance(o, dict) else lambda k: getattr(o, k, None)
    return {'ticker': get('ticker'), 'side': get('side'), 'order_type': get('order_type'), 'price': _order_price(o),
            'purpose': get('purpose'), 'leg': get('leg'), 'action': action}


def _intent_key(i) -> tuple:
    return reject_key(_order_info(i, 'place'))


def ext_stop(row: dict, settings) -> tuple[dict, str]:
    """
    A pre-market / after-hours entry's plan with room in the stop: at least ext_min_stop_pct and
    ext_stop_atr_mult x the daily ATR % under Buy_Start (the plan's stop when it is already wider).
    Returns (row, '') with Stop_Exit widened, or (row, reason) when Target 1 no longer pays
    ext_min_reward_risk of that risk. The stop outside 9:30-16:00 is watched, not resting, and a thin
    book trades through a 1.5 % stop on noise (10/26-10/29: every extended-hours plan stop was 1.5-1.8 %).
    """
    buy, stop, t1 = num(row.get('Buy_Start')), num(row.get('Stop_Exit')), num(row.get('Sell_Target_1'))
    if buy is None or stop is None or buy <= 0:
        return row, ''
    price = num(row.get('Reference_Price')) or num(row.get('Close')) or buy
    atr = num(row.get('ATR_14'))
    need = max(settings.ext_min_stop_pct, settings.ext_stop_atr_mult * 100 * atr / price if atr and price else 0.0)
    if need <= 0 or (buy - stop) / buy * 100 >= need - 1e-9:
        return row, ''
    wide = px(buy * (1 - need / 100))
    if t1 is not None and settings.ext_min_reward_risk and (t1 - buy) / (buy - wide) < settings.ext_min_reward_risk:
        return row, (f"extended-hours stop {need:.1f}% under the buy leaves Target 1 reward / risk "
                     f"{(t1 - buy) / (buy - wide):.2f} under {settings.ext_min_reward_risk:g}")
    return {**row, 'Stop_Exit': wide}, ''


def regular_min_stop(row: dict, settings) -> dict:
    """A regular-session entry's stop at least min_stop_pct under Buy_Start (0: off; the plan's stop when it is
    already wider). The 11/02 study: 7 of 12 stop-outs were 0-1.5 % stops that traded back over the entry within the
    hour; a 3 % floor with breakeven at +3 % had the smallest loss in both halves of the replay. The risk limit then
    sizes the position smaller."""
    pct = float(getattr(settings, 'min_stop_pct', 0) or 0)
    buy, stop = num(row.get('Buy_Start')), num(row.get('Stop_Exit'))
    if pct <= 0 or buy is None or stop is None or buy <= 0 or (buy - stop) / buy * 100 >= pct - 1e-9:
        return row
    return {**row, 'Stop_Exit': px(buy * (1 - pct / 100))}


def _no_twins(intents: list, resting: set = frozenset()) -> list:
    """No two orders of the same side, type, price and quantity: Webull refuses the second as a duplicate
    (OPENAPI_ORDER_RISK_RULE_DUPLICATE_ORDER_CHECK, 11/02 INO's second target). A twin moves one tick away from the
    market: a sell limit up, a sell stop down, a buy down. resting: the same keys of the orders already working."""
    seen, out = set(resting), []
    for i in intents:
        while True:
            key = (i.ticker, i.side, i.order_type, i.limit_price, i.stop_price, i.quantity)
            if key not in seen:
                break
            down = -1 if i.side == 'BUY' or i.order_type == 'STOP_LOSS' else 1
            if i.order_type == 'STOP_LOSS':
                i = dataclasses.replace(i, stop_price=px(i.stop_price + down * tick(i.stop_price)))
            else:
                i = dataclasses.replace(i, limit_price=px(i.limit_price + down * tick(i.limit_price)))
            log.info("%s: %s %s moved a tick: it would twin an order of this batch", i.ticker, i.leg, i.order_type)
        seen.add(key)
        out.append(i)
    return out


ENTRY_TYPES = ('plan_limit', 'candle', 'china_timing', 'quota_forced', 'runner_hod', 'list_runner_hod', 'runner_pullback', 'list_runner_wide', 'news_play',
               'news_slot', 'surge_slot', 'news_pick', 'low_bounce', 'confirm_break')


def entry_type(row: dict, play=False, news=False, slot=None) -> str:
    """How an entry was made (the entry_levels line's entry_type; the night trader writes 'night_news' and the manual
    ledger is 'manual'), for the per-type scorecards:
      runner_hod        a runner's high-of-day break (the runner plan: movers / the news runner detector)
      list_runner_hod   a list row up list_runner_min_gain_pct+ bought on its high-of-day break (pre-market, or carried)
      runner_pullback   a runner bought on its pullback (runner_entry 'pullback', the share ladder)
      list_runner_wide  a list runner in the first hour, the list's dip level with the wider stop
      news_play         the news book's play (news_book)
      news_slot / surge_slot   a news / surge slot entry (news_slots)
      news_pick         an explode / up_lot news pick on the list, bought at its level
      low_bounce        a premium name's session-low bounce (low_bounce on, broker/low_bounce.py)
      confirm_break     a list row that ran over its Buy_Start, bought on a pullback-high break (confirm_entry on)
      plan_limit        the list's own buy level (the pullback limit at Buy_Start): everything else"""
    state = str(row.get('Entry_State') or '')
    if row.get('Model') == candles_mod.CANDLE:
        return 'candle'
    if row.get('Model') == china_mod.CHINA:
        return china_mod.CHINA
    if row.get('Model') == bounce_mod.LOW_BOUNCE:
        return bounce_mod.LOW_BOUNCE
    if row.get('Model') == RUNNER_HOD:
        return 'list_runner_hod' if state.startswith('List runner') else 'runner_hod'
    if row.get('Model') == runner.CONFIRM_BREAK:
        return 'confirm_break'
    if row.get('Runner_Gain_Pct') is not None:
        return 'runner_pullback'
    if play:
        return 'news_play'
    if slot:
        return 'surge_slot' if (slot or {}).get('slot') == 'surge' else 'news_slot'
    if '(list runner:' in state:
        return 'list_runner_wide'
    return 'news_pick' if news else 'plan_limit'


def entry_types(records: list) -> dict:
    """{ticker: entry_type} of a day's ledger records: the entry_levels line's entry_type, else (ledgers before the
    field, from 10/26) the same rule from what those lines carry: model runner_hod (a 'List runner' Entry_State in
    the entry_mode reads: list_runner_hod), Entry_State 'Runner pullback', a news_entry line (book 'news': news_play,
    else news_pick; a night ledger's news_entry: night_news), a slot_entry line (surge / news slot), a '(list runner:'
    Entry_State; else plan_limit. The manual ledger (manual.jsonl) is all 'manual'. The
    last entry of a ticker wins (a re-entry is a new round trip of the same type in practice)."""
    state, news, slot, out = {}, {}, {}, {}
    for r in records:
        ev, t = r.get('event'), r.get('ticker')
        if ev == 'entry_mode':
            state[t] = str((r.get('reads') or {}).get('Entry_State') or '')
        elif ev == 'news_entry':
            if r.get('night') or r.get('entry_type') == 'night_news':
                out[t] = 'night_news'           # the night ledger: its entries are these lines
                continue
            news[t] = 'news_play' if r.get('book') == 'news' else 'news_pick'
        elif ev == 'slot_entry':
            slot[t] = 'surge_slot' if r.get('slot') == 'surge' else 'news_slot'
        elif ev == 'entry_levels':
            if r.get('entry_type'):
                out[t] = r['entry_type']
                continue
            st = state.get(t, '')
            if r.get('model') == candles_mod.CANDLE:
                out[t] = 'candle'
            elif r.get('model') == china_mod.CHINA:
                out[t] = china_mod.CHINA
            elif r.get('model') == RUNNER_HOD or (r.get('levels') or {}).get('Model') == RUNNER_HOD:
                out[t] = 'list_runner_hod' if st.startswith('List runner') else 'runner_hod'
            elif st.startswith('Runner pullback'):
                out[t] = 'runner_pullback'
            elif t in slot:
                out[t] = slot[t]
            elif t in news:
                out[t] = news[t]
            elif '(list runner:' in st:
                out[t] = 'list_runner_wide'
            else:
                out[t] = 'plan_limit'
    return out


def _tox(row: dict) -> dict:
    """The ledger fields of a row's toxicity score (toxicity.py), none when it is 0 or unknown."""
    tox = row.get('Toxicity')
    out = {'toxicity': tox, 'toxicity_reasons': row.get('Toxicity_Reasons') or ''} if tox else {}
    if row.get('Session_Only'):
        out['session_only'] = row['Session_Only']       # tox_flags: sold before its session ends
    return out


def _pattern_use(item: dict) -> str:
    """'entry' or 'exit': the allowlist row's use, else by direction (a long pattern is an entry)."""
    use = str(item.get('use') or (item.get('edge') or {}).get('use') or '').lower()
    return use if use in ('entry', 'exit') else ('entry' if item.get('direction') == 'long' else 'exit')


def _reads(row: dict) -> dict:
    return {k: (None if (isinstance(v, float) and v != v) else v) for k, v in row.items() if k in READ_KEYS}


def eastern_now() -> datetime.datetime:
    """Naive US Eastern time, whatever the machine's time zone."""
    from zoneinfo import ZoneInfo
    return datetime.datetime.now(ZoneInfo('America/New_York')).replace(tzinfo=None)


def _cash_line(cash: dict) -> str:
    """settled / unsettled cash for the cycle summary (the broker's unsettled when it reports it)."""
    unsettled = cash['unsettled'] if cash['unsettled'] is not None else cash['sold_today']
    settled = f"{cash['settled']:.2f}" if cash['settled'] is not None else 'n/a'
    return f"cash settled {settled}, unsettled {unsettled:.2f}, spendable {cash['spendable']:.2f}"

