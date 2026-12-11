#!/bin/bash
# osa_update.sh core-update (the per-core hot update) and stop's safe-to-abort jobs: offline, in a sandbox. A throw-away checkout (this tree's
# automate/ and python/osa_sip copied in), a bare "aws" remote, a temp OSA_DATA with three cores (public, personal,
# candles), a fake crontab (a file) and fake SIP / trader managers that log what they are told and run dummy
# processes (OSA_CORE=<core>), so the real process control of core-update runs against them. Never touches the
# real crontab, ~/osa_data or a running OSA process.
#   automate/tests/run_osa_core_update_tests.sh            (about a minute)

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

HERE=$(cd "$(dirname "$0")" && pwd)
export OSA_ALERT_MAIL_CMD=/bin/true OSA_ALERT_PUSH_CMD=/bin/true   # never a real alert from a test run
SRC=$(cd "${HERE}/../.." && pwd)
pass=0; fail=0
W=$(mktemp -d); trap 'kill_all; rm -rf ${W}' EXIT
ok()  { echo "ok   $1"; pass=$((pass+1)); }
bad() { echo "FAIL $1"; fail=$((fail+1)); [ -n "${VERBOSE}" ] && sed "s/^/      | /" ${W}/out.log; }
check() { if eval "$2"; then ok "$1"; else bad "$1"; fi; }

