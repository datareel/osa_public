# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The news database, under $OSA_DATA/db/news (install 2026-11-02n; the old $OSA_DATA/news/<tree> until the
migration copied it, paths.news_tree):

  store/YYYY-MM-DD/news.jsonl   every item of that US Eastern day, append only. An item read again by another
                                API is merged (items.merge: symbols, publishers and APIs joined, the earliest
                                time kept) and the merged item is appended again with the same id: the LAST
                                line of an id is the item.
  store/.lock                   the writers' lock (the news manager, SIP's direct fetch, the CLI)
  store/last_write              touched by every write that added or changed an item
  by_symbol/<SYM>.json          the symbol's items of the last keep_days (90) days, newest first, at most
                                max_per_symbol: what reader.news_for reads (SIP uses 7 days, TAM / FAM longer)
  archive/YYYY-MM-DD.news.jsonl.gz   days older than keep_days (archive(), from automate/osa_log_rotate.sh)

rebuild() writes every by_symbol file again from the day files.
"""

from __future__ import annotations

import contextlib
import datetime
import gzip
import json
import logging
import os
import re
import shutil
import time

from . import paths
from .items import et_day, merge, parse_iso, utc_now
from .rating import apply as rate, set_symbol_ratings
from .subject import subjects

try:
    import fcntl
except ImportError:             # not Unix
    fcntl = None

log = logging.getLogger('osa_news.store')

INDEX_FIELDS = ('id', 'time', 'title', 'summary', 'url', 'publisher', 'publishers', 'apis', 'kind', 'tags', 'symbols',
                'rating', 'rating_rule', 'rating_conf', 'subjects', 'symbol_ratings')
DAY_RE = re.compile(r'^\d{4}-\d{2}-\d{2}$')


def _devdb():
    """python/osa_devdb.py: development reads production's databases read only (design rule 11/18)."""
    import sys as _sys
    _py = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    if _py not in _sys.path:
        _sys.path.insert(0, _py)
    import osa_devdb
    return osa_devdb


def _safe(symbol: str) -> str:
    return re.sub(r'[^A-Z0-9.\-^]', '_', symbol.upper())


def write_json(path, data) -> None:
    _devdb().check_write(path)
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, 'w', encoding='utf-8') as handle:
        json.dump(data, handle, separators=(',', ':'))
    os.replace(tmp, path)


SYMBOL_ONLY = ('symbols', 'subjects', 'symbol_ratings')


def symbol_only(old: dict, new: dict) -> bool:
    """A merge that changed nothing but the symbols (and what follows from them: subjects, symbol_ratings)."""
    keys = (set(old) | set(new)) - set(SYMBOL_ONLY)
    return all(old.get(k) == new.get(k) for k in keys) and any(old.get(k) != new.get(k) for k in SYMBOL_ONLY)


def compact(item: dict) -> dict:
    # 12/05/2026 (disk, personal): the by_symbol copy keeps the count of the item's symbols (symbols_n), not the list (a
    # Motley Fool item lists ~200; the lists were 65% of by_symbol). The toxicity check reads symbols_n; the day files
    # and the news database keep the full list (osa_prod news_store.cpp compact())
    out = {}
    for k in INDEX_FIELDS:
        v = item.get(k)
        if v in (None, '', []):
            continue
        if k == 'symbols':
            out['symbols_n'] = len(v) if isinstance(v, list) else 1
            continue
        out[k] = v
    if item.get('subjects') is not None:
        out['subjects'] = item['subjects']      # [] too: the item is about none of its symbols
    if out.get('summary') and len(out['summary']) > 240:
        out['summary'] = out['summary'][:237].rstrip() + '...'
    return out


