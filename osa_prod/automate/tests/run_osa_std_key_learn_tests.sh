#!/bin/bash
# The learning object database (cpp/osa_learn_db, learn_store.h version 2) on the STANDARD index key
# (cpp/osa_ingest/osa_std_key.h), on copies of real closed days (read only from OSA_STD_KEY_DATA, default ~/osa_data):
#   1 each day's export imported into scratch: --check sound, --roundtrip identical, the export again = the source file
#     byte for byte; the class index holds the tree's objects; with OSA_STD_KEY_OLD_BIN (a folder with an
#     osa_learn_db built from master, the version 1 key) --stats / --dump / --dump --class / --dump --ticker equal
#   2 cross-language: Python datareel.BTree(path, 40, readonly=True) walks each .btx: range() and count() = the C++
#     index walk (--keys), key for key in the same order; .btx files WRITTEN by Python (create + insert, another order)
#     in place of the C++ ones: --check, --stats, --dump --class / --ticker and --keys give the same answers
#   3 an old (version 1) day: refused by --check / --dump / --keys / --export with its version named, its files
#     unchanged; made again by --import of its export: sound
# Days: by default three made-up days (2026-11-18 2026-11-19 2026-11-20), made at test time by
# automate/tests/std_key/make_learn_fixture.py (made-up ledgers, journal, SIP runs and news, seeded by the day, built and
# exported by this osa_learn_db; the one-letter ticker A and tickers that start with it on every day; each day also
# kept as a copy marked version 1 for 3): the same days on every run. (The default used to be the newest three live
# exports: on 11/24 that took in 11/23, a day that was never version 1, and its ticker A.)
# Live days: OSA_STD_KEY_DAYS="2026-11-18 2026-11-19" (or "latest": the newest three closed days), read only from
# OSA_STD_KEY_DATA (default ~/osa_data; setting it alone also means "latest"). The version 1 day of 3 is then
# OSA_STD_KEY_OLD_STORE, else the source's oodb.v1-old copy of the last day, else its oodb day when it is version 1,
# else the made-up day of that date marked version 1 (made again from the LIVE export).
#   automate/tests/run_osa_std_key_learn_tests.sh
#   OSA_STD_KEY_DAYS="2026-11-18 2026-11-19" OSA_STD_KEY_OLD_BIN=/path/old automate/tests/run_osa_std_key_learn_tests.sh
# Never writes outside its scratch folder (OSA_STD_KEY_SCRATCH, else a mktemp folder removed at the end).

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$(cd "${HERE}/../.." && pwd)
BIN=${REPO}/cpp/bin/osa_learn_db
PYK="python3 ${HERE}/std_key/std_key_btree.py"
FIXDAYS="2026-11-18 2026-11-19 2026-11-20"          # the made-up default days (make_learn_fixture.py)
MKFX="python3 ${HERE}/std_key/make_learn_fixture.py ${BIN} ${REPO}/cpp/osa_learn_db/learn_groups.json"
# the options, read before the OSA_* environment is cleared below (it used to clear them before they were read)
LIVE_DAYS=${OSA_STD_KEY_DAYS:-}
[ -z "${LIVE_DAYS}" ] && [ -n "${OSA_STD_KEY_DATA:-}" ] && LIVE_DAYS=latest
SRC=${OSA_STD_KEY_DATA:-${HOME}/osa_data}
OLD=${OSA_STD_KEY_OLD_BIN:-}
OLD_STORE=${OSA_STD_KEY_OLD_STORE:-}
[ -x "${BIN}" ] || { echo "FAIL no ${BIN}: build cpp first (make osa_learn_db in cpp/build)"; exit 1; }
python3 -c 'import datareel; datareel.BTree' 2>/dev/null || { echo "FAIL python3 has no datareel (the DataReel 7.5 Python package)"; exit 1; }
if [ -n "${OSA_STD_KEY_SCRATCH:-}" ]; then T=${OSA_STD_KEY_SCRATCH}/learn; rm -rf "${T}"; mkdir -p "${T}"
else T=$(mktemp -d); trap 'rm -rf "${T}"' EXIT; fi
for v in $(env | sed -n 's/^\(OSA[A-Za-z0-9_]*\|OSAdata\|OSAvar\|OSAdb\)=.*/\1/p'); do unset "${v}"; done
export OSA_ALERT_MAIL_CMD=/bin/true OSA_ALERT_PUSH_CMD=/bin/true OSA_ALERT_DISABLE=1   # a test never alerts the owner
export OSA_DATA=${T}/data OSAdata=${T}/data TZ=America/New_York
if [ -z "${LIVE_DAYS}" ]; then
  SRC=${T}/fixtures
  ${MKFX} "${SRC}" ${FIXDAYS} || { echo "FAIL the made-up learning days were not made"; exit 1; }
