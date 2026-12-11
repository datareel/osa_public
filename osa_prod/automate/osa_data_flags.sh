#!/bin/bash
#
# osa_data_flags.sh - who downloads the primary data and who writes which osa_data folder (the owner 2026-11-18: "data
# flags to know who is updating the what data directory and who is doing the primary data download"). Sourced by the
# wrappers of the jobs that download vendor data or own a data folder; osa_public's wrappers read the same flags.
#
# The flags are in the main data root's flags/ folder ($OSA_CORE_MAIN_DATA or $OSAdata, ~/osa_data/flags):
#   flags/primary_download   the repo that runs the primary data download (Finviz screens, Alpaca bars and quotes,
#                            news feeds, asset names, ETF / premium lists): ONE repo name (the first counts),
#                            either osa_prod or osa_public: the downloads are expensive, never both
#   flags/writers/<folder>   the repos that may write that top-level osa_data folder (screeners, trading, news,
#                            journal, fam, ...): one or more names, or none
#   flags/data_updates.log   a line when a job's answer changes: time, repo, job, what, result, why
#   flags/data_feeds         paid | free: the market data feeds (cpp/osa_fetch/data_feeds.h, read by the C++ programs
#                            at their start; OSA_DATA_FEEDS overrides it). paid (also: no file, another word) = Alpaca
#                            SIP + Finviz Elite first, yfinance the backup; free = yfinance first, no Finviz Elite;
#                            its backup is Alpaca IEX for the market reader's bars and options, and SEC EDGAR balance /
#                            income only for the TAM / FAM ticker reader (no IEX bars there: their volumes would move
#                            the TAM scores). The flags README.txt line:
#                              data_feeds    paid | free (first non-comment word; missing = paid): the market data feeds
# A file holds repo names (osa_prod, osa_public); lines starting with # are comments. No flag file =
# allowed (logged as "no flag"). A repo not named: the job does not run (exit 0, logged). Editing a flag is a setting:
# it applies to the next job start, nothing restarts.
#
#   source ${OSA_REPO}/automate/osa_data_flags.sh
#   osa_data_gate JOB download            may this repo run the primary download?
#   osa_data_gate JOB write FOLDER ...    may this repo write these folders?
#   (returns 0 = go, 1 = not this repo's job; the reason on stdout)

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

function osa_flags_dir {
    echo "${OSA_FLAGS_DIR:-${OSA_CORE_MAIN_DATA:-${OSAdata:-${HOME}/osa_data}}/flags}"
}
function osa_repo_name {
    if [ -n "${OSA_DATA_UPDATER}" ]; then echo "${OSA_DATA_UPDATER}"; return; fi
    local R
    R=$(basename "$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)")
    case "${R}" in
        osa_prod*) echo osa_prod ;;
        osa_public*) echo osa_public ;;
        *) echo "${R}" ;;
    esac
}
function _osa_flag_names {     # the names in a flag file, one line of space-separated words
    grep -v '^#' "$1" 2> /dev/null | tr ',\t' '  ' | tr -s ' \n' ' '
}
function osa_data_gate {
    local JOB=$1 KIND=$2
    shift 2
    local DIR WHO RES="go" WHY="" f NAMES
    DIR=$(osa_flags_dir)
    WHO=$(osa_repo_name)
    if [ "${KIND}" == "download" ]; then
        f="${DIR}/primary_download"
        if [ -f "${f}" ]; then
            # one repo only (the owner 11/18: the downloads are expensive, either DEV or PROD downloads): the first name
            NAMES=$(_osa_flag_names "${f}")
            read -r NAMES _ <<< "${NAMES}"
            [ "${NAMES}" == "${WHO}" ] || { RES="skipped"; WHY="primary download is ${NAMES:-none} (${f})"; }
        else
            WHY="no flag"
        fi
    else
        for a in "$@"; do
            f="${DIR}/writers/${a}"
            if [ -f "${f}" ]; then
                NAMES=$(_osa_flag_names "${f}")
                if [[ " ${NAMES} " != *" ${WHO} "* ]]; then RES="skipped"; WHY="${a} is written by ${NAMES:-none} (${f})"; break; fi
            else
                WHY="${WHY:+${WHY}, }no flag for ${a}"
            fi
        done
    fi
    # logged when the answer for this repo and job changes (the managers' ensure lines ask every minute)
    local KEY="${DIR}/.state/${WHO}_${JOB}" NOW="${RES} ${WHY}"
    if mkdir -p "${DIR}/.state" 2> /dev/null && [ "$(cat "${KEY}" 2> /dev/null)" != "${NOW}" ]; then
        printf '%s\n' "${NOW}" > "${KEY}"
        printf '%s %s %s %s %s %s\n' "$(date '+%Y-%m-%dT%H:%M:%S')" "${WHO}" "${JOB}" "${KIND}${*:+:$*}" "${RES}" "${WHY}" \
            >> "${DIR}/data_updates.log"
    fi
    if [ "${RES}" != "go" ]; then
        echo "INFO - ${JOB}: not run by ${WHO}: ${WHY}"
        return 1
    fi
    return 0
}

# osa_replicate_list: the production databases the replication may ship (flags/replicate, one folder a line relative
# to the main root), each printed as an absolute path. Dev is never replicated (the owner 11/18): a line naming a candidate
# core (cores/...), a path outside the main root, a dev root (osa_public) or ".." is refused (a WARNING on stderr).
function osa_replicate_list {
    local DIR MAIN f line
    DIR=$(osa_flags_dir)
    MAIN=${OSA_CORE_MAIN_DATA:-${OSAdata:-${HOME}/osa_data}}
    f="${DIR}/replicate"
    [ -f "${f}" ] || return 0
    while IFS= read -r line; do
        line=$(echo "${line}" | sed 's/#.*//; s/^[[:space:]]*//; s/[[:space:]]*$//')
        [ -n "${line}" ] || continue
        case "${line}" in
            /*|*..*|cores|cores/*|*osa_public*|*dev*)
                echo "WARNING - flags/replicate: ${line} refused (dev and candidate databases are never replicated)" >&2
                continue ;;
        esac
        echo "${MAIN}/${line}"
    done < "${f}"
}
