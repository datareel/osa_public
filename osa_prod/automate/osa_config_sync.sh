#!/bin/bash
#
# osa_config_sync.sh - the manual config sync between the two cluster nodes (cpp/bin/osa_config_sync, the C++ version
# of osa_public's osa_config_sync.sh / config_sync.py): the files in automate/osa_config_sync.manifest that neither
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
if [ -z "${OSA_REPO}" ]; then
    export OSA_REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
fi
[ -f ${OSA_REPO}/bash/env/set_vars.sh ] && source ${OSA_REPO}/bash/env/set_vars.sh > /dev/null
exec ${OSA_REPO}/cpp/bin/osa_config_sync "$@"
