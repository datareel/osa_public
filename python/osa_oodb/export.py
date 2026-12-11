# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The OSA text export, in Python: one object per line, the same format for every OSA object database
(cpp/osa_news_db FORMAT.md "The text export"; cpp/osa_learn_db FORMAT.md; cpp/osa_sip_cone forecast_db.h):

    #osa-<kind>-export 1 day=YYYY-MM-DD objects=N
    <class>\\t<lid>\\t<members>\\t parent=<lid>|- \\t<narrative>
    #checksum sha256=<hex of every line above, each with its \\n> objects=N

`ExportObject` gives the members as typed attributes (strings, lists, numbers, references), its parent and
children. The same parser reads a day from a nightly export file and from a replicated object: a learning or
forecast day object is the day's whole export (osa_oodb.layouts.decode_day), a news object is one export line
(layouts.NewsObject.line, the replicated ids as local ids). Stdlib only.
"""
from __future__ import annotations

import gzip
import hashlib
import sys
from pathlib import Path

_READER_DIR = Path(__file__).resolve().parents[2] / 'cpp' / 'osa_learn_db'
if str(_READER_DIR) not in sys.path:
    sys.path.insert(0, str(_READER_DIR))
from osa_learn_db_reader import ExportError, _unesc, parse_members  # noqa: E402
from osa_learn_db_reader import _value as _learn_value  # noqa: E402

def _value(tok):
    """A member token: as the learning reader, plus a number list [n,n,...] (news FORMAT.md: NaN = no value)"""
    if len(tok) >= 2 and tok[0] == '[' and tok[1] not in '"]':
        return [float(x) for x in tok[1:-1].split(',')]
    return _learn_value(tok)


__all__ = ['ExportError', 'ExportObject', 'ExportDay', 'parse_line', 'parse_members']


class ExportObject:
    """One object: cls, lid, the members as attributes (in order in .members), parent_lid, children, narrative."""

    def __init__(self, day, cls, lid, raw, parent_lid, narrative):
        self._day, self.cls, self.lid, self.parent_lid, self.narrative = day, cls, lid, parent_lid, narrative
        self.raw = raw                       # {name: the export token}, in members() order
        self.children = []
        self.members = {k: _value(tok) for k, tok in raw.items()}

    def __getattr__(self, name):
        # a member by name (o.ticker); members never shadow the object's own fields (cls, lid, raw, members, ...)
        try:
            return self.__dict__['members'][name]
        except KeyError:
            raise AttributeError(name) from None

    @property
    def parent(self):
        return self._day.by_lid.get(self.parent_lid) if self._day is not None else None

    def ref(self, name):
        """A reference member: the object in this day, ('@', event id) for one outside it, None for none"""
        tok = self.raw.get(name)
        if tok is None or tok == '-':
            return None
        if tok.startswith('@'):
            return self._day.by_id.get(tok[1:], ('@', tok[1:])) if self._day is not None else ('@', tok[1:])
        return self._day.by_lid.get(int(tok)) if self._day is not None else int(tok)

    def walk(self, depth=0):
        yield self, depth
        for c in self.children:
            yield from c.walk(depth + 1)

    def __repr__(self):
        return '<%s %s>' % (self.cls, getattr(self, 'event_id', self.lid))


def parse_line(line: str, day=None) -> ExportObject:
    f = line.split('\t', 4)
    if len(f) != 5 or not f[3].startswith('parent='):
        raise ExportError('an export line without its 5 fields')
    parent = f[3][7:]
    return ExportObject(day, f[0], int(f[1]), parse_members(f[2]), None if parent == '-' else int(parent), _unesc(f[4]))


class ExportDay:
    """One day's export: kind ('news', 'news-learn', 'learn', 'forecast'), day, the objects and their tree."""

    def __init__(self):
        self.kind, self.day, self.objects, self.by_lid, self.by_id, self.roots, self.sections = '', '', [], {}, {}, [], []

    @classmethod
    def load(cls, path, verify=True):
        p = str(path)
        opener = gzip.open if p.endswith('.gz') else open
        with opener(p, 'rb') as f:
            return cls.parse(f.read().decode('utf-8'), verify=verify)

    @classmethod
    def parse(cls, text: str, verify=True):
        d = cls()
        lines = text.split('\n')
        first = lines[0] if lines else ''
        if not (first.startswith('#osa-') and '-export ' in first):
            raise ExportError('not an OSA text export')
        d.kind = first[5:first.index('-export ')]
        head = dict(kv.split('=', 1) for kv in first.split()[2:] if '=' in kv)
        d.day = head.get('day', '')
        sha, checksum = hashlib.sha256(), None
        for line in lines:
            if line.startswith('#checksum '):
                checksum = line
                break
            sha.update((line + '\n').encode('utf-8'))
            if line.startswith('#section '):
                d.sections.append(line[9:].strip())
            if not line or line.startswith('#'):
                continue
            o = parse_line(line, d)
            d.objects.append(o)
            d.by_lid[o.lid] = o
            eid = o.members.get('event_id')
            if isinstance(eid, str) and eid:
                d.by_id[eid] = o
        if verify:
            if checksum is None or ('sha256=%s ' % sha.hexdigest()) not in checksum + ' ':
                raise ExportError('checksum mismatch: the export was changed')
            want = head.get('objects')
            if want is not None and want.isdigit() and int(want) != len(d.objects):
                raise ExportError('the export holds %d objects, its head says %s' % (len(d.objects), want))
        for o in d.objects:
            p = d.by_lid.get(o.parent_lid)
            if p is not None:
                p.children.append(o)
            else:
                d.roots.append(o)
        return d

    def of(self, cls):
        return [o for o in self.objects if o.cls == cls]

    def counts(self):
        c = {}
        for o in self.objects:
            c[o.cls] = c.get(o.cls, 0) + 1
        return c
