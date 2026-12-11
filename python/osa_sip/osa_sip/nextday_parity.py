# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The next-day scan's C++ twin (cpp/bin/osa_sip_nextday) against nextday_scan.py on real data, in a scratch folder only:

  python3 -m osa_sip.nextday_parity live --data $OSA_DATA --out SCRATCH [--command scan|review] [--now ISO]
                                          [--phase close|after] [--day YYYY-MM-DD] [--no-options]
      copies the files the scan reads (premium list, candidates, Finviz check, news store days, odds, learning
      records) from --data into SCRATCH/base (read only: nothing is written under --data), then
        1. the Python scan with live data (--record SCRATCH/rec_py) into SCRATCH/py
        2. the C++ scan with live data (--record SCRATCH/rec_cpp) into SCRATCH/cpp
        3. the C++ scan on Python's recording (--inputs SCRATCH/rec_py) into SCRATCH/cpp_replay
      and compares every output file of 2 and 3 with 1 byte for byte, and the two recordings (bars, OPRA chains)
      line for line. Both runs use the same --now (default: the clock at the start), so the stamps agree.
      Needs the Alpaca key in the environment (source automate/osa_market_keys.sh in a subshell first).
      Exit 0 = PASS (3 equal to 1; 2 equal to 1, or only data that changed between the two fetches: reported).

  python3 -m osa_sip.nextday_parity recorded DIR [DIR ...]
      DIR = a case folder (base/, rec/, args.json, optional live/): Python and C++ on rec/, byte for byte, and both
      against live/ (the outputs of the run that made the recording) when it is there.

NOTICE: Output is a rules based estimate from past bars. It is not financial advice.
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

from . import nextday_scan as nd

HERE = Path(__file__).resolve().parent
SCRIPT = HERE.parent / 'osa_sip_nextday_scan.py'
ET = 'America/New_York'


def copy_inputs(data: Path, base: Path, now: datetime.datetime) -> list[str]:
    """The files the scan / review read, from data to base. Returns the copied paths (relative)."""
    rels = ['var/osa_sip_run_cpp/premium_effective.json', 'screeners/sip/reports/sip_candidates.csv',
            'screeners/sip/validation/nextday/learning.jsonl', 'screeners/sip/validation/nextday/odds.json',
            f"screeners/sip/validation/finviz_check/{now.strftime('%Y%m%d')}.jsonl"]
    for k in range(-7, 2):
        d = (now + datetime.timedelta(days=k)).date().isoformat()
        rels.append(f'db/news/store/{d}/news.jsonl')
    done = []
    for rel in rels:
        src = Path(data) / rel
        if src.is_file():
            dst = base / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
            done.append(rel)
    (base / 'screeners' / 'sip' / 'validation' / 'nextday').mkdir(parents=True, exist_ok=True)
    return done


def outputs(root: Path) -> dict:
    out = {}
    for p in sorted(Path(root).rglob('*')):
        rel = str(p.relative_to(root))
        if p.is_file() and (rel.startswith('screeners/sip/nextday') or rel.startswith('screeners/sip/validation/nextday')):
            out[rel] = p.read_bytes()
    return out


def diff_outputs(a: dict, b: dict) -> list[str]:
    bad = []
    for k in sorted(set(a) | set(b)):
        if k not in a or k not in b:
            bad.append(f"{k}: only on {'C++' if k in b else 'Python'}")
        elif a[k] != b[k]:
            la, lb = a[k].decode(errors='replace').splitlines(), b[k].decode(errors='replace').splitlines()
            first = next((i for i, (x, y) in enumerate(zip(la, lb)) if x != y), min(len(la), len(lb)))
            bad.append(f"{k}: line {first + 1} differs ({len(la)} / {len(lb)} lines)")
    return bad


def diff_records(a: Path, b: Path) -> list[str]:
    """The two recordings: bars (as sets of lines per file) and OPRA chains (key by key)."""
    bad = []
    for name in sorted({p.name for p in Path(a).glob('bars_*.jsonl')} | {p.name for p in Path(b).glob('bars_*.jsonl')}):
        la = set((Path(a) / name).read_text().splitlines()) if (Path(a) / name).exists() else set()
        lb = set((Path(b) / name).read_text().splitlines()) if (Path(b) / name).exists() else set()
        if la != lb:
            syms = sorted({json.loads(x)['s'] for x in la ^ lb})
            bad.append(f"{name}: {len(la - lb)} bars only in Python's, {len(lb - la)} only in C++'s ({', '.join(syms[:12])})")
    oa = json.loads((Path(a) / 'opra.json').read_text()) if (Path(a) / 'opra.json').exists() else {}
    ob = json.loads((Path(b) / 'opra.json').read_text()) if (Path(b) / 'opra.json').exists() else {}
    keys = sorted(k for k in set(oa) | set(ob) if oa.get(k) != ob.get(k))
    if keys:
        bad.append(f"opra.json: {len(keys)} of {len(set(oa) | set(ob))} chains differ ({', '.join(keys[:8])})")
    return bad


def run(cmd: list, env: dict) -> tuple[int, float, str]:
    t0 = time.time()
    r = subprocess.run([str(c) for c in cmd], env=env, capture_output=True, text=True)
    return r.returncode, time.time() - t0, (r.stderr or '')[-1500:]


