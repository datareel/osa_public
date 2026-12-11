#!/bin/bash
# Tests of automate/osa_keys.sh with a stub drsecrets.sh (OSA_KEYS_DRSECRETS) and fake databases (KEY=value text:
# test data only): one database, two databases with a core override (first wins), a missing database (loud, the
# others still load), a dev core never gets the live broker keys, a core without broker accounts gets none, and the
# loader leaves the SIP manager's run arguments alone. No real key is read.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

set -u
REPO=$(cd "$(dirname "$0")/../.." && pwd)
T=$(mktemp -d)
trap 'rm -rf "${T}"' EXIT
pass=0; fail=0
ok() { if [ "$2" == "$3" ]; then echo "ok   $1"; pass=$((pass + 1)); else echo "FAIL $1: got '$2', want '$3'"; fail=$((fail + 1)); fi; }

# the stub: 'groups' prints the map; sourced with groups, exports that database's values of those groups
cat > "${T}/drsecrets.sh" <<'STUB'
_map='finviz FINVIZ_AUTH_TOKEN 3 finviz
news APCA_API_KEY_ID 2 news/alpaca
webull WEBULL_PAPER_APP_KEY 2 webull/paper
webull WEBULL_LIVE_APP_KEY 2 webull/live
alpaca-paper OSA_CORE_*_ALPACA_PAPER_KEY_ID 2 alpaca/paper/*
alpaca-live ALPACA_LIVE_KEY_ID 2 alpaca/live
schwab SCHWAB_APP_KEY 2 schwab/live
tradestation TRADESTATION_CLIENT_ID 2 tradestation/app'
_db=${DRSECRETS_DB:-${DRSECRETS_DIR}/drtrade_secrets.ehd}
if [ "${BASH_SOURCE[0]}" == "${0}" ]; then
    [ "$1" == "groups" ] && echo "${_map}"
    exit 0
fi
[ -f "${_db}" ] || return 1
for _g in "$@"; do
    while read -r _grp _var _f _r; do
        [ "${_grp}" == "${_g}" ] || continue
        _val=$(grep -m1 "^${_var}=" "${_db}" | cut -d= -f2-)
        [ -n "${_val}" ] && export "${_var}=${_val}"
    done <<< "${_map}"
    if [ "${_g}" == "alpaca-paper" ]; then         # every core's pair, as drsecrets.sh exports them
        while IFS== read -r _var _val; do export "${_var}=${_val}"; done < <(grep '^OSA_CORE_.*_ALPACA_PAPER_' "${_db}")
    fi
done
return 0
STUB
mkdir -p "${T}/shared" "${T}/own" "${T}/data/cores/devx" "${T}/data/cores/nobrk"
touch "${T}/shared/drsecrets.conf" "${T}/own/drsecrets.conf"
printf 'FINVIZ_AUTH_TOKEN=shared-fv\nAPCA_API_KEY_ID=shared-apca\nWEBULL_PAPER_APP_KEY=shared-paper\nWEBULL_LIVE_APP_KEY=shared-live\n' \
    > "${T}/shared/drtrade_secrets.ehd"
printf 'OSA_CORE_DEVX_ALPACA_PAPER_KEY_ID=devx-id\nOSA_CORE_DEVX_ALPACA_PAPER_SECRET=devx-secret\nOSA_CORE_OTHER_ALPACA_PAPER_KEY_ID=other-id\nOSA_CORE_OTHER_ALPACA_PAPER_SECRET=other-secret\nOSA_CORE_PUBLIC_ALPACA_PAPER_KEY_ID=public-id\n' \
    >> "${T}/shared/drtrade_secrets.ehd"
printf 'ALPACA_LIVE_KEY_ID=shared-alive\nSCHWAB_APP_KEY=shared-schwab\nTRADESTATION_CLIENT_ID=shared-ts\n' >> "${T}/shared/drtrade_secrets.ehd"
printf 'WEBULL_PAPER_APP_KEY=own-paper\nFINVIZ_AUTH_TOKEN=own-fv\n' > "${T}/own/devx_keys.ehd"
cat > "${T}/data/cores/registry.json" <<J
{"version": 1, "production": "public", "cores": {"public": {"owner": "", "node": ""}, "devx": {"owner": "", "node": ""}, "nobrk": {"owner": "", "node": ""}}}
J
cat > "${T}/data/cores/devx/core.json" <<J
{"name": "devx", "keys": [{"db": "devx_keys", "dir": "${T}/own", "groups": ["webull"]}, {"db": "${T}/shared/drtrade_secrets.ehd", "dir": "${T}/shared"}]}
J
cat > "${T}/data/cores/nobrk/core.json" <<J
{"name": "nobrk", "keys": [{"db": "${T}/missing.ehd", "dir": "${T}/shared", "groups": ["finviz"]}, {"db": "${T}/shared/drtrade_secrets.ehd", "dir": "${T}/shared"}]}
J
load() {        # load CORE GROUPS... -> "VAR=value" lines of the 4 test variables (test data) and stderr in ${T}/err
    local core=$1; shift
    env -i HOME="${T}" PATH=/usr/bin:/bin OSA_PUBLIC_REPO="${REPO}" OSA_KEYS_DRSECRETS="${T}/drsecrets.sh" \
        DRSECRETS_DIR="${T}/shared" OSA_DATA="${T}/data" OSA_CORE="${core}" ${NOBRK:+OSA_CORE_NO_BROKER=1} \
        bash -c '. "$1/automate/osa_keys.sh" "${@:2}"; for v in FINVIZ_AUTH_TOKEN APCA_API_KEY_ID WEBULL_PAPER_APP_KEY WEBULL_LIVE_APP_KEY; do echo "$v=${!v:-}"; done' \
        keys "${REPO}" "$@" 2> "${T}/err"
}
val() { grep "^$1=" <<< "$2" | cut -d= -f2-; }

out=$(load "" finviz news webull)
ok "one database: finviz" "$(val FINVIZ_AUTH_TOKEN "${out}")" "shared-fv"
ok "one database: news" "$(val APCA_API_KEY_ID "${out}")" "shared-apca"
ok "one database, a backup node: the live key not loaded" "$(val WEBULL_LIVE_APP_KEY "${out}")" ""
ok "one database, a backup node: the refusal names the rule, no value" "$(grep -c 'ERROR - osa_keys: this node is a backup node.*(WEBULL_LIVE_APP_KEY)$' "${T}/err")" "1"
ok "one database: nothing secret in the error" "$(grep -c 'shared-' "${T}/err")" "0"
# the primary (12/10/2026: no owner's record; the broker's live switch decides): off by default -> not loaded
printf 'DRSECRETS_KEY_SOURCE=master\n' > "${T}/shared/drsecrets.conf"
out=$(load "" webull)
ok "primary, live switch off (default): the live key not loaded" "$(val WEBULL_LIVE_APP_KEY "${out}")" ""
ok "primary, live switch off: a NOTE naming the broker, no value" "$(grep -c 'NOTE - osa_keys: the live switch is off for webull' "${T}/err")$(grep -c 'shared-' "${T}/err")" "10"
ok "primary, live switch off: no owner's record asked for" "$(grep -c 'OWNER_EXCEPTION\|exception record' "${T}/err")" "0"
mkdir -p "${T}/data/trading"
printf '{"switches":{"webull":{"live":"view"}}}' > "${T}/data/trading/live_switches.json"
out=$(load "" webull)
ok "primary, live switch view: the live key loads (reads only)" "$(val WEBULL_LIVE_APP_KEY "${out}")" "shared-live"
printf '{"switches":{"webull":{"live":"off"}}}' > "${T}/data/trading/live_switches.json"
out=$(load "" webull)
ok "primary, live switch turned off again: not loaded" "$(val WEBULL_LIVE_APP_KEY "${out}")" ""
# review 12/10 PI2-1: the trader's kill (osa_trader.sh kill sets the shell variable _OSA_KEYS_KILL_PATH=1 for this
# source only) gets the Webull live keys at every switch level, so it can cancel what was placed before a halt
out=$(env -i HOME="${T}" PATH=/usr/bin:/bin OSA_PUBLIC_REPO="${REPO}" OSA_KEYS_DRSECRETS="${T}/drsecrets.sh" \
        DRSECRETS_DIR="${T}/shared" OSA_DATA="${T}/data" \
        bash -c '_OSA_KEYS_KILL_PATH=1; . "$1/automate/osa_keys.sh" webull; echo "WEBULL_LIVE_APP_KEY=${WEBULL_LIVE_APP_KEY:-}"' \
        keys "${REPO}" 2> "${T}/err")
ok "primary, live switch off, the kill path: the Webull live key loads (cancels only)" "$(val WEBULL_LIVE_APP_KEY "${out}")" "shared-live"
grep -q '_OSA_KEYS_KILL_PATH=1' "${REPO}/automate/osa_trader.sh" && ! grep -q 'export _OSA_KEYS_KILL_PATH' "${REPO}/automate/osa_trader.sh"
ok "  osa_trader.sh sets it for its kill only, never exported" "$?" "0"
rm -f "${T}/data/trading/live_switches.json"; : > "${T}/shared/drsecrets.conf"

out=$(load devx finviz news webull)
ok "two databases: the core's own webull key first" "$(val WEBULL_PAPER_APP_KEY "${out}")" "own-paper"
ok "two databases: finviz from the shared one (the own db is listed for webull only)" "$(val FINVIZ_AUTH_TOKEN "${out}")" "shared-fv"
ok "two databases: news from the shared one" "$(val APCA_API_KEY_ID "${out}")" "shared-apca"
ok "dev core: never the live broker key" "$(val WEBULL_LIVE_APP_KEY "${out}")" ""

out=$(load nobrk finviz news)
ok "missing database: the others still load" "$(val FINVIZ_AUTH_TOKEN "${out}")" "shared-fv"
ok "missing database: a loud error naming it" "$(grep -c "missing database ${T}/missing.ehd" "${T}/err")" "1"
ok "missing database: no value in the error" "$(grep -c 'shared-\|own-' "${T}/err")" "0"

out=$(NOBRK=1 load "" webull finviz)
ok "no broker accounts: no webull key" "$(val WEBULL_PAPER_APP_KEY "${out}")" ""
ok "no broker accounts: finviz still loads" "$(val FINVIZ_AUTH_TOKEN "${out}")" "shared-fv"

out=$(env -i HOME="${T}" PATH=/usr/bin:/bin OSA_PUBLIC_REPO="${REPO}" OSA_KEYS_DRSECRETS="${T}/drsecrets.sh" \
      DRSECRETS_DIR="${T}/nodb" OSA_DATA="${T}/data" bash -c '. "$1/automate/osa_keys.sh" finviz; echo "FINVIZ_AUTH_TOKEN=${FINVIZ_AUTH_TOKEN:-}"' keys "${REPO}" 2> "${T}/err")
ok "no database at all: unset" "$(val FINVIZ_AUTH_TOKEN "${out}")" ""
ok "no database at all: a loud error" "$(grep -c 'ERROR - osa_keys' "${T}/err")" "1"

out=$(env -i HOME="${T}" PATH=/usr/bin:/bin OSA_PUBLIC_REPO="${REPO}" OSA_KEYS_DRSECRETS="${T}/drsecrets.sh" \
      DRSECRETS_DIR="${T}/shared" OSA_DATA="${T}/data" bash -c '. "$1/automate/osa_keys.sh"; shift; echo "args=$*"; echo "FINVIZ_AUTH_TOKEN=${FINVIZ_AUTH_TOKEN:-}"' \
      keys "${REPO}" /x/run_osa_sip_model.sh --full 2> "${T}/err")
ok "manager-style source: default groups load" "$(val FINVIZ_AUTH_TOKEN "${out}")" "shared-fv"
ok "manager-style source: the run's arguments kept" "$(val args "${out}")" "/x/run_osa_sip_model.sh --full"

# the live broker groups (alpaca-live, schwab, tradestation; osa_prod's drsecrets.sh map): this source accepts no live
# key (TradeStation's app id stays: its simulator), a core without broker accounts none of them
brk() {          # brk CORE -> the three test variables (test data) after loading the three groups
    env -i HOME="${T}" PATH=/usr/bin:/bin OSA_PUBLIC_REPO="${REPO}" OSA_KEYS_DRSECRETS="${T}/drsecrets.sh" \
        DRSECRETS_DIR="${T}/shared" OSA_DATA="${T}/data" OSA_CORE="$1" ${NOBRK:+OSA_CORE_NO_BROKER=1} \
        bash -c '. "$1/automate/osa_keys.sh" alpaca-live schwab tradestation; echo "${ALPACA_LIVE_KEY_ID:-} ${SCHWAB_APP_KEY:-} ${TRADESTATION_CLIENT_ID:-}"' \
        keys "${REPO}" 2> "${T}/err"
}
ok "live broker groups: production gets only the TradeStation app id (simulator)" "$(brk '')" "  shared-ts"
ok "live broker groups: a dev core the same" "$(brk devx)" "  shared-ts"
ok "live broker groups: a core without broker accounts gets none" "$(NOBRK=1 brk devx)" "  "
ok "live broker groups: known to the loader (no unknown-group error)" "$(grep -vc 'live trading keys are not accepted' "${T}/err")" "0"
got=$(DRSECRETS_DIR="${T}/nodb" bash "${REPO}/automate/drsecrets.sh" groups | awk '$1 ~ /^(alpaca-live|schwab|tradestation)$/ {print $1, $2, $3, $4}' | tr '\n' ';')
ok "drsecrets map: the live broker groups (osa_prod's records and fields)" "${got}" "alpaca-live ALPACA_LIVE_KEY_ID 2 alpaca/live;alpaca-live ALPACA_LIVE_SECRET 3 alpaca/live;schwab SCHWAB_APP_KEY 2 schwab/live;schwab SCHWAB_APP_SECRET 3 schwab/live;schwab SCHWAB_ACCOUNT_NUMBER 6 schwab/live;tradestation TRADESTATION_CLIENT_ID 2 tradestation/app;tradestation TRADESTATION_CLIENT_SECRET 3 tradestation/app;tradestation TRADESTATION_LIVE_ACCOUNT_ID 6 tradestation/app;"

# Alpaca PAPER accounts: one pair per dev core; each core keeps only its own
apl() {          # apl CORE -> the OSA_CORE_*_ALPACA_PAPER_* names (and values: test data) the load leaves set
    env -i HOME="${T}" PATH=/usr/bin:/bin OSA_PUBLIC_REPO="${REPO}" OSA_KEYS_DRSECRETS="${T}/drsecrets.sh" \
        DRSECRETS_DIR="${T}/shared" OSA_DATA="${T}/data" OSA_CORE="$1" ${NOBRK:+OSA_CORE_NO_BROKER=1} \
        ${APL_AF:+OSA_BROKER_ACCOUNTS_FILE=${APL_AF}} \
        bash -c '. "$1/automate/osa_keys.sh" alpaca-paper finviz; for v in $(compgen -v OSA_CORE_ | grep _ALPACA_PAPER_); do echo "$v=${!v}"; done' \
        keys "${REPO}" 2> "${T}/err" | sort | tr '\n' ' '
}
ok "alpaca paper: a dev core gets only its own pair" "$(apl devx)" "OSA_CORE_DEVX_ALPACA_PAPER_KEY_ID=devx-id OSA_CORE_DEVX_ALPACA_PAPER_SECRET=devx-secret "
ok "alpaca paper: the production core gets none" "$(apl public)" ""
ok "alpaca paper: the default (production) gets none" "$(apl '')" ""
ok "alpaca paper: a core without broker accounts gets none" "$(NOBRK=1 apl devx)" ""
ok "alpaca paper: an unknown core gets none" "$(apl nosuchcore)" ""

# osa_broker_accounts.sh (osa_prod's tool): attach / detach are dry runs without --run; one core per account; the
# file it writes is the one osa_keys.sh reads (OSA_BROKER_ACCOUNTS_FILE here: a scratch file)
AF=${T}/etc/osa_broker/alpaca_paper.json
bac() { env -i HOME="${T}" PATH=/usr/bin:/bin OSA_PUBLIC_REPO="${REPO}" OSAdata="${T}/data" OSA_BROKER_ACCOUNTS_FILE="${AF}" \
        bash "${REPO}/automate/osa_broker_accounts.sh" "$@"; }
out=$(bac list); ok "broker accounts: none attached" "$(grep -c 'no Alpaca paper account attached' <<< "${out}")" "1"
out=$(bac attach other devx); rc=$?
ok "broker accounts: attach without --run is a dry run" "${rc} $(grep -c 'DRY RUN' <<< "${out}") $([ -e "${AF}" ] && echo file || echo none)" "0 1 none"
bac attach other devx --run > /dev/null
ok "broker accounts: attach --run writes the names" "$(jq -c .accounts "${AF}")" '{"other":"devx"}'
out=$(bac attach devx devx --run); rc=$?
ok "broker accounts: one account per core (refused)" "${rc} $(grep -c '^REFUSED' <<< "${out}")" "1 1"
ok "broker accounts: osa_keys hands the attached account to the core" \
    "$(APL_AF="${AF}" apl devx)" "OSA_CORE_DEVX_ALPACA_PAPER_KEY_ID=other-id OSA_CORE_DEVX_ALPACA_PAPER_SECRET=other-secret "
out=$(bac attach other main --run)
ok "broker accounts: a move notes the open positions" "$(grep -c '^NOTE - other' <<< "${out}") $(jq -r .accounts.other "${AF}")" "1 main"
bac detach other --run > /dev/null
ok "broker accounts: detach --run" "$(jq -c .accounts "${AF}")" '{}'
bac bogus > /dev/null; ok "broker accounts: usage exit 64" "$?" "64"
out=$(bac attach 'bad name' devx); ok "broker accounts: names checked" "$?" "64"

# drsecrets.sh's record reader: a map line 'alpaca/paper/*' gives one variable pair per record alpaca/paper/<name>
eval "$(sed -n "/^_drs_py='/,/^'\$/p" "${REPO}/automate/drsecrets.sh")"
csv='alpaca/paper/personal,PKPERSONAL,personal-secret,,,,https://paper-api.alpaca.markets,
alpaca/paper/news-trader,PKNEWS,news-secret,,,,,
finviz,,fv-token,,,,,'
lines=("alpaca-paper OSA_CORE_*_ALPACA_PAPER_KEY_ID 2 alpaca/paper/*" "alpaca-paper OSA_CORE_*_ALPACA_PAPER_SECRET 3 alpaca/paper/*" "finviz FINVIZ_AUTH_TOKEN 3 finviz")
got=$(python3 -I -c "${_drs_py}" export "${lines[@]}" <<< "${csv}" | tr '\n' ' ')
ok "drsecrets: wildcard records -> one pair per account" "${got}" "export OSA_CORE_NEWS_TRADER_ALPACA_PAPER_KEY_ID=PKNEWS export OSA_CORE_PERSONAL_ALPACA_PAPER_KEY_ID=PKPERSONAL export OSA_CORE_NEWS_TRADER_ALPACA_PAPER_SECRET=news-secret export OSA_CORE_PERSONAL_ALPACA_PAPER_SECRET=personal-secret export FINVIZ_AUTH_TOKEN=fv-token "
got=$(python3 -I -c "${_drs_py}" --check "${lines[@]}" <<< "${csv}")
ok "drsecrets check: names and set/missing only, never a value" "$(grep -c 'PKPERSONAL\|secret\|fv-token' <<< "${got}")" "0"
ok "drsecrets check: one row per account" "$(grep -c 'alpaca/paper/.* set' <<< "${got}")" "4"
got=$(python3 -I -c "${_drs_py}" --check "${lines[@]:0:1}" <<< 'finviz,,x,,,,,')
ok "drsecrets check: no paper account yet says none" "$(awk '{print $NF}' <<< "${got}")" "none"

echo
echo "${pass} passed, ${fail} failed"
[ ${fail} -eq 0 ]
