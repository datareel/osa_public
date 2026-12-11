#!/bin/bash
# The China timing core in the C++ trader (cpp/osa_trader/trader_cycle.inc china_plan, china_timing.h) and the quota
# key rename (personal_quota*, DEV's spelling; osa_ctl settings-migrate). Offline, no network, no DEV Python:
#   1. osa_ctl settings-migrate on scratch settings files: --dry-run writes nothing, --run renames only the old top level
#      quota keys in the file's own text (order, layout, values, a string value with the old name untouched), keeps
#      FILE.bak_before_settings_migrate, a second run has nothing to do, a file with both names and a bad option are
#      refused; settings-check knows the new keys and fails the old ones.
#   2. the china_timing replay summaries recorded from osa_public's Python trader (automate/tests/china_timing/<DAY>.py.json,
#      python -m osa_sip.validate_cpp replay through run_osa_trader_core_replay.sh): each is a china_timing day with the
#      core's plan, refusals and trades. With --work DAY WORK (a work folder the gate made for DAY: its frozen inputs and
#      bar recording) the C++ replay runs again on those inputs and must equal the recorded Python summary - the trades,
#      totals, refusals (the core's own step 3 lines), unfilled, missing, cycles. No DEV Python needed.
#
#   automate/tests/run_osa_china_timing_tests.sh [--work DAY WORK ...]
#   OSA_CORE_PY_DIR=~/git/osa_public/python/osa_sip automate/tests/run_osa_china_timing_tests.sh --live DAY [WORK]
#        also (opt-in) the full gate: automate/tests/run_osa_trader_core_replay.sh china_timing DAY [WORK] (both sides
#        from a frozen copy of OSA_REPLAY_DATA, default ~/osa_data; the Python bars recording needs light network once
#        per WORK); its Python summary is kept as WORK/py.json (copy it to china_timing/DAY.py.json to record a day)
#
# Needs cpp/bin/osa_ctl and cpp/bin/osa_trader (cmake --build cpp/build --target osa_ctl osa_trader).

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$(cd "${HERE}/../.." && pwd)
CTL=${REPO}/cpp/bin/osa_ctl
TRADER=${REPO}/cpp/bin/osa_trader
FIX=${HERE}/china_timing
for b in "${CTL}" "${TRADER}"; do
  [ -x "${b}" ] || { echo "FAIL no ${b}: build cpp first (cmake --build cpp/build --target osa_ctl osa_trader)"; exit 1; }
done
W=$(mktemp -d)
trap 'rm -rf -- "${W:?}"' EXIT
export OSAdata=${W}/osa_data OSA_DATA=${W}/osa_data      # never the live data
mkdir -p "${OSA_DATA}"
pass=0; fail=0
ok() { echo "ok   $1"; pass=$((pass+1)); }
no() { echo "FAIL $1"; [ -n "$2" ] && echo "$2" | head -8 | cut -c1-300; fail=$((fail+1)); }
chk() { if eval "$2"; then ok "$1"; else no "$1" "$3"; fi; }

