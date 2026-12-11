#!/bin/bash
#
# OSA SIP process manager - starts the SIP (stocks in play) runs instead of cron, one at a time,
# with a run landing exactly at the 9:29-9:30 open and the 16:00 close. It runs in the background as
# you (no root, no systemd), with the system python3 of RHEL 8, 9 or 10 (standard library only).
#
# What it does (details in python/osa_sip/osa_sip/manager.py and docs/automation/osa_sip_manager.md):
#   - a run STARTS at 9:30:00, 16:00:00 and 20:00:00; at the open and the close a run still going
#     30 s before is stopped (SIGINT, so it releases the run lock) to make room for it
#   - a "pre-open" / "pre-close" run is timed to FINISH at 9:29:30 / 15:59:30 (the freshest picks)
#   - the rest of the day follows the old cron cadence (every 30 / 15 / 5 min), back to back in the
#     hot windows, never overlapping
#   - each run uses the richest profile (full / fast / slim) whose predicted run time - learned from
#     the earlier runs - still fits before the next deadline; the open run must publish within 6 min
#
# USAGE
#   osa_sip_manager.sh start [--foreground]   start in the background (or stay in the foreground)
#   osa_sip_manager.sh ensure                 process check (cron): start it if it is not running,
#                                             restart it if it is hung and the supervisor did not
#   osa_sip_manager.sh stop [--wait SEC]      no new runs; give the current run SEC seconds, then stop it
#   osa_sip_manager.sh status [--json]        manager, current run (stage, progress, ETA), next run
#   osa_sip_manager.sh run [full|fast|slim]   a run now (default: the richest profile that fits)
#   osa_sip_manager.sh pause | resume         no new runs until resume (the current run finishes)
#   osa_sip_manager.sh stop-run               stop the current run now
#   osa_sip_manager.sh plan [--date D] [--minutes full=8,fast=5] [--slow 05:00-05:30=36]
#                                             simulate a day's schedule with the learned run times
#   osa_sip_manager.sh history [-n N] | config | reload
#
# Supervision: `start` runs a small supervisor process that runs the manager as its child and
# restarts it within seconds if it crashes, or kills and restarts it if it hangs (no heartbeat for
# hang_sec, default 120 s). Cron is the backstop for the supervisor itself: start at boot, and a
# process check every minute that starts both if they are gone and restarts both if they are stuck:
#   @reboot       ~/git/osa_public/automate/osa_sip_manager.sh ensure &> /dev/null
#   * * * * *     ~/git/osa_public/automate/osa_sip_manager.sh ensure &> /dev/null
# osa_update.sh stops it (letting the current run finish within --wait) and starts it again.
#
# ENVIRONMENT
#   FINVIZ_AUTH          the file each run sources for its keys (default automate/osa_keys.sh: the EPDB, no plain text)
#   OSA_SIP_MANAGER_DIR  state folder (default $OSAvar/osa_sip_manager); $OSAetc/osa_sip_manager/config.json
#                        (else the old config.json in the state folder) overrides the defaults - start from automate/osa_sip_manager.config.example.json, keep
#                        the settings you change, then: osa_sip_manager.sh reload
#   OSA_MANAGER_PYTHON   Python for the manager (default python3); the runs use OSA_PYTHON as before
#
# Log: $OSAlogs/osa_sip_manager.log, and one $OSAlogs/run_osa_sip_model_mgr_<stamp>.log per run.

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
# the data flags (osa_data_flags.sh, design rule 11/18): who downloads the primary data (the production core only; a dev core reads production's data)
source "$(dirname "${BASH_SOURCE[0]}")/osa_data_flags.sh"       # osa_public's own copy: this repo is "osa_public"
if [ -z "${OSA_CORE}" ] || [ "${OSA_CORE}" == "main" ]; then
    case " $* " in *" start "*|*" ensure "*) osa_data_gate osa_sip_manager download || exit 0 ;; esac
fi
source ${OSA_PUBLIC_REPO}/automate/osa_market_keys.sh    # the Alpaca market data key (drsecrets news on AWS)
export FINVIZ_AUTH=${FINVIZ_AUTH:-${OSA_PUBLIC_REPO:-${HOME}/git/osa_public}/automate/osa_keys.sh}

# 12/11 D3: an AI dev core's agent key (given by its production manager, or exported by hand: nothing loaded here) is
# never exported to the manager; it goes over a private pipe (osa_ai_keys_exec) and the manager hands each agent job
# (and an AI dev core's own manager) only the key it needs (python/osa_sip/osa_sip/ai_keys.py)
source ${OSA_PUBLIC_REPO}/automate/osa_ai_keys.sh --no-load

# The manager is the Python one (osa_public is Python; the C++ managers are osa_prod's)
osa_ai_keys_exec ${OSA_MANAGER_PYTHON:-python3} ${OSA_PYTHON_HOME}/osa_sip/osa_sip_manager.py "$@"
