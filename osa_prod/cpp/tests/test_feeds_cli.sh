#!/bin/bash
# SPDX-License-Identifier: GPL-3.0-or-later
# `osa feeds list | enable | disable` (docs/data_providers.md "The feeds registry") on a scratch data root: a disable
# needs --reason, an unknown or ambiguous provider is refused, the change is written atomically to etc/feeds.json and
# recorded in the audit trail (the chain verifies), the last paid provider of a chain disabled warns and raises the
# FAIL alert, `osa_services providers show` and `osa broker check` show it. No network, no key.
#   test_feeds_cli.sh REPO OSA OSA_SERVICES
repo="${1:?usage: test_feeds_cli.sh REPO OSA OSA_SERVICES}"
osa_bin="${2:?usage: test_feeds_cli.sh REPO OSA OSA_SERVICES}"
osa_services="${3:?usage: test_feeds_cli.sh REPO OSA OSA_SERVICES}"
fail() { echo "FAIL: $*"; exit 1; }
root=$(mktemp -d "${TMPDIR:-/tmp}/osa_feeds_cli.XXXXXX")
trap 'rm -rf "$root"' EXIT
export OSA_PROD_DATA="$root" OSA_REPO="$repo"

out=$("$osa_bin" feeds list) || fail "list on a fresh root: $out"
echo "$out" | grep -q "34 providers, 0 disabled" || fail "list counts the catalog: $out"
echo "$out" | grep -qE "^  news/wires +enabled" || fail "list shows news/wires enabled"
"$osa_bin" feeds list --json | python3 -c 'import json,sys; j=json.load(sys.stdin); assert j["schema"]=="feeds_list/1" and len(j["feeds"]) == 34' ||
  fail "list --json"

