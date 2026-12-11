#!/bin/bash
#
# osa_news_calendar.sh: the news database's calendar branch input in C++ (cpp/bin/osa_news_calendar; the port of
# osa_public's `osa_news.sh calendar`, python/osa_news/osa_news/calendar). FOMC meetings (federalreserve.gov), BEA and
# Census release schedules, BLS's schedule saved by a person into ${OSAdb}/news/calendar/inputs/ (bls.ics or a
# release page such as cpi.htm: bls.gov refuses automated clients), Finnhub's earnings and economic calendars and
# FRED's release dates and actuals -> ${OSAdb}/news/calendar/<day>/calendar.jsonl, which cpp/bin/osa_news_db reads into
# the calendar branch (CalendarDay / CalendarEntry objects).
#
#   osa_news_calendar.sh                       fetch (the default): every source, 30 days back and ahead
#   osa_news_calendar.sh fetch [--days N] [--sources fomc,bea,census,bls_file,finnhub,finnhub_economic,fred]
#   osa_news_calendar.sh set NAME DAY (--moved-to DAY [HH:MM] | --postponed | --cancelled | --actual X | --clear)
#                                             [--symbol S] [--kind K] [--note TEXT]   a person's override (wins)
#   osa_news_calendar.sh show DAY              one day's entries
#   osa_news_calendar.sh --dry-run [...]       print what would run, run nothing
#
# Keys: FINNHUB_API_KEY and FRED_API_KEY from the encrypted secrets database (automate/osa_keys.sh news) into this
# job's environment only (never an argv, a file or a log); a key the database does not have skips that source.
# One fetch at a time (${OSAvar}/osa_news_calendar.lock: a fetch already going makes this one exit 0).
#
# Cron (documented, not installed; replaces the commented osa_public line of the OSA block), node gated:
#   45 5,12,18 * * *  ${DRTRADE_GATE:-<osa_prod>/automate/drtrade_node_gate.sh} osa_news.sh || exit 0; <osa_prod>/automate/osa_news_calendar.sh fetch &> <osa_data>/logs/osa_news_calendar_cron.log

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
BIN=${OSA_REPO}/cpp/bin/osa_news_calendar

DRY=0
ARGS=()
for a in "$@"; do
    if [ "$a" == "--dry-run" ]; then DRY=1; else ARGS+=("$a"); fi
done
[ ${#ARGS[@]} -eq 0 ] && ARGS=(fetch)
CMD=${ARGS[0]}
case "${CMD}" in
    fetch|set|show) ;;
    *)
        echo "usage: osa_news_calendar.sh [--dry-run] [fetch [--days N] [--sources LIST] | set NAME DAY ... | show DAY]"
        exit 64
        ;;
esac
if [ ${DRY} -eq 1 ]; then
    echo "DRY RUN - would run: ${BIN} ${ARGS[*]}"
    echo "DRY RUN - writes: ${OSAdb:-${OSA_DATA}/db}/news/calendar (keys from osa_keys.sh news for fetch / set)"
    exit 0
fi
if [ ! -x "${BIN}" ]; then
    echo "ERROR - ${BIN} is not built (cmake -S cpp -B cpp/build && cmake --build cpp/build --target osa_news_calendar)"
    exit 1
fi
if [ "${CMD}" == "show" ]; then
    exec "${BIN}" "${ARGS[@]}"
fi
mkdir -p ${VAR}
exec 9> ${VAR}/osa_news_calendar.lock
if ! flock -n 9; then
    if [ "${CMD}" == "fetch" ]; then
        echo "osa_news_calendar: another run holds ${VAR}/osa_news_calendar.lock; nothing to do"
        exit 0
    fi
    flock -w 120 9 || { echo "ERROR - ${VAR}/osa_news_calendar.lock is held; try again"; exit 1; }
fi
if [ -f ${OSA_REPO}/automate/osa_keys.sh ] && [ -z "${OSA_NEWS_CALENDAR_NO_KEYS}" ]; then
    . ${OSA_REPO}/automate/osa_keys.sh news > /dev/null 2>&1
    export FINNHUB_API_KEY FRED_API_KEY
fi
exec "${BIN}" "${ARGS[@]}"
