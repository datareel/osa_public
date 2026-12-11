# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The journal's Word export and trade packets (osa_sip/journal_export.py): python3 -m unittest tests.test_journal_export
"""
import io
import json
import re
import sys
import zipfile
from contextlib import redirect_stdout
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

from osa_sip import journal, journal_export as JE  # noqa: E402
from test_loss_review import DAY, LossReviewTest  # noqa: E402


class ExportTest(LossReviewTest):
    def run_cli(self, *args):
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = journal.main(list(args) + ['--data', str(self.data)])
        return rc, buf.getvalue().strip().splitlines()

    def test_word_export_sections_and_output_line(self):
        self.review()                                       # the loss review lines (journal/losses/<day>.jsonl)
        out = Path(self.tmp.name) / 'exports'
        rc, lines = self.run_cli('export', '--day', DAY, '--core', 'public', '--out', str(out))
        self.assertEqual(rc, 0)
        self.assertTrue(lines[-1].startswith('OUTPUT ') and lines[-1].endswith(f'journal_{DAY}_public.docx'))
        xml = zipfile.ZipFile(lines[-1][7:]).read('word/document.xml').decode()
        heads = re.findall(r'Heading\d"/></w:pPr><w:r><w:t xml:space="preserve">([^<]*)', xml)
        for h in ('Summary', 'Round trips', 'Fills', 'Loss reviews'):
            self.assertIn(h, heads)
        self.assertTrue(any(h.startswith('LOSE (paper') for h in heads))
        self.assertIn('C00000', xml)                        # the loser in red
        self.assertIn('w:orient="landscape"', xml)
        rc, lines = self.run_cli('export', '--day', '2026-11-01', '--out', str(out))
        self.assertEqual(rc, 2)                             # no trades that day: no file
        self.assertEqual(self.run_cli('export', '--day', DAY, '--core', 'production', '--out', str(out))[0], 0)
        self.assertEqual(self.run_cli('export', '--day', DAY, '--core', 'nosuchcore', '--out', str(out))[0], 2)

    def test_packets_schema(self):
        self.review()
        out = Path(self.tmp.name) / 'packets'
        got = JE.packets(self.data, DAY, 'all', out, losses_only=True, fetch=lambda s, a, b: [])
        self.assertEqual([p.name for p in got], ['public_LOSE_1001.json'])
        p = json.loads(got[0].read_text())
        for k in ('schema_version', 'id', 'account', 'core', 'entry_type', 'ticker', 'fills', 'events', 'plan',
                  'settings', 'git_commit', 'bars_1m', 'review', 'likely_cause', 'notes', 'internal'):
            self.assertIn(k, p)
        self.assertEqual((p['schema_version'], p['entry_type'], p['settings']['source']), (1, 'plan_limit', 'current'))
        self.assertTrue(got[0].with_suffix('.md').read_text().startswith('# LOSE paper'))
        self.assertIn('Suggested prompt', got[0].with_suffix('.md').read_text())
        self.assertEqual(len(JE.packets(self.data, DAY, 'all', out, fetch=lambda s, a, b: [])), 2)   # winners too

    def test_packet_for_a_journal_app_row_key(self):
        """11/02 personal "export for claude not working": the OSA Journal's Export for Claude on a selected row passes the
        row key (journal_view.trip_key: 'account|TICKER|entry time'); the packet id is 'core_TICKER_HHMM'. Both
        select the round trip."""
        out = Path(self.tmp.name) / 'packets'
        got = JE.packets(self.data, DAY, 'all', out, trade_id=f"paper|LOSE|{DAY}T10:01:00", fetch=lambda s, a, b: [])
        self.assertEqual([p.name for p in got], ['public_LOSE_1001.json'])
        self.assertEqual(JE.packets(self.data, DAY, 'all', out, trade_id=f"paper|LOSE|{DAY}T10:05:00",
                                    fetch=lambda s, a, b: []), [])                     # another entry minute
        self.assertEqual([p.name for p in JE.packets(self.data, DAY, 'all', out, trade_id='public_LOSE_1001',
                                                     fetch=lambda s, a, b: [])], ['public_LOSE_1001.json'])
        rc, lines = self.run_cli('packet', '--day', DAY, '--trade', f"paper|LOSE|{DAY}T10:01:00", '--out', str(out))
        self.assertEqual(rc, 0)
        self.assertTrue(lines[-1].startswith('OUTPUT '))
