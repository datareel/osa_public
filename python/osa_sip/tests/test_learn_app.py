# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
OSA News Learning (osa_sip/learn_app.py, osa_learn_app.py): python3 -m unittest tests.test_learn_app
The window tests need an X display (DISPLAY, e.g. a headless mutter); they are skipped without one. With
OSA_PROD_CPP_BIN set to production's cpp/bin, the --dump is compared with the C++ osa_learn --dump (after its first
line, which names the source read).
"""
import contextlib
import io
import json
import os
import random
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from osa_sip import learn_app as L  # noqa: E402


def write_jsonl(path: Path, records) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, 'a') as handle:
        for r in records:
            handle.write((r if isinstance(r, str) else json.dumps(r)) + '\n')


def gui_start_fixture(learn: Path) -> None:
    """cpp/osamon/test_gui_start.sh's learn fixture: the same key on two days (both kept), and a miss."""
    for d in ('2026-09-08', '2026-10-06'):
        write_jsonl(learn / 'runners' / f'{d}.jsonl', [{'type': 'runner', 'key': 'runner:MOBX:regular', 'day': d,
                                                        'symbol': 'MOBX', 'session': 'regular', 'caught': False}])
    write_jsonl(learn / 'runners/2026-10-06.jsonl', [{'type': 'miss', 'key': 'miss:MOBX:regular', 'day': '2026-10-06',
                                                      'symbol': 'MOBX', 'session': 'regular', 'reason': 'late'}])


DAY = '2026-11-20'


