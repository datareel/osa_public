#!/bin/bash
# test_drsecrets_agent_fds.sh: the upload ssh-agent that drsecrets.sh starts must not keep the caller's open files.
# A job holding its run lock on fd 9 (oca_run.sh) starts the agent; once the job ends the lock must be free. The plain
# `ssh-agent -a` start keeps it (the 11/22 reboot case), so the test checks that too, to show it still reproduces.
# Uses a scratch socket in /dev/shm (a Unix socket path must be short) and stops its own agents. No keys involved.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

set -u
HERE=$(cd "$(dirname "$0")" && pwd)
S=$(mktemp -d /dev/shm/drsagt.XXXXXX) || exit 1
trap 'rm -rf "${S}"' EXIT
sed -n '/^_drs_agent_start() {/,/^}/p' "${HERE}/../drsecrets.sh" > "${S}/fn.sh"
[ -s "${S}/fn.sh" ] || { echo "FAIL: no _drs_agent_start in drsecrets.sh"; exit 1; }
. "${S}/fn.sh"
FAIL=0
for how in plain helper; do
    rm -f "${S}/a.sock" "${S}/a.env" "${S}/l.lock"
    (
        exec 9> "${S}/l.lock"; flock -n 9 || exit 9
        if [ "${how}" = plain ]; then ssh-agent -a "${S}/a.sock" > "${S}/a.env"; else _drs_agent_start "${S}/a.sock" > "${S}/a.env"; fi
    )
    if flock -n "${S}/l.lock" true; then r=free; else r=held; fi
    ok=$(grep -c '^SSH_AUTH_SOCK=' "${S}/a.env" 2>/dev/null)
    (. "${S}/a.env" > /dev/null; ssh-agent -k > /dev/null 2>&1)
    case "${how}/${r}/${ok}" in
        plain/held/1)  echo "ok   plain ssh-agent keeps the lock (the case being fixed still reproduces)" ;;
        plain/free/1)  echo "note plain ssh-agent released the lock here (this ssh-agent closes its files)" ;;
        helper/free/1) echo "ok   _drs_agent_start: lock free after the job, agent env written" ;;
        *)             echo "FAIL ${how}: lock ${r}, agent env lines ${ok}"; FAIL=1 ;;
    esac
done
[ ${FAIL} -eq 0 ] && echo "PASS" || echo "FAILED"
exit ${FAIL}
