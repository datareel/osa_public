#!/bin/bash
# Tests of cpp/bin/osa_param_check (automate/osa_param_check.sh) on a scratch data root: no pending change, a pending
# trading profile edit, proposed values (valid, not a number, unknown key, bad api), a dev core's run_mode (core
# restart), the registry's production (full restart), a broken SIP manager config, --confirm (applied / not), classify
# and table. OSA_PARITY_DEV=<osa_public checkout> also runs python -m osa_sip.hot_reload on the same cases and diffs
# the output where the two say the same thing (the catalog's own wording and the restart commands differ).

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

set -u
REPO=$(cd "$(dirname "$0")/../.." && pwd)
BIN=${REPO}/cpp/bin/osa_param_check
T=$(mktemp -d)
trap 'rm -rf "${T}"' EXIT
pass=0; fail=0
ok() { if [ "$2" == "$3" ]; then echo "ok   $1"; pass=$((pass + 1)); else echo "FAIL $1: got '$2', want '$3'"; fail=$((fail + 1)); fi; }
[ -x "${BIN}" ] || { echo "FAIL ${BIN} is not built"; exit 1; }
D=${T}/d
mkdir -p ${D}/trading ${D}/var/hot_reload/state ${D}/etc/osa_sip_manager ${D}/cores/dev1/trading
# OSA_REPO points at an empty folder so no running process of this node is counted (only the files are)
run() { env -i HOME=${T} PATH=/usr/bin:/bin TZ=America/New_York OSA_DATA=${D} OSA_REPO=${T}/norepo ${BIN} "$@" --data ${D} --no-code > ${T}/out 2>&1; echo $?; }
last() { tail -1 ${T}/out; }
state() {   # state FILE PROCESS VALUES_JSON [SHA]: a record of what a running process last loaded
    local f=$(realpath -m "$1")
    printf '{"ts": %s, "at": "2026-11-23 10:00:00", "pid": 1, "process": "%s", "source": "x", "file": "%s", "sha": "%s", "ok": true, "start": true, "changed": {}, "error": "", "values": %s}\n' \
        "$(date +%s)" "$2" "$f" "${4:-0000}" "$3" > "${D}/var/hot_reload/state/$2__$(basename $f).json"
}

TS=${D}/trading/trade_settings_paper.json
echo '{"max_position_dollars": 500}' > ${TS}
ok "no record: exit 0" "$(run check --core public)" 0
ok "no record: nothing pending" "$(grep -c 'no pending settings change' ${T}/out)" 1
ok "no record: RESTART NEEDED: none" "$(last)" "RESTART NEEDED: none"
state ${TS} trader '{"max_position_dollars": 400}'
ok "pending edit: exit 0" "$(run check --core public)" 0
ok "pending edit: the row" "$(grep -c 'max_position_dollars *400 -> 500 *valid *hot *pending since' ${T}/out)" 1
cp ${TS} ${T}/same.json
state ${TS} trader '{"max_position_dollars": 500}' "$(sha256sum ${TS} | cut -c1-16)"
ok "loaded (sha256 match): nothing pending" "$(run check --core public; grep -c 'no pending' ${T}/out)" "0
1"
state ${TS} trader '{"max_position_dollars": 500}' ffff
ok "other hash kind, same values: nothing pending" "$(run check --core public; grep -c 'no pending' ${T}/out)" "0
1"
ok "proposed valid value: exit 0" "$(run check --core public --key max_position_dollars --value 700)" 0
ok "proposed valid value: the row" "$(grep -c '500 -> 700 *valid *hot' ${T}/out)" 1
ok "not a number: exit 1" "$(run check --core public --key max_position_dollars --value '"abc"')" 1
ok "not a number: the reason" "$(grep -c "max_position_dollars: 'abc' is not a number" ${T}/out)" 1
ok "unknown key: exit 1" "$(run check --core public --key no_such_key --value 1)" 1
ok "bad api: exit 1" "$(run check --core public --key api --value '"nobroker"')" 1
ok "bad api: the reason" "$(grep -c "api 'nobroker' is not a" ${T}/out)" 1
ok "--key without --value: exit 64" "$(run check --core public --key x)" 64
ok "no --core / --all: exit 64" "$(run check)" 64

