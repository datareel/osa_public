#!/bin/bash
#
# run_osa_analogs_tests.sh - cpp/bin/osa_analogs (build / query / study / status, automate/osa_analogs.sh) against the
# outputs recorded from osa_public's `osa_analogs.py` (the development Python) on recorded data: 12 tickers' 1 minute
# candles of 7 days and their regular-session candle records (automate/tests/analogs/root, copied read only from the
# pattern database's candles of 2026-11-11 .. 2026-11-20). Offline: everything runs in WORK, nothing reads or writes
# ~/osa_data.
#   run_osa_analogs_tests.sh [WORK] [--dev] [--record]
#     --dev     also run the osa_public Python itself (OSA_PUBLIC_REPO, default ~/git/osa_public) and compare it live
#     --record  write automate/tests/analogs/expected again from the Python (then check the C++ against it)
# Parity: byte-equal text everywhere (build lines without their timings, query JSON, the study's summary.json without
# "made" and "seconds", quintiles.csv, report.md without its title stamp, predictions.csv.gz unzipped), except the
# corpus vectors: numpy's own log / log1p can differ from glibc's in the last bit, so a float32 corpus value may
# differ by one float32 step (compared at a relative 1e-6; the rows, labels, returns, phases, minutes and tickers
# are equal). Needs cpp/bin/osa_analogs built. Exit 0 all equal, 1 a difference.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

WORK=""
DEV=0
RECORD=0
for a in "$@"; do
    case "${a}" in
        --dev) DEV=1 ;;
        --record) RECORD=1; DEV=1 ;;
        -h|--help) sed -n '2,/^# are equal)/s/^# \{0,1\}//p' "$0"; exit 0 ;;
        *) WORK=${a} ;;
    esac
