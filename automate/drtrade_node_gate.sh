#!/bin/bash
#
# drtrade_node_gate.sh - may the OSA / OCA jobs run on this node right now? Exit 0 = yes, 1 = no.
#
# Every OSA and OCA crontab line starts with it ("${DRTRADE_GATE} || exit 0; ..."), so the same crontab
# block is safe on the workstation (primary) and on the AWS standby (backup) of the DRCM cluster:
#
#   not a DRCM file sync node   always yes (no /etc/drcm cluster info, or no PRIMARY_FILESYSTEMS_HOST)
#   primary (the workstation)   yes, unless this node is in DRCM standby (/var/lib/drcm/standby, DRCM 1.43+:
#                               its resources run on the backup) or a failback sync flag is waiting in
#                               /var/lib/drcm: AWS ran the jobs during a fail over and has not copied its
#                               data back yet, so a job here would work on old data (and the copy back
#                               would overwrite it)
#   backup (AWS)                while the primary is in DRCM standby (cm_stat lists it as Standby: it asked
#                               to hand over, so it answering ssh is expected), or while DRCM says the
#                               cluster has failed over AND the primary cannot be reached over ssh: a
#                               primary that still answers means it is alive, so the backup never trades
#                               next to it (split brain)
#
# Refusals go to ${DRTRADE_GATE_LOG} (default /var/log/drcm/drtrade_node_gate.log), one line each.
# DRTRADE_NODE_GATE=off skips the gate (tests, manual runs).
#
# NOTICE: Rules based automation from public market data. It is not financial advice.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

CFGFILE=${CFGFILE:-/etc/drcm/my_cluster_conf/my_cluster_info.sh}
DRCMdir=${DRCMdir:-/etc/drcm}
VARdir=${VARdir:-/var/lib/drcm}
GATE_LOG=${DRTRADE_GATE_LOG:-/var/log/drcm/drtrade_node_gate.log}
JOB=${1:-job}
STANDBY_FILE=${DRCM_STANDBY_FILE:-/var/lib/drcm/standby}

refuse() {
    echo "$(date '+%F %T') ${DRTRADE_GATE_HOST:-$(hostname -s)} ${JOB}: not run: $*" >> "${GATE_LOG}" 2> /dev/null
    exit 1
}

[ "${DRTRADE_NODE_GATE:-on}" = "off" ] && exit 0
# No cluster info file = not a DRCM node: allowed. A file this user cannot read is a DRCM node whose role is
# unknown: refused (allowing it would turn the split brain guard off on the standby without a word).
[ -e "${CFGFILE}" ] || exit 0
[ -r "${CFGFILE}" ] || refuse "cannot read the DRCM cluster info ${CFGFILE} (permissions): this node's role is unknown"
. "${CFGFILE}" > /dev/null 2>&1
[ -n "${PRIMARY_FILESYSTEMS_HOST}" ] || exit 0

# The primary is in standby: its member line in cm_stat shows Standby (Releasing while it still stops its
# resources: not yet). ${DRCM_STAT} stands in for drcm_server --client --command=cm_stat in the tests.
primary_in_standby() {
    timeout 15 ${DRCM_STAT:-${DRCM_server:-/usr/sbin/drcm_server} --client --command=cm_stat} 2> /dev/null | \
        awk -F'\t' -v h="${PRIMARY_FILESYSTEMS_HOST}" '{ split($2, a, "."); if (a[1] == h && $3 ~ /^Standby/) f = 1 }
                                                        END { exit !f }'
}

