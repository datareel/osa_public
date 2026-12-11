#!/bin/bash

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

# Get the BASH ENV when running from cron
source ${HOME}/.bashrc

# Set the timezone for this screener
if [ -z "${TZ}" ]; then 
    export TZ="America/New_York"
fi

# Set the location to the open stock code repo 
if [ -z "${OSA_PUBLIC_REPO}" ]; then
    export OSA_PUBLIC_REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
fi

if [ ! -f ${OSA_PUBLIC_REPO}/bash/env/set_vars.sh ]; then
    echo "ERROR - Missing ENV cfg file: ${OSA_PUBLIC_REPO}/bash/env/set_vars.sh"
    exit 1
fi

source ${OSA_PUBLIC_REPO}/bash/env/set_vars.sh

mkdir -pv ${OSAscreeners}/highrisk/watchlists/archive
mkdir -pv ${OSAscreeners}/highrisk/reports/archive
mkdir -pv ${OSAscreeners}/highrisk/public/archive

WATCHLIST=${OSAscreeners}/highrisk/watchlists/high_risk_top10_screener.txt
REPORTS=${OSAscreeners}/highrisk/reports
PUBLIC=${OSAscreeners}/highrisk/public

TABLE="overview"
MIN_HOURS=4
${OSA_PUBLIC_REPO}/automate/download_finvizfinance_table.sh ${TABLE} ${MIN_HOURS}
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
${OSA_PYTHON_HOME}/legacy_readers/read_finviz_stocks_list.py --top10 --sortby=change --lower_price=10 --upper_volume=5M ${LASTFILE} > ${REPORTS}/high_risk_top10.csv
cp -pv ${REPORTS}/high_risk_top10.csv ${REPORTS}/archive/high_risk_top10.csv_$(date +%Y%m%d_%H%M%S).csv

${OSA_PYTHON_HOME}/legacy_readers/read_finviz_stocks_list.py --top10 --lower_price=10 --upper_volume=5M --html --html_title="OSA High Risk" --quote_link --html_date=" -- ${DATE}" ${LASTFILE} >> ${REPORTS}/high_risk_top10.html
cp -pv ${REPORTS}/high_risk_top10.html ${REPORTS}/archive/high_risk_top10_$(date +%Y%m%d_%H%M%S).html

echo "Building high risk watchlists"
cat ${REPORTS}/high_risk_top10.csv | awk -F, '{ print $1 }' | sort -k 1 -t, >> ${WATCHLIST}

# TODO: left off here
exit 0

echo "Running daily technical analysis for post analysis daily watchlist"
cd ${OSA_BASH_HOME}/post_analysis
./technical_analysis.sh -s 2 -W ${WATCHLIST}

find ${OPEN_STOCK_DATA_DIR}/all_stocks -type f -name "*stock_SAR_file*.txt" -print | xargs grep sar_csv1 | awk -F: '{ print $3 }' | grep "${DATE}" | sort -k4 -rn -t, > ${REPORTS}/sar_report.csv
cp -pv ${REPORTS}/sar_report.csv ${REPORTS}/archive/sar_report_$(date +%Y%m%d_%H%M%S).csv

find ${OPEN_STOCK_DATA_DIR}/all_stocks -type f -name "*stock_MACD_data_file*.txt" -print | xargs grep macd_csv1 | awk -F: '{ print $3 }' | grep "${DATE}" | sort -k4 -rn -t, > ${REPORTS}/macd_report.csv
cp -pv ${REPORTS}/macd_report.csv ${REPORTS}/archive/macd_report_$(date +%Y%m%d_%H%M%S).csv

cat /dev/null > ${REPORTS}/sar_macd_combined_report.txt

while read line; do
    echo "sar_csv1:${line}" >> ${REPORTS}/sar_macd_combined_report.txt
done < ${REPORTS}/sar_report.csv

while read line; do
    echo "macd_csv1:${line}" >> ${REPORTS}/sar_macd_combined_report.txt
done < ${REPORTS}/macd_report.csv

# Add SAR and MACD all buy and sells to the daily report
${OSA_PYTHON_HOME}/legacy_readers/read_sar_macd_data.py --html --html_title="SAR and MACD Descending All Buy to All Sell Signals" --html_date=" -- ${DATE}" --quote_link --sortby=buy ${REPORTS}/sar_macd_combined_report.txt >> ${REPORTS}/daily_report.html

cp -pv ${REPORTS}/sar_macd_combined_report.txt ${REPORTS}/archive/sar_macd_combined_report_$(date +%Y%m%d_%H%M%S).csv

cat ${OPEN_STOCK_DIR}/html/default_footer.html >> ${REPORTS}/daily_report.html
cp -pv ${REPORTS}/daily_report.html ${REPORTS}/archive/daily_report_$(date +%Y%m%d_%H%M%S).html

echo "Daily post analysis tasks complete"
exit 0
