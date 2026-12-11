#!/bin/bash
# automate/osa_upload.sh with a fake rsync (no network): pause file, hold after a refused ssh, one shared ssh
# connection, retries; and the SIP screener's detached upload (no run waits on it).
#   automate/tests/run_osa_upload_tests.sh

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

HERE=$(cd "$(dirname "$0")/../.." && pwd)
T=$(mktemp -d); trap 'rm -rf "${T}"' EXIT
PASS=0; FAIL=0
ok()  { PASS=$((PASS + 1)); echo "ok   - $1"; }
bad() { FAIL=$((FAIL + 1)); echo "FAIL - $1"; }
mkdir -p ${T}/bin ${T}/var ${T}/src
echo x > ${T}/src/f.txt
cat > ${T}/bin/rsync <<'R'
#!/bin/bash
echo "$@" >> "${FAKE_CALLS}"
case "${FAKE_MODE}" in
    ok)      exit 0 ;;
    refused) echo "ssh: connect to host h port 2222: Connection refused" >&2; echo "rsync error: unexplained error (code 255)" >&2; exit 255 ;;
    drop)    echo "Connection reset by peer" >&2; exit 255 ;;
    slow)    sleep 3; exit 0 ;;
esac
R
chmod +x ${T}/bin/rsync
export PATH=${T}/bin:${PATH} FAKE_CALLS=${T}/calls OSAvar=${T}/var HOME=${T} OSA_UPLOAD_WAIT=0 OSA_UPLOAD_RETRIES=2
unset LOGFILE OSA_UPLOAD_KEY OSA_UPLOAD_PREFIX DRSECRETS_DIR
mkdir -p ${T}/.ssh
run() { ( source ${HERE}/automate/osa_upload.sh; osa_upload ${T}/src . ) > ${T}/out 2>&1; echo $?; }
calls() { [ -f ${FAKE_CALLS} ] && wc -l < ${FAKE_CALLS} || echo 0; }

