#!/bin/sh
# SPDX-License-Identifier: GPL-3.0-or-later
# Writes this folder's files again for python/tests/test_news_contract.py with the reference engine's own functions: the
# store lines (id, rating, tags and line format), the bus lines, the wake file, the halts alert file and watch.json
# (see make_goldens_harness.cpp). The lines' contents (invented companies, tickers and headlines) are this folder's;
# their bytes are the engine's.
#   NEWS_ENGINE_CPP=/path/to/engine/cpp sh make_goldens.sh
# NEWS_ENGINE_CPP is the reference engine's C++ folder, already built (src/ and build/ with its libraries). The
# engine has no command that writes these files from given values, so the script compiles the harness against the
# engine's own news library in a fresh temporary folder (nothing is built or written in the engine's folder) and
# runs it there; the harness's exit code is kept in the script's.
set -u
: "${NEWS_ENGINE_CPP:?set NEWS_ENGINE_CPP to the reference engine C++ folder (built)}"
here=$(cd "$(dirname "$0")" && pwd)
tmp=$(mktemp -d "${TMPDIR:-/tmp}/news_contract_goldens.XXXXXX")
trap 'rm -rf "$tmp"' EXIT
E="$NEWS_ENGINE_CPP"
B="$E/build"
inc=""
for d in src/data/news src/data/calendar src/settings src/core src/calendar 3plibs/third_party src/data src/manager; do
  inc="$inc -I$E/$d"
done
c++ -O2 -std=c++17 -ffp-contract=off $inc -o "$tmp/harness" "$here/make_goldens_harness.cpp" \
  "$B/libosa_lib_news.a" "$B/libosa_lib_settings.a" "$B/libosa_lib_providers.a" "$B/libosa_lib_alerts.a" "$B/libosa_lib_core.a" \
  -lpcre2-8 -lexpat -lcurl "$B/datareel/libdatareel.a" -lssl -lcrypto -lz || exit 1
mkdir -p "$tmp/out"
HOME="$tmp/home" "$tmp/harness" "$here" "$tmp/out"
rc=$?
[ $rc -eq 0 ] || { echo "the harness exited $rc"; exit $rc; }
for f in store_lines.jsonl bus_lines.jsonl wake.json halts_alert.json watch.json; do
  cmp -s "$tmp/out/$f" "$here/$f" || echo "changed: $f"
  cp "$tmp/out/$f" "$here/$f"
done
echo "done"
