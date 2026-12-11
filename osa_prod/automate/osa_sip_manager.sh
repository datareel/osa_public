#!/bin/bash
#
# osa_sip_manager.sh - the SIP run's process manager (C++, cpp/bin/osa_sip_manager): every SIP run 4:00-20:00 on the
# tiered cadence (a run starting at 9:30:00 / 16:00:00 / 20:00, pre-open / pre-close runs timed to finish at 9:29:30 /
# 15:59:30), each run automate/run_osa_sip_model.sh -> cpp/bin/osa_sip_driver; the overnight list and the fast gainers
# pass on their own schedules. Its lock, heartbeat, history and config are $OSAvar/osa_sip_manager (the same files as
# osa_public's manager: one of the two runs at a time).
#
#   osa_sip_manager.sh ensure            (cron, every minute: start it when it is not running)
#   osa_sip_manager.sh start|stop|status [--json]|reload|run|pause|resume
#
# Every core: --core NAME runs a production candidate's manager (its own root; data_mode shadow: one run on each new
# production C++ run, osa_sip_driver --shadow-of). The production manager starts the candidates' managers: osa_prod's
# for a core with cores/<name>/var/managers.cpp, osa_public's Python ones for the others.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

if [ -z "${TZ}" ]; then
    export TZ="America/New_York"
fi
if [ -z "${OSA_REPO}" ]; then
    export OSA_REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
fi
source ${OSA_REPO}/bash/env/set_vars.sh > /dev/null
# the data flags (osa_data_flags.sh): only the primary download repo starts the production SIP manager
source ${OSA_REPO}/automate/osa_data_flags.sh
if [[ " $* " != *" --core "* ]] && [ -z "${OSA_CORE}" -o "${OSA_CORE}" == "main" ]; then
    case " $* " in *" start "*|*" ensure "*) osa_data_gate osa_sip_manager download || exit 0 ;; esac
fi
export OSA_DATA=${OSAdata}
# the core: --core NAME / OSA_CORE ("main" or none = production); the binary activates a production candidate
# (cpp/osa_cores/cores.h: its root, var, logs; shadow runs on production's C++ run folders)
_core=${OSA_CORE:-}
_prev=""
for a in "$@"; do
    [ "${_prev}" == "--core" ] && _core=${a}
    [[ "${a}" == --core=* ]] && _core=${a#--core=}
    _prev=${a}
done
if [ -z "${_core}" ] || [ "${_core}" == "main" ]; then
    unset OSA_CORE OSA_CORE_MAIN_DATA
fi
unset _core _prev a
source ${OSA_REPO}/automate/osa_market_keys.sh    # the Alpaca market data key (drsecrets news on backup)
# the AI dev cores' agent keys from the encrypted secrets store (agent.key_env; 12/10/2026: no plaintext key files at all,
# osa_ai_keys.sh). 12/11 D3: never exported; the manager program gets them over a private pipe (osa_ai_keys_exec) and
# hands each agent job (and an AI dev core's own manager) only the key it needs. Quiet when the record is absent.
source "${OSA_REPO}/automate/osa_ai_keys.sh"
export FINVIZ_AUTH=${FINVIZ_AUTH:-${OSA_REPO}/automate/osa_keys.sh}     # sourced by each run (the run's keys)
BIN=${OSA_REPO}/cpp/bin/osa_sip_manager
if [ ! -x "${BIN}" ]; then
    echo "ERROR - ${BIN} is not built (cmake --build cpp/build --target osa_sip_manager)"
    exit 1
fi
osa_ai_keys_exec "${BIN}" "$@"     # the AI keys on a private pipe, never in its environment (D3)
