#!/bin/bash
#
# run_osa_alert_gap_tests.sh - the 11/23 alert gaps on a scratch OSA_DATA with stub senders (nothing is mailed or
# pushed, no production file or process is touched): automate/osa_alert.sh (open / quiet / sig / event / clear /
# mute), osa_cron_alert.sh (fail, recover, --propose), osa_scheduled_steps.sh's step alerts, osa_sip_process_check.sh's
# FAIL alert, osa_core_engine.sh ensure (died, will not start, recovered) and osa_objrepl.sh watch / send (watch: also
# the standby's gap files, through a fake ssh).
#   automate/tests/run_osa_alert_gap_tests.sh          exit 0 all pass, 1 a failure

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
W=$(mktemp -d "${TMPDIR:-/tmp}/osa_alert_gap.XXXXXX")
trap 'pkill -f "${W}/" 2> /dev/null; rm -rf "${W}"' EXIT
export OSAdata=${W}/data OSAvar=${W}/data/var OSAlogs=${W}/data/logs OSAetc=${W}/data/etc OSAproc=${W}/data/proc
export OSA_DATA=${OSAdata} OSA_ALERT_STATE=${W}/data/var/osa_alerts
mkdir -p ${OSAvar} ${OSAlogs} ${OSAetc} ${OSAproc} ${W}/sent
cat > ${W}/mail <<EOF
#!/bin/bash
if [ "\$1" == "--sms" ]; then cat > /dev/null; echo sms >> ${W}/sent/count; exit 0; fi
{ echo "SUBJECT \$1"; cat; } > ${W}/sent/mail.\$(date +%s%N); echo mail >> ${W}/sent/count
EOF
cat > ${W}/push <<EOF
#!/bin/bash
{ cat; echo; } >> ${W}/sent/push.txt; echo push >> ${W}/sent/count
EOF
chmod +x ${W}/mail ${W}/push
export OSA_ALERT_MAIL_CMD=${W}/mail OSA_ALERT_PUSH_CMD=${W}/push
A=${REPO}/automate/osa_alert.sh
FAILS=0
ok()   { echo "PASS $*"; }
bad()  { echo "FAIL $*"; FAILS=$((FAILS + 1)); }
pushes() { grep -c '' ${W}/sent/push.txt 2> /dev/null || echo 0; }
expect_push() {   # expect_push N TEXT-PATTERN WHAT
    local n=$(pushes)
    if [ "$n" -eq "$1" ] && { [ -z "$2" ] || tail -n 1 ${W}/sent/push.txt | grep -q -- "$2"; }; then ok "$3"
    else bad "$3 (pushes ${n}, want $1; last: $(tail -n 1 ${W}/sent/push.txt 2> /dev/null))"; fi
}

# ---- osa_alert.sh
echo "body line" | ${A} open k1 "thing broke" --sig a; expect_push 1 "thing broke: body line" "open sends"
echo "body" | ${A} open k1 "thing broke" --sig a; [ $? -eq 3 ] && expect_push 1 "" "open again within quiet: quiet" || bad "quiet exit"
echo "body" | ${A} open k1 "thing broke" --sig b; expect_push 2 "" "open with a new sig: sent"
${A} clear k1 "fine now"; expect_push 3 "recovered" "clear of an open key: recovered"
${A} clear k1 "fine now"; expect_push 3 "" "clear again: nothing"
echo x | ${A} event k2 "died"; echo x | ${A} event k2 "died"; expect_push 4 "died" "event once per quiet window"
${A} clear k2 "x"; expect_push 4 "" "clear of an event key: nothing"
touch ${OSA_ALERT_STATE}/k3.mute; echo x | ${A} open k3 "muted"; [ $? -eq 3 ] && expect_push 4 "" "muted key: not sent" || bad "mute exit"
echo x | ${A} open 'bad key' "x" > /dev/null 2>&1; [ $? -eq 64 ] && ok "bad key refused" || bad "bad key"
grep -q 'mail.*' <(ls ${W}/sent) && grep -q "^SUBJECT OSA $(hostname -s): thing broke" ${W}/sent/mail.* && ok "email subject" || bad "email subject"

