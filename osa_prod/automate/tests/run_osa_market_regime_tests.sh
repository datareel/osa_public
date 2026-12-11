#!/bin/bash
# osa_market_regime show (cpp/bin/osa_market_regime, osa_public market_regime.py show) and the wrapper's show, fully
# offline on scratch data roots: no regime file, the record as written, a config override, changed thresholds and a
# refused config. Each case's stdout + exit code is compared with the recorded answer of osa_public's
# `python -m osa_sip.market_regime show` (automate/tests/market_regime/expected/<case>.ans).
#   automate/tests/run_osa_market_regime_tests.sh
#   OSA_REGIME_PY_DIR=<osa_public>/python/osa_sip automate/tests/run_osa_market_regime_tests.sh    live parity too
#   OSA_REGIME_RECORD=1 OSA_REGIME_PY_DIR=... automate/tests/run_osa_market_regime_tests.sh          re-record
# Never touches ~/osa_data: every command gets --data / OSA_DATA / OSAdata of a scratch root.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$(cd "${HERE}/../.." && pwd)
BIN=${OSA_REGIME_BIN:-${REPO}/cpp/bin/osa_market_regime}
[ -x "${BIN}" ] || { echo "FAIL no ${BIN}: build cpp first (cmake --build cpp/build --target osa_market_regime)"; exit 1; }
FX=${HERE}/market_regime
PYDIR=${OSA_REGIME_PY_DIR:-}
pass=0; fail=0
W=$(mktemp -d)
trap 'rm -rf "${W}"' EXIT
ok()  { echo "ok   $1"; pass=$((pass+1)); }
bad() { echo "FAIL $1"; fail=$((fail+1)); }
export HOME=${W}/home TZ=America/New_York
mkdir -p "${HOME}" "${FX}/expected"

# case NAME REGIME_FILE|- CONFIG_JSON|-
case_() {
  local name=$1 reg=$2 cfg=$3 D=${W}/${1}
  mkdir -p "${D}/var/market_regime"
  [ "${reg}" != "-" ] && cp "${FX}/${reg}" "${D}/var/market_regime/regime.json"
  [ "${cfg}" != "-" ] && printf '%s\n' "${cfg}" > "${D}/var/market_regime/config.json"
  ( export OSA_DATA=${D} OSAdata=${D}; "${BIN}" show --data "${D}" ) > "${W}/c.out" 2> "${W}/c.err"; echo "rc $?" >> "${W}/c.out"
  if [ -n "${PYDIR}" ]; then
    ( export OSA_DATA=${D} OSAdata=${D} PYTHONDONTWRITEBYTECODE=1; cd "${PYDIR}" && python3 -m osa_sip.market_regime show --data "${D}" ) > "${W}/p.out" 2> /dev/null
    echo "rc $?" >> "${W}/p.out"
    if [ -n "${OSA_REGIME_RECORD:-}" ]; then cp "${W}/p.out" "${FX}/expected/${name}.ans"; fi
    if cmp -s "${W}/c.out" "${W}/p.out"; then ok "live parity: ${name}"; else bad "live parity: ${name}"; diff "${W}/p.out" "${W}/c.out" | head -8; fi
  fi
  if cmp -s "${W}/c.out" "${FX}/expected/${name}.ans"; then ok "show ${name} = recorded"
  else bad "show ${name} = recorded"; diff "${FX}/expected/${name}.ans" "${W}/c.out" | head -8; fi
}

case_ none - -
case_ auto regime_auto.json -
case_ override_bear regime_auto.json '{"override": "bear"}'
case_ thresholds regime_corr.json '{"correction_drawdown_pct": 15}'
case_ bad_config regime_corr.json '{"override": "sideways"}'
case_ bear_line regime_corr.json '{"correction_drawdown_pct": 5, "bear_drawdown_pct": 12}'

# the wrapper: show goes to the binary with the data root of OSA_DATA (no refresh, no fetch)
D=${W}/auto
out=$(OSA_REPO=${REPO} OSA_DATA=${D} OSAdata=${D} bash "${REPO}/automate/osa_market_regime.sh" show); rc=$?
if [ ${rc} -eq 0 ] && [ "$(head -1 <<< "${out}")" = "$(head -1 "${FX}/expected/auto.ans")" ]; then ok "osa_market_regime.sh show"
else bad "osa_market_regime.sh show (rc ${rc}): $(head -1 <<< "${out}")"; fi
D=${W}/none
OSA_REPO=${REPO} OSA_DATA=${D} OSAdata=${D} bash "${REPO}/automate/osa_market_regime.sh" show > /dev/null; rc=$?
if [ ${rc} -eq 1 ]; then ok "osa_market_regime.sh show: exit 1 without a regime file"; else bad "wrapper show without a file: rc ${rc}"; fi
# show writes nothing
if [ -z "$(find "${W}/auto" -newer "${W}/auto/var/market_regime/regime.json" -type f)" ]; then ok "show writes nothing"; else bad "show wrote files"; fi
# the usage line names show
"${BIN}" 2>&1 | grep -q '^osa_market_regime show \[--data DIR\]' && ok "usage names show" || bad "usage names show"

echo "market regime tests: ${pass} passed, ${fail} failed"
[ ${fail} -eq 0 ]
