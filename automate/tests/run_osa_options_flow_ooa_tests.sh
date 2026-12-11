#!/bin/bash
#
# run_osa_options_flow_ooa_tests.sh - python/osa_options/options_flow.py (DEV twin of osa_prod's, 6c63a70) reading OOA's
# shared options feed: a fresh every-strike OOA file read with no Alpaca call, OOA's unusual activity attached, the
# request file as a DEV record under $OSA_DEV_DATA (never in OOA's folder), no Alpaca call by default (a stale, windowed
# or missing file is "no_ooa"), the Alpaca fallback only with --alpaca and keys, and --ooa-feed off. Every root is a
# scratch folder; no network: the Alpaca read is a counting fake and urlopen refuses. Exit 0 when every check passes.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
T=$(mktemp -d)
trap 'rm -rf "${T}"' EXIT
env -u APCA_API_KEY_ID -u APCA_API_SECRET_KEY -u OSA_DEV_OPTIONS_ALPACA -u OSA_DEV_OPTIONS_OI -u OSA_OOA_FEED \
    OSA_DEV_DATA="${T}/dev" ${OSA_PYTHON:-python3} -I - "${REPO}" "${T}" <<'EOF'
import datetime, importlib.util, io, json, os, sys, time, urllib.request
from contextlib import redirect_stdout
from pathlib import Path

repo, tmp = Path(sys.argv[1]), Path(sys.argv[2])
spec = importlib.util.spec_from_file_location('options_flow', repo / 'python' / 'osa_options' / 'options_flow.py')
of = importlib.util.module_from_spec(spec)
spec.loader.exec_module(of)

def no_net(*a, **k):
    raise AssertionError('network call')
urllib.request.urlopen = no_net

calls = []
def fake_snapshots(sym, day, key, secret, days=30):
    calls.append(sym)
    exp = datetime.date.fromisoformat(day) + datetime.timedelta(days=3)
    return [('C', exp, 10.0, 900.0), ('P', exp, 9.0, 100.0)]
of.snapshots = fake_snapshots

fails = 0
def check(name, cond):
    global fails
    print(('ok   ' if cond else 'FAIL ') + name)
    fails += 0 if cond else 1

def files(d):
    return sorted(str(p.relative_to(d)) for p in d.rglob('*') if p.is_file()) if d.exists() else []

day = datetime.date.today().isoformat()
lte = (datetime.date.fromisoformat(day) + datetime.timedelta(days=30)).isoformat()
now = int(time.time())
main = tmp / 'prod'
root = main / 'cores' / 'ai_trader'          # production's core root: read only
(root / 'etc').mkdir(parents=True)
dev = tmp / 'dev' / 'cores' / 'ai_trader'   # DEV's root of the core
feed = tmp / 'ooa' / 'feed' / 'options'
(feed / day).mkdir(parents=True)
(feed / 'activity' / day).mkdir(parents=True)
cand = tmp / 'candidates.json'
cand.write_text(json.dumps(['AAA', 'BBB', 'CCC', 'DDD']))
occ = lambda s, r, k: s + (datetime.date.fromisoformat(day) + datetime.timedelta(days=3)).strftime('%y%m%d') + r + '%08d' % int(k * 1000)

def put(sym, epoch, gte=None, lte_=lte):
    snaps = {occ(sym, 'C', 10): {'dailyBar': {'v': 5000}}, occ(sym, 'P', 9): {'dailyBar': {'v': 1000}}}
    (feed / day / (sym + '.json')).write_text(json.dumps({
        'schema': 'ooa_shared_options/1', 'underlying': sym, 'epoch': epoch, 'feed': 'opra', 'expiration_date_lte': lte_,
        'strike_pct': None if gte is None else 15, 'strike_price_gte': gte, 'strike_price_lte': None if gte is None else 99,
        'cycle': 'request', 'snapshots': snaps}))

put('AAA', now - 30)              # fresh, every strike: read from OOA
put('BBB', now - 3600)            # stale
put('CCC', now - 30, gte=5.0)     # a strike window (the totals need every strike)
(feed / 'activity' / day / 'AAA.json').write_text(json.dumps({
    'schema': 'ooa_options_activity/1', 'epoch': now - 5, 'ticker': 'AAA', 'flags': ['heavy_call_volume', 'otm_call_buying'],
    'call_volume': 5000, 'put_volume': 1000, 'unusual_contracts': 7, 'unusual': [{'contract': 'X%d' % i} for i in range(7)]}))
