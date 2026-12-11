#!/bin/bash
# osa_scheduled_steps.sh + the step library (automate/osa_steps), fully offline: a scratch OSAdata / OSA_DATA /
# OSAvar / OSAetc, a fake crontab (a file, through a fake `crontab` on PATH), fake trader / trader manager / core
# tools, a fake clock (OSA_STEPS_NOW). No real crontab, process, broker or ~/osa_data is touched.
#   env -u DISPLAY -u WAYLAND_DISPLAY automate/tests/run_osa_scheduled_steps_tests.sh

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

export OSA_ALERT_MAIL_CMD=/bin/true OSA_ALERT_PUSH_CMD=/bin/true   # never a real alert from a test run
HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$(cd "${HERE}/../.." && pwd)
pass=0; fail=0
W=$(mktemp -d); trap 'rm -rf ${W}' EXIT
ok()  { echo "ok   $1"; pass=$((pass+1)); }
bad() { echo "FAIL $1"; fail=$((fail+1)); }
check() { if eval "$2"; then ok "$1"; else bad "$1"; fi; }

# --- the scratch world
for v in OSAdata OSA_DATA OSAvar OSAetc OSAlogs OSAproc OSAdb OSAprofiles OSAscreeners OSA_CORE OSA_STEPS_DIR \
         OSA_STEPS_VAR OSA_STEPS_NOW OSA_STEP_ID OSA_STEP_RESULTS DRTRADE_GATE CFGFILE; do unset ${v}; done
export OSA_PUBLIC_REPO=${REPO}
export OSAdata=${W}/data OSA_DATA=${W}/data
export OSA_DEV_DATA=${W}/data         # DEV's cores ($OSA_DEV_DATA/cores since 12/04/2026): the same scratch root here
export OSAvar=${W}/data/var OSAetc=${W}/data/etc OSAlogs=${W}/data/logs
mkdir -p ${W}/bin ${W}/state ${W}/lib ${OSAvar} ${OSAetc} ${OSAlogs}
export FAKE_CT=${W}/crontab CALLS=${W}/calls.log FSTATE=${W}/state
cat > ${W}/bin/crontab <<'EOF'
#!/bin/bash
if [ "$1" == "-l" ]; then [ -f "${FAKE_CT}" ] && cat "${FAKE_CT}" || { echo "no crontab" >&2; exit 1; }
elif [ "$1" == "-" ]; then cat > "${FAKE_CT}.new" && mv "${FAKE_CT}.new" "${FAKE_CT}"
else echo "fake crontab: $*" >&2; exit 1; fi
EOF
cat > ${W}/bin/fake_trader_manager.sh <<'EOF'
#!/bin/bash
# --mode M ACTION ...
mode=$2; action=$3
echo "manager ${mode} ${action} ${*:4}" >> "${CALLS}"
case "${action}" in
    status) [ -f "${FSTATE}/${mode}.running" ] ;;
    ensure|start) [ "${FAKE_ENSURE_FAIL:-0}" == "1" ] && exit 1; touch "${FSTATE}/${mode}.running" ;;
    stop) rm -f "${FSTATE}/${mode}.running" ;;
    drain) exit 0 ;;
esac
EOF
cat > ${W}/bin/fake_trader.sh <<'EOF'
#!/bin/bash
echo "trader $*" >> "${CALLS}"
if [ "$1" == "check" ]; then
    echo "paper: account TEST, settled cash 1000.0, ${FAKE_POS:-0} positions, kill switch ${FAKE_KILL:-clear}"
    echo "  open orders at Webull: ${FAKE_ORD:-0}"
fi
EOF
cat > ${W}/bin/fake_core.sh <<'EOF'
#!/bin/bash
echo "core $*" >> "${CALLS}"
case "$1" in
    devcores) echo personal; echo candles ;;
    managers) [ "$2" == "stop" ] && mkdir -p "${OSA_DATA}/cores/$3/var" && date > "${OSA_DATA}/cores/$3/var/managers.off" ;;
