#!/bin/bash
# A stand-in for cpp/bin/osa_sip_run --stage lists in run_osa_sip_finviz_picks_tests.sh (the synthetic run folders
# carry no bars): the lists are inputs/fake_lists.json's base names, then each hot pick of inputs/picks.json that the
# run recorded (inputs/inputs.json), is not refused (a Tech_Refusal row) and not left out of the pool, on a pick spot.
#   fake_osa_sip_run.sh --inputs DIR --out DIR --stage lists

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

while [ $# -gt 0 ]; do
  case "$1" in --inputs) IN=$2; shift 2;; --out) OUT=$2; shift 2;; --stage) [ "$2" == "lists" ] || exit 64; shift 2;; *) exit 64;; esac
done
mkdir -p "${OUT}"
jq -c --slurpfile rec "${IN}/inputs.json" --slurpfile fake "${IN}/fake_lists.json" '
  ($fake[0]) as $f | ($rec[0] | keys) as $known |
  ([ $f.base[] | {Ticker: ., Pick_Slot: false} ] +
   [ .[] | .ticker as $t | select(any($known[]; . == $t) and ($f.refuse[$t] == null) and (any($f.nopool[]; . == $t) | not))
     | {Ticker: $t, Pick_Slot: true} ]) | .[]' "${IN}/picks.json" > "${OUT}/daytrade.jsonl" || exit 1
cp "${OUT}/daytrade.jsonl" "${OUT}/session.jsonl"
jq -n -c --slurpfile rec "${IN}/inputs.json" --slurpfile fake "${IN}/fake_lists.json" '
  ($fake[0]) as $f | $rec[0] | keys[] as $t | select(any($f.nopool[]; . == $t) | not) |
  {Ticker: $t, Tech_Refusal: ($f.refuse[$t] // "")}' > "${OUT}/rows.jsonl" || exit 1
exit 0
