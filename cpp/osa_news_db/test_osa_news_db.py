#!/usr/bin/env python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
osa_news_db (cpp/bin/osa_news_db, built first) against synthetic news inputs (made-up companies only): the objects
it builds from the store day file, the hot list's events and snapshots, runners and the session lists' technical
checks; the finder and event-id entry points; the narratives; the nightly export, its checksum, --import and the
round trip; a torn last line; a crash between a commit and the offsets save (nothing twice); a reader during writes;
exports never under a folder the website uploads.
    python3 cpp/osa_news_db/test_osa_news_db.py
"""

import datetime
import gzip
import json
import os
import shutil
import signal
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path

BIN = Path(__file__).resolve().parents[1] / 'bin' / 'osa_news_db'
MARKET = Path(__file__).resolve().parents[1] / 'bin' / 'osa_market'
os.environ['TZ'] = 'America/New_York'
time.tzset()
DAY = time.strftime('%Y-%m-%d')                 # --once reads today's and yesterday's inputs
STAMP = time.strftime('%Y%m%d') + '_093500'


def iso(hh, mm, day=DAY):
    """An ET wall time on DAY as UTC ISO."""
    t = time.mktime(time.strptime(f"{day} {hh:02d}:{mm:02d}", '%Y-%m-%d %H:%M'))
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(t))


def item(k, syms, rating='up_lot', apis=('finviz',), subjects=None, hh=9, mm=0):
    return {'id': f"{k:016x}", 'title': f"Acme Robotics item {k} wins a contract", 'summary': 'synthetic',
            'url': f"https://example.com/{k}", 'publisher': 'Example Wire', 'publishers': ['Example Wire'],
            'api': apis[0], 'apis': list(apis), 'kind': 'news', 'tags': ['contract'], 'symbols': list(syms),
            'subjects': list(syms if subjects is None else subjects), 'time': iso(hh, mm),
            'fetched': iso(hh, mm + 1), 'rating': rating, 'rating_rule': 'big contract', 'rating_conf': 0.7}


def gz_text(path):
    """An export's text: the file is DD.txt.gz (gzip of the text the checksum line covers)."""
    with gzip.open(str(path) + '.gz' if not str(path).endswith('.gz') else str(path), 'rt', encoding='utf-8') as h:
        return h.read()


