#!/bin/bash
#
# run_osa_agent_core_tests.sh - the AI agent core's decision reader in the C++ trader (cpp/osa_trader/agent.h: what a
# core with "agent": {"enabled": true} in core.json, e.g. claude_ai, reads from <core root>/agent/<day>/) against
# osa_public's cores/agent.py: the controls, every decision's record (applied / fallback and why), the owner's controls
# with the agent's merged, the settings with the agent's entry caps, and the decisions.jsonl it leaves.
#
#   automate/tests/run_osa_agent_core_tests.sh          offline: the recorded Python answers (automate/tests/agent_core)
#   OSA_AGENT_CORE_LIVE=1 OSA_CORE_PY_DIR=~/git/osa_public/python/osa_sip automate/tests/run_osa_agent_core_tests.sh
#        also runs the Python reference on the same cases and compares (needs osa_public)
#   OSA_AGENT_CORE_RECORD=1 OSA_CORE_PY_DIR=... automate/tests/run_osa_agent_core_tests.sh
#        records the expected answers again from the Python reference (then runs the offline tests)
#
# Each case is a core root (agent/<day>/ decision and context files), mtimes.txt (the files' modification times, ET)
# and case.json (now, core.json, limits, phase, the owner's controls, settings). The trader-level parity is the replay
# gate: OSA_CORE_PY_DIR=... automate/tests/run_osa_trader_core_replay.sh claude_ai 2026-10-30
#
# Needs cpp/bin/osa_agent_test (cmake --build cpp/build --target osa_agent_test). Writes only a mktemp folder under
# ${TMPDIR:-/tmp} (removed at the end), never ~/osa_data.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
export OSA_KEYS_DB=/nonexistent/osa_test_keys.ehd   # never the person's own key store
TBIN=${REPO}/cpp/bin/osa_agent_test
FIX=${REPO}/automate/tests/agent_core
if [ ! -x "${TBIN}" ]; then
    echo "ERROR - ${TBIN} is not built (cmake --build cpp/build --target osa_agent_test)"
    exit 1
fi
W=$(mktemp -d "${TMPDIR:-/tmp}/osa_agent_core_test_XXXXXX")
trap 'rm -rf -- "${W:?}"' EXIT
mkdir -p "${W}/data"
export OSA_DATA=${W}/data OSAdata=${W}/data TZ=America/New_York
unset OSA_CORE OSA_CORE_MAIN_DATA

PYDIR=${OSA_CORE_PY_DIR:-}
if [ -n "${OSA_AGENT_CORE_LIVE}${OSA_AGENT_CORE_RECORD}" ] && { [ -z "${PYDIR}" ] || [ ! -d "${PYDIR}/osa_sip" ]; }; then
    echo "ERROR - set OSA_CORE_PY_DIR to osa_public's python/osa_sip"; exit 1
fi

failed=0
passed=0
ok()   { passed=$((passed + 1)); echo "ok   $1"; }
fail() { failed=$((failed + 1)); echo "FAIL $1"; [ -n "$2" ] && echo "  $2"; }

# stage CASE NAME: a fresh copy of the case's root at ${W}/NAME (paths filled in, modification times set)
stage() {
    local src=${FIX}/$1 dst=${W}/$2
    rm -rf -- "${dst}"
    mkdir -p "${dst}"
    cp -a "${src}/." "${dst}/"
    rm -f "${dst}/expected.json" "${dst}/expected_decisions.jsonl"
    sed -i "s#@ROOT@#${dst}#g" "${dst}/case.json"
    [ -f "${dst}/agent/2026-10-30/decisions.jsonl" ] && sed -i "s#@ROOT@#${dst}#g" "${dst}/agent/2026-10-30/decisions.jsonl"
    while read -r f d t; do
        [ -n "${f}" ] && touch -d "${d} ${t}" "${dst}/${f}"
    done < "${dst}/mtimes.txt"
}
# the folder's own path back to @ROOT@ (the recorded answers do not depend on where the test runs)
norm() { sed "s#$2#@ROOT@#g" "$1"; }
jsonl() { local f=$1/agent/2026-10-30/decisions.jsonl; if [ -f "${f}" ]; then norm "${f}" "$1"; fi; }

