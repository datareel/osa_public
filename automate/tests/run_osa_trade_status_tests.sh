#!/bin/bash
# run_osa_trade_status_tests.sh: automate/osa_trade_status.sh (python/osa_sip/osa_sip/trade_status.py, the DEV twin of
# osa_prod cpp/bin/osa_trade_status) on a scratch data root. The same fixtures and expectations as osa_prod's test.
# Covers: PROD (paper) refusals only, a core with a round trip (flat), a core holding a position marked at the bar
# cache, an AI core (runs, cost, failed run, current plan), a regular-session-only core counted as cycling from its
# manager state, a stale core and a stopped manager (problems, exit 1), TAM with an account, book, fill and a failed
# AI run, the PROD hold trader off, FAM with a model-run warning only (rc 2), --brief, --core, --model, --day,
# bad options (exit 64) and a night-session order then its fill (filled, held; not working). The fixture is
# production's layout (cores/ and etc/ under the data folder) read with --data, as the C++ reads it (byte-for-byte
# parity); without --data DEV's cores and hold lists ($OSA_DEV_DATA, 12/04/2026) are listed instead (5).
#   automate/tests/run_osa_trade_status_tests.sh

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

set -u
HERE=$(cd "$(dirname "$0")/../.." && pwd)
T=$(mktemp -d) || exit 1
trap 'rm -rf "${T}"' EXIT
unset OSAvar OSAlogs OSAetc OSAproc OSAdb OSA_CORE OSA_CORE_MAIN_DATA OSA_PYTHON_HOME
export OSAdata="${T}/data" OSA_DATA="${T}/data" OSA_DEV_DATA="${T}/dev" OSA_PUBLIC_REPO="${HERE}" TZ=America/New_York
D=${OSAdata}
DAY=2026-12-02
NOW=2026-12-02T08:40
NOWE=$(date -d "2026-12-02 08:40" +%s)
ALIVE=$$
DEAD=$( (sleep 0 & echo $!) ); wait 2>/dev/null
PASS=0 FAIL=0
ok()   { PASS=$((PASS + 1)); }
bad()  { FAIL=$((FAIL + 1)); echo "FAIL: $*"; }
has()  { grep -qF -- "$2" <<< "$1" && ok || bad "$3: expected [$2]"; }
hasnt(){ grep -qF -- "$2" <<< "$1" && bad "$3: did not expect [$2]" || ok; }

order() {   # order TIME TICKER SIDE QTY CID PURPOSE LIMIT
    printf '{"time": "%s", "event": "placed", "intent": {"ticker": "%s", "leg": "b1", "side": "%s", "order_type": "LIMIT", "quantity": %s, "client_order_id": "%s", "limit_price": %s, "stop_price": null, "purpose": "%s", "session": "ALL"}, "order_id": "X%s", "version": 1, "slot": "regular"}\n' "$1" "$2" "$3" "$4" "$5" "$7" "$6" "$5"
}
fill() {    # fill TIME TICKER CID QTY PRICE
    printf '{"time": "%s", "event": "status", "client_order_id": "%s", "ticker": "%s", "status": "FILLED", "filled_qty": %s, "filled_price": %s}\n' "$1" "$3" "$2" "$4" "$5"
}
cycle()  { printf '{"time": "%s", "event": "cycle_ok"}\n' "$1"; }
refuse() { printf '{"time": "%s", "event": "refused", "ticker": "%s", "reason": "%s"}\n' "$1" "$2" "$3"; }
mstate() {  # mstate FILE PID LAST_CYCLE_EPOCH SUMMARY
    mkdir -p "$(dirname "$1")"
    printf '{"pid": %s, "now": %s, "paused": false, "stopped": false, "gate": {"ok": true, "reason": "allowed"}, "last_start": {"cycle": %s}, "last": {"kind": "cycle", "start": %s, "end": %s, "rc": 0, "result": "ok", "summary": "INFO data_feeds: paid | %s"}}\n' "$2" "${NOWE}" "$3" "$3" "$3" "$4" > "$1"
}
core() {    # core NAME [AGENT_JSON]
    mkdir -p "${D}/cores/$1/trading/webull/virtual"
    printf '{"name": "%s", "run_mode": "virtual", "broker_profiles": ["webull"]%s}\n' "$1" "${2:+, \"agent\": $2}" > "${D}/cores/$1/core.json"
}

