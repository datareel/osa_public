#!/bin/bash
#
# osa_prod's C++ regression fits ($OSA_PROD_REPO/cpp/bin/osa_regression_fit) beside the Python fits, by hand: parity
# tooling (docs/automation/osa_sip_regression_cpp.md). osa_public's live corrections are always the Python fit's.
#
#   osa_sip_regression_cpp.sh shadow --model sip|sip_trader [--core NAME] [--compare-only]
#        the C++ fit on a copy of the inputs into $OSA_DATA/var/osa_regression_cpp/<model>/ (never the live
#        corrections), then the Python fit of the same copy and the compare (compare.txt, parity.jsonl).
#        (osa_sip_regression.sh no longer runs it after each fit: 11/23/2026)
#   osa_sip_regression_cpp.sh switch      gone: says the Python fit writes the live corrections
#   osa_sip_regression_cpp.sh park | unpark      stop / resume the shadow compare
#   osa_sip_regression_cpp.sh status [--model M] the switch and the last compare of each model
#
# OSA_REGRESSION=off (where SIP and the trader apply corrections) is untouched by all of this.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

if [ -z "${TZ}" ]; then
    export TZ="America/New_York"
fi
if [ -z "${OSA_PUBLIC_REPO}" ]; then
    export OSA_PUBLIC_REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
fi
if [ ! -f ${OSA_PUBLIC_REPO}/bash/env/set_vars.sh ]; then
    echo "ERROR - Missing ENV cfg file: ${OSA_PUBLIC_REPO}/bash/env/set_vars.sh"
    exit 1
fi
source ${OSA_PUBLIC_REPO}/bash/env/set_vars.sh > /dev/null
export OSA_DATA=${OSAdata}
source ${OSA_PUBLIC_REPO}/automate/osa_core_env.sh "$@" || exit 64

PY=${OSA_PYTHON:-python3}
BIN=${OSA_PROD_REPO:-${HOME}/git/osa_prod}/cpp/bin/osa_regression_fit     # osa_prod's build (osa_public is Python)
ROOT=${OSA_DATA}/var/osa_regression_cpp
TIMEOUT=${OSA_REGRESSION_CPP_TIMEOUT:-180}

cmd=$1
shift
model=""
value=""
compare_only=0
while [ $# -gt 0 ]; do
    case "$1" in
        --model) model=$2; shift ;;
        --model=*) model=${1#--model=} ;;
        --core) shift ;;
        --core=*) ;;
        --compare-only) compare_only=1 ;;
        python|cpp|default) value=$1 ;;
        *) echo "ERROR - unknown argument $1"; exit 64 ;;
    esac
    shift
done
need_model() {
    if [ "${model}" != "sip" ] && [ "${model}" != "sip_trader" ]; then
        echo "usage: $0 ${cmd} --model sip|sip_trader"
        exit 64
    fi
}
mkdir -p ${ROOT}

case "${cmd}" in
    shadow)
        need_model
        if [ ${compare_only} -eq 0 ]; then
            if [ ! -x ${BIN} ]; then
                echo "C++ regression shadow ${model}: ${BIN} not built (osa_prod)"
                exit 0
            fi
            nice -n 10 timeout ${TIMEOUT} ${BIN} --model ${model} --data ${OSA_DATA}
            rc=$?
            if [ ${rc} -ne 0 ]; then
                echo "C++ regression shadow ${model}: the C++ fit failed (exit ${rc}); nothing compared"
                exit ${rc}
            fi
        fi
        cd ${OSA_PYTHON_HOME}/osa_sip && nice -n 10 timeout ${TIMEOUT} ${PY} -m osa_sip.regression.cpp_shadow compare \
            --model ${model} --data ${OSA_DATA}
        exit $?
        ;;
    switch)
        echo "osa_public has no fit switch (11/23/2026): the Python fit writes the live corrections; the C++ fit is osa_prod's"
        exit 0
        ;;
    park)
        touch ${ROOT}/shadow_parked
        echo "C++ regression shadow: parked (${ROOT}/shadow_parked)"
        exit 0
        ;;
    unpark)
        rm -f ${ROOT}/shadow_parked
        echo "C++ regression shadow: on"
        exit 0
        ;;
    status)
        for m in ${model:-sip sip_trader}; do
            cd ${OSA_PYTHON_HOME}/osa_sip && echo "${m}: live fit $(${PY} -m osa_sip.regression.cpp_shadow engine --model ${m} --data ${OSA_DATA})"
            if [ -f ${ROOT}/${m}/compare.txt ]; then
                sed 's/^/  /' ${ROOT}/${m}/compare.txt | head -20
            fi
            if [ -f ${ROOT}/${m}/parity.jsonl ]; then
                n=$(wc -l < ${ROOT}/${m}/parity.jsonl)
                ok=$(grep -c '"match": true' ${ROOT}/${m}/parity.jsonl)
                echo "  parity.jsonl: ${ok} of ${n} compares matched"
            fi
        done
        exit 0
        ;;
    *)
        sed -n '3,18p' $0
        exit 64
        ;;
esac
