#!/bin/bash
# The news layers' C++ selftests (cpp/bin/osa_news_items_selftest, osa_news_apis_selftest, osa_news_stream_selftest:
# osa_public's drivers, built by cpp/CMakeLists.txt) on recorded requests and answers, fully offline: every answer
# byte for byte as osa_prod's build gave it while osa_public's Python parity suites (python/osa_news/tests/
# test_manager_cpp_items.py, _apis.py, _stream.py) passed against it (11/20; the Yahoo slot's title took osa_public's
# wording "no yfinance news" on 11/23, so no difference is left).
#   items  one session of JSON lines (make_item, merge, store_add, stats, subjects, the text helpers, ...)
#   apis   fetch / parse_feed / available / names: recorded HTTP bodies and fake keys (no network)
#   stream replay (fake clock and connections) and parse; the live WebSocket cases need osa_public's local test
#          servers: OSA_NEWS_PY_DIR=<osa_public>/python/osa_news runs those suites against these binaries too
#          (osa_public's test_manager_cpp_items / _apis / _stream, read from a scratch copy of its python/ tree)
# Fixtures: automate/tests/news_selftests (@FX@ = its fixtures folder, @T<n>...@ = a fresh scratch folder each).
#   automate/tests/run_osa_news_selftests.sh
#   OSA_NEWS_PY_DIR=~/git/osa_public/python/osa_news automate/tests/run_osa_news_selftests.sh     live parity too
# Never touches ~/osa_data: every data folder is a scratch folder; OSA_DATA / OSAdata point at scratch.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$(cd "${HERE}/../.." && pwd)
BIN=${OSA_NEWS_SELFTEST_BIN_DIR:-${REPO}/cpp/bin}
FXROOT=${HERE}/news_selftests
for t in items apis stream; do
  [ -x "${BIN}/osa_news_${t}_selftest" ] || { echo "FAIL no ${BIN}/osa_news_${t}_selftest: build cpp first (cmake --build cpp/build --target osa_news_${t}_selftest)"; exit 1; }
done
pass=0; fail=0
W=$(mktemp -d)
trap 'rm -rf "${W}"' EXIT
ok()  { echo "ok   $1"; pass=$((pass+1)); }
bad() { echo "FAIL $1"; fail=$((fail+1)); }
export HOME=${W}/home OSA_DATA=${W}/osa_data OSAdata=${W}/osa_data
mkdir -p "${HOME}" "${OSA_DATA}"

