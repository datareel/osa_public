#!/bin/bash
# Tests of python/osa_agents/agent_inputs.py feedback() (the AI core's report card) on a scratch ledger: a carried
# position's sales are not counted as the day's profit, a repeated FILLED line counts once, and an exit that part
# filled and was then cancelled counts its filled shares.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

set -u
REPO=$(cd "$(dirname "$0")/../.." && pwd)
T=$(mktemp -d)
trap 'rm -rf "${T}"' EXIT
L=${T}/root/trading/webull/virtual
mkdir -p "${L}"
cat > "${L}/2026-12-08.jsonl" <<'JL'
{"event":"placed","time":"2026-12-08T09:40:00","intent":{"ticker":"AAA","purpose":"entry"}}
{"event":"status","ticker":"AAA","client_order_id":"osa261208AAAb1","status":"FILLED","filled_qty":100,"filled_price":10}
{"event":"status","ticker":"AAA","client_order_id":"osa261208AAAxt1","status":"FILLED","filled_qty":150,"filled_price":10}
{"event":"status","ticker":"AAA","client_order_id":"osa261208AAAxt1","status":"FILLED","filled_qty":150,"filled_price":10}
{"event":"placed","time":"2026-12-08T09:41:00","intent":{"ticker":"BBB","purpose":"entry"}}
{"event":"status","ticker":"BBB","client_order_id":"osa261208BBBb1","status":"FILLED","filled_qty":100,"filled_price":5}
{"event":"status","ticker":"BBB","client_order_id":"osa261208BBBxt1","status":"CANCELLED","filled_qty":40,"filled_price":6}
{"event":"status","ticker":"BBB","client_order_id":"osa261208BBBfl1","status":"FILLED","filled_qty":60,"filled_price":4}
JL
out=$(python3 -I - "${REPO}/python/osa_agents" "${T}" <<'PY'
import json, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import agent_inputs
t = Path(sys.argv[2])
agent_inputs.feedback(t / 'root', t / 'root', '2026-12-09', t / 'feedback.json')
d = json.load(open(t / 'feedback.json'))
print(' '.join(f"{x['ticker']}={x.get('pnl')}" for x in d['trades']), d['totals']['realized'])
PY
)
want="AAA=0.0 BBB=-20.0 -20.0"
if [ "${out}" == "${want}" ]; then echo "ok   feedback P/L: ${out}"; echo "agent feedback: 1 passed, 0 failed"; exit 0; fi
echo "FAIL feedback P/L: got '${out}', want '${want}'"; echo "agent feedback: 0 passed, 1 failed"; exit 1
