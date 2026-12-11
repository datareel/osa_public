#!/bin/bash
#
# Run OSA TAM (Open Stock Analysis Technical Analysis Model) for every watch list, in C++ (osa_prod
# cpp/bin/osa_tam_report analyze and watchlists; osa_public's Python is the development version and the reference;
# no Python rollback since 11/19).
#
# 1. Reads the watch lists ${OSAprofiles}/*/watchlists/**/*.txt (archive folders are skipped).
#    In each file "# ..." comment lines and empty lines are ignored, the "# NAME:" line names the
#    watch list and a file with a "# PROC:NO" line is skipped entirely.
# 2. Runs osa_tam_report analyze (osa_tam_analyzer.py in osa_public) once for all the tickers. A ticker in more than one watch list is
#    analyzed once. The tickers of the run are kept in ${OSAtam_work}/ (var/osa_tam)/osa_tam_tickers_<stamp>.txt.
# 3. Writes one OSA TAM report per watch list to the reports folder of its profile:
#    ${OSAprofiles}/<profile>/reports/<watch list file name>.html (and .inc.html for PHP includes),
#    and an index.html (and index.inc.html) in each reports folder listing every watch list by name,
#    each a collapsible table of its tickers with buy and sell targets and dates.
# 4. Prints run time statistics (also in the run log) and adds one line per run to
#    ${OSAlogs}/osa_tam_runtimes.csv.
#
# Usage: osa_tam_watchlists.sh [-n|--dry-run] [-r|--reports-only] [-a|--analysis-only] [-x FILE]
#                              [-- analyzer options]
#   -n, --dry-run        list the watch lists and tickers, analyze nothing and write no reports
#   -r, --reports-only   skip the analysis and rewrite the reports from the last results
#   -a, --analysis-only  run the detailed analysis only, no per-list pages (step 3). run_osa_tam_model.sh
#                        writes the pages: they are the "Technical analysis" tab of each watch list on
#                        the site's profiles page, next to the swing trade and long hold plans
#                        (reports/tam, reports/fam under the profile)
#   -x, --extra FILE     also analyze the tickers in FILE (one or more per line, # comments), for
#                        example the swing trade and long hold top 10, so their cards link to the
#                        detailed report; they are in no watch list page. May be repeated
#   -- options           passed to osa_tam_analyzer.py, for example: -- --request-delay 3
#
# Exit codes: 0 done, 1 error, 2 done but some tickers or reports failed, 3 another run is busy

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

ORIG_ARGS=("$@")
DRY_RUN=0
REPORTS_ONLY=0
ANALYSIS_ONLY=0
EXTRA_FILES=()
ANALYZER_ARGS=()
while [ $# -gt 0 ]; do
    case "$1" in
        -n|--dry-run) DRY_RUN=1 ;;
        -r|--reports-only) REPORTS_ONLY=1 ;;
        -a|--analysis-only) ANALYSIS_ONLY=1 ;;
        -x|--extra)
            if [ -z "$2" ]; then echo "ERROR - $1 needs a file"; exit 1; fi
            EXTRA_FILES+=("$2"); shift ;;
        -h|--help) awk 'NR > 1 && /^#/ { sub(/^# ?/, ""); print; next } NR > 1 { exit }' "$0"; exit 0 ;;
        --) shift; ANALYZER_ARGS=("$@"); break ;;
        *) echo "ERROR - Unknown option: $1 (see --help)"; exit 1 ;;
    esac
    shift
done

# Get the BASH ENV when running from cron
if [ -f ${HOME}/.bashrc ]; then
    source ${HOME}/.bashrc
fi

# Set the timezone
if [ -z "${TZ}" ]; then
    export TZ="America/New_York"
fi

# Set the location to the open stock code repo
if [ -z "${OSA_REPO}" ]; then
    export OSA_REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
fi
# The reports are C++ only (cpp/bin/osa_tam_report); the raw Yahoo reads go through python/osa_yahoo/ticker_serve.py
# (yfinance). Nothing here reads the development repos.

