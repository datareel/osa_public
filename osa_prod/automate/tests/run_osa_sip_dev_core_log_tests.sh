#!/bin/bash
# run_osa_sip_dev_core_log_tests.sh: the production SIP manager logs a dev core it does not start once, not every
# minute (11/23/2026: osa_sip_manager.log had "dev core china_timing / claude_ai: not started (no var/managers.cpp
# naming sip ...)" every minute: the skip was forgotten right after the node check, before the managers.cpp check
# and the AI key gate logged it again). cpp/bin/osa_sip_manager replay (a fake clock and fake children) on a scratch
# data root with a registry of three dev cores on this node:
#   py      no var/managers.cpp (a Python core: osa_public's)             -> one warning
#   ai      managers.cpp, agent enabled, no API key                       -> one "no API key" line
#   cpp     managers.cpp                                                  -> started (a fake child), logged each start
#   act     managers.cpp, "node": "active" (follows the active node)      -> started (11/29/2026)
#   away    managers.cpp, "node": another host                            -> one "its node is" line
# Four dev core passes, a minute apart. Alerts stubbed (OSA_ALERT_MAIL_CMD / OSA_ALERT_PUSH_CMD=/bin/true).
#
#   automate/tests/run_osa_sip_dev_core_log_tests.sh
#   OSA_SIP_MANAGER_BIN=<binary> ...   another build (master's: the replay has no log_file, so nothing to count)

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$(cd "${HERE}/../.." && pwd)
BIN=${OSA_SIP_MANAGER_BIN:-${REPO}/cpp/bin/osa_sip_manager}
[ -x "${BIN}" ] || { echo "FAIL no ${BIN} (cmake --build cpp/build --target osa_sip_manager)"; exit 1; }
W=$(mktemp -d "${TMPDIR:-/tmp}/osa_sip_dev_core_log.XXXXXX")
trap 'rm -rf "${W}"' EXIT
pass=0; fail=0
ok()  { echo "ok   $1"; pass=$((pass+1)); }
bad() { echo "FAIL $1"; fail=$((fail+1)); }

D=${W}/data
H=$(hostname -s)
mkdir -p "${D}/cores/main" "${D}/cores/py" "${D}/cores/ai/var" "${D}/cores/cpp/var" "${D}/cores/act/var" "${D}/cores/away/var" "${W}/mgr" "${W}/logs" "${W}/repo" "${W}/home"
echo '{"production": "main", "cores": {"main": {}, "py": {}, "ai": {}, "cpp": {}, "act": {}, "away": {}}}' > "${D}/cores/registry.json"
echo "{\"node\": \"${H}\"}" > "${D}/cores/py/core.json"
echo "{\"node\": \"${H}\", \"agent\": {\"enabled\": true, \"backend\": \"claude_code\"}}" > "${D}/cores/ai/core.json"
echo "{\"node\": \"${H}\"}" > "${D}/cores/cpp/core.json"
echo sip > "${D}/cores/ai/var/managers.cpp"
echo sip > "${D}/cores/cpp/var/managers.cpp"
echo '{"node": "active"}' > "${D}/cores/act/core.json"; echo sip > "${D}/cores/act/var/managers.cpp"
echo '{"node": "elsewhere"}' > "${D}/cores/away/core.json"; echo sip > "${D}/cores/away/var/managers.cpp"
LOG=${W}/logs/mgr.log
T=1795400000
{
    echo "{\"op\": \"init\", \"manager\": \"sip\", \"now\": ${T}, \"dir\": \"${W}/mgr\", \"data\": \"${D}\", \"repo\": \"${W}/repo\", \"log_dir\": \"${W}/logs\", \"log_file\": \"${LOG}\"}"
    for i in 1 62 123 184; do echo "{\"op\": \"tick\", \"now\": $((T + i))}"; done
    echo '{"op": "quit"}'
} | env -i PATH=/usr/bin:/bin HOME=${W}/home TZ=America/New_York OSA_DATA=${D} OSAdata=${D} OSA_REPO=${W}/repo \
    OSA_ALERT_MAIL_CMD=/bin/true OSA_ALERT_PUSH_CMD=/bin/true timeout 60 "${BIN}" replay > "${W}/replay.out" 2>&1
[ -f "${LOG}" ] || { bad "no log written (${BIN} replay has no log_file?)"; echo "sip dev core log tests: ${pass} passed, $((fail)) failed"; exit 1; }
n=$(grep -c "dev core py: not started (no var/managers.cpp" "${LOG}")
[ "${n}" == "1" ] && ok "py (no managers.cpp): logged once in four passes" || bad "py logged ${n} times"
n=$(grep -c "dev core ai: not started (no API key)" "${LOG}")
[ "${n}" == "1" ] && ok "ai (no API key): logged once in four passes" || bad "ai logged ${n} times"
n=$(grep -c "dev core cpp: its sip manager was not running - started it" "${LOG}")
[ "${n}" -ge 1 ] && ok "cpp: started (${n} pass(es), its fake child ends at once)" || bad "cpp was not started: $(head -5 "${LOG}")"
n=$(grep -c "dev core act: its sip manager was not running - started it" "${LOG}")
[ "${n}" -ge 1 ] && ok "act (node active): started on this node" || bad "act was not started: $(grep 'dev core act' "${LOG}" | head -2)"
n=$(grep -c "dev core away: not started on .* (its node is elsewhere)" "${LOG}")
[ "${n}" == "1" ] && ok "away (another node): logged once, not started" || bad "away logged ${n} times"

echo "sip dev core log tests: ${pass} passed, ${fail} failed"
[ ${fail} -eq 0 ]
