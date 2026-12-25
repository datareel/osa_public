#!/bin/bash
# SPDX-License-Identifier: GPL-3.0-or-later
# `osa broker check` with a fake environment: it names the keys and says present / missing, and never prints a
# value. The values here are made up; no key store is read.
osa_bin="${1:?usage: test_broker_check.sh OSA_BINARY}"
fail() { echo "FAIL: $*"; exit 1; }
out=$(env -i PATH="$PATH" ALPACA_PAPER_KEY_ID=FAKEVALUE111 ALPACA_PAPER_SECRET=FAKEVALUE222 "$osa_bin" broker check --api alpaca --mode paper)
rc=$?
echo "$out"
[ $rc -eq 0 ] || fail "alpaca paper keys present: rc $rc"
echo "$out" | grep -q "present ALPACA_PAPER_KEY_ID" || fail "names the key"
echo "$out" | grep -q "FAKEVALUE" && fail "printed a value"
out=$(env -i PATH="$PATH" WEBULL_LIVE_APP_KEY=FAKEVALUE333 "$osa_bin" broker check --api webull --mode live)
rc=$?
echo "$out"
[ $rc -eq 1 ] || fail "webull live missing keys: rc $rc"
echo "$out" | grep -q "missing WEBULL_LIVE_APP_SECRET" || fail "names the missing key"
echo "$out" | grep -q "missing WEBULL_LIVE_SESSION_TOKEN (optional)" || fail "optional key"
echo "$out" | grep -q "FAKEVALUE" && fail "printed a value"
out=$(env -i PATH="$PATH" "$osa_bin" broker check --api schwab)
echo "$out" | grep -q "schwab paper: no paper account" || fail "schwab has no paper account"
out=$(env -i PATH="$PATH" "$osa_bin" broker groups)
echo "$out" | grep -q "alpaca live (key store group alpaca-live)" || fail "groups"
echo "broker check: names only"