# ---- 1. settings-migrate / settings-check
OLD=$(printf '%s' doug; printf '%s' g_quota)          # the old key prefix
S=${W}/trade_settings_paper.json
cat > "${S}" <<EOF
{
 "allow_short": false,
 "${OLD}": true,
 "${OLD}_entry_pad_pct": 0.3,
 "${OLD}_force_until": "15:45",
 "${OLD}_max_open": 3,
 "${OLD}_pre_max": 10,
 "${OLD}_regular_target": 25,
 "${OLD}_schedule": {
  "10:00": 2,
  "15:30": 25
 },
 "${OLD}_forced_time_stop_min" :   0,
 "max_daily_loss": 100.0,
 "_note": "kept: ${OLD}_max_open: in a string"
}
EOF
cp "${S}" "${W}/orig.json"
sed -e "s/\"${OLD}\(_[a-z_]*\)\?\"\( *:\)/\"personal_quota\1\"\2/" "${W}/orig.json" > "${W}/want.json"
out=$("${CTL}" settings-migrate "${S}" --dry-run); rc=$?
chk "migrate --dry-run: exit 0, 8 renames listed" '[ ${rc} = 0 ] && [ "$(echo "${out}" | grep -c "^WOULD")" = 8 ]' "${out}"
chk "migrate --dry-run: the file is unchanged, no backup" 'cmp -s "${S}" "${W}/orig.json" && [ ! -e "${S}.bak_before_settings_migrate" ]'
chmod 640 "${S}"
out=$("${CTL}" settings-migrate "${S}" --run); rc=$?
chk "migrate --run: exit 0, 8 renames" '[ ${rc} = 0 ] && [ "$(echo "${out}" | grep -c "^RENAME")" = 8 ]' "${out}"
chk "migrate --run: only the top level keys renamed, layout and the string value kept" 'cmp -s "${S}" "${W}/want.json"' "$(diff "${W}/want.json" "${S}")"
chk "migrate --run: the old file kept as .bak_before_settings_migrate" 'cmp -s "${S}.bak_before_settings_migrate" "${W}/orig.json"'
chk "migrate --run: the file mode kept" '[ "$(stat -c %a "${S}")" = 640 ]'
chk "migrate --run: no temp file left" '[ ! -e "${S}.settings_migrate.tmp" ]'
out=$("${CTL}" settings-migrate "${S}" --run); rc=$?
chk "migrate again: nothing to do" '[ ${rc} = 0 ] && echo "${out}" | grep -q "nothing to do" && cmp -s "${S}" "${W}/want.json"' "${out}"
out=$("${CTL}" settings-check "${S}" personal_quota=true personal_quota_max_open=3)
chk "settings-check: the new keys are in the catalog" '! echo "${out}" | grep -q "^FAIL" && echo "${out}" | grep -q "all in the settings catalog"' "${out}"
out=$("${CTL}" settings-check "${W}/orig.json")
chk "settings-check: the old keys are unknown" 'echo "${out}" | grep -q "^FAIL.unknown key(s): ${OLD}"' "${out}"
B=${W}/both.json
printf '{"%s": true, "personal_quota": false}\n' "${OLD}" > "${B}"; cp "${B}" "${W}/both.orig"
out=$("${CTL}" settings-migrate "${B}" --run); rc=$?
chk "migrate: a file with both names is refused, unchanged" '[ ${rc} = 1 ] && cmp -s "${B}" "${W}/both.orig" && [ ! -e "${B}.bak_before_settings_migrate" ]' "${out}"
printf '{"%s": true\n' "${OLD}" > "${W}/bad.json"
"${CTL}" settings-migrate "${W}/bad.json" --run > /dev/null; rc=$?
chk "migrate: not JSON is refused" '[ ${rc} = 1 ]'
"${CTL}" settings-migrate "${S}" > /dev/null 2>&1; rc=$?
chk "migrate: no --dry-run / --run is a usage error (64)" '[ ${rc} = 64 ]'
"${CTL}" settings-migrate "${S}" --now > /dev/null 2>&1; rc=$?
chk "migrate: a bad option is a usage error (64)" '[ ${rc} = 64 ]'
chk "no old quota spelling left in the C++ trader settings" '! grep -q "\"${OLD}" "${REPO}/cpp/osa_trader/settings_defaults.h"'

# ---- 2. the recorded china_timing replays
summary() { python3 -c 'import json,sys; a=json.load(open(sys.argv[1])); t=a.get("total") or {}; print("%s trades, net %s, %d refused tickers, %s cycles" % (t.get("Trades"), t.get("Net"), len(a.get("refused") or {}), a.get("cycles")))' "$1"; }
n=0
for f in "${FIX}"/20*.py.json; do
  [ -e "${f}" ] || continue
  n=$((n+1))
  chk "recorded $(basename "${f}"): a china_timing replay summary ($(summary "${f}"))" \
      'python3 -c "import json,sys; a=json.load(open(sys.argv[1])); sys.exit(0 if a.get(\"ok\") and a.get(\"cycles\") else 1)" "${f}"'
