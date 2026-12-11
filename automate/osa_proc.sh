#!/bin/bash
#
# osa_proc.sh - what is running and what may run (python/osa_sip/osa_sip/osa_proc.py, DEV's twin of osa_prod's
# cpp/bin/osa_proc): status [--json] | may JOB | ask JOB [--wait SEC] | role, with [--repo REPO] [--data DIR].
# `ask` writes a request the production SIP manager answers ($OSAvar/osa_proc/requests -> answers); with no SIP
# manager (or no answer in --wait seconds) the same rules answer here. Exit 0 ALLOW / status, 2 WAIT, 3 DENY, 64 usage.
# DEV jobs ask through osa_data_gate (automate/osa_data_flags.sh) before a download, heavy work or a database write.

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
# the system python3, not ${OSA_PYTHON} (the model's interpreter, which tests replace with a fake that records a run)
PYTHONPATH=${OSA_PUBLIC_REPO}/python/osa_sip exec ${OSA_PROC_PYTHON:-python3} -m osa_sip.osa_proc "$@"
