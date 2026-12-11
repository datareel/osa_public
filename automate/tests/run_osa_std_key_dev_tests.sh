#!/bin/bash
# run_osa_std_key_dev_tests.sh - DEV's own C++ copies of PROD's stores are on PROD's standard index key
# (cpp/osa_ingest/osa_std_key.h, synced from osa_prod 11/21/2026). For each store a day is imported from the SAME
# export by DEV's binary (cpp/bin here) and by PROD's binary (OSA_STD_KEY_PROD_BIN, read only), and:
#   1. --dump of the DEV day = --dump of the PROD day, byte for byte
#   2. --keys of the DEV day = --keys of the PROD day, byte for byte (every index entry: 40 key bytes + value)
#   3. each binary reads the other's day: DEV's --keys/--dump of PROD's day = PROD's own (and the other way)
#   4. the commit block says the PROD store version (news + news learning + learning + forecast: 2)
# News: PROD's news build has the story vectors (news-vectors, OSA_NEWS_VECTORS, PROD only): its MarketStory and
# WorldEvent bodies carry a fixed vector member (all zero without a vector) and the day has market.vix / world.vix.
# DEV's news objects have no vector member, so a PROD news object is longer and the addresses after the first story
# root move. For news, then: the --dump rows are byte for byte (DEV's own export of the day as the one input, as
# PROD's live export holds vectors DEV drops), the --keys rows compare the index and the 40 key bytes of every entry
# byte for byte, and the values (addresses) must name the same object in each day (the --dump of each day is the
# same), not the same byte offset; the .btx files are compared for the other stores only.
# osa_news_learn_db has no --keys: its days are walked by osa_news_db --keys (the same index layer, news_store.h).
#   5. with OSA_STD_KEY_OLD_BIN (a folder with DEV binaries built from master before the sync, the 48-byte key): the
#      old binary's day is refused by the new DEV binary ("old index layout"), never misread, and
#   6. (news, news learning) automate/osa_news_db_stdkey_rebuild.sh: a dry run changes nothing, --apply makes the old
#      day version 2 with the same --dump as the old binary's, the old folder kept in ROOT.v1-old
# Stores: osa_news_db (news), osa_news_learn_db (news learning), osa_learn_db (learning), osa_forecast_db (forecast).
# The realtime, pattern and runner-learning stores are covered by run_osa_std_key_realtime_tests.sh,
# run_osa_std_key_patterns_tests.sh and run_osa_std_key_learn_ingest_tests.sh with OLD_BIN.
# Fixtures: OSA_STD_KEY_DEV_FIXTURES (news/, news_learn/, learning/, forecast/ each with YYYY/MM/DD.txt[.gz]), else
# the newest closed day of each is COPIED (read only) from OSA_STD_KEY_DATA (default $HOME/osa_data)/db/*/export.
# Writes only into its scratch folder (OSA_STD_KEY_SCRATCH, else a mktemp folder removed at the end).
#   automate/tests/run_osa_std_key_dev_tests.sh
#   OSA_STD_KEY_PROD_BIN=/path/osa_prod/cpp/bin OSA_STD_KEY_OLD_BIN=/path/old automate/tests/run_osa_std_key_dev_tests.sh

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$(cd "${HERE}/../.." && pwd)
DEV=${REPO}/cpp/bin
PROD=${OSA_STD_KEY_PROD_BIN:-${HOME}/git/osa_prod/cpp/bin}
OLD=${OSA_STD_KEY_OLD_BIN:-}
SRC=${OSA_STD_KEY_DATA:-${HOME}/osa_data}
for b in osa_news_db osa_news_learn_db osa_learn_db osa_forecast_db; do
  [ -x "${DEV}/${b}" ] || { echo "FAIL no ${DEV}/${b}: build cpp first (make ${b} in cpp/build)"; exit 1; }
  [ -x "${PROD}/${b}" ] || { echo "FAIL no PROD ${PROD}/${b}: set OSA_STD_KEY_PROD_BIN to a built osa_prod cpp/bin"; exit 1; }
