#!/bin/bash
#
# osa_ctl.sh - one READ-ONLY look at the running OSA: stats, params, check, jobs (--json for each), settings-check.
#   osa_ctl.sh stats [--core NAME | --all] [--json]     osa_ctl.sh params [--core NAME] [--diff] [--json]
#   osa_ctl.sh check [--json] [--no-keys]               osa_ctl.sh jobs [--json]
#   osa_ctl.sh settings-check FILE [KEY=VALUE ...]      the preflight's trade settings rows (LEVEL<TAB>detail)
#   osa_ctl.sh settings-migrate FILE --dry-run|--run      rename the old quota keys in one settings file
# Never takes a lock, writes a file, signals a process or calls a broker: safe during market hours (the one
# exception: settings-migrate --run rewrites the one FILE it is given, keeping FILE.bak_before_settings_migrate).
# See python/osa_sip/osa_sip/osa_ctl.py and docs/automation/osa_hot_update.md.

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

PYTHONPATH=${OSA_PYTHON_HOME}/osa_sip exec ${OSA_PYTHON:-python3} -m osa_sip.osa_ctl "$@"
