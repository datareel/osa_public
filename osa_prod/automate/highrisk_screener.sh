#!/bin/bash
#
# highrisk_screener.sh - the legacy high risk screener (the top 10 lists with --lower_price=10 --upper_volume=5M;
# osa_public's script of the same name; the reader in C++: cpp/bin/read_finviz_stocks_list, the twin of osa_public
# python/legacy_readers).
#
#   1. the overview table (download_finvizfinance_table.sh overview 4: a table newer than 4 hours is reused)
#   2. $OSAscreeners/highrisk/reports/high_risk_top10.csv and .html (+ timestamped copies in reports/archive)
#   3. the watch list $OSAscreeners/highrisk/watchlists/high_risk_top10_screener.txt (the previous one archived first)
#
# Node gated: it asks ${DRTRADE_GATE:-automate/drtrade_node_gate.sh} first and does nothing on a node that must not
# run the jobs. Cron (documented, not installed):
#   ${DRTRADE_GATE:-<osa_prod>/automate/drtrade_node_gate.sh} highrisk_screener.sh || exit 0; <osa_prod>/automate/highrisk_screener.sh &> <osa_data>/logs/highrisk_screener_cron.log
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

${DRTRADE_GATE:-${OSA_REPO}/automate/drtrade_node_gate.sh} highrisk_screener.sh || { echo "INFO - the node gate refuses highrisk_screener.sh on this node"; exit 0; }

READER=${OSA_REPO}/cpp/bin/read_finviz_stocks_list
if [ ! -x ${READER} ]; then
    echo "ERROR - ${READER} not built (cmake -S cpp -B cpp/build && make -C cpp/build read_finviz_stocks_list)"
    exit 1
fi

mkdir -p ${OSAscreeners}/highrisk/watchlists/archive
mkdir -p ${OSAscreeners}/highrisk/reports/archive
mkdir -p ${OSAscreeners}/highrisk/public/archive

WATCHLIST=${OSAscreeners}/highrisk/watchlists/high_risk_top10_screener.txt
REPORTS=${OSAscreeners}/highrisk/reports
PUBLIC=${OSAscreeners}/highrisk/public

TABLE="overview"
MIN_HOURS=4
${OSA_REPO}/automate/download_finvizfinance_table.sh ${TABLE} ${MIN_HOURS}
if [ $? -ne 0 ]; then
    echo "ERROR - Error reported downloading table"
    exit 1
fi

# Archive the previous watch list
if [ -f ${REPORTS}/highrisk_screener_date.txt ] && [ -f ${WATCHLIST} ]; then
    DATE=$(cat ${REPORTS}/highrisk_screener_date.txt)
    DATE=$(echo "${DATE}" | sed s,/,_,g | sed s,':','_',g | sed s,' AM','_am',g | sed s,' PM','_pm',g | sed s,' ','_',g)
    fname=${OSAscreeners}/highrisk/watchlists/archive/highrisk_screener_${DATE}.txt
    cat /dev/null > ${fname}
    echo "# NAME:High Risk Screener Stocks $(cat ${REPORTS}/highrisk_screener_date.txt)" >> ${fname}
    echo "# PROC:NO" >> ${fname}
    cat ${WATCHLIST} | grep -Ev "^#" >> ${fname}
fi

# Create a new date file
if [ "${TZ}" == "UTC" ]; then
    date +"%m/%d/%Y %H%Mz" > ${REPORTS}/highrisk_screener_date.txt
else
    date +"%m/%d/%Y %I:%M %p"> ${REPORTS}/highrisk_screener_date.txt
fi

DATE=$(cat ${REPORTS}/highrisk_screener_date.txt)

cat /dev/null > ${WATCHLIST}
echo "# NAME:High Risk Screener Stocks $(cat ${REPORTS}/highrisk_screener_date.txt)" >> ${WATCHLIST}
echo "# PROC:YES" >> ${WATCHLIST}

echo "Running screener for high risk stocks"
# Newest overview table from either downloader (finvizfinance scrape or Finviz Elite export)
LASTFILE=$(ls -1t --color=none ${OSAmarket_data}/finviz{elite,finance}_overview_stock_table_*.csv 2>/dev/null | head -1)

# Create top 10 gainers and losers report files
${READER} --top10 --sortby=change --lower_price=10 --upper_volume=5M ${LASTFILE} > ${REPORTS}/high_risk_top10.csv
cp -pv ${REPORTS}/high_risk_top10.csv ${REPORTS}/archive/high_risk_top10.csv_$(date +%Y%m%d_%H%M%S).csv

${READER} --top10 --lower_price=10 --upper_volume=5M --html --html_title="OSA High Risk" --quote_link --html_date=" -- ${DATE}" ${LASTFILE} >> ${REPORTS}/high_risk_top10.html
cp -pv ${REPORTS}/high_risk_top10.html ${REPORTS}/archive/high_risk_top10_$(date +%Y%m%d_%H%M%S).html

echo "Building high risk watchlists"
cat ${REPORTS}/high_risk_top10.csv | awk -F, '{ print $1 }' | sort -k 1 -t, >> ${WATCHLIST}

exit 0
