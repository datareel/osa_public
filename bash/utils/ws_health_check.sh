#!/bin/bash
# ws_health_check.sh - read-only health check of the workstation (primary-host, the DRCM primary): the host, the
# cluster, the secrets, production OSA, every SIP core, the regression managers, OCA, cron, the syncs and the code.
#
#   ws_health_check.sh             every check: PASS / WARN / FAIL / SKIP per line, a summary at the end
#   ws_health_check.sh -q          only the problems (WARN / FAIL) and the summary
#   ws_health_check.sh --fetch     git fetch the git server's remote first, to compare the checkout with <remote>/master (<remote>/main where a repo has no master)
#   ws_health_check.sh --upload    also the web host upload dry runs (rsync -n, OSA and OCA, 120 s each)
#
# Read-only: it never unlocks, starts, stops or changes anything, uses no sudo (a check that needs root says SKIP)
# and never prints a secret value (drsecrets checks print variable names only).
# Exit code: 0 all pass, 1 warnings, 2 failures.
#
# Live: trading live needs a live switch on ($DATA/trading/live_switches.json, osa_trader.sh switch; 12/10/2026, no
# compile-time flag any more) AND an uncommented `--mode live` crontab line; there is no other go-live marker.
# Either one, or a core in live run mode, is a FAIL.
#
# Paths (the defaults are the workstation's; the offline tests point them at a scratch tree): HC_HOME (the datareel
# home), HC_OSA (the OSA checkout, default osa_prod), HC_OCA (oca_prod), HC_DATA, HC_OCADATA, HC_ETC (/etc),
# HC_VAR (/var), HC_PROC (/proc), HC_BACKUP (the ssh alias of the backup node),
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
        -h|--help) sed -n '2,20p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
        *) echo "unknown option $a (see --help)"; exit 2 ;;
    esac
done

HOME_DR=${HC_HOME:-/home/user}
OSA=${HC_OSA:-${HOME_DR}/git/osa_prod}
OCA=${HC_OCA:-${HOME_DR}/git/oca_prod}      # 11/20 cutover: oca_prod runs OCA
DATA=${HC_DATA:-${HOME_DR}/osa_data}
OCADATA=${HC_OCADATA:-${HOME_DR}/oca_data}
ETC=${HC_ETC:-/etc}; VAR=${HC_VAR:-/var}; PROC=${HC_PROC:-/proc}
DRS=${OSA}/automate/drsecrets.sh
BACKUP=${HC_BACKUP:-backup}                       # datareel's ssh alias to the backup (standby) node
WANT_GATED=44                                # gated, uncommented job lines in datareel's crontab (11/02: +1 news learn 04:30)
WANT_CROND="0hourly drcm_test drtrade_fs_sync"
WANT_SYNCLIST=d57683829cf073951275124dda5382aa
declare -A WANT_MD5=([${ETC}/drcm/utils/fs_has_failedover.sh]=3a3a9f868fbb4bc4eab6f1445227fcb7
                     [${ETC}/drcm/resources/osa_oca_crontab.sh]=26fb7d0af04aa0481ab7916984a6a543)

