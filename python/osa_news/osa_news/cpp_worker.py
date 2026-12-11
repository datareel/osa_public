#!/usr/bin/env python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The hot list side of the C++ news manager (cpp/osa_managers/news_manager.cpp): one persistent Python process the C++
manager starts beside itself and talks to over its stdin / stdout, one JSON line each way per request. It runs the
parts of the news manager that stay Python because they need Python toolkits (the instant check and the runner
detector ask yfinance for quotes and bars) or read many OSA files the Python way:

  the hot list (hot.HotList.add), the instant check (check.Checker on a thread pool, check.apply), the trader wake
  (news/hot/trader_wake) and the SIP 'run' asks, the 03:58 / 04:00 / night queue passes (hot.requeue), the
  provisional rechecks, the news runner detector (runners.detect), the watch list (watch.build), and the hot
  reload of the news manager config and news/hot/settings.json (osa_sip/hot_reload.py records).

It is the Python NewsManager's own code: a NewsManager object without APIs, stream or children, whose methods the
C++ manager's tick calls in the Python tick's order, so every file it writes is the Python manager's.

Requests (JSON lines on stdin; one answer line on stdout each):
  {"op": "init", "dir": STATE_DIR, "config": CONFIG_PATH, "data": OSA_DATA, "shadow": bool}
  {"op": "watch", "now": t, "named": {sym: t}}          -> {"watch": {...}, "named": {...}}
  {"op": "tick", "now": t, "active": b, "stop": b, "batches": [[item, ...], ...], "add_only": b}
                                                         -> {"hot": hot_today, "runners": runner_last, "tier0": [...]}
  {"op": "reload"}                                       the 'reload' command: the config and the hot settings
  {"op": "quit"}
Every answer has "ok" and "log": the log records [level, message] since the last answer (the C++ manager writes them
to osa_news_manager.log). Shadow (OSA_NEWS_SHADOW=1 or "shadow": true): no trader wake, no SIP run asks.

