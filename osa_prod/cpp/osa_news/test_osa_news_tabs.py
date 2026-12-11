#!/usr/bin/env python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
osa_news's object database tabs (cpp/bin/osa_news --tab=stories|world|calendar --dump; the window's Stories, World
and Calendar tabs show the same rows): the market stories with their items, reaction moves and links, the world
events with their entities and SPY's moves, the calendar entries with the news linked to them. The news object
database is built by cpp/bin/osa_news_db from the synthetic fixtures of cpp/osa_news_db/test_osa_news_db.py (made-up
companies only). The --snapshot test needs a display (DISPLAY; skipped without it: never run it on a person's screen).
    env -u DISPLAY -u WAYLAND_DISPLAY python3 cpp/osa_news/test_osa_news_tabs.py
"""

import csv
import io
import os
import subprocess
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / 'osa_news_db'))
import test_osa_news_db as M        # noqa: E402  (its fixtures and the built binaries)

GUI = HERE.parent / 'bin' / 'osa_news'
DAY = M.DAY


@unittest.skipUnless(GUI.exists() and M.BIN.exists(), 'cpp/bin/osa_news and cpp/bin/osa_news_db not built')
class NewsTabs(unittest.TestCase):
    def setUp(self):
        self.h = M.NewsDbTest('test_rerun_adds_nothing')     # its fixtures, data folders and run_bin
        self.h.setUp()
        var = self.h.tmp / 'var' / 'osa_news_db'
        var.mkdir(parents=True, exist_ok=True)
        (var / 'oodb').symlink_to(self.h.tmp / 'oodb')       # where osa_news looks: $OSAvar/osa_news_db/oodb
        self.env = dict(os.environ, OSAvar=str(self.h.tmp / 'var'), OSAdb=str(self.h.data / 'db'))

    def tearDown(self):
        self.h.tearDown()

    def tab(self, name, *extra):
        r = subprocess.run([str(GUI), f"--data={self.h.data}", f"--day={DAY}", f"--tab={name}", '--dump', *extra],
                           env=self.env, capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        return list(csv.DictReader(io.StringIO(r.stdout)))

    def test_stories_world_calendar_and_their_links(self):
        self.h.calendar_fixture()
        self.h.run_bin('--once')
        stories = self.tab('stories')
        acmr = [r for r in stories if r['Ticker'] == 'ACMR']
        self.assertEqual(len(acmr), 2)                         # the trial and the CFO hire
        trial = [r for r in acmr if 'phase 3' in r['Headline']][0]
        self.assertEqual((trial['First ET'], trial['Last ET'], trial['Items'], trial['Rating']), ('07:10', '07:40', '2', 'up_lot'))
        self.assertIn(trial['5m'], ('no bars', '...'))
        self.assertTrue(stories[0]['First ET'] >= stories[-1]['First ET'])     # newest first
        cal = f'news:{DAY}:calendar:earnings:acmr'
        self.assertTrue(all(cal in r['Link_Targets'].split() for r in acmr))  # calendar:1:earnings
        self.assertEqual(int(trial['Links']), len(trial['Link_Targets'].split()))
        world = self.tab('world')
        fed = [r for r in world if r['Category'] == 'policy'][0]
        self.assertEqual((fed['Impact'], fed['Items']), ('high', '2'))
        self.assertIn('Federal Reserve', fed['Entities'])
        self.assertIn(f'news:{DAY}:calendar:central_bank:fomc-rate-decision', fed['Link_Targets'].split())
        self.assertEqual(len(world), 3)                        # policy, trade, markets
        calendar = self.tab('calendar')
        self.assertEqual([r['Time ET'] for r in calendar], sorted(r['Time ET'] for r in calendar))
        fomc = [r for r in calendar if r['Name'] == 'FOMC rate decision'][0]
        self.assertEqual((fomc['Kind'], fomc['Status'], fomc['News']), ('central bank', 'scheduled', '1'))
        self.assertEqual(fomc['Link_Targets'], fed['Id'])     # the news about it: the Fed event
        earn = [r for r in calendar if r['Agency / symbol'] == 'ACMR'][0]
        self.assertEqual(set(earn['Link_Targets'].split()), {r['Id'] for r in acmr})
        cpi = [r for r in calendar if r['Name'] == 'Consumer Price Index'][0]
        self.assertEqual((cpi['Consensus'], cpi['Prior'], cpi['News']), ('0.3%', '0.4%', '0'))

    def test_ticker_filter_and_a_day_without_a_database(self):
        self.h.branch_fixture()
        self.h.run_bin('--once')
        self.assertEqual({r['Ticker'] for r in self.tab('stories', '--ticker=ZT')}, {'ZTPH'})
        r = subprocess.run([str(GUI), f"--data={self.h.data}", '--day=2001-01-02', '--tab=calendar', '--dump'],
                           env=self.env, capture_output=True, text=True, timeout=60)
        self.assertEqual((r.returncode, r.stdout.count('\n')), (0, 1))          # the header only

    def test_story_moves_once_read(self):
        if not M.MARKET.exists():
            self.skipTest('cpp/bin/osa_market not built')
        self.h.branch_fixture()
        self.h.bars([('m', 'ACMR', self.h.ts(7, 0) + 60 * i, 10 + 0.01 * i, 100) for i in range(9 * 60 + 30)])
        env = {'OSA_NEWS_REACTION_EVERY': '0', 'OSA_NEWS_DB_TEST_NOW_US': str(self.h.us(12, 0))}
        self.h.run_bin('--once', env=env)
        trial = [r for r in self.tab('stories') if 'phase 3' in r['Headline']][0]
        self.assertEqual((trial['5m'], trial['Close']), ('+0.40%', '...'))  # 10.14 / 10.10 - 1; close not over

    @unittest.skipUnless(os.environ.get('DISPLAY'), 'needs a (headless) DISPLAY')
    def test_tab_snapshot(self):
        self.h.calendar_fixture()
        self.h.run_bin('--once')
        for name in ('stories', 'world', 'calendar'):
            png = self.h.tmp / f'{name}.png'
            r = subprocess.run([str(GUI), f"--data={self.h.data}", f"--day={DAY}", f"--tab={name}", f"--snapshot={png}"],
                               env=self.env, capture_output=True, text=True, timeout=60)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertGreater(png.stat().st_size, 5000)


if __name__ == '__main__':
    unittest.main()
