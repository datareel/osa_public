#!/bin/bash
#
# run_osa_sip_features_tests.sh - the SIP features ported from the development Python (osa_public) to C++, on recorded
# fixtures (automate/tests/sip_features), byte for byte against the development outputs recorded there:
#   screens      osa_fetch screens --source nasdaq / yahoo / seed (universe.build_universe), auto without the Finviz
#                Elite token (Finviz -> Nasdaq), auto with the free data feeds (no Finviz step), finviz alone without
#                the token, none
#   replay       osa_sip_nextday replay --write-odds (nextday_scan.replay): the hit rate table and odds.json
#   early close  osa_sip_nextday scan on a 13:00 early close (the after hours 13:00-17:00, phase 'after' from 16:00)
#                and the same inputs on a normal day (== the development scan)
#   confidence   osa_sip_validate --confidence (pipeline.run_confidence): sip_confidence.json / .inc.html / .html
#   feed         osa_sip_driver --finviz-picks-run --feed on (finviz_picks.after_run): the picks requests, active.json,
#                the check's day file, learning samples and state (pick ids compared without their random suffix)
#   news window  the news manager's fast window on an early close day (osa_news_manager news-grid): 04:00-17:00
#
#   automate/tests/run_osa_sip_features_tests.sh                       offline, the recorded development outputs
#   OSA_PARITY_DEV=~/git/osa_public automate/tests/run_osa_sip_features_tests.sh
#        also runs the development Python on the same fixtures (sip_features/dev_parity.py) and compares live
#
# Needs cpp/bin/osa_fetch, osa_sip_nextday, osa_sip_validate, osa_sip_driver, osa_news_manager (cmake --build cpp/build
# --target ...). No network, no keys (a placeholder Finviz token for the recorded exports). Writes only a mktemp
# folder (removed at the end), never ~/osa_data.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
FIX=${REPO}/automate/tests/sip_features
BIN=${REPO}/cpp/bin
for b in osa_fetch osa_sip_nextday osa_sip_validate osa_sip_driver osa_news_manager; do
    if [ ! -x "${BIN}/${b}" ]; then
        echo "ERROR - ${BIN}/${b} is not built (cmake --build cpp/build --target ${b})"
        exit 1
    fi
done
DEV=${OSA_PARITY_DEV:-}
if [ -n "${DEV}" ] && [ ! -f "${DEV}/python/osa_sip/osa_sip/config.py" ]; then
    echo "ERROR - OSA_PARITY_DEV=${DEV} is not an osa_public checkout"; exit 1
fi
W=$(mktemp -d /tmp/osa_sip_features_test_XXXXXX)
trap 'rm -rf -- "${W:?}"' EXIT
export OSA_DATA=${W}/data OSAdata=${W}/data TZ=America/New_York OSA_DATA_FEEDS_LOG=0
mkdir -p "${OSA_DATA}"
unset OSA_CORE_MAIN_DATA OSAvar OSAetc OSA_CORE FINVIZ_AUTH_TOKEN APCA_API_KEY_ID APCA_API_SECRET_KEY OSA_FINVIZ_PICKS \
      OSA_FINVIZ_CHECK OSA_DATA_FEEDS OSA_FETCH_HTTP_RECORD

failed=0
passed=0
ok()   { passed=$((passed + 1)); echo "ok   $1"; }
fail() { failed=$((failed + 1)); echo "FAIL $1"; [ -n "$2" ] && echo "  $2"; }
same() {        # same NAME A B
    if cmp -s "$2" "$3"; then ok "$1"; else fail "$1" "$(diff "$2" "$3" 2>&1 | head -6)"; fi
}
devpy() { PYTHONPATH="${DEV}/python/osa_sip" python3 "${FIX}/dev_parity.py" "${DEV}/python/osa_sip" "$@"; }

