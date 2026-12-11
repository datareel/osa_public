#!/bin/bash
# run_osa_ops_security_tests.sh - the 11/20 security review fixes, fully offline in a scratch folder:
#   S2  osa_sip_night_list: a vendor ticker with shell text never runs (the broker view runs the trader with an argv,
#       no shell) and never becomes a candidate (night_list.h ticker_ok: ^[A-Z0-9.^=-]{1,12}$)
#   S3  osa_market_regime: a config symbol that is not a ticker (a path or shell text) is refused
#   S5  osa_sip_driver / osa_fam_report analyze: --finviz-auth TOKEN is refused (argv shows in ps); env only
#   S6  osa_alert_mail.sh: a CR / LF in the subject never starts a new mail header
# A stand-in automate/osa_trader.sh (it records its arguments) and a stand-in msmtp (it records the message) in the
# scratch folder; no real trader, mail, crontab or data root is touched.
#   automate/tests/run_osa_ops_security_tests.sh [WORK]
# Exit 0 all passed, 1 a failure.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$(cd "${HERE}/../.." && pwd)
WORK=${1:-$(mktemp -d /tmp/osa_ops_security.XXXXXX)}
W=${WORK}/ops_security
rm -rf "${W}" && mkdir -p "${W}" || exit 1
pass=0; fail=0
ok()  { echo "ok   $1"; pass=$((pass+1)); }
bad() { echo "FAIL $1"; fail=$((fail+1)); }
check() { if eval "$2"; then ok "$1"; else bad "$1"; fi; }
for v in $(env | sed -n 's/^\(OSA[A-Za-z0-9_]*\|FINVIZ_[A-Z0-9_]*\|OSAdata\)=.*/\1/p'); do unset "${v}"; done
export HOME=${W}/home TZ=America/New_York OSA_DATA=${W}/data OSAdata=${W}/data
mkdir -p "${HOME}" "${OSA_DATA}" "${W}/bin"
need() { [ -x "${REPO}/cpp/bin/$1" ] || { bad "no cpp/bin/$1: build cpp first (make $1)"; return 1; }; }

# ---- S2: the night list's broker view and candidates
BAD="X';touch ${W}/PWNED;'"
mkdir -p ${W}/repo/automate
cat > ${W}/repo/automate/osa_trader.sh <<EOF
#!/bin/bash
printf '%s\n' "\$@" > ${W}/trader.args
echo '{"supported": {"AAPL": true, "BRK.B": false}, "quotes": {}}'
EOF
chmod +x ${W}/repo/automate/osa_trader.sh
if need osa_sip_night_list; then
    out=$(OSA_REPO=${W}/repo ${REPO}/cpp/bin/osa_sip_night_list broker-view AAPL "${BAD}" BRK.B 2>&1)
    check "S2 broker view: the trader's answer read" '[[ "${out}" == *"\"AAPL\": true"* ]]'
    check "S2 broker view: one argv item for the list, the bad ticker left out" '[ "$(sed -n "/^--quote$/{n;p}" ${W}/trader.args)" = "AAPL,BRK.B" ] && grep -qx overnight ${W}/trader.args && grep -qx ERROR ${W}/trader.args'
    check "S2 broker view: no shell ran the ticker text" '[ ! -e ${W}/PWNED ]'
    rm -f ${W}/trader.args
    out=$(OSA_REPO=${W}/repo ${REPO}/cpp/bin/osa_sip_night_list broker-view "${BAD}" 2>&1)
    check "S2 broker view: only bad tickers, the trader is not run" '[ ! -e ${W}/trader.args ] && [ ! -e ${W}/PWNED ]'
    # the candidates (the parity runner, an empty broker view: every candidate is logged as unknown)
    D=${W}/night
    mkdir -p ${D}/news/hot
    cat > ${D}/news/hot/hot_list.json <<EOF
{"items": [
 {"symbol": "aapl", "rating_after": "explode", "fresh_at": "2026-11-19T20:30:00-05:00", "published": "2026-11-19T20:00:00-05:00"},
 {"symbol": "${BAD}", "rating_after": "explode", "fresh_at": "2026-11-19T20:30:00-05:00", "published": "2026-11-19T20:00:00-05:00"},
 {"symbol": "../../etc/x", "rating_after": "explode", "fresh_at": "2026-11-19T20:30:00-05:00", "published": "2026-11-19T20:00:00-05:00"}]}
EOF
    NOW_US=$(( $(date -d '2026-11-19 21:00:00' +%s) * 1000000 ))
    out=$(printf '{"data": "%s", "now_us": %s, "view": {}, "bars": {}, "daily": {"error": "none"}}\n' "${D}" "${NOW_US}" |
          ${REPO}/cpp/bin/osa_sip_night_list rules 2>&1)
    check "S2 candidates: AAPL in, the shell text and the path out" '[[ "${out}" == *"overnight support unknown for AAPL: left out"* ]] && [[ "${out}" != *"touch"* ]] && [[ "${out}" != *"etc/x"* ]]'
    check "S2 candidates: no shell ran" '[ ! -e ${W}/PWNED ]'
fi

