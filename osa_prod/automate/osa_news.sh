#!/bin/bash
# SPDX-License-Identifier: GPL-3.0-or-later
# osa_news.sh: the OSA news program other projects run by path in the OSA repo (OTT `ott news` / scans, OOA
# automate/ooa_osa_news.sh). osa_prod keeps the one command they use, with the old OSA's options and output
# (docs/news_service.md "osa_news.sh feed"):
#
#   osa_news.sh feed [--since T | --hours H] [--symbols S,S] [--apis A,A] [--kinds K,K] [--cursor FILE] [--limit N]
#       read only: the news items as JSON lines (the store's bytes), oldest first; --cursor FILE (the reader's own
#       file): only what is new since the last run
#
# It reads osa_prod's news store, $OSA_PROD_DATA/news/items/<day>.jsonl ($OSA_PROD_DATA, else ~/osa_prod_data: the readers run it
# without osa_prod's environment). the old OSA's other osa_news.sh commands (hot, facts, calibrate, calendar, fetch, show,
# status, ...) are operator commands of dropped or ported parts; osa_prod's are `osa_services news ...`.
#
# NOTICE: Rules based automation from public market data. It is not financial advice.

if [ -z "${TZ}" ]; then
    export TZ="America/New_York"
fi
repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
export OSA_PROD_DATA="${OSA_PROD_DATA:-${HOME}/osa_prod_data}"
BIN="${repo}/cpp/bin/osa_services"
case "$1" in
    feed)
        if [ ! -x "${BIN}" ]; then
            echo "ERROR - ${repo}/cpp/bin/osa_services is not built (automate/osa_build.sh)"
            exit 1
        fi
        shift
        exec "${BIN}" news feed "$@"
        ;;
    *)
        echo "usage: osa_news.sh feed [--since T | --hours H] [--symbols S,S] [--apis A,A] [--kinds K,K] [--cursor FILE] [--limit N]"
        echo "       (osa_prod: the other news commands are osa_services news ...; docs/news_service.md)"
        exit 64
        ;;
esac
