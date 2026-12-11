#!/bin/bash
#
# run_osa_manual_ops_tests.sh - the manual trade tools and the manual flatten of cpp/bin/osa_trader against outputs
# recorded from osa_public (the development Python) on the same inputs (automate/tests/manual_ops/):
#   manual-check / manual-submit   osa_sip_manual_trade.py check / submit (broker/manual_form.py): 21 forms x 4 clock
#                                  times (regular, premarket, weekend, evening), the outputs and the ticket files
#   manual-tickets / -history / -list / -show   osa_sip_manual_trade.py tickets / history / list / show on a ticket book
#   manual-flatten --fake-broker   automate/osa_manual_flatten.py --fake-broker (no network): 12 cases (fills, junk
#                                  and thin bids, the SIP confirmation, no bid, dry run, usage); PROD only: broker
#                                  errors per ticker (OSA_FAKE_ERROR), usage exit 64, the dev core refusal
# No broker, no network, no order: every run is in a scratch folder (OSAdata / OSA_DATA point there).
#
#   run_osa_manual_ops_tests.sh [WORK] [--dev]
#     --dev   also run the osa_public Python itself (OSA_PUBLIC_REPO, default ~/git/osa_public) on the book and the
#             flatten cases and compare it live (the form cases need its clock fixed: they use the recordings)
# Needs cpp/bin/osa_trader built. Exit 0 all equal, 1 a difference.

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
FIX=${OSA_REPO}/automate/tests/manual_ops
BIN=${OSA_REPO}/cpp/bin/osa_trader
OSA_PUBLIC=${OSA_PUBLIC_REPO:-$HOME/git/osa_public}
[ -x "${BIN}" ] || { echo "FAIL - ${BIN} is not built (cmake --build cpp/build --target osa_trader)"; exit 1; }
[ -n "${WORK}" ] || WORK=$(mktemp -d /tmp/osa_manual_ops_test.XXXXXX)
rm -rf "${WORK}/run" && mkdir -p "${WORK}/run" || exit 1
R=${WORK}/run
export TZ=America/New_York OSAdata=${R}/data OSA_DATA=${R}/data
unset OSA_CORE OSA_CORE_MAIN_DATA OSA_FAKE_FILL OSA_FAKE_JUNKBID OSA_FAKE_THIN OSA_FAKE_SIP OSA_FAKE_NOBID
mkdir -p ${OSAdata}
PASS=0
FAILS=0
# the parts that change from run to run: ticket ids, scratch paths, log times
norm() {
    sed -E 's/"id": "[0-9a-f]{6}"/"id": "ID"/g; s#"file": "[^"]*/tickets/[0-9_]*_[0-9a-f]{6}\.json"#"file": "F"#g; s/"time": "[0-9T:-]{19}"/"time": "T"/g'
}
check() {   # check NAME EXPECTED ACTUAL
    if diff <(norm < "$2") <(norm < "$3") > "${R}/$1.diff"; then
        PASS=$((PASS + 1))
    else
        FAILS=$((FAILS + 1))
        echo "FAIL $1 (diff ${R}/$1.diff):"
        head -6 "${R}/$1.diff" | cut -c1-220
    fi
}

