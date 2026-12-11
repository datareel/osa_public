#!/bin/bash
#
# osa_list_alarm.sh - warn when the session's SIP list or the Alpaca gainers scan is stale, or a SIP run crashed
# (cpp/bin/osa_list_alarm). Writes $OSAvar/osa_monitor/list_alarm.json and a WARN line each; exit 1 when stale.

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
source ${OSA_REPO}/bash/env/set_vars.sh > /dev/null
export OSA_DATA=${OSAdata}
export OSAvar
exec ${OSA_REPO}/cpp/bin/osa_list_alarm "$@"
