#!/bin/bash
#
# run_osa_ooa_movers_parity.sh - the DEV twins against production's Python (the offline copy in osa_prod/python) on one
# scratch fixture: osa_agents/today_list.py (with the liquid movers), osa_options/options_flow.py (OOA's feed and OOA's
# unusual activity) and osa_agents/agent_inputs.py. Production runs on its own copy of the fixture (its core root),
# DEV on another (its $OSA_DEV_DATA root of the core). The outputs must be equal, except what differs on purpose:
#   * the time of each read and the today list's header time (wall clock)
#   * a pick with no fresh OOA file: production reads Alpaca (here a fake), DEV skips it (no_ooa, no Alpaca by default)
#   * the result line: DEV adds "no_ooa" and "alpaca"; today_list's hot picks go through DEV's picks (not counted here)
#   * agent_inputs README.txt: similar (production's cpp/bin/osa_similar, DEV's osa_sip.similar; both stubbed here) and
#     level2 (production: no depth key; DEV: never)
# No network: urlopen refuses, Alpaca and Yahoo are fakes, osa_sip_picks is a stub. Exit 0 when every check passes.
# OSA_PARITY_KEEP=DIR keeps the two trees there.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
T=$(mktemp -d)
trap 'rm -rf "${T}"' EXIT
env -u APCA_API_KEY_ID -u APCA_API_SECRET_KEY -u OSA_DEV_OPTIONS_ALPACA -u OSA_DEV_OPTIONS_OI -u OSA_OOA_FEED \
    -u OSA_CORE_MAIN_DATA -u OSA_DEPTH_APP_KEY ${OSA_PYTHON:-python3} -I - "${REPO}" "${T}" <<'EOF'
import datetime, importlib.util, io, json, os, shutil, sys, time, urllib.request
from contextlib import redirect_stdout
from pathlib import Path

repo, tmp = Path(sys.argv[1]), Path(sys.argv[2])
urllib.request.urlopen = lambda *a, **k: (_ for _ in ()).throw(AssertionError('network call'))


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


fails = 0
def check(name, cond, detail=''):
    global fails
    print(('ok   ' if cond else 'FAIL ') + name + ('' if cond or not detail else f'\n     {detail}'))
    fails += 0 if cond else 1

day = datetime.date.today().isoformat()
prev = (datetime.date.today() - datetime.timedelta(days=1)).isoformat()
lte = (datetime.date.today() + datetime.timedelta(days=30)).isoformat()
exp = (datetime.date.today() + datetime.timedelta(days=2)).strftime('%y%m%d')
exp2 = (datetime.date.today() + datetime.timedelta(days=20)).strftime('%y%m%d')
now = time.time()
CORE = 'ai_trader'

# ---- the fixture: production's main root, a core root, OOA's feed
F = tmp / 'fixture'
main = F / 'osa_data'
root = main / 'cores' / CORE
rep = root / 'screeners' / 'sip' / 'reports'
rep.mkdir(parents=True)
(rep / 'sip_daytrade_top10.csv').write_text('Ticker,Session_Day,Intraday_Last,Change,Toxicity,Session_Phase\n'
                                            f'AAA,{day},10.5,0.06,0.2,regular\nBBB,{day},4.2,0.12,0.5,regular\nOLD,{prev},3,0.1,0,pre\n')
mrep = main / 'screeners' / 'sip' / 'reports'
mrep.mkdir(parents=True)
(mrep / 'sip_daytrade_top10_regular.csv').write_text(f'Ticker,Session_Day,Price,Change\nCCC,{day},55,0.03\nAAA,{day},10.4,0.06\n')
drv = main / 'var' / 'osa_sip_run_cpp' / 'driver'
for stamp, body in (('20261203_0930', 'Ticker,Price,Change,Volume\nEARLY,50,0.5,9000000\n'),
                    ('20261203_1030', 'Ticker,Price,Change,Volume,Dollar_Volume\nNVX,140,0.07,900000,\nMID,22,0.045,3000000,\n'
                                      'PNY,1.5,0.6,50000000,\nCCC,55,0.03,800000,\nLOW,30,0.02,9000000,\nDVX,12,0.05,1,25000000\n')):
    (drv / stamp / 'inputs').mkdir(parents=True)
    (drv / stamp / 'inputs' / 'gainers.csv').write_text(body)
