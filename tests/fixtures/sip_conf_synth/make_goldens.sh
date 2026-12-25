#!/bin/sh
# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
#
# Remakes ./expected: the reference engine's SIP outcome / confidence / session score commands (make_scenario.STEPS)
# on the synthetic scenario of make_scenario.py.
#   SIP_ENGINE=/path/to/osa_services sh make_goldens.sh
# SIP_ENGINE is the reference engine's already-built data program (run read-only, never built here). The scenario and
# every data, output and home folder of the commands are a fresh temporary folder; nothing else is written.
set -eu
: "${SIP_ENGINE:?set SIP_ENGINE to the reference engine data program}"
here=$(cd "$(dirname "$0")" && pwd)
tmp=$(mktemp -d "${TMPDIR:-/tmp}/osa_sipconf_golden.XXXXXX")
trap 'rm -rf "$tmp"' EXIT
python3 - "$here" "$tmp/scn" "$SIP_ENGINE" <<'PY'
import json, sys
sys.path.insert(0, sys.argv[1])
import make_scenario
make_scenario.build(sys.argv[2])
steps = make_scenario.run_steps(sys.argv[2], [sys.argv[3], "sip"])
with open(sys.argv[2] + "/steps.json", "w", encoding="utf-8") as f:
    json.dump(steps, f, indent=1)
PY
rm -rf "$here/expected"
mkdir -p "$here/expected"
cp "$tmp/scn/steps.json" "$here/expected/steps.json"
cd "$tmp/scn"
for d in prod_root/staging/osa_data/screeners/sip/validation prod_root/staging/osa_data/all_stocks prod_root/var; do
  mkdir -p "$here/expected/$d"
  cp -a "$d/." "$here/expected/$d/"
done
echo "expected outputs remade in $here/expected"
