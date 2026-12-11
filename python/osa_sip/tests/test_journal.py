# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The trading journal's scorer (osa_sip/journal.py) on a
made-up data root: rules, follow-ups, the scorecard, missed picks, accounts, models and causes.
python3 -m unittest tests.test_journal (from python/osa_sip)
"""

import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE.parent.parent / 'osa_news'))

from osa_sip import journal  # noqa: E402

DAY = '2026-10-30'


def bar(t, o, h, l, c):
    return {'t': t, 'o': o, 'h': h, 'l': l, 'c': c, 'v': 1000}


# 2026-10-30 is EDT (UTC-4): 09:40 ET = 13:40Z
BARS = {
    'WINR': [bar('2026-10-30T13:39:00Z', 10, 10, 10, 10), bar('2026-10-30T13:41:00Z', 10, 10.2, 9.9, 10.1),
             bar('2026-10-30T13:50:00Z', 10.1, 10.6, 10.0, 10.5)],          # +6 % before -3 %: blocked a winner
    'LOSR': [bar('2026-10-30T13:39:00Z', 5, 5, 5, 5), bar('2026-10-30T13:45:00Z', 5, 5.1, 4.8, 4.9)],   # -4 %: saved
    'FLAT': [bar('2026-10-30T13:39:00Z', 20, 20, 20, 20), bar('2026-10-30T14:00:00Z', 20, 20.1, 19.9, 20.05)],
}


def fake_fetch(symbols, start, end, timeout=8):
    return {s: BARS[s] for s in symbols if s in BARS}


def write_ledger(path: Path, lines):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(''.join(json.dumps(x) + '\n' for x in lines))


def placed(t, tk, leg, side, qty, px, purpose='entry'):
    return {'time': t, 'event': 'placed', 'intent': {'ticker': tk, 'leg': leg, 'side': side, 'order_type': 'LIMIT',
            'quantity': qty, 'client_order_id': f"osa261030{tk}{leg}", 'limit_price': px, 'purpose': purpose,
            'session': 'ALL'}, 'order_id': f"o{tk}{leg}"}


def filled(t, tk, leg, qty, px):
    return {'time': t, 'event': 'status', 'client_order_id': f"osa261030{tk}{leg}", 'ticker': tk, 'status': 'FILLED',
            'filled_qty': qty, 'filled_price': px}


class JournalTest(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data = Path(self.tmp.name) / 'data'
        # DEV's cores ($OSA_DEV_DATA/cores since 12/04/2026): the scratch main root here, as production's layout.
        # Every root is scratch (the loss review's bar cache wrote the home folder's osa_data before)
        _dev = mock.patch.dict(os.environ, {'OSA_DEV_DATA': str(self.data), 'OSA_DATA': str(self.data),
                                            'OSAdata': str(self.data), 'OSAvar': str(self.data / 'var')})
        _dev.start()
        self.addCleanup(_dev.stop)
        self.out = self.data / 'var' / 'osa_monitor' / 'journal'           # DEV's journal_dir (12/04/2026)
        paper = self.data / 'trading/webull/paper'
        write_ledger(paper / f"{DAY}.jsonl", [
            {'time': f"{DAY}T04:00:08", 'event': 'start_of_day', 'settled_cash': 10000},
            {'time': f"{DAY}T09:30:00", 'event': 'entry_levels', 'ticker': 'WINR',
             'levels': {'Buy_Start': 10, 'Stop_Exit': 9.7, 'Sell_Target_1': 10.5}},
            {'time': f"{DAY}T09:40:00", 'event': 'refused', 'ticker': 'WINR', 'reason': '3 positions already open or working'},
            {'time': f"{DAY}T09:41:00", 'event': 'refused', 'ticker': 'WINR', 'reason': '3 positions already open or working'},
            {'time': f"{DAY}T09:40:00", 'event': 'refused', 'ticker': 'LOSR', 'reason': 'daily direction is bearish'},
            {'time': f"{DAY}T09:40:00", 'event': 'refused', 'ticker': 'FLAT', 'reason': 'entry state Missed'},
            # a won trade (T1) and a lost one (stop)
            placed(f"{DAY}T09:35:00", 'GOOD', 'b1', 'BUY', 100, 5.0), filled(f"{DAY}T09:35:30", 'GOOD', 'b1', 100, 5.0),
            placed(f"{DAY}T09:36:00", 'GOOD', 'x1t', 'SELL', 100, 5.5, 'exit'),
            filled(f"{DAY}T10:00:00", 'GOOD', 'x1t', 100, 5.5),
            placed(f"{DAY}T09:37:00", 'BADD', 'b1', 'BUY', 50, 8.0), filled(f"{DAY}T09:37:30", 'BADD', 'b1', 50, 8.0),
            placed(f"{DAY}T09:38:00", 'BADD', 'x1s', 'SELL', 50, 7.6, 'exit'),
            filled(f"{DAY}T09:50:00", 'BADD', 'x1s', 50, 7.6),
        ])
        write_ledger(self.data / 'cores/dev1/trading/webull/virtual' / f"{DAY}.jsonl", [
            {'time': f"{DAY}T09:40:00", 'event': 'refused', 'ticker': 'WINR', 'reason': 'news_only: no explode / up_lot news'},
            # a runner HOD break (Model runner_hod on its entry lines): its own model in the journal
            {'time': f"{DAY}T10:00:00", 'event': 'entry_levels', 'ticker': 'HODX', 'model': 'runner_hod',
             'levels': {'Buy_Start': 2.0, 'Stop_Exit': 1.8, 'Sell_Target_1': 2.2, 'Model': 'runner_hod'}},
            placed(f"{DAY}T10:00:05", 'HODX', 'b1', 'BUY', 500, 2.0), filled(f"{DAY}T10:00:10", 'HODX', 'b1', 500, 2.0),
            placed(f"{DAY}T10:01:00", 'HODX', 'x1t', 'SELL', 500, 2.2, 'exit'),
            filled(f"{DAY}T10:20:00", 'HODX', 'x1t', 500, 2.2),
            {'time': f"{DAY}T11:00:00", 'event': 'entry_mode', 'ticker': 'HOLD', 'mode': 'full', 'model': 'runner_hod'},
            placed(f"{DAY}T11:00:05", 'HOLD', 'b1', 'BUY', 100, 3.0), filled(f"{DAY}T11:00:10", 'HOLD', 'b1', 100, 3.0),
        ])
        (self.data / 'cores/dev1/core.json').write_text(json.dumps({'run_mode': 'virtual'}))
        (self.data / 'cores/registry.json').write_text(json.dumps({'production': 'public',
                                                                   'cores': {'public': {}, 'dev1': {}}}))
        val = self.data / 'screeners/sip/validation'
        val.mkdir(parents=True)
        val.joinpath('sip_session_scores.json').write_text(json.dumps({'days': {DAY: {'sessions': {'regular': {
            'label': 'Day', 'trades': [
                {'Rank': 1, 'Ticker': 'GOOD', 'Outcome': 'Win', 'Why': 'hit T1', 'Entered': True, 'Net_Pct': 0.1},
                {'Rank': 2, 'Ticker': 'WINR', 'Outcome': 'Win', 'Why': 'hit T1', 'Entered': True, 'Net_Pct': 0.05,
                 'Net_Dollars': 500.0},
                {'Rank': 3, 'Ticker': 'NONE', 'Outcome': 'No entry', 'Why': 'Price never dipped', 'Entered': False}]}}}}}))

    def tearDown(self):
        self.tmp.cleanup()

    def run_journal(self):
        return journal.run(DAY, DAY, self.data, self.out, fetch=fake_fetch, log=lambda *_: None, today='2026-11-02')

    def test_rules(self):
        self.assertEqual(journal.rule_of('daily direction is bearish'), 'direction')
        self.assertEqual(journal.rule_of('2 positions already open or working; exposure would pass $9,000'), 'positions')
        self.assertEqual(journal.rule_of('exposure would pass $9,000; cost $500 over the settled cash available today $1'),
                         'cash')
        self.assertEqual(journal.rule_of('news_only_sessions (pre): no fresh explode / up_lot news in 6 h'), 'news_only')
        self.assertEqual(journal.rule_of('something new'), 'other')

    def test_accounts(self):
        accts = [a for a, _p in journal.ledgers(self.data, DAY)]
        self.assertEqual(accts, ['paper', 'core:dev1'])

    def test_refusals_and_follow_up(self):
        card = self.run_journal()
        refs = json.loads((self.out / 'refusals' / f"{DAY}.json").read_text())['refusals']
        by = {(r['account'], r['ticker']): r for r in refs}
        self.assertEqual(len(refs), 4)                      # WINR's second refusal folds into the first
        self.assertEqual(by[('paper', 'WINR')]['times'], 2)
        w = by[('paper', 'WINR')]['follow']
        self.assertEqual((w['result'], w['verdict'], w['levels_from']), ('win', 'cost', 'trader'))
        self.assertAlmostEqual(w['target_pct'], 5.0)        # Sell_Target_1 10.5 over 10
        self.assertEqual(by[('core:dev1', 'WINR')]['follow']['levels_from'], 'default')
        self.assertEqual(by[('paper', 'LOSR')]['follow']['verdict'], 'saved')
        self.assertEqual(by[('paper', 'FLAT')]['follow']['verdict'], 'flat')
        rules = {r['rule']: r for r in card['rules']}
        self.assertEqual((rules['positions']['cost'], rules['direction']['saved'], rules['missed']['flat']), (1, 1, 1))
        self.assertEqual(rules['positions']['biggest_misses'][0]['ticker'], 'WINR')
        self.assertTrue(rules['positions']['capacity'])

    def test_missed_picks(self):
        self.run_journal()
        picks = json.loads((self.out / 'missed' / f"{DAY}.json").read_text())['picks']
        self.assertEqual([p['ticker'] for p in picks], ['WINR', 'NONE'])   # GOOD was entered
        self.assertEqual(picks[0]['refused_by'], ['core:dev1', 'paper'])
        self.assertEqual({r['verdict'] for r in picks[0]['reasons']}, {'cost'})
        self.assertEqual(picks[1]['reasons'], [])

    def test_finished_day_kept(self):
        self.run_journal()
        calls = []
        journal.run(DAY, DAY, self.data, self.out, fetch=lambda *a, **k: calls.append(a) or {}, log=lambda *_: None,
                    today='2026-11-02')
        self.assertEqual(calls, [])                         # read back, not fetched again

    def test_publish_to_db_and_read_fallback(self):
        """install 2026-11-02n: the results are published to db/journal (one file at a time, atomic); readers use
        db/journal, else the var copy; a finished day missing from var (a new node) is read back from db/."""
        db = self.data / 'db' / 'journal'
        env = {'OSA_DATA': str(self.data), 'OSAvar': str(self.out.parent.parent)}
        self.assertEqual(journal.journal_dir(env), self.out)                # DEV's var ($OSA_DEV_DATA)
        self.assertEqual(journal.read_dir(env), db)                        # neither yet: a fresh install's db/
        self.out.mkdir(parents=True)
        self.assertEqual(journal.read_dir(env), self.out)                  # nothing published: the var copy
        logs = []
        journal.run(DAY, DAY, self.data, self.out, fetch=fake_fetch, log=logs.append, today='2026-11-02',
                    publish_to=db)
        self.assertEqual(journal.read_dir(env), db)
        for rel in ('scorecard.json', f"refusals/{DAY}.json", f"missed/{DAY}.json"):
            self.assertEqual((db / rel).read_bytes(), (self.out / rel).read_bytes(), rel)
        self.assertFalse((db / 'bars').exists())                            # the bar cache stays in var
        self.assertFalse([p for p in db.rglob('*') if '.tmp' in p.name])
        self.assertTrue(any('published 3 file(s)' in m for m in logs), logs)
        self.assertEqual(journal.publish(self.out, db), 0)                  # unchanged: nothing again
        (self.out / 'refusals' / f"{DAY}.json").unlink()                    # a node without the var copy
        calls = []
        journal.run(DAY, DAY, self.data, self.out, fetch=lambda *a, **k: calls.append(a) or {}, log=lambda *_: None,
                    today='2026-11-02', publish_to=db)
        self.assertEqual(calls, [])                                         # read back from db/, not scored again
        self.assertEqual(journal.db_journal_dir({'OSA_DATA': '/x'}), Path('/x/db/journal'))
        self.assertEqual(journal.db_journal_dir({'OSA_DATA': '/x', 'OSAdb': '/y'}), Path('/y/journal'))

    def test_a_loser_without_bars_is_not_reviewed(self):
        """12/04/2026: fake_fetch has no bars of the lost trade (BADD): the loss review leaves it out with one line
        (it crashed before: 'loss review ... failed (TypeError ...)') and the scorecard says so."""
        logs = []
        card = journal.run(DAY, DAY, self.data, self.out, fetch=fake_fetch, log=logs.append, today='2026-11-02')
        self.assertFalse([m for m in logs if 'failed' in m], logs)
        self.assertNotIn('error', card['losses'])
        self.assertEqual(card['losses']['losses'], 0)
        self.assertEqual(card['losses']['not_reviewed'], [f"no bars for BADD on {DAY}: not reviewed (paper, $-20.00)"])
        self.assertIn(f"no bars for BADD on {DAY}: not reviewed", (journal.losses_dir() / f"{DAY}.md").read_text())

    def test_no_publish_when_out_given(self):
        self.run_journal()
        self.assertFalse((self.data / 'db').exists())                       # tests and --out runs stay local
        self.assertTrue((self.out / 'bars' / '2026-10-27.json').exists())   # the loss review's bars: the journal's


def dev_fetch(symbols, start, end, timeout=8):
    """fake_fetch and the lost trade's (BADD) minute bars: the loss review needs bars of the loser."""
    got = fake_fetch(symbols, start, end, timeout)
    if 'BADD' in symbols:
        got['BADD'] = [bar('2026-10-30T13:37:00Z', 8.0, 8.0, 8.0, 8.0), bar('2026-10-30T13:50:00Z', 8.0, 8.0, 7.6, 7.6)]
    return got


