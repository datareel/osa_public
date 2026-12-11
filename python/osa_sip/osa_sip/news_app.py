# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
OSA News (Tk): the live view of the OSA news database, the DEV port of osa_prod's C++ cpp/osa_news/osa_news.cpp
(version 0.16). Read only.

Items tab: every item of the day, newest first, coloured by its rating (explode, up_lot, up_little, down_little,
down_lot, dumped); hot list items in bold with their instant check's verdict. Filters: day, rating, source (news
API), session, ticker (prefix), hot only, and Queued (the weekend / holiday queue: the hot list entries read while
the market was closed, queued for the next 4:00 recheck, or rechecked: fresh or dropped). The selected item's
details: title, time, symbols, rating and rule, publisher, sources, summary, link, its hot check, and the technical
check of its tickers on the SIP lists. Status bar: the news manager and the runners.

The day is read like the C++ window reads it: from the day's OSA realtime object database (osa_ingest:
$OSAvar/osa_monitor/realtime/<day>, else db/realtime/<day>, else the var archive) while its writer beats (or for a
past day), up to its commit point, with the day's last hot list, news manager and runners snapshots; else from the
day file (db/news/store/<day>/news.jsonl) and news/hot/hot_list.json, news/hot/runners.json and the manager's
state.json. Stories / World / Calendar tabs: the day's market stories, world events and calendar entries from the
news object database ($OSAvar/osa_news_db/oodb, then $OSAdb/news/oodb), read only through DataReel's Python package;
double-click a link to go to its story, event or calendar entry.

Double-click (or Enter on) an item, or Buy long / Sell short, to open DEV's manual order window
(automate/osa_manual_trade_gui.sh gui --ticker T --side S) for its ticker; it only starts filled in and this window
never places an order.

  automate/osa_news_gui.sh [--data=DIR] [--day=YYYY-MM-DD] [--rating=R] [--source=API] [--session=NAME]
                           [--ticker=SYM] [--hot] [--queued] [--tab=items|stories|world|calendar] [--select=N]
                           [--dump] [--smoke] [--version]

`--dump` (and `--dump --tab=...`, `--dump --queued`) prints the same CSV as the C++ `osa_news --dump`.

NOTICE: Rules based automation from public market data. It is not financial advice.
"""
from __future__ import annotations

import calendar
import functools
import json
import math
import os
import re
import struct
import subprocess
import sys
import time
import zlib

from .sip_app import (REPO, atol, c_wday, default_data_root, last_tech_refusal, news_configured, pick, tech_rows,
                      tech_text, NEWS_NOT_CONFIGURED)

VERSION = '0.16'
DESCRIPTION = 'OSA monitor: news'
WM_CLASS = 'osa_news_tk'
TITLE = 'OSA news'

RATINGS = ('explode', 'up_lot', 'up_little', 'down_little', 'down_lot', 'dumped')
SESSIONS = ('Pre-market', 'Day', 'After hours', 'Overnight')


# ----------------------------------------------------------------------------------------------------------------
# nlohmann::json as the C++ reads it
# ----------------------------------------------------------------------------------------------------------------
def _no_constant(name):
    raise ValueError(name)


def parse_json(text):
    """A JSON document as nlohmann parses it: NaN / Infinity refused (None when it is not JSON)"""
    try:
        return json.loads(text, parse_constant=_no_constant)
    except (ValueError, RecursionError):
        return None


def _is_num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _dump(v) -> str:
    """nlohmann's dump(): compact, keys sorted (its objects are std::map)"""
    return json.dumps(v, separators=(',', ':'), sort_keys=True, ensure_ascii=False)


def jstr(j, key) -> str:
    """JStr: a string member, '' for missing / null, else its JSON text"""
    if not isinstance(j, dict) or key not in j or j[key] is None:
        return ''
    v = j[key]
    return v if isinstance(v, str) else _dump(v)


def jnum(j, key, dflt=0.0) -> float:
    if not isinstance(j, dict):
        return dflt
    v = j.get(key)
    return float(v) if _is_num(v) else dflt


def str_list(j, key) -> list:
    v = j.get(key) if isinstance(j, dict) else None
    return [s for s in v if isinstance(s, str)] if isinstance(v, list) else []


def _is_true(j, key) -> bool:
    return isinstance(j, dict) and j.get(key) is True


def fmt(f: str, v: float) -> str:
    return f % v


def clock_text(secs: int, with_seconds: bool) -> str:
    if secs < 0:
        return '--:--'
    if with_seconds:
        return '%02d:%02d:%02d' % (secs // 3600, (secs // 60) % 60, secs % 60)
    return '%02d:%02d' % (secs // 3600, (secs // 60) % 60)


# ----------------------------------------------------------------------------------------------------------------
# The news model (no GUI)
# ----------------------------------------------------------------------------------------------------------------
class NewsItem:
    __slots__ = ('id', 'time', 'title', 'summary', 'url', 'publisher', 'kind', 'rating', 'rule', 'symbols', 'apis',
                 'tags', 'subjects', 'has_subjects', 'conf', 'secs', 'et_day', 'hot', 'q_state', 'q_recheck',
                 'q_after', 'q_seen')

    def __init__(self):
        self.id = self.time = self.title = self.summary = self.url = self.publisher = self.kind = ''
        self.rating = self.rule = ''
        self.symbols, self.apis, self.tags, self.subjects = [], [], [], []
        self.has_subjects = False
        self.conf = 0.0
        self.secs = -1
        self.et_day = ''
        self.hot = None
        self.q_state = self.q_recheck = self.q_after = self.q_seen = ''


_ISO = re.compile(r'\s*([+-]?\d{1,4})-\s*([+-]?\d{1,2})-\s*([+-]?\d{1,2})T\s*([+-]?\d{1,2}):\s*([+-]?\d{1,2}):'
                  r'\s*([+-]?\d{1,2})')


def iso_time(iso: str) -> int:
    """UTC 'YYYY-MM-DDTHH:MM:SS...' -> seconds since the epoch (-1 when not a time)"""
    if len(iso.encode('utf-8', 'surrogateescape')) < 19:
        return -1
    m = _ISO.match(iso)
    if not m:
        return -1
    y, mo, d, h, mi, s = (int(x) for x in m.groups())
    try:
        return calendar.timegm((y, mo, d, h, mi, s, 0, 0, 0))
    except (ValueError, OverflowError):
        return -1


def eastern_time(iso: str) -> tuple:
    """UTC ISO time -> (US Eastern day, clock seconds); ('', -1) when not a time (TZ is America/New_York)"""
    t = iso_time(iso)
    if t < 0 and (len(iso.encode('utf-8', 'surrogateescape')) < 19 or not _ISO.match(iso)):
        return '', -1
    try:
        lt = time.localtime(t)
    except (OverflowError, OSError, ValueError):
        return '', -1
    return time.strftime('%Y-%m-%d', lt), lt.tm_hour * 3600 + lt.tm_min * 60 + lt.tm_sec


def session_of(secs: int) -> str:
    if secs < 0:
        return ''
    if 4 * 3600 <= secs < 9 * 3600 + 1800:
        return SESSIONS[0]
    if 9 * 3600 + 1800 <= secs < 16 * 3600:
        return SESSIONS[1]
    if 16 * 3600 <= secs < 20 * 3600:
        return SESSIONS[2]
    return SESSIONS[3]


def item_from(j: dict) -> NewsItem:
    n = NewsItem()
    n.id, n.time, n.title, n.summary = jstr(j, 'id'), jstr(j, 'time'), jstr(j, 'title'), jstr(j, 'summary')
    n.url, n.publisher, n.kind = jstr(j, 'url'), jstr(j, 'publisher'), jstr(j, 'kind')
    n.rating, n.rule, n.conf = jstr(j, 'rating'), jstr(j, 'rating_rule'), jnum(j, 'rating_conf')
    n.symbols, n.apis, n.tags = str_list(j, 'symbols'), str_list(j, 'apis'), str_list(j, 'tags')
    n.has_subjects = isinstance(j.get('subjects'), list)
    n.subjects = str_list(j, 'subjects')
    n.et_day, n.secs = eastern_time(n.time)
    return n


def news_root(root: str) -> str:
    return root + '/news'


def store_root(root: str) -> str:
    return pick(root + '/db/news/store', news_root(root) + '/store')


def var_dir(root: str) -> str:
    return os.environ.get('OSAvar') or root + '/var'


def db_root(root: str) -> str:
    return os.environ.get('OSAdb') or root + '/db'


def day_file(root: str, day: str) -> str:
    return store_root(root) + '/' + day + '/news.jsonl'


def eastern_today() -> str:
    return time.strftime('%Y-%m-%d', time.localtime())


def eastern_fmt(t: float, f: str) -> str:
    return time.strftime(f, time.localtime(t))


# ---- the weekend / holiday queue (python/osa_news hot.py requeue, manager.py open_queue) ----
def holidays(root: str) -> set:
    out = set()
    etc = os.environ.get('OSAetc') or root + '/etc'
    for f in ('/osa_sip_manager/config.json', '/osa_news_manager/config.json'):
        path = etc + f if os.path.exists(etc + f) else var_dir(root) + f
        try:
            with open(path, encoding='utf-8') as fh:
                j = parse_json(fh.read())
        except OSError:
            continue
        if isinstance(j, dict) and isinstance(j.get('holidays'), list):
            out.update(d for d in j['holidays'] if isinstance(d, str))
    return out


def trading_day(t: float, hol: set) -> bool:
    lt = time.localtime(t)
    return 1 <= c_wday(lt) <= 5 and eastern_fmt(t, '%Y-%m-%d') not in hol


def market_hours(t: float, hol: set) -> bool:
    lt = time.localtime(t)
    return trading_day(t, hol) and 4 <= lt.tm_hour < 20


def next_open(now: float, hol: set) -> int:
    """The first trading day's 4:00 US Eastern still to come"""
    for d in range(15):
        lt = time.localtime(now + d * 86400)
        opened = int(time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 4, 0, 0, 0, 0, -1)))
        if opened > now and trading_day(opened, hol):
            return opened
    return -1


