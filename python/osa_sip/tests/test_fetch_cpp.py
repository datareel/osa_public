# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The C++ fetchers (cpp/bin/osa_fetch), offline: the period start (provider.period_start: NYSE trading days back,
weeks, months and years back, ytd) on many dates, including holidays, month ends and leap days.
The live bar parity (needs the Alpaca keys and the network) is python -m osa_sip.fetch_parity bars.
"""

import datetime
import os
import subprocess
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.append(str(HERE.parents[1]))

from osa_sip import prod_bin  # noqa: E402
BINARY = prod_bin.prod_bin('osa_fetch')


@unittest.skipUnless(BINARY.exists(), 'osa_prod not built (osa_fetch)')
class PeriodStart(unittest.TestCase):
    def test_periods_match_python(self):
        from get_market_data.alpaca.provider import period_start
        import pandas as pd
        days = [datetime.date(2024, 1, 2), datetime.date(2024, 2, 29), datetime.date(2024, 3, 31), datetime.date(2024, 7, 5),
                datetime.date(2025, 4, 21), datetime.date(2025, 12, 26), datetime.date(2026, 1, 2), datetime.date(2026, 3, 31),
                datetime.date(2026, 5, 26), datetime.date(2026, 11, 3), datetime.date(2026, 11, 27), datetime.date(2026, 12, 28)]
        bad = []
        for day in days:
            for hour in (5, 12, 21):
                now = pd.Timestamp(datetime.datetime.combine(day, datetime.time(hour, 7)), tz='America/New_York')
                for period in ('1d', '5d', '10d', '60d', '1wk', '1mo', '6mo', '1y', '2y', 'ytd', 'max'):
                    want = period_start(period, now.to_pydatetime())
                    want = want.date().isoformat() if want is not None else 'none'
                    got = subprocess.run([str(BINARY), 'period', '--period', period, '--interval', '1d', '--now',
                                          str(int(now.timestamp()))], capture_output=True, text=True).stdout.strip()
                    if got != want:
                        bad.append((str(now), period, want, got))
        self.assertEqual(bad, [])


@unittest.skipUnless(BINARY.exists(), 'osa_prod not built (osa_fetch)')
class NewsFromDatabase(unittest.TestCase):
    """osa_fetch news against the Python news read (fetch_parity.news) on a made-up news database: equal times
    (more than 16 rows; both sides sort them stably), ratings, a halt notice, untagged headlines, old items, the hot list."""

    def test_news_fields_and_hot_list(self):
        self.check_news(None)

    def test_news_over_the_fall_back_night(self):
        # 2026-11-01 1 a.m. ET happens twice: naive wall times tie across an hour of UTC
        self.check_news(int(datetime.datetime(2026, 11, 2, 9, tzinfo=datetime.timezone.utc).timestamp()))

    def check_news(self, fixed):
        import json
        import random
        import tempfile
        import time
        from osa_sip import fetch_parity
        rnd = random.Random(7)
        now = fixed or int(time.time())
        iso = lambda t: datetime.datetime.fromtimestamp(t, datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
        titles = ['Acme beats Q3 earnings', 'Acme announces offering of common stock', 'Shares resume trading after halt',
                  'Acme CEO steps down', 'Acme wins contract', 'Nothing much happens', 'FDA approval for Acme drug']
        ratings = ['', 'explode', 'up_lot', 'up_little', 'down_little', 'down_lot', 'dumped', 'meh']
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / 'db' / 'news' / 'by_symbol'
            root.mkdir(parents=True)
            syms = []
            for k in range(40):
                sym = f"S{k}"
                syms.append(sym)
                n = rnd.choice([0, 1, 3, 17, 25, 60])
                base = now - rnd.randint(0, 6 * 86400)
                items = []
                for j in range(n):
                    t = base - rnd.choice([0, 0, 60, 3600, 2 * 86400, 5 * 86400])
                    items.append({'id': f"{sym}{j}", 'time': iso(t), 'title': rnd.choice(titles) + f" #{j % 3}",
                                  'apis': rnd.sample(['finviz', 'alpaca', 'benzinga', 'nasdaq_halts'], rnd.randint(0, 2)),
                                  'tags': rnd.choice([[], ['Earnings'], ['Halt', 'Capital']]),
                                  'rating': rnd.choice(ratings), 'kind': 'news', 'publisher': 'X'})
                (root / f"{sym}.json").write_text(json.dumps({'items': items}))
            hot = Path(tmp) / 'news' / 'hot'
            hot.mkdir(parents=True)
            (hot / 'hot_list.json').write_text(json.dumps({'items': [
                {'symbol': 'S1', 'published': iso(now - 600), 'rating': 'explode'},
                {'symbol': 'S2', 'published': iso(now - 9 * 3600), 'rating': 'up_lot'},
                {'symbol': 'S3', 'published': iso(now - 7200), 'fresh_at': iso(now + 600), 'rating': 'up_lot'}]}))
            res = fetch_parity.news(syms, tmp, 3, 240, binary=BINARY, now_ns=now * 10**9 if fixed else None)
        self.assertEqual(res['differ'], [])
        self.assertEqual((res['match'], res['tie_order']), (80, 0))
        if not fixed:                   # the hot list ages by the real clock
            self.assertEqual(res['hot'], {'python': 1, 'cpp': 1, 'match': True})


if __name__ == '__main__':
    unittest.main()
