#!/bin/bash
#
# run_osa_ticker_reader_tests.sh - cpp/bin/osa_ticker_reader (the TAM / FAM per-ticker reads from Alpaca, Finviz
# Elite and SEC EDGAR) offline: every op's answer shape on the paid feeds and the free ones, answered from the
# recorded HTTP bodies in automate/tests/ticker_reader/http (trimmed; no keys, no account data; the clock fixed at
# the recording). No network.
#
#   automate/tests/run_osa_ticker_reader_tests.sh
#   automate/tests/run_osa_ticker_reader_tests.sh --live [SYM ...]
#        also (opt-in, light network) the C++ reader and python/osa_yahoo/ticker_serve.py (yfinance) on the same
#        requests for 3 symbols (default AAPL SOFI PLUG): per op who answered, the coverage and the differences.
#        Keys from the secrets database (automate/osa_keys.sh finviz news) in this script's shell only.
#
# Needs cpp/bin/osa_ticker_reader (cmake --build cpp/build --target osa_ticker_reader) and jq.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
BIN=${REPO}/cpp/bin/osa_ticker_reader
FIX=${REPO}/automate/tests/ticker_reader
if [ ! -x "${BIN}" ]; then
    echo "ERROR - ${BIN} is not built (cmake --build cpp/build --target osa_ticker_reader)"
    exit 1
fi
command -v jq > /dev/null || { echo "ERROR - jq is not installed"; exit 1; }
LIVE=0
SYMS=()
for a in "$@"; do
    if [ "$a" == "--live" ]; then LIVE=1; else SYMS+=("$a"); fi
