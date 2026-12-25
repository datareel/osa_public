#!/bin/sh
# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
#
# Remakes ./expected: the reference engine's market replays (runs.json) on the synthetic inputs (make_inputs.py).
#   MARKET_ENGINE=/path/to/osa_services sh make_goldens.sh
# MARKET_ENGINE is the reference engine's already-built data program (run read-only, never built here). The saved
# answers are named by the twin's host-free request names (recorded/index.tsv: "<tag>:<path>?<query>"); the engine
# names them by full URL, so a temporary index is made for it with each tag's URL prefix read from the engine program
# itself (the one URL literal in it that ends in the same path). Every data and output root of the runs is a fresh
# temporary folder; nothing else is read or written.
set -eu
: "${MARKET_ENGINE:?set MARKET_ENGINE to the reference engine data program}"
here=$(cd "$(dirname "$0")" && pwd)
tmp=$(mktemp -d "${TMPDIR:-/tmp}/osa_market_golden.XXXXXX")
trap 'rm -rf "$tmp"' EXIT
mkdir -p "$tmp/recorded" "$tmp/stdout"
cp -a "$here/prod_root" "$tmp/prod_root"
cp -a "$here/recorded/." "$tmp/recorded/"
strings -n 8 "$MARKET_ENGINE" | grep -E '^https://[A-Za-z0-9.-]+/' | sort -u > "$tmp/urls.txt"
awk -F '\t' -v urls="$tmp/urls.txt" '
  BEGIN { while ((getline u < urls) > 0) { p = u; sub(/^https:\/\/[^\/]+/, "", p); n[p]++; full[p] = u } }
  /^#/ || NF < 2 { next }
  {
    name = $2; i = index(name, ":"); rest = substr(name, i + 1); path = rest; q = index(path, "?")
    if (q) path = substr(path, 1, q - 1)
    if (n[path] != 1) { print "no single engine URL for " path > "/dev/stderr"; exit 3 }
    pre = substr(full[path], 1, length(full[path]) - length(path))
    print $1 "\t" pre rest
  }' "$here/recorded/index.tsv" > "$tmp/recorded/index.tsv"
# the reference engine's own environment names (its data and input roots), set to the temporary folder only
export OSA_PROD_DATA="$tmp/prod_root"
unset OSA_DATA OSA_OOA_DATA || true
python3 - "$here/runs.json" > "$tmp/runs.sh" <<'PY'
import json, shlex, sys
for i, run in enumerate(json.load(open(sys.argv[1]))):
    print("%02d %s" % (i, " ".join(shlex.quote(a) for a in run)))
PY
while read -r n args; do
  eval "set -- $args"
  rc=0
  "$MARKET_ENGINE" market "$@" --recorded "$tmp/recorded" --out "$tmp/out" --in "$here/in" \
    > "$tmp/stdout/$n.raw" || rc=$?
  sed "s#$tmp/out#{out}#g" "$tmp/stdout/$n.raw" > "$tmp/stdout/$n.txt"
  rm -f "$tmp/stdout/$n.raw"
  echo "$rc" > "$tmp/stdout/$n.rc"
done <<EOF2
$(sed "s#{out}#$tmp/out#g" "$tmp/runs.sh")
EOF2
rm -rf "$here/expected"
mkdir "$here/expected"
cp -a "$tmp/out" "$here/expected/out"
cp -a "$tmp/stdout" "$here/expected/stdout"
rm -f "$here/expected/out/market/feed/writer.json"
find "$here/expected" -name '.*.lock' -delete
echo "expected outputs remade in $here/expected"
