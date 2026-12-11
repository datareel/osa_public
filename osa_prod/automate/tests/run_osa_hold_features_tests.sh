#!/bin/bash
#
# run_osa_hold_features_tests.sh - the TAM / FAM features ported from osa_public's Python on 11/20, on recorded fixtures
# (automate/tests/hold_features; the expected outputs were checked byte for byte against the Python on the same inputs,
# so no development Python is needed here). No network: every read is a replay.
#
#   tam      osa_tam_report analyze --interval / --period (1h, 15m, 1wk, 1d) and the tuning options: every output file
#            but the charts against the recorded sha256 list; one intraday chart is drawn (it must not fail)
#   lock     the analyze run lock (.osa_tam.lock in the data root): busy -> exit 3, and osa_tam_watchlists.sh passes
#            the 3 on (run_osa_tam_model.sh's "Another TAM detailed analysis is active" branch)
#   wl       osa_tam_report watchlists --name / --output / tickers / -f (the single watch list mode) and its errors
#   public   the banned-word check of a public page: a WARNING, and with OSA_PUBLIC_STRICT=1 the write fails (exit 1)
#   pool     the stock pool's Finviz Elite export and Nasdaq screener sources (hold_pool_test, OSA_HOLD_POOL_REPLAY),
#            the auto chain falling through to the seed list, --pool-source checking
#   cli      --version, --log-level choices, a negative --request-delay, bad numbers (exit 64)
#   fam      osa_fam_hold --fetch-funds-only with --min-coverage, --include-etfs, --no-split-calendar (cache entries
#            against the recorded sha256 list; the split history dates 'YYYY-MM-DD' count)
#   logs     the rotating logs osa_fam_longhold.log / osa_tam_swing.log (logsetup.py: every run, beside the run log)
#   holiday  the hold manager skips the NYSE holidays by rule (hold_manager_holiday_test)
#   cache    HoldData keeps each symbol's own hourly start (hold_run_cache_test)
#   gate     run_osa_tam_model.sh / run_osa_fam_model.sh obey the data flags writers (osa_data_flags.sh); a dev core is
#            not gated
#
# Needs cpp/bin/{osa_tam_report,osa_tam_swing,osa_fam_hold,hold_pool_test,hold_manager_holiday_test,hold_run_cache_test} (cmake --build
# cpp/build --target ...). Scratch: $OSA_TEST_DIR (default a new /tmp folder); OSAdata and OSA_DATA always point
# inside it.
#
#   automate/tests/run_osa_hold_features_tests.sh [tam|lock|wl|public|pool|cli|fam|logs|holiday|gate ...]
#   automate/tests/run_osa_hold_features_tests.sh --record    rewrite the expected sha256 lists from this build
#                                                             (only after a parity run against the Python)
#
# NOTICE: Rules based estimate from public market data. It is not financial advice.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
FX=${REPO}/automate/tests/hold_features
BIN=${REPO}/cpp/bin
for b in osa_tam_report osa_tam_swing osa_fam_hold hold_pool_test hold_manager_holiday_test hold_run_cache_test; do
    if [ ! -x ${BIN}/${b} ]; then
        echo "ERROR - ${BIN}/${b} is not built (cmake -S cpp -B cpp/build && cmake --build cpp/build --target ${b})"
        exit 1
    fi
done
RECORD=0
RUN_GROUPS=()
for a in "$@"; do
    if [ "${a}" = "--record" ]; then RECORD=1; else RUN_GROUPS+=("${a}"); fi
