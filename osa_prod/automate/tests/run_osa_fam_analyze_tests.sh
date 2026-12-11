#!/bin/bash
# osa_fam_report analyze (cpp/osa_fam_report/fam_analyze.h: osa_public's standalone FAM analyzer osa_fam_analyzer.py in
# C++), fully offline on the recorded FAM reads of automate/tests/hold_features/fam (OSA_FAM_REPLAY /
# OSA_FAM_SOURCES_REPLAY: no network). Each case's files under <data>/fam (names, and contents with the run times as
# tokens), its log messages and exit code are compared with the recorded answer of osa_fam_analyzer.py
# (automate/tests/fam_analyze/<case>.ans): a fresh summary, a summary merged with an earlier run, --replace-summary,
# --include-etfs (SPY analyzed), --min-coverage / --no-split-calendar, -f and --watchlists, the usage errors, a run
# while another holds the lock.
#   automate/tests/run_osa_fam_analyze_tests.sh
#   OSA_FAM_ANALYZE_PY_DIR=<osa_public>/python/osa_fam automate/tests/run_osa_fam_analyze_tests.sh   live parity too
#        (the Python runs at the real time, so the C++ gets --now of the same minute; the recorded answers hold on
#         the fixtures' day only through the C++ --now)
#   OSA_FAM_ANALYZE_RECORD=1 OSA_FAM_ANALYZE_PY_DIR=... automate/tests/run_osa_fam_analyze_tests.sh   re-record
# Never touches ~/osa_data: OSA_DATA / OSAdata / HOME point at scratch roots.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$(cd "${HERE}/../.." && pwd)
BIN=${OSA_FAM_REPORT_BIN:-${REPO}/cpp/bin/osa_fam_report}
[ -x "${BIN}" ] || { echo "FAIL no ${BIN}: build cpp first (cmake --build cpp/build --target osa_fam_report)"; exit 1; }
FX=${HERE}/hold_features/fam
EXP=${HERE}/fam_analyze
PYDIR=${OSA_FAM_ANALYZE_PY_DIR:-}
RECORD=${OSA_FAM_ANALYZE_RECORD:-}
pass=0; fail=0
W=$(mktemp -d)
trap 'rm -rf "${W}"' EXIT
ok()  { echo "ok   $1"; pass=$((pass+1)); }
bad() { echo "FAIL $1"; fail=$((fail+1)); }
for v in $(env | sed -n 's/^\(OSA[A-Za-z0-9_]*\|FINVIZ_[A-Z0-9_]*\|OSAdata\)=.*/\1/p'); do unset "${v}"; done
export HOME=${W}/home TZ=America/New_York OSA_FAM_REPLAY=${FX} OSA_FAM_SOURCES_REPLAY=${FX}
mkdir -p "${HOME}" "${EXP}"
NOW="2026-11-20 13:00:00"
[ -n "${PYDIR}" ] && NOW=$(date '+%F %T')
N=0