REPO=${W}/repo
DATA=${W}/data
mkdir -p ${REPO}/bash/env ${REPO}/automate ${REPO}/python ${W}/bin ${DATA}/var ${DATA}/logs ${DATA}/trading
cp -r ${SRC}/python/osa_sip ${REPO}/python/
cp ${SRC}/python/osa_devdb.py ${REPO}/python/      # cores/registry.py's write check (DEV's data root)
cp -r ${SRC}/python/osa_macro ${REPO}/python/      # broker/macro_gate.py imports it (the core-update import check)
rm -rf ${REPO}/python/osa_sip/tests ${REPO}/python/osa_sip/docs
find ${REPO}/python -name __pycache__ -prune -exec rm -rf {} +
cp ${SRC}/automate/osa_update.sh ${SRC}/automate/osa_core.sh ${SRC}/automate/osa_core_env.sh ${REPO}/automate/
cp ${SRC}/automate/osa_core_engine.sh ${SRC}/automate/osa_data_flags.sh ${REPO}/automate/   # the engine asks the data flags (12/04/2026)
# the core engine's processes, faked (the real osa_core_engine.sh starts them): an evaluator (automate/osa_core_eval.sh,
# the Python evaluator's launcher) / the market writer beat until SIGTERM; the feeder is a Python loop run as
# "python3 -m osa_sip.market_feed" like the real one
mkdir -p ${REPO}/cpp/bin
cat > ${REPO}/automate/osa_core_eval.sh <<'EOF2'
#!/bin/bash
core=""; while [ $# -gt 0 ]; do [ "$1" = --core ] && core=$2; shift; done
d=${OSAvar}/osa_core_engine/${core}; mkdir -p ${d}
trap 'exit 0' TERM INT
while true; do echo "$(date +%s) $$" > ${d}/heartbeat; sleep 0.2; done
EOF2
cat > ${REPO}/cpp/bin/osa_market <<'EOF2'
#!/bin/bash
trap 'exit 0' TERM INT
while true; do sleep 0.2; done
EOF2
chmod +x ${REPO}/cpp/bin/* ${REPO}/automate/osa_core_eval.sh
printf 'import time\nwhile True:\n    time.sleep(0.2)\n' > ${REPO}/python/osa_sip/osa_sip/market_feed.py
echo ': # fake market data key' > ${REPO}/automate/osa_market_keys.sh
cat > ${REPO}/bash/env/set_vars.sh <<EOF
export OSAdata=${DATA} OSAvar=${DATA}/var OSAlogs=${DATA}/logs OSAscreeners=${DATA}/screeners
export OSAall_stocks=${DATA}/all_stocks OSA_PYTHON_HOME=${REPO}/python OSA_CPP_HOME=${REPO}/cpp
EOF
# the fake crontab: a file; every install is kept in crontab.history
cat > ${W}/bin/crontab <<EOF
#!/bin/bash
if [ "\$1" = "-l" ]; then cat ${W}/crontab 2>/dev/null; exit 0; fi
if [ "\$1" = "-" ]; then cat > ${W}/crontab; { echo '--- install'; cat ${W}/crontab; } >> ${W}/crontab.history; exit 0; fi
exit 1
EOF
# the fake trader run: holds the core's trader lock for FAKE_HOLD seconds when asked, else just sleeps
cat > ${REPO}/automate/osa_trader.sh <<'EOF'
#!/bin/bash
# (no exec: the process keeps this script on its command line, as a real run does)
trap 'kill ${child} 2>/dev/null; exit 130' INT TERM
if [ -n "${FAKE_LOCK}" ]; then flock "${FAKE_LOCK}" sleep "${FAKE_HOLD:-3}" & child=$!; wait ${child}; exit 0; fi
sleep 600 & child=$!
wait ${child}
EOF
# the fake managers: log the call; start / ensure run a dummy manager process for the core (a sleep with
# OSA_CORE=<core>, through the fake trader script) and append a first run to its history (rc ${FAKE_RC:-0})
cat > ${REPO}/automate/fake_manager.sh <<'EOF'
#!/bin/bash
kind=$1; shift
core=${OSA_CORE}; mode=virtual; cmd=""
while [ $# -gt 0 ]; do
    case "$1" in --core) core=$2; shift 2 ;; --mode) mode=$2; shift 2 ;; *) cmd=$1; shift ;; esac
done
echo "${kind} ${core:-public} ${mode} ${cmd}" >> ${FAKE_CALLS}
root=${OSAdata}/cores/${core}
[ -z "${core}" ] && root=${OSAdata}
pidf=${root}/var/fake_${kind}.pid
case "${cmd}" in
    status) [ -f "${pidf}" ] && kill -0 $(cat ${pidf}) 2>/dev/null && exit 0; exit 3 ;;
    stop) [ -f "${pidf}" ] && kill $(cat ${pidf}) 2>/dev/null; rm -f "${pidf}"; exit 0 ;;
    start|ensure)
        [ -f "${pidf}" ] && kill -0 $(cat ${pidf}) 2>/dev/null && exit 0
        mkdir -p ${root}/var
        OSA_CORE=${core} setsid bash ${OSA_PUBLIC_REPO}/automate/osa_trader.sh > /dev/null 2>&1 < /dev/null &
        echo $! > ${pidf}
        if [ "${kind}" = trader ]; then
            mkdir -p ${root}/var/osa_sip_trader_manager/${mode}
            echo "{\"kind\": \"cycle\", \"reason\": \"grid\", \"start\": $(date +%s.%N), \"rc\": ${FAKE_RC:-0}, \"result\": \"ok\", \"summary\": \"fake\"}" \
                >> ${root}/var/osa_sip_trader_manager/${mode}/history.jsonl
        fi
        exit 0 ;;
esac
exit 0
EOF
printf '#!/bin/bash\nexec bash %s/automate/fake_manager.sh sip "$@"\n' ${REPO} > ${REPO}/automate/osa_sip_manager.sh
printf '#!/bin/bash\nexec bash %s/automate/fake_manager.sh trader "$@"\n' ${REPO} > ${REPO}/automate/osa_trader_manager.sh
chmod +x ${REPO}/automate/*.sh ${W}/bin/crontab
git -C ${REPO} init -q -b main && git -C ${REPO} add -A && git -C ${REPO} -c user.email=t@t -c user.name=t commit -qm base
git init -q --bare -b main ${W}/remote.git && git -C ${REPO} remote add aws ${W}/remote.git && git -C ${REPO} push -q aws main
git clone -q -b main ${W}/remote.git ${W}/dev 2>/dev/null

export PATH=${W}/bin:${PATH} OSA_PUBLIC_REPO=${REPO} OSA_PRODUCTION_REPO=${REPO} OSA_DATA=${DATA} OSAdata=${DATA}
export FAKE_CALLS=${W}/calls.log DRTRADE_GATE=/bin/true TZ=America/New_York
export OSA_DEV_DATA=${DATA}     # DEV's data root (its registry and dev cores since 12/04/2026): the sandbox data root here
unset OSA_CORE OSA_CORE_MAIN_DATA
OSA_UPDATE_CLOCK="6 12 00 00"; export OSA_UPDATE_CLOCK       # a Saturday: no flatten window
for c in personal candles; do
    PYTHONPATH=${REPO}/python/osa_sip python3 -m osa_sip.cores.registry init ${c} --owner t --run-mode virtual \
        --data-mode shadow > /dev/null || { echo "cannot make the sandbox cores"; exit 1; }
    sed -i "s/\"node\": \".*\"/\"node\": \"$(hostname -s)\"/" ${DATA}/cores/${c}/core.json
    mkdir -p ${DATA}/cores/${c}/trading
done
CRON0="CRON_TZ=America/New_York
*/5 4-19 * * 1-5 ${REPO}/automate/osa_trader.sh cycle --mode paper
* * * * * ${REPO}/automate/osa_trader_manager.sh --core personal --mode virtual ensure
* * * * * ${REPO}/automate/osa_trader_manager.sh --core candles --mode virtual ensure
* * * * * true osa_core_engine.sh || exit 0; ${REPO}/automate/osa_core_engine.sh ensure
0 5 * * * /home/x/open_crypto/oca_job.sh"
echo "${CRON0}" > ${W}/crontab

PIDS=()
kill_all() { for p in "${PIDS[@]}"; do kill ${p} 2>/dev/null; done; pkill -f "${REPO}/automate/(osa_sip_(trader|validate)|osa_news_worker).sh" 2>/dev/null; pkill -f "${REPO}/python/osa_news/osa_news_manager.py" 2>/dev/null
             pkill -f "${REPO}/(automate/osa_core_eval.sh|cpp/bin/osa_market)" 2>/dev/null; [ -f "${ENG}/run/feed.pid" ] && kill $(cat ${ENG}/run/feed.pid) 2>/dev/null; }   # the sandbox's feeder only, never by name
ENG=${DATA}/var/osa_core_engine
engine() { bash ${REPO}/automate/osa_core_engine.sh "$@"; }
epid() { cat ${ENG}/run/$1.pid 2>/dev/null; }
ealive() { local p=$(epid $1); [ -n "${p}" ] && kill -0 ${p} 2>/dev/null; }
start_all() {   # main paper, and both cores' managers (fake)
    OSA_CORE= setsid bash ${REPO}/automate/osa_trader.sh cycle --mode paper > /dev/null 2>&1 < /dev/null &
    MAIN=$!; PIDS+=(${MAIN})
    for c in personal candles; do
        OSA_CORE=${c} bash ${REPO}/automate/osa_sip_manager.sh --core ${c} ensure
        OSA_CORE=${c} bash ${REPO}/automate/osa_trader_manager.sh --core ${c} --mode virtual ensure
    done
    CANDLES_PIDS="$(cat ${DATA}/cores/candles/var/fake_*.pid | sort | paste -sd' ')"
    PERSONAL_PIDS="$(cat ${DATA}/cores/personal/var/fake_*.pid | sort | paste -sd' ')"
    : > ${FAKE_CALLS}
}
alive_all() { local p; for p in "$@"; do kill -0 ${p} 2>/dev/null || return 1; done; }
cu() { bash ${REPO}/automate/osa_update.sh core-update "$@" > ${W}/out.log 2>&1; }

echo "--- refusals"
start_all
cu --core public --verify-wait 0; rc=$?
check "the production core is refused (exit 1)" '[ ${rc} -eq 1 ] && grep -q "production core" ${W}/out.log'
check "  nothing was told anything" '[ ! -s ${FAKE_CALLS} ]'
check "  crontab untouched" '[ "$(cat ${W}/crontab)" = "${CRON0}" ] && [ ! -f ${W}/crontab.history ]'
cu --core nosuch; rc=$?
check "an unknown core is refused (exit 64)" '[ ${rc} -eq 64 ]'
cu --core personal --mode paper; rc=$?
check "--mode paper for a virtual core is refused" '[ ${rc} -eq 64 ] && [ ! -s ${FAKE_CALLS} ]'

echo "--- a shared-file pull is refused before anything is paused"
( cd ${W}/dev && echo "# shared change" >> python/osa_sip/osa_sip/broker/trader.py &&
  echo "# docs" >> python/osa_sip/README.md 2>/dev/null; git add -A && git -c user.email=t@t -c user.name=t commit -qm shared && git push -q origin main )
HEAD0=$(git -C ${REPO} rev-parse HEAD)
cu --core personal --pull --remote aws --verify-wait 0; rc=$?
check "refused (exit 1)" '[ ${rc} -eq 1 ] && grep -q "REFUSED - the pull touches shared code" ${W}/out.log'
check "  the shared file is listed" 'grep -qE "shared +python/osa_sip/osa_sip/broker/trader.py" ${W}/out.log'
check "  says a full update is needed" 'grep -q "osa_update.sh update" ${W}/out.log'
check "  HEAD not moved, nothing paused" '[ "$(git -C ${REPO} rev-parse HEAD)" = "${HEAD0}" ] && [ ! -s ${FAKE_CALLS} ] && [ ! -f ${DATA}/cores/personal/var/managers.off ]'
( cd ${W}/dev && git reset -q --hard HEAD~1 && git push -q -f origin main )

echo "--- dry run"
cu --core personal --dry-run; rc=$?
check "dry run: exit 0, nothing told, nothing paused" '[ ${rc} -eq 0 ] && [ ! -s ${FAKE_CALLS} ] && [ ! -f ${DATA}/cores/personal/var/managers.off ] && [ "$(cat ${W}/crontab)" = "${CRON0}" ]'
check "  lists the core's processes only" '( for p in ${PERSONAL_PIDS}; do grep -qE "processes of core personal:.*\b${p}\b" ${W}/out.log || exit 1; done ) && ! grep -qE "processes of core personal:.*\b(${MAIN}|${CANDLES_PIDS// /|})\b" ${W}/out.log'

echo "--- core-update personal: waits for its in-flight cycle, restarts only personal"
LOCK=${DATA}/cores/personal/trading/trader_virtual.lock
FAKE_LOCK=${LOCK} FAKE_HOLD=6 OSA_CORE=personal setsid bash ${REPO}/automate/osa_trader.sh cycle --mode virtual > /dev/null 2>&1 < /dev/null &
INFLIGHT=$!
sleep 1
T0=$(date +%s)
cu --core personal --wait 30 --verify-wait 20; rc=$?
T1=$(date +%s)
check "exit 0 (first run after the restart rc 0)" '[ ${rc} -eq 0 ] && grep -q "VERIFIED - first run after the restart" ${W}/out.log'
check "  waited for the in-flight cycle (its trader lock)" '[ $((T1 - T0)) -ge 4 ] && ! kill -0 ${INFLIGHT} 2>/dev/null'
check "  drain, stop, ensure went to the owner only" '! grep -qv "personal" ${FAKE_CALLS} && grep -q "trader personal virtual drain" ${FAKE_CALLS} && grep -q "sip personal virtual drain" ${FAKE_CALLS} && grep -q "trader personal virtual stop" ${FAKE_CALLS} && grep -q "trader personal virtual ensure" ${FAKE_CALLS}'
check "  candles' and main paper's processes untouched" 'alive_all ${CANDLES_PIDS} ${MAIN}'
NEW_PERSONAL="$(cat ${DATA}/cores/personal/var/fake_*.pid | sort | paste -sd' ')"
check "  personal's managers are new processes" 'alive_all ${NEW_PERSONAL} && [ "${NEW_PERSONAL}" != "${PERSONAL_PIDS}" ] && ! alive_all ${PERSONAL_PIDS}'
check "  only personal's crontab line was paused" 'grep -c "^#OSA_PAUSED_CORE_personal# .*--core personal" ${W}/crontab.history | grep -qx 1 && ! grep -q "^#OSA_PAUSED_CORE_personal# .*\(candles\|--mode paper\|oca_job\)" ${W}/crontab.history'
check "  crontab restored exactly" '[ "$(cat ${W}/crontab)" = "${CRON0}" ]'
check "  managers.off gone, no core_update marker left" '[ ! -f ${DATA}/cores/personal/var/managers.off ] && [ ! -f ${DATA}/var/osa_update/core_update.personal ]'

echo "--- the first run after the restart failed"
: > ${FAKE_CALLS}; rm -f ${W}/crontab.history
FAKE_RC=1 cu --core personal --wait 5 --verify-wait 20; rc=$?
check "exit 1 and says so" '[ ${rc} -eq 1 ] && grep -q "ERROR - the first run after the restart failed" ${W}/out.log'

echo "--- an in-flight cycle longer than --wait aborts and resumes the core as it was"
: > ${FAKE_CALLS}; rm -f ${W}/crontab.history
FAKE_LOCK=${LOCK} FAKE_HOLD=20 OSA_CORE=personal setsid bash ${REPO}/automate/osa_trader.sh cycle --mode virtual > /dev/null 2>&1 < /dev/null &
LONG=$!; PIDS+=(${LONG})
sleep 1
BEFORE="$(cat ${DATA}/cores/personal/var/fake_*.pid | sort | paste -sd' ')"
cu --core personal --wait 3 --verify-wait 0; rc=$?
check "aborted (exit 1)" '[ ${rc} -eq 1 ] && grep -q "update aborted" ${W}/out.log'
check "  resumed, never stopped" 'grep -q "trader personal virtual resume" ${FAKE_CALLS} && ! grep -q " stop$" ${FAKE_CALLS} && alive_all ${BEFORE} ${LONG}'
check "  managers.off removed, crontab restored" '[ ! -f ${DATA}/cores/personal/var/managers.off ] && [ "$(cat ${W}/crontab)" = "${CRON0}" ]'
kill ${LONG} 2>/dev/null; flock ${LOCK} true    # its sleep still holds the lock: wait it out

echo "--- a core-only pull: fast-forward, then the per-core restart"
: > ${FAKE_CALLS}
( cd ${W}/dev && git pull -q && echo "# personal quota change" >> python/osa_sip/osa_sip/broker/personal_quota.py &&
  echo "# a doc" > docs_note.md && git add -A && git -c user.email=t@t -c user.name=t commit -qm quota && git push -q origin main )
NEW=$(git -C ${W}/dev rev-parse HEAD)
cu --core personal --pull --remote aws --wait 5 --verify-wait 20; rc=$?
check "exit 0, pulled to the classified commit" '[ ${rc} -eq 0 ] && [ "$(git -C ${REPO} rev-parse HEAD)" = "${NEW}" ]'
check "  core-only and inert files listed" 'grep -qE "core-only +python/osa_sip/osa_sip/broker/personal_quota.py" ${W}/out.log && grep -qE "inert +docs_note.md" ${W}/out.log'
check "  the new code was checked (compile, import, profiles)" 'grep -q "new code compiles, imports and loads" ${W}/out.log'
check "  candles and main untouched" 'alive_all ${CANDLES_PIDS} ${MAIN} && ! grep -q candles ${FAKE_CALLS}'
( cd ${W}/dev && echo "# candles change" >> python/osa_sip/osa_sip/broker/candles.py && git add -A &&
  git -c user.email=t@t -c user.name=t commit -qm candles && git push -q origin main )
HEAD1=$(git -C ${REPO} rev-parse HEAD)
cu --core personal --pull --remote aws --verify-wait 0; rc=$?
check "another core's own module is shared for the owner: refused" '[ ${rc} -eq 1 ] && [ "$(git -C ${REPO} rev-parse HEAD)" = "${HEAD1}" ] && grep -q "core-only for candles" ${W}/out.log'

echo "--- a core that is off"
touch ${DATA}/cores/candles/var/managers.off
: > ${FAKE_CALLS}
cu --core candles --verify-wait 0; rc=$?
check "off: exit 0, nothing started" '[ ${rc} -eq 0 ] && grep -q "is off (managers.off)" ${W}/out.log && [ ! -s ${FAKE_CALLS} ]'
rm -f ${DATA}/cores/candles/var/managers.off

echo "--- the core engine: core-update restarts only that core's evaluator"
mkdir -p ${ENG}; printf 'main\npersonal\ncandles\n' > ${ENG}/cores.txt
engine start all > ${W}/engine.log 2>&1
check "engine sandbox: feed, market and three evaluators run" 'for n in feed market main personal candles; do ealive ${n} || exit 1; done'
E_FEED=$(epid feed); E_MARKET=$(epid market); E_MAIN=$(epid main); E_PERSONAL=$(epid personal); E_CANDLES=$(epid candles)
engine off personal > /dev/null; engine stop personal > /dev/null; engine ensure
check "ensure leaves a core with eval.off alone" '! ealive personal && ealive main'
engine on personal > /dev/null; engine ensure
check "  and starts it once it is on again" 'ealive personal'
E_PERSONAL=$(epid personal)
: > ${FAKE_CALLS}; rm -f ${W}/crontab.history
cu --core personal --dry-run
check "dry run names the evaluator, changes nothing" 'grep -q "its core engine evaluator (osa_core_eval --core personal" ${W}/out.log && [ "$(epid personal)" = "${E_PERSONAL}" ] && [ ! -f ${ENG}/personal/eval.off ]'
cu --core personal --wait 5 --verify-wait 0; rc=$?
check "core-update personal: exit 0" '[ ${rc} -eq 0 ]'
check "  the owner's evaluator is a new process" 'ealive personal && [ "$(epid personal)" != "${E_PERSONAL}" ] && ! kill -0 ${E_PERSONAL} 2>/dev/null'
check "  feed, market and the other evaluators untouched" '[ "$(epid feed) $(epid market) $(epid main) $(epid candles)" = "${E_FEED} ${E_MARKET} ${E_MAIN} ${E_CANDLES}" ] && ealive feed && ealive market && ealive main && ealive candles'
check "  paused with eval.off meanwhile, removed after" 'grep -q "personal: evaluator off" ${W}/out.log && grep -q "Stopping core personal.s engine evaluator" ${W}/out.log && [ ! -f ${ENG}/personal/eval.off ]'
check "  the shared ensure line was not paused" '! grep -q "^#OSA_PAUSED_CORE_personal# .*osa_core_engine.sh" ${W}/crontab.history 2>/dev/null && [ "$(cat ${W}/crontab)" = "${CRON0}" ]'
E_PERSONAL=$(epid personal)
cu --core candles --wait 5 --verify-wait 0
check "core-update candles: only candles' evaluator restarts" '[ "$(epid candles)" != "${E_CANDLES}" ] && ealive candles && [ "$(epid personal) $(epid main) $(epid feed)" = "${E_PERSONAL} ${E_MAIN} ${E_FEED}" ]'

echo "--- osa_update.sh stop: safe-to-abort jobs are stopped at once, must-finish ones are waited for"
cat > ${REPO}/automate/osa_sip_validate.sh <<'EOT'
#!/bin/bash
# a validation that ignores SIGINT (not drain-aware): only SIGTERM stops it
trap '' INT
sleep 600 & wait $!
EOT
chmod +x ${REPO}/automate/osa_sip_validate.sh
kill ${MAIN} 2>/dev/null; sleep 1        # main paper's dummy (a never-ending "cycle") is not part of this case
bash ${REPO}/automate/osa_sip_validate.sh --day 2026-11-02 > /dev/null 2>&1 < /dev/null &
VAL=$!; PIDS+=(${VAL})
FAKE_LOCK=${W}/paper.lock FAKE_HOLD=26 bash ${REPO}/automate/osa_trader.sh cycle --mode paper > /dev/null 2>&1 < /dev/null &
CYC=$!; PIDS+=(${CYC})
sleep 1
T0=$(date +%s)
OSA_UPDATE_ABORT_GRACE=2 bash ${REPO}/automate/osa_update.sh stop --wait 60 --grace 5 > ${W}/out.log 2>&1; rc=$?
T1=$(date +%s)
VAL_GONE=$(grep -m1 "Stopping pid ${VAL} " ${W}/out.log)
check "stop: exit 0" '[ ${rc} -eq 0 ]'
check "  the validation (safe-to-abort) was stopped at once, SIGTERM after the short grace" 'grep -q "Stopping pid ${VAL} .*abort): osa_sip_validate.sh --day 2026-11-02" ${W}/out.log && grep -q "still running after 2s, sending SIGTERM" ${W}/out.log && ! kill -0 ${VAL} 2>/dev/null'
check "  the trader cycle (must-finish) was waited for and finished on its own" '! grep -q "Stopping pid ${CYC} " ${W}/out.log && [ $((T1 - T0)) -ge 15 ] && grep -q "All must-finish OSA jobs finished on their own" ${W}/out.log'
check "  a countdown: each job waited on, its age and the time left" 'grep -qE "still waiting on pid ${CYC} \(up [0-9]+s, [0-9]+s left\): osa_trader.sh cycle --mode paper" ${W}/out.log'
check "  only the validation is recorded for the restart" '[ "$(grep -c . ${DATA}/var/osa_update/stopped.list)" = 1 ] && grep -q "^osa_sip_validate.sh --day 2026-11-02" ${DATA}/var/osa_update/stopped.list'
check "  the core engine (safe to abort) was stopped with its own stop and recorded" 'grep -q "Stopping the core engine (safe to abort" ${W}/out.log && for n in feed market main personal candles; do ealive ${n} && exit 1; done; [ "$(cat ${DATA}/var/osa_update/engine.stopped)" != "" ]'
check "  its ensure line is paused with the other OSA lines" 'grep -q "^#OSA_PAUSED# .*osa_core_engine.sh ensure" ${W}/crontab'
bash ${REPO}/automate/osa_update.sh start > ${W}/out.log 2>&1; rc=$?
sleep 1
check "start: the validation is started again" '[ ${rc} -eq 0 ] && grep -q "Restarted: osa_sip_validate.sh --day 2026-11-02" ${W}/out.log && pgrep -f "${REPO}/automate/osa_sip_validate.sh --day 2026-11-02" > /dev/null'
check "  crontab back as it was" '[ "$(cat ${W}/crontab)" = "${CRON0}" ]'
check "  the core engine started again (ensure): every process" 'grep -q "Core engine: ensure ran" ${W}/out.log && for n in feed market main personal candles; do ealive ${n} || exit 1; done; [ ! -f ${DATA}/var/osa_update/engine.stopped ]'
pkill -f "${REPO}/automate/osa_sip_validate.sh" 2>/dev/null

echo "--- a manager instance its lock files do not name (11/23, the osa_prod twin): stop and start stop it whole"
# a fake news manager: a supervisor (python3 osa_news_manager.py ensure) forks the manager (the same script), which runs
# a worker (automate/osa_news_worker.sh: by its path an OSA job, as the C++ manager's osa_news_hot worker was)
mkdir -p ${REPO}/python/osa_news ${W}/pids
cat > ${REPO}/python/osa_news/osa_news_manager.py <<EOF
import os, subprocess, sys, time
if sys.argv[1:2] == ["manager"]:
    w = subprocess.Popen(["bash", "${REPO}/automate/osa_news_worker.sh"])
    open("${W}/pids/stray_hot.%d" % w.pid, "w").close()
else:
    subprocess.Popen([sys.executable, __file__, "manager"])
open("${W}/pids/stray_%s.%d" % ("mgr" if sys.argv[1:2] == ["manager"] else "sup", os.getpid()), "w").close()
while True:
    time.sleep(0.2)
EOF
printf '#!/bin/bash\nsleep 600 & wait $!\n' > ${REPO}/automate/osa_news_worker.sh
chmod +x ${REPO}/automate/osa_news_worker.sh
stray_pids() { local f; for f in ${W}/pids/stray_*.[0-9]*; do [ -f "${f}" ] && kill -0 ${f##*.} 2>/dev/null && echo ${f##*.}; done; }
start_stray() {
    rm -f ${W}/pids/stray_*
    (cd ${W} && setsid -f python3 ${REPO}/python/osa_news/osa_news_manager.py ensure < /dev/null > /dev/null 2>&1)
    for i in $(seq 1 50); do [ $(stray_pids | wc -l) -ge 3 ] && break; sleep 0.1; done
}
start_stray
check "stray: the instance runs (supervisor, manager, worker)" '[ $(stray_pids | wc -l) -eq 3 ]'
bash ${REPO}/automate/osa_update.sh status > ${W}/out.log 2>&1
check "  status lists it" 'grep -q "^Manager process pid .*osa_news_manager.py: " ${W}/out.log'
OSA_UPDATE_STRAY_GRACE=2 bash ${REPO}/automate/osa_update.sh stop --wait 0 > ${W}/out.log 2>&1; rc=$?
check "stop: exit 0, the whole instance stopped" '[ ${rc} -eq 0 ] && [ -z "$(stray_pids)" ] && grep -q "Stopping a manager instance still running after the managers.* stop: pid .*osa_news_manager.py" ${W}/out.log'
check "  its worker is not recorded as a job" '! grep -q "osa_news_worker" ${DATA}/var/osa_update/stopped.list 2>/dev/null && ! grep -q "Stopping pid .*osa_news_worker" ${W}/out.log'
start_stray
OSA_UPDATE_STRAY_GRACE=2 bash ${REPO}/automate/osa_update.sh start > ${W}/out.log 2>&1; rc=$?
check "start (cron still paused): an instance found alive is stopped first, then cron resumes" '[ ${rc} -eq 0 ] && [ -z "$(stray_pids)" ] && grep -q "Stopping a manager instance left from before the start" ${W}/out.log && [ "$(cat ${W}/crontab)" = "${CRON0}" ]'
check "  no worker restarted" '! grep -q "Restarted: osa_news_worker" ${W}/out.log && ! pgrep -f "${REPO}/automate/osa_news_worker.sh" > /dev/null'
pkill -f "${REPO}/automate/osa_sip_validate.sh" 2>/dev/null

echo; echo "${pass} passed, ${fail} failed"
[ ${fail} -eq 0 ]