# refusals: nothing written
"$osa_bin" feeds disable news/wires >/dev/null 2>&1; rc=$?
[ $rc -eq 64 ] || fail "disable without --reason: rc $rc (want 64)"
"$osa_bin" feeds disable news/wires --reason "  " >/dev/null 2>&1; rc=$?
[ $rc -eq 64 ] || fail "disable with a blank reason: rc $rc (want 64)"
err=$("$osa_bin" feeds disable no_such_feed --reason x 2>&1); rc=$?
[ $rc -eq 1 ] && echo "$err" | grep -q "unknown provider" || fail "unknown provider: rc $rc: $err"
err=$("$osa_bin" feeds disable alpaca --reason x 2>&1); rc=$?
[ $rc -eq 1 ] && echo "$err" | grep -q "news/alpaca" && echo "$err" | grep -q "broker/alpaca" || fail "ambiguous name: rc $rc: $err"
"$osa_bin" feeds enable news/wires --reason x >/dev/null 2>&1 && fail "enable takes no --reason"
[ -e "$root/etc/feeds.json" ] && fail "a refused change wrote etc/feeds.json"
[ -d "$root/audit" ] && ls "$root"/audit/*.jsonl >/dev/null 2>&1 && fail "a refused change was audited"

# disable: written, audited
out=$("$osa_bin" feeds disable news/wires --reason "the wire pages moved" 2>&1) || fail "disable: $out"
echo "$out" | grep -q "news/wires disabled: the wire pages moved" || fail "disable says so: $out"
python3 - "$root/etc/feeds.json" <<'EOF' || fail "etc/feeds.json has the change"
import json, sys
j = json.load(open(sys.argv[1]))
assert j["schema"] == "feeds/1"
e = [f for f in j["feeds"] if f["stack"] == "news" and f["name"] == "wires"][0]
assert e["enabled"] is False and e["reason"] == "the wire pages moved" and len(e["changed"]) == 10, e
assert len(j["feeds"]) == 34
EOF
ls "$root"/etc/ | grep -q tmp && fail "a temporary file was left in etc/"
f=$(ls "$root"/audit/*.jsonl)
grep -q '"type":"feed_change"' "$f" || fail "the change is in the audit trail"
grep '"type":"feed_change"' "$f" | grep -q '"provider":"wires"' || fail "the audit line names the provider"
grep '"type":"feed_change"' "$f" | grep -q '"reason":"the wire pages moved"' || fail "the audit line has the reason"
grep '"type":"feed_change"' "$f" | grep -q '"actor":"owner-manual"' || fail "the audit line's actor"
out=$("$osa_bin" feeds list) || fail "list after a disable: $out"
echo "$out" | grep -qE "^  news/wires +DISABLED  the wire pages moved" || fail "list shows DISABLED: $out"
# the same again: nothing changed, no second audit line
"$osa_bin" feeds disable news/wires --reason "the wire pages moved" | grep -q "nothing changed" || fail "a repeat changes nothing"
[ "$(grep -c '"type":"feed_change"' "$f")" -eq 1 ] || fail "a repeat is not audited"

# the last paid provider of a chain: the CLI warns, the FAIL alert is raised, list exits 1
err=$("$osa_bin" feeds disable market/alpaca_sip --reason "plan cancelled" 2>&1 >/dev/null) || fail "disable the paid quotes feed"
echo "$err" | grep -q "WARNING: quotes: every paid provider is disabled (alpaca_sip)" || fail "the CLI warns: $err"
grep -q '"feeds_paid_disabled:quotes"' "$root/var/alerts.jsonl" || fail "the FAIL alert"
grep '"feeds_paid_disabled:quotes"' "$root/var/alerts.jsonl" | grep -q '"level":"error"' || fail "the alert is an error"
"$osa_bin" feeds list >/dev/null; rc=$?
[ $rc -eq 1 ] || fail "list with a paid gap: rc $rc (want 1)"
"$osa_bin" feeds list | grep -q "^FAIL: quotes: every paid provider is disabled" || fail "list names the gap"
# one of two paid news providers: no warning
err=$("$osa_bin" feeds disable news/finviz --reason "plan cancelled" 2>&1 >/dev/null) || fail "disable news/finviz"
[ -z "$err" ] || fail "one paid provider of two left: no warning ($err)"

# the data programs and the broker check show it
out=$("$osa_services" providers show) || fail "providers show: $out"
echo "$out" | grep -q "alpaca_sip(paid) DISABLED" || fail "providers show marks the disabled provider: $out"
echo "$out" | grep -q "wires DISABLED" || fail "providers show marks the disabled supplement"
"$osa_bin" feeds disable broker/schwab --reason "no account" >/dev/null || fail "disable a broker"
"$osa_bin" broker check --api schwab | grep -q "schwab: disabled in etc/feeds.json (no account" || fail "broker check shows the disabled account"

# enable: back, audited, the gap gone
"$osa_bin" feeds enable market/alpaca_sip | grep -q "market/alpaca_sip enabled" || fail "enable"
"$osa_bin" feeds enable broker/schwab >/dev/null || fail "enable broker"
"$osa_bin" feeds list >/dev/null || fail "list without a gap exits 0"
[ "$(grep -c '"type":"feed_change"' "$f")" -eq 6 ] || fail "every change audited ($(grep -c feed_change "$f"))"
"$osa_bin" audit verify | grep -q "^OK" || fail "the audit chain verifies"

# the Level 2 read (market/webull_l2) disabled: osa broker depth-shadow makes no call, reads no key, writes nothing
"$osa_bin" feeds disable market/webull_l2 --reason "no Level 2 for now" >/dev/null || fail "disable webull_l2"
out=$(WEBULL_LIVE_APP_KEY=FAKE WEBULL_LIVE_APP_SECRET=FAKE "$osa_bin" broker depth-shadow --symbols SPY 2>&1); rc=$?
[ $rc -eq 0 ] && echo "$out" | grep -q "not used: market/webull_l2 is disabled" || fail "depth-shadow with webull_l2 disabled: rc $rc: $out"
[ ! -e "$root/brokers/webull/live/depth_calls.jsonl" ] || fail "depth-shadow wrote a call line while disabled"
"$osa_bin" feeds enable market/webull_l2 >/dev/null || fail "enable webull_l2"

# a hand-edited bad file: refused with the reason, nothing more written over it
echo '{"schema": "feeds/1", "feeds": [{"stack": "news", "name": "nope"}]}' > "$root/etc/feeds.json"
out=$("$osa_bin" feeds list); rc=$?
[ $rc -eq 1 ] && echo "$out" | grep -q "WARNING: .*refused" || fail "a bad file is reported: rc $rc: $out"
err=$("$osa_bin" feeds disable news/sec --reason x 2>&1); rc=$?
[ $rc -eq 1 ] && echo "$err" | grep -q "fix it first" || fail "no edit over a refused file: rc $rc: $err"
echo "feeds cli: list, refusals, atomic edits, audit lines, the paid FAIL alert"
