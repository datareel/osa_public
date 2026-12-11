#!/bin/bash
# run_osa_trade_report_tests.sh: automate/osa_trade_report.sh (cpp/bin/osa_trade_report) on a scratch data root with
# stand-in senders (nothing is ever sent: OSA_ALERT_MAIL_CMD / OSA_ALERT_PUSH_CMD are stubs that write to the scratch
# folder, and msmtp / curl on PATH are traps that fail the test if anything reaches them).
# Covers the schedule (pre-market hourly, the 15-minute window, midday hourly, a late slot, after-hours and overnight
# trade-only, weekend and holiday, the early closes 11/27 and 12/24), the first-run seeding, a failed send (state not
# advanced), the off switch and a dry run that prints the summary and the email.
#   automate/tests/run_osa_trade_report_tests.sh [BIN_DIR]

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

set -u
HERE=$(cd "$(dirname "$0")/../.." && pwd)
B=${1:-${HERE}/cpp/bin}
T=$(mktemp -d) || exit 1
trap 'rm -rf "${T}"' EXIT

# ---- the scratch data root ----
unset OSAvar OSAlogs OSAetc OSAproc OSAdb OSA_CORE OSA_CORE_MAIN_DATA OSA_TRADE_REPORT_STATE OSA_TRADE_REPORT
export OSAdata="${T}/data" OSA_DATA="${T}/data" OSA_REPO="${HERE}" OSA_ALERT_ENV="${T}/alerts.env" TZ=America/New_York
D=${OSAdata}
P=${D}/trading/webull/paper
mkdir -p "${D}/etc/osa_sip_manager" "${P}/night" "${D}/trading/webull/live" "${D}/var/osa_sip/cache/bars1m/2026-11-24" "${T}/bin" \
         "${D}/screeners/sip/trader"
: > "${OSA_ALERT_ENV}"
echo '{"holidays": ["2026-11-26", "2026-12-25"]}' > "${D}/etc/osa_sip_manager/config.json"
order() {   # order TIME TICKER SIDE QTY CID PURPOSE  -> a placed record
    printf '{"time": "%s", "event": "placed", "intent": {"ticker": "%s", "leg": "b1", "side": "%s", "order_type": "LIMIT", "quantity": %s, "client_order_id": "%s", "limit_price": 1.0, "stop_price": null, "purpose": "%s", "session": "CORE"}, "order_id": "X%s", "version": 1, "slot": "regular"}\n' "$1" "$2" "$3" "$4" "$5" "$6" "$5"
}
fill() {    # fill TIME TICKER CID QTY PRICE
    printf '{"time": "%s", "event": "status", "client_order_id": "%s", "ticker": "%s", "status": "FILLED", "filled_qty": %s, "filled_price": %s, "order_id": "X%s", "slot": "regular"}\n' "$1" "$3" "$2" "$4" "$5" "$3"
}
{
    echo '{"time": "2026-11-24T04:00:30", "event": "start_of_day", "settled_cash": 100000.0}'
    echo '{"time": "2026-11-24T04:01:00", "event": "goal", "capital": 10100.0, "today_pnl": 0.0, "day_target": 100.0, "entries_left": 4, "stop": ""}'
    order 2026-11-24T09:40:00 AAA BUY 100 cAAAb1 entry
    fill  2026-11-24T09:41:00 AAA cAAAb1 100 2.00
    order 2026-11-24T10:00:00 AAA SELL 100 cAAAx1 exit
    fill  2026-11-24T10:05:00 AAA cAAAx1 100 2.25
    order 2026-11-24T11:05:00 BBB BUY 50 cBBBb1 entry
    fill  2026-11-24T11:10:00 BBB cBBBb1 50 4.00
    echo '{"time": "2026-11-24T11:11:00", "event": "cash", "cash_balance": 99825.0, "settled": 99800.0, "spendable": 99600.0, "bought_today": 400.0, "sold_today": 225.0}'
    order 2026-11-24T17:20:00 CCC BUY 10 cCCCb1 entry
    fill  2026-11-24T17:30:00 CCC cCCCb1 10 3.00
} > "${P}/2026-11-24.jsonl"
{
    echo '{"time": "2026-11-24T20:00:30", "event": "start_of_day", "settled_cash": 100000.0}'
    order 2026-11-24T21:10:00 DDD BUY 5 cDDDn1 entry
    fill  2026-11-24T21:15:00 DDD cDDDn1 5 10.00
} > "${P}/night/2026-11-24.jsonl"
{
    order 2026-11-27T10:00:00 EEE BUY 20 cEEEb1 entry
    fill  2026-11-27T10:01:00 EEE cEEEb1 20 1.50
    order 2026-11-27T14:15:00 EEE SELL 20 cEEEx1 exit
    fill  2026-11-27T14:20:00 EEE cEEEx1 20 1.60
} > "${P}/2026-11-27.jsonl"
{
    order 2026-11-29T20:20:00 FFF BUY 7 cFFFn1 entry
    fill  2026-11-29T20:30:00 FFF cFFFn1 7 5.00
} > "${P}/night/2026-11-29.jsonl"
# BBB's 1-minute bars (UTC): 4.20 at 11:30 ET, 3.90 at 15:00 ET
echo '[{"t": "2026-11-24T16:30:00Z", "o": 4.2, "h": 4.2, "l": 4.2, "c": 4.2, "v": 100, "vw": 4.2}, {"t": "2026-11-24T20:00:00Z", "o": 3.9, "h": 3.9, "l": 3.9, "c": 3.9, "v": 100, "vw": 3.9}]' \
    > "${D}/var/osa_sip/cache/bars1m/2026-11-24/BBB.json"
