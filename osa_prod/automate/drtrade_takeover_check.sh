#!/bin/bash
#
# drtrade_takeover_check.sh - can the backup take over OSA and OCA right now, and run them? READ ONLY: it changes
# nothing on either node. Run it on the workstation as datareel (it reaches backup with ssh backup), any day, and every
# Saturday before the Sunday patch window (personal 11/29/2026: failover problems must show up before a takeover, not
# during one; the Sunday window is 2 hours at most).
#
#   automate/drtrade_takeover_check.sh [--quick]      --quick: skip the promote dry runs (they read every day: about 20
#                                                     minutes and a load near 4 on the 2 CPU backup: run them off hours)
#
# Each check is one of the problems the 11/29/2026 failover hit, so none of them can come back unnoticed:
#    1 backup answers; DRCM sees both nodes
#    2 the same osa_prod / oca_prod commit on both nodes, clean checkouts
#    3 every osa_prod cpp/bin file has the same sha256 on both nodes (build once on the workstation, rsync)
#    4 the failover crontab on backup carries the OSA and OCA ensure lines (the takeover starts them from it)
#    5 the EPDB keys load on backup from a process that outlives its session (the keyring revoke of 11/29)
#    6 no plaintext key file on backup (personal 11/29: keys from EPDB only), no plain broker session token file
#      (owner 12/10/2026: tokens only in each node's encrypted key store), and no live trading key loads there
#      (the standby store has none: drsecrets_standby_sync.sh)
#    7 the personal core and the AI traders follow the active node ("node": "active") on both nodes; "node": "off" = turned off, never started on any node
#    8 OSA promote dry run on backup: every replicated day reads (exit 0); 9 the same for OCA
#   10 backup readiness (osa_premarket_ready.sh --no-write) has no FAIL
#   11 backup resources: free memory, swap, disk, load
# Exit 0 = backup can take over, 1 = a FAIL (named), 64 = usage. Record: ~/reboot_records/<stamp>_takeover_check.log
#
# NOTICE: Rules based automation from public market data. It is not financial advice.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

set -u
QUICK=0
case "${1:-}" in --quick) QUICK=1 ;; "") ;; -h|--help) sed -n '2,25p' "$0"; exit 0 ;; *) sed -n '2,25p' "$0"; exit 64 ;; esac
[ "$(id -un)" = datareel ] || { echo "ERROR - run this as datareel"; exit 64; }
BACKUP=${DRTRADE_BACKUP:-backup}
SSH=(ssh -o BatchMode=yes -o ConnectTimeout=15 -o ServerAliveInterval=30 -n "${BACKUP}")
H=/home/user
REC=${H}/reboot_records/$(date +%Y%m%d_%H%M%S)_takeover_check.log
mkdir -p "$(dirname "${REC}")"; exec > >(tee -a "${REC}") 2>&1
NP=0; NW=0; NF=0
pass() { echo "PASS  $*"; NP=$((NP + 1)); }
warn() { echo "WARN  $*"; NW=$((NW + 1)); }
fail() { echo "FAIL  $*"; NF=$((NF + 1)); }
aws() { "${SSH[@]}" "$@"; }
echo "drtrade_takeover_check.sh on $(hostname -s) at $(date '+%F %T %Z')$( [ ${QUICK} -eq 1 ] && echo ' (--quick)')"

# 1 reach + DRCM
if [ "$(aws hostname -s 2> /dev/null)" = "" ]; then fail "1 backup does not answer (${BACKUP})"; echo "== RESULT: backup unreachable"; exit 1; fi
st=$(timeout 15 /usr/sbin/drcm_server --client --command=cm_stat 2>&1)
if echo "${st}" | grep -q 'M e m b e r'; then
    up=$(echo "${st}" | awk -F'\t' '$3 ~ /^(Up|Standby)/ {n++} END {print n+0}')
    [ "${up}" -ge 2 ] && pass "1 backup answers; DRCM lists both nodes Up/Standby" || fail "1 DRCM lists ${up} node(s) Up/Standby: $(echo "${st}" | grep -E 'Up|Down|Standby' | tr '\t' ' ' | head -2 | tr '\n' ';')"
else fail "1 cm_stat gave no answer (the drcm group needs /etc/drcm/.auth root:drcm 0750)"; fi

# 2 same commits, clean
for r in osa_prod oca_prod; do
    l=$(cd ${H}/git/${r} && echo "$(git rev-parse --short HEAD) $(git status --porcelain | wc -l)")
    a=$(aws "cd ~/git/${r} && echo \$(git rev-parse --short HEAD) \$(git status --porcelain | wc -l)")
    # a change seen once can be a job writing a scratch file for a moment (11/29: oca_prod on backup, gone a minute later):
    # asked again after 20 s, and a lasting one is named
    if [ "${a#* }" != 0 ] || [ "${l#* }" != 0 ]; then
        sleep 20
        l=$(cd ${H}/git/${r} && echo "$(git rev-parse --short HEAD) $(git status --porcelain | wc -l)")
        a=$(aws "cd ~/git/${r} && echo \$(git rev-parse --short HEAD) \$(git status --porcelain | wc -l)")
        [ "${a#* }" != 0 ] && echo "      backup ${r}: $(aws "cd ~/git/${r} && git status --porcelain | head -3 | tr '\n' ' '")"
        [ "${l#* }" != 0 ] && echo "      workstation ${r}: $(cd ${H}/git/${r} && git status --porcelain | head -3 | tr '\n' ' ')"
    fi
    if [ "${l% *}" = "${a% *}" ] && [ "${l#* }" = 0 ] && [ "${a#* }" = 0 ]; then pass "2 ${r} ${l% *} on both, clean"
    else fail "2 ${r}: workstation ${l% *} (${l#* } changed), backup ${a% *} (${a#* } changed): pull on both, commit nothing local"; fi
