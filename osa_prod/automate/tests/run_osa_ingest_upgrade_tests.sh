#!/bin/bash
#
# run_osa_ingest_upgrade_tests.sh - a writer's upgrade of an old index layout day (cpp/bin/osa_ingest upgrade_day,
# review prod-ops-stores LOW 4, 11/21): a real closed day copied (read only) and marked the old layout (version 1);
#   1. torn: the old writer died inside a batch (odd generation): the writer (--once) resets the commit block to the
#      files' records first, then rebuilds; version 2, sound, the same records as the untouched copy (--repl-check);
#   2. unlisted: a day with trade records (made from the journal export fixture's ledgers) whose ledgers sources.json
#      does not list: the upgrade goes on (UNLISTED_ALLOW, as a take over) with the "unlisted" source key and the
#      marker, instead of the day waiting a day with its writer refused;
#   3. a torn day whose events.gxd is not whole is not reset (never a reset over a cut record).
#   run_osa_ingest_upgrade_tests.sh [WORK]
#     UPGRADE_DAY       the day (default 2026-10-28), from $HOME/osa_data/db/realtime and its var sources.json
# Never writes the live data: OSAdata / OSA_DATA / --data / --var / --db all point into WORK. Exit 0 all ok, 1 a failure.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
BIN=${REPO}/cpp/bin/osa_ingest
[ -x "${BIN}" ] || { echo "FAIL - ${BIN} is not built (cmake --build cpp/build --target osa_ingest)"; exit 1; }
WORK=${1:-$(mktemp -d /tmp/osa_ingest_upgrade.XXXXXX)}
mkdir -p "${WORK}" || exit 1
W=$(cd "${WORK}" && pwd)/up
rm -rf "${W}" && mkdir -p "${W}" || exit 1
export TZ=America/New_York OSAdata=${W}/data OSA_DATA=${W}/data OSAvar=${W}/data/var OSAdb=${W}/data/db
unset OSA_NODE_ID OSA_ACCEPT_TORN OSA_REBUILD_UNLISTED_MAX_SEC
DAY=${UPGRADE_DAY:-2026-10-28}
LIVE=${HOME}/osa_data
PASS=0; FAILS=0
ok()  { echo "ok   $1"; PASS=$((PASS + 1)); }
bad() { echo "FAIL $1"; FAILS=$((FAILS + 1)); }
check() { if eval "$2"; then ok "$1"; else bad "$1"; fi; }
# the commit block (osa_record.h CommitBlock): magic u32, version u32, generation u64, records u64, last_seq u64
cb() { python3 -c "import struct,sys; m,v,g,r,s=struct.unpack_from('<IIQQQ', open(sys.argv[1],'rb').read(32)); print(v, g, r, s)" "$1/commit.bin"; }
cb_set() {   # cb_set DIR VERSION GENERATION_DELTA RECORDS_DELTA
    python3 - "$1/commit.bin" "$2" "$3" "$4" <<'P'
import struct, sys
p, v, dg, dr = sys.argv[1], int(sys.argv[2]), int(sys.argv[3]), int(sys.argv[4])
b = bytearray(open(p, 'rb').read())
m, _, g, r, s = struct.unpack_from('<IIQQQ', b, 0)
struct.pack_into('<IIQQQ', b, 0, m, v, g + dg, r + dr, s + dr)
open(p, 'wb').write(bytes(b))
P
}
FX=${W}/fixture
mkdir -p ${FX}
cp -r ${LIVE}/db/realtime/${DAY} ${FX}/ || { echo "FAIL - no day ${DAY}"; exit 1; }
chmod -R u+w ${FX}
rm -f ${FX}/${DAY}/news.jnl ${FX}/${DAY}/.unlisted* 2>/dev/null
# the live paths moved under WORK (nothing is followed or read from the live data)
sed "s#${LIVE}/#${W}/data/#g" ${LIVE}/var/osa_monitor/realtime/sources.json > ${FX}/sources.json
read V0 G0 R0 S0 <<< "$(cb ${FX}/${DAY})"
check "the fixture day ${DAY}: version 2, even generation, ${R0} records" "[ ${V0} = 2 ] && [ \$((G0 % 2)) = 0 ] && [ ${R0} -gt 0 ]"

setup() {   # setup NAME: a writer root with the day marked as the old layout (version 1)
    local u=${W}/$1/var/osa_monitor/realtime
    mkdir -p ${u} ${W}/$1/db ${W}/$1/data
    cp -r ${FX}/${DAY} ${u}/
    cp ${FX}/sources.json ${u}/sources.json
    cb_set ${u}/${DAY} 1 0 0
    echo ${u}
}
once() { ${BIN} --once --now ${DAY}T21:00:00Z --data ${W}/$1/data --var ${W}/$1/var --db ${W}/$1/db --no-publish --late-days 0 > ${W}/$1.out 2> ${W}/$1.err; }
REF=${W}/ref/var/osa_monitor/realtime
mkdir -p ${REF} ${W}/ref/db && cp -r ${FX}/${DAY} ${REF}/ && cp ${FX}/sources.json ${REF}/

