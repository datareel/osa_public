#!/bin/bash
#
# jsonl_store_test.sh STORE [WORK] - the pattern database (STORE = patterns, cpp/bin/osa_pattern_ingest) or the
# runner-learning database (STORE = learn, cpp/bin/osa_learn_ingest) on the standard index key (osa_std_key.h,
# 11/20/2026; patterns version 2, learn version 3), built from real JSONL masters:
#   1. --rebuild from the JSONL with the new key; a second --once finds the store sound (no rebuild, nothing added);
#      every query the same rows as the old binary's store (OLD_BIN, a build of master) built from the same JSONL;
#   2. cross-language: std_key_xlang.py (DataReel 7.5 Python datareel.BTree(path, 40)) in both directions;
#   3. the old binary's store (the old layout) is detected: --query refuses it (exit 3, no rows) and the writer
#      (--once) rebuilds it from the JSONL, then the same answers.
# Called by run_osa_std_key_patterns_tests.sh / run_osa_std_key_learn_ingest_tests.sh.
#   STD_KEY_FIXTURES  a folder with patterns/ (catalog.jsonl, detections/ outcomes/ candles/ <day>.jsonl) or
#                     learn/ (runners/, phrases/items/); default: fixed days copied (read only) from $HOME/osa_data
#   STD_KEY_PATTERN_DAYS  the pattern days copied by default (default 2026-11-13)
#   STD_KEY_LEARN_DAYS    the runner-learning days copied by default (default 2026-11-18 2026-11-19 2026-11-20: runners/
#                     and phrases/items/ <day>.jsonl). (It used to copy every live day, so each new day changed the
#                     test's input; now a new day never does.)
#   OLD_BIN           a folder with the old osa_pattern_ingest / osa_learn_ingest (a build of master); without it the
#                     answers are compared with Python's only and the old store is a copy marked with the old version
# Never writes the live data (every --var / --db / OSA_DATA in WORK).

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

STORE=$1
REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)
XL=${REPO}/automate/tests/std_key/std_key_xlang.py
case "${STORE}" in
    patterns) PROG=osa_pattern_ingest; SRC=--patterns; DIRNAME=osa_patterns; NEWV=2 ;;
    learn) PROG=osa_learn_ingest; SRC=--learn; DIRNAME=osa_learn; NEWV=3 ;;
    *) echo "jsonl_store_test.sh patterns|learn [WORK]"; exit 64 ;;
esac
BIN=${REPO}/cpp/bin/${PROG}
[ -x "${BIN}" ] || { echo "FAIL - ${BIN} is not built (cmake --build cpp/build --target ${PROG})"; exit 1; }
WORK=${2:-$(mktemp -d /tmp/osa_std_key_${STORE}.XXXXXX)}
mkdir -p "${WORK}" || exit 1
W=$(cd "${WORK}" && pwd)/${STORE}
rm -rf "${W}" && mkdir -p "${W}" || exit 1
export OSA_ALERT_MAIL_CMD=/bin/true OSA_ALERT_PUSH_CMD=/bin/true OSA_ALERT_DISABLE=1   # a test never alerts the owner
export TZ=America/New_York OSAdata=${W}/data OSA_DATA=${W}/data OSAvar=${W}/data/var OSAdb=${W}/data/db STD_KEY_TMP=${W}
unset OSA_PATTERNS_DIR OSA_LEARN_OUT
FX=${STD_KEY_FIXTURES:-}
LIVE=${HOME}/osa_data
if [ -z "${FX}" ]; then
    FX=${W}/fixtures
    if [ ${STORE} = patterns ]; then
        mkdir -p ${FX}/patterns/detections ${FX}/patterns/outcomes ${FX}/patterns/candles
        cp ${LIVE}/patterns/catalog.jsonl ${FX}/patterns/ || exit 1
        for d in ${STD_KEY_PATTERN_DAYS:-2026-11-13}; do
            for s in detections outcomes candles; do cp ${LIVE}/patterns/${s}/${d}.jsonl ${FX}/patterns/${s}/ || exit 1; done
        done
    else
        mkdir -p ${FX}/learn/runners ${FX}/learn/phrases/items
        for d in ${STD_KEY_LEARN_DAYS:-2026-11-18 2026-11-19 2026-11-20}; do
            cp ${LIVE}/learn/runners/${d}.jsonl ${FX}/learn/runners/ || exit 1
            cp ${LIVE}/learn/phrases/items/${d}.jsonl ${FX}/learn/phrases/items/ || exit 1
        done
    fi
