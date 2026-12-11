#!/bin/bash
# The C++ Webull broker (cpp/osa_trader/broker_webull.h, webull_sign.h) against the Python SDK broker it replaced,
# offline (cpp/bin/osa_webull_test): the SDK's own signed requests (fake key / secret, fixed time and nonce) and two
# scripted sessions (paper: every call incl. a 429 retry, pages, a refused place, a refused cancel re-read; live: the
# 2FA token pending then approved, 500 / 401 / 403 / 429 answers, the read-only refusals) answered as the Python
# broker answered them (recorded 11/20 from python/osa_webull through bridge.answer), and the 2FA token at rest
# (12/10: in the encrypted store, a test store in memory here; a plain token.txt refused; the lock in a private
# folder in /dev/shm). Never a network call, never the person's key store.
#   automate/tests/run_osa_webull_tests.sh

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

REPO=$(cd "$(dirname "$0")/../.." && pwd)
BIN=${REPO}/cpp/bin/osa_webull_test
FX=${REPO}/automate/tests/webull
[ -x "${BIN}" ] || { echo "FAIL ${BIN} is not built (build cpp first)"; exit 1; }
W=$(mktemp -d); export OSA_RUNTIME_DIR=/dev/shm/osa-webull-test-$$; trap 'rm -rf "${W}" "${OSA_RUNTIME_DIR}"' EXIT
export OSA_KEYS_DB=${W}/no_keys_db.ehd        # never the person's own key store
rc=0
"${BIN}" sign "${FX}" || rc=1
for n in 1 2; do mkdir -p "${W}/${n}"; env -u WEBULL_PAPER_ACCOUNT_ID "${BIN}" broker "${FX}" ${n} "${W}/${n}" 2>/dev/null || rc=1; done
mkdir -p "${W}/t"; env -u WEBULL_LIVE_APP_KEY -u WEBULL_LIVE_APP_SECRET "${BIN}" tokens "${W}/t" 2>/dev/null || rc=1
[ ${rc} -eq 0 ] && echo "== webull tests: all equal" || echo "== webull tests: FAILED"
exit ${rc}
