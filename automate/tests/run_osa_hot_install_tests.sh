#!/bin/bash
# automate/osa_steps/hot_install.sh, fully offline: a throw-away "server" remote + live checkout (branch master), a scratch
# OSAdata / OSA_DATA / OSAvar / OSAetc, fake manager scripts (controllable pids, busy runs, bad health), a fake trader
# check (positions / working orders), a fake cmake that builds slowly into the build clone's OSA_BIN_DIR, a fake
# crontab, a fake clock (OSA_STEPS_NOW). No real repo, crontab, process or ~/osa_data is touched. The osa_public twin
# of osa_prod's suite (both from open_stock's): the same checks, on osa_public's managers (the hold managers and the
# feeder have no binary) and the Python step runner (automate/osa_scheduled_steps.sh).
#   env -u DISPLAY -u WAYLAND_DISPLAY automate/tests/run_osa_hot_install_tests.sh

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$(cd "${HERE}/../.." && pwd)
pass=0; fail=0
W=$(mktemp -d); trap 'kill ${WATCH} 2>/dev/null; rm -rf ${W}' EXIT
ok()  { echo "ok   $1"; pass=$((pass+1)); }
bad() { echo "FAIL $1"; fail=$((fail+1)); }
check() { if eval "$2"; then ok "$1"; else bad "$1"; return 1; fi; }

for v in OSAdata OSA_DATA OSAvar OSAetc OSAlogs OSAproc OSAdb OSAprofiles OSAscreeners OSA_CORE OSA_STEPS_DIR \
         OSA_STEPS_VAR OSA_STEPS_NOW OSA_STEP_ID OSA_STEP_RESULTS DRTRADE_GATE CFGFILE OSA_BASH_HOME OSA_PYTHON_HOME \
         OSA_CPP_HOME OSA_REPO OSA_PUBLIC_REPO OSA_STEPS_TRADER OSA_STEPS_LIBRARY; do unset ${v}; done
export OSAdata=${W}/data OSA_DATA=${W}/data
export OSAvar=${W}/data/var OSAetc=${W}/data/etc OSAlogs=${W}/data/logs
mkdir -p ${W}/bin ${W}/auto ${W}/state ${W}/lib ${OSAvar}/osa_manager ${OSAetc} ${OSAlogs}
export FSTATE=${W}/state CALLS=${W}/calls.log FAKE_CT=${W}/crontab
export GIT_AUTHOR_NAME=t GIT_AUTHOR_EMAIL=t@t GIT_COMMITTER_NAME=t GIT_COMMITTER_EMAIL=t@t

# --- the remote and the live checkout
git init -q --bare -b master ${W}/remote.git
git clone -q ${W}/remote.git ${W}/seed 2>/dev/null
cd ${W}/seed && git checkout -q -b master
mkdir -p bash/env cpp/osa_managers && cp ${REPO}/bash/env/set_vars.sh ${REPO}/bash/env/make_osa_dirs.sh bash/env/
commit() { echo "$1" > cpp/VERSION; [ "$2" == bad ] && echo x > cpp/BAD || rm -f cpp/BAD; echo "// $1" > cpp/osa_managers/x.cpp
           git add -A && git commit -q -m "v$1" && git rev-parse HEAD; }
C1=$(commit 1); git push -q origin master
C2=$(commit 2); C3=$(commit 3); C4=$(commit 4 bad); git push -q origin master
git checkout -q -b side ${C1}; CS=$(commit side); git push -q origin side
cd ${REPO}
git clone -q ${W}/remote.git ${W}/live && git -C ${W}/live remote rename origin server && git -C ${W}/live reset -q --hard ${C1}
LIVE=${W}/live
export OSA_PUBLIC_REPO=${LIVE}
mkdir -p ${LIVE}/cpp/bin
for b in osa_sip_manager osa_news_manager osa_sip_trader_manager; do printf 'old %s\nEND\n' ${b} > ${LIVE}/cpp/bin/${b}; chmod 755 ${LIVE}/cpp/bin/${b}; done