done
[ ${#RUN_GROUPS[@]} -eq 0 ] && RUN_GROUPS=(tam lock wl public pool cli fam logs holiday cache gate)
if [ -n "${OSA_TEST_DIR}" ]; then
    W=${OSA_TEST_DIR}/hold_features_$$
    mkdir -p ${W}
else
    W=$(mktemp -d /tmp/osa_hold_features_XXXXXX)
fi
trap 'rm -rf -- "${W:?}"' EXIT
export OSAdata=${W}/osa_data OSA_DATA=${W}/osa_data TZ=America/New_York OSA_REPO=${REPO}
unset OSAlogs OSAvar OSAetc OSAproc OSAscreeners OSAprofiles OSAall_stocks OSAtam_work OSAdb OSA_PUBLIC_STRICT OSA_MARKET_CLOSED
unset OSA_HOLD_POOL_RECORD OSA_TAM_RECORD OSA_FAM_RECORD OSA_FAM_SOURCES_RECORD
mkdir -p ${OSAdata}
NOW="2026-11-20 13:30:00"
PASS=0
FAIL=0
ok() { PASS=$((PASS + 1)); echo "ok   $*"; }
bad() { FAIL=$((FAIL + 1)); echo "FAIL $*"; }
check() { if [ "$1" = "$2" ]; then ok "$3"; else bad "$3 (got '$1', want '$2')"; fi; }
# the sha256 list of a root's files (relative paths), but the charts
sums() { (cd "$1" && find "${@:2}" -type f ! -name '*.png' | LC_ALL=C sort | xargs -r sha256sum); }

group_tam() {
    for C in $(ls ${FX}/tam_replay | grep '\.args$' | sed 's/\.args$//'); do
        local R=${W}/tam/${C}
        mkdir -p ${R}
        OSA_TAM_REPLAY=${FX}/tam_replay/${C} ${BIN}/osa_tam_report analyze --data-dir ${R} --now "${NOW}" \
            $(cat ${FX}/tam_replay/${C}.args) > ${W}/tam_${C}.log 2>&1
        local RC=$?
        if [ ${RECORD} -eq 1 ]; then sums ${R} all_stocks > ${FX}/tam_replay/${C}.sha256; fi
        if [ ${RC} -eq 0 ] && diff -q <(sums ${R} all_stocks) ${FX}/tam_replay/${C}.sha256 > /dev/null; then
            ok "tam ${C}: $(wc -l < ${FX}/tam_replay/${C}.sha256) files equal ($(cat ${FX}/tam_replay/${C}.args | cut -c1-70))"
        else
            bad "tam ${C}: rc ${RC}, files differ: $(diff <(sums ${R} all_stocks) ${FX}/tam_replay/${C}.sha256 | grep '^[<>]' | head -3 | tr '\n' ' ')"
            tail -3 ${W}/tam_${C}.log
        fi
    done
    # one intraday run with the charts (C++ cairo; not byte compared)
    local R=${W}/tam/chart
    OSA_TAM_REPLAY=${FX}/tam_replay/intraday_1h ${BIN}/osa_tam_report analyze HRB --data-dir ${R} --now "${NOW}" --interval 1h \
        --period 60d --log-level ERROR > ${W}/tam_chart.log 2>&1
    local RC=$?
    local N=$(ls ${R}/all_stocks/HRB/*_trend_*.png 2> /dev/null | wc -l)
    if [ ${RC} -eq 0 ] && [ ${N} -ge 1 ]; then ok "tam intraday chart drawn"; else bad "tam intraday chart: rc ${RC}, ${N} charts"; fi
    # the site lines at the end, --site-url without its trailing /
    if grep -q "on the web site: https://example.org/tam/  and  https://example.org/tam/ticker.php?t=DDA" <(
        OSA_TAM_REPLAY=${FX}/tam_replay/daily_default ${BIN}/osa_tam_report analyze DDA --data-dir ${W}/tam/site --now "${NOW}" \
            --no-charts --site-url https://example.org/tam/ 2>&1); then ok "tam --site-url"; else bad "tam --site-url line"; fi
}

group_lock() {
    local R=${W}/lock
    mkdir -p ${R}
    exec 9> ${R}/.osa_tam.lock
    flock -n 9 || { bad "lock: could not take the test lock"; return; }
    OSA_TAM_REPLAY=${FX}/tam_replay/daily_default ${BIN}/osa_tam_report analyze DDA --data-dir ${R} --now "${NOW}" --no-charts \
        > ${W}/lock.log 2>&1
    check $? 3 "lock: analyze while another run holds .osa_tam.lock exits 3"
    grep -q "another run is already writing to" ${W}/lock.log && ok "lock: the busy message" || bad "lock: no busy message"
    # the watch list runner passes the 3 on (run_osa_tam_model.sh: "Another TAM detailed analysis is active, skipped")
    echo DDA > ${W}/extra.txt
    OSAdata=${R} OSA_DATA=${R} OSA_TAM_REPLAY=${FX}/tam_replay/daily_default ${REPO}/automate/osa_tam_watchlists.sh -x ${W}/extra.txt \
        > ${W}/lock_wl.log 2>&1
    check $? 3 "lock: osa_tam_watchlists.sh exits 3 when the analysis is busy"
    exec 9>&-
    OSA_TAM_REPLAY=${FX}/tam_replay/daily_default ${BIN}/osa_tam_report analyze DDA --data-dir ${R} --now "${NOW}" --no-charts \
        > ${W}/lock2.log 2>&1
    check $? 0 "lock: analyze runs once the lock is free"
}

group_wl() {
    local OUT RC
    local cases=("one|--name|Test List|--output|profiles/openstock/reports/test.html|DDA|ddb|NOPE"
                 "index|--name|Space & Co|--output|profiles/openstock/reports/space.html|DDC|DDD|DDA"
                 "file|--name|From File|--output|profiles/u2/reports/ff.html|-f|TICKERS")
    for line in "${cases[@]}"; do
        IFS='|' read -r -a P <<< "${line}"
        local C=${P[0]} R=${W}/wl/${P[0]} ARGS=()
        mkdir -p ${R}/all_stocks
        cp -r ${FX}/wl_single/summary_reports ${R}/all_stocks/
        [ "${C}" = "index" ] && mkdir -p ${R}/profiles/openstock/reports && echo index > ${R}/profiles/openstock/reports/index.html
        for x in "${P[@]:1}"; do
            case "${x}" in
                profiles/*) ARGS+=("${R}/${x}") ;;
                TICKERS) ARGS+=("${FX}/wl_single/tickers.txt") ;;
                *) ARGS+=("${x}") ;;
            esac
        done
        ${BIN}/osa_tam_report watchlists "${ARGS[@]}" --data-dir ${R} --now "2026-11-20 14:05:00" > ${W}/wl_${C}.log 2>&1
        local RC=$?
        local GOT=$(sums ${R} profiles | grep -v '/index.html$')
        if [ ${RECORD} -eq 1 ]; then echo "${GOT}" > ${FX}/wl_single/${C}.sha256; fi
        if [ ${RC} -eq 0 ] && [ "${GOT}" = "$(cat ${FX}/wl_single/${C}.sha256)" ]; then ok "wl ${C}: $(cat ${W}/wl_${C}.log | sed 's#.*/##')"
        else bad "wl ${C}: rc ${RC} $(tail -1 ${W}/wl_${C}.log)"; fi
    done
    local R=${W}/wl/err
    mkdir -p ${R}
    local errs=("--name X|error: --name and --output are required (or use --manifest)"
                "--name X --output x.htm AAA|error: --output must end in .html"
                "--name X --output x.html|error: no tickers"
                "--name X --output x.html bad\$|error: invalid ticker symbol: 'bad\$'"
                "--manifest m.tsv --name X|error: --manifest cannot be combined with --name, --output or tickers")
    for e in "${errs[@]}"; do
        local A=${e%%|*} WANT=${e#*|}
        OUT=$(${BIN}/osa_tam_report watchlists ${A} --data-dir ${R} 2>&1)
        local RC=$?
        if [ ${RC} -eq 64 ] && [ "${OUT}" = "${WANT}" ]; then ok "wl usage: ${A} -> 64"; else bad "wl usage: ${A}: rc ${RC} '${OUT}'"; fi
    done
    OUT=$(${BIN}/osa_tam_report watchlists --name X --output ${R}/x.html AAA --data-dir ${R} 2>&1)
    check $? 1 "wl: no summary yet exits 1"
}

group_public() {
    local OUT RC
    local R=${W}/public
    mkdir -p ${R}/all_stocks
    cp -r ${FX}/wl_single/summary_reports ${R}/all_stocks/
    OUT=$(${BIN}/osa_tam_report watchlists --name "Market News List" --output ${R}/profiles/p/reports/n.html DDA --data-dir ${R} 2>&1)
    local RC=$?
    if [ ${RC} -eq 0 ] && echo "${OUT}" | grep -q "WARNING \[osa_tam.storage\] public file ${R}/profiles/p/reports/n.inc.html: 'News' in \.\.\."; then
        ok "public: a banned word is logged as a WARNING"
    else
        bad "public: rc ${RC} '${OUT}'"
    fi
    OUT=$(OSA_PUBLIC_STRICT=1 ${BIN}/osa_tam_report watchlists --name "Market News List" --output ${R}/profiles/p/reports/s.html DDA --data-dir ${R} 2>&1)
    RC=$?
    if [ ${RC} -eq 1 ] && echo "${OUT}" | grep -q "error: public file .*'News' in" && [ ! -f ${R}/profiles/p/reports/s.inc.html ]; then
        ok "public: OSA_PUBLIC_STRICT=1 fails the write (exit 1, nothing written)"
    else
        bad "public strict: rc ${RC} '${OUT}'"
    fi
    OUT=$(OSA_PUBLIC_STRICT=1 ${BIN}/osa_tam_report watchlists --name "Clean List" --output ${R}/profiles/p/reports/c.html DDA --data-dir ${R} 2>&1)
    check $? 0 "public: a clean page writes with OSA_PUBLIC_STRICT=1"
    # an internal folder (var/) is never checked
    OUT=$(OSA_PUBLIC_STRICT=1 ${BIN}/osa_tam_report watchlists --name "News List" --output ${R}/var/internal/n.html DDA --data-dir ${R} 2>&1)
    check $? 0 "public: var/ pages are internal (no check)"
}

group_pool() {
    local R=${W}/pool
    mkdir -p ${R}/root
    local SEED=${REPO}/cpp/osa_hold/seed_pool.txt
    for s in elite nasdaq auto; do
        for k in dollar_volume market_cap; do
            local N=150
            [ ${k} = market_cap ] && N=120
            OSA_HOLD_POOL_REPLAY=${FX}/pool ${BIN}/hold_pool_test ${R}/root ${s} ${k} ${N} ${SEED} > ${R}/${s}_${k}.json 2> ${R}/${s}_${k}.log
            if [ ${RECORD} -eq 1 ]; then cp ${R}/${s}_${k}.json ${FX}/pool/expect_${s}_${k}.json; fi
            if cmp -s <(jq -S -c . ${R}/${s}_${k}.json) <(jq -S -c . ${FX}/pool/expect_${s}_${k}.json); then
                ok "pool ${s} ${k}: $(jq -r '.source + " " + (.rows | length | tostring) + " stocks"' ${R}/${s}_${k}.json)"
            else
                bad "pool ${s} ${k}: $(head -c 200 ${R}/${s}_${k}.json) $(tail -2 ${R}/${s}_${k}.log)"
            fi
        done
    done
    # auto without the export: the Nasdaq screener; without both: the seed list
    mkdir -p ${R}/nq ${R}/none
    cp ${FX}/pool/nasdaq.json ${R}/nq/
    local GOT=$(OSA_HOLD_POOL_REPLAY=${R}/nq ${BIN}/hold_pool_test ${R}/root auto dollar_volume 150 ${SEED} 2> ${R}/nq.log | jq -r .source)
    check "${GOT}" nasdaq "pool auto: no export -> the Nasdaq screener"
    grep -q "stock pool: elite source unavailable (screener export failed: " ${R}/nq.log && ok "pool: the export failure is logged" || bad "pool: no export warning"
    GOT=$(OSA_HOLD_POOL_REPLAY=${R}/none ${BIN}/hold_pool_test ${R}/root auto dollar_volume 150 ${SEED} 2> ${R}/none.log | jq -r '.source + " " + (.rows | length | tostring)')
    check "${GOT%% *}" seed "pool auto: no export, no Nasdaq -> the seed list (${GOT#* } stocks)"
    grep -q "stock pool: nasdaq source unavailable (Nasdaq screener failed: " ${R}/none.log && ok "pool: the Nasdaq failure is logged" || bad "pool: no Nasdaq warning"
    # the overview without the ownership table: the day's volume
    mkdir -p ${R}/noown
    cp ${FX}/pool/elite_overview.csv ${R}/noown/
    GOT=$(OSA_HOLD_POOL_REPLAY=${R}/noown ${BIN}/hold_pool_test ${R}/root elite dollar_volume 150 ${SEED} 2> ${R}/noown.log | jq -r .source)
    check "${GOT}" elite "pool elite without the ownership table"
    grep -q "stock pool: ownership table failed (.*), using the day's volume" ${R}/noown.log && ok "pool: the ownership failure is logged" || bad "pool: no ownership warning"
    # the programs use the sources: osa_tam_swing --pool-source nasdaq on canned bars (none: nothing analyzed)
    echo '{"1d": {}, "60m": {}}' > ${R}/bars.json
    OSA_HOLD_POOL_REPLAY=${FX}/pool ${BIN}/osa_tam_swing --pool-source nasdaq --bars-file ${R}/bars.json --data-dir ${R}/swing \
        --no-watchlists --now 2026-11-20T21:00:00 > ${R}/swing.log 2>&1
    grep -q "stock pool: 150 stocks from the nasdaq source" ${R}/swing.log && ok "pool: osa_tam_swing --pool-source nasdaq" || bad "pool: osa_tam_swing: $(grep -i pool ${R}/swing.log | head -2)"
    OSA_HOLD_POOL_REPLAY=${FX}/pool ${BIN}/osa_fam_hold --pool-source elite --bars-file ${R}/bars.json --data-dir ${R}/famswing \
        --no-watchlists --no-fund-fetch --no-reports --now 2026-11-20T21:00:00 > ${R}/fam.log 2>&1
    grep -q "stock pool: 120 stocks from the elite source" ${R}/fam.log && ok "pool: osa_fam_hold --pool-source elite" || bad "pool: osa_fam_hold: $(grep -i pool ${R}/fam.log | head -2)"
}

group_cli() {
    for P in osa_tam_swing osa_fam_hold; do
        for A in "--pool-source bogus" "--log-level LOUD" "--request-delay -1" "--top 0" "--top abc" "--min-score x" \
                 "--follow --watchlists-only" "--pool -3" 'bad$'; do
            ${BIN}/${P} ${A} --data-dir ${W}/cli > ${W}/cli.log 2>&1
            check $? 64 "cli ${P} ${A} -> 64"
        done
    done
    check "$(${BIN}/osa_tam_swing --version)" "OSA TAM swing trades 1.0.0" "cli osa_tam_swing --version"
    check "$(${BIN}/osa_fam_hold --version)" "OSA FAM long holds 1.0.0" "cli osa_fam_hold --version"
    check "$(${BIN}/osa_tam_report analyze --version)" "osa_tam_report 1.0.0" "cli osa_tam_report analyze --version"
    check "$(${BIN}/osa_tam_swing --pool-source bogus 2>&1 | tail -1)" \
        "error: argument --pool-source: invalid choice: 'bogus' (choose from 'auto', 'tables', 'elite', 'nasdaq', 'seed')" "cli --pool-source message"
    for A in "--log-level LOUD AAA" "--request-delay -0.5 AAA" "--horizon x AAA" "--rate y AAA" "--interval" ""; do
        ${BIN}/osa_tam_report analyze ${A} --data-dir ${W}/cli > ${W}/cli.log 2>&1
        check $? 64 "cli osa_tam_report analyze ${A} -> 64"
    done
}

group_fam() {
    local cases=("default|" "min_coverage|--min-coverage 0.2" "include_etfs|--include-etfs" "no_split_calendar|--no-split-calendar")
    for line in "${cases[@]}"; do
        local C=${line%%|*} O=${line#*|} R=${W}/fam/${line%%|*}
        mkdir -p ${R}
        env -u FINVIZ_AUTH_TOKEN OSA_FAM_REPLAY=${FX}/fam OSA_FAM_SOURCES_REPLAY=${FX}/fam OSAdata=${R} OSA_DATA=${R} \
            ${BIN}/osa_fam_hold --fetch-funds-only --data-dir ${R} --now 2026-11-20T13:00:00 --request-delay 0 --log-level ERROR \
            ${O} ACB STRONG WEAK PARTIAL SPY TOXIC > ${W}/fam_${C}.log 2>&1
        local RC=$?
        local D=${R}/var/osa_fam/fundamentals
        local GOT=$(cd ${D} && for f in $(ls *.json | LC_ALL=C sort); do echo "$(sed -E 's/^\{"epoch": [0-9.e+-]+, /{/' ${f} | sha256sum | cut -d' ' -f1)  ${f}"; done)
        if [ ${RECORD} -eq 1 ]; then echo "${GOT}" > ${FX}/fam/${C}.sha256; fi
        if [ ${RC} -eq 0 ] && [ "${GOT}" = "$(cat ${FX}/fam/${C}.sha256)" ]; then
            ok "fam ${C}: $(echo "${GOT}" | wc -l) cache entries equal ($(jq -r '.row.Ticker + " " + .row.FAM_Rating' ${D}/ACB.json))"
        else
            bad "fam ${C}: rc ${RC}: $(diff <(echo "${GOT}") ${FX}/fam/${C}.sha256 | grep '^[<>]' | head -2 | tr '\n' ' ')"
        fi
    done
    check "$(jq -r .row.Reverse_Splits_3Y ${W}/fam/default/var/osa_fam/fundamentals/TOXIC.json)" 2 "fam: the split history dates count (TOXIC 2 reverse splits in 3 years)"
    [ -f ${W}/fam/include_etfs/var/osa_fam/fundamentals/SPY.json ] && [ ! -f ${W}/fam/default/var/osa_fam/fundamentals/SPY.json ] \
        && ok "fam: --include-etfs keeps the ETF" || bad "fam: --include-etfs"
}

# the rotating logs (osa_public osa_hold/logsetup.py: logs/<name>.log every run, 10 MB x 10, beside the run log)
group_logs() {
    local R=${W}/logs_fam
    mkdir -p ${R}
    local n
    for n in 1 2; do
        env -u FINVIZ_AUTH_TOKEN OSA_FAM_REPLAY=${FX}/fam OSA_FAM_SOURCES_REPLAY=${FX}/fam OSAdata=${R} OSA_DATA=${R} \
            ${BIN}/osa_fam_hold --fetch-funds-only --data-dir ${R} --now 2026-11-20T13:0${n}:00 --request-delay 0 --log-level ERROR \
            ACB STRONG > ${W}/logs_fam_${n}.log 2>&1
    done
    local runs=$(ls ${R}/logs/osa_fam_longhold_run_*.log 2> /dev/null | LC_ALL=C sort)
    if [ -s ${R}/logs/osa_fam_longhold.log ] && [ $(echo "${runs}" | wc -l) -eq 2 ] && cmp -s <(cat ${runs}) ${R}/logs/osa_fam_longhold.log; then
        ok "logs: osa_fam_hold writes logs/osa_fam_longhold.log (both runs appended, the same lines as the run logs)"
    else bad "logs: osa_fam_longhold.log missing or not the run logs' lines"; fi
    # osa_tam_swing: a run that finds the plan lock taken still logs (exit 3) to both
    R=${W}/logs_tam
    mkdir -p ${R}/screeners/tam
    exec 8> ${R}/screeners/tam/.osa_tam_plans.lock
    flock -n 8 || { bad "logs: could not take the TAM plan lock"; return; }
    env -u FINVIZ_AUTH_TOKEN OSAdata=${R} OSA_DATA=${R} ${BIN}/osa_tam_swing --data-dir ${R} --log-level ERROR > ${W}/logs_tam.log 2>&1
    local RC=$?
    exec 8>&-
    runs=$(ls ${R}/logs/osa_tam_swing_run_*.log 2> /dev/null)
    if [ ${RC} -eq 3 ] && [ -n "${runs}" ] && cmp -s ${runs} ${R}/logs/osa_tam_swing.log && grep -q "plan run is in progress" ${R}/logs/osa_tam_swing.log; then
        ok "logs: osa_tam_swing writes logs/osa_tam_swing.log (the run log's lines)"
    else bad "logs: osa_tam_swing rc ${RC}, osa_tam_swing.log missing or not the run log's lines"; fi
}

group_holiday() {
    mkdir -p ${W}/holiday
    ${BIN}/hold_manager_holiday_test ${W}/holiday > ${W}/holiday.log 2>&1
    local RC=$?
    while read -r l; do
        case "${l}" in ok*) ok "holiday ${l#ok   }" ;; *) bad "holiday ${l}" ;; esac
    done < ${W}/holiday.log
    [ ${RC} -eq 0 ] || bad "holiday test exit ${RC}"
}

group_cache() {
    # HoldData keeps each symbol's own hourly start (osa_public HourlyCacheTests; one shared minimum hid a later-fetched
    # symbol's earlier bars)
    local OUT
    OUT=$(${BIN}/hold_run_cache_test 2>&1)
    [ $? -eq 0 ] && [ "${OUT}" == "ok" ] && ok "cache: per-symbol hourly start (refetch for an earlier since)" || bad "cache: ${OUT}"
}

group_gate() {
    local F=${W}/flags
    mkdir -p ${F}/writers
    # the wrappers run from a copy of the repo with no programs: a gate that wrongly lets a run through stops at
    # "not built" (exit 1), never at a download
    local FR=${W}/fakerepo
    mkdir -p ${FR}
    ln -sfn ${REPO}/bash ${FR}/bash
    ln -sfn ${REPO}/automate ${FR}/automate
    local OSA_REPO=${FR}
    export OSA_REPO
    echo osa_public > ${F}/writers/screeners
    for M in tam fam; do
        OUT=$(OSA_FLAGS_DIR=${F} OSA_DATA_UPDATER=osa_prod OSA_UPLOAD=0 OSAdata=${W}/gate OSA_DATA=${W}/gate \
                    ${REPO}/automate/run_osa_${M}_model.sh 2>&1)
        local RC=$?
        if [ ${RC} -eq 0 ] && echo "${OUT}" | grep -q "INFO - run_osa_${M}_model: not run by osa_prod: screeners is written by osa_public" \
           && [ -z "$(ls ${W}/gate/logs/run_osa_${M}_* 2> /dev/null)" ]; then ok "gate: run_osa_${M}_model.sh skipped (screeners written by osa_public), no run log"
        else bad "gate ${M}: rc ${RC} '${OUT}'"; fi
        # a dev core writes its own root: not gated (no core here -> 64)
        OUT=$(OSA_FLAGS_DIR=${F} OSA_DATA_UPDATER=osa_prod OSA_UPLOAD=0 OSAdata=${W}/gate OSA_DATA=${W}/gate \
              ${REPO}/automate/run_osa_${M}_model.sh --core nosuch 2>&1)
        check $? 64 "gate: run_osa_${M}_model.sh --core is not gated"
    done
    echo osa_prod > ${F}/writers/screeners
    echo osa_public > ${F}/writers/fam
    OUT=$(OSA_FLAGS_DIR=${F} OSA_DATA_UPDATER=osa_prod OSA_UPLOAD=0 OSAdata=${W}/gate OSA_DATA=${W}/gate ${REPO}/automate/run_osa_fam_model.sh 2>&1)
    if [ $? -eq 0 ] && echo "${OUT}" | grep -q "fam is written by osa_public"; then ok "gate: run_osa_fam_model.sh checks fam too"; else bad "gate fam folder: '${OUT}'"; fi
    grep -q "run_osa_tam_model write:screeners skipped" ${F}/data_updates.log && ok "gate: logged in flags/data_updates.log" || bad "gate: no data_updates.log line"
}

for g in "${RUN_GROUPS[@]}"; do
    case "${g}" in
        tam|lock|wl|public|pool|cli|fam|logs|holiday|gate|cache) group_${g} ;;
        *) echo "ERROR - unknown group ${g}"; exit 64 ;;
    esac
done
echo "${PASS} passed, ${FAIL} failed"
[ ${FAIL} -eq 0 ]
