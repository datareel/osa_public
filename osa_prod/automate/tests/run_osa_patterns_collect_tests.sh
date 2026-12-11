#!/bin/bash
#
# run_osa_patterns_collect_tests.sh - parity gate of cpp/bin/osa_patterns_collect against osa_public's
# `osa_patterns.py collect` (the development version) on one day, in a scratch patterns root:
#   run_osa_patterns_collect_tests.sh [DAY|recorded] [WORK] [--fresh] [--tickers A,B]
# Default (no DAY, or 'recorded'): the recorded day under automate/tests/patterns_collect (2026-11-20, made-up
# tickers SYNC..SYNJ: their archived lists, 1 minute candles, daily bars in daily.json read through
# OSA_PATTERN_DAILY_FILE, the catalog; make_fixture.py remakes it). No keys, no network, the same answer every day.
# With a DAY: that day of the live archive ($OSA_DATA), as before. Both sides read a frozen copy of the day's archived
# SIP lists (WORK/data: production runs move the files between archive/ and archive/history/ all day, which changes
# the order the tickers are found in) and write only to WORK/{py,cpp}.
# A live DAY starts from a copy of the day's cached 1 minute candles (no minute download; daily bars are fetched,
# back to back); it needs a weekday with cached candles (the old default, yesterday, failed every Sunday and Monday:
# no candles, no output on either side). --fresh: both start empty and download the minute bars (the cache CSVs are
# compared too).
# Compared byte for byte: detections, outcomes and session candles (.jsonl), the baseline (decompressed).
# The Finviz screens are compared on fixture CSVs (--finviz-dir), never the live export.
# A live DAY needs the Alpaca market data key (automate/osa_market_keys.sh). Exit 0 all equal, 1 a difference.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

DAY=${1:-recorded}
WORK=${2:-$(mktemp -d /tmp/osa_patterns_test.XXXXXX)}
shift $(( $# < 2 ? $# : 2 ))
FRESH=0; EXTRA=()
while [ $# -gt 0 ]; do
    case "$1" in
        --fresh) FRESH=1 ;;
        --tickers) EXTRA=(--only-tickers --tickers "$2"); shift ;;
    esac
    shift
done
export OSA_ALERT_MAIL_CMD=/bin/true OSA_ALERT_PUSH_CMD=/bin/true OSA_ALERT_DISABLE=1   # a test never alerts the owner
export TZ=America/New_York OSA_DATA=${OSA_DATA:-$HOME/osa_data}
OSA_REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
OSA_PUBLIC=${OSA_PUBLIC_REPO:-$HOME/git/osa_public}
mkdir -p ${WORK}/py ${WORK}/cpp ${WORK}/data/screeners/sip/reports/archive/history
if [ "${DAY}" = "recorded" ]; then
    FIX=${OSA_REPO}/automate/tests/patterns_collect
    DAY=2026-11-20
    [ ${FRESH} -eq 0 ] || { echo "FAIL - --fresh downloads: give a live DAY"; exit 1; }
    LIVE=${FIX}
    cp ${FIX}/lists/*.csv ${WORK}/data/screeners/sip/reports/archive/history/
    export OSA_PATTERN_DAILY_FILE=${FIX}/daily.json
    unset APCA_API_KEY_ID APCA_API_SECRET_KEY
else
    source ${OSA_REPO}/automate/osa_market_keys.sh 2> /dev/null
    LIVE=${OSA_DATA}/patterns
    STAMP=${DAY//-/}
    cp ${OSA_DATA}/screeners/sip/reports/archive/*${STAMP}*.csv ${WORK}/data/screeners/sip/reports/archive/ 2> /dev/null
    cp ${OSA_DATA}/screeners/sip/reports/archive/history/*${STAMP}*.csv ${WORK}/data/screeners/sip/reports/archive/history/ 2> /dev/null
    ls ${LIVE}/candles/${DAY}/*.csv.gz > /dev/null 2>&1 || [ ${FRESH} -eq 1 ] || { echo "FAIL - no cached candles for ${DAY} (a weekday with a collect, or --fresh)"; exit 1; }
fi
export OSA_DATA=${WORK}/data
for s in py cpp; do
    cp ${LIVE}/catalog.jsonl ${WORK}/${s}/
    if [ ${FRESH} -eq 0 ]; then
        mkdir -p ${WORK}/${s}/candles/${DAY}
        cp ${LIVE}/candles/${DAY}/*.csv.gz ${WORK}/${s}/candles/${DAY}/
    fi
done
echo "C++ ..."
OSA_PATTERNS_DIR=${WORK}/cpp nice -n 10 ${OSA_REPO}/cpp/bin/osa_patterns_collect --from ${DAY} "${EXTRA[@]}" 2>&1 | grep -v '^INFO' | tail -3
echo "Python ..."
( cd ${OSA_PUBLIC}/python/osa_sip && OSA_PATTERNS_DIR=${WORK}/py nice -n 10 python3 osa_patterns.py collect --from ${DAY} "${EXTRA[@]}" 2>&1 | tail -3 )
RC=0
for k in detections outcomes candles; do
    if [ ! -s ${WORK}/py/${k}/${DAY}.jsonl ] || [ ! -s ${WORK}/cpp/${k}/${DAY}.jsonl ]; then echo "FAIL ${k} (no output on a side)"; RC=1
    elif cmp -s ${WORK}/py/${k}/${DAY}.jsonl ${WORK}/cpp/${k}/${DAY}.jsonl; then echo "PASS ${k} ($(wc -l < ${WORK}/py/${k}/${DAY}.jsonl) lines)"
    else echo "FAIL ${k}"; RC=1; fi
done
if [ ! -s ${WORK}/py/baseline/${DAY}.jsonl.gz ] || [ ! -s ${WORK}/cpp/baseline/${DAY}.jsonl.gz ]; then echo "FAIL baseline (no output on a side)"; RC=1
elif cmp -s <(zcat ${WORK}/py/baseline/${DAY}.jsonl.gz) <(zcat ${WORK}/cpp/baseline/${DAY}.jsonl.gz); then echo "PASS baseline ($(zcat ${WORK}/py/baseline/${DAY}.jsonl.gz | wc -l) lines)"
else echo "FAIL baseline"; RC=1; fi
if [ ${FRESH} -eq 1 ]; then
    n=0
    for f in ${WORK}/py/candles/${DAY}/*.csv.gz; do
        cmp -s <(zcat $f) <(zcat ${WORK}/cpp/candles/${DAY}/$(basename $f)) || n=$((n+1))
    done
    [ $n -eq 0 ] && echo "PASS minute cache CSVs ($(ls ${WORK}/py/candles/${DAY} | wc -l))" || { echo "FAIL ${n} minute cache CSVs differ"; RC=1; }
fi
echo "work folder: ${WORK}"
exit ${RC}
