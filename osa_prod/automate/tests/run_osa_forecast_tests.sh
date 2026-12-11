#!/bin/bash
# The forecast cone's C++ score and fit (cpp/bin/osa_forecast_score, osa_forecast_fit) against osa_public's Python
# (forecast/score.py, fit.py; OSA_CORE_PY_DIR = osa_public's python/osa_sip) on copies of real data from
# OSA_FORECAST_DATA (default ~/osa_data, read only):
#   score  the last two days rescored from scratch: scores.jsonl, calibration.json, forecast_scores.json byte-equal
#          (the 'updated' times aside), the same stdout
#   fit    the archived lists of OSA_FORECAST_FIT_DAYS (default the last 8 days by name) fit by both: the same
#          samples, counts, keys and selection; every number within a relative OSA_FORECAST_FIT_TOL (1e-5: numpy's
#          BLAS / LAPACK sums in another order and the MM iterations stop at 1e-7)
#   automate/tests/run_osa_forecast_tests.sh

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$(cd "${HERE}/../.." && pwd)
PYDIR=${OSA_CORE_PY_DIR:-${HOME}/git/osa_public/python/osa_sip}     # the Python reference: osa_public
SRC=${OSA_FORECAST_DATA:-${HOME}/osa_data}
TOL=${OSA_FORECAST_FIT_TOL:-1e-5}
[ -n "${PYDIR}" ] && [ -d "${PYDIR}/osa_sip/forecast" ] || { echo "FAIL set OSA_CORE_PY_DIR to osa_public's python/osa_sip"; exit 1; }
for b in osa_forecast_score osa_forecast_fit; do
  [ -x "${REPO}/cpp/bin/${b}" ] || { echo "FAIL no cpp/bin/${b}: build cpp first"; exit 1; }
done
W=$(mktemp -d)
trap 'rm -rf "${W}"' EXIT
pass=0; fail=0
ok()  { echo "ok   $1"; pass=$((pass+1)); }
bad() { echo "FAIL $1"; fail=$((fail+1)); }
PY="python3 ${PYDIR}/osa_forecast.py"
export PYTHONPATH="${PYDIR}:${PYDIR}/.."

# score
days=$(cd "${SRC}/proc/osa_forecast" && ls -d 20??-??-?? | while read d; do [ -s "$d/scores.jsonl" ] && echo "$d"; done | tail -n 2)
for side in py c; do
  mkdir -p "${W}/${side}/proc" "${W}/${side}/var/osa_forecast"
  cp -a "${SRC}/proc/osa_forecast" "${W}/${side}/proc/"
  cp "${SRC}/var/osa_forecast/calibration.json" "${W}/${side}/var/osa_forecast/" 2>/dev/null
  for d in ${days}; do rm -f "${W}/${side}/proc/osa_forecast/${d}/scores.jsonl"; done
done
for d in ${days}; do
  OSA_DATA=${W}/py ${PY} score --day "${d}" --no-db > "${W}/py_${d}.out" 2>/dev/null
  "${REPO}/cpp/bin/osa_forecast_score" --data "${W}/c" --day "${d}" --no-db > "${W}/c_${d}.out" 2>/dev/null
  if cmp -s "${W}/py/proc/osa_forecast/${d}/scores.jsonl" "${W}/c/proc/osa_forecast/${d}/scores.jsonl"; then
    ok "score ${d}: scores.jsonl equal ($(wc -l < "${W}/c/proc/osa_forecast/${d}/scores.jsonl") lines)"
  else bad "score ${d}: scores.jsonl differ"; fi
  for f in var/osa_forecast/calibration.json proc/osa_forecast/forecast_scores.json; do
    if diff <(grep -v '"updated"' "${W}/py/${f}") <(grep -v '"updated"' "${W}/c/${f}") >/dev/null; then ok "score ${d}: ${f} equal"
    else bad "score ${d}: ${f} differs"; fi
  done
  if cmp -s "${W}/py_${d}.out" "${W}/c_${d}.out"; then ok "score ${d}: stdout equal"; else bad "score ${d}: stdout differs"; fi
done

# fit
mkdir -p "${W}/arch" "${W}/fpy" "${W}/fc"
fdays=${OSA_FORECAST_FIT_DAYS:-$(cd "${SRC}/proc/osa_forecast" && ls -d 20??-??-?? | tail -n 8 | tr -d '-')}
for root in "${SRC}/screeners/sip/reports/archive" "${SRC}/var/internal/screeners/sip/reports/archive" "${SRC}/proc/internal/screeners/sip/reports/archive"; do
  [ -d "${root}" ] || continue
  for d in ${fdays}; do find "${root}" -name "sip_daytrade_top10*_${d}_*.csv" -exec ln -sf {} "${W}/arch/" \; ; done
done
OSA_DATA=${SRC} OPENBLAS_NUM_THREADS=2 ${PY} fit --archive "${W}/arch" --out "${W}/fpy" --fit-date 2026-01-01 --reset-calibration > "${W}/fpy.out" 2>"${W}/fpy.err"
"${REPO}/cpp/bin/osa_forecast_fit" --data "${SRC}" --archive "${W}/arch" --out "${W}/fc" --fit-date 2026-01-01 --reset-calibration --threads 2 > "${W}/fc.out" 2>"${W}/fc.err"
if diff <(grep -v '^backtest\|^wrote' "${W}/fpy.err") <(grep -v '^backtest\|^wrote' "${W}/fc.err") >/dev/null; then ok "fit: the same samples per day"; else bad "fit: samples differ"; diff "${W}/fpy.err" "${W}/fc.err" | head -5; fi
for f in forecast_model.json calibration.json; do
  if python3 "${HERE}/forecast/compare_models.py" "${W}/fpy/${f}" "${W}/fc/${f}" "${TOL}" --ignore updated > "${W}/cmp.txt"; then ok "fit: ${f} within ${TOL} ($(head -1 "${W}/cmp.txt"))"
  else bad "fit: ${f}"; cat "${W}/cmp.txt"; fi
done
python3 - "${W}/fpy.out" "${W}/fc.out" <<'PY' && ok "fit: the same heads kept" || bad "fit: the kept heads differ"
import json, sys
a, b = (json.load(open(p))['selection'] for p in sys.argv[1:3])
sys.exit(0 if {k: (v['kept'], v['n']) for k, v in a.items()} == {k: (v['kept'], v['n']) for k, v in b.items()} else 1)
PY
echo "forecast tests: ${pass} passed, ${fail} failed"
[ ${fail} = 0 ]
