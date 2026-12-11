#!/bin/bash
# run_osa_ocacore_export_tests.sh: automate/osa_ocacore_export.sh (python/osa_sip/osa_sip/ocacore_export.py, the DEV twin
# of osa_prod cpp/bin/osa_ocacore_export) on a scratch data root. The same fixtures and expectations as osa_prod's test,
# read with --data as the C++ reads them, plus: DEV writes only under $OSA_DEV_DATA (a write elsewhere is refused),
# --upload is refused (DEV never uploads), and byte-for-byte parity with the C++ when an osa_prod build is there
# (OSA_PROD_REPO, else ~/git/osa_prod). Covers: the contract's top level, the SIP paper capital from goal_start, round
# trips across ledgers (a night entry sold the next morning, target 1 then stop), entry reasons, an open position at
# the bar cache with its stop and target, day equities without today, AI cost and net, a KILL file, a TAM hold core,
# the owner's cores never exported, --cores / --print / bad options, the public file's code names, AI switch and
# private text guard (follow-up review W2: the C++'s, ported), and the website's own reader when php and the
# websites checkout are there.
#   automate/tests/run_osa_ocacore_export_tests.sh

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

set -u
HERE=$(cd "$(dirname "$0")/../.." && pwd)
T=$(mktemp -d) || exit 1
trap 'rm -rf "${T}"' EXIT
unset OSAvar OSAlogs OSAetc OSAproc OSAdb OSA_CORE OSA_CORE_MAIN_DATA OSA_PYTHON_HOME
export OSAdata="${T}/data" OSA_DATA="${T}/data" OSA_DEV_DATA="${T}/data" OSA_PUBLIC_REPO="${HERE}" OSA_REPO="${HERE}" TZ=America/New_York OSA_ALERT_ENV=/dev/null
# the program under test: the Python twin behind the C++'s name
B=${T}/bin
mkdir -p "${B}"
printf '#!/bin/bash\nPYTHONPATH=%s/python/osa_sip exec python3 -m osa_sip.ocacore_export "$@"\n' "${HERE}" > "${B}/osa_ocacore_export"
chmod +x "${B}/osa_ocacore_export"
# the prompts and presets the guard reads: osa_public keeps them (the published examples) in its osa_prod/ copy
PRIV=${HERE}/osa_prod
D=${OSAdata}
NOW=2026-12-03T11:00:00
PASS=0 FAIL=0
ok()   { PASS=$((PASS + 1)); }
bad()  { FAIL=$((FAIL + 1)); echo "FAIL: $*"; }
check() {  # check NAME PY_EXPR (j = the export)
    local r
    r=$(python3 -c "import json,sys; j=json.load(open(sys.argv[1])); c={x['key']: x for x in j['cores']}; print('ok' if ($2) else 'no')" "${OUTF}" 2>&1)
    [ "${r}" == "ok" ] && ok || bad "$1: ${2} -> ${r}"
}

order() {   # order TIME TICKER SIDE QTY CID PURPOSE LIMIT [LEG] [TYPE] [STOP]
    printf '{"time": "%s", "event": "placed", "intent": {"ticker": "%s", "leg": "%s", "side": "%s", "order_type": "%s", "quantity": %s, "client_order_id": "%s", "limit_price": %s, "stop_price": %s, "purpose": "%s", "session": "ALL"}, "order_id": "VIRT-%s"}\n' \
        "$1" "$2" "${8:-b1}" "$3" "${9:-LIMIT}" "$4" "$5" "$7" "${10:-null}" "$6" "$5"
}
fill() {    # fill TIME TICKER CID QTY PRICE
    printf '{"time": "%s", "event": "status", "client_order_id": "%s", "ticker": "%s", "status": "FILLED", "filled_qty": %s, "filled_price": %s}\n' "$1" "$3" "$2" "$4" "$5"
}
levels() {  # levels TIME TICKER STATE RR STOP T1
    printf '{"time": "%s", "event": "entry_mode", "ticker": "%s", "mode": "full", "reads": {"Entry_State": "%s"}, "levels": {"Reward_Risk": %s, "Stop_Exit": %s, "Sell_Target_1": %s, "Sell_Target_2": %s}}\n' "$1" "$2" "$3" "$4" "$5" "$6" "$6"
}
P=${D}/trading/webull/paper
mkdir -p "${P}/night" "${D}/cores" "${D}/etc/osa_hold_manager" "${D}/var/osa_sip/cache/bars1m/2026-12-03"
echo '{"goal_base_capital": 25000.0, "goal_start": "2026-12-01", "virtual_cash": 25000.0}' > "${D}/trading/trade_settings_paper.json"
echo '{"cores": {"public": {}, "personal": {}, "ai_core_a": {}}, "production": "public"}' > "${D}/cores/registry.json"
# the public site config (personal 12/10/2026): code names only, the AI trader on
SITECFG=${D}/etc/ocacore_site.json
echo '{"show_ai": true, "ai_core": "ai_core_a", "code_names": {"public": "phobos", "personal": "tshark", "ai_core_a": "deimos"}}' > "${SITECFG}"
# before the start: left out
{ order 2026-11-30T10:00:00 OLD BUY 10 c1 entry 5; fill 2026-11-30T10:01:00 OLD c1 10 5; order 2026-11-30T11:00:00 OLD SELL 10 c2 exit 9 x1t; fill 2026-11-30T11:01:00 OLD c2 10 9; } > "${P}/2026-11-30.jsonl"
# 12/01: AAA 100 @ 10, half at target 1 (11), half stopped (9.5): +50 - 25 = +25
{
    levels 2026-12-01T09:59:00 AAA "Runner pullback" 2.5 9.5 11
    order 2026-12-01T10:00:00 AAA BUY 100 a1 entry 10
    fill  2026-12-01T10:01:00 AAA a1 100 10
    order 2026-12-01T10:02:00 AAA SELL 50 a2 exit 11 x1t
    order 2026-12-01T10:02:00 AAA SELL 100 a3 exit null x1s STOP_LOSS 9.5
    fill  2026-12-01T10:30:00 AAA a2 50 11
    fill  2026-12-01T11:00:00 AAA a3 50 9.5
} > "${P}/2026-12-01.jsonl"
# 12/02: BBB loss -40 (flatten); night: CCC 10 @ 20 at 21:00, sold 12/03 09:35 at 21 (+10, closes 12/03)
{ order 2026-12-02T10:00:00 BBB BUY 20 b1 entry 5; fill 2026-12-02T10:01:00 BBB b1 20 5; order 2026-12-02T19:50:00 BBB SELL 20 b2 flatten 3 fl; fill 2026-12-02T19:51:00 BBB b2 20 3; } > "${P}/2026-12-02.jsonl"
{ order 2026-12-02T21:00:00 CCC BUY 10 n1 entry 20; fill 2026-12-02T21:01:00 CCC n1 10 20; } > "${P}/night/2026-12-02.jsonl"
# 12/03 (today): CCC sold; DDD open 10 @ 50 with a stop 48 and a target 55 working, marked at the bar cache 52
{
    order 2026-12-03T09:35:00 CCC SELL 10 n2 exit 21 x1t; fill 2026-12-03T09:36:00 CCC n2 10 21
    levels 2026-12-03T09:59:00 DDD "Buy window" 2 48 55
    order 2026-12-03T10:00:00 DDD BUY 10 d1 entry 50; fill 2026-12-03T10:01:00 DDD d1 10 50
    order 2026-12-03T10:02:00 DDD SELL 10 d2 exit null x1s STOP_LOSS 48
    order 2026-12-03T10:02:00 DDD SELL 10 d3 exit 55 x1t
    order 2026-12-03T11:30:00 EEE BUY 10 e1 entry 5; fill 2026-12-03T11:31:00 EEE e1 10 5
} > "${P}/2026-12-03.jsonl"
echo '[{"t": "2026-12-03T15:30:00Z", "c": 51.0}, {"t": "2026-12-03T15:59:00Z", "c": 52.0}, {"t": "2026-12-03T16:30:00Z", "c": 60.0}]' > "${D}/var/osa_sip/cache/bars1m/2026-12-03/DDD.json"

