#!/bin/bash
# Tests of automate/osa_steps/halt_paper.sh's flat check on fakes only (scratch steps folder, a fake crontab, trader,
# trader manager and core tool; the node gate is /bin/true): a failed or unreadable check refuses (exit 2, fails
# closed), a flat account goes on, open positions refuse, and --allow-open halts anyway.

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
mkdir -p "${T}/bin"
printf '#!/bin/bash\n[ "$1" = -l ] && exit 0; cat > /dev/null; exit 0\n' > "${T}/bin/crontab"
printf '#!/bin/bash\nexit 1\n' > "${T}/bin/mgr"
printf '#!/bin/bash\nexit 1\n' > "${T}/bin/coretool"
printf '#!/bin/bash\necho "ERROR: broker down"; exit 1\n' > "${T}/bin/trader_error"
printf '#!/bin/bash\necho "paper: something else"; exit 0\n' > "${T}/bin/trader_garbled"
printf '#!/bin/bash\necho "paper: account X, settled cash 1, 0 positions, kill switch clear"; echo "  open orders at Webull: 0"\n' > "${T}/bin/trader_flat"
printf '#!/bin/bash\necho "paper: account X, settled cash 1, 2 positions, kill switch clear"; echo "  open orders at Webull: 1"\n' > "${T}/bin/trader_open"
chmod +x "${T}"/bin/*
run() {   # run TRADER [ARGS...] -> the exit code
    local t=$1; shift
    PATH="${T}/bin:${PATH}" OSA_STEPS_DIR="${T}/steps" OSA_STEPS_CORE_TOOL="${T}/bin/coretool" \
        OSA_STEPS_NOW="2026-12-10 12:00" DRTRADE_GATE=/bin/true OSA_STEPS_TRADER="${T}/bin/trader_${t}" \
        OSA_STEPS_TRADER_MANAGER="${T}/bin/mgr" OSA_STEP_RESULTS= bash "${REPO}/automate/osa_steps/halt_paper.sh" \
        --cores none "$@" > "${T}/out" 2>&1
    echo $?
}
ok "a failed flat check refuses" "$(run error)" 2
ok "an unreadable flat check refuses" "$(run garbled)" 2
ok "open positions refuse" "$(run open)" 2
ok "a flat account halts" "$(run flat)" 0
ok "a failed flat check with --allow-open halts" "$(run error --allow-open)" 0
echo "halt_paper: ${pass} passed, ${fail} failed"
[ ${fail} -eq 0 ]