done
W=$(mktemp -d /tmp/osa_ticker_reader_test_XXXXXX)
trap 'rm -rf -- "${W:?}"' EXIT
failed=0
passed=0
replay() {         # FEED REQUESTS OUT
    (cd / && env -u OSA_DATA -u OSAdata -u OSAvar -u APCA_API_KEY_ID -u APCA_API_SECRET_KEY -u FINVIZ_AUTH_TOKEN -u OSA_SEC_USER_AGENT \
        TZ=${READER_TZ:-America/New_York} OSA_TICKER_READER_NOW=${READER_NOW:-1795186800} OSA_TICKER_READER_HTTP_REPLAY=${FIX}/http \
        OSA_TICKER_READER_CACHE=${W}/cache_$1 timeout 60 ${BIN} --feed $1 < $2 > $3 2> $3.err)
}
t() {              # NAME FILE LINE JQ-EXPRESSION (true = pass)
    local got
    got=$(sed -n "$3p" "$2" | jq -e "$4" 2> /dev/null)
    if [ $? -eq 0 ] && [ "${got}" == "true" ]; then
        passed=$((passed + 1)); echo "ok   $1"
    else
        failed=$((failed + 1)); echo "FAIL $1"; echo "  line $3: $(sed -n "$3p" "$2" | cut -c1-300)"
    fi
}
P=${W}/paid.out
replay paid ${FIX}/requests_paid.jsonl ${P}
t "ready" ${P} 1 '.ready == true'
t "history: 80 daily bars, naive, int volume" ${P} 2 '(.bars.index | length) == 80 and .bars.tz == null and .bars.v_dtype == "int64" and (.bars.index[0] | test("^\\d{4}-\\d{2}-\\d{2} 00:00:00$")) and ([.bars.o, .bars.h, .bars.l, .bars.c, .bars.v] | map(length) | unique) == [80]'
t "options: the expirations" ${P} 3 '.expirations == ["2026-11-20", "2026-11-27"]'
t "chain: yfinance option_chain columns and dtypes" ${P} 4 '.calls.columns == ["contractSymbol","lastTradeDate","strike","lastPrice","bid","ask","change","percentChange","volume","openInterest","impliedVolatility","inTheMoney","contractSize","currency"] and .puts.columns == .calls.columns and .calls.dtypes[9] == "int64" and .calls.dtypes[11] == "bool"'
t "chain: calls and puts with strikes, open interest, IVs" ${P} 4 '(.calls.rows | length) > 5 and (.puts.rows | length) > 5 and ([.calls.rows[][2]] | . == sort) and ([.calls.rows[][9] | type] | unique) == ["number"] and ([.calls.rows[] | select(.[10] != null and .[10] > 0)] | length) > 0 and ([.calls.rows[] | select(.[11] == true)] | length) > 0'
t "news: Yahoo's item layout, at most 10 items as yfinance" ${P} 5 '(.news | length) > 3 and (.news | length) <= 10 and (.news | all(.content.title != "" and (.content.pubDate | test("^\\d{4}-\\d{2}-\\d{2}T")) and .content.provider.displayName != null and .content.canonicalUrl.url != null))'
t "upgrades: the frame tam_data.h reads" ${P} 6 '.upgrades.columns == ["GradeDate","Firm","ToGrade","FromGrade","Action","priceTargetAction","currentPriceTarget","priorPriceTarget"] and (.upgrades.rows | length) > 2 and (.upgrades.rows | all(.[4] as $a | ["up","down","main","init","reit"] | index($a) != null)) and (.upgrades.rows | all(.[1] != ""))'
t "upgrades: an upgrade with both grades" ${P} 6 '[.upgrades.rows[] | select(.[4] == "up" and .[2] != "" and .[3] != "")] | length > 0'
t "upgrades: a company headline ('Apple Initiates Replacement Program') is no analyst action" ${P} 6 '[.upgrades.rows[] | select(.[1] == "Apple")] | length == 0'
t "upgrades: a price target headline gives the target and the prior one" ${P} 6 '[.upgrades.rows[] | select(.[1] == "Phillip Securities" and .[6] == 310 and .[7] == 300 and .[5] == "Adjusts")] | length == 1'
t "calendar: a past earnings date is left out, the ex-dividend date kept" ${P} 7 '.calendar["Ex-Dividend Date"] == "2026-11-12" and (.calendar | has("Earnings Date") | not)'
t "info: the 7 short interest keys, typed" ${P} 8 '(.info | keys | length) == 7 and .info.sharesShort.t == "int" and .info.floatShares.v > 1e9 and .info.shortRatio.t == "float" and .info.sharesShortPriorMonth.v == null and .info.dateShortInterest.v == null'
t "profile: Finviz keys, the last split, EDGAR cash flows" ${P} 9 '.info.marketCap > 1e12 and .info.longName == "Apple Inc" and .info.exchange == "NMS" and .info.quoteType == "EQUITY" and .info.lastSplitFactor == "4:1" and (.info.lastSplitDate | type) == "number" and (.info.operatingCashflow | type) == "number" and (.info.freeCashflow | type) == "number" and (.info | has("city") | not)'
t "splits: Alpaca corporate actions" ${P} 10 '.splits == [["2020-08-31", 4.0]]'
t "balance: the Altman Z'' rows, newest first" ${P} 11 '(.statement.index | index("Total Assets")) != null and (.statement.index | index("Current Assets")) != null and (.statement.index | index("Current Liabilities")) != null and (.statement.index | index("Retained Earnings")) != null and (.statement.index | index("Stockholders Equity")) != null and (.statement.index | index("Total Liabilities Net Minority Interest")) != null and (.statement.index | index("Working Capital")) != null and .statement.rows[0][0] == 404548000000.0 and ((.statement.rows[0] | length) as $n | .statement.rows | all(length == $n))'
t "income: annual, operating income" ${P} 12 '(.statement.index | index("Operating Income")) as $i | $i != null and .statement.rows[$i][0] == 158063000000.0 and (.statement.index | index("Total Revenue")) != null'
t "an index symbol: Unavailable" ${P} 13 '.type == "Unavailable" and (.throttle | has("requests"))'
t "an unknown op: ValueError" ${P} 14 '.type == "ValueError"'
t "every answer carries the throttle" ${P} 2 '.throttle.requests >= 0 and .throttle.slept >= 0'
F=${W}/free.out
replay free ${FIX}/requests_free.jsonl ${F}
t "free: ready" ${F} 1 '.ready == true'
t "free: no history (no IEX bars as a backup)" ${F} 2 '.type == "Unavailable"'
t "free: balance from SEC EDGAR" ${F} 3 '(.statement.index | index("Total Assets")) != null'
t "free: income from SEC EDGAR" ${F} 4 '(.statement.index | index("Operating Income")) != null'
t "free: info is not served (no Finviz Elite)" ${F} 5 '.type == "Unavailable" and (.error | test("free data feeds"))'
t "free: chain is not served" ${F} 6 '.type == "Unavailable"'
# SEC EDGAR: a tag change (the newest tag wins over a stale one), stale facts left out, a sum or difference only of
# one period, USD only (the synthetic company TAGX in the fixtures)
X=${W}/tagx.out
replay paid ${FIX}/requests_tagx.jsonl ${X}
t "EDGAR: operating cash flow TTM from the newer tag (not the 2019 one)" ${X} 2 '.info.operatingCashflow == -500'
t "EDGAR: no free cash flow from a capital spending of another period" ${X} 2 '(.info | has("freeCashflow")) | not'
t "EDGAR: no EBITDA from a non-USD D&A" ${X} 2 '(.info | has("ebitda")) | not'
t "EDGAR: total debt of the newest period (not the stale long term debt; no short term borrowings of another period)" ${X} 2 '.info.totalDebt == 320'
t "EDGAR: a balance sheet over 15 months old is no statement (the backup is asked)" ${X} 3 '.statement == null'
t "EDGAR: income from the new revenue tag" ${X} 4 '(.statement.index | index("Total Revenue")) as $i | .statement.rows[$i][0] == 222'
# the reader's clock is US Eastern whatever TZ it is started with: at 22:00 US Eastern (03:00 UTC the next day) the
# session day, the bars and the expirations are still those of the US Eastern day
U=${W}/paid_utc.out
READER_TZ=UTC READER_NOW=1795230000 replay paid ${FIX}/requests_paid.jsonl ${U}
if cmp -s <(sed -n 2,4p ${P} | jq -c 'del(.throttle)') <(sed -n 2,4p ${U} | jq -c 'del(.throttle)'); then
    passed=$((passed + 1)); echo "ok   TZ=UTC: the bars, expirations and chain are the same as under US Eastern"
