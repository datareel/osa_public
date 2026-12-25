#!/bin/bash
# SPDX-License-Identifier: GPL-3.0-or-later
# automate/osa_upload.sh's dry run (the default; A100): it lists every file each set would send and prints one
# rsync line per set, and never connects (ssh, scp, sftp and curl stubs on PATH would leave a mark). Checked: the host,
# port and folder come from a private config read at run time (without one: exit 3 naming what is missing; a shell
# character: exit 3); exactly the /stocks data files are listed (never page code, dot files, temp files, archive/,
# the old OSA's *_public SIP twins or the trader's other files; A218: of a TAM ticker only its newest .inc.html and the
# charts it shows); only the chart, FAM and TAM ticker sets --delete-after; review and
# replay data refuse the whole run (exit 4); the output root follows etc/output_root.json; the site_upload job ships
# disabled. A224: the sets tam_summary, fam, fam_osa, fam_reports and profiles list the host's names from their public
# trees (the derived-only copies); a full file without its copy, the old OSA's TAM watch list tables and the public
# copies under their own names are never listed. A226: the set sip_reports lists each file from its derived-only copy
# <stem>_derived.{csv,inc.html} (a file without one is not listed; the overnight list as it is).
repo="${1:?usage: test_upload_dry.sh REPO}"
tmp=$(mktemp -d) || exit 2
trap 'rm -rf "$tmp"' EXIT
up="$repo/osa_prod/automate/osa_upload.sh"
prod_root="$tmp/prod_root" out="$tmp/prod_root/staging/osa_data"
mk() { mkdir -p "$(dirname "$1")" && printf '%s\n' "${2:-x}" > "$1"; }
mk "$prod_root/website/staging/ocacore/osa_cores.json" '{"schema": "ocacore-site/1"}'
mk "$prod_root/website/staging/ocacore/osa_cores.json.tmp.123"
mk "$prod_root/website/staging/ocacore/audit/seals.json" '{}'
mk "$prod_root/website/staging/proc/admin/index.html"
mk "$prod_root/website/staging/var/internal/forecast/sip_forecast_latest.json"
R="$out/screeners/sip/reports"
for f in sip_report.inc.html sip_daytrade_regular.inc.html sip_daytrade_top10.csv sip_movers_pre.inc.html; do mk "$R/$f"; done
# A226: each file's derived-only copy (listed under the full name); sip_top10.csv has none (an old OSA file): not
# listed; the overnight list goes as it is
mk "$R/sip_daytrade_top10.csv" "Ticker,Close,Float_Shares,Short_Percent_Of_Float,Market_Cap"; mk "$R/sip_daytrade_top10_derived.csv" "Ticker,Close"
for f in sip_report_derived.inc.html sip_daytrade_regular_derived.inc.html sip_movers_pre_derived.inc.html sip_daytrade_top10_night.csv; do mk "$R/$f"; done
mk "$R/sip_top10.csv" "Rank,Ticker,Float_Shares"
for f in sip_report.html sip_report_public.inc.html .sip_report.inc.html.tmp.99 osa.js page.php style.css; do mk "$R/$f"; done
mk "$R/archive/sip_daytrade_top10_20261218_200000.csv"
mk "$R/charts/AAA_intraday.png"; mk "$R/charts/sip_daytrade_summary.png"; mk "$R/charts/AAA_plan_blended_public.png"
mk "$R/charts/notes.txt"; mk "$R/archive/charts/sip_daytrade_summary_20261218.png"
V="$out/screeners/sip/validation"
for f in sip_confidence.json sip_confidence.inc.html sip_session_scores_public.inc.html sip_validation_2026-12-18.csv; do mk "$V/$f" '{}'; done
mk "$V/sip_confidence.html"; mk "$V/outcomes.jsonl"
T="$out/screeners/sip/trader"
for f in sip_trader.inc.html sip_trader_public.inc.html sip_trader.json sip_trader_trades.csv sip_trader_days.csv; do mk "$T/$f" '{}'; done
for f in sip_trader.html sip_trader_dry_run.inc.html sip_trader_fills_paper.csv fills/paper_2026-12-14.csv; do mk "$T/$f"; done
mk "$out/screeners/sip/watchlists/sip_daytrade_top10.txt"
for m in tam fam; do
  for f in ${m}_top10.inc.html ${m}_top10.csv ${m}_plans.json ${m}_top10.html css/osa_hold.css; do mk "$out/screeners/$m/reports/$f" '{}'; done