# ---- SIP ----
mkdir -p "${D}/etc/osa_sip_manager" "${D}/trading/webull/paper" "${D}/etc/osa_hold_manager" "${D}/cores"
echo '{"holidays": ["2026-12-25"]}' > "${D}/etc/osa_sip_manager/config.json"
echo '{"cores": {"public": {}, "personal": {}, "ai_core_a": {}, "regular_only": {}, "stale": {}, "night": {}}, "production": "public"}' > "${D}/cores/registry.json"
{
    echo '{"time": "2026-12-02T04:00:05", "event": "start_of_day", "settled_cash": 1000.0}'
    cycle 2026-12-02T08:35:00
    refuse 2026-12-02T08:30:00 AAA "list runner (+14%): no break of the session high 6.44"
    refuse 2026-12-02T08:31:00 BBB "list runner (+150%): no break of the session high 3"
    refuse 2026-12-02T08:32:00 CCC "step2 score 40 < 50: align -10"
    refuse 2026-12-02T08:50:00 DDD "after now: not counted"
} > "${D}/trading/webull/paper/${DAY}.jsonl"
mstate "${D}/var/osa_sip_trader_manager/paper/state.json" ${ALIVE} $((NOWE - 60)) "no new entries"

core personal
{
    cycle 2026-12-02T08:38:00
    order 2026-12-02T05:35:00 TWG BUY 500 cTWGb1 entry 2.74
    fill  2026-12-02T05:45:00 TWG cTWGb1 500 2.74
    order 2026-12-02T05:46:00 TWG SELL 167 cTWGx1 exit 3.24
    fill  2026-12-02T07:00:00 TWG cTWGx1 167 3.24
    order 2026-12-02T08:10:00 TWG SELL 333 cTWGxs exit 5.61
    fill  2026-12-02T08:10:33 TWG cTWGxs 333 5.66
    order 2026-12-02T08:20:00 JEM BUY 50 cJEMb1 entry 23.21
    echo '{"time": "2026-12-02T08:21:00", "event": "cash", "spendable": 20833.14}'
} > "${D}/cores/personal/trading/webull/virtual/${DAY}.jsonl"
mstate "${D}/cores/personal/var/osa_sip_trader_manager/virtual/state.json" ${ALIVE} $((NOWE - 60)) "no new entries"

core ai_core_a '{"enabled": true, "backend": "claude_code", "model": "claude-sonnet-5-5", "windows": [["04:00", "20:00"]], "every_min": 5, "max_cost_usd_per_day": 40.0}'
A=${D}/cores/ai_core_a/agent/${DAY}
mkdir -p "${A}" "${D}/var/osa_sip/cache/bars1m/${DAY}"
{
    cycle 2026-12-02T08:39:00
    order 2026-12-02T08:25:00 VGAS BUY 346 cVGASb1 entry 2.89
    fill  2026-12-02T08:30:00 VGAS cVGASb1 346 2.89
    order 2026-12-02T08:25:00 GTLB BUY 17 cGTLBb1 entry 58.40
    echo '{"time": "2026-12-02T08:31:00", "event": "stop_level", "ticker": "VGAS", "stop_price": 2.70}'
} > "${D}/cores/ai_core_a/trading/webull/virtual/${DAY}.jsonl"
mstate "${D}/cores/ai_core_a/var/osa_sip_trader_manager/virtual/state.json" ${ALIVE} $((NOWE - 60)) "no new entries"
echo '[{"t": "2026-12-02T13:35:00Z", "c": 3.18}, {"t": "2026-12-02T13:45:00Z", "c": 9.99}]' > "${D}/var/osa_sip/cache/bars1m/${DAY}/VGAS.json"
printf '{"time": "2026-12-02T04:00:30", "cost_usd": 0.25}\n{"time": "2026-12-02T04:05:30", "cost_usd": 0.50}\n' > "${A}/costs.jsonl"
printf '{"time": "2026-12-02T04:00:30", "rc": 0, "stdout": "ok", "stderr": ""}\n{"time": "2026-12-02T04:05:30", "rc": 0, "stdout": "ok", "stderr": ""}\n{"time": "2026-12-02T04:10:30", "rc": 1, "stdout": "", "stderr": "timeout after 300 s"}\n' > "${A}/runs.log"
echo '{"schema": "trade_plan/1", "entries": [{"ticker": "OLD", "buy": 1.0}], "reason": "older plan"}' > "${A}/trade_plan_20261202_040030.json"
echo '{"schema": "trade_plan/1", "entries": [{"ticker": "GTLB", "buy": 58.40, "stop": 56.60, "target": 61.80}], "reason": "one gap-pullback idea"}' > "${A}/trade_plan_20261202_083512.json"

