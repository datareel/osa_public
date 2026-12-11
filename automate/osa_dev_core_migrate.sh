#!/bin/bash
#
# osa_dev_core_migrate.sh - copy DEV cores made before 12/04/2026 from the main root's cores/ into DEV's data root.
#
# Since 12/04/2026 every DEV core lives under $OSA_DEV_DATA (~/osa_public_data): the SIP cores' registry and roots in
# $OSA_DEV_DATA/cores (python/osa_sip/osa_sip/cores/registry.py), the hold cores in $OSA_DEV_DATA/cores/hold/<model>
# and their params in $OSA_DEV_DATA/var/osa_hold/<model> (automate/osa_hold_core.sh). Before, DEV made its cores in
# the main root's cores/ folder, which is production's (osa_prod runs its own cores there), so nothing is carried over
# by itself: this script copies the cores the owner names. It only copies: the source (the main root) is read, never
# changed, moved or deleted, and a core DEV has already is never overwritten.
#
#   osa_dev_core_migrate.sh                                  list the cores of the main root and of DEV (no change)
#   osa_dev_core_migrate.sh [--run] sip NAME [NAME ...]      SIP cores: <main>/cores/NAME -> $OSA_DEV_DATA/cores/NAME,
#                                                            its entry of <main>/cores/registry.json added to DEV's
#                                                            registry, and var/managers.off written in the copy (it
#                                                            starts off: osa_core.sh managers ensure NAME turns it on)
#   osa_dev_core_migrate.sh [--run] hold MODEL NAME [NAME ...]
#                                                            hold cores (MODEL tam | fam): <main>/cores/hold/MODEL/NAME
#                                                            and <main>/var/osa_hold/MODEL/NAME (params) copied; then
#                                                            osa_hold_core.sh init MODEL NAME puts one on DEV's list
#
# Without --run it is a dry run: it prints what it would copy. Roots: --main DIR (default $OSA_CORE_MAIN_DATA,
# $OSAdata, $OSA_DATA, else ~/osa_data) and --dev DIR (default $OSA_DEV_DATA, else ~/osa_public_data).
#
# NOTICE: Any program included in this distribution is only for data analysis. It is not financial advice.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

RUN=0
MAIN=${OSA_CORE_MAIN_DATA:-${OSAdata:-${OSA_DATA:-${HOME}/osa_data}}}
DEV=${OSA_DEV_DATA:-${HOME}/osa_public_data}
ARGS=()
while [ $# -gt 0 ]; do
    case "$1" in
        --run) RUN=1; shift ;;
        --main) MAIN=$2; shift 2 ;;
        --dev) DEV=$2; shift 2 ;;
        -h|--help) awk 'NR > 1 && /^#/ { sub(/^# ?/, ""); print; next } NR > 1 { exit }' "$0"; exit 0 ;;
        *) ARGS+=("$1"); shift ;;
    esac
done
set -- "${ARGS[@]}"
usage() { awk 'NR > 1 && /^#/ { sub(/^# ?/, ""); print; next } NR > 1 { exit }' "$0"; exit 64; }
command -v jq > /dev/null || { echo "ERROR - jq is needed"; exit 1; }
MAIN=$(realpath -m "${MAIN}")
DEV=$(realpath -m "${DEV}")
case "${DEV}/" in
    "${MAIN}/"*) echo "ERROR - DEV's root ${DEV} is inside the main root ${MAIN}"; exit 1 ;;
esac
NAME_RE='^[a-z][a-z0-9_-]{0,31}$'
HOLD_RE='^[A-Za-z0-9_-]+$'
WHAT=$([ ${RUN} -eq 1 ] && echo "" || echo "would ")

# every write goes through here: only under DEV's root
dev_path() {
    case "$(realpath -m "$1")/" in
        "${DEV}/"*) return 0 ;;
    esac
    echo "ERROR - $1: this script writes only under ${DEV}"
    exit 1
}

copy_tree() {   # SRC DST: a copy (symbolic links kept as links); never over an existing DST
    local src=$1 dst=$2
    dev_path "${dst}"
    if [ ! -e "${src}" ]; then
        echo "  ${src}: not there, nothing to copy"
        return 1
    fi
    if [ -e "${dst}" ]; then
        echo "  ${dst}: DEV has it already, left as it is"
        return 1
    fi
    echo "  ${WHAT}copy ${src} -> ${dst} ($(du -sh "${src}" 2>/dev/null | cut -f1))"
    if [ ${RUN} -eq 1 ]; then
        mkdir -p "$(dirname "${dst}")" && cp -a "${src}" "${dst}" || { echo "ERROR - copy of ${src} failed"; exit 1; }
    fi
    return 0
}

