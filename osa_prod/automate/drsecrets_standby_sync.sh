#!/bin/bash
#
# drsecrets_standby_sync.sh - rebuild the standby nodes' secrets store from the workstation's main one and put it on
# the nodes (personal 12/05/2026: the standby nodes hold only what a takeover needs; no live-trading keys).
# Run it ON THE WORKSTATION as datareel, after any change to the main store. DRY RUN unless --run.
#
#   drsecrets_standby_sync.sh [--run] [NODE ...]        default nodes: $DRSECRETS_STANDBY_NODES (backup-node backup-node-2)
#
#   1. copies the main store (~/.drsecrets/drtrade_secrets.ehd/.ehx) into a private RAM folder (/dev/shm)
#   2. deletes the live-trading records ($DRSECRETS_STANDBY_EXCLUDE: webull/live coinbase/trade alpaca/live
#      schwab/live tradestation/app; a record that is not there is skipped)
#   3. re-encrypts the copy (epdb --rekey): every RSA user of the main store dropped, the database password set to the
#      standby password (~/.config/drsecrets/standby_db.pass, made on 12/05/2026, the workstation only)
#   4. adds one RSA slot per node from ~/.config/drsecrets/node_pub/<slot>.pub (the node's slot is its drsecrets.conf
#      DRSECRETS_USER, read with "drsecrets.sh status" over ssh)
#   5. checks: the standby password opens it, the node slots are there, no excluded record is left, the record count
#   6. --run: keeps the result as ~/.drsecrets/standby/drtrade_secrets.ehd/.ehx (the old pair as .prev), copies it to
#      each node's ~/.drsecrets/ (the node's old pair to .prev, removed after the check), then on each node that is
#      unlocked: "drsecrets.sh check webull" must find the paper keys and no live key (a locked node, such as
#      a cloud host by default, is only copied)
# The live-trading keys never leave the workstation. Exit 0 = done, 1 = a step failed (named), 64 = usage.
#
# NOTICE: Rules based automation from public market data. It is not financial advice.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

set -u
umask 077
RUN=0; NODES=()
for a in "$@"; do
    case "$a" in
        --run) RUN=1 ;;
        -h|--help) sed -n '2,24p' "$0"; exit 0 ;;
        -*) echo "ERROR - unknown option $a"; exit 64 ;;
        *) NODES+=("$a") ;;
    esac
done
[ ${#NODES[@]} -gt 0 ] || read -r -a NODES <<< "${DRSECRETS_STANDBY_NODES:-backup-node backup-node-2}"
EPDB=${EPDB_AUTH_TOOL:-/usr/bin/epdb_auth_tool}
MAIN=${HOME}/.drsecrets/drtrade_secrets
MKEY=${HOME}/.config/drsecrets/master.key
SPASS=${HOME}/.config/drsecrets/standby_db.pass
PUBDIR=${HOME}/.config/drsecrets/node_pub
OUT=${HOME}/.drsecrets/standby
EXCLUDE=${DRSECRETS_STANDBY_EXCLUDE:-webull/live coinbase/trade alpaca/live schwab/live tradestation/app}
SSH=(ssh -o BatchMode=yes -o ConnectTimeout=15)
die() { echo "FAIL  $*"; exit 1; }
for f in "${MAIN}.ehd" "${MAIN}.ehx" "${MKEY}" "${SPASS}"; do [ -r "$f" ] || die "missing $f"; done

T=$(mktemp -d -p /dev/shm standby_sync.XXXXXX) || die "no RAM folder"
trap 'shred -u "${T}"/* 2> /dev/null; rm -rf "${T}"' EXIT
cp -p "${MAIN}.ehd" "${T}/drtrade_secrets.ehd" && cp -p "${MAIN}.ehx" "${T}/drtrade_secrets.ehx" || die "copy"
DB=${T}/drtrade_secrets.ehd

# 2 the live-trading records out
for r in ${EXCLUDE}; do
    o=$("${EPDB}" --key="${MKEY}" --delete-record="$r" --yes "${DB}" 2>&1)
    case "$o" in *Deleted*) echo "      removed $r" ;; *"not in the database"*) ;; *) die "delete $r: ${o}" ;; esac
done

