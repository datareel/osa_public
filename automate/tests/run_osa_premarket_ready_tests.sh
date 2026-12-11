#!/bin/bash
# osa_premarket_ready.sh (python/osa_sip/osa_sip/premarket_ready.py) + the premarket_ready step, fully offline: a
# scratch OSAdata / OSAvar / OSAetc / OSAproc, a scratch git checkout with a local bare "server" remote, fakes on PATH for
# crontab, df, curl, pgrep and ssh, fake trader / keys / objrepl scripts, a fake /proc for the news worker's RSS, and
# stand-in manager processes (copies of sleep named like the C++ managers, killed at the end). No real crontab,
# broker, network, ~/osa_data or live checkout is touched.
#   env -u DISPLAY -u WAYLAND_DISPLAY automate/tests/run_osa_premarket_ready_tests.sh

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$(cd "${HERE}/../.." && pwd)
pass=0; fail=0
W=$(mktemp -d)
PIDS=()
cleanup() { for p in "${PIDS[@]}"; do kill "${p}" 2>/dev/null; done; rm -rf "${W}"; }
trap cleanup EXIT
ok()  { echo "ok   $1"; pass=$((pass+1)); }
bad() { echo "FAIL $1"; fail=$((fail+1)); }
check() { if eval "$2"; then ok "$1"; else bad "$1"; fi; }

for v in OSAdata OSA_DATA OSAvar OSAetc OSAlogs OSAproc OSAdb OSA_CORE OSA_STEPS_DIR OSA_STEPS_VAR OSA_STEP_ID \
         OSA_STEP_RESULTS DRTRADE_GATE OSA_READY_NOW OSA_READY_CALENDAR_NOW OSA_CORE_MAIN_DATA OSA_SIP_MANAGER_DIR FINVIZ_AUTH_TOKEN \
         OSA_TRADING_DISABLED OSA_DEV_DATA OSA_CORE_ENGINE_DIR; do unset ${v}; done
export OSAdata=${W}/data OSA_DATA=${W}/data
# a git identity for the scratch checkout's commits and annotated tags (check 4's `git tag -a`): a scratch HOME has none
export GIT_AUTHOR_NAME=t GIT_AUTHOR_EMAIL=t@t GIT_COMMITTER_NAME=t GIT_COMMITTER_EMAIL=t@t
export OSAvar=${W}/data/var OSAetc=${W}/data/etc OSAlogs=${W}/data/logs OSAproc=${W}/data/proc
export OSA_PYTHON_HOME=${REPO}/python
D=${W}/data
# DEV's root (12/04/2026): the core engine's state is DEV's, $OSA_DEV_DATA/var/osa_core_engine (python/osa_devdb.py
# engine_dir), never the main root's var/osa_core_engine (production's)
export OSA_DEV_DATA=${W}/dev
E=${OSA_DEV_DATA}/var/osa_core_engine
mkdir -p ${W}/bin ${W}/x/cpp/bin ${OSAvar} ${OSAetc} ${OSAlogs} ${OSAproc}
SECRET_TOKEN=SeCrEtToKeN0123456789 SECRET_ACCT=ACCT98765432 SECRET_FINVIZ=FvZsEcReT555

# --- the scratch checkout (OSA_PUBLIC_REPO) with a bare server remote, a prod tag, a bin dir and a settings.py
C=${W}/repo
mkdir -p ${C}/bash/env ${C}/automate ${C}/cpp/bin ${C}/python/osa_sip/osa_sip/broker
cp ${REPO}/bash/env/set_vars.sh ${REPO}/bash/env/make_osa_dirs.sh ${C}/bash/env/
echo '# settings.py (12/10/2026: no LIVE_ENABLED; check 6 reads the live switches)' > ${C}/python/osa_sip/osa_sip/broker/settings.py
printf 'bin1\n' > ${C}/cpp/bin/osa_sip_manager; printf 'bin2\n' > ${C}/cpp/bin/osa_market
( cd ${C} && git init -q -b master && git -c user.email=t@t -c user.name=t add -A && \
  git -c user.email=t@t -c user.name=t commit -qm one && git tag osa-prod-20261111.1 && \
  git init -q --bare ${W}/remote.git && git remote add server ${W}/remote.git && git push -q server master --tags ) || exit 1
export OSA_PUBLIC_REPO=${C}
HEAD=$(git -C ${C} rev-parse HEAD)

# --- fakes on PATH
export FAKE_CT=${W}/crontab CALLS=${W}/calls.log FAKE_DF_KB=52428800 FAKE_CURL=200 FAKE_PGREP=4242
cat > ${W}/bin/crontab <<'EOF'
#!/bin/bash
if [ "$1" == "-l" ]; then cat "${FAKE_CT}"; else echo "crontab $*" >> "${CALLS}"; exit 1; fi
EOF
cat > ${W}/bin/df <<'EOF'
#!/bin/bash
echo "Filesystem 1024-blocks Used Available Capacity Mounted on"
echo "/dev/fake 999999999 1 ${FAKE_DF_KB} 50% /"
EOF
cat > ${W}/bin/curl <<'EOF'
#!/bin/bash
echo "curl $*" >> "${CALLS}"
printf '%s' "${FAKE_CURL}"; [ "${FAKE_CURL}" == "000" ] && exit 6; exit 0
EOF
cat > ${W}/bin/pgrep <<'EOF'
#!/bin/bash
[ -n "${FAKE_PGREP}" ] && echo "${FAKE_PGREP}"; [ -n "${FAKE_PGREP}" ]
EOF
cat > ${W}/bin/ssh <<'EOF'
#!/bin/bash
echo "ssh ${@:1:5}" >> "${CALLS}"
[ "${FAKE_SSH_DOWN:-0}" == "1" ] && exit 255
echo "HEAD ${FAKE_AWS_HEAD}"; echo "DIRTY ${FAKE_AWS_DIRTY:-0}"; echo "GXREPL 777"
echo "MD5 ${FAKE_AWS_MD5:-aaaa} osa_market"
echo "BMD5 aaaa osa_market"
echo "SW osa_sip_manager cpp"; echo "SW osa_news_manager cpp"
echo "CH osa_sip_manager.choice ${FAKE_AWS_CHOICE:-cpp} (OSA_MANAGER)"; echo "CH osa_news_manager.choice cpp (x)"
echo "CH osa_sip_trader_manager_dry_run.choice python (stale)"
[ -n "${FAKE_AWS_FB}" ] && echo "FB ${FAKE_AWS_FB}"
B=$(awk '/^btime/ {print $2}' /proc/stat)
echo "BTIME ${B} 100"
echo "EXE regression_sip 4001 100 $(( B - 10 )) /r/git/osa_public/cpp/bin/osa_sip_regression_manager${FAKE_AWS_EXE_DEL}"
echo "EXE gxrepl 4002 100 $(( B + ${FAKE_AWS_CT_ADD:-0} )) /r/git/osa_public/cpp/bin/gxrepl"
echo "EXE gxrepl 4003 100 $(( B + 999999 )) /r/wt/test/build/gxrepl"
echo "HOST aws-host"
echo "APPLIES ${FAKE_AWS_APPLIES:-0 3}"
# the workstation's record, mirrored into AWS's osa_data/etc (DRCM): must never count for AWS
echo "RECORD /r/osa_data/etc/osa_ready/install_record.json"
echo '{"host": "primary-host", "git_head": "x", "files": {"osa_market": "ws-built-md5"}}'; echo; echo ENDRECORD
[ "${FAKE_AWS_NORECORD:-0}" == "1" ] || { echo "RECORD /r/.config/osa_ready/install_record.json"
    echo '{"host": "aws-host", "git_head": "x", "files": {"osa_market": "aaaa"}}'; echo; echo ENDRECORD; }
true
EOF
cat > ${W}/bin/fake_trader.sh <<EOF
#!/bin/bash
echo "trader \$*" >> "\${CALLS}"
n=\$(( \$(cat "\${CALLS}.n" 2>/dev/null || echo 0) + 1 )); echo \${n} > "\${CALLS}.n"
if [ "\${FAKE_TRADER_RC:-0}" != "0" ] || [ "\${n}" -le "\${FAKE_TRADER_FAIL_FIRST:-0}" ]; then
    echo "Traceback (most recent call last):"
    echo "BrokerError: 429 too many requests for account ${SECRET_ACCT} key=${SECRET_TOKEN} order 5551234567"
    exit \${FAKE_TRADER_RC:-0}
