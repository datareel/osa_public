# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
OSA news process manager: the one background process that reads every news API of the stack on its own
cadence and keeps the news database current for SIP, TAM and FAM.

Each loop (1 s) it beats its heartbeat, reads its commands and, for every API that can be read (implemented,
enabled, keys present), starts a poll when one is due: at most one poll per API at a time, on a pool of
`workers` threads, each request within the API's rate limit. Polls are due every poll_sec 4:00-20:00 ET on
weekdays (the fast window) and every slow_poll_sec overnight and on weekends; a failing API waits twice as long
after each failure (up to error_backoff_max_sec). Finished polls are written to the store here, by this one
thread.

Per-symbol and batch APIs poll the watched symbols (watch.py): a symbol is due for an API when that API last
polled it poll_sec x its tier factor ago; the most overdue for its own tier goes first (never polled = most
overdue, then the urgent tiers), up to the API's max_symbols a poll, so a busy tier never starves the others. Google News only gets symbols with no item for only_uncovered_hours. Tickers that
market-wide feeds (SEC filings, press wires, halts) name join the watch list for named_keep_hours.

Like the SIP, SIP trader and regression managers (osa_sip/manager.py): manager.lock, state.json,
history.jsonl, control/, heartbeat, a supervisor that restarts it, cron @reboot + every-minute `ensure`, and the
DRCM node gate (automate/drtrade_node_gate.sh) asked every gate_check_sec:
a refusing node polls nothing. Files under $OSAvar/osa_news_manager; $OSAetc/osa_news_manager/config.json (else the old one in
$OSAvar/osa_news_manager) overrides DEFAULT_CONFIG.
$OSA_DATA/news/watch.json is the watch list with each symbol's last poll (what reader.Coverage reads).
"""

from __future__ import annotations

import argparse
import concurrent.futures
import copy
import datetime
import json
import logging
import logging.handlers
import os
import re
import signal
import subprocess
import socket
import sys
import time

from . import apis as stack
from . import hot as hotlist
from . import paths, watch
from .items import parse_iso, utc_now
from .reader import news_for
from .store import Store, write_json as write_compact

_PYTHON = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if os.path.join(_PYTHON, 'osa_sip') not in sys.path:
    sys.path.insert(0, os.path.join(_PYTHON, 'osa_sip'))
from osa_sip import manager as sipm  # noqa: E402
from osa_sip import hot_reload  # noqa: E402

log = logging.getLogger('osa_news.manager')

DEFAULT_CONFIG = {
    'fast_days': [0, 1, 2, 3, 4],       # weekdays of the fast window (0 = Monday)
    'holidays': [],                     # market holidays ('YYYY-MM-DD'), besides the SIP manager's list
    'queue_days': 5,                    # hot items read while the market was closed this many days back are
                                        # queued for the next 4:00 open (a fresh instant check, then fresh)
    'queue_enabled': True,              # off: closed-market hot items are never made fresh at the open
    'queue_ratings': ['explode', 'up_lot', 'down_lot', 'dumped'],   # the ratings (after the open's check) a
                                        # requeued item must have to count as fresh; the rest are dropped
    'queue_open_at': '03:58',
    'queue_pass_budget_sec': 60,        # a queue pass checks at most this long a tick (the heartbeat beats on), then
                                        # the next tick resumes with the rest (well under hang_sec)
    'queue_night': True,                # 20:00 on the nights from Sunday to Thursday, while overnight trading is on
                                        # (night_poll): the queue's items are checked and made fresh for the night
                                        # session too (the open's pass then makes them fresh from 4:00 again)
    # News 24x7: on weekends, holidays and overnight (outside the fast window and the night session) these APIs poll
    # at least every closed_poll_sec (never faster than their own poll_sec, nor their rate limits)
    'closed_poll_apis': ['finviz', 'benzinga', 'alpaca', 'sec', 'wires', 'yahoo', 'nasdaq'],
    'closed_poll_sec': 300,
    # A check made without bars of the session (the market closed: a stale quote) is 'provisional'; in the fast
    # window the provisional entries still fresh are checked again every provisional_recheck_sec, at most
    # provisional_max a pass, until a check has the session's bars
    'provisional_recheck_sec': 300,
    'provisional_max': 20,           # the queue's checks start this early on a trading day, so the hot list is
                                        # written before SIP's 4:00:00 run reads it; the items count as fresh
                                        # from fast_from (4:00:00), not before. A second pass at fast_from takes
                                        # what came in between (and asks SIP for a run when it finds any)
    'fast_from': '04:00',               # US Eastern
    'fast_to': '20:00',
    # Overnight trading (the SIP trader's news_overnight, Webull's 20:00-04:00 session on Sunday-Thursday nights)
    # needs fresh news at night: then the overnight polls run at poll_sec too. auto = when the paper trade
    # settings ($OSA_DATA/trading/trade_settings_paper.json) have news_overnight; true / false
    'night_poll': 'auto',
    'apis': [],                         # the APIs to poll ([] = every one that can be read)
    'workers': 6,                       # polls at once (threads)
    'watch_refresh_sec': 300,           # re-read the watch list from the OSA files
    'watch_write_sec': 30,              # write watch.json (each symbol's last poll) at most this often
    'named_keep_hours': 24,             # tickers named by market-wide feeds stay watched this long
    'max_named': 400,
    'job_timeout_sec': 900,             # a poll running longer is reported stuck (its thread is left)
    'stop_grace_sec': 20,               # on stop, running polls get this long to end (then they are left)
    'check': True,                      # the instant check of each new hot item (check.py)
    'check_quote': True,                # the check asks for one quote (today's 1 minute bars)
    # A checked explode / up_lot item in the fast window wakes the SIP trader manager (news/hot/trader_wake,
    # which it watches like a new SIP list) and asks the SIP manager for a run now (so the hot pick is listed),
    # at most once every wake_gap_sec
    'wake_trader': True,
    'wake_sip': True,
    'wake_gap_sec': 300,
    # Streaming news (stream.py): Alpaca's real-time news WebSocket, every symbol, items stored the second they
    # arrive. auto = when the alpaca API has its keys; true / false. One connection per account: only on the node
    # the node gate allows.
    'stream_alpaca': 'auto',
    # The OSA realtime object database (cpp/bin/osa_ingest --follow, DataReel 7): the news manager keeps it running
    # beside itself (restarted after ingest_restart_sec if it stops). auto = when the binary is there; true / false
    'ingest': 'auto',
    'ingest_restart_sec': 10,           # restart backoff: from this, doubling after each quick exit or failed start ...
    'ingest_restart_max_sec': 600,      # ... up to this; back to ingest_restart_sec after ingest_stable_sec of uptime
    'ingest_stable_sec': 600,
    'ingest_journal': True,             # DataReel: commit through the write-ahead journal (false: --no-journal, an
                                        # fdatasync of the files at each commit instead)
    'ingest_backend': 'datareel',       # the object database's store: datareel (events.gxd + .btx) or sqlite
                                        # (events.sqlite); switching remakes the followed days from the JSONL
    'ingest_ship_log': '',              # 11/10/2026: the gxrepl set root osa_ingest's journal commits also go to
                                        # (--ship-log, e.g. ${OSAvar}/osa_monitor/realtime); '' = off. A change restarts it
    'ingest_ship_log_derived': 'by_*.btx',   # 11/10/2026 (r4): with the ship log on, those indexes are not shipped
                                        # (--ship-log-derived; the gxrepl copy rebuilds them); '' ships them all
    'ingest_ship_objects': False,       # 11/15/2026: with the ship log on, object notes in each commit (--ship-objects;
                                        # the copy keeps by_*.btx object by object, derived_apply = incremental)
    # The news object database writer (cpp/bin/osa_news_db --follow, docs/design/osa_news_oodb.md): kept running
    # beside osa_ingest at nice news_db_nice, restarted with the same backoff, and killed and restarted when its
    # heartbeat (<OSAvar>/osa_news_db/oodb/writer.json) is older than news_db_hang_sec. Its first start reads every open
    # store day (90 days back; ~15 minutes the first time, beating all along). false = off.
    'news_db_enabled': True,
    'news_db_nice': 10,
    'news_db_restart_sec': 30,                # 11/13 vet: 30 s doubling to 600 s (an exit 4 loop: osa_news_db_alert.py)
    'news_db_restart_max_sec': 600,
    'news_db_stable_sec': 600,
    'news_db_hang_sec': 900,
    'runner_detector': True,            # the news runner detector (runners.py) every runner_sec in the fast window
    'runner_sec': 60,
    'error_backoff_max_sec': 1800,
    'keep_days': 90,                    # by_symbol index days (SIP reads 7, TAM / FAM more)
    'max_per_symbol': 400,
    'index_max_symbols': 0,             # 12/04/2026: items naming more symbols go only under their subjects (0 = off)
    'merge_batch_min': 5,               # a merge that only adds symbols is written at most once per this many minutes
                                        # per item (store.py merge_batch_sec); 0 = every merge at once
    'store_stale_sec': 1800,            # proc_check: no new item this long in the regular session = FAIL
    'gate': 'auto',                     # the DRCM node gate (as in the SIP managers); '' = never asked
    'gate_timeout_sec': 25,
    'gate_check_sec': 60,
    'hang_sec': 180,
    'supervisor_grace_sec': 60,
}


def load_config(path=None) -> dict:
    config = copy.deepcopy(DEFAULT_CONFIG)
    if path and os.path.exists(path):
        with open(path, encoding='utf-8') as handle:
            data = json.load(handle)
        unknown = sorted(set(data) - set(config))
        if unknown:
            raise ValueError(f"unknown settings: {', '.join(unknown)}")
        config.update(data)
    return config


def short_host() -> str:
    return socket.gethostname().split('.')[0]


def eastern(ts: float) -> datetime.datetime:
    from .items import _et
    return datetime.datetime.fromtimestamp(ts, _et())


def holidays(config) -> set:
    """The news manager's holidays and the SIP manager's ($OSAetc/osa_sip_manager/config.json, else the old
    $OSAvar one), cached."""
    key = '_holidays'
    if key not in config:
        days = set(config.get('holidays') or [])
        try:
            from .config_paths import state_config
            with open(state_config(os.path.join(paths.var_dir(), 'osa_sip_manager')), encoding='utf-8') as handle:
                days |= set(json.load(handle).get('holidays') or [])
        except (OSError, ValueError):
            pass
        config[key] = days
    return config[key]


def trading_day(config, ts: float) -> bool:
    t = eastern(ts)
    return t.weekday() in config['fast_days'] and t.strftime('%Y-%m-%d') not in holidays(config)


def early_closes(config) -> dict:
    """The early closes ({'YYYY-MM-DD': close minute}): the SIP manager's config.json early_closes over the built-in
    NYSE half days (osa_sip market_calendar), cached in the config as the holidays are (PROD Calendar::early_closes)."""
    key = '_early_closes'
    if key not in config:
        from osa_sip import market_calendar
        config[key] = market_calendar.early_closes_from(paths.var_dir())
    return config[key]


def fast_to(config, ts: float) -> str:
    """fast_to as it applies on the day of ts: on an early close day it moves back with the close as the SIP
    schedule does (market_calendar.shift_hhmm: 20:00 -> 17:00 on a 13:00 close, the end of that day's after hours)."""
    from osa_sip import market_calendar
    to = config['fast_to']
    close = market_calendar.close_minute(eastern(ts).date(), early_closes(config))
    return market_calendar.shift_hhmm(to, close) if close < market_calendar.REGULAR_CLOSE else to


def in_fast_window(config, ts: float) -> bool:
    """fast_from to fast_to (04:00-20:00) on a trading day; fast_to moves back on an early close day (PROD
    Calendar::in_fast_window). The wake and content check windows follow it."""
    t = eastern(ts)
    if not trading_day(config, ts):
        return False
    hm = t.strftime('%H:%M')
    return config['fast_from'] <= hm < fast_to(config, ts)


def in_night(config, ts: float) -> bool:
    """Webull's overnight session: 20:00-04:00 ET on the nights from Sunday to Thursday, the morning after a
    trading day (broker/night_hours.py in osa_sip)."""
    t = eastern(ts)
    evening = t if t.hour >= 20 else t - datetime.timedelta(days=1)
    if not (t.hour >= 20 or t.hour < 4) or evening.weekday() not in (6, 0, 1, 2, 3):
        return False
    return (evening + datetime.timedelta(days=1)).strftime('%Y-%m-%d') not in holidays(config)


def night_poll(config, data=None) -> bool:
    v = config.get('night_poll', 'auto')
    if v is True or v is False:
        return v
    # re-read when the trading profile changes (its mtime; a 300 s timer before 11/03, osa_sip/hot_reload.py); an
    # unreadable file keeps the last answer
    key = '_night_poll'
    path = os.path.join(data or paths.data_dir(), 'trading', 'trade_settings_paper.json')
    sig = (path, hot_reload.stat_sig(path))
    cached = config.get(key)
    if cached and cached[0] == sig:
        return cached[1]
    on = cached[1] if cached else False
    try:
        with open(path, encoding='utf-8') as handle:
            on = bool(json.load(handle).get('news_overnight'))
    except (OSError, ValueError, AttributeError):
        if sig[1] is None:
            on = False
    config[key] = (sig, on)
    return on


def poll_fast(config, ts: float, data=None) -> bool:
    """Poll at poll_sec now: the fast window, or the overnight session while overnight trading is on."""
    return in_fast_window(config, ts) or (in_night(config, ts) and night_poll(config, data))


def interval(api, fast: bool, config=None) -> float:
    """Seconds between polls: poll_sec in the fast window (and the night session), else slow_poll_sec; the
    closed-market pace (closed_poll_apis, closed_poll_sec: weekends, holidays, overnight) caps the slow one."""
    s = api.settings
    if fast:
        return float(s.get('poll_sec') or 300)
    slow = float(s.get('slow_poll_sec') or s.get('poll_sec') or 300)
    if config and getattr(api, 'NAME', None) in (config.get('closed_poll_apis') or ()):
        return min(slow, max(float(s.get('poll_sec') or 0), float(config.get('closed_poll_sec') or slow)))
    return slow


def run_poll(api, symbols, since):
    """A poll, on a worker thread: (Result or None, error text)."""
    try:
        return api.fetch(symbols, since), ''
    except Exception as error:          # noqa: BLE001 - reported in the API's state
        return None, api.redact(f"{type(error).__name__}: {error}")


class NewsManager:
    def __init__(self, files, config_path=None, data=None, clock=time.time, repo=None, gate_runner=None,
                 api_factory=None, executor=None, store=None):
        self.files = files
        self.config_path = config_path or files.config
        self.config = load_config(self.config_path)
        self.data = data or paths.data_dir()
        self.repo = repo or os.environ.get('OSA_PUBLIC_REPO') or os.path.expanduser('~/git/osa_public')
        self.clock = clock
        self.api_factory = api_factory or (lambda name: stack.get(name, data=self.data))
        self.gate_runner = gate_runner or (lambda argv: sipm.run_gate(argv, self.config['gate_timeout_sec']))
        self.gate = dict(sipm.GATE_UNASKED)
        self.store = store or Store(paths.news_root(self.data), self.config['keep_days'], self.config['max_per_symbol'])
        self.store.index_max_symbols = int(self.config.get('index_max_symbols', 0) or 0)
        if getattr(self.store, 'progress', 0) is None:
            # 11/23/2026: one add (or its wait for store/.lock) beats the heartbeat, at most once a second: a big
            # poll's add took minutes on a loaded box and the supervisor killed the manager as hung
            last = [0.0]

            def _store_beat():
                t = time.time()
                if t - last[0] >= 1.0:
                    last[0] = t
                    sipm.beat(self.files)
            self.store.progress = _store_beat
        self._set_merge_batch()
        self.store_day = None               # the Eastern day of the last tick (a rollover flushes the held merges)
        self.executor = executor
        self.host = short_host()
        self.started = clock()
        self.last_store_write = self.started    # the last poll / stream batch that stored a new or merged item
        self.runs = []                  # (time, api, ok) of the polls, for the content health check
        self.next_content = 0.0
        self.content_logged = ''        # the last NEWS CONTENT PROBLEM logged, digits removed
        self.content_state = {}
        self.lock_handle = None
        self.stop_requested = False
        self.paused = False
        self.active, self.reason = True, 'starting'
        self.apis = {}                  # name -> api
        self.st = {}                    # name -> its state (state.json 'apis')
        self.running = {}               # name -> {'future', 'start', 'symbols'}
        self.polled = {}                # name -> {symbol: unix time it was last polled}
        self.named = {}                 # symbol -> unix time a market-wide feed named it
        self.watch = {}
        self.next_watch = 0.0
        self.next_watch_write = 0.0
        self.store_stats = {}
        self.next_stats = 0.0
        self.hot = hotlist.HotList(self.data)
        self.hot_today = {'day': '', 'count': 0, 'last': None}
        self.checking = {}              # hot entry key -> {'future', 'start', 'entry'}
        self.checker = None
        self.last_wake = 0.0
        self.deferred_wake = None       # a wake inside the wake gap (the newest), sent when the gap ends
        self.runner_job = None
        self.next_runner = 0.0
        self.runner_last = {}
        self.opened_day = None          # the trading day whose 4:00 open requeued the closed-market hot items
        self.queue_passes = set()       # (day, 'early' | 'open'): the queue passes done (open_queue)
        self.stream = None              # the Alpaca news stream (stream.py), while it is wanted
        # hot reload (osa_sip/hot_reload.py): the config and news/hot/settings.json are re-read on the next tick after
        # a change (mtime check); a bad file keeps the last good one
        self.config_watch = hot_reload.Watcher('news_manager_config', self.config_path, load_config,
                                               self._apply_config, 'news_manager', self.data, current=self.config,
                                               logger=log)
        self.hot_watch = hot_reload.Watcher('news_hot_settings', os.path.join(hotlist.hot_dir(self.data),
                                                                              'settings.json'),
                                            self._load_hot_settings, self._apply_hot_settings, 'news_manager',
                                            self.data, current=self.hot.settings, logger=log)
        self.stream_today = {'day': '', 'items': 0, 'new': 0, 'lag_sec': None}
        self.stream_factory = None      # the tests' stream
        self.ingest = None              # the osa_ingest --follow child (subprocess.Popen)
        self.ingest_state = {'running': False, 'pid': None, 'started': None, 'restarts': 0, 'last_exit': None}
        self.ingest_next = 0.0
        self.ingest_backoff = None      # the next restart delay (seconds)
        self.ingest_launcher = None     # the tests' launcher
        self.news_db = None             # the osa_news_db --follow child
        self.news_db_state = {'running': False, 'pid': None, 'started': None, 'restarts': 0, 'last_exit': None,
                              'hangs': 0}
        self.news_db_next = 0.0
        self.news_db_backoff = None
        self.news_db_launcher = None    # the tests' launcher
        self.load_apis()

    def acquire(self) -> bool:
        self.files.create()
        self.lock_handle = sipm.take_lock(self.files.lock)
        return self.lock_handle is not None

    # ---- APIs ----
    def load_apis(self) -> None:
        """(Re)builds every API with its settings file, keeping each one's schedule."""
        names = self.config['apis'] or list(stack.NEWS_API_NAMES)
        apis = {}
        for name in names:
            try:
                apis[name] = self.api_factory(name)
            except Exception as error:      # noqa: BLE001 - a bad name or module: reported, the rest run
                log.error("news API %s: %s", name, error)
                continue
            st = self.st.setdefault(name, {'next_due': 0.0, 'failures': 0, 'polls_today': 0, 'items_today': 0,
                                           'new_today': 0, 'errors_today': 0, 'day': ''})
            st['available'] = apis[name].available() or 'yes'
            st['kind'] = apis[name].KIND
            st['poll_sec'] = apis[name].settings.get('poll_sec')
            st['slow_poll_sec'] = apis[name].settings.get('slow_poll_sec')
            st['title'] = apis[name].TITLE
            self.polled.setdefault(name, {})
        self.apis = apis

    # ---- watch list ----
    def refresh_watch(self, now: float) -> None:
        cutoff = now - self.config['named_keep_hours'] * 3600
        self.named = dict(sorted(((s, t) for s, t in self.named.items() if t >= cutoff), key=lambda x: -x[1])
                          [:self.config['max_named']])
        try:
            hot = [e['symbol'] for e in hotlist.read_hot(self.data, max_age_min=self.hot.settings['keep_hours'] * 60)]
            self.watch = watch.build(self.data, eastern(now).replace(tzinfo=None), self.named, hot)
        except Exception:                   # noqa: BLE001 - keep the last list
            log.exception("watch list not read")
        self.next_watch = now + self.config['watch_refresh_sec']

    def write_watch(self, now: float) -> None:
        out = {}
        for s, rec in self.watch.items():
            last = max((p.get(s, 0) for p in self.polled.values()), default=0)
            out[s] = {'tier': rec['tier'], 'sources': rec['sources'], 'polled': last or None}
        try:
            os.makedirs(paths.news_root(self.data), exist_ok=True)
            write_compact(os.path.join(paths.news_root(self.data), 'watch.json'),
                          {'updated': now, 'host': self.host, 'symbols': out})
        except OSError as error:
            log.warning("watch.json not written: %s", error)
        self.next_watch_write = now + self.config['watch_write_sec']

    def due_symbols(self, name: str, api, now: float, fast: bool) -> list:
        every = interval(api, fast, self.config)
        polled = self.polled[name]
        uncovered_h = api.settings.get('only_uncovered_hours')
        due = []
        for s, rec in self.watch.items():
            wait = now - polled.get(s, 0)
            need = every * watch.TIER_FACTOR.get(rec['tier'], 4)
            if wait < need:
                continue
            due.append((-wait / need, rec['tier'], s))     # the most overdue for its own tier first
        due.sort()
        out = []
        limit = int(api.settings.get('max_symbols') or 50)
        for _, _, s in due:
            if uncovered_h and news_for(s, days=float(uncovered_h) / 24.0, data=self.data, limit=1):
                polled[s] = now             # covered by the others: not asked this round
                continue
            out.append(s)
            if len(out) >= limit:
                break
        return out

    # ---- polls ----
    def launch_due(self, now: float) -> None:
        fast = poll_fast(self.config, now, self.data)
        for name, api in self.apis.items():
            st = self.st[name]
            if name in self.running or now < st['next_due']:
                continue
            why = api.available()
            st['available'] = why or 'yes'
            if why:
                st['next_due'] = now + 300          # check again (a key or setting may be added)
                continue
            symbols = []
            if api.KIND != 'market_wide':
                symbols = self.due_symbols(name, api, now, fast)
                if not symbols:
                    st['next_due'] = now + min(60.0, interval(api, fast, self.config))
                    continue
            since = utc_now() - datetime.timedelta(hours=float(api.settings.get('lookback_hours') or 72))
            if st.get('last_success'):
                last = datetime.datetime.fromtimestamp(st['last_success'], datetime.timezone.utc)
                since = max(since, last - datetime.timedelta(hours=2)) if api.KIND == 'market_wide' else since
            future = self.executor.submit(run_poll, api, symbols, since)
            self.running[name] = {'future': future, 'start': now, 'symbols': symbols}
            st['last_start'] = now
            st['next_due'] = now + interval(api, fast, self.config)

    def reap(self, now: float) -> None:
        for name, job in list(self.running.items()):
            st = self.st[name]
            if not job['future'].done():
                if now - job['start'] > self.config['job_timeout_sec'] and not job.get('stuck'):
                    job['stuck'] = True
                    st['last_error'] = f"poll running {now - job['start']:.0f}s: stuck"
                    st['last_error_time'] = now
                    log.error("%s: poll stuck for %.0fs", name, now - job['start'])
                continue
            del self.running[name]
            res, error = job['future'].result()
            self.finish(name, job, res, error, now)

    def finish(self, name, job, res, error, now) -> None:
        st = self.st[name]
        api = self.apis.get(name)
        day = eastern(now).strftime('%Y-%m-%d')
        if st.get('day') != day:
            st.update(day=day, polls_today=0, items_today=0, new_today=0, errors_today=0)
        st['polls_today'] += 1
        st['last_end'] = now
        st['last_duration'] = round(now - job['start'], 1)
        rec = {'api': name, 'start': job['start'], 'end': now, 'duration': st['last_duration'],
               'symbols': len(job['symbols'])}
        if res is None:
            st['failures'] = st.get('failures', 0) + 1
            st['errors_today'] += 1
            st['last_error'], st['last_error_time'] = error, now
            fast = poll_fast(self.config, now, self.data)
            back = min(interval(api, fast, self.config) * (2 ** st['failures']),
                       max(self.config['error_backoff_max_sec'], interval(api, fast, self.config)))
            st['next_due'] = job['start'] + back
            rec.update(result='error', error=error)
            log.warning("%s: poll failed (%d in a row, next in %.0fs): %s", name, st['failures'], back, error)
            self.runs.append((now, name, False))
        else:
            stats = {'new': 0, 'merged': 0, 'symbols': set(), 'items': []}
            try:
                stats = self.store.add(res.items)
            except OSError as e:
                log.error("%s: items not stored: %s", name, e)
            self.add_hot(stats['items'], now)
            if stats['new'] + stats['merged'] > 0:
                self.last_store_write = now
            self.runs.append((now, name, True))
            for s in job['symbols']:
                self.polled[name][s] = now
            if api is not None and api.KIND == 'market_wide':
                for item in res.items:
                    for s in item.get('symbols') or []:
                        if s not in self.watch and (parse_iso(item['time']) or utc_now()).timestamp() > now - 86400:
                            self.named[s] = now
            st['failures'] = 0
            st['last_success'] = now
            st['last_items'], st['last_new'], st['last_merged'] = len(res.items), stats['new'], stats['merged']
            st['items_today'] += len(res.items)
            st['new_today'] += stats['new']
            st['last_requests'] = res.requests
            st['last_partial_errors'] = [f"{w}: {e}"[:200] for w, e in res.errors[:5]]
            if res.errors:
                st['errors_today'] += 1
            rec.update(result='ok', items=len(res.items), new=stats['new'], merged=stats['merged'],
                       requests=res.requests, errors=len(res.errors))
            log.info("%s: %d symbols, %d requests, %d items (%d new, %d merged), %d errors, %.1fs", name,
                     len(job['symbols']), res.requests, len(res.items), stats['new'], stats['merged'],
                     len(res.errors), st['last_duration'])
        sipm.append_history(self.files.history, rec, keep=5000)

    # ---- the news stream ----
    def stream_wanted(self) -> bool:
        v = self.config.get('stream_alpaca', 'auto')
        if v is False or not self.active or self.stop_requested:
            return False
        api = self.apis.get('alpaca')
        if api is None:                     # the keys live with the alpaca API: no API, no stream
            return False
        return v is True or api.available() in ('', 'yes', None)

    # ---- the object database writer (cpp/bin/osa_ingest) ----
    def ingest_binary(self) -> str:
        return os.path.join(self.repo, 'cpp', 'bin', 'osa_ingest')

    def ingest_wanted(self) -> bool:
        v = self.config.get('ingest', 'auto')
        if v is False or self.stop_requested:
            return False
        return v is True or os.access(self.ingest_binary(), os.X_OK)

    def ingest_ship_root(self) -> str:
        """11/10/2026: ingest_ship_log, checked the same way as the C++ manager: a string that (after ${NAME}, an unset
        one empty, and a leading ~) is exactly osa_ingest's realtime root (<OSAvar or data/var>/osa_monitor/realtime),
        or empty. Anything else is refused once per value with a warning, and osa_ingest runs without the ship log."""
        raw = self.config.get('ingest_ship_log', '')
        if isinstance(raw, str) and raw == '':
            return ''
        var = os.environ.get('OSAvar') or os.path.join(self.data, 'var')
        want = os.path.normpath(os.path.join(var, 'osa_monitor', 'realtime'))
        if isinstance(raw, str):
            got = re.sub(r'\$\{([A-Za-z_][A-Za-z0-9_]*)\}', lambda m: os.environ.get(m.group(1), ''), raw)
            if got == '~' or got.startswith('~/'):
                got = os.path.expanduser('~') + got[1:]
            if os.path.normpath(got) == want:
                return want
        shown = raw if isinstance(raw, str) else json.dumps(raw)
        if shown != getattr(self, '_ship_refused', None):
            log.warning("ingest_ship_log %s refused: it must be empty or the realtime root %s; osa_ingest runs "
                        "without the ship log", shown, want)
            self._ship_refused = shown
        return ''

    def ingest_ship_derived(self) -> str:
        """11/10/2026 (r4 review): ingest_ship_log_derived (default 'by_*.btx'), checked as in the C++ manager: one
        file-name glob ([A-Za-z0-9_.*?-]) or empty; anything else is refused once per value and every index ships."""
        raw = self.config.get('ingest_ship_log_derived', 'by_*.btx')
        if isinstance(raw, str) and re.fullmatch(r'[A-Za-z0-9_.*?-]*', raw):
            return raw
        shown = raw if isinstance(raw, str) else json.dumps(raw)
        if shown != getattr(self, '_derived_refused', None):
            log.warning("ingest_ship_log_derived %s refused: it must be one file-name glob (like by_*.btx) or empty; "
                        "every index is shipped", shown)
            self._derived_refused = shown
        return ''

    def tick_ingest(self, now: float) -> None:
        """Keep `osa_ingest --follow` running while it is wanted; it follows the news files on its own."""
        if self.ingest is not None and self.ingest.poll() is not None:
            rc = self.ingest.returncode
            up = now - float(self.ingest_state.get('started') or now)
            if up >= float(self.config['ingest_stable_sec']):
                self.ingest_backoff = None          # it ran long enough: a fresh failure starts the backoff over
            delay = self.next_ingest_delay()
            log.warning("osa_ingest exited (%s) after %.0fs: restart in %.0fs", rc, up, delay)
            self.ingest_state.update(running=False, pid=None, last_exit=rc, last_exit_time=now, next_start=now + delay)
            self.ingest = None
            self.ingest_next = now + delay
        if not self.ingest_wanted():
            self.stop_ingest()
            return
        backend = str(self.config.get('ingest_backend') or 'datareel')
        if self.ingest is not None and self.ingest_state.get('backend') not in (None, backend):
            log.info("osa_ingest: backend %s -> %s (reload): restarting it", self.ingest_state.get('backend'), backend)
            self.stop_ingest()
        ship = self.ingest_ship_root()
        derived = self.ingest_ship_derived() if ship else ''
        objects = bool(ship) and self.config.get('ingest_ship_objects', False) is True
        if self.ingest is not None and self.ingest_state.get('ship_log', '') != ship:
            log.info("osa_ingest: ship log %r -> %r (reload): restarting it", self.ingest_state.get('ship_log', ''), ship)
            self.stop_ingest()
        if self.ingest is not None and self.ingest_state.get('ship_log_derived', '') != derived:
            log.info("osa_ingest: ship log derived %r -> %r (reload): restarting it",
                     self.ingest_state.get('ship_log_derived', ''), derived)
            self.stop_ingest()
        if self.ingest is not None and bool(self.ingest_state.get('ship_objects', False)) != objects:
            log.info("osa_ingest: ship objects %s -> %s (reload): restarting it",
                     'on' if self.ingest_state.get('ship_objects') else 'off', 'on' if objects else 'off')
            self.stop_ingest()
        if self.ingest is None and now >= self.ingest_next:
            argv = [self.ingest_binary(), '--follow', '--backend', backend, '--data', self.data]
            if self.config.get('ingest_journal', True) is False:
                argv.append('--no-journal')
            var = os.environ.get('OSAvar')
            if var:
                argv += ['--var', var]
            if ship:
                argv += ['--ship-log', ship]
            if ship and derived:
                argv += ['--ship-log-derived', derived]
            if objects:
                argv.append('--ship-objects')
            try:
                if self.ingest_launcher is not None:
                    self.ingest = self.ingest_launcher(argv)
                else:
                    log_dir = os.environ.get('OSAlogs') or os.path.join(self.data, 'logs')
                    os.makedirs(log_dir, exist_ok=True)
                    with open(os.path.join(log_dir, 'osa_ingest.log'), 'a') as out:
                        self.ingest = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=out, stderr=out,
                                                       start_new_session=True)
                    sipm.register_child(self.ingest.pid, self.ingest.pid, 'osa_ingest')
            except OSError as error:            # no binary for this node (another OS), no permission: once a step
                delay = self.next_ingest_delay()
                self.ingest = None
                self.ingest_next = now + delay
                self.ingest_state.update(running=False, pid=None, last_error=str(error)[:200], last_error_time=now,
                                         next_start=now + delay)
                log.warning("osa_ingest could not start (%s): next try in %.0fs", error, delay)
                return
            if self.ingest_state['started'] is not None:
                self.ingest_state['restarts'] += 1
            self.ingest_state.update(running=True, pid=self.ingest.pid, started=now, backend=backend, ship_log=ship,
                                     ship_log_derived=derived, ship_objects=objects)
            log.info("osa_ingest started, pid %s", self.ingest.pid)

    def next_ingest_delay(self) -> float:
        """The restart delay now (ingest_restart_sec, doubling up to ingest_restart_max_sec)."""
        first, top = float(self.config['ingest_restart_sec']), float(self.config['ingest_restart_max_sec'])
        delay = first if self.ingest_backoff is None else self.ingest_backoff
        self.ingest_backoff = min(delay * 2, top)
        return delay

    def stop_ingest(self) -> None:
        if self.ingest is None:
            return
        try:
            self.ingest.terminate()
            self.ingest.wait(10)
        except Exception:                   # noqa: BLE001
            try:
                self.ingest.kill()
            except Exception:               # noqa: BLE001
                pass
        log.info("osa_ingest stopped")
        self.ingest = None
        self.ingest_state.update(running=False, pid=None)

    # ---- the news object database writer (cpp/bin/osa_news_db) ----
    def news_db_binary(self) -> str:
        return os.path.join(self.repo, 'cpp', 'bin', 'osa_news_db')

    def news_db_out(self) -> str:
        var = os.environ.get('OSAvar') or os.path.join(self.data, 'var')
        return os.path.join(var, 'osa_news_db', 'oodb')

    def news_db_wanted(self) -> bool:
        v = self.config.get('news_db_enabled', True)
        if v is False or str(v).lower() in ('false', 'off', '0') or self.stop_requested:
            return False
        return os.access(self.news_db_binary(), os.X_OK) or self.news_db_launcher is not None

    def news_db_heartbeat(self):
        """The writer's writer.json ({} when there is none yet)."""
        try:
            with open(os.path.join(self.news_db_out(), 'writer.json')) as handle:
                doc = json.load(handle)
            return doc if isinstance(doc, dict) else {}
        except (OSError, ValueError):
            return {}

    def next_news_db_delay(self) -> float:
        first, top = float(self.config['news_db_restart_sec']), float(self.config['news_db_restart_max_sec'])
        delay = first if self.news_db_backoff is None else self.news_db_backoff
        self.news_db_backoff = min(delay * 2, top)
        return delay

    def tick_news_db(self, now: float) -> None:
        """Keep `osa_news_db --follow` running (shadow writer of the news object database): restart on exit with a
        backoff, kill and restart when its heartbeat stops."""
        st = self.news_db_state
        if self.news_db is not None and self.news_db.poll() is None:
            beat = self.news_db_heartbeat()
            seen = float(beat.get('heartbeat') or 0) if int(beat.get('pid') or 0) == self.news_db.pid else 0.0
            last = max(seen, float(st.get('started') or now))
            st.update(heartbeat=seen or None, last_commit=beat.get('last_commit'), phase=beat.get('phase'),
                      created=beat.get('created'))
            if now - last > float(self.config['news_db_hang_sec']):
                log.warning("osa_news_db: no heartbeat for %.0fs: killed, restarting", now - last)
                st['hangs'] = int(st.get('hangs') or 0) + 1
                self.stop_news_db(kill=True)
                self.news_db_next = now + self.next_news_db_delay()
                return
        if self.news_db is not None and self.news_db.poll() is not None:
            rc = self.news_db.returncode
            up = now - float(st.get('started') or now)
            if up >= float(self.config['news_db_stable_sec']):
                self.news_db_backoff = None
            delay = self.next_news_db_delay()
            log.warning("osa_news_db exited (%s) after %.0fs: restart in %.0fs", rc, up, delay)
            st.update(running=False, pid=None, last_exit=rc, last_exit_time=now, next_start=now + delay)
            self.news_db = None
            self.news_db_next = now + delay
        if not self.news_db_wanted():
            self.stop_news_db()
            st['enabled'] = self.config.get('news_db_enabled', True) not in (False, 'false', 'off', '0')
            return
        st['enabled'] = True
        if self.news_db is None and now >= self.news_db_next:
            argv = ['nice', '-n', str(int(self.config.get('news_db_nice', 10))), self.news_db_binary(), '--follow',
                    '--data', self.data]
            var = os.environ.get('OSAvar')
            if var:
                argv += ['--var', var]
            try:
                if self.news_db_launcher is not None:
                    self.news_db = self.news_db_launcher(argv)
                else:
                    log_dir = os.environ.get('OSAlogs') or os.path.join(self.data, 'logs')
                    os.makedirs(log_dir, exist_ok=True)
                    with open(os.path.join(log_dir, 'osa_news_db.log'), 'a') as out:
                        self.news_db = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=out, stderr=out,
                                                        start_new_session=True)
                    sipm.register_child(self.news_db.pid, self.news_db.pid, 'osa_news_db')
            except OSError as error:
                delay = self.next_news_db_delay()
                self.news_db = None
                self.news_db_next = now + delay
                st.update(running=False, pid=None, last_error=str(error)[:200], last_error_time=now,
                          next_start=now + delay)
                log.warning("osa_news_db could not start (%s): next try in %.0fs", error, delay)
                return
            if st['started'] is not None:
                st['restarts'] += 1
            st.update(running=True, pid=self.news_db.pid, started=now)
            log.info("osa_news_db started, pid %s", self.news_db.pid)

    def stop_news_db(self, kill: bool = False) -> None:
        if self.news_db is None:
            return
        try:
            if kill:
                self.news_db.kill()
            else:
                self.news_db.terminate()            # it ends its batch (one journal transaction) and closes the days
            self.news_db.wait(30)
        except Exception:                       # noqa: BLE001
            try:
                self.news_db.kill()
            except Exception:                   # noqa: BLE001
                pass
        log.info("osa_news_db stopped")
        self.news_db = None
        self.news_db_state.update(running=False, pid=None)

    def stream_failed(self, error) -> None:
        """A stream problem in the manager's own thread: logged once, the stream stopped and dropped (the next
        tick builds it again); the polls go on."""
        msg = f"{type(error).__name__}: {error}"
        if msg != getattr(self, '_stream_error', None):
            log.exception("alpaca news stream: %s (stopped; the polls go on)", msg)
            self._stream_error = msg
        self.stream_today['error'] = msg[:200]
        if self.stream is not None:
            try:
                self.stream.stop()
            except Exception:               # noqa: BLE001
                pass
            self.stream = None

    def tick_stream(self, now: float) -> None:
        """Start / stop the stream as the gate and the settings say, and store what it brought."""
        if self.stream_wanted():
            if self.stream is None:
                if self.stream_factory is not None:
                    self.stream = self.stream_factory()
                else:
                    from .stream import AlpacaStream
                    sec = self.apis['alpaca'].secrets            # stream_wanted: the alpaca API is loaded
                    self.stream = AlpacaStream(sec.get('APCA_API_KEY_ID'), sec.get('APCA_API_SECRET_KEY'))
            if not self.stream.running():
                self.stream.start()
        elif self.stream is not None:
            log.info("alpaca news stream stopped (%s)", self.reason if not self.active else 'not wanted')
            self.stream.stop()
            self.stream = None
        if self.stream is None:
            return
        items = self.stream.drain()
        if not items:
            return
        day = eastern(now).strftime('%Y-%m-%d')
        if self.stream_today['day'] != day:
            self.stream_today = {'day': day, 'items': 0, 'new': 0, 'lag_sec': None}
        try:
            stats = self.store.add(items)
        except OSError as e:
            log.error("alpaca_stream: items not stored: %s", e)
            return
        self.add_hot(stats['items'], now)
        if stats['new'] + stats['merged'] > 0:
            self.last_store_write = now
        for item in items:
            pub = parse_iso(item.get('time'))
            if pub is not None:
                self.stream_today['lag_sec'] = round(now - pub.timestamp(), 1)
            for s in item.get('symbols') or []:
                if s not in self.watch:
                    self.named[s] = now
        self.stream_today['items'] += len(items)
        self.stream_today['new'] += stats['new']
        log.info("alpaca_stream: %d items (%d new), last %.0fs after publishing", len(items), stats['new'],
                 self.stream_today['lag_sec'] or 0)

    def add_hot(self, items, now: float) -> None:
        """The hot ones of the new / changed items go on the hot list; their symbols join tier 0 at once."""
        try:
            new = self.hot.add(items)
        except Exception:                   # noqa: BLE001 - the store has them; the hot list waits
            log.exception("hot list not updated")
            return
        day = eastern(now).strftime('%Y-%m-%d')
        if self.hot_today['day'] != day:
            self.hot_today = {'day': day, 'count': 0, 'last': None}
        for e in new:
            self.start_check(e, now)
            self.hot_today['count'] += 1
            self.hot_today['last'] = {k: e[k] for k in ('symbol', 'rating', 'rule', 'title', 'published', 'seen')}
            rec = self.watch.setdefault(e['symbol'], {'tier': 0, 'sources': []})
            rec['tier'] = 0
            if 'news hot list' not in rec['sources']:
                rec['sources'].append('news hot list')

    # ---- the instant check and the wake ----
    def start_check(self, entry: dict, now: float) -> None:
        if not self.config['check'] or self.executor is None:
            return
        if self.checker is None:
            from .check import Checker
            self.checker = Checker(self.data, {'quote': self.config['check_quote']}, facts=self.hot.facts)
        self.checking[entry['key']] = {'future': self.executor.submit(self.checker.check, entry), 'start': now,
                                       'entry': entry}

    def reap_checks(self, now: float) -> None:
        from .check import apply, tradeable
        for key, job in list(self.checking.items()):
            if not job['future'].done():
                continue
            del self.checking[key]
            try:
                result = job['future'].result()
            except Exception as error:      # noqa: BLE001 - the entry stays unchecked
                log.warning("check %s failed: %s", key, error)
                continue
            entry = apply(self.data, key, result) or {**job['entry'], 'check': result}
            log.info("CHECKED %s %s -> %s (%s, %+d: %s) in %.1fs", entry['symbol'], entry['rating'],
                     result['rating_after'], result['verdict'], result['points'], '; '.join(result['reasons'])[:160],
                     result['seconds'])
            if tradeable(entry):
                self.wake(entry, now)

    # ---- wake dedupe: one trader wake / SIP run ask per (symbol, rule, trading day) unless the rating escalates ----
    # One story spread over several publishers, or one item that ages off the hot list and comes back on it, gave
    # several wakes a day (JHX 11/09: 11:08, 14:10, 18:03, all up_lot "uplisting / index add"). The woken
    # (symbol, rule) pairs of the day and their rating score are kept in news/hot/wake_dedupe.json, so a restart of
    # the manager (or of the C++ manager's Python hot worker, which runs this same code) keeps them. A higher score
    # (up_lot -> explode) wakes again. Nothing is recorded when both wakes are off (shadow).
    def _wake_path(self) -> str:
        return os.path.join(hotlist.hot_dir(self.data), 'wake_dedupe.json')

    def _wake_state(self, day: str) -> dict:
        st = getattr(self, '_woken', None)
        if st is None:
            try:
                with open(self._wake_path(), encoding='utf-8') as handle:
                    st = json.load(handle)
                if not isinstance(st, dict) or not isinstance(st.get('woken'), dict):
                    st = None
            except (OSError, ValueError):
                st = None
        if st is None or st.get('day') != day:
            st = {'day': day, 'woken': {}}
        self._woken = st
        return st

    @staticmethod
    def _wake_key(entry: dict) -> tuple:
        rating = entry.get('rating_after') or entry.get('rating')
        return f"{entry.get('symbol', '')}|{entry.get('rule', '')}", hotlist.SCORE.get(rating, 0)

    def _woken_before(self, entry: dict, now: float):
        """The score this entry's (symbol, rule) already woke with today when this one is not higher, else None."""
        key, score = self._wake_key(entry)
        had = self._wake_state(eastern(now).strftime('%Y-%m-%d'))['woken'].get(key)
        return had if had is not None and score <= had else None

    def _mark_woken(self, entries, now: float) -> None:
        st = self._wake_state(eastern(now).strftime('%Y-%m-%d'))
        for e in entries:
            key, score = self._wake_key(e)
            st['woken'][key] = max(score, st['woken'].get(key, score))
        try:
            os.makedirs(hotlist.hot_dir(self.data), exist_ok=True)
            tmp = self._wake_path() + '.tmp'
            with open(tmp, 'w', encoding='utf-8') as handle:
                json.dump(st, handle, sort_keys=True)
            os.replace(tmp, self._wake_path())
        except OSError as error:            # the in-memory record still holds for this process
            log.warning("wake dedupe not written: %s", error)

    def send_deferred_wake(self, now: float) -> None:
        """The wake kept inside the wake gap is sent once the gap has passed."""
        if self.deferred_wake is not None and now - self.last_wake >= self.config['wake_gap_sec']:
            entry, self.deferred_wake = self.deferred_wake, None
            self.wake(entry, now)

    def wake(self, entry: dict, now: float) -> None:
        c = self.config
        if not in_fast_window(c, now):
            return
        # inside the wake gap: kept (the newest) and woken when the gap ends, not dropped (a second tradeable
        # check two minutes after a wake never woke the trader)
        if now - self.last_wake < c['wake_gap_sec']:
            self.deferred_wake = entry
            return
        if not (c['wake_trader'] or c['wake_sip']):
            return
        had = self._woken_before(entry, now)
        if had is not None:
            log.info("WAKE skipped for %s %s (%s): already woke today for this symbol and rule (score %s)",
                     entry['symbol'], entry.get('rating_after') or entry['rating'], entry.get('rule', ''), had)
            return
        self.last_wake = now
        self._mark_woken([entry], now)
        why = f"{entry['symbol']} {entry.get('rating_after') or entry['rating']}: {entry.get('title', '')[:80]}"
        if c['wake_trader']:
            try:
                path = os.path.join(hotlist.hot_dir(self.data), 'trader_wake')
                with open(path, 'w', encoding='utf-8') as handle:
                    json.dump({'time': now, 'key': entry['key'], 'why': why}, handle)
            except OSError as error:
                log.warning("trader wake not written: %s", error)
        if c['wake_sip']:
            sip = sipm.Files(os.path.join(paths.var_dir(self.data), 'osa_sip_manager'))
            if sipm.manager_pid(sip):
                sipm.send(sip, 'run', why=f"news hot: {why}")
        log.info("WAKE trader%s for %s", ' + SIP run' if c['wake_sip'] else '', why)

    def open_queue(self, now: float) -> None:
        """The hot items read while the market was closed (overnight, the weekend, a holiday) get a fresh instant
        check and count as fresh from the trading day's 4:00:00 open (hot.requeue), so SIP's 4:00 runs and the
        traders act on the weekend's news. Two passes a trading day: 'early' from queue_open_at (03:58: the checks
        take seconds each, and SIP's 4:00:00 run must find the list written), 'open' from fast_from (what was read
        in between; a pass that finishes at or after 4:00 asks SIP for a run, the 4:00:00 one may have missed it)."""
        c = self.config
        if not self.active or not c.get('queue_enabled', True):
            return
        t = eastern(now)
        day, hm = t.strftime('%Y-%m-%d'), t.strftime('%H:%M')
        early = min(c.get('queue_open_at') or c['fast_from'], c['fast_from'])
        if c.get('queue_night', True) and in_night(c, now) and night_poll(c, self.data) \
                and (hm >= c['fast_to'] or hm < early):         # the night until the open's early pass
            self.night_queue(now)
            return
        if not trading_day(c, now):
            return
        if hm >= c['fast_to']:
            return
        if hm >= c['fast_from']:
            stage = 'open'
        elif hm >= early:
            stage = 'early'
        else:
            return
        if (day, stage) in self.queue_passes:
            return
        h, m = (int(x) for x in c['fast_from'].split(':'))
        opens = t.replace(hour=h, minute=m, second=0, microsecond=0).timestamp()
        start = time.monotonic()
        done = self._queue_pass(now, (day, stage), fresh_at=max(now, opens))
        if done is None:                    # not finished: the next tick resumes it
            return
        self.queue_passes = {p for p in self.queue_passes if p[0] == day} | {(day, stage)}
        if stage == 'open':
            self.opened_day = day
        if not done:
            return
        log.info("QUEUE %d hot item(s) read while the market was closed are fresh from %s (%s pass): %s", len(done),
                 c['fast_from'], stage,
                 ', '.join(f"{e['symbol']} {e.get('rating_after') or e['rating']}" for e in done))
        finished = now + (time.monotonic() - start)  # the checks take seconds each
        if finished >= opens:                        # SIP's 4:00 run and the trader's 4:00 cycle had their chance
            self.wake_queue(now, done, 'open')
        if finished >= opens and c['wake_sip']:      # finished at or after the open: SIP's 4:00:00 run may have
            sip = sipm.Files(os.path.join(paths.var_dir(self.data), 'osa_sip_manager'))   # read the list first
            if sipm.manager_pid(sip):
                sipm.send(sip, 'run', why=f"news queue: {len(done)} item(s) fresh from the open")
                log.info("WAKE SIP run for the queue (%d item(s))", len(done))

    def night_queue(self, now: float) -> None:
        """20:00 on a night of the overnight session (Sunday-Thursday, overnight trading on): the queue's items read
        while the market was closed get a check and count as fresh from now, so the night trader can act on the
        weekend's (or the holiday's) news; then the trader is woken. Once a night."""
        c = self.config
        t = eastern(now)
        evening = t if t.hour >= 20 else t - datetime.timedelta(days=1)
        night = evening.strftime('%Y-%m-%d')
        if (night, 'night') in self.queue_passes:
            return
        done = self._queue_pass(now, (night, 'night'), stage='night')
        if done is None:                    # not finished: the next tick resumes it
            return
        self.queue_passes = {p for p in self.queue_passes if p[1] != 'night'} | {(night, 'night')}
        if done:
            log.info("QUEUE %d hot item(s) read while the market was closed are fresh for the night session: %s",
                     len(done), ', '.join(f"{e['symbol']} {e.get('rating_after') or e['rating']}" for e in done))
            self.wake_queue(now, done, 'night')

    def _queue_pass(self, now: float, key: tuple, fresh_at: float = None, stage: str = 'open'):
        """One tick's share of a queue pass (hot.requeue with the time budget and the heartbeat): every entry it
        made fresh so far when the pass is complete, None while entries are left (the next tick resumes)."""
        c = self.config
        progress = {}
        try:
            done = hotlist.requeue(self.data, now, lambda ts: in_fast_window(c, ts), c['queue_days'],
                                   checker=self._open_checker(), fresh_at=fresh_at, ratings=c.get('queue_ratings'),
                                   stage=stage, budget_sec=float(c.get('queue_pass_budget_sec') or 60),
                                   beat=lambda: sipm.beat(self.files), progress=progress)
        except Exception:                   # noqa: BLE001 - the items stay as they are; tried again next tick
            log.exception("hot list queue pass %s failed", key)
            return None
        acc = self.__dict__.setdefault('queue_partial', {})
        for k in [k for k in acc if k != key]:
            del acc[k]                      # one pass at a time: another pass's unfinished share is dropped (its
                                            # entries are on the list already; only its count for the log goes)
        acc.setdefault(key, []).extend(done)
        if not progress.get('complete', True):
            log.info("QUEUE pass %s: %d entr(ies) done in this tick's budget, the rest next tick", key, len(done))
            return None
        return acc.pop(key, [])

    def wake_queue(self, now: float, done: list, stage: str) -> None:
        """After a queue pass that made items fresh: the trader manager's wake (news/hot/trader_wake, a night pass
        at night, a cycle by day) when one of them is still up."""
        up = [e for e in done if (e.get('rating_after') or e['rating']) in ('explode', 'up_lot')]
        if not up or not self.config['wake_trader']:
            return
        self._mark_woken(up, now)           # the queue pass woke for them: a later hot re-add today does not
        try:
            path = os.path.join(hotlist.hot_dir(self.data), 'trader_wake')
            with open(path, 'w', encoding='utf-8') as handle:
                json.dump({'time': now, 'key': up[0]['key'], 'why': f"news queue ({stage}): {', '.join(e['symbol'] for e in up[:5])}"
                                                                          f"{' ...' if len(up) > 5 else ''}"},
                          handle)
            log.info("WAKE trader for the queue (%s, %d up item(s))", stage, len(up))
        except OSError as error:
            log.warning("trader wake not written: %s", error)

    def recheck_provisional(self, now: float) -> None:
        """In the fast window: hot entries whose check was provisional (made without the session's bars) and that
        are still fresh are checked again, provisional_max a pass, every provisional_recheck_sec."""
        c = self.config
        if not c['check'] or not self.active or not in_fast_window(c, now) or self.executor is None \
                or now < getattr(self, 'next_provisional', 0):
            return
        self.next_provisional = now + float(c['provisional_recheck_sec'])
        try:
            entries = hotlist.read_hot(self.data, max_age_min=float(self.hot.settings['max_age_min']))
        except Exception:                   # noqa: BLE001
            return
        n = 0
        for e in entries:
            chk = e.get('check') or {}
            if not chk.get('provisional') or e['key'] in self.checking:
                continue
            self.start_check(e, now)
            n += 1
            if n >= int(c['provisional_max']):
                break
        if n:
            log.info("RECHECK %d provisional hot item(s) now that the session has bars", n)

    def _open_checker(self):
        if not self.config['check']:
            return None
        from .check import Checker
        return Checker(self.data, {'quote': self.config['check_quote']}, facts=self.hot.facts)

    def run_detector(self, now: float) -> None:
        """The news runner detector: one pass every runner_sec in the fast window (on a worker thread)."""
        job = self.runner_job
        if job is not None and job['future'].done():
            self.runner_job = None
            try:
                doc = job['future'].result()
                self.runner_last = {'at': doc.get('at'), 'candidates': doc.get('candidates'),
                                    'runners': [r['Ticker'] for r in doc.get('runners') or []],
                                    'seconds': doc.get('seconds'), 'error': doc.get('error')}
            except Exception as error:      # noqa: BLE001 - the next pass tries again
                self.runner_last = {'error': f"{type(error).__name__}: {error}"[:200]}
                log.warning("runner detector failed: %s", error)
        c = self.config
        if (not c['runner_detector'] or self.runner_job is not None or self.executor is None or not self.active
                or self.stop_requested or now < self.next_runner or not in_fast_window(c, now)):
            return
        from .runners import detect
        self.next_runner = now + c['runner_sec']
        self.runner_job = {'future': self.executor.submit(detect, self.data), 'start': now}

    # ---- the loop ----
    def read_commands(self) -> None:
        try:
            names = sorted(n for n in os.listdir(self.files.control) if not n.startswith('.'))
        except OSError:
            return
        for n in names:
            path = os.path.join(self.files.control, n)
            cmd = sipm.read_json(path, {}) or {}
            try:
                os.unlink(path)
            except OSError:
                pass
            what = cmd.get('cmd')
            log.info("command: %s %s", what, cmd.get('api') or '')
            if what in ('stop', 'drain'):
                self.stop_requested = self.stop_requested or what == 'stop'
                self.paused = True
            elif what == 'pause':
                self.paused = True
            elif what == 'resume':
                self.paused = False
            elif what == 'run':
                for name, st in self.st.items():
                    if not cmd.get('api') or cmd['api'] == name:
                        st['next_due'] = 0.0
                        if cmd.get('api'):
                            self.polled[name] = {}
            elif what == 'reload':
                try:
                    self._apply_config(load_config(self.config_path))
                except (OSError, ValueError) as error:
                    log.error("config not reloaded: %s - the last good config stays", error)
                self._apply_hot_settings(hotlist.load_settings(self.data))     # news/hot/settings.json too

    def _apply_config(self, config: dict) -> None:
        night = self.config.get('_night_poll')
        self.config = config
        if night is not None:
            self.config['_night_poll'] = night
        self.store.keep_days, self.store.max_per_symbol = config['keep_days'], config['max_per_symbol']
        self.store.index_max_symbols = int(config.get('index_max_symbols', 0) or 0)
        self._set_merge_batch()
        self.load_apis()
        self.next_watch = 0.0

    def _set_merge_batch(self) -> None:
        """merge_batch_min (hot reloaded): 0 writes the held merges at once and holds no more."""
        if not hasattr(self.store, 'merge_batch_sec'):
            return
        try:
            sec = max(0.0, float(self.config.get('merge_batch_min', 0) or 0) * 60)
        except (TypeError, ValueError):
            sec = 0.0
        self.store.merge_batch_sec = sec
        if sec == 0:
            self.flush_store(force=True)

    def flush_store(self, now: float = None, force: bool = False) -> None:
        """The store's held merges: the due ones each tick, all of them at a day rollover and at the stop."""
        if not hasattr(self.store, 'flush'):
            return
        if now is not None:
            day = eastern(now).strftime('%Y-%m-%d')
            force = force or (self.store_day is not None and day != self.store_day)
            self.store_day = day
        try:
            if self.store.flush(force=force):
                self.last_store_write = now if now is not None else self.clock()
        except OSError:
            log.exception("held merges not written (tried again next tick)")

    def _load_hot_settings(self, path: str) -> dict:
        with open(path, encoding='utf-8') as handle:
            data = json.load(handle)            # a broken file raises: the last good settings stay
        if not isinstance(data, dict):
            raise ValueError('not a JSON object')
        return hotlist.load_settings(self.data)

    def _apply_hot_settings(self, settings: dict) -> None:
        self.hot.settings = settings
        self.hot._cal = None

    def decide(self, now: float) -> None:
        self.gate = sipm.ask_gate(self.gate, now, sipm.gate_command(self.config['gate'], self.repo), self.gate_runner,
                                  self.config['gate_check_sec'], 'osa_news_manager.sh', log)
        if not self.gate['ok']:
            self.active, self.reason = False, f"node gate: {self.gate['reason']}"
        elif self.paused:
            self.active, self.reason = False, 'paused'
        else:
            self.active, self.reason = True, 'polling'

    def tick(self, now: float) -> None:
        sipm.beat(self.files)
        self.flush_store(now)
        self.read_commands()
        for w in (self.config_watch, self.hot_watch):
            try:
                w.poll()
            except Exception:       # noqa: BLE001 - a reload problem never stops the polls
                log.exception("settings reload failed")
        self.reap(now)
        self.reap_checks(now)
        self.send_deferred_wake(now)
        if now >= self.next_watch:
            self.load_apis()                # settings files edited by hand take effect here too
            self.refresh_watch(now)
        self.decide(now)
        if self.active and not self.stop_requested:
            self.launch_due(now)
            self.reap(now)                  # a poll that finished at once (an API that is off) is not left a second
            self.reap_checks(now)
        try:
            self.tick_stream(now)
        except Exception as error:          # noqa: BLE001 - the stream never stops the polls
            self.stream_failed(error)
        try:
            self.tick_ingest(now)
        except Exception:                   # noqa: BLE001 - the object database never stops the polls
            log.exception("osa_ingest: not managed this tick")
        try:
            self.tick_news_db(now)
        except Exception:                   # noqa: BLE001 - the news object database never stops the polls
            log.exception("osa_news_db: not managed this tick")
        self.run_detector(now)
        self.open_queue(now)
        self.recheck_provisional(now)
        if now >= self.next_watch_write:
            self.write_watch(now)
        if now >= self.next_stats:
            try:
                self.store_stats = self.store.stats()
            except OSError:
                pass
            self.next_stats = now + 60
        self.check_content(now)
        self.write_state(now)

    # ---- the content health check (PROD news_manager.cpp content_problem, 218beba) ----
    # In the fast window the manager logs NEWS CONTENT PROBLEM and sends one alert (sipm.alert_trouble, its own
    # 30 min quiet file alert_content.json) when
    #   - it stored no news item (new or merged, polls and stream) for OSA_NEWS_FALLBACK_QUIET_SEC (900) since the
    #     window opened or it started, or
    #   - the APIs that were healthy in the hour before (a success and under half their runs failing in
    #     [now - 15 min - 60 min, now - 15 min]) failed more than OSA_NEWS_FALLBACK_ERR_RATE (0.5) of their runs over
    #     the last OSA_NEWS_FALLBACK_ERR_SEC (900) s, with at least OSA_NEWS_FALLBACK_MIN_RUNS (6) runs.
    # (PROD's third case, the separate hot list worker down 300 s, has no twin: DEV's hot list runs in process.)
    def content_problem(self, now: float) -> str:
        env = sipm._env_num
        win, healthy = env('OSA_NEWS_FALLBACK_ERR_SEC', 900), env('OSA_NEWS_FALLBACK_HEALTHY_SEC', 3600)
        self.runs = [r for r in self.runs if r[0] >= now - win - healthy]
        if not self.active or self.stop_requested or not in_fast_window(self.config, now):
            return ''
        quiet = env('OSA_NEWS_FALLBACK_QUIET_SEC', 900)
        h, m = (int(x) for x in self.config['fast_from'].split(':'))
        opened = max(self.started, eastern(now).replace(hour=h, minute=m, second=0, microsecond=0).timestamp())
        since = max(self.last_store_write, opened)
        if now - opened >= quiet and now - since >= quiet:
            return f"no news item stored for {(now - since) / 60:.0f} min in the fast window"
        rate, min_runs = env('OSA_NEWS_FALLBACK_ERR_RATE', 0.5), int(env('OSA_NEWS_FALLBACK_MIN_RUNS', 6))
        before = {}                     # api -> [ok, all] in the hour before the window
        for t, api, ok in self.runs:
            if t < now - win:
                p = before.setdefault(api, [0, 0])
                p[1] += 1
                p[0] += 1 if ok else 0
        good = {a for a, (ok, n) in before.items() if ok > 0 and ok * 2 > n}
        if now - self.started < win + min(healthy, 900.0):     # no "healthy" baseline yet
            return ''
        recent = [(api, ok) for t, api, ok in self.runs if t >= now - win and api in good]
        failed = sorted({api for api, ok in recent if not ok})
        nfail = sum(1 for _, ok in recent if not ok)
        if len(recent) >= min_runs and nfail > rate * len(recent):
            return (f"{nfail} of {len(recent)} polls failed in {win / 60:.0f} min on APIs healthy the hour before "
                    f"({', '.join(failed)})")
        return ''

    def check_content(self, now: float) -> None:
        if now < self.next_content:
            return
        self.next_content = now + sipm._env_num('OSA_NEWS_FALLBACK_CHECK_SEC', 30)
        why = self.content_problem(now)
        self.content_state = {'checked': now, 'problem': why or None, 'last_store_write': self.last_store_write}
        if not why:
            self.content_logged = ''
            return
        key = re.sub(r'[0-9]', '', why)      # the same problem with a new minute count is not a new problem
        if key == self.content_logged:
            return
        self.content_logged = key
        log.error("NEWS CONTENT PROBLEM: %s", why)
        sipm.alert_trouble(self.files, f"the news manager: {why}", quiet_file='alert_content.json', now=now)

    def serve(self) -> None:
        signal.signal(signal.SIGTERM, self._on_term)
        signal.signal(signal.SIGINT, self._on_term)
        try:
            os.nice(5)
        except OSError:
            pass
        log.info("OSA news manager started on %s, pid %d, %d APIs", self.host, os.getpid(), len(self.apis))
        own = self.executor is None
        if own:
            self.executor = concurrent.futures.ThreadPoolExecutor(max_workers=int(self.config['workers']),
                                                                  thread_name_prefix='news')
        stop_at = None
        try:
            while not (self.stop_requested and not self.running):
                if self.stop_requested:
                    if stop_at is None:
                        stop_at = time.time()
                        for api in self.apis.values():
                            api.cancel = True          # each poll ends after its current request
                    elif time.time() - stop_at > self.config['stop_grace_sec']:
                        log.warning("stopping with polls still running: %s", ', '.join(self.running))
                        break
                self.tick(self.clock())
                time.sleep(1.0)
        finally:
            if self.stop_requested:
                with open(self.files.stopped, 'w') as handle:
                    handle.write(f"{time.time():.0f}\n")
            self.flush_store(force=True)        # nothing held is lost on a stop or a restart
            self.write_watch(self.clock())
            self.write_state(self.clock(), stopped=True)
            if self.stream is not None:
                self.stream.stop()
            self.stop_ingest()
            self.stop_news_db()
            if own:
                self.executor.shutdown(wait=False)
            log.info("OSA news manager stopped")

    def _on_term(self, *_):
        self.stop_requested = True

    def write_state(self, now: float, stopped: bool = False) -> None:
        tiers = {}
        for rec in self.watch.values():
            tiers[watch.TIER_NAMES.get(rec['tier'], rec['tier'])] = tiers.get(watch.TIER_NAMES.get(rec['tier'], rec['tier']), 0) + 1
        apis = {}
        for name, st in self.st.items():
            apis[name] = {**st, 'running': name in self.running,
                          'running_since': self.running[name]['start'] if name in self.running else None}
        state = {'host': self.host, 'pid': os.getpid(), 'started': self.started, 'now': now, 'active': self.active,
                 'reason': self.reason, 'paused': self.paused, 'stopped': stopped,
                 'fast_window': in_fast_window(self.config, now), 'watch': {'symbols': len(self.watch), 'tiers': tiers,
                                                                           'named': len(self.named)},
                 'apis': apis, 'store': self.store_stats, 'gate': self.gate, 'hot': self.hot_today,
                 'runners': self.runner_last,
                 'stream': ({**self.stream.state, **self.stream_today} if self.stream is not None
                            else {'connected': False, **self.stream_today}),
                 'ingest': self.ingest_state, 'news_db': self.news_db_state, 'content': self.content_state}
        try:
            sipm.write_json(self.files.state, state)
        except OSError:
            pass


