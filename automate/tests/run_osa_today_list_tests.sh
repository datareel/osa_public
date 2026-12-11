#!/bin/bash
#
# run_osa_today_list_tests.sh - python/osa_agents/today_list.py (DEV twin of osa_prod's, 79eef56): a file source, the
# liquid movers (price, dollar volume and day change minimums, biggest first, max, on / off), movers only with no source,
# the hot picks in DEV's picks, the webull: source off in DEV, and every write under $OSA_DEV_DATA (production's roots
# unchanged). Scratch folders only, no network. Exit 0 when every check passes.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
T=$(mktemp -d)
trap 'rm -rf "${T}"' EXIT
env -u OSA_DEV_TODAY_WEBULL -u OSA_CORE_MAIN_DATA OSA_DEV_DATA="${T}/dev" ${OSA_PYTHON:-python3} -I - "${REPO}" "${T}" <<'EOF'
import importlib.util, io, json, sys
from contextlib import redirect_stdout
from pathlib import Path

repo, tmp = Path(sys.argv[1]), Path(sys.argv[2])
spec = importlib.util.spec_from_file_location('today_list', repo / 'python' / 'osa_agents' / 'today_list.py')
tl = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tl)

fails = 0
def check(name, cond):
    global fails
    print(('ok   ' if cond else 'FAIL ') + name)
    fails += 0 if cond else 1

def files(d):
    return sorted(str(p.relative_to(d)) for p in d.rglob('*') if p.is_file()) if d.exists() else []

main = tmp / 'prod'
root = main / 'cores' / 'ai_trader_b'
(root / 'etc').mkdir(parents=True)
drv = main / 'var' / 'osa_sip_run_cpp' / 'driver'
(drv / '20261203_0930' / 'inputs').mkdir(parents=True)
(drv / '20261203_0930' / 'inputs' / 'gainers.csv').write_text('Ticker,Price,Change,Volume\nOLD,50,0.5,9000000\n')
(drv / '20261203_1000' / 'inputs').mkdir(parents=True)
(drv / '20261203_1000' / 'inputs' / 'gainers.csv').write_text(
    'Ticker,Price,Change,Volume,Dollar_Volume\n'
    'BIG,120,0.08,500000,\n'        # 60M dollar volume, +8%
    'MID,25,0.05,2000000,\n'        # 50M, +5%
    'PENNY,2,0.40,90000000,\n'      # under the price minimum
    'THIN,30,0.10,1000,\n'          # under the dollar volume minimum
    'SLOW,80,0.01,5000000,\n'       # under the change minimum
    'DV,9,0.04,10,30000000\n'       # Dollar_Volume column wins
    'BAD!,40,0.20,9000000,\n')
dev = tmp / 'dev' / 'cores' / 'ai_trader_b'
prod_before = files(main)

def run(*extra):
    out = io.StringIO()
    with redirect_stdout(out):
        rc = tl.main(['--root', str(root), '--main', str(main), '--repo', str(repo), '--day', '2026-12-03'] + list(extra))
    return rc, json.loads(out.getvalue().strip().splitlines()[-1])

rc, res = run()
check('off without DEV_ROOT/etc/today_list.json', rc == 0 and res['today_list'] == 'no etc/today_list.json' and not (dev / 'etc' / 'today_list.txt').exists())

(dev / 'etc').mkdir(parents=True)
(dev / 'etc' / 'today.txt').write_text('# mine\nabc\nMID  # dup of a mover\n\nxyz\n')
(dev / 'etc' / 'today_list.json').write_text(json.dumps({'source': 'file:etc/today.txt', 'max': 25,
    'liquid_movers': {'enabled': True, 'min_price': 5, 'min_dollar_volume': 20000000, 'min_change_pct': 3, 'max': 10}}))
rc, res = run()
lines = (dev / 'etc' / 'today_list.txt').read_text().splitlines()
check('file source then movers, biggest first, no dup', res['today_list'] == ['ABC', 'MID', 'XYZ', 'BIG', 'DV'] and res['liquid_movers'] == ['BIG', 'DV'])
check('today_list.txt in DEV root', lines[0].startswith('# file:etc/today.txt + liquid movers') and lines[1:] == res['today_list'])
active = json.loads((dev / 'picks' / 'active.json').read_text())
check('hot picks in DEV picks', sorted(p['ticker'] for p in active['picks']) == ['ABC', 'BIG', 'DV', 'MID', 'XYZ']
      and all(p['source'] == 'manual:today_list' for p in active['picks']) and res['new_picks'] == res['today_list'])
check('day mark in DEV root', json.loads((dev / 'var' / 'osa_today_list' / '2026-12-03.json').read_text()) == sorted(res['today_list']))
rc, res = run()
check('second run adds no pick again', res['new_picks'] == [])

(dev / 'etc' / 'today_list.json').write_text(json.dumps({'liquid_movers': {'enabled': True, 'max': 2}}))
rc, res = run()
# max counts the scan's rows before the ticker check (as production): BAD! (+20%) takes one of the 2
check('movers only (no source), max 2', res['today_list'] == ['BIG'] and 'ABC' in res['dropped'])

(dev / 'etc' / 'today_list.json').write_text(json.dumps({'source': 'file:etc/today.txt', 'liquid_movers': {'enabled': False}}))
rc, res = run()
check('movers disabled', res['today_list'] == ['ABC', 'MID', 'XYZ'] and res['liquid_movers'] == [])

(dev / 'etc' / 'today_list.json').write_text(json.dumps({'source': 'webull:Today', 'liquid_movers': {'enabled': True}}))
rc, res = run()
check('webull source off in DEV (no key, no call), movers still added', rc == 0 and 'off in DEV' in res.get('note', '')
      and res['today_list'] == ['BIG', 'MID', 'DV'])

rc, res = run('--data', str(root))
check('--data outside OSA_DEV_DATA refused', rc == 64)
check('production\'s roots unchanged', files(main) == prod_before)
sys.exit(1 if fails else 0)
EOF
