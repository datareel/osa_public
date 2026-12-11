#!/bin/bash
# The news object database and news learning on the STANDARD index key (cpp/osa_ingest/osa_std_key.h: 40 key bytes
# compared as bytes + the object's address as the 8-byte value; store version 2, news_store.h NEWS_DB_VERSION):
#   1. real closed days rebuilt from their exports (--import) into scratch: --check, --roundtrip, the export again
#      identical to the source, --parity (news, when the day's JSONL is there), the queries (--event, --symbol,
#      --hot, --stories) answered; with OSA_STDKEY_OLD_BIN (a folder holding the version 1 osa_news_db and
#      osa_news_learn_db built from master) the same days are imported by the old binaries too and every query,
#      export and link report must be identical
#   2. cross-language: DataReel 7.5's Python BTree (automate/tests/std_key/news_btx.py) reads every new .btx with the
#      same keys in the same order as the C++ index walk (osa_news_db --keys), and indexes WRITTEN by Python (create +
#      insert in a shuffled order) answer the C++ queries and --check exactly as the C++ ones
#   3. an old-layout day (version 1: the old binary's import, or a day marked by news_btx.py old-layout) is refused
#      by every reader and by the writer, never read with the new key
# Fixtures: OSA_STDKEY_FIXTURES (news_export/YYYY/MM/DD.txt.gz, learn_export/..., store/<day>/news.jsonl); else,
# with DAY arguments, those days are COPIED (read only) from OSA_STDKEY_LIVE_DB (default ~/osa_data/db) into the
# scratch folder; else (the default) two made-up days (2026-11-18, 2026-11-20) are made at test time by
# automate/tests/std_key/make_newsdb_fixture.py (made-up news, hot list and learning inputs, seeded by the day, built
# and exported by these binaries and cpp/bin/osa_ingest): the same days on every run. (The default used to be the
# newest two live exports: on a Monday that is the weekend, which has no learning export.)
# Never writes outside the scratch folder (OSA_STDKEY_SCRATCH, default a mktemp folder, removed at the end).
#   automate/tests/run_osa_std_key_newsdb_tests.sh [DAY ...]
#   OSA_STDKEY_OLD_BIN=/path/old automate/tests/run_osa_std_key_newsdb_tests.sh 2026-11-16 2026-11-18

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$(cd "${HERE}/../.." && pwd)
NEWS=${REPO}/cpp/bin/osa_news_db
LEARN=${REPO}/cpp/bin/osa_news_learn_db
PY=${HERE}/std_key/news_btx.py
for b in "${NEWS}" "${LEARN}"; do
  [ -x "${b}" ] || { echo "FAIL no ${b}: build cpp first (make osa_news_db osa_news_learn_db in cpp/build)"; exit 1; }
done
python3 -c 'import datareel, sys; sys.exit(0 if hasattr(datareel, "BTree") else 1)' 2>/dev/null ||
  { echo "FAIL python3 has no datareel (the DataReel 7.5 Python package): the cross-language checks need it"; exit 1; }
OLD=${OSA_STDKEY_OLD_BIN:-}
LIVE=${OSA_STDKEY_LIVE_DB:-${HOME}/osa_data/db}
pass=0; fail=0
if [ -n "${OSA_STDKEY_SCRATCH:-}" ]; then W=${OSA_STDKEY_SCRATCH}; mkdir -p "${W}"; else W=$(mktemp -d); trap 'rm -rf "${W}"' EXIT; fi
ok()  { echo "ok   $1"; pass=$((pass+1)); }
bad() { echo "FAIL $1"; fail=$((fail+1)); }
check() { if eval "$2"; then ok "$1"; else bad "$1"; fi; }
export OSA_ALERT_MAIL_CMD=/bin/true OSA_ALERT_PUSH_CMD=/bin/true OSA_ALERT_DISABLE=1   # a test never alerts the owner
export TZ=America/New_York OSA_DATA=${W}/data OSAdata=${W}/data OSAvar=${W}/data/var OSAdb=${W}/data/db
export OSA_NEWS_DB_TEST_EXPORTS=${W}
mkdir -p "${OSAvar}" "${OSAdb}"

