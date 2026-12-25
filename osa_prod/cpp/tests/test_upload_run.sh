#!/bin/bash
# SPDX-License-Identifier: GPL-3.0-or-later
# automate/osa_upload.sh --run / --local / --check-remote (A100) against a stand-in host: an ssh stub on PATH runs
# the remote rsync on this machine, so "host:/srv/..." is a local folder ($tmp/host). Checked: the site's updater flag
# (no osa_prod: skipped, logged, the local copy still made); the host gets exactly the /stocks data files and none of
# the page code; --delete-after removes only the chart and FAM files of the sent types (the host's .htaccess, page
# .html, *_public charts and all_stocks stay); osa_cores.json is copied into the output root (the local pages); an
# unchanged set does not connect; a failed set stops the stamps; "Connection refused" holds every upload; the pause
# file; one run at a time; --local to another folder; --check-remote changes nothing; A213 outputs held from the host
# until approved (OSA_UPLOAD_HOLD); A218 the TAM ticker reports (held by default; approved: the newest fragment and its
# charts, the host's older charts of that ticker removed, nothing else there touched); A221 only the public copy
# (<T>_public.inc.html sent as <T>.inc.html) and the derived-only gamma chart go up, never the full gamma chart; A224
# the sets tam_summary, fam, fam_osa, fam_reports and profiles send only the derived-only public copies under the
# host's names (no vendor column on the host), a full file without its copy is not sent (fam: kept on the host), a
# public copy that still names a vendor column is left out with a WARNING; A226 the set sip_reports the same way: each
# file's derived-only copy <stem>_derived.{csv,inc.html} under its name, the overnight list as it is, no vendor column
# on the host.
repo="${1:?usage: test_upload_run.sh REPO}"
tmp=$(mktemp -d) || exit 2
trap 'rm -rf "$tmp"' EXIT
up="$repo/osa_prod/automate/osa_upload.sh"
prod_root="$tmp/prod_root" out="$tmp/osa_data" host="$tmp/host"
mk() { mkdir -p "$(dirname "$1")" && printf '%s\n' "${2:-x}" > "$1"; }
# A226: a SIP report file and its derived-only copy (what the host gets under the file's name), the same text
mkr() { mk "$R/$1" "$2"; case "$1" in *.csv) mk "$R/${1%.csv}_derived.csv" "$2" ;; *) mk "$R/${1%.inc.html}_derived.inc.html" "$2" ;; esac; }
mkdir -p "$prod_root/etc" "$host" "$tmp/bin"
printf '{"schema": "output_root/1", "root": "%s"}\n' "$out" > "$prod_root/etc/output_root.json"
printf 'OSA_UPLOAD_HOST=upload.example.invalid\nOSA_UPLOAD_PORT=2200\nOSA_UPLOAD_DEST=%s\nOSA_UPLOAD_WAIT=0\nOSA_UPLOAD_RETRIES=1\n' "$host" > "$prod_root/etc/upload.env"
mk "$prod_root/website/staging/ocacore/osa_cores.json" '{"schema": "ocacore-site/1", "cores": []}'
R="$out/screeners/sip/reports"
mkr sip_report.inc.html; mkr sip_daytrade_top10.csv; mk "$R/page.php"; mk "$R/sip_report.html"; mk "$R/archive/old.csv"
mk "$R/charts/AAA_intraday.png"
mk "$out/screeners/sip/trader/sip_trader.inc.html"; mk "$out/screeners/sip/trader/sip_trader_fills_paper.csv"
mk "$out/screeners/tam/reports/tam_top10.inc.html"
# A224: each full file (the vendor's values as received) beside its public copy; only the copy goes up, by the full name
mk "$out/fam/AAA/AAA.inc.html" "<th>Value</th> full"; mk "$out/fam/AAA/AAA_public.inc.html" "public AAA"
mk "$out/fam/summary_reports/fam_summary.inc.html" '<th data-k="ROE">'; mk "$out/fam/summary_reports/fam_summary_public.inc.html" '<th data-k="OSA_ROE">'
mk "$out/fam/summary_reports/fam_summary.csv" "Rank,Ticker,ROE,Target_Mean"; mk "$out/fam/summary_reports/fam_summary_public.csv" "Rank,Ticker,OSA_ROE"
mk "$out/fam/AAA/AAA.osa.inc.html" "<th>Value</th> full osa"   # A219: set fam_osa, held by default
mk "$out/fam/AAA/AAA_osa_public.inc.html" "public AAA osa"
mk "$out/fam/KEEP/KEEP.inc.html" "<th>Value</th> full, no public copy yet"   # A224: not sent, the host's page stays
mk "$out/all_stocks/summary_reports/all_stocks_summary.csv" "Rank,Ticker,Short_Percent_Of_Float,Days_To_Cover,Float_Shares,Call_Open_Interest"
mk "$out/all_stocks/summary_reports/all_stocks_summary_public.csv" "Rank,Ticker,Bullish_Score,Short_Squeeze_Risk"
mk "$out/all_stocks/osa_sip_last_update.txt" 1766000000
mk "$out/website/public.updaters" "old_osa open_stock"
# the host as the old OSA left it: old charts, a ticker that left the FAM book, page files and the data folder's .htaccess
mk "$host/screeners/sip/reports/charts/OLD_intraday.png"; mk "$host/screeners/sip/reports/charts/OLD_plan_blended_public.png"
mk "$host/screeners/sip/reports/charts/keep.html"
mk "$host/fam/GONE/GONE.inc.html"; mk "$host/fam/GONE/GONE.html"; mk "$host/fam/AAA/AAA_checks_20261201.csv"; mk "$host/fam/KEEP/KEEP.inc.html" old
mk "$host/all_stocks/.htaccess" "Require all denied"; mk "$host/all_stocks/ZZZ/ZZZ.inc.html"
mk "$host/screeners/sip/reports/sip_report_public.inc.html"
# the ssh stub: options dropped, the command run here; every call logged; FAIL_MATCH / REFUSE make it fail
cat > "$tmp/bin/ssh" <<EOF
#!/bin/bash
echo "\$*" >> "$tmp/ssh.log"
while [ \$# -gt 0 ]; do
  case "\$1" in
    -O) exit 0 ;;
    -p|-o|-i|-l|-e) shift 2 ;;
    -*) shift ;;
    *) break ;;
  esac
