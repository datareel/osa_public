#!/bin/bash
# The plaintext key rule (owner 12/10/2026: "Nothing can stay plain text for keys."), FAILS on any plaintext key path:
#
#  1. repo scan (every tracked and new file: code, configs, docs and their examples; the third-party sources and the test
#     fixtures that assert the refusals are left out): a configured "key_file": "..." setting, a plain AI key file path
#     (.config/osa/*api_key), a secrets.env / news_keys.env reader, OSA_NEWS_ENV_FILE, DRSECRETS_ENV, the old plain
#     env loader drsecrets_env.sh. A line that names such a path only to refuse it carries the marker plain-key-refusal;
#     the migration tool, the refusal helpers and the key docs that explain the migration are allowed by name.
#  2. runtime: each loader refuses a plaintext key file with the migration command (no silent fallback): the AI core key
#     gate (osa_core keygate: the old ~/.config/osa/anthropic_api_key, agent.key_file, even with the key in the
#     environment), the news keys (osa_news_hot keys names news_keys.env as refused, never reads it), osa_alert_push.sh
#     (a key in alerts.env), osa_setup.sh check; the env key alone passes. osa_public: the Python twins.
# Made-up values only, a scratch HOME; never ~/osa_data, ~/.config or the secrets store.
#   automate/tests/run_osa_no_plain_keys_tests.sh

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

set -u
REPO=$(cd "$(dirname "$0")/../.." && pwd)
export OSA_KEYS_DB=/nonexistent/osa_test_keys.ehd   # never the person's own key store
W=$(mktemp -d "${TMPDIR:-/tmp}/osa_no_plain_keys.XXXXXX") || exit 1
trap 'rm -rf -- "${W:?}"' EXIT
pass=0; fail=0
ok()  { echo "ok   $1"; pass=$((pass + 1)); }
bad() { echo "FAIL $1"; fail=$((fail + 1)); }
check() { if eval "$2"; then ok "$1"; else bad "$1"; fi; }

# ---------------------------------------------------------------- 1. the repo scan
PATTERNS='["'"'"']key_file["'"'"'][[:space:]]*:[[:space:]]*["'"'"'][^"'"'"']+|\.config/osa/[A-Za-z0-9_.-]*api_key|secrets\.env|news_keys\.env|OSA_NEWS_ENV_FILE|DRSECRETS_ENV|drsecrets_env'
ALLOW_FILES='^(automate/osa_key_files_migrate\.sh|cpp/osa_cores/plain_keys\.h|python/osa_sip/osa_sip/cores/plain_keys\.py|docs/keys\.md|docs/DEPLOYMENT_KEYS\.md|docs/automation/osa_keys\.md|osa_prod/docs/keys\.md|osa_prod/docs/DEPLOYMENT_KEYS\.md|osa_prod/automate/osa_key_files_migrate\.sh|osa_prod/cpp/osa_cores/plain_keys\.h)$'
# test fixtures that assert the refusals, and third-party sources
SKIP_PATHS='(^|/)(tests?|3plibs|third_party)/|(^|/)test_[^/]*$|_test\.(cpp|py|sh)$'
cd "${REPO}" || exit 1
git ls-files -co --exclude-standard 2> /dev/null | grep -vE "${SKIP_PATHS}" | grep -vE "${ALLOW_FILES}" > ${W}/files
nfiles=$(wc -l < ${W}/files)
: > ${W}/hits
while IFS= read -r f; do
    [ -f "${f}" ] || continue
    grep -IHnE "${PATTERNS}" -- "${f}" 2> /dev/null | grep -v 'plain-key-refusal' | grep -vE '^[^:]+\.manifest:[0-9]+:never ' >> ${W}/hits
done < ${W}/files
if [ -s ${W}/hits ]; then
    bad "repo scan: $(wc -l < ${W}/hits) plaintext key path(s) in ${nfiles} files (path:line; move the key to the store, or mark a refusal line plain-key-refusal):"
    cut -c1-220 ${W}/hits | sed 's/^/     /' | head -60
