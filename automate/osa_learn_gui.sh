#!/bin/bash
#
# OSA News Learning (Tk): what ran, what the news stack caught and missed, the catalysts, the phrases and the
# bars sources behind it, from the learn job's records (the JSONL master copy, osa_news.learn.db). The DEV port of
# production's C++ osa_learn, with the same --dump text. Read only.
#
#   osa_learn_gui.sh [--data DIR] [--learn DIR] [--days N] [--day YYYY-MM-DD] [--dump] [--smoke]
#
# NOTICE: Rules based automation from public market data. It is not financial advice.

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
exec ${OSA_LEARN_PYTHON:-python3} ${OSA_PYTHON_HOME}/osa_sip/osa_learn_app.py "$@"
