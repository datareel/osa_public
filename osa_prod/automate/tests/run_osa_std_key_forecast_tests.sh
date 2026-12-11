#!/bin/bash
# The forecast object database (cpp/osa_sip_cone forecast_store.h version 2, osa_forecast_db) on the STANDARD index
# key (cpp/osa_ingest/osa_std_key.h), on copies of real closed days (read only from OSA_STD_KEY_DATA, default
# ~/osa_data: db/forecast/export and proc/osa_forecast/<day> JSONL):
#   1 each day's export imported into scratch: --check sound, --roundtrip identical, the export again = the source
#     file byte for byte; the days made again from the JSONL (--rebuild): sound, the same query rows as the import;
#     with OSA_STD_KEY_OLD_BIN (a folder with an osa_forecast_db built from master, the version 1 key) every --query
#     (day, kind, session, ticker) and the --stats counts equal
#   2 cross-language: Python datareel.BTree(path, 40, readonly=True) walks each .btx: range() and count() = the C++
#     index walk (--keys), key for key in the same order; .btx files WRITTEN by Python (create + insert, another order)
#     in place of the C++ ones: --check and every --query give the same answers, --keys the same walk
#   3 an old (version 1) day: refused by --check / --keys / --export, skipped by --query (no rows), its files
#     unchanged; the writer (--once) meets it and makes it again from the JSONL: sound
# Days: by default three made-up days (2026-11-18 2026-11-19 2026-11-20), made at test time by
# automate/tests/std_key/make_forecast_fixture.py (made-up cone and scorer lines, seeded by the day, rebuilt and
# exported by this osa_forecast_db; the one-letter ticker A and tickers that start with it; each day also kept as a
# copy marked version 1 for 3): the same days on every run. (The default used to be the newest three live exports,
# whose last day is never version 1 after the 11/20 install.)
# Live days: OSA_STD_KEY_DAYS="2026-11-18 2026-11-19" (or "latest": the newest three closed days), read only from
# OSA_STD_KEY_DATA (default ~/osa_data; setting it alone also means "latest"). The version 1 day of 3 is then
# OSA_STD_KEY_OLD_STORE, else the source's oodb.v1-old copy of the last day, else its oodb day when it is version 1,
# else the made-up day of that date marked version 1 (made again by the writer from the LIVE JSONL).
#   automate/tests/run_osa_std_key_forecast_tests.sh
#   OSA_STD_KEY_DAYS="2026-11-18 2026-11-19" OSA_STD_KEY_OLD_BIN=/path/old automate/tests/run_osa_std_key_forecast_tests.sh
# Never writes outside its scratch folder (OSA_STD_KEY_SCRATCH, else a mktemp folder removed at the end).

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$(cd "${HERE}/../.." && pwd)
BIN=${REPO}/cpp/bin/osa_forecast_db
PYK="python3 ${HERE}/std_key/std_key_btree.py"
FIXDAYS="2026-11-18 2026-11-19 2026-11-20"          # the made-up default days (make_forecast_fixture.py)
MKFX="python3 ${HERE}/std_key/make_forecast_fixture.py ${BIN}"
# the options, read before the OSA_* environment is cleared below (it used to clear them before they were read)
LIVE_DAYS=${OSA_STD_KEY_DAYS:-}
[ -z "${LIVE_DAYS}" ] && [ -n "${OSA_STD_KEY_DATA:-}" ] && LIVE_DAYS=latest
SRC=${OSA_STD_KEY_DATA:-${HOME}/osa_data}
OLD=${OSA_STD_KEY_OLD_BIN:-}
OLD_STORE=${OSA_STD_KEY_OLD_STORE:-}
[ -x "${BIN}" ] || { echo "FAIL no ${BIN}: build cpp first (make osa_forecast_db in cpp/build)"; exit 1; }
python3 -c 'import datareel; datareel.BTree' 2>/dev/null || { echo "FAIL python3 has no datareel (the DataReel 7.5 Python package)"; exit 1; }
if [ -n "${OSA_STD_KEY_SCRATCH:-}" ]; then T=${OSA_STD_KEY_SCRATCH}/forecast; rm -rf "${T}"; mkdir -p "${T}"
else T=$(mktemp -d); trap 'rm -rf "${T}"' EXIT; fi
for v in $(env | sed -n 's/^\(OSA[A-Za-z0-9_]*\|OSAdata\|OSAvar\|OSAdb\)=.*/\1/p'); do unset "${v}"; done
export OSA_ALERT_MAIL_CMD=/bin/true OSA_ALERT_PUSH_CMD=/bin/true OSA_ALERT_DISABLE=1   # a test never alerts the owner
export OSA_DATA=${T}/data OSAdata=${T}/data TZ=America/New_York
if [ -z "${LIVE_DAYS}" ]; then
  SRC=${T}/fixtures
  ${MKFX} "${SRC}" ${FIXDAYS} || { echo "FAIL the made-up forecast days were not made"; exit 1; }