ooa_before, prod_before = files(tmp / 'ooa'), files(main)

def run(*extra):
    out = io.StringIO()
    with redirect_stdout(out):
        rc = of.main(['--root', str(root), '--main', str(main), '--day', day, '--tickers-file', str(cand)] + list(extra))
    return rc, json.loads(out.getvalue().strip().splitlines()[-1])

# off: no switch in DEV's root (a switch in production's core root does not count)
(root / 'etc' / 'options_flow.on').write_text('')
rc, res = run('--ooa-feed', str(feed))
check('off without DEV_ROOT/etc/options_flow.on', rc == 0 and str(res['options_flow']).startswith('off') and not dev.exists())
(root / 'etc' / 'options_flow.on').unlink()
prod_before = files(main)

(dev / 'etc').mkdir(parents=True)
(dev / 'etc' / 'options_flow.on').write_text('')
rc, res = run('--ooa-feed', str(feed))
latest = json.loads((dev / 'var' / 'osa_options' / 'latest.json').read_text())
rq = tmp / 'dev' / 'ooa_requests' / 'osa_agents_ai_trader.txt'
check('exit 0', rc == 0)
check('DEV request record written with the picks', rq.exists() and [l for l in rq.read_text().splitlines() if not l.startswith('#')] == ['AAA', 'BBB', 'CCC', 'DDD'])
check('no request file in OOA\'s folder, OOA\'s files unchanged', not (feed / 'requests').exists() and files(tmp / 'ooa') == ooa_before)
check('production\'s roots unchanged', files(main) == prod_before)
check('AAA from OOA', latest['AAA']['source'] == 'ooa' and latest['AAA']['call_volume'] == 5000 and latest['AAA']['tag'] == 'heavy_calls')
check('AAA has OOA unusual activity', latest['AAA'].get('ooa_activity', {}).get('flags') == ['heavy_call_volume', 'otm_call_buying']
      and len(latest['AAA']['ooa_activity']['unusual']) == of.OOA_TOP_UNUSUAL)
check('default: no Alpaca call', calls == [] and res['alpaca_reads'] == 0 and res['alpaca'] == 'off')
check('stale / windowed / missing: no_ooa, not read', res['no_ooa'] == ['BBB', 'CCC', 'DDD'] and set(latest) == {'AAA'})
check('forecast record under OSA_DEV_DATA', (tmp / 'dev' / 'proc' / 'osa_forecast' / day / 'options.jsonl').exists())
check('no open interest by default', 'oi' not in latest['AAA'] and not (tmp / 'dev' / 'var' / 'osa_options' / 'oi').exists())

# --alpaca with no keys: still no call
rc, res = run('--ooa-feed', str(feed), '--alpaca')
check('--alpaca without keys: no call', calls == [] and res['alpaca'] == 'no keys')

# --alpaca with keys (DEV's own, from the environment): the production fallback
os.environ.update(APCA_API_KEY_ID='test-key', APCA_API_SECRET_KEY='test-secret')
rc, res = run('--ooa-feed', str(feed), '--alpaca')
latest = json.loads((dev / 'var' / 'osa_options' / 'latest.json').read_text())
check('--alpaca: stale / windowed / missing from Alpaca', sorted(calls) == ['BBB', 'CCC', 'DDD'] and res['alpaca_reads'] == 3
      and latest['BBB']['source'] == 'alpaca' and 'ooa_activity' not in latest['BBB'])

# --ooa-feed off: no request record, and with --alpaca every pick from Alpaca
calls.clear()
rq.unlink()
run('--ooa-feed', 'off', '--alpaca')
check('off feed: every pick from Alpaca, no request record', sorted(calls) == ['AAA', 'BBB', 'CCC', 'DDD'] and not rq.exists())

# no OOA on the node: nothing created there
calls.clear()
del os.environ['APCA_API_KEY_ID'], os.environ['APCA_API_SECRET_KEY']
rc, res = run('--ooa-feed', str(tmp / 'none'))
check('no OOA: no read, no call, no folder made', calls == [] and res['options_flow'] == 0 and not (tmp / 'none').exists())

# a --data outside OSA_DEV_DATA is refused
rc, res = run('--ooa-feed', str(feed), '--data', str(root))
check('--data outside OSA_DEV_DATA refused', rc == 64 and 'refused' in res['options_flow'] and files(main) == prod_before)
sys.exit(1 if fails else 0)
EOF
