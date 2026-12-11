#!/bin/bash
# Headless start test of the OSA monitor GUIs in cpp/bin: each prints its version, opens on an empty data root and
# writes its --snapshot PNG (needs an X display: DISPLAY, e.g. a headless mutter; skipped without one), osa_learn
# reads a small learn fixture, and osa_launcher checks the example config (osa_prod: the C++ windows only; the Python
# Tk windows and their launcher stay in osa_public).
#   cpp/osamon/test_gui_start.sh

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

BIN=$(cd "$(dirname "$0")/../bin" && pwd)
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT
fail=0
check() { if [ "$1" = 0 ]; then echo "PASS  $2"; else echo "FAIL  $2"; fail=1; fi; }

# GUIS: the C++ windows in cpp/bin (osa_launcher is checked below)
GUIS="osa_trader_flow osa_trades osa_manual_trade osa_regression osa_confidence osa_validation osa_news osa_learn osa_sip osa_cockpit"
for p in $GUIS; do
  [ -x "$BIN/$p" ] || { check 1 "$p: not built"; continue; }
  timeout 30 "$BIN/$p" --version | grep -q "version"; check $? "$p --version"
done

mkdir -p "$TMP/data" "$TMP/learn/runners" "$TMP/var"
for d in 2026-09-08 2026-10-06; do        # the same key on two days: both kept
  printf '{"type": "runner", "key": "runner:MOBX:regular", "day": "%s", "symbol": "MOBX", "session": "regular", "caught": false}\n' $d \
    > "$TMP/learn/runners/$d.jsonl"
done
printf '{"type": "miss", "key": "miss:MOBX:regular", "day": "2026-10-06", "symbol": "MOBX", "session": "regular", "reason": "late"}\n' \
  >> "$TMP/learn/runners/2026-10-06.jsonl"
L="$BIN/osa_learn --learn=$TMP/learn --days=60 --dump"
$L --var="$TMP/var" > "$TMP/jsonl.txt"
grep -q "^== Runners (2)" "$TMP/jsonl.txt" && grep -q "^== Misses (1)" "$TMP/jsonl.txt"; check $? "osa_learn --dump from the JSONL"
if [ -x "$BIN/osa_learn_ingest" ]; then
  "$BIN/osa_learn_ingest" --learn "$TMP/learn" --var "$TMP/var" --once 2>/dev/null
  $L --var="$TMP/var" > "$TMP/db.txt"
  head -1 "$TMP/db.txt" | grep -q "database" && [ "$(tail -n +2 "$TMP/jsonl.txt")" = "$(tail -n +2 "$TMP/db.txt")" ]
  check $? "osa_learn --dump from the database = the JSONL"
fi

# osa_cockpit on an empty data root: every section, and the live (real money) account always first
"$BIN/osa_cockpit" --data="$TMP/data" --var="$TMP/var" --dump > "$TMP/cockpit.txt" 2>&1
grep -q "LIVE (public) - REAL MONEY" "$TMP/cockpit.txt" && grep -q "^== Rule scorecard" "$TMP/cockpit.txt"
check $? "osa_cockpit --dump on an empty data root"

# osa_launcher: a config written from the example, every app of it can start (cpp/bin built), and --list
CFG="$TMP/launcher.cfg"
timeout 30 "$BIN/osa_launcher" --version | grep -q "version"; check $? "osa_launcher --version"
OSA_REPO=$(cd "$BIN/../.." && pwd) timeout 30 "$BIN/osa_launcher" --config="$CFG" --check > "$TMP/launcher.txt" 2>&1
check $? "osa_launcher --check: every app of the example can start ($(tail -1 "$TMP/launcher.txt"))"
[ -s "$CFG" ] && grep -q '^\[OSA SIP Trader Flow\]' "$CFG"; check $? "osa_launcher wrote the config from the example"
OSA_REPO=$(cd "$BIN/../.." && pwd) "$BIN/osa_launcher" --config="$CFG" --list | grep -c $'\tMonitor\t' | grep -qx 11
check $? "osa_launcher --list: the 11 Monitor apps"
OSA_REPO=$(cd "$BIN/../.." && pwd) "$BIN/osa_launcher" --config="$CFG" --list | grep -c $'\tSettings\t' | grep -qx 4
check $? "osa_launcher --list: the 4 settings windows"