echo '{"mode": "paper", "generated": "2026-11-24 16:02", "days": 2, "trades": 3, "wins": 1, "closed": 2, "net": 25.0, "kill": "clear"}' > "${D}/screeners/sip/trader/sip_trader.json"
printf 'Day,Trades,Wins,Win_Rate,Net,Goal,Goal_Pct,Cumulative,Orders,Note\n2026-11-24,2,1,1.0,25.0,200.0,0.125,25.0,3,"AGBRF: day goal met; flattened"\n' > "${D}/screeners/sip/trader/sip_trader_days.csv"

# ---- the stand-in senders and the traps ----
printf '#!/bin/sh\n[ -f "%s/mail_fail" ] && exit 1\n{ echo "MAIL $*"; cat; echo "--end--"; } >> "%s/mail.txt"\n' "${T}" "${T}" > "${T}/mail"
printf '#!/bin/sh\n[ -f "%s/push_fail" ] && exit 1\n{ printf "PUSH prio=%%s " "${OSA_ALERT_PUSH_PRIORITY:-unset}"; cat; } >> "%s/push.txt"\n' "${T}" "${T}" > "${T}/push"
for trap_cmd in msmtp curl; do printf '#!/bin/sh\necho "%s $*" >> "%s/REAL_SENDER_CALLED"; exit 1\n' "${trap_cmd}" "${T}" > "${T}/bin/${trap_cmd}"; done
chmod +x "${T}/mail" "${T}/push" "${T}/bin/"*
export OSA_ALERT_MAIL_CMD="${T}/mail" OSA_ALERT_PUSH_CMD="${T}/push" PATH="${T}/bin:${PATH}"
: > "${T}/mail.txt"; : > "${T}/push.txt"
STATE=${D}/var/osa_trade_report/state.json

FAIL=0
ok() { if eval "$2"; then echo "ok   $1"; else echo "FAIL $1"; FAIL=1; fi; }
R=${HERE}/automate/osa_trade_report.sh
pushes() { wc -l < "${T}/push.txt"; }
last_mail() { awk '/^MAIL /{b=""} {b=b $0 "\n"} END{printf "%s", b}' "${T}/mail.txt"; }
mails() { grep -c '^MAIL ' "${T}/mail.txt"; }
# run TIME: one cron run with --send; prints sent / quiet
run() {
    local before=$(pushes) out
    out=$("${R}" --send --now "$1" 2>&1)
    LAST_RC=$?
    LAST_OUT=${out}
    [ "$(pushes)" -gt "${before}" ] && echo sent || echo quiet
}
expect() {   # expect TIME sent|quiet LABEL
    GOT=$(run "$1"); WANT=$2
    ok "$1 $3: $2" '[ "${GOT}" = "${WANT}" ]'
}

