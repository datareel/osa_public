#!/bin/bash
# osa_update.sh's TAM / FAM hold manager steps (hold_managers_drain / _stop / _start) on a stub osa_hold_manager.sh:
# only a running manager is drained, stopped and started again; --no-restart and a refusing node gate leave the start
# to its cron 'ensure' line. Offline: a scratch folder, no crontab, no real manager.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

HERE=$(cd "$(dirname "$0")" && pwd)
pass=0; fail=0
W=$(mktemp -d); trap 'rm -rf ${W}' EXIT
ok()  { echo "ok   $1"; pass=$((pass+1)); }
bad() { echo "FAIL $1"; fail=$((fail+1)); }
FUNCS="$(sed -n '/^HOLD_MANAGER=/,/^HOLD_MODELS=/p; /^hold_manager_running() {/,/^}/p; /^hold_managers_drain() {/,/^}/p; /^hold_managers_stop() {/,/^}/p; /^hold_managers_start() {/,/^}/p' ${HERE}/../osa_update.sh)"
mkdir -p ${W}/automate ${W}/state ${W}/mgr
cat > ${W}/automate/osa_hold_manager.sh <<STUB
#!/bin/bash
m=\$2; c=\$3
case \$c in
    status) [ -f ${W}/mgr/\$m.running ] ;;
    drain) echo "\$m drain" >> ${W}/mgr/log ;;
    stop) rm -f ${W}/mgr/\$m.running; echo "\$m stop" >> ${W}/mgr/log ;;
    start) touch ${W}/mgr/\$m.running; echo "\$m start" >> ${W}/mgr/log ;;
esac
STUB
chmod +x ${W}/automate/osa_hold_manager.sh
run() {   # run RESTART GATE STEPS...
    local restart=$1 gate=$2; shift 2
    env REPO_REAL=${W} STATE=${W}/state LOGFILE=${W}/update.log RESTART=${restart} GATE=${gate} bash -c \
        "log() { echo \"\$*\" >> ${W}/update.log; }; node_gate_allows() { [ \"\${GATE}\" = 1 ]; }; ${FUNCS}; for s in $*; do \$s; done"
}
touch ${W}/mgr/tam.running                 # TAM's manager runs, FAM's does not
run 1 1 hold_managers_drain
[ "$(cat ${W}/mgr/log)" = "tam drain" ] && ok "drain: only the running manager (tam)" || bad "drain: $(cat ${W}/mgr/log)"
[ -f ${W}/state/hold_manager.tam.stopped ] && [ ! -f ${W}/state/hold_manager.fam.stopped ] && ok "drain: tam recorded" || bad "drain: the stopped marks"
run 1 1 hold_managers_stop hold_managers_start
[ "$(tr '\n' ' ' < ${W}/mgr/log)" = "tam drain tam stop tam start " ] && ok "stop and start again: tam" || bad "stop / start: $(tr '\n' ' ' < ${W}/mgr/log)"
[ ! -f ${W}/state/hold_manager.tam.stopped ] && ok "start: the mark removed" || bad "start: the mark is left"
: > ${W}/mgr/log
run 0 1 hold_managers_drain hold_managers_stop hold_managers_start
[ "$(tr '\n' ' ' < ${W}/mgr/log)" = "tam drain tam stop " ] && grep -q "no-restart: not starting the hold manager (tam)" ${W}/update.log \
    && ok "--no-restart: stopped, left to cron" || bad "--no-restart: $(tr '\n' ' ' < ${W}/mgr/log)"
touch ${W}/mgr/tam.running; : > ${W}/mgr/log
run 1 0 hold_managers_drain hold_managers_stop hold_managers_start
grep -q "Node gate refused: not starting the hold manager (tam)" ${W}/update.log && [ ! -f ${W}/mgr/tam.running ] \
    && ok "a refusing node gate: not started" || bad "node gate: $(tr '\n' ' ' < ${W}/mgr/log)"
echo "osa_update hold managers: ${pass} passed, ${fail} failed"
[ ${fail} = 0 ]
