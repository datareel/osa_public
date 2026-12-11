#!/bin/bash
#
# OSA news process manager: one background process (as you, no root, no systemd; system python3, standard
# library) that reads every news API of the OSA news stack on its own cadence and keeps the news database
# ($OSA_DATA/news) current for SIP, TAM and FAM. See python/osa_news/osa_news/manager.py and
# docs/automation/osa_news_manager.md.
#
# USAGE
#   osa_news_manager.sh start [--foreground]
#   osa_news_manager.sh ensure          process check for cron (start / restart if hung)
#   osa_news_manager.sh stop [--wait SEC]
#   osa_news_manager.sh status [--json] | history [-n N] | config
#   osa_news_manager.sh run [--api NAME] | pause | resume | drain | reload
#
# Cron (the OSA block of osa_models_prod2.crontab; the node gate keeps it on the active node):
#   @reboot    ${DRTRADE_GATE:-~/git/osa_public/automate/drtrade_node_gate.sh} osa_news_manager.sh || exit 0; ~/git/osa_public/automate/osa_news_manager.sh ensure
#   * * * * *  ${DRTRADE_GATE:-~/git/osa_public/automate/drtrade_node_gate.sh} osa_news_manager.sh || exit 0; ~/git/osa_public/automate/osa_news_manager.sh ensure
#
# Keys: the encrypted secrets database (drsecrets.sh group news, like the trading keys), loaded when the manager
# starts; never from a plain file (12/10/2026: a plaintext key file is refused; automate/osa_key_files_migrate.sh).
# The Finviz Elite token comes from the secrets database (osa_keys.sh finviz). Never on the command line.
# Logs: $OSAlogs/osa_news_manager.log (self-rotating).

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
# the data flags (osa_data_flags.sh, design rule 11/18): who downloads the primary data
source "$(dirname "${BASH_SOURCE[0]}")/osa_data_flags.sh"       # osa_public's own copy: this repo is "osa_public"
case " $* " in *" start "*|*" ensure "*) osa_data_gate osa_news_manager download || exit 0 ;; esac
export OSA_DATA=${OSAdata}
# The Finviz Elite token for the finviz news API, only when the manager may start (start / ensure)
case "$1" in
    start|ensure)
        # The Finviz token and the news API keys from the encrypted secrets database (automate/osa_keys.sh; no
        # plain-text file: a key the database does not have stays unset and that API is skipped)
        source ${OSA_PUBLIC_REPO}/automate/osa_keys.sh finviz news
        ;;
esac

# The manager is the Python one (osa_public is Python; the C++ managers are osa_prod's)

exec ${OSA_MANAGER_PYTHON:-python3} ${OSA_PYTHON_HOME}/osa_news/osa_news_manager.py "$@"
