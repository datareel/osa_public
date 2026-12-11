#!/bin/bash
#
# run_osa_news_calendar_tests.sh - cpp/bin/osa_news_calendar (the news calendar branch's input) against the DEV
# Python (osa_public osa_news.calendar) on recorded answers: 18 steps (3 fetches of every source, the manual
# overrides, a fetch with no keys, failures, show, bad requests) over automate/tests/news_calendar/answers (the FOMC,
# BEA and Census pages of 2026-11-11, synthetic Finnhub / FRED answers) and inputs/ (a saved BLS schedule). Every
# step's stdout and exit code, the request sequence and the whole output tree (each calendar.jsonl, line for line,
# and inputs/manual.jsonl) must equal expected/, which the DEV Python wrote.
#
#   automate/tests/run_osa_news_calendar_tests.sh              offline, no Python, no network
#   OSA_NEWS_CALENDAR_PARITY=1 automate/tests/run_osa_news_calendar_tests.sh
#        also runs the DEV Python (OSA_PUBLIC_REPO, default ~/git/osa_public) on the same steps and compares
#   OSA_NEWS_CALENDAR_LIVE=1 automate/tests/run_osa_news_calendar_tests.sh
#        also one live fetch (light: about 16 requests; keys from osa_keys.sh news) recorded into the scratch
#        folder, then the C++ and the DEV Python on those answers: same requests, stdout and tree
#   OSA_NEWS_CALENDAR_RECORD_EXPECTED=1 automate/tests/run_osa_news_calendar_tests.sh
#        writes expected/ again from the DEV Python (then runs the offline test)
#
# Needs cpp/bin/osa_news_calendar (cmake --build cpp/build --target osa_news_calendar). Writes only a mktemp folder
# under ${TMPDIR:-/tmp} (removed at the end), with OSAdata / OSA_DATA / OSAdb pointing there; never ~/osa_data. The
# offline steps use made-up keys; live keys never go into an argv, a file or the output.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
BIN=${REPO}/cpp/bin/osa_news_calendar
FIX=${REPO}/automate/tests/news_calendar
PUB=${OSA_PUBLIC_REPO:-${HOME}/git/osa_public}
if [ ! -x "${BIN}" ]; then
    echo "ERROR - ${BIN} is not built (cmake --build cpp/build --target osa_news_calendar)"
    exit 1
fi
W=$(mktemp -d "${TMPDIR:-/tmp}/osa_news_calendar_test_XXXXXX")
trap 'rm -rf -- "${W:?}"' EXIT
export OSAdata=${W}/data OSA_DATA=${W}/data OSAdb=${W}/data/db OSAvar=${W}/data/var OSAlogs=${W}/data/logs
mkdir -p "${OSAvar}" "${OSAlogs}"
unset FINNHUB_API_KEY FRED_API_KEY OSA_NEWS_CALENDAR_REQUEST_LOG

failed=0
passed=0
ok()   { passed=$((passed + 1)); echo "ok   $1"; }
fail() { failed=$((failed + 1)); echo "FAIL $1"; [ -n "$2" ] && echo "$2" | head -20 | sed 's/^/  /'; }

need_python() {
    if [ ! -f "${PUB}/python/osa_news/osa_news/calendar/__main__.py" ]; then
        echo "ERROR - no DEV Python at ${PUB} (set OSA_PUBLIC_REPO)"; exit 1
    fi
}

# one step: run RUNNER OUT ANS KEYS NOW CMD ARGS... (KEYS: test | none | env; NOW '' = none)
run() {
    local runner=$1 out=$2 ans=$3 keys=$4 now=$5
    shift 5
    local cmd=$1
    shift
    local extra=()
    [ -n "${now}" ] && extra+=(--now "${now}")
    [ -n "${ans}" ] && extra+=(--replay "${ans}")
    (
        case "${keys}" in
            test) export FINNHUB_API_KEY=test-finnhub-key-0001 FRED_API_KEY=test-fred-key-0001 ;;
            none) unset FINNHUB_API_KEY FRED_API_KEY ;;
            env) ;;
        esac
        export OSA_NEWS_CALENDAR_REQUEST_LOG=${out}.requests
        if [ "${runner}" == "cpp" ]; then
            if [ "${cmd}" == "show" ]; then "${BIN}" show "$@" --out "${out}"
            else "${BIN}" "${cmd}" "$@" --out "${out}" "${extra[@]}"; fi
        else
            cd "${PUB}/python/osa_news" && PYTHONPATH=. ${OSA_PYTHON:-python3} "${FIX}/dev_replay.py" "${extra[@]}" "${cmd}" "$@" --out "${out}"
        fi
    )
}

