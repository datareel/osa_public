#!/bin/bash
#
# OSA TAM / FAM manual trades (Tk) - the owner's own buys and sells in a dev hold core's virtual account (the DEV twin
# of osa_prod's C++ osa_hold_manual_trade window).
#
#   osa_hold_manual_gui.sh [--model tam|fam] [--core NAME] [--ticker SYM]
#
# The window runs automate/osa_hold_manual.py (buy / sell / cancel / status / quote); the hold trader
# (osa_hold_trader.sh, broker/hold.py) places and manages the tickets on its passes. Virtual only: no broker key.
# Needs Tk (dnf install python3-tkinter).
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
export PYTHONPATH=${OSA_PYTHON_HOME}/osa_sip${PYTHONPATH:+:${PYTHONPATH}}
exec ${OSA_TRADER_PYTHON:-python3} -m osa_sip.hold_manual_gui "$@"
