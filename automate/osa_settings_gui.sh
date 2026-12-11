#!/bin/bash
#
# OSA settings - the GUI for every SIP process manager and SIP trader setting.
#
#   osa_settings_gui.sh                    open the settings window (every tab)
#   osa_settings_gui.sh gui --window sip     SIP Settings (the SIP process manager)
#   osa_settings_gui.sh gui --window trader  SIP Trader Settings (paper and live)
#   osa_settings_gui.sh gui --window api     SIP Trader API Settings (one tab per broker API: Webull)
#   osa_settings_gui.sh show               every setting, its value and where it comes from
#   osa_settings_gui.sh check              what the programs would refuse or warn about
#   osa_settings_gui.sh impact             what the settings do, in numbers
#   osa_settings_gui.sh history            recorded changes (newest first)
#   osa_settings_gui.sh restore ID before|after -m "why"
#
# The window edits two files, the same ones the programs read:
#   $OSAdata/trading/trade_settings.json        the SIP trader (read at the start of every cycle)
#   $OSAetc/osa_sip_manager/config.json         the SIP process manager (else the old $OSAvar one) (read at start and on reload)
# Every save checks the settings the way the programs do, backs up the old file and records the change
# (who, when, why, each value before and after) under $OSAdata/db/settings (was $OSAvar/osa_settings), so any earlier version can
# be restored from the Change history tab or `restore`.
#
# Needs Tk (dnf install python3-tkinter) for the window; the other commands do not.
# Optional: OSA_SETTINGS_PYTHON (default python3), OSA_SETTINGS_DIR (the change history folder).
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

exec ${OSA_SETTINGS_PYTHON:-python3} ${OSA_PYTHON_HOME}/osa_sip/osa_sip_settings.py "$@"