NPASS=0; NWARN=0; NFAIL=0; NSKIP=0
out()  { [ ${QUIET} -eq 1 ] && [ "$1" != WARN ] && [ "$1" != FAIL ] && return; printf '%-4s  %s\n' "$1" "$2"; }
pass() { NPASS=$((NPASS + 1)); out PASS "$*"; }
warn() { NWARN=$((NWARN + 1)); out WARN "$*"; }
fail() { NFAIL=$((NFAIL + 1)); out FAIL "$*"; }
skip() { NSKIP=$((NSKIP + 1)); out SKIP "$*"; }
info() { out INFO "$*"; }
section() { [ ${QUIET} -eq 1 ] || echo "-- $*"; }
# check <text> <test> [why when it fails] [warn: WARN instead of FAIL]
check() { if eval "$2"; then pass "$1"; elif [ -n "$4" ]; then warn "$1${3:+: $3}"; else fail "$1${3:+: $3}"; fi; }
age_of() { local f=$1; [ -e "$f" ] && echo $(( $(date +%s) - $(stat -c %Y "$f") )) || echo -1; }
hb() {          # hb <name> <heartbeat file> <max seconds> [warn]
    local hb_age=$(age_of "$2") hb_max=$3
    if [ "${hb_age}" -lt 0 ]; then fail "$1 heartbeat missing ($2)"
    else check "$1 heartbeat ${hb_age}s old" '[ "${hb_age}" -le "${hb_max}" ]' "over ${hb_max} s" "$4"; fi
}
recent_errors() {       # recent_errors <log> : tracebacks / ERROR lines in the last 30 minutes
    local since; since=$(date -d '-30 min' '+%Y-%m-%d %H:%M')
    [ -f "$1" ] || { echo 0; return; }
    awk -v s="${since}" 'substr($0,1,16) >= s' "$1" | grep -cE 'Traceback|^[0-9-]+ [0-9:]+ (ERROR|CRITICAL)'
}

[ ${QUIET} -eq 1 ] || echo "== $(hostname -s) $(date '+%F %T %Z')"
NOW_HM=$(TZ=America/New_York date +%H:%M); DOW=$(TZ=America/New_York date +%u)
TRADING=0; [ "${DOW}" -le 5 ] && [[ "${NOW_HM}" > "03:59" ]] && [[ "${NOW_HM}" < "20:00" ]] && TRADING=1
SEV=""; [ ${TRADING} -eq 1 ] || SEV=warn          # outside the trading window a sleeping manager is a WARN

# ---- 1. host
section host
info "up $(uptime -p | sed 's/^up //'), load $(cut -d' ' -f1-3 ${PROC}/loadavg) on $(nproc) threads"
running=$(uname -r); newest=$(rpm -q kernel --qf '%{VERSION}-%{RELEASE}.%{ARCH}\n' | sort -V | tail -1)
check "running the newest installed kernel (${running})" '[ "${running}" = "${newest}" ]' "newest is ${newest}: reboot" warn
l15=$(cut -d' ' -f3 ${PROC}/loadavg); th=$(nproc)
check "15 min load ${l15} under ${th} threads" 'awk -v l=${l15} -v t=${th} "BEGIN{exit !(l < t)}"' "" warn
avail=$(awk '/MemAvailable/ {print int($2/1048576)}' ${PROC}/meminfo)
check "memory available ${avail} GiB" '[ "${avail}" -ge 4 ]' "under 4 GiB" warn
swap=$(free -m | awk '/^Swap:/ {print $3}')
check "swap used ${swap:-0} MiB" '[ "${swap:-0}" -lt 4096 ]' "over 4 GiB" warn
for m in / ${HC_MOUNTS:-}; do   # HC_MOUNTS: more mount points to check (e.g. your data mounts)
    mountpoint -q "$m" 2>/dev/null || [ "$m" = / ] || continue
    pct=$(df --output=pcent "$m" | tail -1 | tr -dc 0-9)
    check "disk ${m} ${pct}% used" '[ "${pct}" -lt 85 ]' "over 85%" warn
done
check "chrony synchronized" '[ "$(timedatectl show -p NTPSynchronized --value)" = yes ]'

# ---- 2. cluster (this node is the primary)
section cluster
for s in drcm_server drcm-tunnel drra; do
    a=$(systemctl is-active "$s" 2>&1); e=$(systemctl is-enabled "$s" 2>&1)
    check "${s} active and enabled" '[ "$a" = active ] && [ "$e" = enabled ]' "${a} / ${e}"
