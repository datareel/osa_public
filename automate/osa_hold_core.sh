#!/bin/bash
#
# osa_hold_core.sh - the TAM / FAM cores (osa_prod's automate/osa_hold_core.sh, the same commands and files; the runs
# are automate/run_osa_tam_model.sh / run_osa_fam_model.sh --core NAME, the params python/osa_hold/osa_hold/params.py,
# the examples python/osa_hold/params_*.example.json). main is production; a dev core runs the same model with
# its own params in shadow (its own plan books and pages, virtual: no broker, no upload) on the shared data (the main
# core's bars of the same slot, the screener tables, the news database, the fundamentals cache, the watch lists).
# SIP keeps first say over the shared databases and traders: a dev core only reads them.
#
#   osa_hold_core.sh list MODEL
#   osa_hold_core.sh init MODEL CORE [--copy-books]     a dev core: its root, its params (a copy of main's or the
#                                                       built-in values), its start capital (TAM $50K, FAM $100K)
#                                                       and its place in the manager's cores list
#   osa_hold_core.sh remove MODEL CORE                  off the manager's cores list (the root is kept)
#   osa_hold_core.sh compare MODEL CORE                 its picks, plans and closed results next to main's
#   osa_hold_core.sh promote MODEL CORE [--force]       its params become DEV's main params (DEV's kept as
#                                                       params.json.prev_<stamp>); after 20:00 or on a weekend unless --force
# MODEL: tam | fam. DEV (12/04/2026): everything this writes is under DEV's data root, $OSA_DEV_DATA (~/osa_public_data),
# never under the main root ($OSAdata, production's: osa_prod runs its hold cores in its cores/hold/): core roots
# $OSA_DEV_DATA/cores/hold/MODEL/CORE, params $OSA_DEV_DATA/var/osa_hold/MODEL/CORE/params.json (main's:
# $OSA_DEV_DATA/var/osa_hold/MODEL/main, else production's $OSAvar/osa_hold/MODEL/main, read only), and the hold
# manager's cores list $OSA_DEV_DATA/etc/osa_hold_manager/MODEL.json (made from the main root's, which is only read;
# python/osa_hold/osa_hold/manager.py reads DEV's when it exists). A write outside $OSA_DEV_DATA is refused.
# automate/osa_dev_core_migrate.sh copies the dev hold cores made before 12/04 (dry run by default).
#
# NOTICE: Rules based estimate from public market data. It is not financial advice.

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
[ -n "${OSA_PUBLIC_REPO}" ] || export OSA_PUBLIC_REPO=${OSA_REPO}
source ${OSA_REPO}/bash/env/set_vars.sh > /dev/null
CMD=$1; MODEL=$2; CORE=$3
usage() { awk 'NR > 1 && /^#/ { sub(/^# ?/, ""); print; next } NR > 1 { exit }' "$0"; exit 64; }
[ "${MODEL}" = "tam" ] || [ "${MODEL}" = "fam" ] || usage
DEV_DATA=${OSA_DEV_DATA:-${HOME}/osa_public_data}
MAIN_CFG=${OSAetc:-${OSAdata}/etc}/osa_hold_manager/${MODEL}.json      # production's: read only
CFG=${DEV_DATA}/etc/osa_hold_manager/${MODEL}.json
ROOT=${DEV_DATA}/cores/hold/${MODEL}
PARAMS=${DEV_DATA}/var/osa_hold/${MODEL}
MAIN_PARAMS=${OSAvar}/osa_hold/${MODEL}                                 # production's: read only
# a write outside DEV's data root is refused (python/osa_devdb.py check_dev_write; the same test in the shell)
dev_write() {
    local real dev
    real=$(realpath -m "$1") dev=$(realpath -m "${DEV_DATA}")
    case "${real}/" in
        "${dev}/"*) return 0 ;;
    esac
    echo "ERROR - $1: DEV writes only under ${DEV_DATA} (\$OSA_DEV_DATA)"
    exit 1
}
main_params() {   # DEV's main params, else production's (read only), else none
    if [ -f ${PARAMS}/main/params.json ]; then echo ${PARAMS}/main/params.json
    elif [ -f ${MAIN_PARAMS}/main/params.json ]; then echo ${MAIN_PARAMS}/main/params.json; fi
}
cores() {   # DEV's cores list; before DEV has one: main and the cores of the main root's list that DEV has
    if [ -f ${CFG} ]; then jq -r '.cores // ["main"] | .[]' ${CFG}
    elif [ -f ${MAIN_CFG} ]; then
        for c in $(jq -r '.cores // ["main"] | .[]' ${MAIN_CFG}); do
            { [ ${c} = main ] || [ -d ${ROOT}/${c} ]; } && echo ${c}
        done
    else echo main; fi
}
set_cores() {   # the new cores list (JSON array) into DEV's manager config (made from the main root's; it reloads it)
    dev_write ${CFG}
    mkdir -p $(dirname ${CFG})
    if [ ! -f ${CFG} ]; then
        if [ -f ${MAIN_CFG} ]; then cp ${MAIN_CFG} ${CFG}; else echo '{}' > ${CFG}; fi
    fi
    jq --argjson c "$1" '.cores = $c' ${CFG} > ${CFG}.new && mv -f ${CFG}.new ${CFG}
}
check_core() {
    [[ "${CORE}" =~ ^[A-Za-z0-9_-]+$ ]] && [ "${CORE}" != "main" ] || { echo "ERROR - a dev core name (letters, digits, _ -; not main)"; exit 64; }
}
case "${CMD}" in
    list)
        for c in $(cores); do
            if [ ${c} = main ]; then p=$(main_params); else p=${PARAMS}/${c}/params.json; fi
            echo "${c}: root $([ ${c} = main ] && echo ${OSAdata} || echo ${ROOT}/${c}), params $([ -n "${p}" ] && [ -f ${p} ] && echo ${p} || echo built-in)"
        done ;;
    init)
        check_core
        R=${ROOT}/${CORE}
        dev_write ${R}; dev_write ${PARAMS}/${CORE}
        mkdir -p ${R}/var ${R}/logs ${R}/screeners ${R}/profiles ${PARAMS}/${CORE}
        for d in var/stock_market_data var/osa_fam db news all_stocks etc; do
            [ -e ${OSAdata}/${d} ] && [ ! -e ${R}/${d} ] && ln -s ${OSAdata}/${d} ${R}/${d}
        done
        for u in ${OSAdata}/profiles/*/; do      # the watch lists are main's (read only); the reports are the core's
            u=$(basename ${u})
            mkdir -p ${R}/profiles/${u}
            [ -d ${OSAdata}/profiles/${u}/watchlists ] && [ ! -e ${R}/profiles/${u}/watchlists ] && ln -s ${OSAdata}/profiles/${u}/watchlists ${R}/profiles/${u}/watchlists
        done
        if [ "$4" = "--copy-books" ] && [ -d ${OSAscreeners}/${MODEL}/reports ]; then
            mkdir -p ${R}/screeners/${MODEL}/reports
            cp -p ${OSAscreeners}/${MODEL}/reports/${MODEL}_plans.json ${R}/screeners/${MODEL}/reports/ 2>/dev/null
            for u in ${OSAdata}/profiles/*/reports/${MODEL}; do
                [ -d ${u} ] || continue
                d=${R}/profiles/$(basename $(dirname $(dirname ${u})))/reports/${MODEL}
                mkdir -p ${d} && cp -p ${u}/*_plans.json ${d}/ 2>/dev/null
            done
        fi
        if [ ! -f ${PARAMS}/${CORE}/params.json ]; then
            MP=$(main_params)
            if [ -n "${MP}" ]; then cp -p ${MP} ${PARAMS}/${CORE}/params.json
            else cp -p ${OSA_REPO}/python/osa_hold/params_${MODEL}.example.json ${PARAMS}/${CORE}/params.json; fi
        fi
        # 11/30/2026: "SIP = 25K, TAM = 50K and FAM = 100K ... on all cores when they start": the core's virtual
        # account starts with its model's capital (plans sized at 10 % of it); keys already set are kept
        CAP=$([ ${MODEL} = fam ] && echo 100000 || echo 50000)
        HS=${R}/trading/hold_settings_${MODEL}.json
        mkdir -p ${R}/trading
        [ -f ${HS} ] || echo '{}' > ${HS}
        jq --argjson c ${CAP} '{virtual_cash: $c, max_exposure: $c, plan_dollars: ($c / 10)} + .' ${HS} > ${HS}.new && mv ${HS}.new ${HS}
        echo "start capital: \$$(jq -r .virtual_cash ${HS}) (${HS})"
        set_cores "$( (cores; echo ${CORE}) | awk '!seen[$0]++' | jq -R . | jq -sc .)"
        echo "core ${CORE} of ${MODEL}: root ${R}, params ${PARAMS}/${CORE}/params.json; on the manager's cores list (the next slot runs it)" ;;
    remove)
        check_core
        set_cores "$(cores | grep -vx "${CORE}" | jq -R . | jq -sc .)"
        echo "core ${CORE} off the ${MODEL} manager's cores list (root ${ROOT}/${CORE} kept)" ;;
    compare)
        check_core
        show() {   # root label
            local s=$1/screeners/${MODEL}/reports/${MODEL}_summary.json b=$1/screeners/${MODEL}/reports/${MODEL}_plans.json
            printf '%-8s run %-19s top: %s\n' "$2" "$(jq -r '.generated // "-"' ${s} 2>/dev/null)" "$(jq -r '(.top10 // []) | join(" ")' ${s} 2>/dev/null)"
            jq -r --arg l "$2" '"\($l)  active \(.active | length) (open \([.active[] | select(.status == "OPEN")] | length)), closed \(.closed | length), closed results: " +
                (([.closed[] | select(.result_pct != null) | .result_pct]) as $r | if ($r | length) == 0 then "none" else
                 "\($r | length) trades, \([$r[] | select(. > 0)] | length) wins, average \((($r | add) / ($r | length) * 1000 | round) / 10)%" end)' ${b} 2>/dev/null
        }
        show ${OSAdata} main
        show ${ROOT}/${CORE} ${CORE}
        if [ -f ${PARAMS}/${CORE}/params.json ]; then
            echo "params that differ from main:"
            MP=$(main_params)
            jq -n --slurpfile a ${PARAMS}/${CORE}/params.json --slurpfile b <( [ -n "${MP}" ] && cat ${MP} || cat ${OSA_REPO}/python/osa_hold/params_${MODEL}.example.json ) \
               '($a[0].params // $a[0]) as $x | ($b[0].params // $b[0]) as $y | $x | to_entries[] | select(.key | startswith("_") | not) | select($y[.key] != .value) | "  \(.key): \($y[.key]) -> \(.value)"' -r
        fi ;;
    promote)
        check_core
        H=$(date +%H); D=$(date +%u)
        if [ "$4" != "--force" ] && [ ${D} -le 5 ] && [ ${H} -ge 4 ] && [ ${H} -lt 20 ]; then
            echo "ERROR - promote after 20:00 or on a weekend (--force to do it now)"; exit 1
        fi
        [ -f ${PARAMS}/${CORE}/params.json ] || { echo "ERROR - no params file for ${CORE}"; exit 1; }
        dev_write ${PARAMS}/main
        mkdir -p ${PARAMS}/main
        STAMP=$(date +%Y%m%d_%H%M%S)
        [ -f ${PARAMS}/main/params.json ] && cp -p ${PARAMS}/main/params.json ${PARAMS}/main/params.json.prev_${STAMP}
        cp -p ${PARAMS}/${CORE}/params.json ${PARAMS}/main/params.json.new && mv -f ${PARAMS}/main/params.json.new ${PARAMS}/main/params.json
        echo "${MODEL}: core ${CORE}'s params are DEV's main params, ${PARAMS}/main/params.json (the old ones: params.json.prev_${STAMP}; production's are not changed)" ;;
    *) usage ;;
esac
