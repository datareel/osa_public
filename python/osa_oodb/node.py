# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""Production's gxObjRepl object databases, read from Python through the DataReel 7.5 `datareel` package (read only).

    from osa_oodb import node
    with node.open_db('news') as db:                    # $OSA_DATA/db/objrepl/news, production's root, read only
        for o in db.news_day('2026-11-20'):             # every news object of the day (the day index, no id scan)
            ...

Where a database is: the host's one gxObjRepl node, the main data root's db/objrepl/hub (osa_repl_hub primary; on the
standby the copy named by $OSA_OBJREPL_HUB, ~/osa_objrepl_hub), as its "NAME-CLASS" databases. That is the current
copy: every writer's commits reach it through its spool (osa_objrepl.sh send / osa_repl_hub). hub=False reads a
writer's own root db/objrepl/NAME instead (the shadow roots of 11/19, no longer sent to: older days only). A database
that is standalone in flags/dev_databases is read from the dev root (osa_devdb). Production's copies are only read.

The indexes: each root names its own in its *.def files (DB.IX.ix.btx.def holds "B:OFF:LEN", DB.IX.vix.def
"V:OFF:DIM"), so the spec given to datareel.Reader is read from the folder, never typed here.

Never a long call on production's node: every read is one small call (find_key on a day index, then get() per id), so
the C++ writer's commits never wait on this process (datareel takes the node journal's shared lock per call). ids() of a
whole database is used only on the small "days" databases. A datareel.Error while the node makes a database file or
takes a full send is retried a few times, then raised.
"""
from __future__ import annotations

import contextlib
import glob
import os
import struct
import sys
import time
from pathlib import Path

from . import layouts

_HERE = Path(__file__).resolve().parent
if str(_HERE.parent) not in sys.path:
    sys.path.insert(0, str(_HERE.parent))
import osa_devdb  # noqa: E402

try:
    import datareel                     # DataReel 7.5.2: pip install datareel-7.5.2-cp312-cp312-linux_x86_64.whl
except ImportError:                     # pragma: no cover - reported by need_datareel()
    datareel = None

RETRIES = 5
RETRY_SLEEP = 0.2


class NoDatareel(RuntimeError):
    """The datareel package (DataReel 7.5.2) is not installed for this Python."""


def need_datareel():
    if datareel is None:
        raise NoDatareel('the datareel package is not installed (DataReel 7.5.2: python3.12 -m pip install --user '
                         '--no-index datareel-7.5.2-cp312-cp312-linux_x86_64.whl; docs: datareel python/README.md)')
    return datareel


def objrepl_root(name: str) -> Path:
    """db/objrepl/NAME of this process: production's (read only), or the dev copy when NAME is standalone"""
    default = osa_devdb.main_root() / 'db' / 'objrepl' / name
    if osa_devdb.is_standalone(name):
        return osa_devdb.dev_root() / 'db' / 'objrepl' / name
    return default


def hub_root() -> Path:
    """The host's one node: db/objrepl/hub, else (the standby) $OSA_OBJREPL_HUB or ~/osa_objrepl_hub"""
    main = objrepl_root('hub')
    if (main / 'objrepl.conf').exists():
        return main
    return Path(os.environ.get('OSA_OBJREPL_HUB') or '~/osa_objrepl_hub').expanduser()


def index_spec(root, prefix: str = '') -> str:
    """The node's index spec from its *.def files ("IX:DB:B:OFF:LEN,IX:DB:V:OFF:DIM", sorted). prefix: only the
    databases "PREFIX-..." (the hub)."""
    out = []
    for f in sorted(glob.glob(os.path.join(str(root), '*.def'))):
        base = os.path.basename(f)[:-4]                     # DB.IX.ix.btx / DB.IX.vix
        if base.endswith('.ix.btx'):
            stem = base[:-7]
        elif base.endswith('.vix'):
            stem = base[:-4]
        else:
            continue
        db, dot, ix = stem.rpartition('.')
        if not dot or (prefix and not db.startswith(prefix + '-')):
            continue
        try:
            kind = Path(f).read_text(encoding='ascii').strip()
        except OSError:
            continue
        parts = kind.split(':')
        if len(parts) != 3 or parts[0] not in ('B', 'V') or not all(p.isdigit() for p in parts[1:]):
            continue
        out.append('%s:%s:%s' % (ix, db, kind))
    return ','.join(out)


