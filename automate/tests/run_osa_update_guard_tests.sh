#!/bin/bash
# osa_update.sh flatten_window_guard: the trader's 15:55 / 19:50 flattens and the overnight news trader's night
# flatten (news_night_flatten to 4:00 when a paper profile has news_overnight on); the crontab helpers
# (other_jobs / merge_crontab / pause_cron) on a fake crontab file. Offline, no crontab touched.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

HERE=$(cd "$(dirname "$0")" && pwd)
export OSA_ALERT_MAIL_CMD=/bin/true OSA_ALERT_PUSH_CMD=/bin/true   # never a real alert from a test run
pass=0; fail=0
W=$(mktemp -d); trap 'rm -rf ${W}' EXIT
ok()  { echo "ok   $1"; pass=$((pass+1)); }
bad() { echo "FAIL $1"; fail=$((fail+1)); }
FUNCS="$(sed -n '/^night_flatten_times() {/,/^}/p; /^flatten_window_guard() {/,/^}/p' ${HERE}/../osa_update.sh)"
guard() {   # guard "<dow> HH MM SS" [data dir] [force] -> its exit code
    # DEV's cores (their trading profiles) are under $OSA_DEV_DATA/cores since 12/04/2026: the same folder here
    env OSA_UPDATE_CLOCK="$1" OSA_DATA="${2:-${W}/none}" OSA_DEV_DATA="${2:-${W}/none}" FORCE="${3:-0}" WAIT=300 GRACE=30 LOGFILE=/dev/null \
        bash -c "log() { :; }; ${FUNCS}; flatten_window_guard" >/dev/null 2>&1
}
expect() {  # expect RC description clock [data] [force]
    local want=$1 what=$2; shift 2
    guard "$@"; local rc=$?
    [ ${rc} -eq ${want} ] && ok "${what}" || bad "${what} (exit ${rc}, wanted ${want})"
}

echo "--- day flattens (as before)"
expect 1 "15:52 refused"                      "3 15 52 00"
expect 1 "15:49 refused (the 6 min pause reaches 15:55)" "3 15 49 00"
expect 0 "15:40 allowed"                      "3 15 40 00"
expect 0 "16:01 allowed"                      "3 16 01 00"
expect 1 "19:57 refused"                      "3 19 57 00"
expect 1 "19:47 refused (the 19:50 flatten)"   "3 19 47 00"
expect 1 "19:59 refused (the ladder to 19:58:30)" "3 19 59 00"
expect 0 "20:00 allowed"                      "3 20 00 00"
expect 0 "Saturday 15:52 allowed"             "6 15 52 00"
expect 0 "--force allowed"                    "3 15 52 00" "" 1

echo "--- the night flatten: only with news_overnight on"
expect 0 "03:38, no profile: allowed"         "4 03 38 00"
mkdir -p ${W}/off/trading ${W}/on/trading ${W}/core/cores/news_trader/trading ${W}/late/trading
echo '{"news_overnight": false}' > ${W}/off/trading/trade_settings_paper.json
echo '{"news_overnight": true}' > ${W}/on/trading/trade_settings_paper.json
echo '{"news_overnight": true}' > ${W}/core/cores/news_trader/trading/trade_settings_paper.json
echo '{"news_overnight": true, "news_night_flatten": "03:20"}' > ${W}/late/trading/trade_settings_paper.json
expect 0 "03:38, news_overnight off: allowed" "4 03 38 00" ${W}/off
expect 1 "03:38, news_overnight on: refused"  "4 03 38 00" ${W}/on
expect 1 "03:33:30 refused (the 6:40 pause reaches 03:40)" "4 03 33 30" ${W}/on
expect 1 "03:55 refused (re-pricing until 4:00)" "4 03 55 00" ${W}/on
expect 0 "04:00 allowed"                      "4 04 00 00" ${W}/on
expect 0 "03:00 allowed"                      "4 03 00 00" ${W}/on
expect 1 "a core's profile counts"            "4 03 38 00" ${W}/core
expect 1 "its own news_night_flatten (03:20)" "4 03 18 00" ${W}/late
expect 0 "Saturday morning (no Friday night) allowed" "6 03 38 00" ${W}/on
expect 0 "--force allowed"                    "4 03 38 00" ${W}/on 1
echo '{not json' > ${W}/off/trading/trade_settings_paper.json
expect 0 "an unreadable profile is skipped"   "4 03 38 00" ${W}/off