# the author's SIP core: a trade that must never show
mkdir -p "${D}/cores/personal/trading/webull/virtual"
echo '{"name": "personal", "run_mode": "virtual"}' > "${D}/cores/personal/core.json"
echo '{"created": "2026-12-01T04:00:00", "start_cash": 10000.0}' > "${D}/cores/personal/trading/webull/virtual/account.json"
{ order 2026-12-01T10:00:00 DOUG BUY 10 g1 entry 5; fill 2026-12-01T10:01:00 DOUG g1 10 5; } > "${D}/cores/personal/trading/webull/virtual/2026-12-01.jsonl"

# the Claude AI SIP core: 10k from 12/01; FFF +30 with the AI plan's reason; AI cost 1.50 + 0.50
C=${D}/cores/ai_core_a
mkdir -p "${C}/trading/webull/virtual" "${C}/agent/2026-12-01" "${C}/agent/2026-12-02"
echo '{"name": "ai_core_a", "run_mode": "virtual", "agent": {"enabled": true}}' > "${C}/core.json"
echo '{"created": "2026-12-01T04:00:04", "start_cash": 10000.0, "cash": 10030.0}' > "${C}/trading/webull/virtual/account.json"
{ order 2026-12-01T09:31:00 FFF BUY 10 f1 entry 10; fill 2026-12-01T09:32:00 FFF f1 10 10; order 2026-12-01T09:40:00 FFF SELL 10 f2 exit 13 x1t; fill 2026-12-01T09:41:00 FFF f2 10 13; } > "${C}/trading/webull/virtual/2026-12-01.jsonl"
: > "${C}/trading/webull/virtual/2026-12-02.jsonl"
echo '{"schema": "trade_plan/1", "entries": [{"ticker": "FFF", "buy": 10, "stop": 9, "reason": "[list pullback] early plan"}], "reason": "x"}' > "${C}/agent/2026-12-01/trade_plan_20261201_090000.json"
echo '{"schema": "trade_plan/1", "entries": [{"ticker": "FFF", "buy": 10, "stop": 9, "reason": "[list pullback] the plan before the entry"}], "reason": "x"}' > "${C}/agent/2026-12-01/trade_plan_20261201_093000.json"
echo '{"schema": "trade_plan/1", "entries": [{"ticker": "FFF", "buy": 11, "stop": 9, "reason": "a later plan"}], "reason": "x"}' > "${C}/agent/2026-12-01/trade_plan_20261201_100000.json"
echo '{"cost_usd": 1.0}' > "${C}/agent/2026-12-01/costs.jsonl"; echo '{"cost_usd": 0.5}' >> "${C}/agent/2026-12-01/costs.jsonl"
echo '{"cost_usd": 0.5}' > "${C}/agent/2026-12-02/costs.jsonl"
mkdir -p "${C}/var/osa_sip_trader_manager/virtual"
NOWE=$(date -d "2026-12-03 11:00" +%s)
printf '{"pid": %s, "now": %s}\n' $$ ${NOWE} > "${C}/var/osa_sip_trader_manager/virtual/state.json"