# the scratch folders of the recorded temp folders: @T<n>d@ = tempfile + news/ (fakes.temp_data), @T<n>subj@ =
# test_subjects' folder (the SEC tickers and a SIP candidates table)
make_dirs() {
  local f tok n kind D
  for tok in $(grep -oh '@T[0-9]*[a-z]*@' "$@" 2>/dev/null | sort -u); do
    n=${tok//[^0-9]/}; kind=${tok#@T${n}}; kind=${kind%@}; D=${W}/t${n}
    [ -d "${D}" ] && continue
    mkdir -p "${D}"
    if [ "${kind}" == "subj" ]; then
      mkdir -p "${D}/db/news/sec" "${D}/screeners/sip/reports"
      cp "${FXROOT}/fixtures/sec_tickers.json" "${D}/db/news/sec/company_tickers.json"
      printf 'Ticker,Company,Close\nGOOG,"Alphabet Inc. Class C",100\nAST,"AST SpaceMobile, Inc.",5\nC,Citigroup Inc,50\nXX,"",1\n' > "${D}/screeners/sip/reports/sip_candidates.csv"
    else
      mkdir -p "${D}/news"
    fi
  done
}
subst() { sed -e "s#@FX@#${FXROOT}/fixtures#g" -e "s#@T\([0-9]*\)[a-z]*@#${W}/t\1#g" "$1"; }
unsubst() { sed -e "s#${FXROOT}/fixtures#@FX@#g" "$1"; }

# ---- items: one session, every answer line equal
make_dirs "${FXROOT}/items/requests.jsonl"
subst "${FXROOT}/items/requests.jsonl" | env TZ=America/New_York "${BIN}/osa_news_items_selftest" > "${W}/items.out" 2> "${W}/items.err"
# the answers name the scratch folders: back to their tokens (the n-th folder's token)
cp "${W}/items.out" "${W}/items.cmp"
for tok in $(grep -oh '@T[0-9]*[a-z]*@' "${FXROOT}/items/answers.jsonl" | sort -u); do
  n=${tok//[^0-9]/}; sed -i "s#${W}/t${n}\([/\"]\)#${tok}\1#g" "${W}/items.cmp"
done
sed -i "s#${FXROOT}/fixtures#@FX@#g" "${W}/items.cmp"
total=$(wc -l < "${FXROOT}/items/answers.jsonl")
if cmp -s "${W}/items.cmp" "${FXROOT}/items/answers.jsonl"; then ok "items: ${total} answers equal"
else
  bad "items: $(diff "${FXROOT}/items/answers.jsonl" "${W}/items.cmp" | grep -c '^>') of ${total} answers differ"
  diff "${FXROOT}/items/answers.jsonl" "${W}/items.cmp" | head -4 | cut -c1-300
fi

# ---- apis and stream: one recorded invocation per case (args, the test's fake keys, stdin, stdout, exit code)
for kind in apis stream; do
  n_ok=0; n_bad=0
  for a in "${FXROOT}/${kind}"/*.args; do
    c=${a%.args}; id=$(basename "${c}")
    make_dirs "${c}.args" "${c}.in" "${c}.ans"
    mapfile -t args < <(subst "${c}.args")
    mapfile -t envs < <(cat "${c}.env")
    subst "${c}.in" | env -i PATH="${PATH}" HOME="${HOME}" "${envs[@]}" "${BIN}/osa_news_${kind}_selftest" "${args[@]}" > "${W}/case.out" 2> /dev/null
    rc=$?
    for tok in $(grep -oh '@T[0-9]*[a-z]*@' "${c}.ans" | sort -u); do
      n=${tok//[^0-9]/}; sed -i "s#${W}/t${n}\([/\"]\)#${tok}\1#g" "${W}/case.out"
    done
    sed -i "s#${FXROOT}/fixtures#@FX@#g" "${W}/case.out"
    if cmp -s "${W}/case.out" "${c}.ans" && [ "${rc}" == "$(cat "${c}.rc")" ]; then n_ok=$((n_ok+1))
    else n_bad=$((n_bad+1)); echo "     ${kind} ${id} (${args[0]}): differs (rc ${rc})"; diff "${c}.ans" "${W}/case.out" | head -3 | cut -c1-240; fi
  done
  if [ ${n_bad} -eq 0 ]; then ok "${kind}: ${n_ok} recorded cases equal"; else bad "${kind}: ${n_bad} of $((n_ok+n_bad)) cases differ"; fi
done

# the API names in the manager's order, and the Yahoo slot stays disabled (osa_prod: no yfinance news)
names=$("${BIN}/osa_news_apis_selftest" names | tr '\n' ' ')
case " ${names}" in *" yahoo "*) ok "names: the yahoo slot is listed (${names% })";; *) bad "names: ${names}";; esac
y=$(echo '{"api": "yahoo", "data": "'"${W}/ydata"'"}' | "${BIN}/osa_news_apis_selftest" available)
grep -q '"implemented":false' <<< "${y}" && ok "yahoo: not implemented (disabled slot)" || bad "yahoo available: ${y}"

# ---- the opt-in live parity: osa_public's Python suites against these binaries. osa_public runs Python only (no
# cpp/osa_managers since 11/23): its parity suites find osa_prod's programs through OSA_PROD_REPO (<root>/cpp/bin)
# and check osa_prod's cpp/osa_managers/news_tables.h with python/cpp_headers/gen_news_tables.py. They run on a
# scratch copy of its python/ tree, with a scratch OSA_PROD_REPO whose cpp/bin holds these binaries and whose
# cpp/osa_managers is this checkout's; no alert is ever sent (OSA_ALERT_*_CMD = /bin/true).
if [ -n "${OSA_NEWS_PY_DIR:-}" ]; then
  PUB=$(cd "${OSA_NEWS_PY_DIR}/../.." && pwd)
  L=${W}/pub P=${W}/prod
  mkdir -p "${L}/python" "${P}/cpp/bin"
  for d in osa_news osa_sip cpp_headers; do cp -r "${PUB}/python/${d}" "${L}/python/"; done
  cp "${PUB}/python/osa_devdb.py" "${L}/python/"
  ln -s "${REPO}/cpp/osa_managers" "${P}/cpp/osa_managers"
  for t in items apis stream; do ln -s "${BIN}/osa_news_${t}_selftest" "${P}/cpp/bin/"; done
  ( cd "${L}/python/osa_news/tests" && OSA_PROD_REPO=${P} OSA_ALERT_MAIL_CMD=/bin/true OSA_ALERT_PUSH_CMD=/bin/true \
      PYTHONDONTWRITEBYTECODE=1 timeout 1800 python3 -m unittest -v test_manager_cpp_items test_manager_cpp_apis \
      test_manager_cpp_stream ) > "${W}/py.log" 2>&1
  other=$(grep -E '^(FAIL|ERROR):' "${W}/py.log" | wc -l)
  # the one skip allowed: test_live_sample, which reads the live store (~/osa_data; HOME is a scratch folder here)
  skips=$(grep -E "\.\.\. skipped " "${W}/py.log" | grep -vc "test_live_sample .* skipped 'no live store here'")
  if [ "${other}" -eq 0 ] && [ "${skips}" -eq 0 ] && grep -q '^Ran ' "${W}/py.log" && grep -q '^OK' "${W}/py.log"; then
    ok "live parity: osa_public's suites ($(grep '^Ran ' "${W}/py.log"); $(tail -1 "${W}/py.log"), the live sample needs ~/osa_data)"
  else bad "live parity: ${other} failures ($(tail -1 "${W}/py.log"))"; grep -E '^(FAIL|ERROR):' "${W}/py.log" | head -5; fi
fi

echo "news selftests: ${pass} passed, ${fail} failed"
[ ${fail} -eq 0 ]
