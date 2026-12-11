# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""osa_oodb: production's object databases from Python (DataReel 7.5 `datareel`, read only).

    python3 -m osa_oodb status                          each database's root, role, last commit, indexes
    python3 -m osa_oodb days NAME                       learning / forecast: the days the node holds; realtime /
                                                        patterns: the day marks
    python3 -m osa_oodb day NAME DAY [--counts] [--class C] [--limit N]
                                                        one day's objects (news, news_learn, learning, forecast,
                                                        realtime), as CLASS<tab>ID<tab>NARRATIVE or the class counts
    python3 -m osa_oodb dev-certs [--apply]             DEV's node certificates ($OSA_DEV_DATA/pki; dry run first)
    python3 -m osa_oodb dev-sync NAME [--days N | --day DAY]
                                                        production's objects of those days into DEV's OWN primary
                                                        ($OSA_DEV_DATA/db/objrepl/NAME; production only read: devnode.py)
    python3 -m osa_oodb dev-status [NAME ...]           DEV's nodes
    python3 -m osa_oodb dev-copy-test NAME [--port P] [--keep]
                                                        a Python copy, takeover and rejoin on scratch copies of DEV's node
    python3 -m osa_oodb parity [NAME ...] [--day DAY]   every decoder against production's own copies: the learning
                                                        and forecast day objects against the nightly export files
                                                        (text equal), the news objects against the day's export
                                                        (every event id there, its id and class; an open day's later
                                                        changes counted), the realtime records against their CRCs and
                                                        the day mark's count. Exit 1 on any difference (README.md).

Run from python/ (or with python/ on PYTHONPATH). NOTICE: data analysis only, not financial advice.
"""
from __future__ import annotations

import argparse
import collections
import datetime
import glob
import os
import sys

from . import export, layouts, node

NEWS_KEEP_DAYS = 90        # cpp/osa_news_db FORMAT.md: a day is open while within keep_days (90)
NAMES = ('news', 'news_learn', 'learning', 'forecast', 'realtime', 'patterns')
EXPORT_DIRS = {'learning': 'learning', 'forecast': 'forecast', 'news': 'news', 'news_learn': 'news_learn'}


def _status():
    rc = 0
    for name in NAMES:
        root = node.objrepl_root(name)
        try:
            with node.open_db(name) as db:
                dbs = db.databases()
                print('%-10s %-9s seq %-8s %s  [%s]' % (name, db.role, db.seq, ' '.join(dbs), db.spec or 'no indexes'))
        except FileNotFoundError:
            print('%-10s none      %s' % (name, root))
        except Exception as e:                      # one database that cannot be read does not hide the others
            print('%-10s ERROR     %s: %s' % (name, root, e))
            rc = 1
    return rc


def _export_file(name, day):
    """The day's latest nightly export file (DD.txt[.gz], DD.vN.txt[.gz]: the highest N), None when there is none"""
    base = os.path.join(str(node.osa_devdb.main_root()), 'db', EXPORT_DIRS[name], 'export', day[0:4], day[5:7])
    best, best_n = None, -1
    for f in glob.glob(os.path.join(base, day[8:10] + '.*')):
        parts = os.path.basename(f).split('.')
        n = 1
        if len(parts) > 2 and parts[1].startswith('v') and parts[1][1:].isdigit():
            n = int(parts[1][1:])
        elif parts[1] != 'txt':
            continue
        if n > best_n:
            best, best_n = f, n
    return best


def _read_export_text(path):
    import gzip
    opener = gzip.open if path.endswith('.gz') else open
    with opener(path, 'rb') as f:
        return f.read().decode('utf-8')


def _day_objects(db, name, day):
    """[(cls, id, narrative)] of a day"""
    if name in ('learning', 'forecast'):
        dt = db.day_text(day)
        if dt is None:
            return None
        return [(o.cls, o.lid, o.narrative) for o in export.ExportDay.parse(dt.text).objects]
    if name in ('news', 'news_learn'):
        out = []
        for oid, o in db.news_day(day):
            x = export.parse_line(o.line)
            out.append((x.cls, oid, x.narrative))
        return out
    if name == 'realtime':
        return [('kind%d' % r.header.kind, oid, r.text()[:160]) for oid, r in db.records_day(day)]
    raise SystemExit('%s: day reads are by JSONL (the patterns records are all day 0 in the node)' % name)


