#!/bin/bash
#
# osa_scheduled_steps.sh - one-shot OSA operations steps, run by the system crontab (never by a chat session's
# in-memory scheduler: on 11/11 an approved 03:30 paper resume was lost when a session restarted).
#
#   osa_scheduled_steps.sh add --at "YYYY-MM-DD HH:MM" --step NAME [--args "..."] [--note TEXT] [--late-ok MIN]
#                              [--timeout SEC] [--by NAME] [--dry-run]
#   osa_scheduled_steps.sh list [--all] [--json]
#   osa_scheduled_steps.sh cancel ID
#   osa_scheduled_steps.sh status [--json]
#   osa_scheduled_steps.sh steps                      the step library (automate/osa_steps/*.sh)
#   osa_scheduled_steps.sh run [--dry-run]            cron, every minute: runs each due step once
#
# Times are US Eastern. A step runs once (never re-run after a failure); a step not started within 10 minutes
# (+ its late_ok) of its time is marked missed and NOT run late. The queue is durable: $OSAetc/osa_steps/steps.json
# (results in $OSAetc/osa_steps/results/<id>.json|.log); the locks are in $OSAvar/osa_steps.
# 'run' asks the DRCM node gate (DRTRADE_GATE, as the cron lines do): on a node it refuses nothing runs.
# See python/osa_sip/osa_sip/scheduled_steps.py and docs/automation/osa_scheduled_steps.md.
#
# Cron (OSA block of automate/osa_models_prod2.crontab):
#   * * * * *  ${DRTRADE_GATE:-~/git/osa_public/automate/drtrade_node_gate.sh} osa_scheduled_steps.sh || exit 0; ~/git/osa_public/automate/osa_scheduled_steps.sh run &> ~/osa_data/logs/osa_scheduled_steps_cron.log
#
# Exit codes: 0 ok, 1 refused / a step failed or was missed, 64 bad options.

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
export OSAetc OSAvar OSAlogs

case "$1" in
    -h|--help|"") sed -n '2,/^# Exit codes/s/^# \{0,1\}//p' "$0"; exit 0 ;;
esac

if [ "$1" == "run" ]; then
    GATE=${DRTRADE_GATE:-${OSA_PUBLIC_REPO}/automate/drtrade_node_gate.sh}
    if [ ! -x "${GATE}" ] && [ -e "${OSA_DRCM_CLUSTER_INFO:-/etc/drcm/my_cluster_conf/my_cluster_info.sh}" ]; then
        echo "$(date '+%F %T') node gate ${GATE} missing on a DRCM node: no step runs (fails closed), nothing marked"
        exit 0
    fi
    if [ -x "${GATE}" ] && ! timeout 30 "${GATE}" osa_scheduled_steps.sh < /dev/null > /dev/null 2>&1; then
        echo "$(date '+%F %T') node gate refused (${GATE}): no step runs on this node, nothing marked"
        exit 0
    fi
fi

PYTHONPATH=${OSA_PYTHON_HOME}/osa_sip exec ${OSA_MANAGER_PYTHON:-python3} -m osa_sip.scheduled_steps "$@"
