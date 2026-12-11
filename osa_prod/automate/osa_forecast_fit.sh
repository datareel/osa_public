#!/bin/bash
#
# osa_forecast_fit.sh - the forecast cone's nightly model fit (C++, cpp/bin/osa_forecast_fit; osa_public's
# `osa_forecast.sh fit` is the development version): samples from the archived SIP lists and 5 minute bars, the fit,
# the holdout calibration and the walk-forward backtest that keeps only the heads that beat the baseline; writes
# $OSAvar/osa_forecast/forecast_model.json (calibration.json only when missing or --reset-calibration).
#
#   osa_forecast_fit.sh [--dry-run] [--fit-date YYYY-MM-DD] [--threads N] ...      (cron 20:35 weekdays)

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
BIN=${OSA_REPO}/cpp/bin/osa_forecast_fit
if [ ! -x "${BIN}" ]; then
    echo "ERROR - ${BIN} is not built (cmake --build cpp/build --target osa_forecast_fit)"
    exit 1
fi
exec nice -n 10 "${BIN}" --data "${OSA_DATA}" --threads ${OSA_FORECAST_FIT_THREADS:-3} "$@"
