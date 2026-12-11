#!/bin/bash
# OSA's encrypted key store (cpp/osa_keys, a port of OOA's src/keys; owner 12/10/2026): the C++ tests on scratch EPDB
# databases (cpp/bin/osa_keys_test) and `osa_keystore` end to end with the made-up cloud CLIs
# (cpp/osa_keys/tests/test_keys_cli.sh, cpp/osa_keys/tests/fakes/). Made-up values only; never the person's own key
# store (OSA_KEYS_DB=/nonexistent/osa_test_keys.ehd; each test makes its own scratch store). Skipped parts say so when epdb_auth_tool is not installed.
#   automate/tests/run_osa_keys_tests.sh

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

REPO=$(cd "$(dirname "$0")/../.." && pwd)
for b in osa_keys_test osa_keystore; do [ -x "${REPO}/cpp/bin/${b}" ] || { echo "FAIL ${REPO}/cpp/bin/${b} is not built"; exit 1; }; done
W=$(mktemp -d "${TMPDIR:-/tmp}/osa_keys_tests.XXXXXX") || exit 1
trap 'rm -rf "${W}"' EXIT
export TMPDIR=${W} OSA_KEYS_DB=/nonexistent/osa_test_keys.ehd
unset OSA_KEYS_DB_PASSWORD OSA_KEYS_KEY_FILE OSA_KEYS_PASSWORD_FILE OSA_KEYS_RSA OSA_KEYS_SMARTCARD
rc=0
"${REPO}/cpp/bin/osa_keys_test" || rc=1
bash "${REPO}/cpp/osa_keys/tests/test_keys_cli.sh" "${REPO}/cpp/bin/osa_keystore" "${REPO}/cpp/osa_keys/tests/fakes" || rc=1
[ ${rc} -eq 0 ] && echo "== osa_keys tests: all passed" || echo "== osa_keys tests: FAILED"
exit ${rc}
