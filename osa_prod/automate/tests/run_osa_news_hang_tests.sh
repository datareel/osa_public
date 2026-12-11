#!/bin/bash
# run_osa_news_hang_tests.sh: the news manager's heartbeat goes on while its loop waits or works long (11/23/2026:
# the supervisor killed cpp/bin/osa_news_manager as hung - no heartbeat for 180 s - on 11/19 at 03:55 and 11:15 and
# on 11/23 at 12:21, 12:33, 14:28 and 15:41, each time while one poll's items (nasdaq: 2000 items, ~1000 merged)
# went into the store over day files of 100+ MB on a loaded box; the hot list worker's init and a plain write() of
# a big request to it did not beat either). Offline, a scratch folder only, a fake hot list worker
# (news_hang/fake_hot_worker.py), a fake HTTP transport (OSA_NEWS_FAKE_HTTP: every request 404 except the Nasdaq
# halts feed, a recorded body), alerts stubbed (OSA_ALERT_MAIL_CMD / OSA_ALERT_PUSH_CMD=/bin/true).
#
#   store   cpp/bin/osa_news_items_selftest store_add_beats: a fresh store's add of 200 merges over a 10000-line day
#           file and 41 symbols calls its progress hook (the manager's heartbeat) for the day file's lines, the items
#           and each by_symbol file; with store/.lock held by another process for 3 s it beats while it waits
#   pipe    pipe_write_beats: 1 MB to a pipe nobody reads beats every second and gives up at its time limit
#   manager the real manager under its supervisor (start --foreground, hang_sec 6): a hot list worker whose init
#           answers after 12 s, then a Nasdaq halts poll whose store add waits 14 s for store/.lock: never "hung",
#           the halts stored once the lock is free; 12 s stopped while the fake /proc shows a thread in state D (a disk
#           stall): not killed; stopped in state S: killed as hung; then a clean stop
#
#   automate/tests/run_osa_news_hang_tests.sh
#   OSA_NEWS_HANG_INIT_SLEEP=0 ...    the manager case with a quick worker init (the store lock wait alone)
#   OSA_NEWS_HANG_BIN_DIR=<dir> ...   another build's osa_news_manager / osa_news_items_selftest (master's: the
#                                     manager cases fail there, "hung")

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$(cd "${HERE}/../.." && pwd)
BIN=${OSA_NEWS_HANG_BIN_DIR:-${REPO}/cpp/bin}
FX=${HERE}/news_selftests/fixtures
for b in osa_news_manager osa_news_items_selftest; do
    [ -x "${BIN}/${b}" ] || { echo "FAIL no ${BIN}/${b} (cmake --build cpp/build --target ${b})"; exit 1; }
done
command -v flock > /dev/null || { echo "FAIL no flock(1)"; exit 1; }
W=$(mktemp -d "${TMPDIR:-/tmp}/osa_news_hang.XXXXXX")
cleanup() {
    [ -n "${SUP}" ] && kill -9 -- -"${SUP}" 2> /dev/null
    [ -n "${HOLD}" ] && kill "${HOLD}" 2> /dev/null
    rm -rf "${W}"
}
trap cleanup EXIT
export OSA_ALERT_MAIL_CMD=/bin/true OSA_ALERT_PUSH_CMD=/bin/true   # never a real alert
pass=0; fail=0
ok()  { echo "ok   $1"; pass=$((pass+1)); }
bad() { echo "FAIL $1"; fail=$((fail+1)); }
jget() { python3 -I -c 'import json,sys; print(json.loads(sys.stdin.readline() or "{}").get(sys.argv[1], "-"))' "$1" 2> /dev/null; }

# ---- store: a 10000-line day file, 200 items of it merged (a new symbol each), 41 symbols' by_symbol files
S=${W}/store_data
mkdir -p "${S}/news" "${S}/db/news/store/2026-11-20" "${S}/db/news/by_symbol"
python3 -I - "${S}" > "${W}/add.json" <<'EOF'
import json, sys
root = sys.argv[1]
with open(f"{root}/db/news/store/2026-11-20/news.jsonl", "w") as f:
    for i in range(10000):
        f.write(json.dumps({"id": f"id{i:05d}", "time": "2026-11-20T15:00:00Z", "title": f"Item {i}",
                            "symbols": [f"S{i % 40:02d}"], "apis": ["nasdaq"], "kind": "news"},
                           separators=(",", ":")) + "\n")
items = [{"id": f"id{i:05d}", "time": "2026-11-20T15:00:00Z", "title": f"Item {i}", "symbols": ["NEWZ"],
          "apis": ["nasdaq"], "kind": "news"} for i in range(200)]
