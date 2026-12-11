#!/bin/bash
#
# osa_broker_login.sh - the browser login of the OAuth brokers (Schwab, TradeStation) for the SIP trader
# (python/osa_sip/osa_sip/broker/broker_login.py, the port of osa_prod's cpp/bin/osa_broker_login): the app's client
# id / secret from the secrets database (osa_keys.sh, groups schwab / tradestation), then the broker's sign-in page;
# the account owner signs in and pastes back the address the browser lands on. Tokens go to
# OSA's encrypted key store (record <api>/<mode>/oauth; a plain trading/<api>/<mode>/token/oauth.json is refused and
# named for automate/osa_webull_2fa_migrate.sh). Schwab needs this once a week (its refresh token lasts 7 days),
# TradeStation once. The keys stay in this process's environment: never an argv, a file or a log.
#   osa_broker_login.sh --api schwab --mode live
#   osa_broker_login.sh --api tradestation --mode paper|live
#   osa_broker_login.sh --api ... --mode ... --status        the token times (never a token)

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

if [ -z "${TZ}" ]; then
    export TZ="America/New_York"
fi
if [ -z "${OSA_PUBLIC_REPO}" ]; then
    export OSA_PUBLIC_REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
fi
if [ ! -f ${OSA_PUBLIC_REPO}/bash/env/set_vars.sh ]; then
    echo "ERROR - Missing ENV cfg file: ${OSA_PUBLIC_REPO}/bash/env/set_vars.sh"
    exit 1
fi
source ${OSA_PUBLIC_REPO}/bash/env/set_vars.sh > /dev/null
export OSA_DATA=${OSAdata}
_api=""
_prev=""
for _a in "$@"; do [ "${_prev}" == "--api" ] && _api=${_a}; _prev=${_a}; done
case "${_api}" in
    schwab|tradestation) source ${OSA_PUBLIC_REPO}/automate/osa_keys.sh ${_api} osa-keys ;;     # osa-keys: the token store's password
    *) echo "usage: osa_broker_login.sh --api schwab|tradestation --mode paper|live [--status]"; exit 64 ;;
esac
unset _a _prev _api
cd ${OSA_PUBLIC_REPO}/python/osa_sip && exec python3 -m osa_sip.broker.broker_login "$@"
