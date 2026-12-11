#!/bin/bash
#
# The Finviz hot picks feed + the standing Finviz check by hand (python/osa_sip/osa_sip/finviz_picks.py;
# docs/automation/osa_sip_picks.md). In production both run INSIDE every production SIP run, right after its publish
# (no cron line). This wrapper runs the same step against the latest production run, or shows the status:
#
#   osa_sip_finviz_picks.sh run [--feed on|off] [--check on|off]   1-2 Finviz requests (token: osa_keys.sh finviz)
#   osa_sip_finviz_picks.sh status                                 the feed switch and the last check (no request)
#   osa_sip_finviz_picks.sh replay --day YYYYMMDD [--from HHMM --to HHMM] [--work DIR]   offline, recorded snapshots
#
# Switches: the feed is OFF until ${OSA_DATA}/var/osa_sip_run_cpp/finviz_picks.on exists (or OSA_FINVIZ_PICKS=on);
# finviz_picks.off / OSA_FINVIZ_PICKS=off turn it off again. The check is ON; finviz_check.off / OSA_FINVIZ_CHECK=off.
# Never run `run` while a SIP run is screening (the SIP manager's run lock is not taken here): use it between runs.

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
if [ "${1}" == "run" ]; then
    source ${OSA_PUBLIC_REPO}/automate/osa_keys.sh finviz    # FINVIZ_AUTH_TOKEN into the environment only
fi
cd ${OSA_PYTHON_HOME}/osa_sip || exit 1
exec ${OSA_PYTHON:-python3} -m osa_sip.finviz_picks --data "${OSA_DATA}" "$@"
