#!/bin/bash
#
# run_osa_market_reader_tests.sh - cpp/bin/osa_market_reader (the yfinance child's interface from Alpaca + Finviz Elite)
# and the source order of cpp/osa_trader/yahoo_child.h (reader / yfinance, the data feeds switch).
#
#   automate/tests/run_osa_market_reader_tests.sh            offline: the recorded answers + fake children, no network
#   OSA_MARKET_READER_LIVE=1 automate/tests/run_osa_market_reader_tests.sh
#        also every mode live against the yfinance child for 3 liquid symbols (AAPL MSFT SPY): field coverage and
#        value differences (a report; different sources differ a little). Needs the keys (loaded from osa_keys.sh)
#   OSA_MARKET_READER_RECORD_FIXTURES=1 automate/tests/run_osa_market_reader_tests.sh
#        records automate/tests/market_reader/{paid,free} again from the live APIs (then runs the offline tests)
#
# Needs cpp/bin/osa_market_reader and cpp/bin/osa_market_reader_test (cmake --build cpp/build --target osa_market_reader
# osa_market_reader_test). Writes only a mktemp folder (removed at the end), never ~/osa_data. Keys never go into an
# argv, a file or the output.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
BIN=${REPO}/cpp/bin/osa_market_reader
TBIN=${REPO}/cpp/bin/osa_market_reader_test
FIX=${REPO}/automate/tests/market_reader
for b in "${BIN}" "${TBIN}"; do
    if [ ! -x "${b}" ]; then
        echo "ERROR - ${b} is not built (cmake --build cpp/build --target osa_market_reader osa_market_reader_test)"
        exit 1
    fi
done
W=$(mktemp -d /tmp/osa_market_reader_test_XXXXXX)
trap 'rm -rf -- "${W:?}"' EXIT
mkdir -p "${W}/data/flags" "${W}/data/var"
export OSA_DATA=${W}/data OSAdata=${W}/data
unset OSA_CORE_MAIN_DATA OSAvar OSA_YAHOO_CHILD_SOURCE OSA_MARKET_READER OSA_MARKET_READER_REPLAY OSA_MARKET_READER_RECORD

failed=0
passed=0
ok()   { passed=$((passed + 1)); echo "ok   $1"; }
fail() { failed=$((failed + 1)); echo "FAIL $1"; [ -n "$2" ] && echo "  $2"; }

load_keys() {
    if [ -z "${APCA_API_KEY_ID}" ] || [ -z "${FINVIZ_AUTH_TOKEN}" ]; then
        . "${REPO}/automate/osa_keys.sh" finviz news alpaca-live > /dev/null 2>&1
        export APCA_API_KEY_ID APCA_API_SECRET_KEY FINVIZ_AUTH_TOKEN
    fi
    if [ -z "${APCA_API_KEY_ID}" ] || [ -z "${FINVIZ_AUTH_TOKEN}" ]; then
        echo "ERROR - no Alpaca / Finviz keys in the environment (automate/osa_keys.sh)"; exit 1
    fi
}

