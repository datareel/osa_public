#!/bin/bash
#
# OSA regression process managers - one per model (--model sip or --model sip_trader), each keeping its
# regression fitted and its corrections fresh. Background process as you (no root, no systemd), system
# python3 (standard library only); each fit is osa_sip_regression.sh fit, a short child process.
#
# Placement ($OSAetc/osa_regression/config.json, else the old $OSAvar one; both models): "placement": "primary" (default: the
# workstation fits, the AWS backup only while DRCM has failed over to it) or "backup" (shed the fits to
# AWS; the workstation copies its corrections over ssh and fits itself if AWS stops answering).
# See python/osa_sip/osa_sip/regression/manager.py and docs/automation/osa_sip_regression.md.
#
# USAGE
#   osa_sip_regression_manager.sh --model sip start [--foreground]
#   osa_sip_regression_manager.sh --model sip ensure       process check for cron (start / restart if hung)
#   osa_sip_regression_manager.sh --model sip stop [--wait SEC]
#   osa_sip_regression_manager.sh --model sip status [--json] | history [-n N] | config
#   osa_sip_regression_manager.sh --model sip run | pause | resume | drain | reload
#
# Cron, on BOTH nodes (each decides itself whether to fit; on AWS outside the failover-gated block):
#   * * * * *  ~/git/osa_public/automate/osa_sip_regression_manager.sh --model sip ensure &> /dev/null
#   * * * * *  ~/git/osa_public/automate/osa_sip_regression_manager.sh --model sip_trader ensure &> /dev/null
#
# Logs: $OSAlogs/osa_sip_regression_manager_<model>.log and osa_sip_regression_mgr_<model>_<date>.log (fits).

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
source ${OSA_PUBLIC_REPO}/automate/osa_market_keys.sh    # the Alpaca market data key (drsecrets news on AWS)

# The manager is the Python one (osa_public is Python; the C++ managers are osa_prod's)
exec ${OSA_MANAGER_PYTHON:-python3} ${OSA_PYTHON_HOME}/osa_sip/osa_sip_regression_manager.py "$@"
