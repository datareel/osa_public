#!/bin/bash
# SPDX-License-Identifier: GPL-3.0-or-later
# CTest manager_groups_cli (A210): `osa manager run|ensure|stop|status --group all|rules|ai` on a scratch data root
# (its own OSA_PROD_DATA, OSA_DATA, OSA_OOA_DATA and HOME; no jobs.json, so no job runs; the AI core on the
# stub backend, so no AI call). The binary is run through a link inside the scratch folder, so every process it
# starts has the scratch path in its command line and the exit trap kills only those. Checks: the locks keep the
# groups apart (all holds both), a frozen or killed ai manager leaves the rules manager's status advancing, stop
# --group ai kills an ai manager that does not stop in --wait, stop with no group stops both, ensure restarts.
repo="${1:?usage: test_manager_groups_cli.sh REPO OSA}"
osa_bin="${2:?usage: test_manager_groups_cli.sh REPO OSA}"
base="$(mktemp -d "${TMPDIR:-/tmp}/osa_mgr_groups_XXXXXX")" || exit 2
mkdir -p "$base/bin" "$base/prod_root/cores/a" "$base/prod_root/cores/b" "$base/osa" "$base/ooa" "$base/home"
ln -s "$osa_bin" "$base/bin/osa"
osa_bin="$base/bin/osa"
export OSA_PROD_DATA="$base/prod_root" OSA_DATA="$base/osa" OSA_OOA_DATA="$base/ooa" HOME="$base/home" OSA_REPO="$repo"
cleanup() { pkill -9 -f "^$base/bin/osa manager" 2>/dev/null; return 0; }
trap cleanup EXIT
fails=0
ok() { if eval "$1"; then echo "PASS $2"; else echo "FAIL $2"; fails=$((fails + 1)); fi; }
python3 - "$repo" "$base/prod_root" <<'EOF'
import json, sys
repo, prod_root = sys.argv[1], sys.argv[2]
a = json.load(open(repo + "/cores/open_momentum/core.json")); a["name"] = "a"
b = json.load(open(repo + "/cores/ai_trader/core.json")); b["name"] = "b"; b["enabled"] = True; b["ai"]["backend"] = "stub"
json.dump(a, open(sys.argv[2] + "/cores/a/core.json", "w"), indent=2)
json.dump(b, open(sys.argv[2] + "/cores/b/core.json", "w"), indent=2)
EOF
V="$base/prod_root/var"
# wait until a condition holds (up to N tenths of a second, times OSA_TEST_WAIT_SCALE, default 4: a loaded gate
# machine starts a manager or writes its status late; a passing check returns as soon as the condition holds, so only a
# real failure waits the whole limit)
wait_for() {
  local i n=$(( $2 * ${OSA_TEST_WAIT_SCALE:-4} ))
  for i in $(seq 1 "$n"); do eval "$1" && return 0; sleep 0.1; done
  return 1
}
held() { ! flock -n "$1" true 2>/dev/null; }
stime() { python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["time"])' "$1" 2>/dev/null; }
started() { # GROUP: run in the background, wait for its status file
  local g="$1" st="$V/manager_status.json"
  [ "$g" = ai ] && st="$V/manager_ai_status.json"
  rm -f "$st"
  "$osa_bin" manager run --group "$g" >>"$base/run_$g.log" 2>&1 &
  wait_for "[ -s '$st' ]" 150
}

