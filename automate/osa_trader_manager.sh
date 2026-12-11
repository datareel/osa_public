#!/bin/bash
#
# osa_trader_manager.sh (PROD's name; osa_sip_trader_manager.sh before 11/21, that old name still runs this one)
#
# OSA SIP trader process manager - runs the SIP trader instead of the cron cycle / flatten lines,
# one manager per account (--mode paper or --mode live). Background process as you (no root, no systemd),
# system python3 of RHEL 8, 9 or 10 (standard library only); each trader command it starts is the same
# osa_trader.sh command the cron lines ran, so its settings, lock, ledger and kill switch are unchanged.
#
# What it does (python/osa_sip/osa_sip/trader_manager.py, docs/automation/osa_sip_trader_manager.md):
#   - cycle every 5 minutes on the clock (+2 s) from 4:00 to 19:45, and right after a new SIP list
#   - fast pass every 30 s while the trader holds shares or has working orders: fills, exits, the
#     watched stop and the broken-setup cancel, on Webull quotes where the account has them
#   - flatten --scheduled at 15:55:00 and 19:50:00
#
# USAGE
#   osa_trader_manager.sh --mode paper start [--foreground]
#   osa_trader_manager.sh --mode paper ensure        process check for cron (start / restart if hung)
#   osa_trader_manager.sh --mode paper stop [--wait SEC]
#   osa_trader_manager.sh --mode paper status [--json] | history [-n N] | config
#   osa_trader_manager.sh --mode paper run cycle|fast|flatten
#   osa_trader_manager.sh --mode paper pause | resume | drain | reload
#
# Cron (the old trader cycle / flatten lines stay in the crontab, commented, as the emergency fallback):
#   @reboot    ~/git/osa_public/automate/osa_trader_manager.sh --mode paper ensure &> /dev/null
#   * * * * *  ~/git/osa_public/automate/osa_trader_manager.sh --mode paper ensure &> /dev/null
#
# Logs: $OSAlogs/osa_sip_trader_manager_<mode>.log (the manager), osa_sip_trader_mgr_<mode>_<date>.log (each
# command's output), and the trader's own logs as before. State: $OSAvar/osa_sip_trader_manager/<mode>.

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
# The SIP core (--core NAME / OSA_CORE): a dev core runs on its own root, $OSA_DEV_DATA/cores/<name>; none = today's paths
source ${OSA_PUBLIC_REPO}/automate/osa_core_env.sh "$@" || exit 64
# the data flags (osa_data_flags.sh, design rule 11/18): who writes trading (the production core only; a dev core trades in its own root)
source "$(dirname "${BASH_SOURCE[0]}")/osa_data_flags.sh"       # osa_public's own copy: this repo is "osa_public"
if [ -z "${OSA_CORE}" ] || [ "${OSA_CORE}" == "main" ]; then
    case " $* " in *" start "*|*" ensure "*) osa_data_gate osa_sip_trader_manager write trading || exit 0 ;; esac
fi

# 12/11 D3: as osa_sip_manager.sh, an AI key is never exported to the manager (a private pipe, osa_ai_keys_exec); only
# its agent jobs and an AI dev core's own manager get one (python/osa_sip/osa_sip/ai_keys.py)
source ${OSA_PUBLIC_REPO}/automate/osa_ai_keys.sh --no-load

# The manager is the Python one (osa_public is Python; the C++ managers are osa_prod's)
osa_ai_keys_exec ${OSA_MANAGER_PYTHON:-python3} ${OSA_PYTHON_HOME}/osa_sip/osa_sip_trader_manager.py "$@"