fi
echo "paper: account ${SECRET_ACCT}, settled cash 1000.0, 0 positions, kill switch clear"
echo "  broker API webull: account type CASH (record fields: user=${SECRET_ACCT})"
echo "  open orders at Webull: 0"
echo "  host api.fake, token store webull/paper/token, read-only"
if [ "\${FAKE_2FA_OFF:-0}" == "1" ]; then echo "  2FA token: off (2FA is off for this app)"; else echo "  2FA token: expires \${FAKE_TOKEN_EXP} status NORMAL"; fi
EOF
cat > ${W}/bin/fake_keys.sh <<EOF
[ "\${FAKE_NO_FINVIZ:-0}" == "1" ] || export FINVIZ_AUTH_TOKEN=${SECRET_FINVIZ}
echo "loaded ${SECRET_FINVIZ}"
EOF
# the gxObjRepl hub check (`objrepl check ROOT`, check 16; gxrepl retired 11/19)
cat > ${W}/bin/fake_objrepl <<'EOF2'
#!/bin/bash
echo "objrepl $*" >> "${CALLS}"
case "${FAKE_HUB:-OK}" in
  OK) echo "OK 11 databases, seq 42, 0 quarantined"; exit 0 ;;
  WARN) echo "WARN lag 500 records"; exit 0 ;;
  *) echo "FAIL ${FAKE_HUB}"; exit 1 ;;
esac
EOF2
chmod +x ${W}/bin/*
export PATH=${W}/bin:${PATH}
export OSA_READY_OBJREPL=${W}/bin/fake_objrepl OSA_OBJREPL_HUB=${W}/hubdir
export OSA_READY_TRADER=${W}/bin/fake_trader.sh OSA_READY_KEYS=${W}/bin/fake_keys.sh
export OSA_READY_PROC=${W}/proc OSA_READY_SSH_HOST=aws-fake
export OSA_READY_RECORD=${W}/home_config/osa_ready/install_record.json   # never the real ~/.config
export OSA_READY_REMEDY_WAIT=6 FAKE_AWS_HEAD=${HEAD} OSA_READY_TRADER_RETRY_SEC=0
export OSA_READY_URLS="Yahoo=https://y.invalid/ Finviz=https://f.invalid/ Alpaca=https://a.invalid/"
cat > ${W}/bin/fake_config_sync.sh <<'EOF2'
#!/bin/bash
if [ "${FAKE_CS_DIFF:-0}" == "1" ]; then
    echo "MISSING_TARGET .config/osa/webull.env x"; echo "== 3 files: 2 same, 0 newer on the source, 0 newer on the target, 1 missing on the target, 0 only on the target"; exit 1
fi
echo "== 3 files: 3 same, 0 newer on the source, 0 newer on the target, 0 missing on the target, 0 only on the target"
EOF2
chmod +x ${W}/bin/fake_config_sync.sh
export OSA_READY_CONFIG_SYNC=${W}/bin/fake_config_sync.sh
mkdir -p ${W}/proc/4242 && printf 'Name:\tpython3\nVmRSS:\t  204800 kB\n' > ${W}/proc/4242/status

# --- the crontab: the OSA block with every ensure line (pointing at fake ensure scripts that log their call)
for n in osa_sip_manager osa_sip_trader_manager osa_news_manager osa_sip_regression_manager osa_core_engine osa_objrepl \
         osa_scheduled_steps; do
    printf '#!/bin/bash\necho "ensure %s $*" >> "%s"\n' "${n}" "${CALLS}" > ${W}/x/${n}.sh
done
cat >> ${W}/x/osa_news_manager.sh <<EOF
setsid ${W}/x/cpp/bin/osa_news_manager 600 > /dev/null 2>&1 < /dev/null &
echo \$! > ${D}/var/osa_news_manager/manager.lock
EOF
chmod +x ${W}/x/*.sh
write_crontab() {
    { echo "# >>> OSA crontab (managed block: keep these marker lines)"
      echo "CRON_TZ=America/New_York"
      echo "* * * * *   ${W}/x/osa_sip_manager.sh ensure &> /dev/null"
      echo "* * * * *   ${W}/x/osa_trader_manager.sh --mode paper ensure &> /dev/null"
      echo "* * * * *   ${W}/x/osa_news_manager.sh ensure &> /dev/null"
      echo "* * * * *   ${W}/x/osa_sip_regression_manager.sh --model sip ensure &> /dev/null"
      echo "* * * * *   ${W}/x/osa_sip_regression_manager.sh --model sip_trader ensure &> /dev/null"
      echo "* * * * *   ${W}/x/osa_hold_manager.sh --model tam ensure &> /dev/null"
      echo "* * * * *   ${W}/x/osa_hold_manager.sh --model fam ensure &> /dev/null"
      echo "* * * * *   ${W}/x/osa_core_engine.sh ensure &> /dev/null"
      echo "* * * * *   ${W}/x/osa_objrepl.sh hub primary &> /dev/null"
      echo "*/5 * * * * ${W}/x/osa_objrepl.sh send &> /dev/null"
      echo "* * * * *   ${W}/x/osa_scheduled_steps.sh run &> /dev/null"
      echo "0 22 * * sun,mon,tue,wed,thu  true osa_premarket_ready.sh || exit 0; /x/osa_premarket_ready_cron.sh &> /dev/null"
      echo "30 2,3 * * mon,tue,wed,thu,fri  true osa_premarket_ready.sh || exit 0; /x/osa_premarket_ready_cron.sh &> /dev/null"
      echo "# <<< OSA crontab"; } > ${FAKE_CT}
}
write_crontab

# --- the replication hub: its node, a spool per listed database, and hub.lock held like osa_objrepl.sh hub primary
mkdir -p ${D}/db/objrepl/hub ${D}/db/objrepl/spool/news ${D}/db/objrepl/spool/realtime ${D}/flags ${W}/hubdir
echo "node ws" > ${D}/db/objrepl/hub/objrepl.conf
printf 'db/news\ndb/realtime   # the realtime store\n' > ${D}/flags/replicate
hub_hold() { ( flock -n 9 && exec sleep 600 ) 9>> ${W}/hubdir/hub.lock & HUBPID=$!; PIDS+=(${HUBPID}); sleep 0.3; }
hub_hold

# --- stand-in C++ managers: copies of sleep named cpp/bin/osa_*, their lock files and heartbeats
start_proc() {   # start_proc NAME LOCKFILE
    cp /usr/bin/sleep ${W}/x/cpp/bin/$1 2>/dev/null
    ${W}/x/cpp/bin/$1 600 & PIDS+=($!)
    mkdir -p "$(dirname "$2")"; echo $! > "$2"
}
mkdir -p ${D}/var/osa_regression_manager ${E}/run ${E}/main ${D}/etc/osa_manager \
         ${D}/var/osa_sip_trader_manager/paper
start_proc osa_sip_manager ${D}/var/osa_sip_manager/manager.lock
start_proc osa_sip_trader_manager ${D}/var/osa_sip_trader_manager/paper/manager.lock
start_proc osa_news_manager ${D}/var/osa_news_manager/manager.lock
start_proc osa_sip_regression_manager ${D}/var/osa_regression_manager/sip/manager.lock
start_proc osa_sip_regression_manager ${D}/var/osa_regression_manager/sip_trader/manager.lock
# the TAM / FAM hold managers: the Python twin here (a copy of sleep named python3, osa_hold.manager in its cmdline)
# in DEV's root ($OSA_DEV_DATA/var/osa_hold_manager/<model>, 12/04/2026), never the main root's var
cp /usr/bin/sleep ${W}/x/python3       # copied once: a later copy would change its ctime under a running one (check 18)
start_hold() {   # start_hold MODEL
    mkdir -p ${OSA_DEV_DATA}/var/osa_hold_manager/$1
    ( exec -a "python3 -m osa_hold.manager --model $1 start --foreground" ${W}/x/python3 600 ) & PIDS+=($!)
    echo $! > ${OSA_DEV_DATA}/var/osa_hold_manager/$1/manager.lock
}
start_hold tam; start_hold fam
start_proc market_feed ${E}/run/feed.pid
start_proc osa_core_eval ${E}/run/main.pid
start_proc osa_market ${E}/run/market.pid
sleep 600 & PIDS+=($!); INGEST=$!
echo "[{\"tag\": \"osa_ingest\", \"pid\": ${INGEST}}]" > ${D}/var/osa_news_manager/children.json
for n in osa_sip_manager osa_sip_trader_manager_paper osa_news_manager osa_sip_regression_manager_sip \
         osa_sip_regression_manager_sip_trader; do echo cpp > ${D}/etc/osa_manager/${n}
    mkdir -p ${D}/var/osa_manager; echo "cpp (${D}/etc/osa_manager/${n})" > ${D}/var/osa_manager/${n}.choice; done