# the steps: RUNNER ROOT -> ROOT/steps.txt, ROOT/out (the calendar tree), ROOT/out.requests
scenario() {
    local r=$1 root=$2 A=${FIX}/answers
    local O=${root}/out S=${root}/steps.txt
    mkdir -p "${O}/inputs"
    cp "${FIX}"/inputs/* "${O}/inputs/"
    : > "${S}"
    step() {          # DESC KEYS NOW REPLAY(yes/no) CMD ARGS...
        local desc=$1 keys=$2 now=$3 rp=$4
        shift 4
        local ans=""
        [ "${rp}" == "yes" ] && ans=${A}
        local o
        o=$(run "${r}" "${O}" "${ans}" "${keys}" "${now}" "$@" 2> /dev/null)
        local rc=$?
        { echo "== ${desc}"; echo "rc=${rc}"; [ -n "${o}" ] && echo "${o}"; } >> "${S}"
    }
    step "1 fetch 2026-11-12 15:00 ET, every source" test 2026-11-12T20:00:00Z yes fetch
    step "2 fetch 2026-11-13 10:00 ET (CPI out, FRED dates fail)" test 2026-11-13T15:00:00Z yes fetch
    step "3 set CPI actual" test 2026-11-13T15:30:00Z no set CPI 2026-11-13 --actual 0.4 --note "a person's number"
    step "4 set jobs moved" test 2026-11-13T15:40:00Z no set "Employment Situation" 2026-12-04 --moved-to 2026-12-11 10:00
    step "5 set FOMC postponed" test 2026-11-13T15:41:00Z no set "FOMC rate decision" 2026-12-09 --postponed
    step "6 set earnings cancelled" test 2026-11-13T15:42:00Z no set "ACMR earnings" 2026-11-12 --symbol acmr --cancelled
    step "7 set FOMC clear" test 2026-11-13T15:43:00Z no set "FOMC rate decision" 2026-12-09 --clear
    step "8 set new entry, no keys" none 2026-11-13T15:44:00Z no set "Quarterly Services Survey" 2026-11-30 --cancelled
    step "9 fetch 2026-11-20 12:00 ET (economic not on plan, earnings / dates no answer)" test 2026-11-20T17:00:00Z yes fetch
    step "10 fetch 2026-12-10 15:00 ET, 10 days" test 2026-12-10T20:00:00Z yes fetch --days 10
    step "11 fetch with no keys" none 2026-11-21T12:00:00Z yes fetch --sources fomc,bls_file,finnhub,fred,nosuch
    step "12 show 2026-11-13" none "" no show 2026-11-13
    step "13 show 2026-12-11" none "" no show 2026-12-11
    step "14 show an empty day" none "" no show 2026-01-01
    step "15 set bad day" test 2026-11-13T16:00:00Z no set CPI 2026-11-13 --moved-to 2026-13-01
    step "16 set bad time" test 2026-11-13T16:00:00Z no set CPI 2026-11-13 --moved-to 2026-11-20 25:00
    step "17 set too many values" test 2026-11-13T16:00:00Z no set CPI 2026-11-13 --moved-to 2026-11-20 10:00 11:00
    step "18 fetch, every source failed" test 2026-11-25T17:00:00Z yes fetch --sources finnhub
}

compare() {          # NAME GOT_ROOT WANT_ROOT
    local d
    d=$(diff "$2/steps.txt" "$3/steps.txt" 2>&1)
    [ -z "${d}" ] && ok "$1: every step's stdout and exit code" || fail "$1: stdout / exit codes" "${d}"
    d=$(diff "$2/out.requests" "$3/out.requests" 2>&1)
    [ -z "${d}" ] && ok "$1: the same requests in the same order ($(wc -l < "$3/out.requests"))" || fail "$1: requests" "${d}"
    d=$(diff -r "$2/out" "$3/out" 2>&1)
    [ -z "${d}" ] && ok "$1: the output tree ($(find "$3/out" -name calendar.jsonl | wc -l) day files, manual.jsonl), line for line" || fail "$1: output tree" "${d}"
}

if [ -n "${OSA_NEWS_CALENDAR_RECORD_EXPECTED}" ]; then
    need_python
    scenario py "${W}/rec"
    rm -rf "${FIX}/expected" && mkdir -p "${FIX}/expected"
    cp "${W}/rec/steps.txt" "${W}/rec/out.requests" "${FIX}/expected/"
    cp -r "${W}/rec/out" "${FIX}/expected/out"
    echo "recorded ${FIX}/expected from the DEV Python"
fi

# ---- offline: the C++ against expected/ (written by the DEV Python)
scenario cpp "${W}/cpp"
compare "C++ vs recorded DEV" "${W}/cpp" "${FIX}/expected"

# entries the news database's calendar branch needs: an id per line, with day / kind / status
bad=$(cat "${W}"/cpp/out/2*/calendar.jsonl | grep -c -v '"id":"cal:2')
[ "${bad}" == "0" ] && ok "every line has a cal: id" || fail "lines without a cal: id: ${bad}"

