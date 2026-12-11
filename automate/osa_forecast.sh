#!/bin/bash
#
# OSA forecast cone - the Python side (python/osa_sip/osa_sip/forecast, docs/automation/osa_sip_cone.md):
#
#   osa_forecast.sh fit [--dry-run] [--reset-calibration]   forecast_model.json from the archived lists + bars
#   osa_forecast.sh backtest --out DIR                      walk-forward test against the baseline (scratch DIR)
#   osa_forecast.sh score [--day YYYY-MM-DD]                score the day's cones, calibration + Calibration Score
#   osa_forecast.sh bars --day YYYY-MM-DD                   fetch a day's 5 minute bars for fits / backtests
#   osa_forecast.sh cone --stamp S --phase P [--no-charts] [--no-db] [--print]
#                                                           a run's cones: JSON, JSONL, charts, the database pass
#   osa_forecast.sh eval --stamp S --phase P                the reference forecasts of a run (JSON)
#   osa_forecast.sh show
#
# The cones are drawn in Python (forecast/cone.py + chart.py, the port of osa_prod's cpp/bin/osa_sip_cone); the
# forecast object database is written by public's own cpp/bin/osa_forecast_db (the DataReel store program).
# Optional: OSA_PYTHON (default python3; needs numpy).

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
if [ "$1" == "bars" ] && [ -f ${OSA_PUBLIC_REPO}/automate/osa_market_keys.sh ]; then
    source ${OSA_PUBLIC_REPO}/automate/osa_market_keys.sh    # the Alpaca market data key
fi

exec ${OSA_PYTHON:-python3} ${OSA_PYTHON_HOME}/osa_sip/osa_forecast.py "$@"