def rich_fixture(learn: Path) -> None:
    recs = [
        {'type': 'runner', 'key': 'runner:BBB:regular', 'day': DAY, 'symbol': 'BBB', 'session': 'regular',
         'label': 'regular_runner', 'peak_pct': 50.2, 'extreme_pct': 51.6, 'first5': f'{DAY}T14:35:00Z',
         'first5_et': '09:35', 'first10_et': '09:51', 'peak_et': '15:55', 'caught': True, 'caught_by': 'sip_top10',
         'lead_min': 12.0, 'm15_news_rating': 'up_lot', 'ledger_status': 'traded', 'dollars': 203990000.0,
         'price_bucket': '1-5'},
        {'type': 'runner', 'key': 'runner:AAA:pre', 'day': DAY, 'symbol': 'AAA', 'session': 'pre',
         'label': 'pre_runner', 'peak_pct': 34.4, 'extreme_pct': 35.0, 'first5': f'{DAY}T09:00:00Z',
         'first5_et': '04:00', 'caught': False, 'dollars': 4200000, 'price_bucket': '<1'},
        {'type': 'runner', 'key': 'runner:AAA:pre', 'day': DAY, 'symbol': 'AAA', 'session': 'pre',
         'label': 'a later copy: not kept'},
        {'type': 'dump', 'key': 'dump:CCC:pre', 'day': DAY, 'symbol': 'CCC', 'session': 'pre', 'label': 'pre_dump',
         'peak_pct': -21.7, 'first5': f'{DAY}T09:05:00Z', 'dollars': 71020000},
        {'type': 'miss', 'key': 'miss:AAA:pre', 'day': DAY, 'symbol': 'AAA', 'session': 'pre', 'reason': 'no_news',
         'stage': 'news', 'peak_pct': 34.4, 'detail': 'no item before the move', 'first5': f'{DAY}T09:00:00Z'},
        {'type': 'false_alarm', 'key': 'fa:DDD', 'day': DAY, 'symbol': 'DDD', 'session': 'regular',
         'rating': 'up_lot', 'rule': 'fda_approval', 'source': 'benzinga', 'max_up_close': 1.2,
         'title': 'DDD gets a nod', 'time': f'{DAY}T15:00:00Z'},
        {'type': 'check', 'key': 'chk:1', 'day': DAY, 'source': 'alpaca_sip', 'ran': True, 'va5': 7.5, 'lag_sec': 40,
         'shadow_va5': 3.0, 'shadow_lag_sec': 90, 'time': f'{DAY}T14:00:00Z'},
        {'type': 'check', 'key': 'chk:2', 'day': DAY, 'source': 'alpaca_sip', 'ran': False, 'va5': 6.0, 'lag_sec': 20,
         'provisional': True, 'time': f'{DAY}T14:01:00Z'},
        {'type': 'surge', 'key': 'surge:1', 'day': DAY, 'symbol': 'BBB'},
    ]
    for i in range(6):
        recs.append({'type': 'news', 'key': f'news:{i}', 'day': DAY, 'symbol': 'BBB' if i < 3 else f'N{i}',
                     'rating': 'up_lot', 'rule': 'fda_approval', 'runner': 1 if i < 2 else 0,
                     'path_up_60': 10.0 * i if i < 4 else None, 'source': 'benzinga', 'publisher': 'Benzinga',
                     'published': f'{DAY}T13:{i:02d}:00Z'})
    recs.append({'type': 'news', 'key': 'news:x', 'day': DAY, 'symbol': 'EEE', 'rating': 'none', 'rule': '',
                 'source': 'yahoo', 'publisher': 'Reuters', 'published': f'{DAY}T12:00:00Z'})
    recs.append('not json')
    write_jsonl(learn / 'runners' / f'{DAY}.jsonl', recs)
    write_jsonl(learn / 'runners/2026-11-19.jsonl', [{'type': 'runner', 'key': 'runner:OLD:post', 'day': '2026-11-19',
                                                      'symbol': 'OLD', 'session': 'post', 'caught': True,
                                                      'lead_min': 2.0}])
    write_jsonl(learn / 'runners/2026-09-01.jsonl', [{'type': 'runner', 'key': 'runner:FAR:pre', 'day': '2026-09-01',
                                                      'symbol': 'FAR'}])      # out of the 30 days
    (learn / 'phrases').mkdir(parents=True, exist_ok=True)
    (learn / 'phrases/ranked.json').write_text(json.dumps({
        'top_up': [{'phrase': 'fda approval', 'n': 40, 'symbols': 31, 'up': 12, 'p_up': 0.3, 'lift_up': 2.456,
                    'mean_move': 8.25, 'mean_lead5_min': 14.0, 'rating_agrees': 0.75,
                    'rules': [['fda_approval', 30], ['phase_3', 4], 'bad']}],
        'top_down': [{'phrase': 'offering', 'n': 20, 'symbols': 18, 'down': 9, 'p_down': 0.45, 'lift_down': 1.9,
                      'mean_move': -6.0}]}).replace('-6.0', 'NaN'))


class FixtureTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.learn = Path(self.tmp.name) / 'learn'

    def tearDown(self):
        self.tmp.cleanup()

    def test_gui_start_fixture(self):
        gui_start_fixture(self.learn)
        text = L.dump(L.state_for(self.learn, 60))
        lines = text.splitlines()
        self.assertTrue(lines[0].startswith(f'osa_learn: JSONL {self.learn} '))
        self.assertTrue(lines[0].endswith('2 days (2026-09-08 .. 2026-10-06), shown: every day'))
        self.assertIn('== Runners (2)', lines)
        self.assertIn('== Misses (1)', lines)
        self.assertIn('2026-09-08\tMOBX\tregular\t\t-\t-\t\t\t\tno\t-\t\t\t$0.00\t', lines)
        self.assertIn('2026-10-06\tMOBX\tregular\tmissed runner\tlate\t\t-\t\t', lines)
        self.assertEqual(L.dump(L.state_for(self.learn, 28)).splitlines()[1], '== Runners (1)')   # 28 days back

    def test_tables(self):
        rich_fixture(self.learn)
        st = L.state_for(self.learn)
        self.assertEqual(st.days, ['2026-11-19', DAY])
        text = L.dump(st)
        runners = text.split('== Runners (4)\n')[1].split('== ')[0].splitlines()[1:]
        # the learning database's by_day order: the day, then the event time (first5 / time / published)
        self.assertEqual([r.split('\t')[1] for r in runners], ['OLD', 'AAA', 'CCC', 'BBB'])
        self.assertIn('2026-11-20\tBBB\tregular\tregular_runner\t+50.2%\t+51.6%\t09:35\t09:51\t15:55\tyes (sip_top10)\t'
                      '12.0\tup_lot\ttraded\t$203.99M\t1-5', runners)
        self.assertIn('2026-11-20\tAAA\tpre\tpre_runner\t+34.4%\t+35.0%\t04:00\t\t\tno\t-\t\t\t$4.20M\t<1', runners)
        self.assertTrue(any(r.startswith('2026-11-20\tCCC\tpre\tpre_dump\t-21.7%') and '\t-\t' in r for r in runners))
        self.assertIn('2026-11-20\tAAA\tpre\tmissed runner\tno_news\tnews\t+34.4%\tno item before the move\t', text)
        self.assertIn('2026-11-20\tDDD\tregular\tfalse alarm\tup_lot / fda_approval\tbenzinga\t+1.2%\tDDD gets a nod\t',
                      text)
        self.assertIn('== Catalysts (2)\n', text)
        self.assertIn('up_lot\tfda_approval\t6\t4\t2\t33.3%\t+15.0%', text)
        self.assertIn('none\t\t1\t1\t0\t0.0%\t-', text)
        self.assertIn('up\tfda approval\t40\t31\t12\t0.300\t2.46\t+8.2%\t14.0\t75%\tfda_approval, phase_3', text)
        self.assertIn('down\toffering\t20\t18\t9\t0.450\t1.90\t-\t-\t-\t', text)        # NaN reads as null
        self.assertIn('primary: alpaca_sip\t2\t1\t1\t2\t1\t100%\t1\t30 s', text)
        self.assertIn('shadow: yahoo\t1\t0\t1\t0\t0\t0%\t0\t90 s', text)
        self.assertIn('news: benzinga / Benzinga\t6\t\t2\t\t\t33%\t\t', text)
        day = L.dump(st, DAY)
        self.assertIn('shown: 2026-11-20', day.splitlines()[0])
        self.assertIn('== Runners (3)', day)

    def test_header_cards(self):
        rich_fixture(self.learn)
        st = L.state_for(self.learn)
        cards = L.header_cards(st, DAY)
        self.assertEqual(cards[0][:2], ('Runners (2026-11-20)', '2'))
        self.assertEqual(cards[0][3], ['1 dumps', '1 volume surges', '7 news items measured'])
        self.assertEqual(cards[1][1], '50%')
        self.assertEqual(cards[1][3], ['1 of 2 runners', 'median lead 12 min before the +5%'])
        self.assertEqual(cards[2][1:], ('1', L.pal.down, ['no_news 1']))
        self.assertEqual(cards[3][3][0], '2 instant checks')
        self.assertEqual(L.header_cards(st, '')[0][0], 'Runners (2 days)')

    def test_empty_and_read_only(self):
        st = L.state_for(self.learn)
        self.assertIn('0 days (- .. -)', L.dump(st))
        rich_fixture(self.learn)
        before = {p: p.stat().st_mtime for p in self.learn.rglob('*') if p.is_file()}
        st = L.state_for(self.learn)
        L.dump(st)
        self.assertFalse(st.load())
        self.assertEqual(before, {p: p.stat().st_mtime for p in self.learn.rglob('*') if p.is_file()})

    def test_main(self):
        import osa_learn_app
        gui_start_fixture(self.learn)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(osa_learn_app.main(['--version']), 0)
        self.assertIn('version', out.getvalue())
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(osa_learn_app.main([f'--learn={self.learn}', '--days=60', '--dump']), 0)
        self.assertIn('== Runners (2)', out.getvalue())
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(osa_learn_app.main(['--data', self.tmp.name, '--days', '60', '--dump']), 0)
        self.assertIn('== Misses (1)', out.getvalue())