# 11/23/2026 DESIGN: the merge churn of the day files (the owner chose option a: Store.merge_batch_sec).
# Measured read-only on the live store: 2026-11-20 holds 89401 lines (109.9 MB) for 5740 ids, and its final items
# alone are 4.7 MB. 78880 lines (102.1 MB) are merges that changed only symbols / subjects / symbol_ratings, 72297
# of them from nasdaq. 593 items with 20 or more symbols make 78607 of the lines. The worst is a market wrap
# ("Stock Indices Plunge Amid Broad Market Weakness": 681 lines, 679 symbols, subjects []): nasdaq's per-symbol
# query returns the same market-wide story for every symbol it is asked about, so each poll adds a few symbols and
# every add appends the whole item again. osa_prod's C++ Store::add does the same, line for line (its news_store.h has this note too).
# The readers do not all agree on what a line means:
#   - Store._day / Store::day (osa_prod), reader.news_for and by_symbol: the last line of an id is the item.
#   - osa_ingest: every line is a KIND_NEWS_ITEM record ("a later line of the same id = its newer version").
#   - osa_news_db: a symbol-only line updates the item's mentions in place, and a new API or rating makes an
#     ItemVersion. Every record keeps src / src_off, the line's byte offset in the day file.
#   - followers keep (inode, offset) and read a replaced or shorter file from its start.
# So a compaction (rewrite a day file to one line per id) or a delta line format would change what osa_ingest and
# osa_news_db hold (fewer records, src_off pointing at other bytes, a re-read of a replaced file), not only the
# bytes. The final items would stay the same, but their records would not. This cannot be shown equal on a copy,
# so it is not done here.
# The options, smallest first:
#   a. merge-only coalescing: a merge that changes only symbols / subjects / symbol_ratings is kept in memory
#      (in pending, by id) and written at most once per N minutes per id, and at stop. The final item is the same,
#      with fewer osa_ingest records (osa_news_db makes none for them). Readers see the older symbol list for up
#      to N minutes. Both stores need it, plus a parity test.
#   b. no market-wide stories from per-symbol queries: a nasdaq item that already names more than K symbols with
#      subjects [] is not merged with another symbol. This changes the final items (smaller symbol lists), which
#      is right for by_symbol and the hot list, but it is a data change the owner has to decide on.
#   c. close-of-day compaction of a finished day (no follower writes it any more) to one line per id, after
#      osa_ingest and osa_news_db have both read it to its end. The history stays in their databases.