echo "python (OSA_MANAGER)" > ${D}/var/osa_manager/osa_sip_trader_manager_dry_run.choice   # stale, no switch file
beat() { for d in osa_sip_manager osa_sip_trader_manager/paper osa_news_manager osa_regression_manager/sip \
                  osa_regression_manager/sip_trader; do touch ${D}/var/${d}/heartbeat; done
         touch ${OSA_DEV_DATA}/var/osa_hold_manager/{tam,fam}/heartbeat   # DEV's hold managers (12/04/2026)
         date +%s > ${E}/main/heartbeat; }
beat

# --- data: registry + cores (DEV's: $OSA_DEV_DATA/cores since 12/04/2026), SIP manager config, paper settings, histories,
# token, steps queue
mkdir -p ${OSA_DEV_DATA}/cores ${D}/trading/webull/paper/token ${D}/etc/osa_sip_manager ${D}/etc/osa_steps
python3 - ${D} ${OSA_DEV_DATA} <<'PY'
import json, os, sys, time
d, dev = sys.argv[1], sys.argv[2]
cores = ['candles', 'china_timing', 'claude_ai', 'personal', 'news_trader']
json.dump({'cores': dict({c: {'node': '', 'owner': ''} for c in cores}, public={'node': '', 'owner': ''}),
           'production': 'public'}, open(os.path.join(dev, 'cores', 'registry.json'), 'w'))
for c in cores:
    os.makedirs(os.path.join(dev, 'cores', c, 'var'), exist_ok=True)
    json.dump({'name': c, 'base': 'public', 'role': 'dev', 'run_mode': 'virtual'},
              open(os.path.join(dev, 'cores', c, 'core.json'), 'w'))
for c in ('china_timing', 'claude_ai'):
    open(os.path.join(dev, 'cores', c, 'var', 'managers.off'), 'w').write('off\n')
json.dump({'holidays': ['2026-11-26', '2026-12-25', '2027-01-01'], 'early_closes': {'2026-11-27': '13:00'}},
          open(os.path.join(d, 'etc', 'osa_sip_manager', 'config.json'), 'w'))
json.dump({}, open(os.path.join(d, 'trading', 'trade_settings_paper.json'), 'w'))
now = time.time()
open(os.path.join(d, 'var', 'osa_sip_manager', 'history.jsonl'), 'w').write(json.dumps(
    {'kind': 'cadence', 'result': 'ok', 'rc': 2, 'start': now - 300, 'end': now - 200}) + '\n')
open(os.path.join(d, 'var', 'osa_sip_trader_manager', 'paper', 'history.jsonl'), 'w').write(json.dumps(
    {'kind': 'cycle', 'result': 'ok', 'rc': 0, 'start': now - 100, 'end': now - 90}) + '\n')
json.dump({'version': 1, 'next_id': 2, 'steps': [
    {'id': 1, 'time': '2030-01-02 03:30', 'ts': time.mktime((2030, 1, 2, 3, 30, 0, 0, 0, -1)), 'step': 'report',
     'args': [], 'status': 'pending'}]}, open(os.path.join(d, 'etc', 'osa_steps', 'steps.json'), 'w'))
PY
EXP=$(( ($(date +%s) + 30 * 86400) * 1000 ))
export FAKE_TOKEN_EXP=${EXP}     # the 2FA token is in the encrypted key store: the trader's check line gives its expiry

READY=${REPO}/automate/osa_premarket_ready.sh
run_ready() { OUT=$(${READY} --no-write "$@" 2>&1); RC=$?; }
row() { printf '%s\n' "${OUT}" | grep -E "^[A-Z]{4} +$1 "; }
is() { row "$1" | grep -q "^$2 "; }
nosecret() { ! grep -qE "${SECRET_TOKEN}|${SECRET_ACCT}|${SECRET_FINVIZ}" <<< "$1"; }

# --- the record, then the all-PASS baseline. The calendar (check 9) is pinned to a weekday pre-market time so the
# baseline does not depend on the real clock (it used to fail on Friday evenings and weekends); the real-clock and
# weekend cases are checked under '9 calendar' below.
export OSA_READY_CALENDAR_NOW="2026-11-17 03:30"
OUT=$(${READY} --record 2>&1)
check "--record writes the node-local record (md5 of each program, HEAD, host), not into osa_data/etc" \
    'python3 -c "import json,socket; r=json.load(open(\"${OSA_READY_RECORD}\")); assert r[\"git_head\"]==\"${HEAD}\" and len(r[\"files\"])==2 and r[\"host\"]==socket.gethostname().split(\".\")[0]" && [ ! -e ${OSAetc}/osa_ready/install_record.json ]'
run_ready
check "baseline: 19 rows, all PASS, exit 0 (the stale dry_run .choice ignored)" '[ ${RC} -eq 0 ] && [ $(grep -cE "^PASS +[0-9]+ " <<< "${OUT}") -eq 19 ]'
[ ${RC} -eq 0 ] || printf "%s\n" "${OUT}" | grep -v "^PASS" | sed "s/^/    /"
check "  a summary line READY" 'grep -q "^== READY: 19 pass, 0 warn, 0 fail" <<< "${OUT}"'
check "  the trader check ran read-only (check --mode paper)" 'grep -q "^trader check --mode paper$" ${CALLS}'
check "  nothing secret in the output (token, account id, Finviz value)" 'nosecret "${OUT}"'
check "  --no-write wrote no result" '[ ! -e ${OSAproc}/admin/premarket_ready.json ]'

OUT=$(${READY} --json 2>&1); RC=$?
check "--json: valid JSON, 19 checks, ready true; the result files written" 'python3 -c "import json,sys; d=json.loads(sys.stdin.read()); assert d[\"ready\"] and len(d[\"checks\"])==19" <<< "${OUT}" && [ -f ${OSAproc}/admin/premarket_ready.json ] && grep -q "READY" ${OSAproc}/admin/premarket_ready.txt'
check "  nothing secret in the JSON or the files" 'nosecret "${OUT}" && nosecret "$(cat ${OSAproc}/admin/premarket_ready.*)"'

# --- 19 config sync
FAKE_CS_DIFF=1 run_ready
check "19 config sync: a difference is a WARN with the sync command, still READY" 'grep -qE "^WARN +19 config sync +.*webull.env.*osa_config_sync.sh sync --run" <<< "${OUT}" && [ ${RC} -eq 0 ]'

# --- 1 crontab
sed -i 's|^\* \* \* \* \*   \(.*osa_trader_manager.sh\)|#HALT_1111# * * * * *   \1|' ${FAKE_CT}
run_ready
check "1 FAIL: a #HALT_ line (and the trader ensure not active); exit 1" 'is " 1" FAIL && row " 1" | grep -q "HALT_" && row " 1" | grep -q "trader paper" && [ ${RC} -eq 1 ]'
write_crontab; echo "#OSA_PAUSED# * * * * * x" >> ${FAKE_CT}; run_ready
check "1 FAIL: an #OSA_PAUSED# line" 'is " 1" FAIL && row " 1" | grep -q OSA_PAUSED'
write_crontab; sed -i '/<<< OSA crontab/d' ${FAKE_CT}; run_ready
check "1 FAIL: a block marker missing" 'is " 1" FAIL && row " 1" | grep -q markers'
write_crontab; sed -i '/osa_objrepl.sh hub primary/d' ${FAKE_CT}; run_ready
check "16 FAIL: the hub primary cron line missing (check 1 no longer wants a gxrepl line)" 'is "16" FAIL && row "16" | grep -q "no active osa_objrepl.sh hub primary cron line" && is " 1" PASS'
write_crontab; sed -i '/osa_objrepl.sh send/d' ${FAKE_CT}; run_ready
check "16 FAIL: the send cron line missing" 'is "16" FAIL && row "16" | grep -q "no active osa_objrepl.sh send cron line"'
write_crontab; sed -i 's|^30 2,3 \(.*premarket_ready\)|30 3 \1|' ${FAKE_CT}; run_ready
check "1 WARN (not FAIL): the 02:30 readiness run gone (03:30 kept); exit 0" 'is " 1" WARN && row " 1" | grep -q "readiness line not active: 02:30 (" && [ ${RC} -eq 0 ]'
write_crontab; sed -i 's|^0 22 \(.*premarket_ready\)|#0 22 \1|' ${FAKE_CT}; run_ready
check "1 WARN: the 22:00 readiness line commented out" 'is " 1" WARN && row " 1" | grep -q "readiness line not active: 22:00 ("'
write_crontab; sed -i '/osa_hold_manager.sh --model fam ensure/d' ${FAKE_CT}; run_ready
check "1 FAIL: the FAM hold manager ensure line missing" 'is " 1" FAIL && row " 1" | grep -q "ensure line not active: hold fam"'
write_crontab; run_ready
check "1 PASS again" 'is " 1" PASS'