python_ref() {        # CASE.json -> the Python reference's answer (osa_public's cores/agent.py)
    env PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="${PYDIR}:${PYDIR}/.." python3 - "$1" 2>/dev/null <<'PY'
import dataclasses, datetime, json, sys
from osa_sip.cores import agent
from osa_sip.broker import human
c = json.load(open(sys.argv[1]))
now = datetime.datetime.fromisoformat(c['now'])
cfg = agent.agent_config(c['manifest'])
limits = {'entries': c['limits']['entries'], 'tickers': set(c['limits']['tickers'])}
try:
    ac = agent.controls(c['root'], now, cfg, limits, c['phase'] or None)
except Exception:           # the trader's _load_agent: unreadable, nothing applied
    print(json.dumps({'error': True}))
    sys.exit(0)
h = human.HumanControls.from_summary(c['human'], now.date(), 'test')
agent.merge_human(h, ac)
S = dataclasses.make_dataclass('S', [(k, type(v)) for k, v in c['settings'].items()])
s = agent.clamp_entries(S(**c['settings']), ac)
out = {'controls': ac.summary(), 'decisions': [d.record() for d in ac.decisions], 'human': h.summary(),
       'settings': dataclasses.asdict(s)}
if 'own_rows' in c:         # an ai_trader core's rows from its trade plan (the list rows as their base)
    out['own_rows'] = agent.own_trade_rows(c['root'], now, cfg, c['phase'] or None, c['own_rows'])
print(json.dumps(out))
PY
}

for dir in "${FIX}"/*/; do
    name=$(basename "${dir}")
    [ -f "${dir}/case.json" ] || continue
    if [ -n "${OSA_AGENT_CORE_RECORD}" ]; then
        stage "${name}" "py_${name}"
        python_ref "${W}/py_${name}/case.json" > "${W}/py_${name}.out"
        norm "${W}/py_${name}.out" "${W}/py_${name}" > "${dir}/expected.json"
        jsonl "${W}/py_${name}" > "${dir}/expected_decisions.jsonl"
        echo "recorded ${name}"
    fi
    if [ ! -f "${dir}/expected.json" ]; then fail "${name}" "no expected.json (record with OSA_AGENT_CORE_RECORD=1)"; continue; fi
    stage "${name}" "c_${name}"
    "${TBIN}" "${W}/c_${name}/case.json" > "${W}/c_${name}.out" 2> "${W}/c_${name}.err"
    norm "${W}/c_${name}.out" "${W}/c_${name}" > "${W}/c_${name}.json"
    jsonl "${W}/c_${name}" > "${W}/c_${name}.jsonl"
    if cmp -s "${W}/c_${name}.json" "${dir}/expected.json"; then ok "${name}: controls and records"
    else fail "${name}: controls and records" "$(diff <(tr ',' '\n' < "${dir}/expected.json") <(tr ',' '\n' < "${W}/c_${name}.json") | head -20)"; fi
    if cmp -s "${W}/c_${name}.jsonl" "${dir}/expected_decisions.jsonl"; then ok "${name}: decisions.jsonl"
    else fail "${name}: decisions.jsonl" "$(diff "${dir}/expected_decisions.jsonl" "${W}/c_${name}.jsonl" | head -20)"; fi
    # a second read in the same folder logs nothing new (each outcome once)
    "${TBIN}" "${W}/c_${name}/case.json" > /dev/null 2>&1
    if cmp -s <(jsonl "${W}/c_${name}") "${W}/c_${name}.jsonl"; then ok "${name}: logged once"
    else fail "${name}: logged once"; fi
    if [ -n "${OSA_AGENT_CORE_LIVE}" ]; then
        stage "${name}" "py_${name}"
        python_ref "${W}/py_${name}/case.json" > "${W}/py_${name}.out"
        if cmp -s <(norm "${W}/py_${name}.out" "${W}/py_${name}") "${W}/c_${name}.json" && \
           cmp -s <(jsonl "${W}/py_${name}") "${W}/c_${name}.jsonl"; then ok "${name}: live parity with osa_public"
        else fail "${name}: live parity with osa_public" "$(diff <(norm "${W}/py_${name}.out" "${W}/py_${name}" | tr ',' '\n') <(tr ',' '\n' < "${W}/c_${name}.json") | head -20)"; fi
    fi
done

echo "${passed} passed, ${failed} failed"
[ "${failed}" -eq 0 ]