# ---- fixtures ----
F=${OSA_STDKEY_FIXTURES:-${W}/fixtures}
DAYS=("$@")
if [ -z "${OSA_STDKEY_FIXTURES:-}" ] && [ ${#DAYS[@]} -eq 0 ]; then
  DAYS=(2026-11-18 2026-11-20)
  python3 "${HERE}/std_key/make_newsdb_fixture.py" "${NEWS}" "${LEARN}" "${REPO}/cpp/bin/osa_ingest" "${F}" "${DAYS[@]}" ||
    { echo "FAIL the made-up fixture days were not made"; exit 1; }
elif [ -z "${OSA_STDKEY_FIXTURES:-}" ]; then
  for d in "${DAYS[@]}"; do
    p=${d:0:4}/${d:5:2}/${d:8:2}.txt.gz
    mkdir -p "$(dirname "${F}/news_export/${p}")" "$(dirname "${F}/learn_export/${p}")"
    cp "${LIVE}/news/export/${p}" "${F}/news_export/${p}" 2>/dev/null
    cp "${LIVE}/news_learn/export/${p}" "${F}/learn_export/${p}" 2>/dev/null
    [ -f "${LIVE}/news/store/${d}/news.jsonl" ] && mkdir -p "${F}/store/${d}" && cp "${LIVE}/news/store/${d}/news.jsonl" "${F}/store/${d}/"
  done
elif [ ${#DAYS[@]} -eq 0 ]; then
  mapfile -t DAYS < <(cd "${F}/news_export" && ls -d [0-9][0-9][0-9][0-9]/[0-9][0-9]/[0-9][0-9].txt.gz | sed 's#/#-#g; s#\.txt\.gz##' | sort)
fi
# the day's JSONL where --parity reads it
for d in "${DAYS[@]}"; do
  [ -f "${F}/store/${d}/news.jsonl" ] && mkdir -p "${OSAdb}/news/store/${d}" && ln -sf "${F}/store/${d}/news.jsonl" "${OSAdb}/news/store/${d}/news.jsonl"
done
echo "days: ${DAYS[*]} (fixtures ${F}, old binaries: ${OLD:-not given})"

ddir() { echo "$1/${2:0:4}/${2:5:2}/${2:8:2}"; }
txt() { case "$1" in *.gz) gzip -dc "$1";; *) cat "$1";; esac; }
# the options of one store root ($1, var folder $2) for news (n) or learn (l). The new stores' var is OSAvar, the
# version 1 binary's is ${W}/oldvar: the news --check link walk finds each one's news learning days in
# <var>/osa_news_db/learn (where the learn days of that layout are imported)
nopts() { echo --data "${OSA_DATA}" --var "${2:-${OSAvar}}" --db "${OSAdb}" --out "$1" --root "${W}/no_realtime"; }
lopts() { echo --data "${OSA_DATA}" --var "${2:-${OSAvar}}" --db "${OSAdb}" --out "$1" --learn "${W}/no_learn"; }
opts() { if [ "$1" = n ]; then nopts "$2" "$3"; else lopts "$2" "$3"; fi; }
OLDVAR=${W}/oldvar
# the queries of a day ($1 binary, $2 root, $3 day, $4 n|l, $5 the query list, $6 var) -> stdout (stderr: q.err)
queries() {
  local bin=$1 root=$2 day=$3 kind=$4 list=$5 o
  o=$(opts "${kind}" "${root}" "$6")
  while IFS=$'\t' read -r what arg; do
    echo "## ${what} ${arg}"
    case "${what}" in
      event)   "${bin}" --query --event "${arg}" --day "${day}" ${o} 2>>"${W}/q.err";;
      symbol)  "${bin}" --query --symbol "${arg}" --day "${day}" ${o} 2>>"${W}/q.err";;
      hot)     "${bin}" --query --hot "${arg}" --day "${day}" ${o} 2>>"${W}/q.err";;
      stories) "${bin}" --stories "${arg}" --since "${day}" --until "${day}" ${o} 2>>"${W}/q.err";;
      world)   "${bin}" --world --since "${day}" --until "${day}" ${o} 2>>"${W}/q.err";;
    esac
    echo "## rc $?"
  done < "${list}"
}

