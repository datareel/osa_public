#!/bin/bash
# SPDX-License-Identifier: GPL-3.0-or-later
# osa_services sip validate / confidence / session_scores on a scratch data root (docs/sip_confidence.md): a day's list
# replayed on fixture bars into the outcome store, the day validation pages, the confidence and session score files
# in the staging root, the old OSA's data refused as a target, seed-outcomes needs the old OSA's data.
#   test_sip_confidence_cli.sh REPO OSA_SERVICES_BIN
set -u
repo="${1:?repo}"; bin="${2:?osa_services}"
tmp=$(mktemp -d); trap 'rm -rf "$tmp"' EXIT
export OSA_PROD_DATA="$tmp/prod_root" OSA_DATA="$tmp/osa"
mkdir -p "$tmp/osa"
fail=0
expect() { if [ "$1" != "$2" ]; then echo "FAIL $3: exit $1, wanted $2"; fail=1; fi; }
st="$tmp/prod_root/staging/osa_data"
mkdir -p "$st/screeners/sip/reports/archive/history" "$tmp/fx/bars"
head="DT_Rank,Session_Day,Ticker,Day_Trade_Score,Entry_Style,Buy_Start,Add_Price,Stop_Exit,Sell_Target_1,Sell_Target_2,Sell_Target_3,Sell_Target_4"
printf '%s\n1,2026-12-11,AAA,72,Full size,10,9.5,9,11,12,13,14\n' "$head" > "$st/screeners/sip/reports/archive/history/sip_daytrade_top10_20261211_092504.csv"
printf '%s\n1,2026-12-14,AAA,72,Full size,10,9.5,9,11,12,13,14\n' "$head" > "$st/screeners/sip/reports/sip_daytrade_top10.csv"
cat > "$tmp/fx/bars/AAA.json" <<'J'
[{"t":"2026-12-11T14:31:00Z","o":10.2,"h":10.3,"l":9.9,"c":10.0,"v":1},{"t":"2026-12-11T14:32:00Z","o":10.0,"h":11.2,"l":9.8,"c":11.0,"v":1},
 {"t":"2026-12-11T15:30:00Z","o":11.0,"h":12.1,"l":10.9,"c":12.0,"v":1}]
J
"$bin" sip validate --day 2026-12-11 --bars "$tmp/fx" --now 1797040800 > "$tmp/out.json" 2>&1; expect $? 0 "validate"
grep -q '"regular"' "$tmp/out.json" || { echo "FAIL validate report"; cat "$tmp/out.json"; fail=1; }
grep -q '"net_pct": 0.15' "$tmp/prod_root/var/sip/outcomes/days/2026-12-11.json" || { echo "FAIL outcome record"; fail=1; }
for f in sip_confidence.json sip_confidence.inc.html sip_confidence.html; do
  [ -s "$st/screeners/sip/validation/$f" ] || { echo "FAIL missing $f"; fail=1; }
done
# the day validation pages (the old OSA's names), and the public copy without the dollar total
for f in sip_validation_2026-12-11.csv sip_validation_latest.inc.html sip_validation_2026-12-11.inc.html sip_validation_latest_public.inc.html \
         sip_validation_2026-12-11_public.inc.html sip_validation_latest.html; do
  [ -s "$st/screeners/sip/validation/$f" ] || { echo "FAIL missing $f"; fail=1; }
done
grep -q 'Net on 1,000 shares each: 750.00' "$st/screeners/sip/validation/sip_validation_latest.inc.html" || { echo "FAIL validation net"; fail=1; }
grep -q 'Net on' "$st/screeners/sip/validation/sip_validation_latest_public.inc.html" && { echo "FAIL public validation net"; fail=1; }
grep -q '^1,2026-12-11,AAA,72.0,,Win,0.15,750.0,500,10.0,hit 2 of 4 targets,' "$st/screeners/sip/validation/sip_validation_2026-12-11.csv" || \
  { echo "FAIL validation csv"; cat "$st/screeners/sip/validation/sip_validation_2026-12-11.csv"; fail=1; }
grep -q '"label": "Very low (provisional)"' "$st/screeners/sip/validation/sip_confidence.json" || { echo "FAIL provisional label"; fail=1; }
grep -q '"symbol": "AAA"' "$st/screeners/sip/validation/sip_confidence.json" || { echo "FAIL pick confidence"; fail=1; }
"$bin" sip session_scores --day 2026-12-11 --bars "$tmp/fx" --now 1797040800 >/dev/null 2>&1; expect $? 0 "session_scores"
for f in sip_session_scores.json sip_session_scores.inc.html sip_session_scores_public.inc.html sip_session_scores.html; do
  [ -s "$st/screeners/sip/validation/$f" ] || { echo "FAIL missing $f"; fail=1; }
done
[ -s "$st/all_stocks/osa_sip_validate_last_update.txt" ] && [ -s "$st/all_stocks/osa_sip_session_scores_last_update.txt" ] || { echo "FAIL status stamps"; fail=1; }
grep -q '"score": 100.0' "$st/screeners/sip/validation/sip_session_scores.json" || { echo "FAIL session score"; fail=1; }
# the old OSA's data is never a target; the seed needs the old OSA's data
"$bin" sip confidence --data "$tmp/osa" >/dev/null 2>&1; expect $? 2 "old_osa data refused"
OSA_DATA= HOME="$tmp/home" "$bin" sip seed-outcomes >/dev/null 2>&1; expect $? 2 "seed without old_osa data"
OSA_PROD_DATA= "$bin" sip confidence >/dev/null 2>&1; expect $? 2 "no data root"
exit $fail