def queue_item(e: dict, state: str, recheck: str) -> NewsItem:
    n = NewsItem()
    n.id, n.title, n.url, n.publisher = jstr(e, 'id'), jstr(e, 'title'), jstr(e, 'url'), jstr(e, 'publisher')
    n.kind, n.rating, n.rule, n.conf = jstr(e, 'kind'), jstr(e, 'rating'), jstr(e, 'rule'), jnum(e, 'conf')
    n.time = jstr(e, 'published')
    sym = jstr(e, 'symbol')
    n.symbols, n.subjects, n.has_subjects = [sym], [sym], True
    n.apis, n.tags = str_list(e, 'apis'), str_list(e, 'tags')
    n.et_day, n.secs = eastern_time(n.time)
    n.hot = e
    n.q_state, n.q_recheck = state, recheck
    n.q_after = e['rating_after'] if isinstance(e.get('rating_after'), str) else ''
    seen = iso_time(jstr(e, 'seen'))
    n.q_seen = '' if seen < 0 else eastern_fmt(seen, '%a %m/%d %H:%M')
    return n


def queue_items(entries: list, now: float, hol: set) -> list:
    out = []
    opened = next_open(now, hol)
    at = '?' if opened < 0 else eastern_fmt(opened, '%a %m/%d 04:00')
    for e in entries:
        if not isinstance(e, dict):
            continue
        seen = iso_time(jstr(e, 'seen'))
        if seen < 0:
            continue
        req = jstr(e, 'requeued_at')
        if not req:
            if not market_hours(seen, hol) and seen >= now - 7 * 86400:
                out.append(queue_item(e, 'queued', 'recheck ' + at))
            continue
        rq = iso_time(req)
        fresh = jstr(e, 'fresh_at')
        if jstr(e, 'requeued_for') == 'night':
            if seen >= now - 7 * 86400:
                out.append(queue_item(e, 'night' if fresh else 'dropped',
                                      ('fresh tonight, ' if fresh else 'dropped at ' + eastern_fmt(rq, '%a %H:%M') + ', ')
                                      + 'recheck ' + at))
            continue
        if rq < 0 or rq < now - 86400:
            continue
        if fresh:
            out.append(queue_item(e, 'fresh', 'fresh from ' + eastern_fmt(iso_time(fresh), '%a %H:%M')))
        else:
            out.append(queue_item(e, 'dropped', 'dropped at ' + eastern_fmt(rq, '%a %H:%M')))

    def rank(st):
        return 0 if st == 'night' else 1 if st == 'queued' else 2 if st == 'fresh' else 3

    def cmp(a, b):
        ra, rb = rank(a.q_state), rank(b.q_state)
        if ra != rb:
            return ra - rb
        sa, sb = jstr(a.hot, 'seen'), jstr(b.hot, 'seen')
        return -1 if sa > sb else 1 if sa < sb else 0
    out.sort(key=functools.cmp_to_key(cmp))
    return out


def queue_row(n: NewsItem) -> list:
    rating = n.rating + ('' if not n.q_after or n.q_after == n.rating else ' -> ' + n.q_after)
    return [n.q_seen[10:] if len(n.q_seen) > 10 else n.q_seen, n.q_seen[:9], ' '.join(n.symbols), rating, n.q_state,
            n.title, 'conf %.2f' % n.conf, '+'.join(n.apis), n.q_recheck]


# ---- the days ----
def _is_day_name(d: str) -> bool:
    return len(d) == 10 and d[4] == '-' and d[7] == '-'


def _subdirs(path: str) -> list:
    try:
        return [e for e in os.scandir(path) if e.is_dir()]
    except OSError:
        return []


def db_days(root: str) -> list:
    out = [e.name for e in _subdirs(db_root(root) + '/realtime') if _is_day_name(e.name)]
    mon = var_dir(root) + '/osa_monitor'
    out += [e.name for e in _subdirs(mon + '/realtime') if _is_day_name(e.name)]
    for y in _subdirs(mon + '/archive'):
        for m in _subdirs(y.path):
            for d in _subdirs(m.path):
                out.append(y.name + '-' + m.name + '-' + d.name)
    return out


def store_days(root: str) -> list:
    out = db_days(root)
    out += [e.name for e in _subdirs(store_root(root)) if _is_day_name(e.name)]
    return sorted(set(out), reverse=True)


# ---- the OSA realtime object database (osa_ingest; cpp/osa_ingest/osa_db_reader.h) ----
RECORD_MAGIC = 0x5241534F
COMMIT_MAGIC = 0x4D43534F
RECORD_HEADER = struct.Struct('<IHHqqQQHbBBBHQII')
COMMIT = struct.Struct('<IIQQQqqi12s')
KIND_NEWS_ITEM, KIND_HOT_ENTRY, KIND_HOT_EVENT, KIND_HOT_STATE, KIND_NEWS_STATUS, KIND_RUNNERS = 1, 2, 3, 4, 5, 6
from .hot_delta import KIND_HOT_DELTA, hot_apply  # noqa: E402  (12/09: the hot list's changes-only records)


def _has_day(d: str) -> bool:
    return any(os.path.exists(d + f) for f in ('/commit.bin', '/events.sqlite', '/events.gxd'))


def realtime_day_dir(realtime_root: str, day: str, db_realtime: str = '') -> str:
    live = realtime_root + '/' + day
    if _has_day(live):
        return live
    if len(day) != 10:
        return ''
    if not db_realtime:
        db_realtime = (os.environ['OSAdb'] + '/realtime' if os.environ.get('OSAdb')
                       else os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(realtime_root))), 'db',
                                         'realtime'))
    pub = db_realtime + '/' + day
    if _has_day(pub):
        return pub
    arc = os.path.join(os.path.dirname(realtime_root), 'archive', day[0:4], day[5:7], day[8:10])
    return arc if _has_day(arc) else ''


class DayReader:
    """A day of the realtime object database: every committed record in the order it was written, then the new
    ones as the writer commits them (the datareel backend; a day kept in SQLite is not read here)"""

    def __init__(self):
        self.db = None
        self.dir = ''
        self.last_seq = 0
        self.last_addr = 0

    def open(self, root: str, day: str, db_realtime: str = '') -> bool:
        self.close()
        self.last_seq = self.last_addr = 0
        d = realtime_day_dir(root, day, db_realtime) or root + '/' + day
        if os.path.exists(d + '/events.sqlite'):
            return False
        c = self._commit(d)
        if not c or c[0] != COMMIT_MAGIC:
            return False
        try:
            import datareel
            self.db = datareel.Database(d + '/events.gxd', readonly=True)
        except Exception:                       # no datareel package, or the file will not open
            self.db = None
            return False
        self.dir = d
        return True

    def close(self):
        if self.db is not None:
            try:
                self.db.close()
            except Exception:
                pass
        self.db = None

    @staticmethod
    def _commit(d: str):
        try:
            with open(d + '/commit.bin', 'rb') as f:
                b = f.read(COMMIT.size)
        except OSError:
            return None
        return COMMIT.unpack(b) if len(b) == COMMIT.size else None

    def is_open(self) -> bool:
        return self.db is not None

    def heartbeat(self) -> int:
        c = self._commit(self.dir) if self.db is not None else None
        return c[6] if c else 0

    def wait_idle(self, ms: int = 2000) -> bool:
        waited = 0
        while self.db is not None:
            c = self._commit(self.dir)
            if not c or not (c[2] & 1):
                return True
            if waited >= ms:
                return False
            time.sleep(0.002)
            waited += 2
        return False

    def poll(self, fn) -> int:
        if self.db is None:
            return 0
        c = self._commit(self.dir)
        if not c or c[2] & 1:
            return 0
        upto, eof = c[4], c[5]
        if upto <= self.last_seq:
            return 0
        import datareel
        try:                                    # the file grew since it was opened: open it again
            self.db.close()
            self.db = datareel.Database(self.dir + '/events.gxd', readonly=True)
            addrs = self.db.addresses()
        except Exception:
            return 0
        n = 0
        for a in addrs:
            if a <= self.last_addr:
                continue
            if a >= eof:
                break
            try:
                b = self.db.read(a)
            except Exception:
                break
            if len(b) < 64:
                break
            h = RECORD_HEADER.unpack_from(b, 0)
            if h[0] != RECORD_MAGIC or h[5] > upto:
                break
            plen = h[15]
            payload = b[64:64 + plen]
            if len(payload) != plen or (zlib.crc32(payload) & 0xFFFFFFFF) != h[14]:
                break
            self.last_addr, self.last_seq = a, h[5]
            fn(h[2], payload)
            n += 1
        return n


