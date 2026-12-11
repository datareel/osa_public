#!/bin/bash
#
# run_osa_update_tests.sh - automate/osa_update.sh on a FAKE checkout in a scratch folder: stub managers, stub dev
# cores (cpp/bin/osa_core), fake jobs this test starts itself, a fake crontab program (OSA_UPDATE_CRONTAB), a fake
# cmake on PATH and a local bare git remote. The real crontab, the real managers and every process this test did not
# start are never touched (the jobs are found under the fake checkout only; the cleanup signals the pids its own jobs
# wrote).
#   run_osa_update_tests.sh [WORK]
# Checks: the guards (a flatten window, a no-switch window), status, stop --dry-run (changes nothing), stop (cron
# paused with only the OSA lines tagged and the OCA lines kept, the pause marker, the managers drained and stopped, the
# dev core recorded and turned off, the safe-to-abort job stopped at once, the must-finish job waited for and then
# stopped, both recorded), a second stop refused, start (the crontab back byte for byte, the managers and the core
# started, both jobs running again with their arguments), update --no-build (a fast-forward pull), the build install
# (only the changed binary moved in, the old one kept), the --crontab merge keeping the OCA block and a #HALT_ line,
# the early close guards (2026-11-27: 12:55 / 16:50 flattens, the moved no-switch window), the node gate failing
# closed on a DRCM node without its script, a failed build after a pull (sources put back) and a partial install
# (the binaries already moved in put back), start --crontab un-pausing exactly the lines stop paused outside the OSA
# block (the objrepl hub block; a pause without the record), and a manager instance its lock files do not name (a fake
# supervisor + manager + osa_news_hot worker on a replaced cpp/bin binary): stop stops it whole and never records the
# worker, start (cron still paused) stops one found alive first, start without a stop only warns.
# Exit 0 all passed, 1 a failure.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

# never a real alert (mail, text, Pushover) from a test run
export OSA_ALERT_MAIL_CMD=/bin/true OSA_ALERT_PUSH_CMD=/bin/true
OSA_REPO_REAL=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
WORK=${1:-$(mktemp -d /tmp/osa_update_test.XXXXXX)}
T=${WORK}/upd
rm -rf "${T}" && mkdir -p "${T}" || exit 1
PASS=0
FAILS=0
ok() { PASS=$((PASS + 1)); }
bad() { FAILS=$((FAILS + 1)); echo "FAIL $*"; }
check() { if eval "$2"; then ok; else bad "$1"; fi; }

# ---- the fake world
REMOTE=${T}/remote.git
FAKE=${T}/osa_prod
DATA=${T}/data
mkdir -p ${DATA} ${T}/mgr ${T}/cores ${T}/pids ${T}/bin
git init -q --bare -b master ${REMOTE}
git clone -q ${REMOTE} ${FAKE} 2> /dev/null
mkdir -p ${FAKE}/automate ${FAKE}/bash/env ${FAKE}/cpp/bin
cp ${OSA_REPO_REAL}/bash/env/set_vars.sh ${OSA_REPO_REAL}/bash/env/make_osa_dirs.sh ${FAKE}/bash/env/
cp ${OSA_REPO_REAL}/automate/osa_update.sh ${FAKE}/automate/
# stub managers: state files in ${T}/mgr/<wrapper><args>
for w in osa_sip_manager.sh osa_trader_manager.sh osa_sip_regression_manager.sh osa_news_manager.sh osa_hold_manager.sh; do
    cat > ${FAKE}/automate/${w} <<EOF
#!/bin/bash
k=\$(basename \$0); a=(); for x in "\$@"; do case "\$x" in status|drain|stop|start|ensure) c=\$x ;; *) a+=("\$x") ;; esac; done
k=\${k}\$(echo "\${a[*]}" | tr -d ' -' | sed 's/wait60//')
case \$c in
    status) [ -f ${T}/mgr/\$k.running ] ;;
    drain) touch ${T}/mgr/\$k.drained; echo "\$k drain" >> ${T}/mgr/log ;;
    stop) rm -f ${T}/mgr/\$k.running; echo "\$k stop" >> ${T}/mgr/log ;;
    start) touch ${T}/mgr/\$k.running; echo "\$k start" >> ${T}/mgr/log ;;
esac
EOF
done
touch ${T}/mgr/osa_sip_manager.sh.running ${T}/mgr/osa_trader_manager.shmodepaper.running ${T}/mgr/osa_news_manager.sh.running
cat > ${FAKE}/cpp/bin/osa_core <<EOF
#!/bin/bash
case "\$1 \$2" in
    "devcores "*) echo c1; echo c2 ;;
    "managers status") [ -f ${T}/cores/\$3.off ] && echo "\$3: off (managers.off)" || echo "\$3: on" ;;
    "managers stop") touch ${T}/cores/\$3.off; echo "\$3: managers.off written" ;;
    "managers start") rm -f ${T}/cores/\$3.off; echo "\$3: on" ;;