echo "--- crontab: the OSA block and osa_public/cpp/bin/ lines are OSA's (the 11/10 02:31 refused merge)"
# The crontab helpers from osa_update.sh, run on a fake crontab (a file): the real crontab is never touched.
CFUNCS="$(sed -n '/^osa_cron_awk() {/,/^}/p; /^other_jobs() {/,/^}/p; /^unpause_outside() {/,/^}/p; /^merge_crontab() {/,/^}/p; /^pause_cron() {/,/^}/p; /^resume_cron() {/,/^}/p' ${HERE}/../osa_update.sh)"
CT=${W}/crontab; mkdir -p ${W}/state ${W}/repo
cron_run() {   # cron_run "<commands>" -> runs them with the helpers; the fake crontab is ${CT}
    env CT="${CT}" STATE="${W}/state" REPO_REAL="${W}/repo" NEW_CRONTAB="${NEW:-}" LOGFILE=/dev/null \
        PAUSE_TAG='#OSA_PAUSED# ' BLOCK_START='# >>> OSA crontab' BLOCK_END='# <<< OSA crontab' bash -c '
        log() { echo "$*"; }
        crontab() { if [ "$1" = "-l" ]; then cat "${CT}"; else cat > "${CT}.new" && mv "${CT}.new" "${CT}"; fi; }
        '"${CFUNCS}"'
        '"$1"
}
OCA_BLOCK='# >>> OCA crontab (open_crypto)
*/5 * * * * /home/u/git/open_crypto/automate/oca_run.sh &> /tmp/oca.log
15 3 * * * /home/u/git/open_crypto/cpp/bin/oca_nightly --x &> /tmp/ocan.log
# <<< OCA crontab'
USER_LINE='0 1 * * * /home/u/bin/backup.sh'
OLD_BLOCK=$(sed '/osa_news_learn_db --nightly/s/^30 5 /#30 5 /' ${HERE}/fixtures/osa_models_prod2.crontab)
{ printf '%s\n' "${OLD_BLOCK}"; echo; printf '%s\n' "${OCA_BLOCK}"; echo "${USER_LINE}"; } > ${CT}
cp ${CT} ${W}/crontab.orig

# other_jobs: exactly the OCA block's two job lines and the user's line
want=$(printf '%s\n' "${OCA_BLOCK}" "${USER_LINE}" | grep -v '^#' | sort)
got=$(cron_run 'crontab -l | other_jobs')
[ "${got}" = "${want}" ] && ok "other_jobs: OCA + user lines only (open_crypto/cpp/bin is not OSA)" || bad "other_jobs: got [${got}]"
got=$(printf '%s\n' '# >>> OSA crontab' '30 5 * * * nice /x/osa_public/cpp/bin/osa_news_learn_db --nightly' \
      '# <<< OSA crontab' '2 3 * * * /x/osa_public/cpp/bin/osa_tool' | cron_run 'other_jobs')
[ -z "${got}" ] && ok "other_jobs: a cpp/bin line inside the OSA block, and cpp/bin outside it, is OSA" || bad "other_jobs in-block: got [${got}]"
got=$(printf '%s\n' '3 3 * * * /x/my_osa_public_tools/run.sh' | cron_run 'other_jobs')
[ -n "${got}" ] && ok "other_jobs: a non-OSA line outside the block stays protected" || bad "other_jobs: lost a non-OSA line"

# merge: the new block enables the 05:30 cpp/bin/osa_news_learn_db line -> accepted, OCA + user kept
NEW=${HERE}/fixtures/osa_models_prod2.crontab
if grep -q '^30 5 .*cpp/bin/osa_news_learn_db --nightly' ${NEW}; then
    out=$(NEW=${NEW} cron_run 'merge_crontab'); rc=$?
    [ ${rc} -eq 0 ] && ok "merge enabling cpp/bin/osa_news_learn_db accepted" || bad "merge refused: ${out}"
    grep -q '^30 5 .*cpp/bin/osa_news_learn_db --nightly' ${CT} && ok "merged crontab runs the 05:30 nightly" || bad "05:30 line not in the merged crontab"
    grep -q '^35 0 .*cpp/bin/osa_news_db --nightly' ${CT} && ok "00:35 osa_news_db nightly is on (db/news/oodb on gxrepl + rsync exclude)" || bad "00:35 line changed"
    [ "$(cron_run 'crontab -l | other_jobs')" = "${want}" ] && ok "merge kept the OCA block + user line" || bad "merge changed non-OSA lines"
    [ $(grep -c '^# >>> OSA crontab' ${CT}) -eq 1 ] && ok "one OSA block after the merge" || bad "OSA block count"
