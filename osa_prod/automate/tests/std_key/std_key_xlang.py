#!/usr/bin/env python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
std_key_xlang.py: the cross-language check of the osa_ingest stores' standard index key (cpp/osa_ingest/osa_std_key.h,
11/20/2026): DataReel 7.5's Python (import datareel; datareel.BTree(path, 40)) against the C++ store's own query path.

  std_key_xlang.py check STORE DIR BIN [ARGS...]
      STORE = realtime | patterns | learn, DIR the store folder (a realtime day folder, var/osa_patterns or
      var/osa_learn), BIN the C++ program, ARGS what it needs to find DIR (--var V [--db D]).
      1. every .btx opened read only by Python: count() = the entries range() gives = the C++ header's keys
         (the commit block's records for by_time / by_id), in strictly increasing (key bytes, value) order;
      2. a set of queries answered by Python from those keys (a walk of the prefix, the record at each value read
         from the store's data file with datareel.Database, the C++ query's own filters) and by the C++ query
         path: the same records in the same order;
      3. each .btx WRITTEN again by Python (datareel.BTree create + insert of the same keys) into a copy of DIR:
         the C++ query path on that copy gives the same answers again.
  Exit 0 all equal, 1 a difference (printed). Prints one line per check ("ok ..." / "FAIL ...").
"""
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile

import datareel

KEY = 40
RATINGS = {3: 'explode', 2: 'up_lot', 1: 'up_little', -1: 'down_little', -2: 'down_lot', -3: 'dumped'}
STORES = {
    'realtime': ('events.gxd', ['by_time', 'by_ticker', 'by_rating', 'by_source', 'by_id']),
    'patterns': ('patterns.gxd', ['by_day', 'by_ticker', 'by_tag', 'by_kind', 'by_id']),
    'learn': ('learn.gxd', ['by_day', 'by_ticker', 'by_tag', 'by_session', 'by_id']),
}
fails = 0


def say(ok, what):
    global fails
    print(('ok   ' if ok else 'FAIL ') + what, flush=True)
    if not ok:
        fails += 1


def fnv64(s):
    h = 1469598103934665603
    for c in s.encode():
        h ^= ord(chr(c).lower()) if c < 128 else c
        h = (h * 1099511628211) & 0xFFFFFFFFFFFFFFFF
    return h


def hash_prefix(letter, text):
    return bytes([ord(letter)]) + fnv64(text).to_bytes(8, 'big') + bytes(7)


def text_prefix(t):
    return t.encode()[:16].ljust(16, b'\0')


def seq_of(key):
    return int.from_bytes(key[24:32], 'big')


class Store:
    def __init__(self, kind, d):
        self.kind, self.dir = kind, d
        self.gxd, self.names = STORES[kind]
        with open(os.path.join(d, 'commit.bin'), 'rb') as f:
            c = f.read(64)
        self.version, self.records, self.last_seq = struct.unpack_from('<I', c, 4)[0], *struct.unpack_from('<QQ', c, 16)
        self.db = datareel.Database(os.path.join(d, self.gxd), readonly=True)
        self.keys = {}
        for n in self.names:
            with datareel.BTree(os.path.join(d, n + '.btx'), KEY, readonly=True) as t:
                self.keys[n] = (t.range(), t.count())

    def payload(self, addr):
        b = self.db.read(addr)
        n = struct.unpack_from('<I', b, 60)[0]
        return b[64:64 + n].decode()

    def walk(self, ix, prefix, upto=None):
        """The C++ query loop: the first key at or after (prefix, time 0), on while the prefix matches (or, for a
        day range, while the day text <= UPTO); records up to the committed seq."""
        out = []
        start = prefix + (0 ^ (1 << 63)).to_bytes(8, 'big') + bytes(16)
        for k, v in self.keys[ix][0]:
            if k < start:
                continue
            if upto is None and k[:16] != prefix:
                break
            if upto is not None and k[:10] > upto.encode():
                break
            if seq_of(k) <= self.last_seq:
                out.append(self.payload(v))
        return out


def run(binary, args):
    r = subprocess.run([binary] + args, capture_output=True, text=True)
    return r.returncode, [l for l in r.stdout.split('\n') if l]


def queries(st, extra):
    """(label, C++ arguments, Python answer) for STORE"""
    qs = []
    ks = st.keys
    def distinct(ix, n=None, f=lambda k: k[:16]):
        seen = []
        for k, v in ks[ix][0]:
            p = f(k)
            if p not in seen:
                seen.append(p)
        if n and len(seen) > n:
            step = len(seen) / n
            seen = [seen[int(i * step)] for i in range(n)]
        return seen
    if st.kind == 'realtime':
        day = os.path.basename(st.dir.rstrip('/'))
        base = extra + ['--dump', day]
        qs.append(('by_time all', base, st.walk('by_time', bytes(16))))
        for p in distinct('by_ticker', 40):
            t = p.rstrip(b'\0').decode()
            qs.append(('by_ticker ' + t, base + ['--ticker', t], st.walk('by_ticker', p)))
        for p in distinct('by_rating'):
            r = RATINGS.get(p[0] - 128)
            if r:
                qs.append(('by_rating ' + r, base + ['--rating', r], st.walk('by_rating', p)))
        for p in distinct('by_source'):
            s = p.rstrip(b'\0').decode()
            qs.append(('by_source ' + s, base + ['--source', s], st.walk('by_source', p)))
        for p in distinct('by_id', 25):
            h = '%016x' % int.from_bytes(p[:8], 'big')
            qs.append(('by_id ' + h, base + ['--id', h], st.walk('by_id', p)))
        return qs
    rec = lambda s: json.loads(s)
    base = extra + ['--query']
    if st.kind == 'patterns':
        def keep(j, ticker='', typ='', pattern='', tf='', frm='', to=''):
            day = j.get('day', '') if isinstance(j.get('day'), str) else ''
            return ((not frm or day >= frm) and (not to or day <= to) and (not typ or j.get('type') == typ) and (not ticker or j.get('ticker') == ticker) and
                    (not pattern or j.get('pattern') == pattern or j.get('name') == pattern) and (not tf or j.get('tf') == tf))
        for p in distinct('by_ticker', 25):
            t = p.rstrip(b'\0').decode()
            qs.append(('by_ticker ' + t, base + ['--ticker', t], [s for s in st.walk('by_ticker', p) if keep(rec(s), ticker=t)]))
        for p in distinct('by_kind'):
            t = p.rstrip(b'\0').decode()
            qs.append(('by_kind ' + t, base + ['--kind', t], [s for s in st.walk('by_kind', p) if keep(rec(s), typ=t)]))
        pats = []
        for s in st.walk('by_kind', text_prefix('detection'))[::500]:
            j = rec(s)
            if j.get('pattern') and j['pattern'] not in pats:
                pats.append(j['pattern'])
        for pt in pats[:12]:
            qs.append(('by_tag pattern ' + pt, base + ['--pattern', pt],
                       [s for s in st.walk('by_tag', hash_prefix('p', pt)) if keep(rec(s), pattern=pt)]))
    else:
        def keep(j, ticker='', typ='', session='', frm='', to=''):
            day = j.get('day', '') if isinstance(j.get('day'), str) else ''
            return ((not frm or day >= frm) and (not to or day <= to) and (not typ or j.get('type') == typ) and
                    (not session or j.get('session') == session) and (not ticker or j.get('symbol') == ticker))
        for p in distinct('by_ticker', 25):
            t = p.rstrip(b'\0').decode()
            qs.append(('by_ticker ' + t, base + ['--ticker', t], [s for s in st.walk('by_ticker', p) if keep(rec(s), ticker=t)]))
        for p in distinct('by_session'):
            t = p.rstrip(b'\0').decode()
            qs.append(('by_session ' + t, base + ['--session', t], [s for s in st.walk('by_session', p) if keep(rec(s), session=t)]))
        types = []
        for s in st.walk('by_day', bytes(16), upto='9999')[::200]:
            t = rec(s).get('type')
            if t and t not in types:
                types.append(t)
        for t in types:
            qs.append(('by_tag type ' + t, base + ['--type', t], [s for s in st.walk('by_tag', hash_prefix('t', t)) if keep(rec(s), typ=t)]))
    days = [p.rstrip(b'\0').decode() for p in distinct('by_day') if p.strip(b'\0')]   # not the catalog's empty day
    for d in days[-6:]:
        f = st.walk('by_day', text_prefix(d), upto=d)
        qs.append(('by_day ' + d, base + ['--from', d, '--to', d], [s for s in f if keep(rec(s), frm=d, to=d)]))
    return qs


def check(kind, d, binary, extra):
    st = Store(kind, d)
    say(True, f'{kind} {d}: version {st.version}, {st.records} records')
    for n in st.names:
        entries, count = st.keys[n]
        order = all((entries[i][0], entries[i][1]) < (entries[i + 1][0], entries[i + 1][1]) for i in range(len(entries) - 1))
        say(count == len(entries) and order, f'{n}: Python count() {count} = range() {len(entries)}, strictly increasing')
        if n in ('by_time', 'by_id'):
            say(count == st.records, f'{n}: {count} keys for {st.records} records')
    qs = queries(st, extra)
    bad = 0
    for label, args, want in qs:
        rc, got = run(binary, args)
        if rc != 0 or got != want:
            bad += 1
            if bad <= 5:
                print(f'     {label}: C++ rc {rc}, {len(got)} rows; Python {len(want)} rows')
    say(bad == 0, f'{len(qs)} queries: the C++ query path = Python datareel.BTree walks ({sum(len(q[2]) for q in qs)} rows)')
    # 3. the indexes written by Python, read by C++
    tmp = tempfile.mkdtemp(dir=os.environ.get('STD_KEY_TMP'))
    try:
        cp = os.path.join(tmp, os.path.basename(d.rstrip('/')))
        shutil.copytree(d, cp)
        for n in st.names:
            p = os.path.join(cp, n + '.btx')
            os.remove(p)
            with datareel.BTree(p, KEY, create=True) as t:
                for k, v in st.keys[n][0]:
                    t.insert(k, v)
                say(t.count() == st.keys[n][1], f'{n}: written by Python ({t.count()} keys)')
        # the same queries, the C++ program pointed at the copy
        cextra = rewrite_store_args(kind, tmp, cp)
        bad = 0
        for label, args, want in qs:
            a = cextra + args[len(extra):]
            rc, got = run(binary, a)
            if rc != 0 or got != want:
                bad += 1
                if bad <= 5:
                    print(f'     python-written {label}: C++ rc {rc}, {len(got)} rows; Python {len(want)} rows')
        say(bad == 0, f'{len(qs)} queries on the Python-written .btx: the C++ query path gives the same answers')
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def rewrite_store_args(kind, tmp, cp):
    # the C++ reads <db>/<published> else <var>/<store>: --var TMPVAR (the copy in its place), --db an empty folder
    var = os.path.join(tmp, 'var')
    place = {'patterns': 'osa_patterns', 'learn': 'osa_learn',
             'realtime': os.path.join('osa_monitor', 'realtime', os.path.basename(cp))}[kind]
    os.makedirs(os.path.dirname(os.path.join(var, place)), exist_ok=True)
    os.rename(cp, os.path.join(var, place))
    os.makedirs(os.path.join(tmp, 'db'))
    return ['--var', var, '--db', os.path.join(tmp, 'db')]


if __name__ == '__main__':
    if len(sys.argv) < 5 or sys.argv[1] != 'check' or sys.argv[2] not in STORES:
        print(__doc__)
        sys.exit(64)
    check(sys.argv[2], sys.argv[3], sys.argv[4], sys.argv[5:])
    sys.exit(1 if fails else 0)
