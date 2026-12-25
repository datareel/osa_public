#!/bin/bash
# SPDX-License-Identifier: GPL-3.0-or-later
# CTest replay_archive: automate/osa_replay_archive.sh on a scratch osa_data, osa_prod data and archive, "today" fixed
# at 2026-12-15 (US Eastern), now 12:00. Hand-worked expectations:
#   runs : production stamps of 2026-12-11 (09:30 09:35 09:40 09:45 10:00 10:05 10:30 15:55), core open_momentum's 10:00, the
#          disabled core ai_alt's port ai_alt_trader's 10:00 and the unported core control_1122's 10:00 (skipped: no osa_prod core ports it) -> sip_run_inputs/20261211/<core>/
#          <stamp>/ + SHA256SUMS + .done, with expected/ = the old OSA's archived lists of that stamp; identical files hard-linked; a stamp written "now" waits (2 minutes);
#          osa_prod's stamp -> .../v2/<stamp>/ (.archived in osa_prod's own folder only after the trim, A465); osa_data unchanged; a second run copies
#          nothing; an interim-loop folder (.done present) is kept as it is. The TAM plan book -> 2026/12/15/hold/tam/
#          tam_plans.<stamp>.json.zst; unchanged: no new copy; changed: a second copy
#   trim : 2026-12-11 is 2 weekdays old -> tier 1. The production ledger has "placed" at 09:41:10 -> keep 09:40
#          (newest at or before) and 09:35 (the one before); spacing 30 min -> 09:30, 10:00, 10:30, 15:55 (first of
#          each half hour); last = 15:55. Kept 093000 093500 094000 100000 103000 155500; removed 094500 100500.
#          An unported core's sets (control_1122 placed there by the interim loop) are all removed; a core ported only by
#          a disabled osa_prod core (ai_alt_trader <- ai_alt, enabled false) keeps its sets by the same tiers. --dry-run
#          removes nothing; every removal is a copy.log line. Today (12-15, 12:00 < 20:10) is kept whole
#   pack : the trimmed day -> 2026/12/11/sip_run_inputs/<core>.t1.tar.zst holding every kept file, then the unpacked
#          day is removed (copy.log); an untrimmed day is not packed. After a trim, `runs` never copies a removed set
#          again (the old OSA still holds its last 20 stamps at 20:10)
#          A417: a run stopped between the pack and the removal left both. No setting: the day and the pack stay as they
#          are. remove_checked_days: the same files -> the pack is used as it is and the day removed; a pack that does not
#          hold the day's files -> kept aside (.old_<time>), packed again
#   owner: A417, osa_prod owns the feeds since "takeover 20261212_094000": its gather writes into osa_data's driver folder. No
#          setting, a bad file, or the old OSA the owner -> no .archived. remove_copied_runs -> after the trim .archived for osa_prod's stamps with
#          the same files in the archive; never for the old OSA's own older ones, a changed copy, or one the archive dropped
#          (trimmed). cleanup-list names the same folders with the setting off, and writes nothing
#   cap  : today moved to 2027-03-15 (65 weekdays later) -> tier 2: production repacked as .t2 with 09:35, 09:40
#          (traded from) and 15:55 (last), the .t1 removed; a 1 GB cap is not hit; retention.json with an unknown key
#          is refused (exit 2)
#   news : store day -> news/store.<stamp>.jsonl.zst (= the source); second run writes nothing; a grown source ->
#          a second dated copy, the first unchanged; calendar of 12-11 copied, 12-16 (future) not; hot events split
#          by event day (seen / checked): 2 lines on 12-11, 1 on 12-12
#   bars : bars1m/2026-12-11 archived, bars1m/2026-12-15 (today) not; the options activity day of 12-11 archived
#   ledgers: the production ledger of 2026-12-11 -> ledgers/production.<stamp>.tar.zst (= the source); osa_prod's core
#          day open_momentum/2026-12-11 -> v2_days/open_momentum.<stamp>.tar.zst; ai_trader's memory folder -> today's v2_memory/
#   refusals (exit 2): no OSA_DATA; the archive inside osa_data. Low disk: exit 1 + PAUSED_LOW_DISK
#   lock (A217): runs with the lock held -> a quiet skip, exit 0 (12/24); news with no wait -> exit 2 at once; --wait-lock 1 -> exit 2 after 1 s; nightly waits, then runs
repo="${1:?usage: test_replay_archive.sh REPO}"
script="$repo/osa_prod/automate/osa_replay_archive.sh"
base="$(mktemp -d "${TMPDIR:-/tmp}/osa_rarc_XXXXXX")" || exit 2
TMPL="$(mktemp "${TMPDIR:-/tmp}/osa_rarl_XXXXXX")" || exit 2
trap 'chmod -R u+w "${base:?}" 2>/dev/null; rm -rf -- "${base:?}"; rm -f -- "$TMPL"' EXIT
osa="$base/osa_data"; prod_root="$base/prod_data"; arc="$base/arch"
old="2026-12-11 16:05"
mk_stamp() { mkdir -p "$1/inputs" "$1/out"; echo '{"A":1}' >"$1/inputs/inputs.json"; echo "$2" >"$1/out/lists.json"; touch -d "$old" "$1"/*/*; }
P="$osa/var/osa_sip_run_cpp/driver"
for t in 093000 093500 094000 094500 100000 100500 103000 155500; do mk_stamp "$P/20261211_$t" "prod $t"; done
mk_stamp "$osa/cores/open_momentum/var/osa_sip_run_cpp/driver/20261211_100000" open_momentum
mkdir -p "$osa/cores/open_momentum/screeners/sip/reports/archive" && echo "Ticker" >"$osa/cores/open_momentum/screeners/sip/reports/archive/sip_daytrade_top10_20261211_100000.csv"
mk_stamp "$osa/cores/control_1122/var/osa_sip_run_cpp/driver/20261211_100000" control
mk_stamp "$osa/cores/ai_alt_trader/var/osa_sip_run_cpp/driver/20261211_100000" ai_alt   # ported by the disabled core ai_alt
mkdir -p "$P/20261215_093000"; echo new >"$P/20261215_093000/x.json"
mk_stamp "$prod_root/var/osa_sip_run_cpp/driver/20261211_100500" osa_prod
mkdir -p "$osa/trading/webull/paper"
printf '%s\n' '{"time": "2026-12-11T09:41:10", "event": "placed", "ticker": "AAA"}' '{"time": "2026-12-11T11:00:00", "event": "refused", "ticker": "BBB"}' \
  >"$osa/trading/webull/paper/2026-12-11.jsonl"
mkdir -p "$osa/db/news/store/2026-12-11" "$osa/db/news/calendar/2026-12-11" "$osa/db/news/calendar/2026-12-16" "$osa/news/hot" \
         "$osa/var/osa_sip/cache/bars1m/2026-12-11" "$osa/var/osa_sip/cache/bars1m/2026-12-15"
echo '{"id":"a","api":"wires","time":"2026-12-11T14:00:00Z","fetched":"2026-12-11T14:00:05Z","rating":"up_lot"}' >"$osa/db/news/store/2026-12-11/news.jsonl"
echo '{"day":"2026-12-11","importance":"high","actual":1.0,"consensus":0.9}' >"$osa/db/news/calendar/2026-12-11/calendar.jsonl"
echo '{"day":"2026-12-16","importance":"high"}' >"$osa/db/news/calendar/2026-12-16/calendar.jsonl"
cat >"$osa/news/hot/events.jsonl" <<'J'
{"event": "hot", "published": "2026-12-10T23:00:00Z", "seen": "2026-12-11T13:00:00Z"}
{"event": "checked", "checked": "2026-12-11T13:01:00Z"}
{"event": "checked", "checked": "2026-12-12T09:00:00Z"}
J
echo '[{"t":"2026-12-11T14:30:00Z","c":1}]' >"$osa/var/osa_sip/cache/bars1m/2026-12-11/AAA.json"
echo '[]' >"$osa/var/osa_sip/cache/bars1m/2026-12-15/AAA.json"
mkdir -p "$osa/screeners/tam/reports" && echo '{"active": {"A": {}}}' >"$osa/screeners/tam/reports/tam_plans.json"

fails=0
ok() { if eval "$1"; then echo "PASS $2"; else echo "FAIL $2"; fails=$((fails + 1)); fi; }
run() { OSA_DATA="$osa" OSA_OOA_DATA="$base/ooa_data" OSA_PROD_DATA="$prod_root" OSA_ARCHIVE="$arc" OSA_ARCHIVE_TODAY="${TODAY:-2026-12-15}" OSA_ARCHIVE_NOW=12:00 \
        OSA_ARCHIVE_MIN_FREE_GB=0 bash "$script" "$@"; }
treehash() { (cd "$1" && find . -type f -print0 | sort -z | xargs -0 sha256sum | sha256sum); }
R="$arc/replay/sip_run_inputs/20261211"
stamps() { ls -1 "$R/$1" 2>/dev/null | tr '\n' ' '; }

OSA_DATA= OSA_ARCHIVE="$arc" bash "$script" runs >/dev/null 2>&1; ok '[ $? -eq 2 ]' refuses_without_osa_data
OSA_DATA="$osa" OSA_ARCHIVE="$osa/arch" bash "$script" runs >/dev/null 2>&1; ok '[ $? -eq 2 ]' refuses_archive_inside_osa_data
ok '[ ! -e "$osa/arch" ]' refusal_wrote_nothing
OSA_DATA="$osa" OSA_ARCHIVE="$arc" OSA_ARCHIVE_MIN_FREE_GB=99999 bash "$script" runs >/dev/null 2>&1
ok '[ $? -eq 1 ] && [ -e "$arc/replay/PAUSED_LOW_DISK" ] && [ ! -d "$arc/replay/sip_run_inputs" ]' low_disk_pauses

before="$(treehash "$osa")"
run runs --dry-run >"$base/dry.txt"; ok '[ $? -eq 0 ] && grep -q "would copy production 20261211_093000" "$base/dry.txt" && [ ! -d "$arc/replay/sip_run_inputs" ]' dry_run_writes_nothing
mkdir -p "$R/production/20261211_093000"; echo loop >"$R/production/20261211_093000/.done"   # an interim-loop folder
run runs >"$base/runs.txt"; ok '[ $? -eq 0 ]' runs_exit_0
ok '[ "$(cat "$R/production/20261211_093000/.done")" = loop ] && [ ! -e "$R/production/20261211_093000/inputs" ]' interim_folder_kept
ok '[ -f "$R/open_momentum/20261211_100000/.done" ] && (cd "$R/open_momentum/20261211_100000" && sha256sum --quiet -c SHA256SUMS)' core_stamp_copied_with_sums
ok '[ "$(cat "$R/open_momentum/20261211_100000/expected/sip_daytrade_top10_20261211_100000.csv")" = Ticker ]' expected_lists_copied
ok '[ ! -d "$R/control_1122" ]' unported_core_not_copied
ok '[ "$(jq -r .enabled "$repo/cores/ai_alt/core.json")" = false ] && [ "$(jq -r .osa_core "$repo/cores/ai_alt/core.json")" = ai_alt_trader ] && [ -f "$R/ai_alt_trader/20261211_100000/.done" ]' disabled_core_port_copied
ok '[ ! -d "$arc/replay/sip_run_inputs/20261215" ]' fresh_stamp_waits
ok '[ -f "$R/v2/20261211_100500/.done" ] && [ ! -e "$prod_root/var/osa_sip_run_cpp/driver/20261211_100500/.archived" ]' osa_stamp_not_marked_before_the_trim
ok '[ "$(stat -c %i "$R/open_momentum/20261211_100000/inputs/inputs.json")" = "$(stat -c %i "$R/v2/20261211_100500/inputs/inputs.json")" ]' identical_files_hardlinked
ok '[ ! -w "$R/open_momentum/20261211_100000/out/lists.json" ]' archived_read_only
ok '[ "$(treehash "$osa")" = "$before" ]' osa_data_unchanged
ok '[ -n "$(ls "$arc"/replay/2026/12/15/hold/tam/tam_plans.*.json.zst 2>/dev/null)" ] && [ "$(zstd -dc "$arc"/replay/2026/12/15/hold/tam/tam_plans.*.json.zst)" = "$(cat "$osa/screeners/tam/reports/tam_plans.json")" ]' hold_book_snapshot
run runs >"$base/runs2.txt"; ok '! grep -q copied "$base/runs2.txt" && ! grep -q "archived" "$base/runs2.txt"' second_run_copies_nothing
echo '{"active": {"B": {}}}' >"$osa/screeners/tam/reports/tam_plans.json"; sleep 1
run runs >/dev/null; ok '[ "$(ls "$arc"/replay/2026/12/15/hold/tam/tam_plans.*.json.zst | wc -l)" = 2 ]' hold_book_changed_new_snapshot

# trim
mkdir -p "$R/control_1122/20261211_100000" && echo x >"$R/control_1122/20261211_100000/.done"   # as the loop left it
run trim --dry-run >"$base/trim_dry.txt"
ok 'grep -q "would remove 20261211/production/20261211_094500" "$base/trim_dry.txt" && grep -q "would remove 20261211/control_1122/20261211_100000" "$base/trim_dry.txt" && [ -d "$R/production/20261211_094500" ]' trim_dry_run_lists_only
ok '! grep -q "would remove 20261211/production/20261211_094000" "$base/trim_dry.txt"' trim_dry_keeps_traded_from
ok 'grep -q "20261211 ai_alt_trader: 1 sets, keep 1, remove 0 (tier 1, ported by the disabled core ai_alt" "$base/trim_dry.txt" && ! grep -q "no osa_prod core ports ai_alt_trader" "$base/trim_dry.txt"' trim_dry_keeps_disabled_core_port
run trim >"$base/trim.txt"
ok '[ -e "$prod_root/var/osa_sip_run_cpp/driver/20261211_100500/.archived" ] && [ ! -e "$R/v2/20261211_100500/.archived" ]' osa_stamp_marked_after_the_trim
ok '[ "$(stamps production)" = "20261211_093000 20261211_093500 20261211_094000 20261211_100000 20261211_103000 20261211_155500 " ]' trim_tier1_keep_set
ok '[ -z "$(stamps control_1122)" ] && grep -q "trim removed sip_run_inputs/20261211/control_1122/20261211_100000" "$arc/replay/copy.log"' trim_unported_removed_logged
ok '[ "$(stamps ai_alt_trader)" = "20261211_100000 " ] && ! grep -q "trim removed sip_run_inputs/20261211/ai_alt_trader" "$arc/replay/copy.log"' trim_keeps_disabled_core_port
ok '[ "$(grep -c "trim removed" "$arc/replay/copy.log")" = 3 ] && [ -f "$R/.trimmed" ]' trim_logs_each_removal
ok '[ "$(cat "$arc/replay/2026/12/11/sip_run_inputs/production.decisions.txt")" = 094110 ]' trim_keeps_decision_times
mkdir -p "$arc/replay/sip_run_inputs/20261215/production/20261215_093000"
run trim --day 20261215 >"$base/trim2.txt"; ok 'grep -q "not closed" "$base/trim2.txt" && [ ! -e "$arc/replay/sip_run_inputs/20261215/.trimmed" ]' today_kept_whole

# pack
run runs >"$base/runs3.txt"; ok '! grep -q copied "$base/runs3.txt" && [ ! -e "$R/production/20261211_094500" ]' trimmed_day_takes_no_more_sets
run pack --day 20261215 >"$base/pack0.txt"; ok 'grep -q "not closed" "$base/pack0.txt"' open_day_not_packed
run pack >"$base/pack.txt"; ok '[ $? -eq 0 ] && [ -f "$arc/replay/2026/12/11/sip_run_inputs/production.t1.tar.zst" ] && [ ! -d "$R" ]' pack_closed_day_and_remove_unpacked
n="$(zstd -dc --long=27 "$arc/replay/2026/12/11/sip_run_inputs/production.t1.tar.zst" | tar -tf - | grep -c '/\.done$')"
ok '[ "$n" = 6 ] && grep -q "pack removed unpacked sip_run_inputs/20261211" "$arc/replay/copy.log"' pack_holds_kept_sets
ok 'grep -q "production.t1.tar.zst	.*files=.* tier=1" "$arc/replay/2026/12/11/MANIFEST.tsv"' pack_in_manifest

# A417: the unpacked day is back beside its pack (an interrupted run)
K="$arc/replay/2026/12/11/sip_run_inputs/production.t1.tar.zst"
unpack_day() { mkdir -p "$R" && for x in "$arc"/replay/2026/12/11/sip_run_inputs/*.t1.tar.zst; do zstd -dc --long=27 "$x" | tar -C "$R" -xpf -; done; echo "tier=1" >"$R/.trimmed"; }
ksum="$(sha256sum <"$K")"; lines="$(grep -c "production.t1.tar.zst" "$arc/replay/2026/12/11/MANIFEST.tsv")"
cleanset() { mkdir -p "$prod_root/etc"; echo "{\"schema\": \"run_cleanup/1\", \"remove_copied_runs\": $1, \"remove_checked_days\": $2}" >"$prod_root/etc/run_cleanup.json"; }
unpack_day; run pack --day 20261211 >"$base/pack2.txt" 2>&1
ok '[ $? -eq 0 ] && grep -q "stays unpacked beside its pack" "$base/pack2.txt" && [ -d "$R/production" ] && [ "$(sha256sum <"$K")" = "$ksum" ]' without_the_setting_the_day_stays
cleanset false true
run pack --day 20261211 >"$base/pack3.txt" 2>&1
ok '[ $? -eq 0 ] && grep -q "20261211/production is packed already" "$base/pack3.txt" && [ ! -d "$R" ] && [ "$(sha256sum <"$K")" = "$ksum" ]' pack_left_by_a_stopped_run_is_used
ok '[ "$(grep -c "production.t1.tar.zst" "$arc/replay/2026/12/11/MANIFEST.tsv")" = "$lines" ]' pack_used_again_has_one_manifest_line
unpack_day; mkdir -p "$base/bad/production" && echo x >"$base/bad/production/f"
rm -f "$K"; tar -C "$base/bad" -cf - production | zstd -q -o "$K"
run pack --day 20261211 >"$base/pack4.txt" 2>&1
ok '[ $? -eq 0 ] && [ ! -d "$R" ] && [ "$(zstd -dc --long=27 "$K" | tar -tf - | grep -c "/\.done$")" = 6 ] && [ "$(ls "$K".old_* | wc -l)" = 1 ]' wrong_pack_kept_aside_and_made_again
rm -f "$K".old_*

# A417: osa_prod's own runs in the old OSA's driver folder. 2026-12-12: 093000 is the old OSA's, the 24 from 100000 on are osa_prod's
marks() { (cd "$P" && ls -d */.archived 2>/dev/null | cut -d/ -f1 | tr '\n' ' '); }
owner() { echo "{\"schema\": \"feeds_owner/1\", \"owner\": \"$1\", \"note\": \"takeover 20261212_094000\"}" >"$prod_root/etc/feeds_owner.json"; }
rm -f "$prod_root/etc/run_cleanup.json"; owner osa
mk_stamp "$P/20261212_093000" own
for i in $(seq 10 33); do mk_stamp "$P/20261212_${i}0000" "osa_prod $i"; done
run runs >/dev/null 2>&1; run runs >/dev/null 2>&1
ok '[ -f "$arc/replay/sip_run_inputs/20261212/production/20261212_100000/.done" ] && [ -z "$(marks)" ]' no_setting_marks_nothing
echo '{"schema": "run_cleanup/1", "remove_copied_runs": "yes"}' >"$prod_root/etc/run_cleanup.json"
run runs >/dev/null 2>&1; ok '[ $? -eq 1 ] && [ -z "$(marks)" ]' bad_setting_marks_nothing
cleanset true false; owner old_osa
run runs >/dev/null 2>&1; ok '[ -z "$(marks)" ]' old_osas_runs_are_never_marked
owner osa; run runs --dry-run >/dev/null 2>&1; ok '[ -z "$(marks)" ]' marks_dry_run_writes_nothing
echo changed >"$P/20261212_110000/out/lists.json"; touch -d "$old" "$P/20261212_110000/out/lists.json"   # differs from its copy
C="$arc/replay/sip_run_inputs/20261212"; chmod -R u+w "$C/production/20261212_120000" && rm -rf -- "${C:?}/production/20261212_120000"
echo "tier=1" >"$C/.trimmed"                                                                             # its copy was thinned out
rm -f "$prod_root/etc/run_cleanup.json"; h="$(treehash "$base")"
run cleanup-list >"$TMPL" 2>&1
ok '[ "$(treehash "$base")" = "$h" ]' cleanup_list_writes_nothing
ok '[ "$(grep "^remove " "$TMPL" | grep -oE "driver/[0-9]{8}_[0-9]{6}" | cut -d/ -f2 | sort -u | tr "\n" " ")" = "20261212_100000 20261212_130000 20261212_140000 " ]' cleanup_list_names_what_would_go
ok 'grep -q "20261212_093000  (old_osa.s own)" "$TMPL" && grep -q "20261212_110000  (the copy differs)" "$TMPL" && grep -q "20261212_120000  (no unpacked copy" "$TMPL" && [ "$(grep -c "newest 20" "$TMPL")" = 20 ]' cleanup_list_says_why_kept
cleanset true false; run runs >/dev/null 2>&1; ok '[ -z "$(marks)" ]' copying_marks_nothing
rm -f "$C/.trimmed"; run runs >/dev/null 2>&1   # 120000 is copied again
echo again >"$P/20261212_130000/out/lists.json"   # changed after its copy
# A465: copy, trim, pack, removal in this order. One set per 30 minutes and the day's last stay; the others' source
# folders are the only copy left. What the gather removes is what has the mark: each of those is in the pack.
for t in 101000 102000; do mk_stamp "$P/20261212_$t" "osa_prod $t"; done
run runs >/dev/null 2>&1; ok '[ -f "$C/production/20261212_101000/.done" ] && [ -z "$(marks)" ]' copied_runs_wait_for_the_trim
cleanset false false; cp -a "$P" "$base/driver_kept"; cleanset true false
run trim --day 20261212 >/dev/null 2>&1; run pack --day 20261212 >"$base/pack5.txt" 2>&1
K5="$arc/replay/2026/12/12/sip_run_inputs/production.t1.tar.zst"
mkdir -p "$base/k5" && zstd -dc --long=27 "$K5" | tar -C "$base/k5" -xpf -
ok '[ -n "$(marks)" ] && [ ! -e "$C" ] && [ ! -d "$base/k5/production/20261212_101000" ]' trim_and_pack_done
ok '[ ! -e "$P/20261212_101000/.archived" ] && [ ! -e "$P/20261212_102000/.archived" ]' a_run_the_trim_dropped_is_never_marked
ok '[ ! -e "$P/20261212_110000/.archived" ] && [ ! -e "$P/20261212_130000/.archived" ] && [ ! -e "$P/20261212_093000/.archived" ]' changed_and_old_osas_runs_are_not_marked
run runs >/dev/null 2>&1
for s in $(marks); do rm -rf -- "${P:?}/$s"; done   # the gather's rule: a marked run may go
lost=""
for s in "$base"/driver_kept/20261212_*; do
  n="$(basename "$s")"
  diff -rq --exclude=.archived "$s" "$P/$n" >/dev/null 2>&1 && continue
  (cd "$s" && find . -type f ! -name .archived -print0 | xargs -0 sha256sum) | (cd "$base/k5/production/$n" 2>/dev/null && sha256sum --status --strict -c -) || lost="$lost $n"