else
    bad "osa_models_prod2.crontab: the 05:30 osa_news_learn_db line is not enabled"
fi

# merge protection: a foreign (non-osa_public) line hand-added inside the OSA block is still protected
cp ${W}/crontab.orig ${CT}
sed -i '/^# <<< OSA crontab/i 4 4 * * * /home/u/bin/hand_added.sh' ${CT}
before=$(cat ${CT})
NEW=${NEW} cron_run 'merge_crontab' >/dev/null; rc=$?
[ ${rc} -ne 0 ] && [ "$(cat ${CT})" = "${before}" ] && ok "a merge that would drop a foreign line in the OSA block is refused, crontab unchanged" \
    || bad "foreign in-block line dropped (rc ${rc})"
cp ${W}/crontab.orig ${CT}; before=$(cat ${CT})
sed '/^# <<< OSA crontab/i 4 4 * * * /home/u/bin/hand_added.sh' ${NEW} > ${W}/new_bad.crontab
NEW=${W}/new_bad.crontab cron_run 'merge_crontab' >/dev/null; rc=$?
[ ${rc} -ne 0 ] && [ "$(cat ${CT})" = "${before}" ] && ok "a new block that adds a foreign line is refused" || bad "foreign line added (rc ${rc})"
got=$(printf '%s\n' '# >>> OSA crontab' '1 1 * * * /x/osa_public/python/osa_sip/run.py' '# <<< OSA crontab' | cron_run 'other_jobs')
[ -z "${got}" ] && ok "other_jobs: an osa_public/ line inside the OSA block is OSA" || bad "in-block osa_public line: [${got}]"

# pause_cron: OSA block job lines (incl. cpp/bin) paused, OCA + user lines untouched; resume restores
cp ${W}/crontab.orig ${CT}; sed -i '/osa_news_learn_db --nightly/s/^#30 5 /30 5 /' ${CT}; cp ${CT} ${W}/crontab.enabled; rm -f ${W}/state/paused
cron_run 'pause_cron' >/dev/null
grep -q '^#OSA_PAUSED# 30 5 .*osa_news_learn_db' ${CT} && ok "pause_cron pauses the cpp/bin nightly" || bad "cpp/bin nightly not paused"
grep -q '^#OSA_PAUSED# .*osa_core_engine.sh ensure' ${CT} && ok "pause_cron pauses automate/ lines" || bad "automate line not paused"
[ $(grep -c '^#OSA_PAUSED# .*open_crypto' ${CT}) -eq 0 ] && grep -qxF "${USER_LINE}" ${CT} \
    && ok "pause_cron leaves the OCA + user lines" || bad "pause_cron touched a non-OSA line"
grep -q '^#OSA_PAUSED# #' ${CT} && bad "pause_cron re-tagged a comment" || ok "comments not tagged"
sed 's/^#OSA_PAUSED# //' ${CT} | cmp -s - ${W}/crontab.enabled && ok "un-pausing restores the crontab exactly" || bad "un-pause differs"

