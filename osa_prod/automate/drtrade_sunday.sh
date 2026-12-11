#!/bin/bash
#
# drtrade_sunday.sh - the weekly Sunday window for the two drtrade nodes (OSA + OCA PROD), in timed phases with
# a 2 hour budget (personal 11/29/2026: "every sunday is the patching reboots and backups", the failover to backup is
# the weekly live test of failover readiness, and the whole window takes 2 hours at most). Run it ON THE
# WORKSTATION as datareel. Every phase is a DRY RUN unless --run. It never runs a root command: the patch +
# reboot steps are printed for you, with the exact command.
#
#   drtrade_sunday.sh plan                 which node runs OSA/OCA now, and the phases for that state
#   drtrade_sunday.sh start     [--run]    starts the 2 hour clock; takeover check --quick (stops on a FAIL);
#                                          backup file backup (remote_backup.sh); drtrade_reboot.sh backup pre
#      YOU: on backup (datareel, sudo)  sudo dnf -y update && sudo systemctl reboot
#   drtrade_sunday.sh aws-up    [--run]    after the backup reboot: drtrade_reboot.sh backup post, takeover check
#                                          --quick (backup must be able to take over before the workstation goes)
#   drtrade_sunday.sh failover  [--run]    the live failover test: DRCM standby on the workstation, then waits
#                                          (15 min at most) for both PROMOTED marks and the OSA + OCA managers on
#                                          backup; prints how long the takeover took
#      YOU: patch + reboot the workstation (sudo dnf -y update && sudo systemctl reboot), and its backup
#   drtrade_sunday.sh failback  [--run]    drtrade_failback.sh pre --apply, DRCM unstandby, drtrade_failback.sh
#                                          post --apply (refused while the stay-on-backup hold file exists, below)
#   drtrade_sunday.sh finish               takeover check --quick, drtrade_reboot.sh status, the time per phase
#                                          and the total against the 2 hours
#
# When backup already runs OSA/OCA (the workstation is in DRCM standby, as after 11/29) the order is: start (the
# workstation needs no failover, nothing runs there) -> YOU patch + reboot the workstation -> aws-up skipped ->
# finish; backup's own patch reboot then stops OSA/OCA for its length, so plan puts it after 20:05 ET on Sunday
# and aws-up checks that the failover crontab started everything again.
#
# Hold: while ${HOME}/reboot_records/drtrade_stay_on_aws exists (its text says why), failback refuses: backup stays
# the primary (personal 11/29 22:46 ET: "Do not fail back ... until I can find the resource drain").
#
# Each phase checks the clock: the window started at "start"; a phase that would begin after the 2 hours says
# OVER BUDGET (it still runs: stopping half way is worse). Record: ~/reboot_records/sunday_<date>/ (state, one
# log per phase). Exit 0 = phase done with no FAIL, 1 = a FAIL (named), 64 = usage.
#
# NOTICE: Rules based automation from public market data. It is not financial advice.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

set -u
export TZ=${TZ:-America/New_York}
PHASE=${1:-}; shift 2> /dev/null
RUN=0
for a in "$@"; do
    case "$a" in
        --run) RUN=1 ;;
        -h|--help) sed -n '2,40p' "$0"; exit 0 ;;
        *) echo "ERROR - unknown option $a"; exit 64 ;;
    esac
done
case "${PHASE}" in plan|start|aws-up|failover|failback|finish) ;; *) sed -n '2,40p' "$0"; exit 64 ;; esac
[ "$(id -un)" = datareel ] || { echo "ERROR - run this as datareel"; exit 64; }

