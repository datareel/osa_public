#!/bin/bash
# SPDX-License-Identifier: GPL-3.0-or-later
# CTest memory_cli: `osa memory migrate|export|use|status|check|repair|backup` on a scratch $OSA_PROD_DATA (a copy of a
# JSONL store; never a live data root), and the maintenance script's nightly memory backup.
#   migrate twice: the second adds nothing (idempotent by record id)
#   export of the OODB equals the export of the JSONL store (the same lines, in the same order)
#   use oodb: store.json says oodb; status shows it; check ok; repair --dry-run changes nothing
#   backup: a dated copy under backup/memory/<day>/; retention 30 days + month-end copies (A30) lists, deletes only
#   with --purge; osa memory backup --prune across a month boundary
#   osa ai memory seed (A29): a scratch the old OSA root only; dry run, the version, newest lessons first, read only;
#   a second seed is refused without --again (D48: once, at the takeover)
repo="${1:?usage: test_memory_cli.sh REPO OSA}"
osa_bin="${2:?usage: test_memory_cli.sh REPO OSA}"
base="$(mktemp -d "${TMPDIR:-/tmp}/osa_memcli_XXXXXX")" || exit 2
trap 'rm -rf -- "$base"' EXIT
root="$base/prod_data"
mkdir -p "$root/memory"
fails=0
ok() { if eval "$1"; then echo "PASS $2"; else echo "FAIL $2"; fails=$((fails + 1)); fi; }
run() { OSA_PROD_DATA="$root" "$osa_bin" "$@"; }

for i in $(seq 1 15); do
  printf '{"core":"c%d","model":"sip_rules","day":"2026-12-%02d","symbol":"S%d","setup":"unknown","entry_bucket":"open","price_band":"5_10","gap_bucket":"unknown","rvol_bucket":"unknown","news":"no","regime":"unknown","entered":%d,"closed":%d,"hold_min":5,"r_mult":%s,"pnl":%s,"source":"osa"}\n' \
    $((i % 3)) $((i % 9 + 1)) "$i" $((1765000000 + i * 100)) $((1765000300 + i * 100)) "0.$i" "-$i.5" >>"$root/memory/trades.jsonl"
done
echo '{"core":"c1","model":"sip_rules","day":"2026-12-02"' >>"$root/memory/trades.jsonl"   # a torn last line: skipped
cp "$root/memory/trades.jsonl" "$base/trades.before"

run memory migrate >"$base/m1.json"; ok '[ $? -eq 0 ]' migrate_exit_0
ok 'grep -q "\"added\": 15" "$base/m1.json"' migrate_adds_15
run memory migrate >"$base/m2.json"; ok '[ $? -eq 0 ]' migrate_again_exit_0
ok 'grep -q "\"added\": 0" "$base/m2.json" && grep -q "\"already_stored\": 15" "$base/m2.json"' migrate_is_idempotent
ok 'cmp -s "$root/memory/trades.jsonl" "$base/trades.before"' migrate_leaves_the_jsonl_alone
ok '[ ! -e "$root/memory/store.json" ]' migrate_does_not_switch

run memory export --backend jsonl --out "$base/jsonl.txt" 2>/dev/null; ok '[ $? -eq 0 ]' export_jsonl
run memory export --backend oodb --out "$base/oodb.txt" 2>/dev/null; ok '[ $? -eq 0 ]' export_oodb
ok '[ "$(wc -l <"$base/oodb.txt")" -eq 15 ]' export_has_15_lines
ok 'cmp -s "$base/jsonl.txt" "$base/oodb.txt"' export_round_trip_equals_the_jsonl_store

run memory status >"$base/s0.json"; ok 'grep -q "\"backend\": \"jsonl\"" "$base/s0.json"' default_backend_is_jsonl
run memory use oodb >/dev/null; ok '[ $? -eq 0 ]' use_oodb
ok 'grep -q "\"backend\": \"oodb\"" "$root/memory/store.json"' store_json_says_oodb
run memory status >"$base/s1.json"
ok 'grep -q "\"backend\": \"oodb\"" "$base/s1.json" && grep -q "\"records\": 15" "$base/s1.json"' status_shows_oodb
run memory export >"$base/default.txt"; ok 'cmp -s "$base/default.txt" "$base/oodb.txt"' export_follows_the_backend
run memory check >/dev/null; ok '[ $? -eq 0 ]' check_ok
run memory repair --dry-run >"$base/r.txt"; ok '[ $? -eq 0 ] && grep -q "dry run" "$base/r.txt"' repair_dry_run
ok '[ ! -d "$root/memory/trades.oodb/old" ]' dry_run_moves_nothing
run memory use bogus >/dev/null 2>&1; ok '[ $? -eq 64 ]' use_refuses_unknown_backend
echo '{"backend":"oodb","extra":1}' >"$base/bad_store.json"
cp "$root/memory/store.json" "$base/good_store.json"; cp "$base/bad_store.json" "$root/memory/store.json"
run memory status >"$base/s2.json"; ok 'grep -q "\"store_json_ok\": false" "$base/s2.json" && grep -q "\"backend\": \"jsonl\"" "$base/s2.json"' bad_store_json_keeps_jsonl
cp "$base/good_store.json" "$root/memory/store.json"