else
    failed=$((failed + 1)); echo "FAIL TZ=UTC: the answers differ from US Eastern"
fi
# no fixture, no network: a clean error
printf '%s\n' '{"retries": 0}' '{"op":"profile","symbol":"MSFT"}' '{"quit":true}' > ${W}/miss.jsonl
replay paid ${W}/miss.jsonl ${W}/miss.out
t "replay: a request with no fixture fails cleanly" ${W}/miss.out 2 '(.error | test("no fixture")) and .type == "FetchError"'
# no keys and no replay: Unavailable, never a request
printf '%s\n' '{"retries": 0}' '{"op":"info","symbol":"AAPL"}' '{"op":"news","symbol":"AAPL"}' '{"quit":true}' > ${W}/nokeys.jsonl
(cd / && env -u APCA_API_KEY_ID -u APCA_API_SECRET_KEY -u FINVIZ_AUTH_TOKEN -u OSA_SEC_USER_AGENT OSA_TICKER_READER_CACHE=${W}/c2 \
    timeout 30 ${BIN} --feed paid < ${W}/nokeys.jsonl > ${W}/nokeys.out 2> /dev/null)
t "no Finviz token: Unavailable" ${W}/nokeys.out 2 '.type == "Unavailable" and (.error | test("FINVIZ_AUTH_TOKEN"))'
t "no Alpaca keys: Unavailable" ${W}/nokeys.out 3 '.type == "Unavailable" and (.error | test("Alpaca keys"))'
if [ ${LIVE} -eq 1 ]; then
    [ ${#SYMS[@]} -eq 0 ] && SYMS=(AAPL SOFI PLUG)
    # the chain's expiration: the next Friday at least 5 days out
    EXP=$(for d in $(seq 5 11); do x=$(date -d "+${d} days" +%Y-%m-%d); [ $(date -d ${x} +%u) -eq 5 ] && echo ${x} && break; done)
    echo "== live comparison (C++ reader vs python ticker_serve), chain ${EXP}"
    (
        . ${REPO}/automate/osa_keys.sh finviz news > /dev/null 2>&1
        export OSA_TICKER_READER_CACHE=${W}/live_cache TZ=America/New_York
        for s in "${SYMS[@]}"; do
            {
                echo '{"retries": 1, "wait": 2.0, "request_delay": 1.0}'
                echo "{\"op\":\"history\",\"symbol\":\"${s}\",\"period\":\"1y\",\"interval\":\"1d\"}"
                echo "{\"op\":\"options\",\"symbol\":\"${s}\"}"
                echo "{\"op\":\"chain\",\"symbol\":\"${s}\",\"expiration\":\"${EXP}\"}"
                for op in news upgrades calendar info profile splits balance income; do echo "{\"op\":\"${op}\",\"symbol\":\"${s}\"}"; done
                echo '{"quit": true}'
            } > ${W}/live_${s}.jsonl
            (cd / && timeout 600 ${BIN} --feed paid < ${W}/live_${s}.jsonl > ${W}/live_${s}.cpp 2> ${W}/live_${s}.cpp.err)
            (cd ${REPO}/python && timeout 600 python3 -m osa_yahoo.ticker_serve < ${W}/live_${s}.jsonl > ${W}/live_${s}.py 2> ${W}/live_${s}.py.err)
            python3 -I ${FIX}/compare_live.py ${W}/live_${s}.cpp ${W}/live_${s}.py ${s}
        done
    )
fi
echo "== osa_ticker_reader: ${passed} passed, ${failed} failed"
[ ${failed} -eq 0 ]
