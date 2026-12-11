#!/bin/bash
# The live key rule in automate/osa_keys.sh (12/10/2026, docs/safeguards.md): live trading keys are kept only where the
# broker's live switch is view or on (trading/live_switches.json; no source switch and no owner's exception record,
# retired 12/10/2026 as in OCA and OOA), and the node is the primary (master key); the paper keys and the key store's password (osa-keys) always load. A
# made-up drsecrets.sh (no database, made-up values) in a scratch copy of the tree; never the person's secrets.
#   automate/tests/run_osa_keys_gate_tests.sh

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

set -u
REPO=$(cd "$(dirname "$0")/../.." && pwd)
W=$(mktemp -d "${TMPDIR:-/tmp}/osa_keys_gate.XXXXXX") || exit 1
trap 'rm -rf "${W}"' EXIT
pass=0; fail=0
check() { if eval "$2"; then echo "ok   $1"; pass=$((pass + 1)); else echo "FAIL $1"; fail=$((fail + 1)); fi; }
mkdir -p ${W}/tree/automate ${W}/drs
cp ${REPO}/automate/osa_keys.sh ${W}/tree/automate/
cat > ${W}/fake_drs.sh <<'EOF'
# a made-up drsecrets.sh: `groups` prints the map, sourcing exports made-up values for the groups asked
if [ "${BASH_SOURCE[0]}" == "$0" ]; then
    [ "$1" == groups ] && printf '%s\n' "webull WEBULL_PAPER_APP_KEY 2 webull/paper" "webull WEBULL_LIVE_APP_KEY 2 webull/live" \
        "webull WEBULL_LIVE_APP_SECRET 3 webull/live" "alpaca-live ALPACA_LIVE_KEY_ID 2 alpaca/live" "schwab SCHWAB_APP_KEY 2 schwab/live" \
        "osa-keys OSA_KEYS_DB_PASSWORD 3 osa/keys/db"
    exit 0
fi
for g in "$@"; do
    case "$g" in
        webull) export WEBULL_PAPER_APP_KEY=MADE-UP-P WEBULL_LIVE_APP_KEY=MADE-UP-L WEBULL_LIVE_APP_SECRET=MADE-UP-LS ;;
        alpaca-live) export ALPACA_LIVE_KEY_ID=MADE-UP-A ;;
        schwab) export SCHWAB_APP_KEY=MADE-UP-S ;;
        osa-keys) export OSA_KEYS_DB_PASSWORD=MADE-UP-DBPW ;;
    esac
done
true
EOF
export OSA_KEYS_DRSECRETS=${W}/fake_drs.sh DRSECRETS_DIR=${W}/drs OSAetc=${W}/etc
SW=${W}/data/trading/live_switches.json
mkdir -p ${W}/data/trading
node() { printf 'DRSECRETS_KEY_SOURCE=%s\n%s\n' "$1" "${2:-}" > ${W}/drs/drsecrets.conf; }
switches() { printf '%s\n' "$1" > ${SW}; }      # the live switch file (osa_trader switch writes it; made by hand here)
load() {   # the variables a job gets (names=lengths) and the ERROR / NOTE lines
    OUT=$( env -i HOME=${W} PATH=${PATH} OSA_KEYS_DRSECRETS=${OSA_KEYS_DRSECRETS} DRSECRETS_DIR=${DRSECRETS_DIR} OSAetc=${OSAetc} \
           OSA_DATA=${W}/data \
           bash -c 'source "$0"/automate/osa_keys.sh "$@" 2>&1; for v in WEBULL_PAPER_APP_KEY WEBULL_LIVE_APP_KEY WEBULL_LIVE_APP_SECRET ALPACA_LIVE_KEY_ID SCHWAB_APP_KEY OSA_KEYS_DB_PASSWORD; do echo "$v=${!v:+set}"; done' ${W}/tree "$@" )
}
has() { grep -qx "$1" <<< "${OUT}"; }

# no owner's exception record any more (12/10/2026, docs/safeguards.md): the broker's live switch decides
node master; rm -f ${SW}
load webull alpaca-live schwab osa-keys
check "primary, no switch file (every live switch off): the live keys are not loaded, a NOTE names the brokers" 'has WEBULL_LIVE_APP_KEY= && has WEBULL_LIVE_APP_SECRET= && has ALPACA_LIVE_KEY_ID= && has SCHWAB_APP_KEY= && grep -q "NOTE - osa_keys: the live switch is off for webull alpaca schwab" <<< "${OUT}" && ! grep -q ERROR <<< "${OUT}"'
check "  the paper key and the key store password still load; no value printed" 'has WEBULL_PAPER_APP_KEY=set && has OSA_KEYS_DB_PASSWORD=set && ! grep -q MADE-UP <<< "${OUT}"'
switches '{"switches": {"webull": {"live": "view"}}}'
load webull alpaca-live schwab
check "webull live view: only webull's live keys load (alpaca, schwab still off)" 'has WEBULL_LIVE_APP_KEY=set && has WEBULL_LIVE_APP_SECRET=set && has ALPACA_LIVE_KEY_ID= && has SCHWAB_APP_KEY= && grep -q "off for alpaca schwab" <<< "${OUT}"'
switches '{"switches": {"webull": {"live": "on"}, "alpaca": {"live": "on"}, "schwab": {"live": "view"}}}'
load webull alpaca-live schwab
check "every live switch view or on: the live keys load, no NOTE" 'has WEBULL_LIVE_APP_KEY=set && has ALPACA_LIVE_KEY_ID=set && has SCHWAB_APP_KEY=set && ! grep -q "NOTE\|ERROR" <<< "${OUT}"'
switches '{"switches": {"webull": {"live": "off"}}}'
load webull
check "switch off: keys not loaded (no owner's record is looked for)" 'has WEBULL_LIVE_APP_KEY= && grep -q "off for webull" <<< "${OUT}" && ! grep -qi "exception\|record" <<< "${OUT}"'
switches 'not json'
load webull
check "an unreadable switch file counts as off" 'has WEBULL_LIVE_APP_KEY= && grep -q "off for webull" <<< "${OUT}"'
switches '{"switches": {"webull": {"live": "on"}}}'
node file
load webull
check "backup node (node slot), switch on: the live keys are dropped" 'has WEBULL_LIVE_APP_KEY= && has WEBULL_PAPER_APP_KEY=set && grep -q "backup node" <<< "${OUT}"'
node kms
load webull
check "backup node (kms) the same" 'has WEBULL_LIVE_APP_KEY= && grep -q "backup node" <<< "${OUT}"'
node file DRSECRETS_LIVE_KEYS_NODE=yes
load webull
check "a node the owner marks DRSECRETS_LIVE_KEYS_NODE=yes keeps them" 'has WEBULL_LIVE_APP_KEY=set && ! grep -q ERROR <<< "${OUT}"'
node master
load webull
check "the primary, switch on: the live keys load (no source switch, no owner's record)" 'has WEBULL_LIVE_APP_KEY=set && ! grep -q ERROR <<< "${OUT}"'
load osa-keys
check "no live key asked for: no ERROR line" '! grep -q ERROR <<< "${OUT}" && has OSA_KEYS_DB_PASSWORD=set'
check "no source switch and no owner's record check left in osa_keys.sh (retired 12/10/2026)" '! grep -q "_ok_trade_keys_accepted\|OWNER_EXCEPTION\|owner-trade-key-exception" ${REPO}/automate/osa_keys.sh'
echo "== ${pass} passed, ${fail} failed"
[ ${fail} -eq 0 ]