(main / 'news' / 'by_symbol').mkdir(parents=True)
(main / 'news' / 'by_symbol' / 'AAA.json').write_text(json.dumps({'items': [
    {'time': f'{day}T09:00:00', 'title': 'AAA wins contract', 'summary': 'x' * 600, 'sentiment': 0.6, 'extra': 1},
    {'time': f'{day}T08:00:00', 'title': 'AAA earlier', 'rating': 'up'}]}))
(main / 'news' / 'hot').mkdir(parents=True)
(main / 'news' / 'hot' / 'hot_list.json').write_text('{"hot": ["AAA"]}\n')
(main / 'var' / 'market_regime').mkdir(parents=True)
(main / 'var' / 'market_regime' / 'regime.json').write_text('{"regime": "risk_on"}\n')
cone = main / 'var' / 'internal' / 'screeners' / 'sip' / 'reports' / 'forecast'
cone.mkdir(parents=True)
(cone / 'sip_forecast_latest.json').write_text('{"picks": {"AAA": {"p_up": 0.6}}}\n')
(main / 'var' / 'osa_bounce').mkdir(parents=True)
(main / 'var' / 'osa_bounce' / 'prospects.json').write_text('[]\n')
(main / 'var' / 'osa_core_scoreboard').mkdir(parents=True)
(main / 'var' / 'osa_core_scoreboard' / 'drivers.jsonl').write_text(f'{{"day": "{day}", "t": "AAA"}}\n{{"day": "{prev}", "t": "B"}}\n')
(main / 'var' / 'osa_agent_learning').mkdir(parents=True)
(main / 'var' / 'osa_agent_learning' / 'lessons.jsonl').write_text(''.join(json.dumps({'core': CORE, 'time': f'{prev}T1{i}:00', 'lesson': f'L{i}'}) + '\n' for i in range(5)))
led = root / 'trading' / 'webull' / 'virtual'
led.mkdir(parents=True)
(led / f'{prev}.jsonl').write_text('\n'.join(json.dumps(x) for x in (
    {'event': 'placed', 'time': f'{prev}T10:00:00', 'intent': {'purpose': 'entry', 'ticker': 'AAA'}},
    {'event': 'status', 'status': 'FILLED', 'ticker': 'AAA', 'client_order_id': 'q1b1', 'filled_qty': 10, 'filled_price': 10},
    {'event': 'status', 'status': 'FILLED', 'ticker': 'AAA', 'client_order_id': 'q1x1', 'filled_qty': 10, 'filled_price': 11},
)) + '\n')
(led / f'{day}.jsonl').write_text(json.dumps({'event': 'placed', 'time': f'{day}T23:59:00', 'intent': {'purpose': 'entry', 'ticker': 'AAA'}}) + '\n')
(root / 'agent' / prev).mkdir(parents=True)
(root / 'agent' / prev / 'trade_plan_1.json').write_text(json.dumps({'entries': [{'ticker': 'AAA', 'reason': '[Breakout] go'}]}))
(root / 'agent' / prev / 'costs.jsonl').write_text('{"cost_usd": 0.25}\n')
(root / 'agent' / day).mkdir(parents=True)
(root / 'agent' / day / 'trade_plan_2.json').write_text(json.dumps({'entries': [{'ticker': 'PLN', 'reason': 'x'}]}))
(F / 'today.txt').write_text('# the owner\nzzz\nAAA\n')
cfg = {'source': 'file:etc/today.txt', 'max': 25, 'liquid_movers': {'enabled': True, 'min_price': 5, 'min_dollar_volume': 20000000,
                                                               'min_change_pct': 3, 'max': 10}}
