# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The trader's ETF guard name cache in C++ (osa_prod's osa_asset_names, the production twin of asset_names.refresh; this
module and asset_names.py stay the development version and the reference).

  the switch   gone (11/23/2026: osa_public is Python; the wrapper always runs the Python job). This module is
               parity tooling against osa_prod's binary ($OSA_PROD_REPO/cpp/bin, osa_sip.prod_bin).
  replay       python3 -m osa_sip.asset_names_cpp replay --data DIR --answers DIR [--out DIR]: asset_names.refresh on
               recorded answers (trading.json, paper_<n>.json as osa_asset_names --save-answers writes them; a missing
               file = that request failed), no network. The keys in the environment only decide which requests are
               made; nothing is sent.
  check        python3 -m osa_sip.asset_names_cpp check --data ~/osa_data --scratch DIR: copies the name file and
               the gainers asset cache into DIR/cpp and DIR/python (read only), runs osa_asset_names once on DIR/cpp
               (live Alpaca; what it answered is saved in DIR/answers), replays the
               same answers through Python on DIR/python and compares the two files byte for byte. Never writes under
               --data. Keys: source automate/osa_market_keys.sh in the same shell first.
"""

from __future__ import annotations

import argparse
import io
import json
import os
import shutil
import subprocess
import sys
import urllib.error
from pathlib import Path
from unittest import mock

ENGINES = ('python', 'cpp')
from . import prod_bin  # noqa: E402
BINARY = prod_bin.prod_bin('osa_asset_names')
FILES = ('var/osa_sip_run_cpp/asset_names.json', 'var/osa_sip/cache/alpaca_assets.json')



class _Answer(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


def recorded_opener(answers: Path):
    """urlopen for asset_names._get: the trading API -> trading.json, the n-th paper request -> paper_<n>.json."""
    count = {'paper': 0}

    def opener(req, timeout=None):
        url = req.full_url
        if '//paper-api.' in url:
            name = f"paper_{count['paper']}.json"
            count['paper'] += 1
        else:
            name = 'trading.json'
        f = Path(answers) / name
        if not f.exists():
            raise urllib.error.URLError(f'no recorded answer {name}')
        return _Answer(f.read_bytes())
    return opener


def replay_python(data_root, answers, out_root=None):
    from . import asset_names
    return asset_names.refresh(data_root, out_root, opener=recorded_opener(Path(answers)))


def run_cpp(data_root, out_root=None, save_answers=None, binary=None, env=None, extra=(),
            timeout: float = 600) -> subprocess.CompletedProcess:
    args = [str(binary or BINARY), 'refresh', '--data', str(data_root)]
    if out_root:
        args += ['--out', str(out_root)]
    if save_answers:
        args += ['--save-answers', str(save_answers)]
    return subprocess.run(args + list(extra), capture_output=True, text=True, timeout=timeout, env=env)


def check(data_root: Path, scratch: Path, binary=None) -> dict:
    data_root, scratch = Path(data_root).resolve(), Path(scratch).resolve()
    if scratch == data_root or data_root in scratch.parents:
        raise SystemExit('--scratch must be outside --data')
    for side in ('cpp', 'python'):
        for rel in FILES:
            src = data_root / rel
            if src.exists():
                (scratch / side / rel).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, scratch / side / rel)
    saved = scratch / 'answers'
    r = run_cpp(scratch / 'cpp', save_answers=saved, binary=binary)
    if r.returncode not in (0, 2):
        return {'match': False, 'error': f'osa_asset_names exit {r.returncode}', 'cpp_log': r.stderr[-2000:]}
    names, source, path = replay_python(scratch / 'python', saved)
    rel = FILES[0]
    a, b = scratch / 'cpp' / rel, scratch / 'python' / rel
    ta, tb = (a.read_bytes() if a.exists() else b''), (b.read_bytes() if b.exists() else b'')
    out = {'match': ta == tb, 'python_names': len(names), 'python_source': source, 'cpp_bytes': len(ta),
           'python_bytes': len(tb), 'cpp_out': r.stdout.strip(), 'file': str(a)}
    if ta != tb:
        da, db = json.loads(ta or b'{}'), json.loads(tb or b'{}')
        out['only_cpp'] = sorted(set(da) - set(db))[:20]
        out['only_python'] = sorted(set(db) - set(da))[:20]
        out['differ'] = sorted(k for k in set(da) & set(db) if da[k] != db[k])[:20]
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog='python -m osa_sip.asset_names_cpp', description='The C++ name cache: replay, check')
    sub = ap.add_subparsers(dest='cmd', required=True)
    r = sub.add_parser('replay')
    r.add_argument('--data', type=Path, required=True)
    r.add_argument('--answers', type=Path, required=True)
    r.add_argument('--out', type=Path)
    c = sub.add_parser('check')
    c.add_argument('--data', type=Path, default=Path(os.environ.get('OSA_DATA') or '~/osa_data').expanduser())
    c.add_argument('--scratch', type=Path, required=True)
    a = ap.parse_args(argv)
    import logging
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
    if a.cmd == 'replay':
        names, source, path = replay_python(a.data, a.answers, a.out)
        print(f'{len(names)} names ({source}) -> {path}')
        return 0 if path else 1
    res = check(a.data, a.scratch)
    print(json.dumps(res, indent=1))
    return 0 if res.get('match') else 1


if __name__ == '__main__':
    sys.exit(main())
