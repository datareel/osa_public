#!/bin/bash
#
# The Finviz hot picks feed + the standing Finviz check by hand, in C++ (osa_public's osa_sip_finviz_picks.sh /
# finviz_picks.py, the same commands and options). In production both run INSIDE every SIP run, right after its
# publish (cpp/bin/osa_sip_driver, driver_finviz_check.h; no cron line). This wrapper runs the same step against the
# newest driver run folder, shows the status, or replays recorded runs offline:
#
#   osa_sip_finviz_picks.sh run [--feed on|off] [--check on|off]   1-2 Finviz requests (token: osa_keys.sh finviz)
#                                                                  other options go to osa_sip_driver (the analyzer's)
#   osa_sip_finviz_picks.sh status [--json]                        the feed switch and the last check (no request;
#                                                                  cpp/bin/osa_ctl finviz-status; exit 1 on a WARN)
#   osa_sip_finviz_picks.sh replay [--day YYYYMMDD] [--from HHMM --to HHMM] [--work DIR] [--no-lists] [--json]
#                                  offline, the day's recorded driver run folders (the newest 20 are kept); writes only
#                                  under --work (default a new /tmp/finviz_picks_replay_* folder)
#
# Switches: the feed is OFF until ${OSA_DATA}/var/osa_sip_run_cpp/finviz_picks.on exists (or OSA_FINVIZ_PICKS=on);
# finviz_picks.off / OSA_FINVIZ_PICKS=off turn it off again. The check is ON; finviz_check.off / OSA_FINVIZ_CHECK=off.
# With the free data feeds ($OSA_DATA/flags/data_feeds free) the step is skipped. Never run `run` while a SIP run is
# screening (the SIP run lock is not taken here): use it between runs.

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
if [ ! -f ${OSA_REPO}/bash/env/set_vars.sh ]; then
    echo "ERROR - Missing ENV cfg file: ${OSA_REPO}/bash/env/set_vars.sh"
    exit 1
fi
source ${OSA_REPO}/bash/env/set_vars.sh > /dev/null
export OSA_DATA=${OSAdata}
unset OSA_PUBLIC_REPO OSA_PYTHON_HOME
CMD=${1:-}
shift
case "${CMD}" in
    run)
        source ${OSA_REPO}/automate/osa_keys.sh finviz    # FINVIZ_AUTH_TOKEN into the environment only
        exec ${OSA_REPO}/cpp/bin/osa_sip_driver --finviz-picks-run "$@"
        ;;
    status)
        exec ${OSA_REPO}/cpp/bin/osa_ctl finviz-status "$@"
        ;;
    replay)
        exec ${OSA_REPO}/cpp/bin/osa_sip_driver --finviz-picks-replay "$@"
        ;;
    *)
        echo "usage: osa_sip_finviz_picks.sh run [--feed on|off] [--check on|off] | status [--json] |" \
             "replay [--day YYYYMMDD] [--from HHMM --to HHMM] [--work DIR] [--no-lists] [--json]" >&2
        exit 64
        ;;
esac