# dates for live runs: today, the last weekday before today, a week and a month back
live_dates() {
    TODAY=$(date +%F)
    DAY=$(date -d "${TODAY} -1 day" +%F)
    while [ "$(date -d "${DAY}" +%u)" -ge 6 ]; do DAY=$(date -d "${DAY} -1 day" +%F); done
    WEEK_AGO=$(date -d "${TODAY} -7 day" +%F)
    MONTH_AGO=$(date -d "${TODAY} -30 day" +%F)
}
expand() {         # ARGS with the date tokens filled in
    local s=$1
    s=${s//@TODAY@/${TODAY}}; s=${s//@DAY@/${DAY}}; s=${s//@WEEK_AGO@/${WEEK_AGO}}; s=${s//@MONTH_AGO@/${MONTH_AGO}}
    s=${s//@SLOT_START@/${DAY}T14:30:00+00:00}; s=${s//@SLOT_END@/${DAY}T15:30:00+00:00}
    echo "${s}"
}
cases() { grep -v '^#' "${FIX}/cases.txt" | grep -v '^[[:space:]]*$'; }
field() { echo "$1" | awk -F' ;; ' -v n="$2" '{print $n}'; }

# ---- recording (live, opt in) --------------------------------------------------------------------------------------
if [ "${OSA_MARKET_READER_RECORD_FIXTURES}" == "1" ]; then
    load_keys
    live_dates
    NOW=$(date +%s)
    for feeds in paid free; do
        rm -rf -- "${FIX:?}/${feeds}"; mkdir -p "${FIX}/${feeds}"
        printf 'NOW=%s\nTODAY=%s\nDAY=%s\nWEEK_AGO=%s\nMONTH_AGO=%s\n' "${NOW}" "${TODAY}" "${DAY}" "${WEEK_AGO}" "${MONTH_AGO}" > "${FIX}/${feeds}/dates.env"
    done
    while IFS= read -r line; do
        feeds=$(field "${line}" 2); args=$(expand "$(field "${line}" 4)")
        # shellcheck disable=SC2086
        (cd / && OSA_DATA_FEEDS=${feeds} OSA_MARKET_READER_NOW=${NOW} OSA_MARKET_READER_FINVIZ_CACHE=0 \
             OSA_MARKET_READER_RECORD=${FIX}/${feeds} timeout 120 "${BIN}" ${args} > /dev/null 2>&1)
        sleep 1
    done < <(cases)
    for feeds in paid free; do sort -u -o "${FIX}/${feeds}/index.tsv" "${FIX}/${feeds}/index.tsv" 2> /dev/null; done
    # no key may be in a fixture (the values are read from the environment, never put on a command line)
    if python3 -I -c '
import os, sys
keys = [os.environ[k] for k in ("APCA_API_KEY_ID", "APCA_API_SECRET_KEY", "FINVIZ_AUTH_TOKEN") if os.environ.get(k)]
bad = [os.path.join(d, f) for d, _, fs in os.walk(sys.argv[1]) for f in fs
       if any(k in open(os.path.join(d, f), errors="replace").read() for k in keys)]
sys.exit(1 if bad else 0)' "${FIX}"; then
        ok "recorded fixtures hold no key ($(du -sh "${FIX}" | cut -f1))"
    else
        fail "a key is in the recorded fixtures: removed"; rm -rf -- "${FIX:?}/paid" "${FIX:?}/free"; exit 1
    fi
fi

# ---- 1. offline: the recorded answers ------------------------------------------------------------------------------
cache_env=(env -u APCA_API_KEY_ID -u APCA_API_SECRET_KEY -u FINVIZ_AUTH_TOKEN -u OSA_MARKET_READER_FINVIZ_CACHE)
offline_env=("${cache_env[@]}" OSA_MARKET_READER_FINVIZ_CACHE=0)
while IFS= read -r line; do
    name=$(field "${line}" 1); feeds=$(field "${line}" 2); want=$(field "${line}" 3); args=$(field "${line}" 4); check=$(field "${line}" 5)
    # shellcheck disable=SC1090
    . "${FIX}/${feeds}/dates.env"
    args=$(expand "${args}"); check=$(expand "${check}")
    # shellcheck disable=SC2086
    out=$(cd / && "${offline_env[@]}" OSA_DATA_FEEDS=${feeds} OSA_MARKET_READER_NOW=${NOW} OSA_MARKET_READER_REPLAY=${FIX}/${feeds} \
          timeout 30 "${BIN}" ${args} 2> /dev/null)
    rc=$?
    lines=$(printf '%s\n' "${out}" | wc -l)
    if [ "${rc}" != "${want}" ]; then fail "${feeds} ${name}: exit ${rc}, expected ${want}" "${out:0:300}"
    elif [ "${lines}" != "1" ]; then fail "${feeds} ${name}: ${lines} lines on stdout, expected one"
    elif ! printf '%s\n' "${out}" | jq -e "${check}" > /dev/null 2>&1; then fail "${feeds} ${name}: shape check failed" "${out:0:300}"
    else ok "${feeds} ${name} (${args})"
    fi
done < <(cases)

# ---- the Finviz table cache (no network: an empty replay folder, or crafted answers) --------------------------------
. "${FIX}/paid/dates.env"
VMR=${W}/data/var/osa_market_reader
mkdir -p "${VMR}" "${W}/empty" "${W}/crafted"
fv=$(awk -F'\t' '$2 ~ /export\?v=152&t=AAPL&/ {print $1; exit}' "${FIX}/paid/index.tsv")
tail -n +2 "${FIX}/paid/${fv}.txt" > "${VMR}/finviz_info.csv"
reader() {         # ENV... -- ARGS: the reader on the cache, no network
    local envs=()
    while [ "$1" != "--" ]; do envs+=("$1"); shift; done; shift
    # shellcheck disable=SC2086
    (cd / && "${cache_env[@]}" OSA_DATA_FEEDS=paid OSA_MARKET_READER_NOW=${NOW} OSA_MARKET_READER_NO_REFRESH=1 "${envs[@]}" \
        timeout 30 "${BIN}" "$@" 2> /dev/null)
}
cjq() {            # NAME JQ OUTPUT
    if printf '%s\n' "$3" | jq -e "$2" > /dev/null 2>&1; then ok "$1"; else fail "$1" "${3:0:300}"; fi
}
out=$(reader OSA_MARKET_READER_REPLAY=${W}/empty -- yahoo_info AAPL)
cjq "a fresh Finviz table answers without a request (prices kept, source_age)" \
    '.fund.Market_Cap > 0 and .fund.Price_Now > 0 and .fund.Volume > 0 and .source == "finviz" and .source_age < 60 and (has("source_stale") | not)' "${out}"
touch -d '2 hours ago' "${VMR}/finviz_info.csv"
out=$(reader OSA_MARKET_READER_REPLAY=${W}/empty -- yahoo_info AAPL)
cjq "a stale table (under 3 days) answers without its prices / volumes" \
    '.fund.Market_Cap > 0 and (.fund | has("Price_Now") | not) and (.fund | has("Volume") | not) and .source_stale == true and .source_age >= 7000' "${out}"
rm -f "${VMR}/finviz_info.csv"
out=$(reader OSA_MARKET_READER_REPLAY=${FIX}/paid -- news_info AAPL)
cjq "no table: one per-ticker export answers" '.info.marketCap > 0 and .source_age == 0' "${out}"
# refresh-finviz on crafted answers of the full export (the fixture file is named by the URL's FNV-1a hash)
full_url="https://elite.finviz.com/export?v=152&c=1%2C2%2C3%2C4%2C5%2C6%2C11%2C16%2C24%2C25%2C30%2C31%2C63%2C65%2C67%2C74%2C76%2C81%2C84%2C134"
h=$(python3 -I -c 'import sys
h = 1469598103934665603
for c in sys.argv[1].encode():
    h = ((h ^ c) * 1099511628211) % 2**64
print("%016x" % h)' "${full_url}")
{ echo OK; tail -n +2 "${FIX}/paid/${fv}.txt"; } > "${W}/crafted/${h}.txt"
out=$(reader OSA_MARKET_READER_REPLAY=${W}/crafted -- refresh-finviz)
cjq "refresh-finviz writes the table" '.ok == true and .rows >= 2' "${out}"
[ -s "${VMR}/finviz_info.csv" ] && ok "  the table is there" || fail "  no table after refresh-finviz"
touch -d '2 hours ago' "${VMR}/finviz_info.csv"
printf 'OK\n<html>Please log in</html>\n' > "${W}/crafted/${h}.txt"
out=$(reader OSA_MARKET_READER_REPLAY=${W}/crafted -- refresh-finviz)
cjq "an answer whose first line is not the Ticker header is refused" '.error | test("^FetchError: no table")' "${out}"
head -c 9 "${VMR}/finviz_info.csv" | grep -q '"Ticker"' && ok "  the old table is kept" || fail "  the table was replaced"
chmod 555 "${VMR}"
out=$(reader OSA_MARKET_READER_REPLAY=${W}/crafted -- refresh-finviz)
cjq "an unwritable var/ is a clear error of the refresher" '.error | test("^PermissionError")' "${out}"
chmod 755 "${VMR}"; rm -f "${VMR}/finviz_info.csv"; chmod 555 "${VMR}"
out=$(reader OSA_MARKET_READER_REPLAY=${FIX}/paid -- engine_info AAPL)
cjq "  and the reader still answers (per-ticker export)" '.info.marketCap > 0' "${out}"
chmod 755 "${VMR}"
out=$(reader OSA_MARKET_READER_REPLAY=${W}/empty -- news_options '^VIX' 2026-11-20)
cjq "a symbol Alpaca does not take: DataError, no request" '.error | test("^DataError: no option contracts")' "${out}"

# ---- 2. offline: yahoo_child.h's source order against fake children ------------------------------------------------
mkdir -p "${W}/repo/python/osa_yahoo" "${W}/calls"
touch "${W}/repo/python/osa_yahoo/yahoo_child.py"
cat > "${W}/fake_reader.sh" <<'SH'
#!/bin/bash
echo "reader $*" >> "${FAKE_CALLS}"
case "${FAKE_READER}" in
    ok) echo '{"bars": [[1.0, 1, 1, 1, 1, 1]], "from": "reader"}' ;;
    error) echo '{"error": "FetchError: HTTP 500: boom"}'; exit 1 ;;
    dataerror) echo '{"error": "DataError: no price history returned for AAPL"}'; exit 1 ;;
    freefeed) echo '{"error": "FreeFeedError: slot: IEX volumes only"}'; exit 1 ;;
    hang) sleep 30 ;;
    deadline) echo "{\"bars\": [[1.0, 1, 1, 1, 1, 1]], \"left\": $(( OSA_MARKET_READER_DEADLINE - $(date +%s) ))}" ;;
    partial) echo '{"ok": true, "fund": {"Market_Cap": 1, "Country": "USA"}}' ;;
    news) echo '{"info": {"totalCash": 1, "floatShares": 1, "shortPercentOfFloat": 0.1, "marketCap": 1, "averageVolume": 1, "sharesOutstanding": 1, "sector": "S", "industry": "I", "fullTimeEmployees": 1}}' ;;
    multi) echo '{"bars": {"AAPL": [["2026-11-19", 1, 1, 1, 1, 1]]}, "missing": ["XYZ", "QQQ"], "failed": []}' ;;
