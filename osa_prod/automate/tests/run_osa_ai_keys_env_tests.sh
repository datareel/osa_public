#!/bin/bash
# Tests of the AI agents' keys in the managers (12/11/2026 decision D3, review 12/10 PI2-3) on made-up values only (a
# scratch repo copy with a fake drsecrets.sh; never the real store): automate/osa_ai_keys.sh loads the keys into
# non-exported shell variables, osa_ai_keys_exec hands them to the manager program over a private pipe, the agent job
# wrappers (osa_core_agent.sh, osa_hold_trader.sh agent) export the key for their program only; and
# cpp/bin/osa_ai_keys_test (ai_keys.h): take() empties the manager's environment, a non-agent child has no key, an
# api-backend agent job gets its one key. No value is printed (compared only).

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

set -u
REPO=$(cd "$(dirname "$0")/../.." && pwd)
T=$(mktemp -d)
trap 'rm -rf "${T}"' EXIT
pass=0; fail=0
check() { if eval "$2"; then echo "ok   $1"; pass=$((pass + 1)); else echo "FAIL $1"; fail=$((fail + 1)); fi; }
A=MADE-UP-ANTHROPIC-1111 G=MADE-UP-GEMINI-2222

# a scratch repo: osa_ai_keys.sh and a fake store (drsecrets.sh sets the group's variable to a made-up value)
mkdir -p ${T}/repo/automate ${T}/home
cp ${REPO}/automate/osa_ai_keys.sh ${T}/repo/automate/
cat > ${T}/repo/automate/drsecrets.sh <<EOF
case "\$1" in anthropic) export ANTHROPIC_API_KEY=${A} ;; gemini) export GEMINI_API_KEY=${G} ;; esac
EOF
E=(env -i HOME=${T}/home PATH=/usr/bin:/bin OSA_REPO=${T}/repo)

# 1 the managers' wrapper: loaded from the store, never exported
out=$("${E[@]}" bash -c 'source ${OSA_REPO}/automate/osa_ai_keys.sh
  [ "${ANTHROPIC_API_KEY}" == "'${A}'" ] && [ "${GEMINI_API_KEY}" == "'${G}'" ] && echo loaded
  bash -c "env" | grep -c "_API_KEY=" ')
check "osa_ai_keys.sh loads both keys from the store (compared, not printed)" 'grep -q "^loaded$" <<< "${out}"'
check "  as non-exported shell variables: a child of the wrapper sees no *_API_KEY" '[ "$(tail -1 <<< "${out}")" == 0 ]'
out=$("${E[@]}" ANTHROPIC_API_KEY=${A}-HAND bash -c 'source ${OSA_REPO}/automate/osa_ai_keys.sh
  [ "${ANTHROPIC_API_KEY}" == "'${A}'-HAND" ] && echo kept; bash -c "env" | grep -c "_API_KEY=" ')
check "  a key already exported is kept and un-exported" 'grep -q "^kept$" <<< "${out}" && [ "$(tail -1 <<< "${out}")" == 0 ]'

# 2 osa_ai_keys_exec: the program gets the keys on the private pipe, its environment has none
cat > ${T}/prog.sh <<'EOF'
#!/bin/bash
n=$(env | grep -c "_API_KEY=")
got=$(cat <&${OSA_AI_KEYS_FD})
[ "${got}" == "$(cat ${WANT})" ] && same=same || same=differ
echo "env=${n} pipe=${same}"
EOF
chmod +x ${T}/prog.sh
printf 'ANTHROPIC_API_KEY=%s\nGEMINI_API_KEY=%s\n' ${A} ${G} > ${T}/want
out=$("${E[@]}" WANT=${T}/want bash -c 'source ${OSA_REPO}/automate/osa_ai_keys.sh; osa_ai_keys_exec '${T}'/prog.sh' 2>&1)
check "osa_ai_keys_exec: the manager program's environment has no key, the pipe carries both" '[ "${out}" == "env=0 pipe=same" ]'
out=$("${E[@]}" bash -c 'source ${OSA_REPO}/automate/osa_ai_keys.sh; osa_ai_keys_run env' | grep -c "_API_KEY=")
check "osa_ai_keys_run: one command with the keys in its environment (a check)" '[ "${out}" == 2 ]'

# 3 an agent job's wrapper (--no-load): the given key only, hidden from its helpers, exported for its program
out=$("${E[@]}" ANTHROPIC_API_KEY=${A} bash -c 'source ${OSA_REPO}/automate/osa_ai_keys.sh --no-load
  echo "helper=$(bash -c "env" | grep -c "_API_KEY=")"; osa_ai_keys_release; echo "program=$(bash -c "env" | grep "_API_KEY=" | cut -d= -f1 | tr "\n" " ")"')
check "agent wrapper (--no-load): its helpers see no key" 'grep -q "^helper=0$" <<< "${out}"'
check "  its program gets the given key only (nothing loaded from the store)" 'grep -q "^program=ANTHROPIC_API_KEY $" <<< "${out}"'
out=$("${E[@]}" bash -c 'source ${OSA_REPO}/automate/osa_ai_keys.sh --no-load; osa_ai_keys_release; env' | grep -c "_API_KEY=")
check "  a job given no key (a CLI-login agent) has none" '[ "${out}" == 0 ]'

# 4 the wrappers use it
for w in osa_sip_manager.sh osa_trader_manager.sh osa_hold_manager.sh; do
    check "${w}: the program starts through osa_ai_keys_exec (no plain exec)" 'grep -q "^osa_ai_keys_exec \"\${BIN}\" \"\$@\"" ${REPO}/automate/${w} && ! grep -q "^exec \"\${BIN}\"" ${REPO}/automate/${w}'
done
check "osa_core_agent.sh: --no-load, released right before its exec" 'grep -q "osa_ai_keys.sh --no-load" ${REPO}/automate/osa_core_agent.sh && grep -B1 "^exec \"\${BIN}\"" ${REPO}/automate/osa_core_agent.sh | grep -q "^osa_ai_keys_release"'
check "osa_hold_trader.sh: --no-load, released in the agent branch only" 'grep -q "osa_ai_keys.sh --no-load" ${REPO}/automate/osa_hold_trader.sh && [ "$(grep -c "osa_ai_keys_release" ${REPO}/automate/osa_hold_trader.sh)" == 1 ] && sed -n "/^if \[ \"\$1\" = \"agent\" \]/,/^fi/p" ${REPO}/automate/osa_hold_trader.sh | grep -q osa_ai_keys_release'
check "the managers take the keys first thing in main (mains.cpp aikeys::take)" 'grep -q "osam::aikeys::take();" ${REPO}/cpp/osa_managers/mains.cpp'

# 5 the managers' C++ side (ai_keys.h) on the real spawn path
BIN=${REPO}/cpp/bin/osa_ai_keys_test
if [ -x "${BIN}" ]; then
    mkdir -p ${T}/cpp
    "${E[@]}" "${BIN}" ${T}/cpp > ${T}/cpp.out 2>&1; rc=$?
    sed 's/^/  /' ${T}/cpp.out
    check "osa_ai_keys_test: take(), no key for a non-agent child, the one key for an api-backend agent job" '[ ${rc} -eq 0 ] && grep -q "16 passed, 0 failed" ${T}/cpp.out'
    check "  no made-up value in its output" '! grep -q "MADE-UP" ${T}/cpp.out'
else
    check "${BIN} is built" 'false'
fi

echo "ai_keys_env: ${pass} passed, ${fail} failed"
[ ${fail} -eq 0 ]