# the journal and the picks windows on the empty data root
timeout 30 "$BIN/osa_journal_app" --version | grep -q version; check $? "osa_journal_app --version"
"$BIN/osa_journal_app" --data="$TMP/data" --core=public --day=2026-10-30 --dump > "$TMP/journal.txt" 2>&1
grep -q "^== OSA Journal 2026-10-30 public" "$TMP/journal.txt" && grep -q "^== fills (0)" "$TMP/journal.txt"; check $? "osa_journal_app --dump on an empty data root"
"$BIN/osa_picks_app" --data="$TMP/data" --dump > "$TMP/picks.txt" 2>&1
grep -q "^== picks (0)" "$TMP/picks.txt"; check $? "osa_picks_app --dump on an empty data root"

# the settings windows: the window, its C++ service (the catalog's defaults are osa_prod's own), a describe and a
# check on the empty data root
timeout 30 "$BIN/osa_settings" --version | grep -q "version"; check $? "osa_settings --version"
"$BIN/osa_settings_service" --check-defaults > "$TMP/defaults.txt" 2>&1; check $? "osa_settings_service --check-defaults ($(grep -c PASS "$TMP/defaults.txt") pass)"
printf '%s\n' '{"id":1,"cmd":"describe"}' '{"id":2,"cmd":"check","target":"manager","overrides":{}}' |
  OSA_SETTINGS_TEST=1 OSAvar="$TMP/var" OSAdb="$TMP/db" "$BIN/osa_settings_service" --data-dir "$TMP/data" --manager-dir "$TMP/var/osa_sip_manager" serve \
  > "$TMP/service.txt" 2>&1
grep -q '"id":1' "$TMP/service.txt" && grep -q '"targets"' "$TMP/service.txt" && grep -q '"errors":\[\]' "$TMP/service.txt"
check $? "osa_settings_service: describe and a clean check of the manager defaults"

if [ -z "$DISPLAY" ]; then
  echo "SKIP  window starts (no DISPLAY)"
else
  for p in $GUIS; do
    [ -x "$BIN/$p" ] || continue
    [ "$p" = osa_manual_trade ] && continue           # no --snapshot: its order ticket is tested by osamon_human_test
    args="--data=$TMP/data"
    [ "$p" = osa_learn ] && args="--learn=$TMP/learn --var=$TMP/var"
    timeout 60 "$BIN/$p" $args --snapshot="$TMP/$p.png" >/dev/null 2>&1
    rc=$?
    [ $rc = 0 ] && [ -s "$TMP/$p.png" ]; check $? "$p opens and writes its snapshot (exit $rc)"
  done
  for p in "osa_journal_app --core=public" osa_picks_app; do
    timeout 60 "$BIN/"$p --data="$TMP/data" --snapshot="$TMP/snap.png" >/dev/null 2>&1
    rc=$?
    [ $rc = 0 ] && [ -s "$TMP/snap.png" ]; check $? "${p%% *} opens and writes its snapshot (exit $rc)"
    rm -f "$TMP/snap.png"
  done
  for w in sip trader api news; do
    OSA_SETTINGS_TEST=1 OSAvar="$TMP/var" OSAdb="$TMP/db" timeout 60 "$BIN/osa_settings" --window=$w --data-dir="$TMP/data" \
      --manager-dir="$TMP/var/osa_sip_manager" --no-cache --snapshot="$TMP/settings_$w.png" >/dev/null 2>&1
    rc=$?
    [ $rc = 0 ] && [ -s "$TMP/settings_$w.png" ]; check $? "osa_settings --window=$w opens and writes its snapshot (exit $rc)"
  done
fi
exit $fail
