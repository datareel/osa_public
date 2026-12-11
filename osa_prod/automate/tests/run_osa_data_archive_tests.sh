#!/bin/bash
# Offline tests of automate/osa_data_archive.sh on a scratch data tree (never the live ~/osa_data).
#   bash automate/tests/run_osa_data_archive_tests.sh

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

HERE=$(cd "$(dirname "$0")" && pwd)
ARC=${HERE}/../osa_data_archive.sh
W=$(mktemp -d); trap 'rm -rf ${W}' EXIT
pass=0; fail=0
ok()  { echo "ok   $1"; pass=$((pass+1)); }
bad() { echo "FAIL $1"; fail=$((fail+1)); }
expect() { local want=$1; shift; local what=$1; shift; "$@" > ${W}/out 2>&1; local rc=$?
    [ ${rc} -eq ${want} ] && ok "${what}" || { bad "${what} (rc ${rc}, want ${want})"; sed 's/^/     /' ${W}/out; }; }

D=${W}/osa_data; A=${W}/osa_data_archive
export OSAdata=${D} OSA_DATA=${D} OSAlogs=${W}/logs OSA_DATA_ARCHIVE=${A} OSA_SYNC_LIST=${W}/sync.sh OSA_ARCHIVE_LIST=${W}/list
printf '# test list\nresearch   # a folder\ncores/old  # a folder with its own archive inside\nnotes.txt  # a file\nmissing/path\n../escape\n' > ${W}/list
mkdir -p ${D}/screeners/sip/reports/archive/history ${D}/all_stocks/AAA/archive ${D}/var/osa_monitor/archive/2026-11-15 \
         ${D}/cores/x/screeners/sip/reports/archive ${D}/logs/archive/20261115 ${D}/empty/archive
echo a > ${D}/screeners/sip/reports/archive/run_1.csv
echo h > ${D}/screeners/sip/reports/archive/history/run_0.csv
echo b > ${D}/all_stocks/AAA/archive/b.csv
echo db > ${D}/var/osa_monitor/archive/2026-11-15/events.gxd
echo c > ${D}/cores/x/screeners/sip/reports/archive/c.csv
echo l > ${D}/logs/archive/20261115/x.log.gz
echo live > ${D}/screeners/sip/reports/live.csv
mkdir -p ${D}/research/db ${D}/cores/old/screeners/sip/reports/archive
echo r > ${D}/research/db/x.zst; echo o > ${D}/cores/old/screeners/sip/reports/archive/o.csv; echo n > ${D}/notes.txt

echo "--- dry run and the mirror gate"
expect 0 "dry run" ${ARC} move
grep -q "would move screeners/sip/reports/archive" ${W}/out && ok "dry run lists the SIP archive" || bad "dry run lists the SIP archive"
grep -q "var/osa_monitor/archive" ${W}/out && bad "excluded DB archive listed" || ok "the realtime DB archive is excluded"
[ -d ${A} ] && bad "dry run created the archive root" || ok "dry run changes nothing"
expect 2 "run without the mirror line: refused" ${ARC} move --run
[ -L ${D}/screeners/sip/reports/archive ] && bad "refused run moved something" || ok "refused run moved nothing"
echo "RsyncMirror ${A}" > ${W}/sync.sh

echo "--- the move"
expect 0 "move --run" ${ARC} move --run
for d in screeners/sip/reports/archive all_stocks/AAA/archive cores/x/screeners/sip/reports/archive; do
    [ -L ${D}/${d} ] && [ "$(readlink ${D}/${d})" = "${A}/${d}" ] && ok "link ${d}" || bad "link ${d}"
done
[ "$(cat ${A}/screeners/sip/reports/archive/history/run_0.csv)" = h ] && ok "nested archive moved with its parent" || bad "nested archive"
for d in var/osa_monitor/archive logs/archive; do [ -d ${D}/${d} ] && [ ! -L ${D}/${d} ] && ok "excluded ${d} untouched" || bad "excluded ${d} untouched"; done
[ -d ${D}/empty/archive ] && [ -L ${D}/empty/archive ] && ok "an empty archive folder becomes a link too" || bad "empty archive folder"
[ "$(cat ${D}/screeners/sip/reports/live.csv)" = live ] && ok "live files stay" || bad "live files stay"
echo new > ${D}/screeners/sip/reports/archive/run_2.csv
[ -f ${A}/screeners/sip/reports/archive/run_2.csv ] && ok "a write through the link lands in the archive root" || bad "write through link"
expect 0 "check" ${ARC} check
expect 0 "second run: nothing to do" ${ARC} move --run
grep -q "moved 0, merged 0, errors 0" ${W}/out && ok "idempotent" || bad "idempotent"

for d in research cores/old notes.txt; do
    [ -L ${D}/${d} ] && [ "$(readlink ${D}/${d})" = "${A}/${d}" ] && ok "listed ${d} linked" || bad "listed ${d} linked"