done
CM=$(sg drcm -c "/usr/sbin/drcm_server --client --command=cm_stat" 2>&1)
check "cluster HEALTHY" 'grep -q "Cluster status: *HEALTHY" <<< "${CM}"' "$(grep 'Cluster status' <<< "${CM}" | sed 's/^ *//')"
for r in osaoca drcmtest; do
    own=$(awk -F'\t' -v r=$r '$2 == r {print $3 " " $4}' <<< "${CM}")
    check "${r} OK-Normal on this node" '[[ "${own}" == primary-host*"OK-Normal" ]]' "${own:-not listed}"
done
check "backup reachable (ssh ${BACKUP})" 'timeout 15 ssh -q -o BatchMode=yes -o ConnectTimeout=8 ${BACKUP} true' "no answer"
lf=$(ls ${VAR}/lib/drcm/ 2>/dev/null | grep -vE "\.lck$|_remote_flag_check$" | paste -sd' ')
rf=$(timeout 15 ssh -q -o BatchMode=yes -o ConnectTimeout=8 ${BACKUP} 'ls /var/lib/drcm/ | grep -vE "\.lck$|_remote_flag_check$" | paste -sd" "' 2>/dev/null)
check "no DRCM flags on this node" '[ -z "${lf}" ]' "${lf}" warn
check "no DRCM flags on backup" '[ -z "${rf}" ]' "${rf}" warn
check "node gate log writable" '[ -w ${VAR}/log/drcm/drtrade_node_gate.log ]' "fix: sudo install -o datareel -g drcm -m 664 /dev/null /var/log/drcm/drtrade_node_gate.log" warn
drsm=$(timeout 40 ssh -q -o BatchMode=yes ${BACKUP} '/etc/drcm/utils/drsm_report_check.sh --url https://datareel.com/dashboard --max-age 2400 --fail-closed primary-host' 2>&1 | tail -1)
check "DRSM sees this node's agent (backup takeover check: ALIVE)" '[[ "${drsm}" == *ALIVE* ]]' "${drsm:-no answer}" warn

# ---- 3. secrets
section secrets
st=$("${DRS}" status 2>&1)
if grep -qE 'key: *(in keyring|master)' <<< "${st}" || grep -q 'source: *master' <<< "${st}"; then pass "drsecrets key available"
else warn "drsecrets key: $(grep 'key:' <<< "${st}" | sed 's/^ *//')"; fi
grep -q 'locked: *no' <<< "${st}" && pass "drsecrets not locked" || fail "drsecrets $(grep 'locked:' <<< "${st}" | sed 's/^ *//')"
# 12/10/2026: no plaintext key files (the jobs refuse them; automate/osa_key_files_migrate.sh moves them)
check "no plaintext key files in ~/.config/osa" '! ls -d ~/.config/osa/news_keys.env ~/.config/osa/secrets.env ~/.config/osa/*_api_key > /dev/null 2>&1' "automate/osa_key_files_migrate.sh --dry-run" warn   # plain-key-refusal
for g in webull finviz news coinbase; do
    res=$("${DRS}" check "$g" 2>&1); miss=$(awk '$NF == "missing" {print $2}' <<< "${res}" | paste -sd' ')
    if ! grep -qE ' (set|missing)$' <<< "${res}"; then skip "drsecrets ${g}: $(head -1 <<< "${res}" | cut -c1-80)"
    elif [ -z "${miss}" ]; then pass "drsecrets ${g}: every variable set"
    elif [ "$g" = news ]; then info "drsecrets news: not set ${miss} (optional APIs)"
    else warn "drsecrets ${g}: missing ${miss}"; fi
done

