#!/bin/sh
# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
#
# Remakes ./expected: the reference engine's `osa_services sip cores --latest` in the world of make_world.py.
#   SIP_ENGINE=/path/to/osa_services sh make_goldens.sh
# SIP_ENGINE is the reference engine's already-built data program (run read-only, never built here). The world is a
# fresh temporary folder; nothing else is written. expected/report.json is the command's output with the world's
# folder written @ROOT@; expected/cores/ holds every list file it wrote (*.csv, *.txt; the HTML pages are left out).
set -eu
: "${SIP_ENGINE:?set SIP_ENGINE to the reference engine data program}"
here=$(cd "$(dirname "$0")" && pwd)
tmp=$(mktemp -d "${TMPDIR:-/tmp}/osa_corelists_golden.XXXXXX")
trap 'rm -rf "$tmp"' EXIT
python3 "$here/make_world.py" "$tmp" > /dev/null
OSA_PROD_DATA="$tmp/prod_root" OSA_DATA="$tmp/osa_data" HOME="$tmp/home" \
  "$SIP_ENGINE" sip cores --latest --now 1797296400 > "$tmp/report.json"
rm -rf "$here/expected"
mkdir -p "$here/expected"
sed "s|$tmp|@ROOT@|g" "$tmp/report.json" > "$here/expected/report.json"
(cd "$tmp/prod_root/staging/osa_data" && find cores -type f \( -name '*.csv' -o -name '*.txt' \)) | while read -r f; do
  mkdir -p "$here/expected/$(dirname "$f")"
  cp "$tmp/prod_root/staging/osa_data/$f" "$here/expected/$f"
done
echo "expected outputs remade in $here/expected"