# ---- osa_cron_alert.sh
C=${REPO}/automate/osa_cron_alert.sh
echo "job said ERROR x" > ${OSAlogs}/j.log
${C} job1 2 ${OSAlogs}/j.log; [ $? -eq 2 ] && expect_push 5 "cron job job1 FAILED (exit 2)" "cron failure alerts, keeps the exit code" || bad "cron rc"
${C} job1 2 ${OSAlogs}/j.log; expect_push 5 "" "cron failure again: quiet"
${C} job1 0 ${OSAlogs}/j.log; expect_push 6 "recovered" "cron success after a failure: recovered"
${C} job1 0 ${OSAlogs}/j.log; expect_push 6 "" "cron success: nothing"
${C} job2 1 ${OSAlogs}/j.log --ok 0,1; expect_push 6 "" "--ok code: nothing"
cat > ${W}/cron.txt <<'EOF'
MAILTO=""
# a comment
*/5 * * * * flock -n /h/osa_objrepl_hub/send.lock /h/git/osa_prod/automate/osa_objrepl.sh send --run >> /h/osa_data/logs/osa_objrepl_send.log 2>&1
30 20 * * * ${DRTRADE_GATE:-/h/git/osa_prod/automate/drtrade_node_gate.sh} osa_archive.sh || exit 0; /h/git/osa_prod/automate/osa_archive.sh &> /h/osa_data/logs/osa_archive_cron.log
* * * * * /h/git/osa_prod/automate/osa_sip_manager.sh ensure &> /h/osa_data/logs/m.log
0 1 * * * /h/git/oca_prod/x.sh &> /h/oca.log
EOF
P=$(OSA_REPO=/h/git/osa_prod ${C} --propose ${W}/cron.txt 2> /dev/null)
printf '%s\n' "${P}" | grep -q 'osa_archive_cron.log; /h/git/osa_prod/automate/osa_cron_alert.sh osa_archive $? /h/osa_data/logs/osa_archive_cron.log$' \
    && ok "propose wraps a job line" || bad "propose wrap"
[ $(printf '%s\n' "${P}" | grep -c osa_cron_alert) -eq 1 ] && ok "propose leaves ensure / send / other projects alone" || bad "propose skip"
printf '%s\n' "${P}" | grep -q '^3-58/5 .*flock -n /h/osa_objrepl_hub/watch.lock /h/git/osa_prod/automate/osa_objrepl.sh watch >> /h/osa_data/logs/osa_objrepl_watch.log 2>&1$' \
    && ok "propose adds the watch line" || bad "propose watch"

# ---- osa_scheduled_steps.sh (a stub runner binary)
F=${W}/repo; mkdir -p ${F}/automate ${F}/cpp/bin ${F}/bash/env
cp ${REPO}/automate/{osa_alert.sh,osa_scheduled_steps.sh,osa_sip_process_check.sh,osa_core_engine.sh,osa_objrepl.sh} ${F}/automate/
cp ${REPO}/bash/env/set_vars.sh ${REPO}/bash/env/make_osa_dirs.sh ${F}/bash/env/
printf '#!/bin/bash\nexit 0\n' > ${F}/cpp/bin/osa_scheduled_steps; chmod +x ${F}/cpp/bin/osa_scheduled_steps
mkdir -p ${OSAetc}/osa_steps
echo '{"steps":[{"id":1,"step":"old","status":"failed","time":"2026-11-01 01:00","reason":"exit 1"}]}' > ${OSAetc}/osa_steps/steps.json
export DRTRADE_GATE=/bin/true
OSA_REPO=${F} ${F}/automate/osa_scheduled_steps.sh run; expect_push 6 "" "steps: first run seeds, no alert for old failures"
echo '{"steps":[{"id":1,"step":"old","status":"failed"},{"id":2,"step":"premarket_ready","status":"failed","time":"2026-11-23 02:30","reason":"exit 1"},{"id":3,"step":"x","status":"done"}]}' > ${OSAetc}/osa_steps/steps.json
OSA_REPO=${F} ${F}/automate/osa_scheduled_steps.sh run; expect_push 7 "scheduled step premarket_ready FAILED" "steps: a new failed step alerts"
OSA_REPO=${F} ${F}/automate/osa_scheduled_steps.sh run; expect_push 7 "" "steps: once per step"

# ---- osa_sip_process_check.sh (a stub checker writing one FAIL row, then none)
cat > ${F}/cpp/bin/osa_proc_check <<'EOF'
#!/bin/bash
d=${OSAproc}/admin/osa_process_checking/sip; mkdir -p $d
if [ -f ${OSAvar}/pc_fail ]; then
    printf 'date,time,category,check,status,detail\n2026-11-23,09:31,schedule,open run,FAIL,no run 09:30\n' > $d/sip_process_check_20261123.csv; exit 1
