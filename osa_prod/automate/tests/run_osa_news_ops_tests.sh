#!/bin/bash
# run_osa_news_ops_tests.sh: the news operator commands (osa_news.sh fetch, show, status, apis, check, rate, keys,
# rebuild; osa_news_learn --queue / --csv) against outputs recorded from osa_public's Python (python/osa_news cli,
# the reference) on 11/20/2026 over the same inputs: news_ops/http/fixtures.json (the recorded HTTP answers:
# synthetic headlines, fictional tickers ABCD / XYZQ), news_ops/learn_in (a learning folder and an Alpaca bar cache),
# a fixed clock (OSA_NEWS_FAKE_NOW) and stub drsecrets.sh scripts. Offline, scratch folders only, no keys (the only
# key is a fake Finviz token). The Python side is not needed; its outputs equal the expected files except the yahoo
# row (removed from osa_prod 11/20: no yfinance), which the expected files carry as osa_prod prints it.
#
#   automate/tests/run_osa_news_ops_tests.sh            the checks
#   automate/tests/run_osa_news_ops_tests.sh --record   write the expected files again from this build
#
# Needs cpp/bin/osa_news_hot and cpp/bin/osa_news_learn (cmake --build cpp/build --target osa_news_hot osa_news_learn).

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$(cd "${HERE}/../.." && pwd)
F=${HERE}/news_ops
HOT=${REPO}/cpp/bin/osa_news_hot
LEARN=${REPO}/cpp/bin/osa_news_learn
RECORD=0
[ "$1" == "--record" ] && RECORD=1
for b in "${HOT}" "${LEARN}"; do
    [ -x "${b}" ] || { echo "FAIL no ${b} (build it first)"; exit 1; }
done
W=$(mktemp -d "${TMPDIR:-/tmp}/osa_news_ops.XXXXXX")
trap 'rm -rf "${W}"' EXIT
D=${W}/data
mkdir -p ${D} ${W}/out ${W}/repo_ok/automate ${W}/repo_locked/automate ${W}/norepo
cp ${F}/drsecrets_ok.sh ${W}/repo_ok/automate/drsecrets.sh
cp ${F}/drsecrets_locked.sh ${W}/repo_locked/automate/drsecrets.sh
chmod 755 ${W}/repo_ok/automate/drsecrets.sh ${W}/repo_locked/automate/drsecrets.sh
printf 'APCA_API_KEY_ID=fake1\nexport MASSIVE_API_KEY="fake2"\nFRED_API_KEY=\n' > ${W}/keys.env        # fake values only
chmod 600 ${W}/keys.env
cp ${W}/keys.env ${W}/keys_open.env
chmod 644 ${W}/keys_open.env
pass=0; fail=0

norm() {        # the scratch folder, the timing columns and the clock-dependent lines of an output
    sed -E -e "s|${W}|SCRATCH|g" \
        -e 's/ +[0-9]+\.[0-9]{2}s  / X.XXs  /' -e 's/^(\S+ +(ok|FAIL) +[0-9]* +)[0-9]+\.[0-9]{2}/\1X.XX/' \
        -e 's/(symbols indexed, last write ).*/\1-/' -e 's/"heartbeat_age": [0-9.e+-]+/"heartbeat_age": -/' \
        -e 's/"last_write": [0-9.e+-]+/"last_write": -/'
}
dump() {        # every file under a folder as 'path: line', the clock stamps blanked
    [ -d "$1" ] || { echo "(no $1)"; return; }
    (cd "$1" && find . -type f ! -name .lock ! -name last_write ! -name '*.tmp' | LC_ALL=C sort | while read -r f; do
        sed -E -e 's/"(updated|fetched)": ?"[^"]*"/"\1":"-"/g' -e 's/\r$//' "$f" | sed "s|^|${f#./}: |"
    done)
}
check() {       # check NAME: out/NAME against expected/NAME
    local name=$1
    if [ ${RECORD} -eq 1 ]; then cp ${W}/out/${name} ${F}/expected/${name}; pass=$((pass+1)); return; fi
    if cmp -s ${W}/out/${name} ${F}/expected/${name}; then pass=$((pass+1))
    else echo "FAIL ${name}"; diff ${F}/expected/${name} ${W}/out/${name} | head -10; fail=$((fail+1)); fi
}
run() {         # run NAME [VAR=value ...] -- command...: stdout + exit code, normalized
    local name=$1
    shift
    local vars=()
    while [ "$1" != "--" ]; do vars+=("$1"); shift; done
    shift
    env -i HOME=${W} PATH=/usr/bin:/bin TZ=America/New_York LANG=C.UTF-8 OSA_DATA=${D} OSAdata=${D} \
        OSA_NEWS_FAKE_NOW=1795014000 FINVIZ_AUTH_TOKEN=testtoken OSA_NEWS_ENV=${W}/none.env OSA_REPO=${W}/norepo \
        OSA_NEWS_HTTP_FIXTURES=${F}/http/fixtures.json "${vars[@]}" "$@" > ${W}/out/${name} 2> ${W}/out/${name}.err
    echo "rc=$?" >> ${W}/out/${name}
    norm < ${W}/out/${name} > ${W}/out/${name}.n && mv ${W}/out/${name}.n ${W}/out/${name}
    check ${name}
}
tree() {        # tree NAME FOLDER
    dump "$2" | norm > ${W}/out/$1
    check $1
}