# ---------------------------------------------------------------------------------------------- screens
S=${FIX}/screens
screens() {     # screens SETTINGS OUT [extra]
    local set=$1 out=$2; shift 2
    mkdir -p "${W}/market" "${W}/cache"
    OSA_FETCH_HTTP_REPLAY=${S} "${BIN}/osa_fetch" screens --phase regular --settings "${set}" --market-dir "${W}/market" \
        --asset-cache "${W}/cache/assets.json" --out "${out}" --now 1795000000 --universe-only --watchlists "${S}" "$@"
}
for s in nasdaq yahoo seed; do
    if screens "${S}/settings_${s}.json" "${W}/screens_${s}"; then ok "screens ${s}: exit 0"; else fail "screens ${s}: exit $?"; fi
    same "screens ${s}: universe.csv == the development universe" "${W}/screens_${s}/universe.csv" "${S}/expected_universe_${s}.csv"
done
grep -q '"Yahoo small_cap_gainers list failed' "${W}/screens_yahoo/screens.json" && ok "screens yahoo: a failed screen is left out" \
    || fail "screens yahoo: the failed screen's line" "$(cat "${W}/screens_yahoo/screens.json")"
# auto without the token and no Finviz table files: Finviz fails, Nasdaq answers
jq '.source = "auto"' "${S}/settings_nasdaq.json" > "${W}/settings_auto.json"
screens "${W}/settings_auto.json" "${W}/screens_auto"
same "screens auto (no Elite token): falls back to Nasdaq" "${W}/screens_auto/universe.csv" "${S}/expected_universe_nasdaq.csv"
grep -q 'no Finviz table could be read, trying Nasdaq' "${W}/screens_auto/screens.json" && ok "screens auto: the fallback is logged" \
    || fail "screens auto: the fallback line" "$(cat "${W}/screens_auto/screens.json")"
# the free data feeds: auto without Finviz (no Elite request even with a token): Nasdaq
OSA_DATA_FEEDS=free FINVIZ_AUTH_TOKEN=not-used screens "${W}/settings_auto.json" "${W}/screens_free" 2> "${W}/screens_free.err"
same "screens auto, free data feeds: Nasdaq first" "${W}/screens_free/universe.csv" "${S}/expected_universe_nasdaq.csv"
grep -q 'data feeds free: no Finviz Elite requests' "${W}/screens_free/screens.json" && ! grep -qi '"finviz ' "${W}/screens_free/screens.json" \
    && ok "screens, free data feeds: no Finviz step" || fail "screens, free data feeds: the log" "$(cat "${W}/screens_free/screens.json")"
jq '.source = "finviz"' "${S}/settings_nasdaq.json" > "${W}/settings_finviz.json"
screens "${W}/settings_finviz.json" "${W}/screens_finviz"
[ "$(cat "${W}/screens_finviz/universe.csv")" = "Ticker,Pre_Score" ] && grep -q '"ERROR no Finviz table could be read"' "${W}/screens_finviz/screens.json" \
    && ok "screens finviz (no Elite token): no download, an empty universe and an ERROR line" \
    || fail "screens finviz without the token" "$(head -c 300 "${W}/screens_finviz/universe.csv"; cat "${W}/screens_finviz/screens.json")"
jq '.source = "none"' "${S}/settings_nasdaq.json" > "${W}/settings_none.json"
screens "${W}/settings_none.json" "${W}/screens_none"
[ "$(cat "${W}/screens_none/universe.csv")" = "Ticker,Pre_Score" ] && ok "screens none: no universe" \
    || fail "screens none" "$(head -c 300 "${W}/screens_none/universe.csv")"
if [ -n "${DEV}" ]; then
    devpy screens "${S}" "${W}/dev_screens" 2> "${W}/dev_screens.err" || fail "DEV screens" "$(tail -3 "${W}/dev_screens.err")"
    for s in nasdaq yahoo seed; do
        same "screens ${s}: == the development Python now (live parity)" "${W}/screens_${s}/universe.csv" "${W}/dev_screens/universe_${s}.csv"
    done
fi

