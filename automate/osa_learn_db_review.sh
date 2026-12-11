#!/bin/bash
#
# osa_learn_db_review.sh: the learning object database's nightly 20:00 review (cpp/bin/osa_learn_db, README in
# cpp/osa_learn_db). For one day (default today, ET) it rebuilds the day's objects from the trader ledgers, the
# journal (refusals / missed / scorecard / loss reviews), the SIP archived lists, the osa_market minute bars and the
# news ids; runs --check, a round trip (export, import into scratch, export again: byte-identical) and writes the
# day's text export to $OSAdata/db/learning/export/YYYY/MM/DD.txt (written once; a changed day gets DD.vN.txt; never
# deleted). Reads only; never places or changes an order. Cron (commented in osa_models_prod2.crontab until the owner's OK):
#   0 20 * * mon-fri  ... osa_learn_db_review.sh
#   osa_learn_db_review.sh [DAY] [--dry-run]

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
DAY=$(date +%Y-%m-%d)
DRY=0
for a in "$@"; do
    case "$a" in
        --dry-run) DRY=1 ;;
        20[0-9][0-9]-[0-9][0-9]-[0-9][0-9]) DAY=$a ;;
        *) echo "usage: $0 [YYYY-MM-DD] [--dry-run]"; exit 2 ;;
    esac
done
CMD=(nice -n 19 ionice -c3 ${OSA_PUBLIC_REPO}/cpp/bin/osa_learn_db --review ${DAY} --data ${OSAdata} --market ${OSAvar}/osa_market
     --out ${OSAvar}/osa_learn_db/oodb --exports ${OSAdata}/db/learning/export)
if [ ${DRY} -eq 1 ]; then
    echo "DRY RUN: ${CMD[*]}"
    exit 0
fi
exec "${CMD[@]}"
