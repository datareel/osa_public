#!/bin/bash
#
# OSA SIP quote poller - a separate, lightweight process from the SIP screener. Every 5 minutes it
# appends the current day trade top 10's Finviz prices to the intraday tick store
# (osa_data/screeners/sip/quotes/<date>.csv), which feeds the home-grown OHLC bars used when the
# analyzer runs with --bars-source auto (Finviz as a hot backup for Yahoo) or finviz (Finviz only).
#
# It does NOT upload to the website; the 30-minute SIP run (run_osa_sip_model.sh) reads the ticks,
# builds the bars and publishes. Needs the Finviz Elite token (osa_keys.sh finviz in the crontab: the secrets database).
#
# Example crontab (America/New_York; `. automate/osa_keys.sh finviz` exports FINVIZ_AUTH_TOKEN from the secrets database):
#   CRON_TZ=America/New_York
#   */5 7-18 * * mon,tue,wed,thu,fri  . ~/git/osa_public/automate/osa_keys.sh finviz; ~/git/osa_public/automate/osa_sip_quote_poller.sh &>/dev/null
#
# NOTICE: Output is a rules based estimate from subscription data. It is not financial advice.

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
# the data flags (osa_data_flags.sh, design rule 11/18): who downloads the primary data
source "$(dirname "${BASH_SOURCE[0]}")/osa_data_flags.sh"       # osa_public's own copy: this repo is "osa_public"
osa_data_gate osa_sip_quote_poller download || exit 0
export OSA_DATA=${OSAdata}

# Python only (11/23/2026: osa_public is Python; the C++ twin and its switch are osa_prod's)

exec ${OSA_PYTHON:-python3} ${OSA_PYTHON_HOME}/osa_sip/osa_sip_quote_poller.py "$@"