if [ ! -f ${OSA_REPO}/bash/env/set_vars.sh ]; then
    echo "ERROR - Missing ENV cfg file: ${OSA_REPO}/bash/env/set_vars.sh"
    exit 1
fi

source ${OSA_REPO}/bash/env/set_vars.sh > /dev/null

# the C++ analyzer and watch list reports (cpp/osa_tam_report)
BIN=${OSA_TAM_REPORT_BIN:-${OSA_REPO}/cpp/bin/osa_tam_report}
if [ ! -x ${BIN} ]; then
    echo "ERROR - ${BIN} is not built (cmake -S cpp -B cpp/build && cmake --build cpp/build --target osa_tam_report)"
    exit 1
fi

# Run time: seconds since the epoch, with microseconds when bash has EPOCHREALTIME (bash 5)
now() {
    if [ -n "${EPOCHREALTIME}" ]; then echo "${EPOCHREALTIME/,/.}"; else date +%s; fi
}
# Seconds between two now() values, rounded to 0.1
secs() {
    awk -v a="$1" -v b="$2" 'BEGIN { printf "%.1f", b - a }'
}
# 192.4 -> "3m 12s"
hms() {
    awk -v t="$1" 'BEGIN { t = int(t + 0.5); h = int(t / 3600); m = int(t % 3600 / 60); s = t % 60;
        if (h) printf "%dh %02dm %02ds", h, m, s; else if (m) printf "%dm %02ds", m, s; else printf "%ds", s }'
}

T_START=$(now)
START_TEXT=$(date +"%m/%d/%Y %I:%M:%S %p %Z")
STAMP=$(date +%Y%m%d_%H%M%S)
WORKDIR=${OSAtam_work}          # var/osa_tam (proc/osa_tam before 2026-11-02n: set_vars.sh)
TICKERS_FILE=${WORKDIR}/osa_tam_tickers_${STAMP}.txt
mkdir -p ${WORKDIR} ${OSAlogs}

# Everything this script prints also goes to its own log file
if [ ${DRY_RUN} -eq 0 ]; then
    LOGFILE=${OSAlogs}/osa_tam_watchlists_${STAMP}.log
    exec > >(tee -a ${LOGFILE}) 2>&1
fi

echo "OSA TAM watch list run ${STAMP} (${START_TEXT})"

# Same rule as the analyzer: letters, digits and . - = ^, starting with a letter or digit
TICKER_RE='^[A-Z0-9][A-Z0-9.=^-]{0,19}$'

declare -A SEEN      # tickers already in the list
TICKERS=()           # every ticker to analyze, first seen first
WL_NAMES=()          # per processed watch list: name, report file and its tickers
WL_REPORTS=()
WL_TICKERS=()
WL_SKIPPED=0         # watch lists with # PROC:NO
WL_EMPTY=0           # watch lists without tickers
LISTED=0             # ticker entries in the processed watch lists, duplicates included
INVALID=0            # entries that are not ticker symbols

