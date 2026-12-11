#!/bin/bash
#
# OSA SIP cores: list the cores, show one, add a dev core, run its managers, or promote one to production.
#
#   osa_core.sh list                         every core, its role, run mode, data mode and data root
#   osa_core.sh show [NAME] [--json]         a core's manifest (cores/<name>/core.json with the defaults filled in)
#   osa_core.sh env --core NAME              the shell exports that select a core (none for production)
#   osa_core.sh init NAME [--owner USER] [--run-mode virtual|paper|replay] [--data-mode shadow|independent]
#               [--preset news_trader]       add a dev core and lay out cores/<name>/ (the wizard comes later);
#                                            --preset news_trader: trades only the news hot list's picks and
#                                            runners (runner ladder, 4:00-20:00; docs/automation/osa_news_manager.md)
#                                            --preset candles: the candlestick-only core; --preset china_timing:
#                                            China small cap scalps (virtual), registered OFF (managers.off) until
#                                            `osa_core.sh managers ensure china_timing` (broker/china_timing.py)
#   osa_core.sh preset NAME --preset news_trader [--apply]
#                                            lay a preset over an existing virtual core's trade settings (dry run;
#                                            --apply writes them, the old file kept as .bak_<stamp>)
#   osa_core.sh managers start|stop|status|ensure NAME [--mode virtual]
#   osa_core.sh managers start|stop|status|ensure --all [--update]   every dev core (osa_update.sh)
#                                            The production SIP manager and paper trader manager keep every dev
#                                            core's managers running; a stop by hand keeps them stopped until
#                                            start or ensure (cores/<name>/var/managers.off; --update does not)
#                                            a dev core's own SIP manager and trader manager (state under
#                                            cores/<name>/var). data_mode shadow: one run on each new input
#                                            snapshot of production's runs (no data calls); independent: its own
#                                            screener on the cadence, giving way to production's runs and its
#                                            9:30 / 16:00 anchors
#   osa_core.sh replay --core NAME --from YYYY-MM-DD [--to YYYY-MM-DD] [--jobs N]
#                                            replay a dev core against production day by day (the core's own
#                                            stages on production's input snapshots where they exist, else the
#                                            trader on production's lists; both on the same bars): a CSV and an
#                                            HTML page in cores/<name>/var/compare/;  --jobs N days at a time
#                                            (worker processes at nice 10, default min(4, cpus - 1))
#   osa_core.sh promote NAME --when now|weekend|"YYYY-MM-DD HH:MM" [--dry-run] [--force] [--skip-cpp-check] [--note TEXT]
#                                            make NAME the production core with its settings (as osa_prod's osa_core,
#                                            python/osa_sip/osa_sip/cores/promote.py): its own managers stopped, the
#                                            paper trade settings / engine params / core.json carried over (.bak
#                                            kept), the registry switched; production flat today unless --force, never
#                                            in the no-switch windows. weekend = Friday 20:05; a later time is a
#                                            request (cores/promotions.json) that promote-due carries out. DEV only: a
#                                            core C++ will publish must match its last 5 Python runs first
#                                            (osa_sip/runner.py promote_check; --skip-cpp-check)
#   osa_core.sh promotions | promote-cancel [NAME] | promote-due    the requests; promote-due runs from cron
#   osa_core.sh registry-switch NAME [--force] [--note TEXT]
#                                            the registry alone (the old promote): only after 20:00 or before 04:00
#                                            US Eastern on a weekday, or on the weekend, and with no open positions or
#                                            working orders in today's trader ledgers; --force overrides both
#   osa_core.sh paper-files [--include-off] | gate live|paper     the paper settings files; may the core trade
#
# DEV (12/04/2026): the registry and every dev core are DEV's, under $OSA_DEV_DATA/cores (~/osa_public_data/cores):
# cores/<name>/ above is $OSA_DEV_DATA/cores/<name>/, never the main root's cores/ (production's: osa_prod runs its
# cores there). The dev cores read production's data (the main root) as before; nothing here writes under it.
# No $OSA_DEV_DATA/cores/registry.json means one core, public, the production core on today's paths (init makes
# the file). automate/osa_dev_core_migrate.sh copies DEV cores made before 12/04 (dry run by default).
# The full `new` wizard comes in a later phase.
# See python/osa_sip/osa_sip/cores/registry.py and cores/promote.py.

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