# ---- 4. production OSA
section "production OSA (public core)"
for spec in "SIP manager;osa_sip_manager(\.py)? (start|ensure);${DATA}/var/osa_sip_manager/heartbeat;${DATA}/logs/osa_sip_manager.log" \
            "paper trader manager;osa_sip_trader_manager(\.py)? .*--mode paper;${DATA}/var/osa_sip_trader_manager/paper/heartbeat;${DATA}/logs/osa_sip_trader_manager_paper.log" \
            "news manager;osa_news_manager(\.py)?( |$);${DATA}/var/osa_news_manager/heartbeat;${DATA}/logs/osa_news_manager.log"; do
    IFS=';' read -r name pat hbf log <<< "${spec}"
    n=$(pgrep -u datareel -af "${pat}" | grep -v -- '--core' | grep -vc pgrep)
    check "${name} running" '[ "${n}" -gt 0 ]' "not running" ${SEV}
    hb "${name}" "${hbf}" 120 ${SEV}
    e=$(recent_errors "${log}")
    check "${name}: no errors in its log in 30 min" '[ "${e}" -eq 0 ]' "${e} line(s) in ${log}" warn
done
check "osa_ingest running" 'pgrep -u datareel -f "osa_ingest --follow" > /dev/null' "not running" ${SEV}
if [ -d ${OSA}/python/osa_news ]; then
    nq=$(cd ${OSA}/python/osa_news && python3 -c "
from osa_news import manager as m
c = m.load_config(m.paths.var_dir() + '/osa_news_manager/config.json')
print(c['queue_enabled'], c['queue_night'], m.night_poll(c), c['queue_open_at'])" 2>&1)
    check "news queue on (queue, night, night_poll, open_at: ${nq})" '[[ "${nq}" == "True True True "* ]]' "" warn
else
    skip "news queue settings (needs python/osa_news: osa_public; the C++ news manager reads the same config.json)"
fi
hu=$(python3 -c "import json,datetime as d;u=json.load(open('${DATA}/news/hot/hot_list.json')).get('updated','');print(int((d.datetime.now(d.timezone.utc)-d.datetime.fromisoformat(u.replace('Z','+00:00'))).total_seconds()/60))" 2>/dev/null)
hmax=30; [ ${TRADING} -eq 1 ] || hmax=240     # at night and on weekends new hot items are rare
check "hot list written ${hu:-?} min ago" '[ -n "${hu}" ] && [ "${hu}" -le "${hmax}" ]' "over ${hmax} min" warn
md=$(grep -h "market data:" ${DATA}/logs/osa_sip*.log 2>/dev/null | tail -1 | cut -c1-160)
[ -n "${md}" ] && info "last SIP run ${md}" || info "no SIP run has logged its market data source yet (Alpaca since 950b06d)"
gate=$(${OSA}/automate/drtrade_node_gate.sh ws_health_check 2>/dev/null; echo $?)
check "node gate allows on this node" '[ "${gate}" = 0 ]' "refuses (standby, failback pending, or not primary)"

# ---- 5. every core
section cores
pull=$(git -C ${OSA} log -g -1 --format=%gd --date=unix HEAD 2>/dev/null | tr -dc 0-9)    # the HEAD move (the pull), not the commit date
for cdir in ${DATA}/cores/*/; do
    c=$(basename "${cdir}"); [ -f "${cdir}core.json" ] || continue
    mode=$(python3 -c "import json;print(json.load(open('${cdir}core.json')).get('run_mode',''))" 2>/dev/null)
    [ "${mode}" = live ] && fail "core ${c} is in LIVE run mode"
    [ "$c" = claude_ai ] && ! ${OSA}/automate/osa_core.sh keygate claude_ai >/dev/null 2>&1 && { pass "core claude_ai off (no API key)"; continue; }
    pids=$(pgrep -u datareel -f -- "--core ${c}( |$)" | paste -sd' ')
    if [ -f "${cdir}var/managers.off" ]; then
        if [ -z "${pids}" ]; then pass "core ${c} (${mode}): stopped on purpose (managers.off)"
        else warn "core ${c}: managers.off is set but processes run (${pids})"; fi
        continue
    fi
    nsip=$(pgrep -u datareel -fc -- "osa_sip_manager(\.py)? .*--core ${c}( |$)")
    ntr=$(pgrep -u datareel -fc -- "osa_sip_trader_manager(\.py)? .*--core ${c}( |$)")
    check "core ${c} (${mode}): SIP manager and trader manager running" '[ "${nsip}" -gt 0 ] && [ "${ntr}" -gt 0 ]' \
        "SIP ${nsip}, trader ${ntr} process(es)" ${SEV}
    hb "core ${c} SIP manager" "${cdir}var/osa_sip_manager/heartbeat" 180 ${SEV}
    thb=$(ls ${cdir}var/osa_sip_trader_manager/*/heartbeat 2>/dev/null | head -1)
    [ -n "${thb}" ] && hb "core ${c} trader manager ($(basename $(dirname ${thb})))" "${thb}" 180 ${SEV}
    old=0; oldp=""
    for p in $(pgrep -u datareel -f -- "--core ${c}( |$)"); do
        [ "$(date -d "$(ps -o lstart= -p $p)" +%s 2>/dev/null || echo 0)" -lt "${pull:-0}" ] && { old=$((old + 1)); oldp="${oldp} $p"; }
    done
    check "core ${c}: running the checked out code" '[ "${old}" -eq 0 ]' "${old} process(es) started before the last pull (pids${oldp}): osa_update.sh core-update --core ${c} (see 'code held by running processes' for whether the pull touched them)" warn
    e=0; for l in ${cdir}logs/osa_sip_manager.log ${cdir}logs/osa_sip_trader_manager_*.log; do e=$((e + $(recent_errors "$l"))); done
    check "core ${c}: no errors in its logs in 30 min" '[ "${e}" -eq 0 ]' "${e} line(s)" warn
