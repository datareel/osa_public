#!/bin/bash
# SPDX-License-Identifier: GPL-3.0-or-later
# `osa audit` (docs/audit.md) on a scratch data root: hook events from a script and the kill switch write the hash-
# chained day file; `verify` says OK (exit 0); one edited byte makes it say BROKEN with the line (exit 1).
osa_bin="${1:?usage: test_audit_cli.sh OSA_BINARY}"
fail() { echo "FAIL: $*"; exit 1; }
root=$(mktemp -d "${TMPDIR:-/tmp}/osa_audit_cli.XXXXXX")
trap 'rm -rf "$root"' EXIT
export OSA_PROD_DATA="$root"
"$osa_bin" audit emit takeover_step '{"step":"dry_run","n":1}' || fail "emit takeover_step"
"$osa_bin" audit emit readiness_pass '{"checks":3}' || fail "emit readiness_pass"
"$osa_bin" broker halt "audit cli test" >/dev/null || fail "halt"
"$osa_bin" broker resume --confirm RESUME >/dev/null || fail "resume"
"$osa_bin" audit emit order_placed '{}' 2>/dev/null && fail "emit takes the hook types only"
"$osa_bin" audit emit takeover_step 'not json' 2>/dev/null && fail "emit refuses a payload that is not an object"
f=$(ls "$root"/audit/*.jsonl)
[ "$(wc -l < "$f")" -eq 4 ] || fail "four records in $f"
grep -q '"type":"halt"' "$f" || fail "halt recorded"
grep -q '"type":"resume"' "$f" || fail "resume recorded"
out=$("$osa_bin" audit verify) || fail "verify: $out"
echo "$out"
echo "$out" | grep -q "^OK: 1 day(s), 4 record(s)" || fail "verify says OK"
day=$(basename "$f" .jsonl)
"$osa_bin" audit verify --day "$day" | grep -q "^OK" || fail "verify --day"
"$osa_bin" audit verify --day 1999-01-01 >/dev/null && fail "verify --day of a day with no file"
"$osa_bin" audit seal | grep -q "sealed" || fail "seal"
sed -i '2s/"checks":3/"checks":4/' "$f"
out=$("$osa_bin" audit verify --all)
rc=$?
echo "$out"
[ $rc -eq 1 ] || fail "verify of an edited file: rc $rc"
echo "$out" | grep -q "^BROKEN $day.jsonl:2: " || fail "names the first broken line"
echo "audit cli: chain written, verified, tamper found"
