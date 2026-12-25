#!/bin/bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Build the C++ engine (osa_prod/cpp) into osa_prod/cpp/build (git-ignored); the programs land in osa_prod/cpp/bin.
# nice -n 10, -j4.
#   automate/osa_build.sh            configure (first time), build, and run ctest when the tests are built
#   automate/osa_build.sh --no-test  build only
# Put osa_prod/cpp/bin on PATH for the job manager: etc/jobs.json names the programs (osa, osa_services) without a folder.
set -euo pipefail
repo="$(cd "$(dirname "$0")/.." && pwd)"
build="$repo/cpp/build"      # $repo is osa_prod/
[ -f "$build/CMakeCache.txt" ] || cmake -S "$repo/cpp" -B "$build" -DCMAKE_BUILD_TYPE=Release >/dev/null
nice -n 10 cmake --build "$build" -j4
[ "${1:-}" = "--no-test" ] && exit 0
if grep -q '^OSA_BUILD_TESTS:BOOL=ON' "$build/CMakeCache.txt"; then
  nice -n 10 ctest --test-dir "$build" --output-on-failure -j4
else
  echo "osa_build: built without tests (OSA_BUILD_TESTS is OFF: cpp/tests is not in this tree)"
fi
