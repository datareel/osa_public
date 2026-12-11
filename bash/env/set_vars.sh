#!/bin/bash

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

# Set the timezone
if [ -z "${TZ}" ]; then 
    export TZ="America/New_York"
fi

if [ -z "${OSAdata}" ]; then 
    export OSAdata="${HOME}/osa_data"
fi

if [ -z "${OSA_PUBLIC_REPO}" ]; then
    export OSA_PUBLIC_REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
fi

if [ -z "${OSA_BASH_HOME}" ]; then 
    export OSA_BASH_HOME=${OSA_PUBLIC_REPO}/bash
fi

if [ -z "${OSA_PYTHON_HOME}" ]; then 
    export OSA_PYTHON_HOME=${OSA_PUBLIC_REPO}/python
fi

if [ -z "${OSA_CPP_HOME}" ]; then 
    export OSA_CPP_HOME=${OSA_PUBLIC_REPO}/cpp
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

if [ -z "${OSAprofiles}" ]; then
    export OSAprofiles=${OSAdata}/profiles
fi

if [ -z "${OSAdefault_profile}" ]; then
    export OSAdefault_profile=openstock
fi

if [ -z "${OSAscreeners}" ]; then
    export OSAscreeners=${OSAdata}/screeners
fi

if [ -z "${OSAdefault_screener}" ]; then
    export OSAdefault_screener=top10
fi

source ${OSA_BASH_HOME}/env/make_osa_dirs.sh