# --- fakes
cat > ${W}/bin/crontab <<'EOF'
#!/bin/bash
[ "$1" == "-l" ] && { [ -f "${FAKE_CT}" ] && cat "${FAKE_CT}"; exit 0; }
exit 1
EOF
printf '#!/bin/bash\nexit 0\n' > ${W}/bin/gate_yes.sh
# fake cmake: configure records the source and OSA_BIN_DIR, build writes <OSA_BIN_DIR>/<target> slowly
cat > ${W}/bin/fake_cmake <<'EOF'
#!/bin/bash
if [ "$1" == "-S" ]; then
    mkdir -p "$4"; echo "$2" > "$4/src"
    for a in "$@"; do [[ "${a}" == -DOSA_BIN_DIR=* ]] && echo "${a#-DOSA_BIN_DIR=}" > "$4/bindir"; done
    echo "cmake configure $2 $4 $(cat $4/bindir)" >> "${CALLS}"; exit 0
fi
if [ "$1" == "--build" ]; then
    src=$(cat "$2/src"); t=$4
    echo "cmake build ${t} $5" >> "${CALLS}"
    [ "${FAKE_BUILD_FAIL}" == "${t}" ] && { echo "error: boom"; exit 2; }
    out=$(cat "$2/bindir")/${t}; mkdir -p "$(dirname "${out}")"; : > "${out}"
    echo "fake ${t} rev $(cat ${src}/VERSION)" >> "${out}"
    [ -f "${src}/BAD" ] && echo BAD >> "${out}"
    for i in $(seq 1 10); do head -c 20000 /dev/zero | tr '\0' 'x' >> "${out}"; echo >> "${out}"; sleep 0.05; done
    echo END >> "${out}"; chmod 755 "${out}"; exit 0
fi
exit 64
EOF
# fake trader: only `check --mode M` (read-only), positions / working orders from $FSTATE/trader_<mode>.{pos,ord};
# trader_<mode>.flip = N: after N checks the account shows 2 positions and no working orders
cat > ${W}/bin/fake_trader.sh <<'EOF'
#!/bin/bash
[ "$1" == "check" ] && [ "$2" == "--mode" ] || exit 64
m=$3; echo "trader check ${m}" >> "${CALLS}"
pos=$(cat ${FSTATE}/trader_${m}.pos 2>/dev/null || echo 0); ord=$(cat ${FSTATE}/trader_${m}.ord 2>/dev/null || echo 0)
if [ -f ${FSTATE}/trader_${m}.flip ]; then
    n=$(cat ${FSTATE}/trader_${m}.flip); if [ ${n} -le 0 ]; then pos=2; ord=0; else echo $((n - 1)) > ${FSTATE}/trader_${m}.flip; fi
fi
echo "${m}: account A1, settled cash 1000.0, ${pos} positions, kill switch clear"
echo "  open orders at Webull: ${ord}"
EOF
# fake managers: one script under every manager's name
cat > ${W}/bin/fake_mgr.sh <<'EOF'
#!/bin/bash
name=$(basename "$0" .sh)
case "${name}" in
    osa_sip_manager) bin=osa_sip_manager ;;
    osa_news_manager) bin=osa_news_manager ;;
    osa_trader_manager) bin=osa_sip_trader_manager; unit_x=$2; shift 2 ;;
    osa_sip_regression_manager) bin=osa_sip_regression_manager; unit_x=$2; shift 2 ;;
    osa_hold_manager) bin=; unit_x=$2; shift 2 ;;
    osa_core_engine) bin=; ;;