def live(a) -> int:
    tz = __import__('zoneinfo').ZoneInfo(ET)
    now = datetime.datetime.fromisoformat(a.now).replace(tzinfo=tz) if a.now else \
        datetime.datetime.now(tz).replace(microsecond=0)
    out = Path(a.out)
    data = Path(a.data).resolve()
    if out.resolve() == data or data in out.resolve().parents:
        print('error: --out must not be inside --data', file=sys.stderr)
        return 2
    if out.exists() and any(out.iterdir()):
        print(f'error: {out} is not empty', file=sys.stderr)
        return 2
    base = out / 'base'
    copied = copy_inputs(data, base, now)
    for name in ('py', 'cpp', 'cpp_replay'):
        shutil.copytree(base, out / name)
    env = dict(os.environ, TZ=ET, OSA_SIP_NEXTDAY='python', OSA_UPLOAD='0')
    if not (env.get('APCA_API_KEY_ID') and env.get('APCA_API_SECRET_KEY')):
        print('WARNING: no Alpaca key in the environment: bars and options will be empty (source automate/osa_market_keys.sh)')
    common = [a.command, '--now', now.isoformat(timespec='microseconds')[:26]]
    if a.command == 'scan':
        common += ['--phase', a.phase or ('after' if now.hour >= 19 else 'close')] + (['--no-options'] if a.no_options else [])
    elif a.day:
        common += ['--day', a.day]
    rp, tp, ep = run([sys.executable, SCRIPT] + common[:1] + ['--data-dir', out / 'py', '--record', out / 'rec_py'] + common[1:], env)
    rc, tc, ec = run([nd.CPP_BINARY] + common[:1] + ['--data-dir', out / 'cpp', '--record', out / 'rec_cpp'] + common[1:], env)
    rr, tr, er = run([nd.CPP_BINARY] + common[:1] + ['--data-dir', out / 'cpp_replay', '--inputs', out / 'rec_py'] + common[1:], env)
    po = outputs(out / 'py')
    replay_bad = diff_outputs(po, outputs(out / 'cpp_replay'))
    live_bad = diff_outputs(po, outputs(out / 'cpp'))
    rec_bad = diff_records(out / 'rec_py', out / 'rec_cpp')
    print(f"next-day {a.command} parity at {now.isoformat()} in {out} (inputs copied: {len(copied)} files)")
    print(f"  Python live        exit {rp}  {tp:6.1f} s  {len(po)} output files")
    print(f"  C++ live           exit {rc}  {tc:6.1f} s")
    print(f"  C++ on Python's recorded inputs exit {rr}  {tr:6.1f} s")
    for label, e in (('Python', ep if rp else ''), ('C++', ec if rc else ''), ('C++ replay', er if rr else '')):
        if e:
            print(f"  {label} stderr: {e}")
    ok_replay = rp == 0 and rr == 0 and not replay_bad
    ok_live = rc == 0 and not live_bad
    print(f"  {'PASS' if ok_replay else 'FAIL'} C++ = Python on the same inputs: {len(po) - len(replay_bad)} of {len(po)} files byte-equal")
    for x in replay_bad:
        print(f"      {x}")
    print(f"  {'PASS' if ok_live else 'DIFF'} C++ live fetch = Python live fetch: {len(po) - len(live_bad)} of {len(po)} files byte-equal")
    for x in live_bad:
        print(f"      {x}")
    print(f"  {'SAME' if not rec_bad else 'DIFF'} fetched inputs (bars, OPRA chains){'' if not rec_bad else ':'}")
    for x in rec_bad:
        print(f"      {x}")
    if live_bad and not rec_bad:
        print('  FAIL: the same fetched data gave different files')
        return 1
    if live_bad:
        print('  (the two fetches answered differently: a live market moves between them; the replay check is the gate)')
    return 0 if ok_replay and rc == 0 and (ok_live or rec_bad) else 1


def recorded(a) -> int:
    env = dict(os.environ, TZ=ET, OSA_SIP_NEXTDAY='python')
    bad_cases = 0
    for d in a.dirs:
        case = Path(d)
        args = json.loads((case / 'args.json').read_text())
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            py, cp = Path(tmp) / 'py', Path(tmp) / 'cpp'
            shutil.copytree(case / 'base', py)
            shutil.copytree(case / 'base', cp)
            rp, _, ep = run([sys.executable, SCRIPT] + args[:1] + ['--data-dir', py, '--inputs', case / 'rec'] + args[1:], env)
            rc, tc, ec = run([nd.CPP_BINARY] + args[:1] + ['--data-dir', cp, '--inputs', case / 'rec'] + args[1:], env)
            po, co = outputs(py), outputs(cp)
            bad = diff_outputs(po, co)
            lv = diff_outputs(outputs(case / 'live'), co) if (case / 'live').is_dir() else None
            ok = rp == 0 and rc == 0 and not bad and not lv
            bad_cases += not ok
            print(f"{'PASS' if ok else 'FAIL'} {case.name}: {len(po) - len(bad)} of {len(po)} files byte-equal"
                  f"{'' if lv is None else f', live run {len(po) - len(lv)} of {len(po)}'} (C++ {tc:.1f} s)")
            for x in bad + (lv or []) + ([ep] if rp else []) + ([ec] if rc else []):
                print(f"    {x}")
    return 1 if bad_cases else 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description='next-day scan: C++ vs Python on real data (scratch folders only)')
    sub = ap.add_subparsers(dest='mode', required=True)
    lv = sub.add_parser('live')
    lv.add_argument('--data', required=True)
    lv.add_argument('--out', required=True)
    lv.add_argument('--command', choices=('scan', 'review'), default='scan')
    lv.add_argument('--now', default=None)
    lv.add_argument('--phase', choices=('close', 'after'), default=None)
    lv.add_argument('--day', default=None)
    lv.add_argument('--no-options', action='store_true')
    rc = sub.add_parser('recorded')
    rc.add_argument('dirs', nargs='+')
    a = ap.parse_args(argv)
    return live(a) if a.mode == 'live' else recorded(a)


if __name__ == '__main__':
    sys.exit(main())