class NewsSource:
    """The day's items: from the realtime object database when the day has one and its writer is alive (or the
    day is past), else read on from the day file's last offset each poll"""
    ITEMS, HOT, STATUS = 1, 2, 4

    def __init__(self):
        self.root = self.day = self.path = ''
        self.db = DayReader()
        self.use_db = False
        self.items: dict = {}
        self.hot: dict = {}
        self.hot_entries: list = []
        self.holidays: set = set()
        self.offset = 0
        self.hot_mtime = self.state_mtime = self.runners_mtime = 0
        self.state = None
        self.runners = None
        self.snap_hot = self.snap_state = self.snap_runners = False
        self.hot_cur = None                     # 12/09: the last whole hot list copy and the deltas after it
        self.event_hot: dict = {}
        self.event_order: list = []

    def open(self, root: str, day: str):
        self.root, self.day, self.path = root, day, day_file(root, day)
        self.items, self.hot, self.hot_entries, self.offset = {}, {}, [], 0
        self.hot_mtime = self.state_mtime = self.runners_mtime = 0
        self.snap_hot = self.snap_state = self.snap_runners = False
        self.hot_cur = None
        self.event_hot, self.event_order = {}, []
        self.state = self.runners = None
        self.holidays = holidays(root)
        self.use_db = self.db.open(var_dir(root) + '/osa_monitor/realtime', day, db_root(root) + '/realtime')
        if self.use_db:
            self.db.wait_idle()
        self.poll()

    def db_alive(self) -> bool:
        if not self.use_db:
            return False
        if self.day != eastern_today():
            return True
        return int(time.time()) * 1000000 - self.db.heartbeat() < 10 * 1000000

    def mode(self) -> str:
        if not self.use_db:
            return 'day file and the JSON files (no object database for the day, or its writer is down)'
        if self.snap_hot:
            return 'object database'
        return "object database (hot list from the day's hot events)"

    def set_hot(self, doc) -> bool:
        now, allv = {}, []
        if isinstance(doc, dict) and isinstance(doc.get('items'), list):
            for e in doc['items']:
                allv.append(e)
                i = jstr(e, 'id')
                if i and (i not in now or e.get('check') is not None):
                    now[i] = e
        if now == self.hot and allv == self.hot_entries:
            return False
        self.hot, self.hot_entries = now, allv
        return True

    def on_hot_event(self, e: dict):
        key, ev = jstr(e, 'key'), jstr(e, 'event')
        i = key.split(':', 1)[0]
        if not i:
            return
        if i not in self.event_hot:
            self.event_order.append(i)
            self.event_hot[i] = {}
        h = self.event_hot[i]
        if ev == 'hot':
            for k, v in e.items():
                if k != 'event':
                    h[k] = v
            h['id'] = i
        elif ev == 'checked':
            h['check'] = {k: v for k, v in e.items() if k not in ('event', 'key')}
            if 'rating_after' in e:
                h['rating_after'] = e['rating_after']
            if 'symbol' not in h:
                h['symbol'] = jstr(e, 'symbol')
            h['id'] = i
        elif ev == 'requeued':
            for k in ('requeued_for', 'fresh_at', 'requeued_at'):
                if k in e:
                    h[k] = e[k]
            h['id'] = i
        elif ev == 'ordered':
            h['ordered'] = jstr(e, 'ordered')
            h['id'] = i

    @staticmethod
    def _read_json(p):
        try:
            with open(p, 'rb') as f:
                return True, parse_json(f.read().decode('utf-8'))
        except (OSError, UnicodeDecodeError):
            return False, None

    def poll(self) -> int:
        changed = 0
        if self.use_db and not self.db_alive():      # osa_ingest stopped: the day file and the JSON files
            self.use_db = False
            self.db.close()
            self.offset = 0
            self.hot_mtime = self.state_mtime = self.runners_mtime = 0
        if self.use_db:
            got = {'events': False, 'hot': None, 'state': None, 'runners': None, 'changed': 0}

            def on(kind, payload):
                try:
                    j = parse_json(payload.decode('utf-8'))
                except UnicodeDecodeError:
                    return
                if j is None:
                    return
                if kind == KIND_NEWS_ITEM:
                    n = item_from(j) if isinstance(j, dict) else None
                    if n and n.id:
                        self.items[n.id] = n
                    got['changed'] |= self.ITEMS
                elif kind in (KIND_HOT_ENTRY, KIND_HOT_EVENT):
                    if isinstance(j, dict):
                        self.on_hot_event(j)
                    got['events'] = True
                elif kind == KIND_HOT_STATE:
                    self.hot_cur = got['hot'] = j
                elif kind == KIND_HOT_DELTA:
                    nxt = hot_apply(self.hot_cur, j) if self.hot_cur is not None else None
                    if nxt is not None:
                        self.hot_cur = got['hot'] = nxt
                elif kind == KIND_NEWS_STATUS:
                    got['state'] = j
                elif kind == KIND_RUNNERS:
                    got['runners'] = j
            if self.db.poll(on) > 0:
                changed |= got['changed']
                if got['hot'] is not None:
                    self.snap_hot = True
                    if self.set_hot(got['hot']):
                        changed |= self.HOT
                elif got['events'] and not self.snap_hot:
                    doc = {'items': [self.event_hot[i] for i in reversed(self.event_order)]}
                    if self.set_hot(doc):
                        changed |= self.HOT
                if got['state'] is not None:
                    self.snap_state, self.state = True, got['state']
                    changed |= self.STATUS
                if got['runners'] is not None:
                    self.snap_runners, self.runners = True, got['runners']
                    changed |= self.STATUS
            return changed
        try:
            with open(self.path, 'rb') as f:
                f.seek(0, 2)
                size = f.tell()
                if size < self.offset:
                    self.items, self.offset = {}, 0
                if size > self.offset:
                    f.seek(self.offset)
                    data = f.read(size - self.offset)
                    end = data.rfind(b'\n')
                    if end >= 0:
                        for line in data[:end + 1].split(b'\n'):
                            if not line:
                                continue
                            try:
                                j = parse_json(line.decode('utf-8'))
                            except UnicodeDecodeError:
                                continue
                            if isinstance(j, dict):
                                n = item_from(j)
                                if n.id:
                                    self.items[n.id] = n
                        self.offset += end + 1
                        changed |= self.ITEMS
        except OSError:
            pass
        hp = news_root(self.root) + '/hot/hot_list.json'
        mt = _mtime(hp)
        if mt != self.hot_mtime:
            self.hot_mtime = mt
            _ok, doc = self._read_json(hp)
            if self.set_hot(doc):
                changed |= self.HOT
        for rel, attr in (('/../var/osa_news_manager/state.json', 'state_mtime'), ('/hot/runners.json', 'runners_mtime')):
            p = news_root(self.root) + rel
            m = _mtime(p)
            if m != getattr(self, attr):
                setattr(self, attr, m)
                ok, doc = self._read_json(p)
                if ok and doc is not None:
                    if 'runners' in rel:
                        self.runners = doc
                    else:
                        self.state = doc
                changed |= self.STATUS
        return changed


def _mtime(p) -> int:
    try:
        return int(os.stat(p).st_mtime)
    except OSError:
        return 0


class Filter:
    def __init__(self, rating='', source='', session='', ticker='', hot_only=False):
        self.rating, self.source, self.session, self.ticker, self.hot_only = rating, source, session, ticker, hot_only

    def passes(self, n: NewsItem, is_hot: bool) -> bool:
        if self.hot_only and not is_hot:
            return False
        if self.rating and n.rating != self.rating:
            return False
        if self.source and self.source not in n.apis:
            return False
        if self.session and session_of(n.secs) != self.session:
            return False
        if self.ticker and not any(s.startswith(self.ticker) for s in n.symbols):
            return False
        return True


def visible(src: NewsSource, f: Filter) -> list:
    """Items of the day that pass the filter, newest first"""
    out = [n for _k, n in sorted(src.items.items()) if n.et_day == src.day and f.passes(n, n.id in src.hot)]

    def cmp(a, b):
        if a.time != b.time:
            return -1 if a.time > b.time else 1
        return -1 if a.id < b.id else 1 if a.id > b.id else 0
    out.sort(key=functools.cmp_to_key(cmp))
    return out


def volume_after5(c) -> float:
    va = c.get('volume_after') if isinstance(c, dict) else None
    if not isinstance(va, dict) or not isinstance(va.get('5'), dict):
        return 0.0
    return jnum(va['5'], 'ratio')


def check_text(hot) -> str:
    if hot is None or not isinstance(hot, dict) or hot.get('check') is None:
        return '' if hot is None else 'HOT (checking)'
    c = hot['check']
    out = 'HOT ' + jstr(c, 'verdict') + ' -> ' + jstr(c, 'rating_after')
    src = jstr(c['quote'], 'source') if isinstance(c, dict) and isinstance(c.get('quote'), dict) else ''
    if src:
        out += '  sip' if src == 'alpaca_sip' else '  ' + src
    v5 = volume_after5(c)
    if v5 > 0:
        out += ' %.1fx' % v5
    if _is_true(c, 'provisional'):
        out += ' P'
    return out


def check_fields(e: dict, c: dict) -> str:
    t = []
    q = c['quote'] if isinstance(c.get('quote'), dict) else {}
    src = jstr(q, 'source')
    if src:
        line = 'Bars: ' + src
        if jstr(q, 'fallback'):
            line += ' (' + jstr(q, 'fallback') + ')'
        if _is_num(c.get('lag_sec')):
            line += ', ' + '%.0f' % c['lag_sec'] + ' s behind'
        t.append(line + '\n')
    va = c.get('volume_after')
    if isinstance(va, dict) and va:
        line = 'Volume after the news:'
        for m in ('1', '5', '15', '30'):
            if isinstance(va.get(m), dict):
                mv = va[m].get('move')
                line += '  ' + m + ' min ' + '%.1fx' % jnum(va[m], 'ratio') + (' (%+.1f%%)' % (100 * mv) if _is_num(mv) else '')
        t.append(line + '\n')
    if _is_true(c, 'provisional'):
        t.append('Provisional: ' + jstr(c, 'provisional_why') +
                 ('' if not jstr(e, 'real_rating') else '; the last real check said ' + jstr(e, 'real_rating')) + '\n')
    if _is_num(e.get('run_prob')):
        t.append('Run probability: ' + '%.0f%%' % (100 * e['run_prob']) + '\n')
    o = c.get('options')
    if isinstance(o, dict) and _is_num(o.get('call_volume')):
        line = ('Options (' + jstr(o, 'source') + '): calls ' + '%.0f' % jnum(o, 'call_volume') + ', puts ' +
                '%.0f' % jnum(o, 'put_volume'))
        if _is_num(o.get('call_put_ratio')):
            line += ', ratio ' + '%.2f' % jnum(o, 'call_put_ratio')
        line += ', near calls ' + '%.0f' % jnum(o, 'ntm_short_calls')
        if _is_num(o.get('jump')):
            line += ', jump ' + '%+.0f' % jnum(o, 'jump')
        t.append(line + '\n')
    sh = c.get('shadow')
    if isinstance(sh, dict):
        line = 'Yahoo shadow:'
        if jstr(sh, 'error'):
            line += ' ' + jstr(sh, 'error')
        if _is_num(sh.get('lag_sec')):
            line += ' ' + '%.0f' % jnum(sh, 'lag_sec') + ' s behind'
        s5 = volume_after5(sh)
        if s5 > 0:
            line += ', 5 min ' + '%.1fx' % s5
        t.append(line + '\n')
    return ''.join(t)


def item_row(n: NewsItem, hot) -> list:
    return [clock_text(n.secs, False), session_of(n.secs), ' '.join(n.symbols), n.rating, n.kind, n.title,
            n.publisher, '+'.join(n.apis), check_text(hot)]


def trade_tickers(n: NewsItem) -> list:
    out = []
    for s in (n.subjects if n.has_subjects and n.subjects else n.symbols):
        if s and s not in out:
            out.append(s)
    return out


def manual_trade_argv(root: str, ticker: str, side: str) -> list:
    """DEV's manual order window (the Tk one; $OSA_NEWS_MANUAL_TRADE overrides the program, as in the C++): it only
    fills the form in (--ticker, --side)"""
    exe = os.environ.get('OSA_NEWS_MANUAL_TRADE') or str(REPO / 'automate' / 'osa_manual_trade_gui.sh')
    if not os.path.isfile(exe):
        return []
    argv = [exe, 'gui', '--ticker', ticker, '--side', side]
    if os.path.realpath(root) != os.path.realpath(default_data_root()):
        argv += ['--data-dir', root]
    return argv


