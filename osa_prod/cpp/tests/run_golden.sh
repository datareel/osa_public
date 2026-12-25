#!/bin/bash
# SPDX-License-Identifier: GPL-3.0-or-later
# run_golden.sh REPO BIN_DIR BUILD_DIR FIXTURE: the engine against one of the Python code base's synthetic fixtures.
# The fixture folder (tests/fixtures/FIXTURE) and its make_goldens.sh are copied into a fresh temporary folder, the
# script is run there with this build's programs as the reference engine, and the copy must equal the tree's
# fixture byte for byte (its expected files, and any inputs the script writes again). So the engine built here
# writes exactly the files both code bases are tested against. Nothing in the repository is written.
set -u
repo=$(cd "${1:?usage: run_golden.sh REPO BIN_DIR BUILD_DIR FIXTURE}" && pwd)
bin=$(cd "${2:?}" && pwd)
build=$(cd "${3:?}" && pwd)
fx=${4:?}
tmp=$(mktemp -d "${TMPDIR:-/tmp}/osa_golden.XXXXXX")
trap 'rm -rf "$tmp"' EXIT
export TMPDIR="$tmp/t" LC_ALL=C
mkdir -p "$TMPDIR" "$tmp/repo/tests"
# a repository view: everything linked read-only, the fixtures copied (the scripts write into their own folder)
for e in "$repo"/* ; do
  n=$(basename "$e")
  [ "$n" = tests ] || [ "$n" = build ] || ln -s "$e" "$tmp/repo/$n"
done
cp -r "$repo/tests/fixtures" "$tmp/repo/tests/fixtures"
find "$tmp/repo/tests/fixtures" -name __pycache__ -prune -exec rm -rf {} +
# the engine's C++ folder as the harness scripts expect it (src/, 3plibs/, build/ with the libraries)
mkdir -p "$tmp/engine"
ln -s "$repo/osa_prod/cpp/src" "$tmp/engine/src"; ln -s "$repo/osa_prod/cpp/3plibs" "$tmp/engine/3plibs"; ln -s "$build" "$tmp/engine/build"
export HOLD_ENGINE="$bin/osa_services" LISTS_ENGINE="$bin/osa_services" MARKET_ENGINE="$bin/osa_services" SIP_ENGINE="$bin/osa_services" \
       GATHER_ENGINE="$bin/osa_services" NEWS_ENGINE="$bin/osa_services" STORE_ENGINE="$bin/osa_market" \
       MARKET_SRC="$repo/osa_prod/cpp/src/data/market/sources" NEWS_ENGINE_CPP="$tmp/engine" \
       REPLAY_ENGINE="$repo/osa_prod/automate/osa_replay_archive.sh" OSA_ENGINE="$bin/osa" HOME="$tmp/home"
mkdir -p "$HOME"
copy="$tmp/repo/tests/fixtures/$fx"
[ -f "$copy/make_goldens.sh" ] || { echo "no make_goldens.sh in tests/fixtures/$fx"; exit 2; }
sh "$copy/make_goldens.sh" > "$tmp/log" 2>&1
rc=$?
find "$copy" -name __pycache__ -prune -exec rm -rf {} +
if [ $rc -ne 0 ]; then echo "make_goldens.sh exited $rc"; tail -20 "$tmp/log"; exit 1; fi
norm() {   # timing fields the tests already ignore (news/hot's seconds; the gainers files' write time "at",
            # which tests/test_sip_plan.py hands back to the run as its clock)
  case "$fx:$1" in
    news/hot:*) sed -E 's/"seconds": ?[0-9.e+-]+/"seconds": 0/g' ;;
    sip_synth:expected/gainers/*) sed -E 's/^\{"at": "[^"]*"/{"at": ""/' ;;
    *) cat ;;
  esac
}
bad=0
while IFS= read -r f; do
  a="$repo/tests/fixtures/$fx/$f"; b="$copy/$f"
  if [ ! -e "$a" ]; then echo "new file the tree lacks: $f"; bad=1; continue; fi
  cmp -s "$a" "$b" || { [ "$(norm "$f" < "$a")" = "$(norm "$f" < "$b")" ] || { echo "differs: $f"; diff "$a" "$b" | head -10; bad=1; }; }
done < <(cd "$copy" && find . -type f | sed 's|^\./||' | sort)
while IFS= read -r f; do
  [ -e "$copy/$f" ] || { echo "missing from the engine's run: $f"; bad=1; }
done < <(cd "$repo/tests/fixtures/$fx" && find . -type f -not -path '*/__pycache__/*' | sed 's|^\./||' | sort)
[ $bad -eq 0 ] && echo "ok $fx: the engine writes the fixture's files byte for byte"
exit $bad
