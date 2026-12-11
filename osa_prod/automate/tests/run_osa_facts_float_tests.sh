#!/bin/bash
# run_osa_facts_float_tests.sh: the facts cache's float fill (cpp/osa_news_hot/facts_cache.h, 12/08/2026) through
# `osa_news_hot rules` (fn facts_build, canned Yahoo answers, a fixed clock) on a scratch data root: the recent SIP
# gainers join the universe first (today's history folder only with gainer_days 1, never a later day), the Finviz
# profile table fills float_shares for every listing without a read float (a Yahoo / FAM float is never replaced, an
# older fill is), a record's shares_outstanding is the last resort, every float is marked (float_from, float_as_of), a
# record the fill made alone does not join the next night's universe unless another file has it, and without the
# options the build is as before (no float_from, the old stats). Offline: no network, no keys, no ~/osa_data.
#
#   automate/tests/run_osa_facts_float_tests.sh
#
# Needs cpp/bin/osa_news_hot (cmake --build cpp/build --target osa_news_hot).

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$(cd "${HERE}/../.." && pwd)
HOT=${REPO}/cpp/bin/osa_news_hot
[ -x "${HOT}" ] || { echo "FAIL no ${HOT} (build it first)"; exit 1; }
W=$(mktemp -d "${TMPDIR:-/tmp}/osa_facts_float.XXXXXX")
trap 'rm -rf "${W}"' EXIT
export TZ=America/New_York
pass=0; fail=0
ok() { echo "ok   $1"; pass=$((pass+1)); }
no() { echo "FAIL $1"; [ -n "$2" ] && echo "$2" | head -12 | cut -c1-300; fail=$((fail+1)); }
chk() { if eval "$2"; then ok "$1"; else no "$1" "$3"; fi; }

CLOCK=1796749200        # 2026-12-08 12:00 ET
mkdata() {              # mkdata DIR: the scratch data root
    local D=$1
    mkdir -p ${D}/news/facts ${D}/var/stock_market_data ${D}/screeners/sip/reports \
             ${D}/screeners/sip/gainers/history/2026-12-08 ${D}/screeners/sip/gainers/history/2026-12-05 \
             ${D}/screeners/sip/gainers/history/2026-12-09
    cat > ${D}/news/facts/facts.json <<'EOF'
{"updated": 1796700000, "symbols": {
 "AAA": {"float_shares": 5000000.0, "market_cap": 50000000.0, "_from": "yahoo", "_as_of": 1796700000},
 "BBB": {"shares_outstanding": 3000000.0, "market_cap": 9000000.0, "_from": "yahoo", "_as_of": 1796700000},
 "CCC": {"float_shares": 1000000.0, "float_from": "finviz_profile", "float_as_of": 1796600000},
 "LGE": {"float_shares": 900000000.0, "market_cap": 5000000000.0, "_from": "yahoo", "_as_of": 1796700000}}}
EOF
    printf 'Ticker,Company,Close\nJJJ,Jay Corp,2.5\n' > ${D}/screeners/sip/reports/sip_candidates.csv
    cat > ${D}/var/stock_market_data/finvizelite_profile_stock_table_20261207_183001_1796686201.csv <<'EOF'
Ticker,Company,Sector,Industry,Market Cap,Shares Float,Short Float,Short Ratio,Earnings Date
AAA,Aaa Inc,Healthcare,Biotech,50000000.0,9000000.0,1.00%,0.5,
CCC,Ccc Inc,Healthcare,Biotech,10000000.0,2000000.0,,0.1,
DDD,Ddd Inc,Technology,Software,20000000.0,4000000.0,,0.1,
EEE,Eee Inc,Technology,Software,1000000.0,,,0.0,
FFF,Fff Inc,Energy,Oil,3000000.0,1500000.0,,0.0,
JJJ,Jay Corp,Energy,Oil,3000000.0,2500000.0,,0.0,
EOF
    touch -d @1796686201 ${D}/var/stock_market_data/finvizelite_profile_stock_table_20261207_183001_1796686201.csv
    echo '{"phase": "pre", "rows": [{"Ticker": "GGG", "Change": 0.5}, {"Ticker": "ddd", "Change": 0.3}]}' \
        > ${D}/screeners/sip/gainers/history/2026-12-08/alpaca_gainers_pre.json
    echo '{"phase": "pre", "rows": [{"Ticker": "HHH"}]}' > ${D}/screeners/sip/gainers/history/2026-12-05/alpaca_gainers_pre.json
    echo '{"phase": "pre", "rows": [{"Ticker": "III"}]}' > ${D}/screeners/sip/gainers/history/2026-12-09/alpaca_gainers_pre.json
}
INFO='{"GGG": {"floatShares": 700000, "sharesOutstanding": 1000000, "marketCap": 3000000},
       "DDD": {"sharesOutstanding": 8000000, "marketCap": 20000000},
       "JJJ": {"marketCap": 3000000}}'
