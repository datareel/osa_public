#!/bin/bash
#
# osa_ctl.sh - one READ-ONLY look at the running OSA (cpp/bin/osa_ctl): stats [--core NAME | --all] [--json],
# params [--core NAME] [--diff] [--json], check [--json] [--no-keys], jobs [--json]. Nothing is written, signalled or
# called at a broker. Exit 0 fine, 1 a WARN / FAIL in check, 64 bad options.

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
export OSAvar OSAetc OSAproc OSAlogs
exec ${OSA_REPO}/cpp/bin/osa_ctl "$@"
