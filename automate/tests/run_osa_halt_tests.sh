#!/bin/bash
# Tests of automate/osa_trader.sh halt (docs/safeguards.md; review 12/10 PI2-1, 12/11 decision D1) on a scratch data
# folder, no network, no key: every switch off first (the real broker/live_switch.py module), then for a live halt of
# Webull / all the live trader's kill (here a stub osa_sip_trader.py that records its arguments and the data root);
# OSA_HALT_NO_CANCEL=1 and a paper-only / other-broker halt run no kill; a failed kill exits 5; the printed text names
# KILL_live and the resume steps (unkill --mode live, then the switch's typed confirm).
#   automate/tests/run_osa_halt_tests.sh

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

set -u
REPO=$(cd "$(dirname "$0")/../.." && pwd)
W=$(mktemp -d "${TMPDIR:-/tmp}/osa_halt.XXXXXX") || exit 1
trap 'rm -rf "${W}"' EXIT
pass=0; fail=0
check() { if eval "$2"; then echo "ok   $1"; pass=$((pass + 1)); else echo "FAIL $1"; fail=$((fail + 1)); fi; }

# a repo copy: the real osa_trader.sh and live_switch module, stubs for the environment and the trader program
F=${W}/repo; D=${W}/data
mkdir -p ${F}/automate ${F}/bash/env ${F}/python/osa_sip ${D}/trading ${W}/home
cp ${REPO}/automate/osa_trader.sh ${F}/automate/
ln -s ${REPO}/python/osa_sip/osa_sip ${F}/python/osa_sip/osa_sip
printf 'export OSAdata=${OSAdata:-${OSA_DATA}}\nexport OSA_PYTHON_HOME=${OSA_PYTHON_HOME:-${OSA_PUBLIC_REPO}/python}\n' > ${F}/bash/env/set_vars.sh
printf 'return 0\n' > ${F}/automate/osa_core_env.sh
printf 'osa_dev_trading_gate() { return 0; }\n' > ${F}/automate/osa_data_flags.sh
: > ${F}/automate/osa_market_keys.sh
cat > ${F}/python/osa_sip/osa_sip_trader.py <<'PY'
import os, sys
with open(os.path.join(os.environ['OSA_DATA'], 'trader_args'), 'a') as f:
    f.write('ARGS=%s DATA=%s KEY=%s\n' % (' '.join(sys.argv[1:]), os.environ.get('OSAdata'),
                                          'set' if os.environ.get('WEBULL_LIVE_APP_KEY') else 'none'))
if os.environ.get('STUB_NOKILL') != '1':        # the real kill trips trading/KILL_live
    os.makedirs(os.path.join(os.environ['OSA_DATA'], 'trading'), exist_ok=True)
    open(os.path.join(os.environ['OSA_DATA'], 'trading', 'KILL_live'), 'w').write('{}')
print('kill switch tripped: %s' % sys.argv[-1])
sys.exit(int(os.environ.get('STUB_RC', '0')))
PY
E=(env -i HOME=${W}/home PATH=/usr/bin:/bin TZ=America/New_York OSA_DATA=${D} OSA_UPLOAD=0
   WEBULL_LIVE_APP_KEY=MADE-UP-LIVE-KEY-QQQ)
swon() { printf '{"switches":{"webull":{"live":"on","paper":"on"},"alpaca":{"live":"view"}}}' > ${D}/trading/live_switches.json; }
lv() { jq -r "[.switches[].live] | unique | join(\",\")" ${D}/trading/live_switches.json; }

# 1 a live halt: switches off, then the kill on the same data root
swon; rm -f ${D}/trader_args
OUT=$("${E[@]}" bash ${F}/automate/osa_trader.sh halt 2>&1); rc=$?
check "halt: exit 0, every live switch off" '[ ${rc} -eq 0 ] && grep -q "^HALTED" <<< "${OUT}" && [ "$(lv)" = off ]'
check "  then the live trader's kill runs (kill --mode live) on the same data root" \
  'grep -q "^ARGS=kill --mode live --reason halt DATA=${D} " ${D}/trader_args'
check "  the switches went off before the kill (its output comes after HALTED)" \
  '[ "$(grep -n "^HALTED" <<< "${OUT}" | cut -d: -f1)" -lt "$(grep -n "cancelling the live trader" <<< "${OUT}" | cut -d: -f1)" ]'
check "  the text names KILL_live and the resume steps (unkill --mode live, then the typed confirm)" \
  'grep -q "trips the live kill switch (trading/KILL_live)" <<< "${OUT}" && grep -q "To resume live: osa_trader.sh unkill --mode live, then the switch with its typed confirm" <<< "${OUT}" && grep -q "KILL_live is tripped. To resume live: osa_trader.sh unkill --mode live" <<< "${OUT}"'