class Db:
    """One production database (a gxObjRepl root, or its part of the hub), read only."""

    def __init__(self, name: str, root=None, hub: bool = True):
        dr = need_datareel()
        self.name = name
        if root is None:
            standalone = osa_devdb.is_standalone(name)
            root = hub_root() if hub and not standalone else objrepl_root(name)
        self.root = Path(root)
        if not (self.root / 'objrepl.conf').exists() and not (self.root / 'node.jnl').exists():
            raise FileNotFoundError('%s: no gxObjRepl node there' % self.root)
        # a hub holds "NAME-CLASS" databases; a writer's own root holds CLASS (the folder says which)
        self.hub = bool(glob.glob(os.path.join(str(self.root), name + '-*.gxd')))
        self.spec = index_spec(self.root, name if self.hub else '')
        self._r = self._retry(lambda: dr.Reader(str(self.root), self.spec))
        self._ix = {}
        for item in self.spec.split(',') if self.spec else []:
            ix, db, kind = item.split(':', 2)
            self._ix[(db, kind[0])] = ix

    # -- the plumbing ---------------------------------------------------------------------------------------
    def _retry(self, fn):
        for i in range(RETRIES):
            try:
                return fn()
            except datareel.Error:
                if i == RETRIES - 1:
                    raise
                time.sleep(RETRY_SLEEP * (i + 1))

    def _db(self, cls: str) -> str:
        return '%s-%s' % (self.name, cls) if self.hub else cls

    def close(self):
        if self._r is not None:
            self._r.close()
            self._r = None

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()

    @property
    def role(self):
        return self._r.role

    @property
    def seq(self):
        return self._r.seq

    def databases(self):
        """This database's classes (in a hub: its "NAME-CLASS" databases, without the prefix)"""
        dbs = self._retry(self._r.databases)
        if not self.hub:
            return [d for d in dbs if not d.startswith('_')]
        return [d[len(self.name) + 1:] for d in dbs if d.startswith(self.name + '-')]

    def get(self, cls: str, oid: int):
        """The object's bytes, None when it is not live"""
        return self._retry(lambda: self._r.get(self._db(cls), oid))

    def day_ids(self, cls: str, day: str):
        """The ids of CLS's objects of DAY by its day index (B:8:4, the u32 yyyymmdd at offset 8 of every layout)"""
        ix = self._ix.get((self._db(cls), 'B'))
        if not ix:
            raise LookupError('%s: %s has no day index (%s)' % (self.root, self._db(cls), self.spec or 'none'))
        key = struct.pack('<I', layouts.day_number(day))
        return sorted(self._retry(lambda: self._r.find_key(ix, key)))

    def small_ids(self, cls: str):
        """Every live id of a small database ("days" marks, the learning / forecast days): never the big ones"""
        return self._retry(lambda: self._r.ids(self._db(cls)))

    def nearest(self, cls: str, query, k: int = 10):
        ix = self._ix.get((self._db(cls), 'V'))
        if not ix:
            raise LookupError('%s: %s has no vector index' % (self.root, self._db(cls)))
        return self._retry(lambda: self._r.nearest(ix, query, k))

    def _objects(self, cls, ids, decode):
        for oid in ids:
            b = self.get(cls, oid)
            if b is not None:                       # removed between the index read and get()
                yield oid, decode(b)

    # -- per database -----------------------------------------------------------------------------------------
    def news_day(self, day: str, classes=('objects', 'story_market', 'story_world')):
        """news / news_learn: (id, layouts.NewsObject) of the day, each class's objects in id order"""
        for cls in classes:
            if (self._db(cls), 'B') in self._ix:
                yield from self._objects(cls, self.day_ids(cls, day), layouts.decode_news)

    def records_day(self, day: str, cls: str = 'records'):
        """realtime / patterns: (id, layouts.Record) of the day in seq order. realtime ids are yyyymmdd << 36 | seq,
        so the day's ids come from the index already in seq order."""
        out = list(self._objects(cls, self.day_ids(cls, day), layouts.decode_record))
        out.sort(key=lambda t: t[1].header.seq)
        return out

    def day_marks(self):
        """realtime / patterns: {day: layouts.DayMark}"""
        out = {}
        for oid in self.small_ids('days'):
            b = self.get('days', oid)
            if b is not None:
                m = layouts.decode_day_mark(b)
                out[m.day or 'store'] = m
        return out

    def days(self):
        """learning / forecast: the days held (YYYY-MM-DD, oldest first)"""
        return sorted(layouts.day_text(i) for i in self.small_ids('days') if 19000101 <= i <= 29991231)

    def day_text(self, day: str):
        """learning / forecast: layouts.DayText of DAY (the day's own text export), None when it is not held"""
        b = self.get('days', layouts.day_number(day))
        return None if b is None else layouts.decode_day(b)

    def cones_day(self, day: str):
        """forecast: (id, layouts.Cone) of the day"""
        return list(self._objects('cones', self.day_ids('cones', day), layouts.decode_cone))


@contextlib.contextmanager
def open_db(name: str, root=None, hub: bool = True):
    db = Db(name, root=root, hub=hub)
    try:
        yield db
    finally:
        db.close()
