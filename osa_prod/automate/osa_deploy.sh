#!/bin/bash
#
# osa_deploy.sh - deploy osa_prod to BOTH nodes in one step, so backup can never fall behind the workstation (personal
# 11/29/2026: "If the code, binaries, config and data are updated correctly we should not need daily checks").
# Run it ON THE WORKSTATION as datareel. DRY RUN unless --run.
#
#   automate/osa_deploy.sh [--run] [--no-restart] [--force]
#
#   1. checks: both checkouts clean, backup answers, which node runs OSA now (the active one: the workstation, or backup
#      after a takeover: <hub>/PROMOTED there)
#   2. pull: git pull --ff-only of git-server/master (the upstream) on both nodes (the same commit after it, or stop)
#   3. build, on the workstation only (backup never builds: personal 11/29, build once + rsync):
#        workstation active  -> osa_update.sh update --no-pull (stops OSA, builds, installs with cp .new + mv,
#                               restarts what it stopped)
#        workstation standby -> cmake --build cpp/build (nothing OSA runs there)
#   4. rsync -a --delay-updates cpp/bin/ to backup (each file renamed into place: a running binary keeps its old image)
#   5. backup active: a restart there so its programs run the new files (osa_update.sh stop + start --no-restart: cron
#      starts the managers, each in its own session), only for programs whose binary changed
#   6. config sync from the workstation (osa_config_sync.sh sync --run) when the workstation is active; after a
#      takeover backup's config is the current one and nothing is synced
#   7. osa_premarket_ready.sh --record on both, then the parity check: same commit, clean, every cpp/bin sha256 equal
#
# --no-restart: install only (steps 3 and 5 without restarts). Restarts are refused Mon-Fri 09:25-16:05 ET unless
# --force (a deploy never interrupts the session). Exit 0 = both nodes equal, 1 = a step failed (named), 64 = usage.
# Record: ~/reboot_records/<stamp>_osa_deploy.log
#
# NOTICE: Rules based automation from public market data. It is not financial advice.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

set -u
RUN=0; RESTART=1; FORCE=0
for a in "$@"; do
    case "$a" in
        --run) RUN=1 ;;
        --no-restart) RESTART=0 ;;
        --force) FORCE=1 ;;
        -h|--help) sed -n '2,30p' "$0"; exit 0 ;;
        *) echo "ERROR - unknown option $a"; exit 64 ;;
    esac
done
[ "$(id -un)" = datareel ] || { echo "ERROR - run this as datareel"; exit 64; }
export TZ=${TZ:-America/New_York}
BACKUP=${DRTRADE_BACKUP:-backup}
H=/home/user
REPO=${OSA_DEPLOY_REPO:-${H}/git/osa_prod}
SSH=(ssh -o BatchMode=yes -o ConnectTimeout=15 -o ServerAliveInterval=30 -n "${BACKUP}")
REC=${H}/reboot_records/$(date +%Y%m%d_%H%M%S)_osa_deploy.log
mkdir -p "$(dirname "${REC}")"; exec > >(tee -a "${REC}") 2>&1
aws() { "${SSH[@]}" "$@"; }
step() { echo; echo "== $*"; }
die() { echo "FAIL  $*"; echo; echo "== RESULT: deploy stopped at the step above. Log: ${REC}"; exit 1; }
do_ws()  { if [ ${RUN} -eq 1 ]; then echo "RUN   [ws] $*"; bash -c "$*"; else echo "DRY   [ws] $*"; fi; }
do_aws() { if [ ${RUN} -eq 1 ]; then echo "RUN   [backup] $*"; aws "$*"; else echo "DRY   [backup] $*"; fi; }
echo "osa_deploy.sh $( [ ${RUN} -eq 1 ] && echo --run || echo '(dry run)') on $(hostname -s) at $(date '+%F %T %Z')"

in_session() {   # Mon-Fri 09:25-16:05 ET
    local d h; d=$(date +%u); h=$(date +%H%M)
    [ "${d}" -le 5 ] && [ "${h}" -ge 0925 ] && [ "${h}" -le 1605 ]
}
if [ ${RESTART} -eq 1 ] && in_session && [ ${FORCE} -eq 0 ]; then
    echo "NOTE  inside the session (Mon-Fri 09:25-16:05 ET): --no-restart applies (install only; --force to restart anyway)"
    RESTART=0
fi

step "1. Checks"
[ -z "$(git -C "${REPO}" status --porcelain)" ] || die "the workstation's osa_prod has local changes: $(git -C "${REPO}" status --porcelain | head -3 | tr '\n' ' ')"
aws true || die "backup (${BACKUP}) does not answer"
[ -z "$(aws 'cd ~/git/osa_prod && git status --porcelain')" ] || die "backup's osa_prod has local changes"
if aws '[ -e ~/osa_objrepl_hub/PROMOTED ]'; then ACTIVE=aws; else ACTIVE=ws; fi
WS_STANDBY=0; [ -e /var/lib/drcm/standby ] && WS_STANDBY=1
echo "PASS  both checkouts clean; OSA runs on the $( [ ${ACTIVE} = aws ] && echo 'backup (taken over)' || echo workstation)$( [ ${WS_STANDBY} = 1 ] && echo ', the workstation is in DRCM standby')"

