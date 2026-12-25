#!/bin/bash
# SPDX-License-Identifier: GPL-3.0-or-later
# CTest memory_repl_cli: `osa memory repl` between two scratch data roots standing for the primary and the backup
# node. The far side is reached through a local command (env OSA_PROD_DATA=<backup> osa memory repl), the same way
# the configured transport runs osa on the backup node; nothing touches a network.
repo="${1:?usage: test_memory_repl_cli.sh REPO OSA}"
osa_bin="${2:?usage: test_memory_repl_cli.sh REPO OSA}"
base="$(mktemp -d "${TMPDIR:-/tmp}/osa_replcli_XXXXXX")" || exit 2
trap 'rm -rf -- "$base"' EXIT
P="$base/primary" B="$base/backup"
mkdir -p "$P/memory" "$B"
fails=0
ok() { if eval "$1"; then echo "PASS $2"; else echo "FAIL $2"; fails=$((fails + 1)); fi; }
line() { printf '{"core":"c","model":"sip_rules","day":"2026-12-%02d","symbol":"S%d","setup":"unknown","entry_bucket":"open","price_band":"5_10","gap_bucket":"unknown","rvol_bucket":"unknown","news":"no","regime":"unknown","entered":%d,"closed":%d,"hold_min":5,"r_mult":0.5,"pnl":1.5,"source":"osa"}\n' $(($1 % 9 + 1)) "$1" $((1765000000 + $1)) $((1765000300 + $1)); }
for i in $(seq 1 30); do line "$i" >>"$P/memory/trades.jsonl"; done
OSA_PROD_DATA="$P" "$osa_bin" memory migrate >/dev/null
far="env OSA_PROD_DATA=$B $osa_bin memory repl"
prim() { OSA_PROD_DATA="$P" "$osa_bin" memory repl "$@"; }
back() { OSA_PROD_DATA="$B" "$osa_bin" memory repl "$@"; }

# not set up / disabled: nothing is sent (exit 2)
prim send >/dev/null 2>&1; ok '[ $? -eq 2 ]' send_without_config_does_nothing
mkdir -p "$P/etc"
sed -e "s|\"enabled\": true|\"enabled\": false|" "$repo/etc/replication.example.json" >"$P/etc/replication.json"
prim send >"$base/d.txt" 2>&1; ok '[ $? -eq 2 ] && grep -q "enabled false" "$base/d.txt"' send_disabled_config_does_nothing
ok '[ ! -d "$B/memory" ]' nothing_reached_the_backup

prim send --to-cmd "$far" >"$base/s1.txt"; ok '[ $? -eq 0 ] && grep -q "sent 30" "$base/s1.txt"' send_30
ok 'grep -q "\"role\":\"backup\"" <(back status --db trades)' backup_role
ok 'grep -q "\"ok\": true" "$P/var/repl/trades.json"' send_status_file
prim check --to-cmd "$far" >"$base/c1.txt"; ok '[ $? -eq 0 ] && grep -q "^OK" "$base/c1.txt"' check_ok
back check --to-cmd "env OSA_PROD_DATA=$P $osa_bin memory repl" >"$base/c1b.txt"; ok '[ $? -eq 0 ]' check_from_the_backup_side
OSA_PROD_DATA="$B" "$osa_bin" memory export --backend oodb >"$base/b.txt"
OSA_PROD_DATA="$P" "$osa_bin" memory export --backend oodb >"$base/p.txt"
ok 'cmp -s "$base/p.txt" "$base/b.txt"' backup_export_equals_primary

for i in 31 32 33; do line "$i" >>"$P/memory/trades.jsonl"; done
OSA_PROD_DATA="$P" "$osa_bin" memory migrate >/dev/null
prim check --to-cmd "$far" >"$base/c2.txt"; ok '[ $? -eq 1 ] && grep -q "3 records behind" "$base/c2.txt"' check_warns_when_behind
prim check --to-cmd "$far" --max-lag 2 >/dev/null; ok '[ $? -eq 2 ]' check_fails_past_max_lag
prim send --to-cmd "$far" >"$base/s2.txt"; ok '[ $? -eq 0 ] && grep -q "sent 3 (backup 30 -> 33" "$base/s2.txt"' send_resumes_at_the_backup
prim check --to-cmd "$far" >/dev/null; ok '[ $? -eq 0 ]' check_ok_again

# a refused write on the backup (read-only), and the backup taking no batch for a primary database
OSA_PROD_DATA="$B" "$osa_bin" memory migrate --from "$P/memory/trades.jsonl" >"$base/w.txt" 2>&1; ok '[ $? -ne 0 ] && grep -q "read-only" "$base/w.txt"' backup_refuses_local_writes

# the far side unreachable: a failure (the job's failure streak raises the alert)
prim send --to-cmd "/no/such/osa memory repl" >/dev/null 2>&1; ok '[ $? -eq 1 ]' unreachable_backup_fails
ok 'grep -q "\"ok\": false" "$P/var/repl/trades.json"' unreachable_status_file

# promote on the backup: dry run, then backup first and primary
back promote >"$base/pr0.txt"; ok 'grep -q "DRY RUN" "$base/pr0.txt" && grep -q "^WOULD trades" "$base/pr0.txt"' promote_dry_run
ok 'grep -q "\"role\":\"backup\"" <(back status --db trades)' dry_run_changes_nothing
back promote --apply >"$base/pr1.txt"; ok '[ $? -eq 0 ] && grep -q "^DONE trades" "$base/pr1.txt"' promote_apply
ok 'ls -d "$B"/backup/memory/promote-*/trades.oodb >/dev/null 2>&1' promote_backed_up_first
ok 'grep -q "\"role\":\"primary\"" <(back status --db trades)' promoted_to_primary
prim send --to-cmd "$far" >"$base/s3.txt"; ok '[ $? -eq 1 ] && grep -q "two primaries" "$base/s3.txt"' old_primary_cannot_send
prim check --to-cmd "$far" >/dev/null; ok '[ $? -eq 2 ]' check_fails_with_two_primaries

