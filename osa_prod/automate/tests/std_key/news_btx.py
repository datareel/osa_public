#!/usr/bin/env python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The news object database's index files (by_event.btx, by_symbol.btx, by_hotkey.btx) through DataReel 7.5's Python
BTree (`import datareel`, datareel.BTree(path, 40)): the standard OSA index key (cpp/osa_ingest/osa_std_key.h, 40 key
bytes compared as bytes + the object's address as the 8-byte value).

    news_btx.py dump DAYDIR             every index's entries in Python's key order: "<index>\t<key hex>\t<value>",
                                        and a "#count <index> <n>" line (count() must equal the walk)
    news_btx.py rewrite SRCDIR DSTDIR   each index of SRCDIR written again by Python (BTree create + insert, the
                                        entries inserted in a shuffled order) as DSTDIR/<index>.btx
    news_btx.py old-layout DAYDIR       marks a day as the old index layout (version 1 in commit.bin and in the day
                                        head of objects.gxd): the readers must refuse it
"""

import random
import struct
import sys
from pathlib import Path

import datareel

INDEXES = ('by_event', 'by_symbol', 'by_hotkey')
KEY = 40
ORDER = 64                       # the news store's node order (news_store.h ORDER)


def entries(path):
    t = datareel.BTree(str(path), KEY, readonly=True)
    try:
        rows = t.range()
        n = t.count()
    finally:
        t.close()
    if n != len(rows):
        raise SystemExit(f"{path}: count() {n} is not the range() walk {len(rows)}")
    return rows


def dump(day):
    for ix in INDEXES:
        rows = entries(Path(day) / f"{ix}.btx")
        for k, v in rows:
            print(f"{ix}\t{bytes(k).hex()}\t{v}")
        print(f"#count {ix} {len(rows)}")


def rewrite(src, dst):
    for ix in INDEXES:
        rows = entries(Path(src) / f"{ix}.btx")
        out = Path(dst) / f"{ix}.btx"
        if out.exists():
            out.unlink()
        t = datareel.BTree(str(out), KEY, create=True, order=ORDER)
        random.Random(7).shuffle(rows)
        for k, v in rows:
            if not t.insert(bytes(k), v):
                raise SystemExit(f"{out}: an entry was refused as a duplicate")
        t.flush()
        t.close()
        print(f"{ix}: {len(rows)} entries written by Python")


def old_layout(day):
    commit = Path(day) / 'commit.bin'
    with open(commit, 'r+b') as h:
        magic, ver = struct.unpack('<II', h.read(8))
        if magic != 0x434E534F:
            raise SystemExit(f"{commit}: not a news commit block")
        h.seek(4)
        h.write(struct.pack('<I', 1))
    gxd = Path(day) / 'objects.gxd'
    with open(gxd, 'r+b') as h:
        head = h.read(1 << 16)
        at = head.find(struct.pack('<I', 0x484E534F))      # the DayHead ('OSNH') in the static area
        if at < 0:
            raise SystemExit(f"{gxd}: no day head")
        h.seek(at + 4)
        h.write(struct.pack('<I', 1))
    print(f"{day}: marked as the old index layout (version 1)")


if __name__ == '__main__':
    if len(sys.argv) == 3 and sys.argv[1] == 'dump':
        dump(sys.argv[2])
    elif len(sys.argv) == 4 and sys.argv[1] == 'rewrite':
        rewrite(sys.argv[2], sys.argv[3])
    elif len(sys.argv) == 3 and sys.argv[1] == 'old-layout':
        old_layout(sys.argv[2])
    else:
        print(__doc__)
        sys.exit(2)