H=/home/user
REPO=${OSA_DEPLOY_REPO:-${H}/git/osa_prod}
BACKUP=${DRTRADE_BACKUP:-backup}
DOCS=${H}/git/claude_code_docs/personal_documents
REBOOT=${DOCS}/reboot_scripts/drtrade_reboot.sh
RBACKUP=${DOCS}/backup_scripts/drworkstaion2/remote_backup.sh
RBACKUP_DEST=${DRTRADE_BACKUP_DEST:-/lacie5t_backup/backups/remote_backups}
DRCM=/usr/sbin/drcm_server
HOLD=${H}/reboot_records/drtrade_stay_on_aws
BUDGET=$((120 * 60))
SSH=(ssh -o BatchMode=yes -o ConnectTimeout=15 -o ServerAliveInterval=30 -n "${BACKUP}")
aws() { "${SSH[@]}" "$@"; }

# the window's folder: the newest sunday_* from the last 6 hours, else a new one (only "start" makes one)
DIR=$(find "${H}/reboot_records" -maxdepth 1 -type d -name 'sunday_*' -mmin -360 2> /dev/null | sort | tail -n 1)
if [ "${PHASE}" = start ] || [ -z "${DIR}" ]; then DIR=${H}/reboot_records/sunday_$(date +%Y%m%d_%H%M); fi
mkdir -p "${DIR}"; STATE=${DIR}/state
exec > >(tee -a "${DIR}/${PHASE}.log") 2>&1

NF=0
pass() { echo "PASS  $*"; }
warn() { echo "WARN  $*"; }
fail() { echo "FAIL  $*"; NF=$((NF + 1)); }
step() { echo; echo "== $*"; }
run()  { if [ ${RUN} -eq 1 ]; then echo "RUN   $*"; bash -c "$*"; else echo "DRY   $*"; fi; }
you()  { echo; echo "YOU   $*"; }
mins() { echo $(( ($1 + 59) / 60 )); }
now()  { date +%s; }

active() { if aws '[ -e ~/osa_objrepl_hub/PROMOTED ] && [ -e ~/oca_objrepl_hub/PROMOTED ]'; then echo aws; else echo ws; fi; }
ws_standby() { [ -e /var/lib/drcm/standby ]; }
aws_managers() {   # "<osa sip managers> <oca cip managers>" running on backup
    aws 'echo $(pgrep -u datareel -fc "osa_prod/cpp/bin/osa_sip_manager") $(pgrep -u datareel -fc "oca_prod/cpp/bin/oca_cip_manager")'
}
clock() {   # the budget line; "start" sets the clock
    local t0 el
    t0=$(awk '$1 == "start" {print $2; exit}' "${STATE}" 2> /dev/null)
    [ -n "${t0}" ] || { echo "      clock: not started (drtrade_sunday.sh start --run)"; return; }
    el=$(( $(now) - t0 ))
    if [ ${el} -gt ${BUDGET} ]; then echo "OVER BUDGET  $(mins ${el}) min since start, the window is 120 min"
    else echo "      clock: $(mins ${el}) min since start, $(mins $((BUDGET - el))) min left of 120"; fi
}
mark() { [ ${RUN} -eq 1 ] && echo "$1 $(now) $(date '+%F %T')" >> "${STATE}"; return 0; }

ACT=$(active)
echo "drtrade_sunday.sh ${PHASE}$( [ ${RUN} -eq 1 ] && echo ' --run' || echo ' (dry run)') on $(hostname -s) at $(date '+%F %T %Z')"
echo "      OSA/OCA run on: $( [ "${ACT}" = aws ] && echo 'backup (taken over)' || echo 'the workstation')$(ws_standby && echo ', the workstation is in DRCM standby')$( [ -e "${HOLD}" ] && echo "; HOLD stay on backup: $(head -c 200 "${HOLD}")")"
[ "${PHASE}" = start ] || clock

