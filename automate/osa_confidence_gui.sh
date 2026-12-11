#!/bin/bash
#
# OSA SIP Confidence Model (Tk): the SIP confidence model (validated picks, confidence score, calibration by
# score band, patterns and plans) and today's session scores, live (re-read every 5 s). The DEV port of production's
# C++ osa_confidence. Read only; "Score sessions now" runs automate/osa_sip_session_scores.sh.
#
#   osa_confidence_gui.sh [--data DIR] [--core NAME] [--side long|short] [--osa-home DIR] [--dump] [--smoke]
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
exec ${OSA_CONFIDENCE_PYTHON:-python3} ${OSA_PYTHON_HOME}/osa_sip/osa_confidence_app.py "$@"
