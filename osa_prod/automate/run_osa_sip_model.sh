#!/bin/bash
#
# run_osa_sip_model.sh - one SIP run with the production options (the SIP manager's run script; the manager adds the
# profile's options and its extra_args): automate/osa_sip_screener.sh --finviz-max-age 0.5 --keep-runs 60 ...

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
exec ${OSA_REPO}/automate/osa_sip_screener.sh --finviz-max-age 0.5 --keep-runs 60 "$@"
