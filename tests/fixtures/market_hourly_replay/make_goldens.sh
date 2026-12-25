#!/bin/sh
# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
#
# Remakes ./expected: the reference engine's replays of the hourly bar store, the hourly volume picks and the tech
# bars (runs.json) on the synthetic inputs (make_inputs.py), from the output root ./seed.
#   MARKET_ENGINE=/path/to/osa_services sh make_goldens.sh
# MARKET_ENGINE is the reference engine's already-built data program (run read-only, never built here). The saved
# answers are named by the twin's host-free request names (recorded/index.tsv: "<tag>:<path>?<query>"); the engine
# names them by full URL, so a temporary index is made for it with each tag's URL prefix read from the engine program
# itself (the one URL literal in it that ends in the same path). The data and output roots are fresh temporary
# folders; nothing else is read or written. expected/prod_root holds what the runs wrote under the data root (the shared rate
# limiter's state left out: it holds the wall clock); the reports name the roots {prod_root} and {out}.
set -eu
: "${MARKET_ENGINE:?set MARKET_ENGINE to the reference engine data program}"
here=$(cd "$(dirname "$0")" && pwd)
tmp=$(mktemp -d "${TMPDIR:-/tmp}/osa_hourly_replay.XXXXXX")
trap 'rm -rf "$tmp"' EXIT
mkdir -p "$tmp/recorded" "$tmp/stdout" "$tmp/prod_root"
cp -a "$here/seed" "$tmp/out"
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
export OSA_PROD_DATA="$tmp/prod_root"
unset OSA_DATA OSA_OOA_DATA OSA_JOB_DEADLINE || true
python3 - "$here/runs.json" > "$tmp/runs.sh" <<'PY'
import json, shlex, sys
for i, run in enumerate(json.load(open(sys.argv[1]))):
    print("%02d %s" % (i, " ".join(shlex.quote(a) for a in run)))
PY
while read -r n args; do
  eval "set -- $args"
  rc=0
  "$MARKET_ENGINE" market "$@" --recorded "$tmp/recorded" --out "$tmp/out" > "$tmp/stdout/$n.raw" || rc=$?
  sed -e "s#$tmp/prod_root#{prod_root}#g" -e "s#$tmp/out#{out}#g" "$tmp/stdout/$n.raw" > "$tmp/stdout/$n.txt"
  rm -f "$tmp/stdout/$n.raw"
  echo "$rc" > "$tmp/stdout/$n.rc"
done < "$tmp/runs.sh"
rm -rf "$tmp/prod_root/var/rate_limits"
find "$tmp/prod_root" -name '.*.lock' -delete
rm -rf "$here/expected"
mkdir "$here/expected"
cp -a "$tmp/stdout" "$here/expected/stdout"
cp -a "$tmp/prod_root" "$here/expected/prod_root"
echo "expected outputs remade in $here/expected"