core regular_only       # extended hours off: no ledger records before the open, the manager cycles
mstate "${D}/cores/regular_only/var/osa_sip_trader_manager/virtual/state.json" ${ALIVE} $((NOWE - 120)) "before the regular session: nothing to do (extended hours are off)"

core stale
cycle 2026-12-02T07:00:00 > "${D}/cores/stale/trading/webull/virtual/${DAY}.jsonl"
echo '{"time": "2026-12-02T07:01:00", "event": "error", "message": "webull timeout"}' >> "${D}/cores/stale/trading/webull/virtual/${DAY}.jsonl"
mstate "${D}/cores/stale/var/osa_sip_trader_manager/virtual/state.json" ${DEAD} $((NOWE - 6000)) "no new entries"

core night          # an order and its fill in the night session's ledger (named by the evening it started)
mkdir -p "${D}/cores/night/trading/webull/virtual/night"
{
    order 2026-12-01T20:30:00 NITE BUY 100 cNITEb1 entry 4.10
    fill  2026-12-01T20:35:00 NITE cNITEb1 100 4.10
} > "${D}/cores/night/trading/webull/virtual/night/2026-12-01.jsonl"
cycle 2026-12-02T08:39:00 > "${D}/cores/night/trading/webull/virtual/${DAY}.jsonl"
mstate "${D}/cores/night/var/osa_sip_trader_manager/virtual/state.json" ${ALIVE} $((NOWE - 60)) "no new entries"

# ---- TAM / FAM ----
echo '{"cores": ["main", "personal", "ai_core_a"], "trader_mode": "virtual", "trader_main": false}' > "${D}/etc/osa_hold_manager/tam.json"
echo '{"cores": ["personal"], "trader_mode": "virtual", "trader_main": false}' > "${D}/etc/osa_hold_manager/fam.json"
for m in tam fam; do
    mkdir -p "${D}/var/osa_hold_manager/${m}"
    printf '{"pid": %s, "now": %s, "paused": false, "next": {"at": "09:35", "kind": "stops"}}\n' ${ALIVE} ${NOWE} > "${D}/var/osa_hold_manager/${m}/state.json"
