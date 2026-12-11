#!/bin/bash
#
# osa_sip_quote_poller.sh - the Finviz quote poller (cpp/bin/osa_sip_quotes), cron every 5 minutes 4:00-20:55:
# the picks' quotes -> screeners/sip/quotes/<day>.csv (the quote store the SIP run's fallback bars read). The cron
# line sources automate/osa_keys.sh first (the Finviz token, environment only). Exit 3: another poll holds the lock.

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
# the data flags (osa_data_flags.sh): who downloads the primary data
source ${OSA_REPO}/automate/osa_data_flags.sh
osa_data_gate osa_sip_quote_poller download || exit 0
export OSA_DATA=${OSAdata}
unset OSA_CORE OSA_CORE_MAIN_DATA
mkdir -p ${OSAlogs}
QLOG=${OSAlogs}/osa_sip_run_quote_$(date +%Y%m%d_%H%M%S).log
echo "$(date "+%Y-%m-%d %H:%M:%S") INFO    [osa_sip.quotes] engine cpp (osa_prod)" >> "${QLOG}"
exec ${OSA_REPO}/cpp/bin/osa_sip_quotes "$@" 2>> "${QLOG}"
