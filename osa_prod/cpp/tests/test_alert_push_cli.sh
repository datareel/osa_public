#!/bin/bash
# SPDX-License-Identifier: GPL-3.0-or-later
# `osa alerts push` with the real sender osa_prod/automate/osa_alert_push.sh (CHANGELOG A93, docs/health.md "Phone
# alerts"), against a stand-in curl and a stand-in drsecrets.sh: the real Pushover host is never reached (the stub curl
# comes first on PATH and records every call; every proxy variable points at a closed local port, so even a real curl
# could not connect). Checks: each alert kind pushed once with title OSA and its priority; the quiet key; the switch
# off = no curl call; a missing key = a logged error, exit 1, no crash, and the stand-in key values never appear in a
# log, the output, the state or curl's argv; an inherited OSA_PUSHOVER_* variable is not used; --validate.
#   test_alert_push_cli.sh REPO OSA_BIN
set -u
repo="${1:?repo}"; osa_bin="${2:?osa}"
tmp=$(mktemp -d) || exit 2
trap 'rm -rf "$tmp"' EXIT
bad=0
fail() { echo "FAIL: $*"; bad=1; }
prod_root="$tmp/prod_root"; mkdir -p "$prod_root/var" "$prod_root/etc" "$tmp/bin" "$tmp/hm/.drsecrets"
# stand-in key values: long enough to find anywhere they leak to
user_val="STANDINUSERKEYq7w8e9r0t1y2"; token_val="STANDINAPPTOKENz3x4c5v6b7n8"
printf '%s\n%s\n' "$user_val" "$token_val" > "$tmp/keys"
# the stand-in drsecrets.sh: sourced with the group "alerts"; checks the private map names the record alerts/pushover
# for both variables, then exports the stand-in values (when the keys file is there)
cat > "$tmp/drsecrets.sh" <<'EOF'
[ "${1:-}" = alerts ] || return 1
grep -qx 'alerts OSA_PUSHOVER_USER 2 alerts/pushover' "$DRSECRETS_DIR/drsecrets.map" || return 1
grep -qx 'alerts OSA_PUSHOVER_TOKEN 3 alerts/pushover' "$DRSECRETS_DIR/drsecrets.map" || return 1
echo "drsecrets loaded alerts" >> "$STUB_LOG"
[ -f "$STUB_KEYS" ] || return 1
OSA_PUSHOVER_USER="$(sed -n 1p "$STUB_KEYS")"; OSA_PUSHOVER_TOKEN="$(sed -n 2p "$STUB_KEYS")"
export OSA_PUSHOVER_USER OSA_PUSHOVER_TOKEN
EOF
# the stand-in curl: records its argv (file names, never a value) and, from the --data-urlencode NAME@FILE files,
# the title, priority and message and whether the token and user files hold the stand-in keys; answers status 1
cat > "$tmp/bin/curl" <<'EOF'
#!/bin/bash
out=""; url=""; tok=""; usr=""; msg=""; title=""; prio=""
while [ $# -gt 0 ]; do
  case "$1" in
    -o) out="$2"; shift ;;
    -w|--max-time|-X) shift ;;
    --data-urlencode) case "$2" in token@*) tok="${2#token@}" ;; user@*) usr="${2#user@}" ;; message@*) msg="${2#message@}" ;;
                        title=*) title="${2#title=}" ;; priority=*) prio="${2#priority=}" ;; esac; shift ;;
    http*) url="$1" ;;
  esac
  shift