# the AI cores' memory databases (A60): the example lists them; ai_trader's files memory (one version) and the two
# empty hold AI memories go on the OODB, so every send of the example config has a database to send
m="$P/cores/ai_trader/memory"
mkdir -p "$m/notes" "$m/setups"
printf '# lessons\n- one\n' >"$m/notes/2026-12-14_1.md"
cp "$m/notes/2026-12-14_1.md" "$m/notes.md"
printf 'null\n' >"$m/setups/2026-12-14_1.json"
echo '{"id":"2026-12-14_1","day":"2026-12-14","source":"manual","saved":"2026-12-14T17:00:00","notes_bytes":16,"setups_bytes":0,"note":""}' >"$m/versions.jsonl"
echo '{"version":"2026-12-14_1"}' >"$m/current.json"
show0="$(OSA_PROD_DATA="$P" "$osa_bin" ai memory show ai_trader 2>/dev/null)"
for c in ai_trader tam_ai fam_ai; do
  OSA_PROD_DATA="$P" "$osa_bin" memory ai-migrate "$c" --to oodb --stamp t1 >"$base/am_$c.txt"; ok '[ $? -eq 0 ]' "ai_migrate_$c"
done
ok 'grep -q "\"versions\": 1" "$base/am_ai_trader.txt"' ai_migrate_copied_the_version
ok '[ "$(OSA_PROD_DATA="$P" "$osa_bin" ai memory show ai_trader 2>/dev/null)" = "$show0" ]' ai_memory_show_same_after_migrate
ok '[ -f "$P/backup/memory/ai-ai_trader-files-t1/notes/2026-12-14_1.md" ]' ai_migrate_kept_the_files
OSA_PROD_DATA="$P" "$osa_bin" memory ai-migrate ai_trader --to oodb >/dev/null 2>&1; ok '[ $? -eq 1 ]' ai_migrate_twice_refused
# the manager running (its lock held): refused
mkdir -p "$P/var"
flock "$P/var/manager.lock" -c "OSA_PROD_DATA='$P' '$osa_bin' memory ai-migrate tam_ai --to files >/dev/null 2>'$base/am_lock.txt'"
ok 'grep -q "manager is running" "$base/am_lock.txt"' ai_migrate_refused_while_the_manager_runs
# A210: the ai group's manager running (manager_ai.lock held): refused too
flock "$P/var/manager_ai.lock" -c "OSA_PROD_DATA='$P' '$osa_bin' memory ai-migrate tam_ai --to files >/dev/null 2>'$base/am_lock_ai.txt'"
ok 'grep -q "manager_ai.lock held" "$base/am_lock_ai.txt"' ai_migrate_refused_while_the_ai_manager_runs

# the example config is valid JSON with the known keys (a copy enabled with a local command sends)
sed -e "s|\"enabled\": false|\"enabled\": true|" "$repo/etc/replication.example.json" |
  python3 -c 'import json,sys; j=json.load(sys.stdin); j["backup"]["command"]=sys.argv[1].split(); print(json.dumps(j))' \
  "env OSA_PROD_DATA=$base/backup2 $osa_bin memory repl" >"$P/etc/replication.json"
prim send >"$base/s4.txt"; ok '[ $? -eq 0 ] && grep -q "sent 33" "$base/s4.txt"' example_config_enabled_sends

# the example's own command (A31) through a stand-in ssh: it drops the options, notes the host and runs the rest the
# way sshd does, joined into one line for the remote user's shell, in that user's home (no network, no real ssh)
fake="$base/fakebin" bh="$base/backuphome"
mkdir -p "$fake" "$bh/osa_public/osa_prod/cpp/bin"
ln -s "$osa_bin" "$bh/osa_public/osa_prod/cpp/bin/osa"
cat >"$fake/ssh" <<EOS
#!/bin/bash
while [ \$# -gt 0 ]; do case "\$1" in -o) shift 2 ;; -*) shift ;; *) break ;; esac; done
echo "\$1" >>"$base/ssh_hosts"; shift
cd "$bh" && exec sh -c "\$*"
EOS
chmod +x "$fake/ssh"
sed -e "s|\"enabled\": false|\"enabled\": true|" "$repo/etc/replication.example.json" >"$P/etc/replication.json"
PATH="$fake:$PATH" prim send >"$base/s5.txt" 2>&1; ok '[ $? -eq 0 ] && grep -q "sent 33" "$base/s5.txt"' example_command_through_ssh_sends
ok '[ "$(sort -u "$base/ssh_hosts")" = "backup.example.invalid" ]' example_command_uses_the_backup_host
ok 'grep -q "\"role\":\"backup\"" <(OSA_PROD_DATA="$bh/osa_prod_data" "$osa_bin" memory repl status --db trades)' example_command_data_root_in_the_backup_home
ok 'grep -q "\"count\":1" <(OSA_PROD_DATA="$bh/osa_prod_data" "$osa_bin" memory repl status --db ai_ai_trader)' example_command_sends_the_ai_memory
PATH="$fake:$PATH" prim check >"$base/c5.txt" 2>&1; ok '[ $? -eq 0 ] && grep -q "^OK" "$base/c5.txt"' example_command_check_ok

echo "$fails failed"
[ $fails -eq 0 ]