feed = F / 'ooa' / 'feed' / 'options'
(feed / day).mkdir(parents=True)
(feed / 'activity' / day).mkdir(parents=True)
def put(sym, age, c, p):
    (feed / day / f'{sym}.json').write_text(json.dumps({
        'schema': 'ooa_shared_options/1', 'epoch': now - age, 'feed': 'opra', 'expiration_date_lte': lte,
        'strike_price_gte': None, 'strike_price_lte': None,
        'snapshots': {f'{sym}{exp}C00011000': {'dailyBar': {'v': c}}, f'{sym}{exp}P00010000': {'dailyBar': {'v': p}},
                      f'{sym}{exp2}C00012000': {'dailyBar': {'v': c // 3}}, f'{sym}{exp2}P00009000': {'dailyBar': {'v': p // 2}}}}))
for sym, c, p in (('AAA', 4000, 900), ('BBB', 300, 100), ('CCC', 2000, 2500), ('ZZZ', 500, 2600), ('NVX', 9000, 1200), ('MID', 700, 300)):
    put(sym, 20, c, p)
put('DVX', 4000, 100, 100)                  # stale: production reads Alpaca, DEV skips it
(feed / 'activity' / day / 'AAA.json').write_text(json.dumps({
    'schema': 'ooa_options_activity/1', 'epoch': now - 5, 'flags': ['heavy_call_volume'], 'call_volume': 4000,
    'unusual_contracts': 2, 'unusual': [{'contract': 'A'}, {'contract': 'B'}], 'ignored': 1}))
stub = F / 'stubrepo' / 'cpp' / 'bin'
stub.mkdir(parents=True)
(stub / 'osa_sip_picks').write_text('#!/bin/sh\nexit 0\n')
(stub / 'osa_sip_picks').chmod(0o755)

# ---- two copies: production's and DEV's
P, D = tmp / 'prod', tmp / 'dev'
shutil.copytree(F, P, symlinks=True)
shutil.copytree(F, D, symlinks=True)
proot, pmain, pfeed = P / 'osa_data' / 'cores' / CORE, P / 'osa_data', P / 'ooa' / 'feed' / 'options'
droot, dmain, dfeed = D / 'osa_data' / 'cores' / CORE, D / 'osa_data', D / 'ooa' / 'feed' / 'options'
os.environ['OSA_DEV_DATA'] = str(D / 'osa_public_data')
dev = D / 'osa_public_data' / 'cores' / CORE
(proot / 'etc').mkdir(exist_ok=True)
(dev / 'etc').mkdir(parents=True)
for base, here in ((proot / 'etc', P), (dev / 'etc', D)):
    shutil.copy(here / 'today.txt', base / 'today.txt')
    (base / 'today_list.json').write_text(json.dumps(cfg))
    (base / 'options_flow.on').write_text('')
(dev / 'etc' / 'agent_inputs.on').write_text('')
dev_before = sorted(str(p.relative_to(D)) for p in (D / 'osa_data').rglob('*'))
ooa_before = sorted(str(p.relative_to(D)) for p in (D / 'ooa').rglob('*'))

ptl = load(repo / 'osa_prod' / 'python' / 'osa_agents' / 'today_list.py', 'prod_today_list')
pof = load(repo / 'osa_prod' / 'python' / 'osa_options' / 'options_flow.py', 'prod_options_flow')
pai = load(repo / 'osa_prod' / 'python' / 'osa_agents' / 'agent_inputs.py', 'prod_agent_inputs')
dtl = load(repo / 'python' / 'osa_agents' / 'today_list.py', 'dev_today_list')
dof = load(repo / 'python' / 'osa_options' / 'options_flow.py', 'dev_options_flow')
dai = load(repo / 'python' / 'osa_agents' / 'agent_inputs.py', 'dev_agent_inputs')

alpaca = []
def fake_snap(sym, d, key, secret, days=30):
    alpaca.append(sym)
    e = datetime.date.today() + datetime.timedelta(days=2)
    return [('C', e, 12.0, 800.0), ('P', e, 11.0, 50.0)]
pof.snapshots = fake_snap
dof.snapshots = fake_snap
pof.oi_change = lambda *a, **k: {}          # Yahoo: off on both (DEV: opt-in only)
def stub_similar(repo_, main_, tickers, d, out, *a, **k):
    out.write_text(''.join(json.dumps({'ticker': t}) + '\n' for t in tickers))
    return f'{len(tickers)} lines'
pai.similar = stub_similar
dai.similar = stub_similar

def run(fn, argv, env=None):
    old = dict(os.environ)
    os.environ.update(env or {})
    out = io.StringIO()
    try:
        with redirect_stdout(out):
            rc = fn(argv)
    finally:
        os.environ.clear()
        os.environ.update(old)
    return rc, out.getvalue().strip()

def last_json(text):
    return json.loads(text.splitlines()[-1])

def strip_time(doc):
    if isinstance(doc, dict):
        return {k: strip_time(v) for k, v in doc.items() if k != 'time' or not isinstance(v, str) or not v.startswith(day + 'T')}
    if isinstance(doc, list):
        return [strip_time(x) for x in doc]
    return doc

def jl(path):
    return [json.loads(x) for x in path.read_text().splitlines() if x.strip()] if path.exists() else None

keys = {'APCA_API_KEY_ID': 'k', 'APCA_API_SECRET_KEY': 's'}

# 1. today_list
rc1, o1 = run(ptl.main, ['--root', str(proot), '--repo', str(P / 'stubrepo'), '--main', str(pmain)])
rc2, o2 = run(dtl.main, ['--root', str(droot), '--repo', str(repo), '--main', str(dmain)])
p1, d1 = last_json(o1), last_json(o2)
check('today_list: result equal', rc1 == rc2 == 0 and p1 == d1, f'{p1} vs {d1}')
body = lambda p: p.read_text().splitlines()
pl, dl = body(proot / 'etc' / 'today_list.txt'), body(dev / 'etc' / 'today_list.txt')
check('today_list.txt equal (header time aside)', pl[1:] == dl[1:] and pl[0].rsplit(',', 1)[0] == dl[0].rsplit(',', 1)[0], f'{pl} vs {dl}')
print('     today list:', ' '.join(pl[1:]))

# 2. options_flow on the lists (no tickers file)
alpaca.clear()
rc1, o1 = run(pof.main, ['--root', str(proot), '--main', str(pmain), '--day', day, '--ooa-feed', str(pfeed)], keys)
pal = list(alpaca)
alpaca.clear()
rc2, o2 = run(dof.main, ['--root', str(droot), '--main', str(dmain), '--day', day, '--ooa-feed', str(dfeed)])
p1, d1 = last_json(o1), last_json(o2)
print('     production:', json.dumps(p1))
print('     DEV       :', json.dumps(d1))
check('options_flow: no Alpaca call in DEV', alpaca == [] and d1['alpaca_reads'] == 0)
on_purpose = set(pal)
check('options_flow: production read Alpaca only for the picks with no fresh OOA file', set(pal) == set(d1['no_ooa']), f'{pal} vs {d1["no_ooa"]}')
same = {k: v for k, v in p1.items() if k not in ('options_flow', 'tags', 'sources', 'alpaca_reads')}
check('options_flow: result equal (the Alpaca picks aside)',
      same == {k: d1[k] for k in same}
      and {t: v for t, v in p1['tags'].items() if t not in on_purpose} == d1['tags']
      and {t: v for t, v in p1['sources'].items() if t not in on_purpose} == d1['sources']
      and p1['options_flow'] - len(on_purpose) == d1['options_flow'], f'{p1} vs {d1}')
pla = json.loads((proot / 'var' / 'osa_options' / 'latest.json').read_text())
dla = json.loads((dev / 'var' / 'osa_options' / 'latest.json').read_text())
check('options latest.json equal (time aside, the Alpaca picks aside)',
      strip_time({t: v for t, v in pla.items() if t not in on_purpose}) == strip_time(dla))
check('OOA unusual activity equal', pla['AAA'].get('ooa_activity') == dla['AAA'].get('ooa_activity') and dla['AAA']['ooa_activity'])
pr = pfeed / 'requests' / f'osa_agents_{CORE}.txt'
dr = D / 'osa_public_data' / 'ooa_requests' / f'osa_agents_{CORE}.txt'
check('request: production in OOA\'s folder, DEV only its record, same picks',
      [x for x in body(pr) if not x.startswith('#')] == [x for x in body(dr) if not x.startswith('#')] and not (dfeed / 'requests').exists())
check('trades_<day>.jsonl equal (time aside)', strip_time(jl(proot / 'var' / 'osa_options' / f'trades_{day}.jsonl'))
      == strip_time(jl(dev / 'var' / 'osa_options' / f'trades_{day}.jsonl')))
pf = jl(pmain / 'proc' / 'osa_forecast' / day / 'options.jsonl')
df = jl(D / 'osa_public_data' / 'proc' / 'osa_forecast' / day / 'options.jsonl')
check('forecast record equal (time aside, the Alpaca picks aside)',
      strip_time([r for r in pf if r['ticker'] not in on_purpose]) == strip_time(df))

# 3. agent_inputs, then options_flow on its candidates (osa_core_agent.sh's order on the next run), then agent_inputs
def inputs():
    rc1, o1 = run(pai.main, ['--root', str(proot), '--main', str(pmain), '--repo', str(P / 'stubrepo'), '--day', day])
    rc2, o2 = run(dai.main, ['--root', str(droot), '--main', str(dmain), '--repo', str(repo), '--day', day])
    return proot / 'agent' / day / 'inputs', dev / 'agent' / day / 'inputs'
pi, di = inputs()
alpaca.clear()
run(pof.main, ['--root', str(proot), '--main', str(pmain), '--day', day, '--ooa-feed', str(pfeed), '--max', '10',
               '--tickers-file', str(pi / 'candidates.json')], keys)
pal2 = set(alpaca)
run(dof.main, ['--root', str(droot), '--main', str(dmain), '--day', day, '--ooa-feed', str(dfeed), '--max', '10',
               '--tickers-file', str(di / 'candidates.json')])
pi, di = inputs()
print('     candidates:', (pi / 'candidates.json').read_text().strip())
for name in ('candidates.json', 'similar_today.jsonl', 'news_by_ticker.json', 'news_hot.json', 'market_regime.json',
             'cone.json', 'bounce_prospects.json', 'drivers_today.jsonl', 'feedback.json', 'agent_lessons.jsonl'):
    a, b = pi / name, di / name
    check(f'agent_inputs {name} equal', a.exists() and b.exists() and a.read_bytes() == b.read_bytes())
po = json.loads((pi / 'options.json').read_text())
do = json.loads((di / 'options.json').read_text())
on_purpose |= pal2
check('agent_inputs options.json equal (time aside, the Alpaca picks aside)',
      strip_time({t: v for t, v in po.items() if t not in on_purpose}) == strip_time(do), f'{sorted(po)} vs {sorted(do)}')
pn, dn = body(pi / 'README.txt'), body(di / 'README.txt')
check('agent_inputs README.txt equal but level2', [x for x in pn if not x.startswith('level2')] == [x for x in dn if not x.startswith('level2')],
      f'{pn} vs {dn}')
print('     on purpose: Alpaca picks (production only):', ' '.join(sorted(on_purpose)) or '-')
print('     README level2: production', [x for x in pn if x.startswith('level2')], 'DEV', [x for x in dn if x.startswith('level2')])
check('DEV wrote nothing in its production copy or OOA\'s feed',
      sorted(str(p.relative_to(D)) for p in (D / 'osa_data').rglob('*')) == dev_before
      and sorted(str(p.relative_to(D)) for p in (D / 'ooa').rglob('*')) == ooa_before)
keep = os.environ.get('OSA_PARITY_KEEP')
if keep:
    shutil.copytree(tmp, Path(keep) / 'parity', symlinks=True, dirs_exist_ok=True)
sys.exit(1 if fails else 0)
EOF