esac
cmd=$1
if [ "${name}" == "osa_core_engine" ]; then unit=engine_$2; else unit=${name}${unit_x:+_${unit_x}}; fi
P=${FSTATE}/${unit}.pid
isbad() { [ "${FAKE_BAD_UNIT:-${unit}}" == "${unit}" ] && [ -n "${bin}" ] && grep -q BAD "${OSA_PUBLIC_REPO}/cpp/bin/${bin}" 2>/dev/null && [ -f "${FSTATE}/${unit}.newbin" ]; }
now=$(date +%s)
case "${cmd}" in
    status)
        if [ "$2" == "--json" ] || [ "$3" == "--json" ]; then
            echo "${unit} status-json" >> "${CALLS}"
            if [ "${name}" == "osa_core_engine" ]; then
                pf() { [ -f ${FSTATE}/engine_$1.pid ] && cat ${FSTATE}/engine_$1.pid || echo null; }
                printf '{"feed": {"pid": %s}, "market": {"pid": %s}}\n' "$(pf feed)" "$(pf market)"; exit 0
            fi
            run=null; child=null
            if [ -f "${FSTATE}/${unit}.busy" ]; then
                n=$(cat "${FSTATE}/${unit}.busy")
                if [ "${n}" -gt 0 ]; then run='{"pid": 1}'; echo $((n - 1)) > "${FSTATE}/${unit}.busy"; fi
            fi
            if [ -f "${FSTATE}/${unit}.childbusy" ]; then
                n=$(cat "${FSTATE}/${unit}.childbusy")
                if [ "${n}" -gt 0 ]; then child='{"kind": "run", "pid": 2}'; echo $((n - 1)) > "${FSTATE}/${unit}.childbusy"; fi
            fi
            if [ -f "${FSTATE}/${unit}.started" ]; then   # the first run / cycle after a start finishes now
                res=ok; isbad && [ "${FAKE_BAD}" == "run" ] && res="exit 1"
                printf '{"kind": "cycle", "result": "%s", "start": %s, "end": %s}' "${res}" ${now} ${now} > "${FSTATE}/${unit}.last"
                rm -f "${FSTATE}/${unit}.started"
            fi
            last=$(cat "${FSTATE}/${unit}.last" 2>/dev/null || echo null)
            if [ -f ${P} ]; then printf '{"pid": %s, "manager_running": true, "run": %s, "external": null, "child": %s, "last": %s, "next_cycle": %s, "next": null}\n' $(cat ${P}) "${run}" "${child}" "${last}" $((now + 200))
            else printf '{"pid": null, "manager_running": false, "run": null, "child": null, "last": %s}\n' "${last}"; fi
        else
            echo "${unit} status" >> "${CALLS}"
            isbad && [ "${FAKE_BAD}" == "status" ] && exit 3
            [ -f ${P} ] || exit 3
        fi ;;
    stop) echo "${unit} stop ${*:2}" >> "${CALLS}"; rm -f ${P} ;;
    start)
        echo "${unit} start" >> "${CALLS}"
        n=$(( $(cat ${FSTATE}/pidseq 2>/dev/null || echo 1000) + 1 )); echo ${n} > ${FSTATE}/pidseq
        if [ -n "${bin}" ] && grep -q BAD "${OSA_PUBLIC_REPO}/cpp/bin/${bin}" 2>/dev/null; then touch "${FSTATE}/${unit}.newbin"; else rm -f "${FSTATE}/${unit}.newbin"; fi
        if isbad && [ "${FAKE_BAD}" == "fallback" ]; then touch "${OSAvar}/osa_manager/${unit}.fallback"; fi
        echo ${n} > ${P}; touch "${FSTATE}/${unit}.started" ;;
