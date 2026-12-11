# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
`osa_news.sh feed` (DEV twin of osa_prod cpp/osa_news_hot/news_ops.h cmd_feed, 12/02/2026): OCA and OOA read the
OSA news database as their first news input.

Read only: the store's day files (<store>/YYYY-MM-DD/news.jsonl, append only, the last line of an id is the item) are
read without the store lock, up to their last whole line (a line still being written is left for the next run). The
items are written one JSON line each (the store's own bytes), oldest first. Without a cursor: every item of the days
since `since` (default 24 hours back) whose time is at or after it. With a cursor file (the reader's own file, never
in the OSA tree): only the lines appended since the last run (a new item, or a newer version of one); the first run
starts at the since day and skips what the older days already hold. The cursor ({"version": 1, "files": {day:
{"ino", "off"}}, "updated"}) is written after the items are out; a replaced file (another inode) is read again.

NOTICE: Rules based automation from public market data. It is not financial advice.
"""

from __future__ import annotations

import datetime
import json
import os
import re

from .items import et_day, iso, parse_iso

_DAY = re.compile(r'^\d{4}-\d{2}-\d{2}$')


def parse_since(text: str) -> datetime.datetime:
    """An ISO time (2026-12-02T14:00:00Z) or Unix seconds; ValueError otherwise."""
    t = parse_iso(text)
    if t is None:
        try:
            v = float(text)
        except ValueError:
            v = 0
        if v > 0:
            t = datetime.datetime.fromtimestamp(v, datetime.timezone.utc)
    if t is None:
        raise ValueError(f"--since: an ISO time (2026-12-02T14:00:00Z) or Unix seconds, not {text}")
    return t


def _load_cursor(path: str):
    try:
        with open(path, encoding='utf-8') as handle:
            doc = json.load(handle)
        have = isinstance(doc, dict) and 'files' in doc
    except (OSError, ValueError):
        doc, have = {}, False
    if not have:
        doc = {}
    if not isinstance(doc.get('files'), dict):
        doc['files'] = {}
    doc['version'] = 1
    return doc, have


def feed(store_root: str, since: datetime.datetime, symbols=(), apis=(), kinds=(), cursor_path: str = '',
         limit: int = 0, now: datetime.datetime | None = None, window_given: bool = False) -> tuple:
    """(the feed's lines (text, no new line) oldest first, save_cursor) - save_cursor() writes the cursor file, to be
    called after the lines are out (None without a cursor). window_given: --since or --hours was passed (the time
    test then applies on a cursor's later runs too)."""
    now = now or datetime.datetime.now(datetime.timezone.utc)
    symbols = {s.strip().upper() for s in symbols if s.strip()}
    apis = {s.strip() for s in apis if s.strip()}
    kinds = {s.strip() for s in kinds if s.strip()}
    first_day = et_day(since - datetime.timedelta(days=1))       # a day early: an item's day is its US Eastern day
    cursor, have_cursor = _load_cursor(cursor_path) if cursor_path else ({}, False)
    try:
        days = sorted(n for n in os.listdir(store_root)
                      if _DAY.match(n) and os.path.isdir(os.path.join(store_root, n)))
    except OSError:
        days = []
    latest = {}                 # id -> (the read order of its last line, the item, the line)
    seq = 0
    next_files = {}
    for day in days:
        path = os.path.join(store_root, day, 'news.jsonl')
        try:
            st = os.stat(path)
        except OSError:
            continue
        off = 0
        if cursor_path:
            prev = cursor['files'].get(day)
            if isinstance(prev, dict) and prev.get('ino', -1) == st.st_ino and prev.get('off', 0) <= st.st_size:
                off = int(prev.get('off', 0))
            elif day < first_day and day not in cursor['files']:
                off = st.st_size                # first sight of an older day: what it holds is not news to this reader
        elif day < first_day:
            continue
        end = off
        if off < st.st_size:
            with open(path, 'rb') as handle:
                handle.seek(off)
                pos = off
                for raw in handle:
                    if not raw.endswith(b'\n'):
                        break                   # no new line at the end: the writer is still writing it
                    pos += len(raw)
                    end = pos
                    line = raw[:-1].decode('utf-8', errors='replace')
                    if not line:
                        continue
                    try:
                        item = json.loads(line)
                    except ValueError:
                        continue
                    if not isinstance(item, dict) or not isinstance(item.get('id'), str):
                        continue
                    latest[item['id']] = (seq, item, line)
                    seq += 1
        if cursor_path:
            next_files[day] = {'ino': st.st_ino, 'off': end}
    since_iso = iso(since)
    by_time = not cursor_path or not have_cursor or window_given
    out = []
    for _, item, line in sorted(latest.values(), key=lambda x: x[0]):
        if by_time and str(item.get('time') or '') < since_iso:
            continue
        if symbols and not any(isinstance(v, str) and v.upper() in symbols for v in item.get('symbols') or []):
            continue
        if apis and not any(isinstance(v, str) and v in apis for v in item.get('apis') or []):
            continue
        if kinds and item.get('kind', '') not in kinds:
            continue
        out.append((str(item.get('time') or ''), line))
    out.sort(key=lambda x: x[0])                # stable: the read order within a time
    if limit > 0 and len(out) > limit:
        out = out[-limit:]                      # the newest
    lines = [line for _, line in out]
    if not cursor_path:
        return lines, None
    cursor['files'] = next_files                # days that left the store (archived) drop out of the cursor
    cursor['updated'] = iso(now)

    def save_cursor():
        parent = os.path.dirname(os.path.abspath(cursor_path))
        os.makedirs(parent, exist_ok=True)
        tmp = f"{cursor_path}.tmp.{os.getpid()}"
        with open(tmp, 'w', encoding='utf-8') as handle:
            handle.write(json.dumps(cursor, indent=1) + '\n')
        os.replace(tmp, cursor_path)
    return lines, save_cursor
