#!/bin/bash
# OSA's encrypted key store (python/osa_sip/osa_sip/keys, `python3 -m osa_sip.keys`) and the brokers' session tokens
# in it: the store CLI end to end on a scratch EPDB database with made-up values and fake KMS / vault CLIs
# (tests/keys_cli, shared with osa_prod's cpp/osa_keys), the Webull 2FA token at rest (tests.test_webull_token_store)
# and the OAuth tokens (tests.test_broker_oauth). No real key database is ever opened.
#   automate/tests/run_osa_key_store_tests.sh

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

set -u
REPO=$(cd "$(dirname "$0")/../.." && pwd)
export OSA_KEYS_DB=/nonexistent/osa_test_keys.ehd   # never the person's own key store
unset OSA_KEYS_DB_PASSWORD OSA_KEYS_KEY_FILE OSA_KEYS_PASSWORD_FILE OSA_KEYS_RSA OSA_KEYS_SMARTCARD
W=$(mktemp -d "${TMPDIR:-/tmp}/osa_key_store_tests.XXXXXX") || exit 1
trap 'rm -rf "${W}"' EXIT
printf '#!/bin/bash\nPYTHONPATH="%s/python/osa_sip" exec python3 -m osa_sip.keys "$@"\n' "${REPO}" > "${W}/osa_keys_py"
chmod 700 "${W}/osa_keys_py"
rc=0
echo "== store CLI (tests/keys_cli/test_keys_cli.sh)"
bash "${REPO}/python/osa_sip/tests/keys_cli/test_keys_cli.sh" "${W}/osa_keys_py" "${REPO}/python/osa_sip/tests/keys_cli/fakes" || rc=1
echo "== session tokens (unittest)"
( cd "${REPO}/python/osa_sip" && python3 -m unittest tests.test_webull_token_store tests.test_broker_oauth ) || rc=1
[ ${rc} -eq 0 ] && echo "== all passed" || echo "== FAILED"
exit ${rc}