else ok "repo scan: no plaintext key path in ${nfiles} files"; fi
check "the old plain env loader is gone" "[ ! -e automate/setup/drsecrets_env.sh ]"
check "the migration tool is there" "[ -x automate/osa_key_files_migrate.sh ] && grep -q -- '--dry-run' automate/osa_key_files_migrate.sh"
check "the drsecrets map has the AI key groups" "bash automate/drsecrets.sh groups 2> /dev/null | grep -qE '^anthropic +ANTHROPIC_API_KEY +3 +osa/anthropic/ai/trader' && bash automate/drsecrets.sh groups 2> /dev/null | grep -qE '^gemini +GEMINI_API_KEY +3 +osa/gemini/ai/trader'"
if [ -f automate/osa_config_sync.manifest ]; then
    check "config sync never copies a plain key file" "grep -qE '^never +\.config/osa/news_keys\.env' automate/osa_config_sync.manifest && grep -qE '^never +\.config/osa/\*_api_key' automate/osa_config_sync.manifest && ! grep -qE '^(file|pair) .*(news_keys\.env|secrets\.env|api_key)' automate/osa_config_sync.manifest"
fi
# broker keys only through osa::keys::live_key() (12/10/2026, as OOA, reference item 6): no broker header reads an app
# key / secret / OAuth client id or secret straight from the environment
if ls cpp/osa_trader/broker_*.h > /dev/null 2>&1; then
    BK='(getenv|http::env|E)\([^)]*(_KEY_ID|APP_KEY|APP_SECRET|_SECRET|CLIENT_ID|CLIENT_SECRET)'
    check "C++ brokers read keys only through keys::live_key() (no getenv of a key)" "! grep -nE '${BK}' cpp/osa_trader/broker_*.h"
    check "C++ brokers call keys::live_key()" "grep -q 'keys::live_key(' cpp/osa_trader/broker_alpaca.h && grep -q 'keys::live_key(' cpp/osa_trader/broker_webull.h && grep -q 'keys::live_key(' cpp/osa_trader/broker_http.h && grep -q 'http::key(\"SCHWAB_APP_KEY' cpp/osa_trader/broker_schwab.h && grep -q 'http::key(\"TRADESTATION_CLIENT_ID' cpp/osa_trader/broker_tradestation.h"
fi
# a scan that finds: the patterns catch a planted plain key path (made-up file in the scratch folder)
printf '{"agent": {"key_file": "~/.config/osa/x_api_key"}}\n' > ${W}/plant.json
if grep -qE "${PATTERNS}" ${W}/plant.json; then ok "the scan patterns catch a planted key_file setting"; else bad "the scan patterns catch a planted key_file setting"; fi

# ---------------------------------------------------------------- 2. runtime refusals (scratch HOME, made-up values)
for v in $(env | sed -n 's/^\(OSA[A-Za-z0-9_]*\|ANTHROPIC_API_KEY\|GEMINI_API_KEY\|DRSECRETS_[A-Z_]*\|OSAdata\)=.*/\1/p'); do unset "${v}"; done
export HOME=${W}/home TZ=America/New_York
D=${W}/osa_data; C=${HOME}/.config/osa
mkdir -p ${C} ${D}/cores/ai ${D}/cores/kf
cat > ${D}/cores/registry.json <<'J'
{"version": 1, "production": "public", "cores": {"public": {"owner": "", "node": ""}, "ai": {"owner": "", "node": ""}, "kf": {"owner": "", "node": ""}}}
J
echo '{"name": "ai", "agent": {"enabled": true, "backend": "api", "model": "m"}}' > ${D}/cores/ai/core.json
echo '{"name": "kf", "agent": {"enabled": true, "backend": "claude_code", "auth": "cli", "key_file": "~/.config/osa/kf_api_key"}}' > ${D}/cores/kf/core.json
FAKE=MADE-UP-KEY-4242
if [ -f cpp/osa_cores/osa_core.cpp ] && [ ! -x cpp/bin/osa_core ]; then bad "cpp/bin/osa_core is not built (runtime gate checks)"
elif [ -x cpp/bin/osa_core ]; then
    gate() { ( export OSA_DATA=${D} OSAdata=${D}; "${REPO}/cpp/bin/osa_core" keygate "$@" ) 2>&1; }
    out=$(ANTHROPIC_API_KEY=${FAKE} gate ai); check "C++ gate: env key alone passes" "[ \"\${out}\" == ok ]"
    out=$(gate ai); check "C++ gate: no key = no API key" "[ \"\${out}\" == 'no API key' ]"
    printf '%s\n' "${FAKE}" > ${C}/anthropic_api_key; chmod 600 ${C}/anthropic_api_key
    out=$(ANTHROPIC_API_KEY=${FAKE} gate ai)
    check "C++ gate: old key file refused even with the env key (names the migration)" "grep -q '^plaintext key file refused (old key file): ${C}/anthropic_api_key; .*automate/osa_key_files_migrate.sh --dry-run' <<< \"\${out}\""
    check "C++ gate: the refusal prints no value" "! grep -q '${FAKE}' <<< \"\${out}\""
    rm -f ${C}/anthropic_api_key
    out=$(gate kf); check "C++ gate: agent.key_file refused (even with auth cli)" "grep -q '^plaintext key file refused (agent.key_file): ${C}/kf_api_key' <<< \"\${out}\""