esac
SH
cat > "${W}/fake_python.sh" <<'SH'
#!/bin/bash
shift 2
echo "yfinance $* PYTHONPATH=${PYTHONPATH}" >> "${FAKE_CALLS}"
case "${FAKE_PY}" in
    ok) echo '{"bars": [[2.0, 2, 2, 2, 2, 2]], "from": "yfinance"}' ;;
    error) echo '{"error": "HTTPError: 429"}'; exit 1 ;;
    full) echo '{"ok": true, "fund": {"Market_Cap": 2, "Float_Shares": 2, "Country": "United States", "Last_Split_Factor": "2:1"}}' ;;
    news) echo '{"info": {"operatingCashflow": -5, "marketCap": 9}}' ;;
    multi) echo '{"bars": {"XYZ": [["2026-11-19", 2, 2, 2, 2, 2]]}, "failed": ["QQQ: boom"]}' ;;
esac
SH
chmod +x "${W}/fake_reader.sh" "${W}/fake_python.sh"
KEEP_PAUSE=0
order() {          # NAME EXPECTED_STDOUT_JQ EXPECTED_CALLS [ENV...] -- MODE ARGS
    local name=$1 want=$2 calls=$3; shift 3
    local envs=()
    while [ "$1" != "--" ]; do envs+=("$1"); shift; done; shift
    : > "${W}/calls/c"
    [ "${KEEP_PAUSE}" == "1" ] || rm -f "${VMR}/reader_failing"
    local out
    out=$(cd / && env -u OSA_DATA_FEEDS OSA_REPO=${W}/repo OSA_MARKET_READER=${W}/fake_reader.sh OSA_PYTHON=${W}/fake_python.sh \
          FAKE_CALLS=${W}/calls/c OSA_YAHOO_CHILD_LOG=0 OSA_DATA_FEEDS_LOG=0 "${envs[@]}" timeout 60 "${TBIN}" 10 "$@" 2> /dev/null)
    local got
    got=$(awk '{print $1}' "${W}/calls/c" | tr '\n' ' ' | sed 's/ $//')
    if [ "${got}" != "${calls}" ]; then fail "${name}: children ${got:-none}, expected ${calls}" "${out}"
    elif [[ "${want}" == ChildError* ]]; then
        if [[ "${out}" == ${want}* ]]; then ok "${name}"; else fail "${name}" "${out}"; fi
    elif printf '%s\n' "${out}" | jq -e "${want}" > /dev/null 2>&1; then ok "${name}"
    else fail "${name}" "${out}"; fi
}
order "paid: the reader answers, yfinance not asked" '.from == "reader"' "reader" FAKE_READER=ok FAKE_PY=ok -- bars AAPL 5d 5m
order "paid: a reader error falls back to yfinance (source tagged)" '.from == "yfinance" and .source == "yfinance"' "reader yfinance" FAKE_READER=error FAKE_PY=ok -- bars AAPL 5d 5m
order "paid: both fail -> yfinance's error" 'ChildError HTTPError: 429' "reader yfinance" FAKE_READER=error FAKE_PY=error -- bars AAPL 5d 5m
order "paid: an empty reader answer (DataError) asks yfinance" '.from == "yfinance"' "reader yfinance" FAKE_READER=dataerror FAKE_PY=ok -- day AAPL 2026-11-19 1m
[ -e "${VMR}/reader_failing" ] && fail "  a DataError paused the reader" || ok "  a DataError does not pause the reader"
order "free (env): yfinance first" '.from == "yfinance"' "yfinance" OSA_DATA_FEEDS=free FAKE_READER=ok FAKE_PY=ok -- bars AAPL 5d 5m
order "free: a yfinance error falls back to the reader" '.from == "reader"' "yfinance reader" OSA_DATA_FEEDS=free FAKE_READER=ok FAKE_PY=error -- bars AAPL 5d 5m
order "free: yfinance's error when the reader refuses IEX volumes" 'ChildError HTTPError: 429' "yfinance reader" OSA_DATA_FEEDS=free FAKE_READER=freefeed FAKE_PY=error -- slot AAPL 5d 2026-11-19T14:30:00+00:00
order "paid: info keys the reader lacks come from yfinance, the reader's kept" \
      '.ok == true and .fund.Market_Cap == 1 and .fund.Float_Shares == 2 and .fund.Country == "USA" and .fund.Last_Split_Factor == "2:1"' \
      "reader yfinance" FAKE_READER=partial FAKE_PY=full -- yahoo_info AAPL
