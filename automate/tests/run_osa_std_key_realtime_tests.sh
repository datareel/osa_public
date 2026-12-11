#!/bin/bash
#
# run_osa_std_key_realtime_tests.sh - the realtime day store (cpp/bin/osa_ingest) on the standard index key
# (cpp/osa_ingest/osa_std_key.h, 11/20/2026: 40 bytes compared as bytes + the record's address as the 8-byte value,
# index layout = the commit block's version 2) with real closed days:
#   1. each day copied (the old layout, version 1) and its indexes rebuilt with the new key (--rebuild-index DIR
#      --sources FILE): sound (the rebuild's verify), the same records (--repl-check against the untouched copy), and
#      every query the same rows as the old binary on the old copy (OLD_BIN, a build of master), else as the export
#      of the records (--dump of the whole day = the old binary's by_time walk);
#   2. cross-language: automate/tests/std_key/std_key_xlang.py (DataReel 7.5 Python, datareel.BTree(path, 40)) reads
#      each new .btx in the C++ index order and answers the same queries, and .btx files written by Python are read
#      by the C++ query path with the same answers;
#   3. an old-layout day is detected: --dump refuses it (exit 3, no rows), --stats says so, and a writer (--once)
#      that meets it in its look-back rebuilds its indexes first (then the same rows as the old binary).
#   run_osa_std_key_realtime_tests.sh [WORK]
#     STD_KEY_FIXTURES  a folder with realtime/<day>/ (closed days, old layout) and realtime/sources.json; default:
#                       copied (read only) from $HOME/osa_data/db/realtime (STD_KEY_DAYS) and its var sources.json
#     STD_KEY_DAYS      the days (default "2026-10-28 2026-11-07")
#     OLD_BIN           a folder holding the old osa_ingest (built from master) for the old-vs-new comparison
# Never writes the live data: OSAdata / OSA_DATA / --data / --var / --db all point into WORK. Exit 0 all ok, 1 a failure.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
BIN=${REPO}/cpp/bin/osa_ingest
XL=${REPO}/automate/tests/std_key/std_key_xlang.py
[ -x "${BIN}" ] || { echo "FAIL - ${BIN} is not built (cmake --build cpp/build --target osa_ingest)"; exit 1; }
WORK=${1:-$(mktemp -d /tmp/osa_std_key_rt.XXXXXX)}
mkdir -p "${WORK}" || exit 1
W=$(cd "${WORK}" && pwd)/rt
rm -rf "${W}" && mkdir -p "${W}" || exit 1
export TZ=America/New_York OSAdata=${W}/data OSA_DATA=${W}/data OSAvar=${W}/data/var OSAdb=${W}/data/db STD_KEY_TMP=${W}
unset OSA_NODE_ID
DAYS=${STD_KEY_DAYS:-2026-10-28 2026-11-07}
FX=${STD_KEY_FIXTURES:-}
LIVE=${HOME}/osa_data
if [ -z "${FX}" ]; then
    FX=${W}/fixtures; mkdir -p ${FX}/realtime
    for d in ${DAYS}; do cp -r ${LIVE}/db/realtime/${d} ${FX}/realtime/ || { echo "FAIL - no day ${d}"; exit 1; }; done
    cp ${LIVE}/var/osa_monitor/realtime/sources.json ${FX}/realtime/ || exit 1
    chmod -R u+w ${FX}
fi
PASS=0; FAILS=0
ok()  { echo "ok   $1"; PASS=$((PASS + 1)); }
bad() { echo "FAIL $1"; FAILS=$((FAILS + 1)); }
check() { if eval "$2"; then ok "$1"; else bad "$1"; fi; }
ver() { python3 -c "import struct,sys; print(struct.unpack_from('<I', open(sys.argv[1],'rb').read(8), 4)[0])" "$1/commit.bin"; }

