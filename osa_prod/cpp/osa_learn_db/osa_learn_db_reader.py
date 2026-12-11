#!/usr/bin/env python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The dev-side reader of the learning object database (cpp/osa_learn_db, FORMAT.md).

Python develops, C++ runs production: this reader takes the nightly text export (the master copy,
db/learning/export/YYYY/MM/DD.txt) and gives back the same objects as plain Python objects, with the
references resolved into the object graph. Nothing is parsed out of a JSON payload: every member is a
typed field of the export line. Stdlib only.

    from osa_learn_db_reader import LearnDay
    d = LearnDay.load('db/learning/export/2026/11/05.txt')
    for t in d.of('Trade'):
        print(t.narrative, t.ref('loss_review') and t.ref('loss_review').lesson)

    python3 osa_learn_db_reader.py FILE [--class Trade] [--ticker AEHL] [--counts] [--check]
"""
import argparse
import hashlib
import sys

__all__ = ['LearnObject', 'LearnDay', 'ExportError', 'parse_members']


class ExportError(ValueError):
    pass


def _unquote(t):
    if len(t) < 2 or t[0] != '"' or t[-1] != '"':
        raise ExportError('not a quoted string: %r' % t[:40])
    out, i = [], 1
    while i < len(t) - 1:
        c = t[i]
        if c == '\\':
            i += 1
            n = t[i]
            out.append({'t': '\t', 'n': '\n', 'r': '\r'}.get(n, n))
        else:
            out.append(c)
        i += 1
    return ''.join(out)


def _unesc(s):
    out, i = [], 0
    while i < len(s):
        c = s[i]
        if c == '\\' and i + 1 < len(s):
            i += 1
            out.append({'t': '\t', 'n': '\n', 'r': '\r'}.get(s[i], s[i]))
        else:
            out.append(c)
        i += 1
    return ''.join(out)


def _split_list(t):
    """[..] of quoted strings -> list of str"""
    if len(t) < 2 or t[0] != '[' or t[-1] != ']':
        raise ExportError('not a list: %r' % t[:40])
    out, i, end = [], 1, len(t) - 1
    while i < end:
        j = i + 1
        while j < end:
            if t[j] == '\\':
                j += 2
                continue
            if t[j] == '"':
                break
            j += 1
        out.append(_unquote(t[i:j + 1]))
        i = j + 1
        if i < end and t[i] == ',':
            i += 1
    return out


def parse_members(s):
    """The members field: name=value separated by spaces -> {name: raw token} (in order)"""
    out, i, n = {}, 0, len(s)
    while i < n:
        while i < n and s[i] == ' ':
            i += 1
        eq = s.find('=', i)
        if eq < 0:
            break
        name, j, depth, inq = s[i:eq], eq + 1, 0, False
        while j < n:
            c = s[j]
            if inq:
                if c == '\\':
                    j += 1
                elif c == '"':
                    inq = False
            elif c == '"':
                inq = True
            elif c == '[':
                depth += 1
            elif c == ']':
                depth -= 1
            elif c == ' ' and depth == 0:
                break
            j += 1
        out[name] = s[eq + 1:j]
        i = j
    return out


def _value(tok):
    if tok == '-':
        return None                       # an empty reference
    if tok.startswith('"'):
        return _unquote(tok)
    if tok.startswith('['):
        return _split_list(tok)
    if tok.startswith('@'):
        return ('@', tok[1:])             # a reference to another day / database, by event id
    try:
        return int(tok)
    except ValueError:
        return float(tok)


class LearnObject:
    """One object of the day: cls, lid, the members as attributes, parent, children, narrative."""

    def __init__(self, day, cls, lid, members, parent, narrative):
        self._day, self.cls, self.lid, self.parent_lid, self.narrative = day, cls, lid, parent, narrative
        self._raw = members
        self.children = []
        for k, tok in members.items():
            setattr(self, k, _value(tok))

    @property
    def parent(self):
        return self._day.by_lid.get(self.parent_lid)

    def ref(self, name):
        """A reference member resolved: the object in this day, or ('@', event id) for one outside it"""
        tok = self._raw.get(name)
        if tok is None or tok == '-':
            return None
        if tok.startswith('@'):
            return self._day.by_id.get(tok[1:], ('@', tok[1:]))
        return self._day.by_lid.get(int(tok))

    def refs(self, name):
        """A list of event ids resolved where they are in this day"""
        return [self._day.by_id.get(i, ('@', i)) for i in (getattr(self, name, None) or [])]

    def known(self, name):
        """False when the source did not give the member (body v2: on the object's `missing` list, value NaN); a v1
        object (before 11/10) has no list, so its 0 may still mean 'not available'"""
        v = getattr(self, name, None)
        if name in (getattr(self, 'missing', None) or []):
            return False
        return not (isinstance(v, float) and v != v)

    def walk(self, depth=0):
        yield self, depth
        for c in self.children:
            yield from c.walk(depth + 1)

    def __repr__(self):
        return '<%s %s>' % (self.cls, getattr(self, 'event_id', self.lid))


class LearnDay:
    """One day's export: the TradingDay root and every object under it."""

    def __init__(self):
        self.day, self.objects, self.by_lid, self.by_id, self.root = '', [], {}, {}, None

    @classmethod
    def load(cls, path, verify=True):
        with open(path, 'rb') as f:
            return cls.parse(f.read().decode('utf-8'), verify=verify)

    @classmethod
    def parse(cls, text, verify=True):
        d = cls()
        lines = text.split('\n')
        if not lines or not lines[0].startswith('#osa-learn-export '):
            raise ExportError('not a learning export')
        head = dict(kv.split('=', 1) for kv in lines[0].split()[2:])
        d.day = head.get('day', '')
        sha, checksum = hashlib.sha256(), None
        for line in lines:
            if line.startswith('#checksum '):
                checksum = line
                break
            sha.update((line + '\n').encode('utf-8'))
            if not line or line.startswith('#'):
                continue
            f = line.split('\t', 4)
            if len(f) != 5:
                raise ExportError('a line without 5 fields')
            parent = f[3][7:]
            o = LearnObject(d, f[0], int(f[1]), parse_members(f[2]), None if parent == '-' else int(parent), _unesc(f[4]))
            d.objects.append(o)
            d.by_lid[o.lid] = o
            d.by_id[o.event_id] = o
            if getattr(o, 'alias', ''):
                d.by_id.setdefault(o.alias, o)
        if verify and (checksum is None or 'sha256=%s ' % sha.hexdigest() not in checksum + ' '):
            raise ExportError('checksum mismatch: the export was changed')
        for o in d.objects:
            p = d.by_lid.get(o.parent_lid)
            if p is not None:
                p.children.append(o)
            elif o.cls == 'TradingDay':
                d.root = o
        return d

    def of(self, cls):
        return [o for o in self.objects if o.cls == cls]

    def ticker(self, t):
        return [o for o in self.objects if getattr(o, 'ticker', None) == t]

    def counts(self):
        c = {}
        for o in self.objects:
            c[o.cls] = c.get(o.cls, 0) + 1
        return c


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('export')
    ap.add_argument('--class', dest='cls')
    ap.add_argument('--ticker')
    ap.add_argument('--counts', action='store_true')
    ap.add_argument('--tree', action='store_true', help='the object tree with narratives')
    a = ap.parse_args(argv)
    d = LearnDay.load(a.export)
    if a.counts:
        for k, v in sorted(d.counts().items()):
            print('%-14s %d' % (k, v))
        return 0
    if a.tree:
        for o, depth in d.root.walk():
            print('  ' * depth + '%s: %s' % (o.cls, o.narrative))
        return 0
    objs = d.ticker(a.ticker) if a.ticker else d.objects
    for o in objs:
        if a.cls and o.cls != a.cls:
            continue
        print('%s\t%s\t%s' % (o.cls, o.event_id, o.narrative))
    return 0


if __name__ == '__main__':
    sys.exit(main())