# a data root with no JSONL store yet: migrate makes an empty database, then use oodb works
mkdir -p "$base/empty"
OSA_PROD_DATA="$base/empty" "$osa_bin" memory migrate >/dev/null 2>&1; ok '[ $? -eq 0 ] && [ -f "$base/empty/memory/trades.oodb/records.gxd" ]' migrate_without_jsonl_makes_an_empty_db
OSA_PROD_DATA="$base/empty" "$osa_bin" memory use oodb >/dev/null; ok '[ $? -eq 0 ]' use_oodb_on_an_empty_db
OSA_PROD_DATA="$base/empty" "$osa_bin" memory check >/dev/null; ok '[ $? -eq 0 ]' empty_db_checks_ok

# the nightly backup step of the maintenance script (inside the root; dated; retention A30; deletes only with --purge)
maint() { OSA_PROD_DATA="$root" OSA_MAINT_TODAY="$1" OSA_PROGRAM="$osa_bin" bash "$repo/osa_prod/automate/osa_maint.sh" backup "${@:2}"; }
maint 2026-12-10 --days 1 >/dev/null; ok '[ $? -eq 0 ]' backup_exit_0
ok '[ -f "$root/backup/memory/2026-12-10/trades.oodb/records.gxd" ] && [ -f "$root/backup/memory/2026-12-10/trades.jsonl" ]' backup_copies_both_stores
OSA_PROD_DATA="$root" "$osa_bin" memory check --db "$root/backup/memory/2026-12-10/trades.oodb" >/dev/null; ok '[ $? -eq 0 ]' backup_copy_checks_ok
maint 2026-12-10 --days 1 >"$base/b2.txt" 2>&1; ok '[ $? -eq 0 ] && grep -q "already" "$base/b2.txt"' backup_same_day_is_kept
maint 2026-12-11 --days 1 >/dev/null
maint 2026-12-12 --days 1 >"$base/b3.txt"
ok 'grep -q "would delete 2026-12-10" "$base/b3.txt" && [ -d "$root/backup/memory/2026-12-10" ]' retention_lists_without_purge
maint 2026-12-12 --days 1 --dry-run --purge >"$base/b3d.txt"
ok 'grep -q "would delete 2026-12-10" "$base/b3d.txt" && [ -d "$root/backup/memory/2026-12-10" ]' retention_dry_run_deletes_nothing
maint 2026-12-12 --days 1 --purge >"$base/b4.txt"
ok '[ ! -d "$root/backup/memory/2026-12-10" ] && [ -d "$root/backup/memory/2026-12-11" ] && [ -d "$root/backup/memory/2026-12-12" ]' retention_purge_keeps_the_recent_days
maint 2026-12-12 --keep 2 >/dev/null 2>&1; ok '[ $? -eq 2 ]' backup_keep_by_count_is_gone
# osa memory backup --prune across a month boundary: 30 days + each month's last backup; links and other names
# are never touched
bk="$base/prune/backup/memory"
for d in 2026-10-15 2026-10-31 2026-11-01 2026-11-13 2026-11-14 2026-11-30 2026-12-01 2026-12-14 promote-20261201; do mkdir -p "$bk/$d"; done
mkdir -p "$base/elsewhere/2026-09-30" && ln -s "$base/elsewhere/2026-09-30" "$bk/2026-09-30"
prune() { OSA_PROD_DATA="$base/prune" "$osa_bin" memory backup --prune --today 2026-12-14 "$@"; }
prune >"$base/p1.txt"; ok '[ $? -eq 0 ] && [ "$(grep -c "^would delete" "$base/p1.txt")" -eq 3 ]' prune_lists_three
ok 'grep -q "^keep 2026-10-31 (month-end" "$base/p1.txt" && grep -q "^keep 2026-11-14 (within 30 days)" "$base/p1.txt" && grep -q "^would delete 2026-11-13" "$base/p1.txt" && grep -q "^would delete 2026-11-01" "$base/p1.txt"' prune_month_end_and_30_days
prune --purge >"$base/p2.txt"; ok '[ $? -eq 0 ] && [ ! -e "$bk/2026-11-01" ] && [ ! -e "$bk/2026-11-13" ] && [ ! -e "$bk/2026-10-15" ]' prune_purge_deletes
ok '[ -d "$bk/2026-10-31" ] && [ -d "$bk/2026-11-14" ] && [ -d "$bk/2026-11-30" ] && [ -d "$bk/2026-12-01" ] && [ -d "$bk/promote-20261201" ] && [ -L "$bk/2026-09-30" ] && [ -d "$base/elsewhere/2026-09-30" ]' prune_keeps_the_rest
OSA_PROD_DATA="$base/prune" "$osa_bin" memory backup --prune --today 2027-01-31 >"$base/p3.txt"
ok 'grep -q "^keep 2026-12-14 (month-end" "$base/p3.txt" && grep -q "^keep 2026-11-30 (month-end" "$base/p3.txt" && grep -q "^would delete 2026-12-01" "$base/p3.txt"' prune_next_month_end

