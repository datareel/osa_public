#!/bin/bash
#
# run_osa_depth_tests.sh - the book narrative collector in C++ (cpp/osa_trader/depth.h, cpp/bin/depth_parity) against
# outputs recorded from osa_public's broker/depth.py (the development Python, DepthCollector with a scripted broker)
# on the same scripts (automate/tests/depth/<name>.json -> <name>.expected.jsonl): every step's narrative buckets,
# the due held names, the levels asked next (the "depth not more than N" cap memory) and the call counts.
#   walls     a hand-made story: a wall that holds, one filled by prints (real), one pulled as the market came
#             (spoof), one walked away twice, one flickering, a SELL side, a later hour
#   fuzz1-5   random books, walls, prints, refusals (cap / other / rate limited ticks / skipped reads), day changes,
#             levels 20 / 10 / 1, no ticks (Alpaca trades only)
# No broker, no network, no file written. Plus the trader wiring (no Webull book read with book_narrative off).
#
#   run_osa_depth_tests.sh
# Needs cpp/bin/depth_parity built (cmake --build cpp/build --target depth_parity). Exit 0 all equal, 1 a difference.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$(cd "${HERE}/../.." && pwd)
BIN=${OSA_DEPTH_BIN:-${REPO}/cpp/bin/depth_parity}
FIX=${HERE}/depth
[ -x "${BIN}" ] || { echo "FAIL no ${BIN}: build cpp first (cmake --build cpp/build --target depth_parity)"; exit 1; }
W=$(mktemp -d /tmp/osa_depth_test.XXXXXX)
trap 'rm -rf "${W}"' EXIT
pass=0; fail=0
for f in "${FIX}"/*.json; do
    n=$(basename "${f}" .json)
    if ! "${BIN}" "${f}" > "${W}/${n}.out" 2> "${W}/${n}.err"; then
        echo "FAIL ${n}: depth_parity failed"; tail -3 "${W}/${n}.err"; fail=$((fail + 1)); continue
    fi
    if cmp -s "${W}/${n}.out" "${FIX}/${n}.expected.jsonl"; then
        steps=$(wc -l < "${W}/${n}.out")
        l2=$(grep -c '"book":"level2"' "${W}/${n}.out")
        sp=$(grep -c '"spoof_seen":"yes"' "${W}/${n}.out")
        echo "ok   ${n}: equal (${steps} steps, ${l2} level 2 narratives, ${sp} with a spoof seen)"; pass=$((pass + 1))
    else
        echo "FAIL ${n}: differs"
        diff "${W}/${n}.out" "${FIX}/${n}.expected.jsonl" | head -4 | cut -c1-400
        fail=$((fail + 1))
    fi
done
# the trader: book_narrative off by default, no collector made when it is off (no Webull book read)
if grep -q '"book_narrative": false' "${REPO}/cpp/osa_trader/settings_defaults.h" &&
   grep -q 'if(!book_narrative_on()) return J::object();' "${REPO}/cpp/osa_trader/trader_place.inc" &&
   grep -q 'if(!book_narrative_on()) return;' "${REPO}/cpp/osa_trader/trader_place.inc"; then
    echo "ok   trader: book_narrative defaults off; no book read while it is off (narrative and held samples)"; pass=$((pass + 1))
else
    echo "FAIL trader: book_narrative is not off by default or reads the book while off"; fail=$((fail + 1))
fi
echo "depth narrative parity: ${pass} ok, ${fail} failed"
[ ${fail} = 0 ]