# the TAM hold cores: Claude (exported) and personal (never)
echo '{"cores": ["main", "personal", "ai_core_a"], "trader_mode": "virtual", "trader_main": true}' > "${D}/etc/osa_hold_manager/tam.json"
# the production TAM hold trader (personal 12/10/2026: trader_main on, virtual): the main root's own virtual_tam account
mkdir -p "${D}/trading/webull/virtual_tam" "${D}/trading/webull/virtual/hold_tam" "${D}/all_stocks/PPP"
echo '{"created": "2026-12-02T09:35:00", "start_cash": 50000.0, "cash": 49500.0, "unsettled": [], "positions": {"PPP": {"shares": 5, "cost": 500.0}}, "last": {"PPP": 104.0}, "shorts": {}}' > "${D}/trading/webull/virtual_tam/account.json"
cat > "${D}/trading/webull/virtual/hold_tam/book.json" <<'EOF2'
{"start_day": "2026-12-02", "positions": {"tam-PPP-20261202": {"ticker": "PPP", "side": "long", "status": "open", "shares": 5, "cost": 500.0, "stop": 90.0, "realized": 0.0,
   "entered": "2026-12-02T09:40:00", "orders": {"p1": {"day": "2026-12-02", "side": "BUY", "filled_qty": 5, "filled_price": 100.0, "leg": "e", "status": "FILLED"}}}}, "closed": []}
EOF2
H=${D}/cores/hold/tam/ai_core_a
mkdir -p "${H}/trading/webull/virtual/hold_tam" "${H}/agent/hold_tam/2026-12-01" "${D}/all_stocks/HHH"
cat > "${H}/trading/webull/virtual/account.json" <<'EOF'
{"created": "2026-12-01T13:10:38", "start_cash": 50000.0, "cash": 49050.0, "unsettled": [], "positions": {"HHH": {"shares": 10, "cost": 1000.0}}, "last": {"HHH": 110.0}, "shorts": {}}
EOF
cat > "${H}/trading/webull/virtual/hold_tam/book.json" <<'EOF'
{"start_day": "2026-12-01", "positions": {"ai-tam-HHH-20261201_100000": {"ticker": "HHH", "side": "long", "status": "open", "shares": 10, "cost": 1000.0, "stop": 95.0, "realized": 0.0,
   "plan_id": "ai-tam-HHH-20261201_100000", "entered": "2026-12-01T10:05:00",
   "orders": {"o1": {"day": "2026-12-01", "side": "BUY", "filled_qty": 10, "filled_price": 100.0, "leg": "e", "status": "FILLED"}}}},
 "closed": [
  {"ticker": "III", "side": "long", "status": "closed", "cost": 500.0, "proceeds": 550.0, "realized": 50.0, "plan_id": "ai-tam-III-20261201_100000",
   "entered": "2026-12-01T10:06:00", "closed": "2026-12-02T11:00:00", "close_reason": "Target 1 hit",
   "orders": {"o2": {"day": "2026-12-01", "side": "BUY", "filled_qty": 5, "filled_price": 100.0}, "o3": {"day": "2026-12-02", "side": "SELL", "filled_qty": 5, "filled_price": 110.0, "leg": "x1t"}}},
  {"ticker": "JJJ", "side": "long", "status": "closed", "cost": 0.0, "proceeds": 0.0, "realized": 0.0, "closed": "2026-12-02T09:40:00", "close_reason": "Cancelled: no longer in the top 10", "orders": {}}]}
EOF
for d in 2026-12-01 2026-12-02 2026-12-03; do : > "${H}/trading/webull/virtual/hold_tam/${d}.jsonl"; done
echo '{"entries": [{"ticker": "HHH", "entry_low": 99, "entry_high": 101, "stop": 95, "targets": [120, 130], "reason": "[near-high momentum] HHH plan"}, {"ticker": "III", "reason": "[pullback] III plan"}]}' > "${H}/agent/hold_tam/2026-12-01/trade_plan_20261201_100000.json"
echo '{"cost_usd": 0.25}' > "${H}/agent/hold_tam/2026-12-01/costs.jsonl"
printf 'Date,Time,Timezone,Open,High,Low,Close,Volume\n2026-11-30,00:00:00,,1,1,1,99,1\n2026-12-01,00:00:00,,1,1,1,102,1\n2026-12-02,00:00:00,,1,1,1,104,1\n' > "${D}/all_stocks/HHH/HHH_bars_20261203_030000.csv"
HD=${D}/cores/hold/tam/personal/trading/webull/virtual
mkdir -p "${HD}/hold_tam"
echo '{"created": "2026-12-01T13:00:00", "start_cash": 50000.0, "cash": 40000.0, "positions": {"DGHOLD": {"shares": 1, "cost": 10}}, "last": {}}' > "${HD}/account.json"