rm -rf "${VMR}/fill"
order "news_info: operatingCashflow (slow key) from yfinance once" '.info.operatingCashflow == -5 and .info.marketCap == 1' \
      "reader yfinance" FAKE_READER=news FAKE_PY=news -- news_info AAPL
order "  then from the 7 day fill record, yfinance not asked" '.info.operatingCashflow == -5 and .info.marketCap == 1' \
      "reader" FAKE_READER=news FAKE_PY=news -- news_info AAPL
order "multi-symbol: yfinance asked for the missing symbols only, merged" \
      '(.bars | keys) == ["AAPL","XYZ"] and .missing == ["QQQ"] and .failed == ["QQQ: boom"]' "reader yfinance" FAKE_READER=multi FAKE_PY=multi -- hold_history 1d 2026-11-01 2 AAPL XYZ QQQ
grep -q "^yfinance hold_history 1d 2026-11-01 2 XYZ QQQ " "${W}/calls/c" && ok "  the backup's argv names XYZ QQQ only" || fail "  the backup's argv" "$(cat "${W}/calls/c")"
t0=$(date +%s)
order "a hung reader is killed in its 40 % of the time, yfinance answers" '.from == "yfinance"' "reader yfinance" FAKE_READER=hang FAKE_PY=ok -- bars AAPL 5d 5m
t1=$(date +%s)
[ $((t1 - t0)) -le 6 ] && ok "  within $((t1 - t0)) s of the 10 s limit" || fail "  took $((t1 - t0)) s"
order "the reader is told its deadline (40 % of 10 s)" '.left >= 2 and .left <= 4' "reader" FAKE_READER=deadline FAKE_PY=ok -- bars AAPL 5d 5m
order "a reader request failure pauses it" '.from == "yfinance"' "reader yfinance" FAKE_READER=error FAKE_PY=ok -- bars AAPL 5d 5m
KEEP_PAUSE=1
order "  the next call goes to yfinance first" '.from == "yfinance"' "yfinance" FAKE_READER=ok FAKE_PY=ok -- bars AAPL 5d 5m
order "  the reader as backup answers and ends the pause" '.from == "reader"' "yfinance reader" FAKE_READER=ok FAKE_PY=error -- bars AAPL 5d 5m
order "  then the reader is first again" '.from == "reader"' "reader" FAKE_READER=ok FAKE_PY=ok -- bars AAPL 5d 5m
KEEP_PAUSE=0
order "OSA_YAHOO_CHILD_SOURCE=reader: no backup" 'ChildError FetchError: HTTP 500' "reader" OSA_YAHOO_CHILD_SOURCE=reader FAKE_READER=error FAKE_PY=ok -- bars AAPL 5d 5m
order "OSA_YAHOO_CHILD_SOURCE=yfinance: yfinance only" '.from == "yfinance"' "yfinance" OSA_YAHOO_CHILD_SOURCE=yfinance FAKE_READER=ok FAKE_PY=ok -- bars AAPL 5d 5m
grep -q "PYTHONPATH=${W}/repo/python" "${W}/calls/c" && ok "the yfinance child gets the repo's python/ as PYTHONPATH" || fail "PYTHONPATH of the yfinance child" "$(cat "${W}/calls/c")"
printf '# the data feeds switch\n\n   free   # the free feeds\npaid\n' > "${W}/data/flags/data_feeds"
order "the flag file's first word (free) orders the children" '.from == "yfinance"' "yfinance" OSA_DATA=${W}/data FAKE_READER=ok FAKE_PY=ok -- bars AAPL 5d 5m
order "OSA_DATA_FEEDS=paid overrides the flag file" '.from == "reader"' "reader" OSA_DATA=${W}/data OSA_DATA_FEEDS=paid FAKE_READER=ok FAKE_PY=ok -- bars AAPL 5d 5m
printf 'nonsense\n' > "${W}/data/flags/data_feeds"
order "an unknown word in the flag file means paid" '.from == "reader"' "reader" OSA_DATA=${W}/data FAKE_READER=ok FAKE_PY=ok -- bars AAPL 5d 5m
err=$(cd / && env -u OSA_DATA_FEEDS OSA_REPO=${W}/repo OSA_MARKET_READER=${W}/fake_reader.sh OSA_PYTHON=${W}/fake_python.sh FAKE_CALLS=${W}/calls/c \
      OSA_YAHOO_CHILD_LOG=0 FAKE_READER=ok "${TBIN}" 10 bars AAPL 5d 5m 2>&1 > /dev/null)