@unittest.skipUnless(BIN.exists(), 'cpp/bin/osa_news_db not built')
class NewsDbTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.data = self.tmp / 'data'
        self.store = self.data / 'db' / 'news' / 'store' / DAY / 'news.jsonl'
        self.hot = self.data / 'news' / 'hot'
        self.store.parent.mkdir(parents=True)
        self.hot.mkdir(parents=True)
        self.procs = []

    def tearDown(self):
        for p in self.procs:
            if p.poll() is None:
                p.kill()
                p.wait(5)
        shutil.rmtree(self.tmp)

    def opts(self):
        return ['--data', str(self.data), '--db', str(self.data / 'db'), '--var', str(self.tmp / 'var'),
                '--out', str(self.tmp / 'oodb'), '--root', str(self.tmp / 'var' / 'osa_monitor' / 'realtime')]

    def run_bin(self, *args, check=True, env=None, scratch=True):
        base = dict(os.environ)
        base.pop('OSA_NEWS_DB_TEST_EXPORTS', None)
        if scratch:                                   # the tests' export / import folder (never set in production)
            base['OSA_NEWS_DB_TEST_EXPORTS'] = str(self.tmp / 'export')
        r = subprocess.run([str(BIN), *args, *self.opts()], capture_output=True, text=True, timeout=120,
                           env=dict(base, **(env or {})))
        if check:
            self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        return r

    def write(self, rows, path=None):
        with open(path or self.store, 'a') as h:
            for r in rows:
                h.write(json.dumps(r) + '\n')

    def stats(self, day=DAY):
        r = self.run_bin('--stats', day, check=False)
        if r.returncode == 2 and 'no database' in r.stderr:
            return {}
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)['by_class']

    def dump(self, day=DAY):
        return self.run_bin('--dump', day).stdout

    def lines(self, cls, day=DAY):
        return [x.split('\t') for x in self.dump(day).splitlines() if x.startswith(cls + '\t')]

    def fixture(self):
        self.write([item(1, ['ACMR']), item(2, ['ZTPH', 'ACMR'], rating='down_lot', subjects=['ZTPH'], hh=7),
                    item(3, ['QSRN'], rating='explode', hh=21)])
        self.write([{'event': 'hot', 'key': f"{1:016x}:ACMR", 'symbol': 'ACMR', 'rating': 'up_lot', 'rule': 'big contract',
                     'published': iso(9, 0), 'seen': iso(9, 1), 'rated': iso(9, 1)},
                    {'event': 'checked', 'key': f"{1:016x}:ACMR", 'symbol': 'ACMR', 'rating': 'up_lot', 'verdict': 'downgrade',
                     'rating_after': 'up_little', 'checked': iso(9, 2)},
                    {'event': 'ordered', 'symbol': 'ACMR', 'rating': 'up_lot', 'ordered': iso(9, 3), 'mode': 'paper',
                     'shares': 100}], self.hot / 'events.jsonl')
        (self.hot / 'hot_list.json').write_text(json.dumps({'items': [{
            'key': f"{1:016x}:ACMR", 'symbol': 'ACMR', 'rating': 'up_lot', 'published': iso(9, 0), 'seen': iso(9, 1),
            'price': 3.2, 'avg_volume': 2e6, 'float_shares': 1.8e7, 'market_cap': 6e7, 'liquidity': 'ok',
            'facts': {'short_float': 0.09, 'runway_months': 14},
            'check': {'verdict': 'downgrade', 'rating_after': 'up_little', 'points': -2,
                      'reasons': ['price under VWAP 3.30', 'volume 6x'],
                      'quote': {'source': 'alpaca_sip', 'last': 3.24, 'vwap': 3.30, 'volume': 1.2e6, 'time': iso(9, 2)}}}]}))
        (self.hot / 'runners.json').write_text(json.dumps({'time': iso(9, 30), 'phase': 'regular', 'runners': [
            {'Ticker': 'ACMR', 'Runner_Score': 3, 'Runner_Reasons': 'volume surge; low float', 'Gain_Pct': 21.5,
             'Last': 3.9, 'Prev_Close': 3.2, 'Session_Volume': 5.5e6, 'Phase': 'regular'}]}))
        arch = self.data / 'screeners' / 'sip' / 'reports' / 'archive'
        arch.mkdir(parents=True)
        (arch / f"sip_daytrade_top10_regular_{STAMP}.csv").write_text(
            'DT_Rank,Ticker,Day_Trade_Score,Tech_Pass,Tech_Passed,Tech_Checks,Tech_Reasons,Tech_Refusal,News_Points,Tech_Points\n'
            '1,ACMR,61,True,5/5,vwap=pass;hold=pass,"Above VWAP, holding gains",,18,43\n'
            '2,NOPE,50,False,1/3,vwap=fail,,under VWAP,0,50\n')

    # ---- objects, entry points, narratives ----
    def test_objects_and_entry_points(self):
        self.fixture()
        self.run_bin('--once')
        s = self.stats()
        self.assertEqual((s['NewsDay'], s['NewsSession'], s['NewsItem'], s['SymbolMention']), (1, 5, 3, 4))
        self.assertEqual((s['HotEntry'], s['HotEvent'], s['InstantCheck'], s['Runner'], s['TechCheckSnapshot']),
                         (1, 2, 1, 1, 1))                    # NOPE has no hot entry: no technical snapshot
        self.assertEqual(s['Rating'], 4)                      # 3 by the rules + the check's change
        # the finder: ACMR's items newest first, each line the item's narrative
        q = self.run_bin('--query', '--symbol', 'ACMR', '--day', DAY).stdout.splitlines()
        self.assertTrue(any('item 1' in x for x in q) and any('item 2' in x for x in q), q)
        hot = self.run_bin('--query', '--hot', f"{1:016x}:ACMR", '--day', DAY).stdout
        self.assertIn('ACMR went on the hot list at 09:01 ET', hot)
        self.assertIn('Price 3.20, 18.0M shares float, 9% short', hot)
        ev = self.run_bin('--query', '--event', f"news:{DAY}:item:{1:016x}").stdout
        self.assertIn('Rated up a lot by the', ev)

    def test_reader_follows_a_gxrepl_swap(self):
        """11/13/2026 (gxrepl F7 review round 2): a gxrepl copy swaps a newer commit of a day in as new files (the
        old commit.bin made odd first, the data files renamed in, the new commit.bin last). A long-lived reader of
        the day (DayStore opened read only) finds its odd commit block replaced, opens the day again and reads on
        (before: it stayed on the old odd commit block and no read was consistent again)."""
        import sys as _sys
        _sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'osa_ingest'))
        import gxrepl_swap_test as sw
        if not sw.probe():
            self.skipTest('no osa_day_reader_probe (a test tool: cmake --build B --target osa_day_reader_probe)')
        import re
        self.fixture()
        self.run_bin('--once')
        d = sw.find_day_dir(self.tmp / 'oodb')
        self.assertTrue(d, 'no news day')
        last = sw.read_across_a_swap(self, ['store', 'news', d, DAY], d)
        m = re.match(r'objects (\d+) last ok reopens (\d+)$', last)
        self.assertTrue(m and int(m.group(1)) > 0 and int(m.group(2)) >= 1, last)

    def test_reader_survives_a_swap_it_cannot_open(self):
        """11/13/2026 (gxrepl F7 review round 3, 5b): a swap leaves a day the reader cannot open again (here a new
        commit.bin with no valid magic): the reader closes, reads report "not consistent", and nothing dereferences
        the missing commit block (before: a crash)."""
        import sys as _sys
        _sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'osa_ingest'))
        import gxrepl_swap_test as sw
        if not sw.probe():
            self.skipTest('no osa_day_reader_probe (a test tool: cmake --build B --target osa_day_reader_probe)')
        self.fixture()
        self.run_bin('--once')
        d = sw.find_day_dir(self.tmp / 'oodb')
        last = sw.read_across_a_swap(self, ['store', 'news', d, DAY], d, broken=True)
        self.assertTrue(last.startswith('objects ') and ' last fail ' in last, last)
        r = self.run_bin('--stats', DAY, check=False)          # a one-shot reader: an error, not a crash
        self.assertNotIn(r.returncode, (-11, -6, 134, 139), r.stderr)

    def test_sessions_and_trading_links(self):
        self.fixture()
        self.run_bin('--once')
        import re
        items = {re.search(r' id="([0-9a-f]{16})"', x[2]).group(1): x for x in self.lines('NewsItem')}
        evening = items[f"{3:016x}"]
        self.assertIn('(the evening)', evening[4])            # 21:00: the evening session
        self.assertRegex(evening[2], r'trades_in="\d{4}-\d\d-\d\d:pre"')
        # 07:00: that day's pre-market when it is a trading day, else the next trading day's (the test has no holiday
        # file: a trading day is Monday-Friday), so the test passes on a weekend too
        t = datetime.date.fromisoformat(DAY)
        while t.weekday() >= 5:
            t += datetime.timedelta(days=1)
        self.assertIn(f'trades_in="{t.isoformat()}:pre"', items[f"{2:016x}"][2])
        tech = self.lines('TechCheckSnapshot')[0]
        self.assertIn(f'decision="@learn:{DAY}:regular:run:{STAMP}:decision:ACMR"', tech[2])
        day = self.lines('NewsDay')[0]
        self.assertIn(f'learn="@learn:{DAY}"', day[2])
        self.assertIn('3 news items', day[4])

    def test_versions_and_dedupe(self):
        self.write([item(1, ['ACMR'])])
        self.run_bin('--once')
        self.write([item(1, ['ACMR'], apis=('finviz', 'nasdaq'))])          # a new API: a version
        self.write([item(1, ['ACMR', 'ZTPH'], apis=('finviz', 'nasdaq'))])  # a symbol named later: a mention, no version
        self.write([item(1, ['ACMR', 'ZTPH'], apis=('finviz', 'nasdaq'), rating='explode')])   # re-rated: a version
        self.run_bin('--once')
        s = self.stats()
        self.assertEqual((s['NewsItem'], s['ItemVersion'], s['SymbolMention']), (1, 2, 2))
        self.assertEqual(s['Rating'], 2)
        v = [x[4] for x in self.lines('ItemVersion')]
        self.assertTrue(any('now also from nasdaq' in x for x in v) and any('rated explode' in x for x in v), v)

    def test_long_ticker_has_no_finder_key(self):
        self.write([item(1, ['ABCDEFGHIJKLMNOPQ'])])         # 17 characters
        r = self.run_bin('--once')
        self.assertIn("is over 16 characters: no finder key", r.stderr)
        self.assertEqual(self.stats()['SymbolMention'], 1)   # kept as an object, never truncated
        self.assertEqual(self.run_bin('--query', '--symbol', 'ABCDEFGHIJKLMNOP', '--day', DAY).stdout, '')

    # ---- the two branches: the router, market stories, world events, links, sections, lookups ----
    def branch_fixture(self):
        def it(k, title, syms, subjects, hh, mm, rating='up_lot', apis=('finviz',)):
            return dict(item(k, syms, rating=rating, apis=apis, subjects=subjects, hh=hh, mm=mm), title=title)
        self.write([
            it(1, 'Acmerobo phase 3 trial meets primary endpoint', ['ACMR'], ['ACMR'], 7, 10),
            it(2, 'Acmerobo phase 3 trial data: primary endpoint met, shares jump', ['ACMR'], ['ACMR'], 7, 40,
               apis=('yahoo',)),
            it(3, 'Acmerobo names new chief financial officer', ['ACMR'], ['ACMR'], 13, 0, rating='up_little'),
            it(4, 'Acmerobo CFO hire draws analyst praise', ['ACMR'], ['ACMR'], 13, 20, rating='up_little'),
            it(5, 'Fed cuts rates by 25 basis points, Powell signals more', ['SPY', 'QQQ'], [], 14, 0,
               apis=('finviz', 'yahoo')),
            it(6, 'Powell: Fed cuts rates again, more cuts possible', ['SPY'], [], 14, 30, apis=('nasdaq',)),
            it(7, 'Tariffs on chips from China hit Acmerobo and peers', ['ACMR', 'ZTPH'], [], 15, 0),
            it(8, 'Stocks rally as Wall Street closes at a record', ['SPY', 'QQQ', 'DIA', 'IWM'], [], 15, 30),
            it(9, 'Zetapharm wins FDA approval', ['ZTPH', 'ACMR'], ['ZTPH'], 9, 0)])

    def test_router_places_every_item_once_with_its_rule(self):
        self.branch_fixture()
        self.run_bin('--once')
        import re
        rules = {re.search(r' id="([0-9a-f]{16})"', x[2]).group(1): re.search(r'route_rule="([^"]*)"', x[2]).group(1)
                 for x in self.lines('NewsItem') + self.lines('WorldStory')}
        self.assertEqual(rules[f"{1:016x}"], 'router:1:market:company')
        self.assertEqual(rules[f"{5:016x}"], 'router:1:world:macro')      # no subject + a macro topic
        self.assertEqual(rules[f"{7:016x}"], 'router:1:world:macro')      # tariffs naming companies: a world event
        self.assertEqual(rules[f"{8:016x}"], 'router:1:world:market')     # whole-market, index tickers only
        self.assertEqual(len(rules), 9)
        s = self.stats()
        self.assertEqual((s['NewsItem'], s['WorldStory'], s['WorldDay']), (5, 4, 1))
        p = json.loads(self.run_bin('--parity', DAY).stdout)
        self.assertTrue(p['match'], p)
        b = p['branches']
        self.assertEqual((b['items_not_in_exactly_one_story'], b['items_routed_more_than_once'],
                          b['items_without_a_rule'], b['items_in_the_wrong_branch']), (0, 0, 0, 0))
        self.assertEqual(b['by_rule'], {'router:1:market:company': 5, 'router:1:world:macro': 3, 'router:1:world:market': 1})

    def test_market_stories_form_by_symbol_words_and_time(self):
        self.branch_fixture()
        self.run_bin('--once')
        stories = self.lines('MarketStory')
        acmr = [x for x in stories if 'symbol="ACMR"' in x[2]]
        self.assertEqual(len(acmr), 2)                    # the trial (07:10 + 07:40) and the CFO hire (13:00 + 13:20)
        self.assertTrue(all('items=2' in x[2] for x in acmr), acmr)
        trial = [x for x in acmr if 'phase 3' in x[2]][0]
        self.assertIn('sources=["finviz","Example Wire","yahoo"]', trial[2])
        self.assertIn('ACMR story from 07:10 ET to 07:40: 2 items', trial[4])
        items = {x[1]: x for x in self.lines('NewsItem')}
        for x in items.values():                          # each item under its story, and naming it
            self.assertRegex(x[2], r'story=\d+')
            self.assertIn(x[3].split('=')[1], [y[1] for y in stories])
        self.assertEqual(len(self.lines('Reaction')), len(stories))
        self.assertIn('bars=["osa_market:ACMR:1m:', [x for x in self.lines('Reaction') if 'ACMR' in x[2]][0][2])

    def test_merge_is_recorded_on_the_stories(self):
        def it(k, title, hh, mm):
            return dict(item(k, ['ACMR'], hh=hh, mm=mm), title=title)
        self.write([it(1, 'Acmerobo wins navy drone contract', 8, 0),
                    it(2, 'Acmerobo raises full year guidance', 10, 0),
                    it(3, 'Acmerobo drone contract lifts full year guidance', 11, 0)])   # both stories' words
        self.run_bin('--once')
        st = self.lines('MarketStory')
        first = [x for x in st if 'navy drone' in x[2]][0]
        second = [x for x in st if 'raises full' in x[2]][0]
        self.assertIn('merged_from=["news:' + DAY + ':story:ACMR:' + f"{2:016x}" + '"]', first[2])
        self.assertIn('merged_into="news:' + DAY + ':story:ACMR:' + f"{1:016x}" + '"', second[2])
        self.assertIn('1 other stories joined it', first[4])
        self.assertIn('items=2', first[2])                # the item joined the older story; no item moved

    def test_world_events_entities_impact_reaction_and_links(self):
        self.branch_fixture()
        self.run_bin('--once')
        ev = self.lines('WorldEvent')
        fed = [x for x in ev if 'category="policy"' in x[2]]
        self.assertEqual(len(fed), 1)                     # the two Fed items: one event
        self.assertIn('items=2', fed[0][2])
        self.assertIn('impact="high"', fed[0][2])         # impact:1: a policy topic with 3+ sources
        names = [x[2] for x in self.lines('Entity')]
        self.assertTrue(any('name="Federal Reserve"' in n for n in names))
        self.assertTrue(any('name="China"' in n for n in names))
        self.assertTrue(any('kind="company" name="ACMR" ticker="ACMR"' in n for n in names))
        self.assertTrue(self.lines('ImpactRating') and self.lines('MarketReaction'))
        self.assertIn('osa_market:SPY:1m:', self.lines('MarketReaction')[0][2])
        trade = [x for x in ev if 'category="trade"' in x[2]][0]
        links = self.lines('Link') + self.lines('WorldLink')
        self.assertTrue(any('relation="world_event"' in x[2] and trade[2].split('"')[1] in x[2] for x in links), links)
        self.assertTrue(any('relation="market_story"' in x[2] for x in self.lines('WorldLink')))
        self.assertIn('World event (policy) from 14:00 ET to 14:30: 2 items', fed[0][4])

    def test_export_sections_import_and_lookups(self):
        self.branch_fixture()
        self.run_bin('--once')
        out = self.tmp / 'export' / 'day.txt'
        self.run_bin('--export', DAY, '--to', str(out))
        text = gz_text(out)
        lines = text.splitlines()
        self.assertEqual([l for l in lines if l.startswith('#section')],
                         ['#section market', '#section world', '#section calendar'])
        self.assertLess(lines.index('#section market'), lines.index('#section world'))
        self.assertIn('OK', self.run_bin('--roundtrip', DAY).stdout)
        into = self.tmp / 'export' / 'imp' / DAY[:4] / DAY[5:7] / DAY[8:]
        self.run_bin('--import', DAY, '--from', str(out) + '.gz', '--into', str(into))
        def look(outdir, *a):
            r = subprocess.run([str(BIN), *a, '--since', DAY, '--until', DAY, '--data', str(self.data), '--db',
                                str(self.data / 'db'), '--var', str(self.tmp / 'var'), '--out', str(outdir)],
                               capture_output=True, text=True)
            return [json.loads(l) for l in r.stdout.splitlines()]
        mine = look(self.tmp / 'oodb', '--stories', 'ACMR')
        self.assertEqual(sorted(h['kind'] for h in mine), ['MarketStory', 'MarketStory', 'WorldEvent'])
        st = [h for h in mine if h['kind'] == 'MarketStory' and 'phase 3' in h['title']][0]
        self.assertEqual((st['items'], st['rating'], len(st['item_ids'])), (2, 'up_lot', 2))
        self.assertTrue(st['summary'].startswith('ACMR story from 07:10 ET'))
        self.assertEqual(look(into.parent.parent.parent, '--stories', 'ACMR'), mine)   # the imported day: the same
        w = look(self.tmp / 'oodb', '--world', '--category', 'policy')
        self.assertEqual(len(w), 1)
        self.assertEqual(w[0]['category'], 'policy')
        self.assertEqual(len(look(self.tmp / 'oodb', '--world')), 3)               # policy, trade, markets
        r = subprocess.run([str(BIN), '--stories', 'ACMR', '--since', f"{DAY} 13:00", '--until', f"{DAY} 13:30",
                            *self.opts()], capture_output=True, text=True)
        hits = [json.loads(l) for l in r.stdout.splitlines()]
        self.assertEqual([h['title'] for h in hits], ['Acmerobo names new chief financial officer'])

    # ---- the calendar branch (python -m osa_news.calendar writes <db>/news/calendar/<day>/calendar.jsonl) ----
    def cal_entry(self, kind, name, hh, mm, day=DAY, **kw):
        slug = ''.join(c if c.isalnum() else '-' for c in (kw.get('symbol') or name).lower()).strip('-')
        e = {'id': f"cal:{day}:{kind}:{slug}", 'kind': kind, 'name': name, 'agency': kw.pop('agency', ''),
             'symbol': '', 'country': 'US', 'period': '', 'importance': 'high', 'day': day,
             'time_et': f"{hh:02d}:{mm:02d}", 'time': iso(hh, mm, day), 'time_firm': 'confirmed', 'session': '',
             'consensus': None, 'consensus_source': 'none', 'prior': None, 'actual': None, 'actual_source': '',
             'unit': '', 'surprise': None, 'surprise_basis': '', 'status': 'scheduled', 'sources': ['fomc'],
             'revisions': [], 'indicator': False, 'updated': iso(hh, mm, day)}
        e.update(kw)
        return e

    def cal_write(self, rows, day=DAY):
        f = self.data / 'db' / 'news' / 'calendar' / day / 'calendar.jsonl'
        f.parent.mkdir(parents=True, exist_ok=True)
        self.write(rows, f)

    def calendar_fixture(self):
        self.branch_fixture()
        self.cal_write([
            self.cal_entry('central_bank', 'FOMC rate decision', 14, 0, agency='Federal Reserve'),
            self.cal_entry('macro_release', 'Consumer Price Index', 8, 30, agency='BLS', sources=['finnhub_economic'],
                           consensus=0.3, consensus_source='finnhub', prior=0.4, unit='%'),
            self.cal_entry('earnings', 'ACMR earnings', 16, 5, symbol='ACMR', session='post', consensus=1.25,
                           consensus_source='finnhub', importance='medium', sources=['finnhub'])])

    def test_calendar_entries_counts_and_narratives(self):
        self.calendar_fixture()
        self.run_bin('--once')
        s = self.stats()
        self.assertEqual((s['CalendarDay'], s['CalendarEntry']), (1, 3))
        day = self.lines('CalendarDay')[0]
        self.assertIn('entries=3', day[2])
        self.assertIn('macro=1', day[2])
        self.assertIn('central_bank=1', day[2])
        self.assertIn('earnings=1', day[2])
        cpi = [x for x in self.lines('CalendarEntry') if 'Consumer Price Index' in x[2]][0]
        self.assertIn(f'news:{DAY}:calendar:macro_release:consumer-price-index', cpi[2])
        import re
        self.assertAlmostEqual(float(re.search(r' consensus=([-0-9.e]+)', cpi[2]).group(1)), 0.3)
        self.assertIn('Consensus 0.3% (finnhub). Prior 0.4%.', cpi[4])
        fomc = [x for x in self.lines('CalendarEntry') if 'FOMC' in x[2]][0]
        self.assertNotIn('consensus', fomc[4].lower())          # a meeting has no consensus number
        self.cal_write([self.cal_entry('macro_release', 'Producer Price Index', 8, 30, agency='BLS', sources=['fred'])])
        self.run_bin('--once')
        ppi = [x for x in self.lines('CalendarEntry') if 'Producer Price Index' in x[2]][0]
        self.assertIn('No consensus (no licensed source)', ppi[4])
        p = json.loads(self.run_bin('--parity', DAY).stdout)
        self.assertTrue(p['match'], p)

    def test_calendar_later_state_rewrites_in_place_with_revisions(self):
        """A later line of the same id (released: actual, FRED revision with both sources) rewrites the entry in
        place: still one entry, the counts follow its status; the same line again changes nothing."""
        self.calendar_fixture()
        self.run_bin('--once')
        rev = [{'at': iso(9, 0), 'field': 'actual', 'old': 0.3, 'old_source': 'finnhub', 'new': 0.5,
                'new_source': 'fred:CPIAUCSL'}]
        done = self.cal_entry('macro_release', 'Consumer Price Index', 8, 30, agency='BLS',
                              sources=['finnhub_economic', 'fred'], consensus=0.3, consensus_source='finnhub',
                              prior=0.4, unit='%', actual=0.5, actual_source='fred:CPIAUCSL', status='released',
                              surprise=2.0, surprise_basis='(actual - consensus) / typical move', typical_move=0.1,
                              revisions=rev, cross_checked='fred:CPIAUCSL')
        self.cal_write([done])
        self.run_bin('--once')
        self.assertEqual(self.stats()['CalendarEntry'], 3)
        cpi = [x for x in self.lines('CalendarEntry') if 'Consumer Price Index' in x[2]][0]
        self.assertIn('status="released"', cpi[2])
        self.assertIn(' actual=0.5', cpi[2])
        self.assertIn('0.3 (finnhub) -> 0.5 (fred:CPIAUCSL)', cpi[2])
        self.assertIn('released=1', self.lines('CalendarDay')[0][2])
        before = self.dump()
        self.cal_write([dict(done, updated=iso(10, 0))])        # the same state: nothing rewritten
        self.run_bin('--once')
        self.assertEqual(self.dump(), before)
        post = self.cal_entry('central_bank', 'FOMC rate decision', 14, 0, agency='Federal Reserve', status='postponed')
        self.cal_write([post])
        self.run_bin('--once')
        self.assertIn('postponed=1', self.lines('CalendarDay')[0][2])
        fomc = [x for x in self.lines('CalendarEntry') if 'FOMC' in x[2]][0]
        self.assertIn('postponed', fomc[4].lower())

    def test_calendar_links_stories_events_and_future_days(self):
        self.calendar_fixture()
        ahead = (datetime.date.fromisoformat(DAY) + datetime.timedelta(days=3)).isoformat()
        self.cal_write([self.cal_entry('macro_release', 'Gross Domestic Product', 8, 30, day=ahead, agency='BEA',
                                       sources=['bea'])], day=ahead)
        self.run_bin('--once')
        links = self.lines('Link') + self.lines('WorldLink')
        earn = f'news:{DAY}:calendar:earnings:acmr'
        fomc = f'news:{DAY}:calendar:central_bank:fomc-rate-decision'
        self.assertTrue(any('relation="calendar"' in x[2] and earn in x[2] for x in links), links)
        self.assertTrue(any('relation="result_of"' in x[2] and fomc in x[2] for x in self.lines('WorldLink')), links)
        cpi = f'news:{DAY}:calendar:macro_release:consumer-price-index'
        self.assertFalse(any(cpi in x[2] for x in links))      # no CPI news in the fixture: no link
        self.assertEqual(self.stats(ahead)['CalendarEntry'], 1)  # an entry days ahead: its day's database
        r = self.run_bin('--check', DAY)
        out = r.stdout.splitlines()
        lk = json.loads([l for l in out if ': links {' in l][0].split(': links ', 1)[1])
        self.assertEqual(lk['unresolved_by_database'].get('news', 0), 0, lk)
        self.assertIn('OK', self.run_bin('--roundtrip', DAY).stdout)

    # ---- the reaction-fill pass (fill:1): moves from the bar store ----
    def ts(self, hh, mm, day=DAY):
        return int(time.mktime(time.strptime(f"{day} {hh:02d}:{mm:02d}", '%Y-%m-%d %H:%M')))

    def us(self, hh, mm, day=DAY):
        return self.ts(hh, mm, day) * 1000000

    def bars(self, rows):
        """Bar feed lines into the bar store (osa_market --once): ('m', sym, ts, close, volume) / ('d', sym, day, close)."""
        feed = self.data / 'market' / 'feed' / DAY
        feed.mkdir(parents=True, exist_ok=True)
        with open(feed / 'bars.jsonl', 'a') as h:
            for r in rows:
                if r[0] == 'm':
                    h.write(json.dumps({'k': 'm', 's': r[1], 'ts': r[2], 'o': r[3], 'h': r[3], 'l': r[3], 'c': r[3],
                                        'v': r[4], 'f': 1}) + '\n')
                else:
                    h.write(json.dumps({'k': 'd', 's': r[1], 'd': r[2], 'o': r[3], 'h': r[3], 'l': r[3], 'c': r[3],
                                        'v': 1e6, 'f': 1}) + '\n')
        r = subprocess.run([str(MARKET), '--once', '--no-sync', '--data', str(self.data), '--var', str(self.tmp / 'var')],
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_next_day_window_is_the_next_trading_day_of_the_event(self):
        """An event on a Thursday: next_day = Friday's close (not Monday's), read after Friday's session."""
        if not MARKET.exists():
            self.skipTest('cpp/bin/osa_market not built')
        d = datetime.date.fromisoformat(DAY)
        thu = (d - datetime.timedelta(days=(d.weekday() - 3) % 7)).isoformat()
        fri = (datetime.date.fromisoformat(thu) + datetime.timedelta(days=1)).isoformat()
        mon = (datetime.date.fromisoformat(thu) + datetime.timedelta(days=4)).isoformat()
        store = self.data / 'db' / 'news' / 'store' / thu / 'news.jsonl'
        store.parent.mkdir(parents=True, exist_ok=True)
        t = time.mktime(time.strptime(f"{thu} 14:00", '%Y-%m-%d %H:%M'))
        self.write([dict(item(5, ['SPY', 'QQQ'], subjects=[]), title='Fed cuts rates by 25 basis points, Powell signals more',
                         time=time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(t)))], store)
        self.bars([('d', 'SPY', thu, 500.0), ('d', 'SPY', fri, 505.0), ('d', 'SPY', mon, 490.0)])
        self.run_bin('--backfill', thu)
        env = {'OSA_NEWS_DB_TEST_NOW_US': str(self.us(20, 3, fri))}
        self.run_bin('--fill-reactions', thu, env=env)
        import re
        mr = self.lines('MarketReaction', thu)[0][2]
        self.assertEqual(re.search(r' fill="([^"]*)"', mr).group(1)[4], 'y')
        mv = [float(v) for v in re.search(r'moves=\[([^\]]*)\]', mr).group(1).split(',')]
        self.assertAlmostEqual(mv[4], 1.0, 6)                    # 505 / 500 - 1, Friday's close

    def test_backfill_fills_and_reads_no_bars_again(self):
        """--backfill fills the day's reactions; windows read as 'n' (no bars then) are read again by it, so bars a
        later fetch adds are picked up."""
        if not MARKET.exists():
            self.skipTest('cpp/bin/osa_market not built')
        self.branch_fixture()
        env = {'OSA_NEWS_REACTION_EVERY': '0', 'OSA_NEWS_DB_TEST_NOW_US': str(self.us(21, 0, self.next_trading()))}
        self.run_bin('--once', env=env)
        self.assertIn('nnnn', [r[0] for r in self.reaction('ACMR')])      # no bar store yet
        self.bars([('m', 'ACMR', self.ts(7, 0) + 60 * i, 10 + 0.01 * i, 100) for i in range(9 * 60 + 30)])
        r = self.run_bin('--backfill', DAY, env=env)
        self.assertIn('reactions filled)', r.stderr)
        self.assertEqual(sorted(x[0] for x in self.reaction('ACMR')), ['yyyy', 'yyyy'])
        self.assertEqual(json.loads(self.run_bin('--reactions', DAY).stdout)['windows']['pending'], 0)

    def test_nightly_fills_a_day_before_it_closes(self):
        """--nightly reads a closing day's windows once more before its final export: bars added after the day's
        own passes (a nightly fetch) are in the export; the working copy then goes."""
        if not MARKET.exists():
            self.skipTest('cpp/bin/osa_market not built')
        closed = time.strftime('%Y-%m-%d', time.localtime(time.time() - 95 * 86400))
        path = self.data / 'db' / 'news' / 'store' / closed / 'news.jsonl'
        path.parent.mkdir(parents=True)
        self.write([dict(item(1, ['SHUT']), title='Shutco wins a big contract', time=iso(10, 0, closed))], path)
        self.run_bin('--backfill', closed)
        before = self.lines('Reaction', closed)[0][2]
        self.assertIn(' fill="nnnn"', before)                            # no bars when it was built
        self.bars([('m', 'SHUT', self.ts(9, 55, closed) + 60 * i, 5 + 0.01 * i, 50) for i in range(400)])
        rep = json.loads(self.run_bin('--nightly', scratch=False).stdout)
        self.assertEqual(rep['rc'], 0, rep)
        day = [d for d in rep['days'] if d['day'] == closed][0]
        self.assertEqual(day['reactions_filled'], 1)
        txt = gz_text(self.data / 'db' / 'news' / 'export' / closed[:4] / closed[5:7] / f"{closed[8:]}.txt")
        line = [l for l in txt.splitlines() if l.startswith('Reaction\t')][0]
        self.assertIn(' fill="yyyy"', line)
        self.assertIn('5m +', line)
        self.assertFalse((self.tmp / 'oodb' / closed[:4] / closed[5:7] / closed[8:]).exists())

    def next_trading(self, day=DAY):
        d = datetime.date.fromisoformat(day) + datetime.timedelta(days=1)
        while d.weekday() >= 5:
            d += datetime.timedelta(days=1)
        return d.isoformat()

    def reaction(self, sym):
        import re
        x = [x for x in self.lines('Reaction') if f'symbol="{sym}"' in x[2]]
        def nums(name, line):
            got = re.search(name + r'=\[([^\]]*)\]', line).group(1)
            return [float(v) for v in got.split(',')] if got else []
        return [(re.search(r' fill="([^"]*)"', l[2]).group(1), nums('moves', l[2]), nums('volumes', l[2]), l[4]) for l in x]

    def test_reactions_fill_from_the_bar_store(self):
        """A story's 5m / 30m / 60m windows are read once over (the close window later); the move = the close at
        the window's end over the close of the bar the start falls in; a symbol without bars is 'n' (NaN for good);
        the world event's market reaction fills SPY (minute and next_day) and leaves the others 'n'."""
        if not MARKET.exists():
            self.skipTest('cpp/bin/osa_market not built')
        self.branch_fixture()
        price = lambda i: round(10 + 0.01 * i, 4)              # ACMR: 07:00 + i minutes
        rows = [('m', 'ACMR', self.ts(7, 0) + 60 * i, price(i), 100) for i in range(9 * 60 + 30)]
        rows += [('m', 'SPY', self.ts(13, 50) + 60 * i, 500 + 0.1 * i, 1000) for i in range(6 * 60 + 15)]
        nxt = self.next_trading()
        rows += [('d', 'SPY', DAY, 520.0), ('d', 'SPY', nxt, 530.4)]
        self.bars(rows)
        env = {'OSA_NEWS_REACTION_EVERY': '0', 'OSA_NEWS_DB_TEST_NOW_US': str(self.us(12, 0))}
        self.run_bin('--once', env=env)
        trial = [r for r in self.reaction('ACMR') if r[0].startswith('yyy')]
        self.assertEqual(len(trial), 1, self.reaction('ACMR'))
        fill, moves, vols, narr = trial[0]
        self.assertEqual(fill, 'yyy.')                           # the close window is not over at 12:00
        for k, mins in enumerate((5, 30, 60)):                  # story at 07:10: start = the 07:10 bar's close
            self.assertAlmostEqual(moves[k], (price(10 + mins - 1) / price(10) - 1) * 100, 6)
            self.assertEqual(vols[k], 100 * mins)
        self.assertIn(' 5m +', narr)
        self.assertIn('not read yet', narr)
        self.assertEqual([r[0] for r in self.reaction('ZTPH')], ['nnn.'])    # no bars for it: n, NaN
        # after the next session: the close windows and next_day
        env['OSA_NEWS_DB_TEST_NOW_US'] = str(self.us(21, 0, nxt))
        r = self.run_bin('--fill-reactions', DAY, env=env)
        self.assertIn('reactions filled', r.stdout)
        fill, moves, _, _ = [x for x in self.reaction('ACMR') if x[0].startswith('yyy')][0]
        self.assertEqual(fill, 'yyyy')
        self.assertAlmostEqual(moves[3], (price(16 * 60 - 7 * 60 - 1) / price(10) - 1) * 100, 6)  # the 15:59 bar
        import re
        fed = [x for x in self.lines('MarketReaction')][0]
        f = re.search(r' fill="([^"]*)"', fed[2]).group(1)
        self.assertEqual(f[:5], 'yyyyy')                         # SPY: 5m 30m 60m session next_day
        self.assertEqual(set(f[5:]), {'n'})                      # the other 11 instruments: no bars
        mv = [float(v) for v in re.search(r'moves=\[([^\]]*)\]', fed[2]).group(1).split(',')]
        self.assertAlmostEqual(mv[4], (530.4 / 520.0 - 1) * 100, 6)
        self.assertIn('SPY 5m +', fed[4])
        self.assertIn('11 instruments with no bars yet', fed[4])
        rep = json.loads(self.run_bin('--reactions', DAY).stdout)
        self.assertEqual(rep['windows']['pending'], 0)
        self.assertIn('ZTPH', rep['symbols_without_bars_list'])
        self.assertIn('QQQ', rep['symbols_without_bars_list'])
        self.assertNotIn('ACMR', rep['symbols_without_bars_list'])
        self.assertEqual(rep['symbols_without_bars'], len(rep['symbols_without_bars_list']))
        self.assertEqual(rep['body_v1'], 0)
        before = self.dump()
        self.run_bin('--fill-reactions', DAY, env=env)           # nothing left: nothing rewritten
        self.assertEqual(self.dump(), before)
        self.assertIn('OK', self.run_bin('--roundtrip', DAY).stdout)
        self.assertIn(': sound (', self.run_bin('--check', DAY).stdout)

    def test_reactions_without_a_bar_store(self):
        self.branch_fixture()
        env = {'OSA_NEWS_REACTION_EVERY': '0', 'OSA_NEWS_DB_TEST_NOW_US': str(self.us(21, 0, self.next_trading()))}
        self.run_bin('--once', env=env)
        rep = json.loads(self.run_bin('--reactions', DAY).stdout)
        self.assertEqual((rep['windows']['filled'], rep['windows']['pending']), (0, 0))
        self.assertEqual(rep['symbols_with_bars'], 0)

    def test_reaction_windows_wait_until_over(self):
        """At 12:00 the 07:10 story's short windows are read (no bars here: 'n'); the 13:00 story's are not over:
        not read ('.'); the first pass of a process runs (the interval counts from it)."""
        self.branch_fixture()
        self.run_bin('--once', env={'OSA_NEWS_DB_TEST_NOW_US': str(self.us(12, 0))})
        self.assertEqual(sorted(r[0] for r in self.reaction('ACMR')), ['....', 'nnn.'])
        rep = json.loads(self.run_bin('--reactions', DAY).stdout)
        self.assertGreater(rep['windows']['pending'], 0)

    def test_follow_rolls_back_a_failed_pass_and_goes_on(self):
        """The vet (11/13): one bad --follow pass is logged and the loop goes on. A pass that fails half way (after
        the store lines were written, before the commit) is rolled back and redone: the day ends up as a clean run's,
        nothing twice, and --check finds it sound."""
        self.branch_fixture()
        flag = self.tmp / 'throw_once'
        flag.write_text('x')
        p = subprocess.Popen([str(BIN), '--follow', *self.opts()], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                             text=True, env=dict(os.environ, OSA_NEWS_DB_TEST_THROW_ONCE=str(flag)))
        self.procs.append(p)
        for _ in range(100):
            if not flag.exists() and (self.tmp / 'oodb' / 'sources.json').exists():
                break
            time.sleep(0.1)
        time.sleep(3)
        p.send_signal(signal.SIGTERM)
        err = p.communicate(timeout=30)[1]
        self.assertIn('a pass failed: test: a pass failed half way (rolled back; the next pass runs)', err)
        followed = self.stats()
        self.assertIn(': sound (', self.run_bin('--check', DAY).stdout)
        shutil.rmtree(self.tmp / 'oodb')
        self.run_bin('--once')
        self.assertEqual(followed, self.stats())               # the same objects as a clean run: nothing twice

    def test_an_event_without_a_seen_time_is_kept(self):
        """story_copy (the hot list's copy of an earlier entry) has no 'seen' time: placed by its published time."""
        self.fixture()
        with open(self.hot / 'events.jsonl', 'a') as h:
            h.write(json.dumps({'event': 'story_copy', 'key': f"{9:016x}:ACMR", 'symbol': 'ACMR', 'of': f"{1:016x}:ACMR",
                                'rating': 'up_lot', 'published': iso(9, 5), 'title': 'copy'}) + '\n')
        self.run_bin('--once')
        self.assertIn('event="story_copy"', ''.join(x[2] for x in self.lines('HotEvent')))

    def test_check_resolves_links_into_other_days_and_databases(self):
        """--check resolves every reference out of the day by event id in the database it names: a story following the
        day before's resolves in the news database; the learning ids (@learn:...) have no learning database here, so
        they are counted and listed as unresolved, a WARN, and the day is still sound (exit 0). A target removed later
        is listed with its database."""
        prev = (datetime.date.fromisoformat(DAY) - datetime.timedelta(days=1)).isoformat()
        prev_store = self.data / 'db' / 'news' / 'store' / prev / 'news.jsonl'
        prev_store.parent.mkdir(parents=True)
        t = time.mktime(time.strptime(f"{prev} 19:30", '%Y-%m-%d %H:%M'))
        self.write([dict(item(1, ['ACMR']), id=f"{11:016x}", title='Acmerobo phase 3 trial meets primary endpoint',
                         time=time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(t)))], prev_store)
        self.write([dict(item(2, ['ACMR'], hh=7, mm=10), title='Acmerobo phase 3 trial data: primary endpoint met')])
        self.run_bin('--backfill', prev, DAY)
        story = [x for x in self.lines('MarketStory') if 'symbol="ACMR"' in x[2]][0]
        self.assertIn(f'follows=@news:{prev}:story:ACMR:{11:016x}', story[2])
        r = self.run_bin('--check', DAY)
        out = r.stdout.splitlines()
        self.assertTrue(out[-1].endswith('objects)') and ': sound (' in out[-1], out)    # proc_check reads the last line
        links = json.loads([l for l in out if ': links {' in l][0].split(': links ', 1)[1])
        self.assertGreaterEqual(links['by_database']['news'], 2)       # the story's follows + its Link
        self.assertEqual(links['unresolved_by_database'].get('news', 0), 0)
        self.assertGreater(links['unresolved_by_database']['learning'], 0)   # @learn:DAY, sessions: no learning DB
        self.assertTrue(any(m.startswith(f'learning learn:{DAY}') for m in links['missing']))
        self.assertIn('WARN links:', r.stdout)
        shutil.rmtree(self.tmp / 'oodb' / prev[:4] / prev[5:7] / prev[8:])     # the day before's database is gone
        r = self.run_bin('--check', DAY)
        links = json.loads([l for l in r.stdout.splitlines() if ': links {' in l][0].split(': links ', 1)[1])
        self.assertGreaterEqual(links['unresolved_by_database']['news'], 2)
        self.assertIn(f"  missing news news:{prev}:story:ACMR:{11:016x} (from news:{DAY}:story:ACMR:{2:016x}.follows)",
                      r.stdout)
        self.assertEqual(r.returncode, 0)                                # a WARN, not a failure

    def test_check_resolves_a_hot_event_kept_in_a_later_day(self):
        """An instant check of a hot entry is named after the entry's day but kept in the day of its own time (up to 3
        days later): the item's Rating that names it resolves there."""
        nxt = (datetime.date.fromisoformat(DAY) + datetime.timedelta(days=1)).isoformat()
        key = f"{1:016x}:ACMR"
        self.write([item(1, ['ACMR'], hh=21)])                          # the item and its hot entry: today, 21:00
        t1 = time.mktime(time.strptime(f"{nxt} 00:30", '%Y-%m-%d %H:%M'))
        nxt_iso = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(t1))
        self.write([{'event': 'hot', 'key': key, 'symbol': 'ACMR', 'rating': 'up_lot', 'published': iso(21, 0),
                     'seen': iso(21, 1)},
                    {'event': 'checked', 'key': key, 'symbol': 'ACMR', 'rating': 'up_lot', 'verdict': 'confirm',
                     'rating_after': 'up_lot', 'checked': nxt_iso}], self.hot / 'events.jsonl')
        nstore = self.data / 'db' / 'news' / 'store' / nxt / 'news.jsonl'
        nstore.parent.mkdir(parents=True)
        nstore.write_text('')
        self.run_bin('--once')                                          # the events log: the check lands in nxt
        self.assertIn('event="checked"', ''.join(x[2] for x in self.lines('HotEvent', nxt)))
        news_refs = 0
        for d in (DAY, nxt):
            r = self.run_bin('--check', d)
            links = json.loads([l for l in r.stdout.splitlines() if ': links {' in l][0].split(': links ', 1)[1])
            self.assertEqual(links['unresolved_by_database'].get('news', 0), 0, (d, links['missing']))
            news_refs += links['by_database'].get('news', 0)
        self.assertGreater(news_refs, 0)                               # the check's references were really looked up

    def test_branches_rerun_adds_nothing(self):
        self.branch_fixture()
        self.run_bin('--once')
        before = self.dump()
        state = self.tmp / 'oodb' / 'sources.json'
        doc = json.loads(state.read_text())
        for src in doc['sources']:
            src['offset'] = 0
            src['mtime'] = 0
        state.write_text(json.dumps(doc))
        self.assertIn('0 objects added', self.run_bin('--once').stdout)
        self.assertEqual(self.dump(), before)

    # ---- export, import, round trip ----
    def test_export_import_round_trip(self):
        self.fixture()
        self.run_bin('--once')
        out = self.tmp / 'export' / 'day.txt'
        self.run_bin('--export', DAY, '--to', str(out))
        self.assertFalse(out.exists())                         # written gzipped: day.txt.gz
        text = gz_text(out)
        self.assertTrue(text.startswith(f"#osa-news-export 1 day={DAY} objects="))
        self.assertLess(Path(str(out) + '.gz').stat().st_size, len(text.encode()))
        self.run_bin('--export', DAY, '--to', str(self.tmp / 'export' / 'twice.txt'))
        self.assertEqual(Path(str(out) + '.gz').read_bytes(),                  # the same day, the same bytes
                         (self.tmp / 'export' / 'twice.txt.gz').read_bytes())
        self.assertRegex(text.splitlines()[-1], r'^#checksum sha256=[0-9a-f]{64} objects=\d+$')
        self.assertIn('OK', self.run_bin('--roundtrip', DAY).stdout)
        # imported into another database root, the day exports to the same text
        into = self.tmp / 'export' / 'imp' / DAY[:4] / DAY[5:7] / DAY[8:]
        self.run_bin('--import', DAY, '--from', str(out) + '.gz', '--into', str(into))
        plain = self.tmp / 'export' / 'plain.txt'              # a plain text export imports too
        plain.write_text(text)
        self.run_bin('--import', DAY, '--from', str(plain), '--into', str(self.tmp / 'export' / 'imp_plain' / 'd'))
        again = self.tmp / 'export' / 'again.txt'
        r = subprocess.run([str(BIN), '--export', DAY, '--to', str(again), '--data', str(self.data),
                            '--db', str(self.data / 'db'), '--var', str(self.tmp / 'var'),
                            '--out', str(self.tmp / 'export' / 'imp')],
                           capture_output=True, text=True, env=dict(os.environ, OSA_NEWS_DB_TEST_EXPORTS=str(self.tmp / 'export')))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(gz_text(again), text)
        def query(out, *q):                                   # the imported day has the writer's finder keys too
            return subprocess.run([str(BIN), '--query', *q, '--day', DAY, '--data', str(self.data), '--db',
                                   str(self.data / 'db'), '--var', str(self.tmp / 'var'), '--out', str(out)],
                                  capture_output=True, text=True).stdout
        for q in (('--symbol', 'ACMR'), ('--hot', f"{1:016x}:ACMR")):
            self.assertEqual(query(self.tmp / 'export' / 'imp', *q), query(self.tmp / 'oodb', *q), q)
            self.assertTrue(query(self.tmp / 'oodb', *q), q)

    def test_tampered_export_is_refused(self):
        self.fixture()
        self.run_bin('--once')
        out = self.tmp / 'export' / 'day.txt'
        self.run_bin('--export', DAY, '--to', str(out))
        changed = gz_text(out).replace('item 1 wins', 'item 1 lost', 1)
        with gzip.open(str(out) + '.gz', 'wt', encoding='utf-8') as h:      # changed inside the gzip
            h.write(changed)
        r = self.run_bin('--import', DAY, '--from', str(out) + '.gz', '--into', str(self.tmp / 'export' / 'imported'), check=False)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn('checksum mismatch', r.stderr)

    def test_export_is_written_once(self):
        self.fixture()
        self.run_bin('--once')
        out = self.tmp / 'export' / '05.txt'
        self.run_bin('--export', DAY, '--to', str(out))
        self.run_bin('--export', DAY, '--to', str(out))        # the same day again: the same file, nothing new
        self.assertEqual(sorted(p.name for p in out.parent.iterdir()), ['05.txt.gz'])
        self.write([item(9, ['NEWW'])])
        self.run_bin('--once')
        self.run_bin('--export', DAY, '--to', str(out))        # a changed day: a v2 beside the first
        self.assertEqual(sorted(p.name for p in out.parent.iterdir()), ['05.txt.gz', '05.v2.txt.gz'])

    def test_exports_never_under_public_folders(self):
        self.fixture()
        self.run_bin('--once')
        for bad in ('screeners/sip/x.txt', 'profiles/personal/x.txt', 'data/fam/x.txt'):
            r = self.run_bin('--export', DAY, '--to', str(self.tmp / bad), check=False)
            self.assertNotEqual(r.returncode, 0, bad)
            self.assertIn('website uploads', r.stderr)
            self.assertFalse((self.tmp / bad).exists())

    def test_item_lists_follow_the_last_line_past_their_space(self):
        """11/23/2026: the store rewrites an item's merged line as it learns symbols; the NewsItem carries the last
        line's symbols and subjects even when they outgrow the body space it reserved (its body moves to an overflow
        block, then to a bigger one, the object keeping its address): its mentions, the finder, the event index, the
        export round trip, an import, a second read of the file and --check all agree. Subjects can also shrink."""
        syms = ['ACMR'] + [f"Z{n:03d}X" for n in range(1, 300)]
        lines = [item(1, syms[:k], subjects=syms[:min(k, 3)]) for k in range(1, 301, 13)] + [item(1, syms)]
        last = dict(item(1, syms), subjects=['Z007X'])        # no new symbol, the subjects shrink: still written
        self.write(lines + [last, item(2, ['QSRN'])])
        r = self.run_bin('--once')
        moved = int(r.stdout.split('items moved to an overflow block: ')[1].split(',')[0])
        self.assertGreaterEqual(moved, 2, r.stdout)           # out of its own space, then out of its first block
        self.assertIn('lists not written: 0)', r.stdout)
        def item_of(dump, k):
            x = [l.split('\t') for l in dump.splitlines()
                 if l.startswith('NewsItem\t') and f'id="{k:016x}"' in l][0]
            m = x[2]
            lst = lambda n: json.loads(m.split(f' {n}=')[1].split(']')[0] + ']')
            return x, lst('symbols'), lst('subjects')
        dump = self.dump()
        x, s1, j1 = item_of(dump, 1)
        self.assertEqual((s1, j1), (syms, ['Z007X']))
        self.assertIn('It is about Z007X. It only mentions ACMR, Z001X', x[4])   # the narrative was written with them
        self.assertIn('and 293 more', x[4])
        self.assertEqual(item_of(dump, 2)[1:], (['QSRN'], ['QSRN']))
        st = self.stats()
        self.assertEqual((st['NewsItem'], st['SymbolMention'], st.get('ItemVersion', 0)), (2, 301, 0))
        about = [l for l in dump.splitlines() if l.startswith('SymbolMention\t') and 'ticker="Z002X"' in l][0]
        self.assertIn('about=1', about)                       # a subject of the line that named it
        # the finder and the event index still reach the object at its own address, with its last lists
        q = self.run_bin('--query', '--symbol', 'Z299X', '--day', DAY).stdout
        self.assertIn('item 1', q)
        ev = self.run_bin('--query', '--event', f"news:{DAY}:item:{1:016x}").stdout
        self.assertIn('NewsItem\tnews:' + DAY + ':item:' + f"{1:016x}" + '\tAt 09:00 ET', ev)
        self.assertIn('and 293 more', ev)
        self.assertIn(': sound (', self.run_bin('--check', DAY).stdout)
        self.assertIn('OK', self.run_bin('--roundtrip', DAY).stdout)
        out = self.tmp / 'export' / 'grown.txt'
        self.run_bin('--export', DAY, '--to', str(out))
        into = self.tmp / 'export' / 'imp' / DAY[:4] / DAY[5:7] / DAY[8:]
        self.run_bin('--import', DAY, '--from', str(out) + '.gz', '--into', str(into))
        imp = subprocess.run([str(BIN), '--dump', DAY, '--data', str(self.data), '--db', str(self.data / 'db'),
                              '--var', str(self.tmp / 'var'), '--out', str(into.parent.parent.parent)],
                             capture_output=True, text=True, timeout=120)
        self.assertEqual(item_of(imp.stdout, 1)[1:], (syms, ['Z007X']), imp.stderr)
        # the file read again from its start and a second backfill: nothing added, the same objects
        state = self.tmp / 'oodb' / 'sources.json'
        doc = json.loads(state.read_text())
        for src in doc['sources']:
            src['offset'] = 0
            src['mtime'] = 0
        state.write_text(json.dumps(doc))
        r = self.run_bin('--once')
        self.assertIn('0 objects added', r.stdout)
        self.assertEqual(self.dump(), dump)
        self.assertIn('0 objects added', self.run_bin('--backfill', DAY).stdout)
        self.assertEqual(self.dump(), dump)
        # one more line naming one more symbol: the object, already in a block, is rewritten there or moved again
        self.write([dict(last, symbols=syms + ['ZTPH'])])
        self.run_bin('--once')
        self.assertEqual(item_of(self.dump(), 1)[1:], (syms + ['ZTPH'], ['Z007X']))
        self.assertEqual(self.stats()['SymbolMention'], 302)
        self.assertIn(': sound (', self.run_bin('--check', DAY).stdout)

    def test_rerun_adds_nothing(self):
        """Reading the store file again from its start (lost offsets, a second backfill) adds no object: no false
        ItemVersion or Rating from an older line compared with the item's later state (a rating that went A -> B -> A,
        an API added, a symbol added)."""
        a = item(1, ['ACMR'], rating='up_lot')
        b = dict(a, rating='down_lot', apis=['finviz', 'nasdaq'])
        self.write([a, b,                                     # a version (a new API and rating)
                    dict(b, symbols=['ACMR', 'ZTPH']),        # a new symbol only: in place, no version
                    dict(b, symbols=['ACMR', 'ZTPH'], rating='up_lot'),   # rated back: a version
                    item(2, ['QSRN'])])
        self.run_bin('--once')
        before, stats = self.dump(), self.stats()
        self.assertEqual(stats['ItemVersion'], 2)
        self.assertEqual(stats['Rating'], 4)                  # rules on items 1 and 2, then down_lot and up_lot again
        state = self.tmp / 'oodb' / 'sources.json'
        doc = json.loads(state.read_text())
        for src in doc['sources']:
            src['offset'] = 0
            src['mtime'] = 0
        state.write_text(json.dumps(doc))
        r = self.run_bin('--once')
        self.assertIn('0 objects added', r.stdout)
        self.assertEqual(self.stats(), stats)
        self.assertEqual(self.dump(), before)
        r = self.run_bin('--backfill', DAY)                   # a second backfill: the same
        self.assertIn('0 objects added', r.stdout)
        self.assertEqual(self.dump(), before)

    def test_exports_only_under_the_export_folder(self):
        """An allow-list, not a deny-list: only <db>/news/export (and the tests' scratch folder) takes an export.
        osa_data/fam, all_stocks, proc/admin, a symbolic link out of the export folder: refused."""
        self.fixture()
        self.run_bin('--once')
        (self.tmp / 'export').mkdir(exist_ok=True)
        (self.data / 'proc' / 'admin').mkdir(parents=True)
        os.symlink(self.data / 'proc' / 'admin', self.tmp / 'export' / 'link')
        os.symlink(self.data / 'proc' / 'nowhere', self.tmp / 'export' / 'dangling')
        for bad in ('data/fam/x.txt', 'data/all_stocks/x.txt', 'data/proc/admin/x.txt', 'export/link/x.txt',
                    'export/dangling/x.txt'):
            r = self.run_bin('--export', DAY, '--to', str(self.tmp / bad), check=False)
            self.assertNotEqual(r.returncode, 0, bad)
            self.assertIn('refused', r.stderr)
            self.assertFalse((self.tmp / bad).exists(), bad)
        r = self.run_bin('--export', DAY, '--to', str(self.tmp / 'export' / 'x.txt'), check=False, scratch=False)
        self.assertNotEqual(r.returncode, 0)                  # the scratch folder only with the test setting
        r = self.run_bin('--export', DAY, scratch=False)       # the default: <db>/news/export/YYYY/MM/DD.txt.gz
        self.assertTrue((self.data / 'db' / 'news' / 'export' / DAY[:4] / DAY[5:7] / f"{DAY[8:]}.txt.gz").exists(), r.stdout)
        r = self.run_bin('--import', DAY, '--from', str(self.data / 'db' / 'news' / 'export' / DAY[:4] / DAY[5:7] /
                         f"{DAY[8:]}.txt.gz"), '--into', str(self.data / 'fam' / 'x'), check=False)
        self.assertNotEqual(r.returncode, 0)                  # nor an import into a folder of its choosing
        self.assertFalse((self.data / 'fam' / 'x').exists())

    def test_import_is_locked(self):
        """--import takes the writer's lock when it goes into the writer's folder: refused while --follow runs."""
        self.fixture()
        self.run_bin('--once')
        out = self.tmp / 'export' / 'day.txt'
        self.run_bin('--export', DAY, '--to', str(out))
        p = subprocess.Popen([str(BIN), '--follow', *self.opts()], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.procs.append(p)
        time.sleep(0.5)
        beat = json.loads((self.tmp / 'oodb' / 'writer.json').read_text())   # the supervisor's heartbeat
        self.assertEqual((beat['pid'], beat['phase']), (p.pid, 'follow'))
        self.assertLess(abs(beat['heartbeat'] - time.time()), 10)
        into = self.tmp / 'var' / 'osa_news_db' / 'oodb_x'
        r = self.run_bin('--import', DAY, '--from', str(out) + '.gz', '--into', str(self.tmp / 'oodb' / 'imp'), check=False)
        self.assertEqual(r.returncode, 3, r.stderr)
        self.assertIn('holds', r.stderr)
        p.terminate()
        p.wait(10)
        r = self.run_bin('--import', DAY, '--from', str(out) + '.gz', '--into', str(into))
        self.assertIn('imported', r.stdout)

    def test_late_append_to_a_5_day_old_file(self):
        """The store appends late items and merged lines to the day they were published (up to 90 days back): every
        open day file is followed, and the late lines land in their own day."""
        old = time.strftime('%Y-%m-%d', time.localtime(time.time() - 5 * 86400))
        path = self.data / 'db' / 'news' / 'store' / old / 'news.jsonl'
        path.parent.mkdir(parents=True)
        rows = [dict(item(k, ['LATE']), time=iso(10, k, old), fetched=iso(10, k + 1, old)) for k in range(3)]
        self.write(rows, path)
        self.write([item(50, ['NOWW'])])
        self.run_bin('--once')
        self.assertEqual(self.stats(old)['NewsItem'], 3)
        self.write([dict(item(k, ['LATE']), time=iso(11, k % 50, old), fetched=iso(11, k % 50 + 1)) for k in range(100, 102)], path)
        self.write([dict(rows[0], symbols=['LATE', 'MORE'], subjects=['LATE'])], path)    # a merged line: a new symbol
        self.run_bin('--once')
        s = self.stats(old)
        self.assertEqual(s['NewsItem'], 5)
        self.assertEqual(s['SymbolMention'], 6)
        self.assertEqual(self.stats()['NewsItem'], 1)          # today untouched
        self.assertIn('0 objects added', self.run_bin('--once').stdout)
        closed = time.strftime('%Y-%m-%d', time.localtime(time.time() - 95 * 86400))
        cpath = self.data / 'db' / 'news' / 'store' / closed / 'news.jsonl'
        cpath.parent.mkdir(parents=True)
        self.write([dict(item(200, ['SHUT']), time=iso(10, 0, closed))], cpath)
        self.run_bin('--once')
        self.assertEqual(self.stats(closed), {})               # a closed day file is not followed

    def test_commit_block_reconciled_after_a_journal_replay(self):
        """A crash right after a journal commit, before commit.bin moved: the replay puts the batch in the files and
        the writer's open moves commit.bin to the journaled day head, so no sequence is used twice."""
        n = 6000
        self.write([item(k, [f"S{k % 40}"], hh=4 + k % 15, mm=k % 50) for k in range(n)])
        r = self.run_bin('--once', check=False, env={'OSA_NEWS_DB_CRASH_AFTER_JOURNAL': '2'})
        self.assertEqual(r.returncode, 9, r.stderr)
        commit = self.tmp / 'oodb' / DAY[:4] / DAY[5:7] / DAY[8:] / 'commit.bin'
        behind = int.from_bytes(commit.read_bytes()[16:24], 'little')
        r = self.run_bin('--once')
        self.assertIn('commit block moved to the day head', r.stderr)
        self.assertIn('sound', self.run_bin('--check', DAY).stdout)
        s = self.stats()
        self.assertEqual((s['NewsItem'], s['SymbolMention']), (n, n))
        self.assertLess(behind, int.from_bytes(commit.read_bytes()[16:24], 'little'))
        self.assertIn('OK', self.run_bin('--roundtrip', DAY).stdout)

    def test_writer_refuses_a_torn_gxrepl_copy(self):
        """11/10/2026: a day folder gxrepl sealed as a copy that is not whole (the seal says "copying", or its
        commit.bin generation is odd) is never opened by the writer (no journal replay, no repair) unless
        OSA_ACCEPT_TORN=1; a writer that opens a copy whole drops its seal; with no seal an odd generation is the
        writer's own crash and is repaired as before. A refused writer stops (exit 75) and reads no line past it."""
        self.write([item(k, ['TORN']) for k in range(20)])
        self.run_bin('--once')
        root = self.tmp / 'oodb'
        day = root / DAY[:4] / DAY[5:7] / DAY[8:]
        commit = day / 'commit.bin'
        seal = root / '.gxrepl' / 'units' / ('_' + '#'.join((DAY[:4], DAY[5:7], DAY[8:])))
        seal.parent.mkdir(parents=True)
        files = {f.name: f.read_bytes() for f in day.iterdir() if f.is_file()}
        self.write([item(k, ['TORN']) for k in range(20, 30)])                 # new lines a writer would add
        seal.write_text('copying\n')
        r = self.run_bin('--once', check=False)
        self.assertEqual(r.returncode, 75, r.stderr)                           # it stops: no line is read past
        self.assertIn('REFUSED', r.stderr)
        self.assertIn('is a gxrepl copy that is not whole', r.stderr)
        self.assertIn('copy of it is under way', r.stderr)
        self.assertEqual(files, {f.name: f.read_bytes() for f in day.iterdir() if f.is_file()})   # untouched
        g = int.from_bytes(commit.read_bytes()[8:16], 'little')
        seal.write_text(f'gen {g}\n')
        b = bytearray(commit.read_bytes()); b[8:16] = (g + 1).to_bytes(8, 'little'); commit.write_bytes(bytes(b))
        r = self.run_bin('--once', check=False)
        self.assertEqual(r.returncode, 75, r.stderr)
        self.assertIn(f'generation {g + 1} is odd', r.stderr)
        r = self.run_bin('--once', env={'OSA_ACCEPT_TORN': '1'})
        self.assertNotIn('is a gxrepl copy', r.stderr)
        self.assertEqual(self.stats()['NewsItem'], 30)                         # the lines held back are in
        self.assertFalse(seal.exists())                                        # live data now
        self.assertEqual(int.from_bytes(commit.read_bytes()[8:16], 'little') % 2, 0)
        b = bytearray(commit.read_bytes()); b[8:16] = (int.from_bytes(b[8:16], 'little') + 1).to_bytes(8, 'little')
        commit.write_bytes(bytes(b))                                           # no seal: its own crash
        self.write([item(k, ['TORN']) for k in range(30, 35)])
        r = self.run_bin('--once')
        self.assertIn('left inside a batch', r.stderr)
        self.assertIn('sound', self.run_bin('--check', DAY).stdout)

    def test_day_that_will_not_open_holds_its_lines(self):
        """11/11/2026 (backlog fix): a day whose store will not open (here objects.gxd unreadable) keeps the lines
        meant for it: the read stops at the first such line and the next pass reads it again, so once the day opens
        every line is in (before, they were dropped and the offset moved past them)."""
        self.write([item(k, ['HOLD']) for k in range(10)])
        self.run_bin('--once')
        gxd = self.tmp / 'oodb' / DAY[:4] / DAY[5:7] / DAY[8:] / 'objects.gxd'
        self.assertTrue(gxd.exists())
        self.write([item(k, ['HOLD']) for k in range(10, 25)])        # 15 more lines for the same day
        mode = gxd.stat().st_mode
        os.chmod(gxd, 0)
        try:
            r = self.run_bin('--once', check=False)
            self.assertIn('will not open: its lines are held', r.stderr)
        finally:
            os.chmod(gxd, mode)
        r = self.run_bin('--once')
        self.assertEqual(self.stats()['NewsItem'], 25)                  # none of the 15 lost
        self.assertIn('sound', self.run_bin('--check', DAY).stdout)
    def test_lock_busy_names_the_holder(self):
        """11/11/2026 (review): a writer that finds its lock taken: held by gxrepl (a copy change on this node, or a
        derived index rebuild of seconds) it waits up to 60 s, logged once, and starts when gxrepl lets go (a failed
        start would count toward the managers' fallback); held by anything else it refuses at once and names the
        holder (pid and program) instead of a bare "another writer holds"."""
        import shutil as _sh
        self.write([item(k, ['LOCK']) for k in range(3)])
        self.run_bin('--once')
        lockf = self.tmp / 'oodb' / 'osa_news_db.lock'
        self.assertTrue(lockf.exists())
        fake = self.tmp / 'bin'
        fake.mkdir()
        _sh.copy('/usr/bin/sleep', fake / 'gxrepl')          # a process named gxrepl holding the lock
        p = subprocess.Popen(['flock', str(lockf), str(fake / 'gxrepl'), '3'], start_new_session=True)
        try:
            time.sleep(0.5)
            t0 = time.time()
            r = self.run_bin('--once')                       # waits, then runs
            self.assertIn('is held by gxrepl', r.stderr)
            self.assertIn('waiting up to 60 s', r.stderr)
            self.assertGreater(time.time() - t0, 1.5)
        finally:
            os.killpg(p.pid, 9)
            p.wait()
        p = subprocess.Popen(['flock', str(lockf), '/usr/bin/sleep', '20'], start_new_session=True)
        try:
            time.sleep(0.5)
            t0 = time.time()
            r = self.run_bin('--once', check=False)
            self.assertNotEqual(r.returncode, 0)
            self.assertLess(time.time() - t0, 10)            # another writer: refused at once
            self.assertIn('another writer holds', r.stderr)
            self.assertIn(str(p.pid), r.stderr)
        finally:
            os.killpg(p.pid, 9)
            p.wait()

    def test_nightly_exports_publishes_and_retires_closed_days(self):
        """--nightly: yesterday exported to db/news/export and published to db/news/oodb; a closed day (its store
        file older than 90 days) gets its final export and published copy, then its working copy goes; no JSONL is
        removed. With --follow running, the writer does the step when asked."""
        yday = time.strftime('%Y-%m-%d', time.localtime(time.time() - 86400))
        closed = time.strftime('%Y-%m-%d', time.localtime(time.time() - 95 * 86400))
        for d, t in ((yday, 'YEST'), (closed, 'SHUT')):
            path = self.data / 'db' / 'news' / 'store' / d / 'news.jsonl'
            path.parent.mkdir(parents=True)
            self.write([dict(item(k, [t]), time=iso(10, k, d)) for k in range(3)], path)
        self.run_bin('--backfill', closed)                    # its working copy, from when the day was open
        self.run_bin('--once')
        p = subprocess.Popen([str(BIN), '--follow', *self.opts()], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             env={k: v for k, v in os.environ.items() if k != 'OSA_NEWS_DB_TEST_EXPORTS'})
        self.procs.append(p)
        time.sleep(0.5)
        r = self.run_bin('--nightly', scratch=False)
        rep = json.loads(r.stdout)
        self.assertEqual(rep['rc'], 0, rep)
        exp = self.data / 'db' / 'news' / 'export'
        pub = self.data / 'db' / 'news' / 'oodb'
        for d in (yday, closed):
            self.assertTrue((exp / d[:4] / d[5:7] / f"{d[8:]}.txt.gz").exists(), d)
            self.assertTrue((pub / d[:4] / d[5:7] / d[8:] / 'objects.gxd').exists(), d)
        self.assertFalse((self.tmp / 'oodb' / closed[:4] / closed[5:7] / closed[8:]).exists())   # retired
        self.assertTrue((self.tmp / 'oodb' / yday[:4] / yday[5:7] / yday[8:]).exists())          # still open
        for d in (yday, closed):
            self.assertTrue((self.data / 'db' / 'news' / 'store' / d / 'news.jsonl').exists())  # JSONL kept
        txt = gz_text(exp / closed[:4] / closed[5:7] / f"{closed[8:]}.txt")
        self.assertIn('SHUT', txt)

    def test_nightly_refuses_an_unsound_closed_day(self):
        """11/20/2026 (08/18-08/21 were exported empty and their working copies removed): a closed day whose tree does
        not hold its committed objects is neither exported, published nor removed, and the writer never makes a new
        root over its objects; a sound day next to it still goes."""
        import struct
        yday = time.strftime('%Y-%m-%d', time.localtime(time.time() - 86400))
        closed = time.strftime('%Y-%m-%d', time.localtime(time.time() - 95 * 86400))
        for d, t in ((yday, 'YEST'), (closed, 'SHUT')):
            path = self.data / 'db' / 'news' / 'store' / d / 'news.jsonl'
            path.parent.mkdir(parents=True)
            self.write([dict(item(k, [t]), time=iso(10, k, d)) for k in range(3)], path)
        self.run_bin('--backfill', closed)
        self.run_bin('--once')
        work = self.tmp / 'oodb' / closed[:4] / closed[5:7] / closed[8:]
        before = self.stats(closed)
        self.assertEqual(before.get('NewsItem'), 3)
        with open(work / 'commit.bin', 'rb') as h:           # the root object made unreadable: the tree walks empty
            h.seek(64)
            root = struct.unpack('<q', h.read(8))[0]
        with open(work / 'objects.gxd', 'r+b') as h:
            h.seek(root)
            h.write(b'\0' * 64)
        r = self.run_bin('--nightly', scratch=False, check=False)
        rep = json.loads(r.stdout)
        self.assertEqual(rep['rc'], 1, rep)
        days = {x['day']: x for x in rep['days']}
        self.assertIn('refused', days[closed], rep)
        self.assertTrue((work / 'objects.gxd').exists())        # the working copy stays
        exp = self.data / 'db' / 'news' / 'export'
        self.assertFalse((exp / closed[:4] / closed[5:7] / f"{closed[8:]}.txt.gz").exists())
        self.assertFalse((self.data / 'db' / 'news' / 'oodb' / closed[:4] / closed[5:7] / closed[8:]).exists())
        self.assertTrue((exp / yday[:4] / yday[5:7] / f"{yday[8:]}.txt.gz").exists())   # the sound day still goes

    def test_nightly_republishes_changed_open_days(self):
        """11/20/2026: an open day of the last 7 whose working copy changed since its publish (late lines) is published
        again by the nightly; an unchanged one is left; parity reads a day's archived JSONL once the store file went."""
        d3 = time.strftime('%Y-%m-%d', time.localtime(time.time() - 3 * 86400))
        path = self.data / 'db' / 'news' / 'store' / d3 / 'news.jsonl'
        path.parent.mkdir(parents=True)
        self.write([dict(item(k, ['LATE']), time=iso(10, k, d3)) for k in range(3)], path)
        self.run_bin('--once')
        rep = json.loads(self.run_bin('--nightly', '--republish-days', '2', scratch=False).stdout)
        self.assertNotIn(d3, [x['day'] for x in rep['republished']], 'older than --republish-days 2')
        rep = json.loads(self.run_bin('--nightly', '--republish-days', '30', scratch=False).stdout)
        self.assertIn(d3, [x['day'] for x in rep['republished']], rep)
        pub = ['--out', str(self.data / 'db' / 'news' / 'oodb')]
        def items_in(out):
            r = subprocess.run([str(BIN), '--stats', d3, *self.opts(), *out], capture_output=True, text=True, timeout=60)
            return json.loads(r.stdout)['by_class'].get('NewsItem', 0)
        self.assertEqual(items_in(pub), 3)
        rep = json.loads(self.run_bin('--nightly', scratch=False).stdout)
        self.assertNotIn(d3, [x['day'] for x in rep['republished']], 'unchanged: not published again')
        # the --follow writer holds the open days: it takes the late line and does the nightly when asked
        p = subprocess.Popen([str(BIN), '--follow', *self.opts()], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             env={k: v for k, v in os.environ.items() if k != 'OSA_NEWS_DB_TEST_EXPORTS'})
        self.procs.append(p)
        time.sleep(0.5)
        self.write([dict(item(9, ['LATE']), time=iso(11, 9, d3))], path)       # a late line
        time.sleep(2)
        rep = json.loads(self.run_bin('--nightly', scratch=False).stdout)
        p.terminate(); p.wait(30)
        self.assertIn(d3, [x['day'] for x in rep['republished']], rep)
        self.assertEqual(items_in(pub), 4)
        # the store file archived: parity reads db/news/archive/<day>.news.jsonl.gz
        import gzip
        arch = self.data / 'db' / 'news' / 'archive'
        arch.mkdir(parents=True, exist_ok=True)
        with open(path, 'rb') as a, gzip.open(arch / f'{d3}.news.jsonl.gz', 'wb') as g:
            g.write(a.read())
        shutil.rmtree(path.parent)
        j = json.loads(self.run_bin('--parity', d3, check=False).stdout)
        self.assertEqual((j['jsonl_items'], j['items']), (4, 4), j)
        # a rebuild of an archived day reads the archive, never a stale old-tree copy (data/news/store)
        old = self.data / 'news' / 'store' / d3
        old.mkdir(parents=True)
        with open(old / 'news.jsonl', 'w') as h:
            h.write(json.dumps(dict(item(1, ['LATE']), time=iso(10, 1, d3))) + '\n')
        scratch = self.tmp / 'rebuild'
        r = subprocess.run([str(BIN), '--backfill', d3, *self.opts(), '--out', str(scratch)], capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stderr)
        j = json.loads(subprocess.run([str(BIN), '--parity', d3, *self.opts(), '--out', str(scratch)], capture_output=True,
                                      text=True, timeout=60).stdout)
        self.assertEqual((j['jsonl_items'], j['items'], j['match']), (4, 4, True), j)


    # ---- inputs: torn lines, crash and resume ----
    def test_torn_last_line_waits_for_its_newline(self):
        line = json.dumps(item(1, ['ACMR']))
        with open(self.store, 'w') as h:
            h.write(line[:40])                                # the writer is mid-line
        self.run_bin('--once')
        self.assertNotIn('NewsItem', self.stats())
        with open(self.store, 'a') as h:
            h.write(line[40:] + '\n')
        self.run_bin('--once')
        self.assertEqual(self.stats()['NewsItem'], 1)

    def test_offsets_lost_after_a_commit_add_nothing(self):
        self.fixture()
        self.run_bin('--once')
        before = self.dump()
        state = self.tmp / 'oodb' / 'sources.json'
        doc = json.loads(state.read_text())
        for s in doc['sources']:
            s['offset'] = 0
            s['mtime'] = 0
        doc['processed'] = []
        state.write_text(json.dumps(doc))                    # as if the save never happened after the commit
        self.run_bin('--once')
        self.assertEqual(self.dump(), before)                 # every object is found by its event id: nothing twice

    def test_kill_9_mid_backfill_then_resume(self):
        n = 30000
        self.write([item(k, [f"S{k % 50}"], hh=4 + k % 15, mm=k % 50) for k in range(n)])
        commit = self.tmp / 'oodb' / DAY[:4] / DAY[5:7] / DAY[8:] / 'commit.bin'
        p = subprocess.Popen([str(BIN), '--once', *self.opts()], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.procs.append(p)
        t0 = time.time()
        while time.time() - t0 < 30:                          # killed after its first commit, in the middle of the day
            if commit.exists() and commit.stat().st_size >= 4096:
                objs = int.from_bytes(commit.read_bytes()[16:24], 'little')
                if objs > 2000:
                    break
            time.sleep(0.005)
        p.send_signal(signal.SIGKILL)
        p.wait(5)
        part = self.stats().get('NewsItem', 0)
        self.assertLess(part, n)                              # it really was stopped part way
        self.run_bin('--once')                                # the journal replays, the rest is read again
        s = self.stats()
        self.assertEqual((s['NewsItem'], s['SymbolMention']), (n, n))
        self.assertIn('OK', self.run_bin('--roundtrip', DAY).stdout)

    def test_reader_during_writes_sees_whole_days(self):
        self.write([item(k, ['BASE']) for k in range(100)])
        self.run_bin('--once')
        stop, bad, counts = [False], [], []

        def reader():
            while not stop[0]:
                r = subprocess.run([str(BIN), '--stats', DAY, *self.opts()], capture_output=True, text=True)
                if r.returncode != 0:
                    bad.append(r.stderr)
                    continue
                c = json.loads(r.stdout)['by_class']
                counts.append(c.get('NewsItem', 0))
                if c.get('SymbolMention', 0) < c.get('NewsItem', 0):
                    bad.append(f"mentions behind items: {c}")
        th = threading.Thread(target=reader)
        th.start()
        for k in range(20):
            self.write([item(1000 + k * 100 + j, ['BURST']) for j in range(100)])
            self.run_bin('--once')
        stop[0] = True
        th.join()
        self.assertEqual(bad, [])
        self.assertTrue(counts and all(b >= a for a, b in zip(counts, counts[1:])), counts)
        self.assertEqual(self.stats()['NewsItem'], 2100)


if __name__ == '__main__':
    unittest.main()
