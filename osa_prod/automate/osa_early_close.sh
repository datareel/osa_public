#!/bin/bash
#
# osa_early_close.sh - US market early closes (half days) for cron lines (cpp/bin/osa_calendar).
#   osa_early_close.sh early [YYYY-MM-DD]   exit 0 when the day closes early, else 1 (an error = 1: the twin line does not run)
#   osa_early_close.sh normal [YYYY-MM-DD]  exit 0 when the day closes at 16:00, else 1 (an error = 0: the normal line runs)
#   osa_early_close.sh show [YYYY-MM-DD] | list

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
cmd="${1:-show}"
day="${2:-$(date +%F)}"
BIN=${OSA_REPO}/cpp/bin/osa_calendar
case "$cmd" in
  early)  [ "$(${BIN} kind "$day" 2>/dev/null)" = early ] ;;
  normal) [ "$(${BIN} kind "$day" 2>/dev/null)" != early ] ;;
  show) ${BIN} show "$day" ;;
  list) ${BIN} list ;;
  *) echo "usage: osa_early_close.sh early|normal|show [YYYY-MM-DD] | list" >&2; exit 2 ;;
esac