done
mk "$out/fam/AAA/AAA.inc.html"; mk "$out/fam/AAA/AAA.osa.inc.html"; mk "$out/fam/AAA/AAA.html"; mk "$out/fam/AAA/AAA_checks_20261218_213000.csv"
mk "$out/fam/summary_reports/fam_summary.inc.html"; mk "$out/fam/summary_reports/fam_summary.csv" "Rank,Ticker,ROE,Forward_PE"
mk "$out/fam/summary_reports/fam_summary_20261218_213000.csv"; mk "$out/fam/AAA/archive/AAA_report_1.html"
# A224: the public copies (sent under the full files' names); CCC has only its full page (a run before A224): not listed
mk "$out/fam/AAA/AAA_public.inc.html"; mk "$out/fam/AAA/AAA_osa_public.inc.html"; mk "$out/fam/CCC/CCC.inc.html"
mk "$out/fam/summary_reports/fam_summary_public.inc.html"; mk "$out/fam/summary_reports/fam_summary_public.csv" "Rank,Ticker,OSA_ROE"
mk "$out/screeners/fam/reports/fam_candidates.csv" "Ticker,Market_Cap,Forward_PE,Target_Mean"; mk "$out/screeners/fam/reports/fam_candidates_public.csv" "Ticker,Score"
mk "$out/screeners/fam/reports/fam_top10_derived.inc.html"
mk "$out/profiles/u1/reports/bounce.inc.html" "Short_Percent_Of_Float"; mk "$out/profiles/u1/reports/fam/bounce.csv"
mk "$out/profiles/u1/reports/fam/bounce.inc.html" "cap 1.2B"; mk "$out/profiles/u1/reports/fam/bounce_derived.inc.html"
mk "$out/profiles/u1/reports/tam/bounce.inc.html"
mk "$out/profiles/u1/reports/fam/watchlists.json" '{}'; mk "$out/profiles/u1/reports/bounce.html"; mk "$out/profiles/u1/.htaccess"
mk "$out/all_stocks/summary_reports/all_stocks_summary.csv" "Rank,Ticker,Short_Percent_Of_Float,Days_To_Cover"; mk "$out/all_stocks/summary_reports/all_stocks_summary.inc.html"
mk "$out/all_stocks/summary_reports/all_stocks_summary_public.csv" "Rank,Ticker,Bullish_Score"
mk "$out/all_stocks/AAA/AAA_bars_20261218_203000.csv"; mk "$out/all_stocks/.htaccess"
# A218 the TAM ticker reports: the newest report's fragment and the charts it shows; never the page .html, the CSVs,
# an older run's charts, a ticker without a report, archive/
# A221: the public copy AAA_public.inc.html goes up as AAA.inc.html with the derived-only gamma chart; the full
# fragment and the full gamma chart (the vendor's raw numbers) are never listed
mk "$out/all_stocks/AAA/AAA.inc.html" "<a href='AAA_trend_20261218_203000.png'><img src='AAA_trend_20261218_203000.png'></a><img src='AAA_gamma_20261218_203000.png'>"
mk "$out/all_stocks/AAA/AAA_public.inc.html" "<a href='AAA_trend_20261218_203000.png'><img src='AAA_trend_20261218_203000.png'></a><img src='AAA_gamma_public_20261218_203000.png'>"
for f in AAA_trend_20261218_203000.png AAA_gamma_20261218_203000.png AAA_gamma_public_20261218_203000.png AAA_trend_20261217_203000.png AAA_gamma_20261217_203000.png AAA.html \
         AAA_report_20261218_203000.html AAA_summary_20261218_203000.csv archive/AAA_trend_20261201_203000.png; do mk "$out/all_stocks/AAA/$f"; done
mk "$out/all_stocks/BBB/BBB_bars_20261218_203000.csv"; mk "$out/all_stocks/BBB/BBB_trend_20261218_203000.png"
mk "$out/all_stocks/css/osa_trend.css"; mk "$out/all_stocks/summary_reports/all_stocks_summary.html"
for s in sip sip_validate sip_session_scores sip_night_list fam tam; do mk "$out/all_stocks/osa_${s}_last_update.txt" 1766000000; done
mkdir -p "$tmp/bin"
for p in ssh scp sftp curl; do
  printf '#!/bin/sh\ntouch "%s/called_%s"\nexit 255\n' "$tmp" "$p" > "$tmp/bin/$p"
  chmod +x "$tmp/bin/$p"
