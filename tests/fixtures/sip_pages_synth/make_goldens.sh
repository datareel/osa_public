#!/bin/sh
# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
#
# Remakes ./from and ./expected: the reference engine's SIP site pages on the invented inputs of ../sip_synth.
#   SIP_ENGINE=/path/to/osa_services sh make_goldens.sh
# SIP_ENGINE is the reference engine's already-built data program (run read-only, never built here). Every input,
# data root and home folder of the runs is a fresh temporary folder; nothing else is written. OSA_PROD_DATA,
# OSA_DATA and HOME are the reference engine's own variables, pointed into that temporary folder.
#
#   expected/run_legacy, run_one   the pages of two runs into one data root (pre-market at 08:30, then after hours at
#                                  20:00 ET), the scale-in form and the one-entry form (etc/sip_plan.json)
#   expected/pages_legacy, pages_one   `sip pages --from ./from --no-charts` (and --one-entry)
#   expected/pages_errors          a list with no archived run (exit 1), and an --out inside --from (refused, exit 2)
#   expected/*.json, *.rc          each command's standard output (the temporary folder written @TMP@) and exit code
set -eu
: "${SIP_ENGINE:?set SIP_ENGINE to the reference engine data program}"
here=$(cd "$(dirname "$0")" && pwd)
syn=$(cd "$here/../sip_synth" && pwd)
tmp=$(mktemp -d "${TMPDIR:-/tmp}/osa_sip_pages_golden.XXXXXX")
trap 'rm -rf "$tmp"' EXIT
rm -rf "$here/expected" "$here/from"
mkdir -p "$here/expected"
# the engine's exit code into <name>.rc and its output (the temporary folder as @TMP@) into <name>.json
engine() {
  name=$1; shift
  set +e
  "$SIP_ENGINE" "$@" > "$tmp/out.txt" 2>/dev/null
  rc=$?
  set -e
  echo "$rc" > "$here/expected/$name.rc"
  sed "s|$tmp|@TMP@|g" "$tmp/out.txt" > "$here/expected/$name.json"
}
for phase in pre post; do
  mkdir -p "$tmp/in/$phase"
  python3 "$syn/make_inputs.py" "$tmp/in/$phase/run/inputs" "$phase" >/dev/null
done
(cd "$syn" && python3 -c "import make_inputs; make_inputs.make_scan('$tmp/in/post/run/screens_gainers/out/alpaca_scan.json')")
for form in legacy one; do
  mkdir -p "$tmp/$form/prod_root/etc" "$tmp/$form/home"
  [ "$form" = one ] && printf '{"schema": "sip_plan/1", "legacy_columns": false}\n' > "$tmp/$form/prod_root/etc/sip_plan.json"
  for phase in pre post; do
    OSA_PROD_DATA="$tmp/$form/prod_root" OSA_DATA="$tmp/$form/none" HOME="$tmp/$form/home" \
      engine "run_${form}_$phase" sip run --inputs "$tmp/in/$phase/run/inputs" --data "$tmp/$form/data" \
      --corrections "$tmp/in/$phase/run/inputs/corrections.json"
  done
  # the pages only (the lists are ../sip_synth's)
  (cd "$tmp/$form/data" && find screeners/sip/css screeners/sip/watchlists screeners/sip/reports -type f \
    \( -name '*.html' -o -name '*.css' -o -name '*.txt' \) | while read -r f; do
      mkdir -p "$here/expected/run_$form/$(dirname "$f")"; cp "$f" "$here/expected/run_$form/$f"; done)
done
python3 "$here/make_inputs.py" "$tmp/legacy/data" "$here/from"
cp -R "$here/from" "$tmp/from"
export OSA_PROD_DATA="$tmp/prod_root" OSA_DATA="$tmp/none" HOME="$tmp/home"
engine pages_legacy sip pages --from "$tmp/from" --out "$tmp/pages_legacy" --no-charts
engine pages_one sip pages --from "$tmp/from" --out "$tmp/pages_one" --one-entry --no-charts
for form in legacy one; do
  mkdir -p "$here/expected/pages_$form"
  cp -R "$tmp/pages_$form/screeners" "$here/expected/pages_$form/"
done
mkdir -p "$tmp/from2/screeners/sip/reports"
cp "$here/from/screeners/sip/reports/sip_daytrade_top10_post.csv" "$tmp/from2/screeners/sip/reports/"
engine pages_errors sip pages --from "$tmp/from2" --out "$tmp/pages_errors" --no-charts
engine pages_refused sip pages --from "$tmp/from" --out "$tmp/from/preview" --no-charts
echo "expected outputs remade in $here/expected"
