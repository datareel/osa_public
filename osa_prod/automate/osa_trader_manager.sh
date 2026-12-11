#!/bin/bash
#
# osa_trader_manager.sh - the SIP trader's process manager (C++, cpp/bin/osa_sip_trader_manager) for one mode: a cycle
# every 5 minutes 4:00-19:50 and on a new SIP list, fast passes while something is held or working, the scheduled
# flattens (15:55, 19:50), the overnight passes; each command is automate/osa_trader.sh (the C++ trader). One manager
# per mode (its lock, heartbeat and state in $OSAvar/osa_sip_trader_manager/<mode>, the same files as osa_public's).
#
#   osa_trader_manager.sh --mode paper ensure        (cron, every minute: start it when it is not running)
#   osa_trader_manager.sh --mode paper start|stop|status [--json]|reload
#
# Every core: --core NAME / OSA_CORE runs a production candidate's manager on its cores/<name> root (--mode virtual, or
# paper with its own account; never live). The production paper manager starts the candidates' virtual managers;
# a candidate with cores/<name>/var/managers.cpp gets this C++ manager + trader, the others osa_public's Python ones.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

if [ -z "${TZ}" ]; then
    export TZ="America/New_York"
fi
if [ -z "${OSA_REPO}" ]; then
    export OSA_REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
fi
source ${OSA_REPO}/bash/env/set_vars.sh > /dev/null
# the data flags (osa_data_flags.sh): who writes trading
source ${OSA_REPO}/automate/osa_data_flags.sh
case " $* " in *" start "*|*" ensure "*) osa_data_gate osa_trader_manager write trading || exit 0 ;; esac
export OSA_DATA=${OSAdata}
# the AI dev cores' agent keys from the encrypted secrets store, as osa_sip_manager.sh (12/10/2026: no plaintext key
# files, osa_ai_keys.sh): the key gate of the dev core trader managers it starts. 12/11 D3: never exported, a private
# pipe to the program (osa_ai_keys_exec), only an AI dev core's own manager gets its agent's key
source "${OSA_REPO}/automate/osa_ai_keys.sh"
BIN=${OSA_REPO}/cpp/bin/osa_sip_trader_manager
if [ ! -x "${BIN}" ]; then
    echo "ERROR - ${BIN} is not built (cmake --build cpp/build --target osa_sip_trader_manager)"
    exit 1
fi
osa_ai_keys_exec "${BIN}" "$@"     # the AI keys on a private pipe, never in its environment (D3)
