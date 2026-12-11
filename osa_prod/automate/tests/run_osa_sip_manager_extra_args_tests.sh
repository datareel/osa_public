#!/bin/bash
# run_osa_sip_manager_extra_args_tests.sh: cpp/bin/osa_sip_manager's SIP run arguments from the first tick after a
# start (the clock replay, `osa_sip_manager replay`: a fake clock and fake children, a scratch root, nothing run).
# The rule (the primary screener, 12/02): no primary.json = the config's extra_args; a good primary = its args; a bad
# primary = the runs keep what they use now (at a start: the config's extra_args). Before 12/04 the constructor did
# not keep the config's extra_args (only a reload did), so the first tick ran with none.
#   automate/tests/run_osa_sip_manager_extra_args_tests.sh [BIN_DIR]

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

set -u
HERE=$(cd "$(dirname "$0")/../.." && pwd)
B=${1:-${HERE}/cpp/bin}
T=$(mktemp -d) || exit 1
trap 'rm -rf "${T}"' EXIT
PASS=0 FAIL=0
ok()  { PASS=$((PASS + 1)); }
bad() { FAIL=$((FAIL + 1)); echo "FAIL: $*"; }
T0=$(TZ=America/New_York date -d "2026-10-23 08:30" +%s)     # a Friday's 08:30 cadence slot: a full run starts

# run_args NAME: a fresh manager on ${T}/NAME, two ticks; prints the first SIP run's arguments after the run script
run_args() {
    local R=${T}/$1
    mkdir -p "${R}/mgr" "${R}/data/var" "${R}/logs" "${R}/repo/automate"
    [ -f "${R}/mgr/config.json" ] || echo '{"gate": "", "night_list_enabled": false, "extra_args": ["--daytrade-gainers", "20"]}' > "${R}/mgr/config.json"
    env -i PATH="${PATH}" HOME="${HOME}" TZ=America/New_York OSA_DATA="${R}/data" OSAdata="${R}/data" OSAvar="${R}/data/var" \
        OSAlogs="${R}/logs" OSAetc="${R}/data/etc" OSA_ALERT_MAIL_CMD=/bin/true OSA_ALERT_PUSH_CMD=/bin/true FINVIZ_AUTH= \
        timeout 60 "${B}/osa_sip_manager" replay <<EOF | python3 -c '
import json, sys
for line in sys.stdin:
    for e in json.loads(line).get("events") or []:
        if e.get("type") == "spawn" and e.get("tag", "").startswith("sip_run"):
            a = e["argv"]
            i = next(k for k, x in enumerate(a) if x.endswith("/run_osa_sip_model.sh"))
            print("[" + " ".join(a[i + 1:]) + "]")
            sys.exit(0)
print("no SIP run")'
{"op": "init", "manager": "sip", "dir": "${R}/mgr", "config": "", "data": "${R}/data", "repo": "${R}/repo", "log_dir": "${R}/logs", "now": ${T0}, "rules": [{"tag": "sip_run", "from": 0, "to": 9999999999, "seconds": 60, "rc": 0}], "host": "primary-host"}
{"op": "tick", "now": $((T0 + 1))}
{"op": "tick", "now": $((T0 + 2))}
{"op": "quit"}
EOF
}
expect() {  # expect NAME WANT
    local got; got=$(run_args "$1")
    [ "${got}" == "$2" ] && ok || bad "$1: the first SIP run got ${got}, expected $2"
}

# 1. no primary.json: the config's extra_args, from the first tick
expect no_primary "[--daytrade-gainers 20]"

# 2. a good primary: its args
mkdir -p "${T}/primary/data/etc/osa_screeners"
echo '{"primary": "liquid"}' > "${T}/primary/data/etc/osa_screeners/primary.json"
echo '{"args": ["--gainers-min-price", "3"]}' > "${T}/primary/data/etc/osa_screeners/liquid.json"
expect primary "[--gainers-min-price 3]"

# 3. a bad primary (no such screener file) at a start: the config's extra_args
mkdir -p "${T}/bad_primary/data/etc/osa_screeners"
echo '{"primary": "nosuch"}' > "${T}/bad_primary/data/etc/osa_screeners/primary.json"
expect bad_primary "[--daytrade-gainers 20]"

# 4. no extra_args in the config, no primary: none
mkdir -p "${T}/no_extra/mgr"
echo '{"gate": "", "night_list_enabled": false}' > "${T}/no_extra/mgr/config.json"
expect no_extra "[]"

echo "osa_sip_manager extra_args tests: ${PASS} ok, ${FAIL} failed"
[ ${FAIL} -eq 0 ]
