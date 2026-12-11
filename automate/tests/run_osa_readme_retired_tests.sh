#!/bin/bash
# run_osa_readme_retired_tests.sh (11/21/2026): automate/README.md has one row per file of automate/ (as osa_prod's
# automate/README.md), and the retired DEV copies stay gone with nothing left that builds or calls them:
#   the plan / snapshot wrappers (osa_manager_cpp_plan.sh, osa_sip_driver_snapshots.sh), the gxrepl extractor build
#   (cpp/gxrepl_build: osa_realtime_extractor.cpp, osa_realtime_check.cpp and their test / replay tools).
# Read only, offline.
#   automate/tests/run_osa_readme_retired_tests.sh

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$(cd "${HERE}/../.." && pwd)
pass=0; fail=0
ok()  { echo "ok   $1"; pass=$((pass+1)); }
bad() { echo "FAIL $1"; fail=$((fail+1)); }

R=${REPO}/automate/README.md
[ -s "${R}" ] && ok "automate/README.md is not empty" || bad "automate/README.md is not empty"
missing=""
for f in "${REPO}"/automate/*; do
    n=$(basename "${f}")
    [ "${n}" = README.md ] && continue
    [ "${n}" = __pycache__ ] && continue            # the Python caches a test run leaves (git-ignored)
    [ -d "${f}" ] && n="${n}/"
    grep -qF "| ${n} |" "${R}" || missing="${missing} ${n}"
done
[ -z "${missing}" ] && ok "a README row for every file and folder of automate/" || bad "no README row for:${missing}"
stale=""
for n in $(sed -n '/^## Files/,$ s/^| \([A-Za-z0-9_.]*[A-Za-z0-9_]\/\{0,1\}\) | .*/\1/p' "${R}"); do
    case "${n}" in File|Folder) continue ;; esac
    [ -e "${REPO}/automate/${n}" ] || stale="${stale} ${n}"
done
[ -z "${stale}" ] && ok "every README row names a file that exists" || bad "README rows without a file:${stale}"
grep -qF "| osa_broker_login.sh |" "${R}" && ok "the osa_broker_login.sh row (dev-brokers-oauth)" || bad "the osa_broker_login.sh row"

for n in automate/osa_manager_cpp_plan.sh automate/osa_sip_driver_snapshots.sh cpp/gxrepl_build \
         cpp/osa_ingest/osa_realtime_extractor.cpp cpp/osa_ingest/osa_realtime_check.cpp \
         cpp/osa_ingest/test_osa_realtime_extractor.sh cpp/osa_ingest/replay_realtime_day.py; do
    [ ! -e "${REPO}/${n}" ] && ok "retired: ${n}" || bad "retired: ${n} still there"
done
# nothing that builds or runs code still names them (the 3plibs vendor tree and the osa_prod copy are not DEV's)
refs=$(grep -rn -E 'osa_manager_cpp_plan\.sh|osa_sip_driver_snapshots\.sh|osa_realtime_extractor|osa_realtime_check|gxrepl_build|replay_realtime_day' \
       "${REPO}/automate" "${REPO}/cpp" "${REPO}/python" "${REPO}/bash" --include='*.sh' --include='*.py' \
       --include='*.cpp' --include='*.h' --include='CMakeLists.txt' --include='*.crontab' 2>/dev/null \
       | grep -v -e '/3plibs/' -e '/tests/run_osa_readme_retired_tests.sh:' -e 'osa_index_keys.h:')
[ -z "${refs}" ] && ok "no build file, script or code calls a retired file" || bad "still referenced: ${refs}"
# the copies that are still built and called stay (osa_ingest, osa_pattern_ingest, osa_learn_db, osa_learn_ingest)
for t in osa_ingest osa_pattern_ingest osa_learn_db osa_learn_ingest; do
    grep -q "add_executable(${t} " "${REPO}/cpp/CMakeLists.txt" && ok "still built: ${t}" || bad "still built: ${t}"
done

echo "== ${pass} passed, ${fail} failed"
[ ${fail} -eq 0 ]
