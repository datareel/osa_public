#!/bin/bash
#
# drsecrets_remote_unlock.sh - the workstation (the trusted host) keeps the standby nodes' secrets unlocked.
# Run it ON THE WORKSTATION as datareel; cron runs it hourly (personal 12/01/2026: "a script on the workstation as a
# trusted host [to] SSH to the nodes and check to see if the secrets files are unlocked and if not unlock them").
#
#   drsecrets_remote_unlock.sh [--check] [NODE ...]     default nodes: $DRSECRETS_REMOTE_NODES (backup-node)
#
# Each node opens the secrets database (drtrade_secrets.ehd) with its own RSA slot (DRSECRETS_KEY_SOURCE=file):
# its PEM private key is AES encrypted on the node and the passphrase is never stored there. The passphrase is
# here only, in ~/.config/drsecrets/node_pass/<slot>.pass (mode 600, next to master.key, outside every replicated
# folder). For each node: ssh, "drsecrets.sh status"; when the key is not in the node's keyring (a reboot, or the
# DRSECRETS_KEY_TIMEOUT expired) the passphrase goes over the ssh connection's stdin to "drsecrets.sh unlock"
# (DRSECRETS_KEY_PASSFILE=/dev/stdin): never on a command line, never in a file on the node. Then a
# "drsecrets.sh check news" proves the database opens. "In keyring" alone is not trusted: each hour the database
# must open too, else the cached key is replaced (12/06/2026: an encrypted PEM sat in the backup's keyring, every
# load failed, and this script logged OK for days). A node set to 604800 s (7 days) keeps its key for a week
# without the workstation (a failover while the workstation is down).
# A node locked by hand (drsecrets.sh lock: a deliberate stop) is left locked and only logged.
# --check: report only, unlock nothing. Exit 0 = every node unlocked, 1 = a node failed (osa_alert.sh open), 64 = usage.
# Log: ~/osa_data/logs/drsecrets_remote_unlock.log
#
# NOTICE: Rules based automation from public market data. It is not financial advice.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

set -u
CHECK=0; NODES=()
for a in "$@"; do
    case "$a" in
        --check) CHECK=1 ;;
        -h|--help) sed -n '2,23p' "$0"; exit 0 ;;
        -*) echo "ERROR - unknown option $a"; exit 64 ;;
        *) NODES+=("$a") ;;
    esac
done
[ ${#NODES[@]} -gt 0 ] || read -r -a NODES <<< "${DRSECRETS_REMOTE_NODES:-backup-node}"
HERE=$(cd "$(dirname "$0")" && pwd)
PASSDIR=${DRSECRETS_NODE_PASS_DIR:-${HOME}/.config/drsecrets/node_pass}
LOG=${HOME}/osa_data/logs/drsecrets_remote_unlock.log
mkdir -p "$(dirname "${LOG}")"
log() { echo "$(date '+%F %T') $*" | tee -a "${LOG}"; }
SSH=(ssh -o BatchMode=yes -o ConnectTimeout=15 -o ServerAliveInterval=20)
RDS='~/git/osa_prod/automate/drsecrets.sh'
# news is in the main store and in the standby store (webull live is not on the standby); "set" = the database opened
opens() { "${SSH[@]}" -n "$1" "${RDS} check news 2>&1" < /dev/null | grep -q ' set$'; }
NF=0; FAILED=""

for n in "${NODES[@]}"; do
    st=$("${SSH[@]}" -n "$n" "${RDS} status 2>&1") || { log "FAIL  $n: ssh or drsecrets.sh status failed"; NF=$((NF+1)); FAILED="${FAILED} $n"; continue; }
    slot=$(echo "${st}" | awk '/^slot:/ {print $2; exit}')
    if echo "${st}" | grep -q '^key: *in keyring'; then
        if opens "$n"; then
            log "OK    $n (${slot}): key in keyring, the database opens"
            continue
        fi
        if [ ${CHECK} -eq 1 ]; then log "WARN  $n (${slot}): key in keyring but the database does NOT open, --check: not fixed"; NF=$((NF+1)); FAILED="${FAILED} $n"; continue; fi
        log "BADKEY $n (${slot}): key in keyring but the database does not open: unlocking again"
    fi
    # "drsecrets.sh lock" is the owner's deliberate stop (a suspected leak): it is never undone from here
    if echo "${st}" | grep -q '^locked: *yes'; then log "HELD  $n (${slot}): locked by hand (drsecrets.sh lock), left locked"; continue; fi
    if [ ${CHECK} -eq 1 ]; then log "WARN  $n (${slot}): LOCKED (key not in keyring), --check: not unlocked"; NF=$((NF+1)); FAILED="${FAILED} $n"; continue; fi
    pf=${PASSDIR}/${slot}.pass
    if [ -z "${slot}" ] || [ ! -r "${pf}" ]; then log "FAIL  $n: no passphrase file for slot '${slot}' (${pf})"; NF=$((NF+1)); FAILED="${FAILED} $n"; continue; fi
    if "${SSH[@]}" "$n" "DRSECRETS_KEY_PASSFILE=/dev/stdin ${RDS} unlock" < "${pf}" > /dev/null 2>&1 \
       && opens "$n"; then
        log "UNLOCK $n (${slot}): unlocked, the database opens"
    else
        log "FAIL  $n (${slot}): unlock or check failed"; NF=$((NF+1)); FAILED="${FAILED} $n"
    fi
done

if [ -x "${HERE}/osa_alert.sh" ]; then
    if [ ${NF} -gt 0 ]; then
        echo "drsecrets_remote_unlock.sh: the standby's secrets are locked or unreachable on:${FAILED}. A takeover could not load the API keys. Log: ${LOG}" \
            | "${HERE}/osa_alert.sh" open drsecrets_remote_unlock "Standby secrets locked:${FAILED}" --quiet 180 > /dev/null 2>&1
    else
        "${HERE}/osa_alert.sh" clear drsecrets_remote_unlock "every standby node unlocked" > /dev/null 2>&1
    fi
fi
[ ${NF} -eq 0 ]