done
shift
[ -f "$tmp/REFUSE" ] && { echo "ssh: connect to host upload.example.invalid port 2200: Connection refused" >&2; exit 255; }
if [ -f "$tmp/FAIL_MATCH" ] && echo "\$*" | grep -q -F "\$(cat "$tmp/FAIL_MATCH")"; then exit 12; fi
exec sh -c "\$*"
EOF
chmod +x "$tmp/bin/ssh"
bad=0
run() { env -u OSA_UPLOAD_HOST -u OSA_UPLOAD_PORT -u OSA_UPLOAD_DEST -u OSA_LOCAL_DEST PATH="$tmp/bin:$PATH" OSA_PROD_DATA="$prod_root" bash "$up" "$@"; }
ssh_calls() { if [ -s "$tmp/ssh.log" ]; then grep -c -v -- ' -O exit ' "$tmp/ssh.log"; else echo 0; fi; }
hostfiles() { (cd "$host" && find . -type f | sed 's|^\./||' | sort); }
before="$(hostfiles)"
# 1. the flag does not name osa_prod: nothing sent, logged as skipped; the local copy is made
o=$(run --run 2>&1); rc=$?
[ $rc -eq 0 ] || { echo "skipped run exit $rc: $o"; bad=1; }
echo "$o" | grep -q 'upload skipped: osa_prod is not a public site updater' || { echo "no skip message: $o"; bad=1; }
[ "$(ssh_calls)" = 0 ] || { echo "ssh called while the flag excludes osa_prod"; bad=1; }
[ "$(hostfiles)" = "$before" ] || { echo "the host changed while skipped"; bad=1; }
grep -q 'osa_prod public .* skipped$' "$out/website/updates.log" || { echo "the skip is not in updates.log"; bad=1; }
cmp -s "$prod_root/website/staging/ocacore/osa_cores.json" "$out/ocacore/osa_cores.json" || { echo "osa_cores.json not copied into the output root"; bad=1; }
# 2. the flag names osa_prod: the data files go up
printf 'osa_prod\n' > "$out/website/public.updaters"
o=$(run --run 2>&1); rc=$?
[ $rc -eq 0 ] || { echo "run exit $rc: $o"; bad=1; }
for f in ocacore/osa_cores.json screeners/sip/reports/sip_report.inc.html screeners/sip/reports/sip_daytrade_top10.csv \
         screeners/sip/reports/charts/AAA_intraday.png screeners/sip/trader/sip_trader.inc.html screeners/tam/reports/tam_top10.inc.html \
         fam/AAA/AAA.inc.html fam/summary_reports/fam_summary.inc.html all_stocks/summary_reports/all_stocks_summary.csv \
         all_stocks/osa_sip_last_update.txt; do
  [ -f "$host/$f" ] || { echo "not uploaded: $f"; bad=1; }
done
for f in screeners/sip/reports/page.php screeners/sip/reports/sip_report.html screeners/sip/reports/archive/old.csv \
         screeners/sip/trader/sip_trader_fills_paper.csv website/public.updaters website/updates.log; do
  [ -e "$host/$f" ] && { echo "uploaded but must not be: $f"; bad=1; }
done
# retention: only the sent types inside the chart and FAM folders are removed
[ -e "$host/screeners/sip/reports/charts/OLD_intraday.png" ] && { echo "a chart pruned here stayed on the host"; bad=1; }
[ -e "$host/fam/GONE/GONE.inc.html" ] && { echo "a FAM report of a ticker that left stayed on the host"; bad=1; }
[ -e "$host/fam/AAA/AAA.osa.inc.html" ] && { echo "the held OSA-calculated FAM report (A219, fam_osa) reached the host"; bad=1; }
for f in screeners/sip/reports/charts/OLD_plan_blended_public.png screeners/sip/reports/charts/keep.html fam/GONE/GONE.html \
         fam/AAA/AAA_checks_20261201.csv all_stocks/.htaccess all_stocks/ZZZ/ZZZ.inc.html screeners/sip/reports/sip_report_public.inc.html; do
  [ -e "$host/$f" ] || { echo "removed from the host but must stay: $f"; bad=1; }