done
bad=0
# (OSA_UPLOAD_HOLD=none: every set as approved; the hold is checked in test_upload_run.sh, A213)
run() { env -u OSA_UPLOAD_HOST -u OSA_UPLOAD_PORT -u OSA_UPLOAD_DEST -u OSA_LOCAL_DEST OSA_UPLOAD_HOLD=none PATH="$tmp/bin:$PATH" OSA_PROD_DATA="$prod_root" bash "$up" "$@"; }
# not configured: exit 3, each setting named, no rsync line
err=$(run 2>&1); rc=$?
[ $rc -eq 3 ] || { echo "unconfigured exit $rc, want 3"; bad=1; }
for k in OSA_UPLOAD_HOST OSA_UPLOAD_PORT OSA_UPLOAD_DEST; do
  echo "$err" | grep -q "not configured:.*$k" || { echo "unconfigured message lacks $k: $err"; bad=1; }
done
echo "$err" | grep -q '^rsync ' && { echo "rsync printed while not configured"; bad=1; }
# the repo's example holds placeholders: not configured
OSA_UPLOAD_CONFIG="$repo/osa_prod/automate/osa_upload.example.env" run >/dev/null 2>&1; rc=$?
[ $rc -eq 3 ] || { echo "the example config was taken as configured (exit $rc)"; bad=1; }
mkdir -p "$prod_root/etc"
printf '# test\nOSA_UPLOAD_HOST=upload.example.invalid\nOSA_UPLOAD_PORT=2200\nOSA_UPLOAD_DEST=/srv/test/osa_data\n' > "$prod_root/etc/upload.env"
out1=$(run); rc=$?
[ $rc -eq 0 ] || { echo "dry run exit $rc"; bad=1; }
# the listing: exactly these files
want="screeners/sip/reports/sip_daytrade_regular.inc.html
screeners/sip/reports/sip_daytrade_top10.csv
screeners/sip/reports/sip_daytrade_top10_night.csv
screeners/sip/reports/sip_movers_pre.inc.html
screeners/sip/reports/sip_report.inc.html
screeners/sip/reports/charts/AAA_intraday.png
screeners/sip/reports/charts/sip_daytrade_summary.png
screeners/sip/validation/sip_confidence.inc.html
screeners/sip/validation/sip_confidence.json
screeners/sip/validation/sip_session_scores_public.inc.html
screeners/sip/validation/sip_validation_2026-12-18.csv
screeners/sip/trader/sip_trader.inc.html
screeners/sip/trader/sip_trader.json
screeners/sip/trader/sip_trader_days.csv
screeners/sip/trader/sip_trader_public.inc.html
screeners/sip/trader/sip_trader_trades.csv
screeners/sip/watchlists/sip_daytrade_top10.txt
screeners/tam/reports/tam_plans.json
screeners/tam/reports/tam_top10.csv
screeners/tam/reports/tam_top10.inc.html
screeners/fam/reports/fam_candidates.csv
screeners/fam/reports/fam_plans.json
screeners/fam/reports/fam_top10.csv
screeners/fam/reports/fam_top10.inc.html
fam/AAA/AAA.inc.html
fam/AAA/AAA.osa.inc.html
fam/summary_reports/fam_summary.csv
fam/summary_reports/fam_summary.inc.html
profiles/u1/reports/fam/bounce.csv
profiles/u1/reports/fam/bounce.inc.html
profiles/u1/reports/fam/watchlists.json
profiles/u1/reports/tam/bounce.inc.html
all_stocks/summary_reports/all_stocks_summary.csv
all_stocks/AAA/AAA.inc.html
all_stocks/AAA/AAA_gamma_public_20261218_203000.png
all_stocks/AAA/AAA_trend_20261218_203000.png
all_stocks/osa_fam_last_update.txt
all_stocks/osa_sip_last_update.txt
all_stocks/osa_sip_night_list_last_update.txt
all_stocks/osa_sip_session_scores_last_update.txt
all_stocks/osa_sip_validate_last_update.txt
all_stocks/osa_tam_last_update.txt
ocacore/osa_cores.json"
got=$(echo "$out1" | sed -n 's/^#  *[0-9][0-9]*  //p' | sed 's|^\./||')
if [ "$(echo "$want" | sort)" != "$(echo "$got" | sort)" ]; then
  echo "listed files differ from the /stocks data set:"; diff <(echo "$want" | sort) <(echo "$got" | sort) | sed 's/^/    /'; bad=1
