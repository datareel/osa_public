#!/bin/bash
#
# drtrade_failback.sh - fail OSA and OCA back from the backup to the workstation after a DRCM standby
# failover (drcm_server --client --command=standby on the workstation; osa_oca_crontab.sh start on backup ran
# osa_repl_promote.sh / oca_repl_promote.sh and wrote the two PROMOTED marks). Run it ON THE WORKSTATION as
# datareel. Every step is a DRY RUN unless --apply. It never runs a root command.
#
#   drtrade_failback.sh check              the preconditions only (read only)
#   drtrade_failback.sh pre  [--apply]     everything before the unstandby, in this order:
#       1. checks: the workstation is in DRCM standby, backup owns osaoca, both PROMOTED marks are on backup,
#          nothing OSA/OCA runs on the workstation (no manager, no store writer, no repl hub)
#       2. hold: a holder process on backup takes the copy hubs' and the six OSA applies' cron flock files
#          (hub.lock, NAME.apply.lock, OCA hub.lock) and keeps them while <osa hub>/FAILBACK_HOLD exists, so
#          cron cannot start them while the days move; then both PROMOTED marks become PROMOTED.failback, so
#          the failover crontab's OSA/OCA lines skip from the next minute
#       3. stop backup: the managers the failover crontab started (as osa_oca_crontab.sh stop does: SIP, news,
#          trader paper, TAM/FAM, the core engine, oca_ha.sh stop), then waits until no manager and no store
#          writer (osa_ingest / osa_news_db / osa_news_learn_db --follow) is left; a leftover stops the run
#       4. copy back: every database day backup changed after its PROMOTED mark (a file in the day newer than the
#          mark) whose read differs from the workstation's: rsync into a hidden stage next to the
#          workstation's day (seeded from the old day, so only the changes cross), the old day moved to
#          <data>/backups/drtrade_failback/<stamp>/..., then checked: the workstation's read must equal backup's,
#          else the old day is put back (exit 1). OSA: news + news_learn (the published db/ day and the
#          writer's var/ working day), learning, forecast, realtime, patterns. OCA: every db/NAME of
#          oca_data/flags/replicate.
#       5. reseed: the same days into backup's copy hub folders (local copies on backup), checked against backup's own
#          read, so the replication stream continues on stores that equal the workstation's
#       6. backup's copy side back: FAILBACK_HOLD removed (the holder exits, cron starts the copy hubs and the
#          applies); PROMOTED.failback kept as the record (rm by hand later)
#   then YOU: drcm_server --client --command=unstandby   (on the workstation, as datareel)
#       DRCM: backup's osaoca stop removes /etc/cron.d/osa_oca_failover; the workstation's osaoca start resumes the
#       OSA cron lines (osa_update.sh start --no-restart) and starts OCA (oca_ha.sh start); the DRCM file sync
#       copies backup's plain files back (failback flag); the node gate holds the workstation's jobs until then.
#   drtrade_failback.sh post [--apply]     after the unstandby: waits for the failback flags to clear, turns
#       the dev cores that the workstation's stop recorded back on (osa_update state cores.stopped), starts
#       oca_ha.sh, then drtrade_reboot.sh status (cm_stat, tunnel, replication, backup copy side)
#
# Options: --apply, --wait SECS (process stops, default 300), --since YYYY-MM-DD (the first day that comes back;
# default the PROMOTED mark's date), --all (every day backup has, changed or not, any date), --db NAME (only this OSA/OCA database, repeatable: osa:news, oca:market, ...)
# Records: ~/reboot_records/<date>_<time>_failback_<phase>/run.log. Exit 0 ok, 1 a FAIL, 64 usage.
#
# NOTICE: Rules based automation from public market data. It is not financial advice.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

export TZ=${TZ:-America/New_York}
set -u
PHASE=${1:-}; shift 2> /dev/null
APPLY=0; WAIT=300; ALL=0; ONLY=(); SINCE=""
while [ $# -gt 0 ]; do
    case "$1" in
        --apply) APPLY=1 ;;
        --wait) WAIT=${2:?}; shift ;;
        --all) ALL=1 ;;
        --since) SINCE=${2:?}; shift ;;
        --db) ONLY+=("${2:?}"); shift ;;
        -h|--help) sed -n '2,45p' "$0"; exit 0 ;;
        *) echo "ERROR - unknown option $1"; exit 64 ;;
    esac
    shift