esac
EOF
printf '#!/bin/bash\nexit 0\n' > ${W}/bin/gate_yes.sh
chmod +x ${W}/bin/*
export PATH=${W}/bin:${PATH}
export OSA_STEPS_TRADER_MANAGER=${W}/bin/fake_trader_manager.sh OSA_STEPS_TRADER=${W}/bin/fake_trader.sh
export OSA_STEPS_CORE_TOOL=${W}/bin/fake_core.sh DRTRADE_GATE=${W}/bin/gate_yes.sh
# the real steps plus a probe step that counts its runs
cp ${REPO}/automate/osa_steps/*.sh ${W}/lib/
cat > ${W}/lib/probe.sh <<'EOF'
#!/bin/bash
# STEP_ABOUT=test probe
# STEP_LATE_OK=0
# STEP_TIMEOUT=60
echo "probe run $* id ${OSA_STEP_ID}" >> "${PROBE_LOG:-/dev/null}"
sleep "${PROBE_SLEEP:-0}"
exit "${PROBE_RC:-0}"
EOF
export OSA_STEPS_LIBRARY=${W}/lib PROBE_LOG=${W}/probe.log
STEPS=${REPO}/automate/osa_scheduled_steps.sh
Q=${OSAetc}/osa_steps/steps.json
probes() { [ -f ${PROBE_LOG} ] && wc -l < ${PROBE_LOG} || echo 0; }
st() {   # st ID -> its status
    python3 -c "import json,sys; q=json.load(open('${Q}')); print([s['status'] for s in q['steps'] if str(s['id'])=='$1'][0])"
}
at() { OSA_STEPS_NOW="$1" "${@:2}"; }

echo "--- add / list / cancel"
out=$(at "2026-11-12 03:00" ${STEPS} add --at "2026-11-12 03:30" --step probe --note "first" --by test); rc=$?
check "add queues step 1" '[ ${rc} -eq 0 ] && [ "$(st 1)" = pending ] && grep -q "queued step 1" <<< "${out}"'
check "  the queue is in etc/osa_steps (durable), not var/" '[ -f ${OSAetc}/osa_steps/steps.json ] && [ ! -e ${OSAvar}/osa_steps/steps.json ]'
out=$(at "2026-11-12 03:00" ${STEPS} add --at "2026-11-12 03:45" --step probe --dry-run)
check "add --dry-run writes nothing" 'grep -q "DRY RUN" <<< "${out}" && [ $(python3 -c "import json;print(len(json.load(open(\"${Q}\"))[\"steps\"]))") -eq 1 ]'
at "2026-11-12 03:00" ${STEPS} add --at "2026-11-12 03:30" --step probe > /dev/null; rc=$?
check "the same step at the same time is refused" '[ ${rc} -eq 1 ]'
at "2026-11-12 03:00" ${STEPS} add --at "2026-11-12 02:00" --step probe > /dev/null; rc=$?
check "a time in the past is refused" '[ ${rc} -eq 1 ]'
at "2026-11-12 03:00" ${STEPS} add --at "2026-11-12 03:30" --step nosuch > /dev/null; rc=$?
check "an unknown step is refused (64)" '[ ${rc} -eq 64 ]'
at "2026-11-12 03:00" ${STEPS} add --at "12/11 03:30" --step probe > /dev/null; rc=$?
check "a bad time is refused (64)" '[ ${rc} -eq 64 ]'
at "2026-11-12 03:00" ${STEPS} add --at "2026-11-12 03:55" --step resume_paper > /dev/null; rc=$?
check "resume_paper inside 03:50-04:15 is refused at add" '[ ${rc} -eq 1 ]'
at "2026-11-12 03:00" ${STEPS} add --at "2026-11-12 04:00" --step probe --args "--x 1" > /dev/null
out=$(at "2026-11-12 03:00" ${STEPS} list)
check "list shows both" 'grep -q "first" <<< "${out}" && grep -q -- "--x 1" <<< "${out}"'
at "2026-11-12 03:00" ${STEPS} cancel 2 > /dev/null; rc=$?
check "cancel 2" '[ ${rc} -eq 0 ] && [ "$(st 2)" = cancelled ]'
at "2026-11-12 03:00" ${STEPS} cancel 2 > /dev/null; rc=$?
check "a cancelled step cannot be cancelled again" '[ ${rc} -eq 1 ]'
check "list --json is JSON" 'at "2026-11-12 03:00" ${STEPS} list --json | python3 -c "import json,sys; json.load(sys.stdin)"'

echo "--- run"
at "2026-11-12 03:29" ${STEPS} run > /dev/null
check "not yet due at 03:29: left alone" '[ "$(st 1)" = pending ] && [ $(probes) -eq 0 ]'
at "2026-11-12 03:30" ${STEPS} run --dry-run > ${W}/out.log
check "run --dry-run: shows it, runs nothing" 'grep -q "would run step 1" ${W}/out.log && [ "$(st 1)" = pending ] && [ $(probes) -eq 0 ]'
at "2026-11-12 03:30:05" ${STEPS} run > ${W}/out.log
check "due at 03:30: run once, done" '[ "$(st 1)" = done ] && [ $(probes) -eq 1 ]'
check "  results/1.json (rc 0, start, end) + results/1.log" 'python3 -c "import json; r=json.load(open(\"${OSAetc}/osa_steps/results/1.json\")); assert r[\"rc\"]==0 and r[\"start\"] and r[\"end\"] and r[\"status\"]==\"done\"" && grep -q "rc 0" ${OSAetc}/osa_steps/results/1.log'
check "  the runner log has the events" 'grep -q "added 1 probe" ${OSAetc}/osa_steps/runner.log && grep -q "done 1 probe" ${OSAetc}/osa_steps/runner.log'
at "2026-11-12 03:31" ${STEPS} run > /dev/null; at "2026-11-12 03:32" ${STEPS} run > /dev/null
check "never re-run on later minutes" '[ $(probes) -eq 1 ]'

# a failure is never re-run
at "2026-11-12 03:00" ${STEPS} add --at "2026-11-12 05:00" --step probe --note fails > /dev/null   # id 3
PROBE_RC=3 at "2026-11-12 05:00" ${STEPS} run > /dev/null; rc=$?
check "a failing step: failed, runner rc 1" '[ "$(st 3)" = failed ] && [ ${rc} -eq 1 ] && [ $(probes) -eq 2 ]'
at "2026-11-12 05:01" ${STEPS} run > /dev/null
check "  a failed step is never re-run" '[ $(probes) -eq 2 ]'
# timeout
at "2026-11-12 03:00" ${STEPS} add --at "2026-11-12 05:10" --step probe --timeout 1 > /dev/null   # id 4
PROBE_SLEEP=20 at "2026-11-12 05:10" ${STEPS} run > /dev/null
check "a step past its timeout is killed and failed (rc 124)" '[ "$(st 4)" = failed ] && python3 -c "import json; assert json.load(open(\"${OSAetc}/osa_steps/results/4.json\"))[\"rc\"]==124"'

# missed: the machine was down past +10 min
at "2026-11-12 03:00" ${STEPS} add --at "2026-11-12 06:00" --step probe > /dev/null   # id 5
at "2026-11-12 03:00" ${STEPS} add --at "2026-11-12 06:00" --step probe --late-ok 30 --allow-duplicate > /dev/null   # id 6
n0=$(probes)
at "2026-11-12 06:11" ${STEPS} run > ${W}/out.log
check "11 min late: missed, not run late" '[ "$(st 5)" = missed ] && grep -q "missed 5" ${W}/out.log'
check "  --late-ok 30 still runs it" '[ "$(st 6)" = done ] && [ $(probes) -eq $((n0 + 1)) ]'
at "2026-11-12 03:00" ${STEPS} add --at "2026-11-12 07:00" --step probe > /dev/null   # id 7
at "2026-11-12 07:10" ${STEPS} run > /dev/null
check "10 min late (inside the grace): runs" '[ "$(st 7)" = done ]'

# the lock: two overlapping minutes
at "2026-11-12 03:00" ${STEPS} add --at "2026-11-12 08:00" --step probe > /dev/null   # id 8
n0=$(probes)
PROBE_SLEEP=4 OSA_STEPS_NOW="2026-11-12 08:00" ${STEPS} run > ${W}/a.log &
APID=$!
for i in $(seq 1 40); do grep -q '"status": "running"' ${Q} && break; sleep 0.1; done
at "2026-11-12 08:01" ${STEPS} run > ${W}/b.log
check "the second runner sees the lock and does nothing" 'grep -q "another runner holds" ${W}/b.log'
wait ${APID}
check "  the step ran exactly once" '[ "$(st 8)" = done ] && [ $(probes) -eq $((n0 + 1)) ]'
# a step left 'running' (the machine went down under it) is failed, never re-run
python3 - <<EOF
import json; q=json.load(open('${Q}'))
q['steps'].append({'id': 99, 'time': '2026-11-12 08:30', 'ts': 0, 'step': 'probe', 'args': [], 'status': 'running',
                   'start_ts': 0, 'late_ok': 0, 'timeout': 60}); q['next_id'] = 100
json.dump(q, open('${Q}', 'w'))
EOF
n0=$(probes)
at "2026-11-12 08:31" ${STEPS} run > /dev/null
check "a step left running by a dead runner: failed (interrupted), not re-run" '[ "$(st 99)" = failed ] && [ $(probes) -eq ${n0} ]'

echo "--- the node gate"
cat > ${W}/cluster.sh <<'EOF'
PRIMARY_FILESYSTEMS_HOST=prim
PRIMARY_FILESYSTEMS_IP=192.0.2.1
BACKUP_FILESYSTEMS_HOST=back
BACKUP_FILESYSTEMS_IP=192.0.2.2
EOF
printf '#!/bin/bash\necho FALSE\n' > ${W}/bin/failover_no.sh; chmod +x ${W}/bin/failover_no.sh
BACKUP_ENV=(DRTRADE_GATE=${REPO}/automate/drtrade_node_gate.sh CFGFILE=${W}/cluster.sh DRTRADE_GATE_HOST=back
            DRCM_FAILOVER_CHECK=${W}/bin/failover_no.sh DRTRADE_GATE_LOG=${W}/gate.log DRCM_STAT=false)
at "2026-11-12 03:00" ${STEPS} add --at "2026-11-12 09:00" --step probe > /dev/null   # id 100
n0=$(probes)
env "${BACKUP_ENV[@]}" OSA_STEPS_NOW="2026-11-12 09:00" ${STEPS} run > ${W}/out.log
check "on the backup (not failed over) the gate refuses: nothing runs, nothing marked" \
    'grep -q "node gate refused" ${W}/out.log && [ "$(st 100)" = pending ] && [ $(probes) -eq ${n0} ] && grep -q "has not failed over" ${W}/gate.log'
at "2026-11-12 09:00" ${STEPS} run > /dev/null
check "  the primary runs it" '[ "$(st 100)" = done ]'

echo "--- resume_paper"
CRON0=${W}/crontab.unhalted
{ cat ${REPO}/automate/tests/fixtures/osa_models_prod2.crontab; echo; echo '# >>> OCA crontab (open_crypto)'
  echo '*/5 * * * * /home/u/git/open_crypto/automate/oca_run.sh &> /tmp/oca.log'; echo '# <<< OCA crontab'; } > ${CRON0}