# ----------------------------------------------------------------------------------------------------------------
# The news object database's day views: Stories, World, Calendar (cpp/osa_news_db news_lookup.h, news_store.h,
# news_objects.h). Read only, through DataReel's Python package (the day's objects.gxd and commit.bin).
# ----------------------------------------------------------------------------------------------------------------
CLS = dict(DAY=1, SESSION=2, ITEM=3, MENTION=4, RATING=5, VERSION=6, HOT=7, HOT_EVENT=8, CHECK=9, TECH=10, RUNNER=11,
           MARKET_STORY=12, REACTION=13, LINK=14, CALENDAR_DAY=15, CALENDAR_ENTRY=16, LEARN_DAY=20, RUNNER_CASE=21,
           SIGNAL=22, MISS=23, FALSE_ALARM=24, CLOSED_ITEM=25, PHRASE_STAT=26, PRIORS=27, ITEM_OUTCOME=28,
           STACK_EVENT=29, WORLD_DAY=90, WORLD_EVENT=91, WORLD_STORY=92, ENTITY=93, IMPACT=94, MARKET_REACTION=95,
           WORLD_LINK=96)
KNOWN_CLASSES = set(CLS.values())
LATEST_VERSION = {12: 2, 13: 2, 91: 2, 95: 2}
LINKS_MAGIC = 0x4F4E534F
NEWS_COMMIT_MAGIC = 0x434E534F
NEWS_DB_VERSION = 2
MARKET_DIM, WORLD_DIM = 111, 99
LINKS = struct.Struct('<IHBBIIIIqqqq')
NEWS_COMMIT = struct.Struct('<IIQQQqqi12sq5q')

_ITEM = [('id', 's'), ('title', 's'), ('summary', 's'), ('url', 's'), ('publisher', 's'), ('publishers', 'S'),
         ('apis', 'S'), ('kind', 's'), ('tags', 'S'), ('symbols', 'S'), ('subjects', 'S'), ('published_us', 'i'),
         ('fetched_us', 'i'), ('rating', 's'), ('rule', 's'), ('conf', 'f'), ('trades_in', 's'), ('branch', 's'),
         ('route_rule', 's'), ('story', 'r')]
_LINK = [('relation', 's'), ('target', 'r'), ('why', 's')]
MEMBERS = {
    3: _ITEM, 92: _ITEM, 14: _LINK, 96: _LINK,
    12: [('symbol', 's'), ('rule', 's'), ('first_us', 'i'), ('last_us', 'i'), ('items', 'i'), ('best_rating', 's'),
         ('rating_history', 'S'), ('sources', 'S'), ('key_words', 'S'), ('title', 's'), ('merged_from', 'S'),
         ('merged_into', 's'), ('split_from', 'S'), ('follows', 'r'), ('move_5', 'f'), ('move_30', 'f'),
         ('move_60', 'f'), ('move_close', 'f'), ('sip_listed', 'i'), ('traded', 'i'), ('result', 's')],
    13: [('symbol', 's'), ('from_us', 'i'), ('windows', 'S'), ('bars', 'S'), ('moves', 'F'), ('volumes', 'F'),
         ('fill', 's2'), ('filled_us', 'i2')],
    91: [('category', 's'), ('rule', 's'), ('regions', 'S'), ('scheduled', 'i'), ('surprise', 'f'), ('first_us', 'i'),
         ('last_us', 'i'), ('items', 'i'), ('impact', 's'), ('key_words', 'S'), ('title', 's'), ('sources', 'S'),
         ('merged_from', 'S'), ('merged_into', 's'), ('follows', 'r'), ('reaction_summary', 's')],
    93: [('kind', 's'), ('name', 's'), ('ticker', 's')],
    95: [('from_us', 'i'), ('instruments', 'S'), ('windows', 'S'), ('bars', 'S'), ('moves', 'F'), ('fill', 's2'),
         ('filled_us', 'i2')],
    16: [('cal_id', 's'), ('kind', 's'), ('name', 's'), ('agency', 's'), ('symbol', 's'), ('country', 's'),
         ('period', 's'), ('importance', 's'), ('event', 's'), ('indicator', 'i'), ('time_et', 's'),
         ('time_firm', 's'), ('session', 's'), ('scheduled_us', 'i'), ('consensus', 'f'), ('consensus_source', 's'),
         ('prior', 'f'), ('actual', 'f'), ('actual_source', 's'), ('unit', 's'), ('surprise', 'f'),
         ('surprise_basis', 's'), ('typical_move', 'f'), ('revenue_estimate', 'f'), ('revenue_actual', 'f'),
         ('cross_checked', 's'), ('status', 's'), ('sources', 'S'), ('revisions', 'S')],
}
PREFIX_BYTES = {12: 12 + 4 * MARKET_DIM + 12, 91: 12 + 4 * WORLD_DIM + 12}


class _Body:
    def __init__(self, b: bytes):
        self.b, self.pos = b, 0

    def get(self, n):
        if self.pos + n > len(self.b):
            raise ValueError('object body is short')
        v = self.b[self.pos:self.pos + n]
        self.pos += n
        return v

    def u32(self):
        return struct.unpack('<I', self.get(4))[0]

    def i64(self):
        return struct.unpack('<q', self.get(8))[0]

    def f64(self):
        return struct.unpack('<d', self.get(8))[0]

    def s(self):
        n = self.u32()
        return self.get(n).decode('utf-8', 'surrogateescape')

    def strs(self):
        c = self.u32()
        if c > len(self.b):
            raise ValueError('object list is too long')
        return [self.s() for _ in range(c)]

    def f64s(self):
        c = self.u32()
        if c * 8 > len(self.b):
            raise ValueError('object number list is too long')
        return [self.f64() for _ in range(c)]


def decode_object(cls: int, body: bytes) -> dict | None:
    """The members of a body (the classes the day views read; the others: their tree only). None when the body does
    not read"""
    r = _Body(body)
    try:
        (ver,) = struct.unpack('<H', r.get(2))
        if ver < 1 or ver > LATEST_VERSION.get(cls, 1):
            return None
        o = {'body_ver': ver}
        if cls not in MEMBERS:
            return o
        if cls in PREFIX_BYTES and ver >= 2:
            r.get(PREFIX_BYTES[cls])
        o['event_id'], o['time_us'], o['node'], o['src'], o['src_off'] = r.s(), r.i64(), r.i64(), r.s(), r.i64()
        for name, kind in MEMBERS[cls]:
            if kind.endswith('2'):
                if ver < 2:
                    o[name] = '' if kind[0] == 's' else 0
                    continue
                kind = kind[0]
            if kind == 's':
                o[name] = r.s()
            elif kind == 'i':
                o[name] = r.i64()
            elif kind == 'f':
                o[name] = r.f64()
            elif kind == 'S':
                o[name] = r.strs()
            elif kind == 'F':
                o[name] = r.f64s()
            elif kind == 'r':
                r.i64()
                o[name] = r.s()
        o['narrative'] = r.s()
        return o
    except (ValueError, struct.error):
        return None


def day_dir(root: str, day: str) -> str:
    return root + '/' + day[0:4] + '/' + day[5:7] + '/' + day[8:10]


class NewsDayStore:
    """One day of the news object database, read only (news_store.h DayStore as a reader)"""

    def __init__(self):
        self.db = None
        self.dir = ''

    def open(self, d: str) -> bool:
        if not os.path.exists(d + '/objects.gxd'):
            return False
        for ix in ('by_event', 'by_symbol', 'by_hotkey'):
            if not os.path.exists(d + '/' + ix + '.btx'):
                return False
        c = self._commit(d)
        if not c or c[0] != NEWS_COMMIT_MAGIC or c[1] != NEWS_DB_VERSION:
            return False
        try:
            import datareel
            self.db = datareel.Database(d + '/objects.gxd', readonly=True)
        except Exception:
            self.db = None
            return False
        self.dir = d
        return True

    @staticmethod
    def _commit(d):
        try:
            with open(d + '/commit.bin', 'rb') as f:
                b = f.read(NEWS_COMMIT.size)
        except OSError:
            return None
        return NEWS_COMMIT.unpack(b) if len(b) == NEWS_COMMIT.size else None

    def close(self):
        if self.db is not None:
            try:
                self.db.close()
            except Exception:
                pass
            self.db = None

    def commit(self):
        return self._commit(self.dir)

    def read(self, addr: int):
        if not addr or self.db is None:
            return None
        try:
            b = self.db.read(addr)
        except Exception:
            return None
        if len(b) < 16 + LINKS.size:
            return None
        cls, seq = struct.unpack_from('<qq', b, 0)
        if cls not in KNOWN_CLASSES:
            return None
        lk = LINKS.unpack_from(b, 16)
        magic, body_len, body_cap = lk[0], lk[5], lk[6]
        if magic != LINKS_MAGIC or body_len > body_cap:
            return None
        body = b[16 + LINKS.size:16 + LINKS.size + body_len]
        if len(body) != body_len or (zlib.crc32(body) & 0xFFFFFFFF) != lk[4]:
            return None
        o = decode_object(cls, body)
        if o is None:
            return None
        o.update(cls=cls, seq=seq, addr=addr, parent=lk[8], next=lk[9], first_child=lk[10], last_child=lk[11])
        return o

    def children(self, o):
        a = o['first_child'] if o else 0
        while a:
            x = self.read(a)
            if x is None:
                break
            yield x
            a = x['next']

    def consistent(self, fn) -> bool:
        """fn() while the generation is even and unchanged (tries up to 500 times)"""
        for _ in range(500):
            c = self.commit()
            if not c:
                return False
            g = c[2]
            if g & 1:
                time.sleep(0.002)
                continue
            fn(c)
            c2 = self.commit()
            if c2 and c2[2] == g:
                return True
        return False


def news_db_roots(data_root: str) -> list:
    var = os.environ.get('OSAvar') or data_root + '/var'
    db = os.environ.get('OSAdb') or data_root + '/db'
    return [var + '/osa_news_db/oodb', db + '/news/oodb']


def open_day(roots: list, day: str):
    for r in roots:
        st = NewsDayStore()
        if st.open(day_dir(r, day)):
            return st
    return None


