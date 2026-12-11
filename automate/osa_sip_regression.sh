#!/bin/bash
#
# OSA SIP regression models - fit the SIP regression or the SIP trader regression now and write the
# corrections SIP runs and SIP trader cycles apply (python/osa_sip/osa_sip/regression/).
# The regression process managers (osa_sip_regression_manager.sh) run this when the inputs change.
#
# USAGE
#   osa_sip_regression.sh fit --model sip|sip_trader [--dry-run]
#   osa_sip_regression.sh show --model sip|sip_trader [--json]
#
# Optional: OSA_PYTHON (default python3; needs pandas, e.g. the venv the SIP model runs in).
# OSA_REGRESSION=off in the SIP / trader environment stops the corrections being applied (fits go on).
# The C++ fits are osa_prod's (docs/automation/osa_sip_regression_cpp.md); osa_sip_regression_cpp.sh is the parity tool.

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

# The fit is the Python one (11/23/2026: osa_public is Python). The C++ fits and their switch are osa_prod's;
# automate/osa_sip_regression_cpp.sh compares osa_prod's fit with this one by hand (parity tooling).
exec ${OSA_PYTHON:-python3} ${OSA_PYTHON_HOME}/osa_sip/osa_sip_regression.py "$@"
