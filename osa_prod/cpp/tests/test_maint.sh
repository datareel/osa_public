#!/bin/bash
# SPDX-License-Identifier: GPL-3.0-or-later
# CTest maint_script: automate/osa_maint.sh on a scratch $OSA_PROD_DATA with "today" fixed at 2026-12-14.
# Hand-worked expectations:
#   archive --days 30: cutoff 2026-11-14; day folders 2026-10-01 and 2026-11-13 move, 2026-11-14 and 2026-12-11 stay
#   purge --days 180 : cutoff 2026-06-17; archive/cores/a/2026-06-01 is listed, deleted only with --purge;
#                      archive/cores/a/2026-10-01 (just archived) stays
#   rotate           : logs/osa_manager.log and logs/jobs/fit.log -> logs/old/...log.2026-12-14.gz, emptied in
#                      place; the empty log is left alone; a second rotate the same day gets the .2 suffix
#   never outside the root: a link in cores/ pointing outside is neither followed nor moved; refusals exit 2
repo="${1:?usage: test_maint.sh REPO}"
script="$repo/osa_prod/automate/osa_maint.sh"
base="$(mktemp -d "${TMPDIR:-/tmp}/osa_maint_XXXXXX")" || exit 2
trap 'rm -rf -- "$base"' EXIT
root="$base/prod_data"
outside="$base/outside"
mkdir -p "$root"/cores/a/{2026-10-01,2026-11-13,2026-11-14,2026-12-11,var} "$root"/logs/jobs "$outside/2026-01-01"
echo x >"$root/cores/a/2026-10-01/journal.jsonl"
echo keep >"$outside/2026-01-01/keep.txt"
ln -s "$outside/2026-01-01" "$root/cores/a/2026-01-01"   # a link: must not be followed or moved
mkdir -p "$root/archive/cores/a/2026-06-01" && echo old >"$root/archive/cores/a/2026-06-01/journal.jsonl"
echo "manager line" >"$root/logs/osa_manager.log"
echo "fit failed" >"$root/logs/jobs/fit.log"
: >"$root/logs/jobs/empty.log"

fails=0
ok() { if eval "$1"; then echo "PASS $2"; else echo "FAIL $2"; fails=$((fails + 1)); fi; }
run() { OSA_PROD_DATA="$root" OSA_MAINT_TODAY=2026-12-14 bash "$script" "$@"; }

# refusals: no root, a relative root, /, an osa_data folder, an unknown word -> exit 2, nothing changed
OSA_PROD_DATA= bash "$script" archive >/dev/null 2>&1; ok '[ $? -eq 2 ]' refuses_without_root
OSA_PROD_DATA=relative bash "$script" archive >/dev/null 2>&1; ok '[ $? -eq 2 ]' refuses_relative_root
OSA_PROD_DATA=/ bash "$script" archive >/dev/null 2>&1; ok '[ $? -eq 2 ]' refuses_slash
mkdir -p "$base/osa_data"
OSA_PROD_DATA="$base/osa_data" bash "$script" archive >/dev/null 2>&1; ok '[ $? -eq 2 ]' refuses_osa_data
run archive --bogus >/dev/null 2>&1; ok '[ $? -eq 2 ]' refuses_unknown_word

# rotate
run rotate >/dev/null; ok '[ $? -eq 0 ]' rotate_exit_0
ok '[ "$(gzip -dc "$root/logs/old/osa_manager.log.2026-12-14.gz")" = "manager line" ]' rotate_keeps_text
ok '[ -f "$root/logs/old/jobs/fit.log.2026-12-14.gz" ]' rotate_job_log
ok '[ -f "$root/logs/osa_manager.log" ] && [ ! -s "$root/logs/osa_manager.log" ]' rotate_empties_in_place
ok '[ ! -e "$root/logs/old/jobs/empty.log.2026-12-14.gz" ]' rotate_skips_empty
echo "second" >"$root/logs/osa_manager.log"
run rotate >/dev/null
ok '[ "$(gzip -dc "$root/logs/old/osa_manager.log.2026-12-14.2.gz")" = "second" ]' rotate_twice_same_day

