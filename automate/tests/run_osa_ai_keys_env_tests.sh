#!/bin/bash
# Tests of automate/osa_ai_keys.sh and python/osa_sip/osa_sip/ai_keys.py (12/11/2026 decision D3, the twin of osa_prod's
# run_osa_ai_keys_env_tests.sh): the AI agents' keys are never exported by the manager wrappers; the manager program gets
# them over a private pipe and takes them out of its environment, so its children have none; an agent job's wrapper
# exports its one key for its own exec only. Made-up values only, a scratch HOME, no secrets store.
#   automate/tests/run_osa_ai_keys_env_tests.sh

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

set -u
REPO=$(cd "$(dirname "$0")/../.." && pwd)
W=$(mktemp -d "${TMPDIR:-/tmp}/osa_ai_keys.XXXXXX") || exit 1
trap 'rm -rf "${W}"' EXIT
pass=0; fail=0
check() { if eval "$2"; then echo "ok   $1"; pass=$((pass + 1)); else echo "FAIL $1"; fail=$((fail + 1)); fi; }
K=${REPO}/automate/osa_ai_keys.sh
A=FAKE-ANTHROPIC-KEY-ZZZ1
G=FAKE-GEMINI-KEY-ZZZ2
E=(env -i HOME=${W} PATH=/usr/bin:/bin OSA_PUBLIC_REPO=${W}/norepo PYTHONPATH=${REPO}/python/osa_sip)

# 1 --no-load: a key given in the environment stays a shell variable, never exported to a child
OUT=$("${E[@]}" ANTHROPIC_API_KEY=${A} bash -c "source ${K} --no-load; echo \"shell=\${ANTHROPIC_API_KEY:-none}\"; env | grep -c ANTHROPIC_API_KEY" 2>&1)
check "--no-load: the given key is kept as a shell variable" 'grep -q "^shell=${A}$" <<< "${OUT}"'
check "  and is not in a child's environment" '[ "$(tail -1 <<< "${OUT}")" = 0 ]'
OUT=$("${E[@]}" ANTHROPIC_API_KEY=${A} bash -c "source ${K} --no-load; osa_ai_keys_release; env | grep -c ANTHROPIC_API_KEY" 2>&1)
check "osa_ai_keys_release: exported again (an agent job's own exec only)" '[ "${OUT}" = 1 ]'
OUT=$("${E[@]}" ANTHROPIC_API_KEY=${A} bash -c "source ${K} --no-load; osa_ai_keys_run env | grep -c ANTHROPIC_API_KEY; env | grep -c ANTHROPIC_API_KEY" 2>&1)
check "osa_ai_keys_run: one command with the key, the shell still without" '[ "$(echo ${OUT})" = "1 0" ]'

# 2 loading groups from the store (a stub drsecrets.sh): only the groups named; nothing exported; quiet without it
mkdir -p ${W}/repo/automate
cat > ${W}/repo/automate/drsecrets.sh <<SH
case "\$1" in anthropic) export ANTHROPIC_API_KEY=${A} ;; gemini) export GEMINI_API_KEY=${G} ;; esac
SH
OUT=$("${E[@]}" OSA_PUBLIC_REPO=${W}/repo bash -c "source ${K} gemini; echo \"\${GEMINI_API_KEY:-none} \${ANTHROPIC_API_KEY:-none}\"; env | grep -c _API_KEY" 2>&1)
check "source osa_ai_keys.sh gemini: the gemini key loaded, anthropic not" 'grep -q "^${G} none$" <<< "${OUT}"'
check "  and not exported" '[ "$(tail -1 <<< "${OUT}")" = 0 ]'
OUT=$("${E[@]}" OSA_PUBLIC_REPO=${W}/repo bash -c "source ${K}; echo \"\${GEMINI_API_KEY:-none} \${ANTHROPIC_API_KEY:-none}\"" 2>&1)
check "no group named: both loaded" '[ "${OUT}" = "${G} ${A}" ]'
OUT=$("${E[@]}" bash -c "source ${K} gemini; echo \"rc=\$? \${GEMINI_API_KEY:-none}\"" 2>&1)
check "no drsecrets.sh: quiet, no key" '[ "${OUT}" = "rc=0 none" ]'

