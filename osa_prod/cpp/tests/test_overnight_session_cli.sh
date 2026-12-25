#!/bin/bash
# SPDX-License-Identifier: GPL-3.0-or-later
# The overnight venue's session at the command level (CHANGELOG A98, calendar.h cal::overnight_open): the jobs
# market_snapshots_boats and news_hot_boats on a scratch data root, a recorded fetcher with no answers and recorded
# snapshots only (no network, no key). A night with no session (Friday 20:00 to Sunday 20:00, the night before a
# holiday) is a skip with exit 0; a night before a trading day is not.
#   test_overnight_session_cli.sh REPO OSA_SERVICES_BIN
set -u
repo="${1:?repo}"; bin="${2:?osa_services}"
tmp=$(mktemp -d "${TMPDIR:-/tmp}/osa_overnight_cli.XXXXXX"); trap 'rm -rf "$tmp"' EXIT
export OSA_PROD_DATA="$tmp/prod_root" OSA_REPO="$repo"
unset OSA_DATA
mkdir -p "$tmp/prod_root" "$tmp/rec" "$tmp/hot/snapshots/boats" "$tmp/hot/bars" "$tmp/hot/items" "$tmp/out/news/hot/ah_watch"
: > "$tmp/rec/index.tsv"
fail=0
bad() { echo "FAIL $*"; fail=1; }
et() { TZ=America/New_York date -d "$1" +%s; }

# market snapshots --feed boats (a replay: the recorded fetcher answers nothing, so a cycle that runs fails)
snap() {   # snap FEED "ET time": prints the JSON line, returns the exit code
  "$bin" market replay snapshots --feed "$1" --recorded "$tmp/rec" --now "$(et "$2")" 2>"$tmp/snap.err"
}
for t in "2026-12-18 21:00" "2026-12-19 01:00" "2026-12-19 22:00" "2026-12-20 02:00" "2026-12-24 21:00"; do
  out=$(snap boats "$t"); rc=$?
  [ $rc -eq 0 ] || bad "snapshots boats $t: exit $rc (want 0): $out $(cat "$tmp/snap.err")"
  echo "$out" | python3 -c 'import json,sys; j=json.loads(sys.stdin.readline()); assert j["feed"]=="boats" and j["skipped"].startswith("no overnight session"), j' ||
    bad "snapshots boats $t: not skipped as no overnight session: $out"
done
out=$(snap boats "2026-12-18 12:00"); rc=$?
[ $rc -eq 0 ] && echo "$out" | grep -q '"skipped": "no overnight session now' || bad "snapshots boats at noon: exit $rc: $out"
for t in "2026-12-20 21:00" "2026-12-21 02:00" "2026-12-21 21:00"; do
  out=$(snap boats "$t"); rc=$?
  echo "$out" | grep -q '"skipped"' && bad "snapshots boats $t (a session night): skipped: $out"
  echo "$out" | grep -q '"feed": "boats"' || bad "snapshots boats $t: the cycle did not run: $out $(cat "$tmp/snap.err")"
done
out=$(snap sip "2026-12-18 21:00"); rc=$?
[ $rc -eq 0 ] && echo "$out" | grep -q '"skipped": "outside the sip session' || bad "snapshots sip at 21:00: exit $rc: $out"
out=$(snap sip "2026-12-18 10:00")
echo "$out" | grep -q '"skipped"' && bad "snapshots sip at 10:00: skipped: $out"
[ -d "$tmp/prod_root/market/status" ] && ls "$tmp/prod_root/market/status" | grep -q . && bad "a replay wrote a status file"

# news hot boats (recorded snapshots: Thursday night's, as the 12/19 feed test found them)
echo '{"AAA": 4.0}' > "$tmp/out/news/hot/ah_watch/closes_2026-12-20.json"
echo '{"AAA": {"latestTrade": {"p": 4.0}}}' > "$tmp/hot/snapshots/boats/$(et "2026-12-17 21:45").json"
echo '{}' > "$tmp/hot/assets.json"; echo '{}' > "$tmp/hot/facts.json"
hot() {   # hot "ET time": prints the JSON line, returns the exit code
  "$bin" news hot boats --recorded "$tmp/hot" --at "$(et "$1")" --out "$tmp/out" 2>"$tmp/hot.err"
}
for t in "2026-12-18 21:00" "2026-12-19 00:55" "2026-12-19 01:25" "2026-12-20 03:00" "2026-12-24 21:00"; do
  out=$(hot "$t"); rc=$?
  [ $rc -eq 0 ] || bad "news hot boats $t: exit $rc (want 0): $out $(cat "$tmp/hot.err")"
  echo "$out" | python3 -c 'import json,sys; j=json.loads(sys.stdin.readline()); assert j["note"].startswith("skipped: no overnight session") and not j["error"], j' ||
    bad "news hot boats $t: not skipped as no overnight session: $out"
done
ls "$tmp/out/news/hot/ah_watch" | grep -q overnight_ && bad "a skipped night wrote an overnight file"
# Sunday 21:00, the night before Monday: the pass runs (the recorded snapshots are read, no max age): it writes the file
out=$(hot "2026-12-20 21:00"); rc=$?
echo "$out" | grep -q '"note":""' || bad "news hot boats Sunday 21:00: a note: $out"
[ -f "$tmp/out/news/hot/ah_watch/overnight_2026-12-20.json" ] || bad "news hot boats Sunday 21:00: no overnight file (exit $rc): $out $(cat "$tmp/hot.err")"
[ $fail -eq 0 ] && echo "overnight session CLI: ok"
exit $fail