fi
printf 'date,time,category,check,status,detail\n2026-11-23,09:31,schedule,open run,PASS,ok\n' > $d/sip_process_check_20261123.csv; exit 0
EOF
chmod +x ${F}/cpp/bin/osa_proc_check
touch ${OSAvar}/pc_fail
OSA_REPO=${F} ${F}/automate/osa_sip_process_check.sh --quiet; [ $? -eq 1 ] && expect_push 8 "SIP process check FAIL: 2026-11-23 open run" "process check FAIL alerts" || bad "proc rc"
sleep 1; OSA_REPO=${F} ${F}/automate/osa_sip_process_check.sh --quiet; expect_push 8 "" "process check same FAIL: quiet"
rm -f ${OSAvar}/pc_fail; sleep 1
OSA_REPO=${F} ${F}/automate/osa_sip_process_check.sh --quiet; expect_push 9 "recovered" "process check clean: recovered"

# ---- osa_core_engine.sh ensure (stub daemons named like the real ones)
mkdir -p ${OSAvar}/osa_core_engine; echo main > ${OSAvar}/osa_core_engine/cores.txt
printf '#!/bin/bash\nexec -a "$0" sleep 300\n' > ${W}/daemon; chmod +x ${W}/daemon
for b in osa_market_feed osa_market osa_core_eval; do cp ${W}/daemon ${F}/cpp/bin/$b; done
printf '%s\n' 'OSA_ALPACA_X=1' > ${F}/automate/osa_market_keys.sh
E="env OSA_REPO=${F} OSA_ENGINE_BOOT_GRACE_SEC=0 ${F}/automate/osa_core_engine.sh"
${E} ensure; expect_push 9 "" "engine: first start (no pid files) does not alert"
mkdir -p ${OSAvar}/osa_core_engine/main; echo "$(date +%s)" > ${OSAvar}/osa_core_engine/main/heartbeat
kill $(cat ${OSAvar}/osa_core_engine/run/market.pid); sleep 0.3
${E} ensure; expect_push 10 "core engine market died, restarted" "engine: a died process alerts once"
kill $(cat ${OSAvar}/osa_core_engine/run/market.pid); sleep 0.3
mv ${F}/cpp/bin/osa_market ${F}/cpp/bin/osa_market.x
${E} ensure; expect_push 11 "core engine market DOWN, will not start" "engine: died again and will not start: no 2nd died alert, one DOWN alert"
${E} ensure; [ $(pushes) -le 11 ] && ok "engine: will-not-start alert is open, not repeated" || bad "engine repeat"
mv ${F}/cpp/bin/osa_market.x ${F}/cpp/bin/osa_market
${E} ensure; ${E} ensure; tail -n 1 ${W}/sent/push.txt | grep -q "recovered" && ok "engine: running again: recovered" || bad "engine recovered ($(tail -n 1 ${W}/sent/push.txt))"
${E} stop all > /dev/null; ${E} ensure; tail -n 1 ${W}/sent/push.txt | grep -q "recovered" && ok "engine: a planned stop does not alert" || bad "engine planned stop"
${E} stop all > /dev/null

# ---- osa_objrepl.sh watch / send (stub objrepl, hub lock files in the scratch folder)
export OSA_OBJREPL_HUB=${W}/hub; mkdir -p ${W}/hub ${OSA_DATA}/db/objrepl/hub; touch ${OSA_DATA}/db/objrepl/hub/objrepl.conf
# 11/24/2026: a fake ssh (never the standby): it runs the remote command under a scratch HOME (the standby's
# ~/osa_objrepl_hub/NAME/.repl_spool/gaps), notes its arguments, and fails like ssh (255) while ${W}/ssh_down exists
mkdir -p ${W}/standby/osa_objrepl_hub/realtime/.repl_spool ${W}/standby/osa_objrepl_hub/news/.repl_spool
cat > ${W}/ssh <<EOF
#!/bin/bash
echo "\$*" >> ${W}/ssh.args
[ -f ${W}/ssh_down ] && exit 255
HOME=${W}/standby bash -c "\${@: -1}"
EOF
chmod +x ${W}/ssh
export OSA_OBJREPL_SSH=${W}/ssh
printf '#!/bin/bash\necho "OK primary stub"\n' > ${F}/cpp/bin/objrepl; chmod +x ${F}/cpp/bin/objrepl
echo '{}' > ${OSAlogs}/osa_objrepl_check_remote_2026-11-22.json
R="env OSA_REPO=${F} ${F}/automate/osa_objrepl.sh"
n0=$(pushes)
${R} watch > /dev/null; [ $(pushes) -eq ${n0} ] && ok "watch: hub lock free once: no alert yet" || bad "watch first"
${R} watch > /dev/null; tail -n 1 ${W}/sent/push.txt | grep -q "replication hub DOWN" && ok "watch: free twice: hub DOWN" || bad "watch down"
( flock 9; sleep 3 ) 9> ${W}/hub/hub.lock & sleep 0.3
${R} watch > /dev/null; tail -n 1 ${W}/sent/push.txt | grep -q "recovered" && ok "watch: lock held again: recovered" || bad "watch recovered"
wait
printf '#!/bin/bash\necho "FAIL primary: lag 900s"; exit 2\n' > ${F}/cpp/bin/objrepl
( flock 9; sleep 3 ) 9> ${W}/hub/hub.lock & sleep 0.3
${R} watch > /dev/null; tail -n 1 ${W}/sent/push.txt | grep -q "replication hub check: FAIL primary" && ok "watch: hub check FAIL alerts" || bad "watch check"
wait
touch -d '3 days ago' ${OSAlogs}/osa_objrepl_check_remote_2026-11-22.json
printf '#!/bin/bash\necho "OK primary stub"\n' > ${F}/cpp/bin/objrepl
( flock 9; sleep 3 ) 9> ${W}/hub/hub.lock & sleep 0.3
${R} watch > /dev/null; grep -q "replication check-remote not running" ${W}/sent/push.txt && ok "watch: stale check-remote alerts" || bad "watch stale"
wait
# ---- osa_objrepl.sh watch: the standby's gap files (11/24/2026)
G=${W}/standby/osa_objrepl_hub/realtime/.repl_spool/gaps
watch_held() { ( flock 9; sleep 3 ) 9> ${W}/hub/hub.lock & sleep 0.3; ${R} watch > ${W}/watch.out; wait; }
watch_held; grep -q "no standby gap" ${W}/watch.out && ok "watch: no gap file: no gap" || bad "watch no gap ($(cat ${W}/watch.out))"
grep -q -- "-o BatchMode=yes .*backup grep -H . ~/osa_objrepl_hub/\*/.repl_spool/gaps" ${W}/ssh.args \
    && ok "watch: read-only ssh to the check-remote host (backup), BatchMode" || bad "watch ssh args ($(tail -n 1 ${W}/ssh.args))"
