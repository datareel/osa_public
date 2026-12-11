#!/bin/bash
#
# osa_journal_export.sh: the journal of a day as a Word file, or its trade packets (cpp/bin/osa_journal export|packet,
# cpp/osa_ops/journal_export.h; osa_public's journal_export.py twin: the same files and options). Read only on the
# trading data; internal (news inside): never under a web upload tree.
#
#   osa_journal_export.sh --day YYYY-MM-DD [--core NAME|all|public] [--out DIR]
#   osa_journal_export.sh packet --day YYYY-MM-DD [--core NAME|all] [--losses] [--trade ID] [--out DIR]
#
# --core: all (default), public / production (the main paper and night accounts) or a core's name; --out: the folder
# (default $OSAdata/journal/exports, packets $OSAdata/journal/packets). Writes journal_<day>_<core>.docx, or
# packets/<day>/<core>_<ticker>_<HHMM>.json + .md. The last stdout line is "OUTPUT <absolute path>"; exit 0 written,
# 2 no trades that day, 1 an error (stderr), 2 a bad option.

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
case "$1" in
    -h|--help) sed -n '3,/^# 2 no trades/s/^# \{0,1\}//p' "$0"; exit 0 ;;
esac
if [ ! -f ${OSA_REPO}/bash/env/set_vars.sh ]; then
    echo "ERROR - Missing ENV cfg file: ${OSA_REPO}/bash/env/set_vars.sh" >&2
    exit 1
fi
source ${OSA_REPO}/bash/env/set_vars.sh > /dev/null
export OSA_DATA=${OSAdata}
WHAT=export
if [ "$1" == "packet" ] || [ "$1" == "export" ]; then
    WHAT=$1
    shift
fi
# the packets' minute bars (Alpaca SIP market data key); the Word export needs no key
[ "${WHAT}" == "packet" ] && [ -f ${OSA_REPO}/automate/osa_market_keys.sh ] && source ${OSA_REPO}/automate/osa_market_keys.sh
BIN=${OSA_REPO}/cpp/bin/osa_journal
if [ ! -x "${BIN}" ]; then
    echo "ERROR - ${BIN} is not built (cmake --build cpp/build --target osa_journal)" >&2
    exit 1
fi
exec "${BIN}" "${WHAT}" "$@"