fi
echo "$out1" | grep -q "^# TOTAL 43 files" || { echo "total line wrong: $(echo "$out1" | grep '^# TOTAL')"; bad=1; }
# one rsync line per set (14; A219 fam_osa: its file listed once, by its own set), host / port / folder from the config, never run
n=$(echo "$out1" | grep -c '^rsync ')
[ "$n" = 14 ] || { echo "want 14 rsync lines, got $n"; bad=1; }
echo "$out1" | grep '^rsync ' | grep -v -q -F -- "-p 2200 " && { echo "an rsync line lacks the configured port"; bad=1; }
echo "$out1" | grep '^rsync ' | grep -q -F -- " $prod_root/website/staging/ upload.example.invalid:/srv/test/osa_data/" || { echo "the cores line is not staging -> dest"; bad=1; }
echo "$out1" | grep '^rsync ' | grep -q -F -- " $out/screeners/sip/reports/charts/ upload.example.invalid:/srv/test/osa_data/screeners/sip/reports/charts/" ||
  { echo "the chart line is not charts -> dest/charts"; bad=1; }
# --delete-after only on the chart, FAM and TAM ticker sets (A218: a sent ticker's older charts only, -s / +r)
d=$(echo "$out1" | grep '^rsync ' | grep -- '--delete' | sed 's/.* \([^ ]*\) upload\.example\.invalid:.*/\1/')
# A221: the TAM ticker set is sent from the public tree in the run's temp folder
# A224: the fam set from its public tree
[ "$(echo "$d" | sed 's|^.*/tam_tickers_tree/$|TREE|; s|^.*/fam_tree/$|FAMTREE|' | sort | tr '\n' ' ')" = "$(printf '%s\n' "$out/screeners/sip/reports/charts/" FAMTREE TREE | sort | tr '\n' ' ')" ] || { echo "--delete on the wrong sets: $d"; bad=1; }
for t in tam_summary fam fam_osa fam_reports profiles sip_reports; do   # A226: sip_reports too
  echo "$out1" | grep "^# set $t: " | grep -q -F "/${t}_tree/ to " || { echo "A224: the set $t is not sent from its public tree"; bad=1; }
done
# the fam set's full page without its public copy (CCC) is protected on the host (excluded), not sent
echo "$out1" | grep '^rsync ' | grep -F -- "/fam_tree/ upload.example.invalid:/srv/test/osa_data/fam/" | grep -q -F -- "--filter='merge " ||
  { echo "A224: the fam set's protect rules are missing"; bad=1; }
echo "$out1" | grep '^rsync ' | grep -- '--delete' | grep -F -- "/tam_tickers_tree/ upload.example.invalid:/srv/test/osa_data/all_stocks/" | grep -q -F -- "--filter='merge " ||
  { echo "the TAM ticker set's rules file is missing"; bad=1; }
echo "$out1" | grep -q "AAA_gamma_20261218" && { echo "A221: the full gamma chart is listed"; bad=1; }
echo "$out1" | grep '^rsync ' | grep -q -- '--delete ' && { echo "a plain --delete (want --delete-after)"; bad=1; }
for x in "--exclude='archive/'" "--exclude='.*'" "--exclude='*.tmp.*'" "--exclude='*'"; do
  [ "$(echo "$out1" | grep '^rsync ' | grep -c -F -- "$x")" = 14 ] || { echo "not every rsync line has $x"; bad=1; }
