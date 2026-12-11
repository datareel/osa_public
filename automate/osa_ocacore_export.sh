#!/bin/bash
#
# osa_ocacore_export.sh - the AI trader cores' results for https://ocacore.com/ (python/osa_sip/osa_sip/
# ocacore_export.py), the DEV twin of osa_prod's automate/osa_ocacore_export.sh (cpp/bin/osa_ocacore_export): the same
# file (contract ocacore-site/1, websites repo tools/ocacore/SITE_EXPORT_CONTRACT.md), written to
# $OSA_DEV_DATA/ocacore/osa_cores.json (~/osa_public_data). DEV never uploads and never runs from a manager: production's
# SIP manager runs osa_prod's. Production's data is only read. The owner's cores are never in the file.
#
#   osa_ocacore_export.sh [--force] [osa_ocacore_export options]   (--print, --list, --now, --cores, --data, --out)
#
# Without --force it works 04:00-20:15 ET only, like production's. --upload is refused (exit 64).
# OSA_OCACORE_HIDE="key key" leaves those public cores out (fails closed, as production's wrapper).
# Exit: 0 done or outside the hours, 1 the export failed (or a write outside $OSA_DEV_DATA), 64 bad options.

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
export OSA_DATA=${OSA_DATA:-${OSAdata}}
unset OSA_CORE OSA_CORE_MAIN_DATA
FORCE=0
PRINT=0
ARGS=()
for a in "$@"; do
    case "${a}" in
        --upload) echo "osa_ocacore_export: DEV never uploads (production's osa_prod does)"; exit 64 ;;
        --force) FORCE=1 ;;
        --print|--list|-h|--help) PRINT=1; ARGS+=("${a}") ;;
        *) ARGS+=("${a}") ;;
    esac
done
if [ "${PRINT}" == 0 ] && [ "${FORCE}" == 0 ]; then
    HM=$(date +%H%M)
    if [ "${HM}" -lt 400 ] || [ "${HM}" -gt 2015 ]; then
        exit 0
    fi
fi
PY=(env PYTHONPATH=${OSA_PYTHON_HOME}/osa_sip ${OSA_PYTHON:-python3} -m osa_sip.ocacore_export)
# the cores kept off the file (OSA_OCACORE_HIDE="key key"), unless the caller picked its own --cores; as production's
# wrapper it fails closed: a failed --list-public stops the run, and --cores is always passed, even empty, so a hide
# list that hides every public core writes none, never all
if [ "${PRINT}" == 0 ] && [ -n "${OSA_OCACORE_HIDE:-}" ] && [[ " ${ARGS[*]} " != *" --cores "* ]]; then
    DARGS=()
    PREV=""
    for a in "${ARGS[@]}"; do
        [ "${PREV}" == "--data" ] && DARGS=(--data "${a}")
        PREV="${a}"
    done
    PUBLIC=$("${PY[@]}" "${DARGS[@]}" --list-public) || {
        echo "$(date '+%F %T') ERROR osa_ocacore_export: --list-public failed: nothing written"; exit 1; }
    KEEP=""
    for k in ${PUBLIC}; do         # hide from the public set only (never widen it)
        [[ " ${OSA_OCACORE_HIDE//,/ } " == *" ${k} "* ]] || KEEP="${KEEP:+${KEEP},}${k}"
    done
    ARGS+=(--cores "${KEEP}")
fi
exec "${PY[@]}" "${ARGS[@]}"
