#!/bin/bash
# run_osa_config_sync_tests.sh - cpp/bin/osa_config_sync against the outputs of the Python osa_config_sync.sh it replaced
# (config_sync.py; recorded 11/20 in automate/tests/config_sync/, no Python needed) on two local folders (OSA_CONFIG_SYNC_HOME / OSA_CONFIG_SYNC_PEER_HOME): diff, diff --quiet, sync (dry
# run), sync --run, diff again, and the three refusals (trading hours, a no-switch window, standby source). Every
# output and the peer tree after the sync must be equal. Exit 0 all equal.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

T=$(mktemp -d /tmp/osa_config_sync_test.XXXXXX)
REPO=$(cd "$(dirname "$0")/../.." && pwd)
FX=${REPO}/automate/tests/config_sync
PY=${OSA_CONFIG_SYNC_REFERENCE:-}          # set (to the Python script) only to record the fixtures again
M=${REPO}/automate/tests/config_sync/manifest.txt   # a fixed copy (12/07/2026): the live manifest no longer syncs the secrets pair the golden outputs use
mk() { for s in py cpp; do mkdir -p $T/$s/$1/$(dirname "$2"); printf "%s" "$3" > $T/$s/$1/$2; touch -d "$4" $T/$s/$1/$2; done; }
mk here .drsecrets/drtrade_secrets.ehx A1 "2026-11-19 10:00"; mk here .drsecrets/drtrade_secrets.ehd A2 "2026-11-19 10:00"
mk peer .drsecrets/drtrade_secrets.ehx B1 "2026-11-18 10:00"; mk peer .drsecrets/drtrade_secrets.ehd A2 "2026-11-18 10:00"
mk here .config/osa/webull.env W "2026-11-19 09:00"; mk peer .config/osa/webull.env W "2026-11-19 09:00"
mk here osa_data/var/osa_core_engine/main/params.json P1 "2026-11-19 09:00"; mk peer osa_data/var/osa_core_engine/personal/params.json P2 "2026-11-19 11:00"
mk peer .config/osa/alerts.env NEWER "2026-11-20 01:00"; mk here .config/osa/alerts.env OLD "2026-11-19 01:00"
mk here .drsecrets/drsecrets.conf X "2026-11-19 01:00"; mk here .config/osa/news_keys.env N "2026-11-19 01:00"
RC=0
r() { local s=$1 act=$2 now=$3; shift 3; local b=${REPO}/cpp/bin/osa_config_sync; [ $s = py ] && b=${PY}
      mkdir -p $T/$s/logs $T/$s/data
      env -u OSAetc -u OSAvar -u OSA_DATA OSAdata=$T/$s/data OSAlogs=$T/$s/logs OSA_CONFIG_SYNC_HOME=$T/$s/here OSA_CONFIG_SYNC_PEER_HOME=$T/$s/peer OSA_CONFIG_SYNC_ACTIVE=$act \
      OSA_CONFIG_SYNC_MANIFEST=$M OSA_CONFIG_SYNC_NOW="$now" $b "$@" 2>&1; echo "rc=$?"; }
N=0
HN=$(hostname -s)
t() { local act=$1 now=$2; shift 2; N=$((N + 1))
      if [ -n "${PY}" ]; then mkdir -p ${FX}; r py $act "$now" "$@" | sed "s|$T/py|X|g; s|config_sync_[0-9_]*|config_sync_S|; s|(${HN})|(HOST)|g" > ${FX}/out_${N}.txt; fi
      if diff ${FX}/out_${N}.txt <(r cpp $act "$now" "$@" | sed "s|$T/cpp|X|g; s|config_sync_[0-9_]*|config_sync_S|; s|(${HN})|(HOST)|g") > /dev/null; then echo "PASS [$*] $act $now"
      else echo "FAIL [$*] $act $now"; RC=1; fi; }
tree() { (cd $1 && find . -type f ! -name 'config_sync_*' | sort | while read f; do echo "$f $(md5sum < "$f" | cut -c1-32)"; done) | sed "s|config_sync_[0-9_]*|config_sync_S|"; }
t here "2026-11-21 10:00" diff
t here "2026-11-21 10:00" diff --quiet
t here "2026-11-21 10:00" sync
t here "2026-11-21 10:00" sync --run
t here "2026-11-21 10:00" diff
[ -n "${PY}" ] && tree $T/py/peer > ${FX}/peer_tree.txt
diff ${FX}/peer_tree.txt <(tree $T/cpp/peer) > /dev/null && echo "PASS peer trees after the sync" || { echo "FAIL peer trees"; RC=1; }
t peer "2026-11-20 10:00" sync --from here
t peer "2026-11-20 03:55" sync --from here
t peer "2026-11-20 22:00" sync --from here
# the refusal windows follow early closes (market_calendar.h, as osa_calendar no-switch; C++ only, no Python fixture):
# 2026-11-27 is a built-in 13:00 close; 12/01 gets one from the SIP manager config's early_closes
mkdir -p $T/cpp/data/etc/osa_sip_manager
echo '{"early_closes": {"2026-12-01": "13:00"}}' > $T/cpp/data/etc/osa_sip_manager/config.json
e() { local now=$1 want=$2 label=$3; N=$((N + 1))
      local out; out=$(r cpp here "$now" sync)
      if grep -qF -- "$want" <<< "$out"; then echo "PASS early close: $label"; else echo "FAIL early close: $label"; echo "$out" | sed 's/^/    /'; RC=1; fi; }
e "2026-11-27 12:55" "inside the no-switch window 12:50-13:05" "11/27 12:55 is the close window (not 15:50)"
e "2026-11-27 16:47" "inside the no-switch window 16:45-17:05" "11/27 16:47 is the after-hours window (not 19:45)"
e "2026-11-27 17:03" "inside the no-switch window 16:45-17:05" "11/27 17:03 still in the moved after-hours window"
e "2026-11-27 15:55" "inside trading hours (04:00-17:00 on a weekday)" "11/27 15:55: trading hours end 17:00"
e "2026-11-27 17:10" "rc=0" "11/27 17:10: after the early close's after hours, the sync runs"
e "2026-11-27 19:55" "rc=0" "11/27 19:55: the regular 19:45-20:05 window does not apply"
e "2026-12-01 12:52" "inside the no-switch window 12:50-13:05" "12/01: an early close from the SIP manager config"
e "2026-11-30 15:52" "inside the no-switch window 15:50-16:05" "11/30: a normal day keeps 15:50-16:05"
e "2026-11-30 20:02" "inside the no-switch window 19:45-20:05" "11/30: a normal day keeps the after-hours window"
rm -rf "${T:?}"
exit ${RC}