# --- 2 managers
echo python > ${D}/etc/osa_manager/osa_sip_manager; run_ready
check "2 FAIL: the SIP manager switch file is not cpp" 'is " 2" FAIL && row " 2" | grep -q "switch file says python"'
echo cpp > ${D}/etc/osa_manager/osa_sip_manager
touch -d "-10 min" ${D}/var/osa_regression_manager/sip/heartbeat; run_ready
check "2 FAIL: a stale heartbeat" 'is " 2" FAIL && row " 2" | grep -q "regression sip: heartbeat"'
beat; touch ${D}/var/osa_manager/x.fallback 2>/dev/null || { mkdir -p ${D}/var/osa_manager; touch ${D}/var/osa_manager/x.fallback; }
run_ready
check "2 FAIL: a .fallback marker" 'is " 2" FAIL && row " 2" | grep -q "x.fallback"'
rm -f ${D}/var/osa_manager/x.fallback
echo "[]" > ${D}/var/osa_news_manager/children.json; run_ready
check "2 FAIL: no osa_ingest child" 'is " 2" FAIL && row " 2" | grep -q osa_ingest'
echo "[{\"tag\": \"osa_ingest\", \"pid\": ${INGEST}}]" > ${D}/var/osa_news_manager/children.json
kill $(cat ${E}/run/market.pid); sleep 0.3; run_ready
check "2 FAIL: the core engine market not running" 'is " 2" FAIL && row " 2" | grep -q "market not running"'
start_proc osa_market ${E}/run/market.pid; beat; run_ready
check "2 PASS again" 'is " 2" PASS'
# DEV's engine (12/04/2026): the checks read $OSA_DEV_DATA/var/osa_core_engine; the main root's (production's) is
# never read: its engine.off, a stale heartbeat and dead pids there change nothing, DEV's engine.off is a FAIL
P=${D}/var/osa_core_engine
mkdir -p ${P}/run ${P}/main; touch ${P}/engine.off; echo 999999 > ${P}/run/feed.pid; echo 1 > ${P}/main/heartbeat
run_ready
check "2 DEV engine: the main root's var/osa_core_engine (engine.off, dead pids, old heartbeat) is not read" \
      'is " 2" PASS && ! row " 2" | grep -q "engine.off"'
touch ${E}/engine.off; run_ready
check "2 DEV engine: DEV's engine.off is a FAIL" 'is " 2" FAIL && row " 2" | grep -q "core engine: engine.off is set"'
rm -f ${E}/engine.off; echo 1 > ${E}/main/heartbeat; run_ready
check "2 DEV engine: DEV's stale main heartbeat is a FAIL" 'is " 2" FAIL && row " 2" | grep -q "main heartbeat"'
rm -rf ${P}; beat; run_ready
check "2 DEV engine: PASS again" 'is " 2" PASS'
# the hold managers (TAM / FAM, as osa_prod's MANAGERS): a row each, no switch file, the Python twin here
check "2 the hold managers have no switch file and still PASS" '[ ! -e ${D}/etc/osa_manager/osa_hold_manager ] && is " 2" PASS'
touch -d "-10 min" ${OSA_DEV_DATA}/var/osa_hold_manager/fam/heartbeat; run_ready
check "2 FAIL: a stale FAM hold manager heartbeat" 'is " 2" FAIL && row " 2" | grep -q "hold fam: heartbeat"'
beat; HOLD_PID=$(cat ${OSA_DEV_DATA}/var/osa_hold_manager/tam/manager.lock); kill ${HOLD_PID}; sleep 0.3; run_ready
check "2 FAIL: the TAM hold manager not running" 'is " 2" FAIL && row " 2" | grep -q "hold tam: not running"'
: > ${CALLS}; OUT=$(${READY} --no-write --remedy --dry-run 2>&1)
check "--remedy --dry-run: the TAM hold manager would get its own ensure line" 'grep -q "remedy: hold tam: DRY RUN would run" <<< "${OUT}" && ! grep -q "^ensure" ${CALLS}'
cp /usr/bin/sleep ${W}/x/cpp/bin/osa_hold_manager; ${W}/x/cpp/bin/osa_hold_manager 600 & PIDS+=($!)
echo $! > ${OSA_DEV_DATA}/var/osa_hold_manager/tam/manager.lock; beat; run_ready
check "2 FAIL: a hold manager on a build other than the Python twin" 'is " 2" FAIL && row " 2" | grep -q "hold tam: runs the cpp build"'
kill $(cat ${OSA_DEV_DATA}/var/osa_hold_manager/tam/manager.lock); sleep 0.3
start_hold tam; beat; run_ready
check "2 PASS with both hold managers back" 'is " 2" PASS'
# DEV's hold managers (12/04/2026): the main root's var/osa_hold_manager (production's) is never read
mkdir -p ${D}/var/osa_hold_manager/tam; echo 999999 > ${D}/var/osa_hold_manager/tam/manager.lock
touch -d "-1 hour" ${D}/var/osa_hold_manager/tam/heartbeat; run_ready
check "2 DEV hold managers: the main root's hold manager state (a dead pid, an old heartbeat) is not read" \
      'is " 2" PASS'
rm -rf ${D}/var/osa_hold_manager

# --- remedy: kill the news manager; --remedy runs only its crontab ensure line, then re-checks
NEWS_PID=$(cat ${D}/var/osa_news_manager/manager.lock); kill ${NEWS_PID}; sleep 0.3
: > ${CALLS}
OUT=$(${READY} --no-write --remedy --dry-run 2>&1)
check "--remedy --dry-run: shows the ensure, runs nothing" 'grep -q "DRY RUN would run" <<< "${OUT}" && ! grep -q "^ensure" ${CALLS}'
: > ${CALLS}
OUT=$(${READY} --no-write --remedy 2>&1); RC=$?
PIDS+=($(cat ${D}/var/osa_news_manager/manager.lock))
check "--remedy: only the news manager's ensure ran (once), no other ensure, no crontab write" \
    '[ "$(grep -c "^ensure" ${CALLS})" = 1 ] && grep -q "^ensure osa_news_manager ensure$" ${CALLS} && ! grep -q "^crontab" ${CALLS}'
check "  reported before (FAIL) and after (PASS), exit 0" 'grep -q "remedy: check 2 before FAIL" <<< "${OUT}" && grep -q "after PASS" <<< "${OUT}" && is " 2" PASS && [ ${RC} -eq 0 ]'
OUT=$(${READY} --no-write --remedy 2>&1)
check "--remedy with check 2 PASS: nothing to do" 'grep -q "remedy: check 2 PASS: nothing to do" <<< "${OUT}"'
# a halted trader is never started by the remedy
TR_PID=$(cat ${D}/var/osa_sip_trader_manager/paper/manager.lock); kill ${TR_PID}; sleep 0.3
sed -i 's|^\* \* \* \* \*   \(.*osa_trader_manager.sh\)|#HALT_1111# * * * * *   \1|' ${FAKE_CT}
: > ${CALLS}; OUT=$(${READY} --no-write --remedy 2>&1)
check "--remedy never starts a manager whose ensure line is halted" '! grep -q "^ensure" ${CALLS} && grep -q "no active crontab ensure line" <<< "${OUT}"'
write_crontab; start_proc osa_sip_trader_manager ${D}/var/osa_sip_trader_manager/paper/manager.lock; beat