done
case "${PHASE}" in check|pre|post) ;; *) sed -n '2,45p' "$0"; exit 64 ;; esac
[ "$(id -un)" = "datareel" ] || { echo "ERROR - run this as datareel"; exit 64; }

BACKUP=${DRTRADE_FAILBACK_BACKUP:-backup}
SSH_OPTS=(-o BatchMode=yes -o ConnectTimeout=10 -o ServerAliveInterval=30)
H=/home/user
OSA_REPO=${H}/git/osa_prod; OCA_REPO=${H}/git/oca_prod
OSA_DATA=${H}/osa_data; OCA_DATA=${H}/oca_data
OSA_HUB=${H}/osa_objrepl_hub; OCA_HUB=${H}/oca_objrepl_hub
DRCM=/usr/sbin/drcm_server
STAMP=$(date +%Y%m%d_%H%M%S)
WS_HOST=$(hostname -s)

NPASS=0; NWARN=0; NFAIL=0
pass() { echo "PASS  $*"; NPASS=$((NPASS + 1)); }
warn() { echo "WARN  $*"; NWARN=$((NWARN + 1)); }
fail() { echo "FAIL  $*"; NFAIL=$((NFAIL + 1)); }
step() { echo; echo "== $*"; }
say()  { echo "      $*"; }
aws()  { ssh "${SSH_OPTS[@]}" -n "${BACKUP}" "$@"; }
# do_aws / do_ws 'command': run with --apply, print without
do_aws() { if [ ${APPLY} -eq 1 ]; then echo "RUN   [backup] $*"; aws "$*"; else echo "DRY   [backup] $*"; fi; }
do_ws()  { if [ ${APPLY} -eq 1 ]; then echo "RUN   [ws] $*"; bash -c "$*"; else echo "DRY   [ws] $*"; fi; }

REC=${H}/reboot_records/${STAMP}_failback_${PHASE}
if [ "${PHASE}" != "check" ]; then
    mkdir -p "${REC}" || { echo "ERROR - cannot create ${REC}"; exit 1; }
    exec > >(tee -a "${REC}/run.log") 2>&1
fi
echo "drtrade_failback.sh ${PHASE} $( [ ${APPLY} -eq 1 ] && echo --apply || echo '(dry run)') on ${WS_HOST} at $(date '+%F %T %Z')"

