#!/bin/bash
#
# osa_data_flags.sh - who downloads the primary data and who writes which osa_data folder (design rule 2026-11-18: "data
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
#   flags/data_feeds         paid | free: the market data feeds (osa_prod cpp/osa_fetch/data_feeds.h; DEV:
#                            python/get_market_data/market_reader.py and ticker_reader.py; OSA_DATA_FEEDS
#                            overrides it). paid (also: no file, another word) = Alpaca SIP +
#                            Finviz Elite first, yfinance the backup; free = yfinance first, no Finviz Elite; the
#                            backup in free mode: the market bars Alpaca's free IEX feed, the per-ticker reads SEC
#                            EDGAR balance / income only (no IEX bars: their volumes would move the TAM scores).
#                            The flags README.txt line:
#                              data_feeds    paid | free (first non-comment word; missing = paid): the market data feeds
# A file holds repo names (osa_prod, osa_public); lines starting with # are comments. No flag file =
# allowed (logged as "no flag"). A repo not named: the job does not run (exit 0, logged). Editing a flag is a setting:
# it applies to the next job start, nothing restarts.
# When the flags say go, osa_public (DEV) also asks osa_proc (automate/osa_proc.sh ask JOB: the production SIP manager
# answers from flags/jobs, flags/node_role, flags/dev_databases, the running PROD jobs and the load rule): WAIT or
# DENY = the job does not run (exit 0, logged). OSA_PROC_ASK=off skips the question, OSA_PROC_WAIT its wait (15 s).
#
#   source ${OSA_PUBLIC_REPO}/automate/osa_data_flags.sh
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
            # one repo only (design rule 11/18: the downloads are expensive, either DEV or PROD downloads): the first name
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
    # DEV asks the production SIP manager (osa_proc ask: the node role, flags/jobs classes download / heavy /
    # dbwrite, flags/dev_databases, the same job running in PROD, the load rule); OSA_PROC_ASK=off skips it (tests)
    if [ "${RES}" == "go" ] && [ "${WHO}" == "osa_public" ] && [ "${OSA_PROC_ASK:-on}" != "off" ]; then
        local ANS RC
        ANS=$("${OSA_PROC_TOOL:-$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/osa_proc.sh}" ask "${JOB}" --repo osa_public \
              --wait "${OSA_PROC_WAIT:-15}" 2> /dev/null)
        RC=$?
        if [ ${RC} -ne 0 ]; then
            RES="skipped"
            WHY="osa_proc: $(printf '%s\n' "${ANS}" | grep -m1 -E '^  (DENY|WAIT):' | sed 's/^  //')"
            [ "${WHY}" == "osa_proc: " ] && WHY="osa_proc ask exit ${RC}: $(printf '%s' "${ANS}" | head -1)"
        fi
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

# osa_flag_names_repo FOLDER: 0 when flags/writers/FOLDER exists and names this repo (no flag file = no)
function osa_flag_names_repo {
    local f
    f="$(osa_flags_dir)/writers/$1"
    [ -f "${f}" ] && [[ " $(_osa_flag_names "${f}") " == *" $(osa_repo_name) "* ]]
}

# osa_dev_trading_gate JOB READ_ONLY - the trading wrappers of this repo (osa_trader.sh, osa_manual_trade_gui.sh,
# osa_steps/manual_flatten.sh), sourced after osa_core_env.sh. A dev core (OSA_CORE names a core other than main and
# OSA_DATA is its own root, not the main root) trades in its own root: go, its own keys (osa_keys.sh plan). On the
# production core every command but a read-only one (READ_ONLY=1) writes the main root's trading/ folder, so it needs
# osa_data_gate JOB write trading (return 1 = do not run; the trader manager's children, OSA_NODE_GATED=1, skip the
# osa_proc question: the manager asked at its start). The production Webull keys: OSA_DEV_WEBULL_KEYS=1 only when
# flags/writers/trading names this repo, else 0 (and the wrapper loads no webull group).
function osa_dev_trading_gate {
    local JOB=$1 RO=${2:-0} ASK MAIN
    OSA_DEV_WEBULL_KEYS=1
    if [ -n "${OSA_CORE}" ] && [ "${OSA_CORE}" != "main" ] && [ -n "${OSA_CORE_MAIN_DATA}" ] && [ -n "${OSA_DATA}" ]; then
        MAIN=$(realpath -m "${OSA_CORE_MAIN_DATA}")
        [ "$(realpath -m "${OSA_DATA}")" != "${MAIN}" ] && return 0
    fi
    if [ "${RO}" != "1" ]; then
        ASK=${OSA_PROC_ASK:-on}
        [ "${OSA_NODE_GATED:-0}" == "1" ] && ASK=off
        OSA_PROC_ASK=${ASK} osa_data_gate "${JOB}" write trading || { OSA_DEV_WEBULL_KEYS=0; return 1; }
    fi
    if ! osa_flag_names_repo trading; then
        OSA_DEV_WEBULL_KEYS=0
        echo "INFO - ${JOB}: no Webull keys loaded by $(osa_repo_name): $(osa_flags_dir)/writers/trading does not name it"
    fi
    return 0
}

# osa_replicate_list: the production databases the replication may ship (flags/replicate, one folder a line relative
# to the main root), each printed as an absolute path. Dev is never replicated (design rule 11/18): a line naming a candidate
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