def _day_story(st: NewsDayStore, o: dict, world: bool, day: str) -> dict:
    d = {'world': world, 'event_id': o['event_id'], 'symbol': '' if world else o['symbol'],
         'category': o['category'] if world else '', 'rating': o['impact'] if world else o['best_rating'],
         'title': o['title'], 'summary': o['narrative'], 'first_us': o['first_us'], 'last_us': o['last_us'],
         'items': o['items'], 'day': day, 'merged_into': o['merged_into'], 'follows': o['follows'],
         'item_ids': [], 'item_titles': [], 'links': [], 'entities': [], 'reaction': '', 'windows': [], 'moves': [],
         'fill': ''}
    for x in st.children(o):
        c = x['cls']
        if c in (CLS['ITEM'], CLS['WORLD_STORY']):
            d['item_ids'].append(x['event_id'])
            if len(d['item_titles']) < 30:
                d['item_titles'].append(x['title'])
        elif c in (CLS['LINK'], CLS['WORLD_LINK']):
            d['links'].append((x['relation'], x['target'], x['why']))
        elif c == CLS['ENTITY']:
            d['entities'].append(x['name'])
        elif c == CLS['REACTION']:
            d['reaction'], d['windows'], d['moves'], d['fill'] = x['narrative'], x['windows'], x['moves'], x['fill']
        elif c == CLS['MARKET_REACTION']:
            nw = len(x['windows'])
            d['reaction'], d['windows'] = x['narrative'], x['windows']
            d['moves'], d['fill'] = x['moves'][:nw], x['fill'][:nw]
    return d


def day_stories(roots: list, day: str, world: bool) -> list:
    out: list = []
    st = open_day(roots, day)
    if st is None:
        return out

    def fn(c):
        out.clear()
        root = st.read(c[9]) if c[9] else None
        parents = [x for x in st.children(root)
                   if x['cls'] == (CLS['WORLD_DAY'] if world else CLS['SESSION'])] if root else []
        if world:
            parents = parents[:1]
        for p in parents:
            for o in st.children(p):
                if not world and o['cls'] == CLS['MARKET_STORY']:
                    out.append(_day_story(st, o, False, day))
                elif world and o['cls'] == CLS['WORLD_EVENT']:
                    out.append(_day_story(st, o, True, day))
    st.consistent(fn)
    st.close()

    def cmp(a, b):
        if a['first_us'] != b['first_us']:
            return -1 if a['first_us'] < b['first_us'] else 1
        return -1 if a['event_id'] < b['event_id'] else 1 if a['event_id'] > b['event_id'] else 0
    out.sort(key=functools.cmp_to_key(cmp))
    return out


def calendar_day(roots: list, day: str) -> list:
    out: list = []
    st = open_day(roots, day)
    if st is None:
        return out

    def fn(c):
        out.clear()
        root = st.read(c[9]) if c[9] else None
        days = [x for x in st.children(root) if x['cls'] == CLS['CALENDAR_DAY']] if root else []
        for x in (st.children(days[0]) if days else ()):
            if x['cls'] == CLS['CALENDAR_ENTRY']:
                out.append(x)
    st.consistent(fn)
    st.close()

    def cmp(a, b):
        x, y = a['time_et'] or '99', b['time_et'] or '99'
        if x != y:
            return -1 if x < y else 1
        return -1 if a['name'] < b['name'] else 1 if a['name'] > b['name'] else 0
    out.sort(key=functools.cmp_to_key(cmp))
    return out


def et_clock(us: int) -> str:
    if not us:
        return ''
    t = int(us / 1000000) if us >= 0 else -int(-us / 1000000)
    return time.strftime('%H:%M', time.localtime(t))


def move_cell(moves: list, fill: str, k: int) -> str:
    f = fill[k] if k < len(fill) else '.'
    if f == 'n' or (f == 'y' and (k >= len(moves) or moves[k] != moves[k])):
        return 'no bars'
    if f != 'y':
        return '...'
    return '%+.2f%%' % moves[k]


def num(v: float, unit: str = '') -> str:
    if v != v:
        return ''
    return '%.4g' % v + ('%' if unit == '%' else '')


def join_max(v: list, mx: int, sep: str = ', ') -> str:
    s = sep.join(v[:mx])
    if len(v) > mx:
        s += sep + '+' + str(len(v) - mx)
    return s


def relation_words(r: str) -> str:
    return {'world_event': 'world event', 'market_story': 'market story', 'follows': 'follows',
            'follows_event': 'follows', 'result_of': 'result of', 'calendar': 'calendar'}.get(r, r)


def story_detail(d: dict, row: dict):
    t = d['title'] + '\n\n' + d['summary'] + '\n'
    if d['merged_into']:
        t += 'Joined the story ' + d['merged_into'] + '\n'
    if d['follows']:
        t += 'Follows ' + d['follows'] + '\n'
    if d['entities']:
        t += 'Entities: ' + join_max(d['entities'], 20) + '\n'
    if d['reaction']:
        t += '\nReaction: ' + d['reaction'] + '\n'
    t += '\nItems (' + str(d['items']) + '):\n'
    for x in d['item_titles']:
        t += '  ' + x + '\n'
    if d['items'] > len(d['item_titles']):
        t += '  ...\n'
    row['detail'] = t
    if d['follows']:
        row['links'].append(['follows  ' + d['follows'], d['follows']])
    if d['merged_into']:
        row['links'].append(['joined  ' + d['merged_into'], d['merged_into']])
    for rel, target, _why in d['links']:
        if not (rel in ('follows', 'follows_event')) or target != d['follows']:
            row['links'].append([relation_words(rel) + '  ' + target, target])


def _row(i, rating):
    return {'id': i, 'cells': [], 'rating': rating, 'detail': '', 'links': []}


def story_rows(stories: list, ticker: str) -> list:
    out = []
    for d in stories:
        if d['merged_into']:
            continue
        if ticker and not d['symbol'].startswith(ticker):
            continue
        r = _row(d['event_id'], d['rating'])
        r['cells'] = [et_clock(d['first_us']), et_clock(d['last_us']), d['symbol'], d['rating'], str(d['items']),
                      d['title']] + [move_cell(d['moves'], d['fill'], k) for k in range(4)]
        story_detail(d, r)
        r['cells'].append(str(len(r['links'])))
        out.append(r)
    out.reverse()
    return out


def world_rows(events: list, category: str) -> list:
    out = []
    for d in events:
        if d['merged_into']:
            continue
        if category and d['category'] != category:
            continue
        r = _row(d['event_id'], 'up_lot' if d['rating'] == 'high' else 'up_little' if d['rating'] == 'medium' else '')
        r['cells'] = [et_clock(d['first_us']), et_clock(d['last_us']), d['category'], d['rating'], str(d['items']),
                      d['title'], join_max(d['entities'], 4), move_cell(d['moves'], d['fill'], 0),
                      move_cell(d['moves'], d['fill'], 3), move_cell(d['moves'], d['fill'], 4)]
        story_detail(d, r)
        r['cells'].append(str(len(r['links'])))
        out.append(r)
    out.reverse()
    return out


def calendar_rows(entries: list, stories: list, events: list) -> list:
    linked: dict = {}
    for v in (stories, events):
        for d in v:
            for rel, target, _why in d['links']:
                if ':calendar:' in target:
                    linked.setdefault(target, []).append(
                        [relation_words(rel) + '  ' + (d['category'] + ': ' if d['world'] else d['symbol'] + ': ') +
                         d['title'], d['event_id']])
    out = []
    for e in entries:
        st = e['status']
        r = _row(e['event_id'], 'up_little' if st == 'released' else 'down_lot' if st in ('postponed', 'cancelled')
                 else '')
        what = e['symbol'] if e['kind'] == 'earnings' else e['agency']
        kind = 'macro' if e['kind'] == 'macro_release' else 'central bank' if e['kind'] == 'central_bank' else e['kind']
        surprise = num(e['surprise']) if e['surprise'] == e['surprise'] else ''
        r['cells'] = [e['time_et'] or '--', kind, e['name'], what, e['importance'], e['status'],
                      num(e['consensus'], e['unit']), num(e['prior'], e['unit']), num(e['actual'], e['unit']), surprise]
        r['links'] = [list(x) for x in linked.get(e['event_id'], [])]
        r['cells'].append(str(len(r['links'])))
        t = e['narrative'] + '\n'
        if e['period']:
            t += 'Period: ' + e['period'] + '\n'
        t += 'Sources: ' + join_max(e['sources'], 10) + '\n'
        if e['cross_checked']:
            t += 'Cross-checked against ' + e['cross_checked'] + '\n'
        if e['revisions']:
            t += '\nRevisions:\n' + ''.join('  ' + x + '\n' for x in e['revisions'])
        if r['links']:
            t += '\nNews about it:\n' + ''.join('  ' + lk[0] + '\n' for lk in r['links'])
        r['detail'] = t
        out.append(r)
    return out


TAB_COLUMNS = {
    'stories': [('First ET', 65), ('Last ET', 65), ('Ticker', 80), ('Rating', 90), ('Items', 50), ('Headline', 560),
                ('5m', 70), ('30m', 70), ('60m', 70), ('Close', 70), ('Links', 50)],
    'world': [('First ET', 65), ('Last ET', 65), ('Category', 85), ('Impact', 65), ('Items', 50), ('Headline', 520),
              ('Entities', 200), ('SPY 5m', 70), ('SPY session', 85), ('SPY next day', 90), ('Links', 50)],
    'calendar': [('Time ET', 65), ('Kind', 95), ('Name', 330), ('Agency / symbol', 120), ('Importance', 85),
                 ('Status', 90), ('Consensus', 85), ('Prior', 75), ('Actual', 75), ('Surprise', 75), ('News', 50)],
}


def tab_columns(tab: str) -> list:
    return TAB_COLUMNS.get(tab, TAB_COLUMNS['stories'])


def tab_rows(data_root: str, day: str, tab: str, ticker: str = '', category: str = '') -> list:
    roots = news_db_roots(data_root)
    stories, events = day_stories(roots, day, False), day_stories(roots, day, True)
    entries = calendar_day(roots, day)
    rows = (story_rows(stories, ticker) if tab == 'stories' else world_rows(events, category) if tab == 'world'
            else calendar_rows(entries, stories, events))
    what = {}
    for d in stories:
        what[d['event_id']] = d['symbol'] + ': ' + d['title']
    for d in events:
        what[d['event_id']] = d['category'] + ': ' + d['title']
    for e in entries:
        what[e['event_id']] = 'calendar ' + (e['time_et'] + ' ' if e['time_et'] else '') + e['name']
    for r in rows:
        for lk in r['links']:
            if lk[1] not in what:
                continue
            rel = lk[0].split('  ', 1)[0]
            if tab != 'calendar':
                lk[0] = rel + '  ' + what[lk[1]]
    return rows