# 11/23 (the osa_prod twin): start --crontab replaced the OSA block only, so the lines stop paused OUTSIDE it (the objrepl
# hub block's osa_objrepl.sh lines) stayed paused. stop records them (paused.outside); the merge un-pauses exactly those.
echo "--- crontab: a merge un-pauses the lines stop paused outside the OSA block"
HUB_BLOCK='# >>> OSA objrepl hub
* * * * * flock -n /x/hub.lock /home/u/git/osa_public/automate/osa_objrepl.sh hub primary &> /dev/null
*/5 * * * * /home/u/git/osa_public/automate/osa_objrepl.sh send &> /dev/null
*/10 * * * * /home/u/git/osa_public/automate/osa_objrepl.sh check-remote &> /dev/null
# <<< OSA objrepl hub'
OLD_PAUSED='#OSA_PAUSED# 0 2 * * * /home/u/git/osa_public/automate/osa_old_job.sh'
{ printf '%s\n' "${OLD_BLOCK}"; echo; printf '%s\n' "${HUB_BLOCK}"; echo "${OLD_PAUSED}"; printf '%s\n' "${OCA_BLOCK}"; echo "${USER_LINE}"; } > ${CT}
cp ${CT} ${W}/crontab.hub; rm -f ${W}/state/paused ${W}/state/paused.outside
out=$(cron_run 'pause_cron')
[ $(grep -c '^#OSA_PAUSED# .*osa_objrepl.sh' ${CT}) -eq 3 ] && [ $(grep -c 'osa_objrepl.sh' ${W}/state/paused.outside) -eq 3 ] \
    && [ $(wc -l < ${W}/state/paused.outside) -eq 3 ] && ok "pause_cron records exactly the 3 lines it paused outside the block" \
    || bad "paused.outside: $(cat ${W}/state/paused.outside 2>/dev/null)"
out=$(NEW=${HERE}/fixtures/osa_models_prod2.crontab cron_run 'resume_cron'); rc=$?
[ ${rc} -eq 0 ] && diff <(grep 'osa_objrepl.sh' ${CT}) <(grep 'osa_objrepl.sh' ${W}/crontab.hub) > /dev/null \
    && grep -q 'Resumed 3 OSA line(s) paused outside the OSA block' <<< "${out}" \
    && ok "start --crontab un-pauses the 3 objrepl lines byte for byte" || bad "objrepl lines after the merge (rc ${rc}): $(grep osa_objrepl.sh ${CT})"
[ "$(grep -c '^#OSA_PAUSED# ' ${CT})" = 1 ] && grep -qxF "${OLD_PAUSED}" ${CT} && [ ! -e ${W}/state/paused.outside ] && [ ! -e ${W}/state/paused ] \
    && ok "a line paused before the stop stays paused; the record and the marker are gone" || bad "paused lines after the merge: $(grep '^#OSA_PAUSED# ' ${CT})"
[ "$(cron_run 'crontab -l | other_jobs')" = "${want}" ] && ok "the merge kept the OCA block + user line" || bad "merge changed non-OSA lines"
# a pause by an older osa_update.sh (no paused.outside): every paused line outside the block is un-paused
sed '/osa_objrepl.sh/s/^/#OSA_PAUSED# /' ${W}/crontab.hub > ${CT}; date > ${W}/state/paused
out=$(NEW=${HERE}/fixtures/osa_models_prod2.crontab cron_run 'resume_cron'); rc=$?
[ ${rc} -eq 0 ] && [ $(grep -c '^[*/0-9]* .*osa_objrepl.sh' ${CT}) -eq 3 ] && ! grep -q '^#OSA_PAUSED# ' ${CT} \
    && ok "no record: every paused line outside the block un-paused" || bad "no-record merge (rc ${rc})"
# no stop (no marker): a merge leaves a paused line outside the block alone
sed '/osa_objrepl.sh send/s/^/#OSA_PAUSED# /' ${W}/crontab.hub > ${CT}
out=$(NEW=${HERE}/fixtures/osa_models_prod2.crontab cron_run 'resume_cron'); rc=$?
[ ${rc} -eq 0 ] && grep -q '^#OSA_PAUSED# .*osa_objrepl.sh send' ${CT} && grep -qxF "${OLD_PAUSED}" ${CT} \
    && ok "no stop recorded: paused lines outside the block left as they are" || bad "no-stop merge (rc ${rc})"