done
OSA_REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
FIX=${OSA_REPO}/automate/tests/analogs
EXP=${FIX}/expected
BIN=${OSA_REPO}/cpp/bin/osa_analogs
OSA_PUBLIC=${OSA_PUBLIC_REPO:-$HOME/git/osa_public}
[ -x "${BIN}" ] || { echo "FAIL - ${BIN} is not built (make -C cpp/build osa_analogs)"; exit 1; }
[ -n "${WORK}" ] || WORK=$(mktemp -d /tmp/osa_analogs_test.XXXXXX)
R=${WORK}/run
rm -rf "${R}" && mkdir -p "${R}" || exit 1
export TZ=America/New_York OSAdata=${R}/data OSA_DATA=${R}/data OSAlogs=${R}/data/logs PYTHONDONTWRITEBYTECODE=1
cp -r ${FIX}/root ${R}/root
export OSA_PATTERNS_DIR=${R}/root
PASS=0
FAILS=0
ok() { PASS=$((PASS + 1)); }
bad() { FAILS=$((FAILS + 1)); echo "FAIL $1"; }
cmpf() {   # cmpf NAME EXPECTED ACTUAL
    if diff "$2" "$3" > "${R}/cmp.diff"; then ok; else bad "$1:"; head -6 "${R}/cmp.diff" | cut -c1-200; fi
}
# cmpnum NAME EXPECTED ACTUAL: the same lines and words; numbers within a relative 1e-6
cmpnum() {
    if awk 'NR == FNR { e[FNR] = $0; n = FNR; next }
            { if(!(FNR in e)) { print "extra line " FNR; bad = 1; exit }
              split(e[FNR], x, " "); m = split($0, y, " ");
              if(length(x) != m) { print "line " FNR ": " length(x) " words, " m " expected"; bad = 1; exit }
              for(i = 1; i <= m; i++) if(x[i] != y[i]) {
                  if(x[i] ~ /^-?[0-9.]+(e[-+][0-9]+)?$/ && y[i] ~ /^-?[0-9.]+(e[-+][0-9]+)?$/) {
                      d = x[i] - y[i]; if(d < 0) d = -d; s = x[i] < 0 ? -x[i] : x[i]; if(s < 1) s = 1;
                      if(d <= 1e-6 * s) { near++; continue }
                  }
                  print "line " FNR " word " i ": " x[i] " expected, " y[i]; bad = 1; exit
              } }
            END { if(!bad && FNR != n) { print "short: " FNR " lines, " n " expected"; bad = 1 }
                  if(near) print near " values one float32 step apart" > "/dev/stderr"; exit bad }' "$2" "$3" > "${R}/cmp.diff" 2> "${R}/near.txt"; then
        ok
        [ -s "${R}/near.txt" ] && echo "  $1: $(cat ${R}/near.txt)"
    else bad "$1:"; head -3 "${R}/cmp.diff" | cut -c1-200; fi
}
untime() { sed -E 's/, [0-9]+\.[0-9] s$/, T s/'; }
DAYS="2026-11-12 2026-11-13 2026-11-16 2026-11-17 2026-11-18 2026-11-19 2026-11-20"
QUERIES="SES:2026-11-20:10:15:20 ZEO:2026-11-19:05:30:50 CORD:2026-11-18:17:45:50 MEDS:2026-11-13:09:35:10 ses:2026-11-19:12:00:30 SES:2026-11-12:10:00:50 XCH:2026-11-20:03:00:50 NOPE:2026-11-20:10:00:50 SES:2026-11-20:25:00:50"
STUDY="--fit 2026-11-12 --test 2026-11-17 --to 2026-11-20 --per-day 600 --min-history 1500 --k 20"
STUDY2="--fit 2026-11-12 --test 2026-11-16 --to 2026-11-20 --per-day 2000 --min-history 900 --k 50 --pair t3_s3 --ext-atr 2 --seed 3"
# the study files without their stamps (the run's start time and the variants' timings)
study_norm() {   # study_norm STUDY_DIR STDOUT OUT_PREFIX
    grep -v '"made"' $1/summary.json | sed -E '/"seconds": \{/,/\}/d' > $3_summary.json
    cp $1/quintiles.csv $3_quintiles.csv
    sed '1s/^# Setup analogs study .*/# Setup analogs study STAMP/' $1/report.md > $3_report.md
    zcat $1/predictions.csv.gz > $3_predictions.csv
    sed -e '1s/^# Setup analogs study .*/# Setup analogs study STAMP/' -e "s#^written to .*#written to OUT#" $2 > $3_stdout.txt
}

# ---- the Python's answers (--dev: live, --record: written to expected/)
if [ ${DEV} -eq 1 ]; then
    PY=${R}/py
    mkdir -p ${PY}
    pyrun() { (cd ${OSA_PUBLIC}/python/osa_sip && OSA_ANALOGS_DIR=${PY}/analogs python3 -B osa_analogs.py "$@" 2> /dev/null; echo "rc=$?"); }
    python3 -c "
import numpy as np
g = np.random.default_rng(7)
for i in range(3): print(g.bit_generator.random_raw())
for p, s in [(1000, 600), (20000, 2000), (50000, 50), (30, 30), (5, 3), (12000, 11999)]:
    v = g.choice(p, s, replace=False); print('%d %d:' % (p, s), ' '.join(map(str, v[:6])), 'sum', v.sum())
