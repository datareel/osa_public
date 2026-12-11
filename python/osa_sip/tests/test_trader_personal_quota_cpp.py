# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Parity of the personal core's quota in C++ (cpp/osa_trader/personal_quota.h; cpp/bin/osa_trader_rules) with the Python one
(osa_sip/broker/personal_quota.py), which stays the development version and the reference:
python3 -m unittest tests.test_trader_personal_quota_cpp (from python/osa_sip).
session_entries runs on every real day ledger on this node (read only) and random days with entry_levels lines.
"""

from __future__ import annotations

import dataclasses
import datetime
import json
import os
import random
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE.parent.parent))

from osa_sip.broker import personal_quota as Q  # noqa: E402
from osa_sip.broker.settings import TradeSettings  # noqa: E402
from tests.test_trader_carry_cpp import fold  # noqa: E402
from tests.test_trader_plan_rules_cpp import BIN, jsonable, run_cpp  # noqa: E402
from tests.test_trader_risk_cpp import canon, random_day, real_ledgers  # noqa: E402


def with_levels(r: random.Random, recs: list) -> list:
    """A random day with entry_levels lines before (and between) its entry orders, some with a quota tag."""
    out = []
    for x in recs:
        if x.get('event') == 'placed' and (x.get('intent') or {}).get('purpose') == 'entry' and r.random() < 0.7:
            q = r.choice([None, {}, {'session': r.choice(['pre', 'regular', 'post', None, 1]), 'forced': r.choice([True, False, 0]),
                                     'basis': r.choice(['news', 'forced', None, ''])}])
            line = {'time': r.choice([x['time'], x['time'][:16], 'bad', None, x['time'] + '-05:00']), 'event': 'entry_levels',
                    'ticker': x['intent']['ticker']}
            if q is not None:
                line['quota'] = q
            out.append(line)
        out.append(x)
    return out


def settings_dict(r: random.Random):
    s = TradeSettings()
    s.personal_quota = r.random() < 0.7
    s.personal_quota_regular_target = r.choice([25, 10, 0, '12', 7.9])
    s.personal_quota_pre_max = r.choice([10, 0, None, 3])
    s.personal_quota_schedule = r.choice([None, {}, Q.linear_schedule(10, '09:45', '15:45', 60),
                                       {'10:00': 3, '11:00': '5', '12:00': 9.7, '09:00': 1}])
    s.personal_quota_entry_pad_pct = r.choice([0.3, 0, None, 1.5])
    s.min_stop_pct = r.choice([0, 2.5, None])
    s.personal_quota_forced_time_stop_min = r.choice([0, 20, 45.5, None])
    return s, jsonable(dataclasses.asdict(s))


class PersonalQuotaParity(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        if not os.access(BIN, os.X_OK):
            raise AssertionError(f"{BIN} is not built: cmake --build cpp/build --target osa_trader_rules")

    def test_quota(self):
        cs = []
        r = random.Random(11)
        for target in (25, 10, 1, 0, 7, 100):
            for start, end, step in (('10:00', '15:30', 30), ('09:30', '15:55', 25), ('12:00', '11:00', 30)):
                cs.append(('personal_quota.linear_schedule', lambda a=(target, start, end, step): Q.linear_schedule(*a),
                           {'target': target, 'start': start, 'end': end, 'step_min': step}))
        for v in [None, [], {}, {'10:00': 2, '11:00': 4}, {'10:00': 4, '11:00': 2}, {'9:30': 1}, {'08:00': 1},
                  {'16:00': 1}, {'10:00': True}, {'10:00': 2.0}, {'10:00': -1}, {'10:00': '3'}, {"10:0'0": 1},
                  {'10:00': None}, {'15:59': 3, '09:30': 0}, {'10:00\n': 1}, {'10:00': [1]}]:
            cs.append(('personal_quota.schedule_check', lambda v=v: Q.schedule_check(v), {'value': v}))
        for seed in range(400):
            r = random.Random(seed)
            s, sd = settings_dict(r)
            env = {'OSA_CORE': r.choice(['personal', ' personal ', 'public', ''])}
            for mode in ('virtual', 'dry_run', 'paper', 'live'):
                cs.append(('personal_quota.active', lambda s=s, mode=mode, env=env: Q.active(s, mode, env),
                           {'settings': sd, 'mode': mode, 'env': env}))
            now = datetime.datetime(2026, 11, 17, r.randint(9, 16), r.randint(0, 59))
            cs.append(('personal_quota.required', lambda s=s, now=now: Q.required(s, now), {'settings': sd, 'now': now.isoformat()}))
            for ses in ('pre', 'regular', 'post', None):
                cs.append(('personal_quota.cap', lambda s=s, ses=ses: Q.cap(s, ses), {'settings': sd, 'session': ses}))
            item = r.choice([None, {}, {'gate_rating': 'explode', 'time': '2026-11-17T14:00:00Z', 'title': 'é' * 200},
                             {'rating': 'up_lot', 'title': None}])
            cs.append(('personal_quota.news_info', lambda item=item: Q.news_info(item), {'item': item}))
            failed = r.choice([[], ['plan_rules', 'agbrf'], None])
            cs.append(('personal_quota.tag', lambda f=failed, item=item: Q.tag('regular', True, 'forced', f, Q.news_info(item)),
                       {'session': 'regular', 'forced': True, 'basis': 'forced', 'failed': failed, 'news': Q.news_info(item)}))
            plan = [{'Ticker': r.choice(['ABC', 'xyz', '', None, 'é1']),
                     'Day_Trade_Score': r.choice([50, 70.5, None, 'x', '60', float('nan'), True, 50])} for _ in range(r.randint(0, 12))]
            gainers = [{'Ticker': r.choice(['ABC', 'NEW', 'new', None, 'G2']), 'Price': r.choice([1.5, None]),
                        'Change': r.choice([0.4, None])} for _ in range(r.randint(0, 5))]
            cs.append(('personal_quota.ranked', lambda p=plan, g=gainers: Q.ranked(p, g), {'plan': plan, 'gainers': gainers}))
            row = {'Ticker': 'ABC', 'Stop_Exit': r.choice([None, 0.9, 4.5, 'x', 1.95]), 'Sell_Target_1': r.choice([None, 2.5, 6.0, 0]),
                   'Sell_Target_2': r.choice([None, 2.4, 7.5, '8']), 'Extra': 1}
            last = r.choice([0.85, 2.0, 5.2, 0.31])
            cs.append(('personal_quota.forced_row', lambda row=row, last=last, s=s: Q.forced_row(row, last, s),
                       {'row': row, 'last': last, 'settings': sd}))
            args = dict(held_min=r.choice([None, 5.0, 30.0, 60.4]), avg_cost=r.choice([None, 0, 2.0, 0.5]),
                        buy=r.choice([None, 0, 2.0, 2.1]), stop=r.choice([None, 1.9, 2.2]), high=r.choice([None, 2.05, 2.3, 9.0, float('nan')]))
            cs.append(('personal_quota.time_stop_reason', lambda s=s, a=args: Q.time_stop_reason(s, **a), {'settings': sd, **args}))
            trips = [{'session': r.choice(['pre', 'regular', 'post', None]), 'forced': r.choice([True, False, 1, None]),
                      'result': r.choice(['Win', 'Loss', 'Open', None]), 'net': r.choice([12.5, -30.25, None, '4', 1234.567])}
                     for _ in range(r.randint(0, 15))]
            cs.append(('personal_quota.scorecard', lambda t=trips: [Q.scorecard(t), Q.scorecard_text(Q.scorecard(t))], {'trips': trips}))
        days = real_ledgers() + [with_levels(random.Random(seed), random_day(seed)) for seed in range(300)]
        for recs in days:
            st = fold(recs)
            for ses in ('pre', 'regular', 'post'):
                cs.append(('personal_quota.session_entries', lambda recs=recs, st=st, ses=ses: Q.session_entries(recs, st, ses),
                           {'records': recs, 'session': ses}))
        got = run_cpp([(fn, args) for fn, _, args in cs])
        n = mism = 0
        rep, by = [], {}
        for (fn, py, args), g in zip(cs, got):
            n += 1
            try:
                w, err = jsonable(py()), None
            except Exception as e:      # noqa: BLE001
                w, err = None, e
            bad = g['ok'] if err is not None else (not g['ok'] or canon(w) != canon(g['result']))
            if bad:
                mism += 1
                by[fn] = by.get(fn, 0) + 1
                if len(rep) < 10:
                    rep.append(f"{fn}: py={'raise ' + repr(err) if err else json.dumps(w)[:400]}\n  cpp={json.dumps(g)[:400]}\n"
                               f"  args={json.dumps({k: v for k, v in args.items() if k not in ('settings', 'records')})[:300]}")
        print(f"\npersonal quota parity: {len(days)} day ledgers, {n} calls, {mism} differences {by}", file=sys.stderr)
        self.assertEqual(mism, 0, '\n'.join(rep))


if __name__ == '__main__':
    unittest.main()