done
[ "$(grep -c 'osa_prod public .* rc=0 (flag)$' "$out/website/updates.log")" -ge 8 ] || { echo "updates.log lacks the sets"; bad=1; }
# A224: the host got the public copies under the full names, never a full file or a copy under its own name
grep -q -x "public AAA" "$host/fam/AAA/AAA.inc.html" || { echo "A224: the host's AAA.inc.html is not the public copy: $(cat "$host/fam/AAA/AAA.inc.html")"; bad=1; }
grep -q -x '<th data-k="OSA_ROE">' "$host/fam/summary_reports/fam_summary.inc.html" || { echo "A224: the host's fam_summary.inc.html is not the public copy"; bad=1; }
grep -q -x "Rank,Ticker,OSA_ROE" "$host/fam/summary_reports/fam_summary.csv" || { echo "A224: the host's fam_summary.csv is not the public copy"; bad=1; }
grep -q -x "Rank,Ticker,Bullish_Score,Short_Squeeze_Risk" "$host/all_stocks/summary_reports/all_stocks_summary.csv" || { echo "A224: the host's all_stocks_summary.csv is not the public copy"; bad=1; }
grep -q -x old "$host/fam/KEEP/KEEP.inc.html" || { echo "A224: a full page without its public copy replaced or removed the host's page"; bad=1; }
[ -n "$(cd "$host" && find . -name '*_public.inc.html' -o -name '*_public.csv' -o -name '*_derived.inc.html' | grep -v sip_report_public)" ] &&
  { echo "A224: a public copy went up under its own name: $(cd "$host" && find . -name '*_public*' -o -name '*_derived*')"; bad=1; }
# 3. nothing changed: no connection at all
: > "$tmp/ssh.log"
run --run > /dev/null 2>&1; rc=$?
[ $rc -eq 0 ] || { echo "unchanged run exit $rc"; bad=1; }
[ "$(ssh_calls)" = 0 ] || { echo "an unchanged run connected $(ssh_calls) times"; bad=1; }
# one changed set connects alone
sleep 1; mkr sip_report.inc.html "new"
run --run > /dev/null 2>&1
[ "$(ssh_calls)" = 1 ] || { echo "one changed set: $(ssh_calls) connections, want 1"; bad=1; }
grep -q -x new "$host/screeners/sip/reports/sip_report.inc.html" || { echo "the changed report did not go up"; bad=1; }
# 4. a failed set: exit 1, the stamps are not sent after it
mkr sip_report.inc.html "newer"; mk "$out/all_stocks/osa_sip_last_update.txt" 1766000999
echo "screeners/sip/reports/" > "$tmp/FAIL_MATCH"
o=$(run --run 2>&1); rc=$?
[ $rc -eq 1 ] || { echo "failed set exit $rc, want 1"; bad=1; }
echo "$o" | grep -q 'the stamps are not sent' || { echo "no stamp hold message: $o"; bad=1; }
grep -q 1766000999 "$host/all_stocks/osa_sip_last_update.txt" && { echo "the stamp went up after a failed set"; bad=1; }
rm -f "$tmp/FAIL_MATCH"
run --run > /dev/null 2>&1 || { echo "the retry run failed"; bad=1; }
grep -q 1766000999 "$host/all_stocks/osa_sip_last_update.txt" || { echo "the stamp did not go up on the next good run"; bad=1; }
# 5. Connection refused: no retry, the hold file, the next run does not connect
mkr sip_report.inc.html "again"; touch "$tmp/REFUSE"; : > "$tmp/ssh.log"
run --run > /dev/null 2>&1; rc=$?
[ $rc -eq 1 ] || { echo "refused run exit $rc, want 1"; bad=1; }
[ -f "$out/var/osa_upload.refused" ] || { echo "no hold file after Connection refused"; bad=1; }
[ "$(ssh_calls)" = 1 ] || { echo "a refused connection was retried ($(ssh_calls) calls)"; bad=1; }
rm -f "$tmp/REFUSE"; : > "$tmp/ssh.log"
run --run > /dev/null 2>&1; rc=$?
[ $rc -eq 1 ] && [ "$(ssh_calls)" = 0 ] || { echo "the hold did not stop the next run (exit $rc, $(ssh_calls) calls)"; bad=1; }
rm -f "$out/var/osa_upload.refused"
# 5b. a refusal that rsync reports as exit 12 (it saw the closed pipe before ssh's 255): held the same way, no retry
mkdir -p "$tmp/bin12"
# only a remote call (-e, through ssh) is refused; a local copy runs the real rsync
printf '#!/bin/bash\ncase " $* " in *" -e "*) ;; *) exec %s "$@" ;; esac\necho x >> "%s/rsync12.log"\necho "ssh: connect to host upload.example.invalid port 2200: Connection refused" >&2\necho "rsync: connection unexpectedly closed (0 bytes received so far) [sender]" >&2\nexit 12\n' "$(command -v rsync)" "$tmp" > "$tmp/bin12/rsync"
chmod +x "$tmp/bin12/rsync"
mkr sip_report.inc.html "again12"; : > "$tmp/rsync12.log"
PATH="$tmp/bin12:$PATH" run --run > /dev/null 2>&1; rc=$?
[ $rc -eq 1 ] || { echo "refused (rsync 12) run exit $rc, want 1"; bad=1; }
[ -f "$out/var/osa_upload.refused" ] || { echo "no hold file after a refusal reported as rsync exit 12"; bad=1; }
[ "$(wc -l < "$tmp/rsync12.log")" = 1 ] || { echo "a refusal reported as rsync exit 12 was retried ($(wc -l < "$tmp/rsync12.log") calls)"; bad=1; }
rm -f "$out/var/osa_upload.refused"; : > "$tmp/ssh.log"
# 6. the pause file: no connection, exit 0
mkdir -p "$out/var"; touch "$out/var/osa_upload.off"
o=$(run --run 2>&1); rc=$?
[ $rc -eq 0 ] && [ "$(ssh_calls)" = 0 ] && echo "$o" | grep -q 'paused' || { echo "the pause file was not honoured (exit $rc)"; bad=1; }
rm -f "$out/var/osa_upload.off"
# 7. one run at a time
mkdir -p "$prod_root/var/site_upload"
# A287: the holder keeps the lock until the second run is over (no fixed sleeps: under load a 3 second hold could end
# before the second run reached the lock, and that run then ran and exited 0)
held="$tmp/lock_held"; done_f="$tmp/lock_release"
rm -f "$held" "$done_f"
( flock 8; : > "$held"; for _ in $(seq 1 600); do [ -e "$done_f" ] && break; sleep 0.1; done ) 8> "$prod_root/var/site_upload/run.lock" &
holder=$!
for _ in $(seq 1 600); do [ -e "$held" ] && break; sleep 0.1; done
[ -e "$held" ] || { echo "the lock holder never took the lock"; bad=1; }
o=$(run --run 2>&1); rc=$?
: > "$done_f"
wait $holder
# exit 5 with the lock's own message: the settings loader runs before the lock, so a failure there gives another
# code or text, and that is not the lock refusing
if [ $rc -ne 5 ] || ! printf '%s\n' "$o" | grep -q 'another run is active'; then
  echo "a second run exit $rc, want 5 and 'another run is active'; its output:"; printf '%s\n' "$o" | sed 's/^/  | /'; bad=1
