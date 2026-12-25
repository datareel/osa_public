#!/bin/sh
# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
#
# Remakes ./expected: the reference engine's hold runs on the synthetic inputs of ./osa (make_inputs.py).
#   HOLD_ENGINE=/path/to/osa_services sh make_goldens.sh
# HOLD_ENGINE is the reference engine's already-built data program (run read-only, never built here). Every data and
# output root of the runs is a fresh temporary folder; nothing else is read or written.
set -eu
: "${HOLD_ENGINE:?set HOLD_ENGINE to the reference engine data program}"
here=$(cd "$(dirname "$0")" && pwd)
osa=$here/osa
tmp=$(mktemp -d "${TMPDIR:-/tmp}/osa_hold_golden.XXXXXX")
trap 'rm -rf "$tmp"' EXIT
mkdir -p "$tmp/prod_root" "$tmp/fam" "$tmp/core"
export OSA_PROD_DATA="$tmp/prod_root"
unset OSA_DATA || true
common="--bars $osa/var/osa_hold/bars.json --hot $osa/news/hot/hot_list.json --osa-data $osa"
# rc 2 is expected for the full runs: QZS0 has too few daily bars
"$HOLD_ENGINE" hold tam run --now 2026-12-14T20:30:01.25-05:00 $common --core-in "$osa" --out "$tmp/tam_full" \
  --log "$tmp/logs/tam_full.log" || [ $? -eq 2 ]
# the follow run starts from the full run's own files and the watch lists
cp -a "$tmp/tam_full/." "$tmp/core/"
cp -a "$osa/profiles" "$osa/etc" "$tmp/core/"
"$HOLD_ENGINE" hold tam follow --now 2026-12-15T17:05:02.5-05:00 $common --core-in "$tmp/core" --out "$tmp/tam_follow" \
  --log "$tmp/logs/tam_follow.log"
"$HOLD_ENGINE" hold fam run --core dev_a --no-watchlists --now 2026-12-14T21:51:45.5-05:00 $common \
  --params "$osa/var/osa_hold/fam/dev_a/params.json" --core-in "$osa/cores/hold/fam/dev_a" --out "$tmp/fam" \
  --log "$tmp/logs/fam.log" || [ $? -eq 2 ]
rm -rf "$here/expected"
mkdir "$here/expected"
for d in tam_full tam_follow fam; do cp -a "$tmp/$d" "$here/expected/$d"; done
find "$here/expected" -name '.*.lock' -delete
echo "expected outputs remade in $here/expected"