fi
IN=${FX}/${STORE}
PASS=0; FAILS=0
ok()  { echo "ok   $1"; PASS=$((PASS + 1)); }
bad() { echo "FAIL $1"; FAILS=$((FAILS + 1)); }
check() { if eval "$2"; then ok "$1"; else bad "$1"; fi; }
ver() { python3 -c "import struct,sys; print(struct.unpack_from('<I', open(sys.argv[1],'rb').read(8), 4)[0])" "$1/commit.bin"; }
run() { local x=$1; shift; ${x} ${SRC} ${IN} --no-publish "$@"; }   # run BIN args: the fixture JSONL, nothing published

# the queries: from the JSONL itself
python3 - ${STORE} ${IN} > ${W}/q <<'P'
import collections, glob, json, os, sys
store, d = sys.argv[1], sys.argv[2]
files = sorted(glob.glob(d + '/**/*.jsonl', recursive=True))
c = collections.defaultdict(collections.Counter)
for f in files:
    for line in open(f, encoding='utf-8', errors='replace'):
        try: j = json.loads(line)
        except Exception: continue
        if not isinstance(j, dict): continue
        for k in ('ticker', 'symbol', 'type', 'session', 'pattern', 'tf', 'day'):
            if isinstance(j.get(k), str) and j[k]: c[k][j[k]] += 1
        if isinstance(j.get('day'), str) and isinstance(j.get('type'), str): c['daytype'][(j['day'], j['type'])] += 1
top = lambda k, n: [x for x, _ in c[k].most_common(n)]
print('')
if store == 'patterns':
    for x in top('ticker', 12): print('--ticker ' + x)
    for x in top('type', 6): print('--kind ' + x)
    for x in top('pattern', 8): print('--pattern ' + x)
    for x in top('pattern', 3):
        for tf in top('tf', 3): print('--pattern %s --tf %s' % (x, tf))
    for x in top('ticker', 3): print('--ticker %s --kind detection --limit 20' % x)
else:
    for x in top('symbol', 12): print('--ticker ' + x)
    for x in top('type', 10): print('--type ' + x)
    for x in top('session', 6): print('--session ' + x)
    for x in top('symbol', 3): print('--ticker %s --type runner' % x)
days = sorted(c['day'])
for x in days[-5:]: print('--from %s --to %s' % (x, x))
if len(days) > 2: print('--from %s --to %s --limit 100' % (days[-3], days[-1]))
P
queries() {   # queries BIN VAR DB OUT
    local b=$1 v=$2 db=$3 out=$4 n=0
    mkdir -p ${out}
    while IFS= read -r q; do
        n=$((n + 1))
        ${b} --var ${v} --db ${db} --query ${q} > ${out}/${n}.out 2>/dev/null; echo $? >> ${out}/${n}.out
    done < ${W}/q
}
NQ=$(wc -l < ${W}/q)

