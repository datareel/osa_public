#!/bin/bash
#
# osa_sip_regression_manager.sh - a regression model's process manager (C++, cpp/bin/osa_sip_regression_manager), one
# per model: fits on its schedule (automate/osa_sip_regression.sh fit), the node placement and the peer check. Its
# lock, heartbeat and state are $OSAvar/osa_regression_manager/<model> (the same files as osa_public's manager).
#
#   osa_sip_regression_manager.sh --model sip|sip_trader ensure        (cron, every minute)
#   osa_sip_regression_manager.sh --model sip|sip_trader start|stop|status [--json]|reload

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
export OSA_DATA=${OSAdata}
for a in "$@"; do
    case "${a}" in
        --core|--core=*) echo "ERROR - osa_prod runs the production core only (dev cores: osa_public)"; exit 64 ;;
    esac
done
unset OSA_CORE OSA_CORE_MAIN_DATA
BIN=${OSA_REPO}/cpp/bin/osa_sip_regression_manager
if [ ! -x "${BIN}" ]; then
    echo "ERROR - ${BIN} is not built (cmake --build cpp/build --target osa_sip_regression_manager)"
    exit 1
fi
exec "${BIN}" "$@"
