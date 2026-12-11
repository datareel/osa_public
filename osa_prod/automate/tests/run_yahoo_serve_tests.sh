#!/bin/bash
#
# run_yahoo_serve_tests.sh - the ticker reader children (cpp/osa_hold/yahoo_serve.h, used by osa_tam_report and
# osa_fam_hold) against fake children. One reader (OSA_YAHOO_SOURCE=python): a normal one, one that dies mid-run, one
# that hangs once, one that writes garbage once, one that always hangs (the reader gives up after 3 failed requests),
# one that never says ready. Two readers: the data feeds switch (OSA_DATA_FEEDS, $OSA_DATA/flags/data_feeds) picks
# the C++ reader (paid) or the Python one (free) first; an error, a hung or dead reader, an empty answer or a missing
# reader goes to the backup (free: the statements only); score keys a paid info / profile lacks are filled from the
# backup (the short interest from one source); a hung backup or fill costs its short timeout once; a changed flag file
# switches a running process; OSA_YAHOO_SOURCE forces one reader.
# Needs cpp/bin/yahoo_serve_test (cmake --build cpp/build --target yahoo_serve_test). No network.
#
#   automate/tests/run_yahoo_serve_tests.sh

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
BIN=${REPO}/cpp/bin/yahoo_serve_test
if [ ! -x "${BIN}" ]; then
    echo "ERROR - ${BIN} is not built (cmake --build cpp/build --target yahoo_serve_test)"
    exit 1
fi
W=$(mktemp -d /tmp/yahoo_serve_test_XXXXXX)
trap 'rm -rf -- "${W:?}"' EXIT
# the Python reader's fake (python -m fake_serve); FAKE_PY_TAG=1 marks its answers 'py', FAKE_PY=error fails them
cat > ${W}/fake_serve.py <<'PY'
import json, os, sys, time
mode, state = os.environ.get('FAKE_MODE', 'ok'), os.environ['FAKE_STATE']
n = int(open(state).read() or 0) if os.path.exists(state) else 0      # requests answered by every child so far
first = json.loads(sys.stdin.readline() or '{}')
if mode == 'never_ready':
    time.sleep(60)
print(json.dumps({'ready': True}), flush=True)
for line in sys.stdin:
    req = json.loads(line)
    if req.get('quit'):
        break
    n += 1
    open(state, 'w').write(str(n))
    if mode == 'die' and n == 2:
        os._exit(3)                                  # dies on the 2nd request, before answering
    if mode == 'hang_once' and n == 2:
        time.sleep(60)
    if mode == 'garble_once' and n == 2:
        print('this is not json', flush=True)
        continue
    if mode == 'always_hang':
        time.sleep(60)
    out = {'echo': req['symbol'], 'throttle': {'requests': n, 'slept': 0}}
    if os.environ.get('FAKE_PY') == 'hang':
        time.sleep(60)
    if os.environ.get('FAKE_PY') == 'error':
        out = {'error': 'Yahoo is down', 'type': 'YFDataException', 'throttle': {'requests': n, 'slept': 0}}
    if os.environ.get('FAKE_PY_TAG'):
        out['src'] = 'py'
    fill = os.environ.get('FAKE_PY_INFO')
    if fill and 'error' not in out:                  # yfinance's answer with keys the C++ reader lacks
        if req['op'] == 'profile':
            out['info'] = {'city': 'Example City', 'sector': 'Yahoo sector', 'forwardPE': -7.5, 'industry': 'Yahoo industry'}
        else:
            out['info'] = {'sharesShort': {'v': 500, 't': 'int'}, 'sharesShortPriorMonth': {'v': 400, 't': 'int'}}
            if fill != 'partial':
                out['info']['dateShortInterest'] = {'v': 1793318400, 't': 'int'}
    print(json.dumps(out), flush=True)
