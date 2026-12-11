#!/bin/bash
#
# osa_param_check.sh - is a settings change HOT (picked up at the next cycle) or does it need a RESTART?
#   osa_param_check.sh --core NAME | --all [--file SETTINGS.json] [--key K --value V] [--confirm [--timeout S]]
#   osa_param_check.sh table                   the audit table: every parameter source, who reads it, when
#   osa_param_check.sh classify --core NAME FILE...   core-only / inert / shared
#   osa_param_check.sh stale                   long-running processes running a binary rebuilt since they started
#   osa_param_check.sh settings-check FILE [KEY=VALUE ...]   the file parses, has only trade setting keys and these
#                                              values (osa_ctl settings-check, the preflight's rows; exit 0)
# cpp/bin/osa_param_check (cpp/osa_ops/osa_param_check.cpp, the C++ twin of osa_public's osa_param_check.sh /
# python/osa_sip/osa_sip/hot_reload.py). A proposed --key/--value is validated with the reader's own loader and
# classified; without it, the pending edits (a file changed since the running processes last loaded it) and the
# processes holding an old binary are. The last line is exactly "RESTART NEEDED: none" | "RESTART NEEDED: core
# <name>[,<name>]" | "RESTART NEEDED: full". Read-only: it never edits a settings file.
# Exit: 0 none, 1 an invalid value, 2 core restart, 3 full restart, 4 --confirm not confirmed, 64 bad options.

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
if [ ! -f ${OSA_REPO}/bash/env/set_vars.sh ]; then
    echo "ERROR - Missing ENV cfg file: ${OSA_REPO}/bash/env/set_vars.sh"
    exit 1
fi
source ${OSA_REPO}/bash/env/set_vars.sh > /dev/null
export OSA_DATA=${OSAdata}
export OSAvar OSAetc OSAproc OSAlogs
case "$1" in
    settings-check) exec ${OSA_REPO}/cpp/bin/osa_ctl "$@" ;;
    table|classify|stale|check) ;;
    -h|--help|"") sed -n "2,/^$/s/^# \{0,1\}//p" "$0"; exit 0 ;;
    *) set -- check "$@" ;;
esac
exec ${OSA_REPO}/cpp/bin/osa_param_check "$@"