# ---- run ----
OUTF=${D}/ocacore/osa_cores.json
# every internal core (the old default; the public default is checked after these)
ALL=sip_rules,sip_claude_code_ai,sip_gemini_ai,tam_claude_code_ai,fam_claude_code_ai,tam_gemini_ai,fam_gemini_ai
R=$("${B}/osa_ocacore_export" --data "${D}" --now ${NOW} --cores ${ALL} 2>&1); rc=$?
[ ${rc} -eq 0 ] && ok || bad "export rc ${rc}: ${R}"
grep -qF "no data for sip_gemini_ai" <<< "${R}" && ok || bad "a core with no data is skipped and named: ${R}"
[ -f "${OUTF}" ] && [ ! -e "${OUTF}.tmp" ] && ok || bad "the export is written atomically (${OUTF})"
check top "j['schema'] == 'ocacore-site/1' and j['project'] == 'osa' and j['generated_utc'] == '2026-12-03T16:00:00Z' and j['generated_epoch'] == ${NOWE}"
check order "[x['key'] for x in j['cores']] == ['sip_rules', 'sip_claude_code_ai', 'tam_claude_code_ai']"
check no_personal "'personal' not in json.dumps(j).lower() and 'DOUG' not in json.dumps(j) and 'DGHOLD' not in json.dumps(j)"
check no_paths "'/' + 'home' not in json.dumps(j) and '${T}' not in json.dumps(j) and 'VIRT-' not in json.dumps(j) and 'cid' not in json.dumps(j)"
# SIP paper
check paper_capital "c['sip_rules']['starting_cash'] == 25000 and c['sip_rules']['started'] == '2026-12-01T04:00:00' and c['sip_rules']['mode'] == 'paper' and c['sip_rules']['kind'] == 'rules'"
check paper_no_old "all(t['symbol'] != 'OLD' for t in c['sip_rules']['trades'])"
check paper_trades "[(t['symbol'], t['pnl']) for t in c['sip_rules']['trades']] == [('AAA', 25.0), ('BBB', -40.0), ('CCC', 10.0)]"
check paper_exit "[t['exit_reason'] for t in c['sip_rules']['trades']] == ['target 1, then stop', 'flatten', 'target 1']"
check paper_carry "c['sip_rules']['trades'][2]['opened'] == '2026-12-02T21:01:00' and c['sip_rules']['trades'][2]['closed'] == '2026-12-03T09:36:00'"
check paper_reason "c['sip_rules']['trades'][0]['reason'] == 'Runner pullback, full size, reward/risk 2.50' and c['sip_rules']['trades'][0]['qty'] == 100 and c['sip_rules']['trades'][0]['entry'] == 10 and c['sip_rules']['trades'][0]['exit'] == 10.25"
check paper_days "c['sip_rules']['days'] == [{'date': '2026-12-01', 'equity': 25025.0, 'realized': 25.0, 'pnl': 25.0, 'trades': 1}, {'date': '2026-12-02', 'equity': 24985.0, 'realized': -40.0, 'pnl': -40.0, 'trades': 1}]"
check paper_pos "[(p['symbol'], p['qty'], p['entry'], p['mark'], p['stop'], p['targets'], p['unrealized']) for p in c['sip_rules']['positions']] == [('DDD', 10, 50, 52, 48, [55], 20.0)]"
check paper_score "(s := c['sip_rules']['score']) and s['realized'] == -5.0 and s['unrealized'] == 20.0 and s['equity'] == 25015.0 and s['pnl'] == 15.0 and s['today_pnl'] == 30.0 and s['wins'] == 2 and s['losses'] == 1 and s['closes'] == 3 and s['entries'] == 4 and s['win_rate'] == 66.7 and s['max_drawdown'] == 40.0 and 'ai_cost' not in s"
check paper_future "all(p['symbol'] != 'EEE' for p in c['sip_rules']['positions'])"
check paper_link "c['sip_rules']['link'] == '/stocks/sip/trader.php'"
# the AI SIP core
check ai_core "(x := c['sip_claude_code_ai']) and x['starting_cash'] == 10000 and x['mode'] == 'virtual' and x['kind'] == 'ai' and x['running'] is True and x['status'] == 'active' and x['link'] == '/stocks/'"
check ai_reason "c['sip_claude_code_ai']['trades'][0]['reason'] == '[list pullback] the plan before the entry' and c['sip_claude_code_ai']['trades'][0]['pnl'] == 30.0"
check ai_cost "(s := c['sip_claude_code_ai']['score']) and s['ai_cost'] == 2.0 and s['net_after_ai'] == 28.0 and s['equity'] == 10030.0"
check ai_days "[d['date'] for d in c['sip_claude_code_ai']['days']] == ['2026-12-01', '2026-12-02']"
# the TAM hold core
check hold "(x := c['tam_claude_code_ai']) and x['starting_cash'] == 50000 and x['model'] == 'TAM' and x['started'] == '2026-12-01T13:10:38'"
check hold_score "(s := c['tam_claude_code_ai']['score']) and s['equity'] == 50150.0 and s['pnl'] == 150.0 and s['realized'] == 50.0 and s['unrealized'] == 100.0 and s['closes'] == 1 and s['entries'] == 2 and s['ai_cost'] == 0.25"
check hold_pos "[(p['symbol'], p['qty'], p['entry'], p['mark'], p['stop'], p['targets'], p['opened']) for p in c['tam_claude_code_ai']['positions']] == [('HHH', 10, 100, 110, 95, [120, 130], '2026-12-01T10:05:00')]"
check hold_trades "[(t['symbol'], t['pnl'], t['entry'], t['exit'], t['reason'], t['exit_reason']) for t in c['tam_claude_code_ai']['trades']] == [('III', 50.0, 100.0, 110.0, '[pullback] III plan', 'target 1')]"
check hold_days "c['tam_claude_code_ai']['days'] == [{'date': '2026-12-01', 'equity': 50020.0, 'realized': 0.0, 'unrealized': 20.0}, {'date': '2026-12-02', 'equity': 50090.0, 'realized': 50.0, 'unrealized': 40.0}]"
check hold_running "c['tam_claude_code_ai']['running'] is False and c['tam_claude_code_ai']['status'] == 'stopped'"

