#!/bin/bash
# The TAM / FAM dev cores and wrappers (osa_prod's osa_hold_core.sh and the --core runs), with a fake python (no data
# feed, no upload): init / list / compare / remove / promote, the dev core's root, params and bars, the main core's
# --record-bars, and the manager's config / schedule commands. Everything in a temporary OSAdata (production's main root)
# and OSA_DEV_DATA (DEV's data root: since 12/04/2026 the dev hold cores, their params and the cores list are there, and
# nothing is written under the main root).
#   automate/tests/run_osa_hold_core_tests.sh

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

HERE=$(cd "$(dirname "$0")/../.." && pwd)
T=$(mktemp -d); trap 'rm -rf "${T}"' EXIT
PASS=0; FAIL=0
ok()  { PASS=$((PASS + 1)); echo "ok   - $1"; }
bad() { FAIL=$((FAIL + 1)); echo "FAIL - $1"; }
unset OSAvar OSAetc OSAlogs OSAproc OSAscreeners OSAprofiles OSAall_stocks OSAtam_work OSAdb OSA_HOLD_PARAMS \
      OSA_CORE_MAIN_DATA OSA_FLAGS_DIR OSA_HOLD_MANAGER_CONFIG
export OSAdata=${T}/osa_data OSA_DATA=${T}/osa_data OSA_REPO=${HERE} OSA_PUBLIC_REPO=${HERE} OSA_UPLOAD=0
export OSA_DEV_DATA=${T}/osa_public_data
DEV=${OSA_DEV_DATA}
mkdir -p ${OSAdata}/profiles/openstock/watchlists ${OSAdata}/var/stock_market_data ${OSAdata}/screeners/tam/reports \
         ${OSAdata}/all_stocks ${OSAdata}/logs
echo AAPL > ${OSAdata}/profiles/openstock/watchlists/tech.txt
echo '{"active": {}, "closed": []}' > ${OSAdata}/screeners/tam/reports/tam_plans.json
# the fake python: its arguments, OSA_HOLD_PARAMS and OSA_DATA, one line per call
cat > ${T}/py <<'P'
#!/bin/bash
echo "ARGS $* | PARAMS ${OSA_HOLD_PARAMS:-} | DATA ${OSA_DATA}" >> "${FAKE_CALLS}"
exit 0
P
chmod +x ${T}/py
export OSA_PYTHON=${T}/py FAKE_CALLS=${T}/calls
CORE=${HERE}/automate/osa_hold_core.sh
# the main core's fresh bars of the slot (its runs keep them for the dev cores)
mkdir -p ${OSAdata}/var/osa_hold/tam
echo '{"1d": {}, "60m": {}}' > ${OSAdata}/var/osa_hold/tam/bars_latest.json
# production's main root has the standard tree every script's set_vars.sh makes (bash/env/make_osa_dirs.sh); its state
# before: the dev cores' steps never change it (the main core's own runs below do write it)
( source ${HERE}/bash/env/set_vars.sh > /dev/null )
main_state() { (cd ${OSAdata} && find . -path ./logs -prune -o \( -type f -o -type l \) -print0 | sort -z | xargs -0 -r md5sum 2>/dev/null; find . -path ./logs -prune -o -print | sort); }
BEFORE=$(main_state)

# 1. init: the root, the links to main's data, the params from the example, the manager's cores list
out=$(${CORE} init tam dev1 --copy-books 2>&1)
R=${DEV}/cores/hold/tam/dev1
[ -L ${R}/var/stock_market_data ] && [ -L ${R}/profiles/openstock/watchlists ] && ok "init: read-only links to main's data" || bad "init links: ${out}"
cmp -s ${DEV}/var/osa_hold/tam/dev1/params.json ${HERE}/python/osa_hold/params_tam.example.json && ok "init: params from the example" || bad "init params"
[ -f ${R}/screeners/tam/reports/tam_plans.json ] && ok "init --copy-books: main's plan book copied" || bad "no plan book copy"
[ "$(jq -c .cores ${DEV}/etc/osa_hold_manager/tam.json)" == '["main","dev1"]' ] && ok "init: on DEV's cores list" || bad "cores: $(cat ${DEV}/etc/osa_hold_manager/tam.json)"
${CORE} list tam | grep -q "dev1: root ${R}, params ${DEV}/var/osa_hold/tam/dev1/params.json" && ok "list" || bad "list: $(${CORE} list tam)"
${CORE} init tam main > /dev/null 2>&1; [ $? -eq 64 ] && ok "main is not a dev core name" || bad "init main allowed"