for d in "${DAYS[@]}"; do
  p=${d:0:4}/${d:5:2}/${d:8:2}.txt.gz
  for kind in l n; do                   # learn first: the news link walk resolves into it
    if [ "${kind}" = n ]; then BIN=${NEWS}; SRC=${F}/news_export/${p}; NAME=news; OB=${OLD:+${OLD}/osa_news_db}
    else BIN=${LEARN}; SRC=${F}/learn_export/${p}; NAME=learn; OB=${OLD:+${OLD}/osa_news_learn_db}; fi
    [ -f "${SRC}" ] || { bad "${NAME} ${d}: no export fixture ${SRC}"; continue; }
    R=${W}/${NAME}/new; RO=${W}/${NAME}/old; RP=${W}/${NAME}/py; RX=${W}/${NAME}/v1
    [ "${kind}" = l ] && { R=${OSAvar}/osa_news_db/learn; RO=${OLDVAR}/osa_news_db/learn; }
    O=$(opts ${kind} "${R}")
    DD=$(ddir "${R}" "${d}")
    rm -rf "${DD}" ${W}/par.out; mkdir -p "$(dirname "${DD}")"
    # ---- 1. the rebuild from the export, timed ----
    t0=$(date +%s.%N)
    "${BIN}" --import "${d}" --from "${SRC}" --into "${DD}" ${O} >${W}/imp.out 2>&1; rc=$?
    t1=$(date +%s.%N)
    check "${NAME} ${d}: --import into the new layout ($(printf '%.1f' "$(echo "${t1} - ${t0}" | bc)") s)" "[ ${rc} -eq 0 ]"
    [ ${rc} -eq 0 ] || { cat ${W}/imp.out | tail -3; continue; }
    check "${NAME} ${d}: commit.bin is version 2" "python3 -c 'import struct,sys; m,v=struct.unpack(\"<II\",open(\"${DD}/commit.bin\",\"rb\").read(8)); sys.exit(0 if v==2 else 1)'"
    "${BIN}" --check "${d}" ${O} $( [ "${kind}" = n ] && echo --no-links ) >${W}/chk.out 2>&1
    check "${NAME} ${d}: --check sound" "grep -q 'sound (' ${W}/chk.out"
    "${BIN}" --roundtrip "${d}" ${O} >${W}/rt.out 2>&1
    check "${NAME} ${d}: --roundtrip OK" "grep -q 'round trip OK' ${W}/rt.out"
    "${BIN}" --dump "${d}" ${O} >${W}/new.dump 2>&1
    txt "${SRC}" | grep -v '^#' > ${W}/src.body; grep -v '^#' ${W}/new.dump > ${W}/new.body
    check "${NAME} ${d}: the export of the rebuilt day = the source export ($(wc -l < ${W}/src.body) lines)" "cmp -s ${W}/src.body ${W}/new.body"
    if [ "${kind}" = n ] && [ -f "${OSAdb}/news/store/${d}/news.jsonl" ]; then
      "${BIN}" --parity "${d}" ${O} 2>&1 | sed "s#${R}#ROOT#g" >${W}/par.out; rc=${PIPESTATUS[0]}
      # the export was taken at the day's close and the JSONL may have grown since (late lines: items missing vs the
      # JSONL), so the check is what an export cannot change: nothing extra, every item routed once, in one story
      check "${NAME} ${d}: --parity (vs the JSONL): no extra item, every item routed once in one story" \
        "grep -q '\"items_extra_vs_jsonl\":0' ${W}/par.out && grep -q '\"items_routed_more_than_once\":0' ${W}/par.out && grep -q '\"items_not_in_exactly_one_story\":0' ${W}/par.out && grep -q '\"items_in_the_wrong_branch\":0' ${W}/par.out"
    fi
    # the query list: event ids, symbols and hot keys of the day (from the export)
    L=${W}/${NAME}_${d}.queries
    awk -F'\t' 'NR%97==1 { if(match($3, /event_id="[^"]*"/)) print "event\t" substr($3, RSTART+10, RLENGTH-11) }' ${W}/src.body | head -40 > ${L}
    grep -o 'symbol="[A-Z.]\{1,8\}"' ${W}/src.body | sort | uniq -c | sort -rn | awk '{print $2}' | head -25 |
      sed 's/symbol="\(.*\)"/symbol\t\1/' >> ${L}
    grep -o 'ticker="[A-Z.]\{1,8\}"' ${W}/src.body | sort | uniq -c | sort -rn | awk '{print $2}' | head -10 |
      sed 's/ticker="\(.*\)"/symbol\t\1/' >> ${L}
    if [ "${kind}" = n ]; then
      grep '^HotEntry' ${W}/src.body | grep -o 'key="[0-9a-f]\{16\}:[A-Z.]*"' | head -15 | sed 's/key="\(.*\)"/hot\t\1/' >> ${L}
      grep -o 'symbol="[A-Z.]\{1,8\}"' ${W}/src.body | sort -u | head -8 | sed 's/symbol="\(.*\)"/stories\t\1/' >> ${L}
      printf 'world\t-\n' >> ${L}
    fi
    sort -u ${L} -o ${L}
    queries "${BIN}" "${R}" "${d}" ${kind} ${L} > ${W}/q.new
    nq=$(grep -c '^## [a-z]' ${W}/q.new); nrows=$(grep -vc '^##' ${W}/q.new)
    check "${NAME} ${d}: ${nq} queries answered (${nrows} rows, every rc 0)" "[ ${nq} -gt 0 ] && ! grep -q '^## rc [^0]' ${W}/q.new && [ ${nrows} -gt 0 ]"
    check "${NAME} ${d}: every event query finds its object" "! awk '/^## event/{e=1;next} /^## rc/{if(e&&!n)bad=1;e=0;n=0;next} {if(e)n++} END{exit bad?0:1}' ${W}/q.new"
    # ---- 2. cross-language: Python reads the C++ indexes, C++ reads Python's ----
    python3 "${PY}" dump "${DD}" > ${W}/py.keys 2>${W}/py.err; rc=$?
    "${NEWS}" --keys "${d}" $(nopts "${R}") > ${W}/cpp.keys 2>${W}/cpp.err
    check "${NAME} ${d}: Python BTree(path, 40) range()/count() = the C++ index walk ($(grep -vc '^#' ${W}/py.keys) keys)" \
      "[ ${rc} -eq 0 ] && [ -s ${W}/py.keys ] && cmp -s ${W}/py.keys ${W}/cpp.keys"
    PD=$(ddir "${RP}" "${d}")
    rm -rf "${PD}"; mkdir -p "$(dirname "${PD}")"; cp -r "${DD}" "${PD}"; rm -f "${PD}"/*.btx
    python3 "${PY}" rewrite "${DD}" "${PD}" > ${W}/pyw.out 2>&1
    check "${NAME} ${d}: the three indexes written again by Python" "[ \$(grep -c 'written by Python' ${W}/pyw.out) -eq 3 ]"
    "${NEWS}" --keys "${d}" $(nopts "${RP}") > ${W}/cpp_py.keys 2>&1
    check "${NAME} ${d}: the C++ walk of Python's indexes = the C++ ones" "cmp -s ${W}/cpp.keys ${W}/cpp_py.keys"
    OP=$(opts ${kind} "${RP}")
    "${BIN}" --check "${d}" ${OP} $( [ "${kind}" = n ] && echo --no-links ) >${W}/chkp.out 2>&1
    check "${NAME} ${d}: --check sound on Python's indexes" "grep -q 'sound (' ${W}/chkp.out"
    queries "${BIN}" "${RP}" "${d}" ${kind} ${L} > ${W}/q.py
    check "${NAME} ${d}: the C++ queries on Python's indexes = on the C++ ones" "cmp -s ${W}/q.new ${W}/q.py"
    # ---- the version 1 binaries: the same rows ----
    if [ -n "${OB}" ]; then
      OD=$(ddir "${RO}" "${d}")
      rm -rf "${OD}"; mkdir -p "$(dirname "${OD}")"
      OO=$(opts ${kind} "${RO}" "${OLDVAR}")
      "${OB}" --import "${d}" --from "${SRC}" --into "${OD}" ${OO} >/dev/null 2>&1
      queries "${OB}" "${RO}" "${d}" ${kind} ${L} "${OLDVAR}" > ${W}/q.old
      check "${NAME} ${d}: the queries = the version 1 binary's on its own store" "cmp -s ${W}/q.old ${W}/q.new"
      [ -f ${W}/q.old ] && ! cmp -s ${W}/q.old ${W}/q.new && diff ${W}/q.old ${W}/q.new | head -6
      if [ "${kind}" = n ]; then
        "${OB}" --check "${d}" ${OO} 2>&1 | grep 'links {' | sed 's/"seconds":[0-9.e+-]*//; s#'"${RO}"'#ROOT#g' > ${W}/lk.old
        "${BIN}" --check "${d}" ${O} 2>&1 | grep 'links {' | sed 's/"seconds":[0-9.e+-]*//; s#'"${R}"'#ROOT#g' > ${W}/lk.new
        check "${NAME} ${d}: the link report (IdIndex) = the version 1 binary's" "[ -s ${W}/lk.new ] && cmp -s ${W}/lk.old ${W}/lk.new"
        if [ -f "${OSAdb}/news/store/${d}/news.jsonl" ]; then
          "${OB}" --parity "${d}" ${OO} 2>&1 | sed "s#${RO}#ROOT#g" > ${W}/par.old
          check "${NAME} ${d}: --parity = the version 1 binary's" "[ -s ${W}/par.out ] && cmp -s ${W}/par.old ${W}/par.out"
        fi
      fi
      # ---- 3a. a real version 1 day: refused by the new readers ----
      "${BIN}" --check "${d}" ${OO} $( [ "${kind}" = n ] && echo --no-links ) >${W}/v1.out 2>&1; rc=$?
      check "${NAME} ${d}: the version 1 binary's day is refused by --check (rc ${rc})" "[ ${rc} -ne 0 ] && grep -q 'old index layout' ${W}/v1.out"
      queries "${BIN}" "${RO}" "${d}" ${kind} ${L} "${OLDVAR}" > ${W}/q.v1
      check "${NAME} ${d}: the version 1 day answers no query rows" "[ \$(grep -vc '^##' ${W}/q.v1) -eq 0 ]"
    fi
    # ---- 3b. a day marked version 1: refused by every reader and the writer ----
    XD=$(ddir "${RX}" "${d}")
    rm -rf "${XD}"; mkdir -p "$(dirname "${XD}")"; cp -r "${DD}" "${XD}"
    python3 "${PY}" old-layout "${XD}" >/dev/null
    OX=$(opts ${kind} "${RX}")
    for m in --check --dump --stats --roundtrip --export; do
      "${BIN}" ${m} "${d}" ${OX} $( [ "${m}" = --check ] && [ "${kind}" = n ] && echo --no-links ) $( [ "${m}" = --export ] && echo --to ${W}/x.txt ) >${W}/x.out 2>&1; rc=$?
      check "${NAME} ${d}: a version 1 day: ${m} refused (rc ${rc})" "[ ${rc} -ne 0 ] && grep -q 'old index layout' ${W}/x.out"
    done
    queries "${BIN}" "${RX}" "${d}" ${kind} ${L} > ${W}/q.x
    check "${NAME} ${d}: a version 1 day: no query rows" "[ \$(grep -vc '^##' ${W}/q.x) -eq 0 ]"
    "${NEWS}" --keys "${d}" $(nopts "${RX}") >${W}/x.out 2>&1; rc=$?
    check "${NAME} ${d}: a version 1 day: --keys refused" "[ ${rc} -ne 0 ] && grep -q 'old index layout' ${W}/x.out"
    if [ "${kind}" = n ]; then
      "${BIN}" --fill-reactions "${d}" ${OX} >${W}/x.out 2>&1
      check "${NAME} ${d}: a version 1 day: the writer will not open it" "grep -q 'old index layout' ${W}/x.out"
      check "${NAME} ${d}: a version 1 day: the writer left it version 1" "python3 -c 'import struct,sys; m,v=struct.unpack(\"<II\",open(\"${XD}/commit.bin\",\"rb\").read(8)); sys.exit(0 if v==1 else 1)'"
      "${BIN}" --import "${d}" --from "${SRC}" --into "${XD}" ${OX} >${W}/x.out 2>&1; rc=$?
      check "${NAME} ${d}: an --import over the version 1 day is refused (it is moved aside first)" "[ ${rc} -ne 0 ]"
    fi
  done
done

echo "passed ${pass}, failed ${fail}"
[ ${fail} -eq 0 ]