# halt guard (11/10): lines halted "#HALT_<tag># " in the live crontab stay halted through a merge of the repo file
echo "--- crontab: a halt survives a merge"
NEW=${HERE}/fixtures/osa_models_prod2.crontab
TL=$(grep -nE 'osa_trader_manager.sh --mode paper ensure' ${NEW} | grep -v ':#' | cut -d: -f1 | tr '\n' ' ')
if [ -n "${TL}" ]; then
    cp ${W}/crontab.orig ${CT}
    # halt the trader ensure lines in the live crontab, as on 11/10
    for l in $(grep -nE 'osa_trader_manager.sh --mode paper ensure' ${CT} | grep -v ':#' | cut -d: -f1); do sed -i "${l}s/^/#HALT_1110# /" ${CT}; done
    nh=$(grep -c '^#HALT_1110# ' ${CT})
    out=$(NEW=${NEW} cron_run 'merge_crontab'); rc=$?
    [ ${rc} -eq 0 ] && ok "merge with halted lines accepted" || bad "halted merge refused: ${out}"
    [ ${nh} -gt 0 ] && [ $(grep -c '^#HALT_1110# ' ${CT}) -eq ${nh} ] && ok "the ${nh} halted line(s) stay halted after the merge" || bad "halt lost: $(grep -c '^#HALT_1110# ' ${CT}) of ${nh}"
    grep -vE '^#' ${CT} | grep -q 'osa_trader_manager.sh --mode paper ensure' && bad "an unhalted trader ensure line came back" || ok "no unhalted trader ensure line after the merge"
    grep -q 'Kept the halt on' <<< "${out}" && ok "the merge logs the kept halt" || bad "no kept-halt log line"
    # a new block that has the halted job in a changed form: refused, crontab unchanged
    sed 's/osa_trader_manager.sh --mode paper ensure \&>/osa_trader_manager.sh --mode paper ensure --x \&>/' ${NEW} > ${W}/new_changed.crontab
    before=$(cat ${CT})
    out=$(NEW=${W}/new_changed.crontab cron_run 'merge_crontab'); rc=$?
    [ ${rc} -ne 0 ] && [ "$(cat ${CT})" = "${before}" ] && ok "a changed halted line refuses the merge, crontab unchanged" || bad "changed halted line merged (rc ${rc})"
    grep -q 'osa_trader_manager.sh --mode paper ensure' <<< "${out}" && ok "the refusal names the halted line" || bad "refusal does not name the line"
    out=$(NEW=${W}/new_changed.crontab OSA_UPDATE_DROP_HALT=1 cron_run 'OSA_UPDATE_DROP_HALT=1 merge_crontab'); rc=$?
    [ ${rc} -eq 0 ] && grep -q 'WARNING - OSA_UPDATE_DROP_HALT=1' <<< "${out}" && ok "OSA_UPDATE_DROP_HALT=1 merges with a warning" || bad "drop-halt override (rc ${rc}): ${out}"
    # a live crontab halted on the OLD wrapper name (osa_sip_trader_manager.sh, renamed 11/21) and a new block with
    # osa_trader_manager.sh: the halted line is in a changed form, so the merge refuses (never starts the trader again)
    sed 's|/osa_trader_manager.sh --mode paper ensure|/osa_sip_trader_manager.sh --mode paper ensure|' ${W}/crontab.orig > ${CT}
    for l in $(grep -nE 'osa_sip_trader_manager.sh --mode paper ensure' ${CT} | grep -v ':#' | cut -d: -f1); do sed -i "${l}s/^/#HALT_1110# /" ${CT}; done
    before=$(cat ${CT})
    out=$(NEW=${NEW} cron_run 'merge_crontab'); rc=$?
    [ ${rc} -ne 0 ] && [ "$(cat ${CT})" = "${before}" ] && grep -q 'osa_sip_trader_manager.sh --mode paper ensure' <<< "${out}" \
        && ok "a halt on the old wrapper name refuses a merge of the renamed block, crontab unchanged" \
        || bad "old-name halt merged (rc ${rc})"
    # no halt in the live crontab: the merge is as before
    cp ${W}/crontab.orig ${CT}
    out=$(NEW=${NEW} cron_run 'merge_crontab'); rc=$?
    [ ${rc} -eq 0 ] && ! grep -q '^#HALT_' ${CT} && ! grep -q 'Kept the halt' <<< "${out}" && ok "no halt: merge unchanged" || bad "no-halt merge changed (rc ${rc})"
else
    bad "osa_models_prod2.crontab: no active paper trader ensure line to halt"
fi

echo; echo "${pass} passed, ${fail} failed"
[ ${fail} -eq 0 ]
