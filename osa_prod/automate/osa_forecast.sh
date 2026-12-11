#!/bin/bash
#
# osa_forecast.sh - the forecast cone's commands in C++ (osa_public's `osa_forecast.sh` is the development version,
# the same command names and options; docs: cpp/osa_sip_cone/README.md):
#
#   osa_forecast.sh fit [--dry-run] [--reset-calibration] ...  forecast_model.json (cpp/bin/osa_forecast_fit, which also
#                                                              runs the walk-forward backtest: no separate backtest here)
#   osa_forecast.sh score [--day YYYY-MM-DD] [--bars DIR] [--no-db]   score the day's cones (cpp/bin/osa_forecast_score)
#   osa_forecast.sh bars --day YYYY-MM-DD [--archive DIR] [--out DIR] [--period 60d]
#                                                              a day's 5 minute bars for fits (cpp/bin/osa_forecast_tool)
#   osa_forecast.sh eval --stamp S --phase P [--model F] [--calibration F] [--list F]... [--bars-file F]
#                                                              the forecasts of a run as JSON, nothing written
#                                                              (cpp/bin/osa_sip_cone --print)
#   osa_forecast.sh show                                       the model and the latest scores (cpp/bin/osa_forecast_tool)
# --data DIR (before the command, as the Python) sets the data root (default $OSAdata).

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
BIN=${OSA_REPO}/cpp/bin
DATA=${OSA_DATA}
if [ "$1" == "--data" ]; then
    DATA=$2
    shift 2
fi
CMD=$1
[ $# -gt 0 ] && shift
need() { [ -x "${BIN}/$1" ] || { echo "ERROR - ${BIN}/$1 is not built (cmake --build cpp/build --target $1)"; exit 1; }; }
case "${CMD}" in
    fit)
        need osa_forecast_fit
        exec nice -n 10 "${BIN}/osa_forecast_fit" --data "${DATA}" --threads ${OSA_FORECAST_FIT_THREADS:-3} "$@" ;;
    score)
        need osa_forecast_score
        exec "${BIN}/osa_forecast_score" --data "${DATA}" "$@" ;;
    show)
        need osa_forecast_tool
        exec "${BIN}/osa_forecast_tool" --data "${DATA}" show "$@" ;;
    bars)
        need osa_forecast_tool
        source ${OSA_REPO}/automate/osa_market_keys.sh 2> /dev/null       # the Alpaca market data key (environment only)
        exec "${BIN}/osa_forecast_tool" --data "${DATA}" bars "$@" ;;
    eval)
        need osa_sip_cone
        ARGS=()
        while [ $# -gt 0 ]; do
            case "$1" in
                --bars-file) ARGS+=(--bars "$2"); shift 2 ;;
                --stamp|--phase|--model|--calibration|--list) ARGS+=("$1" "$2"); shift 2 ;;
                *) echo "ERROR - eval: unknown option $1"; exit 2 ;;
            esac
        done
        exec "${BIN}/osa_sip_cone" --data "${DATA}" --print --no-charts --no-db "${ARGS[@]}" ;;
    backtest)
        echo "ERROR - backtest: osa_prod's fit runs the walk-forward backtest itself (osa_forecast.sh fit --dry-run shows its selection)"
        exit 2 ;;
    -h|--help|help|"")
        sed -n '2,/^# --data/s/^# \{0,1\}//p' "$0"; exit 0 ;;
    *)
        echo "ERROR - unknown command ${CMD} (fit, score, bars, eval, show)"; exit 2 ;;
esac
