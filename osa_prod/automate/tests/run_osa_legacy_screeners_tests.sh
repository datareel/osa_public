#!/bin/bash
# Offline tests of the legacy screeners in osa_prod: the three C++ readers (cpp/bin/read_finviz_stocks_list,
# read_sar_macd_data, read_trend_forecast) against recorded answers of their osa_public Python twins
# (python/legacy_readers), the Finviz Elite table download (cpp/bin/osa_fetch table) against the recorded file of
# osa_public's get_finvizelite_stock_table.py, and the scripts download_finvizfinance_table.sh, top10_screener.sh,
# highrisk_screener.sh and user_profile_analysis.sh on a scratch data root. No network: every Finviz answer comes
# from legacy_screeners/elite/bodies (OSA_FETCH_HTTP_REPLAY).
#
#   bash automate/tests/run_osa_legacy_screeners_tests.sh
#   OSA_LEGACY_PY_DIR=<osa_public>/python/legacy_readers ...   also run the Python twins now (live parity)
#   OSA_LEGACY_PY_DIR=... OSA_LEGACY_RECORD=1 ...             record the answers again from the Python twins
#   OSA_LEGACY_PUBLIC_PY=<osa_public>/python ...               also run get_finvizelite_stock_table.py now (needs pandas)
#
# Needs cpp/bin/read_finviz_stocks_list, read_sar_macd_data, read_trend_forecast and osa_fetch
# (make -C cpp/build read_finviz_stocks_list read_sar_macd_data read_trend_forecast osa_fetch).

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$(cd "${HERE}/../.." && pwd)
T=${HERE}/legacy_screeners
BIN=${REPO}/cpp/bin
for b in read_finviz_stocks_list read_sar_macd_data read_trend_forecast osa_fetch; do
    [ -x ${BIN}/${b} ] || { echo "ERROR - ${BIN}/${b} not built"; exit 1; }
done
W=$(mktemp -d); trap 'rm -rf "${W}"' EXIT
pass=0; fail=0
ok()  { echo "ok   $1"; pass=$((pass + 1)); }
bad() { echo "FAIL $1"; fail=$((fail + 1)); }
check() { if eval "$2"; then ok "$1"; else bad "$1"; fi; }
# never the live data: no inherited OSA paths (this suite's own settings kept first), a scratch HOME
PY_DIR=${OSA_LEGACY_PY_DIR:-}; RECORD=${OSA_LEGACY_RECORD:-}; PUBLIC_PY=${OSA_LEGACY_PUBLIC_PY:-}
for v in $(env | grep -oE '^OSA[A-Za-z_]*='); do unset "${v%=}"; done
unset FINVIZ_AUTH_TOKEN OSA_FETCH_HTTP_RECORD
export HOME=${W}/home; mkdir -p ${HOME}
export TZ=America/New_York LC_ALL=C
mask() { sed -E 's/generated [0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}/generated (time)/g'; }

# run_case <runner: cpp|py> <name> <program> <args...>: stdout, stderr, rc and any written files into ${W}/<runner>/<name>
run_case() {
    local who=$1 name=$2 prog=$3; shift 3
    local o=${W}/${who}/${name} cmd
    rm -rf ${W}/work ${o}; cp -r ${T}/inputs ${W}/work; mkdir -p ${o}
    if [ ${who} = py ]; then cmd=${PY_DIR}/${prog}.py; else cmd=${BIN}/${prog}; fi
    ( cd ${W}/work && "${cmd}" "$@" < /dev/null > ${o}/stdout 2> ${o}/stderr; echo $? > ${o}/rc )
    mask < ${o}/stdout > ${o}/stdout.m && mv ${o}/stdout.m ${o}/stdout
    mask < ${o}/stderr > ${o}/stderr.m && mv ${o}/stderr.m ${o}/stderr
    [ -d ${W}/work/out ] && cp -r ${W}/work/out ${o}/files
}
same_dir() { diff -r "$1" "$2" > ${W}/diff 2>&1; }

echo "--- the readers: C++ against the recorded Python answers (cases.txt)"
mkdir -p ${W}/cases
grep -vE '^(#|$)' ${T}/cases.txt > ${W}/cases.list
if [ "${RECORD}" = 1 ]; then
    [ -n "${PY_DIR}" ] || { echo "ERROR - OSA_LEGACY_RECORD=1 needs OSA_LEGACY_PY_DIR"; exit 1; }
    rm -rf ${T}/expected; mkdir -p ${T}/expected
    while IFS='|' read -r -a f; do
        run_case py "${f[0]}" "${f[1]}" "${f[@]:2}"; cp -r ${W}/py/${f[0]} ${T}/expected/${f[0]}
    done < ${W}/cases.list
    echo "recorded $(wc -l < ${W}/cases.list) cases into ${T}/expected"
