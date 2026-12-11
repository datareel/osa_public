#!/usr/bin/env python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""dblists.py - osa_news_db's NewsItem lists against a day file's final lines (an opt-in tool; reads only).

    dblists.py DAYFILE DUMP [DUMP2]

DUMP: an osa_news_db --dump of the day backfilled from DAYFILE (a copy of a store day file). Every NewsItem /
WorldStory's symbols and subjects against the day file's last line of its id, and the objects by class. With DUMP2
(the same day by another writer build): every object other than the items compared (their members without
src_off / item / node / filled_us, and their narrative), and which item members differ.
"""
import collections
import json
import re
import sys

MEMBER = re.compile(r'(\w+)=("(?:[^"\\]|\\.)*"|\[[^\]]*\]|\S+)')


def final_lines(path):
    out = {}
    with open(path, encoding='utf-8') as h:
        for line in h:
            j = json.loads(line)
            out[j['id']] = j
    return out


def load(path):
    items, objs = {}, {}
    with open(path, encoding='utf-8') as h:
        for line in h:
            if line.startswith('#'):
                continue
            c = line.rstrip('\n').split('\t')
            if len(c) < 3:
                continue
            m = dict(MEMBER.findall(c[2]))
            eid = json.loads(m.get('event_id', '""'))
            if c[0] in ('NewsItem', 'WorldStory'):
                items[json.loads(m['id'])] = (json.loads(m.get('symbols', '[]')), json.loads(m.get('subjects', '[]')), m, c)
            objs[(c[0], eid)] = (re.sub(r'\b(src_off|item|node|filled_us)=\S+', '', c[2]), c[-1])
    return items, objs


def main():
    if len(sys.argv) not in (3, 4):
        print(__doc__)
        return 2
    final = final_lines(sys.argv[1])
    rc = 0
    loaded = []
    for p in sys.argv[2:]:
        items, objs = load(p)
        loaded.append((items, objs))
        bs = {i for i, v in items.items() if v[0] != final[i].get('symbols', [])}
        bj = {i for i, v in items.items() if v[1] != final[i].get('subjects', [])}
        print(f"{p}: items {len(items)} (day file ids {len(final)}); not the final line's: symbols {len(bs)}, "
              f"subjects {len(bj)}, either {len(bs | bj)}")
        print(f"  objects {len(objs)} {dict(sorted(collections.Counter(k[0] for k in objs).items()))}")
        if bs | bj or set(items) != set(final):
            rc = 1
    if len(loaded) == 2:
        (ia, a), (ib, b) = loaded
        other = lambda k: k[0] not in ('NewsItem', 'WorldStory')
        diff = collections.Counter(k[0] for k in set(a) & set(b) if other(k) and a[k] != b[k])
        print(f"other objects differ: {dict(diff)}; only in the first: "
              f"{dict(collections.Counter(k[0] for k in set(a) - set(b)))}; only in the second: "
              f"{dict(collections.Counter(k[0] for k in set(b) - set(a)))}")
        members = collections.Counter()
        for i in set(ia) & set(ib):
            ma, mb = ia[i][2], ib[i][2]
            for k in set(ma) | set(mb):
                if ma.get(k) != mb.get(k) and k not in ('src_off', 'node'):
                    members[k] += 1
            if ia[i][3][-1] != ib[i][3][-1]:
                members['narrative'] += 1
        print(f"items whose members differ, by member: {dict(members)}")
        if diff or set(a) != set(b):
            rc = 1
    return rc


if __name__ == '__main__':
    sys.exit(main())
