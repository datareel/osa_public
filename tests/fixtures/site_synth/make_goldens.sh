#!/bin/sh
# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
#
# Remakes ./expected: the reference engine's site export and trade report on the invented data folder ./prod_root
# (make_inputs.py), at 2026-12-16 16:30 ET.
#   OSA_ENGINE=/path/to/osa sh make_goldens.sh
# OSA_ENGINE is the reference engine's already-built osa program (run read-only, never built here). The data folder
# is copied to a fresh temporary folder with the repository's core.json files added; nothing else is read or written.
#   expected/site.json         osa export site --print
#   expected/site_notes.txt    what it said on stderr (the left-out cores and days)
#   expected/trades_why.txt    osa report trades --why (the report's reasons, nothing sent)
set -eu
: "${OSA_ENGINE:?set OSA_ENGINE to the reference engine osa program}"
here=$(cd "$(dirname "$0")" && pwd)
repo=$(cd "$here/../../.." && pwd)
tmp=$(mktemp -d "${TMPDIR:-/tmp}/osa_site_golden.XXXXXX")
trap 'rm -rf "$tmp"' EXIT
cp -a "$here/prod_root" "$tmp/prod_root"
for c in public ai_trader open_momentum private_rules tam_public fam_public; do
  mkdir -p "$tmp/prod_root/cores/$c"
  cp "$repo/cores/$c/core.json" "$tmp/prod_root/cores/$c/core.json"
done
export OSA_PROD_DATA="$tmp/prod_root" OSA_REPO="$repo"
unset OSA_DATA || true
rm -rf "$here/expected"
mkdir "$here/expected"
now=2026-12-16T16:30
"$OSA_ENGINE" export site --now $now --print > "$here/expected/site.json" 2> "$tmp/notes"
sed "s|$tmp|{tmp}|g" "$tmp/notes" > "$here/expected/site_notes.txt"
"$OSA_ENGINE" report trades --why --now $now > "$here/expected/trades_why.txt" 2>&1 || true
sed -i "s|$tmp|{tmp}|g" "$here/expected/trades_why.txt"
echo "expected outputs remade in $here/expected"
