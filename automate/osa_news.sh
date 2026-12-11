#!/bin/bash
#
# OSA news reader and news database from the command line (python/osa_news/osa_news/cli.py):
#
#   osa_news.sh fetch SYM ... [--api A,B] [--no-store]   read symbols through the news stack now
#   osa_news.sh show SYM [--days N] [--kinds news,filing,press_release,analyst,halt] [--json]
#   osa_news.sh status [--json]                          the database and the news manager
#   osa_news.sh feed [--since T | --hours H] [--symbols S,S] [--apis A,A] [--kinds K,K] [--cursor FILE] [--limit N]
#                                                        read only: the news items as JSON lines, oldest first; OCA
#                                                        and OOA read OSA's news with it (12/02/2026; --cursor: the
#                                                        reader's own file, only what is new)
#   osa_news.sh email-rules [--filters FILE] [--only NAME,NAME] [--apply]
#                                                        the email API's rules (senders, folder) compiled from
#                                                        Thunderbird's Gmail message filters (12/02/2026); --apply
#                                                        writes the shared news/email/api_settings.json only when
#                                                        DEV owns the mailbox (docs/automation/osa_news_email.md)
#   osa_news.sh apis [--init]                            the API stack (--init writes default settings files)
#   osa_news.sh check [--symbols AAPL,XRX] [--api A,B]   read-only: each usable API once, nothing stored
#                                                        (the email API: EXAMINE only, nothing marked read or moved)
#   osa_news.sh hot [--hours N] [--json]                 the news hot list
#   osa_news.sh rate "headline" [--summary TEXT]         how the rating rules rate a headline
#   osa_news.sh facts [--symbols A,B]                    the nightly facts cache for the hot items' instant check
#                                                        (progress shown, saved every 100, a rerun resumes), then
#                                                        the crowdfunding cache (osa_sip/crowdfunding.py, SEC EDGAR)
#   osa_news.sh calibrate [--days 90] [--json]           how often each rating / rule was right about the price move
#                                                        (news/calibration/calibration.json + report.txt)
#   osa_news.sh keys [--import [--apply]]                where each key comes from (never a value); --import
#                                                        copies the old plain dev key file into the encrypted store
#   osa_news.sh learn --day D | --from D1 --to D2 [--data-out DIR] [--offline] [--rollup-only]
#                                                        the runner-learning job (read-only on $OSA_DATA; writes
#                                                        <out>/runners, priors, phrases, trends.json; out =
#                                                        --data-out, else $OSA_LEARN_OUT, else $OSA_DATA/learn)
#   osa_news.sh rebuild                                  rebuild the per-symbol indexes from the day files
#   osa_news.sh archive [--apply]                        gzip days older than 90 (dry run without --apply)
#   osa_news.sh calendar [--dry-run] [fetch [--days N] [--sources LIST] | set NAME DAY ... | show DAY]
#                                                        the economic + earnings calendar (python -m osa_news.calendar,
#                                                        as PROD osa_news_calendar.sh): fetch is the default; one
#                                                        fetch at a time (${OSAvar}/osa_news_calendar.lock: a fetch
#                                                        already going makes this one exit 0, set waits 120 s);
#                                                        --dry-run prints what would run and runs nothing
#
# Keys: the encrypted secrets database only (drsecrets.sh group news, loaded here; a plaintext key file is refused,
# 12/10/2026: automate/osa_key_files_migrate.sh moves it); never pass a key on the command line.
# The Finviz Elite token comes from the secrets database (osa_keys.sh finviz news below), never a plain-text file.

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
export OSA_DATA=${OSA_DATA:-${OSAdata}}
if [ "$1" == "facts" ]; then
    # The nightly facts cache (Finviz token + news keys), then the crowdfunding cache (python/osa_sip/osa_sip/
    # crowdfunding.py: SEC EDGAR Reg CF / Reg A+ filings of the recent SIP names; its User-Agent comes only from
    # OSA_SEC_USER_AGENT, the news keys, in its own subshell; missing = the cache is left as it is). Each step in its
    # own subshell: one failing never stops the other. OSA_NO_CROWDFUNDING=1 skips the second.
    ( source ${OSA_PUBLIC_REPO}/automate/osa_keys.sh finviz news
      exec ${OSA_PYTHON:-python3} ${OSA_PYTHON_HOME}/osa_news/osa_news_cli.py "$@" )
    _facts_rc=$?
    if [ -z "${OSA_NO_CROWDFUNDING}" ]; then
        ( source ${OSA_PUBLIC_REPO}/automate/osa_keys.sh news
          cd ${OSA_PYTHON_HOME}/osa_sip || exit 1
          exec timeout -k 30 30m nice -n 19 ${OSA_PYTHON:-python3} -m osa_sip.crowdfunding refresh --data "${OSA_DATA}" ) || \
            echo "crowdfunding: refresh failed (the cache is unchanged)"
    fi
    exit ${_facts_rc}
