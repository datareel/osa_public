#!/usr/bin/env python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
osa_news_learn_db (cpp/bin/osa_news_learn_db, built first) against a synthetic learn folder (made-up tickers only):
the news learning objects and their references (RunnerCase > Signal / Miss, the NewsItem and Runner event ids),
the facts kept field for field (parity), a key learned twice, a phrase record merged into its item outcome (read
first or later), the phrase counts and the priors table, the export / import / round trip, the allow-list, a rerun
that adds nothing, a torn last line, and --nightly (export once, published copy).
    python3 cpp/osa_news_db/test_osa_news_learn_db.py
"""

import gzip
import json
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

BIN = Path(__file__).resolve().parents[1] / 'bin' / 'osa_news_learn_db'
os.environ['TZ'] = 'America/New_York'
time.tzset()
DAY = '2026-11-04'


def runner(sym, session='pre', typ='runner', pct=42.0):
    return {'type': typ, 'key': f"{typ}:{sym}:{session}", 'day': DAY, 'symbol': sym, 'session': session,
            'label': f"{session}_{typ}", 'extreme_pct': pct, 'peak_pct': pct - 1, 'dollars': 5.2e6, 'volume': 1.9e6,
            'ref': 3.2, 'first5': f"{DAY}T12:10:00Z", 'first5_et': '07:10', 'peak_et': '08:02', 'caught': False,
            'caught_by': None, 'lead_min': 12.0, 'm15': {'hot': False, 'accel': 1.5}, 'tags': ['a', 'b'], 'empty': []}


def fixture_rows():
    return [runner('ACMR'), runner('ZTPH', 'regular', 'dump', -25.0),
            {'type': 'signal', 'key': 'signal:ACMR:pre:00000000000000a1', 'day': DAY, 'symbol': 'ACMR', 'session': 'pre',
             'item': '00000000000000a1', 'published': f"{DAY}T11:58:00Z", 'title': 'Acme Robotics wins a contract',
             'publisher': 'Example Wire', 'rating': 'up_lot', 'rule': 'big contract', 'minutes_before_first5': 12.0,
             'runner_key': 'runner:ACMR:pre', 'conf': 0.7},
            {'type': 'miss', 'key': 'miss:ACMR:pre', 'day': DAY, 'symbol': 'ACMR', 'session': 'pre',
             'reason': 'wrong_rating', 'detail': 'up_little/good words', 'stage': 'detect', 'peak_pct': 41.0,
             'runner_key': 'runner:ACMR:pre', 'first5': f"{DAY}T12:10:00Z"},
            {'type': 'false_alarm', 'key': 'false_alarm:live_hot:00000000000000b2:QSRN', 'day': DAY, 'symbol': 'QSRN',
             'source': 'live_hot', 'rating': 'up_lot', 'rule': 'beat and raise', 'time': f"{DAY}T13:00:00Z",
             'title': '', 'max_up_60': 0.8, 'max_up_close': None, 'queued': True},
            {'type': 'closed_item', 'key': 'closed:00000000000000c3:ACMR', 'day': DAY, 'symbol': 'ACMR',
             'item': '00000000000000c3', 'published': '2026-11-04T01:00:00Z', 'rating': 'up_little', 'pub_slot': 'evening',
             'gap_pct': 0.97, 'pre_high_pct': 4.6, 'pre_low_pct': -2.2, 'pre_dollars': 153075977, 'ran': 0, 'dumped': 0,
             'moved': 0, 'close_pct': 5.33, 'offering': False},
            {'type': 'news', 'key': 'news:00000000000000a1:ACMR', 'day': DAY, 'symbol': 'ACMR', 'item': '00000000000000a1',
             'published': f"{DAY}T11:58:00Z", 'rating': 'up_lot', 'rule': 'big contract', 'f_ret_5': 2.5, 'maxup_30': 9.1,
             'f_rvol_5': 6.2},
            {'type': 'surge', 'key': 'surge:ACMR:pre', 'day': DAY, 'symbol': 'ACMR', 'session': 'pre', 's5_up': 5.1,
             's5_et': '07:10', 'has_news': 1},
            {'type': 'check', 'key': 'check:00000000000000a1:ACMR:2026-11-04T11:58:30Z', 'day': DAY, 'symbol': 'ACMR',
             'time': f"{DAY}T11:58:30Z", 'source': 'alpaca_sip', 'ran': True, 'options': {'call_volume': 62.0}},
            {'type': 'action', 'key': 'action:hot:sim:00000000000000a1:ACMR', 'day': DAY, 'symbol': 'ACMR', 'kind': 'hot',
             'item': '00000000000000a1', 'rating': 'up_lot', 'rule': 'big contract', 'queued': False, 'ran': True,
             'time': f"{DAY}T11:58:10Z"}]


def phrase(item, sym, phrases):
    return {'type': 'phrase_item', 'key': f"ph:{item}:{sym}", 'day': DAY, 'item': item, 'phrases': phrases, 'f_r5': 2.5,
            'up': 1, 'down': 0}


@unittest.skipUnless(BIN.exists(), 'cpp/bin/osa_news_learn_db not built')
class NewsLearnDbTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.data = self.tmp / 'data'
        self.learn = self.data / 'learn'
        for d in ('runners', 'phrases/items', 'priors'):
            (self.learn / d).mkdir(parents=True)
        self.runners = self.learn / 'runners' / f"{DAY}.jsonl"
        self.phrases = self.learn / 'phrases' / 'items' / f"{DAY}.jsonl"

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def opts(self):
        return ['--data', str(self.data), '--db', str(self.data / 'db'), '--var', str(self.tmp / 'var'),
                '--out', str(self.tmp / 'out'), '--news', str(self.tmp / 'nonews')]

    def run_bin(self, *args, check=True, scratch=True):
        env = dict(os.environ)
        env.pop('OSA_NEWS_DB_TEST_EXPORTS', None)
        if scratch:
            env['OSA_NEWS_DB_TEST_EXPORTS'] = str(self.tmp / 'export')
        r = subprocess.run([str(BIN), *args, *self.opts()], capture_output=True, text=True, timeout=300, env=env)
        if check:
            self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        return r

    def write(self, rows, path):
        with open(path, 'a') as h:
            for r in rows:
                h.write(json.dumps(r) + '\n')

    def fixture(self):
        self.write(fixture_rows(), self.runners)
        self.write([phrase('00000000000000a1', 'ACMR', ['wins a contract', 'contract']),
                    phrase('00000000000000d4', 'QSRN', ['contract'])], self.phrases)
        (self.learn / 'phrases' / f"phrase_delta_{DAY}.json").write_text(json.dumps({'day': DAY, 'items': 2, 'phrases': {
            'contract': {'n': 2, 'up': 1, 'down': 0, 'sum_move': 4.0}, 'wins a contract': {'n': 1, 'up': 1, 'down': 0,
                                                                                            'sum_move': 2.5}}}))
        (self.learn / 'priors' / 'priors.json').write_text(json.dumps({
            'updated': '2026-11-05T09:31:00Z', 'items': 6553, 'nights': 14, 'prior_weight': 20.0,
            'base': {'ran': 0.0168, 'moved': 0.1166, 'dumped': 0.028},
            'ran': {'float': {'5-20M': {'n': 130, 'k': 12, 'p': 0.0822, 'raw': 0.0923, 'lift': 4.88, 'ci': [0.04, 0.15]}}},
            'moved': {}, 'dumped': {},
            'backtest': {'nights': [{'night': '2026-11-03', 'ran': 5}, {'night': DAY, 'ran': 4}], 'ran': 9}}))

    def stats(self):
        r = self.run_bin('--stats', DAY, check=False)
        return json.loads(r.stdout)['by_class'] if r.returncode == 0 else {}

    def lines(self, cls):
        return [x.split('\t') for x in self.run_bin('--dump', DAY).stdout.splitlines() if x.startswith(cls + '\t')]

    def parity(self):
        r = self.run_bin('--parity', DAY, check=False)
        return json.loads(r.stdout)

    # ---- objects, references, narratives ----
    def test_objects_references_and_narratives(self):
        self.fixture()
        self.run_bin('--once')
        s = self.stats()
        self.assertEqual((s['LearnDay'], s['RunnerCase'], s['Signal'], s['Miss'], s['FalseAlarm'], s['ClosedItem'],
                          s['ItemOutcome'], s['StackEvent'], s['PhraseStat'], s['Priors']),
                         (1, 2, 1, 1, 1, 1, 2, 3, 2, 1))
        rc = {x[1]: x for x in self.lines('RunnerCase')}
        sig = self.lines('Signal')[0]
        acmr = [lid for lid, x in rc.items() if 'symbol="ACMR"' in x[2]][0]
        self.assertEqual(sig[3], f"parent={acmr}")                       # under its RunnerCase
        self.assertIn('runner=' + acmr, sig[2])
        self.assertIn(f'item_ref=@news:{DAY}:item:00000000000000a1', sig[2])  # the NewsItem by event id (publish day)
        self.assertEqual(self.lines('Miss')[0][3], f"parent={acmr}")
        closed = self.lines('ClosedItem')[0]
        self.assertIn('item_ref=@news:2026-11-03:item:00000000000000c3', closed[2])   # published 20:00 ET the day before
        self.assertIn(f'next_session=@news:{DAY}:pre', closed[2])
        self.assertIn('ACMR ran 42.0% in pre-market from 3.20, first 5% at 07:10', rc[acmr][4])
        self.assertIn('Not caught by the news stack. The news came 12 min before the first 5%.', rc[acmr][4])
        self.assertIn("Missed ACMR's 41.0% move in pre-market: the wrong rating", self.lines('Miss')[0][4])
        self.assertIn('ZTPH dumped -25.0%', ''.join(x[4] for x in rc.values()))
        self.assertIn('Strongest run factor: float 5-20M (lift 4.9 over 130 items)', self.lines('Priors')[0][4])
        outcome = [x for x in self.lines('ItemOutcome') if 'ACMR' in x[2]][0]
        self.assertIn('phrases_of_item=["wins a contract","contract"]', outcome[2])
        self.assertIn('2.5% in 5 min', outcome[4])
        ph = [x for x in self.lines('PhraseStat') if 'phrase="contract"' in x[2]][0]
        self.assertIn('items=["00000000000000a1","00000000000000d4"]', ph[2])
        self.assertIn('"contract" appeared in 2 items: 1 went up, 0 down, average move 2.0%.', ph[4])
        q = self.run_bin('--query', '--symbol', 'ACMR', '--day', DAY).stdout
        self.assertIn('RunnerCase', q)
        self.assertIn('Signal', q)

    # ---- parity ----
    def test_parity_field_for_field_and_a_key_learned_twice(self):
        self.fixture()
        rows = fixture_rows()
        self.write([dict(rows[4], max_up_60=1.1)], self.runners)          # the false alarm learned again
        self.run_bin('--once')
        p = self.parity()
        self.assertTrue(p['match'], p)
        self.assertEqual((p['missing'], p['different'], p['extra'], p['duplicate_keys']), (0, 0, 0, 1))
        fa = self.lines('FalseAlarm')[0]
        self.assertIn('max_up_60=1.1000000000000001', fa[2])           # the later line holds ...
        self.assertIn('rev_changes=["1:max_up_60=0.80000000000000004"]', fa[2])   # ... the first is a revision
        self.assertRegex(fa[2], r'rev_times=\[1793797200000000\]')
        self.assertIn('Learned 2 times: the record of 08:00 ET was superseded (it said max_up_60=0.80000000000000004)', fa[4])
        self.assertEqual(p['revisions_kept'], 1)
        self.assertEqual(p['phrase_stats'], p['phrase_delta'])
        r = self.run_bin('--once')                                        # a reread keeps one revision
        self.assertIn('0 objects added, 0 updated', r.stdout)
        self.assertEqual(self.lines('FalseAlarm')[0][2], fa[2])

    def test_typed_members_tags_and_the_schema(self):
        """The fields learning reads are typed members (named like the field); the crowded / bot-trap / regime tags
        too; the remaining fields are facts only when the schema allows them; an unknown field is refused, logged
        and listed on the day (and in --parity)."""
        r = dict(runner('ACMR'), crowded=True, bot_trap=False, regime='crash day', zz_new_field=5,
                 m120_accel=2.0)                                       # m#_* is allowed, zz_new_field is not
        self.write([r], self.runners)
        out = self.run_bin('--once')
        self.assertIn("field 'zz_new_field' of runner records is not in the schema: refused", out.stderr)
        rc = self.lines('RunnerCase')[0]
        for m in ('extreme_pct=42', 'caught=0', 'lead_min=12', 'crowded=1', 'bot_trap=0', 'regime="crash day"',
                  'first5_et="07:10"', 'dollars=5200000'):
            self.assertIn(m, rc[2])
        self.assertIn('"m120_accel"', rc[2])                              # a fact
        self.assertNotIn('zz_new_field', rc[2])
        self.assertNotIn('"m15.accel"', rc[2])                            # a made-up nested m15 {...}: not the schema's
        self.assertIn('Tagged a crowded group, a crash day regime.', rc[4])
        day = self.lines('LearnDay')[0]
        self.assertIn('unknown_fields=["runner.empty","runner.m15","runner.tags","runner.zz_new_field"]', day[2])
        p = self.parity()
        self.assertTrue(p['match'], p)
        self.assertEqual(p['refused_fields'], ['runner.empty', 'runner.m15', 'runner.tags', 'runner.zz_new_field'])

    def test_a_phrase_record_written_after_its_news_record_is_merged_in_place(self):
        self.write(fixture_rows(), self.runners)
        self.run_bin('--once')
        self.assertEqual(self.stats()['ItemOutcome'], 1)
        self.write([phrase('00000000000000a1', 'ACMR', ['wins a contract'])], self.phrases)
        r = self.run_bin('--once')
        self.assertIn('1 updated', r.stdout)
        self.assertEqual(self.stats()['ItemOutcome'], 1)
        self.assertIn('phrases_of_item=["wins a contract"]', self.lines('ItemOutcome')[0][2])
        self.assertTrue(self.parity()['match'])

    # ---- export, import, round trip ----
    def test_export_import_round_trip_and_the_allow_list(self):
        self.fixture()
        self.run_bin('--once')
        out = self.tmp / 'export' / 'learn.txt'
        self.run_bin('--export', DAY, '--to', str(out))
        with gzip.open(str(out) + '.gz', 'rt', encoding='utf-8') as h:     # written gzipped: learn.txt.gz
            text = h.read()
        self.assertTrue(text.startswith(f"#osa-news-learn-export 1 day={DAY} objects="))
        self.assertIn('OK', self.run_bin('--roundtrip', DAY).stdout)
        into = self.tmp / 'export' / 'imp' / DAY[:4] / DAY[5:7] / DAY[8:]
        self.run_bin('--import', DAY, '--from', str(out) + '.gz', '--into', str(into))
        r = subprocess.run([str(BIN), '--query', '--symbol', 'ACMR', '--day', DAY, '--out', str(self.tmp / 'export' / 'imp'),
                            '--data', str(self.data), '--var', str(self.tmp / 'var')], capture_output=True, text=True)
        self.assertIn('RunnerCase', r.stdout)                           # the finder keys came with the import
        bad = text.replace('Acme Robotics', 'Acme Robotix', 1)
        (self.tmp / 'export' / 'bad.txt').write_text(bad)
        r = self.run_bin('--import', DAY, '--from', str(self.tmp / 'export' / 'bad.txt'), '--into',
                         str(self.tmp / 'export' / 'imp2'), check=False)
        self.assertIn('checksum mismatch', r.stderr)
        for bad in ('data/screeners/x.txt', 'data/fam/x.txt', 'data/proc/admin/x.txt'):
            r = self.run_bin('--export', DAY, '--to', str(self.tmp / bad), check=False)
            self.assertNotEqual(r.returncode, 0, bad)
            self.assertFalse((self.tmp / bad).exists())
        r = self.run_bin('--export', DAY, scratch=False)                 # the default: db/news_learn/export
        self.assertTrue((self.data / 'db' / 'news_learn' / 'export' / '2026' / '11' / '04.txt.gz').exists(), r.stderr)

    def test_rerun_adds_nothing(self):
        self.fixture()
        self.run_bin('--once')
        before = self.run_bin('--dump', DAY).stdout
        (self.tmp / 'out' / 'sources.json').unlink()                      # every offset lost
        r = self.run_bin('--once')
        self.assertIn('0 objects added, 0 updated', r.stdout)
        r = self.run_bin('--backfill', DAY)
        self.assertIn('0 objects added, 0 updated', r.stdout)
        self.assertEqual(self.run_bin('--dump', DAY).stdout, before)
        self.assertIn('sound', self.run_bin('--check', DAY).stdout)

    def test_torn_last_line_waits_for_its_newline(self):
        line = json.dumps(runner('ACMR'))
        self.runners.write_text(line[:30])
        self.run_bin('--once')
        self.assertNotIn('RunnerCase', self.stats())
        with open(self.runners, 'a') as h:
            h.write(line[30:] + '\n')
        self.run_bin('--once')
        self.assertEqual(self.stats()['RunnerCase'], 1)

    def test_nightly_exports_once_and_publishes(self):
        self.fixture()
        r = self.run_bin('--nightly', scratch=False)
        exp = self.data / 'db' / 'news_learn' / 'export' / '2026' / '11' / '04.txt.gz'
        self.assertTrue(exp.exists(), r.stderr)
        self.assertTrue((self.data / 'db' / 'news_learn' / 'oodb' / '2026' / '11' / '04' / 'objects.gxd').exists())
        mtime = exp.stat().st_mtime_ns
        r = self.run_bin('--nightly', scratch=False)                     # nothing changed: nothing written
        self.assertEqual(exp.stat().st_mtime_ns, mtime)
        self.assertIn('1 day(s) unchanged since their export', r.stderr)   # final: no round trip, no publish
        self.assertEqual(sorted(p.name for p in exp.parent.iterdir()), ['04.txt.gz'])
        self.write([runner('NEWW')], self.runners)                         # the day learned more: a .v2
        self.run_bin('--nightly', scratch=False)
        self.assertEqual(sorted(p.name for p in exp.parent.iterdir()), ['04.txt.gz', '04.v2.txt.gz'])


if __name__ == '__main__':
    unittest.main()