# the wrapper: dry run, usage, show through it
out=$("${REPO}/automate/osa_news_calendar.sh" --dry-run 2>&1)
echo "${out}" | grep -q "would run: ${BIN} fetch" && ok "wrapper --dry-run (fetch by default)" || fail "wrapper --dry-run" "${out}"
"${REPO}/automate/osa_news_calendar.sh" nosuch > /dev/null 2>&1
[ $? -eq 64 ] && ok "wrapper refuses an unknown command (64)" || fail "wrapper unknown command"
mkdir -p "${OSAdb}/news" && cp -r "${W}/cpp/out" "${OSAdb}/news/calendar"
got=$("${REPO}/automate/osa_news_calendar.sh" show 2026-11-13 2>&1)
want=$(sed -n '/^== 12 show/,/^== 13/p' "${FIX}/expected/steps.txt" | sed '1,2d;$d')
[ "${got}" == "${want}" ] && ok "wrapper show reads \${OSAdb}/news/calendar" || fail "wrapper show" "$(diff <(echo "${got}") <(echo "${want}"))"

out=$("${REPO}/automate/osa_news.sh" calendar --dry-run 2>&1)
echo "${out}" | grep -q "would run: ${BIN} fetch" && ok "osa_news.sh calendar runs the wrapper" || fail "osa_news.sh calendar" "${out}"

# ---- opt-in: the DEV Python on the same steps
if [ -n "${OSA_NEWS_CALENDAR_PARITY}" ]; then
    need_python
    scenario py "${W}/py"
    compare "C++ vs DEV Python now" "${W}/cpp" "${W}/py"
fi

# ---- opt-in: one live fetch, recorded, then both on the recorded answers
if [ -n "${OSA_NEWS_CALENDAR_LIVE}" ]; then
    need_python
    L=${W}/live
    mkdir -p "${L}/ans"
    NOW=$(date -u +%Y-%m-%dT%H:%M:%SZ)
    (
        . "${REPO}/automate/osa_keys.sh" news > /dev/null 2>&1
        export FINNHUB_API_KEY FRED_API_KEY OSA_NEWS_CALENDAR_REQUEST_LOG=${L}/live.requests
        "${BIN}" fetch --out "${L}/live" --now "${NOW}" --record "${L}/ans" > "${L}/live.stdout" 2> /dev/null
        echo $? > "${L}/live.rc"
        for r in cpp py; do
            mkdir -p "${L}/${r}"
            run "${r}" "${L}/${r}/out" "${L}/ans" env "${NOW}" fetch > "${L}/${r}/steps.txt" 2> /dev/null
            echo "rc=$?" >> "${L}/${r}/steps.txt"
        done
    )
    echo "live: rc $(cat "${L}/live.rc"), $(wc -l < "${L}/live.requests") requests, $(head -c 120 "${L}/live.stdout")..."
    compare "live answers: C++ vs DEV Python" "${L}/cpp" "${L}/py"
    d=$(diff -r "${L}/live" "${L}/cpp/out" 2>&1)
    [ -z "${d}" ] && ok "live run = its replay" || fail "live run vs replay" "${d}"
fi

echo "${passed} passed, ${failed} failed"
[ ${failed} -eq 0 ]