done
echo "curl argv: $*" >> "$STUB_LOG"
k1="$(sed -n 1p "$STUB_KEYS" 2>/dev/null)"; k2="$(sed -n 2p "$STUB_KEYS" 2>/dev/null)"
ok=no; [ "$(cat "$tok")" = "$k2" ] && [ "$(cat "$usr")" = "$k1" ] && ok=yes
printf 'CALL url=%s title=%s priority=%s keys=%s message=%s\n' "$url" "$title" "$prio" "$ok" "$( [ -n "$msg" ] && cat "$msg")" >> "$STUB_LOG"
[ -n "$out" ] && printf '{"status":1,"request":"r"}' > "$out"
printf 200
EOF
chmod +x "$tmp/bin/curl"
export HOME="$tmp/hm" PATH="$tmp/bin:$PATH" OSA_PROD_DATA="$prod_root" OSA_REPO="$repo" OSA_DRSECRETS="$tmp/drsecrets.sh"
export STUB_LOG="$tmp/stub.log" STUB_KEYS="$tmp/keys"
export http_proxy=http://localhost:9 https_proxy=http://localhost:9 HTTPS_PROXY=http://localhost:9 ALL_PROXY=http://localhost:9 all_proxy=http://localhost:9
unset OSA_PUSHOVER_USER OSA_PUSHOVER_TOKEN
[ "$(command -v curl)" = "$tmp/bin/curl" ] || fail "the stand-in curl is not first on PATH"
calls() { grep -c '^CALL ' "$STUB_LOG" 2>/dev/null || true; }
now_et() { TZ=America/New_York date '+%Y-%m-%dT%H:%M:%S'; }
day_et() { TZ=America/New_York date '+%Y-%m-%d'; }
raise() {   # raise KEY LEVEL TEXT
  printf '{"time": "%s", "day": "%s", "key": "%s", "level": "%s", "text": "%s", "source": "osa_manager"}\n' \
    "$(now_et)" "$(day_et)" "$1" "$2" "$3" >> "$prod_root/var/alerts.jsonl"
}
: > "$prod_root/var/alerts.jsonl"
: > "$STUB_LOG"

# 1. the switch off (no notify.json): would push, no curl call
"$osa_bin" alerts push > "$tmp/out0" 2>&1 || fail "first run exit $?"
raise "ready_fail:$(day_et)" error "readiness FAIL: feeds"
"$osa_bin" alerts push > "$tmp/out1" 2>&1 || fail "switch off: exit $?"
[ "$(calls)" = 0 ] || fail "switch off: curl was called"
grep -q 'would push (no etc/notify.json) ready_fail' "$prod_root/logs/alert_push.log" || fail "switch off: no would-push line"
printf '{"schema": "notify/1", "alerts_push": false}\n' > "$prod_root/etc/notify.json"
raise "feed_probe:$(day_et)" error "feed probe: 1 FAIL"
"$osa_bin" alerts push > /dev/null 2>&1 || fail "alerts_push false: exit $?"
[ "$(calls)" = 0 ] || fail "alerts_push false: curl was called"
grep -q 'would push (etc/notify.json alerts_push false) feed_probe' "$prod_root/logs/alert_push.log" || fail "alerts_push false: no would-push line"

# 2. on: each kind once
printf '{"schema": "notify/1", "alerts_push": true}\n' > "$prod_root/etc/notify.json"
raise "provider_fallback:market" error "market: PAID primary alpaca is down, data from backup yahoo (FAIL)"
raise "feed_probe:$(day_et)x" error "feed probe: 2 FAIL"
raise "ready_fail:$(day_et)x" error "readiness FAIL: keys"
raise "red_day:core1:$(day_et)" info "PROD core core1: red day"
raise "slow_job:x" warn "a warn: not pushed"
raise "job_fail_streak:x" warn "x failed 3 times"   # a WARN that a part has stopped: pushed (A412)
"$osa_bin" alerts push > "$tmp/out2" 2>&1 || { fail "on: exit $?"; cat "$tmp/out2"; }
[ "$(calls)" = 5 ] || fail "on: $(calls) curl calls, want 5"
grep '^CALL ' "$STUB_LOG" | grep -v 'url=https://api.pushover.net/1/messages.json title=OSA ' && fail "a call not to the messages endpoint with title OSA"   # public-endpoint: Pushover (test)
grep '^CALL ' "$STUB_LOG" | grep -v 'keys=yes' && fail "a call without the stand-in keys in its body files"
grep -q 'CALL .*priority=1 keys=yes message=OSA [^ ]*: FEED FALLBACK FAIL [0-9:]*: market: PAID' "$STUB_LOG" || fail "the feed fallback push"
grep -q 'CALL .*priority=1 .*FEED CHECK FAIL' "$STUB_LOG" || fail "the feed check push"
grep -q 'CALL .*priority=1 .*READINESS FAIL' "$STUB_LOG" || fail "the readiness push"
grep -q 'CALL .*priority=0 .*SCORECARD RED' "$STUB_LOG" || fail "the scorecard push (priority 0)"
grep -q 'CALL .*priority=0 .*JOB FAILING .*x failed 3 times' "$STUB_LOG" || fail "the stopped job push (priority 0)"
grep '^CALL ' "$STUB_LOG" | grep -q 'a warn: not pushed' && fail "a plain warn was pushed"
grep -q 'http 200 status 1' "$prod_root/logs/alert_push.log" || fail "the sender's log line"
# again: nothing new; the same key raised again within 30 minutes: quiet
"$osa_bin" alerts push > /dev/null 2>&1 || fail "rerun exit $?"
raise "provider_fallback:market" error "market: still on the backup"
"$osa_bin" alerts push > /dev/null 2>&1 || fail "quiet run exit $?"
[ "$(calls)" = 5 ] || fail "dedup: $(calls) calls, want 5"
grep -q 'quiet (pushed in the last 30 min) provider_fallback:market' "$prod_root/logs/alert_push.log" || fail "no quiet line"

