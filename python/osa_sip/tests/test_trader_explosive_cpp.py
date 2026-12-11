# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Parity of explosive runner mode in C++ (cpp/osa_trader/explosive.h; cpp/bin/osa_trader_rules) with the Python one
(osa_sip/broker/explosive.py), which stays the development version and the reference:
python3 -m unittest tests.test_trader_explosive_cpp (from python/osa_sip).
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

from osa_sip.broker import explosive  # noqa: E402
from osa_sip.broker.settings import TradeSettings  # noqa: E402
from tests.test_trader_plan_rules_cpp import BIN, frame, jsonable, make_bars, run_cpp  # noqa: E402
from tests.test_trader_risk_cpp import canon  # noqa: E402

SERIES = int(os.environ.get('OSA_EXPLOSIVE_SERIES', '500'))


def settings_for(r: random.Random) -> TradeSettings:
    s = TradeSettings()
    for k, v in (('explosive_sessions', r.choice([['regular', 'post'], ['pre', 'regular', 'post'], []])),
                 ('explosive_min_gain_pct', r.choice([5.0, 50.0])), ('explosive_min_rvol', r.choice([0.5, 5.0])),
                 ('explosive_etf_min_gain_pct', r.choice([0, 3.0])), ('explosive_etf_min_rvol', r.choice([0, 1.0])),
                 ('explosive_min_dollar_volume', r.choice([0.0, 5e6])), ('runner_vwap_closes', r.choice([0, 1, 2, 3])),
                 ('runner_reclaim_volume_rising', r.choice([True, False])), ('explosive_min_hod_frac', r.choice([0.5, 0.8])),
                 ('explosive_require_news', r.choice([True, False])), ('explosive_stop_mode', r.choice(['highest', 'lowest'])),
                 ('explosive_stop_vwap_frac', r.choice([0.97, 1.0])), ('explosive_stop_max_pct', r.choice([15.0, 5.0]))):
        if hasattr(s, k):
            setattr(s, k, v)
    return s


def daily_rows(seed: int) -> list:
    r = random.Random(seed + 5)
    d = datetime.date(2026, 10, 1)
    out = []
    while d < datetime.date(2026, 11, 18):
        if d.weekday() < 5:
            c = r.uniform(1, 20)
            out.append([f'{d}T00:00:00', c, c * 1.05, c * 0.95, c, r.choice([0, 1e5, 2e6, float('nan')])])
        d += datetime.timedelta(days=1)
    return out[-r.randint(0, len(out)):] if r.random() < 0.9 else []