done

# 3 binaries
inv='cd ~/git/osa_prod/cpp/bin && find . -type f -printf "%P\n" | while read f; do echo "$(sha256sum "$f" | cut -c1-32) $f"; done | LC_ALL=C sort'
d=$(diff <(bash -c "${inv}") <(aws "${inv}") | grep -c '^[<>]')
[ "${d}" = 0 ] && pass "3 every osa_prod cpp/bin file is identical on both ($(bash -c "${inv}" | wc -l) files)" \
    || fail "3 ${d} cpp/bin line(s) differ: build on the workstation, rsync -a --delay-updates ~/git/osa_prod/cpp/bin/ ${BACKUP}:git/osa_prod/cpp/bin/"

# 4 failover crontab
fc=$(aws 'f=/etc/drcm/crontabs/osa_oca_failover; [ -r $f ] || exit 9; for k in osa_sip_manager.sh osa_trader_manager.sh osa_news_manager.sh osa_hold_manager.sh osa_core_engine.sh oca_cip_manager.sh; do grep -v "^#" $f | grep -q "$k" || echo "$k"; done'); rc=$?
if [ ${rc} -eq 9 ]; then fail "4 backup cannot read /etc/drcm/crontabs/osa_oca_failover"
elif [ -z "${fc}" ]; then pass "4 backup failover crontab carries the OSA and OCA manager ensure lines"
else fail "4 backup failover crontab lacks: $(echo ${fc})"; fi

# 5 keys from a detached process (the keyring revoke)
aws 'rm -f ~/.cache/takeover_keys.out; nohup setsid bash -c "sleep 8; cd ~/git/osa_prod; for g in webull news finviz gemini; do ( source automate/drsecrets.sh \$g > /dev/null 2>&1 && echo \"\$g ok\" || echo \"\$g FAIL\" ); done > ~/.cache/takeover_keys.out 2>&1" > /dev/null 2>&1 < /dev/null &'
sleep 20
k=$(aws 'cat ~/.cache/takeover_keys.out 2>/dev/null; rm -f ~/.cache/takeover_keys.out')
if [ -n "${k}" ] && ! echo "${k}" | grep -q FAIL; then pass "5 EPDB keys load on backup from a detached process: $(echo ${k})"
else fail "5 EPDB key loads on backup from a detached process: ${k:-no answer} (drsecrets.sh _drs_session; drsecrets.sh status)"; fi

# 6 plaintext keys
# (review 12/10 F5: an ssh failure, exit 255, is a FAIL, never an empty answer read as a PASS)
pk=$(aws 'ls ~/.config/osa/*api_key* ~/.config/oca/*api_key* ~/.config/oca/*coinbase*key*.json ~/.config/osa/news_keys.env ~/.config/osa/secrets.env 2>/dev/null'); pkrc=$?   # plain-key-refusal
if [ ${pkrc} -eq 255 ]; then fail "6 plaintext key files on backup: no answer (ssh failed)"
elif [ -z "${pk}" ]; then pass "6 no plaintext key file on backup"
else fail "6 plaintext key file(s) on backup: $(echo ${pk}) (automate/osa_key_files_migrate.sh there)"
fi
pt=$(aws 'ls -d ~/osa_data/trading/*/*/token/token.txt ~/osa_data/trading/*/*/token/oauth.json ~/osa_data/cores/*/trading/*/*/token/token.txt ~/osa_data/cores/*/trading/*/*/token/oauth.json 2>/dev/null'); ptrc=$?
if [ ${ptrc} -eq 255 ]; then fail "6 plain session token files on backup: no answer (ssh failed)"
else [ -z "${pt}" ] && pass "6 no plain broker session token file on backup" || fail "6 plain session token file(s) on backup: $(echo ${pt}) (automate/osa_webull_2fa_migrate.sh there)"; fi
lk=$(aws 'cd ~/git/osa_prod && { automate/drsecrets.sh check webull alpaca-live schwab coinbase-trade 2>/dev/null; echo "__rc=$?"; } | awk '"'"'/^__rc=/ {print; next} $NF == "set" && ($2 ~ /LIVE/ || $2 ~ /^SCHWAB_/ || $2 ~ /^COINBASE_TRADE_/) {print $2}'"'"''); lkrc=$?
lkcheck=$(echo "${lk}" | sed -n 's/^__rc=//p'); lk=$(echo "${lk}" | grep -v '^__rc=')
if [ ${lkrc} -eq 255 ] || [ -z "${lkcheck}" ]; then fail "6 live trading keys on backup: no answer (ssh failed)"
elif [ -z "${lk}" ]; then pass "6 no live trading key in backup's secrets store (drsecrets.sh check exit ${lkcheck}: a store that does not open loads no key; row 5)"
else fail "6 live trading key(s) load on backup: $(echo ${lk}) (rebuild the standby store: drsecrets_standby_sync.sh --run)"
fi

