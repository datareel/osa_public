#!/bin/sh
# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
#
# Remakes ./expected: the reference engine's day replays of the synthetic days in ./days (make_inputs.py).
#   OSA_ENGINE=/path/to/osa sh make_goldens.sh
# OSA_ENGINE is the reference engine's already-built osa program (run read-only, never built here). For each core
# expected/<core>/ holds the day summary (summary.json) and the run's journal.jsonl and decisions.jsonl. Every output
# root is a fresh temporary folder; nothing else is read or written.
set -eu
: "${OSA_ENGINE:?set OSA_ENGINE to the reference engine osa program}"
here=$(cd "$(dirname "$0")" && pwd)
repo=$(cd "$here/../../.." && pwd)
tmp=$(mktemp -d "${TMPDIR:-/tmp}/osa_replay_golden.XXXXXX")
trap 'rm -rf "$tmp"' EXIT
export OSA_PROD_DATA="$tmp/prod_root"
unset OSA_DATA || true
mkdir -p "$OSA_PROD_DATA"
rm -rf "$here/expected"
mkdir "$here/expected"
for core in ai_trader open_momentum private_rules public short_bias; do
  rec=""
  [ "$core" = ai_trader ] && rec="--recorded"
  mkdir -p "$here/expected/$core"
  "$OSA_ENGINE" replay --core "$repo/cores/$core/core.json" --fixture "$here/days/$core" --day 2026-12-16 \
    --out "$tmp/$core" --prompts "$repo/osa_prod/cpp/prompts" $rec > "$here/expected/$core/summary.json"
  for f in journal.jsonl decisions.jsonl; do
    [ -f "$tmp/$core/$f" ] && cp "$tmp/$core/$f" "$here/expected/$core/$f"
  done
done
echo "expected outputs remade in $here/expected"
