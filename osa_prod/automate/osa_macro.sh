#!/bin/bash
#
# OSA macro events (cpp/bin/osa_macro; cpp/osa_macro/README.md): the US macro calendar (CPI 08:30, FOMC 14:00 + press
# 14:30, PPI / jobs / PCE / minutes off by default), the surprise / reaction readings and events.json.
#
#   osa_macro.sh list [--from DAY] [--days N] [--types all|CPI,FOMC]
#   osa_macro.sh next                                   the next CPI and FOMC
#   osa_macro.sh check [--file PATH]                    validate the calendar (exit 1 on errors)
#   osa_macro.sh set DAY EVENT [STEP] [--consensus core_mom=0.3 ...] [--actual core_mom=0.4 ...] [--tone N]
#   osa_macro.sh react DAY EVENT [--dry-run]            the market reaction (Alpaca 1 minute bars; needs the
#                                                       market keys in the environment: osa_market_keys.sh)
#   osa_macro.sh show DAY [EVENT] | publish | install [--yes] [--force]
#   osa_macro.sh news [--from DAY] [--days N]           the calendar's CPI / FOMC against db/news/calendar
#
# Files: ${OSA_DATA}/etc/macro_calendar.json (the calendar, input; the repo copy data/macro/ until installed),
# ${OSA_DATA}/db/macro/readings.json (readings, durable), ${OSA_DATA}/proc/macro/events.json (published, rebuilt).
# By hand only: no cron line. Nothing reads these files while every macro rule is off (the default).

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

if [ -z "${TZ}" ]; then
    export TZ="America/New_York"
fi
REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
if [ -f "${REPO}/bash/env/set_vars.sh" ]; then
    source "${REPO}/bash/env/set_vars.sh" > /dev/null
fi
export OSA_DATA=${OSA_DATA:-${OSAdata:-${HOME}/osa_data}}
export OSA_REPO=${OSA_REPO:-${REPO}}
if [ "$1" = "react" ] && [ -f "${REPO}/automate/osa_market_keys.sh" ]; then
    source "${REPO}/automate/osa_market_keys.sh"        # the Alpaca market data keys (environment only)
fi
exec "${REPO}/cpp/bin/osa_macro" "$@"
