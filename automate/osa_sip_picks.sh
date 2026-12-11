#!/bin/bash
#
# Hot picks (python/osa_sip/osa_sip/picks.py; docs/automation/osa_sip_picks.md): the ONE input for manual hot picks
# and the feeds (the Finviz feed writes the same file). Prints only; needs no key.
#
#   osa_sip_picks.sh add TICKER [--reason TEXT] [--expires day|pre|regular|post|ISO] [--size-factor 0.1-1]
#                               [--sessions pre,regular,post] [--priority 0-9] [--user NAME]
#   osa_sip_picks.sh remove TICKER | --id ID [--reason TEXT] [--expires day]
#   osa_sip_picks.sh list [--all] [--json]
#   osa_sip_picks.sh expire
#   (before the command: --core NAME for a dev core's own picks, or --data-dir DIR)
#
# Files: ${OSA_DATA}/picks/requests.jsonl (append-only) and picks/active.json (folded). The next SIP run analyzes the
# active picks and holds up to sip.pick_slots (3) list spots for them.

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
cd ${OSA_PYTHON_HOME:-${OSA_PUBLIC_REPO}/python}/osa_sip || exit 1
exec ${OSA_PYTHON:-python3} -m osa_sip.picks "$@"
