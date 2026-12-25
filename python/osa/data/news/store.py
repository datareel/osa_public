# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""store: the news store: one append-only JSON-lines file per US Eastern day of the item's time,
$OSA_PUBLIC_DATA/news/items/<YYYY-MM-DD>.jsonl, in the store line format (item.py; the last line of an id is the item).

Dedupe: an item is new unless its id (the headline hash) or its source id (<api> + the source's own article id) is
already known for the day. A known item from a second source, or with a new symbol, is merged and its merged line
appended; an item that changes nothing writes nothing. The source ids are kept next to the day file in <day>.sid
("api<TAB>source id<TAB>item id" lines). Both indexes are built from the files themselves, under the day file's
exclusive flock (json_io.locked_read_append), so two writers never add the same item twice. URLs are not a dedupe key.

Never lost on a crash: each add appends its lines and fsyncs before the lock is released. A torn last line is skipped
by every reader and closed with a newline by the next append."""
from osa.core import json_io
from osa.data.news.item import et_day, from_line, merge, to_line


class AddStats:
    def __init__(self):
        self.ok = True
        self.error = ""
        self.new_items = self.merged = self.duplicates = self.sid_duplicates = self.too_old = 0
        self.written = []

    def snapshot(self):
        c = AddStats()
        c.__dict__.update(self.__dict__)
        c.written = list(self.written)
        return c


class _DayIndex:
    def __init__(self):
        self.mark = json_io.FileMark()
        self.sid_mark = json_io.FileMark()
        self.by_id = {}
        self.by_sid = {}


def _index_sids(d, text, reset):
    if reset:
        d.by_sid.clear()
    pos = 0
    while pos < len(text):
        nl = text.find("\n", pos)
        if nl < 0:
            break
        l = text[pos:nl]
        t2 = l.rfind("\t")
        if t2 >= 0 and l.find("\t") < t2:
            d.by_sid[l[:t2]] = l[t2 + 1:]
        pos = nl + 1


def _index_lines(d, text, reset):
    if reset:
        d.by_id.clear()
    pos = 0
    while pos < len(text):
        nl = text.find("\n", pos)
        if nl < 0:
            break   # a torn last line: not an item
        if nl > pos:
            it = from_line(text[pos:nl])
            if it is not None:
                d.by_id[it.id] = it
        pos = nl + 1


class Store:
    def __init__(self, prod_data, keep_days=8):
        """keep_days: an item whose day is older than this (from now) is not stored"""
        self._dir = prod_data + "/news/items"
        self._keep = keep_days
        self._days = {}

    def dir(self):
        return self._dir

    RETAIN_DAYS = 90

    @staticmethod
    def prune(prod_data, now, retain_days=90):
        """Removes the day files (<day>.jsonl, <day>.sid, <day>.jsonl.lock) whose day is more than retain_days before
        now's US Eastern day (old_osa kept 90 days of its store; A115). Returns the days removed."""
        import os
        oldest = et_day(now - retain_days * 86400)
        d = prod_data + "/news/items"
        days = set()
        try:
            names = os.listdir(d)
        except OSError:
            return 0
        for n in names:
            if len(n) < 11 or n[4] != "-" or n[7] != "-" or n[10] != ".":
                continue
            day = n[:10]
            if day >= oldest:
                continue
            try:
                if not json_io.write_allowed(d + "/" + n):
                    continue
                os.remove(d + "/" + n)
                days.add(day)
            except OSError:
                pass
        return len(days)

    def day_path(self, day):
        return self._dir + "/" + day + ".jsonl"

    def add(self, items, now):
        from osa.data.news.rating import rate
        st = AddStats()
        oldest = et_day(now - self._keep * 86400)
        by_day = {}
        for i in items:
            d = et_day(i.time)
            if d < oldest:
                st.too_old += 1
                continue
            by_day.setdefault(d, []).append(i)
        for day in sorted(by_day):
            d = self._days.setdefault(day, _DayIndex())
            before = st.snapshot()
            sid_path = self._dir + "/" + day + ".sid"
            json_io.locked_read_append(sid_path, d.sid_mark, lambda tail, reset: (_index_sids(d, tail, reset), "")[1])
            sids = []

            def decide(tail, reset):
                _index_lines(d, tail, reset)
                out = []
                for nw in by_day[day]:
                    sid = nw.api + "\t" + nw.source_id if nw.source_id else ""
                    found = nw.id if nw.id in d.by_id else None
                    by_sid = False
                    if found is None and sid:
                        u = d.by_sid.get(sid)
                        if u is not None and u in d.by_id:
                            found = u
                            by_sid = True
                    if sid and sid not in d.by_sid:
                        d.by_sid[sid] = nw.id if found is None else found
                        sids.append(sid + "\t" + d.by_sid[sid] + "\n")
                    if found is None:
                        d.by_id[nw.id] = nw
                        out.append(to_line(nw) + "\n")
                        st.new_items += 1
                        st.written.append(nw)
                        continue
                    merged = d.by_id[found].copy()
                    if merge(merged, nw):
                        rate(merged)   # a merge (a summary filled in) is rated again
                        d.by_id[found] = merged
                        out.append(to_line(merged) + "\n")
                        st.merged += 1
                        st.written.append(merged)
                    elif by_sid:
                        st.sid_duplicates += 1
                    else:
                        st.duplicates += 1
                return "".join(out)

            ok, why = json_io.locked_read_append(self.day_path(day), d.mark, decide)
            if not ok:   # nothing of this day was written: forget the index and say so
                self._days.pop(day, None)
                before.ok = False
                before.error = why
                st = before
                continue
            if sids:
                text = "".join(sids)
                json_io.locked_read_append(sid_path, d.sid_mark,
                                           lambda tail, reset: (_index_sids(d, tail, reset), text)[1])
        return st

    def day_items(self, day, bad=None):
        """the items of a day file: each id's last line, in the order the ids first appear; bad (a list): [count]"""
        out, at, nbad = [], {}, 0
        text = json_io.read_text(self.day_path(day))
        if text is not None:
            pos = 0
            while pos < len(text):
                nl = text.find("\n", pos)
                if nl < 0:
                    break
                if nl > pos:
                    it = from_line(text[pos:nl])
                    if it is not None:
                        if it.id in at:
                            out[at[it.id]] = it
                        else:
                            at[it.id] = len(out)
                            out.append(it)
                    else:
                        nbad += 1
                pos = nl + 1
        if bad is not None:
            bad[:] = [nbad]
        return out