# ---------------------------------------------------------------------------------------------- replay
R=${FIX}/nextday_replay
SYMS=SPY,NVDA,AMD,MU,SOXL,TQQQ,COIN,TSLA,PLTR
mkdir -p "${W}/replay"
"${BIN}/osa_sip_nextday" replay --data-dir "${W}/replay" --inputs "${R}" --start 2026-03-02 --end 2026-11-18 --symbols "${SYMS}" \
    --write-odds > "${W}/replay.txt" 2> "${W}/replay.err" && ok "replay: exit 0" || fail "replay: exit $?" "$(tail -3 "${W}/replay.err")"
same "replay: the hit rate table == the development replay" "${W}/replay.txt" "${R}/expected_table.txt"
same "replay --write-odds: odds.json == the development odds" "${W}/replay/screeners/sip/validation/nextday/odds.json" "${R}/expected_odds.json"
"${BIN}/osa_sip_nextday" replay --data-dir "${W}/replay_no" --inputs "${R}" --start 2026-03-02 --end 2026-11-18 --symbols "${SYMS}" \
    > /dev/null 2>&1
[ ! -e "${W}/replay_no/screeners/sip/validation/nextday/odds.json" ] && ok "replay without --write-odds writes no odds.json" \
    || fail "replay without --write-odds wrote odds.json"
if [ -n "${DEV}" ]; then
    devpy replay "${R}" "${W}/dev_replay" 2026-03-02 2026-11-18 "${SYMS}" 2> "${W}/dev_replay.err" || fail "DEV replay" "$(tail -3 "${W}/dev_replay.err")"
    same "replay: table == the development Python now (live parity)" "${W}/replay.txt" "${W}/dev_replay/table.txt"
    same "replay: odds.json == the development Python now (live parity)" "${W}/replay/screeners/sip/validation/nextday/odds.json" \
        "${W}/dev_replay/screeners/sip/validation/nextday/odds.json"
fi

# ---------------------------------------------------------------------------------------------- early close scan
E=${FIX}/nextday_early_close
mkdir -p "${W}/early_in"
cp "${E}/bars_5m.jsonl" "${E}/meta.json" "${E}/opra.json" "${W}/early_in/"
awk -F'"d": "' '{ split($2, a, "\""); if (a[1] <= "2026-11-18") print }' "${R}/bars_2y_1d.jsonl" > "${W}/early_in/bars_1y_1d.jsonl"
scan_day() {    # scan_day MODE (early | normal)
    local d=${W}/scan_$1
    mkdir -p "${d}/etc/osa_sip_manager" "${d}/var/osa_sip_run_cpp"
    if [ "$1" = early ]; then echo '{"early_closes": {"2026-11-18": "13:00"}}' > "${d}/etc/osa_sip_manager/config.json"
    else echo '{"early_closes": {}}' > "${d}/etc/osa_sip_manager/config.json"; fi
    cp "${E}/premium_effective.json" "${d}/var/osa_sip_run_cpp/"
    OSA_DATA=${d} OSAdata=${d} "${BIN}/osa_sip_nextday" scan --data-dir "${d}" --inputs "${W}/early_in" --now 2026-11-18T17:30:00 \
        --no-options > "${W}/scan_$1.out" 2> "${W}/scan_$1.err"
}
scan_day early && ok "early close scan: exit 0" || fail "early close scan: exit $?" "$(tail -3 "${W}/scan_early.err")"
J=${W}/scan_early/screeners/sip/nextday/nextday_watchlist.json
[ "$(jq -r .phase "${J}")" = after ] && ok "early close: 17:30 is the 'after' phase (19:00 moves to 16:00)" || fail "early close phase" "$(jq -r .phase "${J}")"
[ "$(jq '[.picks[] | select(.ah_move >= 0.0599 and .ah_move <= 0.0601)] | length' "${J}")" -ge 8 ] \
    && ok "early close: the after hours are 13:00-17:00 (the +6 % move after the 13:00 close is the after-hours move)" \
    || fail "early close after-hours move" "$(jq -c '[.picks[] | {sym, ah_move}]' "${J}")"
