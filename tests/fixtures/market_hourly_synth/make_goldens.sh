#!/bin/sh
# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
#
# Remakes ./expected: the reference engine's hourly market volume commands that make no request (runs.json:
# `market hour-marks` and `market hv-picks-check`) on the synthetic inputs of make_inputs.py.
#   MARKET_ENGINE=/path/to/osa_services sh make_goldens.sh
# MARKET_ENGINE is the reference engine's already-built data program (run read-only, never built here). Its data root
# is a fresh temporary folder; nothing else is read or written. {root} is the inputs' folder, {t:HH:MM} the UTC
# seconds of that US Eastern time on 2026-12-22 (the reports and the status file name the folder {root}). After each run the marks file is kept as expected/marks/<n>.json.
set -eu
: "${MARKET_ENGINE:?set MARKET_ENGINE to the reference engine data program}"
here=$(cd "$(dirname "$0")" && pwd)
tmp=$(mktemp -d "${TMPDIR:-/tmp}/osa_hourly_golden.XXXXXX")
trap 'rm -rf "$tmp"' EXIT
python3 -I "$here/make_inputs.py" "$tmp/in"
mkdir -p "$tmp/stdout" "$tmp/marks" "$tmp/out"
export OSA_PROD_DATA="$tmp/in/prod_root"
unset OSA_DATA OSA_OOA_DATA OSA_JOB_DEADLINE || true
python3 - "$here/runs.json" "$tmp/in" > "$tmp/runs.sh" <<'PY'
import calendar, json, re, shlex, sys
def t(m):
    h, mi = int(m.group(1)), int(m.group(2))
    return str(calendar.timegm((2026, 12, 22, 0, 0, 0)) + (h * 60 + mi) * 60 + 5 * 3600)
for i, run in enumerate(json.load(open(sys.argv[1]))):
    run = [re.sub(r"\{t:(\d\d):(\d\d)\}", t, a.replace("{root}", sys.argv[2])) for a in run]
    print("%02d %s" % (i, " ".join(shlex.quote(a) for a in run)))
PY
while read -r n args; do
  eval "set -- $args"
  rc=0
  "$MARKET_ENGINE" market "$@" --out "$tmp/out" > "$tmp/stdout/$n.raw" || rc=$?
  sed "s#$tmp/in#{root}#g" "$tmp/stdout/$n.raw" > "$tmp/stdout/$n.txt"
  rm -f "$tmp/stdout/$n.raw"
  echo "$rc" > "$tmp/stdout/$n.rc"
  if [ -f "$tmp/in/prod_root/market/hourly/marks/2026-12-22.json" ]; then
    cp "$tmp/in/prod_root/market/hourly/marks/2026-12-22.json" "$tmp/marks/$n.json"
  fi
done < "$tmp/runs.sh"
rm -rf "$here/expected"
mkdir "$here/expected"
cp -a "$tmp/stdout" "$here/expected/stdout"
cp -a "$tmp/marks" "$here/expected/marks"
mkdir "$here/expected/status"
for f in "$tmp/in/prod_root/market/status"/*.json; do
  sed "s#$tmp/in#{root}#g" "$f" > "$here/expected/status/$(basename "$f")"
done
echo "expected outputs remade in $here/expected"
