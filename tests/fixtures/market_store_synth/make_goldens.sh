#!/bin/sh
# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
#
# Remakes ./expected: the reference engine's osa_market read modes (runs.json) on the synthetic feed files
# (make_inputs.py).
#   STORE_ENGINE=/path/to/osa_market sh make_goldens.sh
# STORE_ENGINE is the reference engine's already-built osa_market (run read-only, never built here). The data folder
# is copied to a fresh temporary folder and always given with --data; the engine's own data root variables are unset.
set -eu
: "${STORE_ENGINE:?set STORE_ENGINE to the reference engine osa_market program}"
here=$(cd "$(dirname "$0")" && pwd)
tmp=$(mktemp -d "${TMPDIR:-/tmp}/osa_market_store_golden.XXXXXX")
trap 'rm -rf "$tmp"' EXIT
cp -a "$here/data" "$tmp/data"
mkdir "$tmp/expected"
unset OSA_DATA OSA_PROD_DATA OSA_DATA || true
export HOME="$tmp/home"
python3 - "$here/runs.json" "$tmp/data" "$here" > "$tmp/runs.txt" <<'PY'
import json, shlex, sys
for i, run in enumerate(json.load(open(sys.argv[1]))):
    args = [a.replace("{data}", sys.argv[2]).replace("{here}", sys.argv[3]) for a in run]
    print("%02d %s" % (i, " ".join(shlex.quote(a) for a in args)))
PY
while read -r n args; do
  eval "set -- $args"
  rc=0
  "$STORE_ENGINE" "$@" > "$tmp/expected/$n.out" 2> "$tmp/expected/$n.err" || rc=$?
  echo "$rc" > "$tmp/expected/$n.rc"
  sed -i "s#$tmp/data#{data}#g; s#$here#{here}#g" "$tmp/expected/$n.out" "$tmp/expected/$n.err"
done < "$tmp/runs.txt"
rm -rf "$here/expected"
cp -a "$tmp/expected" "$here/expected"
echo "expected outputs remade in $here/expected"
