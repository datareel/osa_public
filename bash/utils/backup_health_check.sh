#!/bin/bash
# backup_health_check.sh - read-only health check of the backup DRCM node (backup-host), run as datareel.
#
#   backup_health_check.sh             every check: PASS / WARN / FAIL / SKIP per line, a summary at the end
#   backup_health_check.sh -q          only the problems (WARN / FAIL) and the summary
#   backup_health_check.sh --fetch     git fetch the git server's remote first, to compare the checkout with <remote>/master (<remote>/main where a repo has no master)
#   backup_health_check.sh --upload    also the web host upload dry runs (rsync -n, OSA and OCA, 120 s each)
#
# Read-only: it never unlocks, starts, stops or changes anything, uses no sudo (a check that needs root says
# SKIP) and never prints a secret value (drsecrets checks print variable names only; the KMS test prints the key id).
# Exit code: 0 all pass, 1 warnings, 2 failures.
#
# Checks: boot and patching (kernel, pending reboot, kernel options, last dnf transaction, automatic updates off,
# pending security updates), the IAM role, the
# secrets (keyring, a KMS decrypt test, the variable names), services, sshd (publickey only), listening ports,
# swap and sysctl hardening, ctrl-alt-del, chrony, the node's cluster role (backup: no production managers or
# failover cron; active: the opposite), regression managers, the cluster (HEALTHY, the tunnel to the workstation,
# DRCM flags, no takeover since boot), the last workstation -> backup sync, disk space, the code and sync list.
#
# Paths (the defaults are the backup node's; the offline tests point them at a scratch tree): HC_HOME (the datareel
# home), HC_OSA (the OSA checkout, default osa_prod), HC_OCA (oca_prod), HC_DATA, HC_ETC (/etc), HC_VAR (/var),
# HC_PROC (/proc), HC_WS (the ssh alias of the workstation), HC_BACKUP_NODE (this node's cluster name),
# HC_MOUNTS (more mount points for the disk check, space separated; default none: / only).

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

QUIET=0; FETCH=0; UPLOAD=0
for a in "$@"; do
    case "$a" in
        -q|--quiet) QUIET=1 ;;
        --fetch) FETCH=1 ;;
        --upload|--uploads) UPLOAD=1 ;;
        -h|--help) sed -n '2,22p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
        *) echo "unknown option $a (see --help)"; exit 2 ;;
    esac
done

HOME_DR=${HC_HOME:-/home/user}
OSA=${HC_OSA:-${HOME_DR}/git/osa_prod}
OCA=${HC_OCA:-${HOME_DR}/git/oca_prod}      # 11/20 cutover: oca_prod runs OCA
DATA=${HC_DATA:-${HOME_DR}/osa_data}
ETC=${HC_ETC:-/etc}; VAR=${HC_VAR:-/var}; PROC=${HC_PROC:-/proc}
NODE=${HC_BACKUP_NODE:-backup-host}
DRS=${OSA}/automate/drsecrets.sh
WANT_ROLE=${HC_WANT_ROLE:-}     # an EC2 IAM role to require (12/06: the backup node has no IAM role: empty = skip)
WANT_SYNCLIST=d57683829cf073951275124dda5382aa     # the workstation check's md5 of 11/21 (the same synced file)
WANT_OPTS="audit=1 audit_backlog_limit=8192 pti=on vsyscall=none"
WANT_PORTS="tcp 0.0.0.0:22
tcp 127.0.0.1:2222
tcp 127.0.0.1:53897
tcp 127.0.0.2:53897
tcp [::]:22
udp 127.0.0.2:53897"
BACKUP_CROND="0hourly drtrade_fs_sync drtrade_regression"
WS=${HC_WS:-primary-drcm}          # datareel's ssh alias to the workstation through the drcm-tunnel