done
echo "$out1" | grep -q 'local copy: the set cores' || { echo "the local copy line is missing"; bad=1; }
echo "$out1" | grep -q 'no updater flag' || { echo "the updater flag state is not printed"; bad=1; }
# the site's updater flag: a flag without osa_prod is reported (the run would skip)
mk "$out/website/public.updaters" "old_osa open_stock"
run | grep -q 'does not name osa_prod: --run would SKIP' || { echo "a flag without osa_prod is not reported"; bad=1; }
printf 'osa_prod\n' > "$out/website/public.updaters"
run | grep -q 'names osa_prod: the upload may run' || { echo "a flag naming osa_prod is not reported"; bad=1; }
# review and replay data: the whole run is refused (exit 4), the dry run says so
for case in "$V/sip_confidence.json|{\"review_only\": \"REVIEW\"}" "$R/sip_report.inc.html|<div class=\"osa-review-preview\">x</div>" \
            "$T/sip_trader.json|{\"origin\": \"replay\"}" "$prod_root/website/staging/ocacore/osa_cores.json|{\"review_only\": \"x\"}"; do
  f="${case%%|*}"; cp "$f" "$tmp/keep"; printf '%s\n' "${case#*|}" > "$f"
  o=$(run 2>&1); rc=$?
  [ $rc -eq 4 ] || { echo "review / replay data in $f: exit $rc, want 4"; bad=1; }
  echo "$o" | grep -q "REFUSED review / replay data: $f" || { echo "no refusal naming $f"; bad=1; }
  OSA_UPLOAD_HOST=upload.example.invalid run --run > /dev/null 2>&1; rc=$?
  [ $rc -eq 4 ] || { echo "--run with review data in $f: exit $rc, want 4"; bad=1; }
  cp "$tmp/keep" "$f"
done
# settings: a shell character, a relative folder, a local copy inside the osa_prod data folder: exit 3
printf 'OSA_UPLOAD_HOST=a.example.invalid;touch x\nOSA_UPLOAD_PORT=22\nOSA_UPLOAD_DEST=/srv/x\n' > "$tmp/bad.env"
OSA_UPLOAD_CONFIG="$tmp/bad.env" run >/dev/null 2>&1; rc=$?
[ $rc -eq 3 ] || { echo "a shell character in the host was accepted (exit $rc)"; bad=1; }
printf 'OSA_UPLOAD_HOST=a.example.invalid\nOSA_UPLOAD_PORT=22\nOSA_UPLOAD_DEST=srv/x\n' > "$tmp/bad.env"
OSA_UPLOAD_CONFIG="$tmp/bad.env" run >/dev/null 2>&1; rc=$?
[ $rc -eq 3 ] || { echo "a relative host folder was accepted (exit $rc)"; bad=1; }
OSA_LOCAL_DEST="$prod_root/x" PATH="$tmp/bin:$PATH" OSA_PROD_DATA="$prod_root" bash "$up" >/dev/null 2>&1; rc=$?
[ $rc -eq 3 ] || { echo "a local copy inside the osa_prod data folder was accepted (exit $rc)"; bad=1; }
run --bogus >/dev/null 2>&1; rc=$?
[ $rc -eq 2 ] || { echo "a bad option: exit $rc, want 2"; bad=1; }
# a handed-over output root is every output-root set's source
mkdir -p "$tmp/root/screeners/sip/reports/charts"
printf '{"schema": "output_root/1", "root": "%s"}\n' "$tmp/root" > "$prod_root/etc/output_root.json"
out2=$(run)
echo "$out2" | grep '^rsync ' | grep -q -F -- " $tmp/root/screeners/sip/reports/charts/ " || { echo "the chart line ignores etc/output_root.json"; bad=1; }
echo "$out2" | grep '^rsync ' | grep -q -F -- " $tmp/root/screeners/tam/reports/ " || { echo "the tam_reports line ignores etc/output_root.json"; bad=1; }
rm -f "$prod_root/etc/output_root.json"
# the job ships disabled: the script with --run, every 5 minutes all day
python3 - "$repo/etc/jobs.json" <<'PY' || { echo "the site_upload job is missing or wrong"; bad=1; }
import json, sys
j = [x for x in json.load(open(sys.argv[1]))["jobs"] if x["name"] == "site_upload"]
assert len(j) == 1, j
j = j[0]
assert j["enabled"] is False and j["command"] == ["osa_prod/automate/osa_upload.sh", "--run"], j
assert j["days"] == "daily" and j["every_min"] == 5 and j["from"] == "00:00" and j["to"] == "23:55", j
PY
if ls "$tmp"/called_* > /dev/null 2>&1; then echo "a network tool was called: $(ls "$tmp"/called_*)"; bad=1; fi
[ $bad -eq 0 ] && echo "upload dry run: exactly the /stocks data files listed (43; A224, A226 the public trees), 14 rsync lines, --delete-after on charts, fam and the TAM ticker charts only, review / replay data refused, nothing run"
exit $bad
