#!/bin/bash
# automate/osa_key_files_migrate.sh on made-up fixtures only (owner 12/10/2026: never on live files): a scratch HOME
# with plaintext key files (~/.config/osa/anthropic_api_key + gemini_api_key, a core.json agent.key_file, news_keys.env,
# secrets.env, a loader webull.env, stale copies), a scratch secrets store (the real epdb_auth_tool, a scratch master
# key, DRSECRETS_KEY_SOURCE=master). Checks: --dry-run changes nothing and prints no value; the run imports every value
# into its drsecrets record, reads it back, shreds the files, backs up and fixes core.json, prints no value; a record
# that already holds a different value is refused (file kept); an unknown NAME keeps its file; --shred-stale; and the
# AI core start path after it: automate/osa_ai_keys.sh loads ANTHROPIC_API_KEY / GEMINI_API_KEY from the store and
# `osa_core keygate` passes (with the old file it is refused). Skipped when epdb_auth_tool is not installed.
#   automate/tests/run_osa_key_files_migrate_tests.sh

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

set -u
REPO=$(cd "$(dirname "$0")/../.." && pwd)
export OSA_KEYS_DB=/nonexistent/osa_test_keys.ehd   # never the person's own key store
MIG=${REPO}/automate/osa_key_files_migrate.sh
for b in osa_secrets_export osa_core; do
    [ -x "${REPO}/cpp/bin/${b}" ] || { echo "FAIL ${REPO}/cpp/bin/${b} is not built"; exit 1; }
done
EPDB=$(command -v epdb_auth_tool) || { echo "skipped: no epdb_auth_tool"; exit 0; }
W=$(mktemp -d "${TMPDIR:-/tmp}/osa_key_files_migrate.XXXXXX") || exit 1
trap 'rm -rf -- "${W:?}"' EXIT
pass=0; fail=0
check() { if eval "$2"; then echo "ok   $1"; pass=$((pass + 1)); else echo "FAIL $1"; fail=$((fail + 1)); fi; }
for v in $(env | sed -n 's/^\(DRSECRETS_[A-Z_]*\|EPDB_AUTH_TOOL\|OSA_NEWS_ENV[A-Z_]*\|ANTHROPIC_API_KEY\|GEMINI_API_KEY\|OSA_DATA\|OSAdata\)=.*/\1/p'); do unset "${v}"; done
export HOME=${W}/home TZ=America/New_York
export DRSECRETS_SHM=${W}/shm EPDB_AUTH_TOOL=${EPDB}
D=${W}/osa_data; C=${HOME}/.config/osa; S=${HOME}/.drsecrets
mkdir -p ${C} ${S} ${D}/cores/gem ${D}/cores/ai ${D}/cores/plain
chmod 700 ${S}
"${EPDB}" --non-interactive --quiet --generate-key-file=${W}/master.key > /dev/null
"${EPDB}" --non-interactive --key=${W}/master.key --create-db ${S}/drtrade_secrets.ehd > /dev/null
printf 'DRSECRETS_KEY_SOURCE=master\nDRSECRETS_MASTER_KEY=%s\nEPDB_AUTH_TOOL=%s\n' "${W}/master.key" "${EPDB}" > ${S}/drsecrets.conf
put() { printf 'title=%s\nfield%s=%s\n' "$1" "$2" "$3" | "${EPDB}" --key=${W}/master.key --non-interactive --add-record="$1" --record-fd=0 ${S}/drtrade_secrets.ehd > /dev/null; }
get() { "${EPDB}" --key=${W}/master.key --non-interactive --get-field="$1:field$2" ${S}/drtrade_secrets.ehd 2> /dev/null; }

