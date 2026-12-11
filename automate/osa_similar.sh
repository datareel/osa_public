#!/bin/bash
#
# osa_similar.sh: similar past setups from the learning database (python/osa_sip/osa_sip/similar.py,
# docs/automation/osa_similar.md). Read only: it reads the nightly exports ($OSAdata/db/learning/export), the loss
# labels and lessons ($OSAdata/journal/losses/annotations.jsonl) and the SIP run inputs; it writes nothing.
#
#   osa_similar.sh --ticker NSPR --day 2026-11-12 --time 16:08          the ticker's decision at that minute
#   osa_similar.sh --day 2026-11-13 --session post --price 0.9 --rsi 85 --toxicity 55 ...   a feature vector
#   osa_similar.sh --label dilution_offering [--days 10]                  the setups with that label
#   options: --days N (default 5) -k N (default 8) --summary --same-day --all-decisions
#            --exports DIR --annotations FILE --history DIR
#   features: --session --price --vs_vwap_pct --rsi --from_high_pct --day_change_pct --toxicity --market_cap
#             --float_pct --news_rating --news_age_min --spy_vs_vwap_pct --spy_day_pct
#
# Exit codes: 0 done, 2 bad options.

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
case "$1" in
    -h|--help) sed -n '2,/^# Exit codes/s/^# \{0,1\}//p' "$0"; exit 0 ;;
esac
_keep_data=${OSAdata:-${OSA_DATA}}
if [ -f ${OSA_PUBLIC_REPO}/bash/env/set_vars.sh ]; then
    source ${OSA_PUBLIC_REPO}/bash/env/set_vars.sh > /dev/null
fi
if [ -n "${_keep_data}" ]; then          # a data root given by the caller (a core, a test) wins
    export OSAdata=${_keep_data} OSA_DATA=${_keep_data}
fi
PYTHONPATH=${OSA_PUBLIC_REPO}/python/osa_sip exec nice -n 19 ${OSA_PYTHON:-python3} -m osa_sip.similar "$@"