def _parity_day_text(db, name, day):
    dt = db.day_text(day)
    f = _export_file(name, day)
    if dt is None or f is None:
        return 'skip', '%s %s: %s' % (name, day, 'not in the node' if dt is None else 'no export file')
    want = _read_export_text(f)
    if dt.text == want:
        n = len(export.ExportDay.parse(dt.text).objects)
        return 'ok', '%s %s: the day object = %s (%d objects)' % (name, day, os.path.basename(f), n)
    # a later nightly version may not be sent yet: an older version equal is still the same database
    for g in sorted(glob.glob(f.rsplit('/', 1)[0] + '/' + day[8:10] + '.*')):
        if _read_export_text(g) == dt.text:
            return 'ok', '%s %s: the day object = %s (an older version; %s not sent yet)' % (
                name, day, os.path.basename(g), os.path.basename(f))
    n_node = len(export.ExportDay.parse(dt.text, verify=False).objects)
    n_file = len(export.ExportDay.parse(want, verify=False).objects)
    return 'FAIL', '%s %s: the day object (%d objects) differs from every export of the day (%s: %d objects)%s' % (
        name, day, n_node, os.path.basename(f), n_file,
        ': the node holds an older state of the day (not sent again after it changed)' if n_node < n_file else '')


def _parity_news(db, name, day):
    f = _export_file(name, day)
    if f is None:
        return 'skip', '%s %s: no export file' % (name, day)
    ex = export.ExportDay.parse(_read_export_text(f))
    want = {}
    for o in ex.objects:
        eid = o.members.get('event_id')
        if isinstance(eid, str):
            want[eid] = o
    got, bad, changed, grown, ids_bad = {}, [], [], 0, 0
    for oid, o in db.news_day(day):
        x = export.parse_line(o.line)
        eid = x.members.get('event_id')
        got[eid] = x
        if layouts.news_repl_id(day, eid) != oid:
            ids_bad += 1
    missing = [e for e in want if e not in got]
    extra = [e for e in got if e not in want]
    for eid, x in got.items():
        w = want.get(eid)
        if w is None:
            continue
        # references are local ids in the export and replicated ids in the node: compare every other member
        a = {k: v for k, v in x.raw.items() if not _is_ref(v)}
        b = {k: v for k, v in w.raw.items() if not _is_ref(v)}
        if x.cls != w.cls:
            bad.append(eid)
        elif a != b or x.narrative != w.narrative:
            # a news day stays open for 90 days (FORMAT.md "When a day closes"): items learn symbols, ratings and
            # stories change, summaries recount after the night's export, so on an open day a changed object is
            # newer, not wrong. Only a closed day (older than keep_days) must equal its final export.
            if _only_grew(x, w, a, b):
                grown += 1
            else:
                changed.append(eid)
    closed = day < (datetime.date.today() - datetime.timedelta(days=NEWS_KEEP_DAYS)).isoformat()
    msg = ('%s %s: node %d objects, %s %d; missing %d, grew %d, changed %d, new %d, class differs %d, ids wrong %d%s') % (
        name, day, len(got), os.path.basename(f), len(want), len(missing), grown, len(changed), len(extra), len(bad),
        ids_bad, '' if closed else ' (an open day: grew / changed / new are the day after its export)')
    status = 'ok' if not missing and not bad and not ids_bad and (not closed or not (changed or grown or extra)) else 'FAIL'
    if status == 'FAIL':
        msg += '; first: ' + ', '.join((missing + bad + changed)[:3])
    return status, msg


def _is_ref(tok):
    return tok == '-' or tok.startswith('@') or tok.isdigit()


def _only_grew(x, w, a, b):
    """Every member that differs is a list the node holds more of (the export's items all still there), or a number
    / narrative that goes with it (the counts and the plain-words line say the new symbols too)"""
    for k in set(a) | set(b):
        if a.get(k) == b.get(k):
            continue
        xv, wv = x.members.get(k), w.members.get(k)
        if isinstance(xv, list) and isinstance(wv, list):
            if not all(v in xv for v in wv) or len(xv) <= len(wv):
                return False
            continue
        elif not (isinstance(xv, (int, float)) and isinstance(wv, (int, float))):
            return False
    # counts that moved (a session's or a world event's totals) with their narrative: the object was rewritten in
    # place after the export (FORMAT.md: NewsDay / NewsSession / HotEntry reserve room for that)
    return True


def _parity_realtime(db, day):
    """The day's records in every record class: osa_ingest puts a trade event (kind 10) with its vector in class
    "trades" and every other record in "records" (repl_object), and the day mark counts both."""
    marks = db.day_marks()
    m = marks.get(day)
    have = db.databases()
    recs = []
    for cls in ('records', 'trades'):
        if cls in have:
            recs += db.records_day(day, cls)
    recs.sort(key=lambda t: t[1].header.seq)
    crc_bad = sum(1 for _, r in recs if not r.crc_ok())
    seqs = [r.header.seq for _, r in recs]
    gaps = sum(1 for a, b in zip(seqs, seqs[1:]) if b != a + 1)
    ok = m is not None and len(recs) >= m.records and not crc_bad and not gaps
    return ('ok' if ok else 'FAIL'), 'realtime %s: %d records (day mark %s), CRC bad %d, seq gaps %d' % (
        day, len(recs), m.records if m else 'none', crc_bad, gaps)


