#!/bin/sh
# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
#
# Remakes ./expected: the reference engine's SIP plan runs on the synthetic inputs of make_inputs.py.
#   SIP_ENGINE=/path/to/osa_services sh make_goldens.sh
# SIP_ENGINE is the reference engine's already-built data program (run read-only, never built here). The inputs, every
# data and output root and the home folder of the runs are a fresh temporary folder; nothing else is written.
set -eu
: "${SIP_ENGINE:?set SIP_ENGINE to the reference engine data program}"
here=$(cd "$(dirname "$0")" && pwd)
repo=$(cd "$here/../../.." && pwd)
tmp=$(mktemp -d "${TMPDIR:-/tmp}/osa_sip_golden.XXXXXX")
trap 'rm -rf "$tmp"' EXIT
rm -rf "$here/expected"
mkdir -p "$here/expected/gainers"
for phase in post pre; do
  mkdir -p "$tmp/$phase/run" "$tmp/$phase/prod_root" "$tmp/$phase/home"
  python3 "$here/make_inputs.py" "$tmp/$phase/run/inputs" "$phase" >/dev/null
  # the post run also has the recorded gainers scan beside its inputs (the gainers files)
  [ "$phase" = post ] && (cd "$repo" && python3 -c "import sys; sys.path.insert(0, '$here'); import make_inputs; \
make_inputs.make_scan('$tmp/post/run/screens_gainers/out/alpaca_scan.json')")
  OSA_PROD_DATA="$tmp/$phase/prod_root" OSA_DATA="$tmp/$phase/none" HOME="$tmp/$phase/home" \
    "$SIP_ENGINE" sip run --inputs "$tmp/$phase/run/inputs" --data "$tmp/$phase/data" \
    --corrections "$tmp/$phase/run/inputs/corrections.json" >/dev/null
  rep="$tmp/$phase/data/screeners/sip/reports"
  mkdir -p "$here/expected/$phase/archive"
  cp "$rep"/*.csv "$here/expected/$phase/"
  cp "$rep"/archive/*.csv "$here/expected/$phase/archive/"
done
cp "$tmp/post/data/screeners/sip/gainers/alpaca_gainers.json" "$here/expected/gainers/"
cp "$tmp/post/data/screeners/sip/gainers/history/2026-12-14/alpaca_gainers_post.json" "$here/expected/gainers/"
echo "expected outputs remade in $here/expected"