class Store:
    def __init__(self, root=None, keep_days: int = 90, max_per_symbol: int = 400, clock=utc_now):
        self.root = root or paths.news_root()
        # the database trees: <data>/db/news/<tree>, else the old <root>/<tree> until the migration (paths.news_tree)
        self.store_dir = paths.news_tree(self.root, 'store')
        self.index_dir = paths.news_tree(self.root, 'by_symbol')
        self.archive_dir = paths.news_tree(self.root, 'archive')
        self.keep_days, self.max_per_symbol, self.clock = keep_days, max_per_symbol, clock
        self._days = {}             # day -> {'size': bytes read, 'items': {id: item}}
        self._facts = None          # company names for each item's subjects (subject.py)
        # 11/23/2026 (osa_prod's C++ news manager was killed as hung, no heartbeat for 180 s, while one add of a
        # nasdaq poll - 2000 items, ~1000 merged, over day files of 100+ MB - ran on a loaded box): called again
        # and again while add() and rebuild() work, about every 0.2 s while they wait for store/.lock (another
        # writer: SIP's direct fetch, the CLI, a rebuild), every 2000 lines of a day file read, every 25 items and
        # for each by_symbol file. The news manager beats its heartbeat there. None: one blocking flock, as before.
        self.progress = None
        self._lines_read = 0
        # 11/23/2026 (the day files' merge churn, option a of the design note above): with merge_batch_sec > 0 a
        # merge that changes only SYMBOL_ONLY fields is held here and written at most once per merge_batch_sec per
        # id (flush), or at once with the next merge of that id that changes anything else. id -> {'day', 'item':
        # the item as it will be written, 'base': the stored item it was merged onto, 'since': first held (Unix s)}.
        # 0 (the default; the other writers): every merge is written at once, as before. Readers of the files see
        # a held symbol up to merge_batch_sec late; a crash loses at most merge_batch_sec of symbol additions.
        self.merge_batch_sec = 0.0
        # 12/04/2026 (disk; osa_prod news_store.h): an item naming more than index_max_symbols symbols (a Motley Fool
        # article lists ~200 tickers) is filed in by_symbol only under its subjects; 0 = every symbol, as before
        self.index_max_symbols = 0
        self.held = {}

    def company_of(self, symbol: str) -> str:
        if self._facts is None:
            from .facts import Facts
            self._facts = Facts(os.path.dirname(os.path.abspath(self.root)))
        try:
            return self._facts.company(symbol)
        except Exception:               # noqa: BLE001 - no name: the ticker still counts
            return ''

    # ---- files ----
    def day_file(self, day: str) -> str:
        return os.path.join(self.store_dir, day, 'news.jsonl')

    def index_file(self, symbol: str) -> str:
        return os.path.join(self.index_dir, f"{_safe(symbol)}.json")

    def days(self) -> list:
        try:
            return sorted(d for d in os.listdir(self.store_dir) if DAY_RE.match(d))
        except OSError:
            return []

    @contextlib.contextmanager
    def lock(self):
        os.makedirs(self.store_dir, exist_ok=True)
        with open(os.path.join(self.store_dir, '.lock'), 'a') as handle:
            if fcntl and self.progress is None:
                fcntl.flock(handle, fcntl.LOCK_EX)
            elif fcntl:
                while True:             # the caller's heartbeat goes on while another writer holds the lock
                    try:
                        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        break
                    except BlockingIOError:
                        self._tick()
                        time.sleep(0.2)
            try:
                yield
            finally:
                if fcntl:
                    fcntl.flock(handle, fcntl.LOCK_UN)

    def _tick(self) -> None:
        if self.progress is not None:
            self.progress()

    def _day(self, day: str) -> dict:
        """The day's items, read on from where this process last read (other writers append too)."""
        rec = self._days.setdefault(day, {'size': 0, 'items': {}})
        path = self.day_file(day)
        try:
            size = os.path.getsize(path)
        except OSError:
            return rec
        if size < rec['size']:          # replaced (rebuild by hand): read it again
            rec.update(size=0, items={})
        if size > rec['size']:
            with open(path, 'rb') as handle:
                handle.seek(rec['size'])
                data = handle.read()
            end = data.rfind(b'\n') + 1     # a torn last line is read next time, once it is whole
            for line in data[:end].splitlines():
                self._lines_read += 1
                if self._lines_read % 2000 == 0:
                    self._tick()
                try:
                    item = json.loads(line)
                    rec['items'][item['id']] = item
                except (ValueError, KeyError, TypeError):
                    continue
            rec['size'] += end
        return rec

    def items_of_day(self, day: str) -> list:
        return list(self._day(day)['items'].values())

    def get(self, item_id: str, day: str):
        return self._day(day)['items'].get(item_id)

    # ---- writing ----
    def add(self, items) -> dict:
        """Adds items (duplicates merged). Returns {'new', 'merged', 'symbols': set of symbols changed,
        'items': the new and changed items as stored (or held, see merge_batch_sec), 'too_old'}."""
        stats = {'new': 0, 'merged': 0, 'symbols': set(), 'too_old': 0, 'items': []}
        oldest = (self.clock() - datetime.timedelta(days=self.keep_days)).strftime('%Y-%m-%dT%H:%M:%SZ')
        items = [i for i in items or [] if i and i.get('id') and i.get('time')]
        kept = [i for i in items if i['time'] >= oldest]     # history some APIs send along (Finviz: a year)
        stats['too_old'] = len(items) - len(kept)
        items = kept
        if not items:
            return stats
        now = self.clock().timestamp()
        with self.lock():
            lines = {}
            changed = []                # written now (the day files and by_symbol)
            out = []                    # written or held, in order (the stats)
            for done, item in enumerate(items, 1):
                if done % 25 == 0:
                    self._tick()
                ts = parse_iso(item['time'])
                if ts is None:
                    continue
                item['subjects'] = subjects(item, self.company_of)
                set_symbol_ratings(item, self.company_of)
                day = et_day(ts)
                rec = self._day(day)
                old = self._current(rec, item['id'])
                if old is None:
                    new, is_new = item, True
                else:
                    new, did = merge(old, item)
                    if not did:
                        continue
                    rate(new)                   # the joined summary / kind can change the rating
                    new['subjects'] = subjects(new, self.company_of)
                    set_symbol_ratings(new, self.company_of)
                    is_new = False
                out.append(new)
                stats['new' if is_new else 'merged'] += 1
                if not is_new and self.merge_batch_sec > 0 and symbol_only(old, new):
                    h = self.held.get(item['id'])
                    self.held[item['id']] = {'day': day, 'item': new, 'base': rec['items'].get(item['id']),
                                             'since': h['since'] if h else now}
                    continue
                self.held.pop(item['id'], None)     # this line carries the held symbols with it
                rec['items'][item['id']] = new
                lines.setdefault(day, []).append(new)
                changed.append(new)
            self._write(lines, changed)
            self._flush(now, False)
            if out:
                stats['symbols'] = {s for i in out for s in i.get('symbols') or []}
                stats['items'] = out
        return stats

    def _current(self, rec, item_id):
        """The item as this store has it: a held merge (onto the stored item it was merged onto; another
        writer's newer line merged in first), else the stored item."""
        stored = rec['items'].get(item_id)
        h = self.held.get(item_id)
        if h is None:
            return stored
        if stored == h['base'] or stored is None:
            return h['item']
        joined, did = merge(stored, h['item'])
        if did:
            rate(joined)
            joined['subjects'] = subjects(joined, self.company_of)
            set_symbol_ratings(joined, self.company_of)
        h['base'] = stored
        h['item'] = joined
        return joined

    def flush(self, force: bool = False) -> int:
        """Writes the held merges whose merge_batch_sec is up (all of them with force: a stop, a day rollover, a
        rebuild). Returns how many lines it wrote."""
        if not self.held:
            return 0
        now = self.clock().timestamp()
        if not force and all(now - h['since'] < self.merge_batch_sec for h in self.held.values()):
            return 0
        with self.lock():
            return self._flush(now, force)

    def _flush(self, now: float, force: bool) -> int:
        lines, changed = {}, []
        for item_id in [i for i, h in self.held.items() if force or now - h['since'] >= self.merge_batch_sec]:
            h = self.held[item_id]
            rec = self._day(h['day'])
            item = self._current(rec, item_id)
            del self.held[item_id]
            if item == rec['items'].get(item_id):
                continue                            # another writer's line has it all already
            rec['items'][item_id] = item
            lines.setdefault(h['day'], []).append(item)
            changed.append(item)
        self._write(lines, changed)
        return len(changed)

    def _write(self, lines: dict, changed: list) -> None:
        for day, recs in lines.items():
            path = self.day_file(day)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            data = ''.join(json.dumps(r, separators=(',', ':'), ensure_ascii=False) + '\n' for r in recs)
            data = data.encode('utf-8')
            _devdb().check_write(path)
            with open(path, 'ab') as handle:
                if handle.tell() > 0:
                    with open(path, 'rb') as check:
                        check.seek(-1, os.SEEK_END)
                        if check.read(1) != b'\n':
                            data = b'\n' + data
                start = handle.tell()
                handle.write(data)
            rec = self._days[day]
            if rec['size'] == start:
                rec['size'] = start + len(data)
        if changed:
            self._index(changed)
            with open(os.path.join(self.store_dir, 'last_write'), 'w') as handle:
                handle.write(f"{utc_now().timestamp():.0f}\n")

    def index_symbols(self, item) -> list:
        """The symbols ITEM is filed under in by_symbol (index_max_symbols, osa_prod Store::index_symbols)."""
        syms = item.get('symbols') or []
        if self.index_max_symbols > 0 and len(syms) > self.index_max_symbols:
            subj = set(item.get('subjects') or [])
            return [s for s in syms if s in subj]
        return list(syms)

    def _index(self, items) -> None:
        by_symbol = {}
        for item in items:
            syms = self.index_symbols(item)
            if not syms:
                continue
            c = compact(item)
            for s in syms:
                by_symbol.setdefault(s, []).append(c)
        os.makedirs(self.index_dir, exist_ok=True)
        cutoff = (self.clock() - datetime.timedelta(days=self.keep_days)).strftime('%Y-%m-%dT%H:%M:%SZ')
        for symbol, new in by_symbol.items():
            self._tick()
            path = self.index_file(symbol)
            try:
                with open(path, encoding='utf-8') as handle:
                    doc = json.load(handle)
            except (OSError, ValueError):
                doc = {'symbol': symbol, 'items': []}
            merged = {i['id']: i for i in doc.get('items') or [] if i.get('id')}
            for i in new:
                merged[i['id']] = i
            keep = sorted((i for i in merged.values() if (i.get('time') or '') >= cutoff),
                          key=lambda i: i.get('time') or '', reverse=True)[:self.max_per_symbol]
            if doc.get('items') == keep:            # 12/04/2026 (disk): the same items: not written again
                continue
            write_json(path, {'symbol': symbol, 'updated': utc_now().strftime('%Y-%m-%dT%H:%M:%SZ'), 'items': keep})

    def rebuild(self) -> dict:
        """Writes every by_symbol file again from the day files of the last keep_days days."""
        self.flush(force=True)              # the held merges first: the files are what the rebuild reads
        with self.lock():
            self._days = {}
            first = et_day(self.clock() - datetime.timedelta(days=self.keep_days))
            by_symbol = {}
            n = 0
            for day in self.days():
                if day < first:
                    continue
                self._tick()
                for item in self.items_of_day(day):
                    n += 1
                    if n % 2000 == 0:
                        self._tick()
                    item['subjects'] = subjects(item, self.company_of)     # items stored before subjects too
                    set_symbol_ratings(item, self.company_of)                 # and before symbol_ratings
                    syms = self.index_symbols(item)
                    if syms:
                        c = compact(item)
                        for s in syms:
                            by_symbol.setdefault(s, []).append(c)
            if os.path.isdir(self.index_dir):
                shutil.rmtree(self.index_dir)
            os.makedirs(self.index_dir, exist_ok=True)
            for symbol, items in by_symbol.items():
                items.sort(key=lambda i: i.get('time') or '', reverse=True)
                write_json(self.index_file(symbol), {'symbol': symbol, 'updated': utc_now().strftime('%Y-%m-%dT%H:%M:%SZ'),
                                                     'items': items[:self.max_per_symbol]})
        return {'items': n, 'symbols': len(by_symbol)}

    def archive(self, apply: bool = False) -> list:
        """Days older than keep_days: gzip to archive/YYYY-MM-DD.news.jsonl.gz and remove the day folder.
        apply=False only lists them (dry run)."""
        last = et_day(self.clock() - datetime.timedelta(days=self.keep_days))
        old = [d for d in self.days() if d < last]
        if not apply:
            return old
        _devdb().check_write(self.archive_dir)
        with self.lock():
            os.makedirs(self.archive_dir, exist_ok=True)
            for day in old:
                src = self.day_file(day)
                dest = os.path.join(self.archive_dir, f"{day}.news.jsonl.gz")
                if os.path.exists(src):
                    with open(src, 'rb') as fin, gzip.open(dest + '.tmp', 'wb') as fout:
                        shutil.copyfileobj(fin, fout)
                    os.replace(dest + '.tmp', dest)
                shutil.rmtree(os.path.join(self.store_dir, day), ignore_errors=True)
                self._days.pop(day, None)
        return old

    def last_write(self):
        """Unix time of the last write that added or changed an item, or None."""
        try:
            return os.path.getmtime(os.path.join(self.store_dir, 'last_write'))
        except OSError:
            return None

    def stats(self) -> dict:
        days = self.days()
        today = et_day(self.clock())
        try:
            symbols = len(os.listdir(self.index_dir))
        except OSError:
            symbols = 0
        return {'days': len(days), 'first_day': days[0] if days else None, 'last_day': days[-1] if days else None,
                'today_items': len(self.items_of_day(today)) if today in days else 0, 'symbols': symbols,
                'last_write': self.last_write()}
