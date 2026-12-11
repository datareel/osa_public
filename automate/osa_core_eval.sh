#!/bin/bash
#
# The resident evaluator of one SIP core, in Python (python/osa_sip/osa_sip/osa_core_eval.py; osa_prod's C++
# cpp/bin/osa_core_eval is its production twin). osa_core_engine.sh starts it per core; the arguments are the
# evaluator's own (--core NAME --follow | --once ..., --batch FILE, --defaults). It execs Python, so the process's
# command line names osa_sip.osa_core_eval (what osa_core_engine.sh, osa_update.sh and osa_ctl look for).

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

if [ -z "${OSA_PUBLIC_REPO}" ]; then
    export OSA_PUBLIC_REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
fi
cd "${OSA_PYTHON_HOME:-${OSA_PUBLIC_REPO}/python}/osa_sip" || exit 1
exec ${OSA_PYTHON:-python3} -m osa_sip.osa_core_eval "$@"