NPASS=0; NWARN=0; NFAIL=0; NSKIP=0
out()  { [ ${QUIET} -eq 1 ] && [ "$1" != WARN ] && [ "$1" != FAIL ] && return; printf '%-4s  %s\n' "$1" "$2"; }
pass() { NPASS=$((NPASS + 1)); out PASS "$*"; }
warn() { NWARN=$((NWARN + 1)); out WARN "$*"; }
fail() { NFAIL=$((NFAIL + 1)); out FAIL "$*"; }
skip() { NSKIP=$((NSKIP + 1)); out SKIP "$*"; }
info() { out INFO "$*"; }
# check <text> <test> [why when it fails] [WARN instead of FAIL]
check() { if eval "$2"; then pass "$1"; elif [ -n "$4" ]; then warn "$1${3:+: $3}"; else fail "$1${3:+: $3}"; fi; }

[ ${QUIET} -eq 1 ] || echo "== $(hostname -s) $(date -u '+%F %T UTC') ($(TZ=America/New_York date '+%T ET'))"

# ---- boot and patching
BOOT=$(who -b | awk '{print $3 " " $4}')
info "boot ${BOOT} UTC, $(uptime -p)"
running=$(uname -r)
newest=$(rpm -q kernel --qf '%{VERSION}-%{RELEASE}.%{ARCH}\n' | sort -V | tail -1)
check "running the newest installed kernel (${running})" '[ "${running}" = "${newest}" ]' "newest is ${newest}: reboot" warn
nr=$(dnf needs-restarting -r 2>&1); rc=$?
case ${rc} in
    0) pass "no reboot pending (needs-restarting)" ;;
    1) warn "reboot pending (needs-restarting): $(grep -m1 -v '^Updating' <<< "${nr}")" ;;
    *) skip "needs-restarting (needs root or dnf-utils)" ;;
esac
CMD=" $(cat ${PROC}/cmdline) "
missing=""; for o in ${WANT_OPTS}; do [[ "${CMD}" == *" ${o} "* ]] || missing+=" ${o}"; done
check "kernel options ${WANT_OPTS}" '[ -z "${missing}" ]' "missing${missing}"
check "no crashkernel reservation" '[[ "${CMD}" != *crashkernel* ]]' "crashkernel still on the command line"
last=$(dnf history list 2>/dev/null | awk -F'|' 'NR > 2 && $3 ~ /[0-9]/ {print $3; exit}' | sed 's/^ *//; s/ *$//')
[ -n "${last}" ] && info "last dnf transaction ${last}" || skip "dnf history (needs root)"

# ---- IAM role
if [ -n "${WANT_ROLE}" ]; then
    ARN=$(timeout 20 aws sts get-caller-identity --query Arn --output text 2>&1)
    check "IAM role ${WANT_ROLE}" '[[ "${ARN}" == *"assumed-role/${WANT_ROLE}/"* ]]' \
        "${ARN##*:} (EC2 console: the instance, Actions, Security, Modify IAM role -> ${WANT_ROLE})"
else
    skip "IAM role (not an EC2 node; HC_WANT_ROLE=ROLE to require one)"
fi

# ---- secrets (names only)
st=$("${DRS}" status 2>&1)
if grep -q 'key: *in keyring' <<< "${st}"; then
    pass "drsecrets host key in the keyring"
else
    warn "drsecrets host key not in the keyring (normal after a boot; a takeover unlocks it): run ${DRS} unlock"
fi
grep -q 'locked: *no' <<< "${st}" && pass "drsecrets not locked" || fail "drsecrets locked: $(grep 'locked:' <<< "${st}" | sed 's/^ *//')"
blob=${HOME_DR}/.drsecrets/host_key.kms
if [ -f "${blob}" ]; then
    kid=$(timeout 30 aws kms decrypt --ciphertext-blob "fileb://${blob}" --encryption-context purpose=drsecrets \
          --query KeyId --output text 2>&1)       # the key id only: the plaintext is never printed or kept
    check "KMS decrypt of the host key works" '[[ "${kid}" == arn:aws:kms:* ]]' "$(tail -c 220 <<< "${kid}")"
else
    skip "KMS decrypt test (no ${blob})"
fi
if grep -q 'key: *in keyring' <<< "${st}"; then
    for g in webull finviz news coinbase coinbase-trade; do
        res=$("${DRS}" check "$g" 2>&1)
        miss=$(awk '$NF == "missing" {print $2}' <<< "${res}" | paste -sd' ')
        if ! grep -qE ' (set|missing)$' <<< "${res}"; then fail "drsecrets ${g}: no answer"
        elif [ -z "${miss}" ]; then pass "drsecrets ${g}: every variable set"
        elif [ "$g" = news ]; then info "drsecrets news: not set ${miss} (optional APIs)"
        else fail "drsecrets ${g}: missing ${miss}"
        fi
    done