done
S=$(date -d "2026-12-02 03:44" +%s)
{
    printf '{"core": "personal", "kind": "full", "rc": 2, "result": "ok", "start": %s, "end": %s, "summary": "some stocks skipped"}\n' $S $((S + 5))
    printf '{"core": "ai_core_a", "kind": "agent:trade_plan", "rc": 2, "result": "ok", "start": %s, "end": %s, "summary": "ERROR: [Errno 2] No such file or directory: '"'"'claude'"'"'"}\n' $((S + 10)) $((S + 11))
} > "${D}/var/osa_hold_manager/tam/history.jsonl"
printf '{"core": "personal", "kind": "full", "rc": 2, "result": "ok", "start": %s, "end": %s, "summary": "some stocks skipped"}\n' $S $((S + 5)) > "${D}/var/osa_hold_manager/fam/history.jsonl"
H=${D}/cores/hold/tam/personal/trading/webull/virtual
mkdir -p "${H}/hold_tam"
echo '{"cash": 40000.0, "start_cash": 50000.0, "unsettled": [], "last": {"WMT": 130.0, "IBM": 240.0}, "positions": {"WMT": {"shares": 20, "cost": 2400.0}, "IBM": {"shares": 30, "cost": 7500.0}}, "shorts": {}}' > "${H}/account.json"
echo '{"positions": {"p1": {"ticker": "WMT", "status": "open", "stop": 117.65, "plan_id": "tam-WMT-1"}}, "closed": [{"realized": 12.5}]}' > "${H}/book.json"
mv "${H}/book.json" "${H}/hold_tam/book.json"
{
    printf '{"time": "2026-12-02T09:40:03", "event": "placed", "intent": {"client_order_id": "oWMTe", "ticker": "WMT", "side": "BUY", "purpose": "entry", "order_type": "LIMIT", "quantity": 20, "limit_price": 120.0}}\n'
    printf '{"time": "2026-12-01T09:40:03", "event": "hold_skip", "ticker": "RCL", "reason": "10 plans open already"}\n'
} > "${H}/hold_tam/${DAY}.jsonl"
sed -i 's/2026-12-02T09:40:03/2026-12-02T08:05:00/; s/2026-12-01T09:40:03/2026-12-02T08:06:00/' "${H}/hold_tam/${DAY}.jsonl"
fill 2026-12-02T08:07:00 WMT oWMTe 20 120.0 >> "${H}/hold_tam/${DAY}.jsonl"
mkdir -p "${D}/cores/hold/tam/ai_core_a/trading/webull/virtual" "${D}/cores/hold/tam/ai_core_a/agent"
echo '{"cash": 50000.0, "start_cash": 50000.0, "positions": {}}' > "${D}/cores/hold/tam/ai_core_a/trading/webull/virtual/account.json"
mkdir -p "${D}/cores/hold/fam/personal/trading/webull/virtual"
echo '{"cash": 100000.0, "start_cash": 100000.0, "positions": {}}' > "${D}/cores/hold/fam/personal/trading/webull/virtual/account.json"

run() { "${HERE}/automate/osa_trade_status.sh" --data "${D}" --now ${NOW} "$@" 2>&1; }

# ---- 1. everything ----
OUT=$(run); RC=$?
[ ${RC} -eq 1 ] && ok || bad "1: exit ${RC}, expected 1 (problems)"
has "${OUT}" "OSA trading status, 2026-12-02 08:40 ET (pre-market)" 1
has "${OUT}" "SIP stale: manager not running" 1
has "${OUT}" "SIP stale: 1 error record today (last 07:01 webull timeout)" 1
has "${OUT}" "SIP stale: last cycle" 1
has "${OUT}" "TAM Claude AI: 1 run failed today" 1
hasnt "${OUT}" "SIP regular_only:" 1
hasnt "${OUT}" "TAM personal:" 1
hasnt "${OUT}" "FAM personal:" 1
has "${OUT}" "* PROD: no trades. Top refusal: \"list runner: no break of the session high\" (2 of 3 refusals)." 1
has "${OUT}" "* personal: +\$1,055.86 on TWG. bought 500 TWG at \$2.74 (05:45), sold 167 TWG at \$3.24 (07:00), sold 333 TWG at \$5.66 (08:10). Flat now. 1 order working." 1
has "${OUT}" "* Claude AI: +\$100.34 on VGAS." 1
has "${OUT}" "AI: 3 runs, \$0.75; plan 08:35: GTLB buy 58.40 stop 56.60 target 61.80." 1
has "${OUT}" "* regular_only: no trades. Manager: before the regular session: nothing to do (extended hours are off)." 1
has "${OUT}" "VGAS      346 sh  avg 2.89      last 3.18      open +\$100.34  stop 2.70" 1
has "${OUT}" "working: BUY 50 JEM @ 23.21 since 08:20" 1
has "${OUT}" "1 x CCC: step2 score 40 < 50: align -10" 1
has "${OUT}" "AI trader: claude-sonnet-5-5, window 04:00-20:00 every 5 min, 3 runs today, \$0.75 of the \$40.00 daily cap; last run 04:10 FAILED (rc 1)" 1
has "${OUT}" "1 failed run today; last error: timeout after 300 s" 1
has "${OUT}" "TAM (swing trades): manager running (pid ${ALIVE})" 1
has "${OUT}" "* PROD: the PROD hold trader is off (trader_main false); model runs only." 1
has "${OUT}" "* personal: equity \$49,800.00 (-\$200.00 since the start), 2 open positions (open -\$100.00); today bought 20 WMT at \$120.00 (08:07), 1 order placed." 1
has "${OUT}" "WMT        20 sh  avg 120.00    last 130.00    open +\$200.00  stop 117.65" 1
has "${OUT}" "1 model run with skipped stocks (rc 2)" 1
has "${OUT}" "1 x RCL: 10 plans open already" 1
hasnt "${OUT}" "DDD" 1
hasnt "${OUT}" "AI trader: claude-sonnet-5-5, window 04:00-20:00 every 5 min, 0 runs" 1

