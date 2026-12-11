#!/bin/bash
#
# osa_screener.sh - the SIP screeners, one of them the primary (python/osa_screener/osa_screener.py,
# docs/automation/osa_screener.md, personal 12/02/2026; DEV twin of osa_prod automate/osa_screener.sh):
#
#   osa_screener.sh list | show [NAME] | preview [NAME] | validate [NAME] | args
#   osa_screener.sh set-primary NAME [--reason TEXT] | revert
#   osa_screener.sh mode fixed|ai | suggestions off|approve|auto
#   osa_screener.sh new NAME [--base NAME] [--description TEXT] -- <osa_sip_driver options>
#   osa_screener.sh pending [--all] | approve ID | reject ID
#   osa_screener.sh ai-tick [--now]      (the SIP manager runs ai-tick every 5 minutes; --now runs the AI by hand)
#   osa_screener.sh init                 (makes standard, personal and primary.json; never overwrites)
#
# DEV (osa_public): the screeners are osa_public's own, in $OSA_DEV_DATA/etc/osa_screeners (~/osa_public_data), and
# production's data is only read (the newest run's rows, the AI cores' suggestions); `init` starts from production's
# screeners. The main root's screeners (~/osa_data/etc/osa_screeners, which set the screens of production's runs)
# are written only when flags/writers/osa_screeners names osa_public. --data DIR / --main DIR override the roots.
# NOTICE: rules-based research, not financial advice.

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
# the logged-in Claude Code CLI installs in ~/.local/bin, which cron and the managers leave off PATH
case ":${PATH}:" in *":${HOME}/.local/bin:"*) ;; *) [ -x "${HOME}/.local/bin/claude" ] && export PATH="${HOME}/.local/bin:${PATH}" ;; esac
TOOL="${OSA_PYTHON:-python3} ${OSA_PYTHON_HOME:-${OSA_PUBLIC_REPO}/python}/osa_screener/osa_screener.py --repo ${OSA_PUBLIC_REPO}"
if [ "$1" == "ai-tick" ]; then
    # quiet unless the tick did something (the manager runs it every 5 minutes; the tool takes its own tick lock)
    OUT=$(${TOOL} "$@" 2>&1)
    RC=$?
    [ -n "${OUT}" ] && echo "${OUT}" | sed "s/^/$(date '+%F %T') /"
    exit ${RC}
fi
exec ${TOOL} "$@"