fi
rm -f "$held" "$done_f"
# 8. --check-remote: asks the host, changes nothing on either side
mkr sip_report.inc.html "checked"
snap="$(cd "$host" && find . -type f -exec md5sum {} + | sort)"
o=$(run --check-remote 2>&1); rc=$?
[ $rc -eq 0 ] || { echo "--check-remote exit $rc: $o"; bad=1; }
echo "$o" | grep -q 'sip_report.inc.html' || { echo "--check-remote does not show the changed report"; bad=1; }
[ "$snap" = "$(cd "$host" && find . -type f -exec md5sum {} + | sort)" ] || { echo "--check-remote changed the host"; bad=1; }
# 9. --local to another folder: every set, no connection, no settings for the host needed
: > "$tmp/ssh.log"
OSA_LOCAL_DEST="$tmp/mirror" OSA_UPLOAD_CONFIG="$tmp/none.env" PATH="$tmp/bin:$PATH" OSA_PROD_DATA="$prod_root" bash "$up" --local > /dev/null 2>&1; rc=$?
[ $rc -eq 0 ] || { echo "--local exit $rc"; bad=1; }
[ "$(ssh_calls)" = 0 ] || { echo "--local connected"; bad=1; }
for f in ocacore/osa_cores.json screeners/sip/reports/sip_report.inc.html fam/AAA/AAA.inc.html all_stocks/osa_sip_last_update.txt; do
  [ -f "$tmp/mirror/$f" ] || { echo "--local did not copy $f"; bad=1; }
done
[ -e "$tmp/mirror/screeners/sip/reports/page.php" ] && { echo "--local copied page code"; bad=1; }
# 10. A213: outputs not approved yet stay off the host (default OSA_UPLOAD_HOLD "sip_validation cores_hold_rows
# tam_tickers fam_osa"):
# the host's osa_cores.json has no tam_rules / fam_rules rows and no validation file goes up; the local copy has both.
# OSA_UPLOAD_HOLD=none sends them.
rm -f "$tmp/REFUSE" "$tmp/FAIL_MATCH" "$out/var/osa_upload.refused" "$out/var/osa_upload.off"
printf '{"schema": "ocacore-site/1", "cores": [{"key": "sip_rules"}, {"key": "tam_rules"}, {"key": "fam_rules"}]}\n' > "$prod_root/website/staging/ocacore/osa_cores.json"
mk "$out/screeners/sip/validation/sip_validation_latest.inc.html"
mk "$out/screeners/sip/validation/sip_validation_2026-12-23.csv"
mk "$out/screeners/sip/validation/sip_validation_2026-12-23_trader.csv"   # A503: never sent
# A218 the TAM ticker reports (set tam_tickers, held by default): here the newest report and an older run's files; on
# the host the old OSA's last ones and a ticker only the host has
A="$out/all_stocks/AAA"
# A221: the full fragment (the vendor's raw numbers, the full gamma chart) stays local; the public copy goes up as
# AAA.inc.html with the derived-only chart. BBB has only a full fragment (a run before A221): nothing of it is sent.
mk "$A/AAA.inc.html" "<img src='AAA_trend_20261221_203000.png'><img src='AAA_gamma_20261221_203000.png'> full Short % of float"
mk "$A/AAA_public.inc.html" "<img src='AAA_trend_20261221_203000.png'><img src='AAA_gamma_public_20261221_203000.png'><img src='AAA_gamma_20261221_203000.png'> public"
for f in AAA_trend_20261221_203000.png AAA_gamma_20261221_203000.png AAA_gamma_public_20261221_203000.png AAA_trend_20261218_203000.png \
         AAA.html AAA_report_20261221_203000.html AAA_bars_20261221_203000.csv; do mk "$A/$f"; done
