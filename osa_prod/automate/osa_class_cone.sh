#!/bin/bash
#
# osa_class_cone.sh - the TAM / FAM class forecast cone after a TAM / FAM run (python/osa_forecast_classes/hold_cone.py;
# the hold manager starts it after each ok full run of the main core; personal 11/25: "lets produce 3 cone classes SIP,
# TAM, and FAM"). The SIP class cone is osa_sip_cone's spike cone, refit here with --sip-fit (the SIP manager, nightly).
#
#   osa_class_cone.sh tam|fam          the class's cone of its top 10 (refits the class model once a day)
#   osa_class_cone.sh sip-fit          refit the SIP spike model (var/osa_forecast/spike_model.json)
#   osa_class_cone.sh view-tam|view-fam  open the class's cone page (charts and the cone in words) in the browser
#
# NOTICE: Rules based research from public market data. It is not financial advice.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

if [ -z "${TZ}" ]; then export TZ="America/New_York"; fi
if [ -z "${OSA_REPO}" ]; then export OSA_REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd); fi
source ${OSA_REPO}/bash/env/set_vars.sh > /dev/null
case "$1" in
    tam|fam)
        # the sale-day Level 2 read (personal 11/25): the live app key as a market-data key only, with etc/book_depth.on
        if [ -f "${OSAdata}/etc/book_depth.on" ]; then
            _dk=$( source ${OSA_REPO}/automate/osa_keys.sh webull > /dev/null 2>&1; printf '%s\n%s' "${WEBULL_LIVE_APP_KEY}" "${WEBULL_LIVE_APP_SECRET}" )
            export OSA_DEPTH_APP_KEY=$(printf '%s' "${_dk}" | sed -n 1p) OSA_DEPTH_APP_SECRET=$(printf '%s' "${_dk}" | sed -n 2p)
            unset _dk
        fi
        # the option chains (Alpaca OPRA: the drsecrets "news" keys)
        _ak=$( source ${OSA_REPO}/automate/drsecrets.sh news > /dev/null 2>&1; printf '%s\n%s' "${APCA_API_KEY_ID}" "${APCA_API_SECRET_KEY}" )
        export APCA_API_KEY_ID=$(printf '%s' "${_ak}" | sed -n 1p) APCA_API_SECRET_KEY=$(printf '%s' "${_ak}" | sed -n 2p)
        unset _ak
        export OSA_REPO
        exec ${OSA_PYTHON:-python3} ${OSA_REPO}/python/osa_forecast_classes/hold_cone.py --class "$1" --data "${OSAdata}" ;;
    view-tam|view-fam)         # the launcher tiles: the class's cone page (charts + the cone in words) in the browser
        page="${OSAdata}/var/internal/screeners/${1#view-}/reports/forecast/${1#view-}_cone.html"
        [ -f "${page}" ] || { echo "no ${page} yet: it is written after the next ${1#view-} run"; exit 1; }
        exec xdg-open "${page}" ;;
    sip-fit) exec ${OSA_PYTHON:-python3} -I ${OSA_REPO}/python/osa_forecast_classes/spike_fit.py --data "${OSAdata}" ;;
    *) echo "usage: osa_class_cone.sh tam|fam|sip-fit|view-tam|view-fam"; exit 64 ;;
esac