def _parity(names, day):
    rc = 0
    for name in names:
        try:
            with node.open_db(name) as db:
                if name in ('learning', 'forecast'):
                    days = [day] if day else db.days()
                    results = [_parity_day_text(db, name, d) for d in days]
                elif name in ('news', 'news_learn'):
                    days = [day] if day else _closed_export_days(name)[-1:]
                    results = [_parity_news(db, name, d) for d in days]
                elif name == 'realtime':
                    today = datetime.date.today().isoformat()     # a day still being written has gaps while read
                    days = [day] if day else sorted(k for k in db.day_marks() if k not in ('store', today))[-1:]
                    results = [_parity_realtime(db, d) for d in days]
                else:
                    results = [('skip', '%s: read by its JSONL master files (the node keeps its records as day 0)'
                                % name)]
        except FileNotFoundError as e:
            results = [('skip', str(e))]
        for status, msg in results:
            print('%-4s %s' % (status, msg))
            if status == 'FAIL':
                rc = 1
    return rc


def _closed_export_days(name):
    base = os.path.join(str(node.osa_devdb.main_root()), 'db', EXPORT_DIRS[name], 'export')
    days = set()
    for f in glob.glob(os.path.join(base, '*', '*', '*.txt*')):
        mm, yyyy = f.split('/')[-2], f.split('/')[-3]
        days.add('%s-%s-%s' % (yyyy, mm, os.path.basename(f)[:2]))
    return sorted(days)


def main(argv=None):
    ap = argparse.ArgumentParser(prog='osa_oodb', description=__doc__.split('\n')[0])
    sub = ap.add_subparsers(dest='cmd', required=True)
    sub.add_parser('status')
    p = sub.add_parser('days')
    p.add_argument('name', choices=NAMES)
    p = sub.add_parser('day')
    p.add_argument('name', choices=NAMES)
    p.add_argument('day')
    p.add_argument('--counts', action='store_true')
    p.add_argument('--class', dest='cls')
    p.add_argument('--limit', type=int, default=0)
    p = sub.add_parser('dev-certs')
    p.add_argument('--apply', action='store_true')
    p = sub.add_parser('dev-sync')
    p.add_argument('name', choices=NAMES)
    p.add_argument('--days', type=int)
    p.add_argument('--day')
    p = sub.add_parser('dev-copy-test')
    p.add_argument('name', choices=NAMES)
    p.add_argument('--port', type=int, default=27413)
    p.add_argument('--keep', action='store_true')
    p = sub.add_parser('dev-status')
    p.add_argument('names', nargs='*', default=[])
    p = sub.add_parser('parity')
    p.add_argument('names', nargs='*', default=[])
    p.add_argument('--day')
    a = ap.parse_args(argv)
    try:
        if a.cmd == 'status':
            return _status()
        if a.cmd == 'dev-copy-test':
            from . import copytest
            return copytest.run(a.name, port=a.port, keep=a.keep)
        if a.cmd in ('dev-certs', 'dev-sync', 'dev-status'):
            from . import devnode
            if a.cmd == 'dev-certs':
                return devnode.dev_certs(apply=a.apply)
            if a.cmd == 'dev-sync':
                c = devnode.sync(a.name, days=a.days, day=a.day)
                print('dev-sync %s: days %s, seq %s' % (a.name, ' '.join(c['_days']), c['_seq']))
                return 0
            for name, root, line in devnode.status(a.names or list(NAMES)):
                print('%-10s %s  %s' % (name, root, line))
            return 0
        if a.cmd == 'parity':
            bad = [n for n in a.names if n not in NAMES]
            if bad:
                ap.error('unknown database %s (one of %s)' % (', '.join(bad), ', '.join(NAMES)))
            return _parity(a.names or [n for n in NAMES], a.day)
        with node.open_db(a.name) as db:
            if a.cmd == 'days':
                if a.name in ('learning', 'forecast'):
                    print('\n'.join(db.days()))
                else:
                    for d, m in sorted(db.day_marks().items()):
                        print('%s last_seq %d records %d' % (d, m.last_seq, m.records))
                return 0
            objs = _day_objects(db, a.name, a.day)
            if objs is None:
                print('%s %s: not in the node' % (a.name, a.day), file=sys.stderr)
                return 1
            if a.counts:
                for k, v in sorted(collections.Counter(c for c, _, _ in objs).items()):
                    print('%-18s %d' % (k, v))
                return 0
            n = 0
            for c, oid, narr in objs:
                if a.cls and c != a.cls:
                    continue
                print('%s\t%s\t%s' % (c, oid, narr))
                n += 1
                if a.limit and n >= a.limit:
                    break
            return 0
    except node.NoDatareel as e:
        print('ERROR - %s' % e, file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