# ---- 2. --brief, --core, --model ----
OUT=$(run --brief)
hasnt "${OUT}" "---------------- SIP cores" 2
has "${OUT}" "* personal: +\$1,055.86" 2
OUT=$(run --core personal); RC=$?
[ ${RC} -eq 0 ] && ok || bad "2: --core personal exit ${RC}, expected 0"
has "${OUT}" "All 1 SIP core is cycling with no errors" 2
has "${OUT}" "== personal  [tam, virtual] ==" 2
has "${OUT}" "== personal  [fam, virtual] ==" 2
hasnt "${OUT}" "Claude AI" 2
OUT=$(run --model tam --core "Claude AI"); RC=$?
[ ${RC} -eq 1 ] && ok || bad "2: tam Claude AI exit ${RC}, expected 1"
has "${OUT}" "TAM Claude AI: 1 run failed today" 2
hasnt "${OUT}" "SIP (day trading)" 2
OUT=$(run --core PROD --model sip); RC=$?
[ ${RC} -eq 0 ] && ok || bad "2: PROD exit ${RC}"
has "${OUT}" "== PROD  [paper, webull] ==" 2

# ---- 3. a past day, bad options ----
OUT=$(run --day 2026-12-01); RC=$?
[ ${RC} -eq 0 ] && ok || bad "3: past day exit ${RC}"
has "${OUT}" "Past day: the health checks are skipped." 3
run --model xyz > /dev/null; [ $? -eq 64 ] && ok || bad "3: --model xyz not 64"
run --bogus > /dev/null; [ $? -eq 64 ] && ok || bad "3: --bogus not 64"
run --core nosuch > /dev/null; [ $? -eq 64 ] && ok || bad "3: --core nosuch not 64"

# ---- 4. a night order then its fill: the night records keep their order, the order is filled and held ----
OUT=$(run --core night --model sip); RC=$?
[ ${RC} -eq 0 ] && ok || bad "4: --core night exit ${RC}, expected 0"
hasnt "${OUT}" "working: BUY 100 NITE" 4
hasnt "${OUT}" "order working" 4
hasnt "${OUT}" "Flat now" 4
has "${OUT}" "bought 100 NITE at \$4.10 (20:35)" 4
has "${OUT}" "NITE      100 sh  avg 4.10" 4

# ---- 5. no --data: DEV's cores ($OSA_DEV_DATA/cores/registry.json) and hold lists, not the main root's ----
mkdir -p "${T}/dev/cores/devonly/trading/webull/virtual"
echo '{"cores": {"public": {}, "devonly": {}}, "production": "public"}' > "${T}/dev/cores/registry.json"
echo '{"name": "devonly", "run_mode": "virtual", "broker_profiles": ["webull"]}' > "${T}/dev/cores/devonly/core.json"
cycle 2026-12-02T08:39:00 > "${T}/dev/cores/devonly/trading/webull/virtual/${DAY}.jsonl"
OUT=$("${HERE}/automate/osa_trade_status.sh" --now ${NOW} --brief 2>&1)
has "${OUT}" "* devonly:" 5
has "${OUT}" "* PROD:" 5
hasnt "${OUT}" "* personal:" 5
hasnt "${OUT}" "Claude AI" 5
hasnt "${OUT}" "* night:" 5
mkdir -p "${T}/dev/etc/osa_hold_manager"
echo '{"cores": ["main"], "trader_mode": "virtual", "trader_main": false}' > "${T}/dev/etc/osa_hold_manager/tam.json"
OUT=$("${HERE}/automate/osa_trade_status.sh" --now ${NOW} --model tam 2>&1)
has "${OUT}" "* PROD: the PROD hold trader is off (trader_main false); model runs only." 5
hasnt "${OUT}" "personal" 5

echo "osa_trade_status tests: ${PASS} ok, ${FAIL} failed"
[ ${FAIL} -eq 0 ]