class SortTests(unittest.TestCase):
    def test_sorts_and_small_is_stable(self):
        rng = random.Random(7)
        for n in (0, 1, 2, 16, 17, 64, 1000):
            v = [(rng.randrange(5), i) for i in range(n)]
            L.cxx_sort(v, lambda a, b: a[0] > b[0])
            self.assertEqual([x[0] for x in v], sorted((x[0] for x in v), reverse=True))
            self.assertEqual(sorted(i for _x, i in v), list(range(n)))
        v = [(1, 0), (2, 1), (1, 2), (2, 3)]
        L.cxx_sort(v, lambda a, b: a[0] > b[0])
        self.assertEqual(v, [(2, 1), (2, 3), (1, 0), (1, 2)])      # insertion sort (<= 16): stable

    def test_iso_us(self):
        self.assertEqual(L.iso_us('1970-01-02T00:00:01Z'), 86401 * 1000000)
        self.assertEqual(L.iso_us('2026-11-20'), L.iso_us('2026-11-20T00:00:00+05:00'))
        self.assertEqual(L.iso_us('bad'), 0)


@unittest.skipUnless(os.environ.get('OSA_PROD_CPP_BIN') and
                     os.access(os.path.join(os.environ.get('OSA_PROD_CPP_BIN', ''), 'osa_learn'), os.X_OK),
                     'OSA_PROD_CPP_BIN: production cpp/bin with osa_learn')
class CppParityTests(unittest.TestCase):
    def test_dump_equals_the_cpp_dump(self):
        """The C++ window here reads the JSONL in file order (no database in a test var); DEV keeps the database's
        by_day order (day, event time), production's default: the gui start fixture is the same line for line, the
        richer one table for table (each table's lines sorted)."""
        exe = os.path.join(os.environ['OSA_PROD_CPP_BIN'], 'osa_learn')
        with tempfile.TemporaryDirectory() as tmp:
            learn = Path(tmp) / 'learn'
            gui_start_fixture(learn)
            cpp = subprocess.run([exe, f'--learn={learn}', f'--var={tmp}/var', '--days=60', '--dump'],
                                 capture_output=True, text=True, timeout=60).stdout
            self.assertEqual(cpp.splitlines()[1:], L.dump(L.state_for(learn, 60)).splitlines()[1:])
            rich_fixture(learn)
            for days, day in ((60, ''), (30, DAY)):
                cpp = subprocess.run([exe, f'--learn={learn}', f'--var={tmp}/var', f'--days={days}', '--dump']
                                     + ([f'--day={day}'] if day else []), capture_output=True, text=True,
                                     timeout=60).stdout
                ours = L.dump(L.state_for(learn, days), day)
                self.assertEqual(cpp.splitlines()[0].split(', ', 1)[1].split(')', 1)[0],
                                 ours.splitlines()[0].split('), ', 1)[1].split(')', 1)[0])

                def tables(text):
                    return [sorted(t.splitlines()) for t in text.split('\n== ')[1:]]
                self.assertEqual(tables(cpp), tables(ours))


@unittest.skipUnless(os.environ.get('DISPLAY'), 'needs an X display (a headless mutter)')
class WindowTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.learn = Path(self.tmp.name) / 'learn'
        rich_fixture(self.learn)

    def tearDown(self):
        self.tmp.cleanup()

    def test_smoke(self):
        self.assertEqual(L.smoke(self.learn), 0)

    def test_tabs_and_day_picker(self):
        app = L.App(self.learn)
        try:
            app.update()
            self.assertEqual(app.wm_title(), 'OSA News Learning')
            self.assertEqual(app.shown, DAY)                      # opens on the newest day
            self.assertEqual(app.book.tab(0, 'text'), 'Runners (3)')
            self.assertEqual(list(app.day_box.cget('values')), ['Every day (2)', DAY, '2026-11-19'])
            app.day_box.current(0)
            app.pick_day()
            self.assertEqual(app.book.tab(0, 'text'), 'Runners (4)')
            self.assertEqual(app.book.tab(3, 'text'), 'Phrases (2)')
        finally:
            app.destroy()


if __name__ == '__main__':
    unittest.main()