build() {               # build DIR EXTRA_JSON: one facts_build, the answer's out on stdout
    local req
    req=$(python3 -c 'import json,sys; r={"fn": "facts_build", "data": sys.argv[1], "fresh_hours": 0, "clock": float(sys.argv[2]),
"info": json.loads(sys.argv[3])}; r.update(json.loads(sys.argv[4])); print(json.dumps(r))' "$1" ${CLOCK} "${INFO}" "$2")
    echo "${req}" | "${HOT}" rules | python3 -c 'import json,sys; a=json.loads(sys.stdin.readline()); print(json.dumps(a["out"] if a["ok"] else a, sort_keys=True))'
}
fact() {                # fact DIR SYMBOL KEY: the value in facts.json ("-" when there is none)
    python3 -c 'import json,sys; s=json.load(open(sys.argv[1]+"/news/facts/facts.json"))["symbols"]; r=s.get(sys.argv[2])
print("-" if r is None or sys.argv[3] not in r else json.dumps(r[sys.argv[3]]))' "$1" "$2" "$3"
}
stat_of() { python3 -c 'import json,sys; d=json.loads(sys.argv[1]); v=d
for k in sys.argv[2].split("."): v=v.get(k) if isinstance(v, dict) else None
print(json.dumps(v))' "$1" "$2"; }

# ---- 1. the fill on
D=${W}/on; mkdata ${D}
S1=$(build ${D} '{"gainer_days": 1, "float_fill": true}')
chk "universe: today's gainers first, the fill-only CCC left out, LGE large (5 symbols)" '[ "$(stat_of "${S1}" symbols)" = 5 ] && [ "$(stat_of "${S1}" large)" = 1 ] && [ "$(stat_of "${S1}" gainers)" = 2 ]' "${S1}"
chk "universe: no older (HHH) or later (III) day's gainer" '[ "$(fact ${D} HHH _from)" = "-" ] && [ "$(fact ${D} III _from)" = "-" ]' "${S1}"
chk "reads: GGG, DDD, JJJ from Yahoo, AAA and BBB failed (no canned answer)" '[ "$(stat_of "${S1}" yahoo)" = 3 ] && [ "$(stat_of "${S1}" failed)" = 2 ]' "${S1}"
chk "GGG: the Yahoo float, marked yahoo" '[ "$(fact ${D} GGG float_shares)" = 700000 ] && [ "$(fact ${D} GGG float_from)" = "\"yahoo\"" ] && [ "$(fact ${D} GGG float_as_of)" = "${CLOCK}.0" ]' "$(fact ${D} GGG float_shares) $(fact ${D} GGG float_from) $(fact ${D} GGG float_as_of)"
chk "AAA: the read float stays (not the profile 9M), its source marked from _from" '[ "$(fact ${D} AAA float_shares)" = 5000000.0 ] && [ "$(fact ${D} AAA float_from)" = "\"yahoo\"" ]' "$(fact ${D} AAA float_shares) $(fact ${D} AAA float_from)"
chk "BBB: no float anywhere, shares_outstanding as the last resort, marked" '[ "$(fact ${D} BBB float_shares)" = 3000000.0 ] && [ "$(fact ${D} BBB float_from)" = "\"shares_outstanding\"" ] && [ "$(fact ${D} BBB float_as_of)" = 1796700000 ]' "$(fact ${D} BBB float_shares) $(fact ${D} BBB float_from)"
chk "CCC: an older fill is replaced by the newer profile table, as of the table's time" '[ "$(fact ${D} CCC float_shares)" = 2000000.0 ] && [ "$(fact ${D} CCC float_from)" = "\"finviz_profile\"" ] && [ "$(fact ${D} CCC float_as_of)" = 1796686201.0 ] && [ "$(fact ${D} CCC _from)" = "-" ]' "$(fact ${D} CCC float_shares) $(fact ${D} CCC float_as_of)"
chk "DDD: Yahoo has no float, the profile's (not shares outstanding 8M)" '[ "$(fact ${D} DDD float_shares)" = 4000000.0 ] && [ "$(fact ${D} DDD float_from)" = "\"finviz_profile\"" ] && [ "$(fact ${D} DDD _from)" = "\"yahoo\"" ]' "$(fact ${D} DDD float_shares) $(fact ${D} DDD float_from)"
chk "FFF: a listing never read gets a fill-only record (no _from, no _as_of)" '[ "$(fact ${D} FFF float_shares)" = 1500000.0 ] && [ "$(fact ${D} FFF _from)" = "-" ] && [ "$(fact ${D} FFF _as_of)" = "-" ]' "$(fact ${D} FFF float_shares)"
chk "EEE: a profile row without a float adds nothing" '[ "$(fact ${D} EEE float_shares)" = "-" ]'
chk "LGE: a large company's read float stays" '[ "$(fact ${D} LGE float_shares)" = 900000000.0 ]'
chk "stats: the fill counts (5 profile floats, AAA's not used: 3 new, 1 updated, 1 shares outstanding)" '[ "$(stat_of "${S1}" float_fill.profile_rows)" = 5 ] && [ "$(stat_of "${S1}" float_fill.finviz_new)" = 3 ] && [ "$(stat_of "${S1}" float_fill.finviz_updated)" = 1 ] && [ "$(stat_of "${S1}" float_fill.outstanding)" = 1 ]' "$(stat_of "${S1}" float_fill)"
chk "stats: every cached symbol has a float (8 of 8: JJJ's Yahoo answer had none, the profile's)" '[ "$(stat_of "${S1}" with_float)" = 8 ] && [ "$(stat_of "${S1}" cached)" = 8 ] && [ "$(fact ${D} JJJ float_from)" = "\"finviz_profile\"" ]' "${S1}"
chk "the facts reader sees the filled float (facts_get FFF)" '[ "$(echo "{\"fn\": \"facts_get\", \"data\": \"${D}\", \"symbol\": \"fff\"}" | "${HOT}" rules | python3 -c "import json,sys; print(json.loads(sys.stdin.readline())[\"out\"].get(\"float_shares\"))")" = 1500000.0 ]'

# ---- 2. the next night: the fill-only records (CCC, FFF) stay out of the universe, JJJ (in sip_candidates) stays in
S2=$(build ${D} '{"gainer_days": 1, "float_fill": true}')
chk "next night: the same 5 symbols (fill-only CCC and FFF not read)" '[ "$(stat_of "${S2}" symbols)" = 5 ] && [ "$(fact ${D} FFF _from)" = "-" ]' "${S2}"
chk "next night: the floats unchanged" '[ "$(fact ${D} CCC float_shares)" = 2000000.0 ] && [ "$(fact ${D} BBB float_from)" = "\"shares_outstanding\"" ]'

# ---- 3. a profile table older than profile_max_age_h is not used
D3=${W}/old; mkdata ${D3}
S3=$(build ${D3} '{"gainer_days": 1, "float_fill": true, "profile_max_age_h": 1}')
chk "an old profile table: no profile fill, shares outstanding still" '[ "$(stat_of "${S3}" float_fill.profile)" = "\"\"" ] && [ "$(fact ${D3} FFF float_shares)" = "-" ] && [ "$(fact ${D3} BBB float_from)" = "\"shares_outstanding\"" ]' "${S3}"

# ---- 4. without the options: the build as before 12/08 (only a fill-only record stays out of the universe)
D4=${W}/off; mkdata ${D4}
S4=$(build ${D4} '{}')
chk "off: the old stats keys only" '[ "$(python3 -c "import json,sys; print(sorted(json.loads(sys.argv[1])))" "${S4}")" = "['"'"'failed'"'"', '"'"'fam'"'"', '"'"'fresh'"'"', '"'"'large'"'"', '"'"'symbols'"'"', '"'"'timed_out'"'"', '"'"'yahoo'"'"']" ]' "${S4}"
chk "off: no gainers (the universe AAA BBB JJJ: 3, the fill-only CCC never), no float_from, no fill record" '[ "$(stat_of "${S4}" symbols)" = 3 ] && [ "$(fact ${D4} GGG _from)" = "-" ] && [ "$(fact ${D4} FFF float_shares)" = "-" ] && [ "$(fact ${D4} AAA float_from)" = "-" ]' "${S4}"

echo "facts float fill: ${pass} passed, ${fail} failed"
[ ${fail} = 0 ]
