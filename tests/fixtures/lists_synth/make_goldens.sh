#!/bin/sh
# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
#
# Remakes ./expected: the reference engine's list runs on the synthetic inputs of ./in (make_inputs.py).
#   LISTS_ENGINE=/path/to/osa_services sh make_goldens.sh
# LISTS_ENGINE is the reference engine's already-built data program (run read-only, never built here). Every data and
# output root of the runs is a fresh temporary folder; nothing else is read or written. The temporary folder's path
# is written as @TMP@ in the status files and the logs.
set -u
: "${LISTS_ENGINE:?set LISTS_ENGINE to the reference engine data program}"
here=$(cd "$(dirname "$0")" && pwd)
in=$here/in
tmp=$(mktemp -d "${TMPDIR:-/tmp}/osa_lists_golden.XXXXXX")
trap 'rm -rf "$tmp"' EXIT
exp=$tmp/expected
mkdir -p "$exp"
unset OSA_DATA OSA_PICKS_USER OSA_PICKS_TEST_ID || true

# fresh data root per run: $tmp/<name>/prod_root with the synthetic etc/lists.json
fresh() {
  mkdir -p "$tmp/$1/prod_root/etc"
  cp "$in/etc/lists.json" "$tmp/$1/prod_root/etc/lists.json"
  export OSA_PROD_DATA="$tmp/$1/prod_root"
}
# run NAME ARGS...: the engine's exit code and output (temporary paths as @TMP@)
run() {
  name=$1; shift
  "$LISTS_ENGINE" "$@" >"$tmp/out.txt" 2>&1
  rc=$?
  { echo "rc $rc"; sed "s|$tmp|@TMP@|g" "$tmp/out.txt"; } >"$exp/$name.log"
}
keep() {   # keep SRC DEST: a written file into expected/ (temporary paths as @TMP@ in JSON status files)
  mkdir -p "$(dirname "$exp/$2")"
  case "$2" in
    *status*.json) sed "s|$tmp|@TMP@|g" "$1" >"$exp/$2" ;;
    *) cp "$1" "$exp/$2" ;;
  esac
}
stg() { echo "$OSA_PROD_DATA/staging/osa_data"; }

# ---- ETF list from saved bars; again from saved answers (two pages, one invalid symbol) ----
fresh etf_bars
run etf_bars lists build etf --bars "$in/bars/etf_bars.jsonl" --now 1797298502.25 --osa-data "$in/osa"
keep "$(stg)/var/osa_sip_run_cpp/etf_effective.json" etf_bars/etf_effective.json
keep "$OSA_PROD_DATA/lists/status/etf.json" etf_bars/status_etf.json
fresh etf_answers
run etf_answers lists build etf --answers "$in/answers" --now 1797298502 --osa-data "$in/osa"
keep "$(stg)/var/osa_sip_run_cpp/etf_effective.json" etf_answers/etf_effective.json
keep "$OSA_PROD_DATA/lists/inputs/2026-12-14/etf_bars.jsonl" etf_answers/etf_bars.jsonl

# ---- premium list ----
fresh premium
run premium lists build premium --bars "$in/bars/premium_bars.jsonl" --now 1797298502.5 --osa-data "$in/osa"
keep "$(stg)/var/osa_sip_run_cpp/premium_effective.json" premium/premium_effective.json
keep "$OSA_PROD_DATA/lists/status/premium.json" premium/status_premium.json

# ---- asset names: a saved answer; the day cache over the old file ----
fresh assets
run assets lists build asset_names --answers "$in/answers" --now 1797298502 --osa-data "$in/osa"
keep "$(stg)/var/osa_sip_run_cpp/asset_names.json" assets/asset_names.json
fresh assets_cache
mkdir -p "$(stg)/var/osa_sip_run_cpp" && cp "$in/old_asset_names.json" "$(stg)/var/osa_sip_run_cpp/asset_names.json"
run assets_cache lists build asset_names --answers "$in/answers_short" --now 1797298502 --osa-data "$in/osa"
keep "$(stg)/var/osa_sip_run_cpp/asset_names.json" assets_cache/asset_names.json

# ---- the overnight list: two runs of one night (the second reads the first's quote line); one entry per position ----
mkdir -p "$tmp/reports"
cp "$in/osa/screeners/sip/reports/"*.csv "$tmp/reports/"
touch -d @1797296512 "$tmp/reports/"*.csv
night() {   # night NAME NOW
  run "$1" lists night build --now "$2" --osa-data "$in/osa" --reports "$tmp/reports" --recorded "$in/night/recorded_full.csv"
  s=$(stg)
  keep "$s/screeners/sip/reports/sip_daytrade_top10_night.csv" "$1/sip_daytrade_top10_night.csv"
  keep "$s/var/internal/screeners/sip/reports/sip_daytrade_top10_night.csv" "$1/internal_sip_daytrade_top10_night.csv"
  keep "$s/screeners/sip/reports/sip_daytrade_night.inc.html" "$1/sip_daytrade_night.inc.html"
  keep "$s/all_stocks/osa_sip_night_list_last_update.txt" "$1/osa_sip_night_list_last_update.txt"
  keep "$OSA_PROD_DATA/lists/night/sip_daytrade_top10_night_full.csv" "$1/sip_daytrade_top10_night_full.csv"
  keep "$OSA_PROD_DATA/lists/night/2026-12-14.jsonl" "$1/2026-12-14.jsonl"
  keep "$OSA_PROD_DATA/lists/status/night.json" "$1/status_night.json"
  for f in "$s"/screeners/sip/reports/archive/*.csv; do keep "$f" "$1/archive/$(basename "$f")"; done
}
fresh night
night night_1 1797305403
night night_2 1797307203
fresh night_one_entry
printf '{"schema": "sip_plan/1", "legacy_columns": false}\n' >"$OSA_PROD_DATA/etc/sip_plan.json"
night night_one_entry 1797305403

# ---- the hot picks: the command line, then the synthetic folder folded at four times ----
fresh picks_cli
export OSA_PICKS_USER=tester OSA_PICKS_TEST_ID=abc123
run picks_add lists picks add qza1 --reason "hot  news" --now 2026-12-14T21:00:00
run picks_add_short lists picks add QZB1 --side short --size-factor 2 --sessions post,pre --priority 7 --expires post --now 2026-12-14T21:01:00
run picks_add_bad lists picks add 'A;B' --now 2026-12-14T21:00:00
run picks_list_json lists picks list --json --now 2026-12-14T21:05:00
run picks_remove lists picks remove QZA1 --now 2026-12-14T21:10:00
run picks_list_all lists picks list --all --now 2026-12-14T21:15:00
keep "$(stg)/picks/requests.jsonl" picks_cli/requests.jsonl
keep "$(stg)/picks/active.json" picks_cli/active.json
unset OSA_PICKS_USER OSA_PICKS_TEST_ID
fresh picks_fold
mkdir -p "$(stg)/picks"
cp "$in/picks/requests.jsonl" "$(stg)/picks/requests.jsonl"
for t in 10:30:00 11:30:00 16:30:00 20:30:00; do
  n=$(echo "$t" | tr -d :)
  run "picks_fold_expire_$n" lists picks expire --now "2026-12-14T$t"
  keep "$(stg)/picks/active.json" "picks_fold/active_$n.json"
  run "picks_fold_list_$n" lists picks list --all --now "2026-12-14T$t"
done
run picks_fold_list_json lists picks list --json --now 2026-12-14T10:30:00

rm -rf "$here/expected"
cp -a "$exp" "$here/expected"
echo "expected outputs remade in $here/expected"
