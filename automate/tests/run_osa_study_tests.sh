#!/bin/bash
# osa_study.sh: run flags (read-only mounts, no key mounts, --network none, limits), the guard (pause at a high load /
# an overdue SIP run, resume when clear), list / logs / stop, refusal of a --rev not on origin/main, the systemd fallback.
# Offline with a fake podman / systemd-run / systemctl in PATH and a local git "server" repo. Never touches ~/osa_data.
# OSA_STUDY_SMOKE=1 adds ONE real podman run (python3 -c 'print(1)') with the limits checked, then its cleanup.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

HERE=$(cd "$(dirname "$0")" && pwd)
STUDY=${HERE}/../osa_study.sh
pass=0; fail=0
W=$(mktemp -d); trap 'for p in ${W}/*/*/guard.pid; do [ -f "$p" ] && kill $(cat "$p") 2>/dev/null; done; rm -rf ${W}' EXIT
ok()  { echo "ok   $1"; pass=$((pass+1)); }
bad() { echo "FAIL $1"; fail=$((fail+1)); }
check() { if eval "$2"; then ok "$1"; else bad "$1"; fi; }
waitfor() { local i; for i in $(seq 1 100); do eval "$1" && return 0; sleep 0.1; done; return 1; }

# ---- fakes
FAKE=${W}/fake; BIN=${W}/bin; mkdir -p ${FAKE} ${BIN} ${W}/cg
cat > ${BIN}/podman <<'EOF'
#!/bin/bash
echo "podman $*" >> ${FAKE}/calls.log
case "$1" in
    info) case "$*" in *CgroupsVersion*) echo v2 ;; esac ;;
    images) echo "localhost/osa-study:20261111" ;;
    run) n=""; prev=""; for a in "$@"; do [ "${prev}" = --name ] && n=$a; prev=$a; done
         printf '%s\n' "$@" > ${FAKE}/run.${n}.args; echo running > ${FAKE}/state.${n}; echo "id-${n}" ;;
    inspect) n=${!#}; [ -f ${FAKE}/state.${n} ] || exit 125
         case "$*" in *CgroupPath*) echo "/${n}" ;; *) echo "$(cat ${FAKE}/state.${n}) $(cat ${FAKE}/rc.${n} 2>/dev/null || echo 0)" ;; esac ;;
    pause) echo paused > ${FAKE}/state.$2 ;;
    unpause) echo running > ${FAKE}/state.$2 ;;
    logs) echo "output of $2" ;;
    rm) n=${!#}; rm -f ${FAKE}/state.${n} ;;
esac
EOF
cat > ${BIN}/systemd-run <<'EOF'
#!/bin/bash
echo "systemd-run $*" >> ${FAKE}/calls.log
n=""; prev=""; for a in "$@"; do [ "${prev}" = --unit ] && n=$a; prev=$a; done
printf '%s\n' "$@" > ${FAKE}/run.${n}.args; echo active > ${FAKE}/unit.${n}
EOF
cat > ${BIN}/systemctl <<'EOF'
#!/bin/bash
echo "systemctl $*" >> ${FAKE}/calls.log
u=${!#}; u=${u%.service}
case "$*" in
    *ControlGroup*) echo "/${u}" ;;
    *ActiveState*) a=$(cat ${FAKE}/unit.${u} 2>/dev/null || echo inactive)
        if [ "${a}" = exited ]; then printf 'ActiveState=active\nSubState=exited\nExecMainStatus=4\n'
        else printf 'ActiveState=%s\nSubState=running\nExecMainStatus=0\n' "${a}"; fi ;;
    *stop*) echo inactive > ${FAKE}/unit.${u} ;;
