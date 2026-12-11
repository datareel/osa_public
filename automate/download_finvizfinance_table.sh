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

mkdir -pv ${OSAmarket_data}

TABLE="overview"
# Lower case, like the file names the download script writes
if [ "${1}" != "" ]; then TABLE=$(echo "${1}" | tr '[:upper:]' '[:lower:]'); fi

MIN_HOURS=4
if [ "${2}" != "" ]; then MIN_HOURS=${2}; fi

echo "Downloading stock market data from finvizfinance ${TABLE} table"
echo 'Screen download parms = 2M or > volume, USA, AMEX, NASDAQ and NYSE'
echo "Checking last download times, minimum hours between downloads = ${MIN_HOURS}"

DOWNLOAD_NEW_DATA=1
RV=0

# Only downloads of this table count: a fresh overview table must not stop a technical download
files=$(ls -1rat --color=none ${OSAmarket_data}/finvizfinance_${TABLE}_stock_table_*.csv 2> /dev/null)
for f in ${files}; do
    fname=$(basename ${f})
    ftime=$(echo "${fname}" | awk -F_ '{ print $7 }' | sed s/'.csv'//g)
    ctime=$(date +%s)
    diff_seconds=$((ctime - ftime))
    hours=$((diff_seconds / 3600))
    ## echo "$fname downloaded $hours hours ago"
    if [ ${hours} -le ${MIN_HOURS} ]; then
	DOWNLOAD_NEW_DATA=0
	break
    fi
done

if [ ${DOWNLOAD_NEW_DATA} -eq 0 ]; then
    echo "INFO - Last download was within the last ${MIN_HOURS} hours"
    echo "INFO - Will continue without new data download"
else
    ${OSA_PYTHON_HOME}/get_market_data/finvizfinance/get_finvizfinance_stock_table.py --path ${OSAmarket_data} --table ${TABLE}
    RV=$?
fi

exit ${RV}
