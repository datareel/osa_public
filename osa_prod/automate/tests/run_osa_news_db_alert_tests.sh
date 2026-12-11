#!/bin/bash
# cpp/bin/osa_news_db_alert against osa_public's automate/osa_news_db_alert.py (OSA_NEWS_DB_ALERT_PY): the same stdout,
# exit code, state file and sender calls (stub mail / push commands log their arguments and stdin) over a series of
# news manager states and times, run in the same order on both sides. Offline, scratch folders only.
#   OSA_NEWS_DB_ALERT_PY=~/git/osa_public/automate/osa_news_db_alert.py automate/tests/run_osa_news_db_alert_tests.sh

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$(cd "${HERE}/../.." && pwd)
BIN=${REPO}/cpp/bin/osa_news_db_alert
PY=${OSA_NEWS_DB_ALERT_PY:-${HOME}/git/osa_public/automate/osa_news_db_alert.py}
[ -x "${BIN}" ] || { echo "FAIL no ${BIN}"; exit 1; }
[ -f "${PY}" ] || { echo "FAIL no ${PY} (set OSA_NEWS_DB_ALERT_PY)"; exit 1; }
W=$(mktemp -d)
trap 'rm -rf "${W}"' EXIT
pass=0; fail=0
T0=1795050000
# the steps: TIME_OFFSET|news_db JSON|args|mail rc|push rc
STEPS=(
 '0|{"enabled": true, "running": true, "pid": 123, "started": 1795049000}|--alert|0|0'
 '60|{"enabled": true, "running": false, "last_exit": 4, "last_exit_time": 1795050030, "next_start": 1795050090}|--alert|1|1'
 '120|{"enabled": true, "running": false, "last_exit": 4, "last_exit_time": 1795050030, "next_start": 1795050150}|--alert|0|1'
 '180|{"enabled": true, "running": false, "last_exit": 4, "last_exit_time": 1795050030}|--alert|0|0'
 '240|{"enabled": true, "running": true, "pid": 7, "started": 1795050200, "last_exit": 4}|--alert|0|0'
 '900|{"enabled": true, "running": true, "pid": 7, "started": 1795050200, "last_exit": 4}|--alert|1|1'
 '960|{"enabled": true, "running": true, "pid": 7, "started": 1795050200, "last_exit": 4}|--alert|0|0'
 '1000|{"enabled": true, "running": false, "last_exit": 1, "last_exit_time": 1795050990}||0|0'
 '2000|{"enabled": true, "running": false, "last_exit": 1, "last_exit_time": 1795050990}|--alert|0|0'
 '2100|{"enabled": false}|--alert|0|0'
 '2200|{}|--alert|0|0'
 '2300|{"enabled": true, "running": true, "pid": 9, "started": 1795052250}|--alert --stable-sec 30 --down-sec 30|0|0'
)
for side in py c; do
  mkdir -p ${W}/${side}
  i=0
  for s in "${STEPS[@]}"; do
    IFS='|' read -r off ndb args mrc prc <<< "${s}"
    printf '{"news_db": %s}\n' "${ndb}" > ${W}/${side}/mstate.json
    printf '#!/bin/bash\necho "mail $* <<$(cat)>>" >> %s/%s/calls.log\nexit %s\n' "${W}" "${side}" "${mrc}" > ${W}/${side}/mail.sh
    printf '#!/bin/bash\necho "push $* <<$(cat)>>" >> %s/%s/calls.log\nexit %s\n' "${W}" "${side}" "${prc}" > ${W}/${side}/push.sh
    chmod +x ${W}/${side}/mail.sh ${W}/${side}/push.sh
    cmd=("${BIN}"); [ ${side} = py ] && cmd=(python3 "${PY}")
    OSA_NEWS_DB_ALERT_NOW=$((T0 + off)) OSA_ALERT_MAIL_CMD=${W}/${side}/mail.sh OSA_ALERT_PUSH_CMD=${W}/${side}/push.sh TZ=America/New_York \
      "${cmd[@]}" ${args} --state ${W}/${side}/alert.json --manager-state ${W}/${side}/mstate.json >> ${W}/${side}/out.txt 2>&1
    echo "exit $?" >> ${W}/${side}/out.txt
    cp ${W}/${side}/alert.json ${W}/${side}/alert_${i}.json 2>/dev/null
    i=$((i+1))
  done
done
for f in out.txt calls.log; do
  if cmp -s ${W}/py/${f} ${W}/c/${f}; then echo "ok   ${f} equal ($(wc -l < ${W}/py/${f}) lines)"; pass=$((pass+1))
  else echo "FAIL ${f} differs"; diff ${W}/py/${f} ${W}/c/${f} | head -8; fail=$((fail+1)); fi
done
for f in $(cd ${W}/py && ls alert_*.json); do
  if cmp -s ${W}/py/${f} ${W}/c/${f}; then pass=$((pass+1)); else echo "FAIL ${f} differs"; diff ${W}/py/${f} ${W}/c/${f} | head -4; fail=$((fail+1)); fi
done
echo "news db alert tests: ${pass} passed, ${fail} failed"
[ ${fail} = 0 ]