g = np.random.default_rng(11); v = g.choice(300000, 1000, replace=False); print('seed 11 300000 1000:', v[0], v[999], 'sum', v.sum())
" > ${PY}/rng.txt
    pyrun build --from 2026-11-12 --to 2026-11-20 | untime > ${PY}/build.txt
    pyrun build --from 2026-11-12 --to 2026-11-20 | untime > ${PY}/build_again.txt
    pyrun build --from 2026-10-01 --to 2026-10-31 | untime > ${PY}/build_none.txt
    for d in ${DAYS}; do ${BIN} dump ${PY}/analogs/corpus/${d}.npz > ${PY}/corpus_${d}.txt; done
    n=0
    for q in ${QUERIES}; do
        n=$((n + 1))
        IFS=: read -r t d h m k <<< "${q}"
        pyrun query --ticker ${t} --day ${d} --at ${h}:${m} --k ${k} > ${PY}/query_${n}.txt
    done
    s=0
    for args in "${STUDY}" "${STUDY2}"; do
        s=$((s + 1))
        rm -rf ${PY}/analogs/study_*
        pyrun study ${args} > ${PY}/study${s}.out
        study_norm $(ls -d ${PY}/analogs/study_* | head -1) ${PY}/study${s}.out ${PY}/study${s}
    done
    (cd ${OSA_PUBLIC}/python/osa_sip && OSA_ANALOGS_DIR=${PY}/analogs python3 -B osa_analogs.py status) | sed "s#${PY}/analogs#ROOT#; s/, [0-9.]* MB/, N MB/" > ${PY}/status.txt
    if [ ${RECORD} -eq 1 ]; then
        mkdir -p ${EXP}
        cp ${PY}/rng.txt ${PY}/build.txt ${PY}/build_again.txt ${PY}/build_none.txt ${PY}/query_*.txt ${PY}/status.txt ${EXP}/
        for d in ${DAYS}; do cp ${PY}/corpus_${d}.txt ${EXP}/; done
        for s in 1 2; do for f in summary.json quintiles.csv report.md predictions.csv stdout.txt; do cp ${PY}/study${s}_${f} ${EXP}/; done; done
        gzip -9nf ${EXP}/study*_predictions.csv ${EXP}/corpus_*.txt
        cp ${PY}/analogs/corpus/2026-11-12.npz ${EXP}/py_2026-11-12.npz
        echo "recorded ${EXP}"
    fi
fi
exp() {   # exp FILE: the expected copy (live Python with --dev, else recorded; .gz unzipped)
    if [ ${DEV} -eq 1 ]; then echo ${PY}/$1; return; fi
    if [ -f ${EXP}/$1.gz ]; then zcat ${EXP}/$1.gz > ${R}/exp_$1; echo ${R}/exp_$1; else echo ${EXP}/$1; fi
}

# ---- the C++
export OSA_ANALOGS_DIR=${R}/analogs
${BIN} rng-check > ${R}/rng.txt
cmpf "numpy default_rng / choice draws" $(exp rng.txt) ${R}/rng.txt
(${BIN} build --from 2026-11-12 --to 2026-11-20; echo "rc=$?") | untime > ${R}/build.txt
cmpf "build output" $(exp build.txt) ${R}/build.txt
for d in ${DAYS}; do
    ${BIN} dump ${R}/analogs/corpus/${d}.npz > ${R}/corpus_${d}.txt
    cmpnum "corpus ${d}" $(exp corpus_${d}.txt) ${R}/corpus_${d}.txt
done
# numpy reads the C++ files, and the C++ reads numpy's (np.savez_compressed with its zip64 extras)
if [ ${DEV} -eq 1 ]; then
    python3 -c "
import sys, numpy as np
a, b = np.load(sys.argv[1]), np.load(sys.argv[2])
assert a.files == b.files, (a.files, b.files)
for k in a.files:
    assert a[k].dtype == b[k].dtype and a[k].shape == b[k].shape, k
