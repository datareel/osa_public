#!/bin/bash
# run_osa_manager_writer_grace_tests.sh: a dead manager's store writers get a longer grace before SIGKILL (11/24/2026).
# On 11/23 at 15:41 the news manager was killed as hung and its supervisor stopped the children it left running
# (mgr_core.cpp kill_orphans): osa_ingest ignored SIGTERM for 30 s in an XFS fsync stall and was SIGKILLed between its
# journal commit and its replication send (a gap on the standby). Now a store writer (osa_ingest, osa_news_db, ...)
# gets $OSA_MANAGER_WRITER_GRACE_SEC (default 120 s, never under the 30 s of the others), and the supervisor's
# heartbeat goes on while it waits (cron's ensure must not take the wait for a hang).
#
# Offline, a scratch folder only: the real cpp/bin/osa_news_manager under its supervisor (start --foreground,
# hang_sec 6), the fake hot list worker (news_hang/fake_hot_worker.py), a fake /proc (OSA_PROC_ROOT: no thread in
# state D, so a stopped manager is killed as hung), two fake children added to its children.json (bash loops, each
# its own process group): one tagged osa_ingest, one other:fake. Alerts stubbed.
#
#   default   the other child ignores SIGTERM: SIGKILLed at 30 s; the osa_ingest child takes 35 s to exit on SIGTERM:
#             not killed (it exits on its own); the heartbeat stays fresh while the supervisor waits
#   grace     OSA_MANAGER_WRITER_GRACE_SEC=40 and an osa_ingest child that ignores SIGTERM: SIGKILLed after 40 s
#
#   automate/tests/run_osa_manager_writer_grace_tests.sh
#   OSA_GRACE_BIN_DIR=<dir> ...   another build's osa_news_manager (master's: the default case fails, killed at 30 s)

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$(cd "${HERE}/../.." && pwd)
BIN=${OSA_GRACE_BIN_DIR:-${REPO}/cpp/bin}
[ -x "${BIN}/osa_news_manager" ] || { echo "FAIL no ${BIN}/osa_news_manager (cmake --build cpp/build --target osa_news_manager)"; exit 1; }
W=$(mktemp -d "${TMPDIR:-/tmp}/osa_writer_grace.XXXXXX")
SUP=
cleanup() {
    [ -n "${SUP}" ] && kill -9 -- -"${SUP}" 2> /dev/null
    for f in "${W}"/*.pid; do [ -f "$f" ] && kill -9 -- -"$(cat "$f")" 2> /dev/null; done
    pkill -9 -f "${W}/" 2> /dev/null
    rm -rf "${W}"
}
trap cleanup EXIT
export OSA_ALERT_MAIL_CMD=/bin/true OSA_ALERT_PUSH_CMD=/bin/true   # never a real alert
pass=0; fail=0
ok()  { echo "ok   $1"; pass=$((pass+1)); }
bad() { echo "FAIL $1"; fail=$((fail+1)); }

# fake_child NAME 'TERM trap': a bash loop leading its own process group; its pid in W/NAME.pid
fake_child() {
    setsid bash -c "echo \$\$ > ${W}/$1.pid; trap '$2' TERM; while :; do sleep 0.2; done" < /dev/null > /dev/null 2>&1 &
    disown $!
    for i in $(seq 1 50); do [ -s "${W}/$1.pid" ] && break; sleep 0.1; done
}
alive() { kill -0 "$(cat "${W}/$1.pid")" 2> /dev/null; }
# register NAME TAG: the child added to the manager's children.json as the manager's Runner records one
register() {
    python3 -I - "${M}/children.json" "$(cat "${W}/$1.pid")" "$2" <<'EOF'
import json, os, sys
path, pid, tag = sys.argv[1], int(sys.argv[2]), sys.argv[3]
st = open(f"/proc/{pid}/stat").read()
f = st[st.rindex(')') + 2:].split()
reg = json.load(open(path)) if os.path.exists(path) else []
reg.append({"pid": pid, "pgid": int(f[2]), "start": int(f[19]), "tag": tag, "manager": 0})
tmp = path + ".tmp"
json.dump(reg, open(tmp, "w"))
os.replace(tmp, path)
EOF
}
# run_case NAME EXTRA-ENV: the manager started, the children registered (by the caller, after "started"), then the
# manager stopped (SIGSTOP) until the supervisor kills it as hung
start_manager() {
    D=${W}/$1/data; M=${W}/$1/mgr
    mkdir -p "${D}/news" "${D}/db/news/store" "${D}/logs" "${D}/var" "${M}" "${W}/$1/repo" "${W}/$1/home" "${W}/$1/proc"
    cat > "${W}/$1/config.json" <<EOF
{"gate": "", "hang_sec": 6, "supervisor_grace_sec": 5, "apis": [], "stream_alpaca": false,
 "ingest": false, "news_db_enabled": false, "keep_days": 36500, "fast_days": [0, 1, 2, 3, 4, 5, 6],
 "fast_from": "00:00", "fast_to": "23:59", "check": false, "runner_detector": false, "wake_trader": false,
 "wake_sip": false}
EOF
    LOG=${D}/logs/osa_news_manager.log
    setsid env -i PATH=/usr/bin:/bin HOME=${W}/$1/home TZ=America/New_York LANG=C.UTF-8 OSA_DATA=${D} OSAdata=${D} \
        OSAvar=${D}/var OSAlogs=${D}/logs OSA_REPO=${W}/$1/repo OSA_PUBLIC_REPO=${W}/$1/repo OSA_NEWS_MANAGER_DIR=${M} \
        OSA_NEWS_HOT_BIN=${HERE}/news_hang/fake_hot_worker.py OSA_PROC_ROOT=${W}/$1/proc \
        OSA_ALERT_MAIL_CMD=/bin/true OSA_ALERT_PUSH_CMD=/bin/true $2 \
        "${BIN}/osa_news_manager" start --foreground --dir "${M}" --config "${W}/$1/config.json" > "${W}/$1/sup.out" 2>&1 &
    SUP=$!
    disown ${SUP}
    for i in $(seq 1 100); do [ -s "${M}/manager.lock" ] && [ -f "${M}/children.json" ] && break; sleep 0.2; done
    MPID=$(tr -dc 0-9 < "${M}/manager.lock" 2> /dev/null)
}
hang_manager() {
    kill -STOP "${MPID}"
    # hung after hang_sec (6 s); kill_hung's SIGTERM waits 10 s on the stopped manager, then SIGKILL
    for i in $(seq 1 120); do grep -q "stopping the dead manager's child pid $(cat "${W}/$1.pid")" "${LOG}" 2> /dev/null && break; sleep 0.5; done
}
stop_supervisor() { kill -9 -- -"${SUP}" 2> /dev/null; kill -9 "${MPID}" 2> /dev/null; pkill -9 -f "${W}/$1/" 2> /dev/null; SUP=; }

# ---- default: other:fake ignores SIGTERM (SIGKILL at 30 s); osa_ingest exits 35 s after SIGTERM (grace 120 s)
start_manager default ""
if [ -n "${MPID}" ]; then
    fake_child d_writer "sleep 35; echo clean > ${W}/d_writer.done; exit 0"
    fake_child d_other ""
    register d_writer osa_ingest; register d_other other:fake
    hang_manager d_writer
    t0=$(date +%s)
    grep -q "pid $(cat ${W}/d_writer.pid) (osa_ingest, a store writer: up to 120s to finish its commit)" "${LOG}" \
        && ok "default: the osa_ingest child is a store writer, up to 120 s" || bad "default: no store writer line: $(grep -m2 'stopping the dead' "${LOG}")"
    sleep 20
    age=$(( $(date +%s) - $(stat -c %Y "${M}/heartbeat" 2> /dev/null || echo 0) ))
    [ ${age} -le 3 ] && ok "default: the supervisor beats while it waits (heartbeat ${age} s old)" || bad "default: heartbeat ${age} s old while waiting"
    for i in $(seq 1 40); do alive d_other || break; sleep 0.25; done
    t1=$(date +%s)
    if ! alive d_other && alive d_writer && grep -q "the dead manager's children ignored SIGTERM for 30s: SIGKILL" "${LOG}"; then
        ok "default: the other child SIGKILLed at 30 s ($((t1 - t0)) s), the store writer still finishing"
    else bad "default: other alive=$(alive d_other && echo y || echo n) writer alive=$(alive d_writer && echo y || echo n)"; fi
    for i in $(seq 1 80); do alive d_writer || break; sleep 0.25; done
    if [ -f "${W}/d_writer.done" ] && ! grep -q "store writer(s) ignored SIGTERM" "${LOG}"; then
        ok "default: the store writer exited on its own after 35 s (not SIGKILLed)"
    else bad "default: the store writer was killed: $(grep -m1 'store writer' "${LOG}" | tail -1)"; fi
else bad "default: the manager did not start: $(tail -3 "${W}/default/sup.out")"; fi
stop_supervisor default

# ---- grace: OSA_MANAGER_WRITER_GRACE_SEC=40, an osa_ingest child that ignores SIGTERM
start_manager grace "OSA_MANAGER_WRITER_GRACE_SEC=40"
if [ -n "${MPID}" ]; then
    fake_child g_writer ""
    register g_writer osa_ingest
    hang_manager g_writer
    t0=$(date +%s)
    grep -q "(osa_ingest, a store writer: up to 40s to finish its commit)" "${LOG}" && ok "grace: OSA_MANAGER_WRITER_GRACE_SEC=40 read" \
        || bad "grace: $(grep -m1 'stopping the dead' "${LOG}")"
    sleep 33
    alive g_writer && ok "grace: the store writer is not SIGKILLed at 30 s" || bad "grace: the store writer died before 40 s"
    for i in $(seq 1 80); do alive g_writer || break; sleep 0.25; done
    t1=$(date +%s)
    if ! alive g_writer && grep -q "the dead manager's store writer(s) ignored SIGTERM for 40s: SIGKILL" "${LOG}"; then
        ok "grace: SIGKILLed after its 40 s ($((t1 - t0)) s)"
    else bad "grace: alive=$(alive g_writer && echo y || echo n), $(grep -m1 'store writer(s)' "${LOG}")"; fi
    for i in $(seq 1 60); do grep -q "restarting it in" "${LOG}" && break; sleep 0.5; done
    grep -q "restarting it in" "${LOG}" && ok "grace: the supervisor restarts the manager after the wait" || bad "grace: no restart"
else bad "grace: the manager did not start: $(tail -3 "${W}/grace/sup.out")"; fi
stop_supervisor grace

echo "manager writer grace tests: ${pass} passed, ${fail} failed"
[ ${fail} -eq 0 ]