halt() {   # halt TAG FILE: prefix the active paper trader ensure lines, as on 11/10
    awk -v p="#HALT_$1# " '!/^[ \t]*#/ && index($0, "osa_trader_manager.sh --mode paper ensure") { print p $0; next } { print }' "$2"
}
reset_world() {
    halt 1110 ${CRON0} > ${FAKE_CT}
    rm -f ${FSTATE}/*.running ${CALLS}; touch ${FSTATE}/dry_run.running
    mkdir -p ${OSA_DATA}/cores/personal/var ${OSA_DATA}/cores/candles/var
    date > ${OSA_DATA}/cores/personal/var/managers.off; date > ${OSA_DATA}/cores/candles/var/managers.off
    rm -rf ${OSA_DATA}/cores/china_timing ${OSA_DATA}/cores/gone
    write_record 1110 personal candles
}
REC=${OSAetc}/osa_steps/halt_record.json
write_record() {   # write_record TAG CORE... (as halt_paper writes it)
    mkdir -p ${OSAetc}/osa_steps
    python3 -c "import json,sys; json.dump({'tag': sys.argv[1], 'time': '2026-11-10 21:00:00', 'cores': sys.argv[2:]}, open('${REC}', 'w'))" "$@"
}
rec_field() { python3 -c "import json; v=json.load(open('${REC}')).get('$1'); print(' '.join(v) if isinstance(v, list) else (v or ''))"; }
reset_world
check "the fake crontab has 2 #HALT_1110# lines" '[ $(grep -c "^#HALT_1110# " ${FAKE_CT}) -eq 2 ]'
at "2026-11-12 03:00" ${STEPS} add --at "2026-11-12 03:30" --step resume_paper --note "Thursday resume" > /dev/null
RID=$(python3 -c "import json; print(json.load(open('${Q}'))['next_id'] - 1)")
at "2026-11-12 03:30" ${STEPS} run > /dev/null
RLOG=${OSAetc}/osa_steps/results/${RID}.log
check "resume_paper via the runner: done" '[ "$(st ${RID})" = done ]'
check "  exactly the HALT prefixes removed (crontab = the unhalted one)" 'cmp -s ${FAKE_CT} ${CRON0}'
check "  the dry run of the edit printed first" 'grep -q "crontab edit (dry run)" ${RLOG} && [ $(grep -n "crontab edit (dry run)" ${RLOG} | cut -d: -f1 | head -1) -lt $(grep -n "removed the #HALT_ prefix" ${RLOG} | cut -d: -f1 | head -1) ]'
check "  a crontab backup in etc/osa_steps/backups" '[ $(ls ${OSAetc}/osa_steps/backups/crontab.resume_paper.* | wc -l) -ge 1 ] && grep -q "^#HALT_1110# " ${OSAetc}/osa_steps/backups/crontab.resume_paper.*'
check "  managers.off removed (both cores)" '[ ! -e ${OSA_DATA}/cores/personal/var/managers.off ] && [ ! -e ${OSA_DATA}/cores/candles/var/managers.off ]'
check "  the dry_run trader manager stopped" 'grep -q "manager dry_run stop" ${CALLS} && [ ! -e ${FSTATE}/dry_run.running ]'
check "  paper ensure called, before the flat check" 'grep -q "manager paper ensure" ${CALLS} && [ $(grep -n "manager paper ensure" ${CALLS} | cut -d: -f1 | head -1) -lt $(grep -n "trader check --mode paper" ${CALLS} | cut -d: -f1 | head -1) ]'
check "  a summary (results/<id>.summary.txt, and in results/<id>.json)" 'grep -q "resume_paper .*OK" ${OSAetc}/osa_steps/results/${RID}.summary.txt && grep -q "positions 0" ${OSAetc}/osa_steps/results/${RID}.json'
check "  the halt record is marked resumed" '[ -n "$(rec_field resumed)" ]'
out=$(at "2026-11-12 03:40" bash ${W}/lib/resume_paper.sh); rc=$?
check "a second resume is a no-op that passes (idempotent)" '[ ${rc} -eq 0 ] && grep -q "already resumed" <<< "${out}" && cmp -s ${FAKE_CT} ${CRON0}'

reset_world
out=$(at "2026-11-12 03:30" bash ${W}/lib/resume_paper.sh --dry-run); rc=$?
check "resume_paper --dry-run changes nothing" '[ ${rc} -eq 0 ] && [ $(grep -c "^#HALT_1110# " ${FAKE_CT}) -eq 2 ] && [ -e ${OSA_DATA}/cores/personal/var/managers.off ] && ! grep -q "paper ensure" ${CALLS} && grep -q "would install the edit" <<< "${out}"'

reset_world
halt other ${FAKE_CT} > /dev/null
sed -i 's|^\(32 5 .*osa_sip_validate.sh .*\)$|#HALT_other# \1|' ${FAKE_CT}
out=$(at "2026-11-12 03:30" bash ${W}/lib/resume_paper.sh --tag 1110 --cores personal); rc=$?
check "--tag 1110 removes only the 1110 prefixes" '[ ${rc} -eq 0 ] && [ $(grep -c "^#HALT_1110# " ${FAKE_CT}) -eq 0 ] && [ $(grep -c "^#HALT_other# " ${FAKE_CT}) -eq 1 ]'
check "--cores personal removes only that managers.off" '[ ! -e ${OSA_DATA}/cores/personal/var/managers.off ] && [ -e ${OSA_DATA}/cores/candles/var/managers.off ]'

reset_world
out=$(FAKE_POS=2 at "2026-11-12 03:30" bash ${W}/lib/resume_paper.sh); rc=$?
check "the flat check with 2 positions fails clearly" '[ ${rc} -eq 1 ] && grep -q "holds 2 position(s): not flat" <<< "${out}" && grep -q "1 FAILED" <<< "${out}"'
reset_world
out=$(FAKE_ORD=3 FAKE_KILL="paper daily loss" at "2026-11-12 03:30" bash ${W}/lib/resume_paper.sh); rc=$?
check "open orders and a kill switch fail too" '[ ${rc} -eq 1 ] && grep -q "3 open order(s)" <<< "${out}" && grep -q "kill switch: paper daily loss" <<< "${out}"'

reset_world
printf '%s\n' "#HALT_1110# 1 1 * * * /home/u/bin/not_osa.sh" >> ${FAKE_CT}
before=$(cat ${FAKE_CT})
out=$(at "2026-11-12 03:30" bash ${W}/lib/resume_paper.sh); rc=$?
check "the guarded edit refuses to un-halt a non-osa_public line: crontab unchanged, no ensure" \
    '[ ${rc} -eq 1 ] && [ "$(cat ${FAKE_CT})" = "${before}" ] && ! grep -qs "paper ensure" ${CALLS}'

echo "--- resume_paper: the halt record decides which dev cores come back on"
reset_world
mkdir -p ${OSA_DATA}/cores/china_timing/var; date > ${OSA_DATA}/cores/china_timing/var/managers.off
write_record 1110 personal
out=$(at "2026-11-12 03:30" bash ${W}/lib/resume_paper.sh); rc=$?
check "a record restores exactly its set (personal on; candles, china_timing stay off)" \
    '[ ${rc} -eq 0 ] && [ ! -e ${OSA_DATA}/cores/personal/var/managers.off ] && [ -e ${OSA_DATA}/cores/candles/var/managers.off ] && [ -e ${OSA_DATA}/cores/china_timing/var/managers.off ]'
reset_world
mkdir -p ${OSA_DATA}/cores/china_timing/var; date > ${OSA_DATA}/cores/china_timing/var/managers.off
rm -f ${REC}
before=$(cat ${FAKE_CT})
out=$(at "2026-11-12 03:30" bash ${W}/lib/resume_paper.sh); rc=$?
check "no record: refused (exit 2), names the cores with managers.off, nothing changed" \
    '[ ${rc} -eq 2 ] && grep -q "no halt record" <<< "${out}" && grep -q "managers.off now: candles china_timing personal" <<< "${out}" && [ "$(cat ${FAKE_CT})" = "${before}" ] && [ -e ${OSA_DATA}/cores/personal/var/managers.off ] && ! grep -qs "paper ensure" ${CALLS}'
out=$(at "2026-11-12 03:30" bash ${W}/lib/resume_paper.sh --cores candles,personal); rc=$?
check "--cores overrides (no record needed): exactly candles + personal" \
    '[ ${rc} -eq 0 ] && [ ! -e ${OSA_DATA}/cores/candles/var/managers.off ] && [ ! -e ${OSA_DATA}/cores/personal/var/managers.off ] && [ -e ${OSA_DATA}/cores/china_timing/var/managers.off ]'
reset_world
write_record 1110 personal gone
out=$(at "2026-11-12 03:30" bash ${W}/lib/resume_paper.sh); rc=$?
check "a recorded core that no longer exists is skipped with a warning" \
    '[ ${rc} -eq 0 ] && grep -q "WARNING - d. core gone no longer exists" <<< "${out}" && [ ! -e ${OSA_DATA}/cores/personal/var/managers.off ] && [ -e ${OSA_DATA}/cores/candles/var/managers.off ]'
reset_world
python3 -c "import json; r=json.load(open('${REC}')); r['resumed']='2026-11-11 03:30:00'; json.dump(r, open('${REC}', 'w'))"
out=$(at "2026-11-12 03:30" bash ${W}/lib/resume_paper.sh); rc=$?
check "a record already used, with new #HALT_ lines (a hand halt): refused" '[ ${rc} -eq 2 ] && grep -q "already used by a resume" <<< "${out}" && [ $(grep -c "^#HALT_1110# " ${FAKE_CT}) -eq 2 ]'
reset_world
out=$(at "2026-11-12 03:30" bash ${W}/lib/resume_paper.sh --tag 0909); rc=$?
check "a record for another tag: refused" '[ ${rc} -eq 2 ] && grep -q "is for tag 1110" <<< "${out}"'

echo "--- the no-switch windows"
reset_world
for t in 03:50 04:14 09:25 09:34 15:50 16:04 19:45 19:50 20:04; do
    out=$(at "2026-11-12 ${t}" bash ${W}/lib/resume_paper.sh); rc=$?
    check "resume_paper at ${t} refused" '[ ${rc} -eq 2 ] && grep -q "no-switch window" <<< "${out}"'
done
out=$(at "2026-11-12 15:55" bash ${W}/lib/halt_paper.sh); rc=$?
check "halt_paper at 15:55 refused" '[ ${rc} -eq 2 ]'
check "  nothing changed by the refusals" '[ $(grep -c "^#HALT_1110# " ${FAKE_CT}) -eq 2 ] && ! grep -qs "paper ensure" ${CALLS}'
for t in 03:49 04:15 09:35 16:05 20:05; do
    out=$(at "2026-11-12 ${t}" bash ${W}/lib/resume_paper.sh --dry-run); rc=$?
    check "resume_paper at ${t} allowed" '[ ${rc} -eq 0 ]'
done
touch ${OSAvar}/osa_update/paused 2>/dev/null || { mkdir -p ${OSAvar}/osa_update; touch ${OSAvar}/osa_update/paused; }
out=$(at "2026-11-12 03:30" bash ${W}/lib/resume_paper.sh); rc=$?
check "refused while osa_update.sh has cron paused" '[ ${rc} -eq 2 ] && grep -q "cron paused" <<< "${out}"'
rm -f ${OSAvar}/osa_update/paused
out=$(env "${BACKUP_ENV[@]}" OSA_STEPS_NOW="2026-11-12 03:30" bash ${W}/lib/resume_paper.sh); rc=$?
check "resume_paper refused by the node gate on the backup" '[ ${rc} -eq 2 ] && grep -q "node gate" <<< "${out}" && [ $(grep -c "^#HALT_1110# " ${FAKE_CT}) -eq 2 ]'

echo "--- halt_paper"
cp ${CRON0} ${FAKE_CT}; rm -f ${FSTATE}/*.running ${CALLS} ${OSA_DATA}/cores/*/var/managers.off; touch ${FSTATE}/paper.running
out=$(FAKE_POS=1 at "2026-11-12 21:00" bash ${W}/lib/halt_paper.sh --tag 1112); rc=$?
check "halt_paper with an open position is refused" '[ ${rc} -eq 2 ] && cmp -s ${FAKE_CT} ${CRON0}'
out=$(at "2026-11-12 21:00" bash ${W}/lib/halt_paper.sh --tag 1112); rc=$?
check "halt_paper: done" '[ ${rc} -eq 0 ]'
check "  the 2 paper ensure lines halted, nothing else changed" '[ $(grep -c "^#HALT_1112# " ${FAKE_CT}) -eq 2 ] && cmp -s <(sed "s/^#HALT_1112# //" ${FAKE_CT}) ${CRON0}'
check "  paper manager drained, then stopped" 'grep -q "manager paper drain" ${CALLS} && grep -q "manager paper stop --wait 300" ${CALLS} && [ ! -e ${FSTATE}/paper.running ]'
check "  managers.off for the dev cores" '[ -e ${OSA_DATA}/cores/personal/var/managers.off ] && [ -e ${OSA_DATA}/cores/candles/var/managers.off ]'
check "  the halt record has the cores that were ON (personal candles), tag 1112" '[ "$(rec_field cores)" = "personal candles" ] && [ "$(rec_field tag)" = 1112 ] && [ -z "$(rec_field resumed)" ]'
cp ${FAKE_CT} ${W}/halted_1112
out=$(at "2026-11-12 21:05" bash ${W}/lib/halt_paper.sh --tag 1112); rc=$?
check "  a second halt is a no-op and keeps the record" '[ ${rc} -eq 0 ] && cmp -s ${FAKE_CT} ${W}/halted_1112 && [ "$(rec_field cores)" = "personal candles" ]'
out=$(at "2026-11-12 21:10" bash ${W}/lib/resume_paper.sh --tag 1112); rc=$?
check "resume_paper undoes halt_paper exactly (crontab and the recorded cores)" '[ ${rc} -eq 0 ] && cmp -s ${FAKE_CT} ${CRON0} && [ ! -e ${OSA_DATA}/cores/personal/var/managers.off ] && [ ! -e ${OSA_DATA}/cores/candles/var/managers.off ]'
# a core already off when halt_paper runs is not recorded, so the resume leaves it off
rm -f ${FSTATE}/*.running ${OSA_DATA}/cores/*/var/managers.off; touch ${FSTATE}/paper.running
date > ${OSA_DATA}/cores/candles/var/managers.off
out=$(at "2026-11-13 21:00" bash ${W}/lib/halt_paper.sh --tag 1113); rc=$?
check "halt_paper records only the cores ON (candles was off already)" '[ ${rc} -eq 0 ] && [ "$(rec_field cores)" = personal ] && ls ${OSAetc}/osa_steps/backups/halt_record.*.json > /dev/null 2>&1'
out=$(at "2026-11-13 21:10" bash ${W}/lib/resume_paper.sh); rc=$?
check "  and the resume turns on personal only" '[ ${rc} -eq 0 ] && [ ! -e ${OSA_DATA}/cores/personal/var/managers.off ] && [ -e ${OSA_DATA}/cores/candles/var/managers.off ]'

echo "--- preflight / report"
G=${W}/git; mkdir -p ${G}
git init -q --bare ${G}/remote.git && git init -q -b main ${G}/repo && mkdir -p ${G}/repo/python/osa_sip/osa_sip/broker
printf '# settings.py\n' > ${G}/repo/python/osa_sip/osa_sip/broker/settings.py
git -C ${G}/repo add -A && git -C ${G}/repo -c user.email=t@t -c user.name=t commit -qm one && git -C ${G}/repo remote add server ${G}/remote.git && git -C ${G}/repo push -q server main
mkdir -p ${OSAetc}/osa_manager ${OSA_DATA}/trading
for m in osa_sip_manager osa_sip_trader_manager_paper osa_news_manager; do echo cpp > ${OSAetc}/osa_manager/${m}; done
echo '{"extended_hours": true}' > ${OSA_DATA}/trading/trade_settings_paper.json
echo '0.50 0.40 0.30 1/100 1' > ${W}/loadavg
halt 1110 ${CRON0} > ${FAKE_CT}
PF=(env OSA_STEPS_GIT_REPO=${G}/repo OSA_STEPS_LOADAVG=${W}/loadavg OSA_STEPS_NOW="2026-11-12 03:23")
out=$("${PF[@]}" bash ${W}/lib/preflight.sh --no-ctl --expect-halt 2 --expect extended_hours=true); rc=$?
check "preflight: all PASS on a good world" '[ ${rc} -eq 0 ] && ! grep -q "^FAIL" <<< "${out}" && grep -q "^PASS  main == server/main" <<< "${out}" && grep -q "^PASS  crontab #HALT_ lines: 2" <<< "${out}"'
echo python > ${OSAetc}/osa_manager/osa_news_manager; mkdir -p ${OSAvar}/osa_manager; touch ${OSAvar}/osa_manager/osa_sip_manager.fallback
echo '12.5 1 1 1/1 1' > ${W}/loadavg
git -C ${G}/repo -c user.email=t@t -c user.name=t commit -qm two --allow-empty
echo '{"extended_hours": true, "bogus_key": 1}' > ${OSA_DATA}/trading/trade_settings_paper.json   # osa_ctl.sh settings-check
out=$("${PF[@]}" bash ${W}/lib/preflight.sh --no-ctl --expect-halt 0 --expect extended_hours=false); rc=$?
for what in "main == server/main" "manager osa_news_manager: C++" "fallback marker" "crontab #HALT_ lines: 2" "extended_hours" "unknown key(s): bogus_key" "1-min load 12.5"; do
    check "preflight FAIL row: ${what}" 'grep "^FAIL" <<< "${out}" | grep -qF "${what}"'
done
check "  preflight exit 1" '[ ${rc} -eq 1 ]'
# settings-check crashes (review dev.md 2): a traceback, a missing osa_ctl.sh, junk lines = a FAIL row, never a pass
echo '{"extended_hours": true}' > ${OSA_DATA}/trading/trade_settings_paper.json
printf '#!/bin/bash\necho "Traceback (most recent call last):" >&2\necho "ImportError: no module" >&2\nexit 1\n' > ${W}/ctl_crash
printf '#!/bin/bash\necho "something odd"\nexit 0\n' > ${W}/ctl_junk
printf '#!/bin/bash\nexit 0\n' > ${W}/ctl_silent
chmod +x ${W}/ctl_crash ${W}/ctl_junk ${W}/ctl_silent
for c in ctl_crash ctl_junk ctl_silent ctl_missing; do
    out=$("${PF[@]}" OSA_STEPS_OSA_CTL=${W}/${c} bash ${W}/lib/preflight.sh --no-ctl --expect extended_hours=true); rc=$?
    check "preflight: settings-check ${c#ctl_} is a FAIL row" '[ ${rc} -eq 1 ] && grep "^FAIL" <<< "${out}" | grep -qF "settings-check did not run cleanly"'
done
out=$("${PF[@]}" bash ${W}/lib/preflight.sh --no-ctl --expect extended_hours=true); rc=$?
check "  the real settings-check on good settings: no such row" '! grep -qF "settings-check did not run cleanly" <<< "${out}" && grep -q "^PASS  paper settings" <<< "${out}"'
out=$(at "2026-11-12 03:23" bash ${W}/lib/report.sh trader-check); rc=$?
check "report trader-check runs the read-only check" '[ ${rc} -eq 0 ] && grep -q "kill switch clear" <<< "${out}"'
out=$(at "2026-11-12 03:23" bash ${W}/lib/report.sh process-check --upload); rc=$?
check "report refuses --upload" '[ ${rc} -eq 64 ]'
out=$(at "2026-11-12 03:23" bash ${W}/lib/report.sh rm-rf); rc=$?
check "report refuses an unknown name" '[ ${rc} -eq 64 ]'

echo "--- osa_ctl check / process check rows"
rows() {   # rows NOW CRONTAB_FILE -> the status rows, one "LEVEL<TAB>name<TAB>detail" a line
    PYTHONPATH=${REPO}/python/osa_sip python3 -c "
import sys, time, datetime
from osa_sip import scheduled_steps as s
now = time.mktime(datetime.datetime.strptime('$1', '%Y-%m-%d %H:%M').timetuple())
for r in s.status_rows(now=now, crontab_text=open('$2').read()): print('\t'.join(r))"
}
out=$(rows "2026-11-12 09:30" ${CRON0})
check "FAIL rows for the missed step 5 and the failed steps 3 / 4" 'grep -q "^FAIL.*step 5 probe missed" <<< "${out}" && grep -q "^FAIL.*step 3 probe failed" <<< "${out}" && grep -q "^FAIL.*step 4 probe failed" <<< "${out}"'
check "  no PASS row while one failed" '! grep -q "^PASS" <<< "${out}"'
# a step's end_ts is the real clock (the runner times the step with time.time(), as PROD osa_scheduled_steps),
# so "24 h later" is two days after today, not after the fake 11/12 clock
out=$(rows "$(date -d '+2 days' '+%Y-%m-%d 09:30')" ${CRON0})
check "after 24 h: PASS" 'grep -q "^PASS.*none missed or failed in 24 h" <<< "${out}"'
at "2026-11-14 09:00" ${STEPS} add --at "2026-11-14 10:00" --step resume_paper --args "--tag 1110" > /dev/null
out=$(rows "2026-11-14 09:50" ${CRON0})
check "an upcoming step is listed (INFO)" 'grep -q "^INFO.*resume_paper at 2026-11-14 10:00 ET (in 10 min)" <<< "${out}"'
check "  due in 10 min with no HALT line to remove: WARN" 'grep -q "^WARN.*resume_paper due in 10 min: preconditions.*no #HALT_1110# crontab line" <<< "${out}"'
halt 1110 ${CRON0} > ${W}/halted_1110
out=$(rows "2026-11-14 09:50" ${W}/halted_1110)
check "  with the HALT lines and the runner line: no WARN" '! grep -q "^WARN" <<< "${out}"'
grep -v 'osa_scheduled_steps.sh run' ${W}/halted_1110 > ${W}/no_runner
out=$(rows "2026-11-14 08:00" ${W}/no_runner)
check "pending steps but no runner line in the crontab: WARN" 'grep -q "^WARN.*no active \"osa_scheduled_steps.sh run\" crontab line" <<< "${out}"'
# osa_ctl.run_checks carries the rows (keys off, no processes)
out=$(cd ${W} && PYTHONPATH=${REPO}/python/osa_sip timeout 120 python3 -c "
import time, datetime
from osa_sip import osa_ctl
now = time.mktime(datetime.datetime.strptime('2026-11-12 09:30', '%Y-%m-%d %H:%M').timetuple())
for r in osa_ctl.run_checks(now=now, crontab_text=open('${CRON0}').read(), procs=[], keys=False):
    if 'scheduled step' in r[1]: print('\t'.join(r))" 2>&1)
check "osa_ctl check shows FAIL for the missed step" 'grep -q "^FAIL.*step 5 probe missed" <<< "${out}"'
# the process checker (admin page) has the same rows in its cron section
out=$(OSA_PROC_CHECK_KEYS=0 OSA_STEPS_NOW= timeout 300 ${REPO}/automate/osa_sip_process_check.sh --no-png --color never 2>&1)
check "the process checker / admin page has the scheduled steps rows" 'grep -q "scheduled step" <<< "${out}"'

echo "--- crontab merge (osa_update.sh merge_crontab): the new line, and the halt guard keeps the halts"
CFUNCS="$(sed -n '/^osa_cron_awk() {/,/^}/p; /^other_jobs() {/,/^}/p; /^unpause_outside() {/,/^}/p; /^merge_crontab() {/,/^}/p' ${REPO}/automate/osa_update.sh)"
mkdir -p ${W}/ustate
# the live crontab before this branch: the old block (no runner line) with the 2 #HALT_1110# lines
grep -v 'osa_scheduled_steps' ${CRON0} | halt 1110 /dev/stdin > ${FAKE_CT}
out=$(env NEW_CRONTAB=${REPO}/automate/tests/fixtures/osa_models_prod2.crontab STATE=${W}/ustate REPO_REAL=${W}/none LOGFILE=/dev/null \
      BLOCK_START='# >>> OSA crontab' BLOCK_END='# <<< OSA crontab' bash -c 'log() { echo "$*"; }; '"${CFUNCS}"'; merge_crontab'); rc=$?
check "merge accepted" '[ ${rc} -eq 0 ]'
check "  the merged crontab runs osa_scheduled_steps.sh run every minute (gated)" 'grep -q "^\* \* \* \* \* .*\${DRTRADE_GATE:-true} osa_scheduled_steps.sh || exit 0; .*automate/osa_scheduled_steps.sh run &> .*osa_scheduled_steps_cron.log$" ${FAKE_CT}'
check "  the 2 #HALT_1110# lines stay halted" '[ $(grep -c "^#HALT_1110# " ${FAKE_CT}) -eq 2 ] && grep -q "Kept the halt on 2" <<< "${out}"'
check "  the OCA line kept" 'grep -q "open_crypto/automate/oca_run.sh" ${FAKE_CT}'

echo "--- the default queue is empty"
check "the repo ships no queue file" '[ -z "$(git -C ${REPO} ls-files | grep -E "osa_steps/steps.json|steps\.json$")" ]'

echo; echo "${pass} passed, ${fail} failed"
[ ${fail} -eq 0 ]