class NewsSupervisor(sipm.Supervisor):
    name = 'news manager'

    def hang_sec(self):
        try:
            return load_config(self.config_path)['hang_sec']
        except (OSError, ValueError):
            return DEFAULT_CONFIG['hang_sec']

    def spawn(self):
        pid = os.fork()
        if pid:
            return pid
        code = 1
        try:
            for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
                signal.signal(sig, signal.SIG_DFL)
            self.lock_handle.close()
            sipm.set_child_registry(sipm.children_registry(self.files))
            root = logging.getLogger()
            for handler in list(root.handlers):
                root.removeHandler(handler)
            setup_logging(sipm.log_dir_from_env(), self.foreground)
            mgr = NewsManager(self.files, self.config_path)
            if mgr.acquire():
                mgr.serve()
                code = 0
            else:
                log.error("another news manager holds %s", self.files.lock)
        except BaseException:
            log.exception("the news manager failed")
        finally:
            logging.shutdown()
            os._exit(code)


def setup_logging(log_dir, foreground):
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    fmt = logging.Formatter('%(asctime)s %(levelname)-7s %(message)s', '%Y-%m-%d %H:%M:%S')
    os.makedirs(log_dir, exist_ok=True)
    handler = logging.handlers.RotatingFileHandler(os.path.join(log_dir, 'osa_news_manager.log'),
                                                   maxBytes=10 * 1024 * 1024, backupCount=5)
    handler.setFormatter(fmt)
    root.addHandler(handler)
    if foreground:
        console = logging.StreamHandler()
        console.setFormatter(fmt)
        root.addHandler(console)


