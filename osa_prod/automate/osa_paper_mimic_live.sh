#!/bin/bash
# The paper trader as the live trader, for a test only (the owner 11/24: "the paper trader we might want the ability to
# fully mimic the live trader for testing only, but no reason to stop it otherwise"). Normally paper trades with no
# pause or kill (only live has those); 'on' swaps in the live trader's effective settings (cpp/bin/osa_trader_rules
# settings.load_for_mode live: its limits, daily loss, goal stop and kill thresholds) and 'off' puts the normal paper
# settings back. Settings are read live: no restart.
#   osa_paper_mimic_live.sh on | off | status
# Files: trading/trade_settings_paper.json (the paper settings), .normal (the normal ones while mimicking), the marker
# trading/PAPER_MIMIC_LIVE. NOTICE: rules based automation from public market data, not financial advice.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

set -u
REPO=${OSA_REPO:-$(cd "$(dirname "$0")/.." && pwd)}
DATA=${OSA_DATA:-${OSAdata:-${HOME}/osa_data}}
T=${DATA}/trading
P=${T}/trade_settings_paper.json
N=${P}.normal
M=${T}/PAPER_MIMIC_LIVE
case "${1:-status}" in
    on)
        [ -f "${M}" ] && { echo "paper already mimics live (since $(cat "${M}"))"; exit 0; }
        cp -p "${P}" "${N}" || exit 1
        TMP=$(mktemp)
        echo "{\"fn\":\"settings.load_for_mode\",\"args\":{\"data_dir\":\"${DATA}\",\"mode\":\"live\"}}" | "${REPO}/cpp/bin/osa_trader_rules" > "${TMP}" || { rm -f "${TMP}"; exit 1; }
        python3 -P - "${TMP}" "${N}" "${P}" <<'PY' || { rm -f "${TMP}"; exit 1; }
import json, sys
res, normal, out = sys.argv[1], sys.argv[2], sys.argv[3]
r = json.loads(open(res).read())['result']
if 'settings' not in r:
    sys.exit('live settings refused: ' + str(r))
s = {k: v for k, v in r['settings'].items()
     if not (k.startswith('live_') and not k.startswith('live_night')) and k not in ('regime_state', 'regime_overlays')}
n = json.load(open(normal))
if n.get('goal_start'):
    s['goal_start'] = n['goal_start']
json.dump(s, open(out + '.tmp', 'w'), indent=2)
open(out + '.tmp', 'a').write('\n')
import os
os.replace(out + '.tmp', out)
PY
        rm -f "${TMP}"
        date '+%F %T' > "${M}"
        echo "paper now mimics the live trader (normal paper settings kept in ${N}); osa_paper_mimic_live.sh off to undo"
        ;;
    off)
        [ -f "${M}" ] || { echo "paper is not mimicking live"; exit 0; }
        [ -f "${N}" ] || { echo "ERROR - ${N} is missing: the normal paper settings cannot be put back"; exit 1; }
        mv -f "${N}" "${P}" && rm -f "${M}" && echo "paper back on its normal settings (no pause, no kill)"
        ;;
    status)
        if [ -f "${M}" ]; then echo "paper mimics live since $(cat "${M}")"; else echo "paper runs its normal settings (no pause, no kill)"; fi
        ;;
    *) echo "usage: osa_paper_mimic_live.sh on | off | status"; exit 64 ;;
esac
