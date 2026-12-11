#!/bin/bash
#
# osa_param_check.sh - is a settings change HOT (picked up at the next cycle) or does it need a RESTART?
#   osa_param_check.sh --core NAME | --all [--file SETTINGS.json] [--key K --value V] [--confirm [--timeout S]]
#   osa_param_check.sh table                   the audit table: every parameter source, who reads it, when
#   osa_param_check.sh classify --core NAME FILE...   core-only / inert / shared (osa_update.sh core-update --pull)
#   osa_param_check.sh stale                   long-running processes holding old code, by core
#   osa_param_check.sh settings-check FILE [KEY=VALUE ...]   the file parses, has only trade setting keys and these
#                                              values (osa_ctl.sh settings-check, the preflight's rows; exit 0)
# A proposed --key/--value is validated (TradeSettings + the settings catalog) and classified; without it, the
# pending edits (a file changed since the running processes last loaded it) and the code pulled since each
# long-running process started are. The last line is exactly "RESTART NEEDED: none" | "RESTART NEEDED: core
# <name>[,<name>]" | "RESTART NEEDED: full". Read-only: it never edits a settings file.
# Exit: 0 none, 1 an invalid value, 2 core restart, 3 full restart, 4 --confirm not confirmed, 64 bad options.
# See python/osa_sip/osa_sip/hot_reload.py and docs/automation/osa_hot_update.md.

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
case "$1" in
    settings-check) PYTHONPATH=${OSA_PYTHON_HOME}/osa_sip exec ${OSA_PYTHON:-python3} -m osa_sip.osa_ctl "$@" ;;
    table|classify|stale|check) ;;
    -h|--help|"") sed -n "2,/^$/s/^# \{0,1\}//p" "$0"; exit 0 ;;
    *) set -- check "$@" ;;
esac
PYTHONPATH=${OSA_PYTHON_HOME}/osa_sip exec ${OSA_PYTHON:-python3} -m osa_sip.hot_reload "$@"