case "${PHASE}" in
plan)
    step "Phases for this state"
    if [ "${ACT}" = ws ]; then
        echo "  1 drtrade_sunday.sh start --run       ~10 min  check, backup, backup pre record"
        echo "  2 YOU on backup: sudo dnf -y update && sudo systemctl reboot      ~10 min"
        echo "  3 drtrade_sunday.sh aws-up --run      ~5 min   backup post checks; backup can take over"
        echo "  4 drtrade_sunday.sh failover --run    ~10 min  the live failover test"
        echo "  5 YOU on the workstation: patch, reboot, backup                ~45 min"
        echo "  6 drtrade_sunday.sh failback --run    ~20 min  $( [ -e "${HOLD}" ] && echo 'REFUSED while the hold file exists' || echo 'back to the workstation')"
        echo "  7 drtrade_sunday.sh finish            ~5 min   checks + the time report"
    else
        echo "  1 drtrade_sunday.sh start --run       ~10 min  check, backup"
        echo "  2 YOU on the workstation: patch, reboot, backup (nothing OSA/OCA runs there)   ~45 min"
        echo "  3 YOU on backup after 20:05 ET: sudo dnf -y update && sudo systemctl reboot  (OSA/OCA stop for ~5 min)"
        echo "  4 drtrade_sunday.sh aws-up --run      ~5 min   OSA + OCA managers back on backup"
        echo "  5 drtrade_sunday.sh failback --run    $( [ -e "${HOLD}" ] && echo 'skipped: the hold file exists' || echo '~20 min  back to the workstation')"
        echo "  6 drtrade_sunday.sh finish            ~5 min"
    fi
    ;;

start)
    [ -s "${STATE}" ] && [ ${RUN} -eq 1 ] && { echo "ERROR - ${DIR} already has a started window"; exit 1; }
    mark start
    step "1 Takeover check (--quick)"
    if "${REPO}/automate/drtrade_takeover_check.sh" --quick; then pass "backup can take over"
    else fail "the takeover check has a FAIL: fix it before patching anything"; fi
    step "2 backup file backup"
    [ ${NF} -eq 0 ] && run "${RBACKUP} ${BACKUP} --run --dest ${RBACKUP_DEST}"
    step "3 backup pre-reboot record"
    [ ${NF} -eq 0 ] && { if [ "${ACT}" = ws ]; then run "${REBOOT} backup pre --run"; else echo "      skipped: backup is the primary now (its state is in the takeover check)"; fi; }
    mark start_done
    if [ ${NF} -eq 0 ]; then
        if [ "${ACT}" = ws ]; then you "on backup (datareel, sudo): sudo dnf -y update && sudo systemctl reboot   then: drtrade_sunday.sh aws-up --run"
        else you "patch + reboot + back up the workstation (nothing OSA/OCA runs there); after 20:05 ET patch + reboot backup, then: drtrade_sunday.sh aws-up --run"; fi
    fi
    ;;

aws-up)
    mark aws_up
    if [ "${ACT}" = ws ]; then
        step "backup post-reboot checks"
        run "${REBOOT} backup post" || fail "drtrade_reboot.sh backup post"
    else
        step "OSA + OCA managers back on backup (the failover crontab starts them; 10 min at most)"
        if [ ${RUN} -eq 1 ]; then
            t=$(now); m=""
            while [ $(( $(now) - t )) -lt 600 ]; do m=$(aws_managers); [ "${m%% *}" -ge 1 ] 2> /dev/null && [ "${m##* }" -ge 1 ] && break; sleep 20; done
            [ "${m%% *}" -ge 1 ] 2> /dev/null && [ "${m##* }" -ge 1 ] && pass "backup: ${m%% *} OSA SIP + ${m##* } OCA CIP managers after $(mins $(( $(now) - t ))) min" \
                || fail "backup managers after 10 min: OSA SIP / OCA CIP ${m:-none} (check /etc/cron.d/osa_oca_failover, managers.off)"
        else echo "DRY   wait for the OSA SIP + OCA CIP managers on backup (now: $(aws_managers))"; fi
    fi
    step "Takeover check (--quick)"
    "${REPO}/automate/drtrade_takeover_check.sh" --quick || fail "the takeover check has a FAIL"
    [ ${NF} -eq 0 ] && [ "${ACT}" = ws ] && you "next: drtrade_sunday.sh failover --run"
    ;;

