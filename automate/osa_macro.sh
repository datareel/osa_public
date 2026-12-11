#!/bin/bash
#
# OSA macro events (python/osa_macro; docs/automation/osa_macro.md): the US macro calendar (CPI 08:30, FOMC 14:00 +
# press 14:30, PPI / jobs / PCE / minutes off by default), the surprise / reaction readings and events.json.
#
#   osa_macro.sh list [--from DAY] [--days N] [--types all|CPI,FOMC]
#   osa_macro.sh next                                   the next CPI and FOMC
#   osa_macro.sh check [--file PATH]                    validate the calendar (exit 1 on errors)
#   osa_macro.sh set DAY EVENT [STEP] [--consensus core_mom=0.3 ...] [--actual core_mom=0.4 ...] [--tone N]
#   osa_macro.sh react DAY EVENT [--dry-run]            the market reaction (Alpaca 1 minute bars; needs the
#                                                       market keys in the environment: osa_market_keys.sh)
#   osa_macro.sh show DAY [EVENT] | publish | install [--yes] [--force]
#
# Files: ${OSA_DATA}/etc/macro_calendar.json (the calendar, input; the repo copy until installed),
# ${OSA_DATA}/db/macro/readings.json (readings, durable), ${OSA_DATA}/proc/macro/events.json (published, rebuilt).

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
if [ -f ${OSA_PUBLIC_REPO}/bash/env/set_vars.sh ]; then
    source ${OSA_PUBLIC_REPO}/bash/env/set_vars.sh > /dev/null
fi
export OSA_DATA=${OSA_DATA:-${OSAdata:-${HOME}/osa_data}}
cd ${OSA_PYTHON_HOME:-${OSA_PUBLIC_REPO}/python}/osa_macro || exit 1
exec ${OSA_PYTHON:-python3} -m osa_macro.cli "$@"