# 2. the dev core's run: its root, its params, main's fresh bars, no detailed reports
rm -f ${FAKE_CALLS}
${HERE}/automate/run_osa_tam_model.sh --follow --core dev1 > ${T}/run.out 2>&1
rc=$?
L=$(head -1 ${FAKE_CALLS})
[ ${rc} -eq 0 ] && [[ "${L}" == *"--data-dir ${R} --bars-file ${OSAdata}/var/osa_hold/tam/bars_latest.json --bars-fallback --follow"* ]] && ok "dev core follow: its root, main's bars" || bad "dev core follow rc=${rc}: ${L} $(cat ${T}/run.out)"
[[ "${L}" == *"PARAMS ${DEV}/var/osa_hold/tam/dev1/params.json"* ]] && [[ "${L}" == *"DATA ${R}"* ]] && ok "dev core: its params file and OSA_DATA" || bad "dev core env: ${L}"
touch -d '7 hours ago' ${OSAdata}/var/osa_hold/tam/bars_latest.json
rm -f ${FAKE_CALLS}; ${HERE}/automate/run_osa_tam_model.sh --follow --core dev1 > /dev/null 2>&1
! grep -q -- --bars-file ${FAKE_CALLS} && ok "dev core: stale bars (6 h+) are not used" || bad "stale bars used: $(cat ${FAKE_CALLS})"
rm -f ${FAKE_CALLS}; ${HERE}/automate/run_osa_tam_model.sh --core dev1 > ${T}/full.out 2>&1
[ "$(grep -c ARGS ${FAKE_CALLS})" == 2 ] && grep -q "Another TAM detailed analysis is active, skipped" ${T}/full.out && [ ! -f ${R}/all_stocks/osa_tam_last_update.txt ] \
    && ok "dev core full run: swing + follow, no detailed reports" || bad "dev core full: $(cat ${FAKE_CALLS}) $(tail -5 ${T}/full.out)"
${HERE}/automate/run_osa_tam_model.sh --core nope > /dev/null 2>&1; [ $? -eq 64 ] && ok "an unknown core exits 64" || bad "unknown core"

[ "$(main_state)" == "${BEFORE}" ] && ok "dev core steps: production's main root unchanged" || bad "the main root changed: $(diff <(echo "${BEFORE}") <(main_state) | head -5 | tr "\n" " ")"

# 3. the main core: keeps its bars for the dev cores, the reports' follow without
rm -f ${FAKE_CALLS}; ${HERE}/automate/run_osa_tam_model.sh --follow > /dev/null 2>&1
grep -q -- "--data-dir ${OSAdata} --record-bars ${OSAdata}/var/osa_hold/tam/bars_latest.json --follow" ${FAKE_CALLS} && ! grep -q "PARAMS /" ${FAKE_CALLS} \
    && ok "main follow: --record-bars, the main params" || bad "main follow: $(cat ${FAKE_CALLS})"

# 4. FAM: the same core handling in osa_fam_long_holds.sh
${CORE} init fam dev2 > /dev/null 2>&1
rm -f ${FAKE_CALLS}; ${HERE}/automate/run_osa_fam_model.sh --core dev2 > ${T}/fam.out 2>&1
L=$(head -1 ${FAKE_CALLS})
[[ "${L}" == *"--data-dir ${DEV}/cores/hold/fam/dev2"* ]] && [[ "${L}" == *"PARAMS ${DEV}/var/osa_hold/fam/dev2/params.json"* ]] \
    && [ ! -f ${DEV}/cores/hold/fam/dev2/all_stocks/osa_fam_last_update.txt ] && ok "fam dev core: root, params, no update time" || bad "fam dev core: ${L} $(tail -3 ${T}/fam.out)"
rm -f ${FAKE_CALLS}; ${HERE}/automate/run_osa_fam_model.sh --follow > /dev/null 2>&1
grep -q -- "--record-bars ${OSAdata}/var/osa_hold/fam/bars_latest.json --follow" ${FAKE_CALLS} && ok "fam main: --record-bars" || bad "fam main: $(cat ${FAKE_CALLS})"

# 5. compare, promote, remove
echo '{"params": {"sell1_atr": 2.5}}' > ${DEV}/var/osa_hold/tam/dev1/params.json
${CORE} compare tam dev1 | grep -q "sell1_atr: 2.0 -> 2.5" && ok "compare: the params that differ" || bad "compare: $(${CORE} compare tam dev1)"
${CORE} promote tam dev1 --force > /dev/null && cmp -s ${DEV}/var/osa_hold/tam/main/params.json ${DEV}/var/osa_hold/tam/dev1/params.json \
    && [ ! -e ${OSAdata}/var/osa_hold/tam/main/params.json ] && ok "promote --force: DEV's main params (production's untouched)" || bad "promote"
${CORE} remove tam dev1 > /dev/null && [ "$(jq -c .cores ${DEV}/etc/osa_hold_manager/tam.json)" == '["main"]' ] && [ -d ${R} ] \
    && ok "remove: off the list, root kept" || bad "remove"

# 6. the manager's read-only commands
OSA_PYTHON=python3 ${HERE}/automate/osa_hold_manager.sh --model tam config > ${T}/cfg.out 2>&1
[ "$(jq -c .full ${T}/cfg.out 2> /dev/null)" == '["03:00","20:30"]' ] && ok "manager config: the TAM schedule" || bad "manager config: $(head -5 ${T}/cfg.out)"
OSA_PYTHON=python3 ${HERE}/automate/osa_hold_manager.sh --model fam schedule > ${T}/sched.out 2>&1
grep -q "21:30 full" ${T}/sched.out && grep -q "16:20 follow\|13:20 follow" ${T}/sched.out && ok "manager schedule: FAM slots" || bad "schedule: $(cat ${T}/sched.out)"
OSA_PYTHON=python3 ${HERE}/automate/osa_hold_manager.sh --model tam status > /dev/null 2>&1; [ $? -eq 3 ] && ok "manager status: not running = 3" || bad "status rc"

echo "${PASS} passed, ${FAIL} failed"
[ ${FAIL} -eq 0 ]
