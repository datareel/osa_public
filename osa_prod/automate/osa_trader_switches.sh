# osa_trader_switches.sh - SOURCED: the SIP trader's plain OSA_* on / off switches that are not secrets, from
# ~/.config/osa/trader_switches.env (or $OSA_TRADER_SWITCHES). Live trading is NOT one of them any more (12/10/2026):
# OSA_WEBULL_LIVE is ignored; live is the runtime switch per broker in the data folder (osa_trader.sh switch,
# cpp/osa_trader/live_switch.h). The keys themselves come from the encrypted secrets database (osa_keys.sh webull), never
# from this file: it is read as text, only OSA_* names with a plain word value are taken, and a line that looks like
# a key (a *_KEY / *_SECRET / *_TOKEN / *_PASSWORD name) refuses the whole file.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

_ots_file=${OSA_TRADER_SWITCHES:-${HOME}/.config/osa/trader_switches.env}
if [ -f "${_ots_file}" ]; then
    if grep -qE '^[[:space:]]*(export[[:space:]]+)?[A-Z0-9_]*(_KEY|_SECRET|_TOKEN|_PASSWORD|_ACCOUNT_ID)[[:space:]]*=' "${_ots_file}"; then
        echo "ERROR - ${_ots_file} holds a key: not read (keys belong in the secrets database: osa_keys.sh)" >&2
    else
        while IFS= read -r _ots_line; do
            if [[ "${_ots_line}" =~ ^[[:space:]]*(export[[:space:]]+)?(OSA_[A-Z0-9_]+)=([A-Za-z0-9._-]*)[[:space:]]*$ ]]; then
                export "${BASH_REMATCH[2]}=${BASH_REMATCH[3]}"
            fi
        done < "${_ots_file}"
    fi
fi
unset _ots_file _ots_line
true