if [ $# -eq 0 ]; then
    echo "main root ${MAIN} (read only), DEV ${DEV}"
    echo "SIP cores in ${MAIN}/cores/registry.json (production's: copy only the ones DEV made):"
    if [ -f "${MAIN}/cores/registry.json" ]; then
        jq -r '.production as $p | .cores | keys[] | "  \(.)\(if . == $p then " (production)" else "" end)"' "${MAIN}/cores/registry.json"
    else
        echo "  (no registry)"
    fi
    echo "SIP cores in DEV's ${DEV}/cores/registry.json:"
    if [ -f "${DEV}/cores/registry.json" ]; then jq -r '.cores | keys[] | "  \(.)"' "${DEV}/cores/registry.json"; else echo "  (none yet)"; fi
    for m in tam fam; do
        echo "${m} hold cores: main root: $(ls "${MAIN}/cores/hold/${m}" 2>/dev/null | tr '\n' ' ')"
        echo "${m} hold cores: DEV:       $(ls "${DEV}/cores/hold/${m}" 2>/dev/null | tr '\n' ' ')"
    done
    exit 0
fi

KIND=$1; shift
case "${KIND}" in
    sip)
        [ $# -gt 0 ] || usage
        REG=${MAIN}/cores/registry.json
        DREG=${DEV}/cores/registry.json
        [ -f "${REG}" ] || { echo "ERROR - no ${REG}"; exit 1; }
        PROD=$(jq -r '.production' "${REG}")
        RC=0
        for NAME in "$@"; do
            echo "sip core ${NAME}:"
            [[ "${NAME}" =~ ${NAME_RE} ]] || { echo "  ERROR - bad core name"; RC=1; continue; }
            if [ "${NAME}" = "${PROD}" ]; then
                echo "  ERROR - ${NAME} is the main root's production core (its root is the main root itself): not copied"
                RC=1; continue
            fi
            ENTRY=$(jq -c --arg n "${NAME}" '.cores[$n] // empty' "${REG}")
            [ -n "${ENTRY}" ] || { echo "  ERROR - not in ${REG}"; RC=1; continue; }
            copy_tree "${MAIN}/cores/${NAME}" "${DEV}/cores/${NAME}" || { RC=1; continue; }
            echo "  ${WHAT}add ${NAME} ${ENTRY} to ${DREG}; ${WHAT}write ${DEV}/cores/${NAME}/var/managers.off"
            if [ ${RUN} -eq 1 ]; then
                dev_path "${DREG}"
                mkdir -p "${DEV}/cores/${NAME}/var" "$(dirname "${DREG}")"
                echo "copied from ${MAIN}/cores/${NAME} by osa_dev_core_migrate.sh $(date '+%F %T'): off until osa_core.sh managers ensure ${NAME}" \
                    > "${DEV}/cores/${NAME}/var/managers.off"
                [ -f "${DREG}" ] || echo '{"version": 1, "production": "public", "cores": {"public": {"owner": "", "node": ""}}}' > "${DREG}"
                jq --arg n "${NAME}" --argjson e "${ENTRY}" '.cores[$n] = $e' "${DREG}" > "${DREG}.new" && mv -f "${DREG}.new" "${DREG}"
            fi
        done
        exit ${RC} ;;
    hold)
        MODEL=$1; shift
        { [ "${MODEL}" = "tam" ] || [ "${MODEL}" = "fam" ]; } && [ $# -gt 0 ] || usage
        RC=0
        for NAME in "$@"; do
            echo "${MODEL} hold core ${NAME}:"
            if [[ ! "${NAME}" =~ ${HOLD_RE} ]] || [ "${NAME}" = "main" ]; then
                echo "  ERROR - a dev hold core name (letters, digits, _ -; not main)"; RC=1; continue
            fi
            copy_tree "${MAIN}/cores/hold/${MODEL}/${NAME}" "${DEV}/cores/hold/${MODEL}/${NAME}" || { RC=1; continue; }
            copy_tree "${MAIN}/var/osa_hold/${MODEL}/${NAME}" "${DEV}/var/osa_hold/${MODEL}/${NAME}"
            echo "  then: automate/osa_hold_core.sh init ${MODEL} ${NAME} (puts it on DEV's ${MODEL} cores list)"
        done
        exit ${RC} ;;
    *) usage ;;
esac