PY
# the C++ reader's fake (OSA_TICKER_READER): FAKE_CPP=ok | error | empty; its answers are marked 'cpp:<feed>'
cat > ${W}/fake_reader <<'PY'
#!/usr/bin/env python3
import json, os, sys, time
feed = sys.argv[sys.argv.index('--feed') + 1] if '--feed' in sys.argv else '?'
mode = os.environ.get('FAKE_CPP', 'ok')
sys.stdin.readline()
print(json.dumps({'ready': True}), flush=True)
for line in sys.stdin:
    req = json.loads(line)
    if req.get('quit'):
        break
    t = {'requests': 1, 'slept': 0}
    if mode == 'hang':
        time.sleep(60)
    if mode == 'die':
        os._exit(3)
    full = {k: {'v': 1, 't': 'int'} for k in ('sharesShort', 'sharesShortPriorMonth', 'floatShares', 'averageVolume', 'shortPercentOfFloat',
                                              'shortRatio', 'dateShortInterest')}
    if mode == 'error':
        out = {'error': 'no Alpaca keys', 'type': 'Unavailable'}
    elif mode == 'empty':
        out = {'upgrades': None, 'echo': req['symbol'], 'src': 'cpp:' + feed}
    elif mode == 'noiv':                             # a chain without one implied volatility (a same-day expiration)
        f = {'columns': ['strike', 'impliedVolatility'], 'dtypes': ['float64', 'float64'], 'rows': [[100.0, None], [105.0, None]]}
        out = {'calls': f, 'puts': f, 'echo': req['symbol'], 'src': 'cpp:' + feed}
    elif mode == 'profile':                          # the Finviz profile: no city
        out = {'info': {'sector': 'Technology', 'marketCap': 5.0e12}, 'echo': req['symbol'], 'src': 'cpp:' + feed}
    elif mode == 'info':                             # Finviz short interest: no prior month, no date
        out = {'echo': req['symbol'], 'src': 'cpp:' + feed, 'info': {k: v for k, v in full.items() if k not in ('sharesShortPriorMonth', 'dateShortInterest')}}
    else:
        out = {'echo': req['symbol'], 'src': 'cpp:' + feed, 'info': full}
    out['throttle'] = t
    print(json.dumps(out), flush=True)
PY
chmod +x ${W}/fake_reader
mkdir -p ${W}/data_free/flags
printf '# the data feeds\n\nfree   # until the subscription is back\n' > ${W}/data_free/flags/data_feeds
failed=0
passed=0
run() {            # MODE N [OP]   (the other settings in the environment)
    rm -f ${W}/state
    (cd / && FAKE_MODE=$1 FAKE_STATE=${W}/state PYTHONPATH=${W} OSA_YAHOO_SERVE_MODULE=${OSA_YAHOO_SERVE_MODULE:-fake_serve} \
            OSA_YAHOO_SERVE_TIMEOUT=${OSA_YAHOO_SERVE_TIMEOUT:-2} OSA_REPO=${W} timeout 120 ${BIN} $2 $3)
}
check3() {         # NAME MAX_SECONDS N OP EXPECTED [VAR=VALUE ...]: check2 that also takes at most MAX_SECONDS
    local name=$1 max=$2 t0=$(date +%s) f0=${failed}
    shift 2
    check2 "${name}" "$@"
    local took=$(( $(date +%s) - t0 ))
    if [ ${failed} -eq ${f0} ] && [ ${took} -gt ${max} ]; then
        failed=$((failed + 1)); passed=$((passed - 1)); echo "FAIL ${name}: took ${took} s (at most ${max})"
    fi
}
result() {         # NAME EXPECTED ACTUAL T0
    local t1=$(date +%s)
    if [ "$3" == "$2" ]; then
        passed=$((passed + 1)); echo "ok   $1 ($((t1 - $4)) s)"
    else
        failed=$((failed + 1)); echo "FAIL $1"; echo "  expected: $2"; echo "  actual:   $3"
    fi
}
check() {          # NAME MODE N EXPECTED: the Python reader only (the original checks)
    local t0=$(date +%s) actual
    actual=$(OSA_YAHOO_SOURCE=python OSA_YAHOO_SERVE_QUIET=1 run $2 $3 2>&1 | tr '\n' '|')
    result "$1" "$4" "${actual}" ${t0}
}
check2() {         # NAME N OP EXPECTED [VAR=VALUE ...]: both readers
    local name=$1 n=$2 op=$3 expected=$4 t0=$(date +%s) actual
    shift 4
    actual=$(env OSA_TICKER_READER=${W}/fake_reader FAKE_PY_TAG=1 OSA_YAHOO_SERVE_QUIET=1 "$@" bash -c "$(declare -f run); W=${W} BIN=${BIN} run ok ${n} ${op}" 2>&1 | tr '\n' '|' | sed -E 's%[^|]*python3: No module%python3: No module%g')
    result "${name}" "${expected}" "${actual}" ${t0}
}
check "normal child" ok 3 "ok T0|ok T1|ok T2|restarts 0|"
check "a child that dies is started again, the request asked again" die 3 "ok T0|ok T1|ok T2|restarts 1|"
check "a hung child is killed after the timeout and started again" hang_once 3 "ok T0|ok T1|ok T2|restarts 1|"
check "a child that answers no JSON is started again" garble_once 3 "ok T0|ok T1|ok T2|restarts 1|"
check "always hung: 3 failed requests, then the reader gives up at once" always_hang 5 \
      "error the Yahoo child stopped or did not answer within 2 s|error the Yahoo child stopped or did not answer within 2 s|error the Yahoo reader gave up (3 requests in a row with no answer)|error the Yahoo reader gave up (3 requests in a row with no answer)|error the Yahoo reader gave up (3 requests in a row with no answer)|restarts 5|"
