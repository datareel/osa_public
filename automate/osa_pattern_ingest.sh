#!/bin/bash
#
# osa_pattern_ingest.sh: the OSA pattern database (cpp/bin/osa_pattern_ingest, DataReel 7 OODB, kinds 20-23) from
# the pattern job's JSONL in $OSA_DATA/patterns, into $OSAvar/osa_patterns. Options go to osa_pattern_ingest
# (default --once). An automate/ wrapper so the cron line is an OSA line for osa_update.sh (its pause and its
# --crontab merge only own lines that run osa_public/automate/).
#   25 20 ... osa_patterns.sh / 40 20 ... osa_pattern_ingest.sh / 55 20 ... osa_patterns.sh study ...
#
# Reads only the pattern files; never places or changes an order.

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
[ $# -eq 0 ] && set -- --once
exec ${OSA_PUBLIC_REPO}/cpp/bin/osa_pattern_ingest --patterns ${OSAdata}/patterns --var ${OSAvar} "$@"
