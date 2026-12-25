#!/bin/sh
# SPDX-License-Identifier: GPL-3.0-or-later
# Writes expected/ for python/tests/test_news_feed.py: the reference engine's `news feed` run on this folder's synthetic
# store (items/), with the same cases as the test, the clock fixed at 2026-12-13 23:00Z.
#   NEWS_ENGINE=/path/to/osa_services sh make_goldens.sh
# NEWS_ENGINE is the reference engine's already-built data program, run read-only (never built here). Every folder it
# sees is a fresh temporary folder; each case's exit code is the engine's own.
set -u
: "${NEWS_ENGINE:?set NEWS_ENGINE to the reference engine data program}"
here=$(cd "$(dirname "$0")" && pwd)
tmp=$(mktemp -d "${TMPDIR:-/tmp}/news_feed_goldens.XXXXXX")
trap 'rm -rf "$tmp"' EXIT
export OSA_PROD_DATA="$tmp/prod_root" HOME="$tmp/home" OSA_NEWS_FAKE_NOW=1797202800
unset OSA_DATA OSA_OOA_DATA
mkdir -p "$OSA_PROD_DATA/news/items" "$HOME" "$tmp/out"
cp "$here"/items/*.jsonl "$OSA_PROD_DATA/news/items/"
out="$tmp/out"
day_file() { echo "$OSA_PROD_DATA/news/items/$1.jsonl"; }
one() {   # one NAME ARGS...
  name=$1
  shift
  "$NEWS_ENGINE" news feed "$@" > "$out/$name.out" 2> "$out/$name.err"
  echo $? > "$out/$name.rc"
}
cursor_copy() {   # the cursor without its inode numbers and its first update stamp
  sed -E 's/"ino": [0-9]+/"ino": 0/g; s/"updated": "[^"]*"/"updated": "-"/' "$1" > "$2"
}
one default
one hours48 --hours 48
one hours_frac --hours=30.5
one symbols --symbols "glmq,DLBQ, mrqz" --hours 72
one since_iso --since 2026-12-12T00:00:00Z
one since_offset --since 2026-12-12T09:30:00-05:00 --kinds news,filing --limit 5
one since_epoch --since 1797120000 --apis finnhub,alpaca
one kinds_halt --kinds halt --hours 100
one limit --limit 3 --hours 100
one bad_option --bogus 1
one bad_hours --hours x
one bad_since --since yesterday
one positional --hours 5 extra
one missing_value --limit
c="$tmp/cursor_state.json"
one cursor1 --cursor "$c" --since 2026-12-13T00:00:00Z
cursor_copy "$c" "$out/cursor1.cursor"
tail -n 2 "$(day_file 2026-12-11)" >> "$(day_file 2026-12-13)"
printf '%s' '{"id":"torn","symbols":["DLBQ"],"time":"2026-12-13T22:59:00Z","title":"torn' >> "$(day_file 2026-12-13)"
one cursor2 --cursor "$c"
cursor_copy "$c" "$out/cursor2.cursor"
printf '%s\n' '","kind":"news"}' >> "$(day_file 2026-12-13)"
one cursor3 --cursor "$c" --symbols DLBQ
cursor_copy "$c" "$out/cursor3.cursor"
rm -rf "$here/expected"
mkdir -p "$here/expected"
cp "$out"/* "$here/expected/"
echo "expected/: $(ls "$here/expected" | wc -l) files"
