# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The C++ SIP run helpers that the runner (runner.py), the inputs gather (inputs_cpp.py) and the bar pool
(pool_cpp.py) share: the runner's folder (shadow_dir: $OSAvar/osa_sip_run_cpp), pd.Timestamp.now held at a run's
own time (held_now), and the file compare of a C++ run with production's archive copies (compare, _first_diff).

The live shadow that used to re-run every production SIP run with cpp/bin/osa_sip_run from cron
(osa_sip_run_shadow.sh --once, parity.jsonl) is retired: osa_prod runs the C++ SIP run as production and has no
Python shadow, so DEV has none either (parity recheck row 7, 2026-11-20). The runner's choice per core stays the
file $OSAvar/osa_sip_run_cpp/runner.<core> (cpp | python; runner.py).
"""

from __future__ import annotations

import contextlib
import datetime
import logging
import os
from pathlib import Path

from .config import Paths

log = logging.getLogger('osa_sip.run_shadow')

COMPARED = ('sip_candidates_{stamp}.csv', 'sip_daytrade_top10_{stamp}.csv', 'sip_daytrade_top10_{phase}_{stamp}.csv',
            'sip_report_{stamp}.html')


def shadow_dir(env=None) -> Path:
    env = os.environ if env is None else env
    data = Path(env.get('OSA_DATA') or Path.home() / 'osa_data')
    return Path(env.get('OSAvar') or data / 'var') / 'osa_sip_run_cpp'


@contextlib.contextmanager
def held_now(when: datetime.datetime):
    """pd.Timestamp.now held at a production run's own time (naive US Eastern)."""
    from unittest import mock
    import pandas as pd
    fixed = pd.Timestamp(when).tz_localize('America/New_York').tz_convert('UTC')
    local = pd.Timestamp.now() - pd.Timestamp.now(tz='UTC').tz_localize(None)

    def now(tz=None):
        return fixed.tz_localize(None) + local.round('min') if tz is None else fixed.tz_convert(tz)
    with mock.patch.object(pd.Timestamp, 'now', staticmethod(now)):
        yield


def _first_diff(a: bytes, b: bytes) -> dict:
    ta, tb = a.decode('utf-8', 'replace'), b.decode('utf-8', 'replace')
    la, lb = ta.split('\n'), tb.split('\n')
    i = next((k for k, (x, y) in enumerate(zip(la, lb)) if x != y), min(len(la), len(lb)))
    out = {'line': i + 1, 'lines': [len(la), len(lb)]}
    if i < len(la) and i < len(lb):
        x, y = la[i], lb[i]
        j = next((k for k, (p, q) in enumerate(zip(x, y)) if p != q), min(len(x), len(y)))
        out.update(col=j, production=x[max(0, j - 60):j + 60], cpp=y[max(0, j - 60):j + 60])
        if la[0].count(',') > 3 and i > 0:          # a CSV: name the column
            import csv
            import io
            head = next(csv.reader(io.StringIO(la[0])))
            ra, rb = next(csv.reader(io.StringIO(x))), next(csv.reader(io.StringIO(y)))
            cols = [h for h, p, q in zip(head, ra, rb) if p != q]
            out['columns'] = cols[:8]
    return out


def compare(paths: Paths, stamp: str, phase: str, out: Path) -> dict:
    """The C++ files against production's archive copies of the same run."""
    arc = paths.archive
    mine = out / 'data' / 'screeners' / 'sip' / 'reports' / 'archive'
    files = {}
    for name in COMPARED:
        name = name.format(stamp=stamp, phase=phase)
        p, c = arc / name, mine / name
        if not p.exists() and not c.exists():
            continue
        if not p.exists() or not c.exists():
            files[name] = {'match': False, 'production': p.exists(), 'cpp': c.exists()}
            continue
        a, b = p.read_bytes(), c.read_bytes()
        files[name] = {'match': True} if a == b else {'match': False, **_first_diff(a, b)}
    # the overnight list (night_list.py, its own program) files its chart under the run's stamp: not the SIP run's
    pc = sorted(x.name for x in (arc / 'charts').glob(f'*_{stamp}.png')
                if '_night_' not in x.name) if (arc / 'charts').is_dir() else []
    cc = sorted(x.name for x in (mine / 'charts').glob(f'*_{stamp}.png')) if (mine / 'charts').is_dir() else []
    files['charts'] = {'match': pc == cc, 'n': len(pc)} if pc == cc else \
        {'match': False, 'production_only': sorted(set(pc) - set(cc)), 'cpp_only': sorted(set(cc) - set(pc))}
    return files
