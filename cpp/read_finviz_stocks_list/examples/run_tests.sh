#!/bin/bash
# Checks read_finviz_stocks_list against the example tables in this directory:
# every table type, read from finvizfinance, Finviz Elite and raw Elite export
# files, must give the same values.
#
# Usage: ./run_tests.sh [path/to/read_finviz_stocks_list]

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

PROG=${1:-$(dirname "$0")/../../bin/read_finviz_stocks_list}
[ -x "${PROG}" ] && PROG=$(cd "$(dirname "${PROG}")" && pwd)/$(basename "${PROG}")
cd "$(dirname "$0")" || exit 1
if [ ! -x "${PROG}" ]; then
    echo "ERROR - ${PROG} not found, build first: cmake -S cpp -B cpp/build && cmake --build cpp/build"
    exit 1
fi

failed=0
passed=0

# check NAME EXPECTED ARGS...: the program's stdout must equal EXPECTED.
# With SKIP_HEADER=1 the first output line (a CSV header) is left out, with
# FIRST_LINE=1 only the first line is compared.
check() {
    local name="$1" expected="$2"
    shift 2
    local actual
    actual=$("${PROG}" "$@" 2>/dev/null)
    [ "${SKIP_HEADER}" == "1" ] && actual=$(echo "${actual}" | sed 1d)
    [ "${FIRST_LINE}" == "1" ] && actual=$(echo "${actual}" | head -1)
    if [ "${actual}" == "${expected}" ]; then
        passed=$((passed + 1))
    else
        failed=$((failed + 1))
        echo "FAIL - ${name}"
        echo "  expected: ${expected}"
        echo "  actual:   ${actual}"
    fi
}

# Every source of a table must read the same numbers
for t in overview valuation financial ownership performance technical; do
    for f in elite_export_${t}.csv finvizfinance_${t}.csv finvizelite_${t}.csv; do
        [ -f "${f}" ] || continue
        SKIP_HEADER=1 check "${f} change and volume" \
              "$(printf 'AAPL,335.76,0.64,7081848\nSNDL,1.95,-3.47,2500100')" \
              --csv --columns=price,change,volume "${f}"
        FIRST_LINE=1 check "${f} detected as ${t}" "Tables: ${t}" --list_columns "${f}" --table=${t}
    done
done

for f in elite_export_overview.csv finvizfinance_overview.csv; do
    SKIP_HEADER=1 check "${f} market cap" "$(printf 'AAPL,4900140000000\nSNDL,512300000')" --csv --columns=cap "${f}"
done
for f in elite_export_ownership.csv finvizfinance_ownership.csv finvizelite_ownership.csv; do
    SKIP_HEADER=1 check "${f} share counts" \
          "$(printf 'AAPL,52340500,14580200000,0.75\nSNDL,3420100,255100000,6.4')" \
          --csv --columns=avg_volume,float,short_float "${f}"
done
for f in elite_export_technical.csv finvizfinance_technical.csv finvizelite_technical.csv; do
    check "${f} technical" "AAPL, RSI = 61.25, SMA50 = 4.3%, ATR = 5.82" --min=rsi:50 --columns=rsi,sma50,atr "${f}"
done
for f in elite_export_performance.csv finvizfinance_performance.csv; do
    check "${f} performance" "SNDL, Perf Year = -45.6%, Rel Volume = 1.85" \
          --sortby=perf_year --columns=perf_year,rel_volume --max=perf_year:-10% "${f}"
done
for f in elite_export_valuation.csv finvizfinance_valuation.csv; do
    check "${f} valuation" "AAPL, Fwd P/E = 33.10, EPS this Y = 10.25%" --min=fwd_pe:1 --columns=fwd_pe,eps_this_y "${f}"
done
for f in elite_export_financial.csv finvizfinance_financial.csv; do
    check "${f} financial" "SNDL, Curr R = 6.10, Profit M = -25.6%" --max=roe:0 --columns=curr_r,profit_m "${f}"
done

# Joined tables: overview + technical + ownership by ticker
check "join" "$(printf 'Ticker,Company,RSI,Short Float\nAAPL,Apple Inc,61.25,0.75\nSNDL,SNDL Inc,34.8,6.4')" \
      --csv --columns=company,rsi,short_float elite_export_overview.csv finvizelite_technical.csv finvizfinance_ownership.csv

# Legacy overview listing and top lists
check "legacy listing" \
      'AA, Volume = 7.37M, Change = 5.88%, "Price = $49.36", Market Cap = 9.18B, P/E = 13.19, Country = USA, Company = Alcoa Corporation, Sector = Basic Materials, Industry = Aluminum' \
      --change=5 ../finviz_stocks_list_example.csv
check "top by rsi" "$(printf 'AAPL, RSI = 61.25\nSNDL, RSI = 34.80')" --top=1 --top_by=rsi --columns=rsi finvizfinance_technical.csv
check "top10 filters" "$(printf 'SNDL, Change = -3.47%%\nSNDL, Change = -3.47%%')" --top10 --lower_price=10 --columns=change elite_export_overview.csv

# Errors
"${PROG}" --sortby=rsi elite_export_overview.csv >/dev/null 2>&1 && { echo "FAIL - sort by a missing column"; failed=$((failed + 1)); }
"${PROG}" --table=bogus elite_export_overview.csv >/dev/null 2>&1 && { echo "FAIL - unknown table"; failed=$((failed + 1)); }

echo "${passed} passed, ${failed} failed"
[ ${failed} -eq 0 ]
