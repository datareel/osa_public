#!/bin/bash
# run_osa_journal_export_tests.sh - cpp/bin/osa_journal export|packet (cpp/osa_ops/journal_export.h) and
# automate/osa_journal_export.sh against the outputs of osa_public's journal_export.py on the same fixture (recorded
# 11/21 in automate/tests/journal_export/expected/, no Python needed): a paper day, a night ledger and a core's
# virtual day (managers.off) with a win, a loss, an open trade, a loss review (two lines of one id), notes, a depth
# line and a shadow with book fields (never copied), a torn line. Every stdout, rc, Word part and packet must be
# equal. The packets' bars come from journal_export/bars.json (OSA_JOURNAL_BARS_FILE; no network), the commit at
# entry from a missing repo (''). Writes only under a mktemp folder. Exit 0 all equal.
#   automate/tests/run_osa_journal_export_tests.sh

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$(cd "${HERE}/../.." && pwd)
FX=${HERE}/journal_export
BIN=${REPO}/cpp/bin/osa_journal
[ -x "${BIN}" ] || { echo "FAIL no ${BIN}: build cpp first (cmake --build cpp/build --target osa_journal)"; exit 1; }
T=$(mktemp -d /tmp/osa_journal_export_test.XXXXXX)
trap 'rm -rf "${T:?}"' EXIT
pass=0; fail=0
ok()  { echo "ok   $1"; pass=$((pass+1)); }
bad() { echo "FAIL $1"; fail=$((fail+1)); }
for v in $(env | sed -n 's/^\(OSA[A-Za-z0-9_]*\|OSAdata\|APCA_[A-Z0-9_]*\)=.*/\1/p'); do unset "${v}"; done
export TZ=America/New_York OSA_JOURNAL_BARS_FILE=${FX}/bars.json OSA_REPO=/nonexistent/repo

# case NAME ARGS...: a fresh copy of the data, the C++ run, then stdout + rc and the written files against expected/NAME
case_() {
    local name=$1; shift
    local work=${T}/work_${name} got=${T}/got_${name}
    rm -rf "${work}" "${got}"; cp -r ${FX}/data "${work}"; mkdir -p "${got}"
    { "${BIN}" "$@" --data "${work}" 2>&1; echo "rc=$?"; } | sed "s|$(realpath "${work}")|DATA|g; s|${work}|DATA|g" > ${got}/${name}.out
    if [ -d "${work}/journal/exports" ]; then
        for d in "${work}"/journal/exports/*.docx; do
            local rel=${d#${work}/}
            mkdir -p "${got}/${name}/${rel}.d"
            unzip -tq "${d}" > /dev/null 2>&1 || { bad "${name}: ${rel##*/} is not a valid zip"; continue; }
            (cd "${got}/${name}/${rel}.d" && unzip -q "${d}")
        done
    fi
    if [ -d "${work}/journal/packets" ]; then
        (cd "${work}" && find journal/packets -type f) | while read f; do
            mkdir -p "$(dirname "${got}/${name}/${f}")"
            sed "s|$(realpath "${work}")|DATA|g; s|${work}|DATA|g" "${work}/${f}" > "${got}/${name}/${f}"
        done
    fi
    local diffs
    diffs=$(diff ${FX}/expected/${name}.txt ${got}/${name}.out)
    if [ -d ${FX}/expected/${name} ]; then
        # every expected file equal (the constant Word parts are kept once, under export_all)
        diffs+=$( (cd ${FX}/expected/${name} && find . -type f) | while read f; do diff -q "${FX}/expected/${name}/${f}" "${got}/${name}/${f}" 2>&1; done)
        local n_exp n_got
        n_exp=$( (cd ${FX}/expected/${name} && find . -type f ! -path '*.docx.d/*' | wc -l) )
        n_got=$( (cd ${got}/${name} && find . -type f ! -path '*.docx.d/*' | wc -l) )
        [ "${n_exp}" == "${n_got}" ] || diffs+="files: ${n_exp} expected, ${n_got} written"
    elif [ -d ${got}/${name} ] && [ -n "$(find ${got}/${name} -type f)" ]; then
        diffs+="files written where none were expected"
    fi
    if [ -z "${diffs}" ]; then ok "${name}: $* (as journal_export.py)"; else bad "${name}: $*"; printf '%s\n' "${diffs}" | head -20 | sed 's/^/    /'; fi
}
case_ export_all export --day 2026-11-18
case_ export_public export --day 2026-11-18 --core public
case_ export_production export --day 2026-11-18 --core Production
case_ export_alpha export --day 2026-11-18 --core alpha
case_ export_none export --day 2026-11-17
case_ export_badday export --day 2026-11-31
case_ packet_all packet --day 2026-11-18
case_ packet_losses packet --day 2026-11-18 --losses
case_ packet_trade_id packet --day 2026-11-18 --trade alpha_EEE_0952
case_ packet_trade_key packet --day 2026-11-18 --trade "paper|BBB|2026-11-18T11:00:30"
case_ packet_none packet --day 2026-11-18 --core nobody