# A447: a line written while gzip runs is kept. This gzip adds a line to the log after it has packed its input
mkdir -p "$base/bin"
printf '%s\n' '#!/bin/bash' "$(command -v gzip) \"\$@\"; rc=\$?" \
  "[ \"\$1\" = -c ] && [ ! -e '$base/late_done' ] && { : >'$base/late_done'; echo late >>'$root/logs/late.log'; }" 'exit $rc' >"$base/bin/gzip"
chmod +x "$base/bin/gzip"
echo early >"$root/logs/late.log"
PATH="$base/bin:$PATH" run rotate >/dev/null; ok '[ $? -eq 0 ] && [ -e "$base/late_done" ]' rotate_while_a_line_is_written
ok '[ "$(gzip -dc "$root/logs/old/late.log.2026-12-14.gz"; cat "$root/logs/late.log")" = "$(printf "early\nlate")" ]' a447_rotate_keeps_a_line_written_meanwhile

# archive: a dry run changes nothing; then cutoff 2026-11-14
run archive --dry-run >/dev/null
ok '[ -d "$root/cores/a/2026-10-01" ]' archive_dry_run_changes_nothing
run archive >/dev/null; ok '[ $? -eq 0 ]' archive_exit_0
ok '[ -f "$root/archive/cores/a/2026-10-01/journal.jsonl" ] && [ ! -e "$root/cores/a/2026-10-01" ]' archive_moves_old_day
ok '[ -d "$root/archive/cores/a/2026-11-13" ]' archive_moves_day_before_cutoff
ok '[ -d "$root/cores/a/2026-11-14" ] && [ -d "$root/cores/a/2026-12-11" ] && [ -d "$root/cores/a/var" ]' archive_keeps_recent
ok '[ -L "$root/cores/a/2026-01-01" ] && [ -f "$outside/2026-01-01/keep.txt" ]' archive_never_follows_links
ok '[ -f "$root/logs/old/osa_manager.log.2026-12-14.gz" ]' archive_keeps_todays_logs
# an old rotated log (2026-11-01) goes to archive/logs
echo z | gzip >"$root/logs/old/jobs/fit.log.2026-11-01.gz"
run archive >/dev/null
ok '[ -f "$root/archive/logs/jobs/fit.log.2026-11-01.gz" ]' archive_moves_old_logs

# purge: lists without --purge, deletes with it; only what is older than 180 days
out="$(run purge)"
ok '[[ "$out" == *"would delete archive/cores/a/2026-06-01"* ]] && [ -d "$root/archive/cores/a/2026-06-01" ]' purge_lists_only
run purge --purge >/dev/null; ok '[ $? -eq 0 ]' purge_exit_0
ok '[ ! -e "$root/archive/cores/a/2026-06-01" ]' purge_deletes_with_flag
ok '[ -d "$root/archive/cores/a/2026-10-01" ] && [ -f "$root/archive/logs/jobs/fit.log.2026-11-01.gz" ]' purge_keeps_younger
ok '[ -f "$outside/2026-01-01/keep.txt" ]' nothing_outside_touched

# backup: the settings (A426), once a day, no key file
mkdir -p "$root/etc/core_presets"; echo '{"j":1}' >"$root/etc/jobs.json"; echo K=1 >"$root/etc/upload.env"
echo '{"p":1}' >"$root/etc/core_presets/p.json"; echo '{"c":1}' >"$root/cores/a/core.json"; echo '{}' >"$root/cores/registry.json"
run backup --dry-run >/dev/null; ok '[ ! -e "$root/backup/settings" ]' settings_dry_run
run backup >/dev/null; ok '[ $? -eq 0 ]' settings_exit_0
list="$(tar -tzf "$root/backup/settings/2026-12-14.tgz" | sort | tr '\n' ' ')"
ok '[ "$list" = "cores/a/core.json cores/registry.json etc/core_presets/p.json etc/jobs.json " ]' settings_files
echo '{"j":2}' >"$root/etc/jobs.json"; run backup >/dev/null
ok '[ "$(tar -xzOf "$root/backup/settings/2026-12-14.tgz" etc/jobs.json)" = "{\"j\":1}" ]' settings_first_of_the_day_kept

echo "maint: $fails failed"
[ $fails -eq 0 ]