# ----------------------------------------------------------------------------------------------------------------
# --dump
# ----------------------------------------------------------------------------------------------------------------
def csv_field(s: str) -> str:
    if not any(c in s for c in ',"\n'):
        return s
    return '"' + s.replace('"', '""') + '"'


def dump(root: str, day: str = '', tab: str = '', ticker: str = '', rating: str = '', source: str = '',
         session: str = '', hot_only: bool = False, queued: bool = False, out=None, err=None) -> int:
    out = out or sys.stdout
    err = err or sys.stderr
    if tab and tab != 'items':
        d = day or eastern_today()
        rows = tab_rows(root, d, tab, ticker)
        cols = tab_columns(tab)
        out.write('Id,' + ','.join(csv_field(c[0]) for c in cols) + ',Link_Targets\n')
        for r in rows:
            line = csv_field(r['id']) + ''.join(',' + csv_field(c) for c in r['cells'])
            out.write(line + ',' + csv_field(' '.join(lk[1] for lk in r['links'])) + '\n')
        err.write('osa_news: %s %s: %d rows\n' % (d, tab, len(rows)))
        return 0
    src = NewsSource()
    src.open(root, day or eastern_today())
    if not src.items and not os.path.exists(src.path):
        err.write('ERROR - No news file ' + src.path + '\n')
        return 1
    f = Filter(rating, source, session, ticker, hot_only)
    err.write('osa_news: %s from the %s\n' % (src.day, src.mode()))
    if queued:
        out.write('Seen_ET,Seen_Day,Ticker,Rating,State,Title,Confidence,Sources,Recheck\n')
        for q in queue_items(src.hot_entries, time.time(), src.holidays):
            if ticker and not q.symbols[0].startswith(ticker):
                continue
            out.write(','.join(csv_field(x) for x in queue_row(q)) + '\n')
        return 0
    out.write('Time_ET,Session,Tickers,Rating,Kind,Title,Publisher,Sources,Hot\n')
    for n in visible(src, f):
        out.write(','.join(csv_field(x) for x in item_row(n, src.hot.get(n.id))) + '\n')
    return 0


# ----------------------------------------------------------------------------------------------------------------
# The window
# ----------------------------------------------------------------------------------------------------------------
RATING_COLOURS = {'explode': '#14a314', 'up_lot': '#0b7a0b', 'up_little': '#52514e', 'down_little': '#8a5a00',
                  'down_lot': '#c0392b', 'dumped': '#8f2a20'}
MUTED = '#8a8880'


def manager_text(s) -> str:
    if not isinstance(s, dict):
        return 'News manager: no state'
    out = 'News manager on ' + jstr(s, 'host') + ': ' + ('polling' if _is_true(s, 'active') else jstr(s, 'reason'))
    if isinstance(s.get('store'), dict):
        out += ', ' + '%.0f' % jnum(s['store'], 'today_items') + ' items today'
    if isinstance(s.get('hot'), dict):
        out += ', ' + '%.0f' % jnum(s['hot'], 'count') + ' hot'
    return out


def runners_text(r) -> str:
    if not isinstance(r, dict):
        return 'Runners: none yet'
    out = 'Runners ' + jstr(r, 'at')[11:16] + 'Z:'
    for x in r.get('runners') or [] if isinstance(r.get('runners'), list) else []:
        out += ' ' + jstr(x, 'Ticker') + ' ' + '%+.0f%%' % jnum(x, 'Gain_Pct')
    return out


def tech_section(root: str, sym: str) -> str:
    out = ''
    rows = tech_rows(root, sym)
    if not rows:
        out += 'Technical check ' + sym + ': not on a SIP list now\n'
    for label, r in rows:
        out += 'Technical check ' + sym + ' (' + label + '): ' + tech_text(r)
    refused = last_tech_refusal(root, sym)
    out += 'Trader ' + sym + ': ' + ('no technical refusal today' if not refused else 'refused ' + refused) + '\n'
    return out


def item_detail(root: str, n: NewsItem, hot) -> str:
    t = [n.title + '\n\n',
         'Published ' + clock_text(n.secs, True) + ' ET (' + n.time + ')   ' + session_of(n.secs) + '\n',
         'Symbols: ' + ', '.join(n.symbols) + '   Kind: ' + n.kind + '   Tags: ' + ', '.join(n.tags) + '\n',
         'Rating: ' + n.rating + ' (' + n.rule + ', confidence ' + '%.1f' % n.conf + ')\n',
         'Publisher: ' + n.publisher + '   Sources: ' + ', '.join(n.apis) + '\n']
    if n.summary:
        t.append('\n' + n.summary + '\n')
    if isinstance(hot, dict):
        e = hot
        t.append('\nHOT: ' + jstr(e, 'symbol') + ' ' + jstr(e, 'rating') + ', liquidity ' + jstr(e, 'liquidity') +
                 ', seen ' + jstr(e, 'seen') + '\n')
        c = e.get('check')
        if isinstance(c, dict):
            t.append('Check: ' + jstr(c, 'verdict') + ' -> ' + jstr(c, 'rating_after') + ' (' +
                     '%+.0f' % jnum(c, 'points') + ' points, ' + '%.2f' % jnum(c, 'seconds') + ' s)\n')
            if isinstance(c.get('reasons'), list):
                t += ['  ' + x + '\n' for x in c['reasons'] if isinstance(x, str)]
            q = c.get('quote')
            if isinstance(q, dict) and 'last' in q:
                t.append('Quote: last ' + '%.2f' % jnum(q, 'last') + ', VWAP ' + '%.2f' % jnum(q, 'vwap') + '\n')
            t.append(check_fields(e, c))
    if n.url:
        t.append('\n' + n.url + '\n')
    t.append('\n')
    for sym in n.symbols:
        t.append(tech_section(root, sym))
    return ''.join(t)


