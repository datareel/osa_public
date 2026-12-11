#!/bin/bash
# The C++ virtual broker (cpp/osa_trader/virtual.h, cpp/bin/virtual_parity) against osa_public's broker/virtual.py
# (the development version) on the same scripts: account.json, the ledger lines (virtual_miss / virtual_edge_fill /
# session_end_fill) and every step's result must be byte-equal (the work folder's path normalised).
# Scripts (automate/tests/virtual/make_scripts.py): the synthetic ones always (synthetic_hold: a TAM / FAM hold core's
# own account, owner, DAY / GTC, fill_from); with OSA_VIRTUAL_RECORDED="CORE DAY ..."
# the cores' real virtual orders of those days on the real bar cache (read only) of OSA_VIRTUAL_DATA (default ~/osa_data).
#   OSA_CORE_PY_DIR=~/git/osa_public/python/osa_sip automate/tests/run_osa_virtual_tests.sh
#   OSA_VIRTUAL_RECORDED="personal 2026-11-17 news_trader 2026-11-12" OSA_CORE_PY_DIR=... automate/tests/run_osa_virtual_tests.sh

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$(cd "${HERE}/../.." && pwd)
BIN=${OSA_VIRTUAL_BIN:-${REPO}/cpp/bin/virtual_parity}
# the Python reference: osa_public (OSA_PARITY_DEV=<osa_public checkout>, or OSA_CORE_PY_DIR=<its python/osa_sip>)
PYDIR=${OSA_CORE_PY_DIR:-${OSA_PARITY_DEV:+${OSA_PARITY_DEV}/python/osa_sip}}
PYDIR=${PYDIR:-${HOME}/git/osa_public/python/osa_sip}
[ -x "${BIN}" ] || { echo "FAIL no ${BIN}: build cpp first (cmake --build cpp/build --target virtual_parity)"; exit 1; }
[ -n "${PYDIR}" ] && [ -d "${PYDIR}/osa_sip" ] || { echo "FAIL set OSA_CORE_PY_DIR to osa_public's python/osa_sip (the reference)"; exit 1; }
W=$(mktemp -d)
trap 'rm -rf "${W}"' EXIT
pass=0; fail=0
args=()
[ -n "${OSA_VIRTUAL_RECORDED:-}" ] && args=(--recorded "${OSA_VIRTUAL_DATA:-${HOME}/osa_data}" ${OSA_VIRTUAL_RECORDED})
names=$(python3 "${HERE}/virtual/make_scripts.py" "${W}/scripts" "${args[@]}") || { echo "FAIL make_scripts.py"; exit 1; }
for n in ${names}; do
  f=${W}/scripts/${n}.json
  PYTHONPATH="${PYDIR}:${PYDIR}/.." python3 "${HERE}/virtual/virtual_parity.py" "${f}" "${W}/py/${n}" 2>"${W}/py_${n}.err" \
    || { echo "FAIL ${n}: the Python side failed"; tail -3 "${W}/py_${n}.err"; fail=$((fail+1)); continue; }
  "${BIN}" "${f}" "${W}/c/${n}" 2>"${W}/c_${n}.err" || { echo "FAIL ${n}: the C++ side failed"; fail=$((fail+1)); continue; }
  sed -i "s#${W}/py/${n}#WORK#g" "${W}/py/${n}"/*; sed -i "s#${W}/c/${n}#WORK#g" "${W}/c/${n}"/*
  if diff -r "${W}/py/${n}" "${W}/c/${n}" >"${W}/d_${n}.txt"; then
    fills=$(grep -c '"status": "FILLED"' "${W}/py/${n}/account.json")
    lines=$(cat "${W}/py/${n}"/20*.jsonl 2>/dev/null | wc -l)
    echo "ok   ${n}: equal ($(wc -l < "${W}/py/${n}/out.jsonl") steps, ${fills} filled orders, ${lines} ledger lines)"; pass=$((pass+1))
  else
    echo "FAIL ${n}: differs"; head -12 "${W}/d_${n}.txt" | cut -c1-300; fail=$((fail+1))
  fi
done
echo "virtual broker parity: ${pass} equal, ${fail} failed"
[ ${fail} = 0 ]