fi
[ -d "${SRC}/db/forecast/export" ] || { echo "FAIL no ${SRC}/db/forecast/export"; exit 1; }
mkdir -p "${OSA_DATA}"
pass=0; fail=0
ok()  { echo "ok   $1"; pass=$((pass+1)); }
bad() { echo "FAIL $1"; fail=$((fail+1)); }
IX="by_event by_ticker by_class"
today=$(date +%F)
export_of() { local d=$1 f; f=$(ls ${SRC}/db/forecast/export/${d:0:4}/${d:5:2}/${d:8:2}.v*.txt 2>/dev/null | sort -V | tail -n 1); echo "${f:-${SRC}/db/forecast/export/${d:0:4}/${d:5:2}/${d:8:2}.txt}"; }
case "${LIVE_DAYS}" in
  "") days=${FIXDAYS} ;;
  latest) days=$(cd "${SRC}/db/forecast/export" && ls */*/??.txt | sed 's#^\(....\)/\(..\)/\(..\)\.txt#\1-\2-\3#' | awk -v t="${today}" '$0 < t' | sort | tail -n 3) ;;
  *) days=${LIVE_DAYS} ;;
esac
[ -n "${days}" ] || { echo "FAIL no closed days with an export in ${SRC}"; exit 1; }
echo "days: $(echo ${days}) (from ${SRC})"
ddir() { echo "$1/osa_forecast/oodb/${2:0:4}/${2:5:2}/${2:8:2}"; }     # $1 = a var folder
F()  { local s=$1; shift; "${BIN}" --data "${OSA_DATA}" --var "${T}/${s}/var" --db "${T}/${s}/db" "$@"; }
FO() { local s=$1; shift; "${OLD}/osa_forecast_db" --data "${OSA_DATA}" --var "${T}/${s}/var" --db "${T}/${s}/db" "$@"; }
# the day's answers that go through the indexes: every query form, the counts of --stats (its last-commit age aside)
answers() {   # $1 = runner, $2 = side, $3 = day, $4 = out file
  local run=$1 s=$2 d=$3 out=$4 k x t
  { for k in "" forecast score; do echo "== kind ${k}"; ${run} "${s}" --query --day "${d}" ${k:+--kind ${k}}; done
    for x in pre regular post; do echo "== session ${x}"; ${run} "${s}" --query --day "${d}" --session "${x}"; done
    for t in $(cat "${T}/tickers_${d}"); do echo "== ticker ${t}"; ${run} "${s}" --query --day "${d}" --ticker "${t}"; done
    echo "== limit"; ${run} "${s}" --query --day "${d}" --limit 7
  } > "${out}" 2>&1
}

for d in ${days}; do
  exp=$(export_of "${d}")
  t0=$(date +%s.%N)
  F new --import "${d}" --from "${exp}" > /dev/null 2> "${T}/imp.err" \
    && ok "${d}: imported ($(grep -c . "${exp}") lines, $(echo "$(date +%s.%N) - ${t0}" | bc | cut -c1-5) s)" \
    || { bad "${d}: import: $(head -2 "${T}/imp.err")"; continue; }
  F new --check "${d}" | grep -q "^${d}: sound" && ok "${d}: --check sound" || bad "${d}: --check not sound"
  F new --roundtrip "${d}" 2>&1 | grep -q identical && ok "${d}: --roundtrip identical" || bad "${d}: --roundtrip"
  F new --export "${d}" > /dev/null 2>&1
  cmp -s "${T}/new/db/forecast/export/${d:0:4}/${d:5:2}/${d:8:2}.txt" "${exp}" && ok "${d}: the export again = the source export byte for byte" \
    || bad "${d}: the export differs from ${exp}"
  # 2: Python reads the C++ indexes
  F new --keys "${d}" > "${T}/c_${d}.keys" || bad "${d}: --keys"
  ${PYK} walk "$(ddir "${T}/new/var" "${d}")" ${IX} > "${T}/py_${d}.keys" || bad "${d}: python walk"
  if cmp -s <(grep -v '^#' "${T}/py_${d}.keys") "${T}/c_${d}.keys"; then ok "${d}: python range() = the C++ index walk ($(wc -l < "${T}/c_${d}.keys") entries)"
  else bad "${d}: python range() differs from the C++ walk"; diff <(grep -v '^#' "${T}/py_${d}.keys") "${T}/c_${d}.keys" | head -4; fi
  cnt_ok=1
  for i in ${IX}; do
    [ "$(grep -c "^${i}	" "${T}/c_${d}.keys")" = "$(awk -F'\t' -v i="${i}" '$1=="#count" && $2==i {print $3}' "${T}/py_${d}.keys")" ] || cnt_ok=0
  done
  [ ${cnt_ok} = 1 ] && ok "${d}: python count() = the C++ entries, every index" || bad "${d}: python count() differs"
  python3 - "${T}/c_${d}.keys" <<'PY' && ok "${d}: every index ascends as plain bytes (key, then value)" || bad "${d}: an index is out of byte order"
import sys
last = {}
for l in open(sys.argv[1]):
    i, k, v = l.rstrip('\n').split('\t')
    e = (bytes.fromhex(k), int(v))
    if i in last and not last[i] < e: sys.exit(1)
    last[i] = e
PY
  awk -F'\t' '$1=="by_ticker"{print $2}' "${T}/c_${d}.keys" | cut -c1-32 | uniq | awk 'NR<=4 || NR%40==0' | head -n 8 \
    | python3 -c 'import sys; [print(bytes.fromhex(l.strip()).rstrip(b"\0").decode()) for l in sys.stdin]' > "${T}/tickers_${d}"
  t1=$(head -n 1 "${T}/tickers_${d}")
  # the whole 16-byte prefix field (the ticker, zero padded), as the C++ finder matches it: the ticker's bytes alone
  # are also the start of every longer ticker (A: AA, AAOI, ABR ...)
  hx=$(printf '%s' "${t1}" | head -c 16 | od -An -tx1 | tr -d ' \n'); hx=$(printf '%-32s' "${hx}" | tr ' ' 0)
  [ "$(${PYK} prefix "$(ddir "${T}/new/var" "${d}")" by_ticker "${hx}" | wc -l)" = "$(F new --query --day "${d}" --ticker "${t1}" | wc -l)" ] \
    && ok "${d}: python prefix(${t1}) = the C++ ticker finder's count" || bad "${d}: python prefix(${t1}) differs"
  answers F new "${d}" "${T}/ans_c_${d}"
  [ "$(grep -vc '^==' "${T}/ans_c_${d}")" -gt 0 ] || bad "${d}: the queries gave no rows"
  # 2: C++ reads indexes Python wrote
  P=$(ddir "${T}/py/var" "${d}")
  rm -rf "${P}"; mkdir -p "$(dirname "${P}")"
  cp -a "$(ddir "${T}/new/var" "${d}")" "${P}"
  ${PYK} write "${T}/c_${d}.keys" "${P}" ${IX} || bad "${d}: python write"
  F py --check "${d}" | grep -q "^${d}: sound" && ok "${d}: python-written indexes: --check sound" || bad "${d}: python-written indexes: --check"
  answers F py "${d}" "${T}/ans_py_${d}"
  cmp -s "${T}/ans_c_${d}" "${T}/ans_py_${d}" && ok "${d}: python-written indexes: every query equal ($(wc -l < "${T}/ans_c_${d}") lines)" \
    || { bad "${d}: python-written indexes answer differently"; diff "${T}/ans_c_${d}" "${T}/ans_py_${d}" | head -4; }
  F py --keys "${d}" | cmp -s - "${T}/c_${d}.keys" && ok "${d}: python-written indexes: the C++ walk = the keys Python got" \
    || bad "${d}: python-written indexes: the C++ walk differs"
  # 1: the version 1 program on the same export
  if [ -n "${OLD}" ]; then
    FO old --import "${d}" --from "${exp}" > /dev/null 2>&1
    answers FO old "${d}" "${T}/ans_old_${d}"
    cmp -s "${T}/ans_old_${d}" "${T}/ans_c_${d}" && ok "${d}: the same query rows as the version 1 program" \
      || { bad "${d}: query rows differ from the version 1 program"; diff "${T}/ans_old_${d}" "${T}/ans_c_${d}" | head -4; }
  fi
done
if [ -n "${OLD}" ]; then
  cmp -s <(F new --stats 2>&1 | grep -v 'latest') <(FO old --stats 2>&1 | grep -v 'latest') && ok "--stats: the same counts as the version 1 program" \
    || bad "--stats differs from the version 1 program"
fi

# 1: the days made again from the JSONL (the masters) with --rebuild
mkdir -p "${T}/jdata/proc/osa_forecast"
for d in ${days}; do [ -d "${SRC}/proc/osa_forecast/${d}" ] && cp -a "${SRC}/proc/osa_forecast/${d}" "${T}/jdata/proc/osa_forecast/"; done
nj=$(ls "${T}/jdata/proc/osa_forecast" | wc -l)
if [ "${nj}" -gt 0 ]; then
  t0=$(date +%s.%N)
  "${BIN}" --data "${T}/jdata" --var "${T}/j/var" --db "${T}/j/db" --rebuild > /dev/null 2> "${T}/rebuild.err" || bad "--rebuild: $(tail -1 "${T}/rebuild.err")"
  secs=$(echo "$(date +%s.%N) - ${t0}" | bc)
  ok "--rebuild from the JSONL: ${nj} day(s) in $(echo "${secs}" | cut -c1-5) s ($(echo "scale=2; ${secs} / ${nj}" | bc) s a day, the exports included)"
  for d in $(ls "${T}/jdata/proc/osa_forecast"); do
    "${BIN}" --data "${T}/jdata" --var "${T}/j/var" --db "${T}/j/db" --check "${d}" | grep -q "^${d}: sound" && ok "${d}: rebuilt from the JSONL: sound" \
      || bad "${d}: rebuilt from the JSONL: not sound"
    J() { local s=$1; shift; "${BIN}" --data "${T}/jdata" --var "${T}/j/var" --db "${T}/j/db" "$@"; }
    answers J j "${d}" "${T}/ans_j_${d}"
    # the JSONL's order is not the export's (a forecast and a score of one minute take other sequences), so against
    # the import the rows are compared as sets; against the version 1 program on the same JSONL, row for row
    if [ -f "${T}/ans_c_${d}" ]; then
      cmp -s <(sort "${T}/ans_c_${d}") <(sort "${T}/ans_j_${d}") && ok "${d}: rebuilt from the JSONL: the import's query rows" \
        || { bad "${d}: rebuilt from the JSONL: query rows differ from the import"; diff <(sort "${T}/ans_c_${d}") <(sort "${T}/ans_j_${d}") | head -4; }
    fi
    if [ -n "${OLD}" ]; then
      JO() { local s=$1; shift; "${OLD}/osa_forecast_db" --data "${T}/jdata" --var "${T}/jo/var" --db "${T}/jo/db" "$@"; }
      [ -d "${T}/jo" ] || JO jo --rebuild > /dev/null 2>&1
      answers JO jo "${d}" "${T}/ans_jo_${d}"
      cmp -s "${T}/ans_jo_${d}" "${T}/ans_j_${d}" && ok "${d}: rebuilt from the JSONL: the same query rows as the version 1 program, row for row" \
        || { bad "${d}: rebuilt from the JSONL: query rows differ from the version 1 program"; diff "${T}/ans_jo_${d}" "${T}/ans_j_${d}" | head -4; }
    fi
  done
else bad "no JSONL days in ${SRC}/proc/osa_forecast for ${days}"; fi

# 3: an old (version 1) day: refused, files unchanged; the writer makes it again from the JSONL
d=$(echo ${days} | awk '{print $NF}')
oldsrc=${OLD_STORE:-$(ddir "${SRC}/var" "${d}")}
# after the 11/20 install the live days are version 2: the kept version 1 copy (oodb.v1-old) is the old store then
v1old="${SRC}/var/osa_forecast/oodb.v1-old/${d:0:4}/${d:5:2}/${d:8:2}"
[ -z "${OLD_STORE}" ] && [ -d "${v1old}" ] && oldsrc=${v1old}
if [ -z "${OLD_STORE}" ] && [ -n "${LIVE_DAYS}" ] && ! od -An -tu4 -j4 -N4 "${oldsrc}/commit.bin" 2>/dev/null | grep -qw 1; then
  # a live day that was never version 1 (every day after the 11/20 install): the made-up day of that date, marked
  ${MKFX} "${T}/fx_v1" "${d}" > /dev/null && oldsrc=$(ddir "${T}/fx_v1/var" "${d}" | sed 's#/oodb/#/oodb.v1-old/#') \
    && echo "note v1 ${d}: no version 1 copy in ${SRC}: the made-up day of that date, marked version 1"
fi
if [ -f "${oldsrc}/objects.gxd" ]; then
  V=$(ddir "${T}/v1/var" "${d}"); mkdir -p "$(dirname "${V}")"
  cp -a "${oldsrc}" "${V}"
  before=$(cd "${V}" && sha256sum * | sha256sum)
  if od -An -tu4 -j4 -N4 "${V}/commit.bin" | grep -qw 1; then
    out=$(F v1 --check "${d}" 2>&1); rc=$?
    [ ${rc} != 0 ] && echo "${out}" | grep -q "version 1 (the old osadb::KeyData index key)" && ok "v1 ${d}: --check refused: version 1 named" \
      || bad "v1 ${d}: --check did not refuse (rc ${rc}: ${out})"
    for m in --keys --export --roundtrip --show; do
      F v1 ${m} "${d}" > "${T}/v1.out" 2>&1 && bad "v1 ${d}: ${m} read an old day" || ok "v1 ${d}: ${m} refused"
    done
    F v1 --query --day "${d}" > "${T}/v1.rows" 2> "${T}/v1.err"
    [ ! -s "${T}/v1.rows" ] && grep -q "version 1" "${T}/v1.err" && ok "v1 ${d}: --query skips it (no rows, the version named)" \
      || bad "v1 ${d}: --query read rows from an old day"
    after=$(cd "${V}" && sha256sum * | sha256sum)
    [ "${before}" = "${after}" ] && ok "v1 ${d}: its files are unchanged by the readers" || bad "v1 ${d}: its files changed"
    if [ -d "${SRC}/proc/osa_forecast/${d}" ]; then
      mkdir -p "${T}/v1data/proc/osa_forecast"; cp -a "${SRC}/proc/osa_forecast/${d}" "${T}/v1data/proc/osa_forecast/"
      "${BIN}" --data "${T}/v1data" --var "${T}/v1/var" --db "${T}/v1/db" --once > /dev/null 2> "${T}/v1once.err"
      grep -q "rebuilding the day from the JSONL\|version 1" "${T}/v1once.err" && ok "v1 ${d}: the writer met it and made it again from the JSONL" \
        || bad "v1 ${d}: the writer did not say it made the day again"
      "${BIN}" --data "${T}/v1data" --var "${T}/v1/var" --db "${T}/v1/db" --check "${d}" | grep -q "^${d}: sound" && ok "v1 ${d}: made again: sound" \
        || bad "v1 ${d}: made again: not sound"
      J1() { local s=$1; shift; "${BIN}" --data "${T}/v1data" --var "${T}/v1/var" --db "${T}/v1/db" "$@"; }
      if [ -f "${T}/ans_j_${d}" ]; then
        answers J1 v1 "${d}" "${T}/ans_v1_${d}"
        cmp -s "${T}/ans_j_${d}" "${T}/ans_v1_${d}" && ok "v1 ${d}: made again: the same query rows as --rebuild from the JSONL" \
          || bad "v1 ${d}: made again: query rows differ from --rebuild"
      else bad "v1 ${d}: no --rebuild rows of the day to compare with"; fi
    else bad "v1 ${d}: no JSONL for the writer to make it again"; fi
  else bad "v1 ${d}: ${oldsrc} is not a version 1 day (set OSA_STD_KEY_OLD_STORE to one)"; fi
else bad "no version 1 day at ${oldsrc} (set OSA_STD_KEY_OLD_STORE to a copy of one)"; fi
echo "std key forecast tests: ${pass} passed, ${fail} failed"
[ ${fail} = 0 ]