print(json.dumps({"op": "store_add_beats", "news_root": f"{root}/news", "keep_days": 36500, "items": items}))
EOF
a=$("${BIN}/osa_news_items_selftest" < "${W}/add.json")
merged=$(echo "${a}" | jget merged); beats=$(echo "${a}" | jget beats)
# 10000 lines / 2000 + 200 items / 25 + 41 by_symbol files = 54 calls at the least
if [ "${merged}" == "200" ] && [ "${beats}" -ge 54 ] 2> /dev/null; then ok "store: 200 merged, ${beats} progress calls (54 at the least)"
else bad "store: ${a:0:300}"; fi

# the same add while another writer (SIP's direct fetch, the CLI, a rebuild) holds store/.lock for 3 s
sed -e 's/"NEWZ"/"NEWY"/g' "${W}/add.json" > "${W}/add2.json"
flock -x "${S}/db/news/store/.lock" sleep 3 &
HOLD=$!
sleep 0.5
t0=$(date +%s)
a=$("${BIN}/osa_news_items_selftest" < "${W}/add2.json")
t1=$(date +%s)
HOLD=
merged=$(echo "${a}" | jget merged); beats=$(echo "${a}" | jget beats)
# 2.5 s of waiting at one call per 0.2 s, plus the 54 of the work
if [ "${merged}" == "200" ] && [ "${beats}" -ge 62 ] 2> /dev/null && [ $((t1 - t0)) -ge 2 ]; then
    ok "store: the lock wait beats (${beats} progress calls, $((t1 - t0)) s)"
else bad "store lock wait: ${a:0:300} in $((t1 - t0)) s"; fi

# ---- pipe: 1 MB to a pipe nobody reads, 3 s limit
a=$(echo '{"op":"pipe_write_beats","bytes":1048576,"timeout":3}' | timeout 30 "${BIN}/osa_news_items_selftest")
if [ "$(echo "${a}" | jget ok)" == "False" ] && [ "$(echo "${a}" | jget beats)" -ge 2 ] 2> /dev/null && [ "$(echo "${a}" | jget seconds)" -le 5 ]; then
    ok "pipe: a child that does not read: beats, gives up in $(echo "${a}" | jget seconds) s"
else bad "pipe: ${a:0:300}"; fi

# ---- manager: the real manager and its supervisor, hang_sec 6
D=${W}/data
M=${W}/mgr
mkdir -p "${D}/news" "${D}/db/news/store" "${D}/logs" "${D}/var" "${M}" "${W}/repo" "${W}/home"
cat > "${W}/config.json" <<EOF
{"gate": "", "hang_sec": 6, "supervisor_grace_sec": 5, "apis": ["nasdaq_halts"], "stream_alpaca": false,
 "ingest": false, "news_db_enabled": false, "keep_days": 36500, "fast_days": [0, 1, 2, 3, 4, 5, 6],
 "fast_from": "00:00", "fast_to": "23:59", "check": false, "runner_detector": false, "wake_trader": false,
 "wake_sip": false}
EOF
echo "{\"routes\": [[\"nasdaqtrader.com\", \"${FX}/halts.xml\"]]}" > "${W}/http.json"
LOG=${D}/logs/osa_news_manager.log
flock -x "${D}/db/news/store/.lock" sleep 26 &        # the halts poll's add waits until the 26th second
HOLD=$!
setsid env -i PATH=/usr/bin:/bin HOME=${W}/home TZ=America/New_York LANG=C.UTF-8 OSA_DATA=${D} OSAdata=${D} \
    OSAvar=${D}/var OSAlogs=${D}/logs OSA_REPO=${W}/repo OSA_PUBLIC_REPO=${W}/repo OSA_NEWS_MANAGER_DIR=${M} \
    OSA_NEWS_HOT_BIN=${HERE}/news_hang/fake_hot_worker.py FAKE_HOT_INIT_SLEEP=${OSA_NEWS_HANG_INIT_SLEEP:-12} OSA_NEWS_FAKE_HTTP=${W}/http.json \
    OSA_ALERT_MAIL_CMD=/bin/true OSA_ALERT_PUSH_CMD=/bin/true OSA_PROC_ROOT=${W}/proc \
    "${BIN}/osa_news_manager" start --foreground --dir "${M}" --config "${W}/config.json" > "${W}/sup.out" 2>&1 &