# the Word file opens as a zip of the five parts, every part deflated
W=${T}/work_export_all/journal/exports/journal_2026-11-18_all.docx
if [ -f "${W}" ] && [ "$(unzip -Z1 "${W}" | tr '\n' ' ')" == "[Content_Types].xml _rels/.rels word/_rels/document.xml.rels word/styles.xml word/document.xml " ] \
   && unzip -Zv "${W}" | grep -c "compression method:.*deflated" | grep -qx 5; then ok "the .docx: the five parts in order, deflated"; else bad "the .docx parts"; fi
# never the book fields (Webull non-display) or the depth lines in a packet
P=${T}/work_packet_all/journal/packets/2026-11-18/public_BBB_1100.json
if [ -f "${P}" ] && ! grep -qE '"(spread_pct|ask_wall|depth_sample|tape_burst)"' "${P}" && grep -q '"vwap_ext_gt8"' "${P}"; then ok "packet: the shadow scrubbed (book and non-Alpaca tape fields gone), no depth line"
else bad "packet: shadow scrub"; fi

# the wrapper: osa_journal_export.sh (export by default, packet as the first word), OSAdata from the environment
SH=${REPO}/automate/osa_journal_export.sh
rm -rf ${T}/shdata; cp -r ${FX}/data ${T}/shdata
out=$(OSAdata=${T}/shdata OSA_REPO=${REPO} APCA_API_KEY_ID=x ${SH} --day 2026-11-18 --core public 2>&1); rc=$?
if [ ${rc} -eq 0 ] && [ "$(tail -1 <<< "${out}")" == "OUTPUT $(realpath ${T}/shdata)/journal/exports/journal_2026-11-18_public.docx" ]; then ok "osa_journal_export.sh: the Word file under OSAdata/journal/exports"
else bad "osa_journal_export.sh export (rc ${rc}): ${out}"; fi
out=$(OSAdata=${T}/shdata OSA_REPO=${REPO} APCA_API_KEY_ID=x ${SH} packet --day 2026-11-18 --losses --out ${T}/pk 2>&1); rc=$?
if [ ${rc} -eq 0 ] && [ -f ${T}/pk/2026-11-18/public_BBB_1100.md ] && [ "$(tail -1 <<< "${out}")" == "OUTPUT $(realpath ${T}/pk)/2026-11-18" ]; then ok "osa_journal_export.sh packet --losses --out DIR"
else bad "osa_journal_export.sh packet (rc ${rc}): ${out}"; fi
out=$(OSAdata=${T}/shdata OSA_REPO=${REPO} ${SH} --bogus 2>&1); rc=$?
[ ${rc} -eq 2 ] && grep -q "unrecognized arguments: --bogus" <<< "${out}" && ok "a bad option: exit 2 (argparse)" || bad "a bad option (rc ${rc})"
# read only on the trading data: the ledgers, the reviews and the notes are unchanged
if diff -r ${FX}/data/trading ${T}/shdata/trading > /dev/null && diff -r ${FX}/data/journal/losses ${T}/shdata/journal/losses > /dev/null; then ok "the trading data and the loss reviews unchanged"
else bad "the export changed the trading data"; fi

echo "== ${pass} passed, ${fail} failed"
[ ${fail} -eq 0 ]
