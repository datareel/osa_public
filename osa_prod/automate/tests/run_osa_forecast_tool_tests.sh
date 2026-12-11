#!/bin/bash
#
# run_osa_forecast_tool_tests.sh - automate/osa_forecast.sh show / eval / bars (cpp/bin/osa_forecast_tool, osa_sip_cone
# --print) against osa_public's `osa_forecast.py show / eval / bars` (the development Python):
#   show    on a made-up model and scores (automate/tests/forecast_tool/data) and on an empty root: the recorded
#           Python output, byte for byte
#   --dev   also, live against the Python itself (OSA_PUBLIC_REPO, default ~/git/osa_public), on a scratch copy of the
#           newest run's inputs and lists from $OSA_DATA (read only): eval of every phase (equal within 1e-6) and
#           bars of today for one archived list (a few Alpaca requests, byte for byte)
#   run_osa_forecast_tool_tests.sh [WORK] [--dev]
# Needs cpp/bin/osa_forecast_tool (and osa_sip_cone for --dev). Exit 0 all equal, 1 a difference.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

WORK=""
DEV=0
for a in "$@"; do
    case "${a}" in
        --dev) DEV=1 ;;
        -h|--help) sed -n '2,/^# Needs/s/^# \{0,1\}//p' "$0"; exit 0 ;;
        *) WORK=${a} ;;
    esac
done
OSA_REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
FIX=${OSA_REPO}/automate/tests/forecast_tool
OSA_PUBLIC=${OSA_PUBLIC_REPO:-$HOME/git/osa_public}
LIVE=${OSA_DATA:-$HOME/osa_data}
[ -x ${OSA_REPO}/cpp/bin/osa_forecast_tool ] || { echo "FAIL - cpp/bin/osa_forecast_tool is not built"; exit 1; }
[ -n "${WORK}" ] || WORK=$(mktemp -d /tmp/osa_forecast_tool_test.XXXXXX)
R=${WORK}/run
rm -rf "${R}" && mkdir -p "${R}/empty" || exit 1
export TZ=America/New_York OSA_REPO
PASS=0
FAILS=0
ok() { PASS=$((PASS + 1)); }
bad() { FAILS=$((FAILS + 1)); echo "FAIL $*"; }
cp -r ${FIX}/data ${R}/data
OSAdata=${R}/data OSA_DATA=${R}/data bash ${OSA_REPO}/automate/osa_forecast.sh show > ${R}/show.txt 2>&1
diff ${FIX}/expected/show.txt ${R}/show.txt > /dev/null && ok || bad "show"
OSAdata=${R}/empty OSA_DATA=${R}/empty bash ${OSA_REPO}/automate/osa_forecast.sh show > ${R}/show_empty.txt 2>&1
diff ${FIX}/expected/show_empty.txt ${R}/show_empty.txt > /dev/null && ok || bad "show (no model)"
if [ ${DEV} -eq 1 ]; then
    D=${R}/live
    mkdir -p ${D}/var/osa_forecast ${D}/proc/osa_forecast/inputs ${D}/var/internal/screeners/sip/reports ${R}/arch
    cp ${LIVE}/var/osa_forecast/forecast_model.json ${LIVE}/var/osa_forecast/calibration.json ${D}/var/osa_forecast/ 2> /dev/null
    STAMP=$(ls ${LIVE}/proc/osa_forecast/inputs | tail -2 | head -1)       # not the newest: it may still be written
    cp -r ${LIVE}/proc/osa_forecast/inputs/${STAMP} ${D}/proc/osa_forecast/inputs/
    cp ${LIVE}/var/internal/screeners/sip/reports/sip_daytrade_top10*.csv ${D}/var/internal/screeners/sip/reports/
    P="python3 ${OSA_PUBLIC}/python/osa_sip/osa_forecast.py"
    for ph in pre regular post; do
        (cd ${OSA_PUBLIC}/python/osa_sip && OSA_DATA=${D} ${P} eval --stamp ${STAMP} --phase ${ph} > ${R}/dev_eval_${ph}.json 2> /dev/null)
        OSAdata=${D} OSA_DATA=${D} bash ${OSA_REPO}/automate/osa_forecast.sh eval --stamp ${STAMP} --phase ${ph} > ${R}/eval_${ph}.json 2> /dev/null
        if python3 - ${R}/dev_eval_${ph}.json ${R}/eval_${ph}.json <<'EOF'
import json, sys
a, b = (json.load(open(p)) for p in sys.argv[1:3])
def close(x, y):
    if isinstance(x, float) or isinstance(y, float):
        return x is not None and y is not None and abs(x - y) <= 1e-6 * max(1, abs(x))
    if isinstance(x, dict):
        return isinstance(y, dict) and x.keys() == y.keys() and all(close(x[k], y[k]) for k in x)
    if isinstance(x, list):
        return isinstance(y, list) and len(x) == len(y) and all(close(p, q) for p, q in zip(x, y))
    return x == y
sys.exit(0 if close(a, b) else 1)
EOF
        then ok; else bad "eval ${STAMP} ${ph}"; fi
    done
    DAY=$(date +%F)
    cp ${D}/var/internal/screeners/sip/reports/sip_daytrade_top10_regular.csv ${R}/arch/sip_daytrade_top10_regular_${DAY//-/}_100000.csv
    source ${OSA_REPO}/automate/osa_market_keys.sh 2> /dev/null
    OSA_DATA=${D} ${P} bars --day ${DAY} --archive ${R}/arch --out ${R}/devbars --period 5d 2> /dev/null
    OSAdata=${D} OSA_DATA=${D} bash ${OSA_REPO}/automate/osa_forecast.sh bars --day ${DAY} --archive ${R}/arch --out ${R}/bars --period 5d 2> ${R}/bars.err
    if grep -q "no Alpaca keys" ${R}/bars.err; then
        echo "SKIP bars ${DAY}: the Alpaca key did not load (automate/osa_market_keys.sh: the secrets database)"
    else
        cmp -s ${R}/devbars/${DAY}.csv ${R}/bars/${DAY}.csv && ok || bad "bars ${DAY}"
    fi
fi
echo "forecast tool: ${PASS} passed, ${FAILS} failed (work ${WORK})"
[ ${FAILS} -eq 0 ]
