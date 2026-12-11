#!/bin/bash
# Tests of the data-flag gate in this repo's trading wrappers (osa_data_flags.sh osa_dev_trading_gate): on the
# production core, automate/osa_trader.sh, osa_manual_trade_gui.sh and osa_steps/manual_flatten.sh run a command
# that writes trading/ only when flags/writers/trading lets this repo, and load the Webull keys only when that flag
# names it. A copy of the wrappers runs in a temporary repo named osa_public with stub key loaders and a stub
# Python that prints what it was given (test data only: no real key is read, nothing reaches a broker).

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

set -u
REPO=$(cd "$(dirname "$0")/../.." && pwd)
T=$(mktemp -d)
trap 'rm -rf "${T}"' EXIT
pass=0; fail=0
ok() { if [ "$2" == "$3" ]; then echo "ok   $1"; pass=$((pass + 1)); else echo "FAIL $1: got '$2', want '$3'"; fail=$((fail + 1)); fi; }

F="${T}/osa_public"
mkdir -p "${F}/automate/osa_steps" "${F}/bash/env" "${F}/python/osa_sip" "${T}/data/flags/writers" "${T}/home"
for f in osa_trader.sh osa_manual_trade_gui.sh osa_data_flags.sh osa_core_env.sh osa_steps/manual_flatten.sh \
         osa_steps/_lib.sh; do
    cp "${REPO}/automate/${f}" "${F}/automate/${f}"
done
cp "${REPO}/bash/env/set_vars.sh" "${F}/bash/env/set_vars.sh"
# stub key loaders: test values only
printf 'export WEBULL_PAPER_APP_KEY=stub-paper-key\n' > "${F}/automate/osa_keys.sh"
printf 'true\n' > "${F}/automate/osa_trader_switches.sh"
printf 'true\n' > "${F}/automate/osa_market_keys.sh"
cat > "${T}/py" <<'PY'
#!/bin/bash
echo "RAN key=${WEBULL_PAPER_APP_KEY:-none}"
exit 0
PY
chmod +x "${T}/py"

run() {     # run WRAPPER ARGS... -> the RAN line (or nothing) plus INFO lines
    env -i HOME="${T}/home" PATH=/usr/bin:/bin OSA_PUBLIC_REPO="${F}" OSAdata="${T}/data" OSA_PROC_ASK=off \
        OSA_TRADER_PYTHON="${T}/py" OSA_PYTHON="${T}/py" OSA_UPLOAD=0 ${OSA_CORE:+OSA_CORE=${OSA_CORE}} \
        WEBULL_PAPER_APP_KEY=${INHERIT:-} bash "${F}/automate/$1" "${@:2}" 2>&1
}
ran() { grep -o 'RAN key=.*' <<< "$1"; }

# 1. the flag names osa_prod only (the live box today): no trading command, no keys
echo osa_prod > "${T}/data/flags/writers/trading"
out=$(run osa_trader.sh cycle --mode paper)
ok "trader cycle refused when trading is osa_prod's" "$(ran "${out}")" ""
ok "trader cycle refusal says why" "$(grep -c 'not run by osa_public' <<< "${out}")" "1"
out=$(run osa_trader.sh cycle --mode dry_run)
ok "trader dry_run cycle refused too (it writes the main trading/)" "$(ran "${out}")" ""
for c in flatten manual manual-cancel kill unkill fast-worker report; do
    out=$(run osa_trader.sh ${c} --mode paper)
    ok "trader ${c} refused" "$(ran "${out}")" ""