mk "$out/all_stocks/BBB/BBB.inc.html" "<img src='BBB_gamma_20261221_203000.png'>"; mk "$out/all_stocks/BBB/BBB_gamma_20261221_203000.png"
for f in AAA.inc.html AAA_trend_20261218_203021.png AAA_gamma_20261218_203021.png AAA.html AAA_report_20261218_203021.html \
         AAA_bars_20261218_203021.csv; do mk "$host/all_stocks/AAA/$f" old; done
mk "$host/all_stocks/ZZZ/ZZZ_trend_20261218_203021.png"
o=$(run --run 2>&1); rc=$?
[ $rc -eq 0 ] || { echo "held run exit $rc: $o"; bad=1; }
grep -q '"tam_rules"' "$out/ocacore/osa_cores.json" || { echo "the local copy lost the TAM rows"; bad=1; }
grep -q '"sip_rules"' "$host/ocacore/osa_cores.json" || { echo "the host's osa_cores.json lost the SIP rows: $(cat "$host/ocacore/osa_cores.json")"; bad=1; }
grep -q '"tam_rules"\|"fam_rules"' "$host/ocacore/osa_cores.json" && { echo "the held TAM / FAM rows reached the host"; bad=1; }
[ -e "$host/screeners/sip/validation/sip_validation_latest.inc.html" ] && { echo "the held validation page reached the host"; bad=1; }
echo "$o" | grep -q "set sip_validation: held from the host" || { echo "the validation hold is not logged: $o"; bad=1; }
run --dry-run 2>&1 | grep -q "held from the host (OSA_UPLOAD_HOLD" || { echo "the dry run does not show the hold"; bad=1; }
echo "$o" | grep -q "set tam_tickers: held from the host" || { echo "the TAM ticker hold is not logged: $o"; bad=1; }
echo "$o" | grep -q "set fam_osa: held from the host" || { echo "the A219 FAM report hold is not logged: $o"; bad=1; }
[ -e "$host/fam/AAA/AAA.osa.inc.html" ] && { echo "the held A219 FAM report reached the host"; bad=1; }
grep -q -x old "$host/all_stocks/AAA/AAA.inc.html" || { echo "the held TAM ticker report reached the host"; bad=1; }
[ -e "$host/all_stocks/AAA/AAA_trend_20261221_203000.png" ] && { echo "a held TAM chart reached the host"; bad=1; }
o=$(OSA_UPLOAD_HOLD=none run --run 2>&1); rc=$?
[ $rc -eq 0 ] || { echo "approved run exit $rc: $o"; bad=1; }
grep -q '"tam_rules"' "$host/ocacore/osa_cores.json" || { echo "OSA_UPLOAD_HOLD=none did not send the TAM rows"; bad=1; }
[ -f "$host/screeners/sip/validation/sip_validation_latest.inc.html" ] || { echo "OSA_UPLOAD_HOLD=none did not send the validation page"; bad=1; }
[ -f "$host/screeners/sip/validation/sip_validation_2026-12-23.csv" ] || { echo "the validation CSV did not go up"; bad=1; }
[ -e "$host/screeners/sip/validation/sip_validation_2026-12-23_trader.csv" ] && { echo "A503: the virtual trader's day CSV reached the host"; bad=1; }
OSA_UPLOAD_HOLD=none run --dry-run 2>&1 | grep -q "validation/sip_validation_2026-12-23_trader.csv" && { echo "A503: the dry run lists a trader CSV"; bad=1; }
OSA_UPLOAD_HOLD=none run --dry-run 2>&1 | grep -q "validation/sip_validation_2026-12-23.csv" || { echo "A503: the dry run does not list the validation CSV"; bad=1; }
[ -f "$host/fam/AAA/AAA.osa.inc.html" ] || { echo "OSA_UPLOAD_HOLD=none did not send the A219 FAM report (fam_osa)"; bad=1; }
grep -q -x "public AAA osa" "$host/fam/AAA/AAA.osa.inc.html" || { echo "A224: the host's AAA.osa.inc.html is not the public copy"; bad=1; }
# approved: the newest fragment and its two charts go up, the old OSA's older charts there are removed; never the page
# .html, the CSVs or an older run's chart; the host's other files and a ticker only the host has stay
grep -q "AAA_trend_20261221_203000.png" "$host/all_stocks/AAA/AAA.inc.html" || { echo "the TAM ticker report did not go up"; bad=1; }
grep -q -x "<img src='AAA_trend_20261221_203000.png'><img src='AAA_gamma_public_20261221_203000.png'><img src='AAA_gamma_20261221_203000.png'> public" \
  "$host/all_stocks/AAA/AAA.inc.html" || { echo "the host's AAA.inc.html is not the public copy: $(cat "$host/all_stocks/AAA/AAA.inc.html")"; bad=1; }
