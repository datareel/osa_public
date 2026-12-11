#!/bin/bash
#
# osa_broker_accounts.sh - which core trades on which Alpaca PAPER account (design rule 11/18: "its own Alpaca paper
# account that can get attached the prod core or moved to other cores"). The accounts are secrets database records
# alpaca/paper/<account> (Username = key id, Password = secret); the attachments are a plain file with names only:
# $OSAetc/osa_broker/alpaca_paper.json {"accounts": {"<account>": "<core>"}}, core main = the production trader
# (osa_prod), any other = that dev core (automate/osa_keys.sh hands it the pair). One core per account and one
# account per core. A move takes effect at the core's next trader run; the account's open positions and orders stay
# with the account (flat it first, or the new core inherits them). The same tool and file as osa_prod's
# automate/osa_broker_accounts.sh (OSA_BROKER_ACCOUNTS_FILE overrides the file; a dev core's environment reads the
# main data root's, as osa_keys.sh does).
#   osa_broker_accounts.sh list
#   osa_broker_accounts.sh attach ACCOUNT CORE [--run]       dry run without --run
#   osa_broker_accounts.sh detach ACCOUNT [--run]
# Exit 0 ok, 1 refused / failed, 64 usage.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

if [ -z "${OSA_PUBLIC_REPO}" ]; then
    export OSA_PUBLIC_REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
fi
if [ ! -f ${OSA_PUBLIC_REPO}/bash/env/set_vars.sh ]; then
    echo "ERROR - Missing ENV cfg file: ${OSA_PUBLIC_REPO}/bash/env/set_vars.sh"
    exit 1
fi
source ${OSA_PUBLIC_REPO}/bash/env/set_vars.sh > /dev/null
if [ -n "${OSA_CORE_MAIN_DATA}" ]; then
    FILE=${OSA_BROKER_ACCOUNTS_FILE:-${OSA_CORE_MAIN_DATA}/etc/osa_broker/alpaca_paper.json}
else
    FILE=${OSA_BROKER_ACCOUNTS_FILE:-${OSAetc}/osa_broker/alpaca_paper.json}
fi
usage() { sed -n '2,/^# Exit/s/^# \{0,1\}//p' "$0"; exit 64; }
name_ok() { [[ "$1" =~ ^[A-Za-z0-9][A-Za-z0-9_-]{0,40}$ ]]; }
current() { [ -f "${FILE}" ] && jq -c '.accounts // {}' "${FILE}" 2> /dev/null || echo '{}'; }
write() {           # write JSON_ACCOUNTS
    mkdir -p "$(dirname "${FILE}")" || return 1
    jq -n --argjson a "$1" '{about: "core per Alpaca paper account (osa_broker_accounts.sh); main = the production trader", accounts: $a}' \
        > "${FILE}.tmp.$$" && mv "${FILE}.tmp.$$" "${FILE}"
}
RUN=no
ARGS=()
for a in "$@"; do [ "${a}" == "--run" ] && RUN=yes || ARGS+=("${a}"); done
case "${ARGS[0]}" in
    list)
        A=$(current)
        if [ "${A}" == "{}" ]; then echo "no Alpaca paper account attached (${FILE})"; exit 0; fi
        jq -r 'to_entries[] | "\(.key)  ->  core \(.value)"' <<< "${A}"
        ;;
    attach)
        [ ${#ARGS[@]} -eq 3 ] || usage
        ACCT=${ARGS[1]}; CORE=${ARGS[2]}
        name_ok "${ACCT}" && name_ok "${CORE}" || { echo "ERROR - account and core names: letters, digits, - and _"; exit 64; }
        A=$(current)
        OTHER=$(jq -r --arg c "${CORE}" --arg n "${ACCT}" 'to_entries[] | select(.value == $c and .key != $n) | .key' <<< "${A}")
        if [ -n "${OTHER}" ]; then echo "REFUSED - core ${CORE} already trades on ${OTHER} (detach it first)"; exit 1; fi
        WAS=$(jq -r --arg n "${ACCT}" '.[$n] // ""' <<< "${A}")
        NEW=$(jq -c --arg n "${ACCT}" --arg c "${CORE}" '.[$n] = $c' <<< "${A}")
        echo "${ACCT}: ${WAS:-unattached} -> core ${CORE}"
        [ -n "${WAS}" ] && [ "${WAS}" != "${CORE}" ] && echo "NOTE - ${ACCT}'s open positions and orders move with it: flatten core ${WAS} first"
        if [ "${RUN}" != "yes" ]; then echo "DRY RUN (add --run)"; exit 0; fi
        write "${NEW}" && echo "attached (${FILE})"
        ;;
    detach)
        [ ${#ARGS[@]} -eq 2 ] || usage
        A=$(current)
        WAS=$(jq -r --arg n "${ARGS[1]}" '.[$n] // ""' <<< "${A}")
        [ -n "${WAS}" ] || { echo "${ARGS[1]} is not attached"; exit 0; }
        echo "${ARGS[1]}: core ${WAS} -> unattached"
        if [ "${RUN}" != "yes" ]; then echo "DRY RUN (add --run)"; exit 0; fi
        write "$(jq -c --arg n "${ARGS[1]}" 'del(.[$n])' <<< "${A}")" && echo "detached (${FILE})"
        ;;
    *) usage ;;
esac
