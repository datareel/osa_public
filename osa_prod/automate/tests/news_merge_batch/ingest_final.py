#!/usr/bin/env python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""ingest_final.py - the newest version of every id in osa_ingest's day of a replay (an opt-in tool).

  ingest_final.py DAY OUTDATA OSA_INGEST

Reads OSA_INGEST --dump DAY --id HEX for each id of OUTDATA's day file (the by_id index lists an id's versions in
write order, so the last one is the newest) and writes OUTDATA/ingest_final.json {"records", "final": {id: item}}.
Run dbcompare.sh first (it makes the day with --rebuild)."""
import json, os, subprocess, sys

if len(sys.argv) != 4:
    sys.exit(__doc__)
day, d, binary = sys.argv[1], os.path.abspath(sys.argv[2]), sys.argv[3]
ids = []
with open(os.path.join(d, 'db', 'news', 'store', day, 'news.jsonl'), encoding='utf-8') as handle:
    for line in handle:
        i = json.loads(line)['id']
        if i not in ids:
            ids.append(i)
env = {'PATH': '/usr/bin:/bin', 'HOME': d, 'TZ': 'America/New_York'}
out, n = {}, 0
for i in ids:
    r = subprocess.run([binary, '--dump', day, '--id', i, '--data', d, '--var', d + '/var', '--db', d + '/db'],
                       capture_output=True, text=True, env=env)
    recs = [json.loads(x) for x in r.stdout.splitlines() if x.startswith('{')]
    n += len(recs)
    out[i] = recs[-1] if recs else None
with open(os.path.join(d, 'ingest_final.json'), 'w') as handle:
    json.dump({'records': n, 'final': out}, handle)
print(f"{d}: {len(ids)} ids, {n} records")