check "  the kill output is shown" 'grep -q "  trader: kill switch tripped" <<< "${OUT}"'
check "  no key value in the output" '! grep -q "MADE-UP-LIVE-KEY" <<< "${OUT}"'

check "  trading/KILL_live tripped (by the kill)" '[ -e ${D}/trading/KILL_live ]'
rm -f ${D}/trading/KILL_live
# a DEV repo whose kill wrote nothing (osa_dev_trading_gate: exit 0, no KILL_live): no "tripped" claim
swon; rm -f ${D}/trader_args
OUT=$("${E[@]}" STUB_NOKILL=1 bash ${F}/automate/osa_trader.sh halt 2>&1); rc=$?
check "the kill wrote no KILL_live: a NOTE, not \"KILL_live is tripped\"" \
  '[ ${rc} -eq 0 ] && grep -q "^NOTE     the live kill did not trip" <<< "${OUT}" && ! grep -q "KILL_live is tripped" <<< "${OUT}"'

# 2 halt all --mode all (the HALT button's command): paper off too, the kill runs
swon; rm -f ${D}/trader_args
OUT=$("${E[@]}" bash ${F}/automate/osa_trader.sh halt all --mode all --by test --reason "button" 2>&1); rc=$?
check "halt all --mode all: exit 0, paper off too, the kill runs with the reason" \
  '[ ${rc} -eq 0 ] && [ "$(jq -r .switches.webull.paper ${D}/trading/live_switches.json)" = off ] && grep -q "^ARGS=kill --mode live --reason halt: button" ${D}/trader_args'
check "  and names both resume steps (live and paper)" 'grep -q "unkill --mode live" <<< "${OUT}" && grep -q "To resume paper" <<< "${OUT}"'

# 3 no kill: OSA_HALT_NO_CANCEL=1, a paper-only halt, another broker
swon; rm -f ${D}/trader_args
OUT=$("${E[@]}" OSA_HALT_NO_CANCEL=1 bash ${F}/automate/osa_trader.sh halt 2>&1); rc=$?
check "OSA_HALT_NO_CANCEL=1: switches off, no kill" '[ ${rc} -eq 0 ] && [ "$(lv)" = off ] && [ ! -e ${D}/trader_args ] && ! grep -q "cancelling the live trader" <<< "${OUT}"'
swon
OUT=$("${E[@]}" bash ${F}/automate/osa_trader.sh halt --mode paper 2>&1); rc=$?
check "a paper-only halt: no live kill, no unkill text, the paper confirm named" \
  '[ ${rc} -eq 0 ] && [ ! -e ${D}/trader_args ] && ! grep -q "unkill" <<< "${OUT}" && grep -q "To resume paper" <<< "${OUT}"'
OUT=$("${E[@]}" bash ${F}/automate/osa_trader.sh halt alpaca 2>&1); rc=$?
check "a halt of another broker (alpaca): no Webull kill" '[ ${rc} -eq 0 ] && [ ! -e ${D}/trader_args ]'

# 4 the kill fails: exit 5, the switches are off all the same
swon
OUT=$("${E[@]}" STUB_RC=1 bash ${F}/automate/osa_trader.sh halt 2>&1); rc=$?
check "a failed cancel step: exit 5, FAILED printed, every live switch off" \
  '[ ${rc} -eq 5 ] && grep -q "^FAILED   the cancel step ended with code 1" <<< "${OUT}" && [ "$(lv)" = off ] && ! grep -q "KILL_live is tripped" <<< "${OUT}"'

# 5 the Tk HALT button runs osa_trader.sh halt all --mode all on its data root (manual_gui.run_halt)
PY=$(cd ${REPO}/python/osa_sip && HOME=${W}/home python3 - "${F}" "${D}" <<'PYT'
import sys
from pathlib import Path
from types import SimpleNamespace
from osa_sip import manual_gui
seen = {}
def runner(argv, env, timeout):
    seen.update(argv=argv, data=env.get('OSA_DATA'), timeout=timeout)
    return SimpleNamespace(returncode=5, stdout='HALTED: ...\nFAILED   the cancel step ended with code 1', stderr='')
rc, text = manual_gui.run_halt(sys.argv[2], runner=runner, repo=Path(sys.argv[1]))
ok = (seen['argv'][:5] == [sys.argv[1] + '/automate/osa_trader.sh', 'halt', 'all', '--mode', 'all']
      and seen['data'] == sys.argv[2] and seen['timeout'] >= 300 and rc == 5 and 'FAILED' in text)
print('yes' if ok else 'no %r' % seen)
PYT
)
check "the Tk HALT button: osa_trader.sh halt all --mode all on its root, exit 5 passed on (${PY})" '[ "${PY}" = yes ]'

echo "osa_halt: ${pass} passed, ${fail} failed"
[ ${fail} -eq 0 ]
