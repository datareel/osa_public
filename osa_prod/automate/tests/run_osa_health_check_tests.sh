#!/bin/bash
# Offline tests of the node health checks bash/utils/ws_health_check.sh (the workstation) and
# bash/utils/backup_health_check.sh (the backup DRCM node): a scratch tree (HC_HOME, HC_OSA, HC_DATA, HC_ETC, HC_VAR,
# HC_PROC, a scratch HOME) and stub commands first on PATH (systemctl, sg, ssh, pgrep, ps, crontab, rpm, dnf, aws,
# ss, ...), so nothing reads the real node, the cluster, the crontab, a process or the network.
#   bash automate/tests/run_osa_health_check_tests.sh

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$(cd "${HERE}/../.." && pwd)
WS_HC=${REPO}/bash/utils/ws_health_check.sh
BACKUP_HC=${REPO}/bash/utils/backup_health_check.sh
W=$(mktemp -d); trap 'rm -rf "${W}"' EXIT
pass=0; fail=0
ok()  { echo "ok   $1"; pass=$((pass + 1)); }
bad() { echo "FAIL $1"; fail=$((fail + 1)); }
# has <what> <regex>: a line of the last run's output matches
has()   { grep -qE -- "$2" ${W}/out && ok "$1" || { bad "$1 (no line matches: $2)"; sed 's/^/     /' ${W}/out | head -80; }; }
hasnt() { grep -qE -- "$2" ${W}/out && { bad "$1 (a line matches: $2)"; grep -E -- "$2" ${W}/out | sed 's/^/     /'; } || ok "$1"; }
rc_is() { [ "${RC}" = "$2" ] && ok "$1" || bad "$1 (exit ${RC}, want $2)"; }

# ---------------------------------------------------------------- the scratch world
S=${W}/state; B=${W}/stubs; mkdir -p ${S} ${B}
export HOME=${W}/home; mkdir -p ${HOME}/.config/osa      # no plaintext key file (12/10/2026)
export HC_HOME=${W}/dr HC_DATA=${W}/dr/osa_data HC_OCADATA=${W}/dr/oca_data HC_OSA=${W}/dr/git/osa_prod
export HC_OCA=${W}/dr/git/oca_prod HC_ETC=${W}/etc HC_VAR=${W}/var HC_PROC=${W}/proc HC_BACKUP=fake-aws HC_WS=fake-ws
export HC_BACKUP_NODE=ip-test-aws HC_WANT_ROLE=drtrade-aws   # 12/06: the IAM check runs only when a role is named
export GIT_CONFIG_NOSYSTEM=1 GIT_AUTHOR_NAME=t GIT_AUTHOR_EMAIL=t@t GIT_COMMITTER_NAME=t GIT_COMMITTER_EMAIL=t@t
D=${HC_DATA}; O=${HC_OSA}

# the OSA checkout: a git repo with a git-server/master ref, the stub key / gate / core scripts (12/10/2026: no
# LIVE_ENABLED in code; the live switches are read from ${D}/trading/live_switches.json)
mkdir -p ${O}/automate ${O}/cpp/osa_trader
cat > ${O}/automate/drsecrets.sh <<'EOF'
#!/bin/bash
case "$1" in
    status) printf 'key: in keyring\nlocked: no\nupload key: present\n' ;;
    check) echo "  ${2^^}_KEY set" ;;