for f in AAA_trend_20261221_203000.png AAA_gamma_public_20261221_203000.png; do [ -f "$host/all_stocks/AAA/$f" ] || { echo "not uploaded: all_stocks/AAA/$f"; bad=1; }; done
# A221: never the full gamma chart (even named by the public copy), the full fragment under its own name, a pre-A221 ticker
for f in AAA/AAA_gamma_20261221_203000.png AAA/AAA_public.inc.html BBB/BBB.inc.html BBB/BBB_gamma_20261221_203000.png; do
  [ -e "$host/all_stocks/$f" ] && { echo "A221: on the host but must not be: all_stocks/$f"; bad=1; }
done
OSA_UPLOAD_HOLD=none run --dry-run 2>&1 | grep -q "_gamma_2026" && { echo "A221: the dry run lists a full gamma chart in a set"; bad=1; }
for f in AAA_trend_20261218_203000.png AAA_report_20261221_203000.html AAA_bars_20261221_203000.csv AAA_trend_20261218_203021.png AAA_gamma_20261218_203021.png; do
  [ -e "$host/all_stocks/AAA/$f" ] && { echo "on the host but must not be: all_stocks/AAA/$f"; bad=1; }
done
grep -q -x old "$host/all_stocks/AAA/AAA.html" || { echo "the host's page .html was replaced"; bad=1; }
for f in AAA/AAA_report_20261218_203021.html AAA/AAA_bars_20261218_203021.csv ZZZ/ZZZ_trend_20261218_203021.png ZZZ/ZZZ.inc.html .htaccess \
         summary_reports/all_stocks_summary.csv; do
  [ -e "$host/all_stocks/$f" ] || { echo "removed from the host but must stay: all_stocks/$f"; bad=1; }
