# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Parity of the C++ level map (osa_prod cpp/osa_sip_jobs, cpp/bin/osa_sip_level_map) with osa_sip/bots/levels.py: the
map built from real cached 1 minute SIP bars ($OSA_DATA/var/osa_sip/cache/bars1m, copied, with older sessions made by
moving real days back a week), daily bars made from them, random option contracts for the walls; the level_map.json
text is compared byte for byte, plus option_walls and the group (premium + ETF files).

  OSA_SIP_LEVEL_MAP_BIN=<build>/osa_sip_level_map python3 -m unittest tests.test_level_map_cpp      # python/osa_sip

NOTICE: Rules based automation from public market data. It is not financial advice.
"""

import datetime
import json
import os
import random
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))

from osa_sip.bots import levels as LV  # noqa: E402

BIN = os.environ.get('OSA_SIP_LEVEL_MAP_BIN') or os.path.expanduser('~/git/osa_prod/cpp/bin/osa_sip_level_map')
SOURCE = Path(os.path.expanduser(os.environ.get('OSA_SIP_JOBS_SOURCE') or '~/osa_data'))
SCALE = int(os.environ.get('OSA_SIP_JOBS_N') or 1)


class Rules:
    def __init__(self):
        self.p = subprocess.Popen([BIN, 'rules'], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                                  env=dict(os.environ, TZ='America/New_York'))

    def __call__(self, **req):
        self.p.stdin.write(json.dumps(req) + '\n')
        self.p.stdin.flush()
        ans = json.loads(self.p.stdout.readline())
        if not ans['ok']:
            raise RuntimeError(ans['error'])
        return ans

    def close(self):
        self.p.stdin.close()
        self.p.wait(10)


def shift(bars, days):
    out = []
    for b in bars:
        t = datetime.datetime.fromisoformat(b['t'].replace('Z', '+00:00')) - datetime.timedelta(days=days)
        out.append(dict(b, t=t.strftime('%Y-%m-%dT%H:%M:%SZ')))
    return out


class LevelMapParity(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not os.path.exists(BIN):
            raise unittest.SkipTest(f"no C++ build at {BIN}")
        cls.rules = Rules()
        cache = SOURCE / 'var/osa_sip/cache/bars1m'
        days = sorted(d.name for d in cache.iterdir() if d.is_dir())[-3:]
        cls.raw = {}
        for d in days:
            for f in (cache / d).glob('*.json'):
                try:
                    cls.raw.setdefault(f.stem, {})[d] = json.loads(f.read_text())
                except ValueError:
                    pass
        cls.days = days
        cls.rng = random.Random(1118)

    @classmethod
    def tearDownClass(cls):
        cls.rules.close()

    def case(self, k):
        rng = self.rng
        tickers = rng.sample(sorted(self.raw), min(len(self.raw), rng.randint(5, 40))) + ['NOPE']
        m1_json, m1_py, daily_json, daily_py = {}, {}, {}, {}
        for tk in tickers:
            per = {}
            for d, bars in (self.raw.get(tk) or {}).items():
                per[d] = bars
                if rng.random() < 0.7:                  # older sessions: the same day moved back 7 / 14 days
                    for back in (7, 14):
                        dd = (datetime.date.fromisoformat(d) - datetime.timedelta(days=back)).isoformat()
                        per[dd] = shift(bars, back)
            if not per:
                continue
            m1_json[tk] = per
            m1_py[tk] = {datetime.date.fromisoformat(d): LV.et_rows(b) for d, b in per.items()}
            rows = []
            for d in sorted(m1_py[tk]):
                r = LV.rth(m1_py[tk][d])
                if r:
                    rows.append({'date': d.isoformat(), 'o': r[0]['o'], 'h': max(x['h'] for x in r),
                                 'l': min(x['l'] for x in r), 'c': r[-1]['c']})
            daily_json[tk] = rows
            daily_py[tk] = [dict(x, date=datetime.date.fromisoformat(x['date'])) for x in rows]
        walls = {}
        for tk in tickers:
            if rng.random() < 0.5:
                price = rng.uniform(1, 300)
                contracts = [{'type': rng.choice('CP'), 'strike': round(price * rng.uniform(0.6, 1.4) * 2) / 2,
                              'volume': float(rng.randint(0, 9000)),
                              'oi': rng.choice([None, float(rng.randint(0, 20000))])} for _ in range(rng.randint(0, 40))]
                w = LV.option_walls(contracts, price)
                self.assertEqual(json.loads(json.dumps(w)), self.rules(fn='option_walls', contracts=contracts, price=price)['out'])
                if w.get('call_oi') or w.get('put_oi'):
                    w['source'] = rng.choice(['yahoo', 'alpaca'])
                    walls[tk] = w
        day = datetime.date.fromisoformat(rng.choice(self.days))
        lookback = rng.choice([0, 1, 3, 5, 10])
        inverse = set(rng.sample(tickers, 2))
        now = datetime.datetime(2026, 11, 18, 20, 45, rng.randint(0, 59), tzinfo=LV.ET)
        doc = LV.build(tickers, m1_py, daily_py, day, walls, inverse, lookback, now)
        text = json.dumps(doc, indent=1, sort_keys=True) + '\n'
        ans = self.rules(fn='build', tickers=tickers, m1=m1_json, daily=daily_json, day=day.isoformat(), walls=walls,
                         inverse=sorted(inverse), lookback=lookback, generated=now.isoformat(timespec='seconds'))
        self.assertEqual(text, ans['file'], (k, day, lookback))
        return len(doc['tickers']), doc['sweeps']['all']['tests']

    def test_build(self):
        n_t = n_s = 0
        for k in range(30 * SCALE):
            t, s = self.case(k)
            n_t += t
            n_s += s
        print(f"level map: {30 * SCALE} maps, {n_t} ticker entries, {n_s} level tests")

    def test_group_live(self):
        py = LV.group(SOURCE)
        self.assertEqual([py[0], sorted(py[1])], self.rules(fn='group', data=str(SOURCE))['out'])


if __name__ == '__main__':
    unittest.main()
