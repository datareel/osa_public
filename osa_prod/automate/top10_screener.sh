#!/bin/bash
#
# top10_screener.sh - the legacy top 10 gainers and losers screener (osa_public's script of the same name; the
# reader in C++: cpp/bin/read_finviz_stocks_list, the twin of osa_public python/legacy_readers).
#
#   1. the overview table (download_finvizfinance_table.sh overview 4: a table newer than 4 hours is reused)
#   2. $OSAscreeners/top10/reports/top10_gainers_and_losers.csv and .html (+ timestamped copies in reports/archive)
#   3. the watch list $OSAscreeners/top10/watchlists/top10_screener.txt (the previous one archived first)
#
# Node gated: it asks ${DRTRADE_GATE:-automate/drtrade_node_gate.sh} first and does nothing on a node that must not
# run the jobs. Cron (documented, not installed):
#   ${DRTRADE_GATE:-<osa_prod>/automate/drtrade_node_gate.sh} top10_screener.sh || exit 0; <osa_prod>/automate/top10_screener.sh &> <osa_data>/logs/top10_screener_cron.log
# osa_public's script stops after the watch list ("TODO: left off here"); its unfinished SAR / MACD daily report
# tail is not ported (cpp/bin/read_sar_macd_data is built for it).

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

if [ -z "${TZ}" ]; then
    export TZ="America/New_York"
fi
if [ -z "${OSA_REPO}" ]; then
    export OSA_REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
fi
if [ ! -f ${OSA_REPO}/bash/env/set_vars.sh ]; then
    echo "ERROR - Missing ENV cfg file: ${OSA_REPO}/bash/env/set_vars.sh"
    exit 1
fi
source ${OSA_REPO}/bash/env/set_vars.sh > /dev/null
unset OSA_PUBLIC_REPO OSA_PYTHON_HOME

${DRTRADE_GATE:-${OSA_REPO}/automate/drtrade_node_gate.sh} top10_screener.sh || { echo "INFO - the node gate refuses top10_screener.sh on this node"; exit 0; }

READER=${OSA_REPO}/cpp/bin/read_finviz_stocks_list
if [ ! -x ${READER} ]; then
    echo "ERROR - ${READER} not built (cmake -S cpp -B cpp/build && make -C cpp/build read_finviz_stocks_list)"
    exit 1
fi

mkdir -p ${OSAscreeners}/top10/watchlists/archive
mkdir -p ${OSAscreeners}/top10/reports/archive
mkdir -p ${OSAscreeners}/top10/public/archive

WATCHLIST=${OSAscreeners}/top10/watchlists/top10_screener.txt
REPORTS=${OSAscreeners}/top10/reports
PUBLIC=${OSAscreeners}/top10/public

TABLE="overview"
MIN_HOURS=4
${OSA_REPO}/automate/download_finvizfinance_table.sh ${TABLE} ${MIN_HOURS}
if [ $? -ne 0 ]; then
    echo "ERROR - Error reported downloading table"
    exit 1
fi

# Archive the previous watch list
if [ -f ${REPORTS}/top10_screener_date.txt ] && [ -f ${WATCHLIST} ]; then
    DATE=$(cat ${REPORTS}/top10_screener_date.txt)
    DATE=$(echo "${DATE}" | sed s,/,_,g | sed s,':','_',g | sed s,' AM','_am',g | sed s,' PM','_pm',g | sed s,' ','_',g)
    fname=${OSAscreeners}/top10/watchlists/archive/top10_screener_${DATE}.txt
    cat /dev/null > ${fname}
    echo "# NAME:Top 10 Screener Stocks $(cat ${REPORTS}/top10_screener_date.txt)" >> ${fname}
    echo "# PROC:NO" >> ${fname}
    cat ${WATCHLIST} | grep -Ev "^#" >> ${fname}
fi

# Create a new date file
if [ "${TZ}" == "UTC" ]; then
    date +"%m/%d/%Y %H%Mz" > ${REPORTS}/top10_screener_date.txt
else
    date +"%m/%d/%Y %I:%M %p"> ${REPORTS}/top10_screener_date.txt
fi

DATE=$(cat ${REPORTS}/top10_screener_date.txt)

cat /dev/null > ${WATCHLIST}
echo "# NAME:Top 10 Screener Stocks $(cat ${REPORTS}/top10_screener_date.txt)" >> ${WATCHLIST}
echo "# PROC:YES" >> ${WATCHLIST}

echo "Running screener for top 10 gainers and losers"
# Newest overview table from either downloader (finvizfinance scrape or Finviz Elite export)
LASTFILE=$(ls -1t --color=none ${OSAmarket_data}/finviz{elite,finance}_overview_stock_table_*.csv 2>/dev/null | head -1)

# Create top 10 gainers and losers report files
${READER} --top10 ${LASTFILE} > ${REPORTS}/top10_gainers_and_losers.csv
/bin/cp -pv ${REPORTS}/top10_gainers_and_losers.csv ${REPORTS}/archive/top10_gainers_and_losers_$(date +%Y%m%d_%H%M%S).csv

${READER} --top10 --html --html_title="OSA" --quote_link --html_date=" -- ${DATE}" ${LASTFILE} >> ${REPORTS}/top10_gainers_and_losers.html
/bin/cp -pv ${REPORTS}/top10_gainers_and_losers.html ${REPORTS}/archive/top10_gainers_and_losers_$(date +%Y%m%d_%H%M%S).html

echo "Building 10 ten watchlists"
cat ${REPORTS}/top10_gainers_and_losers.csv | awk -F, '{ print $1 }' | sort -k 1 -t, >> ${WATCHLIST}

exit 0
