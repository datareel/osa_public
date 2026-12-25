#!/bin/bash
# SPDX-License-Identifier: GPL-3.0-or-later
# etc/sip_plan.json reaches every program that writes the SIP plan files (docs/sip_plan.md "One entry"): each source
# that calls sip::run_plan without the pool stage (which writes nothing) must call apply_plan_settings. A new caller
# that forgets it would write the old OSA's scale-in columns after the takeover.
repo="${1:?usage: test_sip_plan_wiring.sh REPO}"
bad=0
n=0
while IFS= read -r f; do
  case "$f" in */data/sip/sip_run.cpp | */data/sip/sip_run.h) continue ;; esac
  if grep -q 'pool_requests' "$f" && ! grep -q 'apply_plan_settings' "$f"; then
    continue   # the pool stage: stops before any file is written
  fi
  n=$((n + 1))
  grep -q 'apply_plan_settings(' "$f" || { echo "FAIL: $f runs the plan without apply_plan_settings"; bad=1; }
done < <(grep -rl 'run_plan(' "$repo/osa_prod/cpp/src" --include='*.cpp' --include='*.h')
for need in data/sip/sip_cli.cpp data/market/sip_gather_cli.cpp data/sip/sip_core_lists.cpp; do
  grep -q 'apply_plan_settings(' "$repo/osa_prod/cpp/src/$need" || { echo "FAIL: $need does not read etc/sip_plan.json"; bad=1; }
done
[ $n -ge 2 ] || { echo "FAIL: expected at least 2 plan writers, found $n"; bad=1; }
[ $bad -eq 0 ] && echo "sip_plan wiring: $n plan writers read etc/sip_plan.json"
exit $bad