def _ago(now, ts):
    return '-' if not ts else f"{now - ts:.0f}s ago" if now - ts < 120 else f"{(now - ts) / 60:.0f} min ago"


def describe_status(state: dict, pid, sup, now=None) -> str:
    now = now or time.time()
    if not pid:
        lines = ['News manager: not running']
    else:
        lines = [f"News manager on {state.get('host')}: running, pid {pid}{' PAUSED' if state.get('paused') else ''}, "
                 f"{'fast' if state.get('fast_window') else 'slow'} window",
                 f"Polling: {'yes' if state.get('active') else 'no'} - {state.get('reason')}"]
    w = state.get('watch') or {}
    if w:
        tiers = ', '.join(f"{k} {v}" for k, v in (w.get('tiers') or {}).items())
        lines.append(f"Watching: {w.get('symbols', 0)} symbols ({tiers}); {w.get('named', 0)} named by feeds")
    s = state.get('store') or {}
    if s:
        lines.append(f"Store: {s.get('today_items', 0)} items today, {s.get('symbols', 0)} symbols indexed, "
                     f"{s.get('days', 0)} days, last write {_ago(now, s.get('last_write'))}")
    h = state.get('hot') or {}
    if h.get('day'):
        last = h.get('last') or {}
        lines.append(f"Hot list: {h.get('count', 0)} new hot item(s) today" +
                     (f"; last {last.get('symbol')} {last.get('rating')}: {str(last.get('title', ''))[:60]}" if last else ''))
    st = state.get('stream') or {}
    if st:
        if st.get('connected'):
            what = f"connected since {_ago(now, st.get('since'))}, last message {_ago(now, st.get('last_message'))}"
        else:
            what = 'not connected' + (f" ({str(st.get('last_error'))[:70]})" if st.get('last_error') else '')
        lag = f", last {st['lag_sec']:.0f}s after publishing" if st.get('lag_sec') is not None else ''
        lines.append(f"Alpaca news stream: {what}; {st.get('items', 0)} items today ({st.get('new', 0)} new){lag}")
    ing = state.get('ingest') or {}
    if ing:
        lines.append(f"Object database (osa_ingest): " + (f"running, pid {ing.get('pid')}" if ing.get('running') else
                     f"not running (last exit {ing.get('last_exit')})") +
                     (f", {ing.get('restarts')} restart(s)" if ing.get('restarts') else ''))
    ndb = state.get('news_db') or {}
    if ndb:
        if ndb.get('enabled') is False:
            lines.append("News object database (osa_news_db): off (news_db_enabled false)")
        else:
            lines.append("News object database (osa_news_db): " +
                         (f"running, pid {ndb.get('pid')}, {ndb.get('phase') or 'starting'}, heartbeat "
                          f"{_ago(now, ndb.get('heartbeat'))}, last commit {_ago(now, ndb.get('last_commit'))}"
                          if ndb.get('running') else f"not running (last exit {ndb.get('last_exit')})") +
                         (f", {ndb.get('restarts')} restart(s)" if ndb.get('restarts') else '') +
                         (f", {ndb.get('hangs')} hang(s)" if ndb.get('hangs') else ''))
    if state.get('apis'):
        lines.append(f"{'API':<13} {'state':<10} {'last ok':>12} {'items':>6} {'new':>5} {'today':>6} {'err':>4}  note")
    for name, a in sorted((state.get('apis') or {}).items()):
        if a.get('available') != 'yes':
            lines.append(f"{name:<13} {'off':<10} {'':>12} {'':>6} {'':>5} {'':>6} {'':>4}  {a.get('available')}")
            continue
        what = 'polling' if a.get('running') else ('failing' if a.get('failures') else 'ok')
        note = (a.get('last_error') or '')[:70] if a.get('failures') or what == 'failing' else ''
        lines.append(f"{name:<13} {what:<10} {_ago(now, a.get('last_success')):>12} {a.get('last_items', 0):>6} "
                     f"{a.get('last_new', 0):>5} {a.get('new_today', 0):>6} {a.get('errors_today', 0):>4}  {note}")
    lines.append(f"Supervisor: pid {sup}" if sup else "Supervisor: not running")
    return '\n'.join(lines)