# 1. torn: an odd generation and a commit block one record behind the files
U=$(setup torn)
cb_set ${U}/${DAY} 1 1 -1
read V G R S <<< "$(cb ${U}/${DAY})"
check "torn: the day marked old (version 1), odd generation, records ${R} (one behind)" "[ ${V} = 1 ] && [ \$((G % 2)) = 1 ] && [ ${R} = \$((R0 - 1)) ]"
once torn
check "torn: the writer reset the commit block to the files' records before the upgrade" "grep -q 'left inside a batch (a writer died): commit block reset to the files. ${R0} records' ${W}/torn.err"
read V G R S <<< "$(cb ${U}/${DAY})"
check "torn: upgraded: version 2, even generation, ${R0} records" "[ ${V} = 2 ] && [ \$((G % 2)) = 0 ] && [ ${R} = ${R0} ] && [ ${S} = ${R0} ]"
${BIN} --var ${W}/ref/var --db ${W}/ref/db --repl-check ${DAY} --into ${U} > ${W}/torn.rc 2>&1
check "torn: --repl-check: the same records, the rebuilt indexes sound" "grep -q '\"equal\":true' ${W}/torn.rc"
check "torn: --dump reads it again (exit 0)" "${BIN} --var ${W}/torn/var --db ${W}/torn/db --dump ${DAY} --limit 3 > /dev/null 2>&1"

# 2. unlisted: a day with trade records (made here by --once from the journal export fixture's ledgers), then marked
# old, with sources.json no longer listing its ledgers (a lagging copy): upgraded with the marker, never refused
T2=${W}/unlisted
mkdir -p ${T2}/var ${T2}/db
cp -r ${REPO}/automate/tests/journal_export/data ${T2}/data
TDAY=2026-11-18
${BIN} --once --now ${TDAY}T21:00:00Z --data ${T2}/data --var ${T2}/var --db ${T2}/db --no-publish --late-days 0 > ${W}/made.out 2> ${W}/made.err
U=${T2}/var/osa_monitor/realtime
check "unlisted: --once made ${TDAY} from the fixture ledgers (version 2, trade records)" "[ -f ${U}/${TDAY}/commit.bin ] && [ \"\$(cb ${U}/${TDAY} | cut -d' ' -f1)\" = 2 ] && ${BIN} --var ${T2}/var --db ${T2}/db --dump ${TDAY} --source ev:placed --limit 1 2>/dev/null | grep -q placed"
cb_set ${U}/${TDAY} 1 0 0
python3 - ${U}/sources.json <<'P'
import json, sys
p = sys.argv[1]; s = json.load(open(p))
s['sources'] = [e for e in s['sources'] if '/trading/' not in e.get('path', '')]
json.dump(s, open(p, 'w'))
P
mv ${T2}/data/trading ${T2}/trading.away; mv ${T2}/data/cores ${T2}/cores.away   # nothing lists them again
${BIN} --once --now ${TDAY}T21:00:00Z --data ${T2}/data --var ${T2}/var --db ${T2}/db --no-publish --late-days 0 > ${W}/unlisted.out 2> ${W}/unlisted.err
read V G R S <<< "$(cb ${U}/${TDAY})"
check "unlisted: upgraded (version 2) with the \"unlisted\" source key, not left waiting for sources.json" "[ ${V} = 2 ] && grep -q 'indexed with the source key \"unlisted\"' ${W}/unlisted.err && ! grep -q 'does not list yet' ${W}/unlisted.err"
check "unlisted: the day opens for writing (no refusal), its rows read again" "! grep -q 'not opened for writing' ${W}/unlisted.err && ${BIN} --var ${T2}/var --db ${T2}/db --dump ${TDAY} --source ev:placed --limit 1 2>/dev/null | grep -q placed && [ -f ${U}/.osa_unlisted/${TDAY} ]"

# 3. torn and events.gxd cut short: never reset, the day stays old
U=$(setup cut)
cb_set ${U}/${DAY} 1 1 0
SZ=$(stat -c %s ${U}/${DAY}/events.gxd)
truncate -s $((SZ - 37)) ${U}/${DAY}/events.gxd
once cut
check "cut: a torn day whose events.gxd is not whole is not reset; the upgrade refuses it (then start() makes it again from the day files)" \
    "grep -q 'not whole: not reset' ${W}/cut.err && grep -q 'is in a batch' ${W}/cut.err && ! grep -q 'commit block reset to the files' ${W}/cut.err"

echo "osa_ingest upgrade: ${PASS} ok, ${FAILS} failed"
[ ${FAILS} = 0 ]
