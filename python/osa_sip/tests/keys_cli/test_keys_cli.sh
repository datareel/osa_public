#!/bin/bash
# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
#
# test_keys_cli.sh BINARY FAKES_DIR (BINARY: a command running python3 -m osa_sip.keys, or osa_prod's cpp/bin/osa_keystore): `osa_keystore` end to end on a scratch EPDB database (made-up values; never
# the person's own database), where each key comes from (`osa_keystore source`), and the database password from a KMS,
# a vault or a command (`osa_keystore kms`) through the made-up CLIs in FAKES_DIR (no network, no account), plus the
# smart card wiring. Skipped when epdb_auth_tool is not installed.
set -u
BIN=$1
K() { "$BIN" "$@"; }
FAKES=$(cd "$2" && pwd)
command -v epdb_auth_tool >/dev/null 2>&1 || { echo "skipped: no epdb_auth_tool (EPDB is not installed)"; exit 0; }
T=$(mktemp -d "${TMPDIR:-/tmp}/osa_test_keys_cli.XXXXXX") || exit 1
trap 'rm -rf "$T"' EXIT
fail() { echo "FAIL $*"; exit 1; }
ok() { echo "ok   $*"; }
unset APCA_API_KEY_ID APCA_API_SECRET_KEY ANTHROPIC_API_KEY GEMINI_API_KEY OSA_KEYS_KEY_FILE OSA_KEYS_PASSWORD_FILE OSA_KEYS_RSA OSA_KEYS_SMARTCARD
export OSA_KEYS_DB="$T/keys/osa_keys.ehd"
PW=scratch-password-1

K path | grep -qx "$OSA_KEYS_DB" || fail "keys path"
K list </dev/null 2>&1 | grep -q "no keys database at $OSA_KEYS_DB (make one with: osa_keystore init)" || fail "keys list with no database"
echo short | K init 2>&1 | grep -q "at least 8 characters" || fail "keys short password"
echo $PW | K init | grep -q "made the keys database $OSA_KEYS_DB" || fail "keys init"
[ "$(stat -c %a "$T/keys")" = 700 ] || fail "keys folder mode"
echo $PW | K list | grep -q "no keys" || fail "keys list empty"
printf '%s\nusername=MADE-UP-ID\npassword=MADE-UP-SECRET\n' $PW | K set alpaca > "$T/k1" || fail "keys set"
grep -q "saved alpaca (username, password)" "$T/k1" || fail "keys set output"
grep -q "MADE-UP" "$T/k1" && fail "keys set printed a value"
printf '%s\npassword=MADE-UP-MODEL\n' $PW | K set gemini > /dev/null || fail "keys set gemini"
echo $PW | K check alpaca anthropic > "$T/k2"; [ $? = 3 ] || fail "keys check exit code"
grep -q "alpaca  username set password set" "$T/k2" || fail "keys check"
grep -q "anthropic  missing" "$T/k2" || fail "keys check missing"
echo wrong-password | K list 2>&1 | grep -q "stays locked" || fail "keys wrong password"
ok "keys init, set, list, check (scratch EPDB database)"

