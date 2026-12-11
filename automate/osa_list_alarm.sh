#!/bin/bash
#
# osa_list_alarm.sh: warn when the session's SIP list or the Alpaca gainers scan is stale, or a SIP run crashed
# (python/osa_sip/osa_sip/list_alarm.py; 11/02 the screener crashed 09:18-10:51 unnoticed). Writes
# $OSAvar/osa_monitor/list_alarm.json and logs a WARN line each; exit 1 when stale. Reads files only.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

if [ -z "${TZ}" ]; then
    export TZ="America/New_York"
fi
if [ -z "${OSA_PUBLIC_REPO}" ]; then
    export OSA_PUBLIC_REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
fi
if [ ! -f ${OSA_PUBLIC_REPO}/bash/env/set_vars.sh ]; then
    echo "ERROR - Missing ENV cfg file: ${OSA_PUBLIC_REPO}/bash/env/set_vars.sh"
    exit 1
fi
source ${OSA_PUBLIC_REPO}/bash/env/set_vars.sh > /dev/null
export OSA_DATA=${OSAdata}
export OSAvar
cd ${OSA_PUBLIC_REPO}/python/osa_sip && exec python3 -m osa_sip.list_alarm "$@"