done
if [ -n "${OSA_STD_KEY_SCRATCH:-}" ]; then W=${OSA_STD_KEY_SCRATCH}/dev; rm -rf "${W}"; mkdir -p "${W}"
else W=$(mktemp -d); trap 'rm -rf "${W}"' EXIT; fi
for v in $(env | sed -n 's/^\(OSA[A-Za-z0-9_]*\|OSAdata\|OSAvar\|OSAdb\)=.*/\1/p'); do
  case "${v}" in OSA_STD_KEY_*) ;; *) unset "${v}";; esac
done
export TZ=America/New_York OSA_DATA=${W}/data OSAdata=${W}/data
export OSA_NEWS_DB_TEST_EXPORTS=${W}
mkdir -p "${OSA_DATA}"
pass=0; fail=0
ok()  { echo "ok   $1"; pass=$((pass+1)); }
bad() { echo "FAIL $1"; fail=$((fail+1)); }
check() { if eval "$2"; then ok "$1"; else bad "$1"; fi; }
today=$(date +%F)

# ---- fixtures: the newest closed day's export of each store ----
F=${OSA_STD_KEY_DEV_FIXTURES:-${W}/fixtures}
newest() {   # $1 = export folder -> the newest closed day with a plain DD.txt[.gz]
  (cd "$1" 2>/dev/null && ls */*/??.txt* 2>/dev/null) | sed -n 's#^\(....\)/\(..\)/\(..\)\.txt\(\.gz\)\{0,1\}$#\1-\2-\3#p' |
    awk -v t="${today}" '$0 < t' | sort -u | tail -n 1
}
fixture() {  # $1 = store name -> prints "DAY FILE"
  local s=$1 d f
  if [ -z "${OSA_STD_KEY_DEV_FIXTURES:-}" ]; then
    d=$(newest "${SRC}/db/${s}/export")
    [ -n "${d}" ] || return 1
    for f in "${SRC}/db/${s}/export/${d:0:4}/${d:5:2}/${d:8:2}.txt.gz" "${SRC}/db/${s}/export/${d:0:4}/${d:5:2}/${d:8:2}.txt"; do
      [ -f "${f}" ] && { mkdir -p "${F}/${s}/${d:0:4}/${d:5:2}"; cp "${f}" "${F}/${s}/${d:0:4}/${d:5:2}/"; break; }
    done
  fi
  d=$(newest "${F}/${s}")
  [ -n "${d}" ] || return 1
  f=$(ls "${F}/${s}/${d:0:4}/${d:5:2}/${d:8:2}".txt* | head -n 1)
  echo "${d} ${f}"
}
ver() { python3 -c 'import struct,sys; print(struct.unpack("<II", open(sys.argv[1], "rb").read(8))[1])' "$1" 2>/dev/null; }
ddir() { echo "$1/${2:0:4}/${2:5:2}/${2:8:2}"; }

# ---- the runners: $1 = bin folder, $2 = side (a scratch root), then the arguments ----
news()   { local b=$1 s=$2; shift 2; "${b}/osa_news_db" --data "${OSA_DATA}" --var "${W}/${s}/var" --db "${W}/${s}/db" \
             --out "${W}/${s}/news" --root "${W}/no_realtime" "$@"; }
nlearn() { local b=$1 s=$2; shift 2; "${b}/osa_news_learn_db" --data "${OSA_DATA}" --var "${W}/${s}/var" --db "${W}/${s}/db" \
             --out "${W}/${s}/news_learn" --learn "${W}/no_learn" "$@"; }
learn()  { local b=$1 s=$2; shift 2; "${b}/osa_learn_db" --data "${OSA_DATA}" --out "${W}/${s}/learning" --exports "${W}/${s}/lexp" "$@"; }
fcast()  { local b=$1 s=$2; shift 2; "${b}/osa_forecast_db" --data "${OSA_DATA}" --var "${W}/${s}/var" --db "${W}/${s}/db" "$@"; }
dayof()  {   # $1 = store, $2 = side, $3 = day -> the day folder
  case "$1" in
    news) ddir "${W}/$2/news" "$3";; news_learn) ddir "${W}/$2/news_learn" "$3";;
    learning) ddir "${W}/$2/learning" "$3";; forecast) ddir "${W}/$2/var/osa_forecast/oodb" "$3";;
  esac
}
run() {      # $1 = store, $2 = bin folder, $3 = side, then the arguments
  local st=$1 b=$2 s=$3; shift 3
  case "${st}" in news) news "${b}" "${s}" "$@";;
                  news_learn) if [ "$1" = --keys ]; then "${b}/osa_news_db" --data "${OSA_DATA}" --var "${W}/${s}/var" \
                                --db "${W}/${s}/db" --out "${W}/${s}/news_learn" --root "${W}/no_realtime" "$@"
                              else nlearn "${b}" "${s}" "$@"; fi;;
                  learning) learn "${b}" "${s}" "$@";; forecast) fcast "${b}" "${s}" "$@";; esac
}
import() {   # $1 = store, $2 = bin folder, $3 = side, $4 = day, $5 = export file
  local dd; dd=$(dayof "$1" "$3" "$4")
  rm -rf "${dd}"; mkdir -p "$(dirname "${dd}")"
  case "$1" in
    forecast) run "$1" "$2" "$3" --import "$4" --from "$5";;
    *)        run "$1" "$2" "$3" --import "$4" --from "$5" --into "${dd}";;
  esac
}
dumpof() {   # the store's full dump of a day (the forecast DB: its export, the --show narratives)
  case "$1" in
    forecast) local st=$1 b=$2 s=$3 d=$4 o=${W}/fx_$3_$(basename "$2").txt
              run "${st}" "${b}" "${s}" --export "${d}" --out "${o}" >/dev/null 2>&1 && cat "${o}"
              run "${st}" "${b}" "${s}" --show "${d}";;
    *) run "$1" "$2" "$3" --dump "$4";;
  esac
}

for st in news news_learn learning forecast; do
  read -r d exp < <(fixture "${st}") || true
  [ -n "${d:-}" ] && [ -f "${exp:-}" ] || { bad "${st}: no export fixture (${SRC}/db/${st}/export)"; continue; }
  if [ "${st}" = news ]; then          # PROD's export (with PROD's story vectors): the same key bytes
    import news "${DEV}" devp "${d}" "${exp}" >${W}/imp.out 2>&1 && import news "${PROD}" prodp "${d}" "${exp}" >>${W}/imp.out 2>&1
    check "news ${d}: PROD's export imported by DEV and by PROD" "[ $? -eq 0 ]"
    run news "${DEV}" devp --keys "${d}" | cut -f1,2 > ${W}/kp.dev 2>&1
    run news "${PROD}" prodp --keys "${d}" | cut -f1,2 > ${W}/kp.prod 2>&1
    check "news ${d}: PROD's export: the key bytes DEV = PROD ($(grep -vc '^#' ${W}/kp.dev) keys)" \
      "[ -s ${W}/kp.dev ] && cmp -s ${W}/kp.dev ${W}/kp.prod"
    # the one input for the byte-for-byte rows: DEV's export of that day (gzipped when zlib is there: .txt.gz)
    run news "${DEV}" devp --export "${d}" --to "${W}/news_dev_export.txt" >${W}/exp.out 2>&1
    exp=$(ls "${W}"/news_dev_export.txt* 2>/dev/null | head -n 1)
    check "news ${d}: DEV's export of the day (no story vectors)" "[ -s \"${exp}\" ] && ! gzip -dcf \"${exp}\" | grep -q ' vector=\"'"
  fi
  # 1-2. one export, two builds
  import "${st}" "${DEV}" dev "${d}" "${exp}" >${W}/imp_dev.out 2>&1; rc=$?
  check "${st} ${d}: DEV --import" "[ ${rc} -eq 0 ]"
  [ ${rc} -eq 0 ] || { tail -3 ${W}/imp_dev.out; continue; }
  import "${st}" "${PROD}" prod "${d}" "${exp}" >${W}/imp_prod.out 2>&1; rc=$?
  check "${st} ${d}: PROD --import" "[ ${rc} -eq 0 ]"
  [ ${rc} -eq 0 ] || { tail -3 ${W}/imp_prod.out; continue; }
  DD=$(dayof "${st}" dev "${d}"); PD=$(dayof "${st}" prod "${d}")
  check "${st} ${d}: DEV day is store version 2 (as PROD: $(ver "${PD}/commit.bin"))" \
    "[ \"\$(ver ${DD}/commit.bin)\" = 2 ] && [ \"\$(ver ${DD}/commit.bin)\" = \"\$(ver ${PD}/commit.bin)\" ]"
  dumpof "${st}" "${DEV}" dev "${d}" > ${W}/${st}.dev.dump 2>&1
  dumpof "${st}" "${PROD}" prod "${d}" > ${W}/${st}.prod.dump 2>&1
  check "${st} ${d}: --dump DEV = PROD byte for byte ($(wc -l < ${W}/${st}.dev.dump) lines)" \
    "[ -s ${W}/${st}.dev.dump ] && cmp -s ${W}/${st}.dev.dump ${W}/${st}.prod.dump"
  cmp -s ${W}/${st}.dev.dump ${W}/${st}.prod.dump || diff ${W}/${st}.dev.dump ${W}/${st}.prod.dump | head -6
  run "${st}" "${DEV}" dev --keys "${d}" > ${W}/${st}.dev.keys 2>${W}/k.err; rc1=$?
  run "${st}" "${PROD}" prod --keys "${d}" > ${W}/${st}.prod.keys 2>>${W}/k.err; rc2=$?
  if [ "${st}" = news ]; then
    check "news ${d}: --keys DEV = PROD, index + 40 key bytes byte for byte ($(wc -l < ${W}/${st}.dev.keys) entries)" \
      "[ ${rc1} -eq 0 ] && [ ${rc2} -eq 0 ] && [ -s ${W}/${st}.dev.keys ] && cmp -s <(cut -f1,2 ${W}/${st}.dev.keys) <(cut -f1,2 ${W}/${st}.prod.keys)"
    # the values: the same objects in the same order (each address ranked within its day)
    rank() { awk -F'\t' '!/^#/ {print $3}' "$1" | sort -n -u | awk '{print $1 "\t" NR}' > "$1.rank"
             awk -F'\t' 'NR==FNR {r[$1]=$2; next} !/^#/ {print $1 "\t" $2 "\t" r[$3]}' "$1.rank" "$1"; }
    check "news ${d}: --keys DEV = PROD, every value names the same object (address rank)" \
      "cmp -s <(rank ${W}/${st}.dev.keys) <(rank ${W}/${st}.prod.keys)"
  else
    check "${st} ${d}: --keys DEV = PROD byte for byte ($(wc -l < ${W}/${st}.dev.keys) entries)" \
      "[ ${rc1} -eq 0 ] && [ ${rc2} -eq 0 ] && [ -s ${W}/${st}.dev.keys ] && cmp -s ${W}/${st}.dev.keys ${W}/${st}.prod.keys"
  fi
  check "${st} ${d}: every key is 40 bytes" \
    "awk -F'\t' '!/^#/ && length(\$2) != 80 { bad=1 } END { exit bad }' ${W}/${st}.dev.keys"
  if [ "${st}" != news ]; then
    nb=0; nd=0
    for f in "${DD}"/*.btx; do nb=$((nb+1)); cmp -s "${f}" "${PD}/$(basename "${f}")" || nd=$((nd+1)); done
    check "${st} ${d}: the ${nb} .btx files DEV = PROD byte for byte" "[ ${nb} -gt 0 ] && [ ${nd} -eq 0 ]"
  fi
  # 3. each reads the other's day
  rm -rf "${W}/xd" "${W}/xp"; mkdir -p "$(dirname "$(dayof "${st}" xd "${d}")")" "$(dirname "$(dayof "${st}" xp "${d}")")"
  cp -a "${PD}" "$(dayof "${st}" xd "${d}")"; cp -a "${DD}" "$(dayof "${st}" xp "${d}")"
  run "${st}" "${DEV}" xd --keys "${d}" > ${W}/x1.keys 2>&1
  run "${st}" "${PROD}" xp --keys "${d}" > ${W}/x2.keys 2>&1
  check "${st} ${d}: DEV reads PROD's day (--keys) and PROD reads DEV's day (--keys)" \
    "cmp -s ${W}/x1.keys ${W}/${st}.prod.keys && cmp -s ${W}/x2.keys ${W}/${st}.dev.keys"
  dumpof "${st}" "${DEV}" xd "${d}" > ${W}/x1.dump 2>&1
  check "${st} ${d}: DEV --dump of PROD's day = PROD's own" "cmp -s ${W}/x1.dump ${W}/${st}.prod.dump"
  # 5. the old layout (DEV before the sync) is refused
  if [ -n "${OLD}" ]; then
    import "${st}" "${OLD}" old "${d}" "${exp}" >/dev/null 2>&1
    OD=$(dayof "${st}" old "${d}")
    check "${st} ${d}: the old DEV binary wrote version 1" "[ \"\$(ver ${OD}/commit.bin)\" = 1 ]"
    run "${st}" "${DEV}" old --keys "${d}" > ${W}/o.out 2>&1; rc=$?
    check "${st} ${d}: the old layout is refused by the new DEV binary (rc ${rc})" "[ ${rc} -ne 0 ] && grep -qi 'old index layout\|is version 1' ${W}/o.out"
    if [ "${st}" = news ] || [ "${st}" = news_learn ]; then
      kind=news; [ "${st}" = news_learn ] && kind=learn
      ORT=$(dirname "$(dirname "$(dirname "${OD}")")")
      run "${st}" "${OLD}" old --dump "${d}" > ${W}/old.dump 2>&1
      env OSA_DATA="${OSA_DATA}" OSAvar="${W}/old/var" OSAdb="${W}/old/db" \
        bash "${REPO}/automate/osa_news_db_stdkey_rebuild.sh" ${kind} "${ORT}" "${OLD}" "${DEV}" > ${W}/rb.out 2>&1; rc=$?
      check "${st} ${d}: the rebuild script's dry run lists the day and changes nothing" \
        "[ ${rc} -eq 0 ] && grep -q 'DRY RUN' ${W}/rb.out && grep -q '${d}: version 1: would' ${W}/rb.out && [ \"\$(ver ${OD}/commit.bin)\" = 1 ]"
      env OSA_DATA="${OSA_DATA}" OSAvar="${W}/old/var" OSAdb="${W}/old/db" \
        bash "${REPO}/automate/osa_news_db_stdkey_rebuild.sh" ${kind} "${ORT}" "${OLD}" "${DEV}" --apply > ${W}/rb.out 2>&1; rc=$?
      run "${st}" "${DEV}" old --dump "${d}" > ${W}/rb.dump 2>&1
      check "${st} ${d}: --apply rebuilt the day as version 2, the same --dump, the old folder kept" \
        "[ ${rc} -eq 0 ] && grep -q '1 rebuilt, 0 failed' ${W}/rb.out && [ \"\$(ver ${OD}/commit.bin)\" = 2 ] && cmp -s <(grep -v '^#' ${W}/old.dump) <(grep -v '^#' ${W}/rb.dump) && [ -f ${ORT}.v1-old/${d:0:4}/${d:5:2}/${d:8:2}/commit.bin ]"
    fi
  fi
done

echo "passed ${pass}, failed ${fail}"
[ ${fail} -eq 0 ]