# made-up values only
A1=MADE-UP-ANTHROPIC-111; G1=MADE-UP-GEMINI-222; F1=MADE-UP-FINNHUB-333; P1=MADE-UP-APCA-ID-444; P2='MADE-UP-APCA\SECRET-555'
WK=MADE-UP-WEBULL-KEY-666; ST=MADE-UP-STALE-777; X1=MADE-UP-OTHER-888; A2=MADE-UP-ANTHROPIC-NEW-999
put osa/gemini/ai/trader 3 "${G1}"                 # the store already has the gemini key (same value: compared only)
printf '%s\n' "${A1}" > ${C}/anthropic_api_key
printf '%s\n' "${G1}" > ${C}/gemini_api_key
printf '# news\nFINNHUB_API_KEY=%s\nexport APCA_API_KEY_ID="%s"\nAPCA_API_SECRET_KEY=%s\nMASSIVE_API_KEY=\n' "${F1}" "${P1}" "${P2}" > ${C}/news_keys.env
printf 'WEBULL_PAPER_APP_KEY=%s\n' "${WK}" > ${C}/secrets.env
printf 'source ~/git/osa_prod/automate/drsecrets.sh webull\n' > ${C}/webull.env
printf 'WEBULL_PAPER_APP_KEY=%s\n' "${ST}" > ${C}/webull.env.bak_20261025
printf 'OSA_ALERT_EMAIL=nobody@example.invalid\n' > ${C}/alerts.env
chmod 600 ${C}/*
cat > ${D}/cores/registry.json <<'J'
{"version": 1, "production": "public", "cores": {"public": {"owner": "", "node": ""}, "gem": {"owner": "", "node": ""},
 "ai": {"owner": "", "node": ""}, "plain": {"owner": "", "node": ""}}}
J
echo '{"name": "gem", "agent": {"enabled": true, "backend": "command", "command": ["x", "{prompt}"], "auth": "api_key", "key_env": "GEMINI_API_KEY", "key_file": "~/.config/osa/gemini_api_key"}}' > ${D}/cores/gem/core.json
echo '{"name": "ai", "agent": {"enabled": true, "backend": "api", "model": "m"}}' > ${D}/cores/ai/core.json
echo '{"name": "plain"}' > ${D}/cores/plain/core.json
chmod 640 ${D}/cores/gem/core.json
secrets="${A1}|${G1}|${F1}|${P1}|MADE-UP-APCA|${WK}|${ST}|${X1}|${A2}"
keygate() { ( set +u; export OSA_DATA=${D} OSAdata=${D}; if [ -n "${1:-}" ]; then source ${REPO}/automate/osa_ai_keys.sh; osa_ai_keys_run "${REPO}/cpp/bin/osa_core" keygate "$2"; else "${REPO}/cpp/bin/osa_core" keygate "$2"; fi ) 2>&1; }

# before: the gates refuse the plain files (the AI cores would not start)
out=$(keygate "" ai); check "before: keygate ai refuses the old key file" "grep -q '^plaintext key file refused (old key file): ${C}/anthropic_api_key; .*osa_key_files_migrate.sh' <<< \"\${out}\""
out=$(keygate "" gem); check "before: keygate gem refuses agent.key_file" "grep -q '^plaintext key file refused (agent.key_file): ${C}/gemini_api_key' <<< \"\${out}\""

# --dry-run: names only, nothing changed
sum() { find ${HOME} ${D} -type f ! -path '*/shm/*' -exec sha256sum {} + | sort; }
before=$(sum)
out=$(bash ${MIG} --dry-run --data ${D} 2>&1); rc=$?
check "dry run exit 0" "[ ${rc} -eq 0 ]"
check "dry run changes nothing" "[ \"\$(sum)\" == \"\${before}\" ]"
check "dry run prints no value" "! grep -qE '${secrets}' <<< \"\${out}\""
check "dry run names each import" "grep -q 'would import ANTHROPIC_API_KEY from ${C}/anthropic_api_key -> record osa/anthropic/ai/trader field 3' <<< \"\${out}\" && grep -q 'would import FINNHUB_API_KEY' <<< \"\${out}\" && grep -q 'would import WEBULL_PAPER_APP_KEY from ${C}/secrets.env' <<< \"\${out}\""
check "dry run: core.json fix, stale copy, loader kept" "grep -q 'would back up ${D}/cores/gem/core.json' <<< \"\${out}\" && grep -q '^STALE ${C}/webull.env.bak_20261025' <<< \"\${out}\" && grep -q '^keep  ${C}/webull.env: a drsecrets loader' <<< \"\${out}\""

# the run
out=$(bash ${MIG} --data ${D} 2>&1); rc=$?
echo "${out}" | sed 's/^/     | /'
check "run exit 0" "[ ${rc} -eq 0 ]"
check "run prints no value" "! grep -qE '${secrets}' <<< \"\${out}\""
check "plain files shredded" "[ ! -e ${C}/anthropic_api_key ] && [ ! -e ${C}/gemini_api_key ] && [ ! -e ${C}/news_keys.env ] && [ ! -e ${C}/secrets.env ]"
check "loader, settings and stale copy kept" "[ -f ${C}/webull.env ] && [ -f ${C}/alerts.env ] && [ -f ${C}/webull.env.bak_20261025 ]"
check "store: anthropic" "[ \"\$(get osa/anthropic/ai/trader 3)\" == '${A1}' ]"
check "store: gemini unchanged (same value)" "[ \"\$(get osa/gemini/ai/trader 3)\" == '${G1}' ] && grep -q 'GEMINI_API_KEY: record osa/gemini/ai/trader already holds the same value' <<< \"\${out}\""
check "store: news fields (escaped backslash kept)" "[ \"\$(get news/finnhub 3)\" == '${F1}' ] && [ \"\$(get news/alpaca 2)\" == '${P1}' ] && [ \"\$(get news/alpaca 3)\" == '${P2}' ]"
check "store: webull paper key from secrets.env" "[ \"\$(get webull/paper 2)\" == '${WK}' ]"
check "store: the stale value never imported" "[ \"\$(get webull/paper 2)\" != '${ST}' ]"
check "core.json: key_file removed, rest kept, mode kept" "! grep -q key_file ${D}/cores/gem/core.json && [ \"\$(jq -r .agent.key_env ${D}/cores/gem/core.json)\" == GEMINI_API_KEY ] && [ \"\$(stat -c %a ${D}/cores/gem/core.json)\" == 640 ]"
check "core.json backup kept" "ls ${D}/cores/gem/core.json.bak_keyfiles_* > /dev/null 2>&1 && grep -q key_file ${D}/cores/gem/core.json.bak_keyfiles_*"
check "drsecrets check of the touched groups" "grep -qE 'anthropic +ANTHROPIC_API_KEY .* set' <<< \"\${out}\" && grep -qE 'gemini +GEMINI_API_KEY .* set' <<< \"\${out}\""

# after: the AI core start path finds each key through the new route (osa_ai_keys.sh -> drsecrets.sh -> the store)
out=$(keygate load ai); check "after: keygate ai ok (ANTHROPIC_API_KEY from the store)" "[ \"\${out}\" == ok ]"
out=$(keygate load gem); check "after: keygate gem ok (GEMINI_API_KEY from the store)" "[ \"\${out}\" == ok ]"
out=$(keygate "" ai); check "after, without the loader: no API key (no fallback)" "[ \"\${out}\" == 'no API key' ]"
loaded=$( (set +u; source ${REPO}/automate/osa_ai_keys.sh; [ "${ANTHROPIC_API_KEY:-}" == "${A1}" ] && [ "${GEMINI_API_KEY:-}" == "${G1}" ] && echo same) )
check "osa_ai_keys.sh exports the stored values (compared, not printed)" "[ \"\${loaded}\" == same ]"

# a second run: only the stale copy is left; --shred-stale removes it
out=$(bash ${MIG} --data ${D} 2>&1); rc=$?
check "second run: only the stale copy" "[ ${rc} -eq 0 ] && grep -q '^STALE ' <<< \"\${out}\" && ! grep -q 'written' <<< \"\${out}\""
out=$(bash ${MIG} --data ${D} --shred-stale 2>&1); rc=$?
check "--shred-stale shreds it" "[ ${rc} -eq 0 ] && [ ! -e ${C}/webull.env.bak_20261025 ]"
out=$(bash ${MIG} --data ${D} 2>&1); rc=$?
check "third run: nothing to migrate" "[ ${rc} -eq 0 ] && grep -q '^nothing to migrate' <<< \"\${out}\""

# a different value already in the store: refused, the file kept
printf '%s\n' "${A2}" > ${C}/anthropic_api_key; chmod 600 ${C}/anthropic_api_key
out=$(bash ${MIG} --data ${D} 2>&1); rc=$?
check "different stored value: refused, file kept, store kept" "[ ${rc} -eq 1 ] && grep -q 'already holds a DIFFERENT ANTHROPIC_API_KEY' <<< \"\${out}\" && [ -f ${C}/anthropic_api_key ] && [ \"\$(get osa/anthropic/ai/trader 3)\" == '${A1}' ]"
check "refusal prints no value" "! grep -qE '${secrets}' <<< \"\${out}\""
out=$(bash ${MIG} --data ${D} --overwrite 2>&1); rc=$?
check "--overwrite replaces it" "[ ${rc} -eq 0 ] && [ \"\$(get osa/anthropic/ai/trader 3)\" == '${A2}' ] && [ ! -e ${C}/anthropic_api_key ]"

# a NAME the drsecrets map does not know: that file is kept
printf 'SOME_UNKNOWN_TOKEN=%s\n' "${X1}" > ${C}/news_keys.env; chmod 600 ${C}/news_keys.env
out=$(bash ${MIG} --data ${D} 2>&1); rc=$?
check "unknown NAME: file kept, exit 1, no value" "[ ${rc} -eq 1 ] && [ -f ${C}/news_keys.env ] && grep -q 'SOME_UNKNOWN_TOKEN has no drsecrets record' <<< \"\${out}\" && ! grep -qE '${secrets}' <<< \"\${out}\""
rm -f ${C}/news_keys.env

# no master key: the real run stops before any change
printf '%s\n' "${A1}" > ${C}/anthropic_api_key; chmod 600 ${C}/anthropic_api_key
out=$(DRSECRETS_DIR=${W}/nostore bash ${MIG} --data ${D} 2>&1); rc=$?
check "store not writable: exit 64, file kept" "[ ${rc} -eq 64 ] && [ -f ${C}/anthropic_api_key ]"

# a key file outside OSA's folders (another program's shared key file, review 12/10 P4): imported, never shredded
rm -f ${C}/anthropic_api_key
mkdir -p ${HOME}/.config/other
printf '%s\n' "${A2}" > ${HOME}/.config/other/anthropic_api_key; chmod 600 ${HOME}/.config/other/anthropic_api_key
echo '{"name": "ai", "agent": {"enabled": true, "backend": "api", "model": "m", "key_file": "~/.config/other/anthropic_api_key"}}' > ${D}/cores/ai/core.json
out=$(bash ${MIG} --data ${D} 2>&1); rc=$?
check "foreign key file: imported, kept (not shredded), a NOTE says remove it by hand" "[ ${rc} -eq 0 ] && [ -f ${HOME}/.config/other/anthropic_api_key ] && grep -q '^NOTE  ${HOME}/.config/other/anthropic_api_key: imported, NOT shredded' <<< \"\${out}\" && [ \"\$(get osa/anthropic/ai/trader 3)\" == '${A2}' ]"
check "  its core.json setting removed all the same" "! grep -q key_file ${D}/cores/ai/core.json"
check "  no value printed" "! grep -qE '${secrets}' <<< \"\${out}\""
rm -f ${HOME}/.config/other/anthropic_api_key

# the store file is encrypted: no fixture value in it
check "the store holds no plain value" "! grep -qaE '${secrets}' ${S}/drtrade_secrets.ehd ${S}/drtrade_secrets.ehx"

echo "${pass} passed, ${fail} failed"
[ ${fail} -eq 0 ]
