#!/bin/bash
#
# osa_news.sh - the news hot list's command line in C++ (cpp/bin/osa_news_hot) with its environment:
#
#   osa_news.sh hot [--hours N] [--json] [--refilter [--apply]]   the news hot list (refilter: dry run without --apply)
#   osa_news.sh facts [--symbols A,B] [--max N] [--rate R] [--workers N] [--max-minutes M] [--fresh-hours H]
#                     [--gainer-days N] [--float-fill 0|1] [--profile-max-age-hours H]
#                                                                  the nightly facts cache (cron 02:40): the SIP gainers
#                                                                  of the last N sessions first (10), the float fill from
#                                                                  the Finviz profile table (12/08/2026); then the
#                                                                  crowdfunding cache (see below)
#   osa_news.sh calibrate [--days 90] [--min-n 20] [--json]        the rating calibration (cron 03:10)
#   osa_news.sh calendar [fetch|set|show ...]                     the economic + earnings calendar (C++:
#                                                                  automate/osa_news_calendar.sh; fetch by default)
#
# The operator commands (cpp/osa_news_hot/news_ops.h, the same options and outputs as osa_public's osa_news cli):
#
#   osa_news.sh fetch SYM ... [--api A,B] [--no-store] [--limit N]  read the symbols through the news stack now
#   osa_news.sh show SYM [--days N] [--kinds news,filing,press_release,analyst,halt] [--limit N] [--json]
#   osa_news.sh feed [--since T | --hours H] [--symbols S,S] [--apis A,A] [--kinds K,K] [--cursor FILE] [--limit N]
#                                                                  read only: the news items as JSON lines, oldest
#                                                                  first; OCA and OOA read OSA's news with it (12/02/2026;
#                                                                  --cursor: the reader's own file, only what is new)
#   osa_news.sh email-rules [--filters FILE] [--only NAME,NAME] [--apply]
#                                                                  the email API's rules (senders, folder) compiled
#                                                                  from Thunderbird's Gmail message filters (12/02/2026)
#   osa_news.sh status [--json]                                    the database and the news manager
#   osa_news.sh apis [--init] [--json]                             the API stack (--init writes default settings files)
#   osa_news.sh check [--symbols AAPL,XRX] [--api A,B]             read-only: each usable API once, nothing stored
#   osa_news.sh rate "headline" [--summary TEXT]                   how the rating rules rate a headline
#   osa_news.sh keys                                               where each news key comes from (never a value)
#   osa_news.sh rebuild [--keep-days 90]                           the per-symbol indexes again from the day files
#   osa_news.sh archive [--keep-days 90] [--apply]                 gzip days older than keep_days (dry run without
#                                                                  --apply; cpp/bin/osa_news_archive, as the nightly
#                                                                  automate/osa_log_rotate.sh rotate)
#   osa_news.sh learn [--day D | --from D --to D] [--data-out DIR] [--offline] [--rollup-only] [--queue DAY] [--csv DIR]
#                                                                  the runner-learning job (cpp/bin/osa_news_learn)
#
# fetch, check and keys load the Finviz token and the news keys from the encrypted secrets (automate/osa_keys.sh
# finviz news) in their own subshell; a key the database does not have stays unset and that API is skipped.
#
# Yahoo-style reads: cpp/bin/osa_market_reader (Alpaca + Finviz), python/osa_yahoo (yfinance) the backup. The crowdfunding cache (SEC EDGAR) is refreshed by
# cpp/bin/osa_crowdfunding in its own subshell with the news keys (OSA_NO_CROWDFUNDING=1 skips it).
#
# NOTICE: Rules based automation from public market data. It is not financial advice.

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
source ${OSA_REPO}/bash/env/set_vars.sh > /dev/null
export OSA_DATA=${OSA_DATA:-${OSAdata}}
if [ "$1" == "calendar" ]; then
    # the calendar branch's input (osa_public `osa_news.sh calendar`): cpp/bin/osa_news_calendar with the news keys
    shift
    exec ${OSA_REPO}/automate/osa_news_calendar.sh "${@:-fetch}"
fi
if [ "$1" == "archive" ]; then
    # osa_public `osa_news.sh archive [--keep-days N] [--apply]`: the store's archive step (its lock, a dry run by default)
    shift
    ABIN=${OSA_REPO}/cpp/bin/osa_news_archive
    if [ ! -x "${ABIN}" ]; then
        echo "ERROR - ${ABIN} is not built (cmake -S cpp -B cpp/build && cmake --build cpp/build --target osa_news_archive)"
        exit 1
    fi
    exec "${ABIN}" "$@"
fi
BIN=${OSA_REPO}/cpp/bin/osa_news_hot
if [ ! -x "${BIN}" ]; then
    echo "ERROR - ${BIN} is not built (cmake -S cpp -B cpp/build && cmake --build cpp/build --target osa_news_hot)"
    exit 1
fi
case "$1" in
    hot|calibrate|show|feed|email-rules|status|apis|rate|rebuild)
        exec "${BIN}" "$@"
        ;;
    fetch|check|keys)
        ( [ -f ${OSA_REPO}/automate/osa_keys.sh ] && source ${OSA_REPO}/automate/osa_keys.sh finviz news
          exec "${BIN}" "$@" )
        exit $?
        ;;
    learn)
        # the learning job alone, as osa_public's osa_news.sh learn (the nightly run with its lock and the learning
        # database ingest is automate/osa_news_learn.sh); the Alpaca bar keys from the encrypted secrets
        shift
        ( [ -f ${OSA_REPO}/automate/osa_keys.sh ] && source ${OSA_REPO}/automate/osa_keys.sh news
          exec ${OSA_REPO}/cpp/bin/osa_news_learn "$@" )
        exit $?
        ;;
    facts)
        "${BIN}" "$@"
        RC=$?
        # the crowdfunding refresh (SEC EDGAR): C++ (cpp/bin/osa_crowdfunding), with the news keys (OSA_SEC_USER_AGENT)
        if [ -z "${OSA_NO_CROWDFUNDING}" ] && [ -f ${OSA_REPO}/automate/osa_keys.sh ]; then
            ( source ${OSA_REPO}/automate/osa_keys.sh news
              exec timeout -k 30 30m nice -n 19 ${OSA_REPO}/cpp/bin/osa_crowdfunding refresh --data "${OSA_DATA}" ) || \
                echo "crowdfunding: refresh failed (the cache is unchanged)"
        fi
        exit ${RC}
        ;;
    *)
        echo "usage: osa_news.sh hot [--hours N] [--json] [--refilter [--apply]] | facts [...] | calibrate [--days N] [--json] | calendar [fetch|set|show ...]"
        echo "       osa_news.sh fetch SYM .. [--api A,B] [--no-store] | show SYM [--days N] [--json] | feed [...] | status | apis [--init]"
        echo "       osa_news.sh check [--symbols S,S] [--api A,B] | rate \"headline\" | keys | rebuild | archive [--apply] | learn [...]"
        exit 64
        ;;
esac
