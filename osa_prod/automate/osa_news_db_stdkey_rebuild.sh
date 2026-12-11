#!/bin/bash
# Rebuilds the news / news learning days of the OLD index layout (store version 1, osadb::KeyData) as version 2 (the
# standard key, cpp/osa_ingest/osa_std_key.h; cpp/osa_news_db/FORMAT.md "The index key"). For each day folder of
# ROOT whose commit.bin says version 1:
#   1. its text export made by the VERSION 1 binary (--dump: exactly what the day holds, late lines included)
#   2. imported by the version 2 binary into ROOT/YYYY/MM/DD.stdkey (the vectors rebuilt by the import)
#   3. --check (version 2) on it, and its --dump = the version 1 dump (the same objects, byte for byte)
#   4. the version 1 folder moved to ROOT.v1-old/YYYY/MM/DD (kept, never deleted here), DD.stdkey renamed to DD
# DRY RUN by default (lists the days and what it would do); --apply does it. The writers of ROOT must be stopped
# (osa_news_db --follow for the news roots, osa_news_learn_db runs for the learn roots): an --import into the
# writer's folder takes its lock and is refused while it runs.
#   automate/osa_news_db_stdkey_rebuild.sh news|learn ROOT OLD_BIN_DIR NEW_BIN_DIR [--apply] [--days FROM TO]
# Example (news working copies, then the published copies):
#   automate/osa_news_db_stdkey_rebuild.sh news $OSAvar/osa_news_db/oodb /path/v1/bin cpp/bin
#   automate/osa_news_db_stdkey_rebuild.sh news $OSAdb/news/oodb /path/v1/bin cpp/bin
#   automate/osa_news_db_stdkey_rebuild.sh learn $OSAvar/osa_news_db/learn /path/v1/bin cpp/bin
#   automate/osa_news_db_stdkey_rebuild.sh learn $OSAdb/news_learn/oodb /path/v1/bin cpp/bin

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

KIND=$1; ROOT=$2; OLDB=$3; NEWB=$4; shift 4 2>/dev/null
APPLY=0; FROM=0000-00-00; TO=9999-99-99
while [ $# -gt 0 ]; do
  case "$1" in
    --apply) APPLY=1;;
    --days) FROM=$2; TO=$3; shift 2;;
    *) echo "unknown option $1"; exit 2;;
  esac
  shift
done
case "${KIND}" in
  news) PROG=osa_news_db;;
  learn) PROG=osa_news_learn_db;;
  *) echo "usage: $0 news|learn ROOT OLD_BIN_DIR NEW_BIN_DIR [--apply] [--days FROM TO]"; exit 2;;
esac
OLD=${OLDB}/${PROG}; NEW=${NEWB}/${PROG}
[ -d "${ROOT}" ] || { echo "no folder ${ROOT}"; exit 2; }
[ -x "${OLD}" ] && [ -x "${NEW}" ] || { echo "need ${OLD} (version 1) and ${NEW} (version 2)"; exit 2; }
ROOT=$(cd "${ROOT}" && pwd)
DATA=${OSA_DATA:-${OSAdata:-${HOME}/osa_data}}
VAR=${OSAvar:-${DATA}/var}
DB=${OSAdb:-${DATA}/db}
O="--data ${DATA} --var ${VAR} --db ${DB} --out ${ROOT}"
TMP=$(mktemp -d)
trap 'rm -rf "${TMP}"' EXIT
version() { python3 -c 'import struct,sys; print(struct.unpack("<II", open(sys.argv[1], "rb").read(8))[1])' "$1/commit.bin" 2>/dev/null; }
[ ${APPLY} -eq 1 ] && echo "APPLY: ${KIND} ${ROOT}" || echo "DRY RUN (add --apply to rebuild): ${KIND} ${ROOT}"
n=0; done_=0; failed=0
for dd in "${ROOT}"/[0-9][0-9][0-9][0-9]/[0-9][0-9]/[0-9][0-9]; do
  [ -f "${dd}/objects.gxd" ] || continue
  rel=${dd#${ROOT}/}; day=${rel:0:4}-${rel:5:2}-${rel:8:2}
  [[ "${day}" < "${FROM}" || "${day}" > "${TO}" ]] && continue
  v=$(version "${dd}")
  [ "${v}" = 1 ] || { echo "${day}: version ${v:-?}: left as it is"; continue; }
  n=$((n+1))
  if [ ${APPLY} -eq 0 ]; then echo "${day}: version 1: would dump (v1), import into ${rel}.stdkey (v2), check, move the v1 folder to ${ROOT}.v1-old/${rel}"; continue; fi
  t0=$(date +%s)
  stage=${dd}.stdkey
  rm -rf "${stage}"
  { "${OLD}" --dump "${day}" ${O} > "${TMP}/v1.txt" 2>"${TMP}/err" && head -1 "${TMP}/v1.txt" | grep -q '^#' ; } ||
    { echo "${day}: FAILED: the version 1 dump: $(tail -1 "${TMP}/err")"; failed=$((failed+1)); continue; }
  "${NEW}" --import "${day}" --from "${TMP}/v1.txt" --into "${stage}" ${O} >"${TMP}/imp" 2>&1 ||
    { echo "${day}: FAILED: the import: $(tail -1 "${TMP}/imp")"; rm -rf "${stage}"; failed=$((failed+1)); continue; }
  mkdir -p "${ROOT}.v1-old/${rel%/*}"
  [ -e "${ROOT}.v1-old/${rel}" ] && { echo "${day}: FAILED: ${ROOT}.v1-old/${rel} exists"; rm -rf "${stage}"; failed=$((failed+1)); continue; }
  # the swap: the v1 folder aside, the staged one in; checked in place, swapped back on a failure
  mv "${dd}" "${ROOT}.v1-old/${rel}" && mv "${stage}" "${dd}" || { echo "${day}: FAILED: the swap"; failed=$((failed+1)); continue; }
  ok=1
  [ "$(version "${dd}")" = 2 ] || ok=0
  "${NEW}" --check "${day}" ${O} $( [ "${KIND}" = news ] && echo --no-links ) >"${TMP}/chk" 2>&1 && grep -q 'sound (' "${TMP}/chk" || ok=0
  "${NEW}" --dump "${day}" ${O} 2>/dev/null | grep -v '^#' > "${TMP}/v2.body"
  grep -v '^#' "${TMP}/v1.txt" | cmp -s - "${TMP}/v2.body" || ok=0
  if [ ${ok} -eq 1 ]; then
    done_=$((done_+1)); echo "${day}: rebuilt as version 2 in $(( $(date +%s) - t0 )) s ($(grep -vc '^#' "${TMP}/v2.body") objects; v1 kept in ${ROOT}.v1-old/${rel})"
  else
    rm -rf "${dd}"; mv "${ROOT}.v1-old/${rel}" "${dd}"
    echo "${day}: FAILED: the rebuilt day did not check (put back as version 1): $(tail -1 "${TMP}/chk")"; failed=$((failed+1))
  fi
done
echo "${KIND} ${ROOT}: ${n} version 1 day(s), ${done_} rebuilt, ${failed} failed"
[ ${failed} -eq 0 ]
