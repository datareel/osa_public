#!/bin/bash
# The by_symbol index cap (news_store.h index_max_symbols, 12/04/2026): an item naming more symbols than the cap is
# filed only under its subjects; 0 (the default) files it under every symbol, as before. A scratch folder only.
#   automate/tests/run_osa_news_index_cap_tests.sh

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

REPO=$(cd "$(dirname "$0")/../.." && pwd)
BIN=${OSA_NEWS_SELFTEST_BIN_DIR:-${REPO}/cpp/bin}/osa_news_items_selftest
W=$(mktemp -d); trap 'rm -rf "$W"' EXIT
export OSA_ALERT_MAIL_CMD=/bin/true OSA_ALERT_PUSH_CMD=/bin/true
mkdir -p "$W/off/news" "$W/on/news"
python3 -I - "$W" > "$W/req.jsonl" <<'PY'
import json, sys
w = sys.argv[1]
it = {"id": "A", "time": "2026-11-20T15:00:00Z", "title": "XA Corp beats", "symbols": ["XA"] + ["Z%02d" % i for i in range(40)],
      "apis": ["nasdaq"], "kind": "news", "fetched": "2026-11-20T15:01:00Z", "rating": "up_little",
      "rating_rule": "no rule (neutral)", "rating_conf": 0.1}
print(json.dumps({"op": "set_now", "now": 1795000000}))
for name, cap in (("off", 0), ("on", 25)):
    print(json.dumps({"op": "store_add", "news_root": w + "/" + name + "/news", "index_max_symbols": cap, "items": [it]}))
PY
"$BIN" < "$W/req.jsonl" > "$W/out.jsonl" || { echo "FAIL $BIN"; exit 1; }
pass=0; fail=0
n_off=$(find "$W/off" -path '*by_symbol*' -name '*.json' | wc -l); n_on=$(find "$W/on" -path '*by_symbol*' -name '*.json' -printf '%f\n')
if [ "$n_off" == 41 ]; then pass=$((pass+1)); else echo "FAIL cap 0: $n_off by_symbol files, want 41"; fail=$((fail+1)); fi
if [ "$n_on" == XA.json ]; then pass=$((pass+1)); else echo "FAIL cap 25: by_symbol files [$n_on], want XA.json only"; fail=$((fail+1)); fi
echo "news index cap tests: $pass passed, $fail failed"
[ $fail == 0 ]