# Where each key comes from: the environment first, then the database (here unlocked by an unlock command,
# a made-up password manager; no password file: OSA keeps no password in a plain file)
K source APCA_API_KEY_ID </dev/null 2>&1 | grep -q "is locked: no unlock method" || fail "keys source locked with no terminal"
K --password-file /dev/null list </dev/null 2>&1 | grep -q "no password file" || fail "keys --password-file refused"
OSA_KEYS_PASSWORD_FILE=/dev/null K source APCA_API_KEY_ID </dev/null 2>&1 | grep -q "no password file" || fail "OSA_KEYS_PASSWORD_FILE refused"
export FAKE_LOG="$T/fake.log" FAKE_STORE="$T/fakestore"; mkdir -p "$FAKE_STORE"; : > "$FAKE_LOG"
kk() { PATH="$FAKES:$PATH" "$BIN" "$@"; }
printf '%s\n' $PW > "$FAKE_STORE/cmdpw"
echo $PW | kk kms setup --provider command --unlock-command "pwcmd --get osa" > /dev/null || fail "keys source: unlock setup"
kk source APCA_API_KEY_ID APCA_API_SECRET_KEY GEMINI_API_KEY ANTHROPIC_API_KEY > "$T/s1" </dev/null
[ $? = 3 ] || fail "keys source exit code (anthropic missing)"
grep -q "APCA_API_KEY_ID  set (the keys database: alpaca username)" "$T/s1" || fail "keys source alpaca"
grep -q "GEMINI_API_KEY  set (the keys database: gemini password)" "$T/s1" || fail "keys source gemini"
grep -q "ANTHROPIC_API_KEY  missing: .*osa_keystore set anthropic" "$T/s1" || fail "keys source missing"
APCA_API_KEY_ID=from-env kk source APCA_API_KEY_ID </dev/null | grep -q "set (the environment)" || fail "keys source environment first"
ALPACA_LIVE_SECRET=x K source ALPACA_LIVE_SECRET </dev/null | grep -q "names a live trading key" || fail "keys source live key refused"
kk exec -- sh -c 'echo "id=${#APCA_API_KEY_ID} secret=${#APCA_API_SECRET_KEY}"' </dev/null | grep -qx "id=10 secret=14" || fail "keys exec"
K exec --vars ALPACA_LIVE_SECRET -- true 2>&1 | grep -q "names a live trading key" || fail "keys exec live key refused"
K exec 2>&1 | grep -q "keys exec \[--vars A,B\] -- PROGRAM ARGS" || fail "keys exec usage"
kk kms remove --yes > /dev/null || fail "keys source: unlock remove"
grep -rq "MADE-UP" "$T" --exclude-dir=keys && fail "a key value in a file"
ok "keys source (environment first, then the database; live keys refused; no password file); keys exec"

# OSA_KEYS_DB_PASSWORD (the store's password from the encrypted secrets database, osa_keys.sh osa-keys): unlocks
# with no prompt and no file
OSA_KEYS_DB_PASSWORD=$PW K list </dev/null | grep -q "^alpaca$" || fail "OSA_KEYS_DB_PASSWORD unlock"
OSA_KEYS_DB_PASSWORD=wrong-password-1 K list </dev/null 2>&1 | grep -q "stays locked" || fail "OSA_KEYS_DB_PASSWORD wrong"
ok "OSA_KEYS_DB_PASSWORD unlock"

# Broker session tokens: import a made-up token file, read back (SHA-256), status shows expiry and status only
mkdir -p "$T/fx/token"; TOK=MADE-UP-2FA-TOKEN-0123456789
printf '%s\n%s\nNORMAL\n' "$TOK" "$(( ($(date +%s) + 7200) * 1000 ))" > "$T/fx/token/token.txt"
OSA_KEYS_DB_PASSWORD=$PW K token import webull/paper/token "$T/fx/token/token.txt" --dry-run </dev/null > "$T/t0" || fail "token import --dry-run"
grep -q "DRY RUN  would import" "$T/t0" || fail "token import --dry-run output"
OSA_KEYS_DB_PASSWORD=$PW K token status webull/paper/token </dev/null | grep -q "webull/paper/token  missing" || fail "token dry run stored nothing"
OSA_KEYS_DB_PASSWORD=$PW K token import webull/paper/token "$T/fx/token/token.txt" </dev/null > "$T/t1" || fail "token import"
grep -q "imported webull/paper/token .*SHA-256 equal" "$T/t1" || fail "token import output"
OSA_KEYS_DB_PASSWORD=$PW K token verify webull/paper/token "$T/fx/token/token.txt" </dev/null | grep -q "^same " || fail "token verify"
OSA_KEYS_DB_PASSWORD=$PW K token status webull/paper/token webull/live/token </dev/null > "$T/t2"; [ $? = 3 ] || fail "token status exit code"
grep -q "webull/paper/token  set, expires [0-9]* (.* h left), status NORMAL" "$T/t2" || fail "token status"
grep -q "webull/live/token  missing" "$T/t2" || fail "token status missing"
printf 'other\n1\nNORMAL\n' > "$T/fx/other.txt"
OSA_KEYS_DB_PASSWORD=$PW K token verify webull/paper/token "$T/fx/other.txt" </dev/null > /dev/null; [ $? = 4 ] || fail "token verify different"
cat "$T"/t0 "$T"/t1 "$T"/t2 | grep -q "$TOK" && fail "a token printed"
OSA_KEYS_DB_PASSWORD=$PW K token rm webull/paper/token --yes </dev/null | grep -q removed || fail "token rm"
rm -rf "$T/fx"
ok "token import (dry run, read back), verify, status, rm (never a value printed)"