# 1. a good upload: one call, shared-connection options in the ssh command, no temp file left
rm -f ${FAKE_CALLS}; export FAKE_MODE=ok TMPDIR=${T}/tmp; mkdir -p ${TMPDIR}
rc=$(run); [ "${rc}" == 0 ] && [ "$(calls)" == 1 ] && ok "good upload: exit 0, one rsync" || bad "good upload rc=${rc} calls=$(calls)"
grep -q "ControlMaster=auto" ${FAKE_CALLS} && grep -q "ControlPersist=600" ${FAKE_CALLS} && ok "ssh shares one connection (ControlMaster auto)" || bad "no ControlMaster options"
[ -z "$(ls ${TMPDIR})" ] && ok "no temp file left after a good upload" || bad "temp files left: $(ls ${TMPDIR})"
rm -f ${FAKE_CALLS}; rc=$(OSA_UPLOAD_MUX=0 run); ! grep -q ControlMaster ${FAKE_CALLS} && ok "OSA_UPLOAD_MUX=0: no shared connection" || bad "MUX=0 still shares"
# the socket path fits a Unix socket name even with a long HOME (11/10: 125 bytes, every upload failed)
rm -f ${FAKE_CALLS}; rc=$(run)
cp=$(grep -o 'ControlPath=[^ ]*' ${FAKE_CALLS} | head -1 | cut -d= -f2 | sed 's/%C/xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx/')
[ -n "${cp}" ] && [ $(( ${#cp} + 17 )) -le 107 ] && ok "ControlPath fits a Unix socket (${#cp}+17 bytes)" || bad "ControlPath too long: ${cp}"
LONGHOME=${T}/$(printf 'h%.0s' $(seq 1 90)); mkdir -p ${LONGHOME}/.ssh
rm -f ${FAKE_CALLS}; rc=$(HOME=${LONGHOME} run)
cp=$(grep -o 'ControlPath=[^ ]*' ${FAKE_CALLS} | head -1 | cut -d= -f2 | sed 's/%C/xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx/')
[ "${rc}" == 0 ] && [ -n "${cp}" ] && [ $(( ${#cp} + 17 )) -le 107 ] && ok "a 90+ byte HOME still gets a short ControlPath" || bad "long HOME: rc=${rc} cp=${cp}"
rm -f ${FAKE_CALLS}; rc=$(OSA_UPLOAD_MUX_DIR=${T}/$(printf 'd%.0s' $(seq 1 80)) run)
! grep -q ControlMaster ${FAKE_CALLS} && [ "${rc}" == 0 ] && grep -q "one connection per upload" ${T}/out && ok "a too-long mux folder falls back to one connection per upload" || bad "long mux dir: rc=${rc}"

# 2. pause file: no rsync, exit 0, logged
rm -f ${FAKE_CALLS}; touch ${T}/var/osa_upload.off
rc=$(run); [ "${rc}" == 0 ] && [ "$(calls)" == 0 ] && grep -q "Upload paused" ${T}/out && ok "pause file: no connection, exit 0" || bad "pause rc=${rc} calls=$(calls)"
rm -f ${T}/var/osa_upload.off

# 3. refused: one attempt only, hold file written, the next upload skips without connecting
rm -f ${FAKE_CALLS}; export FAKE_MODE=refused
rc=$(run); [ "${rc}" == 255 ] && [ "$(calls)" == 1 ] && ok "refused: exit 255 after one attempt (no retries)" || bad "refused rc=${rc} calls=$(calls)"
[ -s ${T}/var/osa_upload.refused ] && ok "refused: hold file written" || bad "no hold file"
rm -f ${FAKE_CALLS}; export FAKE_MODE=ok
rc=$(run); [ "${rc}" == 255 ] && [ "$(calls)" == 0 ] && grep -q "Upload held" ${T}/out && ok "held: the next upload does not connect" || bad "held rc=${rc} calls=$(calls)"
echo $(( $(date +%s) - 700 )) > ${T}/var/osa_upload.refused
rc=$(run); [ "${rc}" == 0 ] && [ "$(calls)" == 1 ] && ok "hold over after OSA_UPLOAD_REFUSED_HOLD: uploads again" || bad "after hold rc=${rc} calls=$(calls)"
rm -f ${T}/var/osa_upload.refused
[ -z "$(ls ${TMPDIR})" ] && ok "no temp file left after a refusal" || bad "temp files left: $(ls ${TMPDIR})"

# 4. any other ssh failure still retries (2 retries = 3 attempts), no hold file
rm -f ${FAKE_CALLS}; export FAKE_MODE=drop
rc=$(run); [ "${rc}" == 255 ] && [ "$(calls)" == 3 ] && [ ! -e ${T}/var/osa_upload.refused ] && ok "dropped connection: retried, no hold" || bad "drop rc=${rc} calls=$(calls)"

# 5. the screener's upload under the manager: detached, the script ends before the upload; one at a time
S=${T}/screener.sh
python3 - "${HERE}/automate/osa_sip_screener.sh" "${S}" <<'PY'
import sys
s = open(sys.argv[1]).read()
start = s.index('function osa_sip_upload_all')
end = s.index('echo "Finished at')
open(sys.argv[2], 'w').write('#!/bin/bash\nRC=0\nSTAMP=t$$\n' + s[start:end] + 'echo "end ${RC}"\nexit ${RC}\n')
PY
export OSA_PUBLIC_REPO=${HERE} OSAlogs=${T}/logs OSAscreeners=${T}/src OSAall_stocks=${T}/src OSAdata=${T} LOGFILE=${T}/run.log
mkdir -p ${OSAlogs}; export FAKE_MODE=slow OSA_SIP_PROGRESS_FILE=${T}/progress.json
rm -f ${FAKE_CALLS}
t0=$(date +%s); bash ${S} > ${T}/s1 2>&1; rc=$?; t1=$(date +%s)
[ ${rc} == 0 ] && [ $((t1 - t0)) -lt 2 ] && grep -q "started in the background" ${T}/s1 && ok "manager run: upload detached, run ends at once" || bad "detach rc=${rc} took $((t1 - t0))s"
bash ${S} > ${T}/s2 2>&1
sleep 1; grep -q "previous upload is still running" ${OSAlogs}/osa_sip_end_upload.log && ok "second upload skipped while the first runs" || bad "no skip line: $(cat ${OSAlogs}/osa_sip_end_upload.log)"
for i in $(seq 1 20); do grep -q "upload ended, exit 0" ${OSAlogs}/osa_sip_end_upload.log && break; sleep 0.5; done
grep -q "upload ended, exit 0" ${OSAlogs}/osa_sip_end_upload.log && ok "detached upload finished (exit 0, logged)" || bad "detached upload did not end: $(cat ${OSAlogs}/osa_sip_end_upload.log)"
pg_main=$(ps -o pgid= $$ | tr -d ' ')
export FAKE_MODE=slow; bash ${S} > /dev/null 2>&1; sleep 0.5
up=$(pgrep -f "${T}/bin/rsync" | head -1); [ -n "${up}" ] && [ "$(ps -o pgid= ${up} | tr -d ' ')" != "${pg_main}" ] && ok "detached upload runs in its own process group" || bad "upload pgid same as caller (or not running)"
sleep 3.5
# 6. without the manager (or OSA_SIP_UPLOAD_DETACH=0): in the run, a failure fails the run
export FAKE_MODE=drop OSA_UPLOAD_RETRIES=0; unset OSA_SIP_PROGRESS_FILE
bash ${S} > ${T}/s3 2>&1; rc=$?
[ ${rc} == 1 ] && grep -q "end 1" ${T}/s3 && ok "no manager: upload in the run, failure gives RC 1" || bad "inline rc=${rc}"
export OSA_SIP_PROGRESS_FILE=${T}/progress.json OSA_SIP_UPLOAD_DETACH=0
bash ${S} > ${T}/s4 2>&1; rc=$?
[ ${rc} == 1 ] && ok "OSA_SIP_UPLOAD_DETACH=0: in the run as before" || bad "DETACH=0 rc=${rc}"
echo; echo "${PASS} passed, ${FAIL} failed"
[ ${FAIL} -eq 0 ]