check "a child that never says ready" never_ready 1 "start failed|"
# paid (the default): the C++ reader first, yfinance the backup (a backup started counts in restarts)
check2 "paid: the C++ reader answers (with --feed paid), no key missing: no backup" 2 info "ok T0 cpp:paid|ok T1 cpp:paid|restarts 0|"
check2 "paid: a C++ error goes to the yfinance backup" 2 info "ok T0 py|ok T1 py|restarts 1|" FAKE_CPP=error
check2 "paid: an empty C++ answer (no upgrades) goes to the backup" 1 upgrades "ok T0 py|restarts 1|" FAKE_CPP=empty
check2 "paid: empty on both readers keeps the empty answer" 1 upgrades "ok T0 cpp:paid|restarts 1|" FAKE_CPP=empty FAKE_PY=error
check2 "paid: both readers fail: the C++ error" 1 info "error no Alpaca keys|restarts 1|" FAKE_CPP=error FAKE_PY=error
check2 "paid: no C++ reader binary: yfinance serves the run" 2 info "ok T0 py|ok T1 py|restarts 0|" OSA_TICKER_READER=${W}/missing
check2 "paid: OSA_YAHOO_SOURCE=cpp forces the C++ reader (no backup)" 1 info "error no Alpaca keys|restarts 0|" FAKE_CPP=error OSA_YAHOO_SOURCE=cpp
check2 "paid: a hung C++ reader (killed, restarted, hung): the backup answers" 1 info "ok T0 py|restarts 2|" FAKE_CPP=hang
check2 "paid: a C++ reader that dies (restarted, dies): the backup answers" 1 info "ok T0 py|restarts 2|" FAKE_CPP=die
check2 "paid: a chain with no implied volatility goes to the backup" 1 chain "ok T0 py|restarts 1|" FAKE_CPP=noiv
check2 "paid: a chain with no IV on both readers keeps the C++ one" 1 chain "ok T0 cpp:paid|restarts 1|" FAKE_CPP=noiv FAKE_PY=error
check2 "paid: profile score keys the C++ reader lacks come from the backup (not display keys), its own keys stay" 1 profile \
       'ok T0 cpp:paid sector="Technology",marketCap=5000000000000.0,forwardPE=-7.5,industry="Yahoo industry"|restarts 1|' FAKE_CPP=profile FAKE_PY_INFO=1 YST_SHOW_KEYS=1
check2 "paid: a failed key fill keeps the C++ profile" 1 profile \
       'ok T0 cpp:paid sector="Technology",marketCap=5000000000000.0|restarts 1|' FAKE_CPP=profile FAKE_PY=error YST_SHOW_KEYS=1
check2 "paid: the short interest (with the prior month and date) all from yfinance when the C++ lacks the pair" 1 info \
       'ok T0 cpp:paid sharesShort={"v":500,"t":"int"},floatShares={"v":1,"t":"int"},averageVolume={"v":1,"t":"int"},shortPercentOfFloat={"v":1,"t":"int"},shortRatio={"v":1,"t":"int"},sharesShortPriorMonth={"v":400,"t":"int"},dateShortInterest={"v":1793318400,"t":"int"}|restarts 1|' \
       FAKE_CPP=info FAKE_PY_INFO=1 YST_SHOW_KEYS=1