done
# 11. A223: the AI hold rows (tam_ai, fam_ai) are HELD UNLESS RELEASED. With OSA_UPLOAD_HOLD "sip_validation" (an
# explicit list without cores_hold_rows: the live value after A213's release), "sip_validation tam_tickers", "none"
# and unset (the default) the host's osa_cores.json has no AI hold row while the local copy has them; only a list
# naming release_ai_rows sends them. A change of the release changes the set's sig: the file is sent again.
printf '{"schema": "ocacore-site/1", "cores": [{"key": "sip_rules"}, {"key": "tam_rules"}, {"key": "fam_rules"}, {"key": "sip_ai"}, {"key": "tam_ai"}, {"key": "fam_ai"}]}\n' > "$prod_root/website/staging/ocacore/osa_cores.json"
ai_case() {   # ai_case LABEL [VALUE]: one --run with OSA_UPLOAD_HOLD=VALUE (no VALUE: unset); the host file is made fresh
  rm -f "$host/ocacore/osa_cores.json"
  if [ $# -ge 2 ]; then o=$(OSA_UPLOAD_HOLD="$2" run --run 2>&1); else o=$(unset OSA_UPLOAD_HOLD; run --run 2>&1); fi
  rc=$?
  [ $rc -eq 0 ] || { echo "A223 $1: exit $rc: $o"; bad=1; }
  grep -q '"tam_ai"' "$out/ocacore/osa_cores.json" && grep -q '"fam_ai"' "$out/ocacore/osa_cores.json" || { echo "A223 $1: the local copy lost the AI hold rows"; bad=1; }
}
for v in "sip_validation" "sip_validation tam_tickers" "none" "unset"; do
  rm -f "$prod_root/var/site_upload/cores.sig"
  if [ "$v" = unset ]; then ai_case "$v"; else ai_case "$v" "$v"; fi
  [ -f "$host/ocacore/osa_cores.json" ] || { echo "A223 $v: osa_cores.json did not reach the host"; bad=1; continue; }
  grep -q '"tam_ai"\|"fam_ai"' "$host/ocacore/osa_cores.json" && { echo "A223 $v: the AI hold rows reached the host"; bad=1; }
  grep -q '"sip_ai"' "$host/ocacore/osa_cores.json" || { echo "A223 $v: the host lost the SIP AI row"; bad=1; }
  echo "$o" | grep -q "AI hold rows (tam_ai, fam_ai) are held from the host" || { echo "A223 $v: the AI hold is not logged: $o"; bad=1; }
done
# OSA_UPLOAD_HOLD "sip_validation" left cores_hold_rows out: its TAM / FAM rule rows go up; only the AI rows stay off
OSA_UPLOAD_HOLD=sip_validation run --dry-run 2>&1 | grep -q "held from the host until released (A223)" || { echo "A223: the dry run does not show the AI hold"; bad=1; }
sig_held="$(cat "$prod_root/var/site_upload/cores.sig" 2>/dev/null)"
rm -f "$host/ocacore/osa_cores.json"
o=$(OSA_UPLOAD_HOLD="sip_validation release_ai_rows" run --run 2>&1); rc=$?   # NOT rm of the sig: the release alone re-sends
[ $rc -eq 0 ] || { echo "A223 release: exit $rc: $o"; bad=1; }
grep -q '"tam_ai"' "$host/ocacore/osa_cores.json" 2>/dev/null && grep -q '"fam_ai"' "$host/ocacore/osa_cores.json" || { echo "A223: release_ai_rows did not send the AI hold rows: $o"; bad=1; }
[ "$(cat "$prod_root/var/site_upload/cores.sig" 2>/dev/null)" != "$sig_held" ] || { echo "A223: the cores sig did not change with the release"; bad=1; }
cmp -s "$prod_root/website/staging/ocacore/osa_cores.json" "$host/ocacore/osa_cores.json" || { echo "A223: the released host copy is not the full file"; bad=1; }
OSA_UPLOAD_HOLD="sip_validation release_ai_rows" run --dry-run 2>&1 | grep -q "go to the host (OSA_UPLOAD_HOLD names release_ai_rows" || { echo "A223: the dry run does not show the release"; bad=1; }
# held again (the word taken out): the sig changes again, the next run sends the copy without them
o=$(OSA_UPLOAD_HOLD="sip_validation" run --run 2>&1)
grep -q '"tam_ai"\|"fam_ai"' "$host/ocacore/osa_cores.json" && { echo "A223: taking release_ai_rows out did not hold the AI rows again"; bad=1; }
# 12. A224: the FAM screen files, the watch list pages and a public copy that still names a vendor column. On the
# host afterwards: no CSV header and no table column (data-k) of the public trees names a vendor column
F="$out/screeners/fam/reports"
mk "$F/fam_candidates.csv" "Ticker,Score,Market_Cap,Forward_PE,Target_Mean"; mk "$F/fam_candidates_public.csv" "Ticker,Score"
mk "$F/fam_top10.inc.html" '<th data-k="Market_Cap"> cap 1.2B'; mk "$F/fam_top10_derived.inc.html" '<th data-k="Score"> derived'
mk "$F/fam_top10.csv" "Ticker,Score,Price"; mk "$F/fam_plans.json" '{}'
mk "$out/profiles/u1/reports/l.inc.html" '{"Short_Percent_Of_Float": 0.2}'   # the old OSA's TAM watch list table: never sent
mk "$out/profiles/u1/reports/fam/l.inc.html" "cap 1.2B"; mk "$out/profiles/u1/reports/fam/l_derived.inc.html" "derived l"
mk "$out/profiles/u1/reports/tam/l.inc.html" "tam l"; mk "$out/profiles/u1/reports/fam/l.csv" "Ticker,Score"; mk "$out/profiles/u1/watchlists/l.txt" "AAA"
mk "$out/fam/BAD/BAD.inc.html" "full bad"; mk "$out/fam/BAD/BAD_public.inc.html" '<th data-k="ROE">'; mk "$host/fam/BAD/BAD.inc.html" old
o=$(OSA_UPLOAD_HOLD=none run --run 2>&1); rc=$?
[ $rc -eq 0 ] || { echo "A224 run exit $rc: $o"; bad=1; }
grep -q -x "Ticker,Score" "$host/screeners/fam/reports/fam_candidates.csv" || { echo "A224: the host's fam_candidates.csv is not the public copy"; bad=1; }
grep -q -x '<th data-k="Score"> derived' "$host/screeners/fam/reports/fam_top10.inc.html" || { echo "A224: the host's fam_top10.inc.html is not the derived copy"; bad=1; }
grep -q -x "derived l" "$host/profiles/u1/reports/fam/l.inc.html" || { echo "A224: the host's FAM watch list page is not the derived copy"; bad=1; }
for f in profiles/u1/reports/tam/l.inc.html profiles/u1/reports/fam/l.csv profiles/u1/watchlists/l.txt screeners/fam/reports/fam_top10.csv; do
  [ -f "$host/$f" ] || { echo "A224: not uploaded: $f"; bad=1; }
done
[ -e "$host/profiles/u1/reports/l.inc.html" ] && { echo "A224: old_osa's TAM watch list table (short % of float) went up"; bad=1; }
echo "$o" | grep -q "WARNING set fam: .*BAD_public.inc.html names the vendor column ROE: not sent" || { echo "A224: no warning for a public copy with a vendor column: $o"; bad=1; }
grep -q -x old "$host/fam/BAD/BAD.inc.html" || { echo "A224: a public copy with a vendor column reached the host (or the host's page went)"; bad=1; }
vendor_re='Shares_Short|Short_Percent_Of_Float|Days_To_Cover|Float_Shares|Short_Interest_Date|Open_Interest|Put_Call_OI_Ratio|Market_Cap|Forward_PE|Trailing_EPS|Target_Mean|Target_Upside|ROE|PEG|Profit_Margin|Debt_To_Equity'
for d in fam all_stocks/summary_reports screeners/fam/reports profiles; do
  while IFS= read -r f; do
    case "$f" in
      *.csv) head -n 1 "$f" | tr ',' '\n' | grep -q -x -E "$vendor_re" && { echo "A224: a vendor column in the host's $f: $(head -n 1 "$f")"; bad=1; } ;;
      *.inc.html) grep -q -E "data-k=\"($vendor_re)\"" "$f" && { echo "A224: a vendor table column in the host's $f"; bad=1; } ;;
    esac
  done < <(find "$host/$d" -type f 2>/dev/null)
