#!/bin/bash
#
# osa_sip_picks.sh - hot picks from the command line in C++ (cpp/bin/osa_sip_picks): add, remove, list, expire
# ($OSA_DATA/picks/requests.jsonl + active.json; the SIP run reads active.json). Prints only; never needs a key.
#
#   osa_sip_picks.sh add TICKER [--reason TEXT] [--expires day|pre|regular|post|ISO] [--size-factor F]
#                    [--sessions pre,regular,post] [--priority N] [--side long|short] [--user NAME] [--json]
#   osa_sip_picks.sh remove [TICKER] [--id ID] [--reason TEXT] [--expires ...] [--json]
#   osa_sip_picks.sh list [--all] [--json] | expire
#
# NOTICE: Rules based automation from public market data. It is not financial advice.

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
if [ -f ${OSA_REPO}/bash/env/set_vars.sh ]; then
    source ${OSA_REPO}/bash/env/set_vars.sh > /dev/null
fi
export OSA_DATA=${OSA_DATA:-${OSAdata:-${HOME}/osa_data}}
BIN=${OSA_REPO}/cpp/bin/osa_sip_picks
if [ ! -x "${BIN}" ]; then
    echo "ERROR - ${BIN} is not built (cmake -S cpp -B cpp/build && cmake --build cpp/build --target osa_sip_picks)"
    exit 1
fi
exec "${BIN}" "$@"