done
out=$(run osa_trader.sh check --mode paper)
ok "trader check (read-only) runs, with no Webull keys" "$(ran "${out}")" "RAN key=none"
out=$(INHERIT=stub-inherited run osa_trader.sh status --mode paper)
ok "trader status: inherited Webull keys dropped" "$(ran "${out}")" "RAN key=none"
out=$(run osa_manual_trade_gui.sh --mode paper)
ok "manual window refused" "$(ran "${out}")" ""
out=$(run osa_manual_trade_gui.sh cancel X1 --mode paper)
ok "manual cancel refused" "$(ran "${out}")" ""
out=$(run osa_manual_trade_gui.sh list --mode paper)
ok "manual list (read-only) runs with no keys" "$(ran "${out}")" "RAN key=none"
out=$(run osa_steps/manual_flatten.sh --day 2026-11-13 --stale-prefix osa261112 AAA:1)
ok "manual_flatten step refused (exit 3)" "$(ran "${out}")" ""
run osa_steps/manual_flatten.sh --day 2026-11-13 --stale-prefix osa261112 AAA:1 > /dev/null
ok "manual_flatten step exit code" "$?" "3"
ok "the refusal is logged" "$(grep -c 'osa_public osa_sip_trader write:trading skipped' "${T}/data/flags/data_updates.log")" "1"

# 2. the flag names osa_public: everything runs with the keys
echo "osa_prod osa_public" > "${T}/data/flags/writers/trading"
out=$(run osa_trader.sh cycle --mode paper)
ok "trader cycle runs when the flag names osa_public, with keys" "$(ran "${out}")" "RAN key=stub-paper-key"
out=$(run osa_manual_trade_gui.sh --mode paper)
ok "manual window runs with keys" "$(ran "${out}")" "RAN key=stub-paper-key"
out=$(run osa_steps/manual_flatten.sh --dry-run --day 2026-11-13 --stale-prefix osa261112 AAA:1)
ok "manual_flatten step runs with keys" "$(ran "${out}")" "RAN key=stub-paper-key"

# 3. no flag file: the gate allows the job (osa_data_gate's rule), but the production keys still need the flag
rm -f "${T}/data/flags/writers/trading"
out=$(run osa_trader.sh cycle --mode dry_run)
ok "no flag: dry_run cycle runs, no keys" "$(ran "${out}")" "RAN key=none"
run osa_steps/manual_flatten.sh --dry-run --day 2026-11-13 --stale-prefix osa261112 AAA:1 > /dev/null
ok "no flag: manual_flatten step refused (needs the flag)" "$?" "3"

# 4. OSA_CORE=main is the production core too
echo osa_prod > "${T}/data/flags/writers/trading"
out=$(OSA_CORE=main run osa_trader.sh cycle --mode paper)
ok "OSA_CORE=main: refused" "$(ran "${out}")" ""
# a production-core name in OSA_CORE with OSA_DATA still the main root is not a dev core
out=$(env -i HOME="${T}/home" PATH=/usr/bin:/bin OSA_PUBLIC_REPO="${F}" OSAdata="${T}/data" OSA_PROC_ASK=off \
      OSA_CORE=public OSA_CORE_MAIN_DATA="${T}/data" OSA_DATA="${T}/data" \
      bash -c '. "$1/automate/osa_data_flags.sh"; osa_dev_trading_gate osa_sip_trader 0; echo "rc=$? keys=${OSA_DEV_WEBULL_KEYS}"' \
      x "${F}" | tail -1)
ok "OSA_CORE set but OSA_DATA the main root: gated" "${out}" "rc=1 keys=0"
out=$(env -i HOME="${T}/home" PATH=/usr/bin:/bin OSA_PUBLIC_REPO="${F}" OSAdata="${T}/data" OSA_PROC_ASK=off \
      OSA_CORE=devx OSA_CORE_MAIN_DATA="${T}/data" OSA_DATA="${T}/data/cores/devx" \
      bash -c '. "$1/automate/osa_data_flags.sh"; osa_dev_trading_gate osa_sip_trader 0; echo "rc=$? keys=${OSA_DEV_WEBULL_KEYS}"' \
      x "${F}" | tail -1)
ok "a dev core on its own root: go, its own keys" "${out}" "rc=0 keys=1"

echo "${pass} passed, ${fail} failed"
[ ${fail} -eq 0 ]
