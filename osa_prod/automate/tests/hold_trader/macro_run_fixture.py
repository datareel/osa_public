# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The fixture of the macro run parity (run_osa_hold_trader_tests.sh): the TAM or FAM model's bars recorded from
osa_public's offline fixture provider (python/osa_hold/tests/hold_fakes.py), a saved screener overview table of the same
stocks (with sectors: Technology, Financial; dated now so the tables pool source takes it) and a macro events.json (a hot
CPI the day before, an FOMC ahead). FAM also keeps the company fundamentals the recording run read from the fixture
provider (its cache, var/osa_fam/fundamentals/), so both sides run on the same cache with --no-fund-fetch.
  python3 macro_run_fixture.py OUT OSA_PUBLIC_PYTHON [tam|fam]
      -> OUT/bars.json, OUT/table/<finviz table>.csv, OUT/events.json (fam: and OUT/funds/<TICKER>.json)"""
import json
import os
import sys
import time
from pathlib import Path


def main(out, pub, model='tam'):
    out = Path(out)
    for sub in ('osa_tam', 'osa_fam', 'osa_hold', os.path.join('osa_hold', 'tests')):
        sys.path.insert(0, os.path.join(pub, sub))
    import hold_fakes as F
    import osa_hold.universe as U
    if model == 'fam':
        from osa_fam import longhold_cli as cli
    else:
        from osa_tam import swing_cli as cli
    out.mkdir(parents=True, exist_ok=True)
    seed = out / 'seed.txt'
    seed.write_text(' '.join(t for t in F.STOCKS if t != 'SPY'))
    U.SEED_FILE = seed
    U.seed_table.__defaults__ = (seed,)
    cli.main(['--data-dir', str(out / 'rec'), '--log-level', 'ERROR', '--pool-source', 'seed', '--no-watchlists',
              '--record-bars', str(out / 'bars.json')], provider=F.HoldProvider(), now=F.NOW)
    if model == 'fam':
        import shutil
        shutil.copytree(out / 'rec' / 'var' / 'osa_fam' / 'fundamentals', out / 'funds')
    bars = json.loads((out / 'bars.json').read_text())['1d']
    sectors = {'AAPL': 'Technology', 'NVDA': 'Technology', 'INTC': 'Technology', 'JPM': 'Financial'}
    rows = ['No.,Ticker,Company,Sector,Industry,Country,Market Cap,P/E,Price,Change,Volume']
    for i, (t, b) in enumerate(sorted(bars.items()), 1):
        if t == 'SPY':
            continue
        last = b[-1]
        rows.append(f"{i},{t},{t} Inc,{sectors.get(t, 'Industrials')},Things,USA,{50e9:.0f},20,{last[4]:.2f},0.5%,{last[5] * 20:.0f}")
    epoch = int(time.time())
    (out / 'table').mkdir(exist_ok=True)
    (out / 'table' / f"finvizelite_overview_stock_table_{time.strftime('%Y%m%d_%H%M%S')}_{epoch}.csv").write_text('\n'.join(rows) + '\n')
    (out / 'events.json').write_text(json.dumps({'schema_version': 1, 'events': [
        {'id': '2026-10-22/CPI', 'date': '2026-10-22', 'event': 'CPI', 'kind': 'cpi', 'time_et': '08:30', 'group': 'CPI',
         'enabled': True, 'status': 'released', 'surprise': 1, 'label': 'hot inflation', 'surprise_basis': 'reaction'},
        {'id': '2026-10-28/FOMC', 'date': '2026-10-28', 'event': 'FOMC', 'kind': 'fomc', 'time_et': '14:00',
         'group': 'FOMC', 'enabled': True, 'status': 'upcoming', 'surprise': None}]}))


if __name__ == '__main__':
    main(*sys.argv[1:4])