def make_app(opt: dict):
    import tkinter as tk
    from tkinter import ttk
    import webbrowser
    from .window_icon import set_window_icon

    class TabPage(ttk.Frame):
        def __init__(self, parent, tab, app):
            super().__init__(parent)
            self.tab, self.app = tab, app
            self.rows: list = []
            self.loaded_day = ''
            self.link_targets: list = []
            split = ttk.PanedWindow(self, orient='vertical')
            split.pack(fill='both', expand=True)
            holder = ttk.Frame(split)
            cols = tab_columns(tab)
            ids = [f"c{i}" for i in range(len(cols))]
            self.tree = ttk.Treeview(holder, columns=ids, show='headings', selectmode='browse')
            ys = ttk.Scrollbar(holder, orient='vertical', command=self.tree.yview)
            self.tree.configure(yscrollcommand=ys.set)
            self.tree.pack(side='left', fill='both', expand=True)
            ys.pack(side='right', fill='y')
            for cid, (title, width) in zip(ids, cols):
                self.tree.heading(cid, text=title)
                self.tree.column(cid, width=width, stretch=False, anchor='w')
            for r, c in RATING_COLOURS.items():
                self.tree.tag_configure(r, foreground=c)
            bottom = ttk.PanedWindow(split, orient='horizontal')
            df = ttk.Frame(bottom)
            self.detail = tk.Text(df, height=12, wrap='word', borderwidth=1, relief='solid', padx=6, pady=4)
            dy = ttk.Scrollbar(df, orient='vertical', command=self.detail.yview)
            self.detail.configure(yscrollcommand=dy.set, state='disabled')
            self.detail.pack(side='left', fill='both', expand=True)
            dy.pack(side='right', fill='y')
            lf = ttk.Frame(bottom)
            ttk.Label(lf, text='Links (double-click to go to one)', foreground=MUTED).pack(anchor='w')
            self.links = tk.Listbox(lf, width=60, activestyle='none')
            self.links.pack(fill='both', expand=True)
            bottom.add(df, weight=3)
            bottom.add(lf, weight=2)
            split.add(holder, weight=3)
            split.add(bottom, weight=1)
            self.tree.bind('<<TreeviewSelect>>', lambda _e: self.show(self.index()))
            self.links.bind('<Double-Button-1>', lambda _e: self.app.go_to(self.link_target()))

        def index(self) -> int:
            sel = self.tree.selection()
            return self.tree.index(sel[0]) if sel else -1

        def set_rows(self, rows):
            keep = self.selected()
            self.rows = rows
            self.tree.delete(*self.tree.get_children())
            for k, r in enumerate(rows):
                self.tree.insert('', 'end', iid=str(k), values=r['cells'], tags=(r['rating'],) if r['rating'] else ())
            if keep and self.select(keep):
                return
            self._detail('')
            self.links.delete(0, 'end')
            self.link_targets = []

        def selected(self) -> str:
            i = self.index()
            return self.rows[i]['id'] if 0 <= i < len(self.rows) else ''

        def select(self, i_d) -> bool:
            for k, r in enumerate(self.rows):
                if r['id'] == i_d:
                    self.tree.selection_set(str(k))
                    self.tree.see(str(k))
                    self.show(k)
                    return True
            return False

        def link_target(self) -> str:
            s = self.links.curselection()
            return self.link_targets[s[0]] if s and s[0] < len(self.link_targets) else ''

        def _detail(self, text):
            self.detail.configure(state='normal')
            self.detail.delete('1.0', 'end')
            self.detail.insert('end', text)
            self.detail.configure(state='disabled')

        def show(self, i):
            if not 0 <= i < len(self.rows):
                return
            r = self.rows[i]
            self._detail(r['detail'])
            self.links.delete(0, 'end')
            self.link_targets = []
            for label, target in r['links']:
                self.links.insert('end', label)
                self.link_targets.append(target)

    class App(tk.Tk):
        def __init__(self):
            super().__init__(className=WM_CLASS)
            set_window_icon(self)
            from .legal_notices import add_legal_menu
            add_legal_menu(self)   # Help > About / Legal Notices
            self.opt = opt
            self.root_dir = opt['root']
            self.title(TITLE)
            sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
            if sw - 20 <= 1600 or sh - 20 <= 900:
                self.geometry(f"{sw}x{sh}+0+0")
            else:
                self.geometry(f"1600x900+{(sw - 1600) // 2}+{(sh - 900) // 2}")
            style = ttk.Style(self)
            if 'clam' in style.theme_names():
                style.theme_use('clam')
            style.configure('Treeview', rowheight=20)
            style.configure('Treeview.Heading', font=('TkDefaultFont', 9, 'bold'))
            self.src = NewsSource()
            self.shown: list = []
            self.queue: list = []
            self.queued_count = self.hot_count = 0
            self.row_ids: list = []
            self.row_cells: list = []
            self.queue_heads = False
            self.empty_text = ''
            self.tab_ticks = 0
            self._build()
            self.load_days()
            self.following_today = not opt.get('day')
            self.src.open(self.root_dir, opt.get('day') or eastern_today())
            if self.src.day not in self.day_box['values']:
                self.day_box['values'] = [self.src.day] + list(self.day_box['values'])
            self.day.set(self.src.day)
            self.redraw()
            if opt.get('source'):
                if opt['source'] in self.source_box['values']:
                    self.source.set(opt['source'])
                    self.redraw()
            tab = opt.get('tab') or ''
            if tab and tab != 'items':
                for i, pg in enumerate(self.tabs):
                    if pg.tab == tab:
                        self.book.select(i + 1)
                        self.load_tab(True)
                        sel = opt.get('select', -1)
                        if sel is not None and 0 <= sel < len(pg.rows):
                            pg.select(pg.rows[sel]['id'])
            self.book.bind('<<NotebookTabChanged>>', lambda _e: self.load_tab(True))
            self.after(500, self._tick)

        def _build(self):
            bar = ttk.Frame(self, padding=(4, 4))
            bar.pack(fill='x')

            def label(t):
                ttk.Label(bar, text=t).pack(side='left', padx=(8, 4))
            label('Day')
            self.day = tk.StringVar()
            self.day_box = ttk.Combobox(bar, textvariable=self.day, state='readonly', width=11)
            self.day_box.pack(side='left')
            self.day_box.bind('<<ComboboxSelected>>', lambda _e: self.set_day(self.day.get()))
            label('Rating')
            self.rating = tk.StringVar(value=opt.get('rating') if opt.get('rating') in RATINGS else 'All')
            cb = ttk.Combobox(bar, textvariable=self.rating, state='readonly', width=11, values=('All',) + RATINGS)
            cb.pack(side='left')
            cb.bind('<<ComboboxSelected>>', lambda _e: self.redraw())
            label('Source')
            self.source = tk.StringVar(value='All')
            self.source_box = ttk.Combobox(bar, textvariable=self.source, state='readonly', width=14, values=('All',))
            self.source_box.pack(side='left')
            self.source_box.bind('<<ComboboxSelected>>', lambda _e: self.redraw())
            label('Session')
            self.session = tk.StringVar(value=opt.get('session') if opt.get('session') in SESSIONS else 'All')
            cb = ttk.Combobox(bar, textvariable=self.session, state='readonly', width=11, values=('All',) + SESSIONS)
            cb.pack(side='left')
            cb.bind('<<ComboboxSelected>>', lambda _e: self.redraw())
            label('Ticker')
            self.ticker = tk.StringVar(value=opt.get('ticker') or '')
            e = ttk.Entry(bar, textvariable=self.ticker, width=9)
            e.pack(side='left')
            self.ticker.trace_add('write', lambda *_a: self._ticker_changed())
            self.hot = tk.BooleanVar(value=bool(opt.get('hot_only')))
            ttk.Checkbutton(bar, text='Hot only', variable=self.hot, command=self.redraw).pack(side='left', padx=(12, 0))
            self.queued = tk.BooleanVar(value=bool(opt.get('queued')))
            ttk.Checkbutton(bar, text='Queued', variable=self.queued, command=self.redraw).pack(side='left', padx=(12, 0))
            self.buy = tk.Button(bar, text='Buy long', foreground='#0b7a0b', state='disabled',
                                 command=lambda: self.trade(self.selected_row(), 'long'))
            self.short = tk.Button(bar, text='Sell short', foreground='#c0392b', state='disabled',
                                   command=lambda: self.trade(self.selected_row(), 'short'))
            self.buy.pack(side='left', padx=(16, 0))
            self.short.pack(side='left', padx=(6, 0))
            self.count = ttk.Label(bar, text='')
            self.count.pack(side='left', padx=12, fill='x', expand=True)
            sb = ttk.Frame(self)
            sb.pack(side='bottom', fill='x')
            self.status = [ttk.Label(sb, text='', anchor='w') for _ in range(3)]
            for k, w in enumerate(self.status):
                w.pack(side='left', fill='x', expand=True, padx=4)
            self.book = ttk.Notebook(self)
            self.book.pack(fill='both', expand=True)
            split = ttk.PanedWindow(self.book, orient='vertical')
            holder = ttk.Frame(split)
            self.cols = [('Time ET', 70), ('Session', 90), ('Ticker', 90), ('Rating', 95), ('Kind', 95),
                         ('Headline', 620), ('Publisher', 150), ('Sources', 140), ('Hot / check', 190)]
            ids = [f"c{i}" for i in range(9)]
            self.tree = ttk.Treeview(holder, columns=ids, show='headings', selectmode='browse')
            ys = ttk.Scrollbar(holder, orient='vertical', command=self.tree.yview)
            xs = ttk.Scrollbar(holder, orient='horizontal', command=self.tree.xview)
            self.tree.configure(yscrollcommand=ys.set, xscrollcommand=xs.set)
            self.tree.grid(row=0, column=0, sticky='nsew')
            ys.grid(row=0, column=1, sticky='ns')
            xs.grid(row=1, column=0, sticky='ew')
            holder.rowconfigure(0, weight=1)
            holder.columnconfigure(0, weight=1)
            for cid, (title, width) in zip(ids, self.cols):
                self.tree.heading(cid, text=title)
                self.tree.column(cid, width=width, stretch=False, anchor='w')
            for r, c in RATING_COLOURS.items():
                self.tree.tag_configure(r, foreground=c)
                self.tree.tag_configure(r + '_hot', foreground=c, background='#f0efea',
                                        font=('TkDefaultFont', 9, 'bold'))
            self.tree.tag_configure('none', foreground=MUTED)
            self.tree.tag_configure('none_hot', foreground=MUTED, background='#f0efea', font=('TkDefaultFont', 9, 'bold'))
            df = ttk.Frame(split)
            self.detail = tk.Text(df, height=12, wrap='word', borderwidth=1, relief='solid', padx=6, pady=4)
            dy = ttk.Scrollbar(df, orient='vertical', command=self.detail.yview)
            self.detail.configure(yscrollcommand=dy.set, state='disabled')
            self.detail.pack(side='left', fill='both', expand=True)
            dy.pack(side='right', fill='y')
            self.detail.tag_configure('url', foreground='#2a78d6', underline=True)
            self.detail.tag_bind('url', '<Button-1>', self._open_url)
            split.add(holder, weight=3)
            split.add(df, weight=1)
            self.book.add(split, text='Items')
            self.tabs = []
            for t in ('stories', 'world', 'calendar'):
                pg = TabPage(self.book, t, self)
                self.tabs.append(pg)
                self.book.add(pg, text=t.capitalize())
            self.tree.bind('<<TreeviewSelect>>', lambda _e: (self.show_detail(self.selected_row()), self.trade_buttons()))
            self.tree.bind('<Double-Button-1>', lambda _e: self.trade(self.selected_row(), 'long'))
            self.tree.bind('<Return>', lambda _e: self.trade(self.selected_row(), 'long'))
            self.tree.bind('<Button-3>', self.row_menu)
            self.webbrowser = webbrowser

        # ---- helpers ----
        def set_status(self, k, text):
            if self.status[k].cget('text') != text:
                self.status[k].configure(text=text)

        def _ticker_changed(self):
            self.redraw()
            if self.current_tab():
                self.load_tab(True)

        def current_filter(self) -> Filter:
            r, s, ss = self.rating.get(), self.source.get(), self.session.get()
            return Filter('' if r == 'All' else r, '' if s == 'All' else s, '' if ss == 'All' else ss,
                          self.ticker.get().upper().strip(), self.hot.get())

        def load_days(self):
            days = store_days(self.root_dir)
            t = eastern_today()
            if t not in days:
                days.insert(0, t)
            self.day_box['values'] = days

        def set_day(self, d):
            self.following_today = d == eastern_today()
            self.src.open(self.root_dir, d)
            self.redraw()
            self.load_tab(True)

        def update_sources(self):
            apis = sorted({a for n in self.src.items.values() for a in n.apis})
            if len(apis) + 1 == len(self.source_box['values']):
                return
            keep = self.source.get()
            self.source_box['values'] = ['All'] + apis
            self.source.set(keep if keep in apis else 'All')

        def selected_row(self) -> int:
            sel = self.tree.selection()
            return self.tree.index(sel[0]) if sel else -1

        def selected_id(self) -> str:
            i = self.selected_row()
            return self.row_ids[i] if 0 <= i < len(self.row_ids) else ''

        def _tick(self):
            try:
                if self.current_tab():
                    self.tab_ticks += 1
                    if self.tab_ticks >= 60:
                        self.load_tab(False)          # an object database tab: every 30 s
                if self.following_today and self.src.day != eastern_today():
                    self.load_days()
                    self.src.open(self.root_dir, eastern_today())
                    self.day.set(self.src.day)
                    self.redraw()
                else:
                    changed = self.src.poll()
                    if changed & (NewsSource.ITEMS | NewsSource.HOT):
                        self.redraw()
                    elif changed & NewsSource.STATUS:
                        self.update_status()
            finally:
                self.after(500, self._tick)

        # ---- the list ----
        def redraw(self):
            self.update_sources()
            self.queue = queue_items(self.src.hot_entries, time.time(), self.src.holidays)
            self.queued_count = sum(1 for q in self.queue if q.q_state in ('queued', 'night'))
            qv = self.queued.get()
            if qv != self.queue_heads:
                self.queue_heads = qv
                day = [c[0] for c in self.cols]
                q = ['Seen ET', 'Seen', 'Ticker', 'Rating -> after check', 'State', 'Headline', 'Confidence', 'Sources',
                     'Recheck']
                for i in range(9):
                    self.tree.heading(f"c{i}", text=q[i] if qv else day[i])
            f = self.current_filter()
            if qv:
                self.shown = [q for q in self.queue if not f.ticker or q.symbols[0].startswith(f.ticker)]
            else:
                self.shown = visible(self.src, f)
            ids, cells, tags = [], [], []
            self.hot_count = 0
            for n in self.shown:
                rid = jstr(n.hot, 'key') if qv else n.id
                is_hot = n.q_state != 'dropped' if qv else n.id in self.src.hot
                rating = n.q_after if qv and n.q_after else n.rating
                row = queue_row(n) if qv else item_row(n, self.src.hot.get(n.id) if is_hot else None)
                self.hot_count += is_hot
                ids.append(rid)
                cells.append(row)
                tags.append(((rating if rating in RATING_COLOURS else 'none') + ('_hot' if is_hot else '')))
            self._apply_rows(ids, cells, tags)
            self.set_count()
            self.update_status()
            self.trade_buttons()
            if not self.shown:
                self.show_empty()

        def _apply_rows(self, ids, cells, tags):
            """Only what changed is redrawn: the same ids -> the changed rows; new ids on top -> those inserted;
            else the list again, keeping the selected item and the top item"""
            t = self.tree
            old = self.row_ids
            sel = self.selected_id()
            if ids == old:
                for k, (c, g) in enumerate(zip(cells, tags)):
                    if self.row_cells[k] != (c, g):
                        t.item(str(k), values=c, tags=(g,))
                        if ids[k] == sel:
                            self.show_detail(k)
                self.row_cells = list(zip(cells, tags))
                return
            k = len(ids) - len(old)
            top_id = ''
            try:
                first = t.identify_row(2)
                if first:
                    top_id = old[int(first)] if int(first) > 0 else ''
            except (ValueError, IndexError, tk.TclError):
                pass
            t.delete(*t.get_children())
            for i, (c, g) in enumerate(zip(cells, tags)):
                t.insert('', 'end', iid=str(i), values=c, tags=(g,))
            self.row_ids, self.row_cells = ids, list(zip(cells, tags))
            if sel and sel in ids:
                i = ids.index(sel)
                self._suppress = True
                t.selection_set(str(i))
                self._suppress = False
            if top_id and top_id in ids:
                t.see(str(min(len(ids) - 1, ids.index(top_id) + 20)))
                t.see(str(ids.index(top_id)))
            del k

        def set_count(self):
            if self.queued.get():
                text = f"{len(self.shown)} in the queue, {self.queued_count} waiting for the 4:00 recheck"
            else:
                text = f"{len(self.shown)} of {len(self.src.items)} items, {self.hot_count} hot"
            if self.count.cget('text') != text:
                self.count.configure(text=text)
            title = 'OSA news - ' + self.src.day
            if self.title() != title:
                self.title(title)

        def update_status(self):
            self.set_status(0, manager_text(self.src.state) + '   Queued for 4:00: ' + str(self.queued_count) +
                            '   (reading the ' + self.src.mode() + ')')
            self.set_status(1, runners_text(self.src.runners))

        def _detail(self, text):
            self.detail.configure(state='normal')
            self.detail.delete('1.0', 'end')
            for line in text.splitlines(True):
                s = line.strip()
                self.detail.insert('end', line, ('url',) if s.startswith(('http://', 'https://')) else ())
            self.detail.configure(state='disabled')

        def _open_url(self, e):
            idx = self.detail.index(f"@{e.x},{e.y}")
            url = self.detail.get(f"{idx} linestart", f"{idx} lineend").strip()
            if url.startswith(('http://', 'https://')):
                self.webbrowser.open(url)

        def show_empty(self):
            text, t = '', self.current_filter().ticker
            if not news_configured(self.root_dir):
                text += NEWS_NOT_CONFIGURED + '\n\n'
            if t:
                text += tech_section(self.root_dir, t)
            elif not text:
                return
            else:
                text += 'Type a ticker in the ticker box to see its technical check from the SIP lists.\n'
            if text != self.empty_text:
                self.empty_text = text
                self._detail(text)

        def show_detail(self, idx):
            if getattr(self, '_suppress', False) or not 0 <= idx < len(self.shown):
                return
            n = self.shown[idx]
            self._detail(item_detail(self.root_dir, n, self.src.hot.get(n.id)))

        def trade_buttons(self):
            r = self.selected_row()
            on = 0 <= r < len(self.shown) and bool(trade_tickers(self.shown[r]))
            self.buy.configure(state='normal' if on else 'disabled')
            self.short.configure(state='normal' if on else 'disabled')

        def row_menu(self, e):
            iid = self.tree.identify_row(e.y)
            if not iid:
                return
            self.tree.selection_set(iid)
            idx = int(iid)
            if not 0 <= idx < len(self.shown):
                return
            t = trade_tickers(self.shown[idx])
            sym = ' ' + t[0] if len(t) == 1 else '' if not t else '...'
            m = tk.Menu(self, tearoff=0)
            st = 'normal' if t else 'disabled'
            m.add_command(label='Buy long' + sym, state=st, command=lambda: self.trade(idx, 'long'))
            m.add_command(label='Sell short' + sym, state=st, command=lambda: self.trade(idx, 'short'))
            m.add_command(label='Chart trade' + sym + ' (order window, chart only)', state=st,
                          command=lambda: self.trade(idx, 'chart'))
            m.add_separator()
            m.add_command(label='Open the article', state='normal' if self.shown[idx].url else 'disabled',
                          command=lambda: self.open_link(idx))
            try:
                m.tk_popup(e.x_root, e.y_root)
            finally:
                m.grab_release()

        def open_link(self, idx):
            url = self.shown[idx].url
            if url.startswith(('http://', 'https://')):
                self.webbrowser.open(url)

        def ask_ticker(self, tickers, side):
            win = tk.Toplevel(self)
            win.title('Which ticker?')
            ttk.Label(win, text=('Buy long' if side == 'long' else 'Sell short') +
                      ': the item is about several tickers').pack(padx=10, pady=6)
            lb = tk.Listbox(win, height=min(10, len(tickers)))
            for s in tickers:
                lb.insert('end', s)
            lb.selection_set(0)
            lb.pack(fill='both', expand=True, padx=10)
            got = []
            ttk.Button(win, text='OK', command=lambda: (got.append(lb.curselection()), win.destroy())).pack(pady=6)
            lb.bind('<Double-Button-1>', lambda _e: (got.append(lb.curselection()), win.destroy()))
            win.transient(self)
            win.grab_set()
            self.wait_window(win)
            return tickers[got[0][0]] if got and got[0] else ''

        def trade(self, idx, side):
            """The manual order window for the row's ticker (asked when the item is about several), as its own
            process; it starts filled in, nothing more"""
            if not 0 <= idx < len(self.shown):
                return
            t = trade_tickers(self.shown[idx])
            if not t:
                self.set_status(2, 'No ticker on this item')
                return
            ticker = t[0]
            if len(t) > 1 and not self.opt.get('test_trade'):
                ticker = self.ask_ticker(t, side)
                if not ticker:
                    return
            if side == 'chart':           # the Tk order window has no chart only view (as the C++ with the Tk one)
                self.set_status(2, 'ERROR - no manual order window with a chart view: the Tk window '
                                   '(osa_manual_trade_gui.sh) has none')
                return
            argv = manual_trade_argv(self.root_dir, ticker, side)
            if not argv:
                self.set_status(2, 'ERROR - no manual order window: no ' + str(REPO / 'automate') +
                                '/osa_manual_trade_gui.sh')
                return
            try:
                pid = subprocess.Popen(argv, stdin=subprocess.DEVNULL, start_new_session=True).pid
            except OSError:
                self.set_status(2, 'ERROR - cannot start ' + argv[0])
                return
            self.set_status(2, ('Buy long ' if side == 'long' else 'Sell short ') + ticker + ': order window pid ' +
                            str(pid) + ' (' + ' '.join(argv) + ')')

        # ---- the object database tabs ----
        def current_tab(self):
            try:
                i = self.book.index('current')
            except tk.TclError:
                return None
            return self.tabs[i - 1] if 1 <= i <= len(self.tabs) else None

        def load_tab(self, force):
            pg = self.current_tab()
            if not pg:
                return
            self.tab_ticks = 0
            day = self.src.day
            if not force and pg.loaded_day == day and day != eastern_today():
                return
            ticker = self.ticker.get().upper().strip() if pg.tab == 'stories' else ''
            self.configure(cursor='watch')
            self.update_idletasks()
            try:
                pg.set_rows(tab_rows(self.root_dir, day, pg.tab, ticker))
            finally:
                self.configure(cursor='')
            pg.loaded_day = day
            self.set_status(0, f"{pg.tab}: {len(pg.rows)} rows for {day}" +
                            (' (no object database for the day)' if not pg.rows else ''))

        def go_to(self, i_d):
            if not i_d:
                return
            tab = ('calendar' if ':calendar:' in i_d else 'world' if ':world' in i_d else
                   'stories' if ':story:' in i_d else '')
            if not tab or not i_d.startswith('news:') or len(i_d) < 15:
                self.set_status(2, 'Not a story, event or calendar entry here: ' + i_d)
                return
            day = i_d[5:15]
            if day != self.src.day:
                if day not in self.day_box['values']:
                    self.day_box['values'] = list(self.day_box['values']) + [day]
                self.day.set(day)
                self.following_today = day == eastern_today()
                self.src.open(self.root_dir, day)
                self.redraw()
            if tab == 'stories' and self.ticker.get():
                self.ticker.set('')
            for i, pg in enumerate(self.tabs):
                if pg.tab == tab:
                    self.book.select(i + 1)
                    self.load_tab(True)
                    if not pg.select(i_d):
                        self.set_status(2, 'Not found (merged or not written yet): ' + i_d)

    return App()


def run(opt: dict) -> int:
    make_app(opt).mainloop()
    return 0


def smoke(opt: dict) -> int:
    app = make_app(opt)
    app.update()
    n = len(app.shown)
    tab = app.current_tab()
    rows = len(tab.rows) if tab else n
    app.destroy()
    print(f"osa_news smoke: {n} items shown" + (f", {tab.tab} {rows} rows" if tab else ''))
    return 0


def test_trade(opt: dict, spec: str) -> int:
    """--test-trade=ROW:long|short: that row's double-click / Sell short, then the status bar's text on stderr"""
    row = atol(spec.split(':', 1)[0])
    side = spec.split(':', 1)[1] if ':' in spec else 'long'
    opt = dict(opt, test_trade=spec)
    app = make_app(opt)
    app.update()
    if 0 <= row < len(app.row_ids):
        app.tree.selection_set(str(row))
        app.update()
    app.trade(row if side == 'long' else app.selected_row(), side)
    sys.stderr.write('osa_news trade: ' + app.status[2].cget('text') + '\n')
    app.destroy()
    return 0