# 3 re-encrypt: drop every RSA user of the main store, the standby password
miss=$(printf '' | "${EPDB}" --key="${MKEY}" --rekey "${DB}" 2>&1 | sed -n 's/^ *rsa:\([^=]*\)=.*/\1/p')
{ for u in ${miss}; do echo "drop-rsa:${u}=yes"; done; echo "new-password=$(head -1 "${SPASS}")"; } > "${T}/rk"
o=$("${EPDB}" --key="${MKEY}" --rekey --rekey-file="${T}/rk" "${DB}" 2>&1) || die "rekey: $(echo "$o" | tail -2)"
rm -f "${T}"/*rekey-backup* 2> /dev/null
shred -u "${T}/rk"

# 4 one slot per node
for n in "${NODES[@]}"; do
    s=$("${SSH[@]}" -n "$n" '~/git/osa_prod/automate/drsecrets.sh status 2>&1' | awk '/^slot:/ {print $2; exit}')
    [ -n "$s" ] && [ -r "${PUBDIR}/${s}.pub" ] || die "$n: no slot name or no ${PUBDIR}/${s}.pub"
    "${EPDB}" --password-file="${SPASS}" --add-rsa-key="${PUBDIR}/${s}.pub" --add-username="$s" "${DB}" > /dev/null 2>&1 || die "add slot $s"
    echo "      slot ${s} (${n})"
done

# 5 checks
csv=$("${EPDB}" --password-file="${SPASS}" --db-list --csv "${DB}" 2> /dev/null) || die "the standby password does not open the new store"
"${EPDB}" --key="${MKEY}" --db-list --csv "${DB}" > /dev/null 2>&1 && die "the main master key still opens the standby store"
titles=$(echo "${csv}" | python3 -I -c 'import csv,sys; r=list(csv.reader(sys.stdin)); print("\n".join(sorted({x[0] for x in r[1:] if x})))')
for r in ${EXCLUDE}; do echo "${titles}" | grep -qx "$r" && die "excluded record $r is still there"; done
echo "PASS  standby store: $(echo "${titles}" | grep -c .) records, no live-trading record, the standby password opens it, the main key does not"
if [ ${RUN} -eq 0 ]; then echo "DRY RUN: nothing kept or copied (--run to install on: ${NODES[*]})"; exit 0; fi

# 6 keep and copy
mkdir -p "${OUT}"
for x in ehd ehx; do [ -f "${OUT}/drtrade_secrets.$x" ] && mv -f "${OUT}/drtrade_secrets.$x" "${OUT}/drtrade_secrets.$x.prev"; cp -p "${T}/drtrade_secrets.$x" "${OUT}/drtrade_secrets.$x"; done
rc=0
for n in "${NODES[@]}"; do
    # keep the node's pair as .prev (a first install has none: nothing to keep; review 12/10 F4)
    "${SSH[@]}" -n "$n" 'mkdir -p -m 700 ~/.drsecrets && cd ~/.drsecrets && for x in ehd ehx; do if [ -f drtrade_secrets.$x ]; then cp -p drtrade_secrets.$x drtrade_secrets.$x.prev || exit 1; else rm -f drtrade_secrets.$x.prev; fi; done' || { echo "FAIL  $n: keep .prev"; rc=1; continue; }
    if ! rsync -a "${OUT}/drtrade_secrets.ehd" "${OUT}/drtrade_secrets.ehx" "$n:.drsecrets/"; then
        # a copy that failed part way must not leave a mismatched pair: the previous pair goes back (F4)
        "${SSH[@]}" -n "$n" 'cd ~/.drsecrets && for x in ehd ehx; do if [ -f drtrade_secrets.$x.prev ]; then mv -f drtrade_secrets.$x.prev drtrade_secrets.$x; else rm -f drtrade_secrets.$x; fi; done'
        echo "FAIL  $n: copy (the previous store is back where there was one)"; rc=1; continue
    fi
    st=$("${SSH[@]}" -n "$n" '~/git/osa_prod/automate/drsecrets.sh status 2>&1')
    if echo "${st}" | grep -q '^key: *in keyring'; then
        chk=$("${SSH[@]}" -n "$n" '~/git/osa_prod/automate/drsecrets.sh check webull 2>&1')
        # paper keys load, no live key does (owner 12/10/2026: live keys stay on the primary)
        if echo "${chk}" | grep -q 'WEBULL_PAPER_APP_KEY .* set$' && ! echo "${chk}" | grep -q 'WEBULL_LIVE_[A-Z_]* .* set$'; then
            "${SSH[@]}" -n "$n" 'shred -u ~/.drsecrets/drtrade_secrets.ehd.prev ~/.drsecrets/drtrade_secrets.ehx.prev 2> /dev/null; true'
            echo "OK    $n: installed and checked (paper keys load)"
        else
            "${SSH[@]}" -n "$n" 'cd ~/.drsecrets && mv -f drtrade_secrets.ehd.prev drtrade_secrets.ehd && mv -f drtrade_secrets.ehx.prev drtrade_secrets.ehx'
            echo "FAIL  $n: the new store did not load; the previous one is back"; rc=1
        fi
    else
        "${SSH[@]}" -n "$n" 'shred -u ~/.drsecrets/drtrade_secrets.ehd.prev ~/.drsecrets/drtrade_secrets.ehx.prev 2> /dev/null; true'
        echo "OK    $n: installed (the node is locked: not checked)"
    fi
done
exit ${rc}