# --- 3 binaries
printf 'changed\n' > ${C}/cpp/bin/osa_market; run_ready
check "3 FAIL: a program md5 differs from the record" 'is " 3" FAIL && row " 3" | grep -q "osa_market"'
printf 'bin2\n' > ${C}/cpp/bin/osa_market
mv ${OSA_READY_RECORD} ${W}/rec.json; run_ready
check "3 FAIL: no install record" 'is " 3" FAIL && row " 3" | grep -q "no install record"'
mkdir -p ${OSAetc}/osa_ready; python3 -c "import json; r=json.load(open('${W}/rec.json')); r['host']='otherhost'; json.dump(r, open('${OSAetc}/osa_ready/install_record.json','w'))"
run_ready
check "3 FAIL: a mirrored etc/ record of another host never counts" 'is " 3" FAIL && row " 3" | grep -q "no install record"'
cp ${W}/rec.json ${OSAetc}/osa_ready/install_record.json; run_ready
check "3 PASS: the old etc/ record (.35/.36) of this host still counts" 'is " 3" PASS'
rm ${OSAetc}/osa_ready/install_record.json
mv ${W}/rec.json ${OSA_READY_RECORD}; run_ready
check "3 PASS again" 'is " 3" PASS'

# --- 4 git
echo x >> ${C}/bash/env/set_vars.sh; run_ready
check "4 FAIL: a tracked file changed" 'is " 4" FAIL && row " 4" | grep -q "tracked file"'
git -C ${C} checkout -q bash/env/set_vars.sh
( cd ${C} && git -c user.email=t@t -c user.name=t commit -q --allow-empty -m two && git push -q server master )
run_ready
check "4 FAIL: HEAD is not the latest osa-prod tag" 'is " 4" FAIL && row " 4" | grep -q "osa-prod-20261111.1"'
( cd ${C} && git tag -a -m t osa-prod-20261111.10 && git push -q server --tags )
export FAKE_AWS_HEAD=$(git -C ${C} rev-parse HEAD)
OSA_READY_SSH_HOST=none run_ready
check "4 PASS: the newest tag by number (.10 > .1, annotated, peeled)" 'is " 4" PASS'
( cd ${W} && git clone -q -b master ${W}/remote.git other && cd other && git -c user.email=t@t -c user.name=t commit -q --allow-empty -m three && git push -q origin master )
OSA_READY_SSH_HOST=none run_ready
check "4 FAIL: server/master moved past HEAD" 'is " 4" FAIL && row " 4" | grep -q "server/master"'
git -C ${C} pull -q server master 2>/dev/null; ( cd ${C} && git tag osa-prod-20261111.11 && git push -q server --tags )
export FAKE_AWS_HEAD=$(git -C ${C} rev-parse HEAD); HEAD=${FAKE_AWS_HEAD}
${READY} --record > /dev/null

# --- 5 dev cores
rm ${OSA_DEV_DATA}/cores/claude_ai/var/managers.off; run_ready
check "5 FAIL: claude_ai is on" 'is " 5" FAIL && row " 5" | grep -q "claude_ai is on"'
echo off > ${OSA_DEV_DATA}/cores/claude_ai/var/managers.off; echo off > ${OSA_DEV_DATA}/cores/candles/var/managers.off; run_ready
check "5 FAIL: candles is off" 'is " 5" FAIL && row " 5" | grep -q "candles is off"'
rm ${OSA_DEV_DATA}/cores/candles/var/managers.off; run_ready
check "5 PASS again" 'is " 5" PASS'
# a new lineup is a data change: <data>/etc/osa_ready/dev_cores names the expected cores (the environment still wins)
mkdir -p ${D}/etc/osa_ready
printf '# the lineup\non: candles news_trader\noff: china_timing claude_ai\n' > ${D}/etc/osa_ready/dev_cores; run_ready
check "5 FAIL: the lineup file does not expect the personal core" 'is " 5" FAIL && row " 5" | grep -q "unexpected core(s) on: personal"'
printf 'on: candles personal news_trader\noff: china_timing claude_ai\n' > ${D}/etc/osa_ready/dev_cores; run_ready
check "5 PASS: the lineup file matches" 'is " 5" PASS'
rm -f ${D}/etc/osa_ready/dev_cores

# --- 6 paper config
printf '{"switches":{"webull":{"live":"on"}}}' > ${D}/trading/live_switches.json; run_ready
check "6 FAIL: a live switch on" 'is " 6" FAIL && row " 6" | grep -q "live switch on: webull"'
printf '{"switches":{"webull":{"live":"view"}}}' > ${D}/trading/live_switches.json; run_ready
check "6 PASS: a live switch at view (reads only)" 'is " 6" PASS && row " 6" | grep -q "no live switch on"'
rm -f ${D}/trading/live_switches.json
echo '{"max_positions": "not a number"' > ${D}/trading/trade_settings_paper.json; run_ready
check "6 FAIL: the paper settings do not load" 'is " 6" FAIL && row " 6" | grep -q "do not load"'
echo '{}' > ${D}/trading/trade_settings_paper.json; run_ready
check "6 PASS again" 'is " 6" PASS'

# --- 7 Webull paper
rm -f ${CALLS}.n; : > ${CALLS}; FAKE_TRADER_RC=2 run_ready
check "7 FAIL: the trader check fails twice (retried once), the first error's tail shown with ids masked" 'is " 7" FAIL && [ "$(grep -c "^trader check --mode paper" ${CALLS})" = 2 ] && row " 7" | grep -q "failed twice (rc 2, then rc 2)" && row " 7" | grep -q "first error: .*BrokerError: 429 too many requests for account \*\*\*" && nosecret "${OUT}" && ! grep -q 5551234567 <<< "${OUT}"'
rm -f ${CALLS}.n; : > ${CALLS}; FAKE_TRADER_FAIL_FIRST=1 run_ready
check "7 PASS: the first check fails (rc 0, no account line: the 11/11 16:09 case), the retry passes" 'is " 7" PASS && [ "$(grep -c "^trader check --mode paper" ${CALLS})" = 2 ] && nosecret "${OUT}"'
rm -f ${CALLS}.n; : > ${CALLS}; run_ready
check "7 PASS: a check that passes first is not repeated" 'is " 7" PASS && [ "$(grep -c "^trader check --mode paper" ${CALLS})" = 1 ]'
rm -f ${CALLS}.n
FAKE_TOKEN_EXP=$(( ($(date +%s) + 3600) * 1000 )) run_ready
check "7 FAIL: the 2FA token expires within 24 h (token not printed)" 'is " 7" FAIL && row " 7" | grep -q "expires in" && nosecret "${OUT}"'
FAKE_2FA_OFF=1 run_ready
check "7 PASS: 2FA off for the paper app" 'is " 7" PASS && row " 7" | grep -q "2FA off"'
# a plain token.txt left from before the encrypted store: FAIL naming the migration, the file never read
printf '%s\n%s\nNORMAL\n' "${SECRET_TOKEN}" "${EXP}" > ${D}/trading/webull/paper/token/token.txt
run_ready
check "7 FAIL: a plain token file names the migration (token not printed)" 'is " 7" FAIL && row " 7" | grep -q "osa_webull_2fa_migrate.sh" && nosecret "${OUT}"'
rm ${D}/trading/webull/paper/token/token.txt
run_ready
check "7 PASS: the 2FA token from the store, days left" 'is " 7" PASS && row " 7" | grep -q "h left (status NORMAL, in the encrypted key store)"'

# --- 8 Finviz
FAKE_NO_FINVIZ=1 run_ready
check "8 FAIL: no FINVIZ_AUTH_TOKEN from the keys" 'is " 8" FAIL'
run_ready
check "8 PASS: present, value never shown" 'is " 8" PASS && nosecret "${OUT}"'