else
    skip "drsecrets variable check (the key is not in the keyring)"
fi
check "drsecrets upload key present" 'grep -q "upload key: *present" <<< "${st}"' "$(grep 'upload key' <<< "${st}" | sed 's/^ *//')"

# ---- services, ssh, ports
for s in drcm_server drra firewalld sshd chronyd auditd; do
    a=$(systemctl is-active "$s" 2>&1); e=$(systemctl is-enabled "$s" 2>&1)
    check "${s} active and enabled" '[ "$a" = active ] && [ "$e" = enabled ]' "${a} / ${e}"
done
# Updates are by hand since 11/02 (the owner): dnf-automatic.timer off; the pending security updates are shown as info
a=$(systemctl is-active dnf-automatic.timer 2>&1); e=$(systemctl is-enabled dnf-automatic.timer 2>&1)
check "automatic updates off (dnf-automatic.timer)" '[ "$a" != active ] && [ "$e" != enabled ]' "${a} / ${e}: sudo systemctl disable --now dnf-automatic.timer" warn
sec=$(timeout 60 dnf -q --cacheonly updateinfo list --security --updates 2>/dev/null | awk 'NF >= 3' | wc -l)
info "pending security updates (dnf cache): ${sec}$([ "${sec}" -gt 0 ] 2>/dev/null && echo ': sudo dnf upgrade --security, in a quiet window')"
methods=$(ssh -o BatchMode=yes -o PubkeyAuthentication=no -o PreferredAuthentications=none \
          -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR -o ConnectTimeout=5 \
          "$(whoami)@127.0.0.1" true 2>&1 | grep -o '([^)]*)' | tail -1)
check "sshd offers publickey only" '[ "${methods}" = "(publickey)" ]' "offers ${methods:-nothing}"
ports=$(ss -tulnH | awk '{print $1 " " $5}' | grep -vE ' (127\.0\.0\.1|\[::1\]):6010$' | sort -u)
extra=$(comm -13 <(sort -u <<< "${WANT_PORTS}") <(echo "${ports}") | paste -sd',')
gone=$(comm -23 <(sort -u <<< "${WANT_PORTS}") <(echo "${ports}") | paste -sd',')
check "listening ports as expected (22 public; loopback 2222, 53897)" '[ -z "${extra}" ]' "unexpected: ${extra}"
[ -z "${gone}" ] || warn "not listening: ${gone} (tunnel down or DRCM not up?)"
skip "firewalld rules (needs root: sudo firewall-cmd --list-all)"

