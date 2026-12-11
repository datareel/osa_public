#!/bin/bash
#
# osa_ai_keys.sh - sourced by the managers that start AI cores (osa_sip_manager.sh, osa_trader_manager.sh,
# osa_hold_manager.sh): loads the AI agents' keys from the encrypted secrets store (automate/drsecrets.sh groups
# anthropic -> ANTHROPIC_API_KEY, gemini -> GEMINI_API_KEY) into NON-exported shell variables (12/11/2026 decision
# D3): no child of the wrapper sees a key. A key already in the environment is kept, and un-exported too. Quiet when a
# record or drsecrets is absent (that core's gate then says "no API key"). This file prints no value.
#
#   source ${OSA_REPO}/automate/osa_ai_keys.sh
#   osa_ai_keys_exec "${BIN}" "$@"     the manager program: the keys over a private pipe (fd in OSA_AI_KEYS_FD,
#                                      cpp/osa_managers/ai_keys.h take()), never its environment; the manager hands
#                                      each agent job that needs a key that one key (aikeys::inject)
#   osa_ai_keys_run CMD ...            one command with the keys in its environment (a check: osa_core keygate)
#   source osa_ai_keys.sh --no-load    an agent job's wrapper: nothing loaded from the store, the given key held
#   osa_ai_keys_hold / _release        an agent job's wrapper (osa_core_agent.sh, osa_hold_trader.sh agent): the key it
#                                      was given, un-exported while its helpers run, exported again for its exec only
#
# owner 12/10/2026: "Nothing can stay plain text for keys." No key is ever read from a file: agent.key_file and the
# old ~/.config/osa/*_api_key files are refused by the gates (cpp/osa_cores/plain_keys.h) with the migration command
# automate/osa_key_files_migrate.sh.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

OSA_AI_KEY_NAMES="ANTHROPIC_API_KEY GEMINI_API_KEY"

# un-export the AI keys that are set (they stay shell variables of this shell only)
osa_ai_keys_hold() {
    local _n
    for _n in ${OSA_AI_KEY_NAMES}; do
        if [ -n "${!_n:-}" ]; then export -n "${_n}"; else unset "${_n}"; fi
    done
}
# export them again (the agent job's own exec only: call it right before exec)
osa_ai_keys_release() {
    local _n
    for _n in ${OSA_AI_KEY_NAMES}; do [ -n "${!_n:-}" ] && export "${_n}"; done
    return 0
}
# exec the manager program with the keys on a private pipe (NAME=value lines; the fd number in OSA_AI_KEYS_FD)
osa_ai_keys_exec() {
    local _n _have=""
    for _n in ${OSA_AI_KEY_NAMES}; do [ -n "${!_n:-}" ] && _have="${_have} ${_n}"; done
    if [ -n "${_have}" ]; then
        exec {_oak_fd}< <(for _n in ${_have}; do printf '%s=%s\n' "${_n}" "${!_n}"; done)
        export OSA_AI_KEYS_FD=${_oak_fd}
    fi
    exec "$@"
}
# one command with the keys in its environment
osa_ai_keys_run() { ( osa_ai_keys_release; exec "$@" ); }

_oak_repo=${OSA_REPO:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}
for _oak_pair in anthropic:ANTHROPIC_API_KEY gemini:GEMINI_API_KEY; do
    _oak_var=${_oak_pair#*:}
    # --no-load (an agent job's wrapper): only the key its manager handed it, none from the store
    if [ "${1:-}" != "--no-load" ] && [ -z "${!_oak_var:-}" ] && [ -r "${_oak_repo}/automate/drsecrets.sh" ]; then
        source "${_oak_repo}/automate/drsecrets.sh" "${_oak_pair%%:*}" > /dev/null 2>&1 || unset "${_oak_var}"
    fi
done
osa_ai_keys_hold
unset _oak_repo _oak_pair _oak_var