NOTICE: Rules based automation from public market data. It is not financial advice.
"""

import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:] = [p for p in sys.path if os.path.abspath(p or '.') != _HERE]
sys.path.insert(0, os.path.dirname(_HERE))

import concurrent.futures  # noqa: E402
import json  # noqa: E402
import logging  # noqa: E402
import threading  # noqa: E402
import time  # noqa: E402
import traceback  # noqa: E402

_LOG = []
_LOCK = threading.Lock()


class _Collect(logging.Handler):
    def emit(self, record):
        try:
            msg = record.getMessage()
            if record.exc_info:
                msg += '\n' + ''.join(traceback.format_exception(*record.exc_info)).rstrip()
        except Exception:                   # noqa: BLE001
            msg = str(record.msg)
        with _LOCK:
            _LOG.append([record.levelname, msg])


def _drain():
    with _LOCK:
        out = list(_LOG)
        del _LOG[:]
    return out


def _jsonable(v):
    return json.loads(json.dumps(v, default=str))


# ---- memory (11/11: the worker reached 918 MB in 21 h; runners.halted_today parsed the whole store day file every
# minute on rotating executor threads, each thread's malloc arena kept its peak). The C++ manager starts the worker
# with MALLOC_ARENA_MAX=2; here the freed pages go back to the system every TRIM_SEC, and as a backstop the worker
# asks the manager for a restart ('recycle' in a tick answer) once its RSS passes OSA_NEWS_WORKER_MAX_RSS_MB
# (default 600; 0 = never) while nothing is running on its threads. The manager then stops it (quit) and starts a
# fresh one on its next call, as after any worker exit.
TRIM_SEC = 60.0
MAX_RSS_MB = 600.0


def rss_mb() -> float:
    try:
        with open('/proc/self/statm') as handle:
            return int(handle.read().split()[1]) * os.sysconf('SC_PAGE_SIZE') / 1048576.0
    except (OSError, ValueError, IndexError):
        return 0.0


def _malloc_trim():
    try:
        import ctypes
        ctypes.CDLL(None).malloc_trim(0)
    except (OSError, AttributeError):        # not glibc
        pass


def max_rss_mb() -> float:
    try:
        return float(os.environ.get('OSA_NEWS_WORKER_MAX_RSS_MB', MAX_RSS_MB))
    except ValueError:
        return MAX_RSS_MB


class Worker:
    def __init__(self, req):
        from osa_news import manager as newsm
        self.newsm = newsm
        files = newsm.sipm.Files(req['dir'])
        self.shadow = bool(req.get('shadow')) or os.environ.get('OSA_NEWS_SHADOW') == '1'
        class HotSide(newsm.NewsManager):
            def load_apis(self):            # the APIs live in the C++ manager
                self.apis = {}

        mgr = HotSide(files, req.get('config') or None, data=req.get('data') or None)
        mgr.executor = concurrent.futures.ThreadPoolExecutor(max_workers=int(mgr.config['workers']),
                                                             thread_name_prefix='news')
        self.mgr = mgr
        self.next_trim = 0.0
        self._guard_shadow()

    def busy(self) -> bool:
        """A check, a detector pass or an unfinished queue pass is under way (a restart would drop it)."""
        m = self.mgr
        return bool(m.checking) or m.runner_job is not None or bool(getattr(m, 'queue_partial', None))

    def memory(self, ans: dict, clock=time.monotonic) -> dict:
        """After a full tick: malloc_trim every TRIM_SEC; the 'recycle' ask past the RSS limit when idle."""
        t = clock()
        if t >= self.next_trim:
            self.next_trim = t + TRIM_SEC
            _malloc_trim()
        limit = max_rss_mb()
        if limit > 0 and not self.busy():
            rss = rss_mb()
            if rss > limit:
                newsm_log().warning("hot list worker RSS %.0f MB over %.0f MB: asking the manager for a restart",
                                    rss, limit)
                ans['recycle'] = True
                ans['recycle_why'] = f"RSS {rss:.0f} MB > {limit:.0f} MB"
        return ans

    def _guard_shadow(self):
        if self.shadow:
            self.mgr.config['wake_trader'] = False
            self.mgr.config['wake_sip'] = False

    def watch(self, req):
        m = self.mgr
        m.named = {k: float(v) for k, v in (req.get('named') or {}).items()}
        m.refresh_watch(float(req['now']))
        return {'watch': m.watch, 'named': m.named}

    def tick(self, req):
        m, now = self.mgr, float(req['now'])
        m.active = bool(req.get('active', True))
        m.stop_requested = bool(req.get('stop', False))
        m.reason = req.get('reason') or m.reason
        for w in (m.config_watch, m.hot_watch):
            try:
                w.poll()
            except Exception:               # noqa: BLE001 - a reload problem never stops the polls
                newsm_log().exception("settings reload failed")
        self._guard_shadow()
        before = {s for s, r in m.watch.items() if r.get('tier') == 0 and 'news hot list' in r.get('sources', [])}
        for batch in req.get('batches') or []:
            m.add_hot(batch, now)
        if req.get('add_only'):             # a poll's items (manager.finish / tick_stream): the rest waits for the tick
            tier0 = [s for s, r in m.watch.items() if r.get('tier') == 0 and 'news hot list' in r.get('sources', [])
                     and s not in before]
            return {'hot': m.hot_today, 'runners': m.runner_last, 'tier0': tier0, 'checking': len(m.checking)}
        m.reap_checks(now)
        m.send_deferred_wake(now)
        m.run_detector(now)
        m.open_queue(now)
        m.recheck_provisional(now)
        tier0 = [s for s, r in m.watch.items() if r.get('tier') == 0 and 'news hot list' in r.get('sources', [])
                 and s not in before]
        return self.memory({'hot': m.hot_today, 'runners': m.runner_last, 'tier0': tier0, 'checking': len(m.checking)})

    def reload(self, req):
        m = self.mgr
        try:
            m.config = self.newsm.load_config(m.config_path)
            m.store.keep_days, m.store.max_per_symbol = m.config['keep_days'], m.config['max_per_symbol']
            m.store.index_max_symbols = int(m.config.get('index_max_symbols', 0) or 0)
        except (OSError, ValueError) as error:
            newsm_log().error("config not reloaded: %s - the last good config stays", error)
        m._apply_hot_settings(self.newsm.hotlist.load_settings(m.data))
        self._guard_shadow()
        return {}

    def quit(self):
        try:
            self.mgr.executor.shutdown(wait=False)
        except Exception:                   # noqa: BLE001
            pass


def newsm_log():
    return logging.getLogger('osa_news.manager')


def main():
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    for h in list(root.handlers):
        root.removeHandler(h)
    root.addHandler(_Collect())
    out = sys.stdout
    sys.stdout = sys.stderr                 # nothing else may write on the protocol stream
    worker = None
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
            op = req.get('op')
            if op == 'init':
                worker = Worker(req)
                ans = {'pid': os.getpid()}
            elif op == 'quit':
                if worker:
                    worker.quit()
                try:
                    out.write(json.dumps({'ok': True, 'log': _drain()}) + '\n')
                    out.flush()
                except OSError:             # the manager closed the pipe after asking us to quit
                    pass
                break
            elif worker is None:
                raise RuntimeError('not initialized')
            elif op == 'watch':
                ans = worker.watch(req)
            elif op == 'tick':
                ans = worker.tick(req)
            elif op == 'reload':
                ans = worker.reload(req)
            else:
                raise ValueError(f"unknown op {op!r}")
            ans['ok'] = True
        except Exception as error:          # noqa: BLE001 - reported to the C++ manager, which logs it
            ans = {'ok': False, 'error': f"{type(error).__name__}: {error}"[:500],
                   'trace': traceback.format_exc()[-2000:]}
        ans['log'] = _drain()
        try:
            out.write(json.dumps(_jsonable(ans)) + '\n')
            out.flush()
        except OSError:                     # the manager is gone: so are we
            break
    return 0


if __name__ == '__main__':
    sys.exit(main())