done
chk "recorded china_timing days: at least one" '[ ${n} -gt 0 ]'
compare() {         # DAY PYJSON CJSON
  if python3 -c 'import json,sys; sys.exit(0 if json.load(open(sys.argv[1])) == json.load(open(sys.argv[2])) else 1)' "$2" "$3"; then
    ok "replay $1: the C++ equals the recorded Python ($(summary "$3"))"
  else
    no "replay $1: differs from the recorded Python" "$(python3 -c '
import json, sys
a, b = (json.load(open(p)) for p in sys.argv[1:3])
for k in sorted(set(a) | set(b)):
    if a.get(k) != b.get(k): print(k, "python", json.dumps(a.get(k))[:200], "c++", json.dumps(b.get(k))[:200])' "$2" "$3")"
  fi
}
args=("$@")
i=0
while [ ${i} -lt ${#args[@]} ]; do
  if [ "${args[$i]}" == "--work" ]; then
    day=${args[$((i+1))]}; WK=${args[$((i+2))]}; i=$((i+3))
    f=${FIX}/${day}.py.json
    [ -e "${f}" ] || { no "replay ${day}: no recorded summary ${f}"; continue; }
    [ -d "${WK}/main" ] && [ -s "${WK}/rec/bars_replay.jsonl" ] || { no "replay ${day}: ${WK} is not a gate work folder (main/, rec/)"; continue; }
    [ -d "${WK}/tox_flags.orig" ] && rm -rf "${WK}/main/db/news/tox_flags" && cp -a --reflink=auto "${WK}/tox_flags.orig" "${WK}/main/db/news/tox_flags"
    (cd / && env -u OSA_CORE_MAIN_DATA OSA_DATA="${WK}/main" OSAdata="${WK}/main" OSA_CORE=china_timing OSA_REPO="${REPO}" TZ=America/New_York \
       timeout 3600 "${TRADER}" replay --mode dry_run --day "${day}" --inputs "${WK}/rec" --out "${W}/c_${day}.json" > "${W}/c_${day}.log" 2>&1)
    if [ -s "${W}/c_${day}.json" ]; then compare "${day}" "${f}" "${W}/c_${day}.json"; else no "replay ${day}: the C++ replay wrote nothing" "$(tail -5 "${W}/c_${day}.log")"; fi
  elif [ "${args[$i]}" == "--live" ]; then
    day=${args[$((i+1))]}; WK=${args[$((i+2))]}; i=$((i+3))
    [ -n "${day}" ] || { echo "usage: $0 --live DAY [WORK]"; exit 64; }
    if out=$("${HERE}/run_osa_trader_core_replay.sh" china_timing "${day}" ${WK:+"${WK}"}); then ok "live gate ${day}: ${out}"; else no "live gate ${day}" "${out}"; fi
  else
    echo "usage: $0 [--work DAY WORK ...] [--live DAY [WORK]]"; exit 64
  fi
done
# the core the quota acts in (personal_quota.h quota_core): the env, else flags/quota_core, else "personal"
QB=${REPO}/cpp/bin/osa_quota_core_test
QD=${W}/qdata; mkdir -p ${QD}/flags
unset OSA_CORE_MAIN_DATA
chk "quota core: none set is personal" '[ "$(env -u OSA_QUOTA_CORE OSA_DATA=${QD} ${QB})" = "personal" ]'
printf '# the personal core here\nowner_core  # its name\n' > ${QD}/flags/quota_core
chk "quota core: flags/quota_core names it" '[ "$(env -u OSA_QUOTA_CORE OSA_DATA=${QD} ${QB})" = "owner_core" ]'
chk "quota core: OSA_QUOTA_CORE wins over the flag" '[ "$(OSA_QUOTA_CORE=other OSA_DATA=${QD} ${QB})" = "other" ]'
chk "quota active: that core in virtual" '[ "$(env -u OSA_QUOTA_CORE OSA_DATA=${QD} OSA_CORE=owner_core ${QB} virtual)" = "owner_core active" ]'
chk "quota off: that core in paper" '[ "$(env -u OSA_QUOTA_CORE OSA_DATA=${QD} OSA_CORE=owner_core ${QB} paper)" = "owner_core off" ]'
chk "quota off: another core" '[ "$(env -u OSA_QUOTA_CORE OSA_DATA=${QD} OSA_CORE=news_trader ${QB} virtual)" = "owner_core off" ]'
# a dev core's environment (cores.h core_env): OSA_DATA is the core's own root, OSA_CORE_MAIN_DATA the main root whose
# flags/quota_core the journal and cron read (review 11/20: the trader read the core's root and fell back to personal)
mkdir -p ${QD}/cores/owner_core/flags
chk "quota core: a dev core reads the main root's flag" '[ "$(env -u OSA_QUOTA_CORE OSA_CORE_MAIN_DATA=${QD} OSA_DATA=${QD}/cores/owner_core OSAdata=${QD}/cores/owner_core OSA_CORE=owner_core ${QB} virtual)" = "owner_core active" ]'
echo other_core > ${QD}/cores/owner_core/flags/quota_core
chk "quota core: the core root's own flag is not read" '[ "$(env -u OSA_QUOTA_CORE OSA_CORE_MAIN_DATA=${QD} OSA_DATA=${QD}/cores/owner_core ${QB})" = "owner_core" ]'
chk "quota core: OSAdata when OSA_DATA is unset" '[ "$(env -u OSA_QUOTA_CORE -u OSA_CORE_MAIN_DATA -u OSA_DATA OSAdata=${QD} ${QB})" = "owner_core" ]'

echo "china timing + quota names: ${pass} ok, ${fail} failed"
[ ${fail} = 0 ]
