#!/bin/bash
#
# The trading journal's scorer (python/osa_sip/osa_sip/journal.py) for the cockpit window (cpp/bin/osa_cockpit):
# how each stock a trader refused did afterwards (Alpaca SIP minute bars), the rule scorecard and the missed
# session list picks, written to DEV's $OSA_DEV_DATA/var/osa_monitor/journal (12/04/2026). Internal only: nothing is
# uploaded to the website.
# Every 5 minutes from cron while the traders run (a finished day is scored once and kept), e.g.
#   */5 4-23 * * 1-5  ~/git/osa_public/automate/osa_sip_journal.sh > /dev/null 2>&1
# Options go to osa_sip_journal.py:  --from 2026-10-26 --to 2026-11-02 --out DIR
#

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
# the data flags (osa_data_flags.sh, design rule 11/18): who writes journal
source "$(dirname "${BASH_SOURCE[0]}")/osa_data_flags.sh"       # osa_public's own copy: this repo is "osa_public"
osa_data_gate osa_sip_journal write journal || exit 0
export OSA_DATA=${OSAdata}
source ${OSA_PUBLIC_REPO}/automate/osa_market_keys.sh    # the Alpaca market data key (drsecrets news on AWS)

# DEV (12/04/2026): the lock, the logs and the scorer's files are DEV's, under $OSA_DEV_DATA (~/osa_public_data):
# never the main root's $OSAvar / $OSAlogs (production's journal)
DEV_DATA=${OSA_DEV_DATA:-${HOME}/osa_public_data}
export OSA_DEV_DATA=${DEV_DATA}
LOCK=${DEV_DATA}/var/osa_sip_journal.lock
mkdir -p ${DEV_DATA}/var ${DEV_DATA}/logs
exec 9> ${LOCK}
if ! flock -n 9; then
    echo "The journal scorer is already running"
    exit 0
fi
LOGFILE=${DEV_DATA}/logs/osa_sip_journal_$(date +%Y%m%d).log
echo "$(date +"%m/%d/%Y %I:%M:%S %p %Z") journal scorer $*" >> ${LOGFILE}
${OSA_PYTHON:-python3} ${OSA_PYTHON_HOME}/osa_sip/osa_sip_journal.py "$@" 2>&1 | tee -a ${LOGFILE}
exit ${PIPESTATUS[0]}