class JournalDevRootTest(unittest.TestCase):
    """12/04/2026: the scorer's working copy, bar cache and wrapper lock / logs are DEV's ($OSA_DEV_DATA/var/
    osa_monitor/journal, $OSA_DEV_DATA/logs), never the main root's var / logs (production's); production's
    db/journal is only read (no publish unless DEV has its standalone copy); a write outside $OSA_DEV_DATA is refused.
    The loss review the scorer runs writes DEV's $OSA_DEV_DATA/journal/losses, never the main root's journal/losses
    (production's osa_ingest follows it). A snapshot of the main root (paths, mtimes, bytes) is the same after."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.main, self.dev = Path(self.tmp.name) / 'main', Path(self.tmp.name) / 'dev'
        env = {'OSA_DATA': str(self.main), 'OSAdata': str(self.main), 'OSAvar': str(self.main / 'var'),
               'OSAlogs': str(self.main / 'logs'), 'OSA_DEV_DATA': str(self.dev), 'HOME': self.tmp.name}
        patch = mock.patch.dict(os.environ, env)
        patch.start()
        self.addCleanup(patch.stop)
        for k in ('OSAdb', 'OSA_CORE_MAIN_DATA', 'OSA_FLAGS_DIR'):
            os.environ.pop(k, None)
        write_ledger(self.main / 'trading/webull/paper' / f"{DAY}.jsonl", [
            {'time': f"{DAY}T09:40:00", 'event': 'refused', 'ticker': 'WINR', 'reason': 'daily direction is bearish'},
            {'time': f"{DAY}T09:40:00", 'event': 'refused', 'ticker': 'LOSR', 'reason': 'entry state Missed'},
            # a lost trade (stop): the loss review writes its record
            placed(f"{DAY}T09:37:00", 'BADD', 'b1', 'BUY', 50, 8.0), filled(f"{DAY}T09:37:30", 'BADD', 'b1', 50, 8.0),
            placed(f"{DAY}T09:38:00", 'BADD', 'x1s', 'SELL', 50, 7.6, 'exit'),
            filled(f"{DAY}T09:50:00", 'BADD', 'x1s', 50, 7.6)])
        (self.main / 'db' / 'journal' / 'refusals').mkdir(parents=True)       # production's published copy
        (self.main / 'db' / 'journal' / 'scorecard.json').write_text('{"production": true}')
        (self.main / 'var' / 'osa_monitor' / 'journal').mkdir(parents=True)  # production's working copy

    def tearDown(self):
        self.tmp.cleanup()

    def snapshot(self):
        """Every path of the main root, its journal/ folder too (12/04/2026: the loss review writes DEV's
        $OSA_DEV_DATA/journal/losses, never the main root's journal/losses)."""
        return {str(q.relative_to(self.main)): (q.is_dir(), q.stat().st_mtime_ns, None if q.is_dir() else q.read_bytes())
                for q in sorted(self.main.rglob('*'))}

    def test_writes_only_devs_root(self):
        before = self.snapshot()
        logs = []
        card = journal.run(DAY, DAY, fetch=dev_fetch, log=logs.append, today='2026-11-02')
        out = self.dev / 'var' / 'osa_monitor' / 'journal'
        self.assertEqual(journal.journal_dir(), out)
        self.assertEqual(len(json.loads((out / 'refusals' / f"{DAY}.json").read_text())['refusals']), 2)
        self.assertTrue((out / 'scorecard.json').is_file())
        self.assertTrue((out / 'bars' / f"{DAY}.json").is_file())          # the bar cache: DEV's
        self.assertIn('rules', card)
        self.assertTrue(any("not published: db/journal is production's" in m for m in logs), logs)
        self.assertEqual(journal.read_dir(), self.main / 'db' / 'journal')  # production's published copy: read
        losses = self.dev / 'journal' / 'losses'                            # the loss review: DEV's
        self.assertEqual(journal.losses_dir(), losses)
        self.assertEqual(card['losses']['losses'], 1, card['losses'])
        self.assertEqual([json.loads(x)['ticker'] for x in (losses / f"{DAY}.jsonl").read_text().splitlines()],
                         ['BADD'])
        self.assertTrue((losses / f"{DAY}.md").is_file())
        self.assertFalse((self.main / 'journal').exists())                  # production's journal/losses: untouched
        self.assertEqual(self.snapshot(), before)                           # nothing new or changed in the main root

    def test_loss_review_readers_read_devs_folder(self):
        """journal_view (the Journal window) and journal_export read DEV's reviews; a review left in the main root's
        journal/losses (production's) is not read."""
        from osa_sip import journal_export, journal_view
        journal.run(DAY, DAY, fetch=dev_fetch, log=lambda *_: None, today='2026-11-02')
        prod = self.main / 'journal' / 'losses'
        prod.mkdir(parents=True)
        (prod / f"{DAY}.jsonl").write_text(json.dumps({'id': 'prod1', 'account': 'paper', 'ticker': 'PROD'}) + '\n')
        self.assertEqual([k[1] for k in journal_view.losses(self.main, DAY)], ['BADD'])
        self.assertEqual([r['ticker'] for r in journal_export.loss_reviews(self.main, DAY)], ['BADD'])

    def test_loss_review_write_outside_dev_refused(self):
        """Every write of the loss review is checked: a folder outside $OSA_DEV_DATA is one error, nothing written."""
        from osa_sip import loss_review
        before = self.snapshot()
        with mock.patch.object(journal, 'losses_dir', lambda data=None, env=None: self.main / 'journal' / 'losses'):
            with self.assertRaises(journal._devdb().DevWriteRefused):
                loss_review.review(self.main, DAY, fetch=dev_fetch, log=lambda *_: None,
                                   cache=self.dev / 'var' / 'bars')
            err = io.StringIO()
            with redirect_stderr(err):
                self.assertEqual(loss_review.main(['--day', DAY, '--data', str(self.main)]), 1)
        self.assertEqual(err.getvalue().count('ERROR - '), 1, err.getvalue())
        self.assertIn('$OSA_DEV_DATA', err.getvalue())
        self.assertFalse((self.main / 'journal').exists())
        self.assertEqual(self.snapshot(), before)

    def test_notes_exports_packets_write_only_devs_root(self):
        """12/04/2026: the Journal window's notes (journal_view.save_note), the Word export and the trade packets
        (journal.py export / packet, the Journal's Export and Export for Claude) write DEV's $OSA_DEV_DATA/journal/
        {notes,exports,packets}, never the main root's journal/ (production's). The owner's older notes in the main
        root's journal/notes are read (read only) until DEV's file of that day exists; the readers read DEV's."""
        import zipfile
        from osa_sip import journal_export, journal_view
        old = self.main / 'journal' / 'notes' / f"{DAY}.json"               # the owner's note from before
        old.parent.mkdir(parents=True)
        old.write_text(json.dumps({'paper|BADD|old': {'text': 'old note', 'saved': '2026-10-30T20:00:00'}}))
        journal.run(DAY, DAY, fetch=dev_fetch, log=lambda *_: None, today='2026-11-02')
        before = self.snapshot()
        self.assertEqual(journal_view.load_notes(self.main, DAY)['paper|BADD|old']['text'], 'old note')
        p = journal_view.save_note(self.main, DAY, 'paper|BADD|new', 'chased the top')
        self.assertEqual(p, self.dev / 'journal' / 'notes' / f"{DAY}.json")
        self.assertEqual({k: v['text'] for k, v in journal_view.load_notes(self.main, DAY).items()},
                         {'paper|BADD|old': 'old note', 'paper|BADD|new': 'chased the top'})
        journal_view.save_note(self.main, DAY, 'paper|BADD|old', '')     # removed in DEV's copy, the main's kept
        self.assertEqual(list(journal_view.load_notes(self.main, DAY)), ['paper|BADD|new'])
        out = io.StringIO()
        with redirect_stdout(out), mock.patch.object(journal_export, '_bars', lambda *a, **k: []), \
                mock.patch.object(journal_export, '_git_commit_at', lambda when: ''):
            self.assertEqual(journal.main(['export', '--day', DAY, '--data', str(self.main)]), 0)
            self.assertEqual(journal.main(['packet', '--day', DAY, '--data', str(self.main)]), 0)
        outputs = [ln[7:] for ln in out.getvalue().splitlines() if ln.startswith('OUTPUT ')]
        docx = self.dev / 'journal' / 'exports' / f"journal_{DAY}_all.docx"
        self.assertEqual(outputs, [str(docx.resolve()), str((self.dev / 'journal' / 'packets' / DAY).resolve())])
        with zipfile.ZipFile(docx) as z:
            text = z.read('word/document.xml').decode()
        self.assertIn('chased the top', text)                               # the Notes section: DEV's notes
        self.assertIn('BADD', text)
        pkts = sorted(q.name for q in (self.dev / 'journal' / 'packets' / DAY).iterdir())
        self.assertEqual(pkts, ['public_BADD_0937.json', 'public_BADD_0937.md'])
        self.assertEqual(json.loads((self.dev / 'journal' / 'packets' / DAY / pkts[0]).read_text())['ticker'], 'BADD')
        self.assertEqual(self.snapshot(), before)                           # the main root's journal/ untouched

    def test_notes_exports_packets_outside_dev_refused(self):
        """A notes / export / packet folder outside $OSA_DEV_DATA: one error (the CLIs: one ERROR line, exit 1),
        nothing written."""
        from osa_sip import journal_export, journal_view
        before = self.snapshot()
        with mock.patch.object(journal, 'notes_dir', lambda env=None: self.main / 'journal' / 'notes'):
            with self.assertRaises(journal._devdb().DevWriteRefused):
                journal_view.save_note(self.main, DAY, 'paper|BADD|x', 'a note')
        with self.assertRaises(journal._devdb().DevWriteRefused):
            journal_export.export_docx(self.main, DAY, 'all', self.main / 'journal' / 'exports')
        with self.assertRaises(journal._devdb().DevWriteRefused):
            journal_export.packets(self.main, DAY, 'all', self.main / 'journal' / 'packets', fetch=lambda *a: [])
        for what, folder in (('export', 'exports'), ('packet', 'packets')):
            err, out = io.StringIO(), io.StringIO()
            with redirect_stderr(err), redirect_stdout(out):            # --out outside DEV
                self.assertEqual(journal.main([what, '--day', DAY, '--data', str(self.main),
                                               '--out', str(self.main / 'journal' / folder)]), 1)
            self.assertEqual(err.getvalue().count('ERROR - '), 1, err.getvalue())
            self.assertIn('$OSA_DEV_DATA', err.getvalue())
            self.assertEqual(out.getvalue(), '')
            with mock.patch.object(journal, f"{folder}_dir", lambda env=None, f=folder: self.main / 'journal' / f), \
                    redirect_stderr(io.StringIO()) as err2:              # the default folder outside DEV
                self.assertEqual(journal.main([what, '--day', DAY, '--data', str(self.main)]), 1)
            self.assertEqual(err2.getvalue().count('ERROR - '), 1, err2.getvalue())
        self.assertFalse((self.main / 'journal').exists())
        self.assertFalse((self.dev / 'journal').exists())
        self.assertEqual(self.snapshot(), before)

    def test_standalone_copy_is_published(self):
        flags = self.main / 'flags'
        flags.mkdir()
        (flags / 'dev_databases').write_text('standalone journal\n')
        with mock.patch.dict(os.environ, {'OSA_DATA_UPDATER': 'osa_public'}):
            dest = journal.dev_publish_dir()
            self.assertEqual(dest, self.dev / 'db' / 'journal')
            before = self.snapshot()
            logs = []
            journal.run(DAY, DAY, fetch=fake_fetch, log=logs.append, today='2026-11-02')
        self.assertTrue((dest / 'scorecard.json').is_file())
        self.assertTrue(any('published 3 file(s)' in m for m in logs), logs)
        self.assertEqual(self.snapshot(), before)

    def test_refused_outside_dev(self):
        DevWriteRefused = journal._devdb().DevWriteRefused
        with self.assertRaises(DevWriteRefused):
            journal.run(DAY, DAY, self.main, self.main / 'var' / 'osa_monitor' / 'journal', fetch=fake_fetch,
                        log=lambda *_: None, today='2026-11-02')
        with self.assertRaises(DevWriteRefused):
            journal.publish(self.dev, self.main / 'db' / 'journal')
        self.assertEqual(journal.main(['--from', DAY, '--to', DAY, '--out', str(self.main / 'x')]), 1)
        self.assertFalse((self.main / 'x').exists())

    def test_wrapper_lock_and_log_in_dev(self):
        """automate/osa_sip_journal.sh: its lock and log in DEV's root (a refused data gate still exits 0 first)."""
        repo = HERE.parents[2]
        flags = self.main / 'flags' / 'writers'
        flags.mkdir(parents=True)
        (flags / 'journal').write_text('osa_public\n')
        fake = Path(self.tmp.name) / 'py'
        fake.write_text('#!/bin/bash\necho "scorer $*"\n')
        fake.chmod(0o755)
        env = dict(os.environ, OSA_PYTHON=str(fake), OSA_DATA_UPDATER='osa_public', OSA_PROC_ASK='off')
        for k in ('OSA_PUBLIC_REPO', 'OSA_PYTHON_HOME', 'OSA_BASH_HOME', 'OSAetc', 'OSAproc'):
            env.pop(k, None)
        subprocess.run(['bash', '-c', 'source "$1" > /dev/null', '-', str(repo / 'bash/env/set_vars.sh')], env=env,
                       check=True)              # the main root's folders, as on a node
        before = {k: v for k, v in self.snapshot().items() if not k.startswith('flags')}   # the gate's own log
        r = subprocess.run([str(repo / 'automate' / 'osa_sip_journal.sh'), '--from', DAY], env=env,
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('osa_sip_journal.py --from', r.stdout)
        self.assertTrue((self.dev / 'var' / 'osa_sip_journal.lock').exists())
        self.assertTrue(list((self.dev / 'logs').glob('osa_sip_journal_*.log')))
        after = {k: v for k, v in self.snapshot().items() if not k.startswith('flags')}
        self.assertEqual(after, before)

class RefusalScoringTest(unittest.TestCase):
    """P5 (11/05 LABT): a refusal is scored with the list row's own levels, else a 5 minute ATR range, else +5 / -3 %;
    the old bracket stays as default_bracket and a trailing alternative (2 5m closes under EMA9) is added."""

    # 09:40 ET refusal (13:40Z): a runner that dips 5 % then runs 30 %
    RUN = [bar('2026-10-30T13:20:00Z', 0.8, 0.85, 0.78, 0.84), bar('2026-10-30T13:25:00Z', 0.84, 0.9, 0.82, 0.88),
           bar('2026-10-30T13:30:00Z', 0.88, 0.95, 0.86, 0.93), bar('2026-10-30T13:35:00Z', 0.93, 1.0, 0.92, 1.0),
           bar('2026-10-30T13:41:00Z', 1.0, 1.01, 0.95, 0.97), bar('2026-10-30T13:50:00Z', 0.97, 1.3, 0.97, 1.28),
           bar('2026-10-30T14:30:00Z', 1.28, 1.29, 1.2, 1.25)]

    def rec(self, **kw):
        return {'day': DAY, 'time': f"{DAY}T09:40:00", 'levels': {}, **kw}

    def test_list_levels(self):
        f = journal.follow_up(self.rec(list_levels={'Stop_Exit': 0.8, 'Sell_Target_1': 1.2}), self.RUN)
        self.assertEqual((f['levels_from'], f['result'], f['verdict']), ('list', 'win', 'cost'))
        self.assertEqual((f['target_pct'], f['stop_pct']), (20.0, 20.0))
        self.assertEqual(f['default_bracket']['result'], 'loss')          # the old -3 %: "saved"
        self.assertEqual(f['default_bracket']['verdict'], 'saved')
        self.assertEqual(f['trail']['why'], 'last bar')
        self.assertAlmostEqual(f['trail']['exit_pct'], 25.0)

    def test_target_under_the_price_uses_target_2(self):
        f = journal.follow_up(self.rec(list_levels={'Stop_Exit': 0.8, 'Sell_Target_1': 0.95, 'Sell_Target_2': 1.1}),
                              self.RUN)
        self.assertAlmostEqual(f['target_pct'], 10.0)

    def test_atr_range(self):
        f = journal.follow_up(self.rec(), self.RUN)
        self.assertEqual(f['levels_from'], 'atr')
        self.assertGreater(f['stop_pct'], 5.0)              # the 5m ATR is ~7 %: the stop past the 5 % dip
        self.assertEqual(f['verdict'], 'cost')

    def test_default_without_history(self):
        f = journal.follow_up(self.rec(), self.RUN[3:])
        self.assertEqual((f['levels_from'], f['target_pct'], f['stop_pct']), ('default', 5.0, 3.0))

    def test_list_levels_from_the_archive(self):
        with tempfile.TemporaryDirectory() as d:
            arch = Path(d) / 'screeners/sip/reports/archive'
            arch.mkdir(parents=True)
            (arch / 'sip_daytrade_top10_20261030_093000.csv').write_text(
                'DT_Rank,Ticker,Stop_Exit,Sell_Target_1,Sell_Target_2,ATR_14,Close\n1,RUNR,0.8,1.2,1.3,0.1,1.0\n')
            (arch / 'sip_daytrade_top10_20261030_100000.csv').write_text(
                'DT_Rank,Ticker,Stop_Exit,Sell_Target_1,Sell_Target_2,ATR_14,Close\n1,RUNR,0.9,1.4,1.5,0.1,1.2\n')
            write_ledger(Path(d) / 'trading/webull/paper' / f"{DAY}.jsonl", [
                {'time': f"{DAY}T09:40:00", 'event': 'refused', 'ticker': 'RUNR', 'reason': 'step2 score 40 < 50'}])
            refs = journal.refusals(Path(d), DAY)
            self.assertEqual(refs[0]['list_levels']['Stop_Exit'], 0.8)      # the list written before 09:40
            self.assertEqual(refs[0]['list_levels']['list'], 'sip_daytrade_top10_20261030_093000.csv')


if __name__ == '__main__':
    unittest.main()