def build_parser():
    p = argparse.ArgumentParser(prog='osa_news_manager', description='OSA news process manager')
    p.add_argument('--dir', default=None, help='state folder (default $OSAvar/osa_news_manager)')
    p.add_argument('--config', default=None, help='config JSON (default <dir>/config.json)')
    sub = p.add_subparsers(dest='command')
    s = sub.add_parser('start', help='start the manager (and its supervisor) in the background')
    s.add_argument('--foreground', action='store_true')
    sub.add_parser('ensure', help='cron process check: start it if it is not running, restart it if hung')
    s = sub.add_parser('stop', help='stop the manager; running polls finish first')
    s.add_argument('--wait', type=float, default=120)
    s = sub.add_parser('status', help='what the manager is doing')
    s.add_argument('--json', action='store_true')
    s = sub.add_parser('run', help='poll now (every API, or --api NAME with every watched symbol)')
    s.add_argument('--api', default=None)
    for name, text in (('pause', 'start no polls until resume'), ('resume', 'undo pause / drain'),
                       ('drain', 'start no polls until restarted (osa_update.sh)'), ('reload', 're-read the config')):
        sub.add_parser(name, help=text)
    sub.add_parser('config', help='print the configuration in effect')
    s = sub.add_parser('history', help='the last polls')
    s.add_argument('-n', type=int, default=30)
    return p