fi
[ -d "${SRC}/db/learning/export" ] || { echo "FAIL no ${SRC}/db/learning/export"; exit 1; }
mkdir -p "${OSA_DATA}"
pass=0; fail=0
ok()  { echo "ok   $1"; pass=$((pass+1)); }
bad() { echo "FAIL $1"; fail=$((fail+1)); }
IX="by_event by_ticker by_class"
CLASSES="TradingDay Session AccountDay Run ListPick Decision SetupSnapshot Order Fill Trade ExitReview LossReview KeepStop"
today=$(date +%F)
# the latest export of a day: DD.txt, else the highest DD.vN.txt
export_of() { local d=$1 f; f=$(ls ${SRC}/db/learning/export/${d:0:4}/${d:5:2}/${d:8:2}.v*.txt 2>/dev/null | sort -V | tail -n 1); echo "${f:-${SRC}/db/learning/export/${d:0:4}/${d:5:2}/${d:8:2}.txt}"; }
case "${LIVE_DAYS}" in
  "") days=${FIXDAYS} ;;
  latest) days=$(cd "${SRC}/db/learning/export" && ls */*/??.txt | sed 's#^\(....\)/\(..\)/\(..\)\.txt#\1-\2-\3#' | awk -v t="${today}" '$0 < t' | sort | tail -n 3) ;;
  *) days=${LIVE_DAYS} ;;
esac
[ -n "${days}" ] || { echo "FAIL no closed days with an export in ${SRC}"; exit 1; }
echo "days: $(echo ${days}) (from ${SRC})"
ddir() { echo "$1/${2:0:4}/${2:5:2}/${2:8:2}"; }
L() { local root=$1; shift; "${BIN}" --data "${OSA_DATA}" --out "${root}" --exports "${T}/exp" "$@"; }
LO() { local root=$1; shift; "${OLD}/osa_learn_db" --data "${OSA_DATA}" --out "${root}" --exports "${T}/oexp" "$@"; }
# the day's answers that go through the indexes: stats, every class, tickers (the first 6 of by_ticker)
answers() {   # $1 = runner function, $2 = root, $3 = day, $4 = out file
  local run=$1 root=$2 d=$3 out=$4 c t
  { ${run} "${root}" --stats "${d}"
    for c in ${CLASSES}; do echo "== class ${c}"; ${run} "${root}" --dump "${d}" --class "${c}"; done
    for t in $(cat "${T}/tickers_${d}"); do echo "== ticker ${t}"; ${run} "${root}" --dump "${d}" --ticker "${t}"
      echo "== ticker ${t} Decision"; ${run} "${root}" --dump "${d}" --ticker "${t}" --class Decision; done
  } > "${out}" 2>&1
}

N=${T}/new
for d in ${days}; do
  exp=$(export_of "${d}")
  t0=$(date +%s.%N)
  L "${N}" --import "${d}" --from "${exp}" --into "$(ddir "${N}" "${d}")" > /dev/null 2> "${T}/imp.err" \
    && ok "${d}: imported ($(grep -c . "${exp}") lines, $(echo "$(date +%s.%N) - ${t0}" | bc | cut -c1-5) s)" \
    || { bad "${d}: import: $(head -2 "${T}/imp.err")"; continue; }
  [ "$(L "${N}" --check "${d}")" = sound ] && ok "${d}: --check sound" || bad "${d}: --check not sound"
  L "${N}" --roundtrip "${d}" 2>&1 | grep -q identical && ok "${d}: --roundtrip identical" || bad "${d}: --roundtrip"
  L "${N}" --export "${d}" > /dev/null 2>&1
  cmp -s "$(ddir "${T}/exp" "${d}").txt" "${exp}" && ok "${d}: the export again = the source export byte for byte" \
    || bad "${d}: the export differs from ${exp}"
  # the class index against the tree (as sets: the tree is in tree order, the index in time order)
  L "${N}" --dump "${d}" | sort > "${T}/tree.txt"
  for c in ${CLASSES}; do L "${N}" --dump "${d}" --class "${c}"; done | sort > "${T}/byclass.txt"
  cmp -s "${T}/tree.txt" "${T}/byclass.txt" && ok "${d}: the class index holds the tree's $(wc -l < "${T}/tree.txt") objects" \
    || bad "${d}: the class index is not the tree"
  # 2: Python reads the C++ indexes
  L "${N}" --keys "${d}" > "${T}/c_${d}.keys" || bad "${d}: --keys"
  ${PYK} walk "$(ddir "${N}" "${d}")" ${IX} > "${T}/py_${d}.keys" || bad "${d}: python walk"
  if cmp -s <(grep -v '^#' "${T}/py_${d}.keys") "${T}/c_${d}.keys"; then ok "${d}: python range() = the C++ index walk ($(wc -l < "${T}/c_${d}.keys") entries)"
  else bad "${d}: python range() differs from the C++ walk"; diff <(grep -v '^#' "${T}/py_${d}.keys") "${T}/c_${d}.keys" | head -4; fi
  cnt_ok=1
  for i in ${IX}; do
    [ "$(grep -c "^${i}	" "${T}/c_${d}.keys")" = "$(awk -F'\t' -v i="${i}" '$1=="#count" && $2==i {print $3}' "${T}/py_${d}.keys")" ] || cnt_ok=0
  done
  [ ${cnt_ok} = 1 ] && ok "${d}: python count() = the C++ entries, every index" || bad "${d}: python count() differs"
  # sorted as bytes: each index's keys (and values) ascend
  python3 - "${T}/c_${d}.keys" <<'PY' && ok "${d}: every index ascends as plain bytes (key, then value)" || bad "${d}: an index is out of byte order"
import sys
last = {}
for l in open(sys.argv[1]):
    i, k, v = l.rstrip('\n').split('\t')
    e = (bytes.fromhex(k), int(v))
    if i in last and not last[i] < e: sys.exit(1)
    last[i] = e
PY
  awk -F'\t' '$1=="by_ticker"{print $2}' "${T}/c_${d}.keys" | cut -c1-32 | uniq | head -n 6 \
    | python3 -c 'import sys; [print(bytes.fromhex(l.strip()).rstrip(b"\0").decode()) for l in sys.stdin]' > "${T}/tickers_${d}"
  t1=$(head -n 1 "${T}/tickers_${d}")
  # the whole 16-byte prefix field (the ticker, zero padded), as the C++ finder matches it: the ticker's bytes alone
  # are also the start of every longer ticker (A: AA, AAOI, ABR ...)
  hx=$(printf '%s' "${t1}" | head -c 16 | od -An -tx1 | tr -d ' \n'); hx=$(printf '%-32s' "${hx}" | tr ' ' 0)
  [ "$(${PYK} prefix "$(ddir "${N}" "${d}")" by_ticker "${hx}" | wc -l)" = "$(L "${N}" --dump "${d}" --ticker "${t1}" | wc -l)" ] \
    && ok "${d}: python prefix(${t1}) = the C++ ticker finder's count" || bad "${d}: python prefix(${t1}) differs"
  # 2: C++ reads indexes Python wrote
  P=${T}/py
  rm -rf "$(ddir "${P}" "${d}")"; mkdir -p "$(dirname "$(ddir "${P}" "${d}")")"
  cp -a "$(ddir "${N}" "${d}")" "$(ddir "${P}" "${d}")"
  ${PYK} write "${T}/c_${d}.keys" "$(ddir "${P}" "${d}")" ${IX} || bad "${d}: python write"
  answers L "${N}" "${d}" "${T}/ans_c_${d}"
  answers L "${P}" "${d}" "${T}/ans_py_${d}"
  [ "$(L "${P}" --check "${d}")" = sound ] && ok "${d}: python-written indexes: --check sound" || bad "${d}: python-written indexes: --check"
  cmp -s "${T}/ans_c_${d}" "${T}/ans_py_${d}" && ok "${d}: python-written indexes: stats, classes, tickers equal ($(wc -l < "${T}/ans_c_${d}") lines)" \
    || { bad "${d}: python-written indexes answer differently"; diff "${T}/ans_c_${d}" "${T}/ans_py_${d}" | head -4; }
  L "${P}" --keys "${d}" | cmp -s - "${T}/c_${d}.keys" && ok "${d}: python-written indexes: the C++ walk = the keys Python got" \
    || bad "${d}: python-written indexes: the C++ walk differs"
  # 1: the answers of the version 1 program on the same export
  if [ -n "${OLD}" ]; then
    O=${T}/old
    LO "${O}" --import "${d}" --from "${exp}" --into "$(ddir "${O}" "${d}")" > /dev/null 2>&1
    answers LO "${O}" "${d}" "${T}/ans_old_${d}"
    cmp -s "${T}/ans_old_${d}" "${T}/ans_c_${d}" && ok "${d}: the same answers as the version 1 program" \
      || { bad "${d}: answers differ from the version 1 program"; diff "${T}/ans_old_${d}" "${T}/ans_c_${d}" | head -4; }
    [ "$(LO "${O}" --check "${d}")" = sound ] || bad "${d}: the version 1 program's own day is not sound"
  fi
done

# 3: an old (version 1) day: refused, files unchanged, made again from its export
d=$(echo ${days} | awk '{print $NF}')
oldsrc=$(ddir "${SRC}/var/osa_learn_db/oodb" "${d}")
v1old="${SRC}/var/osa_learn_db/oodb.v1-old/${d:0:4}/${d:5:2}/${d:8:2}"   # the kept version 1 copy after the 11/20 install
[ -d "${v1old}" ] && oldsrc=${v1old}
if [ -n "${OLD_STORE}" ]; then oldsrc=${OLD_STORE}
elif [ -n "${LIVE_DAYS}" ] && ! od -An -tu4 -j4 -N4 "${oldsrc}/commit.bin" 2>/dev/null | grep -qw 1; then
  # a live day that was never version 1 (every day after the 11/20 install): the made-up day of that date, marked
  ${MKFX} "${T}/fx_v1" "${d}" > /dev/null && oldsrc=$(ddir "${T}/fx_v1/var/osa_learn_db/oodb.v1-old" "${d}") \
    && echo "note v1 ${d}: no version 1 copy in ${SRC}: the made-up day of that date, marked version 1"
fi
if [ -f "${oldsrc}/objects.gxd" ]; then
  V=${T}/v1; mkdir -p "$(dirname "$(ddir "${V}" "${d}")")"
  cp -a "${oldsrc}" "$(ddir "${V}" "${d}")"
  rm -f "$(ddir "${V}" "${d}")/.gxrepl_"* 2>/dev/null
  before=$(cd "$(ddir "${V}" "${d}")" && sha256sum * | sha256sum)
  if od -An -tu4 -j4 -N4 "$(ddir "${V}" "${d}")/commit.bin" | grep -qw 1; then
    out=$(L "${V}" --check "${d}" 2>&1); rc=$?
    [ ${rc} != 0 ] && echo "${out}" | grep -q "version 1 (the old osadb::KeyData index key)" && ok "v1 ${d}: --check refused: version 1 named" \
      || bad "v1 ${d}: --check did not refuse (rc ${rc}: ${out})"
    for m in --dump --keys --stats --export --roundtrip; do
      L "${V}" ${m} "${d}" > "${T}/v1.out" 2>&1 && bad "v1 ${d}: ${m} read an old day" || ok "v1 ${d}: ${m} refused"
    done
    [ "$(grep -c . "${T}/v1.out")" -le 2 ] && ok "v1 ${d}: refused in one line, no rows" || bad "v1 ${d}: rows from an old day"
    after=$(cd "$(ddir "${V}" "${d}")" && sha256sum * | sha256sum)
    [ "${before}" = "${after}" ] && ok "v1 ${d}: its files are unchanged" || bad "v1 ${d}: its files changed"
    mv "$(ddir "${V}" "${d}")" "$(ddir "${V}" "${d}").v1"
    L "${V}" --import "${d}" --from "$(export_of "${d}")" --into "$(ddir "${V}" "${d}")" > /dev/null 2>&1
    [ "$(L "${V}" --check "${d}")" = sound ] && ok "v1 ${d}: made again by --import: sound" || bad "v1 ${d}: the import did not make it again"
  else bad "v1 ${d}: ${oldsrc} is not a version 1 day (set OSA_STD_KEY_OLD_STORE to one)"; fi
else bad "no version 1 day at ${oldsrc} (set OSA_STD_KEY_OLD_STORE to a copy of one)"; fi
echo "std key learn tests: ${pass} passed, ${fail} failed"
[ ${fail} = 0 ]
