#!/usr/bin/env python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""compare.py - the replays of replay.py side by side (an opt-in tool).

  compare.py DAY DAYFILE OFF ON [OFF2 ON2]

OFF / ON: the OUTDATA folders of a batch-off and a batch-on replay (OFF2 / ON2: the same from the other
implementation, for C++ = Python). Prints the day files' sizes and lines, whether OFF and OFF2 (ON and ON2) are byte
for byte equal, how many final items (the last line of each id) differ between OFF and ON, the by_symbol files that
differ (and whether only in the order of items with the same time), and OFF's final items against DAYFILE's
(subjects / symbol_ratings left out: they depend on the company data)."""
import glob, json, os, sys

if len(sys.argv) not in (5, 7):
    sys.exit(__doc__)
day, real = sys.argv[1], sys.argv[2]
dirs = sys.argv[3:]


def day_path(d):
    return os.path.join(d, 'db', 'news', 'store', day, 'news.jsonl')


def final(path):
    out, n = {}, 0
    with open(path, encoding='utf-8') as handle:
        for line in handle:
            n += 1
            j = json.loads(line)
            out[j['id']] = j
    return out, n


def index(d):
    r = {}
    for p in glob.glob(os.path.join(d, 'db', 'news', 'by_symbol', '*.json')):
        with open(p, encoding='utf-8') as handle:
            r[os.path.basename(p)] = json.load(handle)['items']
    return r


for d in dirs:
    f, n = final(day_path(d))
    print(f"{d}: {os.path.getsize(day_path(d)) / 1e6:.1f} MB, {n} lines, {len(f)} ids")
if len(dirs) == 4:
    for a, b in ((dirs[0], dirs[2]), (dirs[1], dirs[3])):
        with open(day_path(a), 'rb') as x, open(day_path(b), 'rb') as y:
            print(f"byte for byte {os.path.basename(a)} vs {os.path.basename(b)}: {'EQUAL' if x.read() == y.read() else 'DIFFER'}")
fa, fb = final(day_path(dirs[0]))[0], final(day_path(dirs[1]))[0]
print(f"final item per id, off vs on: {len(fa)} ids, "
      f"{sum(1 for i in set(fa) | set(fb) if fa.get(i) != fb.get(i))} differ")
ia, ib = index(dirs[0]), index(dirs[1])
order = sum(1 for k in set(ia) | set(ib) if ia.get(k) != ib.get(k)
            and sorted(json.dumps(x, sort_keys=True) for x in ia.get(k) or []) == sorted(json.dumps(x, sort_keys=True) for x in ib.get(k) or []))
other = sum(1 for k in set(ia) | set(ib) if ia.get(k) != ib.get(k)) - order
print(f"by_symbol, off vs on: {len(ia)} files; {order} differ only in the order of their items, {other} otherwise")
fr, nr = final(real)
strip = lambda x: {k: v for k, v in x.items() if k not in ('subjects', 'symbol_ratings')}
print(f"off vs {real} ({nr} lines): final items without subjects / symbol_ratings: "
      f"{sum(1 for i in fr if strip(fr[i]) != strip(fa.get(i, {})))} of {len(fr)} differ")
