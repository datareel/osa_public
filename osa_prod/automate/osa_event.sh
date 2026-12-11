#!/bin/bash
#
# OSA event bus (python/osa_events/osa_event.py; cpp/osa_news_hot/bus.h): send every core an event of any kind
# (personal 12/07: manual events, a misc kind, the macro releases), and list the day's events.
#
#   osa_event.sh add --text "what happened" [--symbol SYM ...] [--kind manual|misc|macro|...] [--rating R] [--no-pick]
#   osa_event.sh list [--day YYYY-MM-DD] [--kind K]
#   osa_event.sh macro-due                      the macro calendar's releases as events (the SIP manager, every minute)
#
# Files: ${OSA_DATA}/news/bus/events.jsonl and ${OSA_DATA}/news/bus/wake.
# NOTICE: Rules based automation from public market data. It is not financial advice.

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
exec python3 -I "${REPO}/python/osa_events/osa_event.py" "$@"
