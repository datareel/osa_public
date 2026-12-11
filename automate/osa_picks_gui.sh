#!/bin/bash
#
# OSA picks (Tk): every SIP list's picks with their technical ratings next to their headlines and links:
# each technical check, technical vs news points, the gate's verdict (listed / traded, or refused and why)
# and the SIP trader's latest technical refusal. Read only. Without news keys or a news database it shows
# the technical side with a "news not configured" note (docs/automation/osa_technical_gate.md).
#
#   osa_picks_gui.sh [--data-dir DIR]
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
exec ${OSA_PICKS_PYTHON:-python3} ${OSA_PYTHON_HOME}/osa_sip/osa_sip_picks.py "$@"