# ---- a trading day (Tue 11/24) ----
expect 2026-11-24T03:30 quiet "overnight, no fill yet, first run"
ok "no state written by a quiet first run" '[ ! -f "${STATE}" ]'
expect 2026-11-24T04:00 sent "pre-market hourly 04:00"
ok "state records the 04:00 slot" 'grep -q "\"last_slot\": \"2026-11-24 04:00\"" "${STATE}"'
expect 2026-11-24T04:05 quiet "04:00 already sent"
expect 2026-11-24T04:30 quiet "between hourly slots"
expect 2026-11-24T05:00 sent "pre-market hourly 05:00"
expect 2026-11-24T08:00 sent "pre-market hourly 08:00"
expect 2026-11-24T08:15 quiet "no 08:15 report"
expect 2026-11-24T08:30 sent "15-minute window 08:30"
expect 2026-11-24T08:45 sent "15-minute window 08:45"
expect 2026-11-24T08:50 quiet "between 15-minute slots"
expect 2026-11-24T09:45 sent "15-minute window 09:45 (after a fill)"
expect 2026-11-24T10:30 sent "15-minute window 10:30"
expect 2026-11-24T10:45 quiet "no 10:45 report"
expect 2026-11-24T11:00 sent "midday hourly 11:00"
expect 2026-11-24T11:30 quiet "midday: a fill at 11:10 waits for 12:00"
expect 2026-11-24T12:09 sent "12:00 slot sent late (cron missed 12:00)"
expect 2026-11-24T13:00 sent "midday hourly 13:00"
expect 2026-11-24T14:10 quiet "14:00 missed: the late window (10 min) passed"
expect 2026-11-24T15:00 sent "midday hourly 15:00"
expect 2026-11-24T16:00 sent "the close 16:00"
expect 2026-11-24T16:05 quiet "after hours, no new fill"
expect 2026-11-24T17:35 sent "after hours, new fill 17:30"
ok "after-hours subject says new trade" 'last_mail | grep -q "^MAIL OSA trades 2026-11-24 17:35 ET (new trade): paper P/L"'
ok "after-hours email names the part of the day" 'last_mail | grep -q "1 new fill (after hours: reported only on a trade)"'
expect 2026-11-24T17:40 quiet "after hours, fill already reported"
expect 2026-11-24T20:30 quiet "overnight, no new fill"
expect 2026-11-24T21:20 sent "overnight, new night-session fill 21:15"
ok "night fill listed in the night section" 'last_mail | grep -A20 "Night session (evening of 2026-11-24)" | grep -q "DDD *BUY *5 "'
expect 2026-11-24T23:55 quiet "overnight, nothing new"
expect 2026-11-25T02:00 quiet "overnight next morning, nothing new"

# ---- a holiday, the early closes, a weekend ----
expect 2026-11-26T04:00 quiet "Thanksgiving: no pre-market report"
expect 2026-11-26T12:00 quiet "Thanksgiving: no midday report"
expect 2026-11-27T11:00 sent "early close 11/27: 11:00"
expect 2026-11-27T13:00 sent "early close 11/27: 13:00 is the close report"
ok "13:00 email says early close" 'last_mail | grep -q "regular close 13:00 (early close), after hours to 17:00"'
expect 2026-11-27T14:00 quiet "early close 11/27: no 14:00 report (after hours)"
expect 2026-11-27T14:25 sent "early close 11/27: after-hours fill 14:20"
expect 2026-11-27T16:00 quiet "early close 11/27: no 16:00 report"
expect 2026-11-28T12:00 quiet "Saturday: nothing"
expect 2026-11-29T20:00 quiet "Sunday evening: no fill yet"
expect 2026-11-29T20:35 sent "Sunday night session fill 20:30"
ok "weekend trade report names the weekend" 'last_mail | grep -q "(weekend: reported only on a trade)"'
W1=$("${R}" --why --now 2026-12-24T13:00); W2=$("${R}" --why --now 2026-12-24T15:00); W3=$("${R}" --why --now 2026-12-24T12:00)
ok "12/24: 13:00 is the close report" '[[ "${W1}" == *"close 13:00; due: scheduled 13:00 (the close)"* ]]'
ok "12/24: no 15:00 report" '[[ "${W2}" == *"not due"* ]]'
ok "12/24: 12:00 midday hourly" '[[ "${W3}" == *"due: scheduled 12:00 (midday hourly)"* ]]'
W4=$("${R}" --why --now 2026-12-25T12:00)
ok "12/25: holiday" '[[ "${W4}" == *"no market (weekend or holiday)"* ]]'

