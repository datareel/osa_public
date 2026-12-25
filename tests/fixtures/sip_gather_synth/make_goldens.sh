#!/bin/sh
# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
#
# Remakes ./expected: the reference engine's SIP gather runs (runs.json) on the synthetic inputs (make_inputs.py).
#   GATHER_ENGINE=/path/to/osa_services MARKET_SRC=/path/to/engine/market/sources sh make_goldens.sh
# GATHER_ENGINE is the reference engine's already-built data program (run read-only, never built here). The saved
# answers are named by the twin's host-free request names (recorded/index.tsv: "<tag>:<path>?<query>"); the engine
# names them by full URL, so a temporary index is made for it: each name's URL prefix is the engine's own URL literal
# (from the program's strings and the request builders' source, MARKET_SRC, read only) whose path is the longest prefix
# of the name's path. Every input, data, output and home folder of the runs is a fresh temporary folder, written as
# @TMP@ in the expected files; nothing else is read or written.
set -eu
: "${GATHER_ENGINE:?set GATHER_ENGINE to the reference engine data program}"
: "${MARKET_SRC:?set MARKET_SRC to the reference engine market request builders folder (sources)}"
here=$(cd "$(dirname "$0")" && pwd)
tmp=$(mktemp -d "${TMPDIR:-/tmp}/osa_sip_gather_golden.XXXXXX")
trap 'rm -rf "$tmp"' EXIT
mkdir -p "$tmp/recorded" "$tmp/stdout" "$tmp/home"
cp -a "$here/in" "$tmp/in"
cp "$here"/settings*.json "$tmp/"
cp -a "$here/recorded/." "$tmp/recorded/"
{ strings -n 8 "$GATHER_ENGINE" | grep -E '^https://[A-Za-z0-9.-]+/'
  cat "$MARKET_SRC"/*.cpp | grep -oE '"https://[A-Za-z0-9.-]+/[^"]*"' | tr -d '"'; } | sort -u > "$tmp/urls.txt"
python3 - "$tmp/urls.txt" "$here/recorded/index.tsv" > "$tmp/recorded/index.tsv" <<'PY'
import re, sys
urls = [u.strip() for u in open(sys.argv[1]) if u.strip()]
paths = [(re.sub(r"^https://[^/]+", "", u), u) for u in urls]
paths = [(p.split("%", 1)[0], u.split("%", 1)[0]) if "%" in p else (p, u) for p, u in paths]
for line in open(sys.argv[2]):
    if not line.strip() or line.startswith("#"):
        continue
    name, req = line.rstrip("\n").split("\t", 1)
    rest = req.split(":", 1)[1]
    path = rest.split("?", 1)[0]
    best = [(p, u) for p, u in paths if p and path.startswith(p) and (p == path or p.endswith("/"))]
    if not best:
        sys.exit("no engine URL for " + path)
    n = max(len(p) for p, _ in best)
    best = {u for p, u in best if len(p) == n}
    if len(best) > 1:   # one path on two hosts: the host named like the request's tag (yahoo_fc -> fc.yahoo...)
        tag = req.split(":", 1)[0].split("_")
        best = {u for u in best if all(w in u.split("/")[2] for w in tag)} or best
    if len(best) != 1:
        sys.exit("no single engine URL for " + path + ": " + " ".join(sorted(best)))
    u = best.pop()
    print(name + "\t" + u[: len(u) - n] + rest)
PY
# the reference engine's own environment names (its data and input roots, its archive), set to the temporary folder
# only or unset
unset OSA_OOA_DATA OSA_ARCHIVE || true
python3 - "$here/runs.json" > "$tmp/runs.txt" <<'PY'
import json, shlex, sys
for i, run in enumerate(json.load(open(sys.argv[1]))):
    print("%02d %s %s %s %s %s" % (i, run["prod_root"], run["state"], run["out"], run["settings"],
                                   " ".join(shlex.quote(a) for a in run["argv"])))
PY
while read -r n prod_root state o settings args; do
  eval "set -- $args"
  [ -d "$tmp/state_$state" ] || cp -a "$here/$prod_root" "$tmp/state_$state"
  if [ -d "$here/seed/$o" ] && [ ! -d "$tmp/$o" ]; then cp -a "$here/seed/$o" "$tmp/$o"; fi
  rc=0
  HOME="$tmp/home" OSA_PROD_DATA="$tmp/state_$state" OSA_DATA="$tmp/in" \
    "$GATHER_ENGINE" sip gather "$@" --recorded "$tmp/recorded" --out "$tmp/$o" --settings "$tmp/$settings" \
    > "$tmp/stdout/$n.raw" 2>/dev/null || rc=$?
  sed "s#$tmp#@TMP@#g" "$tmp/stdout/$n.raw" > "$tmp/stdout/$n.txt"
  rm -f "$tmp/stdout/$n.raw"
  echo "$rc" > "$tmp/stdout/$n.rc"
done < "$tmp/runs.txt"
rm -rf "$here/expected"
mkdir "$here/expected"
for o in $(cut -d' ' -f4 "$tmp/runs.txt" | sort -u); do cp -a "$tmp/$o" "$here/expected/"; done
cp -a "$tmp/stdout" "$here/expected/stdout"
find "$here/expected" -name '.*.lock' -delete
find "$here/expected" -type f \( -name '*.json' -o -name '*.jsonl' -o -name '*.csv' -o -name '*.txt' \) \
  -exec sed -i "s#$tmp#@TMP@#g" {} +
echo "expected outputs remade in $here/expected"
