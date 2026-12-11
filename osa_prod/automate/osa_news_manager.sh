#!/bin/bash
#
# osa_news_manager.sh - the OSA news manager in C++ (cpp/bin/osa_news_manager): every news API polled on its cadence
# into the news database, the Alpaca news stream, the C++ hot list worker (cpp/bin/osa_news_hot worker), the news
# object database writer (cpp/bin/osa_news_db --follow) and the realtime database writer (osa_ingest --follow: osa_prod's
# build since 11/19/2026; OSA_INGEST_BIN overrides).
#
#   osa_news_manager.sh start [--foreground] | ensure | stop [--wait S] | status [--json] | reload | run [--api A] |
#                       pause | resume | drain
#
# Cron: @reboot and every minute `ensure`. The Finviz token and the news API keys come from the encrypted secrets
# database (osa_keys.sh finviz news) into this process's environment only. Yahoo's news runs through
# (no Python: the Yahoo news API was removed 11/20).
#
# NOTICE: Rules based automation from public market data. It is not financial advice.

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
# 11/19/2026 (the owner: "switch all database once complete"): osa_ingest is osa_prod's own build (moved from osa_public,
# the gxrepl ship log dropped; its replication is the gxObjRepl root db/objrepl/realtime). Rollback: OSA_INGEST_BIN=
# ${OSA_PUBLIC_REPO}/cpp/bin/osa_ingest in the cron line, then osa_news_manager.sh stop (cron ensure restarts it)
export OSA_INGEST_BIN=${OSA_INGEST_BIN:-${OSA_REPO}/cpp/bin/osa_ingest}
source ${OSA_REPO}/bash/env/set_vars.sh > /dev/null
# the data flags (osa_data_flags.sh): who downloads the primary data
source ${OSA_REPO}/automate/osa_data_flags.sh
case " $* " in *" start "*|*" ensure "*) osa_data_gate osa_news_manager download || exit 0 ;; esac
export OSA_DATA=${OSAdata}
BIN=${OSA_REPO}/cpp/bin/osa_news_manager
if [ ! -x "${BIN}" ]; then
    echo "ERROR - ${BIN} is not built (cmake -S cpp -B cpp/build && cmake --build cpp/build --target osa_news_manager osa_news_hot osa_news_db)"
    exit 1
fi
case "$1" in
    start|ensure)
        source ${OSA_REPO}/automate/osa_keys.sh finviz news
        ;;
esac
exec "${BIN}" "$@"