fi
n=0
while IFS='|' read -r -a f; do
    n=$((n + 1))
    run_case cpp "${f[0]}" "${f[1]}" "${f[@]:2}"
    if same_dir ${T}/expected/${f[0]} ${W}/cpp/${f[0]}; then ok "${f[0]}: C++ = recorded Python"
    else bad "${f[0]}: C++ differs from the recorded Python"; head -20 ${W}/diff | sed 's/^/     /'; fi
    if [ -n "${PY_DIR}" ]; then
        run_case py "${f[0]}" "${f[1]}" "${f[@]:2}"
        if same_dir ${W}/py/${f[0]} ${W}/cpp/${f[0]}; then ok "${f[0]}: C++ = Python now"
        else bad "${f[0]}: C++ differs from the Python now"; head -20 ${W}/diff | sed 's/^/     /'; fi
    fi
done < ${W}/cases.list
check "every case has a recorded answer (${n})" '[ "$(ls ${T}/expected | wc -l)" -eq ${n} ]'

echo "--- osa_fetch table (the Finviz Elite download) against get_finvizelite_stock_table.py's file"
export OSA_FETCH_HTTP_REPLAY=${T}/elite/bodies
NOW=1795450000
for t in overview technical; do
    rm -rf ${W}/mk; FINVIZ_AUTH_TOKEN=tok ${BIN}/osa_fetch table --table ${t} --market-dir ${W}/mk --now ${NOW} --sleep 0 --retries 0 > ${W}/out 2>&1; rc=$?
    f=$(ls ${W}/mk/finvizelite_${t}_stock_table_*_${NOW}.csv 2>/dev/null)
    check "${t}: exit 0 and one file named like the download script's" '[ ${rc} = 0 ] && [ -n "${f}" ] && [ "$(ls ${W}/mk | wc -l)" = 1 ]'
    check "${t}: byte for byte the Python downloader's file" 'cmp -s "${f}" ${T}/elite/expected/${t}.csv'
    grep -q "Wrote ${f} (" ${W}/out && ok "${t}: says what it wrote" || bad "${t}: says what it wrote"
    if [ -n "${PUBLIC_PY}" ]; then
        rm -rf ${W}/py_mk
        ELITE_TABLE=${t} FINVIZ_AUTH_TOKEN=tok python3 -P ${T}/elite/py_replay.py ${PUBLIC_PY} ${OSA_FETCH_HTTP_REPLAY} ${W}/py_mk ${NOW} > /dev/null 2>&1
        check "${t}: = get_finvizelite_stock_table.py now" 'cmp -s "${f}" ${W}/py_mk/$(basename ${f})'
    fi
done
${BIN}/osa_fetch table --table overview --market-dir ${W}/mk2 --retries 0 > ${W}/out 2>&1; rc=$?
check "no token: exit 64, nothing written" '[ ${rc} = 64 ] && [ ! -d ${W}/mk2 ] && grep -q "No Finviz Elite auth token" ${W}/out'
FINVIZ_AUTH_TOKEN=tok ${BIN}/osa_fetch table --table bogus --market-dir ${W}/mk2 > ${W}/out 2>&1; rc=$?
check "an unknown table: exit 64" '[ ${rc} = 64 ] && grep -q "Unknown table: bogus" ${W}/out'
FINVIZ_AUTH_TOKEN=tok ${BIN}/osa_fetch table --table valuation --market-dir ${W}/mk2 --retries 0 --sleep 0 > ${W}/out 2>&1; rc=$?
check "an exchange that fails: exit 1, no file" '[ ${rc} = 1 ] && [ -z "$(ls ${W}/mk2 2>/dev/null)" ] && grep -q "valuation table not written" ${W}/out'
FINVIZ_AUTH_TOKEN=secret-token-123 ${BIN}/osa_fetch table --table valuation --market-dir ${W}/mk2 --retries 0 --sleep 0 > ${W}/out 2>&1
check "the token is never printed" '! grep -q secret-token-123 ${W}/out'