# the queries compared old vs new: the whole day, every rating, the sources, some tickers and ids
qlist() {   # qlist DAYDIR -> one argument list per line
    local d=$1
    echo ""
    for r in explode up_lot up_little down_little down_lot dumped; do echo "--rating ${r}"; done
    python3 - "$d" <<'P'
import datareel, json, struct, sys, collections
d = sys.argv[1]
db = datareel.Database(d + '/events.gxd', readonly=True)
t = collections.Counter(); s = collections.Counter(); ids = []
for addr in db.addresses():
    raw = db.read(addr); n = struct.unpack_from('<I', raw, 60)[0]
    try: j = json.loads(raw[64:64 + n].decode())
    except Exception: continue
    if not isinstance(j, dict): continue
    for x in j.get('symbols', []) or ([j['ticker']] if isinstance(j.get('ticker'), str) else []):
        if isinstance(x, str) and 0 < len(x) <= 12: t[x] += 1
    for a in j.get('apis', []) or []:
        if isinstance(a, str): s[a] += 1
    if isinstance(j.get('id'), str) and len(j['id']) == 16 and len(ids) < 400: ids.append(j['id'])
for x, _ in t.most_common(15): print('--ticker ' + x)
for x, _ in s.most_common(10): print('--source ' + x)
for x in ('snapshot:hot_list', 'snapshot:runners', 'paper', 'ev:placed', 'hot:checked'): print('--source ' + x)
for x in ids[::40]: print('--id ' + x)
print('--since 09:30 --limit 50')
P
}

dumps() {   # dumps BIN VAR DAY OUTDIR
    local b=$1 v=$2 day=$3 out=$4 n=0
    mkdir -p ${out}
    while IFS= read -r q; do
        n=$((n + 1))
        ${b} --var ${v} --db ${v}/../db --dump ${day} ${q} > ${out}/${n}.out 2>/dev/null; echo $? >> ${out}/${n}.out
    done < ${W}/q.${day}
}

for day in ${DAYS}; do
    [ -d ${FX}/realtime/${day} ] || { bad "${day}: no fixture"; continue; }
    O=${W}/old/var/osa_monitor/realtime; N=${W}/new/var/osa_monitor/realtime; U=${W}/up/var/osa_monitor/realtime
    mkdir -p ${O} ${N} ${U} ${W}/old/db ${W}/new/db ${W}/up/db
    for x in ${O} ${N} ${U}; do rm -rf ${x}/${day}; cp -r ${FX}/realtime/${day} ${x}/; done
    # DEV (osa_public): the live days were upgraded to version 2 on 11/20; with OLD_BIN (DEV's osa_ingest before the
    # sync) each copy's indexes are made again in the old layout first (its --rebuild-index), so the test starts from
    # a real version 1 day
    if [ -n "${OLD_BIN}" ] && [ "$(ver ${N}/${day})" != 1 ]; then
        for x in ${O} ${N} ${U}; do
            # the old build has no --sources: it reads the day folder's ../sources.json (removed after)
            cp ${FX}/realtime/sources.json ${x}/sources.json
            ${OLD_BIN}/osa_ingest --rebuild-index ${x}/${day} > ${W}/oldrb.out 2>&1 ||
                { bad "${day}: the old binary's --rebuild-index: $(tail -1 ${W}/oldrb.out)"; }
            rm -f ${x}/sources.json
            python3 - ${x}/${day}/commit.bin <<'P'
import struct, sys
p = sys.argv[1]
b = bytearray(open(p, 'rb').read())
if struct.unpack_from('<I', b, 4)[0] != 1:     # the old binary leaves the version it found: the old layout says 1
    struct.pack_into('<I', b, 4, 1); open(p, 'r+b').write(b)