# a dev core: its run_mode is a core restart, the registry's production a full restart
printf '{"version": 1, "production": "public", "cores": {"public": {"owner": "", "node": ""}, "dev1": {"owner": "", "node": ""}}}\n' > ${D}/cores/registry.json
echo '{"run_mode": "virtual"}' > ${D}/cores/dev1/core.json
ok "run_mode: exit 2" "$(run check --core dev1 --file ${D}/cores/dev1/core.json --key run_mode --value '"replay"')" 2
ok "run_mode: core restart" "$(last)" "RESTART NEEDED: core dev1"
ok "bad run_mode: exit 1" "$(run check --core dev1 --file ${D}/cores/dev1/core.json --key run_mode --value '"live"')" 1
ok "paper without its own broker accounts: exit 1" "$(run check --core dev1 --file ${D}/cores/dev1/core.json --key run_mode --value '"paper"')" 1
ok "registry production: exit 3" "$(run check --core public --file ${D}/cores/registry.json --key production --value '"dev1"')" 3
ok "registry production: full restart" "$(last)" "RESTART NEEDED: full"
ok "unknown core: exit 64" "$(run check --core nope)" 64
echo '{}' > ${T}/x.json
ok "an unknown file: exit 3" "$(run check --core public --file ${T}/x.json --key a --value 1)" 3
ok "an unknown file: full restart" "$(last)" "RESTART NEEDED: full"
ok "--all: exit 0" "$(run check --all)" 0

# a broken SIP manager config (a number setting given a word) is INVALID
SM=${D}/etc/osa_sip_manager/config.json
echo '{"tick_sec": 2}' > ${SM}
state ${SM} osa_sip_manager '{"tick_sec": 1}'
ok "SIP manager config edit: exit 0" "$(run check --core public)" 0
ok "SIP manager config edit: the row" "$(grep -c 'sip_manager_config *tick_sec *1 -> 2 *valid' ${T}/out)" 1
echo '{"tick_sec": "fast"}' > ${SM}
ok "broken SIP manager config: exit 1" "$(run check --core public)" 1
ok "broken SIP manager config: INVALID" "$(grep -c 'INVALID value(s)' ${T}/out)" 1
rm -f ${D}/var/hot_reload/state/osa_sip_manager__*

# --confirm: a load record with this version's sha confirms it; none within the timeout does not
state ${TS} trader '{"max_position_dollars": 400}'
ok "--confirm, nothing loaded it: exit 4" "$(run check --core public --confirm --timeout 1)" 4
F=$(realpath ${TS})
printf '{"ts": 1, "at": "2026-11-23 10:05:00", "pid": 7, "process": "trader", "file": "%s", "sha": "%s", "ok": true, "changed": {"max_position_dollars": [400, 500]}}\n' \
    "${F}" "$(sha256sum ${TS} | cut -c1-16)" > ${D}/var/hot_reload/loads.jsonl
ok "--confirm, loaded: exit 0" "$(run check --core public --confirm --timeout 5)" 0
ok "--confirm, loaded: the line" "$(grep -c 'applied at 10:05:00 by trader pid 7: max_position_dollars 400 -> 500' ${T}/out)" 1

# classify and table
ok "classify: shared" "$(${BIN} classify --core personal docs/a.md cpp/osa_trader/personal_quota.h cpp/osa_trader/trader.h | tail -1)" "RESULT shared"
ok "classify: core-only" "$(${BIN} classify --core personal docs/a.md cpp/osa_trader/personal_quota.h | tail -1)" "RESULT core-only"
ok "classify: another core's file is shared" "$(${BIN} classify --core personal cpp/osa_trader/china_timing.h | head -1 | cut -c1-6)" "shared"
ok "classify from stdin: inert" "$(printf 'docs/x\nREADME.md\n' | ${BIN} classify --core personal | tail -1)" "RESULT inert"
ok "table: every source" "$(${BIN} table | sed -n '/^Parameter sources/,/^Processes/p' | grep -c '^  [a-z]')" 17
ok "stale: runs (exit 0 or 1)" "$(${BIN} stale --repo ${T}/norepo > /dev/null; echo $?)" 0

if [ -n "${OSA_PARITY_DEV:-}" ]; then
    py() { (cd ${OSA_PARITY_DEV}/python/osa_sip && env -i HOME=${T} PATH=/usr/bin:/bin TZ=America/New_York OSA_DATA=${D} \
            python3 -m osa_sip.hot_reload check --data ${D} --no-code "$@" 2> /dev/null | sed 's/ (trader_manager [0-9].*//'); }
    cc() { env -i HOME=${T} PATH=/usr/bin:/bin TZ=America/New_York OSA_DATA=${D} OSA_REPO=${T}/norepo ${BIN} check --data ${D} --no-code "$@" 2>&1; }
    rm -f ${D}/cores/registry.json ${D}/var/hot_reload/state/osa_sip_manager__*
    for c in "--core public" "--core public --key max_position_dollars --value 700" "--core public --key no_such_key --value 1"; do
        ok "parity with the Python: ${c}" "$(diff <(py ${c}) <(cc ${c}) > /dev/null && echo same)" same
    done
fi
echo "osa_param_check: ${pass} passed, ${fail} failed"
[ ${fail} -eq 0 ]