esac
EOF
printf '#!/bin/bash\nexit 0\n' > ${O}/automate/drtrade_node_gate.sh
printf '#!/bin/bash\n[ "$1" = keygate ] && [ "$2" = claude_ai ] && exit 1\nexit 0\n' > ${O}/automate/osa_core.sh
echo '// settings.h' > ${O}/cpp/osa_trader/settings.h
chmod +x ${O}/automate/*.sh
git -C ${O} init -q && git -C ${O} add -A && git -C ${O} commit -qm base && git -C ${O} update-ref refs/remotes/git-server/master HEAD
# oca_prod: oca_ops check answers 0
mkdir -p ${HC_OCA}/cpp/bin; printf '#!/bin/bash\nexit 0\n' > ${HC_OCA}/cpp/bin/oca_ops; chmod +x ${HC_OCA}/cpp/bin/oca_ops
git -C ${HC_OCA} init -q && git -C ${HC_OCA} add -A && git -C ${HC_OCA} commit -qm base

# /proc, /etc, /var
mkdir -p ${HC_PROC}/sys/vm ${HC_ETC}/cron.d ${HC_ETC}/drcm/my_cluster_conf ${HC_ETC}/drcm/utils ${HC_ETC}/drcm/resources \
         ${HC_VAR}/lib/drcm ${HC_VAR}/log/drcm
echo '0.50 0.60 0.70 1/300 4242' > ${HC_PROC}/loadavg
echo 'MemAvailable:   16777216 kB' > ${HC_PROC}/meminfo
echo 'BOOT_IMAGE=/vmlinuz root=/dev/x audit=1 audit_backlog_limit=8192 pti=on vsyscall=none' > ${HC_PROC}/cmdline
echo 10 > ${HC_PROC}/sys/vm/swappiness
for f in 0hourly drcm_test drtrade_fs_sync; do : > ${HC_ETC}/cron.d/${f}; done
echo 'RsyncMirror /x' > ${HC_ETC}/drcm/my_cluster_conf/osa_sync_list.sh
: > ${HC_VAR}/log/drcm/drtrade_node_gate.log
for s in osa oca; do echo "sync complete" > ${HC_VAR}/log/drcm/primary-host-${s}-filesystem-sync.log; done
echo "Initializing CM keep alive server" > ${HC_VAR}/log/drcm/drcm.log

# the data roots: heartbeats, logs, the hot list, a paper core, a stopped claude_ai core, the OCA ledger and uploads
for h in osa_sip_manager osa_sip_trader_manager/paper osa_news_manager osa_regression_manager/sip osa_regression_manager/sip_trader; do
    mkdir -p ${D}/var/${h}; : > ${D}/var/${h}/heartbeat
done
mkdir -p ${D}/logs ${D}/news/hot ${D}/trading ${D}/cores/personal/var/osa_sip_manager ${D}/cores/personal/var/osa_sip_trader_manager/paper \
         ${D}/cores/personal/logs ${D}/cores/claude_ai ${D}/news/x ${D}/screeners/x
: > ${D}/cores/personal/var/osa_sip_manager/heartbeat; : > ${D}/cores/personal/var/osa_sip_trader_manager/paper/heartbeat
echo '{"run_mode": "paper"}' > ${D}/cores/personal/core.json
echo '{"run_mode": "virtual"}' > ${D}/cores/claude_ai/core.json
echo '{"live_night": false}' > ${D}/trading/trade_settings_live.json
echo x > ${D}/news/x/new.json
python3 -c "import json,datetime as d;json.dump({'updated': d.datetime.now(d.timezone.utc).isoformat()}, open('${D}/news/hot/hot_list.json','w'))"
echo "$(date '+%F %T') INFO market data: alpaca" > ${D}/logs/osa_sip.log
mkdir -p ${HC_OCADATA}/trading/coinbase/virtual ${HC_OCADATA}/website
echo "{\"event\": \"cycle_ok\", \"time\": \"$(date '+%FT%T')\"}" > ${HC_OCADATA}/trading/coinbase/virtual/ledger.jsonl
echo "$(date '+%FT%T') upload rc=0" > ${HC_OCADATA}/website/updates.log

# the crontab: 44 gated job lines (the workstation's count), no live line
for i in $(seq 1 44); do echo "${i} 1 * * * \${DRTRADE_GATE:-true} job${i}.sh || exit 0; /x/job${i}.sh"; done > ${S}/crontab
# the process table: production C++ managers (osa_prod's cpp/bin), the personal core's managers, two regression managers
cat > ${S}/procs <<EOF
101 ${O}/cpp/bin/osa_sip_manager ensure
102 ${O}/cpp/bin/osa_sip_trader_manager --mode paper start
103 ${O}/cpp/bin/osa_news_manager ensure
104 ${O}/cpp/bin/osa_ingest --follow
105 ${O}/cpp/bin/osa_sip_manager start --core personal
106 ${O}/cpp/bin/osa_sip_trader_manager --mode paper start --core personal
107 ${O}/cpp/bin/osa_sip_regression_manager --model sip start
108 ${O}/cpp/bin/osa_sip_regression_manager --model sip_trader start
EOF
: > ${S}/old_pids
# the cluster as cm_stat prints it (tab separated resource rows)
cm_ws() { printf 'Cluster status: HEALTHY\n\tosaoca\tprimary-host\tOK-Normal\n\tdrcmtest\tprimary-host\tOK-Normal\n' > ${S}/cm_stat; }
cm_ws

# ---------------------------------------------------------------- the stub commands
stub() { printf '#!/bin/bash\nS=%s\n%s\n' "${S}" "$2" > ${B}/$1; chmod +x ${B}/$1; }
stub hostname 'echo testnode'
stub uptime 'echo "up 2 days, 3 hours"'
stub uname 'echo 6.12.0-test.x86_64'
stub rpm 'echo 6.12.0-test.x86_64'
stub nproc 'echo 8'
stub free 'printf "              total used free\nMem:   64000 1000 63000\nSwap:  4095 12 4083\n"'
stub mountpoint '[ "$2" = /data ]'
stub df 'printf "Use%%\n %s%%\n" "$(cat ${S}/disk_pct 2>/dev/null || echo 42)"'
stub timedatectl 'echo yes'
stub systemctl 'u=$2; [ "$1" = is-active ] && { grep -qx "$u" ${S}/inactive 2>/dev/null && echo inactive || { [ "$u" = dnf-automatic.timer ] && echo inactive || echo active; }; }
[ "$1" = is-enabled ] && { [ "$u" = ctrl-alt-del.target ] && echo masked || { [ "$u" = dnf-automatic.timer ] && echo disabled || echo enabled; }; }
exit 0'
stub sg 'cat ${S}/cm_stat'
stub ssh 'a="$*"
case "$a" in
    *PreferredAuthentications=none*) echo "u@127.0.0.1: Permission denied (publickey)." >&2; exit 255 ;;
    *"ls /var/lib/drcm"*) cat ${S}/remote_flags 2>/dev/null; exit 0 ;;
    *drsm_report_check*) echo "primary-host ALIVE"; exit 0 ;;
    *" true") [ -f ${S}/ssh_down ] && exit 255; exit 0 ;;
esac
exit 0'
stub crontab 'cat ${S}/crontab'
# pgrep [-u U] [-a] [-f] [-c] [--] PATTERN over the fake process table (pid cmdline per line)
stub pgrep 'a=0; c=0; while [ $# -gt 1 ]; do case "$1" in -u) shift ;; -a|-af|-fa) a=1 ;; -c|-fc|-cf) c=1 ;; -f) ;; --) shift; break ;; esac; shift; done
m=$(awk "{p=\$1; \$1=\"\"; sub(/^ /,\"\"); print p \"\t\" \$0}" ${S}/procs | while IFS=$(printf "\t") read -r p cmd; do echo "$cmd" | grep -qE -- "$1" && echo "$p $cmd"; done)
n=$(printf "%s" "$m" | grep -c .)
if [ $c = 1 ]; then echo $n; elif [ $a = 1 ]; then [ -n "$m" ] && echo "$m"; else [ -n "$m" ] && echo "$m" | cut -d" " -f1; fi
[ $n -gt 0 ]'
stub ps 'p=${@: -1}; grep -qx "$p" ${S}/old_pids && echo "Mon Jan  5 10:00:00 2026" || date'
stub who 'echo "         system boot  2026-11-20 10:00"'
stub dnf 'case "$1" in needs-restarting) echo "No core libraries or services have been updated"; exit 0 ;;
history) printf "ID | Command | Date and time | Action | Altered\n----\n 42 | upgrade | 2026-11-20 09:00 | Upgrade | 3\n" ;; esac; exit 0'
stub aws 'case "$*" in *sts*) echo "arn:aws:sts::1:assumed-role/drtrade-aws/i-1" ;; *kms*) echo "arn:aws:kms:us-east-1:1:key/k" ;; esac'
stub ss 'if [ -f ${S}/extra_port ]; then echo "tcp LISTEN 0 5 0.0.0.0:8080 0.0.0.0:*"; fi
printf "tcp LISTEN 0 128 0.0.0.0:22 0.0.0.0:*\ntcp LISTEN 0 5 127.0.0.1:2222 0.0.0.0:*\ntcp LISTEN 0 5 127.0.0.1:53897 0.0.0.0:*\ntcp LISTEN 0 5 127.0.0.2:53897 0.0.0.0:*\ntcp LISTEN 0 128 [::]:22 [::]:*\nudp UNCONN 0 0 127.0.0.2:53897 0.0.0.0:*\n"'
stub swapon 'echo "/swapfile file 4G 0B -2"'
stub sysctl 'case "$2" in kernel.core_pattern) echo "|/bin/false" ;; net.ipv4.conf.all.accept_redirects) echo 0 ;; *) echo 1 ;; esac'
export PATH=${B}:${PATH}

NOW_HM=$(TZ=America/New_York date +%H:%M); DOW=$(TZ=America/New_York date +%u)
TRADING=0; [ "${DOW}" -le 5 ] && [[ "${NOW_HM}" > "03:59" ]] && [[ "${NOW_HM}" < "20:00" ]] && TRADING=1
SLEEPY=FAIL; [ ${TRADING} -eq 1 ] || SLEEPY=WARN          # what a stopped manager is at this hour
run_ws()  { bash ${WS_HC} "$@" > ${W}/out 2>&1; RC=$?; }
run_aws() { bash ${BACKUP_HC} "$@" > ${W}/out 2>&1; RC=$?; }

# ---------------------------------------------------------------- ws_health_check.sh
echo "--- ws_health_check.sh: options"
run_ws --help; rc_is "--help exits 0" 0; has "--help shows the usage" '^ +ws_health_check.sh -q +only the problems'; hasnt "--help stops at the header" '^QUIET='
run_ws --bogus; rc_is "an unknown option exits 2" 2

echo "--- ws_health_check.sh: a healthy workstation"
run_ws
hasnt "no FAIL line" '^FAIL'
rc_is "exit 1 (the only warnings are the md5s of files this tree cannot match)" 1
[ "$(grep -c '^WARN' ${W}/out)" = 1 ] && grep -q '^WARN  osa_sync_list.sh md5' ${W}/out && ok "the one WARN is the sync list md5" || { bad "the one WARN is the sync list md5"; grep '^WARN' ${W}/out | sed 's/^/     /'; }
has "the C++ SIP manager counts as running" '^PASS  SIP manager running'
has "the C++ paper trader manager counts as running" '^PASS  paper trader manager running'
has "the C++ news manager counts as running" '^PASS  news manager running'
has "the C++ regression managers count" '^PASS  regression manager sip_trader running'
has "the personal core's C++ managers count" '^PASS  core personal \(paper\): SIP manager and trader manager running'
has "claude_ai without its key is off on purpose" '^PASS  core claude_ai off \(no API key\)'
has "no live switch on (no switch file)" '^PASS  no live switch on \(trading/live_switches.json\)'
has "the code check names the checkout and git-server/master" '^PASS  osa_prod at git-server/master'
has "44 gated cron lines" '^PASS  datareel crontab: 44 gated job lines'
has "news queue needs osa_public's python: SKIP" '^SKIP  news queue settings'
has "per-core stale code needs hot_reload.py: SKIP" '^SKIP  per-core stale code'
has "oca_ops check" '^PASS  oca_prod process check'
has "OCA virtual cycle" '^PASS  OCA virtual trader cycle 0 min ago'
has "OCA upload from updates.log" '^PASS  last OCA web host upload 0 min ago'
has "summary line" '^== [0-9]+ pass, 1 warn, 0 fail, [0-9]+ skip$'

echo "--- ws_health_check.sh: -q"
run_ws -q
hasnt "-q prints no PASS / SKIP / INFO lines" '^(PASS|SKIP|INFO)'
has "-q keeps the WARN line and the summary" '^WARN  osa_sync_list.sh md5'

echo "--- ws_health_check.sh: problems"
printf '{"switches":{"webull":{"live":"on"}}}' > ${D}/trading/live_switches.json
run_ws; rc_is "a live switch on: exit 2" 2; has "a live switch on is a FAIL" '^FAIL  no live switch on .*live switch on for webull: live is armed'
echo '{"live_night": true}' > ${D}/trading/trade_settings_live.json
run_ws; has "live_night with a live switch on is a FAIL" '^FAIL  live_night ON \(trade_settings_live.json\) and a live switch on \(webull\)'
printf '{"switches":{"webull":{"live":"view"}}}' > ${D}/trading/live_switches.json
run_ws; has "a live switch at view (reads only) is not armed" '^PASS  no live switch on'
run_ws; has "live_night alone is a WARN" '^WARN  live_night ON in trade_settings_live.json \(inactive'
echo '{"live_night": false}' > ${D}/trading/trade_settings_live.json
cp ${S}/crontab ${S}/crontab.good; echo '5 9 * * * /x/osa_trader.sh cycle --mode live' >> ${S}/crontab
run_ws; has "a live crontab line is a FAIL" '^FAIL  no live crontab lines: 1 uncommented'
has "the extra line changes the gated count? no: it is not gated" '^PASS  datareel crontab: 44 gated'
cp ${S}/crontab.good ${S}/crontab; sed -i '1s/^/#/' ${S}/crontab
run_ws; has "a missing gated line is a WARN" '^WARN  datareel crontab: 43 gated job lines: expected 44'
cp ${S}/crontab.good ${S}/crontab
echo '{"run_mode": "live"}' > ${D}/cores/personal/core.json
run_ws; has "a core in live run mode is a FAIL" '^FAIL  core personal is in LIVE run mode'
echo '{"run_mode": "paper"}' > ${D}/cores/personal/core.json
: > ${HC_VAR}/lib/drcm/osaoca.lck; : > ${HC_VAR}/lib/drcm/x_remote_flag_check
run_ws; has "a .lck and a _remote_flag_check file are not flags" '^PASS  no DRCM flags on this node'
: > ${HC_VAR}/lib/drcm/failover_flag; echo failover_flag > ${S}/remote_flags
run_ws; has "a DRCM flag here is a WARN" '^WARN  no DRCM flags on this node: failover_flag'
has "a DRCM flag on backup is a WARN" '^WARN  no DRCM flags on backup: failover_flag'
rm -f ${HC_VAR}/lib/drcm/* ${S}/remote_flags
touch -d '-10 min' ${D}/var/osa_sip_manager/heartbeat
run_ws; has "an old heartbeat is a ${SLEEPY} at this hour" "^${SLEEPY}  SIP manager heartbeat [0-9]+s old: over 120 s"
touch ${D}/var/osa_sip_manager/heartbeat
sed -i '/osa_news_manager ensure/d' ${S}/procs
run_ws; has "a stopped news manager is a ${SLEEPY} at this hour" "^${SLEEPY}  news manager running: not running"
echo "103 ${O}/cpp/bin/osa_news_manager ensure" >> ${S}/procs
echo 105 > ${S}/old_pids
run_ws; has "a core process started before the pull is a WARN with its pid" '^WARN  core personal: running the checked out code: 1 process\(es\) started before the last pull \(pids 105\)'
: > ${S}/old_pids
echo "$(date '+%F %T') ERROR finviz export: HTTP 401 Unauthorized" >> ${D}/logs/osa_sip.log
run_ws; has "a Finviz auth error in 24 h is a FAIL" '^FAIL  Finviz exports: no auth errors in 24 h \(1\)'
echo "$(date '+%F %T') INFO market data: alpaca" > ${D}/logs/osa_sip.log
echo "$(date '+%F %T') ERROR boom" >> ${D}/logs/osa_sip_manager.log
run_ws; has "an ERROR line in a manager log is a WARN" '^WARN  SIP manager: no errors in its log in 30 min: 1 line'
: > ${D}/logs/osa_sip_manager.log
echo x >> ${O}/automate/drtrade_node_gate.sh
run_ws; has "a changed node gate is a WARN" '^WARN  drtrade_node_gate.sh as committed'
has "a dirty checkout is a WARN" '^WARN  osa_prod checkout clean \(tracked files\): 1 changed'
git -C ${O} checkout -q -- automate/drtrade_node_gate.sh
git -C ${O} commit -q --allow-empty -m ahead
run_ws; has "a checkout off git-server/master is a WARN" '^WARN  osa_prod at git-server/master .*git-server/master is'
git -C ${O} update-ref refs/remotes/git-server/master HEAD
printf 'Cluster status: DEGRADED\n\tosaoca\tip-test-aws\tOK-Normal\n\tdrcmtest\tprimary-host\tOK-Normal\n' > ${S}/cm_stat
run_ws; has "cluster not HEALTHY is a FAIL" '^FAIL  cluster HEALTHY: Cluster status: DEGRADED'
has "osaoca held by backup is a FAIL" '^FAIL  osaoca OK-Normal on this node: ip-test-aws OK-Normal'
cm_ws
run_ws; hasnt "all back: no FAIL" '^FAIL'

# ---------------------------------------------------------------- backup_health_check.sh
echo "--- backup_health_check.sh: options"
run_aws --help; rc_is "--help exits 0" 0; has "--help shows the usage" '^ +backup_health_check.sh -q +only the problems'; hasnt "--help stops at the header" '^QUIET='
run_aws --nope; rc_is "an unknown option exits 2" 2

echo "--- backup_health_check.sh: the backup node"
for f in drcm_test; do rm -f ${HC_ETC}/cron.d/${f}; done; : > ${HC_ETC}/cron.d/drtrade_regression
mkdir -p ${HC_HOME}/.drsecrets; : > ${HC_HOME}/.drsecrets/host_key.kms
sed -i '/osa_sip_manager\|osa_sip_trader_manager\|osa_news_manager\|osa_ingest/d' ${S}/procs
run_aws
hasnt "no FAIL line" '^FAIL'
has "it is the backup" '^INFO  this node is the BACKUP \(osaoca: primary-host OK-Normal\)'
has "backup: nothing production runs" '^PASS  backup: no SIP / trader / news manager or osa_ingest'
has "backup: cron.d as expected" '^PASS  backup: cron.d is only 0hourly drtrade_fs_sync drtrade_regression'
has "the C++ regression managers count" '^PASS  regression managers running'
has "no live switch on (backup)" '^PASS  no live switch on \(trading/live_switches.json\)'
has "kernel options" '^PASS  kernel options audit=1'
has "ports as expected" '^PASS  listening ports as expected'
has "sshd publickey only" '^PASS  sshd offers publickey only'
has "IAM role" '^PASS  IAM role drtrade-aws'
has "KMS decrypt test" '^PASS  KMS decrypt of the host key works'
has "automatic updates off" '^PASS  automatic updates off'
has "the sync age from news/ and screeners/" '^PASS  osa_data updated by the workstation sync 0 min ago'
has "the code check names the checkout and git-server/master" '^PASS  osa_prod at git-server/master'
has "no takeover" '^PASS  no takeover in drcm.log'
rc_is "exit 1 (the sync list md5 is the only warning)" 1

echo "--- backup_health_check.sh: problems"
echo "201 ${O}/cpp/bin/osa_sip_manager ensure" >> ${S}/procs
run_aws; rc_is "a C++ SIP manager on the backup: exit 2" 2; has "a C++ SIP manager on the backup is a FAIL" '^FAIL  backup: no SIP / trader / news manager or osa_ingest: 1 running'
sed -i '/^201 /d' ${S}/procs
printf 'Cluster status: HEALTHY\n\tosaoca\tip-test-aws\tOK-Normal\n' > ${S}/cm_stat
run_aws; has "holding osaoca: the active node" '^INFO  this node HOLDS osaoca'
has "active without managers is a WARN" '^WARN  active: production managers running: none running'
has "active without the failover crontab is a FAIL" '^FAIL  active: failover crontab installed: missing'
cm_ws
echo 'BOOT_IMAGE=/vmlinuz root=/dev/x audit=1 pti=on crashkernel=1G' > ${HC_PROC}/cmdline
run_aws; has "missing kernel options are a FAIL" '^FAIL  kernel options .*: missing audit_backlog_limit=8192 vsyscall=none'
has "crashkernel is a FAIL" '^FAIL  no crashkernel reservation'
echo 'BOOT_IMAGE=/vmlinuz root=/dev/x audit=1 audit_backlog_limit=8192 pti=on vsyscall=none' > ${HC_PROC}/cmdline
: > ${S}/extra_port
run_aws; has "an extra listening port is a FAIL" '^FAIL  listening ports as expected .*unexpected: tcp 0.0.0.0:8080'
rm -f ${S}/extra_port
: > ${HC_VAR}/lib/drcm/a.lck; : > ${HC_VAR}/lib/drcm/b_remote_flag_check
run_aws; has "lock and remote flag check files are not flags" '^PASS  no DRCM flags in /var/lib/drcm'
: > ${HC_VAR}/lib/drcm/takeover
run_aws; has "a DRCM flag is a WARN" '^WARN  no DRCM flags in /var/lib/drcm: takeover'
rm -f ${HC_VAR}/lib/drcm/*
echo "signaling cluster resource failover" >> ${HC_VAR}/log/drcm/drcm.log
run_aws; has "a takeover since drcm_server started is a FAIL" '^FAIL  no takeover in drcm.log since drcm_server started: 1 takeover'
echo "Initializing CM keep alive server" >> ${HC_VAR}/log/drcm/drcm.log
run_aws; has "a restart of drcm_server starts the count again" '^PASS  no takeover in drcm.log'
printf '{"switches":{"webull":{"live":"on"}}}' > ${D}/trading/live_switches.json
run_aws; has "a live switch on is a FAIL (backup)" '^FAIL  no live switch on .*live is armed'
rm -f ${D}/trading/live_switches.json
mkdir -p ${W}/pub/python/osa_sip/osa_sip/broker; echo '# settings.py' > ${W}/pub/python/osa_sip/osa_sip/broker/settings.py
git -C ${W}/pub init -q; git -C ${W}/pub add -A; git -C ${W}/pub commit -qm b; git -C ${W}/pub update-ref refs/remotes/git-server/master HEAD
HC_OSA=${W}/pub run_aws; has "an osa_public checkout: the same switch file" '^PASS  no live switch on \(trading/live_switches.json\)'
has "an osa_public checkout: named in the code check" '^PASS  pub at git-server/master'
echo sshd > ${S}/inactive
run_aws; has "a stopped service is a FAIL" '^FAIL  sshd active and enabled: inactive / enabled'
rm -f ${S}/inactive
HC_WANT_ROLE= run_aws; has "no IAM role named (the backup node): SKIP, not a FAIL" '^SKIP  IAM role \(not an EC2 node'
run_aws -q; hasnt "-q prints no PASS / INFO lines" '^(PASS|INFO|SKIP)'

echo "${pass} passed, ${fail} failed"
[ ${fail} -eq 0 ]
