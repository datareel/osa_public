#!/usr/bin/env python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
osa_news -> the manual order window (cpp/bin/osa_news and cpp/bin/osa_manual_trade, built first): a double-click
(through the list's own activate event) or Sell short starts the order window as its own process with only
--ticker and --side (and --data for another data root); the ticker is the item's subject, else its first symbol;
without cpp/bin/osa_manual_trade the Tk window (automate/osa_manual_trade_gui.sh gui) is used; neither, or an item
without a ticker, says so in the status bar and starts nothing. osa_manual_trade refuses a bad --ticker / --side
and starts filled in with a good one. Needs an X display (DISPLAY; skipped without it).
    python3 cpp/osa_news/test_osa_news_trade.py
"""

import datetime
import json
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

BIN = Path(__file__).resolve().parents[1] / 'bin'
os.environ.setdefault('TZ', 'America/New_York')
time.tzset()
DAY = time.strftime('%Y-%m-%d')
NOW = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0)


def item(k, symbols, mins_ago, subjects=None):
    t = (NOW - datetime.timedelta(minutes=mins_ago)).strftime('%Y-%m-%dT%H:%M:%SZ')
    it = {'id': f"{0xC000 + k:016x}", 'symbols': symbols, 'time': t, 'fetched': t, 'title': f"story {k}",
          'rating': 'up_lot', 'rating_rule': 'test', 'rating_conf': 0.9, 'api': 'test', 'apis': ['test'],
          'kind': 'news', 'tags': [], 'url': 'https://example.com/a'}
    if subjects is not None:
        it['subjects'] = subjects
    return it


@unittest.skipUnless((BIN / 'osa_news').exists() and os.environ.get('DISPLAY'), 'needs cpp/bin/osa_news and DISPLAY')
class NewsTradeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.data = self.tmp / 'data'
        day = self.data / 'news' / 'store' / DAY
        day.mkdir(parents=True)
        items = [item(1, ['AAA'], 1, ['AAA']),                  # row 0: one ticker
                 item(2, ['BBB', 'CCC'], 2, ['CCC']),           # row 1: about CCC, mentions BBB
                 item(3, ['DDD', 'EEE'], 3),                    # row 2: no subjects: both (the first without asking)
                 item(4, [], 4)]                                # row 3: no ticker
        if datetime.datetime.now().hour == 0 and datetime.datetime.now().minute < 6:
            self.skipTest('too close to midnight ET: the items would fall on yesterday')
        (day / 'news.jsonl').write_text(''.join(json.dumps(i) + '\n' for i in items))
        self.log = self.tmp / 'argv.txt'
        self.stub = self.tmp / 'stub_manual_trade'
        self.stub.write_text(f"#!/bin/sh\nfor a in \"$@\"; do echo \"$a\"; done > {self.log}.part\n"
                             f"mv {self.log}.part {self.log}\n")
        self.stub.chmod(0o755)
        self.env = {k: v for k, v in os.environ.items() if not k.startswith('OSA_NEWS_MANUAL_TRADE')}
        self.env['OSAvar'] = str(self.tmp / 'var')               # no object database: the day file

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def news(self, spec, **env):
        e = dict(self.env, **env)
        r = subprocess.run([str(BIN / 'osa_news'), f"--data={self.data}", f"--test-trade={spec}"], env=e,
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        lines = [ln for ln in r.stderr.splitlines() if ln.startswith('osa_news trade: ')]
        self.assertEqual(len(lines), 1, r.stderr)
        return lines[0][len('osa_news trade: '):]

    def argv(self):
        for _ in range(100):
            if self.log.exists():
                return self.log.read_text().splitlines()
            time.sleep(0.05)
        self.fail('the order window was not started')

    def test_double_click_buys_long(self):
        status = self.news('0:long', OSA_NEWS_MANUAL_TRADE=str(self.stub))
        self.assertIn('Buy long AAA: order window pid', status)
        self.assertEqual(self.argv(), ['--ticker=AAA', '--side=long', f"--data={self.data}"])

    def test_sell_short_uses_the_subject(self):
        status = self.news('1:short', OSA_NEWS_MANUAL_TRADE=str(self.stub))
        self.assertIn('Sell short CCC', status)
        self.assertEqual(self.argv(), ['--ticker=CCC', '--side=short', f"--data={self.data}"])

    def test_no_subjects_first_symbol(self):
        self.news('2:long', OSA_NEWS_MANUAL_TRADE=str(self.stub))
        self.assertEqual(self.argv()[0], '--ticker=DDD')

    def test_tk_fallback(self):
        status = self.news('0:short', OSA_NEWS_MANUAL_TRADE=str(self.tmp / 'missing'),
                           OSA_NEWS_MANUAL_TRADE_TK=str(self.stub))
        self.assertIn('Sell short AAA', status)
        self.assertEqual(self.argv(), ['gui', '--ticker', 'AAA', '--side', 'short', '--data-dir', str(self.data)])

    def test_nothing_to_start(self):
        status = self.news('0:long', OSA_NEWS_MANUAL_TRADE=str(self.tmp / 'missing'),
                           OSA_NEWS_MANUAL_TRADE_TK=str(self.tmp / 'missing_tk'))
        self.assertTrue(status.startswith('ERROR - no manual order window'), status)
        time.sleep(0.3)
        self.assertFalse(self.log.exists())

    def test_item_without_ticker(self):
        status = self.news('3:long', OSA_NEWS_MANUAL_TRADE=str(self.stub))
        self.assertEqual(status, 'No ticker on this item')
        time.sleep(0.3)
        self.assertFalse(self.log.exists())


@unittest.skipUnless((BIN / 'osa_manual_trade').exists() and os.environ.get('DISPLAY'),
                     'needs cpp/bin/osa_manual_trade and DISPLAY')
class ManualTradeArgsTest(unittest.TestCase):
    def run_it(self, *args, wait=None):
        p = subprocess.Popen([str(BIN / 'osa_manual_trade'), '--mode=dry_run', *args], stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, text=True)
        try:
            out, err = p.communicate(timeout=wait or 20)
            return p.returncode, err
        except subprocess.TimeoutExpired:          # still up: it started
            p.terminate()
            out, err = p.communicate(timeout=10)
            return None, err

    def test_bad_arguments(self):
        for args in (['--ticker=X;rm'], ['--ticker='], ['--side=sideways']):
            rc, err = self.run_it(*args)
            self.assertEqual(rc, 1, (args, err))
            self.assertIn('ERROR', err)

    def test_starts_filled_in(self):
        for side in ('long', 'short'):
            rc, err = self.run_it('--ticker=xrx', f"--side={side}", wait=4)
            self.assertIsNone(rc, err)                # still running after 4 s (no argument error)
            self.assertNotIn('ERROR - ', err)


if __name__ == '__main__':
    unittest.main()
