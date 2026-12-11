#!/bin/bash
# Compares two read_trend_forecast binaries over the test data in this folder.
# Usage: ./run_parity.sh NEW_BINARY REFERENCE_BINARY
#   For example the DataReel 7 build (cpp/bin/read_trend_forecast) against a
#   DataReel 5.10 build of the same program.
# Every case runs both binaries on a fresh copy of the test data, in the same
# folder, and compares stdout, stderr, the exit code and every file written
# (names, bytes and modes). Prints one line per case and a total.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

NEW="${1:?usage: $0 NEW_BINARY REFERENCE_BINARY}"
REF="${2:?usage: $0 NEW_BINARY REFERENCE_BINARY}"
HERE="$(cd "$(dirname "$0")" && pwd)"
NEW="$(realpath "${NEW}")"; REF="$(realpath "${REF}")"

WORK="$(mktemp -d)"
trap 'rm -rf "${WORK}"' EXIT

# Each case: input sets (space separated folders under data/, or file paths) | arguments
CASES=(
  "daily|"
  "daily intraday|"
  "edge|"
  "daily intraday edge|"
  "daily intraday edge|--csv"
  "daily intraday edge|--csv --all"
  "daily intraday edge|--all"
  "edge|--sortby=Ticker --ascending --all"
  "edge|--sortby=Ticker --all"
  "edge|--sortby=Close --top=3"
  "edge|--sortby=Close --ascending --csv --all"
  "edge|--sortby=Reason --csv"
  "edge|--sortby=No_Such_Column --all"
  "edge|--sortby=Bullish_Score --ascending"
  "daily|--sortby=Short_Percent_Of_Float --top=4"
  "daily|--top=0"
  "daily|--top=-2"
  "daily|--top=abc"
  "daily|--top=100 --csv"
  "daily|--html"
  "daily intraday|--html --outdir=out"
  "daily intraday|--html --outdir=out/a/b/c"
  "edge|--html"
  "edge|--html --outdir=out"
  "daily intraday edge|--html_latest"
  "daily intraday edge|--html_latest=latest.html --table_url=../trend_table.html --outdir=site/data"
  "daily intraday edge|--html --html_latest --csv"
  "edge|--html_latest '--table_url=a&b<c>\"d'"
  "daily|--verbose"
  "daily|--debug=3 --verbose --csv"
  "data/daily/squeeze_trend_forecast_summary_20261029_112742.csv|"
  "data/daily/squeeze_trend_forecast_summary_20261029_112742.csv data/daily/squeeze_trend_forecast_summary_20261029_112742.csv daily|--csv"
  "data/edge/squeeze_trend_forecast_summary_2026102_000000.csv|"
  "data/edge/squeeze_trend_forecast_summary_2026102_000000.csv daily|"
  "no_such_folder|"
  "no_such_folder daily|"
  "empty|"
  "|"
  "daily|--help"
  "daily|-?"
  "daily|--version"
  "daily|--ver"
  "daily|-x"
  "daily|--bogus"
  "daily|--HTML --outdir=out"
  "daily|---csv"
  "daily|--sortby"
  "daily|--sortby="
  "daily|--outdir"
  "daily|--table_url=\"quoted\""
  "daily|--sortby= Ticker  --csv"
)

run_case() {   # $1 = binary, $2 = result folder, $3 = inputs, $4 = arguments
  local bin="$1" out="$2" inputs="$3" args="$4"
  rm -rf "${WORK}/run"
  mkdir -p "${WORK}/run/data/empty"
  cp -a "${HERE}/daily" "${HERE}/intraday" "${HERE}/edge" "${WORK}/run/data/"
  local argv=()
  for i in ${inputs}; do
    case "${i}" in
      data/*|no_such_folder) argv+=("${i}") ;;
      *) argv+=("data/${i}") ;;
    esac
  done
  eval "local extra=(${args})"
  (cd "${WORK}/run" && umask 022 && "${bin}" "${extra[@]}" "${argv[@]}" > ../stdout 2> ../stderr; echo $? > ../status)
  rm -rf "${out}"; mkdir -p "${out}"
  mv "${WORK}/stdout" "${WORK}/stderr" "${WORK}/status" "${out}/"
  (cd "${WORK}/run" && find . -printf '%y %m %p\n' | sort > "${out}/tree" &&
     find . -type f | sort | xargs -r md5sum > "${out}/sums")
}

same=0; different=0
for c in "${CASES[@]}"; do
  inputs="${c%%|*}"; args="${c#*|}"
  run_case "${NEW}" "${WORK}/new" "${inputs}" "${args}"
  run_case "${REF}" "${WORK}/ref" "${inputs}" "${args}"
  if diff -r "${WORK}/new" "${WORK}/ref" > "${WORK}/diff" 2>&1; then
    echo "SAME       [${inputs}] ${args}"; same=$((same + 1))
  else
    echo "DIFFERENT  [${inputs}] ${args}"; head -20 "${WORK}/diff" | sed 's/^/    /'
    different=$((different + 1))
  fi
done
echo "${same} same, ${different} different"
[ "${different}" -eq 0 ]