# The backup's failback sync flags (names, one a line), NONE, or UNREACHABLE. Cached for
# ${DRTRADE_GATE_REMOTE_TTL} seconds (60): every gated cron line asks the gate each minute, the backup is
# asked at most once a minute. An unreachable backup is logged once per cache period.
remote_failback_flags() {
    local cache=${DRTRADE_GATE_CACHE:-${TMPDIR:-/tmp}/drtrade_gate_remote_flags.$(id -u)}
    local ttl=${DRTRADE_GATE_REMOTE_TTL:-60} now out
    [ -n "${BACKUP_FILESYSTEMS_IP}" ] || { echo NONE; return; }
    now=$(date +%s)
    if [ -f "${cache}" ] && [ $(( now - $(stat -c %Y "${cache}" 2> /dev/null || echo 0) )) -lt ${ttl} ]; then
        cat "${cache}"; return
    fi
    out=$(timeout 20 ${SSH:-ssh} ${DRCM_SSH_OPTS} -n -o BatchMode=yes -o ConnectTimeout=10 "${BACKUP_FILESYSTEMS_IP}" \
        "ls ${REMOTE_VARdir:-/var/lib/drcm}/ 2> /dev/null | grep '_failback_sync_flag\$'; echo __OK__" 2> /dev/null)
    if [[ "${out}" == *__OK__* ]]; then
        out=$(echo "${out}" | grep -v '^__OK__$')
        [ -n "${out}" ] || out=NONE
    else
        out=UNREACHABLE
        echo "$(date '+%F %T') ${DRTRADE_GATE_HOST:-$(hostname -s)} ${JOB}: WARNING cannot ask the backup ${BACKUP_FILESYSTEMS_IP} for failback flags, running (fail open)" >> "${GATE_LOG}" 2> /dev/null
    fi
    echo "${out}" > "${cache}.$$" 2> /dev/null && mv -f "${cache}.$$" "${cache}" 2> /dev/null
    echo "${out}"
}
# Host names compare short (primary.example.com = primary, backup-host.region.compute.internal
# = backup-host), on both sides, as cm_stat's member names are matched above: a full name in
# DRTRADE_GATE_HOST or in the cluster info never makes the primary or the backup an unknown node.
host=${DRTRADE_GATE_HOST:-$(hostname -s)}
host=${host%%.*}
if [ "${host}" == "${PRIMARY_FILESYSTEMS_HOST%%.*}" ]; then
    [ -e "${STANDBY_FILE}" ] && refuse "this node is in DRCM standby (${STANDBY_FILE}): the backup runs the jobs"
    for f in "${VARdir}"/*_failback_sync_flag; do
        [ -e "${f}" ] && refuse "failback sync pending ($(basename "${f}")): the standby's data is not copied back yet"
    done
    # The backup may hold a failback flag this node never received: it was down for the whole fail over, so
    # the backup could not copy the flag here ("Cannot write failback sync flag", 2026-11-01 test). Ask the
    # backup, as the file sync does. Fails open: a backup that cannot be reached never stops the primary
    # (it may be down, and the sync script does not push to a backup it cannot check either).
    case "$(remote_failback_flags)" in
        UNREACHABLE) exit 0 ;;
        NONE|"")     exit 0 ;;
        *)           refuse "failback sync pending on the backup ${BACKUP_FILESYSTEMS_IP} ($(remote_failback_flags | tr '\n' ' ')): its data is not copied back yet" ;;
    esac
fi

if [ -n "${BACKUP_FILESYSTEMS_HOST}" ] && [ "${host}" == "${BACKUP_FILESYSTEMS_HOST%%.*}" ]; then
    primary_in_standby && exit 0        # the primary handed over on purpose: no split brain check
    state=$(${DRCM_FAILOVER_CHECK:-${DRCMdir}/utils/fs_has_failedover.sh} 2> /dev/null)
    [ "${state}" == "TRUE" ] || refuse "the cluster has not failed over (fs_has_failedover: ${state:-no answer})"
    if timeout 20 ${SSH:-ssh} ${DRCM_SSH_OPTS} -n -o BatchMode=yes -o ConnectTimeout=10 \
        "${PRIMARY_FILESYSTEMS_IP}" true > /dev/null 2>&1; then
        refuse "the primary ${PRIMARY_FILESYSTEMS_IP} still answers over ssh (split brain guard)"
    fi
    exit 0
fi
# A cluster node that is neither the primary nor the backup (a wrong host name, or a renamed node): its role is
# unknown, so it never trades next to the primary. DRTRADE_GATE_ALLOW_OTHER=yes allows it (another cluster
# member that is meant to run the jobs on its own data).
[ "${DRTRADE_GATE_ALLOW_OTHER:-no}" = "yes" ] && exit 0
refuse "host ${host} is neither PRIMARY_FILESYSTEMS_HOST (${PRIMARY_FILESYSTEMS_HOST}) nor BACKUP_FILESYSTEMS_HOST (${BACKUP_FILESYSTEMS_HOST:-unset}) in ${CFGFILE}"
