#!/bin/bash
#
# osa_ai_keys.sh - sourced by the managers that start AI cores (osa_sip_manager.sh, osa_trader_manager.sh,
# osa_hold_manager.sh) and by the agent jobs' wrappers (osa_core_agent.sh, osa_hold_trader.sh agent): the AI agents' keys
# (ANTHROPIC_API_KEY / GEMINI_API_KEY) in NON-exported shell variables (12/11/2026 decision D3, the twin of osa_prod's
# automate/osa_ai_keys.sh): no child of the wrapper sees a key. A key already in the environment is kept, and
# un-exported too. This file prints no value.
#
#   source osa_ai_keys.sh [GROUP...]   load the named groups from the encrypted secrets store (automate/drsecrets.sh:
#                                      anthropic -> ANTHROPIC_API_KEY, gemini -> GEMINI_API_KEY; none named = both)
#                                      unless already set; quiet when a record or drsecrets is absent
#   source osa_ai_keys.sh --no-load    nothing loaded from the store: only a key already given (an agent job's wrapper,
#                                      or a DEV manager whose key the person exported by hand)
#   osa_ai_keys_exec CMD ...           exec the manager program with the keys over a private pipe (fd in
#                                      OSA_AI_KEYS_FD, python/osa_sip/osa_sip/ai_keys.py take()), never its environment;
#                                      the manager hands each agent job that needs a key that one key (ai_keys.inject)
#   osa_ai_keys_run CMD ...            one command with the keys in its environment (a check: osa_core.sh keygate)
#   osa_ai_keys_hold / _release        an agent job's wrapper: the key it was given, un-exported while its helpers run,
#                                      exported again for its exec only
#
# No key is ever read from a file: agent.key_file and the old ~/.config/osa/*_api_key files are refused by the gates
# (python/osa_sip/osa_sip/cores/plain_keys.py) with the migration command automate/osa_key_files_migrate.sh.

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

_oak_repo=${OSA_PUBLIC_REPO:-${OSA_REPO:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}}
_oak_groups="anthropic gemini"
if [ "${1:-}" == "--no-load" ]; then
    _oak_groups=""
elif [ $# -gt 0 ]; then
    _oak_groups="$*"
fi
for _oak_g in ${_oak_groups}; do
    case "${_oak_g}" in
        anthropic) _oak_var=ANTHROPIC_API_KEY ;;
        gemini) _oak_var=GEMINI_API_KEY ;;
        *) continue ;;
    esac
    if [ -z "${!_oak_var:-}" ] && [ -r "${_oak_repo}/automate/drsecrets.sh" ]; then
        source "${_oak_repo}/automate/drsecrets.sh" "${_oak_g}" > /dev/null 2>&1 || unset "${_oak_var}"
    fi
done
osa_ai_keys_hold
unset _oak_repo _oak_groups _oak_g _oak_var