fi
if [ -x cpp/bin/osa_news_hot ]; then
    printf 'FINNHUB_API_KEY=%s\n' "${FAKE}" > ${C}/news_keys.env; chmod 600 ${C}/news_keys.env
    out=$(cd ${W} && OSA_DATA=${D} OSAdata=${D} DRSECRETS_DIR=${W}/nostore timeout 60 "${REPO}/cpp/bin/osa_news_hot" keys 2>&1)
    check "C++ news keys: news_keys.env named as refused, never read" "grep -q 'plaintext key file refused: ${C}/news_keys.env; .*osa_key_files_migrate.sh' <<< \"\${out}\" && ! grep -q '${FAKE}' <<< \"\${out}\" && ! grep -qE '^FINNHUB_API_KEY .* yes +(yes|no) *\$' <<< \"\${out}\""
    rm -f ${C}/news_keys.env
fi
if [ -f automate/osa_alert_push.sh ]; then
    printf 'OSA_PUSHOVER_TOKEN=%s\n' "${FAKE}" > ${W}/alerts.env
    out=$(OSA_ALERT_ENV=${W}/alerts.env OSA_PUSHOVER_URL=http://127.0.0.1:9/none bash automate/osa_alert_push.sh <<< "test" 2>&1); rc=$?
    check "osa_alert_push.sh: a key in alerts.env refuses the file" "[ ${rc} -eq 1 ] && grep -q 'plaintext key refused in ${W}/alerts.env' <<< \"\${out}\" && ! grep -q '${FAKE}' <<< \"\${out}\""
fi
if [ -f automate/setup/osa_setup.sh ]; then
    : > ${C}/secrets.env
    out=$(bash automate/setup/osa_setup.sh check --no-build --data ${D} 2>&1)
    check "osa_setup.sh check: a plain secrets.env is refused" "grep -q 'no plaintext key file: ${C}/secrets.env is refused (automate/osa_key_files_migrate.sh' <<< \"\${out}\""
    rm -f ${C}/secrets.env
fi
# osa_public: the Python twins
PY=python/osa_sip
if [ -f ${PY}/osa_sip/cores/plain_keys.py ]; then
    printf '%s\n' "${FAKE}" > ${C}/anthropic_api_key; chmod 600 ${C}/anthropic_api_key
    out=$(cd ${PY} && OSA_DATA=${D} OSAdata=${D} OSA_DEV_DATA=${D} ANTHROPIC_API_KEY=${FAKE} python3 -m osa_sip.cores.registry keygate ai 2>&1)
    check "Python gate: old key file refused even with the env key" "grep -q '^plaintext key file refused (old key file): ${C}/anthropic_api_key; .*osa_key_files_migrate.sh' <<< \"\${out}\" && ! grep -q '${FAKE}' <<< \"\${out}\""
    rm -f ${C}/anthropic_api_key
    out=$(cd ${PY} && OSA_DATA=${D} OSAdata=${D} OSA_DEV_DATA=${D} ANTHROPIC_API_KEY=${FAKE} python3 -m osa_sip.cores.registry keygate ai 2>&1)
    check "Python gate: env key alone passes" "[ \"\${out}\" == ok ]"
    printf 'FINNHUB_API_KEY=%s\n' "${FAKE}" > ${C}/news_keys.env; chmod 600 ${C}/news_keys.env
    out=$(cd python/osa_news && OSA_NEWS_ENV_FILE=1 python3 -c 'from osa_news.secrets import Secrets; import logging; logging.basicConfig(); print(repr(Secrets().get("FINNHUB_API_KEY")))' 2>&1)
    check "Python news: news_keys.env refused, never read" "grep -q 'plaintext key file refused (news keys): ${C}/news_keys.env' <<< \"\${out}\" && grep -qx \"''\" <<< \"\${out}\" && ! grep -q '${FAKE}' <<< \"\${out}\""
    rm -f ${C}/news_keys.env
fi

echo "${pass} passed, ${fail} failed"
[ ${fail} -eq 0 ]
