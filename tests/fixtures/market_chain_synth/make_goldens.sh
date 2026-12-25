#!/bin/sh
# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
#
# Remakes ./expected: the reference engine's market chain replays (runs.json) on the synthetic inputs (make_inputs.py).
#   MARKET_ENGINE=/path/to/osa_services MARKET_SRC=/path/to/engine/market/sources sh make_goldens.sh
# MARKET_ENGINE is the reference engine's already-built data program (run read-only, never built here). The saved
# answers are named by the twin's host-free request names (recorded/index.tsv: "<tag>:<path>?<query>"); the engine
# names them by full URL, so a temporary index is made for it: each name's URL prefix is the engine's own URL literal
# (from the program's strings and the request builders' source, MARKET_SRC, read only) whose path is the longest prefix
# of the name's path. Every data and output root of the runs is a fresh
# temporary folder; nothing else is read or written.
set -eu
: "${MARKET_ENGINE:?set MARKET_ENGINE to the reference engine data program}"
: "${MARKET_SRC:?set MARKET_SRC to the reference engine market request builders folder (sources)}"
here=$(cd "$(dirname "$0")" && pwd)
tmp=$(mktemp -d "${TMPDIR:-/tmp}/osa_market_chain_golden.XXXXXX")
trap 'rm -rf "$tmp"' EXIT
mkdir -p "$tmp/recorded" "$tmp/stdout"
cp -a "$here/prod_root" "$here/prod_root_yahoo" "$tmp/"
cp -a "$here/recorded/." "$tmp/recorded/"
{ strings -n 8 "$MARKET_ENGINE" | grep -E '^https://[A-Za-z0-9.-]+/'
  cat "$MARKET_SRC"/*.cpp | grep -oE '"https://[A-Za-z0-9.-]+/[^"]*"' | tr -d '"'; } | sort -u > "$tmp/urls.txt"
python3 - "$tmp/urls.txt" "$here/recorded/index.tsv" > "$tmp/recorded/index.tsv" <<'PY'
import re, sys
urls = [u.strip() for u in open(sys.argv[1]) if u.strip()]
# a printf literal (".../CIK%010lld.json") stands for every path that starts with its text before the first '%'
paths = [(re.sub(r"^https://[^/]+", "", u), u) for u in urls]
paths = [(p.split("%", 1)[0], u.split("%", 1)[0]) if "%" in p else (p, u) for p, u in paths]
for line in open(sys.argv[2]):
    if not line.strip() or line.startswith("#"):
        continue
    name, req = line.rstrip("\n").split("\t", 1)
    rest = req.split(":", 1)[1]
    path = rest.split("?", 1)[0]
    best = [(p, u) for p, u in paths if p and path.startswith(p) and (p == path or p.endswith("/") or u.endswith(p) and "%" in
         next(x for x in urls if x.startswith(u)))]
    if not best:
        sys.exit("no engine URL for " + path)
    n = max(len(p) for p, _ in best)
    best = {u for p, u in best if len(p) == n}
    if len(best) != 1:
        sys.exit("no single engine URL for " + path)
    u = best.pop()
    print(name + "\t" + u[: len(u) - n] + rest)
PY
# the reference engine's own environment names (its data and input roots), set to the temporary folder only
unset OSA_DATA OSA_OOA_DATA || true
python3 - "$here/runs.json" > "$tmp/runs.txt" <<'PY'
import json, shlex, sys
for i, run in enumerate(json.load(open(sys.argv[1]))):
    print("%02d %s %s %s" % (i, run["prod_root"], run.get("out", "out"), " ".join(shlex.quote(a) for a in run["argv"])))
PY
while read -r n prod_root o args; do
  eval "set -- $args"
  rc=0
  OSA_PROD_DATA="$tmp/$prod_root" "$MARKET_ENGINE" market "$@" --recorded "$tmp/recorded" --out "$tmp/$o" --in "$here/in" \
    > "$tmp/stdout/$n.raw" 2>/dev/null || rc=$?
  # the engine's second hold core goes by its owner's name; the twin's is "private" (no owner name in the tree)
  sed -e "s#$tmp/$o#{out}#g" -e 's/"core [A-Za-z0-9_-]*: no \([a-z]*\) core"/"core private: no \1 core"/g' \
    "$tmp/stdout/$n.raw" > "$tmp/stdout/$n.txt"
  rm -f "$tmp/stdout/$n.raw"
  echo "$rc" > "$tmp/stdout/$n.rc"
done < "$tmp/runs.txt"
rm -rf "$here/expected"
mkdir "$here/expected"
for o in $(cut -d' ' -f3 "$tmp/runs.txt" | sort -u); do cp -a "$tmp/$o" "$here/expected/"; done
cp -a "$tmp/stdout" "$here/expected/stdout"
find "$here/expected" -name '.*.lock' -delete
echo "expected outputs remade in $here/expected"