# ---------------------------------------------------------------------------------------------
# The databases: KIND:NAME TREE LAYOUT. TREE is relative to the node's data root; LAYOUT ymd (YYYY/MM/DD),
# iso (YYYY-MM-DD) or store (the whole folder). The hub tree is where backup's copy hub keeps the same days. WORK is the
# workstation writer's working tree for the same day (news: osa_news_db --follow works in var/ and publishes to db/):
# a copied-back day goes there too, so the writer's next publish carries backup's items instead of its old day. backup's own
# var/ working trees count only from the failover day on (11/29: its writer touched every old var day, and the
# ones before 11/20 it cannot read).
# Only days from the failover day on (the PROMOTED mark's date, --since DATE to change it, --all for every day)
# come back: an older day was equal on both nodes at the promote, and a change backup made to it later is an index
# rebuild or a re-touch, not new data (the workstation's copy stays the one that counts).
# ---------------------------------------------------------------------------------------------
DBS=(
    "osa:news         db/news/oodb               ymd   news           var/osa_news_db/oodb"
    "osa:news_learn   db/news_learn/oodb         ymd   news_learn     var/osa_news_db/learn"
    "osa:news         var/osa_news_db/oodb       ymd   -              -"
    "osa:news_learn   var/osa_news_db/learn      ymd   -              -"
    "osa:learning     var/osa_learn_db/oodb      ymd   learning       -"
    "osa:forecast     var/osa_forecast/oodb      ymd   forecast       -"
    "osa:realtime     var/osa_monitor/realtime   iso   realtime       -"
    "osa:patterns     var/osa_patterns           store patterns       -"
)
while read -r line; do
    case "${line}" in db/*) n=${line#db/}; n=${n%%/*}; DBS+=("oca:${n} db/${n}/oodb ymd ${n}/oodb -") ;; esac
done < <(cat "${OCA_DATA}/flags/replicate" 2> /dev/null)

# The read of one day, on whichever node runs it (these functions go to backup with declare -f). Same reads as
# osa_repl_promote.sh / oca_repl_promote.sh: a dump for the object stores, the commit block + file sizes for
# realtime (19 GB of days) and patterns (one 9 GB store). Prints 16 hex, or "" when the read failed or was empty.
fb_fingerprint() {
    [ -f "$1/commit.bin" ] || { echo ""; return; }
    { sha256sum < "$1/commit.bin"; (cd "$1" && find . -maxdepth 1 -type f \( -name '*.gxd' -o -name '*.btx' -o -name '*.vix' -o -name commit.bin \) \
        -printf '%f %s\n' | sort); } | sha256sum | cut -c1-16
}
# fb_digest KIND:NAME ROOT TREE DAY  (ROOT = the data root or the hub; TREE = the tree under it)
fb_digest() {
    local db=$1 root=$2 tree=$3 day=$4 out rc B=/home/user/git/osa_prod/cpp/bin
    local OB=/home/user/git/oca_prod/cpp/bin T="$2/$3"
    case "${db}" in
        osa:realtime) fb_fingerprint "${T}/${day}"; return ;;
        osa:patterns) fb_fingerprint "$(readlink -f "${T}")"; return ;;
    esac
    out=$( case "${db}" in
        osa:news)       "${B}/osa_news_db" --dump "${day}" --data "${root}" --var "${root}/var" --out "${T}" ;;
        osa:news_learn) "${B}/osa_news_learn_db" --dump "${day}" --data "${root}" --out "${T}" ;;
        osa:learning)   "${B}/osa_learn_db" --dump "${day}" --out "${T}" ;;
        osa:forecast)   if [ -d "${root}/views/forecast" ]; then "${B}/osa_forecast_db" --show "${day}" --var "${root}/views/forecast"
                        else "${B}/osa_forecast_db" --show "${day}" --data "${root}" --var "${root}/var"; fi ;;
        oca:*)          if [ -f "${root}/oca_repl_hub.status" ]; then "${OB}/oca_repl_hub" export "${db#oca:}" "${day}" --into "${root}"
                        else OCA_DATA="${root}" "${OB}/oca_repl_hub" export "${db#oca:}" "${day}" --data "${root}"; fi ;;
    esac 2> /dev/null ); rc=$?
    [ ${rc} -eq 0 ] && [ -n "${out}" ] || { echo ""; return; }
    printf '%s' "${out}" | sha256sum | cut -c1-16
}
# fb_days TREEPATH LAYOUT MARK ALL: the day items (relative), only those with a file newer than MARK unless ALL=1
fb_days() {
    local T=$1 lay=$2 mark=$3 all=$4 R
    [ -d "${T}" ] || return 0
    case "${lay}" in
        ymd)   (cd "${T}" && ls -d [0-9][0-9][0-9][0-9]/[0-9][0-9]/[0-9][0-9] 2> /dev/null) ;;
        iso)   (cd "${T}" && ls -d [0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9] 2> /dev/null) ;;
        store) echo "." ;;
    esac | while read -r R; do
        if [ "${all}" = 1 ] || [ -n "$(find -L "${T}/${R}" -maxdepth 1 -type f -newer "${mark}" -print -quit 2> /dev/null)" ]; then echo "${R}"; fi
    done
}
day_of() { case "$2" in ymd) echo "${1:0:4}-${1:5:2}-${1:8:2}" ;; iso) echo "$1" ;; store) echo all ;; esac; }
FB_FUNCS="$(declare -f fb_fingerprint fb_digest fb_days)"
aws_fn() { ssh "${SSH_OPTS[@]}" -n "${BACKUP}" "${FB_FUNCS}; $*"; }

wanted() {   # wanted KIND:NAME -> 0 when --db is not given or names it
    [ ${#ONLY[@]} -eq 0 ] && return 0
    local o; for o in "${ONLY[@]}"; do [ "${o}" = "$1" ] && return 0; done; return 1
}

# ---------------------------------------------------------------------------------------------
# Checks
# ---------------------------------------------------------------------------------------------
LEFT_RE='cpp/bin/osa_(sip_manager|sip_trader_manager|news_manager|hold_manager|core_eval|market|market_feed|news_hot) |cpp/bin/oca_[a-z_]+_manager |cpp/bin/osa_(ingest|news_db|news_learn_db) --follow'
check_all() {
    local st own m
    st=$(timeout 15 ${DRCM} --client --command=cm_stat 2>&1)
    if echo "${st}" | grep -q 'M e m b e r'; then
        echo "${st}" | awk -F'\t' -v n="${WS_HOST}" '{x=$1; gsub(/^[ \t]+/,"",x); if (x==n && $3 ~ /^Standby/) f=1} END {exit !f}' \
            && pass "the workstation is in DRCM standby" || fail "the workstation is not in DRCM standby (nothing to fail back)"
        own=$(echo "${st}" | awk -F'\t' '/osaoca/ { print $3; exit }')
        case "${own}" in ip-*|*aws*|*compute*) pass "osaoca is on backup (${own%%.*})" ;; *) warn "osaoca owner: ${own:-not listed}" ;; esac
    else
        fail "cm_stat gave no answer on the workstation"
    fi
    for m in "${OSA_HUB}/PROMOTED" "${OCA_HUB}/PROMOTED"; do
        if aws "[ -e ${m} ]"; then pass "backup has ${m}"
        elif aws "[ -e ${m}.failback ]"; then warn "backup has ${m}.failback (a pre --apply ran already)";
        else fail "backup has no ${m} (no promote to fail back)"; fi
    done
    m=$(pgrep -u datareel -af "${LEFT_RE}" | grep -v -E 'pgrep|drtrade_failback')
    [ -z "${m}" ] && pass "no OSA/OCA manager or store writer runs on the workstation" || fail "OSA/OCA still runs on the workstation: $(echo "${m}" | cut -c1-120 | tr '\n' ';')"
    # the primary hubs only ship what the writers spool (none run): the OCA one's cron line keeps it up, that is fine
    m=$(pgrep -u datareel -af "cpp/bin/(osa|oca)_repl_hub primary" | grep -o 'cpp/bin/[a-z]*_repl_hub' | sed 's#cpp/bin/##' | sort -u | tr '\n' ' ')
    [ -n "${m}" ] && warn "the workstation runs ${m}(idle: no writer feeds it)"
    aws 'true' && pass "backup answers (${BACKUP})" || fail "backup does not answer (${BACKUP})"
}

# ---------------------------------------------------------------------------------------------
# pre steps
# ---------------------------------------------------------------------------------------------
hold_aws() {
    local locks="${OSA_HUB}/hub.lock" a l
    for a in news news_learn realtime patterns learning forecast; do locks="${locks} ${OSA_HUB}/${a}.apply.lock"; done
    locks="${locks} ${OCA_HUB}/hub.lock"
    if [ ${APPLY} -eq 0 ]; then echo "DRY   [backup] hold the copy hubs' and applies' flock files: ${locks}"; return 0; fi
    # the holder (a small script on backup): one flock per file, then waits while FAILBACK_HOLD exists
    local hs="#!/bin/bash
# drtrade_failback.sh holder (${STAMP}): keeps the copy hubs and the applies off while the days move
rm -f ${OSA_HUB}/FAILBACK_HOLD.state"
    for l in ${locks}; do hs+="
exec {fd}>>${l}; flock -w ${WAIT} \${fd} || { echo HOLD_FAIL ${l}; exit 3; }"; done
    hs+="
echo HOLD_OK > ${OSA_HUB}/FAILBACK_HOLD.state
while [ -e ${OSA_HUB}/FAILBACK_HOLD ]; do sleep 5; done
rm -f ${OSA_HUB}/FAILBACK_HOLD.state"
    echo "RUN   [backup] holder for ${locks}"
    printf '%s\n' "${hs}" | ssh "${SSH_OPTS[@]}" "${BACKUP}" "cat > ${OSA_HUB}/failback_hold.sh && chmod 700 ${OSA_HUB}/failback_hold.sh"
    aws "touch ${OSA_HUB}/FAILBACK_HOLD; nohup setsid ${OSA_HUB}/failback_hold.sh > ${OSA_HUB}/FAILBACK_HOLD.log 2>&1 < /dev/null &"
    local i; for i in $(seq 1 $((WAIT / 5 + 1))); do
        aws "[ -s ${OSA_HUB}/FAILBACK_HOLD.state ]" && { pass "backup holder has every copy hub / apply lock"; return 0; }
        aws "grep -q HOLD_FAIL ${OSA_HUB}/FAILBACK_HOLD.log 2>/dev/null" && break
        sleep 5
    done
    fail "backup holder could not take the locks: $(aws "cat ${OSA_HUB}/FAILBACK_HOLD.log" | tr '\n' ' ')"
    aws "rm -f ${OSA_HUB}/FAILBACK_HOLD"
    return 1
}

stop_aws() {
    do_aws "mv ${OSA_HUB}/PROMOTED ${OSA_HUB}/PROMOTED.failback; mv ${OCA_HUB}/PROMOTED ${OCA_HUB}/PROMOTED.failback"
    local O=${OSA_REPO}/automate
    do_aws "${O}/osa_sip_manager.sh stop; ${O}/osa_news_manager.sh stop --wait 60; ${O}/osa_trader_manager.sh --mode paper stop --wait 120; \
        ${O}/osa_hold_manager.sh --model tam stop --wait 60; ${O}/osa_hold_manager.sh --model fam stop --wait 60; ${O}/osa_core_engine.sh stop; \
        ${OCA_REPO}/automate/oca_ha.sh stop --wait 120"
    # the dev cores that run on backup (personal, the AI traders: core.json "node": "active") are stopped the same way
    # osa_update.sh stop does it, and recorded in the workstation's cores.stopped so post turns them on there
    local on
    on=$(aws "cd ${OSA_REPO} && for c in \$(cpp/bin/osa_core devcores 2>/dev/null); do cpp/bin/osa_core managers status \$c 2>/dev/null | grep -q ': on\$' && grep -q '\"node\": *\"active\"' ${OSA_DATA}/cores/\$c/core.json && echo \$c; done")
    if [ -n "${on}" ]; then
        do_aws "cd ${OSA_REPO} && for c in $(echo ${on}); do OSA_REPO=\$PWD cpp/bin/osa_core managers stop \$c > /dev/null; done"
        if [ ${APPLY} -eq 1 ]; then
            mkdir -p "${OSA_DATA}/var/osa_update"
            echo "${on}" >> "${OSA_DATA}/var/osa_update/cores.stopped"
            pass "backup dev cores stopped, recorded for post: $(echo ${on})"
        fi
    fi
    [ ${APPLY} -eq 1 ] || return 0
    local i left
    for i in $(seq 1 $((WAIT / 10 + 1))); do
        left=$(aws "pgrep -u datareel -af '${LEFT_RE}' | grep -v pgrep")
        [ -z "${left}" ] && break
        sleep 10
    done
    if [ -z "${left}" ]; then pass "backup: no OSA/OCA manager or store writer left"; return 0; fi
    fail "backup still runs (after ${WAIT} s): $(echo "${left}" | cut -c1-120 | tr '\n' ';')"
    return 1
}

# copy_back: backup node day -> workstation node day, then reseed backup's hub day
N_SAME=0; N_COPIED=0; N_SEEDED=0; N_OLD=0; COPIED=()
copy_back() {
    local spec db tree lay hubtree mark R DAY A B T TMP BACK SRC_T
    for spec in "${DBS[@]}"; do
        read -r db tree lay hubtree work <<< "${spec}"
        wanted "${db}" || continue
        case "${db}" in osa:*) D=${OSA_DATA}; mark=${OSA_HUB}/PROMOTED ;; oca:*) D=${OCA_DATA}; mark=${OCA_HUB}/PROMOTED ;; esac
        aws "[ -e ${mark} ]" || mark=${mark}.failback
        T="${D}/${tree}"
        local since=${SINCE}
        [ -n "${since}" ] || since=$(date -d "@$(aws "stat -c %Y ${mark}")" +%F)
        local days; days=$(aws_fn "fb_days '${T}' ${lay} '${mark}' ${ALL}")
        [ -n "${days}" ] || { say "${db} ${tree}: no day changed on backup after its promote"; continue; }
        for R in ${days}; do
            DAY=$(day_of "${R}" "${lay}")
            if [ ${ALL} -eq 0 ] && [ "${DAY}" != all ] && [[ "${DAY}" < "${since}" ]]; then N_OLD=$((N_OLD + 1)); continue; fi
            A=$(aws_fn "fb_digest ${db} '${D}' '${tree}' ${DAY}")
            [ -n "${A}" ] || { fail "${db} ${tree} ${DAY}: backup's day cannot be read: not copied"; continue; }
            B=$(fb_digest "${db}" "${D}" "${tree}" "${DAY}")
            if [ "${A}" = "${B}" ]; then N_SAME=$((N_SAME + 1)); say "${db} ${tree} ${DAY}: same on both nodes"; continue; fi
            if [ ${APPLY} -eq 0 ]; then
                echo "DRY   ${db} ${tree} ${DAY}: would copy backup's day back$([ -n "${B}" ] && echo " (the workstation's differs: kept in backups/drtrade_failback)")$([ "${work}" != "-" ] && echo ", and into ${work}")"
                N_COPIED=$((N_COPIED + 1)); COPIED+=("${spec}|${R}|${DAY}|${A}"); continue
            fi
            if [ "${lay}" = store ]; then SRC_T=$(aws "readlink -f '${T}'"); DST=$(readlink -f "${T}"); else SRC_T="${T}/${R}"; DST="${T}/${R}"; fi
            TMP="$(dirname "${DST}")/.$(basename "${DST}").failback.$$"
            BACK="${D}/backups/drtrade_failback/${STAMP}/${tree}/${R}"
            rm -rf "${TMP}"; mkdir -p "$(dirname "${DST}")"
            [ -d "${DST}" ] && cp -a --reflink=auto "${DST}" "${TMP}"         # seed: only the changes cross
            if ! rsync -a --delete -e "ssh ${SSH_OPTS[*]}" "${BACKUP}:${SRC_T}/" "${TMP}/"; then
                fail "${db} ${tree} ${DAY}: rsync from backup failed"; rm -rf "${TMP}"; continue
            fi
            rm -f "${TMP}"/*.lock 2> /dev/null
            if [ -e "${DST}" ]; then mkdir -p "$(dirname "${BACK}")" && mv "${DST}" "${BACK}" || { fail "${db} ${tree} ${DAY}: old day not moved"; rm -rf "${TMP}"; continue; }; fi
            mv "${TMP}" "${DST}"
            B=$(fb_digest "${db}" "${D}" "${tree}" "${DAY}")
            if [ "${A}" != "${B}" ]; then
                fail "${db} ${tree} ${DAY}: the copied day does not read as backup's: old day put back"
                rm -rf "${DST:?}"; [ -e "${BACK}" ] && mv "${BACK}" "${DST}"
                continue
            fi
            echo "DONE  ${db} ${tree} ${DAY}: copied back$([ -e "${BACK}" ] && echo " (old day in ${BACK#"${D}"/})")"
            if [ "${work}" != "-" ]; then          # the writer's working day: the same day, so its next publish keeps backup's items
                local W="${D}/${work}/${R}" WB="${D}/backups/drtrade_failback/${STAMP}/${work}/${R}" WT
                WT="$(dirname "${W}")/.$(basename "${W}").failback.$$"
                rm -rf "${WT}"; mkdir -p "$(dirname "${W}")"; cp -a --reflink=auto "${DST}" "${WT}"
                if [ -e "${W}" ]; then mkdir -p "$(dirname "${WB}")"; mv "${W}" "${WB}"; fi
                mv "${WT}" "${W}"
                if [ "$(fb_digest "${db}" "${D}" "${work}" "${DAY}")" = "${A}" ]; then echo "DONE  ${db} ${work} ${DAY}: the writer's working day set to backup's"
                else fail "${db} ${work} ${DAY}: the working day does not read as backup's: old one put back"; rm -rf "${W:?}"; [ -e "${WB}" ] && mv "${WB}" "${W}"; fi
            fi
            N_COPIED=$((N_COPIED + 1)); COPIED+=("${spec}|${R}|${DAY}|${A}")
        done
    done
}

reseed() {   # the copied days into backup's copy hub folders, from backup's own node day
    local item spec R DAY A db tree lay hubtree HUBROOT S HT TMP C out
    for item in "${COPIED[@]}"; do
        IFS='|' read -r spec R DAY A <<< "${item}"
        read -r db tree lay hubtree work <<< "${spec}"
        [ "${hubtree}" = "-" ] && continue        # the writer's var/ working day: no hub copy
        case "${db}" in osa:*) D=${OSA_DATA}; HUBROOT=${OSA_HUB} ;; oca:*) D=${OCA_DATA}; HUBROOT=${OCA_HUB} ;; esac
        if [ "${lay}" = store ]; then S="${D}/${tree}"; HT="${HUBROOT}/${hubtree}"; else S="${D}/${tree}/${R}"; HT="${HUBROOT}/${hubtree}/${R}"; fi
        if [ ${APPLY} -eq 0 ]; then echo "DRY   [backup] reseed ${HT} from ${S}"; N_SEEDED=$((N_SEEDED + 1)); continue; fi
        out=$(aws "set -e; S=\$(readlink -f '${S}'); HT=\$(readlink -f -m '${HT}'); TMP=\$(dirname \"\$HT\")/.\$(basename \"\$HT\").reseed.\$\$; \
            rm -rf \"\$TMP\"; mkdir -p \"\$(dirname \"\$HT\")\"; cp -a --reflink=auto \"\$S\" \"\$TMP\"; rm -f \"\$TMP\"/*.lock; \
            B=${HUBROOT}/backups/drtrade_failback/${STAMP}/${hubtree}/${R}; \
            if [ -e \"\$HT\" ]; then mkdir -p \"\$(dirname \"\$B\")\"; mv \"\$HT\" \"\$B\"; fi; mv \"\$TMP\" \"\$HT\"; echo ok" 2>&1)
        [ "${out##*$'\n'}" = ok ] || { fail "[backup] reseed ${HT}: ${out}"; continue; }
        C=$(aws_fn "fb_digest ${db} '${HUBROOT}' '${hubtree}' ${DAY}")
        if [ "${db}" = "osa:forecast" ] || [ "${C}" = "${A}" ]; then
            echo "DONE  [backup] reseeded ${HT}$([ "${db}" = "osa:forecast" ] && echo ' (forecast: its hub view rebuilds from the store; check-remote confirms)')"
            N_SEEDED=$((N_SEEDED + 1))
        else
            warn "[backup] reseeded ${HT} but the hub reads ${C:-nothing} vs ${A}: run osa_objrepl.sh check-remote ${DAY} --run after the unstandby"
        fi
    done
}

release_aws() {
    do_aws "rm -f ${OSA_HUB}/FAILBACK_HOLD"
    [ ${APPLY} -eq 1 ] || return 0
    local i; for i in $(seq 1 12); do aws "[ -e ${OSA_HUB}/FAILBACK_HOLD.state ]" || break; sleep 5; done
    aws "[ -e ${OSA_HUB}/FAILBACK_HOLD.state ]" && warn "backup holder still running" || pass "backup holder gone: cron starts the copy hubs and applies within a minute"
}

# ---------------------------------------------------------------------------------------------
case "${PHASE}" in
check)
    step "Checks"; check_all ;;
pre)
    step "1. Checks"; check_all
    if [ ${NFAIL} -gt 0 ] && [ ${APPLY} -eq 1 ]; then echo; echo "STOP - ${NFAIL} FAIL row(s): nothing changed"; APPLY=0; fi
    step "2. Hold backup's copy side, then the PROMOTED marks become PROMOTED.failback"
    if hold_aws; then
        step "3. Stop OSA and OCA on backup"
        if stop_aws; then
            step "4. Copy the days backup changed back to the workstation"
            copy_back
            say "${N_COPIED} day(s) $([ ${APPLY} -eq 1 ] && echo copied || echo 'would be copied'), ${N_SAME} already equal, ${N_OLD} touched on backup but before the failover day (left: the workstation's counts)"
            step "5. Reseed backup's copy hub folders with the same days"
            reseed
        else
            echo "STOP - backup did not stop: nothing copied (the holder keeps the copy side off; fix and run pre --apply again)"
        fi
    fi
    if [ ${NFAIL} -eq 0 ]; then
        step "6. backup's copy side back"
        release_aws
        step "Next: drcm_server --client --command=unstandby (on the workstation), then: $0 post --apply"
    else
        step "NOT released: ${NFAIL} FAIL row(s) above. backup's OSA/OCA are stopped, PROMOTED is PROMOTED.failback, the holder keeps the copy side off."
        say "Fix and run pre --apply again, or undo: mv PROMOTED.failback PROMOTED (both hubs) and rm ${OSA_HUB}/FAILBACK_HOLD on backup (the failover crontab restarts OSA/OCA there)"
    fi
    ;;
post)
    step "1. The unstandby"
    st=$(timeout 15 ${DRCM} --client --command=cm_stat 2>&1)
    if echo "${st}" | awk -F'\t' -v n="${WS_HOST}" '{x=$1; gsub(/^[ \t]+/,"",x); if (x==n && $3 ~ /^Up/) f=1} END {exit !f}'; then pass "the workstation is Up in cm_stat"
    else fail "the workstation is not Up in cm_stat: run drcm_server --client --command=unstandby first"; fi
    own=$(echo "${st}" | awk -F'\t' '/osaoca/ { print $3; exit }')
    [ "${own%%.*}" = "${WS_HOST}" ] && pass "osaoca is on the workstation" || warn "osaoca owner: ${own:-not listed} (DRCM may still be moving it)"
    aws "[ -e /etc/cron.d/osa_oca_failover ]" && fail "backup still has /etc/cron.d/osa_oca_failover" || pass "backup's failover crontab is gone"
    step "2. The DRCM file sync's failback flags (the node gate holds the workstation's jobs until they clear)"
    for i in $(seq 1 $((WAIT / 15 + 1))); do
        # an unreachable backup is not "no flags" (the backup can hold one the workstation never got): it counts as one
        fr=$(aws "ls /var/lib/drcm 2>/dev/null | grep _failback_sync_flag; exit 0") || fr="(cannot ask the backup over ssh)"
        f=$(ls /var/lib/drcm 2> /dev/null | grep _failback_sync_flag; [ -n "${fr}" ] && printf '%s\n' "${fr}")
        [ -z "${f}" ] && break
        [ ${APPLY} -eq 1 ] || break
        sleep 15
    done
    [ -z "${f}" ] && pass "no failback sync flag on either node" || warn "failback sync flags still there: ${f} (the gate refuses the workstation's jobs until DRCM clears them)"
    # 11/30: starting the cores while DRCM still copies backup's files back removed managers.off under the copy (rsync
    # "block match with no basis file", the sync hung). Nothing starts until the copy is done: run post again then.
    if [ -n "${f}" ] && [ ${APPLY} -eq 1 ]; then
        fail "the DRCM failback copy is still running: nothing started. Run $0 post --apply again once the flags are gone (ls /var/lib/drcm on both nodes; a large day can take 30-40 min)"
        echo "== RESULT failback post: ${NPASS} pass, ${NWARN} warn, ${NFAIL} fail"; exit 1
    fi
    step "3. The dev cores pinned to backup for the failover go back to this node (core.json \"node\")"
    # 11/29: personal moved personal and the AI traders to backup by their core.json node; the DRCM file sync brings backup's
    # core.json back, so a core naming the backup host here would never start on the workstation again
    for cj in ${OSA_DATA}/cores/*/core.json; do
        n=$(python3 -I -c 'import json,sys; print(json.load(open(sys.argv[1])).get("node",""))' "${cj}" 2> /dev/null)
        case "${n%%.*}" in ""|"${WS_HOST}"|active) continue ;; esac     # "active": follows the active node (11/29)
        c=$(basename "$(dirname "${cj}")")
        do_ws "cp -p ${cj} ${cj}.bak_failback_${STAMP} && python3 -I -c 'import json,sys; p=sys.argv[1]; m=json.load(open(p)); m[\"node\"]=sys.argv[2]; open(p+\".tmp\",\"w\").write(json.dumps(m,indent=2)+\"\\n\")' ${cj} ${WS_HOST} && chmod --reference=${cj} ${cj}.tmp && mv ${cj}.tmp ${cj}"
        say "${c}: node ${n} -> ${WS_HOST}"
    done
    step "4. Start what the workstation's stop recorded"
    CS=${OSA_DATA}/var/osa_update/cores.stopped
    if [ -s "${CS}" ]; then
        for c in $(sort -u "${CS}"); do do_ws "OSA_REPO=${OSA_REPO} ${OSA_REPO}/cpp/bin/osa_core managers start ${c}"; done
        [ ${APPLY} -eq 1 ] && rm -f "${CS}"
    else
        say "no dev core recorded as stopped"
    fi
    do_ws "${OCA_REPO}/automate/oca_ha.sh start"
    if crontab -l 2> /dev/null | grep -q '^#FAILBACK_PAUSED# '; then     # lines paused by hand for the failover (the OCA primary hub)
        # from the saved copy (a second crontab -l failing in the pipe would install an empty crontab)
        do_ws "crontab -l > ${REC}/crontab_before_unpause.txt && [ -s ${REC}/crontab_before_unpause.txt ] && sed 's/^#FAILBACK_PAUSED# //' ${REC}/crontab_before_unpause.txt | crontab -"
    fi
    step "5. Status (cm_stat, tunnel, replication, backup's copy side)"
    if [ ${APPLY} -eq 1 ]; then
        ${H}/git/claude_code_docs/personal_documents/reboot_scripts/drtrade_reboot.sh status 2>&1 | grep -E '^(PASS|WARN|FAIL)' | sed 's/^/      /'
        ${OSA_REPO}/automate/osa_update.sh status 2>&1 | sed 's/^/      /' | head -20
    fi
    say "When replication is in sync: ${OSA_REPO}/automate/osa_objrepl.sh check-remote --run, and on backup rm ${OSA_HUB}/PROMOTED.failback ${OCA_HUB}/PROMOTED.failback"
    ;;
esac

echo
echo "== RESULT failback ${PHASE}: ${NPASS} pass, ${NWARN} warn, ${NFAIL} fail$( [ ${APPLY} -eq 0 ] && [ "${PHASE}" != check ] && echo ' (dry run: nothing changed)')"
[ "${PHASE}" != check ] && echo "Log: ${REC}/run.log"
[ ${NFAIL} -eq 0 ]