def calls(seed: int) -> list:
    r = random.Random(seed)
    s = settings_for(r)
    sd = jsonable(dataclasses.asdict(s))
    rows = make_bars(seed)
    df = frame(rows)
    now = r.choice(['2026-11-17T05:00:00', '2026-11-17T10:30:00', '2026-11-17T15:00:00', '2026-11-17T17:30:00'])
    nowdt = datetime.datetime.fromisoformat(now)
    daily = daily_rows(seed)
    ddf = frame(daily) if daily else None
    out = []
    out.append(('explosive.prev_close', lambda: explosive.prev_close(df, nowdt), {'bars': rows, 'now': now}))

    def py_today():
        d = explosive.today(df, nowdt)
        return [[t.isoformat(), x['EMA9'], x['VWAP'], x['HOD'], x['CumVol'], x['CumDollar']] for t, x in d.iterrows()]
    out.append(('explosive.today', py_today, {'bars': rows, 'now': now}))
    out.append(('explosive.daily_close', lambda: explosive.daily_close(ddf, nowdt.date()), {'daily': daily, 'day': now[:10]}))
    out.append(('explosive.avg_daily_volume', lambda: explosive.avg_daily_volume(ddf, nowdt.date()), {'daily': daily, 'day': now[:10]}))
    adv = r.choice([None, 0.0, 1e5, 2e6])
    refc = r.choice([None, 0.0, 2.0])
    out.append(('explosive.features', lambda: explosive.features(df, nowdt, adv, refc), {'bars': rows, 'now': now, 'adv': adv, 'ref_close': refc}))
    try:
        f = explosive.features(df, nowdt, adv, refc)
    except Exception:
        f = None
    phase = r.choice(['pre', 'regular', 'post', None])
    if f is not None:
        for etf in (False, True):
            for news in (False, True):
                out.append(('explosive.misses', lambda etf=etf, news=news: explosive.misses(f, s, phase, etf, news),
                            {'f': f, 'settings': sd, 'phase': phase or '', 'etf': etf, 'news': news}))
        if f:
            entry = explosive.entry_price(f['close'], s)
            out.append(('explosive.stop_level', lambda: explosive.stop_level(f, entry, s), {'f': f, 'entry': entry, 'settings': sd}))
            out.append(('explosive.cap_level', lambda: explosive.cap_level(entry, s), {'entry': entry, 'settings': sd}))
    row = r.choice([{}, {'Gainer_Change': 0.65}, {'Gainer_Change': 'x'}, {'Gainer_Change': float('nan')}])
    out.append(('explosive.gain_pct', lambda: explosive.gain_pct(df, nowdt, row, refc), {'bars': rows, 'now': now, 'row': row, 'ref_close': refc}))
    since = r.choice(['2026-11-17T09:42:00', '2026-11-17T04:00:00', '2026-11-17T14:30:00Z', ''])
    for n in (2, 1, 0, 5):
        out.append(('explosive.trail_due', lambda n=n: explosive.trail_due(df, nowdt, since or None, n),
                    {'bars': rows, 'now': now, 'since': since, 'n': n}))
    for sh in (0, 1, 2, 3, 10, 101):
        out.append(('explosive.first_qty', lambda sh=sh: explosive.first_qty(sh, 1 / 3), {'shares': sh, 'frac': 1 / 3}))
    marks = r.choice([{}, {'Gainer_Slot': True, 'Premium_Slot': 'none'}, {'News_Slot': 'news', 'Premium_Slot': 1},
                      {'Etf_Slot': float('nan'), 'Premium_Slot': 'False'}, {'Pick_Slot': 0.0, 'Premium_Slot': 'yes'},
                      {'Source': 'Gainers screen'}, {'News_Hot_Rating': 'None'}, {'Gainer_Change': 0}])
    for col in ('Gainer_Slot', 'News_Slot', 'Etf_Slot', 'Pick_Slot'):
        out.append(('explosive.slot_mark', lambda col=col: explosive.slot_mark(marks, col), {'row': marks, 'column': col}))
    out.append(('explosive.premium_row', lambda: explosive.premium_row(marks), {'row': marks}))
    out.append(('explosive.screen_origin', lambda: explosive.screen_origin(marks), {'row': marks}))
    for ex in ([], ['gainer', 'news'], ['gainer_screen'], [' ETF ', 'pick']):
        out.append(('explosive.exempt_slot', lambda ex=ex: explosive.exempt_slot(marks, ex), {'row': marks, 'exempt': ex}))
    out.append(('explosive.vwap_guard', lambda: list(explosive.vwap_guard(df, nowdt, s)), {'bars': rows, 'now': now, 'settings': sd}))
    return out


class ExplosiveParity(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        if not os.access(BIN, os.X_OK):
            raise AssertionError(f"{BIN} is not built: cmake --build cpp/build --target osa_trader_rules")

    def test_explosive(self):
        cs = []
        for seed in range(SERIES):
            cs.extend(calls(seed))
        with tempfile.TemporaryDirectory() as tmp:
            for i, content in enumerate([None, 'junk', '["pltr", " ", "nvda"]', '{"selected": ["abc"]}', '{"names": {"x": 1, "y": 2}}',
                                         '{"selected": [], "names": []}']):
                d = Path(tmp) / f'r{i}'
                if content is not None:
                    (d / 'var' / 'osa_sip_run_cpp').mkdir(parents=True)
                    (d / 'var' / 'osa_sip_run_cpp' / 'premium_effective.json').write_text(content)
                cs.append(('explosive.premium_names', lambda d=d: sorted(explosive.premium_names(d, ttl=0)), {'dir': str(d)}))
            got = run_cpp([(fn, args) for fn, _, args in cs])
            n = mism = 0
            report, by_fn = [], {}
            for (fn, py, args), g in zip(cs, got):
                n += 1
                try:
                    w, err = py(), None
                except Exception as e:
                    w, err = None, e
                bad = (g['ok'] if err is not None else (not g['ok'] or canon(w) != canon(g['result'])))
                if bad:
                    mism += 1
                    by_fn[fn] = by_fn.get(fn, 0) + 1
                    if len(report) < 10:
                        report.append(f"{fn}: py={'raise ' + repr(err) if err else canon(w)[:600]}\n  cpp={json.dumps(g)[:600]}\n"
                                      f"  args={json.dumps(jsonable({k: v for k, v in args.items() if k not in ('settings', 'bars', 'daily')}), allow_nan=True)[:300]}")
        print(f"\nexplosive parity: {n} calls, {mism} differences {by_fn}", file=sys.stderr)
        self.assertEqual(mism, 0, '\n'.join(report))


if __name__ == '__main__':
    unittest.main()