check2 "paid: yfinance without the whole short interest: none of it is mixed in" 1 info \
       'ok T0 cpp:paid sharesShort={"v":1,"t":"int"},floatShares={"v":1,"t":"int"},averageVolume={"v":1,"t":"int"},shortPercentOfFloat={"v":1,"t":"int"},shortRatio={"v":1,"t":"int"}|restarts 1|' \
       FAKE_CPP=info FAKE_PY_INFO=partial YST_SHOW_KEYS=1
check3 "paid: a hung backup: its short timeout once, then not asked again" 8 3 info \
       "error no Alpaca keys|error no Alpaca keys|error no Alpaca keys|restarts 1|" FAKE_CPP=error FAKE_PY=hang OSA_YAHOO_SERVE_TIMEOUT=30 OSA_YAHOO_BACKUP_TIMEOUT=2
check3 "paid: a hung key fill: its short timeout once, then no more fills" 8 3 profile \
       "ok T0 cpp:paid|ok T1 cpp:paid|ok T2 cpp:paid|restarts 1|" FAKE_CPP=profile FAKE_PY=hang OSA_YAHOO_SERVE_TIMEOUT=30 OSA_YAHOO_BACKUP_TIMEOUT=2
# free: yfinance first; the C++ reader (SEC EDGAR) the backup for the statements only (never IEX history)
check2 "free (OSA_DATA_FEEDS): yfinance answers" 1 info "ok T0 py|restarts 0|" OSA_DATA_FEEDS=free
check2 "free: a yfinance history error has no backup (no IEX bars)" 1 history "error Yahoo is down|restarts 0|" OSA_DATA_FEEDS=free FAKE_PY=error
check2 "free: a yfinance balance error goes to the C++ reader (--feed free)" 1 balance "ok T0 cpp:free|restarts 1|" OSA_DATA_FEEDS=free FAKE_PY=error
check2 "free: a yfinance info error has no backup" 1 info "error Yahoo is down|restarts 0|" OSA_DATA_FEEDS=free FAKE_PY=error
check2 "free: yfinance does not start: the statements from the C++ reader" 1 balance "python3: No module named no_such_module|ok T0 cpp:free|restarts 0|" OSA_DATA_FEEDS=free OSA_YAHOO_SERVE_MODULE=no_such_module
check2 "free: yfinance does not start: info fails at once" 1 info "python3: No module named no_such_module|error the Yahoo reader gave up (3 requests in a row with no answer)|restarts 0|" OSA_DATA_FEEDS=free OSA_YAHOO_SERVE_MODULE=no_such_module
check2 "free from \$OSA_DATA/flags/data_feeds" 1 balance "ok T0 cpp:free|restarts 1|" OSA_DATA=${W}/data_free FAKE_PY=error
check2 "OSA_DATA_FEEDS=paid overrides the flag file" 1 info "ok T0 cpp:paid|restarts 0|" OSA_DATA=${W}/data_free OSA_DATA_FEEDS=paid
mkdir -p ${W}/data_flip/flags
echo paid > ${W}/data_flip/flags/data_feeds
check2 "a changed flag file switches the mode in a running process (--follow)" 2 info "ok T0 cpp:paid|ok T1 py|restarts 1|" \
       OSA_DATA=${W}/data_flip YST_FLIP=${W}/data_flip/flags/data_feeds OSA_YAHOO_SERVE_QUIET=1
# the source line on stderr
t0=$(date +%s)
line=$(env OSA_TICKER_READER=${W}/fake_reader FAKE_CPP=error FAKE_PY_TAG=1 bash -c "$(declare -f run); W=${W} BIN=${BIN} run ok 1 info" 2>&1 >/dev/null | grep -c 'T0 info: ticker_serve (yfinance) (backup after cpp: Unavailable no Alpaca keys)')
result "the answering reader is named on stderr" "1" "${line}" ${t0}
echo "== yahoo_serve: ${passed} passed, ${failed} failed"
[ ${failed} -eq 0 ]
