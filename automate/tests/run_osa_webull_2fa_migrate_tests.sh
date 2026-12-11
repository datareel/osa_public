#!/bin/bash
# automate/osa_webull_2fa_migrate.sh on made-up fixture data only (never on live files): a scratch
# data folder with plain token files (Webull paper + live 2FA, a core's older copy, a Schwab OAuth file, a .tmp
# leftover, a file it does not know), a scratch key store (OSA_KEYS_DB, password from OSA_KEYS_DB_PASSWORD), the real
# epdb_auth_tool through this tree's Python key tool (python3 -m osa_sip.keys). Checks: --dry-run changes nothing and prints no value; the run imports each into its record, reads
# it back, shreds the files, prints no value; the store has the tokens and is encrypted; a second run has nothing to
# do; a store that cannot be opened leaves the files as they are. Skipped when epdb_auth_tool is not installed.
#   automate/tests/run_osa_webull_2fa_migrate_tests.sh

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

set -u
REPO=$(cd "$(dirname "$0")/../.." && pwd)
MIG=${REPO}/automate/osa_webull_2fa_migrate.sh
KS() { PYTHONPATH="${REPO}/python/osa_sip" python3 -m osa_sip.keys "$@"; }
command -v epdb_auth_tool > /dev/null || { echo "skipped: no epdb_auth_tool"; exit 0; }
W=$(mktemp -d "${TMPDIR:-/tmp}/osa_2fa_migrate.XXXXXX") || exit 1
trap 'rm -rf "${W}"' EXIT
pass=0; fail=0
check() { if eval "$2"; then echo "ok   $1"; pass=$((pass + 1)); else echo "FAIL $1"; fail=$((fail + 1)); fi; }
unset WEBULL_OPENAPI_TOKEN_DIR OSA_KEYS_KEY_FILE OSA_KEYS_PASSWORD_FILE OSA_KEYS_RSA OSA_KEYS_SMARTCARD
export OSA_KEYS_DB=${W}/keys/osa_keys.ehd OSA_KEYS_DB_PASSWORD=scratch-password-7
D=${W}/osa_public_data
T1=MADE-UP-PAPER-2FA-111 T2=MADE-UP-LIVE-2FA-222 T3=MADE-UP-CORE-OLD-333 T4=MADE-UP-OAUTH-444 T5=MADE-UP-TMP-555
EXP=$(( ($(date +%s) + 86400) * 1000 ))
mkdir -p ${D}/trading/webull/{paper,live}/token ${D}/trading/schwab/live/token ${D}/cores/c1/trading/webull/paper/token ${D}/trading/other/paper/token ${D}/cores/c2/trading/webull/paper/token
printf '%s\n%s\nNORMAL\n' "${T3}" "${EXP}" > ${D}/cores/c1/trading/webull/paper/token/token.txt
touch -d '2 days ago' ${D}/cores/c1/trading/webull/paper/token/token.txt
printf '%s\n%s\nNORMAL\n' "${T1}" "${EXP}" > ${D}/cores/c2/trading/webull/paper/token/token.txt
touch -d '1 day ago' ${D}/cores/c2/trading/webull/paper/token/token.txt
printf '%s\n%s\nNORMAL\n' "${T1}" "${EXP}" > ${D}/trading/webull/paper/token/token.txt
printf '%s\n%s\nPENDING\n' "${T2}" "${EXP}" > ${D}/trading/webull/live/token/token.txt
printf '{"access_token":"%s","refresh_token":"R","expires_at":1}' "${T4}" > ${D}/trading/schwab/live/token/oauth.json
printf '%s\n' "${T5}" > ${D}/trading/webull/paper/token/token.txt.tmp
printf 'x\n' > ${D}/trading/other/paper/token/token.txt
: > ${D}/trading/webull/paper/token/token.lock
chmod 600 $(find ${D} -type f)
secrets="${T1}|${T2}|${T3}|${T4}|${T5}|scratch-password-7"

# --dry-run: nothing changes (no store made), the plan is printed, no value
OUT=$("${MIG}" --dry-run --data ${D} --no-drsecrets 2>&1); RC=$?
check "dry run exit 0" '[ ${RC} -eq 0 ]'
check "dry run: plans the 2FA tokens, the OAuth file, the older core copy, the leftover" 'grep -q "would import ${D}/trading/webull/paper/token/token.txt -> webull/paper/token" <<< "${OUT}" && grep -q "webull/live/token" <<< "${OUT}" && grep -q "schwab/live/oauth" <<< "${OUT}" && grep -q "would shred the older copy ${D}/cores/c1/" <<< "${OUT}" && grep -q "would shred the leftover .*token.txt.tmp" <<< "${OUT}"'
check "dry run: an unknown token file is skipped" 'grep -q "SKIP  ${D}/trading/other/paper/token/token.txt" <<< "${OUT}"'
check "dry run: no store made, every file still there" '[ ! -e "${OSA_KEYS_DB}" ] && [ -f ${D}/trading/webull/paper/token/token.txt ] && [ -f ${D}/trading/schwab/live/token/oauth.json ] && [ -f ${D}/trading/webull/paper/token/token.txt.tmp ]'
check "dry run: no value printed" '! grep -qE "${secrets}" <<< "${OUT}"'