# the answer of one run: exit code, the log messages (no times; the Python reader's data feeds line left out), every
# file under fam/ with its normalized contents' sha256 (run stamps and generated times as tokens)
answer() {   # ROOT RC LOG
  local D=$1 rc=$2 log=$3
  echo "rc ${rc}"
  sed -E -e 's/^[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9:]{8} //' -e "s#${D}#ROOT#g" -e 's/[0-9]{8}_[0-9]{6}/STAMP/g' "${log}" \
    | grep -v -E '\[ticker_reader\] data_feeds:|^Traceback |^ |^[A-Za-z.]+(Error|Exception): '
  [ -d "${D}/fam" ] || return 0
  ( cd "${D}/fam" && find . -type f ! -name '.osa_fam.lock' | LC_ALL=C sort | while read -r f; do
      h=$(sed -E -e 's/[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}(:[0-9]{2})?/GEN/g' -e 's/[0-9]{8}_[0-9]{6}/STAMP/g' "${f}" | sha256sum | cut -c1-16)
      echo "$(sed -E 's/[0-9]{8}_[0-9]{6}/STAMP/g' <<< "${f}") ${h}"
    done | LC_ALL=C sort )
}
# case NAME ROOT ARGS...: the C++ (and the Python with OSA_FAM_ANALYZE_PY_DIR) on twin roots
runcase() {
  local name=$1 root=$2; shift 2
  local C=${W}/c/${root} P=${W}/p/${root}
  mkdir -p "${C}" "${P}"
  [ -d "${W}/seed/${root}" ] && { cp -rn "${W}/seed/${root}/." "${C}/"; cp -rn "${W}/seed/${root}/." "${P}/"; }
  N=$((N + 1))                     # each run its own second (a run's files carry its stamp, as the Python's)
  local now=$(date -d "@$(( $(date -d "${NOW}" +%s) + N ))" '+%F %T')
  ( export OSA_DATA=${C} OSAdata=${C}; cd "${W}" && "${BIN}" analyze --now "${now}" --request-delay 0 "$@" ) > "${W}/c.log" 2>&1
  answer "${C}" $? "${W}/c.log" > "${W}/c.ans"
  if [ -n "${PYDIR}" ]; then
    ( export OSA_DATA=${P} OSAdata=${P} PYTHONDONTWRITEBYTECODE=1; cd "${W}" && python3 "${PYDIR}/osa_fam_analyzer.py" --request-delay 0 "$@" ) > "${W}/p.log" 2>&1
    answer "${P}" $? "${W}/p.log" > "${W}/p.ans"
    [ -n "${RECORD}" ] && cp "${W}/p.ans" "${EXP}/${name}.ans"
    if cmp -s "${W}/c.ans" "${W}/p.ans"; then ok "live parity: ${name}"; else bad "live parity: ${name}"; diff "${W}/p.ans" "${W}/c.ans" | head -8; fi
  fi
  if cmp -s "${W}/c.ans" "${EXP}/${name}.ans"; then ok "${name} = recorded"; else bad "${name} = recorded"; diff "${EXP}/${name}.ans" "${W}/c.ans" | head -8; fi
}
# the usage errors: exit code and the last line (argparse's or cli.main's message)
usecase() {
  local name=$1; shift
  ( export OSA_DATA=${W}/u OSAdata=${W}/u; cd "${W}" && "${BIN}" analyze "$@" ) > /dev/null 2> "${W}/c.err"
  printf 'rc %s\n%s\n' $? "$(tail -1 "${W}/c.err")" > "${W}/c.ans"
  if [ -n "${PYDIR}" ]; then
    ( export OSA_DATA=${W}/u OSAdata=${W}/u PYTHONDONTWRITEBYTECODE=1; cd "${W}" && python3 "${PYDIR}/osa_fam_analyzer.py" "$@" ) > /dev/null 2> "${W}/p.err"
    printf 'rc %s\n%s\n' $? "$(tail -1 "${W}/p.err")" > "${W}/p.ans"
    [ -n "${RECORD}" ] && cp "${W}/p.ans" "${EXP}/${name}.ans"
    if cmp -s "${W}/c.ans" "${W}/p.ans"; then ok "live parity: ${name}"; else bad "live parity: ${name}"; diff "${W}/p.ans" "${W}/c.ans"; fi
  fi
  if cmp -s "${W}/c.ans" "${EXP}/${name}.ans"; then ok "${name} = recorded"; else bad "${name} = recorded"; diff "${EXP}/${name}.ans" "${W}/c.ans"; fi
}

# a fresh summary, then a second run merged into it, then --replace-summary
runcase first r1 ACB STRONG WEAK
runcase merged r1 PARTIAL TOXIC SPY
runcase replace r1 --replace-summary STRONG
# ETFs analyzed; the coverage and split calendar options
runcase include_etfs r2 --include-etfs SPY ACB
runcase coverage_no_calendar r3 --min-coverage 0.2 --no-split-calendar ACB PARTIAL WEAK
# a ticker file and the watch lists (an archive folder and a # PROC:NO file skipped, a bad word warned)
mkdir -p ${W}/seed/r4/profiles/u1/watchlists/archive ${W}/seed/r4/profiles/u2/watchlists
printf 'STRONG, weak\n# a comment\nnot-a-ticker!\n' > ${W}/seed/r4/profiles/u1/watchlists/main.txt
printf 'TOXIC\n' > ${W}/seed/r4/profiles/u1/watchlists/archive/old.txt
printf '# PROC:NO\nACB\n' > ${W}/seed/r4/profiles/u2/watchlists/skip.txt
printf 'PARTIAL # the file\n' > ${W}/list.txt
runcase files_watchlists r4 -f list.txt --watchlists
# every ticker failed (no recorded reads): exit 1; only funds: exit 0, no summary
runcase all_failed r5 NOREADS
runcase only_funds r6 SPY
# the usage errors
usecase usage_no_tickers
usecase usage_bad_ticker 'BAD!'
usecase usage_bad_delay --request-delay -1 ACB
usecase usage_bad_level --log-level LOUD ACB
usecase usage_bad_int --retries x ACB
usecase usage_missing_file -f missing.txt
usecase usage_unknown --bogus ACB
v=$("${BIN}" analyze --version); [ "${v}" == "osa_fam_analyzer.py 1.0.0" ] && ok "--version" || bad "--version: ${v}"
# another run holds the lock: exit 3, nothing written
mkdir -p ${W}/busy/fam
( flock -n 9 || exit 1; OSA_DATA=${W}/busy OSAdata=${W}/busy "${BIN}" analyze --now "${NOW}" ACB > ${W}/busy.log 2>&1; echo $? > ${W}/busy.rc ) 9> ${W}/busy/fam/.osa_fam.lock
[ "$(cat ${W}/busy.rc)" == "3" ] && grep -q 'another FAM run is in progress' ${W}/busy.log && [ ! -d ${W}/busy/fam/ACB ] && ok "busy: exit 3, nothing written" || bad "busy: rc $(cat ${W}/busy.rc)"
# the existing reports command still answers its usage
"${BIN}" > /dev/null 2>&1; [ $? -eq 64 ] && ok "no command: exit 64" || bad "no command"

echo "fam analyze tests: ${pass} passed, ${fail} failed"
[ ${fail} -eq 0 ]