esac
exit 0
EOF
chmod +x ${W}/bin/*
for m in osa_sip_manager osa_news_manager osa_trader_manager osa_sip_regression_manager osa_hold_manager osa_core_engine; do ln -s ${W}/bin/fake_mgr.sh ${W}/auto/${m}.sh; done
export PATH=${W}/bin:${PATH} DRTRADE_GATE=${W}/bin/gate_yes.sh HOT_AUTOMATE=${W}/auto HOT_CMAKE=${W}/bin/fake_cmake
export HOT_BUILD_CLONE=${W}/clone HOT_POLL=0.2 OSA_STEPS_NOW="2026-11-12 11:00" OSA_STEPS_TRADER=${W}/bin/fake_trader.sh
start_all() { for u in osa_sip_manager osa_news_manager osa_trader_manager_paper osa_trader_manager_virtual osa_hold_manager_tam; do
                  [ -f ${FSTATE}/${u}.pid ] || echo $((RANDOM + 100)) > ${FSTATE}/${u}.pid; done; }
start_all
HI="${REPO}/automate/osa_steps/hot_install.sh"
H="${HI} --health-wait 30 --run-wait 30 --idle-wait 60"   # generous: the box may be loaded
head_() { git -C ${LIVE} rev-parse HEAD; }
bin_() { head -1 ${LIVE}/cpp/bin/$1; }
pid_() { cat ${FSTATE}/$1.pid; }
snap() { (cd ${LIVE} && git rev-parse HEAD && md5sum cpp/bin/* && git status --porcelain); ls ${OSAetc}/osa_steps/backups 2>/dev/null; cat ${FSTATE}/*.pid; ls ${W}/clone 2>/dev/null; }

echo "--- refusals"
out=$(${H} --rev ${C2} --targets sip_manager 2>&1); rc=$?
check "no test marker: refused (2), nothing changed" '[ ${rc} -eq 2 ] && grep -q "no test marker" <<< "${out}" && [ "$(head_)" == ${C1} ] && [ ! -e ${OSAetc}/osa_steps/backups ]'
out=$(${HI} --mark-tested ${C2:0:10} 2>&1); rc=$?
check "--mark-tested needs --note" '[ ${rc} -eq 64 ]'
${HI} --mark-tested ${C2:0:10} --note "unit + parity" --by test > /dev/null
check "--mark-tested writes tested/<full sha>" 'grep -q "unit + parity" ${OSAetc}/osa_steps/tested/${C2} && [ "$(jq -r .sha ${OSAetc}/osa_steps/tested/${C2})" == ${C2} ]'
for c in ${C3} ${C4} ${CS} ${C1}; do ${HI} --mark-tested ${c} --note t > /dev/null; done
for w in "03:55" "09:30" "15:59" "19:50"; do
    out=$(OSA_STEPS_NOW="2026-11-12 ${w}" ${H} --rev ${C2} --targets sip_manager 2>&1); rc=$?
    check "inside the no-switch window at ${w}: refused" '[ ${rc} -eq 2 ] && grep -q "no-switch window" <<< "${out}" && [ "$(head_)" == ${C1} ]'
done
out=$(${H} --rev ${CS} --targets sip_manager 2>&1); rc=$?
check "a rev not on server/master: refused" '[ ${rc} -eq 2 ] && grep -q "not on server/master" <<< "${out}"'
out=$(${H} --rev ${C2} --targets bogus 2>&1); rc=$?
check "an unknown target: 64" '[ ${rc} -eq 64 ]'
out=$(${H} --rev ${C2} --targets trader:live 2>&1); rc=$?
check "trader:live is refused (64)" '[ ${rc} -eq 64 ]'
echo "// local" >> ${LIVE}/cpp/osa_managers/x.cpp
out=$(${H} --rev ${C2} --targets sip_manager 2>&1); rc=$?
check "a dirty live checkout: refused" '[ ${rc} -eq 2 ] && grep -q "local changes" <<< "${out}"'
git -C ${LIVE} checkout -q -- cpp/osa_managers/x.cpp
git -C ${LIVE} checkout -q -b other
out=$(${H} --rev ${C2} --targets sip_manager 2>&1); rc=$?
check "the live checkout not on master: refused" '[ ${rc} -eq 2 ] && grep -q "not on master" <<< "${out}"'
git -C ${LIVE} checkout -q master && git -C ${LIVE} branch -q -D other
echo 2 > ${FSTATE}/trader_paper.pos; echo 1 > ${FSTATE}/trader_paper.ord
out=$(${H} --rev ${C2} --targets trader:paper 2>&1); rc=$?
check "trader:paper with 2 positions and 1 working order: refused, nothing changed" '[ ${rc} -eq 2 ] && grep -q "not flat and the exits are not all working" <<< "${out}" && [ "$(head_)" == ${C1} ] && [ ! -e ${OSAetc}/osa_steps/backups ]'
rm -f ${FSTATE}/trader_paper.pos ${FSTATE}/trader_paper.ord
touch ${LIVE}/untracked.txt

echo "--- dry run"
before=$(snap); : > ${CALLS}
out=$(${H} --rev ${C2} --targets sip_manager,trader:paper --dry-run 2>&1); rc=$?
check "dry run: rc 0, says what it would do, changes nothing" '[ ${rc} -eq 0 ] && grep -q "would build osa_sip_manager" <<< "${out}" && grep -q "would restart trader:paper" <<< "${out}" && [ "$(snap)" == "${before}" ] && ! grep -q "start\|stop\|cmake" ${CALLS}'

echo "--- happy path, one target"
O=$(pid_ osa_sip_manager); : > ${CALLS}
out=$(${H} --rev ${C2} --targets sip_manager 2>&1); rc=$?
check "rc 0, HEAD = the rev (untracked file allowed)" '[ ${rc} -eq 0 ] && [ "$(head_)" == ${C2} ] && [ -f ${LIVE}/untracked.txt ]' || echo "${out}"
check "  the binary is the rev 2 build, no .new left" '[ "$(bin_ osa_sip_manager)" == "fake osa_sip_manager rev 2" ] && [ ! -e ${LIVE}/cpp/bin/osa_sip_manager.new ]'
check "  other binaries untouched" '[ "$(bin_ osa_news_manager)" == "old osa_news_manager" ]'
check "  new pid; restarted by stop --wait 30 + start" '[ "$(pid_ osa_sip_manager)" != "${O}" ] && grep -q "osa_sip_manager stop --wait 30" ${CALLS}'
check "  built in the build clone (cpp/build, OSA_BIN_DIR = its cpp/bin, -j2) at the rev" 'grep -q "cmake configure ${W}/clone/cpp ${W}/clone/cpp/build ${W}/clone/cpp/bin" ${CALLS} && grep -q "cmake build osa_sip_manager -j2" ${CALLS} && [ "$(git -C ${W}/clone rev-parse HEAD)" == ${C2} ]'
check "  other managers not restarted" '! grep -q "news_manager st\|trader_manager_paper st" ${CALLS}'
BK=$(ls -d ${OSAetc}/osa_steps/backups/hot_* | tail -1)
check "  backup: head + the old binary" '[ "$(cat ${BK}/head)" == ${C1} ] && grep -q "old osa_sip_manager" ${BK}/bin/osa_sip_manager'
check "  summary: pid old -> new, md5 before -> after, timings, first run ok, the rollback line" 'grep -q "sip_manager: pid ${O} -> $(pid_ osa_sip_manager), osa_sip_manager md5 [0-9a-f]* -> [0-9a-f]*, waited .* restart .* health .*first run ok" <<< "${out}" && grep -q "rollback: .*hot_install.sh --rollback ${BK}" <<< "${out}"'
: > ${CALLS}
out=$(${H} --rev ${C2} --targets sip_manager 2>&1); rc=$?
check "a second run: already installed, nothing restarted" '[ ${rc} -eq 0 ] && grep -q "already installed" <<< "${out}" && ! grep -q " start" ${CALLS}'

echo "--- happy path, two targets, one at a time, atomic swap, waits for the SIP run; trader with exits working"
echo 3 > ${FSTATE}/osa_sip_manager.busy     # a SIP run for the first 3 status polls
echo 2 > ${FSTATE}/trader_paper.pos; echo 2 > ${FSTATE}/trader_paper.ord
( while :; do f=${LIVE}/cpp/bin/osa_sip_trader_manager
    if [ -e $f ]; then t=$(tail -c 4 $f); [ "$t" == "END" ] || [ -z "$(cat $f)" ] || echo "PARTIAL" >> ${W}/watch.log; fi
  done ) & WATCH=$!
: > ${CALLS}; ON=$(pid_ osa_news_manager); OT=$(pid_ osa_trader_manager_paper)
out=$(${H} --rev ${C3} --targets news_manager,trader:paper 2>&1); rc=$?
kill ${WATCH}; wait ${WATCH} 2>/dev/null
check "rc 0, HEAD c3, both binaries rev 3" '[ ${rc} -eq 0 ] && [ "$(head_)" == ${C3} ] && [ "$(bin_ osa_news_manager)" == "fake osa_news_manager rev 3" ] && [ "$(bin_ osa_sip_trader_manager)" == "fake osa_sip_trader_manager rev 3" ]' || echo "${out}"
check "  never a partial file at the binary path" '[ ! -s ${W}/watch.log ]'
check "  both new pids" '[ "$(pid_ osa_news_manager)" != "${ON}" ] && [ "$(pid_ osa_trader_manager_paper)" != "${OT}" ]'
ns=$(grep -n "osa_news_manager start" ${CALLS} | cut -d: -f1); nh=$(grep -n "osa_news_manager status$" ${CALLS} | head -1 | cut -d: -f1)
ts=$(grep -n "osa_trader_manager_paper stop" ${CALLS} | cut -d: -f1)
check "  one at a time: news restarted and checked before the trader stops" '[ -n "${ns}" ] && [ -n "${nh}" ] && [ -n "${ts}" ] && [ ${ns} -lt ${nh} ] && [ ${nh} -lt ${ts} ]'
check "  waited for the SIP run to end before the first restart" '[ "$(cat ${FSTATE}/osa_sip_manager.busy)" == 0 ] && [ $(grep -n "osa_sip_manager status-json" ${CALLS} | sed -n 4p | cut -d: -f1) -lt ${ns} ]'
tc=$(grep -n "trader check paper" ${CALLS} | tail -1 | cut -d: -f1)
check "  trader: the flat / exits check before its stop, exits working, first cycle ok" '[ -n "${tc}" ] && [ ${tc} -lt ${ts} ] && grep -q "trader:paper: 2 position(s), 2 working order(s): exits working" <<< "${out}" && grep -q "trader:paper: pid .*first cycle ok" <<< "${out}"'
rm -f ${FSTATE}/trader_paper.pos ${FSTATE}/trader_paper.ord

echo "--- non-ff"
out=$(${H} --rev ${C2} --targets sip_manager 2>&1); rc=$?
check "an older rev (not a fast-forward): refused" '[ ${rc} -eq 2 ] && grep -q "does not fast-forward" <<< "${out}" && [ "$(head_)" == ${C3} ]'

echo "--- build failure"
FAKE_BUILD_FAIL=osa_news_manager ${H} --rev ${C4} --targets news_manager > ${W}/out.log 2>&1; rc=$?
check "a failed build: rc 1, HEAD and binary unchanged" '[ ${rc} -eq 1 ] && [ "$(head_)" == ${C3} ] && [ "$(bin_ osa_news_manager)" == "fake osa_news_manager rev 3" ] && grep -q "production unchanged" ${W}/out.log'

echo "--- health failure -> rollback"
for mode in run fallback status; do
    git -C ${LIVE} reset -q --keep ${C3}; rm -f ${OSAvar}/osa_manager/*.fallback ${OSAetc}/osa_steps/hot_installed/*
    MS=$(md5sum < ${LIVE}/cpp/bin/osa_sip_manager); MN=$(md5sum < ${LIVE}/cpp/bin/osa_news_manager)
    : > ${CALLS}
    if [ ${mode} == run ]; then T=sip_manager; else T=sip_manager,news_manager; fi
    U=osa_news_manager; [ ${mode} == run ] && U=osa_sip_manager
    out=$(FAKE_BAD_UNIT=${U} FAKE_BAD=${mode} ${H} --rev ${C4} --targets ${T} 2>&1); rc=$?
    check "bad ${mode}: rc 1, ROLLED BACK with the reason" '[ ${rc} -eq 1 ] && grep -q "ROLLED BACK" <<< "${out}"' || echo "${out}"
    check "  HEAD back to c3, binaries restored" '[ "$(head_)" == ${C3} ] && [ "$(md5sum < ${LIVE}/cpp/bin/osa_sip_manager)" == "${MS}" ] && [ "$(md5sum < ${LIVE}/cpp/bin/osa_news_manager)" == "${MN}" ]'
    check "  the target restarted again on the old binary and healthy" '[ $(grep -c "osa_sip_manager start" ${CALLS}) -eq 2 ] && grep -q "rollback: sip_manager restarted on the old binary" <<< "${out}"'
    [ ${mode} != run ] && check "  two targets: news (the failing one) and the earlier sip_manager both restarted back" '[ $(grep -c "osa_news_manager start" ${CALLS}) -eq 2 ] && grep -q "rollback: news_manager restarted" <<< "${out}"'
done

echo "--- the trader rule while waiting: positions without exits -> no quiet moment -> rollback"
git -C ${LIVE} reset -q --keep ${C3}; rm -f ${OSAetc}/osa_steps/hot_installed/*
MT=$(md5sum < ${LIVE}/cpp/bin/osa_sip_trader_manager); OT=$(pid_ osa_trader_manager_paper)
echo 1 > ${FSTATE}/trader_paper.flip; : > ${CALLS}     # flat at the pre-check, 2 positions and no orders after
out=$(${HI} --health-wait 30 --run-wait 30 --idle-wait 2 --rev ${C4} --targets trader:paper 2>&1); rc=$?
check "rc 1, rolled back: not flat and the exits not working, the trader never stopped" '[ ${rc} -eq 1 ] && grep -q "no quiet moment .*not flat and the exits are not all working" <<< "${out}" && [ "$(head_)" == ${C3} ] && [ "$(md5sum < ${LIVE}/cpp/bin/osa_sip_trader_manager)" == "${MT}" ] && ! grep -q "trader_manager_paper stop" ${CALLS} && [ "$(pid_ osa_trader_manager_paper)" == "${OT}" ]' || echo "${out}"
rm -f ${FSTATE}/trader_paper.flip

echo "--- hold manager: waits for its own run"
echo 3 > ${FSTATE}/osa_hold_manager_tam.childbusy; : > ${CALLS}; OH=$(pid_ osa_hold_manager_tam)
out=$(${H} --rev ${C3} --targets hold:tam 2>&1); rc=$?
check "hold:tam: rc 0, nothing built (Python), new pid after its run ended" '[ ${rc} -eq 0 ] && ! grep -q cmake ${CALLS} && [ "$(pid_ osa_hold_manager_tam)" != "${OH}" ] && [ "$(cat ${FSTATE}/osa_hold_manager_tam.childbusy)" == 0 ] && grep -q "osa_hold_manager_tam stop --wait 30" ${CALLS}' || echo "${out}"
HOLD_BK=$(ls -d ${OSAetc}/osa_steps/backups/hot_* | tail -1)

echo "--- the one-line rollback (of a trader:virtual install of c4: a binary, HEAD and a manager)"
git -C ${LIVE} reset -q --keep ${C3}; rm -f ${OSAetc}/osa_steps/hot_installed/*
${H} --rev ${C4} --targets trader:virtual > ${W}/out.log 2>&1 || cat ${W}/out.log
HOLD_BK=$(ls -d ${OSAetc}/osa_steps/backups/hot_* | tail -1)
: > ${CALLS}; OH=$(pid_ osa_trader_manager_virtual)
out=$(${HI} --rollback ${HOLD_BK} --dry-run 2>&1); rc=$?
check "--rollback --dry-run: rc 0, changes nothing" '[ ${rc} -eq 0 ] && grep -q "would put back osa_sip_trader_manager" <<< "${out}" && [ "$(bin_ osa_sip_trader_manager)" == "fake osa_sip_trader_manager rev 4" ] && [ "$(head_)" == ${C4} ] && ! grep -q " start\| stop" ${CALLS}' || echo "${out}"
out=$(${HI} --health-wait 30 --idle-wait 60 --rollback ${HOLD_BK} 2>&1); rc=$?
check "--rollback: rc 0, the old binary back, trader:virtual restarted on it" '[ ${rc} -eq 0 ] && [ "$(bin_ osa_sip_trader_manager)" == "fake osa_sip_trader_manager rev 3" ] && [ "$(head_)" == ${C3} ] && [ "$(pid_ osa_trader_manager_virtual)" != "${OH}" ] && grep -q "rollback: trader:virtual restarted on the old binary (pid " <<< "${out}"' || echo "${out}"
out=$(OSA_STEPS_NOW="2026-11-12 09:27" ${HI} --rollback ${HOLD_BK} 2>&1); rc=$?
check "--rollback inside a no-switch window: refused" '[ ${rc} -eq 2 ] && grep -q "no-switch window" <<< "${out}"'

echo "--- code-only and per-run targets"
git -C ${LIVE} reset -q --keep ${C3}; : > ${CALLS}
out=$(${H} --rev ${C3} --targets none 2>&1); rc=$?
check "none: rc 0, nothing built or restarted" '[ ${rc} -eq 0 ] && ! grep -q "cmake\| start" ${CALLS}' || echo "${out}"
out=$(${H} --rev ${C3} --targets bin:osa_sip_run,core_engine:feed 2>&1); rc=$?
check "bin:osa_sip_run built + swapped, no restart; core_engine:feed (Python) restarted, nothing else built" '[ ${rc} -eq 0 ] && [ "$(bin_ osa_sip_run)" == "fake osa_sip_run rev 3" ] && [ $(grep -c "cmake build" ${CALLS}) -eq 1 ] && grep -q "engine_feed start" ${CALLS} && ! grep -q "osa_sip_manager start" ${CALLS}' || echo "${out}"
out=$(${HI} --targets-table 2>&1)
check "--targets-table: the managers and binaries" 'grep -q "trader:paper .*osa_sip_trader_manager .*osa_trader_manager.sh --mode paper (trader)" <<< "${out}" && grep -q "hold:fam  *binary -  *restart osa_hold_manager.sh --model fam" <<< "${out}" && grep -q "core_engine:main .*osa_core_eval" <<< "${out}"'

echo "--- as a queued step (automate/osa_scheduled_steps.sh, the Python runner)"
RUNNER="env OSA_PYTHON_HOME=${REPO}/python ${REPO}/automate/osa_scheduled_steps.sh"
if :; then
    cp ${REPO}/automate/osa_steps/*.sh ${W}/lib/
    git -C ${LIVE} reset -q --keep ${C2}; rm -f ${OSAetc}/osa_steps/hot_installed/*; : > ${CALLS}
    STEPS="env OSA_STEPS_LIBRARY=${W}/lib ${RUNNER}"
    OSA_STEPS_NOW="2026-11-12 09:00" ${STEPS} add --at "2026-11-12 09:30" --step hot_install --args "--rev ${C3} --targets sip_manager" > ${W}/out.log 2>&1; rc=$?
    check "add in a no-switch window: refused" '[ ${rc} -ne 0 ] && grep -qi "window" ${W}/out.log' || cat ${W}/out.log
    OSA_STEPS_NOW="2026-11-12 10:00" ${STEPS} add --at "2026-11-12 11:00" --step hot_install --args "--rev ${C3} --targets sip_manager --health-wait 30 --run-wait 30 --idle-wait 60" > ${W}/out.log 2>&1; rc=$?
    check "queued" '[ ${rc} -eq 0 ]' || cat ${W}/out.log
    OSA_STEPS_NOW="2026-11-12 11:00" ${STEPS} run > ${W}/out.log 2>&1
    SID=$(ls ${OSAetc}/osa_steps/results/*.summary.txt 2>/dev/null | tail -1)
    check "the runner ran it: done, HEAD c3, summary has the pids + md5s" '[ "$(head_)" == ${C3} ] && [ -n "${SID}" ] && grep -q "hot_install .*OK" ${SID} && grep -q "sip_manager: pid .* md5" ${SID}' || { cat ${W}/out.log; ls ${OSAetc}/osa_steps/results; cat ${OSAetc}/osa_steps/results/*.log | tail -20; }
fi

echo
echo "passed ${pass}, failed ${fail}"
[ ${fail} -eq 0 ]