failover)
    [ "${ACT}" = aws ] && { echo "      backup already runs OSA/OCA: nothing to fail over"; exit 0; }
    step "DRCM standby on the workstation (the live failover test)"
    run "${DRCM} --client --command=standby" || fail "drcm standby"
    if [ ${RUN} -eq 1 ] && [ ${NF} -eq 0 ]; then
        mark failover; t=$(now); ok=0
        while [ $(( $(now) - t )) -lt 900 ]; do
            if [ "$(active)" = aws ]; then m=$(aws_managers); [ "${m%% *}" -ge 1 ] 2> /dev/null && [ "${m##* }" -ge 1 ] && { ok=1; break; }; fi
            sleep 20
        done
        el=$(( $(now) - t ))
        if [ ${ok} = 1 ]; then pass "backup took over in $(mins ${el}) min: both PROMOTED marks, managers $(aws_managers)"; mark failover_done
        else fail "no full takeover after 15 min: PROMOTED osa/oca $(aws 'ls ~/osa_objrepl_hub/PROMOTED ~/oca_objrepl_hub/PROMOTED 2>&1 | tr "\n" " "'), managers $(aws_managers). Promote logs: ~/osa_data/logs, ~/oca_data/logs on backup"; fi
    fi
    [ ${NF} -eq 0 ] && you "patch + reboot + back up the workstation, then: drtrade_sunday.sh failback --run"
    ;;

failback)
    [ -e "${HOLD}" ] && { echo "REFUSED  the hold file ${HOLD} exists: backup stays the primary. Remove it when personal says so."; exit 1; }
    [ "${ACT}" = ws ] && { echo "      the workstation already runs OSA/OCA: nothing to fail back"; exit 0; }
    mark failback
    step "drtrade_failback.sh pre"
    run "${REPO}/automate/drtrade_failback.sh pre --apply" || fail "drtrade_failback.sh pre (its log names the step; nothing is unstandby'd)"
    if [ ${NF} -eq 0 ]; then
        step "DRCM unstandby"
        run "${DRCM} --client --command=unstandby" || fail "drcm unstandby"
    fi
    if [ ${NF} -eq 0 ]; then
        step "drtrade_failback.sh post"
        run "${REPO}/automate/drtrade_failback.sh post --apply" || fail "drtrade_failback.sh post"
    fi
    [ ${NF} -eq 0 ] && mark failback_done && you "next: drtrade_sunday.sh finish"
    ;;

finish)
    mark finish
    step "Takeover check (--quick)"
    "${REPO}/automate/drtrade_takeover_check.sh" --quick || fail "the takeover check has a FAIL"
    step "Cluster status"
    "${REBOOT}" status || warn "drtrade_reboot.sh status has a FAIL row (above)"
    step "Time per phase"
    if [ -s "${STATE}" ]; then
        awk 'NR == 1 {t0 = $2} {printf "  %-14s %s %s  +%d min\n", $1, $3, $4, int(($2 - t0 + 59) / 60)}' "${STATE}"
        t0=$(awk 'NR == 1 {print $2}' "${STATE}"); el=$(( $(now) - t0 ))
        [ ${el} -le ${BUDGET} ] && pass "the window took $(mins ${el}) min of the 120" || fail "the window took $(mins ${el}) min: over the 120 min budget"
    else warn "no state file in ${DIR} (start was not run with --run)"; fi
    ;;
esac

echo
echo "== RESULT: ${PHASE} $( [ ${NF} -eq 0 ] && echo 'done' || echo "stopped: ${NF} FAIL") $( [ ${RUN} -eq 0 ] && [ "${PHASE}" != plan ] && [ "${PHASE}" != finish ] && echo '(dry run)'). Log: ${DIR}/${PHASE}.log"
[ ${NF} -eq 0 ]
