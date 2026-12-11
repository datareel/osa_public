#!/bin/bash
#
# OSA Regression Models (Tk): the SIP model and the SIP trader regressions - each model's fit age and host, the
# corrections per session over time, the SIP picks' predicted score against their result, the sessions, findings
# and features - and the Regressions panel of the owner's overrides (apply, off per session, strength, freeze),
# each confirmed, written to db/regression/<model>/human.json (regression/human.py reads it). The DEV port of
# PROD's cpp/osa_regression; --dump prints the shown models and overrides as text.
#
#   osa_regression_gui.sh [--data=DIR] [--core=NAME] [--mode=paper|live|virtual] [--api=webull] [--dump] [--smoke]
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
exec ${OSA_REGRESSION_PYTHON:-python3} ${OSA_PYTHON_HOME}/osa_sip/osa_regression_app.py "$@"
