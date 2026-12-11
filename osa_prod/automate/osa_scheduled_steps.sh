#!/bin/bash
#
# osa_scheduled_steps.sh - one-shot OSA operations steps (cpp/bin/osa_scheduled_steps): add / list / cancel / status /
# steps, and run (cron, every minute: the due steps of $OSAetc/osa_steps/steps.json, each automate/osa_steps/<step>.sh).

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
export OSAetc OSAvar OSAlogs
if [ "$1" == "run" ]; then     # the DRCM node gate: on a node it refuses (the standby) nothing runs, nothing is marked
    GATE=${DRTRADE_GATE:-${OSA_REPO}/automate/drtrade_node_gate.sh}
    if [ ! -x "${GATE}" ] && [ -e "${OSA_DRCM_CLUSTER_INFO:-/etc/drcm/my_cluster_conf/my_cluster_info.sh}" ]; then
        echo "$(date '+%F %T') node gate ${GATE} missing on a DRCM node: no step runs (fails closed), nothing marked"
        exit 0
    fi
    if [ -x "${GATE}" ] && ! timeout 30 "${GATE}" osa_scheduled_steps.sh < /dev/null > /dev/null 2>&1; then
        echo "$(date '+%F %T') node gate refused (${GATE}): no step runs on this node, nothing marked"
        exit 0
    fi
fi
[ "$1" == "run" ] || exec ${OSA_REPO}/cpp/bin/osa_scheduled_steps "$@"
${OSA_REPO}/cpp/bin/osa_scheduled_steps "$@"
RC=$?
# 11/23 alerts (automate/osa_alert.sh; OSA_STEPS_ALERTS=off: none): every step that ends "failed" or "missed" alerts
# once (by id; $OSAvar/osa_alerts/steps_alerted.txt). The first run seeds the list with the steps already there.
[ "${OSA_STEPS_ALERTS}" == "off" ] && exit ${RC}
Q=${OSA_STEPS_DIR:-${OSAetc}/osa_steps}/steps.json
AST=${OSA_ALERT_STATE:-${OSAvar}/osa_alerts}; mkdir -p ${AST}
SEEN=${AST}/steps_alerted.txt
ALERT=${OSA_STEPS_ALERT_CMD:-${OSA_REPO}/automate/osa_alert.sh}
[ -f "${Q}" ] || exit ${RC}
BAD=$(jq -r '.steps[]? | select(.status == "failed" or .status == "missed")
             | [(.id | tostring), (.step // "?"), .status, (.time // "?"), (.reason // "" | tostring)] | @tsv' "${Q}" 2> /dev/null)
if [ ! -f "${SEEN}" ]; then
    printf '%s\n' "${BAD}" | awk -F'\t' 'NF {print $1}' > "${SEEN}"
    exit ${RC}
fi
printf '%s\n' "${BAD}" | while IFS=$'\t' read -r id step st at why; do
    [ -n "${id}" ] || continue
    grep -qx "${id}" "${SEEN}" && continue
    { echo "Scheduled step ${id} ${step} ${st} (due ${at} ET): ${why}"
      echo; echo "Result log: ${OSA_STEPS_DIR:-${OSAetc}/osa_steps}/results/${id}.log (last lines):"
      tail -n 20 "${OSA_STEPS_DIR:-${OSAetc}/osa_steps}/results/${id}.log" 2> /dev/null; } \
        | ${ALERT} event step_${id} "scheduled step ${step} ${st^^}" > /dev/null 2>&1
    [ $? -ne 1 ] && echo "${id}" >> "${SEEN}"
done
exit ${RC}
