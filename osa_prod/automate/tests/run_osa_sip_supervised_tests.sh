#!/bin/bash
# run_osa_sip_supervised_tests.sh: the production SIP manager runs the every-minute jobs that were crontab lines
# (cpp/osa_managers/supervised_jobs.h, 12/04/2026). cpp/bin/osa_sip_manager replay (a fake clock and fake children)
# on a scratch data root, ticks at +1 s, +3 s, +62 s and +64 s:
#   on           each of the 6 jobs starts once a minute (twice in the four ticks), {repo} filled in its args too
#   state.json   "supervised" lists the 6 needles (osa_ready / the steps' checks read it)
#   paused       $OSAvar/osa_update/paused: none start (osa_update.sh stops and starts those managers itself)
#   off          config "supervised_jobs": false: none start, state lists none
# and automate/osa_sip_job.sh: --alert appends to $OSAlogs/NAME_cron.log and hands the exit code to
# osa_cron_alert.sh; --keys sources osa_keys.sh first. Alerts stubbed (OSA_ALERT_MAIL_CMD / OSA_ALERT_PUSH_CMD=/bin/true).
#
#   automate/tests/run_osa_sip_supervised_tests.sh

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$(cd "${HERE}/../.." && pwd)
BIN=${OSA_SIP_MANAGER_BIN:-${REPO}/cpp/bin/osa_sip_manager}
[ -x "${BIN}" ] || { echo "FAIL no ${BIN} (cmake --build cpp/build --target osa_sip_manager)"; exit 1; }
W=$(mktemp -d "${TMPDIR:-/tmp}/osa_sip_supervised.XXXXXX")
trap 'rm -rf "${W}"' EXIT
pass=0; fail=0
ok()  { echo "ok   $1"; pass=$((pass+1)); }
bad() { echo "FAIL $1"; fail=$((fail+1)); }

T=1796400000            # Thu 2026-12-03 11:00 ET (a market day; the jobs run on every day anyway)
replay() {              # replay NAME [config json]: the four ticks on a fresh root; W/NAME/out, W/NAME/mgr/state.json
    local n=$1 D=${W}/$1/data
    mkdir -p "${D}/cores/main" "${W}/$1/mgr" "${W}/$1/logs" "${W}/$1/home"
    echo '{"production": "main", "cores": {"main": {}}}' > "${D}/cores/registry.json"
    [ -n "$2" ] && echo "$2" > "${W}/$1/mgr/config.json"
    [ "${n}" == "paused" ] && mkdir -p "${D}/var/osa_update" && touch "${D}/var/osa_update/paused"
    {
        echo "{\"op\": \"init\", \"manager\": \"sip\", \"now\": ${T}, \"dir\": \"${W}/$1/mgr\", \"data\": \"${D}\", \"repo\": \"${W}/repo\", \"log_dir\": \"${W}/$1/logs\", \"log_file\": \"${W}/$1/logs/mgr.log\"}"
        for i in 1 3 62 64; do echo "{\"op\": \"tick\", \"now\": $((T + i))}"; done
        echo '{"op": "quit"}'
    } | env -i PATH=/usr/bin:/bin HOME=${W}/$1/home TZ=America/New_York OSA_DATA=${D} OSAdata=${D} OSA_REPO=${W}/repo \
        OSA_ALERT_MAIL_CMD=/bin/true OSA_ALERT_PUSH_CMD=/bin/true timeout 60 "${BIN}" replay > "${W}/$1/out" 2>&1
}
spawns() { grep -o "\"argv\": \[\"[^]]*$2[^]]*\]" "${W}/$1/out" | wc -l; }
needles() { python3 -c "import json,sys; print(len(json.load(open(sys.argv[1])).get('supervised', [])))" "${W}/$1/mgr/state.json" 2>/dev/null; }

replay on
for p in "osa_news_manager.sh\", \"ensure" "osa_core_engine.sh\", \"ensure" "osa_scheduled_steps.sh\", \"run" \
         "--model\", \"tam\", \"ensure" "--model\", \"fam\", \"ensure" "osa_core.sh\", \"promote-due"; do
    n=$(spawns on "${p}")
    [ "${n}" == "2" ] && ok "on: ${p//\\\"/} started once a minute" || bad "on: ${p//\\\"/} started ${n} times (want 2)"
done
grep -q "\"${W}/repo/automate/osa_sip_job.sh\", \"--keys\", \"--\", \"${W}/repo/automate/osa_hold_manager.sh\"" "${W}/on/out" \
    && ok "on: {repo} filled in the args" || bad "on: {repo} not filled in the args"
[ "$(needles on)" == "6" ] && ok "on: state.json lists 6 supervised needles" || bad "on: state.json supervised: $(needles on)"

replay paused
n=$(grep -c "osa_news_manager.sh\|osa_scheduled_steps.sh\|osa_sip_job.sh" "${W}/paused/out")
[ "${n}" == "0" ] && ok "paused (osa_update): none started" || bad "paused: ${n} supervised starts"

replay off '{"supervised_jobs": false}'
n=$(grep -c "osa_news_manager.sh\|osa_scheduled_steps.sh\|osa_sip_job.sh" "${W}/off/out")
[ "${n}" == "0" ] && ok "off: none started" || bad "off: ${n} supervised starts ($(head -c 300 "${W}/off/out"))"
[ "$(needles off)" == "0" ] && ok "off: state.json lists none" || bad "off: state.json supervised: $(needles off)"

# osa_sip_job.sh on a fake repo
R=${W}/fakerepo; mkdir -p ${R}/automate ${W}/logs
cp "${REPO}/automate/osa_sip_job.sh" ${R}/automate/
echo 'export FAKE_KEY=k1' > ${R}/automate/osa_keys.sh
printf '#!/bin/bash\necho "alert $1 rc=$2 log=$3" >> %s/alerts.txt\nexit $2\n' "${W}" > ${R}/automate/osa_cron_alert.sh
chmod +x ${R}/automate/*.sh
out=$(OSA_REPO=${R} OSAlogs=${W}/logs ${R}/automate/osa_sip_job.sh --alert osa_core_promote -- bash -c 'echo promoted; exit 3')
rc=$?
[ ${rc} -eq 3 ] && ok "osa_sip_job --alert: the job's exit code (3)" || bad "osa_sip_job --alert: rc ${rc}"
grep -q promoted ${W}/logs/osa_core_promote_cron.log && [ -z "${out}" ] && ok "osa_sip_job --alert: output appended to osa_core_promote_cron.log" \
    || bad "osa_sip_job --alert: log $(cat ${W}/logs/osa_core_promote_cron.log 2>&1)"
grep -q "alert osa_core_promote rc=3 log=${W}/logs/osa_core_promote_cron.log" ${W}/alerts.txt \
    && ok "osa_sip_job --alert: osa_cron_alert.sh NAME rc LOG" || bad "osa_sip_job --alert: $(cat ${W}/alerts.txt 2>&1)"
out=$(OSA_REPO=${R} ${R}/automate/osa_sip_job.sh --keys -- bash -c 'echo "key=${FAKE_KEY}"')
[ "${out}" == "key=k1" ] && ok "osa_sip_job --keys: osa_keys.sh sourced first" || bad "osa_sip_job --keys: ${out}"
OSA_REPO=${R} ${R}/automate/osa_sip_job.sh --bogus > /dev/null; rc=$?
[ ${rc} -eq 64 ] && ok "osa_sip_job: a bad option exits 64" || bad "osa_sip_job bad option: rc ${rc}"

echo "sip supervised jobs tests: ${pass} passed, ${fail} failed"
[ ${fail} -eq 0 ]