echo "--- the scripts on a scratch data root"
export OSA_REPO=${REPO} OSAdata=${W}/osa_data DRTRADE_GATE=true
MD=${OSAdata}/var/stock_market_data; mkdir -p ${MD}
DL=${REPO}/automate/download_finvizfinance_table.sh
FINVIZ_AUTH_TOKEN=tok ${DL} overview 4 > ${W}/out 2>&1; rc=$?
f=$(ls ${MD}/finvizelite_overview_stock_table_*.csv 2>/dev/null)
check "download: no table yet -> osa_fetch table writes one" '[ ${rc} = 0 ] && [ -n "${f}" ] && cmp -s "${f}" ${T}/elite/expected/overview.csv'
FINVIZ_AUTH_TOKEN=tok ${DL} overview 4 > ${W}/out 2>&1; rc=$?
check "download: a fresh table is reused (no request)" '[ ${rc} = 0 ] && grep -q "within the last 4 hours" ${W}/out && [ "$(ls ${MD} | wc -l)" = 1 ]'
FINVIZ_AUTH_TOKEN=tok ${DL} TECHNICAL 4 > ${W}/out 2>&1; rc=$?
check "download: a fresh overview does not stop a technical download (TABLE lower cased)" '[ ${rc} = 0 ] && [ -n "$(ls ${MD}/finvizelite_technical_stock_table_*.csv 2>/dev/null)" ]'
mv "${f}" ${MD}/finvizelite_overview_stock_table_20261101_090000_1761999000.csv
mkdir -p ${W}/old; mv ${MD}/finvizelite_technical_stock_table_* ${W}/old/
cp ${T}/inputs/finvizfinance_overview.csv ${MD}/finvizfinance_overview_stock_table_20261123_090000_$(( $(date +%s) - 600 )).csv
${DL} overview 4 > ${W}/out 2>&1; rc=$?
check "download: a fresh finvizfinance table counts too (no token needed)" '[ ${rc} = 0 ] && grep -q "within the last 4 hours" ${W}/out'
rm -f ${MD}/finvizfinance_overview_stock_table_*
# (an old table and no token would source osa_keys.sh, which reads this user's secrets: not run here; osa_fetch's
# own no-token refusal is checked above)
rm -f ${MD}/*

# the screeners: a fresh Elite overview table (the recorded 6 stocks) in the market data folder
cp ${T}/inputs/ties_overview.csv ${MD}/finvizelite_overview_stock_table_20261123_093000_$(( $(date +%s) - 60 )).csv
LAST=$(ls -1t ${MD}/finvizelite_overview_stock_table_*.csv | head -1)
for job in top10 highrisk; do
    S=${REPO}/automate/${job}_screener.sh
    R=${OSAdata}/screeners/${job}/reports
    if [ ${job} = top10 ]; then CSV=${R}/top10_gainers_and_losers.csv; HTML=${R}/top10_gainers_and_losers.html; WL=${OSAdata}/screeners/top10/watchlists/top10_screener.txt
        CSV_ARGS=(--top10); HTML_ARGS=(--top10 --html --html_title=OSA --quote_link); NAME="Top 10 Screener Stocks"; DF=${R}/top10_screener_date.txt
    else CSV=${R}/high_risk_top10.csv; HTML=${R}/high_risk_top10.html; WL=${OSAdata}/screeners/highrisk/watchlists/high_risk_top10_screener.txt
        CSV_ARGS=(--top10 --sortby=change --lower_price=10 --upper_volume=5M); HTML_ARGS=(--top10 --lower_price=10 --upper_volume=5M --html "--html_title=OSA High Risk" --quote_link)
        NAME="High Risk Screener Stocks"; DF=${R}/highrisk_screener_date.txt; fi
    DRTRADE_GATE=false ${S} > ${W}/out 2>&1; rc=$?
    check "${job}: the node gate refuses -> exit 0, nothing written" '[ ${rc} = 0 ] && [ -z "$(ls ${R} 2>/dev/null)" ] && grep -q "node gate refuses" ${W}/out'
    ${S} > ${W}/out 2>&1; rc=$?
    check "${job}: exit 0" '[ ${rc} = 0 ]' || sed 's/^/     /' ${W}/out | tail -20
    DATE=$(cat ${DF})
    ${BIN}/read_finviz_stocks_list "${CSV_ARGS[@]}" ${LAST} > ${W}/want.csv 2>/dev/null
    ${BIN}/read_finviz_stocks_list "${HTML_ARGS[@]}" "--html_date= -- ${DATE}" ${LAST} > ${W}/want.html 2>/dev/null
    check "${job}: the CSV report is the reader's on the newest table" 'cmp -s ${CSV} ${W}/want.csv && [ -s ${CSV} ]'
    check "${job}: the HTML report is the reader's with the run date" 'cmp -s ${HTML} ${W}/want.html && grep -qF -- "&nbsp;-- ${DATE}" ${HTML}'
    check "${job}: a timestamped copy of each report in archive/" '[ "$(ls ${R}/archive | wc -l)" = 2 ]'
    { echo "# NAME:${NAME} ${DATE}"; echo "# PROC:YES"; awk -F, '{ print $1 }' ${W}/want.csv | sort -k 1 -t,; } > ${W}/want.wl
    check "${job}: the watch list" 'cmp -s ${WL} ${W}/want.wl'
    if [ -n "${PY_DIR}" ]; then
        ${PY_DIR}/read_finviz_stocks_list.py "${CSV_ARGS[@]}" ${LAST} > ${W}/py.csv 2>/dev/null
        check "${job}: the CSV report = the Python reader now" 'cmp -s ${CSV} ${W}/py.csv'
    fi
    ${S} > ${W}/out 2>&1
    check "${job}: a second run archives the previous watch list (PROC:NO)" '[ "$(ls $(dirname ${WL})/archive | wc -l)" = 1 ] && grep -q "^# PROC:NO" $(dirname ${WL})/archive/*'
done
${REPO}/automate/user_profile_analysis.sh > ${W}/out 2>&1; rc=$?
check "user_profile_analysis.sh: the stub exits 0 and prints nothing" '[ ${rc} = 0 ] && [ ! -s ${W}/out ]'
check "nothing written outside the scratch root's screeners and market data" '[ -z "$(ls ${HOME})" ]'

echo "${pass} passed, ${fail} failed"
[ ${fail} -eq 0 ]
