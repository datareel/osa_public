#!/bin/bash
#
# OSA SIP 5 minute chart refresh between full SIP runs (design rule 2026-11-04: "On the website it is not real time"):
# redraws every pick chart of the last full run (card + technicals, same file names) from the market feed's
# stored minute bars as closed 5 minute bars (python3 -m osa_sip.quick_charts: the bars through the bar store's
# reader cpp/bin/osa_market --dump, else the feeder's files; osa_prod's twin is osa_sip_run --quick-charts), then
# uploads the charts.
# The lists, levels and pages stay the full run's.
#
# Yields to the SIP manager: does nothing while a full run is in progress, when one ended under 2 minutes ago (its
# charts are fresh) or when OSA_SIP_QUICK_CHARTS=off. Cron (America/New_York), a minute after each 5 minute bar closes:
#   1-56/5 4-19 * * mon,tue,wed,thu,fri  ${DRTRADE_GATE:-~/git/osa_public/automate/drtrade_node_gate.sh} osa_sip_quick_charts.sh || exit 0; ~/git/osa_public/automate/osa_sip_quick_charts.sh &>> ~/osa_data/logs/osa_sip_quick_charts_cron.log
# Exit: 0 drawn and uploaded (or skipped), 1 failed, 3 no chart rows / bars yet.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

OSA_PUBLIC_REPO=${OSA_PUBLIC_REPO:-$(cd "$(dirname "$0")/.." && pwd)}
OSAdata=${OSA_DATA:-${OSAdata:-$HOME/osa_data}}
[ "${OSA_SIP_QUICK_CHARTS:-on}" = off ] && { echo "quick charts off"; exit 0; }
STATE=$OSAdata/var/osa_sip_manager/state.json
why=$(python3 - "$STATE" <<'PY'
import json, sys, time
try:
    s = json.load(open(sys.argv[1]))
except Exception:
    print(''); sys.exit()
d = s.get('decision') or {}
if 'in progress' in str(d.get('reason', '')):
    print('a full SIP run is in progress')
elif time.time() - float((s.get('last') or {}).get('end') or 0) < 120:
    print('a full SIP run just finished')
else:
    print('')
PY
)
TS=$(TZ=America/New_York date +"%m/%d/%Y %I:%M:%S %p")
[ -n "$why" ] && { echo "$TS skipped: $why"; exit 0; }
out=$(cd "$OSA_PUBLIC_REPO/python/osa_sip" && python3 -m osa_sip.quick_charts --data "$OSAdata" 2>&1); rc=$?
echo "$TS $out (rc $rc)"
[ $rc = 0 ] || exit $rc
if [ "${OSA_UPLOAD:-1}" != 0 ]; then
  source $OSA_PUBLIC_REPO/automate/osa_upload.sh
  osa_upload $OSAdata/screeners/sip/reports/charts screeners/sip/reports --exclude=archive || { echo "$TS upload failed"; exit 1; }
fi
exit 0
