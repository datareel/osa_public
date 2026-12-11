#!/bin/bash
#
# report - run one named READ-ONLY report and keep its output in the step's log.
# STEP_ABOUT=a named read-only report (osa_ctl check/stats/jobs, param check, process check, trader status/check)
# STEP_LATE_OK=30
# STEP_TIMEOUT=600
#
#   report.sh [--dry-run] NAME [ARGS...]
#     ctl-check | ctl-stats | ctl-jobs   automate/osa_ctl.sh check | stats --all | jobs
#     param-check                        automate/osa_param_check.sh --all
#     process-check                      automate/osa_sip_process_check.sh --quiet (its own report files, no upload)
#     trader-status | trader-check       automate/osa_trader.sh status | check --mode paper
#     steps-status                       automate/osa_scheduled_steps.sh status
# ARGS are passed on; --upload, --apply, --confirm, --force and --install are refused (a report never changes anything).
# Exit: the report's own exit code; 64 unknown report or a refused option.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

source "$(dirname "$0")/_lib.sh"
[ "$1" == "--dry-run" ] && { DRY_RUN=1; shift; }
NAME=$1; shift
for a in "$@"; do
    case "${a}" in --upload|--apply|--confirm|--force|--install|--dry-run=*) echo "REFUSED - ${a}: a report is read-only"; exit 64 ;; esac
done
A=${OSA_PUBLIC_REPO}/automate
case "${NAME}" in
    ctl-check)      CMD=("${OSA_CTL}" check) ;;
    ctl-stats)      CMD=("${OSA_CTL}" stats --all) ;;
    ctl-jobs)       CMD=("${OSA_CTL}" jobs) ;;
    param-check)    CMD=("${A}/osa_param_check.sh" --all) ;;
    process-check)  CMD=("${A}/osa_sip_process_check.sh" --quiet) ;;
    trader-status)  CMD=("${TRADER}" status --mode paper) ;;
    trader-check)   CMD=("${TRADER}" check --mode paper) ;;
    steps-status)   CMD=("${A}/osa_scheduled_steps.sh" status) ;;
    -h|--help|"")   sed -n '2,/^# Exit:/s/^# \{0,1\}//p' "$0"; exit 0 ;;
    *) echo "unknown report ${NAME} (see --help)"; exit 64 ;;
esac
say "report ${NAME}: ${CMD[*]} $*"
if [ ${DRY_RUN} -eq 1 ]; then say "DRY RUN - would run it"; exit 0; fi
"${CMD[@]}" "$@"
RC=$?
say "report ${NAME} rc ${RC}"
exit ${RC}