# 3 osa_ai_keys_exec: the program gets the keys on a pipe; after take() neither it nor its children have them
cat > ${W}/prog.py <<'PY'
import os, subprocess, sys
fd = os.environ.get('OSA_AI_KEYS_FD', '')
from osa_sip import ai_keys
ai_keys.take()
child = subprocess.run(['/usr/bin/env'], capture_output=True, text=True).stdout
print('fd=%s held=%s env=%s child=%s anth=%s gem=%s' % (
    'yes' if fd.isdigit() else 'no', ','.join(ai_keys.held_names()),
    int(any(k in os.environ for k in ai_keys.DEFAULT_NAMES + ('OSA_AI_KEYS_FD',))),
    int('_API_KEY' in child or 'OSA_AI_KEYS_FD' in child),
    int(ai_keys.get('ANTHROPIC_API_KEY') == sys.argv[1]), int(ai_keys.get('GEMINI_API_KEY') == sys.argv[2])))
env = ai_keys.child_env(name='GEMINI_API_KEY')
print('agent=%d' % subprocess.run(['/usr/bin/env'], capture_output=True, text=True, env=env).stdout.count('_API_KEY='))
PY
OUT=$("${E[@]}" ANTHROPIC_API_KEY=${A} GEMINI_API_KEY=${G} bash -c "source ${K} --no-load; osa_ai_keys_exec python3 ${W}/prog.py ${A} ${G}" 2>&1)
check "osa_ai_keys_exec: keys over the pipe, both held by the program" 'grep -q "^fd=yes held=ANTHROPIC_API_KEY,GEMINI_API_KEY " <<< "${OUT}" && grep -q "anth=1 gem=1$" <<< "${OUT}"'
check "  the program's environment has no key (nor the fd variable)" 'grep -q " env=0 " <<< "${OUT}"'
check "  a plain child of the program has no key" 'grep -q " child=0 " <<< "${OUT}"'
check "  an agent child gets its one key only" 'grep -q "^agent=1$" <<< "${OUT}"'
OUT=$("${E[@]}" ANTHROPIC_API_KEY=${A} bash -c "source ${K} --no-load; osa_ai_keys_exec python3 -c 'import os; print(open(\"/proc/self/environ\",\"rb\").read().count(b\"${A}\"))'" 2>&1)
check "  the key is not even in the program's initial environment (/proc/self/environ)" '[ "${OUT}" = 0 ]'
OUT=$("${E[@]}" bash -c "source ${K} --no-load; osa_ai_keys_exec python3 -c 'import os; print(os.environ.get(\"OSA_AI_KEYS_FD\", \"none\"))'" 2>&1)
check "  no key at all: no pipe" '[ "${OUT}" = none ]'

# 4 the wrappers use it: managers exec through the pipe, agent wrappers release for their exec only
for w in osa_sip_manager.sh osa_trader_manager.sh osa_hold_manager.sh; do
    check "${w}: sources osa_ai_keys.sh and execs through osa_ai_keys_exec, exports no AI key" \
      'grep -q "osa_ai_keys.sh" ${REPO}/automate/${w} && grep -q "^osa_ai_keys_exec " ${REPO}/automate/${w} && ! grep -qE "export (ANTHROPIC|GEMINI)_API_KEY|&& export GEMINI" ${REPO}/automate/${w}'
done
for w in osa_core_agent.sh osa_hold_trader.sh; do
    check "${w}: --no-load, then osa_ai_keys_release right before the agent's exec" \
      'grep -q "osa_ai_keys.sh --no-load" ${REPO}/automate/${w} && [ "$(grep -n osa_ai_keys_release ${REPO}/automate/${w} | head -1 | cut -d: -f1)" -lt "$(grep -n "exec " ${REPO}/automate/${w} | tail -1 | cut -d: -f1)" ]'
done

echo "osa_ai_keys_env: ${pass} passed, ${fail} failed"
[ ${fail} -eq 0 ]