run fetch_nostore -- ${HOT} fetch ABCD XYZQ --no-store --api finviz,nasdaq,google
run fetch_default -- ${HOT} fetch ABCD XYZQ
run fetch_google -- ${HOT} fetch ABCD XYZQ --api finviz,nasdaq,google --limit 3
tree store ${D}/db/news/store
tree by_symbol ${D}/db/news/by_symbol
tree hot ${D}/news/hot
run show_abcd -- ${HOT} show ABCD
run show_xyzq -- ${HOT} show xyzq --days 3 --limit 2
run show_kinds -- ${HOT} show ABCD --kinds press_release,news --days 1.5
run show_json -- ${HOT} show XYZQ --json
run show_none -- ${HOT} show NOPE
run status -- ${HOT} status
run status_json -- ${HOT} status --json
run rate1 -- ${HOT} rate "ABCD Announces FDA Approval of Its Lead Drug"
run rate2 -- ${HOT} rate "XYZQ prices offering" --summary "registered direct offering of common stock"
run rate3 -- ${HOT} rate "Company files 10-Q"
run rate4 -- ${HOT} rate "Shares plunge after the company misses estimates and cuts guidance"
run apis -- ${HOT} apis
run apis_json -- ${HOT} apis --json
run apis_init -- ${HOT} apis --init
tree api_settings ${D}/news
run check_all -- ${HOT} check --symbols ABCD,XYZQ
run check_some -- ${HOT} check --api finviz,nasdaq,google --symbols abcd
run keys -- ${HOT} keys
run keys_stub OSA_REPO=${W}/repo_ok OSA_NEWS_ENV=${W}/keys.env -- ${HOT} keys
run keys_locked OSA_REPO=${W}/repo_locked OSA_NEWS_ENV=${W}/keys_open.env -- ${HOT} keys
run keys_import -- ${HOT} keys --import
run check_stub OSA_REPO=${W}/repo_ok -- ${HOT} check --api alpaca,finviz --symbols ABCD
run bad_option -- ${HOT} show ABCD --nope
# rebuild: the indexes removed and written again equal the ones the adds wrote (the same expected tree)
rm -rf ${D}/db/news/by_symbol
run rebuild -- ${HOT} rebuild
dump ${D}/db/news/by_symbol | norm > ${W}/out/by_symbol_rebuilt
if [ ${RECORD} -eq 0 ]; then
    if cmp -s ${W}/out/by_symbol_rebuilt ${F}/expected/by_symbol; then pass=$((pass+1)); else echo "FAIL rebuild: by_symbol differs from the adds' indexes"; fail=$((fail+1)); fi
fi
run rebuild_short -- ${HOT} rebuild --keep-days 1
tree by_symbol_1 ${D}/db/news/by_symbol
# the wrapper (no-key commands only: fetch / check / keys would load this host's keys)
run sh_rate OSA_REPO=${REPO} OSAvar=${D}/var OSAlogs=${W}/logs -- ${REPO}/automate/osa_news.sh rate "ABCD Announces FDA Approval of Its Lead Drug"
run sh_show OSA_REPO=${REPO} OSAvar=${D}/var OSAlogs=${W}/logs -- ${REPO}/automate/osa_news.sh show ABCD --days 2
run sh_usage OSA_REPO=${REPO} OSAvar=${D}/var OSAlogs=${W}/logs -- ${REPO}/automate/osa_news.sh nope
# osa_news.sh archive [--keep-days N] [--apply] (osa_public's route; cpp/bin/osa_news_archive) on its own data folder
if [ -x ${REPO}/cpp/bin/osa_news_archive ]; then
    A=${W}/adata
    for d in 2026-01-02 2026-01-03 2026-11-17; do mkdir -p ${A}/db/news/store/${d}; echo "{\"day\": \"${d}\"}" > ${A}/db/news/store/${d}/news.jsonl; done
    AV=(OSA_REPO=${REPO} OSA_DATA=${A} OSAdata=${A} OSAvar=${A}/var OSAlogs=${W}/logs OSA_NEWS_ARCHIVE_NOW=1795014000)
    run sh_archive_dry "${AV[@]}" -- ${REPO}/automate/osa_news.sh archive
    run sh_archive_keep "${AV[@]}" -- ${REPO}/automate/osa_news.sh archive --keep-days 400
    run sh_archive_apply "${AV[@]}" -- ${REPO}/automate/osa_news.sh archive --apply
    if [ ${RECORD} -eq 0 ]; then
        if [ "$(zcat ${A}/db/news/archive/2026-01-02.news.jsonl.gz 2> /dev/null)" = '{"day": "2026-01-02"}' ] && [ ! -d ${A}/db/news/store/2026-01-03 ] &&
           [ -f ${A}/db/news/store/2026-11-17/news.jsonl ]; then pass=$((pass+1))
        else echo "FAIL sh_archive_files: the old days not gzipped into db/news/archive, or a recent day moved"; fail=$((fail+1)); fi
    fi
else
    echo "FAIL no ${REPO}/cpp/bin/osa_news_archive (build it first)"; fail=$((fail+1))
fi
# osa_news_learn --queue / --csv (offline, over the recorded learning folder and bar cache)
L=${W}/learn
mkdir -p ${L}/runners
cp ${F}/learn_in/runners/*.jsonl ${L}/runners/
for tf in 1Day 1DayAdj 30Min; do
    mkdir -p ${L}/cache/bars/${tf}
    gzip -c ${F}/learn_in/cache/${tf}/2026-11-17.json > ${L}/cache/bars/${tf}/2026-11-17.json.gz
done
run learn -- ${LEARN} --rollup-only --offline --queue 2026-11-18 --data-out ${L} --csv ${W}/csv
tree learn_queue ${L}/priors
tree learn_csv ${W}/csv
if [ ${RECORD} -eq 1 ]; then echo "news ops tests: ${pass} expected files written to ${F}/expected"; exit 0; fi
echo "news ops tests: ${pass} passed, ${fail} failed"
[ ${fail} = 0 ]
