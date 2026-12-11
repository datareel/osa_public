#!/bin/bash
# Offline tests of the legacy screeners on a scratch data root: automate/top10_screener.sh, highrisk_screener.sh,
# download_finvizfinance_table.sh and user_profile_analysis.sh, with the Python readers (python/legacy_readers).
# The finvizfinance download is a stand-in script (no network): a scratch OSA_PYTHON_HOME holds the real
# legacy_readers and a fake get_market_data/finvizfinance/get_finvizfinance_stock_table.py.
# When cpp/bin/read_finviz_stocks_list is built, the reports are also checked against the C++ reader.
# The readers themselves: python3 -m unittest discover -s python/legacy_readers/tests -t .
#   bash automate/tests/run_osa_legacy_screeners_tests.sh

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$(cd "${HERE}/../.." && pwd)
W=$(mktemp -d); trap 'rm -rf "${W}"' EXIT
pass=0; fail=0
ok()  { echo "ok   $1"; pass=$((pass + 1)); }
bad() { echo "FAIL $1"; fail=$((fail + 1)); }
check() { if eval "$2"; then ok "$1"; else bad "$1"; fi; }
# never the live data: no inherited OSA paths, a scratch HOME (the screeners source ~/.bashrc)
for v in $(env | grep -oE '^OSA[A-Za-z_]*='); do unset "${v%=}"; done
export HOME=${W}/home; mkdir -p ${HOME}; : > ${HOME}/.bashrc
export TZ=America/New_York LC_ALL=C OSA_PUBLIC_REPO=${REPO} OSAdata=${W}/osa_data
PY=${REPO}/python/legacy_readers
CPP=${REPO}/cpp/bin/read_finviz_stocks_list
TABLE=${REPO}/python/legacy_readers/tests/golden/read_finviz_stocks_list/inputs/in/ties_overview.csv
[ -f ${TABLE} ] || TABLE=${REPO}/cpp/read_finviz_stocks_list/finviz_stocks_list_example.csv
export OSA_PYTHON_HOME=${W}/python
mkdir -p ${OSA_PYTHON_HOME}/get_market_data/finvizfinance; ln -s ${PY} ${OSA_PYTHON_HOME}/legacy_readers
cat > ${OSA_PYTHON_HOME}/get_market_data/finvizfinance/get_finvizfinance_stock_table.py <<EOF
#!/bin/bash
# stand-in: --path DIR --table T -> one table file named like the real download's
echo "\$@" >> ${W}/download_calls
cp ${TABLE} "\$2/finvizfinance_\$4_stock_table_\$(date +%Y%m%d_%H%M%S)_\$(date +%s).csv"
EOF
chmod +x ${OSA_PYTHON_HOME}/get_market_data/finvizfinance/get_finvizfinance_stock_table.py
MD=${OSAdata}/var/stock_market_data

echo "--- download_finvizfinance_table.sh"
DL=${REPO}/automate/download_finvizfinance_table.sh
${DL} Overview 4 > ${W}/out 2>&1; rc=$?
check "no table yet: the download runs (table name lower cased)" '[ ${rc} = 0 ] && [ "$(cat ${W}/download_calls)" = "--path ${MD} --table overview" ] && [ -n "$(ls ${MD}/finvizfinance_overview_stock_table_*.csv)" ]'
${DL} overview 4 > ${W}/out 2>&1; rc=$?
check "a fresh table: no second download" '[ ${rc} = 0 ] && [ "$(wc -l < ${W}/download_calls)" = 1 ] && grep -q "within the last 4 hours" ${W}/out'
${DL} technical 4 > ${W}/out 2>&1
check "a fresh overview table does not stop a technical download" '[ "$(wc -l < ${W}/download_calls)" = 2 ]'

echo "--- the screeners (Python readers)"
LAST=$(ls -1t ${MD}/finviz{elite,finance}_overview_stock_table_*.csv 2>/dev/null | head -1)
for job in top10 highrisk; do
    S=${REPO}/automate/${job}_screener.sh
    R=${OSAdata}/screeners/${job}/reports
    if [ ${job} = top10 ]; then CSV=${R}/top10_gainers_and_losers.csv; HTML=${R}/top10_gainers_and_losers.html; WL=${OSAdata}/screeners/top10/watchlists/top10_screener.txt
        CSV_ARGS=(--top10); HTML_ARGS=(--top10 --html --html_title=OSA --quote_link); NAME="Top 10 Screener Stocks"; DF=${R}/top10_screener_date.txt
    else CSV=${R}/high_risk_top10.csv; HTML=${R}/high_risk_top10.html; WL=${OSAdata}/screeners/highrisk/watchlists/high_risk_top10_screener.txt
        CSV_ARGS=(--top10 --sortby=change --lower_price=10 --upper_volume=5M); HTML_ARGS=(--top10 --lower_price=10 --upper_volume=5M --html "--html_title=OSA High Risk" --quote_link)
        NAME="High Risk Screener Stocks"; DF=${R}/highrisk_screener_date.txt; fi
    ${S} > ${W}/out 2>&1; rc=$?
    check "${job}: exit 0" '[ ${rc} = 0 ]' || tail -20 ${W}/out | sed 's/^/     /'
    DATE=$(cat ${DF})
    ${PY}/read_finviz_stocks_list.py "${CSV_ARGS[@]}" ${LAST} > ${W}/want.csv 2>/dev/null
    ${PY}/read_finviz_stocks_list.py "${HTML_ARGS[@]}" "--html_date= -- ${DATE}" ${LAST} > ${W}/want.html 2>/dev/null
    check "${job}: the CSV report is the Python reader's on the newest table" 'cmp -s ${CSV} ${W}/want.csv && [ -s ${CSV} ]'
    check "${job}: the HTML report is the Python reader's with the run date" 'cmp -s ${HTML} ${W}/want.html && grep -qF -- "&nbsp;-- ${DATE}" ${HTML}'
    check "${job}: a timestamped copy of each report in archive/" '[ "$(ls ${R}/archive | wc -l)" = 2 ]'
    { echo "# NAME:${NAME} ${DATE}"; echo "# PROC:YES"; awk -F, '{ print $1 }' ${W}/want.csv | sort -k 1 -t,; } > ${W}/want.wl
    check "${job}: the watch list" 'cmp -s ${WL} ${W}/want.wl'
    if [ -x ${CPP} ]; then
        ${CPP} "${CSV_ARGS[@]}" ${LAST} > ${W}/cpp.csv 2>/dev/null
        ${CPP} "${HTML_ARGS[@]}" "--html_date= -- ${DATE}" ${LAST} > ${W}/cpp.html 2>/dev/null
        check "${job}: the reports = the C++ reader's" 'cmp -s ${CSV} ${W}/cpp.csv && cmp -s ${HTML} ${W}/cpp.html'
    fi
    ${S} > ${W}/out 2>&1
    check "${job}: a second run archives the previous watch list (PROC:NO)" '[ "$(ls $(dirname ${WL})/archive | wc -l)" = 1 ] && grep -q "^# PROC:NO" $(dirname ${WL})/archive/*'
done
check "the screeners no longer run the C++ readers" '! grep -qE "OSA_CPP_HOME|CPP_HOME}/bin" ${REPO}/automate/top10_screener.sh ${REPO}/automate/highrisk_screener.sh'
${REPO}/automate/user_profile_analysis.sh > ${W}/out 2>&1; rc=$?
check "user_profile_analysis.sh: the stub exits 0" '[ ${rc} = 0 ]'

echo "${pass} passed, ${fail} failed"
[ ${fail} -eq 0 ]
