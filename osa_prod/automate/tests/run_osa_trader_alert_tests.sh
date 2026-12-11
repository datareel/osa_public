#!/bin/bash
# The trader's default alert (cpp/osa_trader/alert_pipe.h, osa_trader's io.alert in paper / live), offline on stub
# alert scripts in a scratch repo:
#   1. a script that reads its stdin gets "SUBJECT: TEXT", the mail script also the subject as its argument
#   2. a script that exits at once without reading (and a missing push script) on a text larger than the pipe buffer:
#      the write gets EPIPE and the trader goes on (review 11/20: a SIGPIPE ended the trader on the non-Webull brokers)
#   3. virtual / dry_run and OSA_TRADER_ALERTS=off send nothing
#   automate/tests/run_osa_trader_alert_tests.sh
# Needs cpp/bin/osa_alert_pipe_test (cmake --build cpp/build --target osa_alert_pipe_test). Exit 0 all passed.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$(cd "${HERE}/../.." && pwd)
BIN=${REPO}/cpp/bin/osa_alert_pipe_test
[ -x "${BIN}" ] || { echo "FAIL no ${BIN}: build cpp first (cmake --build cpp/build --target osa_alert_pipe_test)"; exit 1; }
W=$(mktemp -d)
trap 'rm -rf -- "${W:?}"' EXIT
unset OSA_TRADER_ALERTS
pass=0; fail=0
check() { if eval "$2"; then echo "ok   $1"; pass=$((pass+1)); else echo "FAIL $1"; fail=$((fail+1)); fi; }
wait_for() { local i; for i in $(seq 50); do [ -s "$1" ] && return 0; sleep 0.1; done; return 1; }

# 1. reading stubs
mkdir -p ${W}/read/automate
printf '#!/bin/bash\ncat > %s/push.txt\n' "${W}/read" > ${W}/read/automate/osa_alert_push.sh
printf '#!/bin/bash\n{ echo "subject=$1"; cat; } > %s/mail.txt\n' "${W}/read" > ${W}/read/automate/osa_alert_mail.sh
chmod +x ${W}/read/automate/*.sh
out=$("${BIN}" ${W}/read paper 20); rc=$?
wait_for ${W}/read/push.txt; wait_for ${W}/read/mail.txt
check "1. the alert runs" "[ ${rc} = 0 ] && [ '${out}' = alive ]"
check "1. push gets SUBJECT: TEXT on stdin" "grep -qx 'test alert: xxxxxxxxxxxxxxxxxxxx' ${W}/read/push.txt"
check "1. mail gets the subject and the text" "grep -qx 'subject=test alert' ${W}/read/mail.txt && grep -q '^test alert: x' ${W}/read/mail.txt"

# 2. a mail script that never reads, no push script; 4 MB of text (far over the 64 KB pipe buffer)
mkdir -p ${W}/early/automate
printf '#!/bin/bash\nexit 0\n' > ${W}/early/automate/osa_alert_mail.sh
chmod +x ${W}/early/automate/osa_alert_mail.sh
out=$("${BIN}" ${W}/early paper 4000000); rc=$?
check "2. an alert child that does not read: no SIGPIPE, the trader goes on (rc ${rc})" "[ ${rc} = 0 ] && [ '${out}' = alive ]"
out=$("${BIN}" ${W}/early live 4000000); rc=$?
check "2. the same in live" "[ ${rc} = 0 ] && [ '${out}' = alive ]"

# 3. nothing sent
rm -f ${W}/read/push.txt ${W}/read/mail.txt
"${BIN}" ${W}/read virtual 5 > /dev/null; "${BIN}" ${W}/read dry_run 5 > /dev/null
OSA_TRADER_ALERTS=off "${BIN}" ${W}/read paper 5 > /dev/null
sleep 0.5
check "3. virtual, dry_run and OSA_TRADER_ALERTS=off send nothing" "[ ! -e ${W}/read/push.txt ] && [ ! -e ${W}/read/mail.txt ]"

echo "trader alert: ${pass} passed, ${fail} failed"
[ ${fail} = 0 ]
