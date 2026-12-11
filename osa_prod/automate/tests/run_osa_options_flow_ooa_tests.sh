#!/bin/bash
#
# run_osa_options_flow_ooa_tests.sh - python/osa_options/options_flow.py reading OOA's shared options feed first
# (12/03/2026): the request file, a fresh every-strike OOA file read with no Alpaca call, OOA's unusual activity
# attached, and the Alpaca fallback for a stale, windowed or missing file and for --ooa-feed off. No network: the
# Alpaca read is replaced by a counting fake. Exit 0 when every check passes.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
T=$(mktemp -d)
trap 'rm -rf "${T}"' EXIT
APCA_API_KEY_ID=test-key APCA_API_SECRET_KEY=test-secret ${OSA_PYTHON:-python3} -I - "${REPO}" "${T}" <<'EOF'
import datetime, importlib.util, io, json, sys, time
from contextlib import redirect_stdout
from pathlib import Path

repo, tmp = Path(sys.argv[1]), Path(sys.argv[2])
spec = importlib.util.spec_from_file_location('options_flow', repo / 'python' / 'osa_options' / 'options_flow.py')
of = importlib.util.module_from_spec(spec)
spec.loader.exec_module(of)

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

day = datetime.date.today().isoformat()
lte = (datetime.date.fromisoformat(day) + datetime.timedelta(days=30)).isoformat()
now = int(time.time())
root = tmp / 'cores' / 'ai_core_a'
(root / 'etc').mkdir(parents=True)
(root / 'etc' / 'options_flow.on').write_text('')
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
put('BBB', now - 3600)            # stale: Alpaca
put('CCC', now - 30, gte=5.0)     # a strike window: Alpaca (the totals need every strike)
(feed / 'activity' / day / 'AAA.json').write_text(json.dumps({
    'schema': 'ooa_options_activity/1', 'epoch': now - 5, 'ticker': 'AAA', 'flags': ['heavy_call_volume', 'otm_call_buying'],
    'call_volume': 5000, 'put_volume': 1000, 'unusual_contracts': 7, 'unusual': [{'contract': 'X%d' % i} for i in range(7)]}))

out = io.StringIO()
with redirect_stdout(out):
    rc = of.main(['--root', str(root), '--day', day, '--tickers-file', str(cand), '--ooa-feed', str(feed)])
res = json.loads(out.getvalue().strip().splitlines()[-1])
latest = json.loads((root / 'var' / 'osa_options' / 'latest.json').read_text())
rq = feed / 'requests' / 'osa_agents_ai_core_a.txt'
check('exit 0', rc == 0)
check('request file written with the picks', rq.exists() and [l for l in rq.read_text().splitlines() if not l.startswith('#')] == ['AAA', 'BBB', 'CCC', 'DDD'])
check('no temporary request file left', not list((feed / 'requests').glob('.*')))
check('AAA from OOA, no Alpaca call', latest['AAA']['source'] == 'ooa' and 'AAA' not in calls)
check('AAA read from the OOA chain', latest['AAA']['call_volume'] == 5000 and latest['AAA']['put_volume'] == 1000 and latest['AAA']['tag'] == 'heavy_calls')
check('AAA has OOA unusual activity', latest['AAA'].get('ooa_activity', {}).get('flags') == ['heavy_call_volume', 'otm_call_buying']
      and len(latest['AAA']['ooa_activity']['unusual']) == of.OOA_TOP_UNUSUAL)
check('stale BBB from Alpaca', latest['BBB']['source'] == 'alpaca' and 'BBB' in calls)
check('windowed CCC from Alpaca', latest['CCC']['source'] == 'alpaca' and 'CCC' in calls)
check('missing DDD from Alpaca', latest['DDD']['source'] == 'alpaca' and 'DDD' in calls)
check('result counts the Alpaca reads', res['alpaca_reads'] == 3 and res['ooa_requested'] is True)
check('no activity for BBB', 'ooa_activity' not in latest['BBB'])

# --ooa-feed off: Alpaca for every pick, no request file
calls.clear()
rq.unlink()
with redirect_stdout(io.StringIO()):
    of.main(['--root', str(root), '--day', day, '--tickers-file', str(cand), '--ooa-feed', 'off'])
check('off: every pick from Alpaca', sorted(calls) == ['AAA', 'BBB', 'CCC', 'DDD'])
check('off: no request file', not rq.exists())

# No OOA on the node (no feed folder): Alpaca, nothing created
calls.clear()
with redirect_stdout(io.StringIO()):
    of.main(['--root', str(root), '--day', day, '--tickers-file', str(cand), '--ooa-feed', str(tmp / 'none')])
check('no OOA: Alpaca and no folder made', len(calls) == 4 and not (tmp / 'none').exists())
sys.exit(1 if fails else 0)
EOF