esac
EOF
touch ${T}/cores/c2.off          # c2 is off already: it must stay off
for j in osa_trader.sh osa_sip_validate.sh; do       # a must-finish job and a safe-to-abort one
    cat > ${FAKE}/automate/${j} <<EOF
#!/bin/bash
echo \$\$ > ${T}/pids/${j}.\$\$
echo "\$*" > ${T}/pids/${j}.args
trap 'exit 130' INT TERM
for i in \$(seq 1 600); do sleep 1; done
EOF
done
chmod +x ${FAKE}/automate/*.sh ${FAKE}/cpp/bin/osa_core
cat > ${T}/bin/fakecrontab <<EOF
#!/bin/bash
if [ "\$1" = "-l" ]; then [ -f ${T}/crontab.txt ] && cat ${T}/crontab.txt || exit 1; else cat > ${T}/crontab.txt; fi
EOF
cat > ${T}/bin/cmake <<EOF
#!/bin/bash
if [ "\$1" = "--build" ]; then [ -n "\${FAKE_CMAKE_FAIL}" ] && exit 1; d=\$(cat "\$2/bin_dir"); printf 'new x\n' > \$d/osa_x; printf 'same y\n' > \$d/osa_y; chmod +x \$d/*; exit 0; fi
for a in "\$@"; do case "\$a" in -B*) b=\${a#-B} ;; -DOSA_BIN_DIR=*) o=\${a#-DOSA_BIN_DIR=} ;; esac; done
[ -z "\$b" ] && b=\$(printf '%s\n' "\$@" | sed -n '/^-B\$/{n;p}')
mkdir -p "\$b"; echo "\$o" > "\$b/bin_dir"
EOF
chmod +x ${T}/bin/*
cat > ${T}/crontab.txt <<EOF
CRON_TZ=America/New_York
# >>> OSA crontab
*/5 4-19 * * 1-5 ${HOME}/git/osa_prod/automate/osa_trader.sh cycle --mode paper > /dev/null 2>&1
* * * * * ${HOME}/git/osa_prod/automate/osa_sip_manager.sh ensure > /dev/null 2>&1
#HALT_1120# * * * * * ${HOME}/git/osa_prod/automate/osa_trader_manager.sh --mode paper ensure > /dev/null 2>&1
30 5 * * * ${HOME}/git/osa_prod/cpp/bin/osa_news_learn_db --nightly > /dev/null 2>&1
# <<< OSA crontab
# >>> OCA crontab
*/5 * * * * ${HOME}/git/oca_prod/automate/oca_run.sh > /dev/null 2>&1
# <<< OCA crontab
0 3 * * * /usr/local/bin/backup.sh
EOF
cp ${T}/crontab.txt ${T}/crontab.orig
(cd ${FAKE} && git add -A && git commit -q -m "fake osa_prod" && git push -q origin master 2> /dev/null)