scan_day normal && ok "normal day scan: exit 0" || fail "normal day scan: exit $?" "$(tail -3 "${W}/scan_normal.err")"
N=${W}/scan_normal/screeners/sip/nextday
[ "$(jq -r .phase "${N}/nextday_watchlist.json")" = close ] && [ "$(jq '[.picks[] | select(.ah_move != 0)] | length' "${N}/nextday_watchlist.json")" = 0 ] \
    && ok "normal day: 'close' at 17:30, the 13:00-16:00 bars are the regular session" || fail "normal day phase / after hours"
same "normal day: nextday_watchlist.csv == the development scan" "${N}/nextday_watchlist.csv" "${E}/expected_normal_watchlist.csv"
if [ -n "${DEV}" ]; then
    mkdir -p "${W}/dev_scan/var/osa_sip_run_cpp"
    cp "${E}/premium_effective.json" "${W}/dev_scan/var/osa_sip_run_cpp/"
    devpy scan "${W}/early_in" "${W}/dev_scan" 2026-11-18T17:30:00 2> "${W}/dev_scan.err" || fail "DEV scan" "$(tail -3 "${W}/dev_scan.err")"
    same "normal day: == the development Python now (live parity)" "${N}/nextday_watchlist.csv" "${W}/dev_scan/screeners/sip/nextday/nextday_watchlist.csv"
fi

# ---------------------------------------------------------------------------------------------- confidence
C=${FIX}/confidence
mkdir -p "${W}/conf/screeners/sip/validation"
cp "${C}/learning.jsonl" "${W}/conf/screeners/sip/validation/"
"${BIN}/osa_sip_validate" --data "${W}/conf" --confidence --now 2026-11-18T08:30:00 > "${W}/conf.out" 2>&1 \
    && ok "confidence: exit 0" || fail "confidence: exit $?" "$(tail -3 "${W}/conf.out")"
for n in sip_confidence.json sip_confidence.inc.html sip_confidence.html; do
    same "confidence: ${n} == the development run_confidence" "${W}/conf/screeners/sip/validation/${n}" "${C}/expected/${n}"
done
[ -z "$(ls "${W}/conf/screeners/sip/validation" | grep -v '^sip_confidence\|^learning.jsonl$\|^archive$')" ] \
    && ok "confidence: nothing but the model written (no validation)" || fail "confidence wrote more" "$(ls "${W}/conf/screeners/sip/validation")"
if [ -n "${DEV}" ]; then
    devpy confidence "${C}" "${W}/dev_conf" 2026-11-18T08:30:00 2> "${W}/dev_conf.err" || fail "DEV confidence" "$(tail -3 "${W}/dev_conf.err")"
    for n in sip_confidence.json sip_confidence.inc.html sip_confidence.html; do
        same "confidence: ${n} == the development Python now (live parity)" "${W}/conf/screeners/sip/validation/${n}" \
            "${W}/dev_conf/data/screeners/sip/validation/${n}"
    done
fi

# ---------------------------------------------------------------------------------------------- the hot picks feed
P=${FIX}/finviz_feed
mask() { sed -E 's/("(id|target_id)": "[0-9]{14}-[A-Z0-9.-]+-)[0-9a-f]{6}"/\1xxxxxx"/g' "$1"; }
feed_cmp() {    # feed_cmp LABEL GOT_ROOT WANT_DIR (the expected files by name)
    local got=$1 want=$2 lab=$3
    for f in picks/requests.jsonl picks/active.json var/osa_sip_run_cpp/finviz_check_state.json \
             screeners/sip/validation/finviz_check/20261118.jsonl screeners/sip/validation/finviz_check/learning.jsonl; do
        local b; b=$(basename "${f}")
        local w=${want}/${b}; [ -f "${w}" ] || w=${want}/${f}
        if [ -f "${got}/${f}" ] && cmp -s <(mask "${got}/${f}") <(mask "${w}"); then ok "feed: ${b} ${lab}"
        else fail "feed: ${b} ${lab}" "$(diff <(mask "${got}/${f}" 2>&1) <(mask "${w}") | head -6)"; fi
    done
}
cp -r "${P}/data" "${W}/feed"
OSA_DATA=${W}/feed OSAdata=${W}/feed OSA_FINVIZ_CHECK_REPLAY=${P}/finviz FINVIZ_AUTH_TOKEN=recorded-exports OSA_PICKS_TEST_ID=abcdef \
    OSA_UPLOAD=0 "${BIN}/osa_sip_driver" --finviz-picks-run --feed on --check on --data-dir "${W}/feed" \
    --now-for-tests 2026-11-18T10:15:00 > "${W}/feed.out" 2> "${W}/feed.err" \
    && ok "feed: --finviz-picks-run exit 0" || fail "feed: --finviz-picks-run exit $?" "$(tail -3 "${W}/feed.err")"
