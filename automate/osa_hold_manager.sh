#!/bin/bash
#
# osa_hold_manager.sh - the OSA TAM / FAM process manager (python/osa_hold/osa_hold/manager.py, the Python twin of
# osa_prod's cpp/bin/osa_hold_manager): every core of the model runs its full and follow runs on the schedule
# (automate/run_osa_tam_model.sh / run_osa_fam_model.sh), one at a time.
#
#   osa_hold_manager.sh --model tam|fam ensure | start [--foreground] | stop [--wait S] | status [--json]
#                                       | run [--core NAME] | follow [--core NAME] | pause | resume | drain | reload
#                                       | config | schedule | history [-n N]
#
# Cron: * * * * * ... osa_hold_manager.sh --model tam ensure (and fam); @reboot the same. The old TAM / FAM cron lines
# stay in the crontab, commented, as the fallback (docs/automation/osa_hold_manager.md). Config: DEV's own
# $OSA_DEV_DATA/etc/osa_hold_manager/<model>.json (hot reload: cores, schedule, catch-up windows, limits,
# early_closes; osa_hold_core.sh init / remove keep its cores list), never production's $OSAetc/... (12/04/2026). No
# DEV list (or "cores": []): no DEV hold cores, start / ensure print one INFO line and exit 0. SIP comes first: the
# runs are niced and never take over SIP's databases or traders.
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
if [ -z "${OSA_PUBLIC_REPO}" ]; then
    export OSA_PUBLIC_REPO=${OSA_REPO}
fi
source ${OSA_REPO}/bash/env/set_vars.sh > /dev/null
# the data flags (osa_data_flags.sh): who writes screeners fam
source ${OSA_REPO}/automate/osa_data_flags.sh
case " $* " in *" start "*|*" ensure "*) osa_data_gate osa_hold_manager write screeners fam || exit 0 ;; esac
export OSA_DATA=${OSAdata}
# the Gemini AI hold cores' agent key from EPDB (11/30/2026: "we need a gemini TAM and FAM core"; no plaintext key files on
# backup), osa_ai_keys.sh gemini. 12/11 D3: never exported, a private pipe to the manager (osa_ai_keys_exec); each agent
# run (osa_hold_trader.sh agent) gets only its agent's key, no other child any. Quiet when the record or drsecrets is
# absent.
source "${OSA_REPO}/automate/osa_ai_keys.sh" gemini
export PYTHONPATH=${OSA_REPO}/python/osa_hold:${OSA_REPO}/python/osa_sip${PYTHONPATH:+:${PYTHONPATH}}
osa_ai_keys_exec ${OSA_PYTHON:-python3} -m osa_hold.manager "$@"
