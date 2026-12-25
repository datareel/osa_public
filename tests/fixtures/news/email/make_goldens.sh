#!/bin/sh
# SPDX-License-Identifier: GPL-3.0-or-later
# Writes expected.json for python/tests/test_news_email.py: what the reference engine's e-mail source made of each message
# here (cases.json: the message, its mailbox and the poll's clock), through its seen.json entry.
#   NEWS_ENGINE_CPP=/path/to/engine/cpp sh make_goldens.sh
# NEWS_ENGINE_CPP is the reference engine's C++ folder, already built (src/ and build/ with its libraries). The
# engine has no command that polls a recorded mailbox at a fixed clock, so the script compiles
# make_goldens_harness.cpp against the engine's own news library in a fresh temporary folder (nothing is built or
# written in the engine's folder) and runs it there; the harness's exit code is kept in the script's.
set -u
: "${NEWS_ENGINE_CPP:?set NEWS_ENGINE_CPP to the reference engine C++ folder (built)}"
here=$(cd "$(dirname "$0")" && pwd)
tmp=$(mktemp -d "${TMPDIR:-/tmp}/news_email_goldens.XXXXXX")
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
mkdir -p "$tmp/run"
HOME="$tmp/home" OSA_PROD_DATA="$tmp/prod_root" "$tmp/harness" "$here" "$tmp/run" > "$tmp/expected.json"
rc=$?
[ $rc -eq 0 ] || { echo "the harness exited $rc"; exit $rc; }
cp "$tmp/expected.json" "$here/expected.json"
echo "expected.json: $(grep -c '"file"' "$here/expected.json") cases"
