#!/bin/bash
#
# osa_sip_regression.sh - the SIP regression models' fits in C++ (cpp/bin/osa_regression_fit; osa_public's Python
# regression/ package stays the development version and its parity reference).
#
#   osa_sip_regression.sh fit --model sip|sip_trader     the live fit: $OSAvar/osa_regression/<model>/corrections.json
#                                                        and the reports in $OSAdata/proc/admin/osa_regression
#   osa_sip_regression.sh show --model sip|sip_trader    the live corrections
#
# A failed or timed-out fit writes nothing: the previous corrections stay (36 h max age in their readers). Each fit
# appends {time, model, published, generated, why, rc} to $OSAvar/osa_regression_cpp/fit_gate.jsonl.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

if [ -z "${TZ}" ]; then
    export TZ="America/New_York"
fi
if [ -z "${OSA_REPO}" ]; then
    export OSA_REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
fi
source ${OSA_REPO}/bash/env/set_vars.sh > /dev/null
export OSA_DATA=${OSAdata}
CMD=$1
shift
MODEL=""
while [ $# -gt 0 ]; do
    case "$1" in
        --model) MODEL=$2; shift 2 ;;
        --model=*) MODEL=${1#--model=}; shift ;;
        --core|--core=*) echo "ERROR - osa_prod runs the production core only (dev cores: osa_public)"; exit 64 ;;
        *) echo "ERROR - unknown option $1"; exit 64 ;;
    esac
done
if [ "${MODEL}" != "sip" ] && [ "${MODEL}" != "sip_trader" ]; then
    echo "usage: osa_sip_regression.sh fit|show --model sip|sip_trader"; exit 64
fi
case "${CMD}" in
    show) exec cat ${OSAvar}/osa_regression/${MODEL}/corrections.json ;;
    fit) ;;
    *) echo "usage: osa_sip_regression.sh fit|show --model sip|sip_trader"; exit 64 ;;
esac
BIN=${OSA_REPO}/cpp/bin/osa_regression_fit
ROOT=${OSAvar}/osa_regression_cpp
mkdir -p ${ROOT} ${OSAlogs}
echo "--- $(date '+%H:%M:%S') ${MODEL}: C++ fit written live" >> ${OSAlogs}/osa_regression_cpp_${MODEL}_$(date +%Y%m%d).log
timeout ${OSA_REGRESSION_CPP_TIMEOUT:-180} ${BIN} --model ${MODEL} --data ${OSA_DATA} --live
RC=$?
GEN=""
WHY=""
if [ ${RC} -eq 0 ]; then
    GEN=$(grep -o '"generated": *"[^"]*"' ${ROOT}/${MODEL}/last_fit.json 2>/dev/null | head -1 | sed 's/.*: *"\(.*\)"/\1/')
    BY=cpp
else
    WHY="the C++ live fit failed or timed out (exit ${RC}): the previous corrections stay"
    echo "ERROR - ${MODEL}: ${WHY}"
    BY=none
fi
printf '{"time": "%s", "model": "%s", "published": "%s", "generated": "%s", "why": "%s", "rc": %d, "check": "off"}\n' \
    "$(date -Iseconds)" "${MODEL}" "${BY}" "${GEN}" "${WHY}" ${RC} >> ${ROOT}/fit_gate.jsonl
exit ${RC}