env_run() {     # the update tool in the fake world (never the real crontab, data or checkout)
    env -u OSAvar -u OSAlogs -u OSAetc -u OSAproc -u OSAdb -u OSA_UPDATE_SELF PATH=${T}/bin:${PATH} OSAdata=${DATA} \
        OSA_REPO=${FAKE} OSA_PRODUCTION_REPO=${FAKE} OSA_UPDATE_CRONTAB=${T}/bin/fakecrontab DRTRADE_GATE=/nonexistent \
        OSA_DRCM_CLUSTER_INFO=${T}/no_cluster_info OSA_UPDATE_ABORT_GRACE=2 OSA_UPDATE_STRAY_GRACE=2 "$@"
}
# the real calendar (cpp/bin/osa_calendar: the built-in early closes, 2026-11-27 at 13:00) for the early close guards
if [ -x ${OSA_REPO_REAL}/cpp/bin/osa_calendar ]; then cp ${OSA_REPO_REAL}/cpp/bin/osa_calendar ${FAKE}/cpp/bin/; else bad "no cpp/bin/osa_calendar: build cpp first (make osa_calendar)"; fi
# a stand-in core engine: ensure leaves a mark
cat > ${FAKE}/automate/osa_core_engine.sh <<EOF
#!/bin/bash
[ "\$1" = "ensure" ] && touch ${T}/engine.ensured
EOF
chmod +x ${FAKE}/automate/osa_core_engine.sh
start_jobs() {
    (cd ${T} && setsid -f bash ${FAKE}/automate/osa_trader.sh cycle --mode paper < /dev/null > /dev/null 2>&1)
    (cd ${T} && setsid -f bash ${FAKE}/automate/osa_sip_validate.sh --run 1 < /dev/null > /dev/null 2>&1)
    for i in $(seq 1 50); do [ $(ls ${T}/pids/*.[0-9]* 2> /dev/null | wc -l) -ge 2 ] && break; sleep 0.1; done
}
live_pids() {   # live_pids NAME: the pids our own fake job NAME wrote that still run
    local f p
    for f in ${T}/pids/$1.[0-9]*; do [ -f "${f}" ] || continue; p=${f##*.}; kill -0 ${p} 2> /dev/null && echo ${p}; done
}
cleanup() {     # only our own fake jobs (their pid files) and programs run from the fake checkout's cpp/bin
    local f p
    for f in ${T}/pids/*.[0-9]*; do [ -f "${f}" ] || continue; p=${f##*.}; kill -TERM ${p} 2> /dev/null; done
    pkill -TERM -f "^${FAKE}/cpp/bin/" 2> /dev/null
}
trap cleanup EXIT

# ---- the guards
out=$(env_run OSA_UPDATE_CLOCK="3 15 49 00" bash ${FAKE}/automate/osa_update.sh stop --wait 300 2>&1); rc=$?
check "flatten window refused" '[ ${rc} -eq 1 ] && [[ "${out}" == *"15:55 trader flatten"* ]]'
out=$(env_run OSA_UPDATE_CLOCK="3 09 30 00" bash ${FAKE}/automate/osa_update.sh stop --wait 0 2>&1); rc=$?
check "no-switch window refused" '[ ${rc} -eq 1 ] && [[ "${out}" == *"no-switch window 09:25-09:35"* ]]'
check "a refusal changes nothing" 'cmp -s ${T}/crontab.txt ${T}/crontab.orig && [ ! -f ${DATA}/var/osa_update/paused ]'
out=$(env_run OSA_UPDATE_CLOCK="6 15 52 00" bash ${FAKE}/automate/osa_update.sh stop --dry-run --wait 0 2>&1); rc=$?
check "a weekend is not guarded (dry run)" '[ ${rc} -eq 0 ]'
# an early close day (2026-11-27, 13:00): the flattens move to 12:55 and 16:50 (to 17:00), as the trader manager's
out=$(env_run OSA_UPDATE_CLOCK="5 12 40 00 2026-11-27" bash ${FAKE}/automate/osa_update.sh update --wait 300 2>&1); rc=$?
check "early close: the 12:55 flatten refused" '[ ${rc} -eq 1 ] && [[ "${out}" == *"12:55 trader flatten"* ]]'
out=$(env_run OSA_UPDATE_CLOCK="5 16 44 00 2026-11-27" bash ${FAKE}/automate/osa_update.sh stop --wait 300 2>&1); rc=$?
check "early close: the 16:50 flatten refused" '[ ${rc} -eq 1 ] && [[ "${out}" == *"16:50 trader flatten"* ]]'
out=$(env_run OSA_UPDATE_CLOCK="5 16 58 00 2026-11-27" bash ${FAKE}/automate/osa_update.sh stop --wait 0 2>&1); rc=$?
check "early close: the moved no-switch window" '[ ${rc} -eq 1 ] && [[ "${out}" == *"no-switch window 16:45-17:05"* ]]'
out=$(env_run OSA_UPDATE_CLOCK="5 15 49 00 2026-11-27" bash ${FAKE}/automate/osa_update.sh stop --wait 300 2>&1); rc=$?
check "early close: the fixed 15:55 still guarded" '[ ${rc} -eq 1 ] && [[ "${out}" == *"15:55 trader flatten"* ]]'
out=$(env_run OSA_UPDATE_CLOCK="4 12 40 00 2026-11-26" bash ${FAKE}/automate/osa_update.sh update --dry-run --wait 300 2>&1); rc=$?
check "a normal day at 12:40 is not guarded (dry run)" '[ ${rc} -eq 0 ]'
check "the early close refusals change nothing" 'cmp -s ${T}/crontab.txt ${T}/crontab.orig && [ ! -f ${DATA}/var/osa_update/paused ]'
check "bad options" 'env_run bash ${FAKE}/automate/osa_update.sh stop --wait x > /dev/null 2>&1; [ $? -eq 64 ]'
check "core-update refused" 'env_run bash ${FAKE}/automate/osa_update.sh core-update --core c1 > /dev/null 2>&1; [ $? -eq 64 ]'
check "github refused" 'env_run bash ${FAKE}/automate/osa_update.sh update --remote github > /dev/null 2>&1; [ $? -eq 64 ]'

# ---- status and the dry run
start_jobs
out=$(env_run bash ${FAKE}/automate/osa_update.sh status 2>&1)
check "status: 2 jobs, the managers" '[[ "${out}" == *"Running OSA jobs: 2"* ]] && [[ "${out}" == *"Manager sip: running"* ]] && [[ "${out}" == *"Manager trader.paper: running"* ]]'
out=$(env_run OSA_UPDATE_CLOCK="3 11 00 00" bash ${FAKE}/automate/osa_update.sh stop --dry-run 2>&1); echo "${out}" > ${T}/dryrun.txt
check "dry run: the OSA lines, the jobs and their classes" '[ $(grep -c "^    .*osa_prod/" <<< "${out}") -eq 3 ] && [[ "${out}" == *"(finish,"*"osa_trader.sh cycle --mode paper"* ]] && [[ "${out}" == *"(abort,"*"osa_sip_validate.sh --run 1"* ]]'
check "dry run changes nothing" 'cmp -s ${T}/crontab.txt ${T}/crontab.orig && [ ! -f ${DATA}/var/osa_update/paused ] && [ -n "$(live_pids osa_trader.sh)" ] && [ ! -f ${T}/mgr/log ]'

# ---- stop
P1=$(live_pids osa_trader.sh); P2=$(live_pids osa_sip_validate.sh)
out=$(env_run OSA_UPDATE_CLOCK="3 11 00 00" bash ${FAKE}/automate/osa_update.sh stop --wait 3 --grace 2 2>&1); rc=$?
check "stop rc 0" '[ ${rc} -eq 0 ]'
check "cron paused: 3 OSA lines tagged, the rest as it was" '[ $(grep -c "^#OSA_PAUSED# " ${T}/crontab.txt) -eq 3 ] && diff <(sed "s/^#OSA_PAUSED# //" ${T}/crontab.txt) ${T}/crontab.orig > /dev/null && grep -q "^\*/5 \* \* \* \* .*oca_run.sh" ${T}/crontab.txt && grep -q "^0 3 \* \* \* /usr/local/bin/backup.sh" ${T}/crontab.txt'
check "the halted line keeps its halt" 'grep -q "^#HALT_1120# " ${T}/crontab.txt'
check "the pause marker" '[ -f ${DATA}/var/osa_update/paused ]'
check "managers drained then stopped" 'grep -q "^osa_sip_manager.sh drain" ${T}/mgr/log && grep -q "^osa_sip_manager.sh stop" ${T}/mgr/log && grep -q "^osa_trader_manager.shmodepaper stop" ${T}/mgr/log && grep -q "^osa_news_manager.sh stop" ${T}/mgr/log && ! grep -q "modelive" ${T}/mgr/log'
check "dev core c1 off and recorded, c2 not recorded" '[ -f ${T}/cores/c1.off ] && grep -qx c1 ${DATA}/var/osa_update/cores.stopped && ! grep -qx c2 ${DATA}/var/osa_update/cores.stopped'
check "both jobs stopped" '! kill -0 ${P1} 2> /dev/null && ! kill -0 ${P2} 2> /dev/null'
check "both jobs recorded" '[ $(wc -l < ${DATA}/var/osa_update/stopped.list) -eq 2 ]'
check "the abort job went first, the finish job was waited for" '[[ "${out}" == *"Waiting up to 3s for 1 must-finish"* ]]'
out=$(env_run OSA_UPDATE_CLOCK="3 11 00 00" bash ${FAKE}/automate/osa_update.sh stop --wait 0 2>&1); rc=$?
check "a second stop is refused" '[ ${rc} -eq 1 ] && [[ "${out}" == *"have not been restarted yet"* ]]'
out=$(env_run bash ${FAKE}/automate/osa_update.sh status 2>&1)
check "status while paused" '[[ "${out}" == *"Cron: PAUSED"* ]] && [[ "${out}" == *"Manager sip: stopped by osa_update.sh"* ]] && [[ "${out}" == *"Dev cores stopped by osa_update.sh: c1"* ]]'

# ---- start
rm -f ${T}/pids/*.[0-9]*
out=$(env_run bash ${FAKE}/automate/osa_update.sh start 2>&1); rc=$?
for i in $(seq 1 50); do [ $(ls ${T}/pids/*.[0-9]* 2> /dev/null | wc -l) -ge 2 ] && break; sleep 0.1; done
check "start rc 0" '[ ${rc} -eq 0 ]'
check "the crontab is back byte for byte" 'cmp -s ${T}/crontab.txt ${T}/crontab.orig'
check "no pause marker" '[ ! -f ${DATA}/var/osa_update/paused ]'
check "the stopped managers started (only those)" '[ -f ${T}/mgr/osa_sip_manager.sh.running ] && [ -f ${T}/mgr/osa_trader_manager.shmodepaper.running ] && [ -f ${T}/mgr/osa_news_manager.sh.running ] && [ ! -f ${T}/mgr/osa_trader_manager.shmodelive.running ]'
check "c1 on again, c2 still off" '[ ! -f ${T}/cores/c1.off ] && [ -f ${T}/cores/c2.off ]'
check "both jobs running again with their arguments" '[ -n "$(live_pids osa_trader.sh)" ] && [ -n "$(live_pids osa_sip_validate.sh)" ] && [ "$(cat ${T}/pids/osa_trader.sh.args)" = "cycle --mode paper" ] && [ "$(cat ${T}/pids/osa_sip_validate.sh.args)" = "--run 1" ]'
cleanup

# ---- start leaves a cron owned job (osa_repl_hub: cron's flock line starts it) to cron, and restarts the others
printf '#!/bin/bash\necho $$ > %s/pids/osa_repl_hub.$$\n' "${T}" > ${FAKE}/cpp/bin/osa_repl_hub
chmod +x ${FAKE}/cpp/bin/osa_repl_hub
rm -f ${T}/pids/*.[0-9]*
mkdir -p ${DATA}/var/osa_update
printf '%s\t%s\t%s\n' "osa_repl_hub primary" "${T}" "$(printf '%q ' ${FAKE}/cpp/bin/osa_repl_hub primary --data ${DATA})" \
    "osa_sip_validate.sh --run 1" "${T}" "$(printf '%q ' bash ${FAKE}/automate/osa_sip_validate.sh --run 1)" > ${DATA}/var/osa_update/stopped.list
out=$(env_run bash ${FAKE}/automate/osa_update.sh start 2>&1); rc=$?
for i in $(seq 1 50); do [ -n "$(live_pids osa_sip_validate.sh)" ] && break; sleep 0.1; done
sleep 0.3
check "start: the hub left to cron, the other job restarted" '[ ${rc} -eq 0 ] && [[ "${out}" == *"Left to cron"*"osa_repl_hub primary"* ]] && ! ls ${T}/pids/osa_repl_hub.* > /dev/null 2>&1 && [ -n "$(live_pids osa_sip_validate.sh)" ] && [ ! -e ${DATA}/var/osa_update/stopped.list ]'
cleanup
rm -f ${FAKE}/cpp/bin/osa_repl_hub

# ---- update: a fast-forward pull, no build
(cd ${T} && git clone -q ${REMOTE} other 2> /dev/null && cd other && echo "v2" > version.txt && git add version.txt && git commit -q -m v2 && git push -q origin master 2> /dev/null)
NEW=$(git -C ${T}/other rev-parse HEAD)
out=$(env_run OSA_UPDATE_CLOCK="3 11 00 00" bash ${FAKE}/automate/osa_update.sh update --no-build --wait 0 2>&1); rc=$?
check "update --no-build: pulled" '[ ${rc} -eq 0 ] && [ "$(git -C ${FAKE} rev-parse HEAD)" = "${NEW}" ]'
check "update: crontab back, no marker" 'cmp -s ${T}/crontab.txt ${T}/crontab.orig && [ ! -f ${DATA}/var/osa_update/paused ]'

# ---- the build install (the fake cmake makes osa_x changed, osa_y the same)
printf 'old x\n' > ${FAKE}/cpp/bin/osa_x; printf 'same y\n' > ${FAKE}/cpp/bin/osa_y; chmod +x ${FAKE}/cpp/bin/osa_x ${FAKE}/cpp/bin/osa_y
YI=$(stat -c %i ${FAKE}/cpp/bin/osa_y)
out=$(env_run OSA_UPDATE_CLOCK="3 11 00 00" bash ${FAKE}/automate/osa_update.sh update --no-pull --wait 0 2>&1); rc=$?
check "build: rc 0, one binary installed" '[ ${rc} -eq 0 ] && [[ "${out}" == *"Installed 1 changed binary"* ]]'
check "build: the new osa_x, the old one kept, osa_y untouched" '[ "$(cat ${FAKE}/cpp/bin/osa_x)" = "new x" ] && [ "$(cat ${DATA}/var/osa_update/bin.prev/osa_x)" = "old x" ] && [ "$(stat -c %i ${FAKE}/cpp/bin/osa_y)" = "${YI}" ] && [ ! -e ${FAKE}/cpp/bin/.osa_x.new ]'

# ---- the --crontab merge: the OSA block replaced, the OCA block and the halt kept
cat > ${T}/new.crontab <<EOF
# >>> OSA crontab
*/5 4-19 * * 1-5 ${HOME}/git/osa_prod/automate/osa_trader.sh cycle --mode paper > /dev/null 2>&1
* * * * * ${HOME}/git/osa_prod/automate/osa_trader_manager.sh --mode paper ensure > /dev/null 2>&1
35 20 * * 1-5 ${HOME}/git/osa_prod/automate/osa_forecast_fit.sh > /dev/null 2>&1
# <<< OSA crontab
EOF
out=$(env_run bash ${FAKE}/automate/osa_update.sh start --crontab ${T}/new.crontab 2>&1); rc=$?
check "merge: rc 0" '[ ${rc} -eq 0 ]'
check "merge: the new block, the halt kept, OCA + backup lines kept" 'grep -q "osa_forecast_fit.sh" ${T}/crontab.txt && ! grep -q "osa_sip_manager.sh ensure" ${T}/crontab.txt && grep -q "^#HALT_1120# .*osa_trader_manager.sh --mode paper ensure" ${T}/crontab.txt && grep -q "oca_run.sh" ${T}/crontab.txt && grep -q "backup.sh" ${T}/crontab.txt && grep -q "^CRON_TZ=" ${T}/crontab.txt'
sed -i 's/--mode paper ensure/--mode paper ensure --x/' ${T}/new.crontab
cp ${T}/crontab.txt ${T}/crontab.before
out=$(env_run bash ${FAKE}/automate/osa_update.sh start --crontab ${T}/new.crontab 2>&1); rc=$?
check "merge refused when a halted line changed" '[ ${rc} -eq 1 ] && cmp -s ${T}/crontab.txt ${T}/crontab.before'

# ---- the node gate fails closed on a DRCM node without its gate script (the same rule as osa_steps/_lib.sh)
ST=${DATA}/var/osa_update
touch ${T}/cluster_info
rm -f ${T}/mgr/osa_sip_manager.sh.running ${T}/engine.ensured
date > ${ST}/manager.sip.stopped; echo market > ${ST}/engine.stopped
out=$(env_run OSA_DRCM_CLUSTER_INFO=${T}/cluster_info bash ${FAKE}/automate/osa_update.sh start 2>&1); rc=$?
check "gate missing on a DRCM node: the manager and the engine refused" '[ ${rc} -eq 0 ] && [ ! -f ${T}/mgr/osa_sip_manager.sh.running ] && [ ! -f ${T}/engine.ensured ] && [[ "${out}" == *"fails closed"* ]]'
date > ${ST}/manager.sip.stopped; echo market > ${ST}/engine.stopped
out=$(env_run bash ${FAKE}/automate/osa_update.sh start 2>&1); rc=$?
check "no gate and not a DRCM node: both started" '[ ${rc} -eq 0 ] && [ -f ${T}/mgr/osa_sip_manager.sh.running ] && [ -f ${T}/engine.ensured ]'

# ---- a failed build after a pull: the sources go back to the commit before the pull
cp ${T}/crontab.txt ${T}/crontab.before
OLD=$(git -C ${FAKE} rev-parse HEAD)
(cd ${T}/other && git pull -q origin master 2> /dev/null; echo "v3" > version.txt && git commit -q -am v3 && git push -q origin master 2> /dev/null)
out=$(env_run FAKE_CMAKE_FAIL=1 OSA_UPDATE_CLOCK="3 11 00 00" bash ${FAKE}/automate/osa_update.sh update --wait 0 2>&1); rc=$?
check "failed build: rc 1, sources back to the old commit" '[ ${rc} -eq 1 ] && [ "$(git -C ${FAKE} rev-parse HEAD)" = "${OLD}" ] && [ "$(cat ${FAKE}/version.txt)" = "v2" ] && [[ "${out}" == *"Sources put back"* ]]'
check "failed build: cron resumed, no marker" 'cmp -s ${T}/crontab.txt ${T}/crontab.before && [ ! -f ${ST}/paused ]'

# ---- an install that fails part way: the binaries already moved in are put back
printf 'old x\n' > ${FAKE}/cpp/bin/osa_x; printf 'older y\n' > ${FAKE}/cpp/bin/osa_y
mkdir -p ${FAKE}/cpp/bin/.osa_y.new         # the mv of osa_y fails (a folder in the way)
out=$(env_run OSA_UPDATE_CLOCK="3 11 00 00" bash ${FAKE}/automate/osa_update.sh update --no-pull --wait 0 2>&1); rc=$?
check "partial install: rc 1, osa_x put back, osa_y untouched" '[ ${rc} -eq 1 ] && [ "$(cat ${FAKE}/cpp/bin/osa_x)" = "old x" ] && [ "$(cat ${FAKE}/cpp/bin/osa_y)" = "older y" ] && [[ "${out}" == *"Put back the old binaries of this install: osa_x"* ]]'
rm -rf ${FAKE}/cpp/bin/.osa_y.new

# ---- start --crontab un-pauses the lines stop paused OUTSIDE the OSA block (11/23/2026: the objrepl hub block's
# three osa_objrepl.sh lines stayed paused after the merge), exactly those: a line paused before the stop stays paused
cat > ${T}/crontab.txt <<EOF
CRON_TZ=America/New_York
# >>> OSA crontab
*/5 4-19 * * 1-5 ${HOME}/git/osa_prod/automate/osa_trader.sh cycle --mode paper > /dev/null 2>&1
# <<< OSA crontab
# >>> OSA objrepl hub
* * * * * flock -n ${T}/hub.lock ${HOME}/git/osa_prod/automate/osa_objrepl.sh hub primary > /dev/null 2>&1
* * * * * ${HOME}/git/osa_prod/automate/osa_objrepl.sh send > /dev/null 2>&1
*/5 * * * * ${HOME}/git/osa_prod/automate/osa_objrepl.sh check-remote > /dev/null 2>&1
# <<< OSA objrepl hub
#OSA_PAUSED# 0 2 * * * ${HOME}/git/osa_prod/automate/osa_old_job.sh > /dev/null 2>&1
# >>> OCA crontab
*/5 * * * * ${HOME}/git/oca_prod/automate/oca_run.sh > /dev/null 2>&1
# <<< OCA crontab
EOF
cp ${T}/crontab.txt ${T}/crontab.hub
cat > ${T}/new2.crontab <<EOF
# >>> OSA crontab
*/5 4-19 * * 1-5 ${HOME}/git/osa_prod/automate/osa_trader.sh cycle --mode paper > /dev/null 2>&1
35 20 * * 1-5 ${HOME}/git/osa_prod/automate/osa_forecast_fit.sh > /dev/null 2>&1
# <<< OSA crontab
EOF
out=$(env_run OSA_UPDATE_CLOCK="3 11 00 00" bash ${FAKE}/automate/osa_update.sh stop --wait 0 2>&1); rc=$?
check "hub: stop pauses the 3 objrepl lines outside the block and records exactly them" '[ ${rc} -eq 0 ] && [ $(grep -c "^#OSA_PAUSED# .*osa_objrepl.sh" ${T}/crontab.txt) -eq 3 ] && [ $(wc -l < ${ST}/paused.outside) -eq 3 ] && [ $(grep -c "osa_objrepl.sh" ${ST}/paused.outside) -eq 3 ] && [[ "${out}" == *"(3 outside the OSA block)"* ]]'
out=$(env_run bash ${FAKE}/automate/osa_update.sh start --crontab ${T}/new2.crontab 2>&1); rc=$?
check "hub: start --crontab un-pauses the 3 objrepl lines byte for byte" '[ ${rc} -eq 0 ] && diff <(grep "osa_objrepl.sh" ${T}/crontab.txt) <(grep "osa_objrepl.sh" ${T}/crontab.hub) > /dev/null && [[ "${out}" == *"Resumed 3 OSA line(s) paused outside the OSA block"* ]]'
check "hub: the new block merged, the line paused before the stop still paused, OCA kept, record gone" 'grep -q "osa_forecast_fit.sh" ${T}/crontab.txt && [ "$(grep -c "^#OSA_PAUSED# " ${T}/crontab.txt)" = 1 ] && grep -q "^#OSA_PAUSED# .*osa_old_job.sh" ${T}/crontab.txt && grep -q "^\*/5 \* \* \* \* .*oca_run.sh" ${T}/crontab.txt && [ ! -e ${ST}/paused.outside ] && [ ! -e ${ST}/paused ]'
# a pause recorded by an older osa_update.sh (no paused.outside): every paused line outside the block is un-paused
sed '/osa_objrepl.sh/s/^/#OSA_PAUSED# /' ${T}/crontab.hub > ${T}/crontab.txt
date > ${ST}/paused; rm -f ${ST}/paused.outside
out=$(env_run bash ${FAKE}/automate/osa_update.sh start --crontab ${T}/new2.crontab 2>&1); rc=$?
check "hub: a pause without the record un-pauses every paused line outside the block" '[ ${rc} -eq 0 ] && [ $(grep -c "^[*/0-9]* .*osa_objrepl.sh" ${T}/crontab.txt) -eq 3 ] && ! grep -q "^#OSA_PAUSED# " ${T}/crontab.txt'
# no stop before: a start --crontab touches no paused line outside the block
sed '/osa_objrepl.sh send/s/^/#OSA_PAUSED# /' ${T}/crontab.hub > ${T}/crontab.txt
out=$(env_run bash ${FAKE}/automate/osa_update.sh start --crontab ${T}/new2.crontab 2>&1); rc=$?
check "hub: no stop recorded: paused lines outside the block are left as they are" '[ ${rc} -eq 0 ] && grep -q "^#OSA_PAUSED# .*osa_objrepl.sh send" ${T}/crontab.txt && grep -q "^#OSA_PAUSED# .*osa_old_job.sh" ${T}/crontab.txt'
# the plain resume (no --crontab) still puts the crontab back and drops the record
cp ${T}/crontab.hub ${T}/crontab.txt
sed -i '/osa_old_job.sh/d' ${T}/crontab.txt; cp ${T}/crontab.txt ${T}/crontab.hub2
env_run OSA_UPDATE_CLOCK="3 11 00 00" bash ${FAKE}/automate/osa_update.sh stop --wait 0 > /dev/null 2>&1
env_run bash ${FAKE}/automate/osa_update.sh start > /dev/null 2>&1; rc=$?
check "hub: a plain start puts the crontab back as it was, the record gone" '[ ${rc} -eq 0 ] && cmp -s ${T}/crontab.txt ${T}/crontab.hub2 && [ ! -e ${ST}/paused.outside ]'

# ---- a manager instance its lock files do not name (11/23/2026: an old news manager supervisor + manager + its
# osa_news_hot worker kept running a replaced binary next to the new one): stop stops the whole instance and never
# records its worker as a job; start stops one found alive while cron is still paused
cp ${T}/crontab.orig ${T}/crontab.txt
cp "$(command -v bash)" ${FAKE}/cpp/bin/osa_news_manager       # the "manager program" (exe cpp/bin/osa_news_manager)
cp "$(command -v sleep)" ${FAKE}/cpp/bin/osa_news_hot          # its worker child
chmod +x ${FAKE}/cpp/bin/osa_news_manager ${FAKE}/cpp/bin/osa_news_hot
cat > ${T}/stray_sup.sh <<EOF
echo \$\$ > ${T}/pids/stray_sup.\$\$
${FAKE}/cpp/bin/osa_news_manager ${T}/stray_mgr.sh &
wait
EOF
cat > ${T}/stray_mgr.sh <<EOF
echo \$\$ > ${T}/pids/stray_mgr.\$\$
${FAKE}/cpp/bin/osa_news_hot 600 &
echo \$! > ${T}/pids/stray_hot.\$!
wait
EOF
start_stray() {
    rm -f ${T}/pids/stray_*
    (cd ${T} && setsid -f ${FAKE}/cpp/bin/osa_news_manager ${T}/stray_sup.sh < /dev/null > /dev/null 2>&1)
    for i in $(seq 1 50); do [ -n "$(live_pids stray_hot)" ] && break; sleep 0.1; done
}
stray_alive() { [ -n "$(live_pids stray_sup)$(live_pids stray_mgr)$(live_pids stray_hot)" ]; }
replace_bin() { cp ${FAKE}/cpp/bin/osa_news_manager ${FAKE}/cpp/bin/.osa_news_manager.new && mv -f ${FAKE}/cpp/bin/.osa_news_manager.new ${FAKE}/cpp/bin/osa_news_manager; }
start_stray
replace_bin                     # the install moves a new binary over it: the instance runs a deleted (replaced) file
check "stray: the instance runs (supervisor, manager, worker)" '[ -n "$(live_pids stray_sup)" ] && [ -n "$(live_pids stray_mgr)" ] && [ -n "$(live_pids stray_hot)" ]'
out=$(env_run bash ${FAKE}/automate/osa_update.sh status 2>&1)
check "stray: status lists it as a replaced binary" '[[ "${out}" == *"Manager process pid $(live_pids stray_sup) "*"osa_news_manager (replaced binary)"* ]]'
out=$(env_run OSA_UPDATE_CLOCK="3 11 00 00" bash ${FAKE}/automate/osa_update.sh stop --wait 0 2>&1); rc=$?
check "stray: stop rc 0, the whole instance stopped" '[ ${rc} -eq 0 ] && ! stray_alive && [[ "${out}" == *"Stopping a manager instance still running after the managers"*"osa_news_manager (replaced binary)"* ]]'
check "stray: its worker is not recorded as a job" '! grep -q "osa_news_hot" ${ST}/stopped.list 2> /dev/null && [[ "${out}" != *"Stopping pid "*"osa_news_hot"* ]]'
# an instance that starts while cron is paused (left from before the start): start stops it, then starts
start_stray
check "stray: a second instance runs before the start" 'stray_alive'
out=$(env_run bash ${FAKE}/automate/osa_update.sh start 2>&1); rc=$?
check "stray: start stops it first, then resumes" '[ ${rc} -eq 0 ] && ! stray_alive && [[ "${out}" == *"Stopping a manager instance left from before the start"* ]] && cmp -s ${T}/crontab.txt ${T}/crontab.orig && [ ! -f ${ST}/paused ]'
check "stray: start restarted no osa_news_hot worker" '[[ "${out}" != *"Restarted: osa_news_hot"* ]] && [ -z "$(pgrep -f "^${FAKE}/cpp/bin/osa_news_hot")" ]'
# cron not paused by osa_update.sh: start leaves a running instance alone (a warning when it runs a replaced binary)
start_stray
replace_bin
out=$(env_run bash ${FAKE}/automate/osa_update.sh start 2>&1); rc=$?
check "stray: start without a stop leaves it running, with a warning" '[ ${rc} -eq 0 ] && stray_alive && [[ "${out}" == *"WARNING - manager pid "*"runs a replaced binary"* ]]'
cleanup
rm -f ${FAKE}/cpp/bin/osa_news_manager ${FAKE}/cpp/bin/osa_news_hot

echo "osa_update: ${PASS} passed, ${FAILS} failed (work ${WORK})"
[ ${FAILS} -eq 0 ]
