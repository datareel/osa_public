# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
dev_parity.py: the development (osa_public, Python) side of run_osa_sip_features_tests.sh's opt-in live parity mode
(OSA_PARITY_DEV=<osa_public>). Each command runs the development code on the recorded fixture inputs and writes its
outputs under OUT, which the test then compares byte for byte with the C++ outputs. Development tooling: nothing in
production imports it; it writes only under OUT.

    python3 dev_parity.py DEV_SIP_DIR screens FIXTURE OUT          universe.build_universe (nasdaq, yahoo, seed)
    python3 dev_parity.py DEV_SIP_DIR replay FIXTURE OUT START END SYMBOLS
                                                                    nextday_scan.replay(write_odds=True) + the table
    python3 dev_parity.py DEV_SIP_DIR scan INPUTS OUT NOW           nextday_scan.scan on recorded inputs (no options)
    python3 dev_parity.py DEV_SIP_DIR feed FIXTURE OUT              finviz_picks.after_run, the feed and the check on
    python3 dev_parity.py DEV_SIP_DIR confidence FIXTURE OUT NOW    pipeline.run_confidence
"""
import dataclasses
import datetime
import json
import shutil
import sys
import types
from pathlib import Path

sys.path.insert(0, sys.argv[1])
cmd, fix, out = sys.argv[2], Path(sys.argv[3]), Path(sys.argv[4])
out.mkdir(parents=True, exist_ok=True)


def fnv(s):
    h = 1469598103934665603
    for c in s.encode():
        h ^= c
        h = (h * 1099511628211) & 0xFFFFFFFFFFFFFFFF
    return '%016x' % h


if cmd == 'screens':
    from osa_sip import config, universe
    url = 'https://api.nasdaq.com/api/screener/stocks?tableonly=true&limit=0&offset=0&download=true'
    paths = config.Paths(out / 'data')
    paths.watchlists.mkdir(parents=True, exist_ok=True)
    shutil.copy(fix / 'sip_seed.txt', paths.watchlists / 'sip_seed.txt')

    def screener(name, count):
        p = fix / f'yahoo_screen_{name}.json'
        if not p.exists():
            raise RuntimeError(f'no fixture for {name}')
        return json.loads(p.read_text())['quotes']
    for source in ('nasdaq', 'yahoo', 'seed'):
        known = {f.name for f in dataclasses.fields(config.Settings)}
        st = config.Settings(**{k: v for k, v in json.loads((fix / f'settings_{source}.json').read_text()).items() if k in known})
        uni = universe.build_universe(st, paths, yahoo_screener=screener,
                                      nasdaq_downloader=lambda: json.loads((fix / (fnv(url) + '.body')).read_text())['data']['rows'])
        (out / f'universe_{source}.csv').write_text(uni.to_csv(index=False))

elif cmd == 'replay':
    from osa_sip import nextday_scan as nd
    start, end = datetime.date.fromisoformat(sys.argv[5]), datetime.date.fromisoformat(sys.argv[6])
    nd.set_inputs(replay=fix)
    rep = nd.replay(out, start, end, False, sys.argv[7].split(','), write_odds=True)
    lines = [f"{'signal':22} {'n':>5} {'days':>4} {'up':>5} {'run5':>5} {'FP':>5} {'gap':>6} {'o2h':>6} {'c2c':>6} {'maxrun':>6}"]
    for k, v in rep.items():
        lines.append(f"{k:22} {v['n']:5} {v['days']:4} {v['up']:5.0%} {v['run5']:5.0%} {v['fp']:5.0%} {v['avg_gap']:+6.1%} "
                     f"{v['avg_o2h']:6.1%} {v['avg_c2c']:+6.1%} {v['avg_maxrun']:6.1%}")
    (out / 'table.txt').write_text('\n'.join(lines) + '\n')

elif cmd == 'scan':
    import zoneinfo
    from osa_sip import nextday_scan as nd
    nd.set_inputs(replay=fix)
    now = datetime.datetime.fromisoformat(sys.argv[5]).replace(tzinfo=zoneinfo.ZoneInfo('America/New_York'))
    nd.scan(out, now, 'after' if now.hour >= 19 else 'close', with_options=False)

elif cmd == 'feed':
    import pandas as pd
    from osa_sip import config, finviz_picks
    meta = json.loads((fix / 'meta.json').read_text())
    shutil.rmtree(out / 'data', ignore_errors=True)
    shutil.copytree(fix / 'data', out / 'data')
    root = out / 'data'
    run = root / 'var' / 'osa_sip_run_cpp' / 'driver' / meta['stamp']

    def fetch(url):
        import urllib.parse
        qs = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
        df = pd.read_csv(fix / 'finviz' / f"v{qs['v'][0]}_{qs['f'][0]}.csv", keep_default_na=False, na_values=[''])
        return df.drop(columns=[c for c in ('No.',) if c in df.columns])
    uni = pd.read_csv(run / 'screens' / 'out' / 'universe.csv', keep_default_na=False, na_values=[''])
    gai = pd.read_csv(run / 'screens' / 'out' / 'gainers.csv', keep_default_na=False, na_values=[''])
    res = pd.read_csv(root / 'var' / 'internal' / 'screeners' / 'sip' / 'reports' / 'sip_candidates.csv',
                      keep_default_na=False, na_values=[''])
    result = types.SimpleNamespace(results=res, universe=uni, gainers=gai,
                                   news_hot=json.loads((run / 'hot_entries.json').read_text()), stamp=meta['stamp'])
    finviz_picks.after_run(config.Paths(root), config.Settings(), result, datetime.datetime.fromisoformat(meta['now']),
                           env={'OSA_FINVIZ_PICKS': 'on', 'OSA_FINVIZ_CHECK': 'on'}, fetch=fetch)

elif cmd == 'confidence':
    from osa_sip import config, pipeline
    paths = config.Paths(out / 'data')
    paths.create()
    shutil.copy(fix / 'learning.jsonl', paths.validation / 'learning.jsonl')
    pipeline.run_confidence(paths, 0, datetime.datetime.fromisoformat(sys.argv[5]))

else:
    raise SystemExit(__doc__)