# the public default (personal 12/08/2026): the production trader and ONE AI trader, generic name, no model named
rm -f "${OUTF}"
R=$("${B}/osa_ocacore_export" --data "${D}" --now ${NOW} 2>&1); rc=$?
[ ${rc} -eq 0 ] && ok || bad "default export rc ${rc}: ${R}"
check public_order "[x['key'] for x in j['cores']] == ['sip_rules', 'tam_rules', 'sip_ai', 'tam_ai']"
check tam_rules "(x := c['tam_rules']) and x['kind'] == 'rules' and x['model'] == 'TAM' and x['code_name'] == 'phobos' and x['starting_cash'] == 50000 and x['link'] == '/stocks/tam/' and x['mode'] == 'virtual' and x['score']['equity'] == 50020.0 and 'ai_cost' not in x['score'] and [p['symbol'] for p in x['positions']] == ['PPP']"
check tam_ai_public "(x := c['tam_ai']) and x['kind'] == 'ai' and x['code_name'] == 'deimos' and x['label'] == 'TAM AI Trader' and x['score']['equity'] == 50150.0"
check public_label "c['sip_ai']['label'] == 'SIP AI Trader' and c['sip_ai']['code_name'] == 'deimos' and c['sip_rules']['label'] == 'SIP Rule Based Trader' and c['sip_rules']['code_name'] == 'phobos' and c['sip_ai']['kind'] == 'ai' and c['sip_ai']['score']['equity'] == 10030.0"
check public_no_model "not any(w in json.dumps(j).lower() for w in ('claude', 'gemini', 'anthropic', 'sonnet', 'google', 'openai', 'gpt'))"

# ---- the public site config (personal 12/10/2026): code names, the prod core switch, the AI switch, the leak check ----
pub() {   # pub [ARGS]: the public export of ${D} printed
    "${B}/osa_ocacore_export" --data "${D}" --now ${NOW} --print "$@" 2>&1
}
pcheck() {  # pcheck NAME JSON PY_EXPR (j = the export, c = its cores by key)
    local r
    r=$(python3 -c "import json,sys; j=json.loads(sys.argv[1]); c={x['key']: x for x in j['cores']}; print('ok' if ($3) else 'no')" "$2" 2>&1)
    [ "${r}" == "ok" ] && ok || bad "$1: ${3} -> ${r} :: ${2:0:200}"
}
cfg() { echo "$1" > "${SITECFG}"; }
CFG_ON='{"show_ai": true, "ai_core": "ai_core_a", "code_names": {"public": "phobos", "personal": "tshark", "ai_core_a": "deimos"}}'
# fail closed: no config file = no code names = nothing published, never a real name
rm -f "${SITECFG}"
J=$(pub); pcheck no_config "${J}" "j['cores'] == [] and j['public_names'] is True"
R=$("${B}/osa_ocacore_export" --data "${D}" --now ${NOW} --out "${D}/nc.json" 2>&1)   # (DEV: under $OSA_DEV_DATA)
grep -qF "sip_rules (no code name)" <<< "${R}" && grep -qF "tam_rules (no code name)" <<< "${R}" && grep -qF "tam_ai (no ai_core)" <<< "${R}" && ok || bad "no config: the log names what was held back: ${R}"
# a code name that is a real core name or an AI model name is no code name
cfg '{"ai_core": "ai_core_a", "code_names": {"public": "personal", "ai_core_a": "Claude 2"}}'
J=$(pub); pcheck bad_code_names "${J}" "j['cores'] == []"
cfg '{"ai_core": "ai_core_a", "code_names": {"public": "bad/name", "ai_core_a": "deimos"}}'
J=$(pub); pcheck bad_code_name_chars "${J}" "[x['key'] for x in j['cores']] == ['sip_ai', 'tam_ai']"
# only the rule core has a code name: only it is published
cfg '{"ai_core": "ai_core_a", "code_names": {"public": "phobos"}}'
J=$(pub); pcheck rule_only "${J}" "[(x['key'], x['code_name']) for x in j['cores']] == [('sip_rules', 'phobos'), ('tam_rules', 'phobos')]"
# the AI switch: show_ai false = no AI trader in the file, --list-public without sip_ai
cfg '{"show_ai": false, "ai_core": "ai_core_a", "code_names": {"public": "phobos", "ai_core_a": "deimos"}}'
J=$(pub); pcheck ai_off "${J}" "[x['key'] for x in j['cores']] == ['sip_rules', 'tam_rules'] and j['show_ai'] is False and 'deimos' not in json.dumps(j) and not any(x['kind'] == 'ai' for x in j['cores'])"
[ "$("${B}/osa_ocacore_export" --data "${D}" --list-public | tr '\n' ' ')" == "sip_rules tam_rules fam_rules " ] && ok || bad "--list-public with show_ai off"
cfg "${CFG_ON}"
[ "$("${B}/osa_ocacore_export" --data "${D}" --list-public | tr '\n' ' ')" == "sip_rules tam_rules fam_rules sip_ai tam_ai fam_ai " ] && ok || bad "--list-public with show_ai on"
J=$(pub); pcheck ai_on "${J}" "[(x['key'], x['code_name']) for x in j['cores']] == [('sip_rules', 'phobos'), ('tam_rules', 'phobos'), ('sip_ai', 'deimos'), ('tam_ai', 'deimos')] and j['show_ai'] is True"
# the production hold trader off (trader_main false): its TAM book is not published, the AI one still is
sed -i 's/"trader_main": true/"trader_main": false/' "${D}/etc/osa_hold_manager/tam.json"
J=$(pub); pcheck trader_main_off "${J}" "[x['key'] for x in j['cores']] == ['sip_rules', 'sip_ai', 'tam_ai']"
sed -i 's/"trader_main": false/"trader_main": true/' "${D}/etc/osa_hold_manager/tam.json"
# the prod core switch: promoting personal changes the published code name with no code change (tshark), never "personal"
echo '{"cores": {"public": {}, "personal": {}, "ai_core_a": {}}, "production": "personal"}' > "${D}/cores/registry.json"
J=$(pub); pcheck prod_personal "${J}" "c['sip_rules']['code_name'] == 'tshark' and c['tam_rules']['code_name'] == 'tshark' and 'personal' not in json.dumps(j).lower() and 'phobos' not in json.dumps(j)"
# a production core without a code name: its rule trader is not published at all
cfg '{"ai_core": "ai_core_a", "code_names": {"public": "phobos", "ai_core_a": "deimos"}}'
J=$(pub); pcheck prod_no_code "${J}" "[x['key'] for x in j['cores']] == ['sip_ai', 'tam_ai'] and 'phobos' not in json.dumps(j)"
# an AI production core is never shown as the rule based trader (and the AI slot is never the production core)
cfg "${CFG_ON}"
echo '{"cores": {"public": {}, "personal": {}, "ai_core_a": {}}, "production": "ai_core_a"}' > "${D}/cores/registry.json"
J=$(pub); pcheck prod_ai "${J}" "j['cores'] == []"
echo '{"cores": {"public": {}, "personal": {}, "ai_core_a": {}}, "production": "public"}' > "${D}/cores/registry.json"

