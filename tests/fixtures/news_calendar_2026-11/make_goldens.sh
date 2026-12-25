#!/bin/bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Writes expected/ for python/tests/test_news_calendar.py: the reference engine's `news calendar` run on this folder's
# recorded answers (answers/) and inputs (inputs/), the 18 steps of the test in the same order.
#   NEWS_ENGINE=/path/to/osa_services bash make_goldens.sh
# NEWS_ENGINE is the reference engine's already-built data program, run read-only (never built here). Every folder it
# sees is a fresh temporary folder; each step's exit code is the engine's own.
# The answers here are named by request path and parameters only, as the twin names them. The engine names an
# answer with its host in front: the script copies the answers to the temporary folder under the engine's names, the
# host taken from the engine program's own URL strings (no host is stored in this folder), and takes the host back
# off the request log the engine writes.
set -u
: "${NEWS_ENGINE:?set NEWS_ENGINE to the reference engine data program}"
here=$(cd "$(dirname "$0")" && pwd)
W=$(mktemp -d "${TMPDIR:-/tmp}/news_calendar_goldens.XXXXXX")
trap 'rm -rf "$W"' EXIT
export OSA_PROD_DATA="$W/prod_root" OSA_DATA="$W/osa_data" HOME="$W/home"
unset OSA_OOA_DATA
mkdir -p "$OSA_PROD_DATA/etc" "$OSA_DATA" "$HOME" "$W/answers"
printf '{"schema": "feeds_owner/1", "owner": "osa"}\n' > "$OSA_PROD_DATA/etc/feeds_owner.json"
strings -n 8 "$NEWS_ENGINE" | grep -E '^https://[A-Za-z0-9.-]+/' | sort -u > "$W/urls.txt"
python3 - "$here/answers" "$W/answers" "$W/urls.txt" "$W/hosts.txt" <<'PY' || exit 1
import os, re, shutil, sys
src, dst, urls, hosts_out = sys.argv[1:]
pairs = []
for u in open(urls).read().split():
    m = re.match(r"^https://([^/]+)/(.*)$", u)
    if m:
        pairs.append((re.sub(r"[^A-Za-z0-9.-]", "_", m.group(2)), m.group(1)))
pairs.sort(key=lambda p: -len(p[0]))
hosts = set()
for n in sorted(os.listdir(src)):
    hit = [h for k, h in pairs if k and n.startswith(k)]
    if not hit:
        sys.exit("no engine URL for answer " + n)
    shutil.copy(os.path.join(src, n), os.path.join(dst, hit[0] + "_" + n))
    hosts.add(hit[0])
open(hosts_out, "w").write("\n".join(sorted(hosts)) + "\n")
PY
O="$W/run/out"
S="$W/run/steps.txt"
R="$W/run/out.requests"
mkdir -p "$O/inputs"
cp "$here"/inputs/* "$O/inputs/"
: > "$S"
step() {   # DESC KEYS(test|none) NOW REPLAY(yes|no) CMD ARGS...
  local desc=$1 keys=$2 now=$3 rp=$4
  shift 4
  local cmd=$1
  shift
  local extra=()
  [ -n "$now" ] && extra+=(--now "$now")
  [ "$rp" = yes ] && extra+=(--replay "$W/answers")
  [ "$keys" = none ] && extra+=(--no-keys)
  [ "$keys" = test ] && [ "$rp" = no ] && extra+=(--test-keys)
  local o rc
  # each step starts with no chain backoff (the steps jump back and forth in time)
  rm -f "$OSA_PROD_DATA/services/calendar/status.json" "$OSA_PROD_DATA/services/calendar/chain.json"
  if [ "$cmd" = show ]; then o=$("$NEWS_ENGINE" news calendar show "$@" --out "$O" 2>/dev/null); rc=$?
  else o=$("$NEWS_ENGINE" news calendar "$cmd" "$@" --out "$O" --request-log "$R" "${extra[@]}" 2>/dev/null); rc=$?; fi
  { echo "== $desc"; echo "rc=$rc"; [ -n "$o" ] && echo "$o"; } >> "$S"
}
step "1 fetch 2026-11-12 15:00 ET, every source" test 2026-11-12T20:00:00Z yes fetch
step "2 fetch 2026-11-13 10:00 ET (CPI out, FRED dates fail)" test 2026-11-13T15:00:00Z yes fetch
step "3 set CPI actual" test 2026-11-13T15:30:00Z no set CPI 2026-11-13 --actual 0.4 --note "a person's number"
step "4 set jobs moved" test 2026-11-13T15:40:00Z no set "Employment Situation" 2026-12-04 --moved-to 2026-12-11 10:00
step "5 set FOMC postponed" test 2026-11-13T15:41:00Z no set "FOMC rate decision" 2026-12-09 --postponed
step "6 set earnings cancelled" test 2026-11-13T15:42:00Z no set "ACMQ earnings" 2026-11-12 --symbol acmq --cancelled
step "7 set FOMC clear" test 2026-11-13T15:43:00Z no set "FOMC rate decision" 2026-12-09 --clear
step "8 set new entry, no keys" none 2026-11-13T15:44:00Z no set "Quarterly Services Survey" 2026-11-30 --cancelled
step "9 fetch 2026-11-20 12:00 ET (economic not on plan, earnings / dates no answer)" test 2026-11-20T17:00:00Z yes fetch
step "10 fetch 2026-12-10 15:00 ET, 10 days" test 2026-12-10T20:00:00Z yes fetch --days 10
step "11 fetch with no keys" none 2026-11-21T12:00:00Z yes fetch --sources fomc,bls_file,finnhub,fred,nosuch
step "12 show 2026-11-13" none "" no show 2026-11-13
step "13 show 2026-12-11" none "" no show 2026-12-11
step "14 show an empty day" none "" no show 2026-01-01
step "15 set bad day" test 2026-11-13T16:00:00Z no set CPI 2026-11-13 --moved-to 2026-13-01
step "16 set bad time" test 2026-11-13T16:00:00Z no set CPI 2026-11-13 --moved-to 2026-11-20 25:00
step "17 set too many values" test 2026-11-13T16:00:00Z no set CPI 2026-11-13 --moved-to 2026-11-20 10:00 11:00
step "18 fetch, every source failed" test 2026-11-25T17:00:00Z yes fetch --sources finnhub
# the request log without the hosts the engine put in front
python3 - "$R" "$W/hosts.txt" <<'PY' || exit 1
import sys
path, hosts = sys.argv[1], open(sys.argv[2]).read().split()
lines = []
for line in open(path).read().splitlines():
    for h in hosts:
        if line.startswith(h + "_"):
            line = line[len(h) + 1:]
            break
    lines.append(line)
open(path, "w").write("\n".join(lines) + ("\n" if lines else ""))
PY
rm -rf "$here/expected"
mkdir -p "$here/expected"
cp -r "$O" "$S" "$R" "$here/expected/"
echo "expected/: $(find "$here/expected" -type f | wc -l) files"
