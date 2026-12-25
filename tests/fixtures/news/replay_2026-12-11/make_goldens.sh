#!/bin/sh
# SPDX-License-Identifier: GPL-3.0-or-later
# Writes expected/ for python/tests/test_news.py (Replay): the store day files the reference engine's
# `news replay --recorded DIR --enable all` wrote from this folder's synthetic recorded answers (index.jsonl and
# bodies/, invented tickers and headlines, each answer applied at its recorded time) and company_tickers.json.
#   NEWS_ENGINE=/path/to/osa_services sh make_goldens.sh
# NEWS_ENGINE is the reference engine's already-built data program, run read-only (never built here). Every folder it
# sees is a fresh temporary folder. A non-zero exit code of the engine stops the script with that code.
set -u
: "${NEWS_ENGINE:?set NEWS_ENGINE to the reference engine data program}"
here=$(cd "$(dirname "$0")" && pwd)
tmp=$(mktemp -d "${TMPDIR:-/tmp}/news_replay_goldens.XXXXXX")
trap 'rm -rf "$tmp"' EXIT
export OSA_PROD_DATA="$tmp/prod_root" HOME="$tmp/home"
unset OSA_DATA OSA_OOA_DATA
mkdir -p "$OSA_PROD_DATA/news/sec" "$HOME"
cp "$here/company_tickers.json" "$OSA_PROD_DATA/news/sec/company_tickers.json"
"$NEWS_ENGINE" news replay --recorded "$here" --enable all > "$tmp/summary.txt" 2> "$tmp/err.txt"
rc=$?
[ $rc -eq 0 ] || { echo "the engine exited $rc"; cat "$tmp/err.txt"; exit $rc; }
echo "engine: $(cat "$tmp/summary.txt")"
rm -rf "$here/expected"
mkdir -p "$here/expected"
cp "$OSA_PROD_DATA"/news/items/*.jsonl "$here/expected/"
echo "expected/: $(ls "$here/expected" | wc -l) day files"
