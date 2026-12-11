# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
News text never goes to the public website (design rule 2026-11-01: "on the public web site we cannot republish any of the
news or news headlines. That stays internal to our CPP and Python GUIs"). From a fixture news store, every public
output is written and searched for the headlines: none may have one; the internal copies (archives, the night list's
proc/ copy) keep them. Offline: python3 -m unittest tests.test_public_news
"""

import datetime
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

import pandas as pd

HERE = Path(__file__).resolve().parent
PY = HERE.parents[1]
sys.path.insert(0, str(HERE.parent))
for pkg in ('osa_hold', 'osa_tam'):
    sys.path.insert(0, str(PY / pkg))

from osa_sip import night_list as nl  # noqa: E402
from osa_sip import storage  # noqa: E402
from osa_sip.config import Paths, Settings  # noqa: E402

ET = 'America/New_York'
HEADLINES = ['Acme Pharma Wins FDA Approval For Its Lead Drug Candidate',
             'Zeta Corp Announces Definitive Merger Agreement With Omega Holdings',
             'Beta Mining Prices Underwritten Public Offering Of Common Stock']
URL = 'https://news.example.com/acme-fda'


def scan(root: Path) -> list:
    """(file, word) for every public file (not under an archive, proc/ or var/) holding a headline, its link, or any banned
    word (news / headline / source / article, a news rating code)."""
    hits = []
    for dp, dn, fn in os.walk(root):
        dn[:] = [d for d in dn if d not in ('archive', 'proc', 'var')]
        for n in fn:
            p = Path(dp) / n
            try:
                text = p.read_text(errors='replace')
            except OSError:
                continue
            for h in HEADLINES + [URL]:
                if h in text or h[:30] in text:
                    hits.append((str(p.relative_to(root)), h))
            hits += [(str(p.relative_to(root)), m.group(0)) for m in storage.PUBLIC_BANNED.finditer(text)]
    return hits


class PublicNewsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.paths = Paths(self.root)
        self.paths.create()

    def tearDown(self):
        self.tmp.cleanup()

    def test_sip_list_csvs(self):
        frame = pd.DataFrame([{'Ticker': 'ACME', 'Day_Trade_Score': 70, 'News_Hot_Rating': 'explode',
                               'News_Hot_Title': HEADLINES[0], 'Latest_News': HEADLINES[1], 'News_Tags': 'FDA',
                               'News_Count': 3}])
        storage.atomic_write_csv(frame, self.paths.reports / 'sip_daytrade_top10_pre.csv')
        storage.atomic_write_csv(frame, self.paths.archive / 'sip_daytrade_top10_pre_20261102_040000.csv')
        self.assertEqual(scan(self.root), [])
        public = pd.read_csv(self.paths.reports / 'sip_daytrade_top10_pre.csv')
        self.assertEqual(list(public.columns), ['Ticker', 'Day_Trade_Score'])           # no news columns at all
        kept = pd.read_csv(self.paths.archive / 'sip_daytrade_top10_pre_20261102_040000.csv')
        self.assertEqual(kept['News_Hot_Title'][0], HEADLINES[0])                 # internal: complete

    def test_catalyst_rows(self):
        cat = pd.DataFrame([{'Type': 'News', 'Tags': 'FDA', 'Detail': HEADLINES[0], 'URL': URL},
                            {'Type': 'Analyst', 'Tags': 'Analyst', 'Detail': 'Upgrade to Buy by Firm', 'URL': ''}])
        storage.atomic_write_csv(cat, self.root / 'screeners' / 'tam' / 'ACME' / 'ACME_catalysts.csv')
        self.assertEqual(scan(self.root), [])
        out = pd.read_csv(self.root / 'screeners' / 'tam' / 'ACME' / 'ACME_catalysts.csv', keep_default_na=False)
        self.assertEqual(list(out['Detail']), ['Upgrade to Buy by Firm'])      # news rows left out; analyst kept

    def test_overnight_list(self):
        rows = [{'Ticker': 'ACME', 'DT_Rank': 1, 'Night_Score': 50.0, 'Run_Prob': 0.5, 'News_Hot_Rating': 'explode',
                 'News_Hot_Rule': 'fda approval', 'News_Hot_Title': HEADLINES[0], 'News_Hot_Time': '2026-11-02T01:00:00Z',
                 'Reference_Price': 5.0, 'Session_Move': 0.05, 'Buy_Start': 4.9, 'Stop_Exit': 4.7, 'Sell_Target_1': 5.2,
                 'Sell_Target_2': 5.4, 'Session_Day': '2026-11-02', 'Bars_Source': 'alpaca_sip'}]
        now = datetime.datetime(2026, 11, 2, 2, 0, tzinfo=datetime.timezone.utc)
        nl.write(self.paths, rows, now, Settings())
        self.assertEqual(scan(self.root), [])
        page = (self.paths.reports / 'sip_daytrade_night.inc.html').read_text()
        self.assertIn('Technical reasons', page)
        self.assertNotIn('Hot', (self.paths.reports / 'sip_daytrade_top10_night.csv').read_text())
        full = pd.read_csv(nl.internal_file(self.paths))
        self.assertEqual(full['News_Hot_Title'][0], HEADLINES[0])               # the GUIs' copy: complete

    def test_hold_cards_and_warnings(self):
        from osa_hold import report as R

        class M:
            news_days = 7
        row = {'News_Count': 2, 'News_Tags': 'FDA', '_news': [
            {'time': '2026-11-02T01:00:00Z', 'title': HEADLINES[0], 'url': URL, 'tags': ['FDA'], 'rating': 'explode',
             'publisher': 'Wire'}]}
        self.assertEqual(R.news_html(row, M()), '')                             # public card: nothing
        from osa_hold import run as RUN
        src = Path(RUN.__file__).read_text()
        self.assertNotIn("e.get('title'", src[src.index('def news_warnings'):])     # the TRIM / SELL warning text
        self.assertIn("'Event risk:", src)

    def test_tam_ticker_page(self):
        from osa_tam import report_ticker as T
        cat = pd.DataFrame([{'Number': 1, 'Timestamp': pd.Timestamp('2026-11-02 01:00'), 'Type': 'News', 'Tags': 'FDA',
                             'Detail': HEADLINES[0], 'Source': 'Wire', 'URL': URL}])
        cat = pd.concat([cat, pd.DataFrame([{'Number': 2, 'Timestamp': pd.Timestamp('2026-11-02 02:00'),
                                             'Type': 'Analyst', 'Tags': 'Analyst', 'Detail': 'Upgrade to Buy',
                                             'Source': 'Wire', 'URL': ''}])])
        html = T._catalysts(cat, {})
        self.assertNotIn(HEADLINES[0][:30], html)
        self.assertNotIn(URL, html)
        self.assertIn('Upgrade to Buy', html)
        self.assertIsNone(storage.PUBLIC_BANNED.search(html), html)


if __name__ == '__main__':
    unittest.main()