# WEBULL_OPENAPI_TOKEN_DIR (follow-up review P7): its mode from --token-dir-mode or a paper/live folder, else SKIPPED
mkdir -p ${W}/td/plain ${W}/td/live
printf '%s\n%s\nNORMAL\n' "${T2}" "${EXP}" > ${W}/td/plain/token.txt; cp ${W}/td/plain/token.txt ${W}/td/live/token.txt
chmod 600 ${W}/td/plain/token.txt ${W}/td/live/token.txt
OUT=$(WEBULL_OPENAPI_TOKEN_DIR=${W}/td/plain "${MIG}" --dry-run --data ${D} --no-drsecrets 2>&1)
check "token dir: mode not in its path: skipped, not imported as paper" 'grep -q "SKIP  ${W}/td/plain/token.txt: WEBULL_OPENAPI_TOKEN_DIR.s mode" <<< "${OUT}" && ! grep -q "${W}/td/plain/token.txt.*webull/paper" <<< "${OUT}"'
OUT=$(WEBULL_OPENAPI_TOKEN_DIR=${W}/td/plain "${MIG}" --dry-run --data ${D} --no-drsecrets --token-dir-mode live 2>&1)
check "token dir: --token-dir-mode live maps it to webull/live/token" 'grep -q "${W}/td/plain/token.txt.*webull/live/token" <<< "${OUT}"'
OUT=$(WEBULL_OPENAPI_TOKEN_DIR=${W}/td/live "${MIG}" --dry-run --data ${D} --no-drsecrets 2>&1)
check "token dir: a live folder in its path maps it to webull/live/token" 'grep -q "${W}/td/live/token.txt.*webull/live/token" <<< "${OUT}" && ! grep -q "${W}/td/live/token.txt.*webull/paper" <<< "${OUT}"'
rm -rf ${W}/td

# a store that cannot be opened: the files stay
KS init < /dev/null > /dev/null
OUT=$(OSA_KEYS_DB_PASSWORD=wrong-password-7 "${MIG}" --data ${D} --no-drsecrets 2>&1); RC=$?
check "wrong store password: exit 1, every file left as it is" '[ ${RC} -eq 1 ] && grep -q "FAIL  ${D}/trading/webull/paper/token/token.txt -> webull/paper/token" <<< "${OUT}" && [ -f ${D}/trading/webull/paper/token/token.txt ] && [ -f ${D}/trading/webull/live/token/token.txt ] && [ -f ${D}/trading/schwab/live/token/oauth.json ] && [ -f ${D}/trading/webull/paper/token/token.txt.tmp ] && [ -f ${D}/cores/c1/trading/webull/paper/token/token.txt ]'
check "wrong store password: no value printed" '! grep -qE "${secrets}" <<< "${OUT}"'
rm -f "${OSA_KEYS_DB}" "${OSA_KEYS_DB%.ehd}.ehx"

# the run (the store is made with OSA_KEYS_DB_PASSWORD)
OUT=$("${MIG}" --data ${D} --no-drsecrets 2>&1); RC=$?
check "run exit 1 (an older copy with a different token is kept)" '[ ${RC} -eq 1 ] || { echo "${OUT}"; false; }'
check "run: imported, verified, shredded each" '[ "$(grep -c "^OK .*imported, verified, shredded" <<< "${OUT}")" = 3 ] && grep -q "older copy, the same token as webull/paper/token, shredded" <<< "${OUT}" && grep -q "leftover shredded" <<< "${OUT}"'
check "run: an older copy holding a different token is listed and kept (P7)" 'grep -q "^KEEP  ${D}/cores/c1/trading/webull/paper/token/token.txt" <<< "${OUT}" && [ -f ${D}/cores/c1/trading/webull/paper/token/token.txt ]'
check "run: the other plain files are gone (the lock file and the unknown file stay)" '[ ! -e ${D}/trading/webull/paper/token/token.txt ] && [ ! -e ${D}/trading/webull/live/token/token.txt ] && [ ! -e ${D}/trading/schwab/live/token/oauth.json ] && [ ! -e ${D}/cores/c2/trading/webull/paper/token/token.txt ] && [ ! -e ${D}/trading/webull/paper/token/token.txt.tmp ] && [ -e ${D}/trading/webull/paper/token/token.lock ] && [ -e ${D}/trading/other/paper/token/token.txt ]'
check "run: no value printed" '! grep -qE "${secrets}" <<< "${OUT}"'
ST=$(KS token status webull/paper/token webull/live/token schwab/live/oauth < /dev/null 2>&1)
check "the store has the tokens (expiry and status shown, never the token)" 'grep -q "webull/paper/token  set, expires .* status NORMAL" <<< "${ST}" && grep -q "webull/live/token  set, .*status PENDING" <<< "${ST}" && grep -q "schwab/live/oauth  set" <<< "${ST}" && ! grep -qE "${secrets}" <<< "${ST}"'
printf '%s\n%s\nNORMAL\n' "${T1}" "${EXP}" > ${W}/want.txt
check "the newest copy is the one kept (the paper token, not the core's older one)" 'KS token verify webull/paper/token ${W}/want.txt < /dev/null > /dev/null'
check "the store file holds no token in plain text" '! grep -aqE "${T1}|${T2}|${T4}" "${OSA_KEYS_DB}"'
check "the store folder is mode 700" '[ "$(stat -c %a ${W}/keys)" = 700 ]'
OUT=$("${MIG}" --data ${D} --no-drsecrets 2>&1); RC=$?
check "a second run: the kept copy never replaces a different token in the store" '[ ${RC} -eq 1 ] && grep -q "store already holds a different token" <<< "${OUT}" && [ -f ${D}/cores/c1/trading/webull/paper/token/token.txt ] && KS token verify webull/paper/token ${W}/want.txt < /dev/null > /dev/null'
rm -f ${D}/cores/c1/trading/webull/paper/token/token.txt
OUT=$("${MIG}" --data ${D} --no-drsecrets 2>&1); RC=$?
check "a second run: nothing to migrate" '[ ${RC} -eq 0 ] && grep -q "nothing to migrate" <<< "${OUT}"'
echo "== ${pass} passed, ${fail} failed"
[ ${fail} -eq 0 ]