done

# ---- code held by running processes, by core (hc_core_stale 11/03): what a pull changed that a long-running
# process (a manager, the news / regression manager, osa_ingest) loaded at its start; per-run jobs pick new code
# up at their next run. python/osa_sip/osa_sip/hot_reload.py (stale; its CODE_TABLE says what is core-only)
section "code held by running processes"
if [ -f ${OSA}/python/osa_sip/osa_sip/hot_reload.py ]; then
    stl=$(cd ${OSA}/python/osa_sip && OSA_PUBLIC_REPO=${OSA} timeout 60 python3 -m osa_sip.hot_reload stale --format hc 2>/dev/null)
    if [ -z "${stl}" ]; then
        pass "no long-running process holds code a pull changed for it (every core)"
    else
        while IFS=$'\t' read -r sc sn swhat sfix; do
            [ -n "${sc}" ] && warn "core ${sc}: ${sn} process(es) hold old code (${swhat}): ${sfix}"
        done <<< "${stl}"
    fi
else
    skip "per-core stale code: needs the core-hot-update install (osa_sip/hot_reload.py)"
fi

# ---- live must stay off
section live
# the live switches (12/10/2026: no compile-time flag; trading/live_switches.json, osa_trader.sh switch): a live
# switch "on" is armed live trading (FAIL); "view" (read-only live calls) and "off" are not
lsrc=trading/live_switches.json
le=False
lon=$(jq -r '[(.switches // {}) | to_entries[] | select((.value.live? // "off") == "on") | .key] | join(" ")' \
      "${DATA}/${lsrc}" 2> /dev/null)
[ -n "${lon}" ] && le=True
check "no live switch on (${lsrc})" '[ "${le}" = False ]' "live switch on for ${lon}: live is armed"
CRON=$(crontab -l 2>/dev/null)
nlive=$(grep -E '^[^#]' <<< "${CRON}" | grep -cE -- '--mode live|--live')
check "no live crontab lines" '[ "${nlive}" -eq 0 ]' "${nlive} uncommented live line(s)"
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

# ---- 6. regression managers
section regression
for m in sip sip_trader; do
    n=$(pgrep -u datareel -fc -- "osa_sip_regression_manager(\.py)? .*--model ${m}( |$)")
    check "regression manager ${m} running" '[ "${n}" -gt 0 ]' "not running" ${SEV}
    hb "regression manager ${m}" "${DATA}/var/osa_regression_manager/${m}/heartbeat" 180 ${SEV}