# the leak check: real core names, the private AI prompts and the private core presets never reach the public file. A
# copy of the data whose AI trader's plan reasons quote them (the prompt text and preset names come from this repo).
L=${T}/leak
cp -a "${D}" "${L}"
LC=${L}/cores/ai_core_a
PROMPT_LINE=$(grep -h -E '^[A-Za-z].{80,}' "${PRIV}"/cpp/osa_trader/prompts/*.md | head -1)
PRESET_KEY=$(python3 -c "import json,sys; p=json.load(open(sys.argv[1])); print(next(k for v in p['presets'].values() for k in v if '_' in k))" "${PRIV}/cpp/osa_cores/core_presets.json")
[ -n "${PROMPT_LINE}" ] && [ -n "${PRESET_KEY}" ] && ok || bad "the leak fixture needs the private prompts and presets in ${PRIV}/cpp"
{
    order 2026-12-02T09:31:00 GGG BUY 10 l1 entry 10; fill 2026-12-02T09:32:00 GGG l1 10 10; order 2026-12-02T09:40:00 GGG SELL 10 l2 exit 11 x1t; fill 2026-12-02T09:41:00 GGG l2 10 11
    order 2026-12-02T09:31:00 KKK BUY 10 l3 entry 10; fill 2026-12-02T09:32:00 KKK l3 10 10; order 2026-12-02T09:40:00 KKK SELL 10 l4 exit 11 x1t; fill 2026-12-02T09:41:00 KKK l4 10 11
    order 2026-12-02T09:31:00 LLL BUY 10 l5 entry 10; fill 2026-12-02T09:32:00 LLL l5 10 10; order 2026-12-02T09:40:00 LLL SELL 10 l6 exit 11 x1t; fill 2026-12-02T09:41:00 LLL l6 10 11
    order 2026-12-02T09:31:00 MMM BUY 10 l7 entry 10; fill 2026-12-02T09:32:00 MMM l7 10 10; order 2026-12-02T09:40:00 MMM SELL 10 l8 exit 11 x1t; fill 2026-12-02T09:41:00 MMM l8 10 11
    order 2026-12-02T09:31:00 NNN BUY 10 l9 entry 10; fill 2026-12-02T09:32:00 NNN l9 10 10; order 2026-12-02T09:40:00 NNN SELL 10 la exit 11 x1t; fill 2026-12-02T09:41:00 NNN la 10 11
} > "${LC}/trading/webull/virtual/2026-12-02.jsonl"
python3 - "${LC}/agent/2026-12-02/trade_plan_20261202_090000.json" "${PROMPT_LINE}" "${PRESET_KEY}" <<'PYEOF'
import json, sys
path, prompt, key = sys.argv[1:4]
e = lambda t, r: {"ticker": t, "buy": 10, "stop": 9, "reason": r}
json.dump({"schema": "trade_plan/1", "reason": "x", "entries": [
    e("GGG", "as told: " + prompt), e("KKK", "the personal core and ai_core_a both like it"),
    e("LLL", "raised " + key + " for this one"), e("MMM", "Claude says buy the dip"), e("NNN", "[list pullback] clean reason")]},
    open(path, "w"))
PYEOF
LJ=$("${B}/osa_ocacore_export" --data "${L}" --now ${NOW} --print 2>&1)
pcheck leak_reasons "${LJ}" "[(t['symbol'], t['reason']) for t in c['sip_ai']['trades'] if t['symbol'] in ('GGG', 'KKK', 'LLL', 'MMM', 'NNN')] == [('GGG', 'AI trade plan'), ('KKK', 'AI trade plan'), ('LLL', 'AI trade plan'), ('MMM', 'AI trade plan'), ('NNN', '[list pullback] clean reason')]"
# an independent scan of every string in the public file: no real core name (whole word), no 8 words in a row of a
# private prompt or the presets, no preset setting name, no AI model name
R=$(python3 - "${LJ}" "${PRIV}" "${L}" <<'PYEOF'
import glob, json, os, re, sys
j = json.loads(sys.argv[1]); repo, data = sys.argv[2], sys.argv[3]
names = set(json.load(open(data + "/cores/registry.json"))["cores"]) | {"personal", "personal", "public"}
names |= {n for n in os.listdir(data + "/cores") if os.path.isdir(os.path.join(data, "cores", n)) and n != "hold"}
words = lambda s: re.findall(r"[a-z0-9]+", s.lower())
sh = set()
texts = [open(f).read() for f in glob.glob(repo + "/cpp/osa_trader/prompts/*.md")] + [open(repo + "/cpp/osa_cores/core_presets.json").read()]
for t in texts:
    w = words(t); sh |= {" ".join(w[i:i + 8]) for i in range(len(w) - 7)}
keys = set()
def walk(v):
    if isinstance(v, dict):
        for k, x in v.items():
            if "_" in k: keys.add(k.lower())
            walk(x)
    elif isinstance(v, list):
        for x in v: walk(x)
walk(json.load(open(repo + "/cpp/osa_cores/core_presets.json")))
bad = []
def strings(v):
    if isinstance(v, str): yield v
    elif isinstance(v, dict):
        for x in v.values(): yield from strings(x)
    elif isinstance(v, list):
        for x in v: yield from strings(x)
for s in strings(j):
    low = s.lower()
    for n in names | keys:
        if re.search(r"(?<![a-z0-9_])" + re.escape(n.lower()) + r"(?![a-z0-9_])", low): bad.append(("name", n, s))
    w = words(s)
    if any(" ".join(w[i:i + 8]) in sh for i in range(len(w) - 7)): bad.append(("prompt", s))
    if re.search(r"claude|gemini|anthropic|openai|gpt|sonnet|opus|haiku", low): bad.append(("ai", s))
print("ok" if not bad and len(j["cores"]) == 4 else bad[:5] or len(j["cores"]))
PYEOF
)
[ "${R}" == "ok" ] && ok || bad "leak scan of the public file: ${R}"

# a killed AI core is stopped; --cores picks and orders; --print writes nothing
touch "${C}/agent/KILL"
rm -f "${OUTF}"
J=$("${B}/osa_ocacore_export" --data "${D}" --now ${NOW} --print --cores tam_claude_code_ai,sip_claude_code_ai 2>&1)
[ ! -e "${OUTF}" ] && ok || bad "--print writes nothing"
python3 -c "import json,sys; j=json.loads(sys.argv[1]); assert [x['key'] for x in j['cores']] == ['tam_claude_code_ai', 'sip_claude_code_ai']; assert j['cores'][1]['status'] == 'stopped' and j['cores'][1]['running'] is False" "${J}" && ok || bad "--cores order / KILL stopped: ${J:0:300}"
"${B}/osa_ocacore_export" --cores nosuch > /dev/null 2>&1; [ $? -eq 64 ] && ok || bad "an unknown core is 64"
"${B}/osa_ocacore_export" --bogus > /dev/null 2>&1; [ $? -eq 64 ] && ok || bad "a bad option is 64"

# the DEV wrapper: --force writes under $OSA_DEV_DATA; --upload is refused; a write outside $OSA_DEV_DATA is refused
rm -f "${OUTF}"
R=$("${HERE}/automate/osa_ocacore_export.sh" --force --data "${D}" --now ${NOW} 2>&1)
[ -e "${OUTF}" ] && grep -qF "osa_ocacore_export: " <<< "${R}" && ok || bad "wrapper --force writes: ${R}"
R=$("${HERE}/automate/osa_ocacore_export.sh" --upload --force --data "${D}" 2>&1); rc=$?
[ ${rc} -eq 64 ] && grep -qF "never uploads" <<< "${R}" && ok || bad "wrapper --upload refused (64): ${rc} ${R}"
# OSA_OCACORE_HIDE (as production's wrapper, review 12/10 F1): a hide list that hides every public core writes none
ALL=$("${B}/osa_ocacore_export" --data "${D}" --list-public | tr '\n' ' ')
rm -f "${OUTF}"
R=$(OSA_OCACORE_HIDE="${ALL}" "${HERE}/automate/osa_ocacore_export.sh" --force --data "${D}" --now ${NOW} 2>&1)
N=$(jq '.cores | length' "${OUTF}" 2>/dev/null)
[ -n "${ALL// /}" ] && [ "${N}" == 0 ] && ok || bad "OSA_OCACORE_HIDE of every public core (${ALL}): ${N} cores written, want 0: ${R:0:200}"
J=$("${B}/osa_ocacore_export" --data "${D}" --now ${NOW} --print --cores "" 2>&1)
[ "$(jq '.cores | length' <<< "${J}" 2>/dev/null)" == 0 ] && ok || bad "an empty --cores is zero cores, not all: ${J:0:200}"
FIRST=$(awk '{print $1}' <<< "${ALL}")
rm -f "${OUTF}"
R=$(OSA_OCACORE_HIDE="${FIRST}" "${HERE}/automate/osa_ocacore_export.sh" --force --data "${D}" --now ${NOW} 2>&1)
python3 -c "import json,sys; ks=[c['key'] for c in json.load(open(sys.argv[1]))['cores']]; assert sys.argv[2] not in ks and ks, ks" "${OUTF}" "${FIRST}" && ok || bad "OSA_OCACORE_HIDE of one core (${FIRST}) leaves the others: ${R:0:200}"
R=$("${B}/osa_ocacore_export" --data "${D}" --out "${T}/elsewhere/osa_cores.json" 2>&1); rc=$?
[ ${rc} -eq 1 ] && [ ! -e "${T}/elsewhere/osa_cores.json" ] && ok || bad "a write outside OSA_DEV_DATA is refused: ${rc} ${R}"

# parity with the C++ (osa_prod), when it is built
PROD=${OSA_PROD_REPO:-${HOME}/git/osa_prod}
if [ -x "${PROD}/cpp/bin/osa_ocacore_export" ] && "${PROD}/cpp/bin/osa_ocacore_export" --list > /dev/null 2>&1; then
    rm -f "${C}/agent/KILL"
    "${PROD}/cpp/bin/osa_ocacore_export" --data "${D}" --now ${NOW} --print > "${T}/cpp.json" 2>&1
    "${B}/osa_ocacore_export" --data "${D}" --now ${NOW} --print > "${T}/py.json" 2>&1
    cmp -s "${T}/cpp.json" "${T}/py.json" && ok || bad "byte-for-byte parity with ${PROD}/cpp/bin/osa_ocacore_export: $(diff "${T}/cpp.json" "${T}/py.json" | head -5)"
else
    echo "SKIP: parity with the C++ (no ${PROD}/cpp/bin/osa_ocacore_export)"
fi

# the website's reader (websites repo, when checked out next to this repo)
WEB=${OSA_WEBSITES_REPO:-$(cd "${HERE}/.." && pwd)/websites}
case "${HERE}" in */.claude/worktrees/*) WEB=${OSA_WEBSITES_REPO:-${HERE%%/osa_public/.claude/*}/websites} ;; esac
PHPF=${WEB}/datareel/ocacore/php/ocacore_cores.php
if command -v php > /dev/null 2>&1 && [ -f "${PHPF}" ]; then
    "${B}/osa_ocacore_export" --data "${D}" > /dev/null 2>&1
    S=$(cd "${WEB}" && OSA_DATA="${D}" php -r '$_SERVER["SCRIPT_FILENAME"]="x"; require "datareel/ocacore/php/ocacore_cores.php"; $p = ocacore_project("osa"); echo $p["state"], " ", count($p["cores"]);' 2>&1)
    [ "${S}" == "ok 4" ] && ok || bad "the website's reader: ocacore_project('osa') = ${S} (want ok 4: sip/tam rules + sip/tam AI)"
    # the site's labels: "<MODEL> Rule Based Trader: <code>", "<MODEL> AI Trader: <code>" (only when the websites
    # checkout has the OSA side by side guard, ocacore_public_osa)
    if grep -q "function ocacore_public_osa" "${WEB}/datareel/ocacore/php/ocacore_public_names.php" 2>/dev/null; then
        S=$(cd "${WEB}" && OSA_DATA="${D}" php -r '$_SERVER["SCRIPT_FILENAME"]="x"; require "datareel/ocacore/php/ocacore_cores.php"; $p = ocacore_project("osa"); foreach ($p["cores"] as $c) echo $c["label"], ";";' 2>&1)
        [ "${S}" == "SIP Rule Based Trader: phobos;TAM Rule Based Trader: phobos;SIP AI Trader: deimos;TAM AI Trader: deimos;" ] && ok || bad "the site's labels: ${S}"
        PAGE=$(cd "${WEB}/datareel/ocacore" && OSA_DATA="${D}" php -r '$_SERVER["SCRIPT_FILENAME"]="x"; $_SERVER["DOCUMENT_ROOT"]=getcwd(); require "php/ocacore_core_panel.php"; ocacore_core_panel("osa");' 2>&1)
        grep -qF "OSA trader model cores" <<< "${PAGE}" && grep -qF "SIP AI Trader: deimos" <<< "${PAGE}" && ok || bad "the panel (AI on): ${PAGE:0:300}"
        echo '{"show_ai": false, "ai_core": "ai_core_a", "code_names": {"public": "phobos", "ai_core_a": "deimos"}}' > "${SITECFG}"
        "${B}/osa_ocacore_export" --data "${D}" > /dev/null 2>&1
        PAGE=$(cd "${WEB}/datareel/ocacore" && OSA_DATA="${D}" php -r '$_SERVER["SCRIPT_FILENAME"]="x"; $_SERVER["DOCUMENT_ROOT"]=getcwd(); require "php/ocacore_core_panel.php"; ocacore_core_panel("osa");' 2>&1)
        grep -qF "SIP Rule Based Trader: phobos" <<< "${PAGE}" && ! grep -qi -E "AI Trader|deimos" <<< "${PAGE}" && ok || bad "the panel (AI off): ${PAGE:0:300}"
        # a stale AI core in an older export is not served when the export says show_ai false
        python3 - "${OUTF}" <<'PYEOF'
import json, sys
j = json.load(open(sys.argv[1]))
j['cores'].append({"key": "sip_ai", "label": "SIP AI Trader", "model": "SIP", "kind": "ai", "code_name": "deimos", "mode": "virtual", "score": {"equity": 1}, "days": [], "positions": [], "trades": []})
json.dump(j, open(sys.argv[1], 'w'))
PYEOF
        S=$(cd "${WEB}" && OSA_DATA="${D}" php -r '$_SERVER["SCRIPT_FILENAME"]="x"; require "datareel/ocacore/php/ocacore_cores.php"; $p = ocacore_project("osa"); foreach ($p["cores"] as $c) echo $c["label"], ";";' 2>&1)
        [ "${S}" == "SIP Rule Based Trader: phobos;TAM Rule Based Trader: phobos;" ] && ok || bad "a stale AI core is not served with show_ai false: ${S}"
        echo '{"show_ai": true, "ai_core": "ai_core_a", "code_names": {"public": "phobos", "personal": "tshark", "ai_core_a": "deimos"}}' > "${SITECFG}"
    else
        echo "SKIP: the site's OSA labels (websites checkout without ocacore_public_osa; OSA_WEBSITES_REPO= picks one)"
    fi
else
    echo "SKIP: the website's reader (no php or no ${PHPF})"
fi

echo "osa_ocacore_export tests: ${PASS} passed, ${FAIL} failed"
[ ${FAIL} -eq 0 ]