def main(argv=None):
    args = build_parser().parse_args(argv)
    files = sipm.Files(args.dir or paths.manager_root())
    config_path = args.config or files.config
    cmd = args.command or 'status'
    pid = sipm.manager_pid(files)
    try:
        config = load_config(config_path)
    except (OSError, ValueError) as error:
        print(f"ERROR - bad config {config_path}: {error}")
        return 1

    if cmd in ('start', 'ensure'):
        sup = sipm.supervisor_pid(files)
        age = sipm.heartbeat_age(files)
        hang, grace = config['hang_sec'], config['supervisor_grace_sec']
        stale = age is not None and age > hang
        hung_alert = ''
        if cmd == 'ensure' and ((sup and stale and age > hang + grace) or (not sup and pid and stale)):
            setup_logging(sipm.log_dir_from_env(), False)
            log.error("process check: no manager heartbeat for %.0fs (supervisor %s, manager %s); restarting",
                      age, sup or '-', pid or '-')
            print(f"The news manager is hung (no heartbeat for {age:.0f}s) - restarting it")
            if sup:
                try:
                    os.kill(sup, signal.SIGKILL)
                except OSError:
                    pass
            if pid and not sipm.kill_hung(pid, files):
                print(f"ERROR - could not stop the hung news manager (pid {pid})")
                return 1
            hung_alert = sipm.restart_hung_cleanup(files, 'news manager', age)
            logging.getLogger().handlers.clear()
            sup = pid = None
        if sup:
            if cmd == 'start':
                print(f"The news manager is already running (supervisor {sup}, manager {pid or '-'})")
            return 0
        foreground = cmd == 'start' and args.foreground
        if not foreground and not sipm.daemonize():
            for _ in range(50):
                time.sleep(0.1)
                pid = sipm.manager_pid(files)
                if pid and sipm.supervisor_pid(files):
                    break
            sipm.ensure_alert(files, hung_alert)
            if cmd == 'start':
                print(f"Started the news manager, pid {pid}" if pid else
                      "ERROR - the news manager did not start (see its log)")
            return 0 if pid else 1
        setup_logging(sipm.log_dir_from_env(), foreground)
        supervisor = NewsSupervisor(files, config_path, foreground)
        if not supervisor.acquire():
            log.error("another news supervisor is running")
            return 1
        supervisor.serve()
        return 0

    if cmd == 'stop':
        if not pid and not sipm.supervisor_pid(files):
            print("The news manager is not running")
            return 0
        sipm.send(files, 'stop')

        def up():
            return sipm.manager_pid(files) or sipm.supervisor_pid(files)
        deadline = time.time() + args.wait
        while time.time() < deadline and up():
            time.sleep(0.5)
        for target in (sipm.supervisor_pid(files), sipm.manager_pid(files)):
            if target:
                os.kill(target, signal.SIGTERM)
        for _ in range(60):
            if not up():
                break
            time.sleep(0.5)
        if up():
            print("ERROR - the news manager did not stop")
            return 1
        line = sipm.stopped_children_line(files, 'news manager')
        if line:
            print(line)
        print("Stopped the news manager")
        return 0

    if cmd == 'status':
        state = sipm.read_json(files.state, {}) or {}
        state.setdefault('host', short_host())
        sup = sipm.supervisor_pid(files)
        if args.json:
            print(json.dumps({**state, 'manager_running': bool(pid), 'supervisor_pid': sup,
                              'heartbeat_age': sipm.heartbeat_age(files)}, indent=1, sort_keys=True, default=str))
        else:
            print(describe_status(state, pid, sup))
        return 0 if pid or sup else 3

    if cmd in ('run', 'pause', 'resume', 'drain', 'reload'):
        if not pid and not sipm.supervisor_pid(files):
            print("ERROR - the news manager is not running")
            return 1
        extra = {'api': args.api} if cmd == 'run' and args.api else {}
        sipm.send(files, cmd, **extra)
        print(f"Sent '{cmd}' to the news manager")
        return 0

    if cmd == 'config':
        print(json.dumps(config, indent=1))
        return 0

    if cmd == 'history':
        for h in sipm.read_history(files.history, args.n):
            what = h.get('error') if h.get('result') == 'error' else \
                f"{h.get('items', 0)} items, {h.get('new', 0)} new, {h.get('errors', 0)} errors"
            print(f"{datetime.datetime.fromtimestamp(h['start']):%m/%d %H:%M:%S} {h['duration']:>6.1f}s "
                  f"{h['api']:<13} {h.get('symbols', 0):>4} sym  {what}")
        return 0
    return 64


if __name__ == '__main__':
    sys.exit(main())
