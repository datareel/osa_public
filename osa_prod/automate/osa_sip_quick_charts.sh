#!/bin/bash
#
# osa_sip_quick_charts.sh - the 5 minute pick chart refresh between full SIP runs (cpp/bin/osa_sip_run --quick-charts),
# then the charts upload. Yields to the SIP manager: nothing while the SIP manager says a run is in progress or when one ended under
# 2 minutes ago, or with OSA_SIP_QUICK_CHARTS=off. Exit 0 drawn and uploaded (or skipped), 1 failed, 3 no rows / bars.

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
unset OSA_CORE OSA_CORE_MAIN_DATA
mkdir -p ${OSAlogs}
[ "${OSA_SIP_QUICK_CHARTS:-on}" = off ] && { echo "quick charts off"; exit 0; }
BIN=${OSA_REPO}/cpp/bin/osa_sip_run
TS=$(date +"%m/%d/%Y %I:%M:%S %p")
# the SIP manager's status: a run in progress (its "Run:" line is not "none")
if ${OSA_REPO}/cpp/bin/osa_sip_manager status 2>/dev/null | grep -E '^Run:' | grep -vq 'none'; then
    echo "$TS skipped: a full SIP run is in progress"; exit 0
fi
LAST=$(tail -1 ${OSAvar}/osa_sip_manager/history.jsonl 2>/dev/null | grep -o "\"end\": [0-9.]*" | grep -o "[0-9]*" | head -1)
if [ -n "${LAST}" ] && [ $(( $(date +%s) - LAST )) -lt 120 ]; then echo "$TS skipped: a full SIP run just finished"; exit 0; fi
out=$($BIN --quick-charts --data "$OSAdata" 2>&1); rc=$?
echo "$TS $out (rc $rc)"
[ $rc = 0 ] || exit $rc
if [ "${OSA_UPLOAD:-1}" != 0 ]; then
  source ${OSA_REPO}/automate/osa_upload.sh
  osa_upload $OSAdata/screeners/sip/reports/charts screeners/sip/reports --exclude=archive || { echo "$TS upload failed"; exit 1; }
fi
exit 0
