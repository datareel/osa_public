#!/usr/bin/env python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The Python hot list worker (osa_news/cpp_worker.py) with canned reads and the tick's clock, for the worker parity test
(tests/test_news_hot_worker_cpp.py). The C++ worker reads the same file (OSA_NEWS_HOT_FAKE_IO) and takes the same
clock (OSA_NEWS_HOT_FAKE_CLOCK=1). Never used in production.
"""

import copy
import datetime
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..'))

from osa_news import bars as B  # noqa: E402
from osa_news import check as K  # noqa: E402
from osa_news import cpp_worker  # noqa: E402
from osa_news import hot as H  # noqa: E402
from osa_news import options as O  # noqa: E402
from osa_news import reader as RD  # noqa: E402
from osa_news import runners as R  # noqa: E402

DOC = json.load(open(os.environ['OSA_NEWS_HOT_FAKE_IO']))
NOW = [datetime.datetime.now(datetime.timezone.utc)]


def clock():
    return NOW[0]


def answer(sym, key):
    c = (DOC.get('io', {}).get(sym) or {}).get(key)
    if c is None:
        raise RuntimeError('no canned answer')
    if 'error' in c:
        t, m = c['error']
        if t == 'BarsError':
            raise B.BarsError(m)
        if t == 'OptionsError':
            raise O.OptionsError(m)
        raise {'TimeoutError': TimeoutError, 'ValueError': ValueError, 'OSError': OSError}.get(t, RuntimeError)(m)
    return copy.deepcopy(c['value'])


def contracts(key):
    def fn(symbol, today, *a, **k):
        v = answer(symbol, key)
        for x in v:
            x['expiry'] = datetime.date.fromisoformat(x['expiry'])
        return v
    return fn


def runner_bars(symbols):
    import pandas as pd
    out = {}
    for s in symbols:
        rows = (DOC.get('runner_bars') or {}).get(s)
        if not rows:
            continue
        idx = pd.to_datetime([r[0] for r in rows], unit='us', utc=True).tz_convert('America/New_York')
        out[s] = pd.DataFrame({'Open': [r[1] for r in rows], 'High': [r[2] for r in rows], 'Low': [r[3] for r in rows],
                               'Close': [r[4] for r in rows],
                               'Volume': [float('nan') if r[5] is None else r[5] for r in rows]}, index=idx)
    return out


B.minute_bars.__defaults__ = (None, 8, None, lambda s, *a, **k: answer(s, 'alpaca_bars'),
                              lambda s, *a, **k: answer(s, 'yahoo_bars'), None, None)
B.yahoo_bars = lambda s, *a, **k: answer(s, 'yahoo_bars')
O.activity.__defaults__ = (None, None, contracts('alpaca_contracts'), contracts('yahoo_contracts'), None)
R.yahoo_bars = runner_bars
R.alpaca_frames = lambda symbols, feed='sip', **k: runner_bars(symbols)   # the paid feeds' first read: the same bars
for mod in (H, RD, R, K):
    mod.utc_now = clock
H.HotList.__init__.__defaults__ = (None, None, None, clock)
K.Checker.__init__.__defaults__ = (None, None, None, None, clock, None)

_tick, _watch = cpp_worker.Worker.tick, cpp_worker.Worker.watch


def tick(self, req):
    NOW[0] = datetime.datetime.fromtimestamp(float(req['now']), datetime.timezone.utc)
    return _tick(self, req)


def watch(self, req):
    NOW[0] = datetime.datetime.fromtimestamp(float(req['now']), datetime.timezone.utc)
    return _watch(self, req)


cpp_worker.Worker.tick, cpp_worker.Worker.watch = tick, watch

if __name__ == '__main__':
    sys.exit(cpp_worker.main())