# 7 node active (review 12/10 F5: both nodes must say the same for each core; "off" passes only when both say off;
# an ssh failure is a FAIL)
na() { python3 -I -c 'import json,sys,glob,os
out=[]
for c in ("personal","ai_core_a","ai_core_b"):
    p=os.path.expanduser("~/osa_data/cores/%s/core.json"%c)
    try: n=json.load(open(p)).get("node","")
    except Exception as e: n="unreadable"
    out.append("%s=%s"%(c,n or "unset"))
print(" ".join(out))'; }
lw=$(na); la=$(aws "$(declare -f na); na"); larc=$?
bad7=""
for kv in ${lw}; do
    c=${kv%%=*} n=${kv#*=}
    [ "${n}" == active ] || [ "${n}" == off ] || bad7="${bad7} workstation ${kv}"
done
for kv in ${la}; do
    c=${kv%%=*} n=${kv#*=}
    [ "${n}" == active ] || [ "${n}" == off ] || bad7="${bad7} backup ${kv}"
done
if [ ${larc} -eq 255 ] || [ -z "${la}" ]; then fail "7 node active: no answer from the backup (ssh failed)"
elif [ "${lw}" != "${la}" ]; then fail "7 the nodes differ: workstation ${lw}; backup ${la} (an active core on one and off on the other is not taken over)"
elif [ -z "${bad7}" ]; then pass "7 personal, ai_core_a, ai_core_b follow the active node (or are off) on both: ${lw}"
else fail "7 not node active:${bad7}"; fi

# 8 + 9 promote dry runs
if [ ${QUICK} -eq 0 ]; then
    for side in osa oca; do
        o=$(aws "cd ~/git/${side}_prod && timeout 1800 automate/${side}_repl_promote.sh 2>&1 | tail -1"); n=$([ ${side} = osa ] && echo 8 || echo 9)
        case "${o}" in *"exit 0") pass "${n} ${side} promote dry run on backup: ${o##*: }" ;; *) fail "${n} ${side} promote dry run on backup: ${o:-no answer}" ;; esac
    done
else warn "8-9 promote dry runs skipped (--quick)"; fi

# 10 backup readiness
rd=$(aws 'cd ~/git/osa_prod && export OSA_REPO=$PWD && . bash/env/set_vars.sh > /dev/null 2>&1; timeout 900 automate/osa_premarket_ready.sh --no-write 2>&1' | grep -E '^(FAIL|WARN|== )')
# a standby backup (no <hub>/PROMOTED: the workstation runs OSA) runs no managers by design, so the readiness rows about a
# running node (1 crontab, 2 managers, 5 dev cores, 11 news worker, 14 last runs: a fresh standby has no run history) are
# not failures there (11/30 failback, 12/01 backup node standby)
sb=""; aws '[ -e ~/osa_objrepl_hub/PROMOTED ]' || sb=1
fl=$(echo "${rd}" | grep '^FAIL' | { if [ -n "${sb}" ]; then grep -v -E '^FAIL +(1|2|5|11|14) '; else cat; fi; } | cut -c7-90 | tr '\n' ';')
[ -z "${fl}" ] && pass "10 backup readiness$( [ -n "${sb}" ] && echo ' (standby: running-node rows 1, 2, 5, 11, 14 not counted)'): $(echo "${rd}" | grep '^== ' | tail -1 | sed 's/^== //')" || fail "10 backup readiness FAIL rows: ${fl}"

# 11 resources
rs=$(aws 'free -m | awk "/Mem:/{a=\$7} /Swap:/{s=\$3} END{print a, s}"; df -P ~/osa_data | awk "NR==2{print int(\$4/1048576)}"; cut -d" " -f2 /proc/loadavg; nproc')
read -r av sw <<< "$(echo "${rs}" | sed -n 1p)"; dk=$(echo "${rs}" | sed -n 2p); ld=$(echo "${rs}" | sed -n 3p); np=$(echo "${rs}" | sed -n 4p)
msg="11 backup: ${av} MB memory available, swap ${sw} MB used, ${dk} GB free on osa_data, load ${ld} on ${np} CPUs"
if [ "${av:-0}" -lt 1000 ] || [ "${dk:-0}" -lt 20 ]; then fail "${msg}"
elif awk -v l="${ld}" -v n="${np}" 'BEGIN{exit !(l > n)}'; then warn "${msg} (load above the CPU count)"
else pass "${msg}"; fi

echo
echo "== RESULT: ${NP} pass, ${NW} warn, ${NF} fail$( [ ${NF} -eq 0 ] && echo ': backup can take over' || echo ': fix the FAIL rows before a failover')"
echo "Log: ${REC}"
[ ${NF} -eq 0 ]
