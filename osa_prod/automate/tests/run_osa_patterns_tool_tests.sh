#!/bin/bash
#
# run_osa_patterns_tool_tests.sh - cpp/bin/osa_patterns_tool (catalog / show / signal) against the outputs recorded
# from osa_public's `osa_patterns.py catalog | show | signal` (the development Python) on a synthetic pattern root
# (automate/tests/patterns_tool/root: two made-up tickers' 1 minute candles, detections and edges made with the
# Python's own detectors; no market data). The book references are internal only (patterns/book_refs.json, never in
# the repo): the recordings have them blanked, and the C++ reads none here.
#   run_osa_patterns_tool_tests.sh [WORK] [--dev]
#     --dev   also run the osa_public Python itself (OSA_PUBLIC_REPO, default ~/git/osa_public) and compare it live
# Needs cpp/bin/osa_patterns_tool built. Exit 0 all equal, 1 a difference.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

WORK=""
DEV=0
for a in "$@"; do
    case "${a}" in
        --dev) DEV=1 ;;
        -h|--help) sed -n '2,/^# Needs/s/^# \{0,1\}//p' "$0"; exit 0 ;;
        *) WORK=${a} ;;
    esac
done
OSA_REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
FIX=${OSA_REPO}/automate/tests/patterns_tool
BIN=${OSA_REPO}/cpp/bin/osa_patterns_tool
OSA_PUBLIC=${OSA_PUBLIC_REPO:-$HOME/git/osa_public}
[ -x "${BIN}" ] || { echo "FAIL - ${BIN} is not built (cmake --build cpp/build --target osa_patterns_tool)"; exit 1; }
[ -n "${WORK}" ] || WORK=$(mktemp -d /tmp/osa_patterns_tool_test.XXXXXX)
R=${WORK}/run
rm -rf "${R}" && mkdir -p "${R}" || exit 1
export TZ=America/New_York OSAdata=${R}/data OSA_DATA=${R}/data
unset OSA_PATTERN_SIGNAL OSA_PATTERN_GENERAL_RULES
PASS=0
FAILS=0
cmpf() {   # cmpf NAME EXPECTED ACTUAL
    if diff "$2" "$3" > "${R}/$1.diff"; then PASS=$((PASS + 1)); else FAILS=$((FAILS + 1)); echo "FAIL $1:"; head -6 "${R}/$1.diff" | cut -c1-200; fi
}
n=0
while read -r envs args; do
    n=$((n + 1))
    [ "${envs}" = "-" ] && envs="X=1"
    rm -rf ${R}/root && cp -r ${FIX}/root ${R}/root
    env ${envs} OSA_PATTERNS_DIR=${R}/root ${BIN} ${args} > ${R}/out.txt 2> /dev/null
    echo "rc=$?" >> ${R}/out.txt
    sed "s#${R}/root#ROOT#g" ${R}/out.txt > ${R}/case_${n}.txt
    cmpf "case_${n} (${args})" ${FIX}/expected/case_${n}.txt ${R}/case_${n}.txt
    [ -f ${FIX}/expected/case_${n}_catalog.jsonl ] && cmpf "case_${n} catalog.jsonl" ${FIX}/expected/case_${n}_catalog.jsonl ${R}/root/catalog.jsonl
    if [ ${DEV} -eq 1 ]; then
        rm -rf ${R}/root && cp -r ${FIX}/root ${R}/root
        (cd ${OSA_PUBLIC}/python/osa_sip && env ${envs} OSA_PATTERNS_DIR=${R}/root python3 osa_patterns.py ${args} > ${R}/dev.txt 2> /dev/null; echo "rc=$?" >> ${R}/dev.txt)
        sed -E "s#${R}/root#ROOT#g; s/\"book_ref\": \".*\"/\"book_ref\": \"\"/" ${R}/dev.txt > ${R}/dev_${n}.txt
        cmpf "case_${n} live DEV" ${R}/dev_${n}.txt ${R}/case_${n}.txt
    fi
done < ${FIX}/cases.txt
# a second catalog run writes nothing new
rm -rf ${R}/root && cp -r ${FIX}/root ${R}/root
OSA_PATTERNS_DIR=${R}/root ${BIN} catalog > /dev/null
OSA_PATTERNS_DIR=${R}/root ${BIN} catalog | tail -1 | grep -q ", 0 new definition records" && PASS=$((PASS + 1)) || { FAILS=$((FAILS + 1)); echo "FAIL catalog rerun wrote records again"; }
echo "patterns tool: ${PASS} passed, ${FAILS} failed (work ${WORK})"
[ ${FAILS} -eq 0 ]
