#!/bin/bash
#
# osa_hold_manager.sh - the OSA TAM / FAM process manager (cpp/bin/osa_hold_manager): every core of the model runs its
# full and follow runs on the schedule (automate/run_osa_tam_model.sh / run_osa_fam_model.sh), one at a time.
#
#   osa_hold_manager.sh --model tam|fam ensure | start [--foreground] | stop [--wait S] | status [--json]
#                                       | run [--core NAME] | follow [--core NAME] | pause | resume | reload
#                                       | config | schedule | history [-n N]
#
# Cron: * * * * * ... osa_hold_manager.sh --model tam ensure (and fam); @reboot the same. The old TAM / FAM cron lines
# stay in the crontab, commented, as the fallback. Config $OSAetc/osa_hold_manager/<model>.json (hot reload: cores,
# schedule, catch-up windows, limits). SIP comes first (11/18): the runs are niced and never take over SIP's
# databases or traders.
#
# NOTICE: Rules based estimate from public market data. It is not financial advice.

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
# the data flags (osa_data_flags.sh): who writes screeners fam
source ${OSA_REPO}/automate/osa_data_flags.sh
case " $* " in *" start "*|*" ensure "*) osa_data_gate osa_hold_manager write screeners fam || exit 0 ;; esac
export OSA_DATA=${OSAdata}
# the AI hold cores' agent keys from the encrypted secrets store (11/30/2026: the TAM and FAM AI cores; 12/10/2026: no
# plaintext key files, osa_ai_keys.sh). 12/11 D3: never exported, a private pipe to the program (osa_ai_keys_exec); each
# agent run (osa_hold_trader.sh agent) gets only its agent's key. Quiet when the record or drsecrets is absent.
source "${OSA_REPO}/automate/osa_ai_keys.sh"
BIN=${OSA_REPO}/cpp/bin/osa_hold_manager
if [ ! -x "${BIN}" ]; then
    echo "ERROR - ${BIN} is not built (cmake --build cpp/build --target osa_hold_manager)"
    exit 1
fi
osa_ai_keys_exec "${BIN}" "$@"     # the AI keys on a private pipe, never in its environment (D3)