# --- 9 calendar (the clock: OSA_READY_NOW; the baseline's calendar pin is lifted here)
unset OSA_READY_CALENDAR_NOW
OSA_READY_NOW="2026-11-25 22:00" run_ready
check "9 WARN: Thanksgiving 2026-11-26 is a holiday (the 22:00 run looks at tomorrow)" 'is " 9" WARN && row " 9" | grep -q "2026-11-26 Thu is a market holiday"'
OSA_READY_NOW="2026-11-27 02:30" run_ready
check "9 PASS: 2026-11-27 a HALF day (the 02:30 run looks at today)" 'is " 9" PASS && row " 9" | grep -q "HALF day: close 13:00"'
OSA_READY_NOW="2026-11-13 22:00" run_ready
check "9 WARN: Saturday is not a trading day" 'is " 9" WARN && row " 9" | grep -q "weekend"'
OSA_READY_NOW="2027-01-05 03:30" run_ready
check "9 FAIL: the holiday list ends before the day" 'is " 9" FAIL && row " 9" | grep -q "holiday list ends"'
OSA_READY_CALENDAR_NOW="2026-11-13 21:00" run_ready
check "9 WARN: a Friday evening run (calendar pinned) looks at Saturday: weekend WARN, still READY" 'is " 9" WARN && row " 9" | grep -q "weekend" && [ ${RC} -eq 0 ]'
OSA_READY_CALENDAR_NOW="2026-11-17 03:30" run_ready
check "9 PASS: a Tuesday 03:30 run (calendar pinned) sees a full trading day" 'is " 9" PASS'
export OSA_READY_CALENDAR_NOW="2026-11-17 03:30"   # back to the pinned weekday for the rest

# --- 10 disk, 11 news worker
FAKE_DF_KB=5242880 run_ready
check "10 FAIL: 5 GB free" 'is "10" FAIL && row "10" | grep -q "5.0 GB"'
printf 'VmRSS:\t  716800 kB\n' > ${W}/proc/4242/status; run_ready
check "11 FAIL: cpp_worker.py RSS 700 MB" 'is "11" FAIL && row "11" | grep -q "700 MB"'
printf 'VmRSS:\t  204800 kB\n' > ${W}/proc/4242/status
FAKE_PGREP= run_ready
check "11 FAIL: cpp_worker.py not running" 'is "11" FAIL && row "11" | grep -q "not running"'
# 11/13 vet: the news object database writer in an exit 4 loop is a WARN here (it does not block trading)
mkdir -p ${OSAvar}/osa_news_manager
echo '{"news_db": {"enabled": true, "running": false, "last_exit": 4, "last_exit_time": 1}}' > ${OSAvar}/osa_news_manager/state.json
run_ready
check "11 WARN: osa_news_db exited 4 (not a FAIL)" 'is "11" WARN && row "11" | grep -q "osa_news_db exited 4"'
echo '{"news_db": {"enabled": true, "running": true, "pid": 9, "last_exit": 4}}' > ${OSAvar}/osa_news_manager/state.json
run_ready
check "11 PASS: osa_news_db running again" 'is "11" PASS'
rm -f ${OSAvar}/osa_news_manager/state.json

# --- 12 step runner
python3 - ${D} <<'PY'
import json, os, sys, time
p = os.path.join(sys.argv[1], 'etc', 'osa_steps', 'steps.json')
q = json.load(open(p))
q['steps'].append({'id': 2, 'time': '2030-01-02 03:55', 'ts': time.mktime((2030, 1, 2, 3, 55, 0, 0, 0, -1)),
                   'step': 'resume_paper', 'args': [], 'status': 'pending'})
q['steps'].append({'id': 3, 'time': '2030-01-02 09:30', 'ts': time.mktime((2030, 1, 2, 9, 30, 0, 0, 0, -1)),
                   'step': 'report', 'args': [], 'status': 'pending'})
json.dump(q, open(p, 'w'))
PY
run_ready
check "12 FAIL: resume_paper at 03:55 (no-switch window); the 09:30 report is allowed" 'is "12" FAIL && row "12" | grep -q "step 2 resume_paper" && ! row "12" | grep -q "step 3"'
python3 -c "import json; p='${D}/etc/osa_steps/steps.json'; q=json.load(open(p)); q['steps']=[s for s in q['steps'] if s['id']!=2]; json.dump(q,open(p,'w'))"
run_ready
check "12 PASS again" 'is "12" PASS'

# --- 13 data feeds
FAKE_CURL=429 run_ready
check "13 WARN (not FAIL) on HTTP 429; exit stays 0" 'is "13" WARN && row "13" | grep -q "HTTP 429" && [ ${RC} -eq 0 ]'
FAKE_CURL=000 run_ready
check "13 FAIL: a feed not reachable" 'is "13" FAIL && row "13" | grep -q "Yahoo not reachable"'
check "  curl gets a HEAD request with a timeout and no key in argv" 'grep -q "curl -sS -I -o /dev/null -m 10" ${CALLS} && ! grep -qE "${SECRET_FINVIZ}|token|key" <(grep "^curl" ${CALLS})'

# --- 14 last runs
H=${D}/var/osa_sip_trader_manager/paper/history.jsonl; cp ${H} ${W}/h.bak
echo "{\"kind\": \"cycle\", \"result\": \"failed\", \"rc\": 1, \"start\": $(date +%s), \"end\": $(date +%s)}" >> ${H}; run_ready
check "14 FAIL: the last trader cycle failed" 'is "14" FAIL && row "14" | grep -q "trader cycle"'
cp ${W}/h.bak ${H}; run_ready
check "14 PASS again" 'is "14" PASS'

# --- 15 kill switches
echo '{"reason": "daily loss", "category": "loss"}' > ${D}/trading/KILL_paper; run_ready
check "15 FAIL: KILL_paper tripped" 'is "15" FAIL && row "15" | grep -q "KILL_paper tripped (daily loss)"'
rm ${D}/trading/KILL_paper; echo '{}' > ${D}/trading/KILL; run_ready
check "15 FAIL: the global KILL tripped" 'is "15" FAIL && row "15" | grep -q "KILL tripped"'
rm ${D}/trading/KILL

