#!/bin/bash
# dbcompare.sh - what osa_ingest and osa_news_db hold at the end of a replayed day, batch off against on (an opt-in
# tool). Runs on the OUTDATA folders of replay.py only (their var/, oodb/ and dumps are written there, never under
# ~/osa_data).
#
#   dbcompare.sh DAY OFF ON BIN_DIR        BIN_DIR: a folder with osa_ingest and osa_news_db (cpp/bin)
#
# osa_ingest --rebuild DAY and osa_news_db --backfill DAY DAY on each, then: osa_ingest's newest version per id
# (ingest_final.py, the by_id order) off vs on and against the day file's final lines; osa_news_db's --dump objects
# by event_id, their fields without src_off / item / node / filled_us (offsets and the run's fill time), per type.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

HERE=$(cd "$(dirname "$0")" && pwd)
DAY=$1; OFF=$2; ON=$3; BIN=$4
[ -n "${BIN}" ] && [ -x "${BIN}/osa_ingest" ] && [ -x "${BIN}/osa_news_db" ] || { sed -n '2,12p' "$0"; exit 2; }
LIVE=$(realpath ~/osa_data 2> /dev/null)
for d in "${OFF}" "${ON}"; do
    case "$(realpath "${d}")" in "${LIVE}"|"${LIVE}"/*) echo "refused: ${d} is under ~/osa_data"; exit 2;; esac
    [ -f "${d}/db/news/store/${DAY}/news.jsonl" ] || { echo "no ${d}/db/news/store/${DAY}/news.jsonl"; exit 2; }
done
for d in "${OFF}" "${ON}"; do
    rm -rf "${d}/var" "${d}/oodb"; mkdir -p "${d}/var"
    E=(env -i PATH=/usr/bin:/bin HOME=${d} TZ=America/New_York OSA_ALERT_MAIL_CMD=/bin/true OSA_ALERT_PUSH_CMD=/bin/true)
    "${E[@]}" nice -n 19 ionice -c3 "${BIN}/osa_ingest" --rebuild "${DAY}" --data "${d}" --var "${d}/var" --db "${d}/db" --no-journal > "${d}/ingest.txt" 2>&1
    "${E[@]}" nice -n 19 ionice -c3 "${BIN}/osa_news_db" --backfill "${DAY}" "${DAY}" --data "${d}" --var "${d}/var" --db "${d}/db" --out "${d}/oodb" > "${d}/newsdb.txt" 2>&1
    "${E[@]}" nice -n 19 ionice -c3 "${BIN}/osa_news_db" --dump "${DAY}" --data "${d}" --var "${d}/var" --db "${d}/db" --out "${d}/oodb" > "${d}/newsdb_dump.txt" 2>&1
    nice -n 19 python3 -I "${HERE}/ingest_final.py" "${DAY}" "${d}" "${BIN}/osa_ingest"
    echo "${d}: $(tail -1 "${d}/ingest.txt"); $(tail -1 "${d}/newsdb.txt")"
done
python3 -I - "${DAY}" "${OFF}" "${ON}" <<'PY'
import collections, json, os, re, sys
day, a, b = sys.argv[1:]
def last_lines(d):
    out = {}
    with open(os.path.join(d, 'db', 'news', 'store', day, 'news.jsonl'), encoding='utf-8') as h:
        for line in h:
            j = json.loads(line); out[j['id']] = j
    return out
ia, ib = (json.load(open(os.path.join(d, 'ingest_final.json'))) for d in (a, b))
fa, fb = ia['final'], ib['final']
la, lb = last_lines(a), last_lines(b)
print(f"osa_ingest: records off {ia['records']}, on {ib['records']}; newest version per id off vs on differ: "
      f"{sum(1 for i in set(fa) | set(fb) if fa.get(i) != fb.get(i))} of {len(fa)}; equal to the day file's final line: "
      f"off {sum(1 for i in fa if fa[i] == la.get(i))}, on {sum(1 for i in fb if fb[i] == lb.get(i))}")
def objs(d):
    o = {}
    with open(os.path.join(d, 'newsdb_dump.txt')) as h:
        for line in h:
            if line.startswith('#'): continue
            c = line.rstrip('\n').split('\t')
            if len(c) < 3: continue
            m = re.search(r'event_id="([^"]*)"', c[2])
            if m:
                o[(c[0], m.group(1))] = (re.sub(r'\b(src_off|item|node|filled_us)=\S+', '', c[2]), c[-1] if len(c) > 3 else '')
    return o
oa, ob = objs(a), objs(b)
print(f"osa_news_db: objects off {len(oa)}, on {len(ob)}; by type {dict(collections.Counter(k[0] for k in oa))}")
print(f"  differ: {dict(collections.Counter(k[0] for k in set(oa) & set(ob) if oa[k] != ob[k]))}; "
      f"only off: {dict(collections.Counter(k[0] for k in set(oa) - set(ob)))}; only on: {dict(collections.Counter(k[0] for k in set(ob) - set(oa)))}")
PY