P
        done
    fi
    check "${day}: the fixture is the old layout (version 1)" "[ \"\$(ver ${N}/${day})\" = 1 ]"
    qlist ${N}/${day} > ${W}/q.${day}

    # 3. detected and refused, never misread
    ${BIN} --var ${W}/new/var --db ${W}/new/db --dump ${day} > ${W}/refused.out 2> ${W}/refused.err; rc=$?
    check "${day}: --dump of the old layout refused (exit 3, no rows)" "[ ${rc} = 3 ] && [ ! -s ${W}/refused.out ] && grep -q 'older index layout' ${W}/refused.err"
    check "${day}: --stats names the old layout" "${BIN} --var ${W}/new/var --db ${W}/new/db --stats ${day} | grep -q 'index layout version 1'"

    # 1. rebuilt with the new key
    t0=$(date +%s.%N)
    ${BIN} --rebuild-index ${N}/${day} --sources ${FX}/realtime/sources.json > ${W}/rebuild.out 2>&1; rc=$?
    t1=$(date +%s.%N)
    check "${day}: --rebuild-index (new key) exit 0" "[ ${rc} = 0 ]"
    echo "     ${day}: rebuilt in $(python3 -c "print(round(${t1} - ${t0}, 1))") s ($(du -sh ${N}/${day} | cut -f1))"
    check "${day}: version 2 after the rebuild" "[ \"\$(ver ${N}/${day})\" = 2 ]"
    # DEV has no --repl-check (PROD's replication): the records are untouched (events.gxd byte for byte) and the
    # rebuild's own verify passed (exit 0 above)
    check "${day}: the same records (events.gxd = the untouched copy's)" "cmp -s ${O}/${day}/events.gxd ${N}/${day}/events.gxd"
    dumps ${BIN} ${W}/new/var ${day} ${W}/new.${day}
    if [ -n "${OLD_BIN}" ]; then
        dumps ${OLD_BIN}/osa_ingest ${W}/old/var ${day} ${W}/old.${day}
        check "${day}: $(wc -l < ${W}/q.${day}) queries: new key = old binary on the old day" "diff -rq ${W}/old.${day} ${W}/new.${day} > /dev/null"
    else
        python3 - ${N}/${day} ${W}/new.${day}/1.out <<'P' && ok "${day}: the whole day = the records in seq order" || bad "${day}: the whole day = the records in seq order"
import datareel, struct, sys
d, out = sys.argv[1], sys.argv[2]
db = datareel.Database(d + '/events.gxd', readonly=True)
recs = []
for a in db.addresses():
    b = db.read(a); n = struct.unpack_from('<I', b, 60)[0]
    recs.append((struct.unpack_from('<q', b, 8)[0], struct.unpack_from('<Q', b, 24)[0], b[64:64 + n].decode()))
want = [r[2] for r in sorted(recs) if r[0] >= 0] + ['0']
sys.exit(0 if open(out).read().split('\n')[:-1] == want else 1)
P
    fi

    # 2. cross-language
    python3 ${XL} check realtime ${N}/${day} ${BIN} --var ${W}/new/var --db ${W}/new/db > ${W}/xl.out 2>&1
    check "${day}: cross-language (Python datareel.BTree <-> C++ query path): $(grep -c '^ok' ${W}/xl.out) ok" "! grep -q '^FAIL' ${W}/xl.out && grep -q 'Python-written' ${W}/xl.out"
    grep '^FAIL\|^     ' ${W}/xl.out | head -8

    # 3. a writer meets the old layout in its look-back: its indexes rebuilt first, then read as before
    mkdir -p ${W}/up/data
    sed "s#${LIVE}/#${W}/up/data/#g" ${FX}/realtime/sources.json > ${U}/sources.json
    ${BIN} --once --now ${day}T21:00:00Z --data ${W}/up/data --var ${W}/up/var --db ${W}/up/db --no-publish --late-days 0 > ${W}/up.out 2> ${W}/up.err
    check "${day}: --once rebuilt the old-layout day's indexes" "grep -q 'rebuilding its indexes' ${W}/up.err && [ \"\$(ver ${U}/${day})\" = 2 ]"
    dumps ${BIN} ${W}/up/var ${day} ${W}/up.${day}
    check "${day}: after the writer's rebuild: the same answers as the rebuild above" "diff -rq ${W}/new.${day} ${W}/up.${day} > /dev/null"
    rm -rf ${O}/${day} ${N}/${day} ${U}/${day} ${W}/old.${day} ${W}/new.${day} ${W}/up.${day}
done
echo "osa_std_key realtime: ${PASS} ok, ${FAILS} failed"
[ ${FAILS} = 0 ]