done
ok '[ -z "$lost" ]' no_run_is_left_without_a_copy
chmod -R u+w "$base/k5" "$arc/replay/2026/12/12" && rm -rf -- "${base:?}/k5" "${base:?}/driver_kept" "${arc:?}/replay/2026/12/12"; mkdir -p "$C"
rm -rf -- "$P"/20261212_* "$prod_root/etc/run_cleanup.json"; chmod -R u+w "$C" && rm -rf -- "${C:?}"
rm -f "$P"/*/.archived "$prod_root/etc/feeds_owner.json"

# cap / tiers
echo '{"schema": "replay_retention/1", "cap_gb": 1, "bogus": 1}' >"$arc/replay/retention.json"
run cap >/dev/null 2>&1; ok '[ $? -eq 2 ]' retention_unknown_key_refused
echo '{"schema": "replay_retention/1", "cap_gb": 1}' >"$arc/replay/retention.json"
TODAY=2027-03-15 run cap --dry-run >"$base/cap_dry.txt"; ok 'grep -q "would repack .*production.t1.tar.zst" "$base/cap_dry.txt" && [ -f "$arc/replay/2026/12/11/sip_run_inputs/production.t1.tar.zst" ]' cap_dry_run
TODAY=2027-03-15 run cap >"$base/cap.txt"
t2="$arc/replay/2026/12/11/sip_run_inputs/production.t2.tar.zst"
ok '[ -f "$t2" ] && [ ! -e "${t2%.t2.tar.zst}.t1.tar.zst" ] && [ "$(zstd -dc --long=27 "$t2" | tar -tf - | grep "/\.done$" | cut -d/ -f2 | tr "\n" " ")" = "20261211_093500 20261211_094000 20261211_155500 " ]' tier2_repack
ok 'grep -q "within the cap" "$base/cap.txt" && [ ! -e "$arc/replay/CAP_HIT" ]' cap_not_hit

# news
run news >/dev/null; ok '[ $? -eq 0 ]' news_exit_0
D="$arc/replay/2026/12/11"
first="$(ls "$D"/news/store.*.jsonl.zst)"
ok '[ "$(zstd -dc "$first")" = "$(cat "$osa/db/news/store/2026-12-11/news.jsonl")" ]' news_store_copied
ok '[ -f "$D/calendar/calendar.jsonl" ] && [ ! -e "$arc/replay/2026/12/16" ]' calendar_up_to_today
ok '[ "$(zstd -dc "$D"/news/hot_events.*.jsonl.zst | wc -l)" = 2 ] && [ "$(zstd -dc "$arc"/replay/2026/12/12/news/hot_events.*.jsonl.zst | wc -l)" = 1 ]' events_split_by_event_day
run news >"$base/news2.txt"; ok '! grep -q archived "$base/news2.txt"' news_second_run_writes_nothing
fsha="$(sha256sum <"$first")"
echo '{"id":"b","api":"email","time":"2026-12-11T15:00:00Z","fetched":"2026-12-11T15:00:09Z"}' >>"$osa/db/news/store/2026-12-11/news.jsonl"
sleep 1
run news >/dev/null
ok '[ "$(ls "$D"/news/store.*.jsonl.zst | wc -l)" = 2 ] && [ "$(sha256sum <"$first")" = "$fsha" ]' grown_source_new_copy_old_unchanged

mkdir -p "$base/ooa_data/feed/options/activity/2026-12-11" && echo '{"lean":1}' >"$base/ooa_data/feed/options/activity/2026-12-11/AAA.json"
run bars >/dev/null; ok '[ -n "$(ls "$D"/bars/bars1m.*.tar.zst 2>/dev/null)" ] && [ ! -e "$arc/replay/2026/12/15/bars" ]' bars_closed_days_only
ok '[ "$(zstd -dc "$D"/bars/activity.*.tar.zst | tar -xOf - 2026-12-11/AAA.json)" = "{\"lean\":1}" ]' options_lean_day
mkdir -p "$prod_root/cores/private_rules/2026-12-11" "$prod_root/cores/ai_trader/memory/notes" && echo '{"t":1}' >"$prod_root/cores/private_rules/2026-12-11/inputs.jsonl" && echo old OSA >"$prod_root/cores/ai_trader/memory/notes/2026-12-11_1.md"
run ledgers >/dev/null; L="$(ls "$D"/ledgers/production.*.tar.zst 2>/dev/null)"
ok '[ -n "$L" ] && [ "$(zstd -dc "$L" | tar -xOf - trading/webull/paper/2026-12-11.jsonl)" = "$(cat "$osa/trading/webull/paper/2026-12-11.jsonl")" ]' ledgers_closed_day
ok '[ "$(zstd -dc "$D"/v2_days/private_rules.*.tar.zst | tar -xOf - 2026-12-11/inputs.jsonl)" = "{\"t\":1}" ] && [ -n "$(ls "$arc"/replay/2026/12/15/v2_memory/ai_trader.*.tar.zst)" ]' v2_days_and_memory
ok 'awk -F"\t" "NF != 7 {b = 1} END {exit b}" "$D/MANIFEST.tsv"' manifest_seven_columns
# A217: one run at a time (replay/.lock). `runs` (every 5 minutes) gives up at once; nightly waits (default 600 s)
# for a pass that holds the lock, then goes on; --wait-lock N bounds the wait, then refuses (exit 2)
# the holder keeps the lock until it is told, so a loaded machine cannot change the order of events (A287)
hold_lock() {
  rm -f "$base/lk_held" "$base/lk_free"
  ( flock 8; : >"$base/lk_held"; for _ in $(seq 1 1200); do [ -e "$base/lk_free" ] && break; sleep 0.1; done ) 8>"$arc/replay/.lock" &
  for _ in $(seq 1 600); do [ -e "$base/lk_held" ] && break; sleep 0.1; done
}
free_lock() { : >"$base/lk_free"; wait; }
# 12/24 13:10: the every-5-minute `runs` pass that finds the lock held is a quiet skip (exit 0, one line), not a
# failed job; a hand `news` run with no wait still refuses (exit 2)
hold_lock; run runs >"$base/lk1.txt" 2>&1; ok '[ $? -eq 0 ] && grep -q "runs: skipped, another archive run holds" "$base/lk1.txt" && [ "$(wc -l <"$base/lk1.txt")" -eq 1 ]' lock_runs_skips_quietly
run news --wait-lock 0 >"$base/lk1b.txt" 2>&1; ok '[ $? -eq 2 ] && grep -q "another archive run holds" "$base/lk1b.txt"' lock_other_gives_up_at_once
free_lock
hold_lock; run news --wait-lock 1 >"$base/lk2.txt" 2>&1; ok '[ $? -eq 2 ] && grep -q "still holds .* after 1 s" "$base/lk2.txt"' lock_bounded_wait_refuses
free_lock
hold_lock
( for _ in $(seq 1 1100); do grep -qs "waiting up to 600 s" "$base/lk3.txt" && break; sleep 0.1; done; : >"$base/lk_free" ) &   # let go once it waits
run nightly >"$base/lk3.txt" 2>&1; rc=$?
ok '[ $rc -ne 2 ] && grep -q "waiting up to 600 s" "$base/lk3.txt" && grep -q "^nightly: \|^news: \|^bars: " "$base/lk3.txt"' lock_nightly_waits_then_runs
wait
run news --wait-lock x >/dev/null 2>&1; ok '[ $? -eq 2 ]' lock_wait_bad_value_refused
ok '[ "$(treehash "$osa")" != "$before" ] || true' end
echo "failures: $fails"
[ $fails -eq 0 ]