# --- 16 replication
kill ${HUBPID}; wait ${HUBPID} 2>/dev/null; run_ready
check "16 FAIL: osa_repl_hub primary not running (hub.lock free)" 'is "16" FAIL && row "16" | grep -q "osa_repl_hub primary is not running"'
hub_hold
FAKE_HUB="node damaged" run_ready
check "16 FAIL: objrepl check of the hub fails" 'is "16" FAIL && row "16" | grep -q "hub: FAIL node damaged"'
check "  objrepl check is asked about the hub node" 'grep -q "^objrepl check ${D}/db/objrepl/hub$" ${CALLS}'
FAKE_HUB=WARN run_ready
check "16 WARN: the hub check warns" 'is "16" WARN && row "16" | grep -q "hub: WARN lag 500"'
mv ${D}/db/objrepl/hub/objrepl.conf ${W}/conf.bak; run_ready
check "16 FAIL: no hub node" 'is "16" FAIL && row "16" | grep -q "no hub node"'
mv ${W}/conf.bak ${D}/db/objrepl/hub/objrepl.conf
echo "db/learning" >> ${D}/flags/replicate; run_ready
check "16 WARN: a listed database with no spool yet" 'is "16" WARN && row "16" | grep -q "without a spool yet: learning"'
sed -i '/db\/learning/d' ${D}/flags/replicate
mkdir -p ${D}/logs; echo '{"day": "2026-11-19", "databases": [{"db": "news", "equal": true}, {"db": "realtime", "equal": false}]}' > ${D}/logs/osa_objrepl_check_remote_20261119.json
run_ready
check "16 WARN: the last check-remote found the standby different" 'is "16" WARN && row "16" | grep -q "standby differs for realtime"'
echo '{"day": "2026-11-20", "databases": [{"db": "news", "equal": true}, {"db": "realtime", "equal": true}]}' > ${D}/logs/osa_objrepl_check_remote_20261120.json
run_ready
check "16 PASS: the newest check-remote is equal" 'is "16" PASS && row "16" | grep -q "check-remote 2026-11-20: standby equal"'
touch -d "-3 days" ${D}/logs/osa_objrepl_check_remote_20261120.json; run_ready
check "16 FAIL: the newest check-remote is more than two days old (stale)" 'is "16" FAIL && row "16" | grep -q "more than two days old"'
touch ${D}/logs/osa_objrepl_check_remote_20261120.json
FAKE_AWS_APPLIES="2 1" run_ready
check "16 FAIL: paused (commented) apply lines on the standby" 'is "16" FAIL && row "16" | grep -q "AWS: 2 database apply line(s) paused in its crontab (1 active)"'
FAKE_AWS_APPLIES="0 0" run_ready
check "16 FAIL: no active apply line on the standby" 'is "16" FAIL && row "16" | grep -q "no active osa_objrepl.sh apply line"'
FAKE_AWS_HEAD=0000000000 run_ready
check "16 FAIL: AWS at another HEAD" 'is "16" FAIL && row "16" | grep -q "AWS HEAD 0000000"'
FAKE_AWS_DIRTY=3 run_ready
check "16 FAIL: the AWS checkout is dirty" 'is "16" FAIL && row "16" | grep -q "3 tracked"'
FAKE_AWS_MD5=bbbb run_ready
check "16 FAIL: an AWS program differs from its install record" 'is "16" FAIL && row "16" | grep -q "AWS cpp/bin: 1 md5 differ: osa_market"'
FAKE_AWS_NORECORD=1 FAKE_AWS_MD5=bbbb run_ready
check "16 FAIL: no AWS record: a program differs from its rebuilt backup" 'is "16" FAIL && row "16" | grep -q "rebuilt backup: osa_market"'
FAKE_AWS_NORECORD=1 run_ready
check "16 WARN (not FAIL): no AWS record of its own; the mirrored workstation record is ignored" 'is "16" WARN && row "16" | grep -q "no install record of AWS (aws-host): run osa_premarket_ready.sh --record on AWS (ignored the mirrored record of primary-host)" && [ ${RC} -eq 0 ]'
run_ready
check "16 PASS: AWS cpp/bin compared with AWS's own record (not the workstation's)" 'is "16" PASS && ! row "16" | grep -q "md5 differ"'
FAKE_SSH_DOWN=1 run_ready
check "16 FAIL: AWS not reachable" 'is "16" FAIL && row "16" | grep -q "not reachable"'
check "  ssh runs in BatchMode with a connect timeout" 'grep -q "ssh -o BatchMode=yes -o ConnectTimeout=15 aws-fake" ${CALLS}'
printf 'export PRIMARY_FILESYSTEMS_HOST="primary-host"\nexport BACKUP_FILESYSTEMS_HOST="backup-host.example.internal"\n' > ${W}/drcm_cfg
kill ${HUBPID}; wait ${HUBPID} 2>/dev/null       # the standby runs no hub primary
OSA_READY_SSH_HOST= OSA_READY_HOSTNAME=backup-host OSA_READY_DRCM_CFG=${W}/drcm_cfg FAKE_SSH_DOWN=1 run_ready
check "16 on the DRCM backup: peer primary-drcm unreachable = WARN 'failover?', not FAIL" 'is "16" WARN && row "16" | grep -q "peer primary-drcm unreachable (failover?)" && ! row "16" | grep -q "not reachable"'
check "  the backup wants no hub primary line or hub lock" '! row "16" | grep -q "hub primary cron line" && ! row "16" | grep -q "osa_repl_hub primary is not running"'
OSA_READY_SSH_HOST= OSA_READY_HOSTNAME=backup-host OSA_READY_DRCM_CFG=${W}/drcm_cfg FAKE_AWS_APPLIES="5 0" run_ready
check "16 on the backup, peer in step: PASS (the peer's apply lines are not the standby's)" 'is "16" PASS'
check "  the backup asks the workstation, not backup" 'grep -q "ssh -o BatchMode=yes -o ConnectTimeout=15 primary-drcm" ${CALLS}'
OSA_READY_SSH_HOST= OSA_READY_HOSTNAME=primary-host OSA_READY_DRCM_CFG=${W}/drcm_cfg FAKE_SSH_DOWN=1 run_ready
check "16 on the workstation: backup (the default) unreachable stays a FAIL" 'is "16" FAIL && row "16" | grep -q "AWS (backup) not reachable"'
OSA_READY_SSH_HOST= OSA_READY_HOSTNAME=backup-host OSA_READY_DRCM_CFG=${W}/nonexistent FAKE_SSH_DOWN=1 run_ready
check "16 backup host known without the DRCM file (backup-host)" 'is "16" WARN && row "16" | grep -q "failover?"'
mkdir -p ${W}/drcm_info
printf '## export BACKUP_FILESYSTEMS_HOST=""\n' > ${W}/drcm_cfg_commented
printf 'export BACKUP_FILESYSTEMS_HOST="old-host"\nexport BACKUP_FILESYSTEMS_HOST="aws-node-x"\n' > ${W}/drcm_info/aws-node-x.sh
OSA_READY_SSH_HOST= OSA_READY_HOSTNAME=aws-node-x OSA_READY_DRCM_CFG=${W}/drcm_cfg_commented OSA_READY_DRCM_INFO_DIR=${W}/drcm_info FAKE_SSH_DOWN=1 run_ready
check "16 backup from the node's own my_cluster_info/<host>.sh (the ## line skipped, the last assignment wins)" 'is "16" WARN && row "16" | grep -q "peer primary-drcm unreachable (failover?)"'
OSA_READY_SSH_HOST= OSA_READY_HOSTNAME=backup-host OSA_READY_DRCM_CFG=${W}/drcm_cfg FAKE_AWS_HEAD=0000000000 run_ready
check "16 on the backup, the rows name the peer, not AWS" 'is "16" FAIL && row "16" | grep -q "peer (primary-drcm) HEAD 0000000" && ! row "16" | grep -q "AWS HEAD"'
hub_hold; run_ready
check "16 PASS: hub OK and running, AWS same HEAD, clean, applies active, cpp/bin == its record" 'is "16" PASS'

# --- 17 C++ choice on both nodes
echo "python (OSA_MANAGER)" > ${D}/var/osa_manager/osa_news_manager.choice; run_ready
check "17 FAIL: ws news manager .choice python while its switch says cpp" 'is "17" FAIL && row "17" | grep -q "ws osa_news_manager.choice is .python."'
echo "cpp (x)" > ${D}/var/osa_manager/osa_news_manager.choice
rm ${D}/var/osa_manager/osa_sip_manager.choice; run_ready
check "17 FAIL: ws SIP manager .choice missing" 'is "17" FAIL && row "17" | grep -q "osa_sip_manager.choice is missing"'
echo "cpp (x)" > ${D}/var/osa_manager/osa_sip_manager.choice
touch ${D}/var/osa_manager/osa_news_manager.fallback; run_ready
check "17 FAIL: a ws .fallback marker" 'is "17" FAIL && row "17" | grep -q "ws .fallback: osa_news_manager.fallback"'
rm ${D}/var/osa_manager/osa_news_manager.fallback
FAKE_AWS_CHOICE=python run_ready
check "17 FAIL: AWS SIP manager .choice python (switch cpp)" 'is "17" FAIL && row "17" | grep -q "AWS osa_sip_manager.choice"'
FAKE_AWS_FB=osa_sip_manager.fallback run_ready
check "17 FAIL: an AWS .fallback marker" 'is "17" FAIL && row "17" | grep -q "AWS .fallback: osa_sip_manager.fallback"'
OSA_READY_SSH_HOST=none run_ready
check "17 WARN: AWS side not read when ssh is skipped" 'is "17" WARN'
run_ready
check "17 PASS: both nodes cpp, stale dry_run .choice ignored on both" 'is "17" PASS && row "17" | grep -q "ws 5 / AWS 2"'