done

# ---- 7. OCA (oca_prod managers: a virtual trader cycle every minute; oca_ops check covers the rest)
section OCA
r=$(OCA_DATA=${OCADATA} ${OCA}/cpp/bin/oca_ops check --quiet >/dev/null 2>&1; echo $?)
check "oca_prod process check (oca_ops)" '[ "$r" = 0 ]' "rc ${r}: OCA_DATA=${OCADATA} ${OCA}/cpp/bin/oca_ops check" warn
last=$(ls -t ${OCADATA}/trading/coinbase/virtual/*.jsonl 2>/dev/null | head -1)
if [ -n "${last}" ]; then
    cy=$(grep '"cycle_ok"' "${last}" | tail -1 | python3 -c "import json,sys,datetime as d
l=sys.stdin.read().strip()
t=d.datetime.fromisoformat(json.loads(l)['time']) if l else None
print(int((d.datetime.now()-t).total_seconds()/60) if t else -1)" 2>/dev/null)
    check "OCA virtual trader cycle ${cy} min ago" '[ "${cy:-999}" -ge 0 ] && [ "${cy}" -le 15 ]' "over 15 min" warn
else
    warn "no OCA virtual ledger found"
fi

# ---- 8. cron
section cron
ng=$(grep -E '^[^#].*DRTRADE_GATE' <<< "${CRON}" | grep -cE '\{DRTRADE_GATE:-true\} [^ ]+ \|\| exit 0;')
check "datareel crontab: ${ng} gated job lines" '[ "${ng}" -eq "${WANT_GATED}" ]' "expected ${WANT_GATED}" warn
check "OSA/OCA cron not paused" '! grep -qE "^#(OSA|OCA)_PAUSED#" <<< "${CRON}"' "paused lines present (osa_update.sh / standby)"
crond=$(ls ${ETC}/cron.d | paste -sd' ')
for f in ${WANT_CROND}; do check "/etc/cron.d/${f} present" '[ -f ${ETC}/cron.d/${f} ]'; done
check "no failover crontab on the primary" '[ ! -f ${ETC}/cron.d/osa_oca_failover ]' "osa_oca_failover installed here"
info "cron.d: ${crond}"

# ---- 9. syncs and uploads
section "sync and uploads"
for s in osa oca; do
    log=${VAR}/log/drcm/primary-host-${s}-filesystem-sync.log; a=$(age_of "${log}")
    if grep -q 'complete' "${log}" 2>/dev/null; then
        check "${s} sync to backup complete $(( a / 60 )) min ago" '[ "${a}" -le 600 ]' "older than 10 min" warn
    else
        warn "${s} sync: $(grep -m1 -E 'ERROR|failed|No operation' "${log}" 2>/dev/null || echo 'no log')"
    fi
done
up=${OCADATA}/website/updates.log          # oca_prod: one line per upload, rc=0 when it worked
if [ -f "${up}" ] && grep -q 'rc=0' "${up}"; then
    a=$(( $(date +%s) - $(date -d "$(grep 'rc=0' "${up}" | tail -1 | cut -d' ' -f1)" +%s) ))
    check "last OCA web host upload $(( a / 60 )) min ago" '[ "${a}" -le 7200 ]' "over 2 h" warn
else
    warn "no recent OCA web host upload found (${up})"
fi
if [ ${UPLOAD} -eq 1 ]; then
    r=$(cd ${OSA}/automate && timeout 120 bash -c 'source ./osa_upload.sh >/dev/null 2>&1; osa_upload ${OSAscreeners:-${DATA}/screeners}/sip/trader screeners/sip -n >/dev/null 2>&1'; echo $?)
    check "web host OSA upload dry run" '[ "$r" = 0 ]' "rc ${r}"
    r=$(cd ${OCA}/automate && timeout 120 bash -c 'source ./oca_upload.sh >/dev/null 2>&1; oca_upload ${OCADATA}/screeners/cip/trader screeners/cip -n >/dev/null 2>&1'; echo $?)
    check "web host OCA upload dry run" '[ "$r" = 0 ]' "rc ${r}"
fi

# ---- 10. code and installed files
section code
# the git server's remote: $OSA_GIT_REMOTE, else origin, else the checkout's first remote
GR=${OSA_GIT_REMOTE:-}; [ -n "${GR}" ] || { git -C ${OSA} remote get-url origin >/dev/null 2>&1 && GR=origin; }
[ -n "${GR}" ] || GR=$(git -C ${OSA} remote 2>/dev/null | head -n 1); GR=${GR:-origin}
# the checkout's branch on the server: master (osa_prod, osa_public), main where a repo still uses it
BR=master; git -C ${OSA} rev-parse -q --verify ${GR}/master >/dev/null 2>&1 || BR=main
REPO_NAME=$(basename "${OSA}")
if [ ${FETCH} -eq 1 ]; then git -C ${OSA} fetch -q ${GR} ${BR} 2>/dev/null || warn "git fetch ${GR} failed"; fi
head=$(git -C ${OSA} rev-parse --short HEAD); want=$(git -C ${OSA} rev-parse --short ${GR}/${BR})
check "${REPO_NAME} at ${GR}/${BR} (${head})" '[ "${head}" = "${want}" ]' "${GR}/${BR} is ${want}" warn
dirty=$(git -C ${OSA} status --porcelain --untracked-files=no | wc -l)
check "${REPO_NAME} checkout clean (tracked files)" '[ "${dirty}" -eq 0 ]' "${dirty} changed" warn
info "oca_prod at $(git -C ${OCA} rev-parse --short HEAD 2>&1)"
sl=$(md5sum < ${ETC}/drcm/my_cluster_conf/osa_sync_list.sh | cut -d' ' -f1)
check "osa_sync_list.sh md5 ${WANT_SYNCLIST:0:8}" '[ "${sl}" = "${WANT_SYNCLIST}" ]' "${sl:0:8}" warn
for f in "${!WANT_MD5[@]}"; do
    if [ -r "$f" ]; then m=$(md5sum < "$f" | cut -d' ' -f1); check "$(basename $f) md5 ${WANT_MD5[$f]:0:8}" '[ "$m" = "${WANT_MD5[$f]}" ]' "${m:0:8}" warn
    else skip "$(basename $f) (not readable)"; fi
done
check "drtrade_node_gate.sh as committed" 'git -C ${OSA} diff --quiet HEAD -- automate/drtrade_node_gate.sh' "changed in the checkout" warn

# ---- Finviz Elite (the owner, 11/02: renews October 2027, day unknown)
section finviz
check "Finviz Elite renewal (Oct 2027) not due yet" '[ "$(date +%Y%m%d)" -lt 20270915 ]' "renews Oct 2027 - confirm renewal" warn
fvlog=${DATA}/logs/osa_sip.log
fverr=0
if [ -f "${fvlog}" ]; then
    fvsince=$(date -d '-24 hours' '+%Y-%m-%d %H:%M')
    fverr=$(awk -v s="${fvsince}" 'substr($0,1,16) >= s' "${fvlog}" | grep -iE 'finviz' | grep -ciE '(http|status|code|error)[ :=]*(401|403)\b|unauthori[sz]ed|forbidden|invalid (auth|token)')
fi
check "Finviz exports: no auth errors in 24 h (${fverr})" '[ "${fverr}" -eq 0 ]' "check ~/.finviz_auth / the subscription"

echo "== ${NPASS} pass, ${NWARN} warn, ${NFAIL} fail, ${NSKIP} skip"
[ ${NFAIL} -gt 0 ] && exit 2
[ ${NWARN} -gt 0 ] && exit 1
exit 0
