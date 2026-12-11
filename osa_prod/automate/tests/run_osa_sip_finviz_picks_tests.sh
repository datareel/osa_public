#!/bin/bash
# The Finviz hot picks by hand (automate/osa_sip_finviz_picks.sh: osa_public's finviz_picks.py run / status / replay in
# C++): status (cpp/bin/osa_ctl finviz-status), the offline replay (cpp/bin/osa_sip_driver --finviz-picks-replay) on
# synthetic driver run folders (automate/tests/finviz_picks/runs; the lists stage is a stand-in, fake_osa_sip_run.sh,
# since the folders carry no bars), the wrapper's commands and run without a token. Recorded answers in
# automate/tests/finviz_picks/expected (@TODAY@ / @W@ = today / the work folder). No network, no Finviz request.
#   automate/tests/run_osa_sip_finviz_picks_tests.sh
#   OSA_FINVIZ_PY_DIR=<osa_public>/python/osa_sip automate/tests/run_osa_sip_finviz_picks_tests.sh   status parity live
#   OSA_FINVIZ_RECORD=1 automate/tests/run_osa_sip_finviz_picks_tests.sh                            re-record
# Never touches ~/osa_data: OSA_DATA / OSAdata / HOME point at scratch roots.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$(cd "${HERE}/../.." && pwd)
FX=${HERE}/finviz_picks
for b in osa_sip_driver osa_ctl; do
  [ -x "${REPO}/cpp/bin/${b}" ] || { echo "FAIL no ${REPO}/cpp/bin/${b}: build cpp first (cmake --build cpp/build --target ${b})"; exit 1; }
done
PYDIR=${OSA_FINVIZ_PY_DIR:-}
RECORD=${OSA_FINVIZ_RECORD:-}
pass=0; fail=0
W=$(mktemp -d)
trap 'rm -rf "${W}"' EXIT
ok()  { echo "ok   $1"; pass=$((pass+1)); }
bad() { echo "FAIL $1"; fail=$((fail+1)); }
for v in $(env | sed -n 's/^\(OSA[A-Za-z0-9_]*\|FINVIZ_[A-Z0-9_]*\|OSAdata\)=.*/\1/p'); do unset "${v}"; done
export HOME=${W}/home TZ=America/New_York
mkdir -p "${HOME}" "${FX}/expected"
TODAY=$(date +%F)
# compare FILE with expected/NAME (today and the work folder as tokens); OSA_FINVIZ_RECORD=1 records it
same() {
  local got=$1 name=$2
  sed -i -e "s#${W}#@W@#g" -e "s#${TODAY}#@TODAY@#g" -e "s#${TODAY//-/}#@STAMP@#g" "${got}"
  [ -n "${RECORD}" ] && cp "${got}" "${FX}/expected/${name}"
  if cmp -s "${got}" "${FX}/expected/${name}"; then ok "${name}"; else bad "${name}"; diff "${FX}/expected/${name}" "${got}" | head -10; fi
}

# ---- status: the feed switch and today's check (finviz_picks.status)
D=${W}/s; mkdir -p ${D}/var/osa_sip_run_cpp
st() { ( export OSA_DATA=${D} OSAdata=${D}; "${REPO}/cpp/bin/osa_ctl" finviz-status "$@" ); }
pyst() { ( export OSA_DATA=${D} OSAdata=${D} PYTHONDONTWRITEBYTECODE=1; cd "${PYDIR}" && python3 -m osa_sip.finviz_picks --data "${D}" status "$@" ); }
status_case() {
  local name=$1; shift
  st "$@" > ${W}/st.txt; echo "rc $?" >> ${W}/st.txt
  if [ -n "${PYDIR}" ]; then
    pyst "$@" > ${W}/py.txt 2>/dev/null; echo "rc $?" >> ${W}/py.txt
    if cmp -s ${W}/st.txt ${W}/py.txt; then ok "live parity: ${name}"; else bad "live parity: ${name}"; diff ${W}/py.txt ${W}/st.txt | head -6; fi
  fi
  same ${W}/st.txt ${name}
}
status_case status_empty.ans
status_case status_empty_json.ans --json
sed -e "s/@TODAY@/${TODAY}/g" -e "s/@STAMP@/${TODAY//-/}/g" ${FX}/state_today.json > ${D}/var/osa_sip_run_cpp/finviz_check_state.json
touch ${D}/var/osa_sip_run_cpp/finviz_picks.on
status_case status_today.ans
status_case status_today_json.ans --json
touch ${D}/var/osa_sip_run_cpp/finviz_picks.off
status_case status_off_file.ans
OSA_FINVIZ_PICKS=on status_case status_env_on.ans
sed -i "s/\"day\": \"${TODAY}\"/\"day\": \"2026-01-02\"/" ${D}/var/osa_sip_run_cpp/finviz_check_state.json
status_case status_not_today.ans