esac
EOF
chmod +x ${BIN}/*
export PATH=${BIN}:${PATH} FAKE

# fake cgroup folders with limits; the user manager's delegated controllers
UCG=${W}/cg/user.slice/user-$(id -u).slice/user@$(id -u).service; mkdir -p ${UCG}; echo "cpu memory pids" > ${UCG}/cgroup.controllers
for c in osa-study-a1 osa-study-guard osa-study-sip osa-study-sd1; do
    mkdir -p ${W}/cg/${c}; echo "200000 100000" > ${W}/cg/${c}/cpu.max; echo 6442450944 > ${W}/cg/${c}/memory.max
    echo 512 > ${W}/cg/${c}/pids.max; echo 104857600 > ${W}/cg/${c}/memory.current; echo "usage_usec 1000" > ${W}/cg/${c}/cpu.stat
done

# ---- a local "server" repo: main has c1, branch side has c2 (not on main)
G=${W}/origin; git init -q -b main ${G}; git -C ${G} -c user.email=t@t -c user.name=t commit -q --allow-empty -m c1
mkdir -p ${G}/python/osa_sip; echo x > ${G}/python/osa_sip/f.py; git -C ${G} add -A
git -C ${G} -c user.email=t@t -c user.name=t commit -q -m c1b; MAIN_SHA=$(git -C ${G} rev-parse HEAD)
git -C ${G} checkout -q -b side; git -C ${G} -c user.email=t@t -c user.name=t commit -q --allow-empty -m c2
SIDE_SHA=$(git -C ${G} rev-parse HEAD); git -C ${G} checkout -q main

# ---- a fake data root with broker folders
D=${W}/osa_data; mkdir -p ${D}/trading/webull/paper ${D}/cores/dev1/trading/webull ${D}/var/osa_sip_manager
echo secret > ${D}/trading/webull/paper/token
echo '{"run": null}' > ${D}/var/osa_sip_manager/state.json
echo "1.00 1.00 1.00 1/100 1" > ${W}/loadavg

export OSA_STUDY_ROOT=${W}/root OSA_STUDY_DATA=${D} OSA_STUDY_GIT_URL=${G} OSA_STUDY_CGROUP_ROOT=${W}/cg \
    OSA_STUDY_LOADAVG=${W}/loadavg OSA_STUDY_GUARD_SEC=0.2 OSA_STUDY_MIN_HOLD=0 OSA_STUDY_BACKEND=auto
args_has() { grep -qxF -- "$2" ${FAKE}/run.$1.args; }
args_pair() { grep -A1 -xF -- "$2" ${FAKE}/run.$1.args | sed -n 2p | grep -qxF -- "$3"; }

echo "--- run: podman flags"
out=$(${STUDY} run --name a1 -- python3 -c 'print(1)' 2>&1); echo "${out}" | sed 's/^/     /'
A=osa-study-a1
check "podman backend chosen (cpu memory pids delegated)" "grep -q '\"backend\": \"podman\"' ${W}/root/a1/study.json"
check "--cpus 2"            "args_pair ${A} --cpus 2"
check "--memory 6g"         "args_pair ${A} --memory 6g"
check "--memory-swap 6g (no swap)" "args_pair ${A} --memory-swap 6g"
check "--pids-limit 512"    "args_pair ${A} --pids-limit 512"
check "--network none"      "args_pair ${A} --network none"
check "data mounted read-only"      "args_has ${A} '${D}:/osa_data:ro'"
check "worktree mounted read-only"  "args_has ${A} '${W}/root/a1/src:/study/src:ro'"
check "only out/ is writable"       "args_has ${A} '${W}/root/a1/out:/study/out:rw' && [ \$(grep -c ':rw\$' ${FAKE}/run.${A}.args) = 1 ]"
check "no key path mounted"         "! grep -E '\\.ssh|\\.config/osa|\\.drsecrets|gxrepl|\\.gnupg|${HOME}:' ${FAKE}/run.${A}.args"
check "no home path mounted at all" "! grep -E \"^${HOME}\" ${FAKE}/run.${A}.args | grep -v '^${W}'"
check "broker folder hidden (trading/webull)"   "args_has ${A} 'type=tmpfs,destination=/osa_data/trading/webull,tmpfs-size=1k,ro,notmpcopyup'"
check "core broker folder hidden"   "args_has ${A} 'type=tmpfs,destination=/osa_data/cores/dev1/trading/webull,tmpfs-size=1k,ro,notmpcopyup'"
check "read-only root fs, caps dropped, no-new-privileges" "args_has ${A} --read-only && args_has ${A} --cap-drop=all && args_has ${A} --security-opt=no-new-privileges"
check "nice 19 + ionice idle inside" "grep -A8 -xF localhost/osa-study:20261111 ${FAKE}/run.${A}.args | tr '\n' ' ' | grep -q 'nice -n 19 ionice -c3 python3 -c print(1)'"
check "worktree at origin/main"        "[ \$(git -C ${W}/root/a1/src rev-parse HEAD) = ${MAIN_SHA} ]"
check "worktree not writable"       "! touch ${W}/root/a1/src/x 2>/dev/null"
check "guard running"               "waitfor '[ -f ${W}/root/a1/guard.json ]' && kill -0 \$(cat ${W}/root/a1/guard.pid)"
check "guard reads the limits"      "waitfor 'grep -q \"limited\\\": 1\" ${W}/root/a1/guard.json'"

echo "--- run: --net"
${STUDY} run --name n1 --net --cpus 1 --memory 2g -- true >/dev/null 2>&1
check "--net: no --network none"    "! args_has osa-study-n1 --network"
check "--net: broker hosts blackholed" "args_has osa-study-n1 api.webull.com:127.0.0.1 && args_has osa-study-n1 paper-api.alpaca.markets:127.0.0.1"
check "--cpus 1 --memory 2g"        "args_pair osa-study-n1 --cpus 1 && args_pair osa-study-n1 --memory 2g"

echo "--- refusals"
${STUDY} run --name r1 --rev ${SIDE_SHA} -- true >${W}/r1.out 2>&1; rc=$?
check "--rev not on origin/main refused" "[ ${rc} != 0 ] && grep -q 'not on origin/main' ${W}/r1.out && [ ! -f ${FAKE}/run.osa-study-r1.args ]"
${STUDY} run --name r2 --rev deadbeef -- true >/dev/null 2>&1
check "unknown --rev refused"         "[ \$? != 0 ] && [ ! -f ${FAKE}/run.osa-study-r2.args ]"
${STUDY} run --name a2 --rev ${MAIN_SHA:0:9} -- true >/dev/null 2>&1
check "--rev on origin/main accepted"    "[ -f ${FAKE}/run.osa-study-a2.args ]"
# a mirror made before 12/02 names the server "aws": renamed to origin on the next run; --rev aws/main still works
git -C ${W}/root/.osa_public.git remote rename origin aws
${STUDY} run --name a3 --rev aws/main -- true >/dev/null 2>&1
check "an old aws mirror remote is renamed; --rev aws/main accepted" "[ -f ${FAKE}/run.osa-study-a3.args ] && git -C ${W}/root/.osa_public.git remote get-url origin >/dev/null 2>&1"
${STUDY} run --name a1 -- true >/dev/null 2>&1
check "a running name is refused"     "[ \$? != 0 ]"
${STUDY} run --name 'Bad/Name' -- true >/dev/null 2>&1; check "bad name refused" "[ \$? != 0 ]"
${STUDY} run --name c5 --cpus 6 -- true >/dev/null 2>&1; check "--cpus over 4 refused" "[ \$? != 0 ]"
${STUDY} run --name nc >/dev/null 2>&1; check "no command refused" "[ \$? != 0 ]"

echo "--- guard: pause at a high load, resume when clear"
${STUDY} run --name guard -- sleep 100 >/dev/null 2>&1
echo "20.00 15.00 12.00 1/100 1" > ${W}/loadavg
check "paused at load 20"   "waitfor 'grep -qx paused ${FAKE}/state.osa-study-guard'"
check "pause logged"        "waitfor 'grep -q \"PAUSE: 1-min load 20.00 > 12\" ${W}/root/guard/guard.log'"
check "guard.json says paused" "waitfor 'grep -q \"state\\\": \\\"paused\" ${W}/root/guard/guard.json'"
echo "11.00 15.00 12.00 1/100 1" > ${W}/loadavg; sleep 0.8
check "held at load 11 (resume needs <= 10)" "grep -qx paused ${FAKE}/state.osa-study-guard"
echo "3.00 8.00 10.00 1/100 1" > ${W}/loadavg
check "resumed when clear"  "waitfor 'grep -qx running ${FAKE}/state.osa-study-guard'"
check "resume logged"       "waitfor 'grep -q RESUME ${W}/root/guard/guard.log'"

echo "--- guard: a SIP run past its expected time"
${STUDY} run --name sip -- sleep 100 >/dev/null 2>&1
sleep 0.5
check "not paused while the SIP run is within its estimate" "echo '{\"run\": {\"start\": '\$(( \$(date +%s) - 50 ))', \"estimate\": 120, \"reason\": \"cadence slot 13:45\"}}' > ${D}/var/osa_sip_manager/state.json; sleep 0.8; grep -qx running ${FAKE}/state.osa-study-sip"
echo "{\"run\": {\"start\": $(( $(date +%s) - 400 )), \"estimate\": 120, \"reason\": \"cadence slot 13:45\"}}" > ${D}/var/osa_sip_manager/state.json
check "paused when the SIP run is overdue" "waitfor 'grep -qx paused ${FAKE}/state.osa-study-sip' && grep -q 'PAUSE: SIP run cadence slot 13:45 past' ${W}/root/sip/guard.log"
echo '{"run": null}' > ${D}/var/osa_sip_manager/state.json
check "resumed when the run ended" "waitfor 'grep -qx running ${FAKE}/state.osa-study-sip'"

echo "--- list / logs / stop"
L=$(${STUDY} list); echo "${L}" | sed 's/^/     /'
check "list shows the studies"     "echo \"\${L}\" | grep -q '^a1 .*podman *running' && echo \"\${L}\" | grep -q '^guard '"
check "list shows limits"          "echo \"\${L}\" | grep '^a1 ' | grep -q 'yes (2 cpus, 6g)'"
check "logs prints output + guard" "${STUDY} logs a1 | grep -q 'output of osa-study-a1' && ${STUDY} logs a1 | grep -q 'guard start'"
gp=$(cat ${W}/root/a1/guard.pid)
${STUDY} stop a1 >/dev/null
check "stop removes the container" "[ ! -f ${FAKE}/state.osa-study-a1 ] && grep -q 'podman rm -f -t 10 osa-study-a1' ${FAKE}/calls.log"
check "stop ends the guard"        "waitfor '! kill -0 ${gp} 2>/dev/null'"
check "stop removes the worktree, keeps out/" "[ ! -d ${W}/root/a1/src ] && [ -d ${W}/root/a1/out ]"
check "list shows it stopped"      "${STUDY} list | grep '^a1 ' | grep -q stopped"
check "a stopped name can run again" "${STUDY} run --name a1 -- true >/dev/null 2>&1"
check "stop of an unknown name refused" "! ${STUDY} stop nosuch 2>/dev/null"
echo exited > ${FAKE}/state.osa-study-n1; echo 3 > ${FAKE}/rc.osa-study-n1
check "guard records an exit and stops" "waitfor 'grep -q \"state\\\": \\\"exited\" ${W}/root/n1/guard.json' && grep -q '\"rc\": \"3\"' ${W}/root/n1/study.json"
check "an exited study saves its log"   "grep -q 'output of osa-study-n1' ${W}/root/n1/study.log"
for n in a1 a2 guard sip n1; do ${STUDY} stop ${n} >/dev/null 2>&1; done

echo "--- osa_ctl check rows (python osa_ctl.study_rows)"
PY="import sys, time; sys.path.insert(0, '${HERE}/../../python/osa_sip'); from osa_sip import osa_ctl"
mkdir -p ${W}/ctl/s1 ${W}/ctl/s2 ${W}/ctl/s3 ${W}/ctl/s4
T=$(date +%s)
echo "{\"started\": $((T-600)), \"ended\": \"\", \"backend\": \"podman\", \"cpus\": 2, \"memory\": \"6g\"}" > ${W}/ctl/s1/study.json
echo "{\"state\": \"running\", \"cpu_pct\": 150, \"mem_bytes\": 1073741824, \"limited\": 1, \"checked\": ${T}}" > ${W}/ctl/s1/guard.json
echo "{\"started\": $((T-8*3600)), \"ended\": \"\", \"backend\": \"podman\", \"cpus\": 2, \"memory\": \"6g\"}" > ${W}/ctl/s2/study.json
echo "{\"state\": \"paused\", \"cpu_pct\": 0, \"mem_bytes\": 0, \"limited\": 1, \"checked\": ${T}}" > ${W}/ctl/s2/guard.json
echo "{\"started\": $((T-60)), \"ended\": \"\", \"backend\": \"systemd\", \"cpus\": 2, \"memory\": \"6g\"}" > ${W}/ctl/s3/study.json
echo "{\"state\": \"running\", \"cpu_pct\": 10, \"mem_bytes\": 0, \"limited\": 0, \"checked\": ${T}}" > ${W}/ctl/s3/guard.json
echo "{\"started\": $((T-60)), \"ended\": ${T}, \"backend\": \"podman\"}" > ${W}/ctl/s4/study.json
R=$(OSA_STUDY_ROOT=${W}/ctl python3 -c "${PY}
for r in osa_ctl.study_rows(): print(r[0], '|', r[1], '|', r[2])"); echo "${R}" | sed 's/^/     /'
check "running study: INFO row with cpu/mem/age" "echo \"\${R}\" | grep -q '^INFO | study s1: running, cpu 150%, mem 1024M, age 10m'"
check "WARN past 6 h"           "echo \"\${R}\" | grep -q '^WARN | study s2: paused.*age 8.0h'"
check "WARN when not limited"   "echo \"\${R}\" | grep -q '^WARN | study s3: .*NOT limited'"
check "ended study not listed"  "! echo \"\${R}\" | grep -q s4"
echo "{\"state\": \"running\", \"cpu_pct\": 1, \"mem_bytes\": 0, \"limited\": 1, \"checked\": $((T-900))}" > ${W}/ctl/s1/guard.json
R=$(OSA_STUDY_ROOT=${W}/ctl python3 -c "${PY}
for r in osa_ctl.study_rows(): print(r[0], '|', r[1], '|', r[2])")
check "WARN when the guard stopped updating" "echo \"\${R}\" | grep -q '^WARN | study s1: .*guard not updating'"
R=$(OSA_STUDY_ROOT=${W}/none python3 -c "${PY}
print(osa_ctl.study_rows())")
check "no studies folder: no rows" "[ \"\${R}\" = '[]' ]"

echo "--- systemd fallback (podman without delegated controllers)"
echo "memory pids" > ${UCG}/cgroup.controllers
${STUDY} run --name sd1 -- python3 run.py >/dev/null 2>&1
S=osa-study-sd1
check "systemd backend chosen"  "grep -q '\"backend\": \"systemd\"' ${W}/root/sd1/study.json"
check "CPUQuota=200% MemoryMax=6G TasksMax=512 IOWeight=10" "args_has ${S} CPUQuota=200% && args_has ${S} MemoryMax=6G && args_has ${S} TasksMax=512 && args_has ${S} IOWeight=10"
check "Nice=19 + idle I/O"      "args_has ${S} Nice=19 && args_has ${S} IOSchedulingClass=idle"
check "data read-only, out writable" "args_has ${S} ReadOnlyPaths=${D} && args_has ${S} ReadWritePaths=${W}/root/sd1/out"
check "broker folder inaccessible" "args_has ${S} InaccessiblePaths=-${D}/trading/webull"
check "PrivateNetwork"          "args_has ${S} PrivateNetwork=yes"
echo "20.00 1 1 1/1 1" > ${W}/loadavg
check "guard SIGSTOPs the unit"  "waitfor 'grep -q \"systemctl --user kill -s SIGSTOP osa-study-sd1.service\" ${FAKE}/calls.log'"
echo "1.00 1 1 1/1 1" > ${W}/loadavg
check "guard SIGCONTs the unit"  "waitfor 'grep -q \"systemctl --user kill -s SIGCONT osa-study-sd1.service\" ${FAKE}/calls.log'"
echo exited > ${FAKE}/unit.osa-study-sd1
check "a finished unit (RemainAfterExit) records its status" "waitfor 'grep -q \"rc\\\": \\\"4\" ${W}/root/sd1/study.json'"
${STUDY} stop sd1 >/dev/null
check "stop resets the unit"     "grep -q 'systemctl --user reset-failed osa-study-sd1.service' ${FAKE}/calls.log"
check "stop stops the unit"      "grep -q 'systemctl --user stop osa-study-sd1.service' ${FAKE}/calls.log"

if [ "${OSA_STUDY_SMOKE:-0}" = 1 ]; then
    echo "--- ONE real podman smoke run"
    export PATH=${PATH#${BIN}:}; unset OSA_STUDY_BACKEND OSA_STUDY_CGROUP_ROOT OSA_STUDY_LOADAVG FAKE
    export OSA_STUDY_ROOT=${W}/real OSA_STUDY_GUARD_SEC=1 OSA_STUDY_DATA=${D}
    ${STUDY} run --name smoke -- sh -c 'python3 -c "print(1)"; echo cpu.max=$(cat /sys/fs/cgroup/cpu.max) memory.max=$(cat /sys/fs/cgroup/memory.max) pids.max=$(cat /sys/fs/cgroup/pids.max) nice=$(nice) io=$(ionice); ls /osa_data/trading/webull | wc -l; touch /osa_data/x 2>&1 | grep -c Read-only; touch /study/src/x 2>&1 | grep -c Read-only; touch /study/out/written && echo out-ok; python3 -c "import urllib.request as u; u.urlopen(\"http://1.1.1.1\", timeout=3)" 2>&1 | tail -1' 2>&1 | sed 's/^/     /'
    waitfor "grep -q 'state\": \"exited' ${W}/real/smoke/guard.json 2>/dev/null" || sleep 5
    waitfor "grep -q 'state\": \"exited' ${W}/real/smoke/guard.json 2>/dev/null"
    LOGS=$(${STUDY} logs smoke); echo "${LOGS}" | sed 's/^/     /'
    check "smoke: printed 1"            "echo \"\${LOGS}\" | grep -qx 1"
    check "smoke: limits applied"       "echo \"\${LOGS}\" | grep -q 'cpu.max=200000 100000 memory.max=6442450944 pids.max=512 nice=19 io=idle'"
    check "smoke: broker folder empty"  "echo \"\${LOGS}\" | sed -n 3p | grep -qx 0"
    check "smoke: data + src read-only" "echo \"\${LOGS}\" | sed -n 4,5p | tr '\n' ' ' | grep -q '^1 1 '"
    check "smoke: out writable"         "echo \"\${LOGS}\" | grep -qx out-ok && [ -f ${W}/real/smoke/out/written ]"
    check "smoke: no network"           "echo \"\${LOGS}\" | grep -qi 'unreachable\\|URLError\\|Errno'"
    ${STUDY} stop smoke >/dev/null
    check "smoke: cleaned up"           "! podman inspect osa-study-smoke >/dev/null 2>&1 && [ ! -d ${W}/real/smoke/src ]"
fi

echo "== ${pass} passed, ${fail} failed"
[ ${fail} = 0 ]
