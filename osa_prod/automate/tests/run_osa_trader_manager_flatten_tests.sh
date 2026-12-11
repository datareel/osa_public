#!/bin/bash
# The SIP trader manager's scheduled flatten across a restart (cpp/osa_managers/trader_manager.cpp
# resume_from_history), on the manager's fake clock with fake children (cpp/bin/osa_sip_trader_manager replay):
#   1. the 15:55 flatten fails, the manager restarts before the re-run: the new manager runs it again (review 11/20:
#      every flatten history record marked the slot done, so a failed one never ran again and no alert said so)
#   2. a flatten that failed three times (the cap: the first run and two re-runs) is not run a fourth time after a
#      restart; one failure, a restart and a second failure: one more re-run (three runs in all)
#   3. an "ok" flatten in the history keeps the slot done after a restart
# Offline: no trader is run, no order, the alert commands are stubs; every file is in a scratch folder.
#   automate/tests/run_osa_trader_manager_flatten_tests.sh [WORK]
# Needs cpp/bin/osa_sip_trader_manager (cmake --build cpp/build --target osa_sip_trader_manager). Exit 0 all passed.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$(cd "${HERE}/../.." && pwd)
BIN=${REPO}/cpp/bin/osa_sip_trader_manager
[ -x "${BIN}" ] || { echo "FAIL no ${BIN}: build cpp first (cmake --build cpp/build --target osa_sip_trader_manager)"; exit 1; }
if [ -n "$1" ]; then W=$1; else W=$(mktemp -d); trap 'rm -rf -- "${W:?}"' EXIT; fi       # WORK is kept
mkdir -p "${W}" || exit 1
export TZ=America/New_York
unset OSA_CORE OSA_CORE_MAIN_DATA
pass=0; fail=0
check() { if eval "$2"; then echo "ok   $1"; pass=$((pass+1)); else echo "FAIL $1"; fail=$((fail+1)); fi; }
# a weekday flatten slot: Thursday 2026-11-19 15:55 ET
T0=$(date -d "2026-11-19 15:55:00" +%s)

# run NAME RULES_JSON STEP...: a STEP is "tick S" or "restart S" (S = seconds after 15:55)
run() {
    local name=$1 rules=$2; shift 2
    local D=${W}/${name}
    rm -rf "${D}" && mkdir -p ${D}/state ${D}/data/var ${D}/logs ${D}/repo/automate || return 1
    printf '#!/bin/bash\n{ cat; echo; } >> %s/alerts.log\n' "${D}" > ${D}/alert.sh
    chmod +x ${D}/alert.sh
    : > ${D}/alerts.log
    {
        printf '{"op": "init", "manager": "trader", "mode": "paper", "api": "webull", "dir": "%s/state", "config": "", ' "${D}"
        printf '"data": "%s/data", "repo": "%s/repo", "log_dir": "%s/logs", "now": %s, "rules": %s, ' "${D}" "${D}" "${D}" "$((T0 - 10))" "${rules}"
        printf '"env": {"OSA_ALERT_MAIL_CMD": "%s/alert.sh", "OSA_ALERT_PUSH_CMD": "%s/alert.sh", "OSAvar": "%s/data/var", "OSA_REPO": "%s/repo"}}\n' \
            "${D}" "${D}" "${D}" "${D}"
        local s op t
        for s in "$@"; do
            op=${s% *}; t=${s#* }
            printf '{"op": "%s", "now": %s}\n' "${op}" "$((T0 + t))"
        done
        echo '{"op": "quit"}'
    } > ${D}/in.jsonl
    OSAdata=${D}/data OSA_DATA=${D}/data "${BIN}" replay < ${D}/in.jsonl > ${D}/out.jsonl 2> ${D}/err.log
}
# the flatten children started before (before NAME) / after (after NAME) the restart line
restart_line() { grep -n '"ok": *true' ${W}/$1/out.jsonl | tail -1 | cut -d: -f1; }
before() { head -n $(( $(restart_line $1) - 1 )) ${W}/$1/out.jsonl | grep -o '"tag": *"trader:flatten"' | wc -l; }
after() { tail -n +$(restart_line $1) ${W}/$1/out.jsonl | grep -o '"tag": *"trader:flatten"' | wc -l; }
ticks() { local t; for t in $(seq "$1" "$3" "$2"); do echo "tick ${t}"; done; }

# 1. the first flatten fails at 15:55:05; the manager restarts at 15:55:06, before its re-run
FAILFIRST='[{"tag": "trader:flatten", "to": '$((T0 + 6))', "seconds": 5, "rc": 1}, {"tag": "trader:flatten", "seconds": 5, "rc": 0}]'
mapfile -t S < <(echo "tick 0"; echo "tick 5"; echo "restart 6"; ticks 10 90 5)
run fail_restart "${FAILFIRST}" "${S[@]}"
check "1. one flatten before the restart" "[ \$(before fail_restart) = 1 ]"
check "1. the failed flatten runs again after the restart" "[ \$(after fail_restart) = 1 ]"
# the alerts run in the background (mgr_core.cpp alert_trouble): wait up to 5 s for the stubs
for i in $(seq 50); do grep -q 'ended exit 1' ${W}/fail_restart/alerts.log && break; sleep 0.1; done
check "1. the failure was alerted (running it again)" "grep -q 'the flatten at 15:55:00 ended exit 1.*running it again' ${W}/fail_restart/alerts.log"
check "1. no 'did not run in its window' alert" "! grep -q 'did not run in its window' ${W}/fail_restart/alerts.log"

# 2. every flatten fails: three runs (the cap), then a restart inside the window runs no fourth
ALLFAIL='[{"tag": "trader:flatten", "seconds": 5, "rc": 1}]'
mapfile -t S < <(ticks 0 60 5; echo "restart 61"; ticks 65 200 5)
run fail_cap "${ALLFAIL}" "${S[@]}"
check "2. three flatten runs before the restart" "[ \$(before fail_cap) = 3 ]"
check "2. no fourth run after the restart" "[ \$(after fail_cap) = 0 ]"

# 2b. one failure, a restart, then the re-runs fail too: two more runs after the restart (three in all)
mapfile -t S < <(echo "tick 0"; echo "tick 5"; echo "restart 6"; ticks 10 200 5)
run fail_twice "${ALLFAIL}" "${S[@]}"
check "2b. two runs after the restart (three in all)" "[ \$(before fail_twice) = 1 ] && [ \$(after fail_twice) = 2 ]"

# 3. an ok flatten, then a restart: not run again
OK='[{"tag": "trader:flatten", "seconds": 5, "rc": 0}]'
mapfile -t S < <(echo "tick 0"; echo "tick 5"; echo "restart 6"; ticks 10 90 5)
run ok_restart "${OK}" "${S[@]}"
check "3. an ok flatten is not run again after a restart" "[ \$(before ok_restart) = 1 ] && [ \$(after ok_restart) = 0 ]"

echo "trader manager flatten: ${pass} passed, ${fail} failed (work ${W})"
[ ${fail} = 0 ]