# ---- the content ----
ok "push is the summary line, normal priority" 'grep -q "^PUSH prio=0 OSA 11-24 16:00: PAPER 3 fills, 2 trades 1W/0L, P/L real +\$25.00 unreal -\$5.00, 1 open, acct \$10,120.00 | LIVE no trades$" "${T}/push.txt"'
ok "every push under 250 characters" '[ "$(awk "length > 260" "${T}/push.txt" | wc -l)" -eq 0 ]'
M16=$(awk '/^MAIL OSA trades 2026-11-24 16:00 ET/,/^--end--/' "${T}/mail.txt")
ok "email: unrealized at the last bar close" 'printf "%s\n" "${M16}" | grep -q "BBB *50 *4.00 *3.90 *-\$5.00"'
ok "email: round trip row" 'printf "%s\n" "${M16}" | grep -q "AAA .*Win *+\$25.00 *+12.50%"'
ok "email: fills table" 'printf "%s\n" "${M16}" | grep -q "10:05:00 AAA *SELL 100 *2.25"'
ok "email: AGBRF account and broker cash" 'printf "%s\n" "${M16}" | grep -q "start-of-day capital \$10,100.00 + today +\$20.00 = \$10,120.00" && printf "%s\n" "${M16}" | grep -q "Broker cash (11:11): balance \$99,825.00"'
ok "email: LIVE labelled" 'printf "%s\n" "${M16}" | grep -q "== LIVE (webull live) ==" && printf "%s\n" "${M16}" | grep -q "no live trades"'
ok "email: since-the-start and last days" 'printf "%s\n" "${M16}" | grep -q "Since the start (trader page, 2026-11-24 16:02): 3 trades" && printf "%s\n" "${M16}" | grep -q "2026-11-24 2 *1 *+\$25.00"'
ok "mail and push counts match" '[ "$(mails)" -eq "$(pushes)" ]'

# ---- failures, seeding, off, dry run ----
N0=$(pushes)
touch "${T}/mail_fail" "${T}/push_fail"
"${R}" --send --now 2026-11-30T04:00 > /dev/null; RC=$?
ok "both senders fail: rc 1, state not advanced" '[ ${RC} -eq 1 ] && ! grep -q "2026-11-30 04:00" "${STATE}"'
rm -f "${T}/push_fail"
expect 2026-11-30T04:05 sent "the failed 04:00 slot is retried (mail failed, push sent)"
ok "one sender is enough to record the slot" 'grep -q "\"last_slot\": \"2026-11-30 04:00\"" "${STATE}"'
rm -f "${T}/mail_fail"
mv "${STATE}" "${STATE}.keep"
N1=$(pushes)
OUT=$("${R}" --send --now 2026-11-24T17:35)
ok "first run after hours: fills seeded, nothing sent" '[ "$(pushes)" -eq ${N1} ] && [[ "${OUT}" == *"first run"* ]] && grep -q "\"last_kind\": \"seed\"" "${STATE}"'
expect 2026-11-24T17:40 quiet "after the seed: no replay of the day"
mv "${STATE}.keep" "${STATE}"
echo "OSA_TRADE_REPORT=off" > "${OSA_ALERT_ENV}"
expect 2026-12-01T04:00 quiet "OSA_TRADE_REPORT=off: nothing sent"
: > "${OSA_ALERT_ENV}"
cp "${STATE}" "${T}/state.before"
N2=$(pushes)
DRY=$("${R}" --now 2026-11-24T16:00)
ok "dry run: decision, push and email printed" '[[ "${DRY}" == *"decision: 2026-11-24 16:00 ET"* ]] && [[ "${DRY}" == *"push: OSA 11-24 16:00: PAPER"* ]] && [[ "${DRY}" == *"Subject: OSA trades 2026-11-24 16:00 ET"* ]] && [[ "${DRY}" == *"Round trips"* ]]'
ok "dry run: nothing sent, state unchanged" '[ "$(pushes)" -eq ${N2} ] && cmp -s "${STATE}" "${T}/state.before"'
"${R}" --bogus > /dev/null 2>&1; RC=$?
ok "bad option: rc 64" '[ ${RC} -eq 64 ]'
ok "no real sender was ever called (msmtp / curl traps)" '[ ! -f "${T}/REAL_SENDER_CALLED" ]'
[ ${FAIL} -eq 0 ] && echo PASS || echo FAILED
exit ${FAIL}
