# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The technical ratings in the Python windows (osa_sip/pick_tech.py, picks_gui.py, manual_gui.py): each pick's checks,
technical vs news points, the gate verdict and the SIP trader's latest technical refusal, read from the lists' full
copies; files from before the gate show "no technical check recorded"; without news keys or a news database the
windows open with the technical side and the "news not configured" note. Synthetic rows only.
The window tests need an X display (skipped without DISPLAY).
Offline: python3 -m unittest tests.test_pick_tech (python/osa_sip).
"""

from __future__ import annotations

import csv
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from osa_sip import pick_tech  # noqa: E402

REPORTS = Path('screeners') / 'sip' / 'reports'
PASSING = {'Ticker': 'AAAA', 'DT_Rank': '1', 'Tech_Pass': 'True', 'Tech_Passed': '5/6',
           'Tech_Checks': 'vwap=pass;hold=pass;rvol=pass;higher_lows=pass;extension=pass;rsi=na;trend=fail',
           'Tech_Reasons': 'Above VWAP, holding gains, RVOL 3.1x', 'Tech_Refusal': '', 'News_Points': '12.5',
           'Tech_Points': '41', 'News_Hot_Title': 'Synthetic Co wins a test contract', 'Latest_News': '',
           'News_URL': 'https://example.com/synthetic-a'}
REFUSED = {'Ticker': 'BBBB', 'DT_Rank': '2', 'Tech_Pass': 'False', 'Tech_Passed': '2/5',
           'Tech_Checks': 'vwap=fail;hold=pass;rvol=fail;higher_lows=pass;extension=na;rsi=na;trend=na',
           'Tech_Reasons': 'Holding gains, higher lows',
           'Tech_Refusal': 'technical check failed: under VWAP 4.10, RVOL 0.9x < 1.5x', 'News_Points': '20',
           'Tech_Points': '8', 'News_Hot_Title': 'Synthetic Bio reports a test result', 'Latest_News': ''}
OLD = {'Ticker': 'CCCC', 'DT_Rank': '3', 'Latest_News': 'Synthetic Corp test headline'}


def write_csv(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    cols = []
    for r in rows:
        cols += [c for c in r if c not in cols]
    with open(path, 'w', newline='', encoding='utf-8') as h:
        w = csv.DictWriter(h, fieldnames=cols)
        w.writeheader()
        w.writerows(rows)


def sample_data(root: Path) -> None:
    """A full copy of the day list (Tech_* and news), a public pre-market list from before the gate, the overnight
    full copy, and ledgers with technical and other refusals."""
    internal = root / 'proc' / 'internal'
    write_csv(internal / REPORTS / 'sip_daytrade_top10_regular.csv', [PASSING, REFUSED])
    write_csv(root / REPORTS / 'sip_daytrade_top10_regular.csv',                          # public: no news
              [{k: v for k, v in r.items() if 'News' not in k} for r in (PASSING, REFUSED)])
    write_csv(root / REPORTS / 'sip_daytrade_top10_pre.csv', [OLD])
    write_csv(root / pick_tech.NIGHT_FULL, [dict(REFUSED, Ticker='DDDD', DT_Rank='1')])
    day = root / 'trading' / 'webull' / 'paper'
    day.mkdir(parents=True)
    (day / '2026-10-30.jsonl').write_text(
        json.dumps({'time': '2026-10-30T09:40:00', 'event': 'refused', 'ticker': 'BBBB',
                    'reason': 'insufficient technical data (2 of 3 checks have data)'}) + '\n')
    (day / '2026-10-31.jsonl').write_text('\n'.join(json.dumps(r) for r in (
        {'time': '2026-10-31T10:05:00', 'event': 'refused', 'ticker': 'BBBB',
         'reason': 'technical check failed: under VWAP 4.10'},
        {'time': '2026-10-31T11:00:00', 'event': 'refused', 'ticker': 'BBBB', 'reason': 'max positions'},
        {'time': '2026-10-31T11:05:00', 'event': 'placed', 'ticker': 'AAAA'})) + '\n{torn')


class PickTechTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / 'osa_data'
        self.home = Path(self.tmp.name) / 'home'
        self.home.mkdir()
        sample_data(self.root)
        env = {k: v for k, v in os.environ.items() if k not in ('OSA_NEWS_ENV', 'DRSECRETS_DIR')}
        env['HOME'] = str(self.home)
        self.env = mock.patch.dict(os.environ, env, clear=True)
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def test_reads_the_full_copies(self):
        rows = pick_tech.picks(self.root)
        self.assertEqual([(r['_List'], r['Ticker']) for r in rows],
                         [('pre-market', 'CCCC'), ('day', 'AAAA'), ('day', 'BBBB'), ('overnight', 'DDDD')])
        day = rows[1]
        self.assertIn('proc/internal', day['_File'])
        self.assertEqual(day['News_Points'], '12.5')                     # the full copy carries the news
        self.assertTrue(rows[3]['_File'].endswith('sip_daytrade_top10_night_full.csv'))

    def test_tech_of_a_row(self):
        t = pick_tech.tech(PASSING)
        self.assertTrue(t['recorded'] and t['passed'])
        self.assertEqual(t['checks']['vwap'], 'pass')
        self.assertEqual(t['checks']['trend'], 'fail')
        self.assertEqual(pick_tech.points_text(t), 'technical 41 vs news 12.5')
        self.assertIn('passed', t['verdict'])
        r = pick_tech.tech(REFUSED)
        self.assertFalse(r['passed'])
        self.assertEqual(r['verdict'], 'refused: ' + REFUSED['Tech_Refusal'])

    def test_old_file_has_no_check(self):
        t = pick_tech.tech(OLD)
        self.assertFalse(t['recorded'])
        self.assertEqual(t['verdict'], pick_tech.NO_TECH)
        self.assertEqual(pick_tech.checks_text(t), pick_tech.NO_TECH)
        self.assertEqual(pick_tech.points_text(t), 'technical n/a vs news n/a')
        text = ''.join(p for p, _ in pick_tech.describe(dict(OLD, _List='pre-market'), None, True))
        self.assertIn('no technical check recorded', text)
        self.assertIn('Synthetic Corp test headline', text)

    def test_latest_technical_refusal(self):
        r = pick_tech.latest_refusal(self.root, 'bbbb')
        self.assertEqual(r['time'], '2026-10-31T10:05:00')              # 'max positions' is not technical
        self.assertEqual((r['api'], r['mode'], r['night']), ('webull', 'paper', False))
        self.assertTrue(r['reason'].startswith('technical check'))
        self.assertIsNone(pick_tech.latest_refusal(self.root, 'AAAA'))
        self.assertIsNone(pick_tech.latest_refusal(Path(self.tmp.name) / 'none', 'BBBB'))
        self.assertTrue(pick_tech.is_technical('insufficient technical data (1 of 3)'))
        self.assertFalse(pick_tech.is_technical('kill switch'))

    def test_describe_has_everything(self):
        row = dict(REFUSED, _List='day')
        text = ''.join(p for p, _ in pick_tech.describe(row, pick_tech.latest_refusal(self.root, 'BBBB'), True))
        for want in ('vwap', 'fail', 'technical 8 vs news 20', 'refused: technical check failed',
                     "SIP trader's latest technical refusal", '2026-10-31 10:05', 'Synthetic Bio reports'):
            self.assertIn(want, text)
        parts = pick_tech.describe(dict(PASSING, _List='day'), None, True)
        self.assertIn(('https://example.com/synthetic-a', 'link'), parts)

    def test_news_not_configured(self):
        self.assertFalse(pick_tech.news_configured(self.root))
        text = ''.join(p for p, _ in pick_tech.describe(dict(PASSING, _List='day'), None, False))
        self.assertTrue(text.startswith(pick_tech.NEWS_NOT_CONFIGURED))
        self.assertIn('vwap', text)                                       # the technical side is still there
        self.assertEqual(pick_tech.NEWS_NOT_CONFIGURED, 'News not configured - see docs/automation/osa_news_manager.md '
                                                        '(the desktop apps need your own news keys)')
        repo = HERE.parents[2]
        for doc in ('docs/automation/osa_news_manager.md', 'docs/automation/osa_technical_gate.md'):
            self.assertTrue((repo / doc).exists(), doc)
        self.assertIn('## The whole picture is in the desktop apps',
                      (repo / 'docs/automation/osa_technical_gate.md').read_text())

    def test_news_configured_by_keys_or_store(self):
        keys = self.home / '.drsecrets' / 'drtrade_secrets.ehd'      # the encrypted store (12/10/2026)
        keys.parent.mkdir(parents=True)
        keys.write_text('')
        self.assertTrue(pick_tech.news_configured(self.root))
        keys.unlink()
        (self.root / 'news' / 'store').mkdir(parents=True)
        self.assertTrue(pick_tech.news_configured(self.root))

    def test_store_headlines(self):
        self.assertEqual(pick_tech.store_headlines(self.root, 'AAAA'), [])
        folder = self.root / 'news' / 'by_symbol'
        folder.mkdir(parents=True)
        (folder / 'AAAA.json').write_text(json.dumps([{'time': '2026-10-31T13:00:00Z', 'title': 'Synthetic item',
                                                       'url': 'https://example.com/x', 'rating': 'up_lot'}]))
        items = pick_tech.store_headlines(self.root, 'aaaa')
        self.assertEqual((items[0]['title'], items[0]['url']), ('Synthetic item', 'https://example.com/x'))


class FakeCommands:
    """The trader commands without the trader: an empty account, and a record of every call."""
    def __init__(self):
        self.calls = []

    def run(self, command, mode, *extra, timeout=120):
        self.calls.append(command)
        return 0, '{}'

    def status(self, mode, quote=''):
        self.calls.append('manual-status')
        return {}


@unittest.skipUnless(os.environ.get('DISPLAY'), 'needs an X display')
class WindowTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / 'osa_data'
        home = Path(self.tmp.name) / 'home'
        home.mkdir()
        sample_data(self.root)
        env = {k: v for k, v in os.environ.items() if k != 'OSA_NEWS_ENV'}
        env['HOME'] = str(home)                                            # no news keys, no news store
        self.env = mock.patch.dict(os.environ, env, clear=True)
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def test_picks_window_without_news(self):
        from osa_sip import picks_gui
        opened = []
        app = picks_gui.App(self.root, on_open=opened.append)
        try:
            app.withdraw()
            app.update()
            panel = app.picks
            self.assertEqual(panel.note.cget('text'), pick_tech.NEWS_NOT_CONFIGURED)
            self.assertEqual(len(panel.tree.get_children()), 4)
            panel.tree.selection_set('2')                                  # BBBB on the day list
            app.update()
            text = panel.panel.text.get('1.0', 'end')
            self.assertTrue(text.startswith(pick_tech.NEWS_NOT_CONFIGURED))
            self.assertIn('refused: technical check failed', text)
            self.assertIn('technical 8 vs news 20', text)
            self.assertIn('2026-10-31 10:05', text)
            panel.tree.selection_set('0')                                  # CCCC: a list from before the gate
            app.update()
            self.assertIn(pick_tech.NO_TECH, panel.panel.text.get('1.0', 'end'))
            self.assertEqual(panel.tree.item('0')['values'][3], 'not checked')
            panel.opened()
            self.assertEqual(opened, ['CCCC'])
        finally:
            app.destroy()

    def test_manual_window_shows_the_ticker_check(self):
        from osa_sip import manual_gui
        app = manual_gui.App(self.root, 'dry_run', commands=FakeCommands())
        try:
            app.withdraw()
            app.form.vars['ticker'].set('AAAA')
            app.form.show_tech()
            app.update()
            text = app.form.tech.text.get('1.0', 'end')
            self.assertIn('passed: listed and tradable (5/6 checks)', text)
            self.assertIn('technical 41 vs news 12.5', text)
            self.assertIn(pick_tech.NEWS_NOT_CONFIGURED, text)
            app.form.vars['ticker'].set('ZZZZ')
            app.form.show_tech()
            self.assertIn('not on any SIP list now', app.form.tech.text.get('1.0', 'end'))
            app.picks.tree.selection_set('2')
            app.picks.opened()                                             # double-click: a ticket for BBBB
            app.update()
            self.assertEqual(app.form.vars['ticker'].get(), 'BBBB')
            self.assertEqual(app.notebook.select(), str(app.form))
            self.assertNotIn('manual', app.commands.calls)                # nothing sent
        finally:
            app.destroy()


if __name__ == '__main__':
    unittest.main()
