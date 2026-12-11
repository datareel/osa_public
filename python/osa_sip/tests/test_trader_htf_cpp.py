# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Parity of the higher-timeframe context in C++ (cpp/osa_trader/htf.h; cpp/bin/osa_trader_rules) with the Python one
(osa_sip/htf_context.py), which stays the development version and the reference:
python3 -m unittest tests.test_trader_htf_cpp (from python/osa_sip).
Alpaca-style daily and 60 minute bars over the 2026-11-01 DST change: the same 4 hour bins, context and block reason.
"""

from __future__ import annotations

import datetime
import json
import os
import random
import sys
import unittest
from pathlib import Path
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE.parent.parent))

from osa_sip import htf_context as H  # noqa: E402
from tests.test_trader_plan_rules_cpp import BIN, jsonable, run_cpp  # noqa: E402
from tests.test_trader_risk_cpp import canon  # noqa: E402

ET = ZoneInfo('America/New_York')
UTC = datetime.timezone.utc


def bars(r, price, start, end, step, hours=(4, 20), vol=(1e3, 5e5)):
    out, t = [], start
    while t < end:
        lt = t.astimezone(ET)
        if lt.weekday() < 5 and hours[0] <= lt.hour < hours[1] and r.random() > 0.03:
            o = price
            c = max(0.05, price * (1 + r.gauss(0, 0.02 if step >= 1440 else 0.008)))
            h = max(o, c) * (1 + abs(r.gauss(0, 0.004)))
            lo = min(o, c) * (1 - abs(r.gauss(0, 0.004)))
            v = r.uniform(*vol) * (4 if r.random() < 0.05 else 1)
            out.append({'t': t.strftime('%Y-%m-%dT%H:%M:%SZ'), 'o': round(o, 4), 'h': round(h, 4), 'l': round(lo, 4),
                        'c': round(c, 4), 'v': round(v)})
            price = c
        t += datetime.timedelta(minutes=step)
    return out


class HtfParity(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        if not os.access(BIN, os.X_OK):
            raise AssertionError(f"{BIN} is not built: cmake --build cpp/build --target osa_trader_rules")

    def test_context(self):
        cs = []
        for seed in range(400):
            r = random.Random(seed)
            price = r.choice([0.8, 4.0, 20.0, 150.0])
            day = datetime.date(2026, r.choice([10, 11, 11]), r.choice([28, 30, 2, 3, 17]) if True else 17)
            try:
                day = datetime.date(2026, 11, r.choice([2, 3, 17, 18])) if r.random() < 0.7 else datetime.date(2026, 10, r.choice([29, 30]))
            except ValueError:
                day = datetime.date(2026, 11, 17)
            end = datetime.datetime.combine(day, datetime.time(23, 0), ET).astimezone(UTC)
            first_daily = datetime.datetime.combine(day - datetime.timedelta(days=r.choice([10, 120, 400])), datetime.time(0), ET)
            daily = []
            d = first_daily
            p = price
            while d.date() <= day:
                if d.weekday() < 5 and r.random() > 0.02:
                    o = p
                    c = max(0.05, p * (1 + r.gauss(0, 0.03)))
                    daily.append({'t': d.astimezone(UTC).strftime('%Y-%m-%dT%H:%M:%SZ'), 'o': round(o, 4),
                                  'h': round(max(o, c) * 1.02, 4), 'l': round(min(o, c) * 0.98, 4), 'c': round(c, 4),
                                  'v': r.randint(100000, 5000000)})
                    p = c
                d = datetime.datetime.combine(d.date() + datetime.timedelta(days=1), datetime.time(0), ET)
            m60 = bars(r, price, end - datetime.timedelta(days=r.choice([5, 40, 95])), end, 60)
            if r.random() < 0.1:
                m60 = []
            now = datetime.datetime.combine(day, datetime.time(r.randint(4, 19), r.choice([0, 7, 30, 59]), r.choice([0, 30])))
            px = round(price * r.uniform(0.7, 1.3), 4)
            pct = r.choice([5.0, 2.0, 10.0])

            def py(daily=daily, m60=m60, now=now, px=px, pct=pct):
                ctx = H.context_at('ABC', now, px, (H._frame(daily), H._frame(m60)))
                return {'ctx': ctx, 'blocks': H.htf_blocks(ctx, pct)}
            cs.append(('htf.context_at', py, {'ticker': 'ABC', 'now': now.isoformat(), 'price': px, 'daily': daily, 'm60': m60, 'pct': pct}))

            def py4(m60=m60):
                b = H.to_4h(H._frame(m60))
                return [[ts.tz_convert(ET).tz_localize(None).strftime('%Y-%m-%dT%H:%M:%S'), *row] for ts, row in
                        zip(b.index, b[['Open', 'High', 'Low', 'Close', 'Volume']].values.tolist())] if len(b) else []
            cs.append(('htf.to_4h', py4, {'m60': m60}))
        got = run_cpp([(fn, a) for fn, _, a in cs])
        n = mism = 0
        rep, bias = [], {}
        for (fn, py, a), g in zip(cs, got):
            n += 1
            try:
                w, err = jsonable(py()), None
            except Exception as e:      # noqa: BLE001
                w, err = None, e
            if fn == 'htf.context_at' and w:
                k = w['ctx']['4h']['bias'] + ('/block' if w['blocks'] else '')
                bias[k] = bias.get(k, 0) + 1
            if (g['ok'] if err is not None else (not g['ok'] or canon(w) != canon(g['result']))):
                mism += 1
                if len(rep) < 6:
                    rep.append(f"{fn} now={a.get('now')}: py={'raise ' + repr(err) if err else json.dumps(w)[:900]}\n  cpp={json.dumps(g)[:900]}")
        print(f"\nhtf context parity: {n} calls, {mism} differences; {bias}", file=sys.stderr)
        self.assertEqual(mism, 0, '\n'.join(rep))


if __name__ == '__main__':
    unittest.main()