# 1. the new key, rebuilt from the JSONL
mkdir -p ${W}/new/var ${W}/new/db
t0=$(date +%s.%N)
run ${BIN} --var ${W}/new/var --db ${W}/new/db --rebuild > ${W}/new.out 2> ${W}/new.err; rc=$?
t1=$(date +%s.%N)
check "${STORE}: --rebuild (new key) exit 0" "[ ${rc} = 0 ]"
echo "     ${STORE}: rebuilt from $(du -sh ${IN} | cut -f1) of JSONL in $(python3 -c "print(round(${t1} - ${t0}, 1))") s: $(grep -o '[0-9]* in the database' ${W}/new.err)"
check "${STORE}: version ${NEWV}" "[ \"\$(ver ${W}/new/var/${DIRNAME})\" = ${NEWV} ]"
run ${BIN} --var ${W}/new/var --db ${W}/new/db --once > /dev/null 2> ${W}/again.err
check "${STORE}: --once again: sound (no rebuild, nothing added)" "! grep -q rebuilding ${W}/again.err && grep -q '^${PROG}: 0 records added' ${W}/again.err"
queries ${BIN} ${W}/new/var ${W}/new/db ${W}/new.q
check "${STORE}: queries answer (${NQ}, $(cat ${W}/new.q/*.out | wc -l) lines)" "[ \$(cat ${W}/new.q/*.out | wc -l) -gt $((NQ * 2)) ]"

# 2. cross-language
python3 ${XL} check ${STORE} ${W}/new/var/${DIRNAME} ${BIN} --var ${W}/new/var --db ${W}/new/db > ${W}/xl.out 2>&1
check "${STORE}: cross-language (Python datareel.BTree <-> C++ query path): $(grep -c '^ok' ${W}/xl.out) ok" "! grep -q '^FAIL' ${W}/xl.out && grep -q 'Python-written' ${W}/xl.out"
grep '^FAIL\|^     ' ${W}/xl.out | head -8

mkdir -p ${W}/up/var ${W}/up/db
if [ -n "${OLD_BIN}" ]; then
    # 1. the old binary's store from the same JSONL: the same answers
    mkdir -p ${W}/old/var ${W}/old/db
    run ${OLD_BIN}/${PROG} --var ${W}/old/var --db ${W}/old/db --rebuild > /dev/null 2>&1
    check "${STORE}: the old binary's store is the old layout (version $((NEWV - 1)))" "[ \"\$(ver ${W}/old/var/${DIRNAME})\" = $((NEWV - 1)) ]"
    queries ${OLD_BIN}/${PROG} ${W}/old/var ${W}/old/db ${W}/old.q
    check "${STORE}: ${NQ} queries: new key = the old binary" "diff -rq ${W}/old.q ${W}/new.q > /dev/null"
    cp -r ${W}/old/var/${DIRNAME} ${W}/up/var/
else
    # no old binary: the old store stood in for by a copy of the new one whose commit block says the old version
    echo "     (no OLD_BIN: old-vs-new compared through the Python answers above; the old store = a copy marked version $((NEWV - 1)))"
    cp -r ${W}/new/var/${DIRNAME} ${W}/up/var/
    python3 -c "import struct,sys; f=open(sys.argv[1],'r+b'); f.seek(4); f.write(struct.pack('<I', int(sys.argv[2])))" ${W}/up/var/${DIRNAME}/commit.bin $((NEWV - 1))
fi
# 3. the new binary meets the old store
${BIN} --var ${W}/up/var --db ${W}/up/db --query > ${W}/refused.out 2> ${W}/refused.err; rc=$?
check "${STORE}: --query of the old layout refused (exit 3, no rows)" "[ ${rc} = 3 ] && [ ! -s ${W}/refused.out ]"
run ${BIN} --var ${W}/up/var --db ${W}/up/db --once > /dev/null 2> ${W}/up.err
check "${STORE}: --once rebuilds the old store from the JSONL" "grep -q 'rebuilding from the JSONL' ${W}/up.err && [ \"\$(ver ${W}/up/var/${DIRNAME})\" = ${NEWV} ]"
queries ${BIN} ${W}/up/var ${W}/up/db ${W}/up.q
check "${STORE}: after the rebuild: the same answers" "diff -rq ${W}/new.q ${W}/up.q > /dev/null"
echo "osa_std_key ${STORE}: ${PASS} ok, ${FAILS} failed"
[ ${FAILS} = 0 ]