core_py() {
    PYTHONPATH=${OSA_PYTHON_HOME}/osa_sip ${OSA_PYTHON:-python3} -m osa_sip.cores.registry "$@"
}

if [ "$1" == "managers" ] && [ "$3" == "--all" ]; then
    # every dev core of the registry (osa_update.sh: stop --all --update): no registry, no dev cores, nothing to do
    RC=0
    for CORE in $(core_py devcores); do
        echo "--- ${CORE}"
        "$0" managers "$2" "${CORE}" "${@:4}" || RC=1
    done
    exit ${RC}
fi

if [ "$1" == "managers" ]; then
    ACTION=$2
    NAME=$3
    MODE=virtual
    UPDATE=0
    shift 3
    while [ $# -gt 0 ]; do
        case "$1" in
            --mode) MODE=$2; shift 2 ;;
            --update) UPDATE=1; shift ;;          # osa_update.sh: stopped for the update, started again after it
            *) echo "unknown option $1"; exit 64 ;;
        esac
    done
    case "${ACTION}" in
        start|stop|status|ensure) ;;
        *) echo "usage: osa_core.sh managers start|stop|status|ensure NAME [--mode virtual]"; exit 64 ;;
    esac
    if [ -z "${NAME}" ]; then
        echo "usage: osa_core.sh managers start|stop|status|ensure NAME [--mode virtual]"
        exit 64
    fi
    ROLE=$(core_py show "${NAME}" --json | ${OSA_PYTHON:-python3} -c 'import json,sys; d=json.load(sys.stdin); print(d["role"], d["manifest"]["data_mode"], d["root"])') || exit 64
    set -- ${ROLE}
    CORE_ROOT=$3                # a dev core's root: DEV's, $OSA_DEV_DATA/cores/<name> (12/04/2026)
    if [ "$1" != "dev" ]; then
        echo "ERROR - ${NAME} is the production core: its managers run from the crontab (osa_sip_manager.sh, osa_trader_manager.sh)"
        exit 64
    fi
    # The production core's SIP manager and paper trader manager start a dev core's managers when they are not
    # running; a stop by hand (not --update) leaves them stopped until start or ensure (managers.off)
    # An AI core (its agent enabled, e.g. claude_ai) runs only with its API key in the environment (ANTHROPIC_API_KEY
    # from the encrypted secrets store, drsecrets.sh anthropic; a plaintext key file is refused, 12/10/2026): without
    # one start / ensure do nothing (exit 0); the key is never printed
    if [ "${ACTION}" == "start" ] || [ "${ACTION}" == "ensure" ]; then
        GATE=$(core_py keygate "${NAME}")
        if [ $? -ne 0 ]; then
            echo "${NAME}: ${GATE}, not starting"
            exit 0
        fi
    fi
    OFF=${CORE_ROOT}/var/managers.off
    case "${ACTION}" in
        stop) [ ${UPDATE} -eq 0 ] && mkdir -p "$(dirname "${OFF}")" && date > "${OFF}" ;;
        start|ensure) rm -f "${OFF}" ;;
    esac
    ${OSA_PUBLIC_REPO}/automate/osa_sip_manager.sh --core "${NAME}" ${ACTION}
    ${OSA_PUBLIC_REPO}/automate/osa_trader_manager.sh --core "${NAME}" --mode "${MODE}" ${ACTION}
    exit $?
fi

source ${OSA_PUBLIC_REPO}/automate/osa_market_keys.sh    # the Alpaca market data key (drsecrets news on AWS)
PYTHONPATH=${OSA_PYTHON_HOME}/osa_sip exec ${OSA_PYTHON:-python3} -m osa_sip.cores.registry "$@"
