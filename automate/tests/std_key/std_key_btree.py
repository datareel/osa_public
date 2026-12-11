#!/usr/bin/env python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The cross-language half of the standard index key tests (cpp/osa_ingest/osa_std_key.h): DataReel 7.5's Python
datareel.BTree(path, 40) on the .btx files of a C++ day store, and .btx files written by Python for the C++ store to
read.

  std_key_btree.py walk DAY_DIR INDEX...          every entry of each index (read only), as the C++ --keys prints
                                                  them: index<TAB>40 key bytes hex<TAB>value, in range() order; the
                                                  last line per index: #count<TAB>index<TAB>count()
  std_key_btree.py write KEYS_TSV OUT_DIR INDEX...  each index made new by Python (BTree create, order 64 as the
                                                  C++ store) from a --keys listing: OUT_DIR/<index>.btx
  std_key_btree.py prefix DAY_DIR INDEX HEX       the entries whose key starts with HEX (prefix()), one per line

Exit 0 when done, 1 on an error (a key that would not insert, a count that is not the walk's).
"""
import os
import sys

import datareel

KEY = 40
ORDER = 64          # newsdb::ORDER, the node order the C++ stores create their indexes with


def walk(day_dir, names):
    out = []
    for name in names:
        with datareel.BTree(os.path.join(day_dir, name + ".btx"), KEY, readonly=True) as b:
            rows = b.range()
            for k, v in rows:
                out.append("%s\t%s\t%d" % (name, k.hex(), v))
            n = b.count()
            if n != len(rows):
                print("std_key_btree: %s: count() %d, range() %d" % (name, n, len(rows)), file=sys.stderr)
                return 1
            out.append("#count\t%s\t%d" % (name, n))
    sys.stdout.write("".join(l + "\n" for l in out))
    return 0


def write(tsv, out_dir, names):
    rows = {n: [] for n in names}
    with open(tsv) as f:
        for line in f:
            p = line.rstrip("\n").split("\t")
            if len(p) == 3 and p[0] in rows:
                rows[p[0]].append((bytes.fromhex(p[1]), int(p[2])))
    os.makedirs(out_dir, exist_ok=True)
    for name in names:
        path = os.path.join(out_dir, name + ".btx")
        if os.path.exists(path):
            os.remove(path)
        with datareel.BTree(path, KEY, create=True, order=ORDER) as b:
            for k, v in reversed(rows[name]):       # another insert order than the C++ writer's: the tree sorts
                if len(k) != KEY or not b.insert(k, v):
                    print("std_key_btree: %s: an entry would not insert" % name, file=sys.stderr)
                    return 1
            b.flush()
            if b.count() != len(rows[name]):
                print("std_key_btree: %s: %d entries, %d given" % (name, b.count(), len(rows[name])), file=sys.stderr)
                return 1
    return 0


def prefix(day_dir, name, hexp):
    with datareel.BTree(os.path.join(day_dir, name + ".btx"), KEY, readonly=True) as b:
        for k, v in b.prefix(bytes.fromhex(hexp)):
            print("%s\t%s\t%d" % (name, k.hex(), v))
    return 0


def main(argv):
    if len(argv) >= 3 and argv[1] == "walk":
        return walk(argv[2], argv[3:])
    if len(argv) >= 4 and argv[1] == "write":
        return write(argv[2], argv[3], argv[4:])
    if len(argv) == 5 and argv[1] == "prefix":
        return prefix(argv[2], argv[3], argv[4])
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
