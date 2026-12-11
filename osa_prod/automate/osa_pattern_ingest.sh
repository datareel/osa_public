#!/bin/bash
#
# osa_pattern_ingest.sh: the OSA pattern database (cpp/bin/osa_pattern_ingest, DataReel 7.5 OODB, kinds 20-23) from
# the pattern job's JSONL in $OSA_DATA/patterns, into $OSAvar/osa_patterns, published to db/patterns, and its
# gxObjRepl replication root db/objrepl/patterns (when flags/replicate lists db/patterns and its objrepl.conf names the
# copy). Options go to osa_pattern_ingest (default --once). Moved from osa_public 11/19/2026; the pattern job
# (automate/osa_patterns.sh: cpp/bin/osa_patterns_collect + osa_pattern_study) is C++ too.
#   40 20 * * mon-fri ... osa_prod/automate/osa_pattern_ingest.sh
#
# Reads only the pattern files; never places or changes an order.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

if [ -z "${TZ}" ]; then export TZ="America/New_York"; fi
if [ -z "${OSA_REPO}" ]; then export OSA_REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd); fi
source ${OSA_REPO}/bash/env/set_vars.sh > /dev/null
export OSA_DATA=${OSA_DATA:-${OSAdata}}
BIN=${OSA_REPO}/cpp/bin/osa_pattern_ingest
[ -x "${BIN}" ] || { echo "ERROR - ${BIN} is not built (cmake --build cpp/build --target osa_pattern_ingest)"; exit 1; }
[ $# -eq 0 ] && set -- --once
exec nice -n 10 "${BIN}" --patterns ${OSA_DATA}/patterns --var ${OSAvar} "$@"
