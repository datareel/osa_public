#!/bin/bash
#
# osa_trade_status.sh - the current SIP, TAM and FAM trading status of every core (cpp/bin/osa_trade_status), the
# command-line twin of the pre-market status updates (personal 12/02). Read only: ledgers, account files, manager state
# and the AI traders' agent folders; no broker call, no lock, nothing written. Safe during market hours.
#
#   osa_trade_status.sh                      every core: health, one-line summaries, then the details
#   osa_trade_status.sh --brief              the health lines and the one-line summaries only
#   osa_trade_status.sh --core personal         one core (PROD / main, personal, ai_core_a, "Claude AI", ...)
#   osa_trade_status.sh --model sip|tam|fam  one section
#   osa_trade_status.sh --day 2026-12-01     a past day (the health checks are skipped)
#   osa_trade_status.sh --stale 15           a SIP core is "not cycling" after this many minutes (default 10)
# Exit: 0 healthy, 1 a problem was found (listed under the header), 64 bad options.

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
export OSA_DATA=${OSA_DATA:-${OSAdata}}
unset OSA_CORE OSA_CORE_MAIN_DATA
exec ${OSA_REPO}/cpp/bin/osa_trade_status "$@"
