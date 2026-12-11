#!/bin/bash
#
# Selects the OSA SIP core for a wrapper script (sourced, after set_vars.sh and export OSA_DATA):
#
#   source ${OSA_PUBLIC_REPO}/automate/osa_core_env.sh "$@" || exit 64
#
# The core comes from --core NAME (or --core=NAME) among the script's own options, else from OSA_CORE. No core,
# or the production core, changes nothing: today's environment and paths exactly. A dev core points OSA_DATA,
# OSAdata, OSAvar, OSAlogs, OSAscreeners, ... at DEV's $OSA_DEV_DATA/cores/<name> (12/04/2026: never the main root's
# cores/, production's), keeps the main root in OSA_CORE_MAIN_DATA (what it reads) and sets OSA_UPLOAD=0 (a dev core
# never uploads to the public website). The options are left as they are: the Python programs take --core too.
# See python/osa_sip/osa_sip/cores/registry.py.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

_osa_core_name=${OSA_CORE}
_osa_core_next=0
for _osa_core_arg in "$@"; do
    if [ ${_osa_core_next} -eq 1 ]; then
        _osa_core_name=${_osa_core_arg}
        _osa_core_next=0
    elif [ "${_osa_core_arg}" == "--core" ]; then
        _osa_core_next=1
    elif [[ "${_osa_core_arg}" == --core=* ]]; then
        _osa_core_name=${_osa_core_arg#--core=}
    fi
done
if [ ${_osa_core_next} -eq 1 ]; then
    echo "ERROR - --core needs a core name"
    unset _osa_core_name _osa_core_next _osa_core_arg
    return 64
fi

if [ -n "${_osa_core_name}" ]; then
    _osa_core_env=$(PYTHONPATH=${OSA_PYTHON_HOME}/osa_sip ${OSA_MANAGER_PYTHON:-python3} -m osa_sip.cores.registry \
        env --core "${_osa_core_name}")
    if [ $? -ne 0 ]; then
        echo "ERROR - cannot select OSA SIP core ${_osa_core_name}"
        unset _osa_core_name _osa_core_next _osa_core_arg _osa_core_env
        return 64
    fi
    eval "${_osa_core_env}"
    if [ -n "${OSA_CORE_MAIN_DATA}" ] && [ "${OSA_DATA}" != "${OSA_CORE_MAIN_DATA}" ]; then
        mkdir -p ${OSAlogs} ${OSAvar} ${OSAall_stocks}
    fi
fi
unset _osa_core_name _osa_core_next _osa_core_arg _osa_core_env
return 0