fi
case "$1" in
    calendar)
        # The economic + earnings calendar (python/osa_news/osa_news/calendar), as PROD automate/osa_news_calendar.sh:
        # the same subcommands, --dry-run, and one fetch at a time (the lock below). FINNHUB_API_KEY (and FRED_API_KEY
        # when the database has it) from the secrets database only, into this job's environment (fetch / set; show
        # reads the files only). OSA_NEWS_CALENDAR_NO_KEYS=1 skips the keys.
        shift
        _cal_dry=0
        _cal_args=()
        for _cal_a in "$@"; do
            if [ "${_cal_a}" == "--dry-run" ]; then _cal_dry=1; else _cal_args+=("${_cal_a}"); fi
        done
        [ ${#_cal_args[@]} -eq 0 ] && _cal_args=(fetch)
        _cal_cmd=${_cal_args[0]}
        case "${_cal_cmd}" in
            fetch|set|show) ;;
            *)
                echo "usage: osa_news.sh calendar [--dry-run] [fetch [--days N] [--sources LIST] | set NAME DAY ... | show DAY]"
                exit 64
                ;;
        esac
        if [ ${_cal_dry} -eq 1 ]; then
            echo "DRY RUN - would run: ${OSA_PYTHON:-python3} -m osa_news.calendar ${_cal_args[*]}"
            echo "DRY RUN - writes: ${OSAdb:-${OSA_DATA}/db}/news/calendar (keys from osa_keys.sh news for fetch / set)"
            exit 0
        fi
        cd ${OSA_PYTHON_HOME}/osa_news || exit 1
        if [ "${_cal_cmd}" == "show" ]; then
            exec ${OSA_PYTHON:-python3} -m osa_news.calendar "${_cal_args[@]}"
        fi
        _cal_var=${OSAvar:-${OSA_DATA}/var}
        mkdir -p ${_cal_var}
        exec 9> ${_cal_var}/osa_news_calendar.lock
        if ! flock -n 9; then
            if [ "${_cal_cmd}" == "fetch" ]; then
                echo "osa_news_calendar: another run holds ${_cal_var}/osa_news_calendar.lock; nothing to do"
                exit 0
            fi
            flock -w 120 9 || { echo "ERROR - ${_cal_var}/osa_news_calendar.lock is held; try again"; exit 1; }
        fi
        if [ -z "${OSA_NEWS_CALENDAR_NO_KEYS}" ]; then
            source ${OSA_PUBLIC_REPO}/automate/osa_keys.sh news
        fi
        exec ${OSA_PYTHON:-python3} -m osa_news.calendar "${_cal_args[@]}"
        ;;
    fetch|check|keys|learn)
        # The Finviz token and the news API keys from the encrypted secrets database (automate/osa_keys.sh; no
        # plain-text file: a key the database does not have stays unset and that API is skipped)
        source ${OSA_PUBLIC_REPO}/automate/osa_keys.sh finviz news
        ;;
esac

exec ${OSA_PYTHON:-python3} ${OSA_PYTHON_HOME}/osa_news/osa_news_cli.py "$@"
