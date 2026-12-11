#!/bin/bash
#
# osa_config_sync.sh - the manual config sync between the two cluster nodes (python/osa_sip/osa_sip/config_sync.py;
# osa_prod runs the C++ twin cpp/bin/osa_config_sync): the files in automate/osa_config_sync.manifest that neither
# the DRCM rsync nor the database replication copy.
#   osa_config_sync.sh [diff] [--from here|peer|workstation|aws] [--json] [--quiet]
#   osa_config_sync.sh sync [--from ...] [--only GLOB] [--run] [--force]     (dry run without --run)
# Only paths, sizes, md5s and times are printed or logged, never contents.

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
[ -f ${OSA_PUBLIC_REPO}/bash/env/set_vars.sh ] && source ${OSA_PUBLIC_REPO}/bash/env/set_vars.sh > /dev/null
export OSA_DATA=${OSAdata}
export OSAlogs OSAvar OSAetc
PYTHONPATH=${OSA_PYTHON_HOME:-${OSA_PUBLIC_REPO}/python}/osa_sip exec ${OSA_PYTHON:-python3} -m osa_sip.config_sync "$@"
