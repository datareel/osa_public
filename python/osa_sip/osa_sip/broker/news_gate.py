# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The news gate (personal, 2026-10-31): before every entry, long and short, in every SIP core, the trader looks at
the stock's fresh news in the OSA news database ($OSA_DATA/news, python/osa_news; a dev core reads production's)
and refuses an entry the news goes against:

  long   fresh down_lot / dumped news (the rating for this ticker: the hot list's checked rating of its entry,
         else the item's symbol_ratings entry, else the item's rating)
  short  fresh explode / up_lot news

Fresh = published in the last news_gate_hours. news_only_sessions (per core, default none): in those sessions a
long needs fresh explode / up_lot news and a short fresh down_lot / dumped news, nothing else is entered.
Settings: news_gate (default on), news_gate_hours (6), news_only_sessions ([] or any of pre, regular, post).

First the news gate table, $OSAvar/osa_monitor/realtime/news_gate.bin (cpp/osa_ingest, the DataReel 7 object
database's writer: per ticker the newest up and down item by gate rating, read with mmap in microseconds); when it
is missing, stale (no heartbeat for 10 s), being rebuilt or unreadable, or OSA_NEWS_GATE_TABLE=off: the JSON files
$OSA_DATA/db/news/by_symbol/<SYM>.json (each item's rating; news/by_symbol before the migration) and news/hot/hot_list.json (the checked rating), once per
ticker per cycle. Both give the same answers (tests/test_news_gate_table.py). No news database = no news = the gate
never refuses (and a news-only session enters nothing). Standard library only.
"""

from __future__ import annotations

import datetime
import json
import mmap
import os
import re
import struct
import time
from pathlib import Path

from ..news_paths import news_tree

UP = ('explode', 'up_lot')
DOWN = ('down_lot', 'dumped')


def symbol_rating(item: dict, ticker: str) -> str:
    """The item's rating for the ticker being traded (osa_news rating.gate_rating): its symbol_ratings entry (the
    store's per-symbol rate_for, 2026-11-11: a roundup's strong rating about another company is not this
    ticker's), else the item's own rating."""
    m = item.get('symbol_ratings')
    if isinstance(m, dict) and isinstance(m.get(ticker), str):
        return m[ticker]
    return str(item.get('rating') or '')


def news_root(data_dir) -> Path:
    main = os.environ.get('OSA_CORE_MAIN_DATA')
    return Path(main if main else data_dir) / 'news'


class GateTable:
    """The news gate table (cpp/osa_ingest/osa_gate_table.h), read only. lookup(ticker) -> (newest up item,
    newest down item) as dicts (None when there is none), or None when the table can't be used now."""
    HEADER = struct.Struct('<IIQqIIiI24x')
    ITEM = struct.Struct('<qQb7x96s')
    MAGIC, VERSION, SLOT = 0x474E534F, 1, 256
    NAMES = {3: 'explode', 2: 'up_lot', 1: 'up_little', -1: 'down_little', -2: 'down_lot', -3: 'dumped'}

    def __init__(self, path, max_age_sec: float = 10.0, clock=time.time):
        self.path, self.max_age_sec, self.clock = Path(path), max_age_sec, clock
        self.map = None
        try:
            with open(self.path, 'rb') as handle:
                self.map = mmap.mmap(handle.fileno(), 0, access=mmap.ACCESS_READ)
        except (OSError, ValueError):
            self.map = None

    @staticmethod
    def slot_of(ticker: str, slots: int) -> int:
        h = 2166136261
        for b in ticker.encode():
            h = ((h ^ b) * 16777619) & 0xFFFFFFFF
        return h % slots

    def _item(self, raw: bytes):
        ev, id64, rating, title = self.ITEM.unpack(raw)
        if not id64:
            return None
        when = datetime.datetime.fromtimestamp(ev / 1e6, datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
        return {'id': f"{id64:016x}", 'time': when, 'gate_rating': self.NAMES.get(rating, ''),
                'title': title.split(b'\0', 1)[0].decode('utf-8', 'replace')}

    def heartbeat(self):
        """The table's heartbeat (epoch seconds: the moment its contents are as of), or None when it is unreadable."""
        m = self.map
        if m is None or len(m) < 64:
            return None
        try:
            return self.HEADER.unpack_from(m, 0)[3] / 1e6
        except struct.error:
            return None

    def lookup(self, ticker: str):
        m = self.map
        if m is None or len(m) < 64:
            return None
        key = ticker.encode()[:15]
        for _ in range(50):
            magic, version, gen, beat, slots, size, _pid, _used = self.HEADER.unpack_from(m, 0)
            if magic != self.MAGIC or version != self.VERSION or size != self.SLOT or not slots or \
                    len(m) < 64 + slots * size:
                return None
            if gen & 1:
                time.sleep(0.0005)
                continue
            if self.clock() - beat / 1e6 > self.max_age_sec:
                return None                     # osa_ingest is not running: the JSON files
            i, found = self.slot_of(ticker, slots), None
            for _n in range(slots):
                off = 64 + i * size
                name = m[off:off + 16].split(b'\0', 1)[0]
                if not name:
                    break
                if name == key:
                    found = m[off + 16:off + 256]
                    break
                i = (i + 1) % slots
            if self.HEADER.unpack_from(m, 0)[2] != gen:
                continue                        # the writer changed slots meanwhile: again
            if found is None:
                return (None, None)
            return self._item(found[:120]), self._item(found[120:240])
        return None


def table_path(data_dir) -> Path:
    """news_gate.bin of the main data root's var (a dev core reads production's, like the news files)."""
    main = os.environ.get('OSA_CORE_MAIN_DATA')
    return Path(main or data_dir) / 'var' / 'osa_monitor' / 'realtime' / 'news_gate.bin'


def _iso(ts: datetime.datetime) -> str:
    return ts.astimezone(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


ISO = re.compile(r'^\d{4}-\d\d-\d\dT\d\d:\d\d')


def _ts(value) -> str:
    """An ISO UTC time string, else '' (never fresh): odd news data fails open."""
    return value if isinstance(value, str) and ISO.match(value) else ''


class NewsGate:
    def __init__(self, data_dir, settings, now=None):
        self.root = news_root(data_dir)
        self.settings = settings
        now = now or datetime.datetime.now(datetime.timezone.utc)
        if now.tzinfo is None:
            now = now.astimezone()
        hours = float(getattr(settings, 'news_gate_hours', 6.0))
        self.since = _iso(now - datetime.timedelta(hours=hours))
        self.now = _iso(now)
        self._now_ts = now.timestamp()      # the gate's own moment: the table answers only for it (_table_covers)
        self._since_ts = self._now_ts - hours * 3600                # a requeued item counts from its fresh_at (the 4:00:00 open), not before
        self._hot = None
        self._requeued = {}
        self._cache = {}
        self.data_dir = data_dir
        # OSA_NEWS_GATE_TABLE=off is read now, when the gate is made (a later change of the variable does not
        # switch a gate that exists); the table itself opens at the first reason(). False = JSON files only.
        self._table = False if os.environ.get('OSA_NEWS_GATE_TABLE', '').lower() in ('off', '0', 'no') else None
        self.source = 'json'                # where the last answer came from: table | json

    def hot(self) -> dict:
        """{(item id, SYMBOL): the checked rating} of the hot list (an entry is one symbol of an item: a roundup's
        checked rating for one company is not another company's)."""
        if self._hot is None:
            self._hot = {}
            try:
                doc = json.loads((self.root / 'hot' / 'hot_list.json').read_text(encoding='utf-8'))
                for e in doc.get('items') or []:
                    if e.get('rating_after'):
                        sym = e.get('symbol') or str(e.get('key') or '').partition(':')[2]
                        self._hot[(e.get('id'), str(sym or '').upper())] = e['rating_after']   # '': any symbol
                    if e.get('fresh_at'):       # read while the market was closed, fresh from the open
                        self._requeued.setdefault(str(e.get('symbol', '')).upper(), []).append(e)
            except Exception:                   # noqa: BLE001 - fail open: a bad hot list or queue is no news
                self._hot, self._requeued = {}, {}
        return self._hot

    def fresh(self, ticker: str) -> list:
        """The ticker's items published since news_gate_hours ago, newest first, each with its gate rating."""
        t = str(ticker or '').upper()
        if t in self._cache:
            return self._cache[t]
        try:
            items = self._fresh(t)
        except Exception:                   # noqa: BLE001 - fail open: bad news data never refuses or stops a cycle
            items = []
        self._cache[t] = items
        return items

    def _fresh(self, t: str) -> list:
        items = []
        name = re.sub(r'[^A-Z0-9.\-^]', '_', t)
        try:
            doc = json.loads((news_tree(self.root, 'by_symbol') / f"{name}.json").read_text(encoding='utf-8'))
            for i in doc.get('items') or []:
                subs = i.get('subjects')
                if subs is not None and t not in subs:
                    continue                # a story only mentioning the company (osa_news subject.py)
                if _ts(i.get('time')) and _ts(i.get('time')) >= self.since:
                    items.append({**i, 'time': _ts(i.get('time')),
                                  'gate_rating': str(self.hot().get((i.get('id'), t)) or self.hot().get((i.get('id'), ''))
                                                     or symbol_rating(i, t))})
        except (OSError, ValueError, AttributeError):
            pass
        self.hot()
        seen = {i.get('id') for i in items}
        for e in self._requeued.get(t, []):     # the weekend's news counts from the 4:00 open
            try:
                fresh = _ts(e.get('fresh_at'))
                if fresh and self.since <= fresh <= self.now and e.get('id') not in seen:
                    items.append({'id': e.get('id'), 'time': _ts(e['fresh_at']), 'title': e.get('title', ''),
                                  'rating': e.get('rating'),
                                  'gate_rating': str(e.get('rating_after') or e.get('rating') or ''),
                                  'kind': e.get('kind'), 'subjects': [t]})
            except Exception:               # noqa: BLE001 - a bad queued item is skipped
                continue
        items.sort(key=lambda i: i.get('time') or '', reverse=True)
        return items

    def _first(self, ticker, ratings):
        return next((i for i in self.fresh(ticker) if i.get('gate_rating') in ratings), None)

    def table(self):
        if self._table is None:
            try:
                self._table = GateTable(table_path(self.data_dir))
            except Exception:               # noqa: BLE001 - the JSON files then
                self._table = False
        return self._table or None

    # osa_ingest keeps items of the last 80 h in the table (osa_ingest.cpp publish(): longer than news_gate_hours)
    TABLE_KEEP_SEC = 80 * 3600

    def _table_covers(self, t) -> bool:
        """Is the table (its contents are as of its heartbeat, osa_ingest's clock) good for this gate's `now`? Not
        when the gate's moment is later than the heartbeat (a requeued item due by then is not in it yet) or its
        look-back starts before what the table keeps (a replay of an earlier day: the JSON files then)."""
        beat = t.heartbeat()
        if beat is None:
            return True                     # lookup() refuses it anyway
        return self._now_ts <= beat + t.max_age_sec and self._since_ts >= beat - self.TABLE_KEEP_SEC

    def _newest(self, ticker: str):
        """(newest fresh up item, newest fresh down item) from the table, or None (then the JSON files)."""
        t = self.table()
        if t is None:
            return None
        try:
            if not self._table_covers(t):
                return None
            r = t.lookup(str(ticker or '').upper())
        except Exception:                   # noqa: BLE001
            return None
        if r is None:
            return None
        if any(i and i['time'] > self.now for i in r):
            # the table is ahead of this gate's moment (osa_ingest's clock passed a requeued item's fresh_at, or a
            # story came in after `now`); it keeps only the newest items, so the JSON files decide (a requeued item
            # counts there from its fresh_at as of `now`; a story newer than `now` still counts, as it always did)
            return None
        return tuple(i if i and i['time'] >= self.since else None for i in r)

    @staticmethod
    def _says(item) -> str:
        return f"{item.get('gate_rating')} news {str(item.get('time') or '')[11:16]}Z: {str(item.get('title', ''))[:90]}"

    def _finder(self, ticker: str):
        """first(ticker, UP | DOWN) -> the newest fresh item of those ratings: the table's when it answers, else the
        JSON files'."""
        newest = self._newest(ticker)
        self.source = 'json' if newest is None else 'table'
        if newest is None:
            return self._first
        up, down = newest

        def first(_ticker, ratings):
            return up if ratings is UP else down
        return first

    def qualifying(self, ticker: str, side: str = 'long'):
        """The newest fresh item that qualifies a news-based entry (a long: explode / up_lot within news_gate_hours),
        or None when there is none or fresh news goes against it (the personal quota's news basis, personal_quota.py)."""
        against, wanted = (DOWN, UP) if side == 'long' else (UP, DOWN)
        first = self._finder(ticker)
        if first(ticker, against):
            return None
        return first(ticker, wanted)

    def reason(self, ticker: str, side: str, phase: str | None, news_only: bool = True) -> str:
        """'' when the entry may go ahead, else why the news gate refuses it. side: long | short. news_only False:
        news_only_sessions does not apply (a fast 3x ETF: no news of its own; etf_news_only_exempt)."""
        s = self.settings
        against, wanted = (DOWN, UP) if side == 'long' else (UP, DOWN)
        first = self._finder(ticker)
        if getattr(s, 'news_gate', True):
            bad = first(ticker, against)
            if bad:
                return f"news gate: {self._says(bad)}"
        if news_only and phase and phase in (getattr(s, 'news_only_sessions', None) or []):
            if not first(ticker, wanted):
                return (f"news_only_sessions ({phase}): no fresh {' / '.join(wanted)} news in "
                        f"{getattr(s, 'news_gate_hours', 6.0):g} h")
        return ''