feed_cmp "${W}/feed" "${P}/expected" "== the development after_run"
grep -q 'feed GAINA, GAINB, GAINC, GAIND' "${W}/feed.err" && ok "feed: the log names the picks written" \
    || fail "feed: the log line" "$(grep -i 'finviz' "${W}/feed.err" | tail -2)"
# switched off (the default): no picks written, the check still runs
cp -r "${P}/data" "${W}/feed_off"
OSA_DATA=${W}/feed_off OSAdata=${W}/feed_off OSA_FINVIZ_CHECK_REPLAY=${P}/finviz FINVIZ_AUTH_TOKEN=recorded-exports OSA_UPLOAD=0 \
    "${BIN}/osa_sip_driver" --finviz-picks-run --data-dir "${W}/feed_off" --now-for-tests 2026-11-18T10:15:00 > /dev/null 2> "${W}/feed_off.err"
same "feed off (default): requests.jsonl untouched" "${W}/feed_off/picks/requests.jsonl" "${P}/data/picks/requests.jsonl"
[ "$(jq -r '.feed.off' "${W}/feed_off/var/osa_sip_run_cpp/finviz_check_state.json")" = default ] && ok "feed off: the state says why" \
    || fail "feed off: state.feed" "$(jq -c .feed "${W}/feed_off/var/osa_sip_run_cpp/finviz_check_state.json")"
if [ -n "${DEV}" ]; then
    devpy feed "${P}" "${W}/dev_feed" 2> "${W}/dev_feed.err" || fail "DEV feed" "$(tail -3 "${W}/dev_feed.err")"
    feed_cmp "${W}/feed" "${W}/dev_feed/data" "== the development Python now (live parity)"
fi

# ---------------------------------------------------------------------------------------------- the news fast window
mkdir -p "${W}/news/var/osa_sip_manager"
echo '{"early_closes": {"2026-11-27": "13:00"}}' > "${W}/news/var/osa_sip_manager/config.json"
grid() {        # grid EPOCH...: fast_window of each time
    local times; times=$(printf '%s,' "$@"); times="[${times%,}]"
    printf '{"var": "%s", "data": "%s", "times": %s, "apis": {}}' "${W}/news/var" "${W}/news" "${times}" \
        | "${BIN}/osa_news_manager" news-grid 2> /dev/null | jq -c '[.[] | .fast_window]'
}
# 2026-11-27 (13:00 close): 16:59 fast, 17:00 not; 2026-11-25 (normal): 19:59 fast, 20:00 not; 11-27 04:00 fast
E27=$(TZ=America/New_York date -d '2026-11-27 16:59' +%s); F27=$(TZ=America/New_York date -d '2026-11-27 17:00' +%s)
G27=$(TZ=America/New_York date -d '2026-11-27 04:00' +%s)
E25=$(TZ=America/New_York date -d '2026-11-25 19:59' +%s); F25=$(TZ=America/New_York date -d '2026-11-25 20:00' +%s)
got=$(grid "${G27}" "${E27}" "${F27}" "${E25}" "${F25}")
[ "${got}" = "[true,true,false,true,false]" ] && ok "news fast window: 04:00-17:00 on a 13:00 early close, 04:00-20:00 on a normal day" \
    || fail "news fast window" "got ${got}"

echo
echo "${passed} passed, ${failed} failed"
[ "${failed}" -eq 0 ]