# the rules group alone
started rules; ok '[ $? -eq 0 ]' rules_starts
ok 'held "$V/manager.lock" && ! held "$V/manager_ai.lock"' rules_holds_only_its_lock
ok 'grep -q "\"group\": \"rules\"" "$V/manager_status.json"' rules_status_names_its_group
"$osa_bin" manager run --group rules >"$base/r2.txt" 2>&1; ok '[ $? -eq 1 ] && grep -q "already running" "$base/r2.txt"' second_rules_refused
"$osa_bin" manager run --group all >"$base/a2.txt" 2>&1; ok '[ $? -eq 1 ] && grep -q "already running" "$base/a2.txt"' all_refused_beside_rules
ok '! grep -q "\"b\": {" "$V/manager_status.json"' rules_status_has_no_ai_core
# the ai group beside it
started ai; ok '[ $? -eq 0 ]' ai_starts_beside_rules
ok 'held "$V/manager_ai.lock" && [ -s "$V/manager_ai.pid" ]' ai_holds_its_lock_and_pid
ok '[ "$(cat "$V/manager.pid")" != "$(cat "$V/manager_ai.pid")" ]' two_processes
"$osa_bin" manager run --group all >"$base/a3.txt" 2>&1; ok '[ $? -eq 1 ]' all_refused_beside_both
"$osa_bin" manager status >"$base/st.txt"; ok '[ "$(head -1 "$base/st.txt")" = running ] && grep -q "^ai manager: running" "$base/st.txt"' status_shows_both
"$osa_bin" manager status --group ai >"$base/sta.txt"; ok '[ "$(head -1 "$base/sta.txt")" = "ai manager: running" ]' status_group_ai
ok 'grep -q "\"group\": \"ai\"" "$V/manager_ai_status.json" && ! grep -q "\"jobs\":" "$V/manager_ai_status.json"' ai_status_has_no_jobs
ok '! grep -q "\"a\": {" "$V/manager_ai_status.json"' ai_status_has_no_rules_core
# a frozen ai manager (a hung AI call, whatever the cause): the rules manager goes on
apid="$(cat "$V/manager_ai.pid")"
kill -STOP "$apid"
t0="$(stime "$V/manager_status.json")"
ok 'wait_for "[ \"\$(stime $V/manager_status.json)\" != \"$t0\" ]" 150' rules_status_advances_while_ai_is_frozen
t1="$(stime "$V/manager_status.json")"
ok 'wait_for "[ \"\$(stime $V/manager_status.json)\" != \"$t1\" ]" 150' rules_status_advances_again
# stop --group ai: TERM is not handled by a stopped process; after --wait it is killed
"$osa_bin" manager stop --group ai --wait 2 >"$base/stop_ai.txt"; rc=$?
ok '[ $rc -eq 0 ] && grep -q "^ai manager: killed" "$base/stop_ai.txt"' stop_ai_kills_after_the_wait
ok '! held "$V/manager_ai.lock" && held "$V/manager.lock"' stop_ai_leaves_rules_running
# ensure --group ai starts it again (in the background, its own log)
rm -f "$V/manager_ai_status.json"
"$osa_bin" manager ensure --group ai; ok '[ $? -eq 0 ] && wait_for "[ -s $V/manager_ai_status.json ]" 150' ensure_ai_restarts_it
ok '[ "$(cat "$V/manager_ai.pid")" != "$apid" ] && [ -s "$base/prod_root/logs/osa_manager_ai.log" ]' ensure_ai_new_pid_own_log
"$osa_bin" manager ensure --group ai; ok '[ $? -eq 0 ]' ensure_ai_when_running_does_nothing
# kill -9 of the ai manager: the lock is free at once, the rules manager is untouched
apid="$(cat "$V/manager_ai.pid")"
kill -9 "$apid"
ok 'wait_for "! held $V/manager_ai.lock" 50' killed_ai_frees_its_lock
t2="$(stime "$V/manager_status.json")"
ok 'wait_for "[ \"\$(stime $V/manager_status.json)\" != \"$t2\" ]" 150' rules_status_advances_after_the_kill
ok '[ "$(grep -c "osa manager started" "$base/run_rules.log")" -eq 1 ]' rules_never_restarted
# each core's config journal: written by its own manager only (a: once; b: once per ai start)
ok '[ "$(wc -l <"$base/prod_root/cores/a/var/config_journal.jsonl")" -eq 1 ]' rules_core_journal_written_once
ok '[ "$(wc -l <"$base/prod_root/cores/b/var/config_journal.jsonl")" -eq 2 ]' ai_core_journal_written_by_the_ai_starts
# stop with no group: both (the ai manager is down: only the rules line)
started ai >/dev/null
"$osa_bin" manager stop >"$base/stop.txt"; rc=$?
ok '[ $rc -eq 0 ] && [ "$(head -1 "$base/stop.txt")" = stopped ] && grep -q "^ai manager: stopped" "$base/stop.txt"' stop_without_group_stops_both
ok '! held "$V/manager.lock" && ! held "$V/manager_ai.lock"' both_locks_free
# the all group: both locks; neither group starts beside it; a bare stop stops it with the line of before
started all; ok '[ $? -eq 0 ]' all_starts
ok 'held "$V/manager.lock" && held "$V/manager_ai.lock" && [ ! -e "$V/manager_ai.pid" ]' all_holds_both_locks_and_drops_the_ai_pid
ok '! grep -q "\"group\"" "$V/manager_status.json"' all_status_as_before
"$osa_bin" manager run --group rules >/dev/null 2>&1; ok '[ $? -eq 1 ]' rules_refused_beside_all
"$osa_bin" manager run --group ai >/dev/null 2>&1; ok '[ $? -eq 1 ]' ai_refused_beside_all
"$osa_bin" manager ensure --group ai; ok '[ $? -eq 0 ] && [ ! -e "$V/manager_ai.pid" ]' ensure_ai_beside_all_starts_nothing
"$osa_bin" manager status >"$base/st_all.txt"; ok '[ "$(cat "$base/st_all.txt" | head -1)" = running ] && ! grep -q "^ai manager" "$base/st_all.txt"' status_all_as_before
"$osa_bin" manager stop >"$base/stop_all.txt"; ok '[ $? -eq 0 ] && [ "$(cat "$base/stop_all.txt")" = stopped ]' stop_all_as_before
"$osa_bin" manager stop >"$base/stop_none.txt"; ok '[ "$(cat "$base/stop_none.txt")" = "not running" ]' stop_when_nothing_runs
# A418: the watchdog in ensure. A frozen manager: first the alert only, then (the same old status seen for 4 minutes)
# killed and started again; a manager that keeps ending is alerted. No notify.json: ensure's own push logs "would push"
mkdir -p "$base/prod_root/etc"
echo '{"loop_warn_sec": 1, "loop_alert_sec": 5, "loop_start_grace_sec": 0, "loop_restart_sec": 60}' >"$base/prod_root/etc/health.json"
started all; hpid="$(cat "$V/manager.pid")"
kill -STOP "$hpid"
touch -d '20 minutes ago' "$V/manager_status.json" "$V/manager.pid"
"$osa_bin" manager ensure >"$base/hung1.txt" 2>&1; ok '[ $? -eq 2 ] && [ "$(cat "$V/manager.pid")" = "$hpid" ]' hung_seen_once_is_only_alerted
ok 'grep -q "\"key\":\"loop_hung\"" "$V/alerts.jsonl" && grep -q "would push .* loop_hung" "$base/prod_root/logs/alert_push.log"' ensure_pushes_the_alert_itself
python3 - "$V/manager_watch.json" <<'EOF'
import json, sys
j = json.load(open(sys.argv[1])); j["seen_since"] -= 300; json.dump(j, open(sys.argv[1], "w"))
EOF
"$osa_bin" manager ensure >"$base/hung2.txt" 2>&1; ok '[ $? -eq 0 ] && grep -q "restarted by the watchdog" "$base/hung2.txt"' hung_manager_restarted
ok 'wait_for "[ \"\$(cat $V/manager.pid)\" != \"$hpid\" ] && held $V/manager.lock" 150 && ! kill -0 "$hpid" 2>/dev/null' a_new_manager_runs
ok 'grep -q "\"key\":\"manager_restarted\"" "$V/alerts.jsonl"' restart_is_alerted
rm -f "$base/prod_root/etc/health.json"
"$osa_bin" manager stop >/dev/null
python3 - "$V/manager_watch.json" <<'EOF'
import json, sys, time
j = json.load(open(sys.argv[1])); n = int(time.time()); j["starts"] = [n - 180, n - 120, n - 60]; json.dump(j, open(sys.argv[1], "w"))
EOF
"$osa_bin" manager ensure >/dev/null 2>&1; ok 'grep -q "\"key\":\"manager_crash_loop\"" "$V/alerts.jsonl"' crash_loop_is_alerted
# the manager ensure started in the background: stopped only once it runs (a stop before it holds its lock found
# nothing, and the late manager was then left running: no_process_left failed under load)
ok 'wait_for "held $V/manager.lock" 100' crash_loop_ensure_started_it
"$osa_bin" manager stop >/dev/null
"$osa_bin" manager run --group jobs >/dev/null 2>&1; ok '[ $? -eq 64 ]' unknown_group_is_usage
"$osa_bin" manager help >"$base/help.txt"; ok 'grep -q -- "--group all|rules|ai" "$base/help.txt"' help_shows_the_groups
ok 'wait_for "! pgrep -f \"^$base/bin/osa manager\" >/dev/null" 50' no_process_left
echo "$fails failure(s)"
[ "$fails" -eq 0 ]
