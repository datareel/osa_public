# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
What OSA SIP, TAM and FAM read from the news database (standard library only):

  news_for(symbol, since=None, kinds=None, days=None, limit=None)   the symbol's items, newest first
  summarize(items)                                                   count, tags, APIs, publishers, latest
  manager_state() / manager_fresh()                                  is the news manager running and polling?
  covered(symbol)                                                    did the manager poll this symbol recently?

`since` is a datetime, Unix time or ISO text; `days` counts back from now. Items come from
$OSA_DATA/db/news/by_symbol/<SYM>.json (store.py; news/by_symbol before the migration), which holds 90 days.
"""

from __future__ import annotations

import collections
import datetime
import json
import os
import time

from . import paths

try:
    import fcntl
except ImportError:             # not Unix
    fcntl = None
from .items import iso, parse_time, utc_now
from .store import _safe

FRESH_SEC = 180                 # a manager heartbeat older than this is a stopped or hung manager
COVERED_SEC = 1200              # a symbol polled by a per-symbol / batch API within this is covered


def _since_text(since=None, days=None):
    if days is not None:
        return iso(utc_now() - datetime.timedelta(days=float(days)))
    if since is None:
        return ''
    if isinstance(since, (int, float)):
        return iso(datetime.datetime.fromtimestamp(since, datetime.timezone.utc))
    ts = parse_time(since, eastern_if_naive=False) if not isinstance(since, datetime.datetime) else since
    if ts is None:
        return ''
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=datetime.timezone.utc)
    return iso(ts)


def news_for(symbol: str, since=None, kinds=None, days=None, limit=None, data=None) -> list:
    path = os.path.join(paths.by_symbol_root(data), f"{_safe(symbol)}.json")
    try:
        with open(path, encoding='utf-8') as handle:
            items = json.load(handle).get('items') or []
    except (OSError, ValueError):
        return []
    start = _since_text(since, days)
    kinds = set(kinds) if kinds else None
    out = [i for i in items if (not start or (i.get('time') or '') >= start)
           and (kinds is None or i.get('kind') in kinds)]
    out.sort(key=lambda i: i.get('time') or '', reverse=True)
    return out[:limit] if limit else out


def summarize(items) -> dict:
    tags = collections.Counter(t for i in items for t in i.get('tags') or [])
    apis = sorted({a for i in items for a in i.get('apis') or []})
    publishers = sorted({p for i in items for p in i.get('publishers') or [i.get('publisher')] if p})
    latest = max(items, key=lambda i: i.get('time') or '') if items else None
    kinds = collections.Counter(i.get('kind') for i in items)
    age_min = None
    if latest:
        ts = parse_time(latest['time'], eastern_if_naive=False)
        if ts is not None:
            age_min = max(0.0, (utc_now() - ts).total_seconds() / 60.0)
    return {'count': len(items), 'tags': dict(tags.most_common()), 'apis': apis, 'publishers': publishers,
            'kinds': dict(kinds), 'latest': latest, 'age_min': age_min}


def manager_running(root) -> bool:
    """The manager holds an flock on manager.lock while it runs."""
    path = os.path.join(root, 'manager.lock')
    if fcntl is None or not os.path.exists(path):
        return False
    with open(path, 'a+') as handle:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return True
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        return False


def manager_state(data=None) -> dict:
    root = paths.manager_root(data)
    try:
        with open(os.path.join(root, 'state.json'), encoding='utf-8') as handle:
            state = json.load(handle)
    except (OSError, ValueError):
        state = {}
    try:
        state['heartbeat_age'] = time.time() - os.path.getmtime(os.path.join(root, 'heartbeat'))
    except OSError:
        state['heartbeat_age'] = None
    state['running'] = manager_running(root)
    return state


def manager_fresh(data=None, max_age=FRESH_SEC) -> bool:
    st = manager_state(data)
    return st['running'] and st.get('heartbeat_age') is not None and st['heartbeat_age'] < max_age \
        and st.get('active', True) and not st.get('stopped') and not st.get('paused')


def watch_file(data=None) -> str:
    return os.path.join(paths.news_root(data), 'watch.json')


def read_watch(data=None) -> dict:
    try:
        with open(watch_file(data), encoding='utf-8') as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return {}


class Coverage:
    """covered(symbol): the manager is fresh and polled the symbol within max_age (read once, then cached)."""

    def __init__(self, data=None, max_age=COVERED_SEC, now=None):
        self.fresh = manager_fresh(data)
        self.max_age = max_age
        self.now = now or time.time()
        self.symbols = (read_watch(data).get('symbols') or {}) if self.fresh else {}

    def covered(self, symbol: str) -> bool:
        if not self.fresh:
            return False
        rec = self.symbols.get(symbol.upper()) or {}
        last = rec.get('polled') or 0
        return self.now - last < self.max_age


def covered(symbol: str, data=None) -> bool:
    return Coverage(data).covered(symbol)