# osa ai memory seed (A29): the playbook and the lessons of the core's osa_core from a scratch the old OSA root
osa="$base/osa_data"
ag="$osa/cores/ai_trader/agent"
mkdir -p "$ag" "$osa/var/osa_agent_learning"
printf 'MISSION: a test playbook\n' >"$ag/playbook.md"
{
  printf '{"time":"2026-12-09T10:00:00","core":"ai_trader","point":"trade_plan","kind":"lesson","ticker":null,"text":"no ticker here"}\n'
  printf '{"time":"2026-12-10T10:00:00","core":"ai_trader","point":"trade_plan","kind":"lesson","ticker":"AAA","text":"lesson one"}\n'
  printf '{"time":"2026-12-11T10:00:00","core":"other_core","point":"trade_plan","kind":"lesson","ticker":"BBB","text":"not mine"}\n'
  printf '{"time":"2026-12-12T10:00:00","core":"ai_trader","point":"trade_plan","kind":"news","ticker":"CCC","text":"a news note"}\n'
  printf '{"time":"2026-12-13T10:00:00","core":"ai_trader","point":"trade_plan","kind":"lesson","ticker":"DDD","text":"lesson two"}\n'
  printf '{"time":"2026-12-13T11:00:00","core":"ai_trader","point":"trade_plan","kind":"lesson","ticker":"EEE","text":"lesson two"}\n'
} >"$osa/var/osa_agent_learning/lessons.jsonl"
osa_sum() { (cd "$osa" && find . -exec stat -c '%n %s %Y' {} + | sort; find . -type f -exec sha256sum {} + | sort); }
before="$(osa_sum)"
# the shipped ai_trader names no the old OSA core: a scratch copy in the data root (read first) names ai_trader
mkdir -p "$root/cores/ai_trader"
python3 -c 'import json,sys; j=json.load(open(sys.argv[1])); j["osa_core"]="ai_trader"; json.dump(j,open(sys.argv[2],"w"),indent=1)' \
  "$repo/cores/ai_trader/core.json" "$root/cores/ai_trader/core.json"
seed() { OSA_PROD_DATA="$root" OSA_DATA="$osa" "$osa_bin" ai memory seed "$@"; }
mem="$root/cores/ai_trader/memory"
seed ai_trader --dry-run >"$base/s1.txt"; ok '[ $? -eq 0 ] && grep -q "dry run: nothing written" "$base/s1.txt" && [ ! -e "$mem" ]' seed_dry_run_writes_nothing
ok 'grep -q "lessons 3 of 4" "$base/s1.txt" && grep -q "^import  .*playbook.md" "$base/s1.txt"' seed_lists_what_it_imports
seed ai_trader >"$base/s2.txt"; ok '[ $? -eq 0 ] && grep -q "saved version 20[0-9-]*_1 " "$base/s2.txt"' seed_saves_a_version
ok 'grep -q "\"source\":\"old_osa seed\"" "$mem/versions.jsonl"' seed_version_source
ok 'grep -q "MISSION: a test playbook" "$mem/notes.md" && grep -q "EEE: lesson two" "$mem/notes.md" && grep -q "AAA: lesson one" "$mem/notes.md" && grep -q "^- 2026-12-09: no ticker here" "$mem/notes.md"' seed_notes_have_playbook_and_lessons
ok '! grep -q "not mine" "$mem/notes.md" && ! grep -q "a news note" "$mem/notes.md" && ! grep -q "DDD" "$mem/notes.md"' seed_only_the_cores_lessons_once
ok '[ "$(grep -n "lesson two" "$mem/notes.md" | cut -d: -f1)" -lt "$(grep -n "lesson one" "$mem/notes.md" | cut -d: -f1)" ]' seed_newest_lessons_first
seed ai_trader >"$base/s3.txt" 2>"$base/s3e.txt"; ok '[ $? -eq 1 ] && grep -q "seeded already" "$base/s3e.txt" && grep -q -- "--again" "$base/s3e.txt" && [ "$(wc -l <"$mem/versions.jsonl")" -eq 1 ]' seed_twice_refused_without_again
seed ai_trader --dry-run >/dev/null 2>&1; ok '[ $? -eq 1 ]' seed_dry_run_twice_refused_too
seed ai_trader --again >"$base/s3b.txt"; ok '[ $? -eq 0 ] && grep -q "unchanged" "$base/s3b.txt" && [ "$(wc -l <"$mem/versions.jsonl")" -eq 1 ]' seed_again_adds_nothing_when_unchanged
seed ai_trader --from "$base/no_such_root" --dry-run --again >"$base/s4.txt"; ok '[ $? -eq 1 ] && grep -q "nothing to import" "$base/s4.txt"' seed_from_an_empty_root
seed public --dry-run >/dev/null 2>&1; ok '[ $? -eq 1 ]' seed_refuses_a_rules_core
ok '[ "$(osa_sum)" = "$before" ]' seed_never_changes_the_old_osa_root

echo "$fails failed"
[ $fails -eq 0 ]