step "2. Pull git-server/master on both nodes"
do_ws "git -C ${REPO} pull -q --ff-only"
do_aws "cd ~/git/osa_prod && git pull -q --ff-only"
if [ ${RUN} -eq 1 ]; then
    a=$(git -C "${REPO}" rev-parse HEAD); b=$(aws 'cd ~/git/osa_prod && git rev-parse HEAD')
    [ "${a}" = "${b}" ] || die "after the pull the nodes differ: workstation ${a:0:8}, backup ${b:0:8}"
    echo "PASS  both at ${a:0:8}"
fi

step "3. Build on the workstation"
if [ ${ACTIVE} = ws ] && [ ${WS_STANDBY} = 0 ]; then
    do_ws "${REPO}/automate/osa_update.sh update --no-pull $( [ ${RESTART} -eq 0 ] && echo --no-restart )" || die "osa_update.sh update failed (see its output)"
else
    do_ws "nice cmake --build ${REPO}/cpp/build -j8 > ${H}/reboot_records/osa_deploy_build.log 2>&1" || die "the build failed: ${H}/reboot_records/osa_deploy_build.log"
fi

step "4. The workstation's cpp/bin to backup"
if [ ${RUN} -eq 1 ]; then
    CHANGED=$(rsync -a --delay-updates --out-format='%n' "${REPO}/cpp/bin/" "${BACKUP}:git/osa_prod/cpp/bin/") || die "rsync to backup failed"
    echo "PASS  rsync: $(echo "${CHANGED}" | grep -c .) file(s) updated on backup"
else
    echo "DRY   rsync -a --delay-updates ${REPO}/cpp/bin/ ${BACKUP}:git/osa_prod/cpp/bin/ ($(rsync -an --out-format='%n' "${REPO}/cpp/bin/" "${BACKUP}:git/osa_prod/cpp/bin/" | grep -c .) file(s) would change)"
fi

step "5. backup's running programs"
STALE=$(aws 'n=0; for p in $(pgrep -u datareel -f "osa_prod/cpp/bin/osa_"); do readlink /proc/$p/exe 2>/dev/null | grep -q deleted && n=$((n+1)); done; echo $n')
if [ ${ACTIVE} = aws ] && [ "${STALE:-0}" != 0 ]; then
    if [ ${RESTART} -eq 1 ]; then
        do_aws "cd ~/git/osa_prod && automate/osa_update.sh stop --wait 300 > /dev/null 2>&1 && automate/osa_update.sh start --no-restart" || die "the backup restart failed"
        echo "      the managers come back from the failover crontab within a minute (each in its own cron session)"
        # the dev cores osa_update.sh stop turned off (cores.stopped) are turned on again
        do_aws "cd ~/git/osa_prod && f=~/osa_data/var/osa_update/cores.stopped; [ -s \$f ] && for c in \$(sort -u \$f); do OSA_REPO=\$PWD cpp/bin/osa_core managers start \$c > /dev/null; done; rm -f \$f; true"
    else
        echo "WARN  ${STALE} backup program(s) still run the old file: restart after the session (osa_deploy.sh --run, or osa_update.sh stop/start there)"
    fi
else
    echo "PASS  nothing to restart on backup ($( [ ${ACTIVE} = aws ] && echo "no program runs an old file" || echo 'OSA runs on the workstation'))"
fi

step "6. Config sync"
if [ ${ACTIVE} = ws ] && [ ${WS_STANDBY} = 0 ]; then
    do_ws "${REPO}/automate/osa_config_sync.sh sync --run" || echo "WARN  config sync refused or failed (a trading-hours window?): run osa_config_sync.sh sync --run after 20:05"
else
    echo "PASS  skipped: backup has taken over, its config is the current one"
fi

step "7. Record and parity"
do_ws "cd ${REPO} && export OSA_REPO=${REPO} && . bash/env/set_vars.sh > /dev/null 2>&1; automate/osa_premarket_ready.sh --record > /dev/null"
do_aws "cd ~/git/osa_prod && export OSA_REPO=\$PWD && . bash/env/set_vars.sh > /dev/null 2>&1; automate/osa_premarket_ready.sh --record > /dev/null"
inv='cd ~/git/osa_prod && echo "HEAD $(git rev-parse HEAD)"; git status --porcelain --untracked-files=all | grep -v -E "^\?\? cpp/build/"; cd cpp/bin && find . -type f -printf "%P\n" | while read f; do echo "$(sha256sum "$f" | cut -c1-32) $f"; done | LC_ALL=C sort'
d=$(diff <(bash -c "${inv}") <(aws "${inv}") | grep -c '^[<>]')
if [ "${d}" = 0 ]; then echo "PASS  both nodes equal: $(bash -c "${inv}" | head -1 | cut -c1-13), clean, $(bash -c "${inv}" | sed 1d | wc -l) cpp/bin files identical"
elif [ ${RUN} -eq 0 ]; then echo "NOTE  ${d} line(s) differ now (the dry run changes nothing)"
else die "${d} line(s) differ between the nodes after the deploy"; fi

echo
echo "== RESULT: deploy $( [ ${RUN} -eq 1 ] && echo done || echo 'dry run done') on both nodes. Log: ${REC}"