done
# 13. A226: the SIP lists and pages (set sip_reports) with the vendor's columns as received, beside their derived-only
# copies; an old OSA file without one; the overnight list; a derived copy that still names a vendor column. On the
# host afterwards: the derived copies under the full names, no vendor column in screeners/sip/reports
mk "$R/sip_candidates.csv" "Ticker,SIP_Score,Close,RVOL,Float_Shares,Short_Percent_Of_Float,Days_To_Cover,Market_Cap"
mk "$R/sip_candidates_derived.csv" "Ticker,SIP_Score,Close,RVOL"
mk "$R/sip_daytrade_top10_pre.csv" "DT_Rank,Ticker,Float_Shares,Short_Percent_Of_Float,Market_Cap,Reasons"
mk "$R/sip_daytrade_top10_pre_derived.csv" "DT_Rank,Ticker,Reasons"
mk "$R/sip_movers_regular.csv" "Rank,Ticker,Market_Cap,PE,Price,Beta,Outstanding,Float,Insider_Own,Inst_Own,Short_Float,Short_Ratio,Rel_Volume"
mk "$R/sip_movers_regular_derived.csv" "Rank,Ticker,Price,Rel_Volume"
mk "$R/sip_movers_regular.inc.html" '<th data-k="Market_Cap">'; mk "$R/sip_movers_regular_derived.inc.html" '<th data-k="Rel_Volume"> derived movers'
mk "$R/sip_report.inc.html" '<th data-k="Short_Percent_Of_Float"> short interest 22% of float'
mk "$R/sip_report_derived.inc.html" '<th data-k="SIP_Score"> derived report'
mk "$R/sip_top10.csv" "Rank,Ticker,Float_Shares,Short_Percent_Of_Float,Market_Cap"   # the old OSA's file: no copy, never sent
mk "$R/sip_daytrade_top10_night.csv" "DT_Rank,Ticker,Overnight"; mk "$R/sip_daytrade_night.inc.html" "night page"
mk "$R/sip_movers_post.csv" "Rank,Ticker,Market_Cap"; mk "$R/sip_movers_post_derived.csv" "Rank,Ticker,PE"; mk "$host/screeners/sip/reports/sip_movers_post.csv" old
o=$(OSA_UPLOAD_HOLD=none run --run 2>&1); rc=$?
[ $rc -eq 0 ] || { echo "A226 run exit $rc: $o"; bad=1; }
H="$host/screeners/sip/reports"
grep -q -x "Ticker,SIP_Score,Close,RVOL" "$H/sip_candidates.csv" || { echo "A226: the host's sip_candidates.csv is not the derived copy: $(head -n 1 "$H/sip_candidates.csv")"; bad=1; }
grep -q -x "DT_Rank,Ticker,Reasons" "$H/sip_daytrade_top10_pre.csv" || { echo "A226: the host's sip_daytrade_top10_pre.csv is not the derived copy"; bad=1; }
grep -q -x "Rank,Ticker,Price,Rel_Volume" "$H/sip_movers_regular.csv" || { echo "A226: the host's sip_movers_regular.csv is not the derived copy"; bad=1; }
grep -q -x '<th data-k="Rel_Volume"> derived movers' "$H/sip_movers_regular.inc.html" || { echo "A226: the host's movers page is not the derived copy"; bad=1; }
grep -q -x '<th data-k="SIP_Score"> derived report' "$H/sip_report.inc.html" || { echo "A226: the host's sip_report.inc.html is not the derived copy"; bad=1; }
grep -q -x "DT_Rank,Ticker,Overnight" "$H/sip_daytrade_top10_night.csv" || { echo "A226: the overnight list did not go up as it is"; bad=1; }
grep -q -x "night page" "$H/sip_daytrade_night.inc.html" || { echo "A226: the overnight page did not go up as it is"; bad=1; }
[ -e "$H/sip_top10.csv" ] && { echo "A226: a SIP file without its derived copy (old_osa's sip_top10.csv) went up"; bad=1; }
echo "$o" | grep -q "WARNING set sip_reports: .*sip_movers_post_derived.csv names the vendor column PE: not sent" || { echo "A226: no warning for a derived copy with a vendor column: $o"; bad=1; }
grep -q -x old "$H/sip_movers_post.csv" || { echo "A226: a derived copy with a vendor column reached the host (or the host's file went)"; bad=1; }
[ -n "$(find "$H" -maxdepth 1 -name '*_derived*')" ] && { echo "A226: a derived copy went up under its own name: $(find "$H" -maxdepth 1 -name '*_derived*')"; bad=1; }
sip_vendor_re='Float_Shares|Shares_Float|Short_Percent_Of_Float|Days_To_Cover|Shares_Short|Market_Cap|PE|Forward_PE|EPS_TTM|Float|Outstanding|Short_Float|Short_Ratio|Insider_Own|Inst_Own|Beta'
while IFS= read -r f; do
  case "$f" in
    "$H/sip_movers_post.csv") ;;   # the host's own old file, never replaced (above)
    *.csv) head -n 1 "$f" | tr ',' '\n' | grep -q -x -E "$sip_vendor_re" && { echo "A226: a vendor column in the host's $f: $(head -n 1 "$f")"; bad=1; } ;;
    *.inc.html) grep -q -E "data-k=\"($sip_vendor_re)\"|short interest [0-9.]+% of float" "$f" && { echo "A226: a vendor value in the host's $f"; bad=1; } ;;
  esac
done < <(find "$H" -maxdepth 1 -type f)
[ $bad -eq 0 ] && echo "upload run: flag, data files only, scoped --delete-after, local copy, unchanged sets skipped, stamps held after a failure, refusal hold, pause, lock, check-remote, --local, hold until approved, TAM ticker reports, A219 FAM reports held, A223 AI hold rows held unless released, A224 only derived-only public copies on the host, A226 the SIP lists and pages too"
exit $bad
