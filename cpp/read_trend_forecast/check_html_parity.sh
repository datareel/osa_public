#!/bin/bash
# Checks that read_trend_forecast writes the same HTML report as trend_report.py.
# Usage: ./check_html_parity.sh FOLDER
#   FOLDER holds *squeeze_trend_forecast_summary_*.csv files and the catalyst CSV and PNG
#   files written next to them by squeeze_forecast.py (any --outdir folder), for example
#   testdata/daily or testdata/intraday.
# trend_report.py was removed from python/technical_analysis/examples/TREND; the copy in
# testdata/ is the last version of it (git ff716a7^) and is the reference used here.
# Both programs rebuild every report from the CSV files into temporary folders and the
# results are compared byte for byte. Run after changing either report generator.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

FOLDER="${1:?usage: $0 FOLDER}"
HERE="$(cd "$(dirname "$0")" && pwd)"
PROGRAM="${PROGRAM:-${HERE}/../bin/read_trend_forecast}"
[ -x "${PROGRAM}" ] || { echo "Build the program first: cmake --build cpp/build"; exit 1; }

WORK="$(mktemp -d)"
trap 'rm -rf "${WORK}"' EXIT
mkdir -p "${WORK}/python" "${WORK}/cpp"
cp "${FOLDER}"/*squeeze_trend_forecast_summary_*.csv "${FOLDER}"/*catalysts_*.csv "${FOLDER}"/*.png "${WORK}/python/" 2>/dev/null

python3 "${HERE}/testdata/trend_report.py" "${WORK}"/python/*squeeze_trend_forecast_summary_*.csv > /dev/null || exit 1
"${PROGRAM}" --html --outdir="${WORK}/cpp" "${WORK}/python" 2> /dev/null

status=0
for report in "${WORK}"/python/*trend_report_*.html; do
  name="$(basename "${report}")"
  if cmp -s "${report}" "${WORK}/cpp/${name}"; then
    echo "SAME       ${name}"
  else
    echo "DIFFERENT  ${name}"
    status=1
  fi
done
exit ${status}
