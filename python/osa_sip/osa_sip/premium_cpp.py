# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The SIP premium list in C++ (osa_prod's osa_premium_list, the production twin of premium_policy.refresh; this module and
premium_policy.py stay the development version and the reference).

  the switch   gone (11/23/2026: osa_public is Python; the wrapper always runs the Python job). This module is
               parity tooling against osa_prod's binary ($OSA_PROD_REPO/cpp/bin, osa_sip.prod_bin).
  inputs       python3 -m osa_sip.premium_cpp inputs --data DIR (the reference of osa_prod's cpp/bin/osa_premium_inputs;
               osa_prod's osa_premium_list has required --inputs FILE since 11/20/2026 and no longer runs this as a
               child, so run_cpp writes it to a file and passes --inputs; the universe is a pandas frame in a pickle,
               snapshot.pkl.gz, and the params go through model_params.read's checks): prints {"params": premium_policy.params(model_params.read() sip block),
               "etf_pool_3x": model_params.SIP_DEFAULTS', "snapshot": name, "universe": [[Ticker, Price, ATR,
               Avg_Volume, Market_Cap], ...] or null}: each value as universe_candidates reads it (premium_policy
               .ticker_cell, premium_policy._f), every row in frame order. JSON floats round trip exactly.
  check        python3 -m osa_sip.premium_cpp check --data ~/osa_data --scratch DIR: copies the newest input snapshot
               and the newest Finviz profile table into DIR/cpp and DIR/python (read only), runs osa_premium_list once
               on DIR/cpp (one live osa_fetch daily bars call; the bars are saved in DIR/bars.jsonl), again on
               DIR/cpp_replay with --bars that file, then premium_policy.refresh on DIR/python with the same bars and
               time: the replay must be byte equal, the live file equal but its source ("osa_fetch bars"). Never writes under --data. Keys: source automate/
               osa_market_keys.sh in the same shell first. Refuses 09:30-16:00 ET on weekdays (as the job).
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

ENGINES = ('python', 'cpp')
from . import prod_bin  # noqa: E402
BINARY = prod_bin.prod_bin('osa_premium_list')
INPUTS_BINARY = prod_bin.prod_bin('osa_premium_inputs')    # osa_prod's inputs step: params + the newest driver run's universe
REL = 'var/osa_sip_run_cpp/premium_effective.json'
PKG_ROOT = Path(__file__).resolve().parents[1]              # python/osa_sip



def inputs(data_root, p: dict | None = None) -> dict:
    """What osa_premium_list takes from Python (see the module notes)."""
    from . import model_params, premium_policy as pp
    p = pp.params(p or model_params.read()['params']['sip'])
    universe, snap = pp.latest_universe(data_root)
    rows = None
    if universe is not None and not getattr(universe, 'empty', True):
        rows = [[pp.ticker_cell(r.get('Ticker'))] + [pp._f(r.get(k)) for k in ('Price', 'ATR', 'Avg_Volume',
                                                                                           'Market_Cap')]
                for r in universe.to_dict('records')]
    return {'params': p, 'etf_pool_3x': list(model_params.SIP_DEFAULTS['etf_pool_3x']), 'snapshot': snap,
            'universe': rows}


def write_inputs(data_root, path, env=None, timeout: float = 300) -> None:
    """The inputs step into `path`, as a child with `env` (what osa_premium_list ran itself before 11/20/2026: the same
    command line, cwd python/osa_sip), so the params come from that environment's OSAvar."""
    r = subprocess.run([sys.executable, '-m', 'osa_sip.premium_cpp', 'inputs', '--data', str(data_root)], cwd=str(PKG_ROOT),
                       capture_output=True, text=True, timeout=timeout, env=env)
    if r.returncode != 0:
        raise RuntimeError(f'the Python inputs step exit {r.returncode}: {r.stderr[-800:]}')
    Path(path).write_text(r.stdout)


def run_cpp(data_root, now: str | None = None, bars=None, out_root=None, save_bars=None, binary=None, env=None,
            extra=(), timeout: float = 600, inputs_file=None) -> subprocess.CompletedProcess:
    """osa_premium_list refresh on data_root. osa_prod's binary requires --inputs FILE: inputs_file, else the Python
    inputs step on data_root (write_inputs, a temporary file)."""
    if inputs_file is None:
        import tempfile
        with tempfile.TemporaryDirectory(prefix='osa_premium_inputs.') as tmp:
            f = Path(tmp) / 'inputs.json'
            write_inputs(data_root, f, env=env)
            return run_cpp(data_root, now, bars, out_root, save_bars, binary, env, extra, timeout, inputs_file=f)
    args = [str(binary or BINARY), 'refresh', '--data', str(data_root), '--inputs', str(inputs_file)]
    if now:
        args += ['--now', now]
    if bars:
        args += ['--bars', str(bars)]
    if out_root:
        args += ['--out', str(out_root)]
    if save_bars:
        args += ['--save-bars', str(save_bars)]
    return subprocess.run(args + list(extra), capture_output=True, text=True, timeout=timeout, env=env)


