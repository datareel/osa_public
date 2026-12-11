#!/bin/bash

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

if [ -z "${OSAdata}" ]; then 
    export OSAdata="${HOME}/osa_data"
fi

if [ -z "${OSAall_stocks}" ]; then
    export OSAall_stocks=${OSAdata}/all_stocks
fi

if [ -z "${OSAproc}" ]; then
    export OSAproc=${OSAdata}/proc
fi

if [ -z "${OSAlogs}" ]; then
    export OSAlogs=${OSAdata}/logs
fi

if [ -z "${OSAetc}" ]; then
    export OSAetc=${OSAdata}/etc
fi

if [ -z "${OSAvar}" ]; then
    export OSAvar=${OSAdata}/var
fi

# Data moved out of proc/ (install 2026-11-02n, "proc is for process states"): finished databases are in
# ${OSAdb}, caches and work files in ${OSAvar}. A moved folder is used once it exists, else its old proc/ place
# (until install_20261102n/migrate_paths.py copied it).
if [ -z "${OSAdb}" ]; then
    export OSAdb=${OSAdata}/db
fi

# Not exported, worked out again each time from this data root (a dev core's set_vars.sh gets its own)
if [ -d "${OSAvar}/stock_market_data" ] || [ ! -d "${OSAproc}/stock_market_data" ]; then
    OSAmarket_data=${OSAvar}/stock_market_data
else
    OSAmarket_data=${OSAproc}/stock_market_data
fi
if [ -d "${OSAvar}/osa_tam" ] || [ ! -d "${OSAproc}/osa_tam" ]; then
    OSAtam_work=${OSAvar}/osa_tam
else
    OSAtam_work=${OSAproc}/osa_tam
fi

mkdir -pv ${OSAall_stocks}
mkdir -pv ${OSAmarket_data}
mkdir -pv ${OSAlogs}
mkdir -pv ${OSAvar}
mkdir -pv ${OSAetc}

if [ -z "${OSAprofiles}" ]; then
    export OSAprofiles=${OSAdata}/profiles
fi

if [ -z "${OSAdefault_profile}" ]; then
    export OSAdefault_profile=openstock
fi

mkdir -pv ${OSAprofiles}/${OSAdefault_profile}/watchlists/archive
mkdir -pv ${OSAprofiles}/${OSAdefault_profile}/public/archive
mkdir -pv ${OSAprofiles}/${OSAdefault_profile}/reports/archive

if [ -z "${OSAscreeners}" ]; then
    export OSAscreeners=${OSAdata}/screeners
fi

if [ -z "${OSAdefault_screener}" ]; then
    export OSAdefault_screener=top10
fi

mkdir -pv ${OSAscreeners}
mkdir -pv ${OSAscreeners}/${OSAdefault_screener}
mkdir -pv ${OSAscreeners}/${OSAdefault_screener}/watchlists
mkdir -pv ${OSAscreeners}/${OSAdefault_screener}/public
mkdir -pv ${OSAscreeners}/${OSAdefault_screener}/reports

