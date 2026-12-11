# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Parity of the bot toolkit's shadow book in C++ (cpp/osa_trader/bots.h; cpp/bin/osa_trader_rules 'bots.shadow') with the
Python one (osa_sip/bots/shadow.py Engine / Params / minutes, live.py, levels.py et_rows / is_round), which stays the
development version and the reference: python3 -m unittest tests.test_trader_bots_cpp (from python/osa_sip).

The real level map (var/osa_sip_run_cpp/level_map.json, read only) over each real cached 1 minute bar day of its
tickers + SPY (var/osa_sip/cache/bars1m, read only), plus maps with their levels moved near those days' prices so
rests, fills, stops, VWAP exits, trapped tags and group syncs all happen, with random bot_* settings: the same
(event, line) list, field by field.
"""

from __future__ import annotations

import copy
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

from osa_sip import bar_cache  # noqa: E402
from osa_sip.bots import levels as L, shadow as SH  # noqa: E402
from tests.test_trader_plan_rules_cpp import BIN, jsonable, run_cpp  # noqa: E402
from tests.test_trader_risk_cpp import canon  # noqa: E402

REAL = Path(os.environ.get('OSA_BOTS_REAL_DATA', Path.home() / 'osa_data'))
TRIALS = int(os.environ.get('OSA_BOTS_TRIALS', '24'))


class Settings:
    pass


class BotsParity(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        if not os.access(BIN, os.X_OK):
            raise AssertionError(f"{BIN} is not built: cmake --build cpp/build --target osa_trader_rules")

    def test_shadow(self):
        doc = L.read_map(REAL)
        days = sorted(p.name for p in (REAL / 'var' / 'osa_sip' / 'cache' / 'bars1m').glob('*') if p.is_dir())
        if not doc or not days:
            self.skipTest('no level map or no cached 1 minute bars on this node')
        bad, n_lines, stages = [], 0, {}
        for trial in range(TRIALS):
            r = random.Random(trial)
            day = r.choice(days)
            m = copy.deepcopy(doc)
            m['day'] = day
            tickers = sorted(set(m['tickers']) | {'SPY'})
            raw = {t: bar_cache.read(REAL, day, t) for t in tickers}
            if trial % 2:                       # levels near the day's own prices: the engine trades
                for t, e in m['tickers'].items():
                    rows = L.et_rows(raw.get(t))
                    if not rows:
                        continue
                    mid = rows[len(rows) // 3]['c']
                    e['levels'] = [{'type': r.choice(L.LEVEL_TYPES), 'price': round(mid * (1 - r.uniform(0.002, 0.03)), 2)} for _ in range(r.randint(1, 5))]
                    e['atr5'] = round(mid * r.uniform(0.001, 0.01), 4)
                    e['atr_d'] = round(mid * r.uniform(0.01, 0.05), 4) if r.random() < 0.8 else None
            s = Settings()
            st = {}
            if r.random() < 0.6:
                st.update({'bot_size_usd': r.choice([1000, 2000.0, 5000]), 'bot_min_rr': r.choice([0.5, 1.0, 1.5]),
                           'bot_time_stop_min': r.choice([30, 90]), 'bot_exit_vwap_cents': r.choice([10, 20.0]),
                           'bot_sync_min_names': r.choice([2, 3]), 'bot_first_rest': r.choice(['09:35', '09:45']),
                           'bot_reach_atr5': r.choice([3.0, 6.0, 12.0])})
            for k, v in st.items():
                setattr(s, k, v)
            per = {t: L.et_rows(raw[t]) for t in tickers}
            start = datetime.datetime.fromisoformat(day + 'T04:00:00')
            end = start.replace(hour=r.choice([10, 13, 16, 20]), minute=0)
            eng = SH.Engine(m, SH.Params.from_settings(s))
            want = []
            try:
                for ts, rows in SH.minutes(per, start, end):
                    want += [[e, rec] for e, rec in eng.feed_minute(ts, rows)]
            except Exception as error:      # noqa: BLE001
                want.append(['RAISED', str(error)])
            got = run_cpp([('bots.shadow', {'map': m, 'per': [[t, raw[t]] for t in tickers], 'settings': st,
                                            'start': start.isoformat(), 'end': end.isoformat()})])[0]
            n_lines += len(want)
            for e, rec in want:
                if isinstance(rec, dict):
                    stages[rec.get('stage') or e] = stages.get(rec.get('stage') or e, 0) + 1
            if not got['ok']:
                bad.append((trial, day, 'raised', got.get('error')))
            elif canon(jsonable(want)) != canon(got['result']):
                gw, gg = jsonable(want), got['result']
                k = next((i for i, (x, y) in enumerate(zip(gw, gg)) if canon(x) != canon(y)), min(len(gw), len(gg)))
                bad.append((trial, day, len(gw), len(gg), gw[k] if k < len(gw) else None, gg[k] if k < len(gg) else None))
        print(f"\nbot shadow parity: {TRIALS} days, {n_lines} lines {stages}, {len(bad)} differences", file=sys.stderr)
        self.assertEqual(len(bad), 0, json.dumps(bad[:2], default=str)[:4000])


if __name__ == '__main__':
    unittest.main()