# The KMS / vault / command unlock through the made-up CLIs
export FAKE_LOG="$T/fake.log" FAKE_STORE="$T/fakestore"; mkdir -p "$FAKE_STORE"; : > "$FAKE_LOG"
kk() { PATH="$FAKES:$PATH" "$BIN" "$@"; }
kk kms status | grep -q "no KMS or vault unlock" || fail "kms status with none"
kk kms providers | grep -q "^  azure" || fail "kms providers"
echo wrong-password-1 | kk kms setup --provider vault --kv-path secret/osa 2>&1 | grep -q "nothing stored" || fail "kms setup with a wrong password"
[ -e "$T/keys/osa_keys_unlock.json" ] && fail "kms setup saved with a wrong password"
echo $PW | kk kms setup --provider aws 2>&1 | grep -q "aws needs --key-id" || fail "kms setup checks its settings"
for P in aws gcp azure vault command; do
  case $P in
    aws) set -- --key-id alias/osa-test --region us-east-1 ;;
    gcp) set -- --key projects/p/locations/global/keyRings/r/cryptoKeys/k ;;
    azure) set -- --vault osa-test --secret osa-keys ;;
    vault) set -- --kv-path secret/osa/keys ;;
    command) printf '%s\n' $PW > "$FAKE_STORE/cmdpw"; set -- --unlock-command "pwcmd --get osa" ;;
  esac
  echo $PW | kk kms setup --provider $P "$@" | grep -q "password now comes from $P" || fail "kms setup $P"
  kk kms status | grep -q "provider:  $P" || fail "kms status $P"
  kk kms test </dev/null | grep -q "$P unlocked" || fail "kms test $P"
  kk list </dev/null | grep -q "^alpaca$" || fail "kms: keys list through $P"
  # the engine's key source unlocks through it too
  kk source APCA_API_SECRET_KEY </dev/null | grep -q "set (the keys database: alpaca password)" || fail "kms: key source through $P"
  grep -q "$PW" "$T/keys/osa_keys_unlock.json" && fail "kms: the password in the settings ($P)"
  kk kms remove --yes | grep -q "removed" || fail "kms remove $P"
done
grep -q "$PW" "$FAKE_LOG" && fail "kms: the password in a tool's arguments"
ls -A "$T/keys" | grep -q '^\.osa_unlock_' && fail "kms: a temporary file left"
[ "$(stat -c %a "$T/keys")" = 700 ] || fail "kms: keys folder mode"
kk --unlock-command "pwcmd --get osa" list </dev/null | grep -q "^alpaca$" || fail "kms: --unlock-command"
echo $PW | kk kms setup --provider vault --kv-path secret/osa/keys > /dev/null || fail "kms setup vault again"
echo $PW | kk --no-kms list | grep -q "^alpaca$" || fail "kms: --no-kms"
rm -f "$FAKE_STORE"/vault_*
kk list </dev/null 2>&1 | grep -q "vault unlock: vault failed.*--no-kms asks for the password" || fail "kms: a failing provider"
kk kms remove --yes > /dev/null
ok "keys kms (aws, gcp, azure, vault, command; made-up CLIs)"

# The smart card wiring (a stand-in epdb_auth_tool: the PIN on standard input, never an argument)
export FAKE_PIN=246813
echo $FAKE_PIN | kk --smartcard --smartcard-slot 1 --epdb-auth-tool "$FAKES/fake_epdb" list > /dev/null || fail "smartcard list"
grep -q "epdb --non-interactive --quiet --smartcard --smartcard-pin-fd=0 --smartcard-slot=1 --db-list" "$FAKE_LOG" || fail "smartcard arguments"
grep -q "epdb pin-on-stdin" "$FAKE_LOG" || fail "smartcard PIN on standard input"
grep -q "$FAKE_PIN" "$FAKE_LOG" && fail "smartcard PIN in the arguments"
printf '%s\n' $FAKE_PIN | kk --smartcard init 2>&1 | grep -q "add a smart card after" || fail "smartcard init refused"
echo $PW | kk smartcard add --smartcard-cert-id 02 --epdb-auth-tool "$FAKES/fake_epdb" | grep -q "the smart card has access" || fail "smartcard add"
grep -q "epdb --non-interactive --quiet --password-fd=0 --add-smartcard-cert --smartcard-cert-id=02" "$FAKE_LOG" || fail "smartcard add arguments"
ok "keys smartcard (wiring)"

echo $PW | K rm gemini --yes | grep -q "removed gemini" || fail "keys rm"
ok "keys rm"
echo "test_keys_cli: all passed"
