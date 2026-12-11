#!/bin/bash
#
# osa_news_learn.sh: the nightly news learning (11/20/2026: the C++ port of osa_public's osa_news_learn.sh; the owner:
# "All prod is on CPP", "there is no more osa_public"). For the last trading day before today: cpp/bin/osa_news_learn
# (runners, signals, misses, false alarms, closed-market priors, trends, phrases -> $OSA_DATA/learn), then the learning
# database (cpp/bin/osa_learn_ingest --once -> $OSAvar/osa_learn) that the osa_learn window reads. The priors feed the
# hot list's run probability. Read-only on the news store; one run at a time (a run already going: this one exits 0).
#
#   osa_news_learn.sh                     the last trading day before today
#   osa_news_learn.sh --day 2026-10-30    one day
#   osa_news_learn.sh --from 2026-10-19 --to 2026-10-30    a range
#   osa_news_learn.sh --dry-run [...]     print what would run, run nothing
#   osa_news_learn.sh --rollup-only --queue 2026-11-02    rank the closed-market items waiting for that open
#                                         (<out>/priors/queue_<day>.json); --csv DIR also exports the records as CSV
#
# Cron: 30 4 * * tue-sat. Alpaca minute bars (APCA keys) from the encrypted secrets (automate/osa_keys.sh news).
# Logs: ${OSAlogs}/osa_news_learn_<stamp>.log.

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
if [ ! -f ${OSA_REPO}/bash/env/set_vars.sh ]; then
    echo "ERROR - Missing ENV cfg file: ${OSA_REPO}/bash/env/set_vars.sh"
    exit 1
fi
source ${OSA_REPO}/bash/env/set_vars.sh > /dev/null
export OSA_DATA=${OSA_DATA:-${OSAdata}}
VAR=${OSAvar:-${OSA_DATA}/var}

DRY=0
ARGS=()
for a in "$@"; do
    if [ "$a" == "--dry-run" ]; then DRY=1; else ARGS+=("$a"); fi
done
[ ${#ARGS[@]} -eq 0 ] && ARGS=(--last)

STAMP=$(date +%Y%m%d_%H%M%S)
LOGFILE=${OSAlogs}/osa_news_learn_${STAMP}.log
if [ ${DRY} -eq 1 ]; then
    echo "DRY RUN - would run: ${OSA_REPO}/cpp/bin/osa_news_learn ${ARGS[*]}"
    echo "DRY RUN - then: ${OSA_REPO}/cpp/bin/osa_learn_ingest --once --var ${VAR}"
    echo "DRY RUN - log: ${LOGFILE}"
    exit 0
fi

mkdir -p ${VAR}
exec 9> ${VAR}/osa_news_learn.lock
if ! flock -n 9; then
    echo "osa_news_learn: another run holds ${VAR}/osa_news_learn.lock; nothing to do"
    exit 0
fi
. ${OSA_REPO}/automate/osa_keys.sh news > /dev/null 2>&1

START=$(date +%s)
echo "Starting the OSA news learning (${ARGS[*]}) at $(date +"%m/%d/%Y %I:%M:%S %p %Z")" | tee ${LOGFILE}
nice -n 10 ${OSA_REPO}/cpp/bin/osa_news_learn "${ARGS[@]}" 2>&1 | tee -a ${LOGFILE}
RC=${PIPESTATUS[0]}
if [ ${RC} -ne 0 ]; then
    echo "ERROR - the learn job exited ${RC}; the learning database is left as it was" | tee -a ${LOGFILE}
    exit ${RC}
fi
${OSA_REPO}/cpp/bin/osa_learn_ingest --once --var ${VAR} 2>&1 | tee -a ${LOGFILE}
RC=${PIPESTATUS[0]}
if [ ${RC} -ne 0 ]; then
    echo "ERROR - osa_learn_ingest exited ${RC}" | tee -a ${LOGFILE}
    exit ${RC}
fi
echo "Finished the OSA news learning in $(( $(date +%s) - START )) s" | tee -a ${LOGFILE}
date +%s > ${VAR}/.osa_news_learn_last.tmp && mv -f ${VAR}/.osa_news_learn_last.tmp ${VAR}/osa_news_learn_last.txt
exit 0