# ---- S3: the market regime's config symbol
if need osa_market_regime; then
    : > ${W}/bars.jsonl
    for s in '"../../x"' '"SPY;touch '"${W}"'/PWNED"' '"SPY SPX"'; do
        echo "{\"symbol\": ${s}}" > ${W}/regime.json
        out=$(${REPO}/cpp/bin/osa_market_regime compute --bars ${W}/bars.jsonl --config ${W}/regime.json 2>&1); rc=$?
        check "S3 regime symbol ${s} refused" '[ ${rc} -eq 1 ] && [[ "${out}" == *"symbol must be a ticker"* ]]'
    done
    echo '{"symbol": " spy "}' > ${W}/regime.json
    out=$(${REPO}/cpp/bin/osa_market_regime compute --bars ${W}/bars.jsonl --config ${W}/regime.json 2>&1); rc=$?
    # the config is taken: the run goes on to the bars (none here)
    check "S3 regime symbol ' spy ' still taken" '[[ "${out}" != *"symbol must be a ticker"* ]] && [[ "${out}" == *"no bars"* ]]'
    echo '{"symbol": "^GSPC"}' > ${W}/regime.json
    out=$(${REPO}/cpp/bin/osa_market_regime compute --bars ${W}/bars.jsonl --config ${W}/regime.json 2>&1)
    check "S3 regime symbol ^GSPC still taken" '[[ "${out}" != *"symbol must be a ticker"* ]] && [[ "${out}" == *"no bars"* ]]'
fi

# ---- S5: no token in argv
if need osa_sip_driver; then
    out=$(${REPO}/cpp/bin/osa_sip_driver --finviz-auth SECRETtoken12345 --data-dir ${W}/data 2>&1); rc=$?
    check "S5 osa_sip_driver --finviz-auth refused" '[ ${rc} -ne 0 ] && [[ "${out}" == *"FINVIZ_AUTH_TOKEN"* ]] && [[ "${out}" != *"SECRETtoken12345"* ]]'
    out=$(${REPO}/cpp/bin/osa_sip_driver --finviz-auth=SECRETtoken12345 --data-dir ${W}/data 2>&1); rc=$?
    check "S5 osa_sip_driver --finviz-auth=TOKEN refused" '[ ${rc} -ne 0 ] && [[ "${out}" == *"FINVIZ_AUTH_TOKEN"* ]]'
fi
if need osa_fam_report; then
    out=$(${REPO}/cpp/bin/osa_fam_report analyze --data-dir ${W}/data --finviz-auth SECRETtoken12345 AAPL 2>&1); rc=$?
    check "S5 osa_fam_report analyze --finviz-auth refused" '[ ${rc} -eq 64 ] && [[ "${out}" == *"FINVIZ_AUTH_TOKEN"* ]] && [[ "${out}" != *"SECRETtoken12345"* ]]'
    out=$(${REPO}/cpp/bin/osa_fam_report analyze --data-dir ${W}/data --finviz-auth=SECRETtoken12345 AAPL 2>&1); rc=$?
    check "S5 osa_fam_report analyze --finviz-auth=TOKEN refused, the token not echoed" '[ ${rc} -eq 64 ] && [[ "${out}" == *"FINVIZ_AUTH_TOKEN"* ]] && [[ "${out}" != *"SECRETtoken12345"* ]]'
fi

# ---- S6: the alert mail subject
cat > ${W}/bin/msmtp <<EOF
#!/bin/bash
cat > ${W}/mail.txt
EOF
chmod +x ${W}/bin/msmtp
echo 'OSA_ALERT_EMAIL=alerts@example.invalid' > ${W}/alerts.env
echo body | PATH=${W}/bin:${PATH} OSA_ALERT_ENV=${W}/alerts.env bash ${REPO}/automate/osa_alert_mail.sh $'Fill ABC\r\nBcc: other@example.invalid\nX-Y: z'; rc=$?
check "S6 mail sent" '[ ${rc} -eq 0 ] && [ -s ${W}/mail.txt ]'
check "S6 one Subject line, no added header" '[ $(grep -c "^Subject: " ${W}/mail.txt) -eq 1 ] && ! grep -q "^Bcc:" ${W}/mail.txt && ! grep -q "^X-Y:" ${W}/mail.txt && grep -q "^Subject: Fill ABC  Bcc: other@example.invalid X-Y: z$" ${W}/mail.txt && ! grep -q $'"'"'\r'"'"' ${W}/mail.txt'
check "S6 the body after the blank line" '[ "$(sed -n "/^$/{n;p}" ${W}/mail.txt)" = "body" ]'
echo body | PATH=${W}/bin:${PATH} OSA_ALERT_ENV=${W}/alerts.env bash ${REPO}/automate/osa_alert_mail.sh $'\r\n'
check "S6 an empty subject: OSA alert" 'grep -qx "Subject: OSA alert" ${W}/mail.txt'
echo body | PATH=${W}/bin:${PATH} OSA_ALERT_ENV=${W}/alerts.env bash ${REPO}/automate/osa_alert_mail.sh "Trader halted: XYZ (paper)"
check "S6 a plain subject unchanged" 'grep -qx "Subject: Trader halted: XYZ (paper)" ${W}/mail.txt'

echo "ops security: ${pass} passed, ${fail} failed (work ${W})"
[ ${fail} -eq 0 ]