def _copy_inputs(src: Path, dst: Path) -> str:
    from . import snapshot
    from .config import Paths
    ready = snapshot.ready(Paths(src))
    name = ''
    if ready:
        f = ready[-1]
        name = f.name
        rel = f.relative_to(src)
        shutil.copytree(f, dst / rel, dirs_exist_ok=True)
    md = src / 'var' / 'stock_market_data'
    prof = sorted(md.glob('finvizelite_profile_stock_table_*.csv')) if md.is_dir() else []
    if prof:
        (dst / 'var' / 'stock_market_data').mkdir(parents=True, exist_ok=True)
        shutil.copy2(prof[-1], dst / 'var' / 'stock_market_data' / prof[-1].name)
    return name


def check(data_root: Path, scratch: Path, binary=None) -> dict:
    from . import premium_policy as pp
    data_root, scratch = Path(data_root).resolve(), Path(scratch).resolve()
    if scratch == data_root or data_root in scratch.parents:
        raise SystemExit('--scratch must be outside --data')
    from zoneinfo import ZoneInfo
    now = datetime.datetime.now(ZoneInfo('America/New_York'))
    if now.weekday() < 5 and datetime.time(9, 30) <= now.time() < datetime.time(16, 0):
        raise SystemExit('refusing a fetch in market hours (09:30-16:00 ET)')
    now = datetime.datetime.now().astimezone()
    snap = ''
    for side in ('cpp', 'cpp_replay', 'python'):
        snap = _copy_inputs(data_root, scratch / side)
    bars = scratch / 'bars.jsonl'
    iso = now.isoformat()
    r = run_cpp(scratch / 'cpp', iso, save_bars=bars, binary=binary)
    if r.returncode != 0:
        return {'match': False, 'error': f'osa_premium_list exit {r.returncode}', 'cpp_log': r.stderr[-2000:]}
    r2 = run_cpp(scratch / 'cpp_replay', iso, bars=bars, binary=binary)        # the same bars as a file: same source
    if r2.returncode != 0:
        return {'match': False, 'error': f'osa_premium_list --bars exit {r2.returncode}', 'cpp_log': r2.stderr[-2000:]}
    doc = pp.refresh(scratch / 'python', now=now, bars_file=bars)
    live, rep, py = (scratch / x / REL for x in ('cpp', 'cpp_replay', 'python'))
    tl, tr, tp = live.read_text(), rep.read_text(), py.read_text()
    dl, dp = json.loads(tl), json.loads(tp)
    dp_src = dict(dp, source=dl['source'])
    out = {'snapshot': snap, 'match': tr == tp and tl == json.dumps(dp_src, indent=1, sort_keys=True) + '\n',
           'replay_byte_equal': tr == tp, 'live_equal_but_source': tl == json.dumps(dp_src, indent=1, sort_keys=True) + '\n',
           'selected_cpp': dl['selected'], 'selected_python': doc['selected'], 'stocks': len(dl['stocks']),
           'source_cpp': dl['source'], 'cpp_bytes': len(tl), 'file': str(live)}
    if not out['match']:
        out['differ'] = sorted(t for t in set(dl['stocks']) | set(dp['stocks'])
                               if dl['stocks'].get(t) != dp['stocks'].get(t))[:20]
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog='python -m osa_sip.premium_cpp', description='The C++ premium list: inputs, check')
    sub = ap.add_subparsers(dest='cmd', required=True)
    i = sub.add_parser('inputs')
    i.add_argument('--data', type=Path, required=True)
    c = sub.add_parser('check')
    c.add_argument('--data', type=Path, default=Path(os.environ.get('OSA_DATA') or '~/osa_data').expanduser())
    c.add_argument('--scratch', type=Path, required=True)
    a = ap.parse_args(argv)
    if a.cmd == 'inputs':
        import logging
        logging.basicConfig(level=logging.WARNING, stream=sys.stderr, format='%(asctime)s %(levelname)s %(message)s')
        sys.stdout.write(json.dumps(inputs(a.data)) + '\n')
        return 0
    import logging
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
    res = check(a.data, a.scratch)
    print(json.dumps(res, indent=1))
    return 0 if res.get('match') else 1


if __name__ == '__main__':
    sys.exit(main())
