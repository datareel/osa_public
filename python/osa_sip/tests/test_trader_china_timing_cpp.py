# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Parity of the China timing core in C++ (cpp/osa_trader/china_timing.h: china_timing, toxicity.china_small_cap,
tox_flags.enrich / first_spike; cpp/bin/osa_trader_rules) with the Python ones (osa_sip/broker/china_timing.py,
osa_sip/toxicity.py, osa_sip/tox_flags.py), which stay the development versions and the reference:
python3 -m unittest tests.test_trader_china_timing_cpp (from python/osa_sip).
"""

from __future__ import annotations

import dataclasses
import datetime
import json
import os
import random
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE.parent.parent))

from osa_sip import tox_flags, toxicity  # noqa: E402
from osa_sip.broker import china_timing as CT  # noqa: E402
from osa_sip.broker.settings import TradeSettings  # noqa: E402
from tests.test_trader_plan_rules_cpp import BIN, frame, jsonable, run_cpp  # noqa: E402
from tests.test_trader_risk_cpp import canon  # noqa: E402


def bars_1m(r: random.Random) -> list:
    rows = []
    price = r.choice([0.42, 1.3, 3.7, 9.0])
    for day in r.choice([('2026-11-17',), ('2026-11-16', '2026-11-17')]):
        t = datetime.datetime.fromisoformat(f'{day}T{r.choice(["04:00", "09:30"])}:00')
        spike_at = r.randint(5, 90)
        for i in range(r.randint(20, 160)):
            jump = r.uniform(0.25, 0.6) if i == spike_at else 0.0
            o = price
            c = max(0.01, price * (1 + r.uniform(-0.01, 0.012) + jump))
            h = max(o, c) * (1 + r.uniform(0, 0.01))
            lo = min(o, c) * (1 - r.uniform(0, 0.01))
            v = r.choice([0.0, r.uniform(100, 5e4)]) * (8 if i == spike_at else 1)
            if r.random() < 0.02:
                v = float('nan')
            rows.append([t.isoformat(), round(o, 4), round(h, 4), round(lo, 4), round(c, 4), v])
            price = c
            t += datetime.timedelta(minutes=1)
    return rows


def ct_settings(r: random.Random):
    s = TradeSettings()
    s.china_timing_position_dollars = r.choice([1000.0, 50.0, 0, 2500.5])
    s.china_timing_daily_loss_cap = r.choice([100.0, -100.0, 0, 30.0])
    s.china_timing_gap_pct = r.choice([90.0, 0, 50.0])
    s.max_daily_loss = r.choice([25.0, 0, 500.0])
    s.china_timing_min_aligned = r.choice([3, 0, 4])
    s.china_timing_max_hold_min = r.choice([10.0, 0, 30.5])
    s.china_timing_entry_pad_pct = r.choice([0.3, 0, 1.0])
    s.china_timing_max_loss_pct = r.choice([3.0, 1.5])
    s.china_timing_disaster_extra_pct = r.choice([0.0, 2.0])
    s.china_timing_target_pct = r.choice([3.0, 5.0])
    for k, v in (('china_timing_short_window_min', r.choice([10.0, 0, 60.0])), ('china_timing_short_stop_pct', 5.0),
                 ('china_timing_short_target_pct', 8.0), ('china_timing_short_dollars', r.choice([0, 200.0]))):
        setattr(s, k, v)
    s.toxicity_threshold = r.choice([60.0, 40.0])
    return s


def grid(r):
    if r.random() < 0.1:
        return r.choice([None, {}, {'na': True}])
    return {tf: {'l': r.choice(['bull', 'bear', 'flat'])} for tf in r.sample(['1m', '5m', '15m', '4h'], r.randint(0, 4))}


class ChinaTimingParity(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        if not os.access(BIN, os.X_OK):
            raise AssertionError(f"{BIN} is not built: cmake --build cpp/build --target osa_trader_rules")

    def test_china_timing(self):
        cs = []
        countries = ['China', 'CN', 'Hong Kong', 'USA', 'Cayman Islands', 'Macau', 'nan', None, 'People\'s Republic of China', 'hk', '']
        tmp = tempfile.mkdtemp()
        news_root = Path(tmp) / 'news'
        bs = Path(tmp) / 'db' / 'news' / 'by_symbol'
        bs.mkdir(parents=True)
        now0 = datetime.datetime(2026, 11, 17, 10, 30)
        for t in ('ABC', 'XYZ'):
            items = [{'time': (now0 + datetime.timedelta(hours=5) - datetime.timedelta(hours=h)).strftime('%Y-%m-%dT%H:%M:%SZ'),
                      'kind': k, 'title': 'x'} for h, k in ((30, 'news'), (2, 'halt'), (20, 'news'))[:2 if t == 'ABC' else 3]]
            (bs / f'{t}.json').write_text(json.dumps({'items': items}))
        for seed in range(1500):
            r = random.Random(seed)
            s = ct_settings(r)
            sd = jsonable(dataclasses.asdict(s))
            rows = bars_1m(r)
            m1 = frame(rows)
            row = {'Ticker': 'ABC', 'Country': r.choice(countries), 'EDGAR_Business_Country': r.choice([None, 'F4', 'K3', 'MO', 'CA']),
                   'EDGAR_Inc_State': r.choice([None, 'E9 Cayman Islands', 'British Virgin Islands', 'DE']),
                   'Market_Cap': r.choice([None, 45.5, '120', 350.0, 5e8, '1,200', 'nan', float('nan'), 0]),
                   'Close': r.choice([None, 2.0, float('nan')]), 'High_52W': r.choice([None, 5.0]), 'High52_Pct': r.choice([None, -0.4])}
            fx = r.choice([{}, {'Country': 'China', 'Market_Cap': 80.0, 'High52_Pct': -0.5}, None])

            def C(f, py, **args):
                cs.append(('china_timing.call', py, {'f': f, 'settings': sd, 'm1': rows, **args}))
            cs.append(('toxicity.china_small_cap', lambda row=row: toxicity.china_small_cap(row), {'row': row}))
            cs.append(('tox_flags.enrich', lambda row=row, fx=fx: tox_flags.enrich(row, fx, {'EPS': 1}), {'row': row, 'finviz': fx, 'yahoo': {'EPS': 1}}))
            C('effective_dollars', lambda s=s: CT.effective_dollars(s))
            C('sizing_note', lambda s=s: CT.sizing_note(s))
            C('daily_cap', lambda s=s: CT.daily_cap(s))
            C('china_of', lambda row=row, fx=fx: list(CT.china_of(row, fx)), row=row, fx=fx)
            C('vwap', lambda m1=m1: CT.vwap(m1))
            m = grid(r)
            last = r.choice([None, 1.0, rows[-1][4], float('nan')])
            vw = CT.vwap(m1)
            C('aligned', lambda m=m: CT.aligned(m), m=m)
            C('entry_reason', lambda m=m, last=last, vw=vw, s=s: CT.entry_reason(m, last, vw, s), m=m, last=last, vw=vw)
            now = datetime.datetime.fromisoformat(rows[-1][0]) + datetime.timedelta(seconds=r.choice([30, 61, 0]))
            ends = {'pre': '09:29', 'regular': '15:55', 'post': '19:55'}
            phase = r.choice(['pre', 'regular', 'post', None, 'night'])
            C('session_room', lambda now=now, phase=phase, s=s: CT.session_room(now, phase, s, ends), now=now.isoformat(), phase=phase, ends=ends)
            lp = rows[-1][4]
            C('levels', lambda lp=lp, s=s: CT.levels(lp, s), last=lp)
            info = {'aligned': r.choice([3, None]), 'why': 'x'}
            C('row', lambda lp=lp, s=s, row=row, info=info: CT.row(row, 'ABC', lp, s, '2026-11-17', 'regular', info),
              base=row, ticker='ABC', last=lp, day='2026-11-17', phase='regular', info=info)
            avg = r.choice([None, 0, lp, lp * 1.05])
            C('mental_stop', lambda avg=avg, last=last, s=s: CT.mental_stop(avg, last, s), avg_cost=avg, last=last)
            since = rows[r.randint(0, len(rows) - 1)][0]
            items = [{'tf': r.choice(['1m', '5m']), 'direction': r.choice(['short', 'long']),
                      'name': r.choice(['bear_engulfing', 'shooting_star', 'ema9_loss', 'hammer']),
                      'time': r.choice([rows[r.randint(0, len(rows) - 1)][0], rows[-1][0] + '-05:00', 'bad', None])}
                     for _ in range(r.randint(0, 4))]
            C('reversal', lambda m1=m1, since=since, items=items: CT.reversal(m1, datetime.datetime.fromisoformat(since), items),
              since=since, items=items)
            ft = r.choice([since, since + '-05:00', 'bad', None, since[:16]])
            C('held_minutes', lambda ft=ft, now=now: CT.held_minutes(ft, now), fill_time=ft, now=now.isoformat())
            tk = r.choice(['ABC', 'XYZ', 'NOPE', 'abc'])
            hn = datetime.datetime(2026, 11, 17, r.randint(4, 19), r.randint(0, 59))
            C('fresh_headline', lambda tk=tk, hn=hn: CT.fresh_headline(news_root, tk, hn), news_root=str(news_root), ticker=tk,
              now=hn.isoformat(), hours=24.0)
            pc, adv = r.choice([None, rows[0][1], 'x', 0]), r.choice([None, 5e5, 0])
            sp = CT.spike(m1, pc, adv)
            C('spike', lambda m1=m1, pc=pc, adv=adv: None if CT.spike(m1, pc, adv) is None else CT.spike(m1, pc, adv).isoformat(),
              prev_close=pc, adv=adv)
            tox = r.choice([None, 30, 70.5, 'x'])
            fresh = r.random() < 0.5
            C('spike_kind', lambda fresh=fresh, tox=tox, s=s: CT.spike_kind(fresh, tox, s), fresh=fresh, tox=tox)
            at = sp.isoformat() if sp is not None else rows[r.randint(0, len(rows) - 1)][0]
            C('short_row', lambda m1=m1, at=at, now=now, s=s, info=info: CT.short_row('ABC', m1, at, now, s, 'no catalyst', info),
              ticker='ABC', at=at, now=now.isoformat(), why='no catalyst', info=info)
            trips = [{'result': r.choice(['Win', 'Loss', 'Open']), 'net': r.choice([5.25, -12.0, None, 0.0]), 'cost': r.choice([100.0, None])}
                     for _ in range(r.randint(0, 120))]
            mt, mw, sl = r.choice([100, 3]), r.choice([90.0, 50.0]), r.choice([0.0, 0.1])
            C('graduation', lambda t=trips, mt=mt, mw=mw, sl=sl: [CT.graduation(t, mt, mw, sl), CT.graduation_text(CT.graduation(t, mt, mw, sl))],
              trips=trips, min_trades=mt, min_win_pct=mw, slip=sl)
        got = run_cpp([(fn, args) for fn, _, args in cs])
        n = mism = 0
        rep, by, nonempty = [], {}, {}
        for (fn, py, args), g in zip(cs, got):
            n += 1
            key = args.get('f', fn)
            try:
                w, err = jsonable(py()), None
            except Exception as e:  # noqa: BLE001
                w, err = None, e
            if w not in (None, '', [], {}):
                nonempty[key] = nonempty.get(key, 0) + 1
            bad = g['ok'] if err is not None else (not g['ok'] or canon(w) != canon(g['result']))
            if bad:
                mism += 1
                by[key] = by.get(key, 0) + 1
                if len(rep) < 10:
                    rep.append(f"{key}: py={'raise ' + repr(err) if err else json.dumps(w)[:500]}\n  cpp={json.dumps(g)[:500]}\n"
                               f"  args={json.dumps({k: v for k, v in args.items() if k not in ('settings', 'm1')})[:400]}")
        print(f"\nchina timing parity: {n} calls, {mism} differences {by}\n  non-empty answers {nonempty}", file=sys.stderr)
        self.assertEqual(mism, 0, '\n'.join(rep))


if __name__ == '__main__':
    unittest.main()
