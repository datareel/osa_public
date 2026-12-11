#!/usr/bin/env python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
# Run osa_public's get_finvizelite_stock_table.py with its HTTP reads answered from recorded bodies
# (the same fixture keys and FNV-1a names as osa_fetch's OSA_FETCH_HTTP_REPLAY). argv: PY_DIR BODIES OUTDIR NOW_EPOCH
import datetime, os, re, sys
py_dir, bodies, out, now = sys.argv[1], sys.argv[2], sys.argv[3], int(sys.argv[4])
sys.path.insert(0, os.path.join(py_dir, 'get_market_data'))
sys.path.insert(0, os.path.join(py_dir, 'get_market_data', 'finvizelite'))
import finvizelite.client as client
def fnv(s):
    h = 1469598103934665603
    for c in s.encode():
        h ^= c; h = (h * 1099511628211) & 0xFFFFFFFFFFFFFFFF
    return '%016x' % h
def fake(url, timeout):
    k = re.sub(r'([?&])auth=[^&]*', r'\1auth=X', url.replace('/export.ashx?', '/export?', 1))  # export.ashx 301s to /export
    with open(os.path.join(bodies, fnv(k) + '.body'), 'rb') as f:
        return f.read()
client._fetch_raw = fake
import get_finvizelite_stock_table as g
class FixedDT(datetime.datetime):
    @classmethod
    def now(cls, tz=None): return datetime.datetime.fromtimestamp(now)
g.datetime.datetime = FixedDT
g.export_table.__globals__['time'].sleep = lambda s: None
sys.exit(g.main(['--path', out, '--table', os.environ.get('ELITE_TABLE', 'overview'), '--sleep', '0']))