SUP=$!
maxage=0
for i in $(seq 1 40); do
    sleep 1
    if [ -f "${M}/heartbeat" ]; then
        age=$(( $(date +%s) - $(stat -c %Y "${M}/heartbeat") ))
        [ ${age} -gt ${maxage} ] && maxage=${age}
    fi
    grep -q "nasdaq_halts: 0 symbols" "${LOG}" 2> /dev/null && [ ${i} -ge 28 ] && break
done
HOLD=
if grep -q "is hung" "${LOG}" 2> /dev/null; then bad "manager: killed as hung: $(grep -m1 'is hung' "${LOG}")"
else ok "manager: never hung (the slow worker init, then 14 s on store/.lock; the oldest heartbeat ${maxage} s)"; fi
[ ${maxage} -le 4 ] && ok "manager: the heartbeat never older than 4 s (${maxage} s)" || bad "manager: a heartbeat ${maxage} s old"
grep -q "hot list worker started" "${LOG}" && ok "manager: the slow worker's init answered and was kept" \
    || bad "manager: the worker init: $(grep -m1 'hot list worker' "${LOG}")"
if grep -qE "nasdaq_halts: 0 symbols, 1 requests, [0-9]+ items \([1-9][0-9]* new" "${LOG}"; then
    ok "manager: the halts stored once the lock was free ($(grep -m1 -oE 'nasdaq_halts: .*' "${LOG}" | cut -c1-80))"
else bad "manager: no halts stored: $(grep -m1 'nasdaq_halts' "${LOG}")"; fi
# the disk stall (11/23 12:06-12:09: the root filesystem's XFS log stalled > 2 min, the SIP manager was killed as
# hung while it waited on the disk): the manager stopped (SIGSTOP) for 12 s while the fake /proc (OSA_PROC_ROOT)
# shows its thread in state D: not killed; then stopped again with the thread in state S: killed as hung
MPID=$(tr -dc 0-9 < "${M}/manager.lock")
fakestat() { mkdir -p "${W}/proc/${MPID}/task/${MPID}"; echo "${MPID} (osa_news_manag) $1 1 1 1" > "${W}/proc/${MPID}/task/${MPID}/stat"; }
if [ -n "${MPID}" ] && kill -0 "${MPID}" 2> /dev/null; then
    fakestat D
    kill -STOP "${MPID}"; sleep 12; kill -CONT "${MPID}"; sleep 3
    if ! grep -q "is hung" "${LOG}" && grep -q "waits on the disk" "${LOG}" && kill -0 "${MPID}" 2> /dev/null; then
        ok "manager: 12 s without a heartbeat while waiting on the disk (state D): not killed"
    else bad "manager: the disk wait: $(grep -m1 -E 'is hung|waits on the disk' "${LOG}")"; fi
    grep -q "the heartbeat is back after the disk wait" "${LOG}" && ok "manager: the heartbeat back after the disk wait" \
        || bad "manager: no 'heartbeat is back' line"
    fakestat S
    kill -STOP "${MPID}"
    for i in $(seq 1 20); do sleep 1; grep -q "is hung" "${LOG}" && break; done
    kill -CONT "${MPID}" 2> /dev/null
    grep -q "manager pid ${MPID} is hung" "${LOG}" && ok "manager: stopped and not waiting on the disk: killed as hung" \
        || bad "manager: a stopped manager (state S) was not killed"
    for i in $(seq 1 30); do grep -q "started the news manager" <(sed -n '/is hung/,$p' "${LOG}") && break; sleep 1; done
    sleep 3
else bad "manager: no manager pid in ${M}/manager.lock"; fi
env -i PATH=/usr/bin:/bin HOME=${W}/home OSA_DATA=${D} OSAdata=${D} OSAvar=${D}/var OSAlogs=${D}/logs \
    OSA_REPO=${W}/repo OSA_NEWS_MANAGER_DIR=${M} OSA_ALERT_MAIL_CMD=/bin/true OSA_ALERT_PUSH_CMD=/bin/true \
    timeout 90 "${BIN}/osa_news_manager" stop --dir "${M}" --config "${W}/config.json" --wait 60 > "${W}/stop.out" 2>&1
for i in $(seq 1 30); do kill -0 "${SUP}" 2> /dev/null || break; sleep 1; done
if ! kill -0 "${SUP}" 2> /dev/null && grep -q "OSA news manager stopped" "${LOG}"; then ok "manager: a clean stop"; SUP=
else bad "manager: did not stop: $(tail -3 "${LOG}" | tr '\n' ' ')"; fi

echo "news hang tests: ${pass} passed, ${fail} failed"
[ ${fail} -eq 0 ]
