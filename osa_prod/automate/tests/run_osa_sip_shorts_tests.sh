#!/bin/bash
# The short day trade list of the C++ SIP run (cpp/osa_sip_run/sip_run_shorts.h) against osa_public's shorts.py, on
# recorded production run folders: each run's inputs are copied to a scratch folder with short_top 10, osa_sip_run
# --stage csv writes the list under a scratch --data root, and shorts.build on the same rows.jsonl must give a
# byte-identical sip_daytrade_short_top10.csv. A run with short_top 0 must write no short file.
#   OSA_SHORTS_PY_DIR=<osa_public>/python/osa_sip automate/tests/run_osa_sip_shorts_tests.sh [RUN_FOLDER ...]
# Without run folders it takes the newest 3 under $OSAvar/osa_sip_run_cpp/driver. Never writes to ~/osa_data.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$(cd "${HERE}/../.." && pwd)
BIN=${OSA_SIP_RUN_BIN:-${REPO}/cpp/bin/osa_sip_run}
PYDIR=${OSA_SHORTS_PY_DIR:-${HOME}/git/osa_public/python/osa_sip}
[ -x "${BIN}" ] || { echo "FAIL no ${BIN}: build cpp first (cmake --build cpp/build --target osa_sip_run)"; exit 1; }
[ -f "${PYDIR}/osa_sip/shorts.py" ] || { echo "FAIL no ${PYDIR}/osa_sip/shorts.py (set OSA_SHORTS_PY_DIR)"; exit 1; }
DRV=${OSAvar:-${HOME}/osa_data/var}/osa_sip_run_cpp/driver
RUNS=("$@")
[ ${#RUNS[@]} -gt 0 ] || mapfile -t RUNS < <(ls -1d "${DRV}"/2*/ 2>/dev/null | sort | tail -3)
[ ${#RUNS[@]} -gt 0 ] || { echo "FAIL no run folders"; exit 2; }
W=$(mktemp -d); trap 'rm -rf "${W}"' EXIT
pass=0; fail=0
ok()  { echo "ok   $1"; pass=$((pass+1)); }
bad() { echo "FAIL $1"; fail=$((fail+1)); }
for run in "${RUNS[@]}"; do
  run=${run%/}; name=$(basename "${run}")
  [ -f "${run}/inputs/meta.json" ] || { bad "${name}: no inputs/meta.json"; continue; }
  for top in 10 0; do
    d=${W}/${name}_${top}; mkdir -p "${d}"; cp -r "${run}/inputs" "${d}/inputs"
    python3 -P - "${d}/inputs/meta.json" "${top}" <<'PY'
import json, sys
p, top = sys.argv[1], int(sys.argv[2])
m = json.load(open(p)); m['settings']['short_top'] = top; m['settings']['charts'] = False
json.dump(m, open(p, 'w'))
PY
    (cd "${d}" && "${BIN}" --inputs inputs --out out --stage csv --no-charts --data "${d}/data" > "${d}/run.log" 2>&1)
    rep=${d}/data/screeners/sip/reports
    if [ "${top}" = 0 ]; then
      if ls "${rep}"/sip_daytrade_short_top10* >/dev/null 2>&1; then bad "${name}: short_top 0 wrote a short list"; else ok "${name}: short_top 0 writes none"; fi
      continue
    fi
    phase=$(python3 -P -c "import json,sys;print(json.load(open(sys.argv[1])).get('phase',''))" "${d}/out/lists.json" 2>/dev/null)
    [ -n "${phase}" ] || phase=$(ls "${rep}" | sed -n 's/^sip_daytrade_short_top10_\(pre\|regular\|post\)\.csv$/\1/p' | head -1)
    if ! python3 -P "${HERE}/sip_shorts/py_shorts.py" "${PYDIR}" "${d}" "${phase}" "${d}/py.csv" > "${d}/py.log" 2>&1; then
      bad "${name}: the Python reference failed: $(tail -1 "${d}/py.log")"; continue
    fi
    if cmp -s "${d}/py.csv" "${rep}/sip_daytrade_short_top10.csv" && cmp -s "${d}/py.csv" "${rep}/sip_daytrade_short_top10_${phase}.csv"; then
      ok "${name}: ${phase} short list identical ($(($(wc -l < "${d}/py.csv") - 1)) picks)"
    else
      bad "${name}: ${phase} short list differs: $(diff "${d}/py.csv" "${rep}/sip_daytrade_short_top10.csv" | head -3 | tr '\n' ' ')"
    fi
  done
done
echo "short list: ${pass} ok, ${fail} failed"
[ "${fail}" = 0 ]
