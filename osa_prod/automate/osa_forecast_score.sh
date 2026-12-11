#!/bin/bash
#
# osa_forecast_score.sh - the forecast cone's scoring (C++, cpp/bin/osa_forecast_score; osa_public's
# `osa_forecast.sh score` is the development version): the day's forecasts scored once the bars cover them
# (proc/osa_forecast/<day>/scores.jsonl), the band factors (var/osa_forecast/calibration.json), the Calibration Score
# (proc/osa_forecast/forecast_scores.json), then the forecast object database (osa_forecast_db --once).
#
#   osa_forecast_score.sh [--day YYYY-MM-DD] [--bars DIR ...] [--no-db]      (cron: every 5 minutes 4-20)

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
BIN=${OSA_REPO}/cpp/bin/osa_forecast_score
if [ ! -x "${BIN}" ]; then
    echo "ERROR - ${BIN} is not built (cmake --build cpp/build --target osa_forecast_score)"
    exit 1
fi
exec "${BIN}" --data "${OSA_DATA}" "$@"