# --- 18 program files on both nodes (11/11 13:32: an in-place copy into cpp/bin crashed every manager)
sleep 2.5
run_ready
check "18 PASS: every process (managers incl. the two hold managers, DEV's engine, osa_ingest) runs its program; AWS test builds ignored" 'is "18" PASS && row "18" | grep -q "ws 11 / AWS 2"'
touch ${W}/x/cpp/bin/osa_sip_trader_manager; run_ready
check "18 FAIL: the trader manager's program rewritten in place (ctime after start)" 'is "18" FAIL && row "18" | grep -q "ws trader paper pid [0-9]*: osa_sip_trader_manager changed"'
TR=$(cat ${D}/var/osa_sip_trader_manager/paper/manager.lock); kill ${TR}
start_proc osa_sip_trader_manager ${D}/var/osa_sip_trader_manager/paper/manager.lock; beat; sleep 2.5
cp ${W}/x/cpp/bin/osa_news_manager ${W}/x/cpp/bin/osa_news_manager.new && mv ${W}/x/cpp/bin/osa_news_manager.new ${W}/x/cpp/bin/osa_news_manager; run_ready
check "18 FAIL: the news manager's program replaced (exe deleted)" 'is "18" FAIL && row "18" | grep -q "ws news manager pid [0-9]*: osa_news_manager replaced after start (deleted)"'
NM=$(cat ${D}/var/osa_news_manager/manager.lock); kill ${NM}
start_proc osa_news_manager ${D}/var/osa_news_manager/manager.lock; beat; sleep 2.5; run_ready
check "18 PASS again (the news manager restarted)" 'is "18" PASS'
FAKE_AWS_EXE_DEL=" (deleted)" run_ready
check "18 FAIL: an AWS regression manager runs a deleted program" 'is "18" FAIL && row "18" | grep -q "AWS regression sip pid 4001: osa_sip_regression_manager replaced"'
FAKE_AWS_CT_ADD=999999 run_ready
check "18 FAIL: AWS gxrepl's program changed after its start" 'is "18" FAIL && row "18" | grep -q "AWS gxrepl pid 4002"'

# --- exit codes, options
run_ready --bogus
check "a bad option exits 64" '[ ${RC} -eq 64 ]'
run_ready
check "all checks back to PASS (exit 0 with a WARN at most)" '[ ${RC} -eq 0 ] && ! grep -q "^FAIL" <<< "${OUT}"'

# --- the step wrapper (automate/osa_steps/premarket_ready.sh)
export OSA_STEPS_READY=${READY} OSA_STEP_RESULTS=${W}/results OSA_STEP_ID=7; mkdir -p ${OSA_STEP_RESULTS}
OUT=$(bash ${REPO}/automate/osa_steps/premarket_ready.sh --no-write 2>&1); RC=$?
check "step premarket_ready: runs the preflight, a summary file, exit 0" '[ ${RC} -eq 0 ] && grep -q "premarket_ready .*OK" ${OSA_STEP_RESULTS}/7.summary.txt'
echo '{}' > ${D}/trading/KILL
OUT=$(bash ${REPO}/automate/osa_steps/premarket_ready.sh --no-write 2>&1); RC=$?
check "step premarket_ready: a FAIL fails the step and is in its summary" '[ ${RC} -eq 1 ] && grep -q "FAILED" ${OSA_STEP_RESULTS}/7.summary.txt && grep -q "kill switches" ${OSA_STEP_RESULTS}/7.summary.txt'
rm ${D}/trading/KILL
OUT=$(bash ${REPO}/automate/osa_steps/premarket_ready.sh --record 2>&1); RC=$?
check "step premarket_ready refuses --record (64)" '[ ${RC} -eq 64 ]'
OUT=$(PYTHONPATH=${REPO}/python/osa_sip OSA_STEPS_LIBRARY=${REPO}/automate/osa_steps python3 -m osa_sip.scheduled_steps steps 2>&1)
check "the step library lists premarket_ready (late_ok 20, timeout 900)" 'grep -q "premarket_ready" <<< "${OUT}"'
unset OSA_STEP_RESULTS OSA_STEP_ID

# --- proc_check shows the result as a row
${READY} > /dev/null 2>&1
OUT=$(cd ${REPO}/python/osa_sip && python3 - <<'PY'
import datetime, os, time
from osa_sip import proc_check as pc, manager as mgr
c = pc.Checker.__new__(pc.Checker)
c.rows, c.now, c.data_dir, c.day = [], time.time(), os.environ['OSA_DATA'], datetime.date.today()
c.check_premarket_ready()
print(c.rows[0]['status'], c.rows[0]['check'], c.rows[0]['detail'])
PY
)
check "proc_check: a 'premarket readiness' row with the result's verdict" 'grep -qE "^(PASS|WARN) premarket readiness .*READY" <<< "${OUT}"'

# --- the repo crontab's readiness lines (what osa_update.sh --crontab installs)
CT=${REPO}/automate/tests/fixtures/osa_models_prod2.crontab
check "crontab: 22:00 sun-thu and 02:30 / 03:30 mon-fri run the cron wrapper, gated, no --remedy" \
    '[ $(grep -cE "^(0 22 \* \* sun,mon,tue,wed,thu|30 2,3 \* \* mon,tue,wed,thu,fri) +\\$\{DRTRADE_GATE:-true\} osa_premarket_ready.sh \|\| exit 0; \S+/automate/osa_premarket_ready_cron.sh &> .*_cron.log$" ${CT}) -eq 2 ] && ! grep -E "^[^#].*osa_premarket_ready.*--remedy" ${CT}'
check "crontab: paused (every job line commented), no comment / blank run reaches cronie's 32,768 bytes" \
    '[ $(awk "{l=\$0; if (l !~ /^#/ && l !~ /^[A-Za-z_][A-Za-z_0-9]*=/ && l !~ /^\$/) l=\"#OSA_PAUSED# \" l; if (l ~ /^#/ || l ~ /^\$/) { r += length(l) + 1; if (r > m) m = r } else r = 0 } END { print m + 0 }" ${CT}) -lt 30000 ]'
# --- the cron wrapper: flock -n, timeout, never silent (stub alerters, a scratch alerts.env: nothing is sent)
CW=${REPO}/automate/osa_premarket_ready_cron.sh
mkdir -p ${W}/cw
printf 'OSA_ALERT_EMAIL=nobody@example.invalid\nOSA_ALERT_PUSH=off\n' > ${W}/cw/alerts.env
printf '#!/bin/bash\n{ echo "MAIL $1"; cat; } >> %s/cw/sent\n' ${W} > ${W}/cw/mail; printf '#!/bin/bash\n{ echo -n "PUSH "; cat; } >> %s/cw/sent\n' ${W} > ${W}/cw/push
printf '#!/bin/bash\necho "ready $*" >> %s/cw/ran; [ -n "${FAKE_SLEEP}" ] && sleep ${FAKE_SLEEP}; exit ${FAKE_RC:-0}\n' ${W} > ${W}/cw/ready
chmod +x ${W}/cw/mail ${W}/cw/push ${W}/cw/ready
cw() { rm -f ${W}/cw/sent; env OSA_ALERT_ENV=${W}/cw/alerts.env OSA_READY_CRON_LOCK=${W}/cw/lock OSA_READY_CRON_MAIL=${W}/cw/mail \
       OSA_READY_CRON_PUSH=${W}/cw/push OSA_READY_CRON_READY=${W}/cw/ready "$@" ${CW} > ${W}/cw/out 2>&1; CRC=$?; }
cw FAKE_RC=0
check "cron wrapper: READY = exit 0, --alert passed, no alert" '[ ${CRC} -eq 0 ] && grep -q "^ready --alert$" ${W}/cw/ran && [ ! -s ${W}/cw/sent ]'
cw FAKE_RC=1
check "cron wrapper: a FAIL (exit 1) is left to --alert's own alert" '[ ${CRC} -eq 1 ] && [ ! -s ${W}/cw/sent ]'
cw FAKE_SLEEP=5 OSA_READY_CRON_TIMEOUT=1
check "cron wrapper: a hung run is killed (exit 124), email + push 'did not complete ... (timeout)'" \
    '[ ${CRC} -eq 124 ] && grep -q "^MAIL OSA READINESS NOT COMPLETE" ${W}/cw/sent && grep -qE "^PUSH OSA readiness did not complete on \S+ at [0-9]{2}:[0-9]{2} \(timeout\)$" ${W}/cw/sent'
cw FAKE_RC=3
check "cron wrapper: another exit code alerts (exit 3)" '[ ${CRC} -eq 3 ] && grep -q "(exit 3)" ${W}/cw/sent'
( flock -n 9 && sleep 3 ) 9>> ${W}/cw/lock &
LPID=$!; sleep 0.5; : > ${W}/cw/ran
cw FAKE_RC=0
check "cron wrapper: lock held = not run, exit 75, alert '(lock held)'" '[ ${CRC} -eq 75 ] && [ ! -s ${W}/cw/ran ] && grep -q "(lock held)" ${W}/cw/sent'
wait ${LPID}
cw FAKE_RC=0
check "cron wrapper: the lock is free again after a run" '[ ${CRC} -eq 0 ] && [ ! -s ${W}/cw/sent ]'
echo "== ${pass} passed, ${fail} failed"
[ ${fail} -eq 0 ]
