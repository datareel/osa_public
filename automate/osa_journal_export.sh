#!/bin/bash
#
# osa_journal_export.sh: the journal of a day as a Word file (python/osa_sip/osa_sip/journal_export.py; the cockpit's
# "Export journal..." button and the OSA Journal app run it). Read only on the trading data; internal (news inside).
#
#   osa_journal_export.sh --day YYYY-MM-DD [--core NAME|all|public] [--out DIR]
#
# --core: all (default), public / production (the main paper and night accounts) or a core's name; --out: the folder
# (default DEV's $OSA_DEV_DATA/journal/exports, ~/osa_public_data/journal/exports; a folder outside $OSA_DEV_DATA is
# refused, 12/04/2026). Writes journal_<day>_<core>.docx. The last stdout line is
# "OUTPUT <absolute path>"; exit 0 written, 2 no trades that day, 1 an error (stderr).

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
    echo "ERROR - Missing ENV cfg file: ${OSA_PUBLIC_REPO}/bash/env/set_vars.sh" >&2
    exit 1
fi
source ${OSA_PUBLIC_REPO}/bash/env/set_vars.sh > /dev/null
export OSA_DATA=${OSAdata}
cd ${OSA_PUBLIC_REPO}/python/osa_sip || exit 1
exec ${OSA_PYTHON:-python3} -m osa_sip.journal export "$@"