done
[ "$(cat ${A}/cores/old/screeners/sip/reports/archive/o.csv)" = o ] && ok "listed folder moved whole with its archive" || bad "listed folder archive"
[ -L ${A}/cores/old/screeners/sip/reports/archive ] && bad "a link inside the archive root" || ok "no link inside the archive root"
[ -e ${W}/escape ] || [ -L ${D}/../escape ] && bad "escape path" || ok "a .. path is refused"
[ "$(cat ${D}/research/db/x.zst)" = r ] && ok "reads through the listed link" || bad "reads through the listed link"

echo "--- an archive folder moved before its parent was listed"
mkdir -p ${D}/cores/later/screeners/sip/reports/archive; echo l > ${D}/cores/later/screeners/sip/reports/archive/l.csv
echo k > ${D}/cores/later/keep.txt
OSA_ARCHIVE_LIST=/dev/null ${ARC} move --run > /dev/null 2>&1
echo 'cores/later' >> ${W}/list
expect 0 "list grows: the parent moves too" ${ARC} move --run
[ -L ${D}/cores/later ] && [ "$(cat ${A}/cores/later/keep.txt)" = k ] && [ "$(cat ${A}/cores/later/screeners/sip/reports/archive/l.csv)" = l ] && ok "parent merged over its moved archive" || bad "parent merged over its moved archive"
[ -L ${A}/cores/later/screeners/sip/reports/archive ] && bad "stale link left in the archive root" || ok "no stale link in the archive root"
expect 0 "check after the merge" ${ARC} check

echo "--- a writer re-created a folder: merge"
mkdir -p ${D}/all_stocks/BBB/archive ${A}/all_stocks/BBB/archive
echo same > ${D}/all_stocks/BBB/archive/same.csv;  echo same > ${A}/all_stocks/BBB/archive/same.csv
echo one  > ${D}/all_stocks/BBB/archive/diff.csv;  echo two  > ${A}/all_stocks/BBB/archive/diff.csv
echo new  > ${D}/all_stocks/BBB/archive/only.csv
expect 0 "merge run" ${ARC} move --run
[ -L ${D}/all_stocks/BBB/archive ] && ok "merged folder is a link" || bad "merged folder is a link"
[ "$(cat ${A}/all_stocks/BBB/archive/only.csv)" = new ] && ok "missing file moved" || bad "missing file moved"
[ "$(cat ${A}/all_stocks/BBB/archive/diff.csv)" = two ] && ok "existing file never overwritten" || bad "existing file overwritten"
ls ${A}/all_stocks/BBB/archive/diff.csv.dup_* >/dev/null 2>&1 && ok "different file kept beside it" || bad "different file kept"

echo "--- bad links"
rm -rf ${A}/cores/x/screeners/sip/reports/archive
expect 1 "check finds a dangling link" ${ARC} check
grep -q DANGLING ${W}/out && ok "dangling reported" || bad "dangling reported"
expect 0 "status" ${ARC} status
expect 64 "no command: usage" ${ARC}

echo "--- help, the lock and the shipped list"
expect 0 "--help" ${ARC} --help
grep -q "move \[--run\]" ${W}/out && ok "help names the commands" || bad "help names the commands"
exec 8> ${A}/.osa_data_archive.lock; flock -n 8
expect 2 "a second run while one holds the lock: refused" ${ARC} move --run
grep -q "another osa_data_archive.sh is running" ${W}/out && ok "lock refusal says why" || bad "lock refusal says why"
exec 8>&-
SHIPPED=${HERE}/../osa_data_archive.list
n_list=$(sed -e 's/#.*//' -e 's/[[:space:]]*$//' -e '/^[[:space:]]*$/d' ${SHIPPED} | wc -l)
D2=${W}/osa_data2
sed -e 's/#.*//' -e 's/[[:space:]]*$//' -e 's/^[[:space:]]*//' -e '/^$/d' ${SHIPPED} | while read -r p; do mkdir -p ${D2}/${p}; done
expect 0 "dry run with the shipped list" env -u OSA_ARCHIVE_LIST OSAdata=${D2} OSA_DATA_ARCHIVE=${W}/osa_data2_archive ${ARC} move
grep -q "SKIP bad list path" ${W}/out && bad "the shipped list has a bad path" || ok "every shipped list path is relative"
[ "$(grep -c '^would move' ${W}/out)" -eq "${n_list}" ] && ok "every shipped list path (${n_list}) would move" || bad "shipped list: $(grep -c '^would move' ${W}/out) of ${n_list} would move"
[ -d ${W}/osa_data2_archive ] && bad "dry run created an archive root" || ok "shipped list dry run changes nothing"

echo "${pass} passed, ${fail} failed"
[ ${fail} -eq 0 ]
