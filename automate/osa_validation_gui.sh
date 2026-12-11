#!/bin/bash
#
# OSA SIP Day Trade Validation (Tk): today's picks scored live by session and every validated day, the SIP
# picks (model, 1000 shares a pick) against the SIP trader. The DEV port of production's C++ osa_validation. Read
# only; "Score today now" runs automate/osa_sip_session_scores.sh.
#
#   osa_validation_gui.sh [--data DIR] [--core NAME] [--side long|short] [--day YYYY-MM-DD] [--dump] [--smoke]
#
# NOTICE: Rules based automation from public market data. It is not financial advice.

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
exec ${OSA_VALIDATION_PYTHON:-python3} ${OSA_PYTHON_HOME}/osa_sip/osa_validation_app.py "$@"
