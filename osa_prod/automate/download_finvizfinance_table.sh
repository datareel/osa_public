#!/bin/bash
#
# download_finvizfinance_table.sh - one Finviz screener table into the market data folder, unless a table of that
# type is newer than MIN_HOURS (the legacy screeners' download; osa_public's script of the same name).
#
#   download_finvizfinance_table.sh [TABLE] [MIN_HOURS]     TABLE overview (default), valuation, financial,
#                                                            ownership, performance, technical; MIN_HOURS 4
#
# osa_public scrapes finviz.com with the finvizfinance Python package (get_finvizfinance_stock_table.py). osa_prod
# downloads the same table from the Finviz Elite export in C++ (cpp/bin/osa_fetch table, the twin of osa_public's
# get_finvizelite_stock_table.py: NASDAQ, NYSE, AMEX, average volume over 2M, US companies), written as
# $OSAmarket_data/finvizelite_<table>_stock_table_<YYYYmmdd_HHMMSS>_<epoch>.csv. A fresh table of either source counts
# (every SIP run saves its Finviz Elite tables there too). The token comes from the secrets database
# (osa_keys.sh finviz) unless FINVIZ_AUTH_TOKEN is already set.
#
# Exit codes: 0 a fresh table is there (downloaded or not needed), otherwise osa_fetch's (1 failed, 64 usage / no token).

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

mkdir -p ${OSAmarket_data}

TABLE="overview"
# Lower case, like the file names the download writes
if [ "${1}" != "" ]; then TABLE=$(echo "${1}" | tr '[:upper:]' '[:lower:]'); fi

MIN_HOURS=4
if [ "${2}" != "" ]; then MIN_HOURS=${2}; fi

echo "Downloading stock market data from the Finviz Elite ${TABLE} table"
echo 'Screen download parms = 2M or > volume, USA, AMEX, NASDAQ and NYSE'
echo "Checking last download times, minimum hours between downloads = ${MIN_HOURS}"

DOWNLOAD_NEW_DATA=1
RV=0

# Only downloads of this table count: a fresh overview table must not stop a technical download
files=$(ls -1rat --color=none ${OSAmarket_data}/finviz{elite,finance}_${TABLE}_stock_table_*.csv 2> /dev/null)
for f in ${files}; do
    fname=$(basename ${f})
    ftime=$(echo "${fname}" | awk -F_ '{ print $7 }' | sed s/'.csv'//g)
    [[ "${ftime}" =~ ^[0-9]+$ ]] || continue
    ctime=$(date +%s)
    diff_seconds=$((ctime - ftime))
    hours=$((diff_seconds / 3600))
    if [ ${hours} -le ${MIN_HOURS} ]; then
        DOWNLOAD_NEW_DATA=0
        break
    fi
done

if [ ${DOWNLOAD_NEW_DATA} -eq 0 ]; then
    echo "INFO - Last download was within the last ${MIN_HOURS} hours"
    echo "INFO - Will continue without new data download"
else
    if [ -z "${FINVIZ_AUTH_TOKEN:-}" ]; then
        source ${OSA_REPO}/automate/osa_keys.sh finviz    # FINVIZ_AUTH_TOKEN into the environment only
    fi
    ${OSA_REPO}/cpp/bin/osa_fetch table --table ${TABLE} --market-dir ${OSAmarket_data}
    RV=$?
fi

exit ${RV}
