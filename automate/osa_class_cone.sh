#!/bin/bash
#
# osa_class_cone.sh - the class forecast cones, DEV's twin of osa_prod's automate/osa_class_cone.sh (the owner 11/25:
# "lets produce 3 cone classes SIP, TAM, and FAM"): the TAM / FAM class cone after a TAM / FAM run
# (python/osa_forecast_classes/hold_cone.py; DEV's hold manager starts it after each ok full or follow run of the main
# core, as osa_prod's hold_manager.cpp) and the SIP class cone's nightly refit (the SIP manager's daily job
# sip_spike_fit, 20:20).
#
#   osa_class_cone.sh tam|fam            the class's cone of its top 10 (refits the class model once a day)
#   osa_class_cone.sh sip-fit            refit the SIP spike model (python/osa_forecast_classes/spike_fit.py)
#   osa_class_cone.sh view-tam|view-fam  open the class's cone page (charts and the cone in words) in the browser
#
# DEV (12/04/2026): it reads the main root ($OSAdata, production's bars, top 10 lists, SIP lists and Level 2 reads,
# only read) and writes only DEV's root, $OSA_DEV_DATA (~/osa_public_data):
#   tam|fam   $OSA_DEV_DATA/var/osa_forecast/<class>_model.json, $OSA_DEV_DATA/var/internal/screeners/<class>/reports/
#             forecast/ (<class>_forecast_latest.json, <class>_forecast_<stamp>.json, charts/, <class>_cone.html) and
#             the options' open interest record $OSA_DEV_DATA/var/osa_options/oi
#   sip-fit   $OSA_DEV_DATA/var/osa_forecast/spike_model.json
# production's var is never written: hold_cone.py and spike_fit.py refuse an output outside $OSA_DEV_DATA. Nothing is
# downloaded into the main root, so no data flag is asked. The option chains (Alpaca OPRA, read only) use the
# drsecrets "news" market data keys as osa_prod's; the sale-day Level 2 book read is osa_prod's only (osa_public has no
# cpp/bin/osa_trader book-read), so no live app key is loaded here.
#
# NOTICE: Rules based research from public market data. It is not financial advice.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

if [ -z "${TZ}" ]; then export TZ="America/New_York"; fi
if [ -z "${OSA_PUBLIC_REPO}" ]; then export OSA_PUBLIC_REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd); fi
source ${OSA_PUBLIC_REPO}/bash/env/set_vars.sh > /dev/null
DEV_DATA=${OSA_DEV_DATA:-${HOME}/osa_public_data}
export OSA_DEV_DATA=${DEV_DATA}
case "$1" in
    tam|fam)
        # the option chains (Alpaca OPRA: the drsecrets "news" keys), unless the caller has them already
        if [ -z "${APCA_API_KEY_ID}" ] && [ -z "${OSA_CONE_NO_KEYS}" ] && [ -r ${OSA_PUBLIC_REPO}/automate/drsecrets.sh ]; then
            _ak=$( source ${OSA_PUBLIC_REPO}/automate/drsecrets.sh news > /dev/null 2>&1; printf '%s\n%s' "${APCA_API_KEY_ID}" "${APCA_API_SECRET_KEY}" )
            export APCA_API_KEY_ID=$(printf '%s' "${_ak}" | sed -n 1p) APCA_API_SECRET_KEY=$(printf '%s' "${_ak}" | sed -n 2p)
            unset _ak
        fi
        export OSA_REPO=${OSA_REPO:-${OSA_PUBLIC_REPO}}
        exec ${OSA_PYTHON:-python3} ${OSA_PUBLIC_REPO}/python/osa_forecast_classes/hold_cone.py --class "$1" \
             --data "${OSAdata}" --out "${DEV_DATA}" ;;
    view-tam|view-fam)         # the launcher tiles: the class's cone page (charts + the cone in words) in the browser
        page="${DEV_DATA}/var/internal/screeners/${1#view-}/reports/forecast/${1#view-}_cone.html"
        [ -f "${page}" ] || { echo "no ${page} yet: it is written after the next ${1#view-} run"; exit 1; }
        exec xdg-open "${page}" ;;
    sip-fit) exec ${OSA_PYTHON:-python3} -I ${OSA_PUBLIC_REPO}/python/osa_forecast_classes/spike_fit.py --data "${OSAdata}" \
                 --out "${DEV_DATA}/var/osa_forecast/spike_model.json" ;;
    *) echo "usage: osa_class_cone.sh tam|fam|sip-fit|view-tam|view-fam"; exit 64 ;;
esac