: > ${G}; n0=$(pushes)
watch_held; [ $(pushes) -eq ${n0} ] && grep -q "no standby gap" ${W}/watch.out && ok "watch: an empty gap file: no alert" || bad "watch empty gap"
echo "20261123 72926 72928 1414" > ${G}
watch_held; tail -n 1 ${W}/sent/push.txt | grep -q "replication standby GAP (1 day(s))" && ok "watch: a gap on the standby alerts" || bad "watch gap ($(tail -n 1 ${W}/sent/push.txt))"
grep -q "realtime/.repl_spool/gaps:20261123 72926 72928 1414" ${W}/sent/mail.* && ok "watch: the gap alert names the gap file and its line" || bad "watch gap body"
n1=$(pushes)
watch_held; [ $(pushes) -eq ${n1} ] && ok "watch: the same gap again: quiet" || bad "watch gap quiet"
echo "20261123 72926 72928 1500" > ${G}; echo "20261124 10 12 3" > ${W}/standby/osa_objrepl_hub/news/.repl_spool/gaps
watch_held; tail -n 1 ${W}/sent/push.txt | grep -q "replication standby GAP (2 day(s))" && ok "watch: the gaps changed: alerts again" || bad "watch gap changed"
touch ${W}/ssh_down; n2=$(pushes)
watch_held; [ $(pushes) -eq ${n2} ] && grep -q "not reached (exit 255)" ${W}/watch.out && ok "watch: standby not reached: no alert, no recovery" || bad "watch ssh down ($(cat ${W}/watch.out))"
rm -f ${W}/ssh_down ${W}/standby/osa_objrepl_hub/news/.repl_spool/gaps; : > ${G}
watch_held; tail -n 1 ${W}/sent/push.txt | grep -q "recovered" && ok "watch: the gap files empty again: recovered" || bad "watch gap recovered ($(tail -n 1 ${W}/sent/push.txt))"
n3=$(pushes)
watch_held; [ $(pushes) -eq ${n3} ] && ok "watch: still no gap: nothing" || bad "watch gap clear again"

mkdir -p ${OSA_DATA}/flags; echo db/learning > ${OSA_DATA}/flags/replicate
printf '#!/bin/bash\nexit 3\n' > ${F}/cpp/bin/osa_learn_db; chmod +x ${F}/cpp/bin/osa_learn_db
${R} send --run > /dev/null; [ $? -eq 1 ] && tail -n 1 ${W}/sent/push.txt | grep -q "replication send FAILED" && ok "send failure alerts" || bad "send"
printf '#!/bin/bash\nexit 0\n' > ${F}/cpp/bin/osa_learn_db
${R} send --run > /dev/null; tail -n 1 ${W}/sent/push.txt | grep -q "recovered" && ok "send works again: recovered" || bad "send recovered"

echo
[ ${FAILS} -eq 0 ] && { echo "all passed"; exit 0; }
echo "${FAILS} failed"; exit 1
