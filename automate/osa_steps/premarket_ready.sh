#!/bin/bash
#
# premarket_ready - the read-only premarket readiness preflight (automate/osa_premarket_ready.sh) as a step.
# STEP_ABOUT=read-only premarket readiness (19 checks, result in proc/admin/premarket_ready.*); --remedy: a dead manager's ensure once
# STEP_LATE_OK=20
# STEP_TIMEOUT=900
#
#   premarket_ready.sh [--dry-run] [--remedy] [osa_premarket_ready.sh options]
# Queue it at 22:00, 02:30 (--remedy) and 03:30:
#   osa_scheduled_steps.sh add --at "YYYY-MM-DD 22:00" --step premarket_ready
#   osa_scheduled_steps.sh add --at "YYYY-MM-DD 02:30" --step premarket_ready --args "--remedy"
#   osa_scheduled_steps.sh add --at "YYYY-MM-DD 03:30" --step premarket_ready
# --record is refused (an install step, not a check); --dry-run makes --remedy only show what it would run.
# Exit: 0 no FAIL, 1 a FAIL, 64 a refused option.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

source "$(dirname "$0")/_lib.sh"
ARGS=()
for a in "$@"; do
    case "${a}" in
        --dry-run) DRY_RUN=1; ARGS+=(--dry-run) ;;
        --record) echo "REFUSED - --record: run osa_premarket_ready.sh --record by hand after an install"; exit 64 ;;
        *) ARGS+=("${a}") ;;
    esac
done
READY=${OSA_STEPS_READY:-${OSA_PUBLIC_REPO}/automate/osa_premarket_ready.sh}
say "run: osa_premarket_ready.sh ${ARGS[*]}"
OUT=$("${READY}" "${ARGS[@]}" 2>&1)
RC=$?
printf '%s\n' "${OUT}"
while IFS= read -r line; do
    case "${line}" in
        FAIL*) SUMMARY+=("${line}"); STEP_FAILS=$((STEP_FAILS + 1)) ;;
        WARN*|remedy:*|==*) SUMMARY+=("${line}") ;;
    esac
done <<< "${OUT}"
[ ${RC} -ne 0 ] && [ ${STEP_FAILS} -eq 0 ] && STEP_FAILS=1
steps_write_summary > /dev/null
exit ${RC}