" ${R}/analogs/corpus/2026-11-12.npz ${PY}/analogs/corpus/2026-11-12.npz && ok || bad "numpy does not read the C++ corpus file the same"
fi
${BIN} dump ${EXP}/py_2026-11-12.npz > ${R}/py_dump.txt
cmpf "the C++ reads numpy's own .npz" $(exp corpus_2026-11-12.txt) ${R}/py_dump.txt
(${BIN} build --from 2026-11-12 --to 2026-11-20; echo "rc=$?") | untime > ${R}/build_again.txt
cmpf "build again (exists)" $(exp build_again.txt) ${R}/build_again.txt
(${BIN} build --from 2026-10-01 --to 2026-10-31; echo "rc=$?") | untime > ${R}/build_none.txt
cmpf "build with no candle days" $(exp build_none.txt) ${R}/build_none.txt
cp ${R}/analogs/corpus/2026-11-13.npz ${R}/keep.npz
(${BIN} build --from 2026-11-13 --to 2026-11-13 --refresh; echo "rc=$?") | untime > ${R}/build_refresh.txt
grep -q "^2026-11-13: 928 rows, 12 tickers, T s$" ${R}/build_refresh.txt && cmp -s <(${BIN} dump ${R}/keep.npz) <(${BIN} dump ${R}/analogs/corpus/2026-11-13.npz) && ok || bad "build --refresh does not rebuild the same day"
mkdir -p ${R}/root/candles/2099-01-02 && cp ${R}/root/candles/2026-11-20/SES_1m.csv.gz ${R}/root/candles/2099-01-02/
(${BIN} build --from 2099-01-02 --to 2099-01-02; echo "rc=$?") | untime > ${R}/build_future.txt
printf '2099-01-02: 0 rows, 0 tickers (day not complete), T s\ncorpus: 0 rows in 1 days\nrc=0\n' | cmp -s - ${R}/build_future.txt && [ ! -f ${R}/analogs/corpus/2099-01-02.npz ] && ok || bad "a day not complete is written"
rm -rf ${R}/root/candles/2099-01-02
n=0
for q in ${QUERIES}; do
    n=$((n + 1))
    IFS=: read -r t d h m k <<< "${q}"
    (${BIN} query --ticker ${t} --day ${d} --at ${h}:${m} --k ${k} 2> /dev/null; echo "rc=$?") > ${R}/query_${n}.txt
    cmpf "query ${t} ${d} ${h}:${m} k ${k}" $(exp query_${n}.txt) ${R}/query_${n}.txt
done
s=0
for args in "${STUDY}" "${STUDY2}"; do
    s=$((s + 1))
    rm -rf ${R}/analogs/study_*
    (${BIN} study ${args} 2> /dev/null; echo "rc=$?") > ${R}/study${s}.out
    study_norm $(ls -d ${R}/analogs/study_* | head -1) ${R}/study${s}.out ${R}/study${s}
    for f in summary.json quintiles.csv report.md predictions.csv stdout.txt; do
        cmpf "study ${s} ${f}" $(exp study${s}_${f}) ${R}/study${s}_${f}
    done
done
${BIN} status | sed "s#${R}/analogs#ROOT#; s/, [0-9.]* MB/, N MB/" > ${R}/status.txt
cmpf "status" $(exp status.txt) ${R}/status.txt
# errors as the Python: no test days, bad options
(${BIN} study --fit 2026-11-12 --test 2026-12-01 --to 2026-12-31 2>&1; echo "rc=$?") > ${R}/err1.txt
printf 'no corpus days from 2026-12-01 to 2026-12-31 (run build first)\nrc=1\n' | cmp -s - ${R}/err1.txt && ok || bad "study with no test days: $(tr '\n' ' ' < ${R}/err1.txt)"
${BIN} query --ticker SES > /dev/null 2>&1; [ $? -eq 2 ] && ok || bad "a missing option is not exit 2"
${BIN} nosuch > /dev/null 2>&1; [ $? -eq 2 ] && ok || bad "an unknown command is not exit 2"
${BIN} build --from 2026-13-45 > /dev/null 2>&1; [ $? -eq 2 ] && ok || bad "a bad day is not exit 2"
# the wrapper: the same command, a log under the given data root
OSA_ANALOGS_BIN=${BIN} OSA_REPO=${OSA_REPO} ${OSA_REPO}/automate/osa_analogs.sh status > ${R}/wrap.txt 2>&1
grep -q "^${R}/analogs: 7 corpus days" ${R}/wrap.txt && ls ${R}/data/logs/osa_analogs_*.log > /dev/null 2>&1 && ok || bad "osa_analogs.sh status: $(head -3 ${R}/wrap.txt | tr '\n' ' ')"
echo "osa analogs: ${PASS} passed, ${FAILS} failed (work ${WORK})"
[ ${FAILS} -eq 0 ]