# 1. manual-check / manual-submit
for NOW in 2026-11-20T10:15:00 2026-11-20T07:05:00 2026-11-21T11:00:00 2026-11-20T21:30:00; do
    for CMD in check submit; do
        tag=${CMD}_${NOW//:/}
        D=${R}/form_${tag}
        mkdir -p ${D}
        : > ${R}/${tag}.txt
        while IFS= read -r line; do
            out=$(printf '%s' "${line}" | OSAdata=${D} OSA_DATA=${D} ${BIN} manual-${CMD} --mode paper --data-dir ${D} --now ${NOW})
            echo "rc=$? ${out}" >> ${R}/${tag}.txt
        done < ${FIX}/form_cases.jsonl
        check form_${tag} ${FIX}/expected/form_${tag}.txt ${R}/${tag}.txt
        if [ ${CMD} = submit ]; then       # the ticket files (in any order: their ids are random)
            (cd ${D} && find . -name '*.json' | while read -r f; do norm < "$f" | tr -d '\n'; echo; done | sort) > ${R}/${tag}_files.txt
            check form_${tag}_files ${FIX}/expected/form_${tag}_files.txt ${R}/${tag}_files.txt
        fi
    done
done

# 2. the ticket book: tickets / history / list / show
rm -rf ${R}/book && cp -r ${FIX}/book ${R}/book
book() {   # book NAME PROD-ARGS... (the DEV arguments are in the recording)
    local name=$1; shift
    ${BIN} "$@" --mode paper --data-dir ${R}/book > ${R}/book_${name}.txt 2>&1
    echo "rc=$?" >> ${R}/book_${name}.txt
    check book_${name} ${FIX}/expected/book_${name}.txt ${R}/book_${name}.txt
}
book tickets manual-tickets
book history manual-history --ticket b10001
book history2 manual-history --ticket b10003
book history_none manual-history --ticket nope
book list manual-list
book list_all manual-list --all
book show manual-show --ticket b10001
book show_none manual-show --ticket nope
mkdir -p ${R}/empty
${BIN} manual-list --mode paper --data-dir ${R}/empty > ${R}/book_empty.txt 2>&1; echo "rc=$?" >> ${R}/book_empty.txt
check book_empty ${FIX}/expected/book_empty.txt ${R}/book_empty.txt

# 3. manual-flatten on the fake broker (the recordings are the Python's, which places unless --dry-run: the C++ gets
#    --place for the same cases)
n=0
while IFS= read -r spec; do
    [ -z "${spec}" ] && continue
    n=$((n + 1))
    envs=${spec%% -- *}
    args=${spec#* -- }
    pargs=${args}
    [[ " ${args} " == *" --dry-run "* ]] || pargs="${args} --place"
    D=${R}/flat${n}
    mkdir -p ${D}
    ( cd ${D} && env ${envs} OSA_DATA=${D} OSAdata=${D} ${BIN} manual-flatten ${pargs} > ${R}/flat${n}.out 2>&1; echo "rc=$?" >> ${R}/flat${n}.out )
    { cat ${R}/flat${n}.out; find ${D} -type f -name '*.jsonl' | sort | xargs -r cat; } > ${R}/flat${n}.txt
    check flatten_${n} ${FIX}/expected/flatten_${n}.txt ${R}/flat${n}.txt
    if [ ${DEV} -eq 1 ]; then
        E=${R}/devflat${n}
        mkdir -p ${E}
        ( cd ${E} && env ${envs} OSA_DATA=${E} OSAdata=${E} python3 ${OSA_PUBLIC}/automate/osa_manual_flatten.py ${args} > ${R}/devflat${n}.out 2>&1; echo "rc=$?" >> ${R}/devflat${n}.out )
        { cat ${R}/devflat${n}.out; find ${E} -type f -name '*.jsonl' | sort | xargs -r cat; } > ${R}/devflat${n}.txt
        check flatten_${n}_live_dev ${R}/devflat${n}.txt ${R}/flat${n}.txt
    fi
done < ${FIX}/flatten_cases.txt

# 4. PROD only (review 11/20, no Python recording): a broker error on one ticker is logged and counted unsold while the
#    other tickers go on and the report always comes (exit 1); a usage error exits 64 (2 is "no bid"); a dev core
#    without its own Webull paper account is refused before any broker (exit 3)
yes_() {   # yes_ NAME CONDITION
    if eval "$2"; then PASS=$((PASS + 1)); else FAILS=$((FAILS + 1)); echo "FAIL $1"; fi
}
FA="--day 2026-11-13 --stale-prefix osa261112 --fake-broker --place"
fl() {   # fl TAG ENV... -- ARGS...: the run's output + jsonl in ${R}/e_TAG.txt, its exit code in ${R}/e_TAG.rc
    local tag=$1; shift
    local envs=()
    while [ "$1" != "--" ]; do envs+=("$1"); shift; done; shift
    local D=${R}/e_${tag}; mkdir -p ${D}
    ( cd ${D} && env "${envs[@]}" OSA_DATA=${D} OSAdata=${D} ${BIN} manual-flatten "$@" > ${R}/e_${tag}.txt 2>&1; echo $? > ${R}/e_${tag}.rc )
    find ${D} -type f -name '*.jsonl' | sort | xargs -r cat >> ${R}/e_${tag}.txt
}
fl place X=1 OSA_FAKE_ERROR=place:NTHI -- ${FA} NTHI:177 MTRI:36
yes_ "flatten error: place of the first ticker fails, exit 1" "[ \$(cat ${R}/e_place.rc) = 1 ]"
yes_ "flatten error: the error is logged" "grep -q '\"event\": \"error\".*\"step\": \"place\"' ${R}/e_place.txt || grep -q '\"event\":\"error\".*\"step\":\"place\"' ${R}/e_place.txt"
yes_ "flatten error: the other ticker is still sold" "grep -q '\"sync\".*MTRI' ${R}/e_place.txt && grep -q '  MTRI ' ${R}/e_place.txt"
yes_ "flatten error: the report and summary come" "grep -q 'report' ${R}/e_place.txt && grep -q 'BROKER ERROR NTHI place' ${R}/e_place.txt && grep -q 'STILL UNFILLED: .*NTHI 177' ${R}/e_place.txt"
fl cancel X=1 OSA_FAKE_ERROR=cancel:NTHI -- ${FA} NTHI:177 MTRI:36
yes_ "flatten error: a failed stale cancel places no SELL for that ticker" "[ \$(cat ${R}/e_cancel.rc) = 1 ] && ! grep -q 'place.*osam261113NTHI' ${R}/e_cancel.txt && grep -q 'stale order was not cancelled' ${R}/e_cancel.txt && grep -q '  MTRI ' ${R}/e_cancel.txt"
fl order X=1 OSA_FAKE_FILL=NTHI OSA_FAKE_ERROR=order:MTRI -- ${FA} NTHI:177 MTRI:36
yes_ "flatten error: a failed sync goes on (NTHI fills, MTRI unsold)" "[ \$(cat ${R}/e_order.rc) = 1 ] && grep -q 'NTHI 177/177 filled' ${R}/e_order.txt && grep -q 'BROKER ERROR MTRI sync' ${R}/e_order.txt"
fl replace X=1 OSA_FAKE_ERROR=replace:NTHI -- ${FA} NTHI:177 MTRI:36
yes_ "flatten error: a failed re-price goes on to the report" "[ \$(cat ${R}/e_replace.rc) = 1 ] && grep -q 'BROKER ERROR NTHI reprice' ${R}/e_replace.txt && grep -q 'MTRI 0/36 filled' ${R}/e_replace.txt"
fl usage X=1 -- --day 2026-11-13 --fake-broker --bogus NTHI:1
yes_ "flatten usage: an unknown option exits 64" "[ \$(cat ${R}/e_usage.rc) = 64 ]"
fl reprices X=1 -- --day 2026-11-13 --fake-broker --reprices -1 NTHI:1
yes_ "flatten usage: --reprices -1 exits 64" "[ \$(cat ${R}/e_reprices.rc) = 64 ] && grep -q 'a whole number, 0 or more' ${R}/e_reprices.txt"
# a dev core (cores/registry.json + its core.json): refused unless it has its own Webull paper account
CR=${R}/coreroot; mkdir -p ${CR}/cores/devx ${CR}/cores/devown
echo '{"version": 1, "production": "main_core", "cores": {"main_core": {}, "devx": {}, "devown": {}}}' > ${CR}/cores/registry.json
echo '{"name": "devx", "run_mode": "virtual"}' > ${CR}/cores/devx/core.json
echo '{"name": "devown", "run_mode": "paper", "broker_accounts": {"alpaca": {"account_id": "PA1"}}}' > ${CR}/cores/devown/core.json
for c in devx devown; do
    ( env OSA_CORE=${c} OSA_CORE_MAIN_DATA=${CR} OSA_DATA=${CR}/cores/${c} OSAdata=${CR}/cores/${c} ${BIN} manual-flatten --day 2026-11-13 --fake-broker --place NTHI:177 > ${R}/e_core_${c}.txt 2>&1; echo $? > ${R}/e_core_${c}.rc )
done
yes_ "flatten core: a virtual dev core is refused (exit 3)" "[ \$(cat ${R}/e_core_devx.rc) = 3 ] && grep -q 'paper account belongs to the production core' ${R}/e_core_devx.txt && [ ! -e ${CR}/cores/devx/trading ]"
yes_ "flatten core: a dev core without its own Webull account is refused (exit 3)" "[ \$(cat ${R}/e_core_devown.rc) = 3 ] && grep -q 'has no own webull account' ${R}/e_core_devown.txt"
( env OSA_CORE_MAIN_DATA=${CR} OSA_DATA=${CR} OSAdata=${CR} ${BIN} manual-flatten --day 2026-11-13 --fake-broker --place NTHI:177 > ${R}/e_core_prod.txt 2>&1; echo $? > ${R}/e_core_prod.rc )
yes_ "flatten core: the production core runs" "[ \$(cat ${R}/e_core_prod.rc) = 1 ] && grep -q 'OSA manual paper flatten' ${R}/e_core_prod.txt"

# 5. --dev: the book against the Python itself
if [ ${DEV} -eq 1 ]; then
    P="python3 ${OSA_PUBLIC}/python/osa_sip/osa_sip_manual_trade.py"
    for c in "tickets:tickets:manual-tickets" "history:history b10001:manual-history --ticket b10001" "list_all:list --all:manual-list --all" \
             "show:show b10001:manual-show --ticket b10001"; do
        IFS=: read -r name dargs pargs <<< "${c}"
        (cd ${R} && ${P} ${dargs} --mode paper --data-dir ${R}/book > ${R}/devbook_${name}.txt 2>&1; echo "rc=$?" >> ${R}/devbook_${name}.txt)
        check book_${name}_live_dev ${R}/devbook_${name}.txt ${R}/book_${name}.txt
    done
fi

echo "manual ops: ${PASS} passed, ${FAILS} failed (work ${WORK})"
[ ${FAILS} -eq 0 ]
