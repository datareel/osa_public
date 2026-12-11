#!/bin/bash
#
# Builds the cpp/bin programs the Python test suite runs (python/osa_sip/tests/cpp_built.py: osa_sip_run and the
# monitor GUIs) into THIS clone's own cpp/build and cpp/bin, so review / install runs test a built tree:
#
#   automate/tests/build_cpp_for_tests.sh [extra cmake targets ...]
#
# nice 19 / ionice -c3, -j2, and waits while the 1-minute load is over 12 (the workstation load rule).
# It refuses the live tree (~/git/osa_public, or OSA_LIVE_TREE): a build there would overwrite running binaries.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

set -u
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
ROOT=$(cd "${HERE}/../.." && pwd -P)
LIVE=$(cd "${OSA_LIVE_TREE:-${HOME}/git/osa_public}" 2>/dev/null && pwd -P)
if [ -n "${LIVE}" ] && [ "${ROOT}" = "${LIVE}" ]; then
    echo "ERROR - ${ROOT} is the live tree: build a scratch clone instead" >&2
    exit 2
fi

TARGETS="osa_sip_run osa_trader_flow osa_trades osa_manual_trade osa_regression osa_confidence osa_validation
         osa_news osa_learn osa_sip osa_cockpit $*"
MAXLOAD=${OSA_BUILD_MAXLOAD:-12}
waitload() { while awk -v m="${MAXLOAD}" '{exit !($1 > m)}' /proc/loadavg; do sleep 30; done; }
run() { nice -n 19 ionice -c3 "$@"; }

cd "${ROOT}/cpp" || exit 1
waitload
mkdir -p build
run cmake -S . -B build -DCMAKE_BUILD_TYPE=Release > build/build_cpp_for_tests.cmake.log 2>&1 \
    || { echo "ERROR - cmake configure failed: see cpp/build/build_cpp_for_tests.cmake.log" >&2; exit 1; }
FAILED=""
for t in ${TARGETS}; do
    waitload
    if run cmake --build build --target "${t}" -j2 > /dev/null; then
        echo "BUILT ${t}"
    else
        echo "FAILED ${t}" >&2
        FAILED="${FAILED} ${t}"
    fi
done
[ -z "${FAILED}" ] || { echo "ERROR - not built:${FAILED}" >&2; exit 1; }
echo "INFO - cpp/bin built in ${ROOT}/cpp/bin"