# ---- replay: the synthetic runs (the binary copied beside the stand-in lists stage)
B=${W}/bin; mkdir -p ${B}
cp "${REPO}/cpp/bin/osa_sip_driver" ${B}/osa_sip_driver
cp "${FX}/fake_osa_sip_run.sh" ${B}/osa_sip_run; chmod +x ${B}/osa_sip_run
R=${W}/r; mkdir -p ${R}/var/osa_sip_run_cpp/driver
cp -r "${FX}/runs/"* ${R}/var/osa_sip_run_cpp/driver/
replay() { ( export OSA_DATA=${R} OSAdata=${R} OSA_REPO=${REPO}; ${B}/osa_sip_driver --finviz-picks-replay "$@" ); }
replay --day 20261116 --work ${W}/w1 > ${W}/rp.txt 2>${W}/rp.err; echo "rc $?" >> ${W}/rp.txt
same ${W}/rp.txt replay_day.ans
replay --day 20261116 --work ${W}/w2 --json > ${W}/rpj.txt 2>/dev/null; echo "rc $?" >> ${W}/rpj.txt
same ${W}/rpj.txt replay_day_json.ans
replay --day 20261116 --from 0800 --to 0805 --no-lists --work ${W}/w3 > ${W}/rpn.txt 2>/dev/null; echo "rc $?" >> ${W}/rpn.txt
same ${W}/rpn.txt replay_window_no_lists.ans
# the feed's picks are written only under the work folder, never under the data root
[ -s ${W}/w1/picks_root/picks/requests.jsonl ] && ok "replay: the feed wrote WORK/picks_root/picks" || bad "replay: no work picks"
[ ! -e ${R}/picks ] && ok "replay: no picks folder under the data root" || bad "replay wrote ${R}/picks"
[ -z "$(find ${R} -newer ${W}/rp.err -type f)" ] && ok "replay: nothing written under the data root" || bad "replay wrote under the data root"
# the replayed lists folder: inputs copied, the picks put in
jq -e 'map(.ticker) == ["AAAA","BBBB","FFFF"]' ${W}/w1/20261116_080502/inputs/picks.json > /dev/null && ok "replay: run 2's inputs carry the feed's picks" || bad "replay: run 2 picks"
replay --day 2026111 > /dev/null 2>&1; [ $? -eq 64 ] && ok "replay: --day YYYYMMDD checked" || bad "replay: bad --day accepted"
replay --day 20261117 --work ${W}/w4 > ${W}/rpe.txt 2>/dev/null
[ "$(sed "s#${W}#@W@#" ${W}/rpe.txt)" == "work folder: @W@/w4" ] && ok "replay: a day without runs" || bad "replay empty day: $(cat ${W}/rpe.txt)"

# ---- the wrapper
mkdir -p ${W}/x/bash ${W}/x/automate ${W}/x/cpp/bin
cp -r "${REPO}/bash/env" ${W}/x/bash/
cp "${REPO}/automate/osa_sip_finviz_picks.sh" ${W}/x/automate/
printf '# test: no keys\n' > ${W}/x/automate/osa_keys.sh
cp "${REPO}/cpp/bin/osa_ctl" ${B}/osa_sip_driver ${B}/osa_sip_run ${W}/x/cpp/bin/
wrap() { ( export OSAdata=${1}; shift; OSA_REPO=${W}/x bash ${W}/x/automate/osa_sip_finviz_picks.sh "$@" ); }
wrap ${D} status > ${W}/ws.txt; rc=$?
st > ${W}/ws2.txt
cmp -s ${W}/ws.txt ${W}/ws2.txt && [ ${rc} -eq 0 ] && ok "wrapper status = osa_ctl finviz-status (OSAdata root)" || bad "wrapper status (rc ${rc})"
wrap ${R} replay --day 20261116 --work ${W}/w5 > ${W}/wr.txt 2>/dev/null
sed -i "s#${W}/w5#@W@/w1#" ${W}/wr.txt; echo "rc 0" >> ${W}/wr.txt
cmp -s ${W}/wr.txt "${FX}/expected/replay_day.ans" && ok "wrapper replay = the driver's replay" || bad "wrapper replay"
wrap ${R} bogus > /dev/null 2>&1; [ $? -eq 64 ] && ok "wrapper: unknown command exit 64" || bad "wrapper unknown command"
# run with no token and no driver run folder: nothing fetched
E=${W}/e; mkdir -p ${E}
wrap ${E} run > ${W}/wrun.txt 2>&1; rc=$?
[ ${rc} -eq 1 ] && grep -q 'no driver run folder' ${W}/wrun.txt && ok "run: no driver run folder, exit 1" || bad "run without folders (rc ${rc}): $(head -2 ${W}/wrun.txt)"
mkdir -p ${E}/var/osa_sip_run_cpp/driver/20261116_080001
( export OSAdata=${E}; OSA_REPO=${W}/x OSA_FINVIZ_CHECK=on bash ${W}/x/automate/osa_sip_finviz_picks.sh run --feed on ) > ${W}/wrun.txt 2>&1; rc=$?
[ ${rc} -eq 0 ] && grep -q 'nothing done (switched off, no token or no new check)' ${W}/wrun.txt && ok "run: no token, nothing done" || bad "run without a token (rc ${rc}): $(tail -2 ${W}/wrun.txt)"
[ ! -e ${E}/var/osa_sip_run_cpp/finviz_check_state.json ] && ok "run: no token, no state written" || bad "run without a token wrote a state"

echo "finviz picks tests: ${pass} passed, ${fail} failed"
[ ${fail} -eq 0 ]