[[ "${err}" == *"WARNING data_feeds: 'nonsense'"*"INFO data_feeds: paid"* ]] && ok "  a WARNING names the word, an INFO line the mode" || fail "  the data_feeds lines" "${err}"
rm -f "${W}/data/flags/data_feeds"

# ---- 3. live comparison against the yfinance child (opt in) ---------------------------------------------------------
if [ "${OSA_MARKET_READER_LIVE}" == "1" ]; then
    load_keys
    live_dates
    PY=${OSA_PYTHON:-python3}
    echo "---- live: osa_market_reader (paid) against the yfinance child, ${TODAY}"
    n=0
    live() {       # MODE ARGS...
        local mode=$1
        n=$((n + 1))
        (cd / && OSA_DATA_FEEDS=paid OSA_MARKET_READER_FINVIZ_CACHE=0 timeout 120 "${BIN}" "$@" > "${W}/c${n}" 2> /dev/null)
        (cd / && PYTHONPATH=${REPO}/python timeout 120 ${PY} -m osa_yahoo.yahoo_child "$@" > "${W}/p${n}" 2> /dev/null)
        echo "  $* -> $(python3 -I "${FIX}/compare.py" "${mode}" "${W}/c${n}" "${W}/p${n}")"
        sleep 1
    }
    for s in AAPL MSFT SPY; do
        live yahoo_info ${s}; live news_info ${s}; live engine_info ${s}
        live bars ${s} 5d 5m; live bars ${s} 1mo 1d; live bars ${s} 5d 1h
        live slot ${s} 5d "${DAY}T14:30:00+00:00" "${DAY}T15:30:00+00:00"
        live news_bars ${s} 8
        live day ${s} "${DAY}" 5m
    done
    live news_options AAPL "${TODAY}" 7 1
    live news_options SPY "${TODAY}"
    live news_runner_bars AAPL MSFT SPY
    live news_daily "${MONTH_AGO}" "${TODAY}" 20 AAPL MSFT SPY
    live hold_history 1d "${MONTH_AGO}" 2 AAPL MSFT SPY
    live hold_history 60m "${WEEK_AGO}" 2 AAPL MSFT SPY
fi

echo "${passed} passed, ${failed} failed"
[ "${failed}" == "0" ]