# ---- memory and kernel settings
check "swap /swapfile 4G on" 'swapon --show --noheadings | grep -q "^/swapfile .*4G"'
check "vm.swappiness 10" '[ "$(cat ${PROC}/sys/vm/swappiness)" = 10 ]' "$(cat ${PROC}/sys/vm/swappiness)"
for kv in kernel.yama.ptrace_scope=1 kernel.dmesg_restrict=1 "kernel.core_pattern=|/bin/false" \
          net.ipv4.conf.all.accept_redirects=0; do
    k=${kv%%=*}; v=${kv#*=}; got=$(sysctl -n "$k" 2>&1)
    check "${k} ${v}" '[ "${got}" = "${v}" ]' "${got}"
done
check "ctrl-alt-del masked" '[ "$(systemctl is-enabled ctrl-alt-del.target 2>&1)" = masked ]'
check "chrony synchronized" '[ "$(timedatectl show -p NTPSynchronized --value)" = yes ]'

# ---- the node's cluster role
CM=$(sg drcm -c "/usr/sbin/drcm_server --client --command=cm_stat" 2>&1)
owner=$(awk -F'\t' '$2 == "osaoca" {print $3 " " $4}' <<< "${CM}")
crond=$(ls ${ETC}/cron.d | paste -sd' ')
prod=$(pgrep -u datareel -af 'osa_sip_manager(\.py)? |osa_sip_trader_manager(\.py)? |osa_news_manager(\.py)?( |$)|osa_ingest --follow' \
       | grep -vc pgrep)
if [[ "${owner}" == ${NODE}* ]]; then
    info "this node HOLDS osaoca (${owner}): backup is the ACTIVE node"
    check "active: production managers running" '[ "${prod}" -gt 0 ]' "none running" warn
    check "active: failover crontab installed" '[ -f ${ETC}/cron.d/osa_oca_failover ]' "missing"
else
    info "this node is the BACKUP (osaoca: ${owner:-not listed})"
    check "backup: no SIP / trader / news manager or osa_ingest" '[ "${prod}" -eq 0 ]' "${prod} running"
    check "backup: cron.d is only ${BACKUP_CROND}" '[ "${crond}" = "${BACKUP_CROND}" ]' "${crond}"
fi
reg=$(pgrep -u datareel -fc 'osa_sip_regression_manager(\.py)? ')
check "regression managers running" '[ "${reg}" -ge 2 ]' "${reg} processes"

# ---- live must stay off
# the live switches (12/10/2026: no compile-time flag; trading/live_switches.json, osa_trader.sh switch): a live
# switch "on" is armed live trading (FAIL); "view" (read-only live calls) and "off" are not
lsrc=trading/live_switches.json
le=False
lon=$(jq -r '[(.switches // {}) | to_entries[] | select((.value.live? // "off") == "on") | .key] | join(" ")' \
      "${DATA}/${lsrc}" 2> /dev/null)
[ -n "${lon}" ] && le=True
check "no live switch on (${lsrc})" '[ "${le}" = False ]' "live switch on for ${lon}: live is armed"
nlivep=$(pgrep -u datareel -fc -- '--mode live')
check "no process running in live mode" '[ "${nlivep}" -eq 0 ]' "${nlivep} process(es)"
# live overnight (night-eligible): live_night in any live settings file, together with a live switch on
lnf=$(python3 - "${DATA}/trading" <<'PYEOF' 2>/dev/null
import glob, json, os, sys
hits = []
for f in sorted(glob.glob(os.path.join(sys.argv[1], 'trade_settings*.json')) +
                glob.glob(os.path.join(sys.argv[1], '*', '*', 'trade_settings*.json'))):
    try:
        if json.load(open(f)).get('live_night') is True:
            hits.append(os.path.relpath(f, sys.argv[1]))
    except Exception:
        pass
print(' '.join(hits))
PYEOF
)
if [ -z "${lnf}" ]; then pass "live_night off (no live settings file turns it on)"
elif [ "${le}" = True ]; then fail "live_night ON (${lnf}) and a live switch on (${lon}): live overnight trading is armed"
else warn "live_night ON in ${lnf} (inactive while no live switch is on)"; fi

# ---- the cluster
check "cluster HEALTHY" 'grep -q "Cluster status: *HEALTHY" <<< "${CM}"' "$(grep 'Cluster status' <<< "${CM}" | sed 's/^ *//')"
check "workstation reachable through the tunnel (${WS})" 'timeout 15 ssh -q -o BatchMode=yes -o ConnectTimeout=8 ${WS} true' \
    "no answer (drcm-tunnel down?)"
flags=$(ls ${VAR}/lib/drcm/ 2>/dev/null | grep -vE "\.lck$|_remote_flag_check$" | paste -sd' ')
check "no DRCM flags in /var/lib/drcm" '[ -z "${flags}" ]' "${flags}" warn
start=$(grep -n 'Initializing CM keep alive server' ${VAR}/log/drcm/drcm.log 2>/dev/null | tail -1 | cut -d: -f1)
tk=$(tail -n +"${start:-1}" ${VAR}/log/drcm/drcm.log 2>/dev/null \
     | grep -ciE 'failover crontab install|signaling cluster resource failover|is dead, signaling')
check "no takeover in drcm.log since drcm_server started" '[ "${tk:-0}" -eq 0 ]' "${tk} takeover line(s)"

# ---- sync, disk
# the workstation's sync log is not readable from here (the tunnel key only runs the sync gate): a sync that
# copied something changes files' ctime on this node (rsync keeps the source mtimes, not the ctimes) - only news/ and screeners/, which nothing on a backup node writes
if [[ "${owner}" == ${NODE}* ]]; then
    info "last sync: backup is active, the workstation does not sync to it"
else
    newest=$(find ${DATA}/news ${DATA}/screeners -xdev -type f -cmin -60 -printf '%C@\n' 2>/dev/null | sort -n | tail -1)
    if [ -n "${newest}" ]; then
        age=$(( $(date +%s) - ${newest%.*} ))
        check "osa_data updated by the workstation sync $(( age / 60 )) min ago" '[ ${age} -le 600 ]' "older than 10 min" warn
    else
        warn "osa_data not updated in the last hour (is the workstation sync running?)"
    fi
fi
for m in / ${HC_MOUNTS:-}; do   # HC_MOUNTS: more mount points to check (e.g. your data mount)
    pct=$(df --output=pcent "$m" | tail -1 | tr -dc 0-9)
    check "disk ${m} ${pct}% used" '[ "${pct}" -lt 85 ]' "over 85%" warn
done

# ---- code
# the git server's remote: $OSA_GIT_REMOTE, else origin, else the checkout's first remote
GR=${OSA_GIT_REMOTE:-}; [ -n "${GR}" ] || { git -C ${OSA} remote get-url origin >/dev/null 2>&1 && GR=origin; }
[ -n "${GR}" ] || GR=$(git -C ${OSA} remote 2>/dev/null | head -n 1); GR=${GR:-origin}
# the checkout's branch on the server: master (osa_prod, osa_public), main where a repo still uses it
BR=master; git -C ${OSA} rev-parse -q --verify ${GR}/master >/dev/null 2>&1 || BR=main
REPO_NAME=$(basename "${OSA}")
if [ ${FETCH} -eq 1 ]; then git -C ${OSA} fetch -q ${GR} ${BR} 2>/dev/null || warn "git fetch ${GR} failed"; fi
head=$(git -C ${OSA} rev-parse --short HEAD 2>&1); want=$(git -C ${OSA} rev-parse --short ${GR}/${BR} 2>&1)
check "${REPO_NAME} at ${GR}/${BR} (${head})" '[ "${head}" = "${want}" ]' "${GR}/${BR} is ${want}$([ ${FETCH} -eq 0 ] && echo ' as last fetched; --fetch to refresh')" warn
dirty=$(git -C ${OSA} status --porcelain --untracked-files=no 2>/dev/null | wc -l)
check "${REPO_NAME} checkout clean" '[ "${dirty}" -eq 0 ]' "${dirty} changed file(s)" warn
sl=$(md5sum < ${ETC}/drcm/my_cluster_conf/osa_sync_list.sh | cut -d' ' -f1)
check "osa_sync_list.sh md5 ${WANT_SYNCLIST:0:8}" '[ "${sl}" = "${WANT_SYNCLIST}" ]' "${sl:0:8}" warn

# ---- web host uploads (optional)
if [ ${UPLOAD} -eq 1 ]; then
    r=$(cd ${OSA}/automate && timeout 120 bash -c 'source ./osa_upload.sh >/dev/null 2>&1; osa_upload ${OSAscreeners:-${DATA}/screeners}/sip/trader screeners/sip -n >/dev/null 2>&1'; echo $?)
    check "web host OSA upload dry run" '[ "$r" = 0 ]' "rc ${r}$([ "$r" = 124 ] && echo ' (timeout: drsecrets locked?)')"
    r=$(cd ${OCA}/automate && timeout 120 bash -c 'source ./oca_upload.sh >/dev/null 2>&1; oca_upload ${OCAscreeners:-${HOME_DR}/oca_data/screeners}/cip/trader screeners/cip -n >/dev/null 2>&1'; echo $?)
    check "web host OCA upload dry run" '[ "$r" = 0 ]' "rc ${r}$([ "$r" = 124 ] && echo ' (timeout: drsecrets locked?)')"
fi

echo "== ${NPASS} pass, ${NWARN} warn, ${NFAIL} fail, ${NSKIP} skip"
[ ${NFAIL} -gt 0 ] && exit 2
[ ${NWARN} -gt 0 ] && exit 1
exit 0