shopt -s nullglob
for WLDIR in ${OSAprofiles}/*/watchlists; do
    [ -d "${WLDIR}" ] || continue
    PROFILE_DIR=$(dirname "${WLDIR}")
    while IFS= read -r -d '' WLFILE; do
        REL=${WLFILE#${WLDIR}/}
        if grep -Eq '^[[:space:]]*#[[:space:]]*PROC:[[:space:]]*[Nn][Oo]([[:space:]]|$)' "${WLFILE}"; then
            echo "Skipping ${WLFILE} (# PROC:NO)"
            WL_SKIPPED=$((WL_SKIPPED + 1))
            continue
        fi

        NAME=$(tr -d '\r' < "${WLFILE}" | grep -E -m1 '^[[:space:]]*#[[:space:]]*NAME:' \
                   | sed -E 's/^[[:space:]]*#[[:space:]]*NAME:[[:space:]]*//; s/[[:space:]]+$//')
        if [ -z "${NAME}" ]; then
            NAME=$(basename "${REL}" .txt)
        fi
        NAME=${NAME//$'\t'/ }

        LIST=""
        COUNT=0
        # Drop comment lines and empty lines; a line may hold more than one ticker (spaces or commas)
        while IFS= read -r LINE; do
            LINE=${LINE%%#*}
            read -r -a WORDS <<< "${LINE//,/ }"
            for WORD in "${WORDS[@]}"; do
                T=${WORD^^}
                if [[ ! ${T} =~ ${TICKER_RE} ]]; then
                    echo "WARNING - ${WLFILE}: skipping invalid ticker '${WORD}'"
                    INVALID=$((INVALID + 1))
                    continue
                fi
                LISTED=$((LISTED + 1))
                case " ${LIST} " in *" ${T} "*) continue ;; esac
                LIST="${LIST:+${LIST} }${T}"
                COUNT=$((COUNT + 1))
                if [ -z "${SEEN[${T}]}" ]; then
                    SEEN[${T}]=1
                    TICKERS+=("${T}")
                fi
            done
        done < <(tr -d '\r' < "${WLFILE}" | grep -Ev '^[[:space:]]*(#|$)')

        if [ ${COUNT} -eq 0 ]; then
            echo "WARNING - ${WLFILE}: no tickers, no report"
            WL_EMPTY=$((WL_EMPTY + 1))
            continue
        fi
        REPORT_NAME=${REL%.txt}
        WL_NAMES+=("${NAME}")
        WL_REPORTS+=("${PROFILE_DIR}/reports/${REPORT_NAME//\//_}.html")
        WL_TICKERS+=("${LIST}")
        echo "Watch list \"${NAME}\" (${WLFILE}): ${COUNT} tickers"
    done < <(find "${WLDIR}" -type d -name archive -prune -o -type f -name '*.txt' -print0 | sort -z)
done

DUPLICATES=$((LISTED - ${#TICKERS[@]}))
WL_COUNT=${#TICKERS[@]}

# Extra tickers (-x): analyzed too, in no watch list page
EXTRA=0
for XFILE in "${EXTRA_FILES[@]}"; do
    if [ ! -f "${XFILE}" ]; then
        echo "WARNING - Extra ticker file ${XFILE} not found, skipped"
        continue
    fi
    while IFS= read -r LINE; do
        LINE=${LINE%%#*}
        read -r -a WORDS <<< "${LINE//,/ }"
        for WORD in "${WORDS[@]}"; do
            T=${WORD^^}
            [[ ${T} =~ ${TICKER_RE} ]] || continue
            if [ -z "${SEEN[${T}]}" ]; then
                SEEN[${T}]=1
                TICKERS+=("${T}")
                EXTRA=$((EXTRA + 1))
            fi
        done
    done < <(tr -d '\r' < "${XFILE}")
done

T_SCAN=$(now)
SCAN_SECS=$(secs ${T_START} ${T_SCAN})

if [ ${#TICKERS[@]} -eq 0 ]; then
    echo "ERROR - No tickers found in ${OSAprofiles}/*/watchlists${EXTRA_FILES[*]:+ or the extra ticker files}"
    exit 1
fi

echo "${WL_COUNT} unique tickers from ${#WL_NAMES[@]} watch lists (${DUPLICATES} duplicates skipped) and ${EXTRA} extra tickers, read in ${SCAN_SECS}s"

if [ ${DRY_RUN} -eq 1 ]; then
    echo "Tickers: ${TICKERS[*]}"
    for i in "${!WL_NAMES[@]}"; do
        echo "  ${WL_NAMES[$i]} -> ${WL_REPORTS[$i]}"
        echo "    ${WL_TICKERS[$i]}"
    done
    echo "Dry run: nothing analyzed, no reports written"
    exit 0
fi

ANALYSIS_SECS=0
REPORTS_SECS=0
ANALYZED_OK="-"
ANALYZED_FAILED="-"
FAILED_TICKERS=()
REPORTS_WRITTEN=0
INDEXES_WRITTEN=0
MODE=full
if [ ${REPORTS_ONLY} -eq 1 ] && [ ${ANALYSIS_ONLY} -eq 1 ]; then
    echo "ERROR - --reports-only and --analysis-only do not go together"
    exit 1
fi
if [ ${REPORTS_ONLY} -eq 1 ]; then
    MODE=reports-only
elif [ ${ANALYSIS_ONLY} -eq 1 ]; then
    MODE=analysis-only
fi

# Prints the run statistics, adds a line to osa_tam_runtimes.csv and exits with status $1
finish() {
    local STATUS=$1
    local T_END=$(now)
    local TOTAL_SECS=$(secs ${T_START} ${T_END})
    local PER_TICKER="-"
    if [ "${ANALYZED_OK}" != "-" ] && [ ${#TICKERS[@]} -gt 0 ]; then
        PER_TICKER=$(awk -v a="${ANALYSIS_SECS}" -v n="${#TICKERS[@]}" 'BEGIN { printf "%.1f", a / n }')
    fi
    echo ""
    echo "==== OSA TAM run statistics ===="
    echo "Run:              ${STAMP} (${MODE})"
    echo "Started:          ${START_TEXT}"
    echo "Finished:         $(date +"%m/%d/%Y %I:%M:%S %p %Z")"
    echo "Total run time:   $(hms ${TOTAL_SECS}) (${TOTAL_SECS}s)"
    echo "  Watch lists:    ${SCAN_SECS}s"
    if [ "${ANALYZED_OK}" != "-" ]; then
        echo "  Analysis:       $(hms ${ANALYSIS_SECS}) (${ANALYSIS_SECS}s, ${PER_TICKER}s per ticker)"
    fi
    echo "  Reports:        ${REPORTS_SECS}s"
    echo "Watch lists:      ${#WL_NAMES[@]} processed, ${WL_SKIPPED} skipped (# PROC:NO), ${WL_EMPTY} without tickers"
    echo "Tickers:          ${#TICKERS[@]} unique (${LISTED} listed, ${DUPLICATES} duplicates, ${INVALID} invalid entries)"
    if [ "${ANALYZED_OK}" != "-" ]; then
        echo "Analyzed:         ${ANALYZED_OK} ok, ${ANALYZED_FAILED} failed${FAILED_TICKERS[*]:+: ${FAILED_TICKERS[*]}}"
    fi
    echo "Reports:          ${REPORTS_WRITTEN} watch list reports, ${INDEXES_WRITTEN} index pages"
    echo "Exit status:      ${STATUS}"

    local CSV=${OSAlogs}/osa_tam_runtimes.csv
    if [ ! -s ${CSV} ]; then
        echo "Run,Start,Mode,Status,Total_Secs,Watchlist_Secs,Analysis_Secs,Reports_Secs,Secs_Per_Ticker,Watchlists,Skipped,Tickers,Duplicates,Invalid,Analyzed_OK,Analyzed_Failed,Reports,Indexes" > ${CSV}
    fi
    echo "${STAMP},$(date -d @${T_START%.*} +"%Y-%m-%d %H:%M:%S" 2>/dev/null || echo ${STAMP}),${MODE},${STATUS},${TOTAL_SECS},${SCAN_SECS},${ANALYSIS_SECS},${REPORTS_SECS},${PER_TICKER},${#WL_NAMES[@]},${WL_SKIPPED},${#TICKERS[@]},${DUPLICATES},${INVALID},${ANALYZED_OK},${ANALYZED_FAILED},${REPORTS_WRITTEN},${INDEXES_WRITTEN}" >> ${CSV}
    echo "Run times logged: ${CSV}"
    exit ${STATUS}
}

# The list of every ticker processed by this run (osa_tam_tickers.txt is the latest)
printf '%s\n' "${TICKERS[@]}" > ${TICKERS_FILE}
cp -p ${TICKERS_FILE} ${WORKDIR}/osa_tam_tickers.txt
echo "Ticker list: ${TICKERS_FILE}"

STATUS=0
RUN_INFO="Reports rewritten $(date +"%m/%d/%Y %I:%M %p %Z") from the last analysis."
if [ ${REPORTS_ONLY} -eq 0 ]; then
    echo "Running OSA TAM for ${#TICKERS[@]} tickers"
    MARKER=${WORKDIR}/.analysis_${STAMP}
    touch ${MARKER}
    T_ANALYSIS=$(now)
    ${BIN} analyze --tickers-file ${TICKERS_FILE} --data-dir ${OSAdata} "${ANALYZER_ARGS[@]}"
    RC=$?
    ANALYSIS_SECS=$(secs ${T_ANALYSIS} $(now))

    # A ticker worked when its report was written by this run
    ANALYZED_OK=0
    for T in "${TICKERS[@]}"; do
        D=${T//^/IDX_}
        if [ ${OSAall_stocks}/${D}/${D}.inc.html -nt ${MARKER} ]; then
            ANALYZED_OK=$((ANALYZED_OK + 1))
        else
            FAILED_TICKERS+=("${T}")
        fi
    done
    ANALYZED_FAILED=${#FAILED_TICKERS[@]}
    rm -f ${MARKER}
    echo "Analysis took $(hms ${ANALYSIS_SECS}): ${ANALYZED_OK} ok, ${ANALYZED_FAILED} failed"

    case ${RC} in
        0) ;;
        2) echo "WARNING - Some tickers failed, see ${OSAlogs}/osa_tam.log"; STATUS=2 ;;
        3) echo "ERROR - Another OSA TAM run is busy, try again later"; finish 3 ;;
        *) echo "ERROR - OSA TAM analyzer failed with exit code ${RC}"; finish 1 ;;
    esac
    RUN_INFO="Last run $(date +"%m/%d/%Y %I:%M %p %Z"): ${ANALYZED_OK} of ${#TICKERS[@]} tickers analyzed in $(hms ${ANALYSIS_SECS})"
    if [ ${ANALYZED_FAILED} -gt 0 ]; then
        RUN_INFO="${RUN_INFO}, failed: ${FAILED_TICKERS[*]}"
    fi
    RUN_INFO="${RUN_INFO}."
fi

if [ ${ANALYSIS_ONLY} -eq 1 ]; then
    echo "Analysis only: no watch list pages written"
    finish ${STATUS}
fi

# One line per watch list: report file, name and tickers; the reporter also writes each index.html
MANIFEST=${WORKDIR}/osa_tam_watchlists_${STAMP}.tsv
cat /dev/null > ${MANIFEST}
for i in "${!WL_NAMES[@]}"; do
    mkdir -p "$(dirname "${WL_REPORTS[$i]}")"
    printf '%s\t%s\t%s\n' "${WL_REPORTS[$i]}" "${WL_NAMES[$i]}" "${WL_TICKERS[$i]}" >> ${MANIFEST}
done

echo "Writing ${#WL_NAMES[@]} watch list reports and the index pages"
T_REPORTS=$(now)
REPORT_OUT=$(${BIN} watchlists --data-dir ${OSAdata} --manifest ${MANIFEST} --run-info "${RUN_INFO}")
RC=$?
REPORTS_SECS=$(secs ${T_REPORTS} $(now))
echo "${REPORT_OUT}"
REPORTS_WRITTEN=$(echo "${REPORT_OUT}" | grep -c '^report ')
INDEXES_WRITTEN=$(echo "${REPORT_OUT}" | grep -c '^index ')
if [ ${RC} -ne 0 ]; then
    echo "ERROR - Some watch list reports failed (exit code ${RC})"
    STATUS=2
fi
rm -f ${MANIFEST}

finish ${STATUS}