# 3. --validate: the users/validate endpoint, no message
"$repo/osa_prod/automate/osa_alert_push.sh" --validate < /dev/null || fail "validate exit $?"
grep -q 'CALL url=https://api.pushover.net/1/users/validate.json title= priority= keys=yes message=$' "$STUB_LOG" || fail "validate call"   # public-endpoint: Pushover (test)

# 4. a missing key: a logged error, exit 1, no crash, no retry; an inherited variable is not used
mv "$tmp/keys" "$tmp/keys.away"
n=$(calls)
raise "provider_down:news" error "news: no provider answered"
OSA_PUSHOVER_USER=INHERITEDUSERVALUE OSA_PUSHOVER_TOKEN=INHERITEDTOKENVALUE "$osa_bin" alerts push > "$tmp/out4" 2> "$tmp/err4"
rc=$?
[ $rc = 1 ] || fail "missing key: exit $rc, want 1"
[ "$(calls)" = "$n" ] || fail "missing key: curl was called"
grep -q 'ERROR not sent provider_down:news: the push is not configured' "$prod_root/logs/alert_push.log" || fail "missing key: no error line"
grep -q 'ERROR not configured: no key record alerts/pushover' "$prod_root/logs/alert_push.log" || fail "missing key: the sender's error line"
grep -q '1 not sent' "$tmp/out4" || fail "missing key: summary"
"$osa_bin" alerts push > /dev/null 2>&1 || fail "after a missing key: exit $? (not retried)"
echo "x" | "$repo/osa_prod/automate/osa_alert_push.sh" 2>/dev/null; rc=$?
[ $rc = 2 ] || fail "the sender with no key: exit $rc, want 2"
mv "$tmp/keys.away" "$tmp/keys"
# the secrets store locked: not sent (exit 1), no curl
touch "$tmp/hm/.drsecrets/locked"
echo "x" | "$repo/osa_prod/automate/osa_alert_push.sh" 2>/dev/null; rc=$?
[ $rc = 1 ] || fail "locked store: exit $rc, want 1"
rm -f "$tmp/hm/.drsecrets/locked"
[ "$(calls)" = "$n" ] || fail "curl called with no key or a locked store"

# 5. no key value anywhere: logs, outputs, state, the private map folder, curl's argv
for f in "$prod_root"/logs/* "$tmp"/out* "$tmp"/err* "$STUB_LOG" $(find "$prod_root/var" -type f); do
  for v in "$user_val" "$token_val" INHERITEDUSERVALUE INHERITEDTOKENVALUE; do
    grep -q "$v" "$f" && fail "key value in $f"
  done
done
[ "$(stat -c %a "$prod_root/var/alert_push/drsecrets")" = 700 ] || fail "the private map folder is not mode 700"

[ $bad -eq 0 ] && echo "alert push cli: ok"
exit $bad
