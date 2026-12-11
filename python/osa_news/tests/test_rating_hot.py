# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The six-way news rating (rating.py), the stock facts (facts.py) and the news hot list (hot.py)."""

import datetime
import json
import os
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # fakes.py, also when run as tests.<name> from python/osa_news
from fakes import temp_data

from osa_news import hot as H
from osa_news import items as I
from osa_news import rating as R
from osa_news.facts import Facts, number

NOW = datetime.datetime(2026, 10, 30, 14, 0, tzinfo=datetime.timezone.utc)


def item(title, summary='', kind='news', minutes=10, symbols=('XYZ',), extra=None, fetched=None):
    return I.make_item('finviz', title, NOW - datetime.timedelta(minutes=minutes), list(symbols), summary=summary,
                       kind=kind, fetched=fetched or NOW, extra=extra)


class RatingGuardTest(unittest.TestCase):
    """The 11/09 misfires: a move over a longer time is not today's move; a non-clinical trial is no trial failure;
    a strong rating in a multi-symbol item belongs to the company its sentence names."""

    def rate(self, title, summary=''):
        return R.rate({'title': title, 'summary': summary, 'kind': 'news'})

    def test_timeframe_moves_dont_count(self):
        for title in ('Intel stock has plunged 45% year to date', 'Intel shares fell 52% this year',
                      'Stock sank 40% since its IPO', 'Shares dropped 60% over the past six months',
                      'Stock is down 70% from its peak', 'Stock soars 300% in 2025'):
            self.assertNotIn(self.rate(title)[1], ('plunge', 'surge'), title)
        self.assertEqual(self.rate('Small cap sinks 45% after data')[1], 'plunge')
        # another sentence of the same item can still carry today's move
        self.assertEqual(self.rate('Down 50% this year', 'Shares sank 40% today after the miss.')[1], 'plunge')

    def test_timeframe_misfires_1109(self):
        # this / last / past week, past N days, from their high, since (bought), a weekday's earlier move
        for title in ('Why Marvell Technology Stock Plunged 28.1% This Week', 'Shares sank 35% last week',
                      'Stock tumbled 40% in the past five sessions', 'Stock down 45% in 3 months',
                      'Micron shares are down 34% from their high', "It's Down 40% Since. Time to Buy?",
                      'Shares fell 30% month to date'):
            self.assertNotIn(self.rate(title)[1], ('plunge', 'surge'), title)
        self.assertEqual(self.rate('Stock plunges 40% since the open')[1], 'plunge')
        # the head (title + first summary sentence) gives the time frame of a summary's plain move
        self.assertNotEqual(self.rate('INTC Stock Down 57% in the Past 6 Months: Should You Exercise Caution?',
                                      "Intel's 56.5% stock plunge, weak Q4 outlook and China headwinds raise concerns.")[1],
                            'plunge')
        self.assertNotEqual(self.rate('Micron Stocks Rebound 8.06% After 18% Crash as Memory Names Bounce',
                                      "Micron trades near 9 times trailing earnings after Thursday's plunge.")[1], 'plunge')
        # a title that says today keeps a plain move today's
        self.assertEqual(self.rate('Stock Market Today: Indexes Rebound from Last Weeks Losses; Nvidia Plunges 30% on a probe')[1], 'plunge')
        # the per-symbol rating reads the head too
        it = R.apply(item('Chip stocks: Acme down 50% this year', 'Acme plunged 40%, Globex in focus.', symbols=('ACME', 'GLBX')))
        self.assertNotEqual(R.rate_for(it, 'ACME', 'Acme Corp')[0], 'down_lot')

    def test_restatement_rule(self):
        r = self.rate('8-K Goosehead Insurance, Inc.: results of operations, restatement',
                      'Item 4.02: Non-Reliance on Previously Issued Financial Statements')
        self.assertEqual(r[:2], ('down_lot', 'restatement / non-reliance'))
        self.assertEqual(self.rate('Goosehead Announces Restatement of Financial Statements')[0], 'down_lot')
        self.assertEqual(self.rate('Acme auditor resigns')[:2], ('dumped', 'auditor resigns'))

    def test_symbol_ratings(self):
        it = R.apply(item('Acme soars 60% after FDA nod; Globex and Initech also in focus', symbols=('ACME', 'GLBX', 'INTK')))
        names = {'ACME': 'Acme Robotics Inc', 'GLBX': 'Globex Corp'}
        self.assertEqual(R.symbol_ratings(it, lambda s: names.get(s, '')), {'GLBX': 'up_little', 'INTK': 'up_little'})
        R.set_symbol_ratings(it, lambda s: names.get(s, ''))
        self.assertEqual((R.gate_rating(it, 'ACME'), R.gate_rating(it, 'GLBX')), ('up_lot', 'up_little'))
        one = R.apply(item('Shares soar 60% after FDA nod', symbols=('ACME',)))
        self.assertEqual(R.symbol_ratings(one, lambda s: ''), {})
        self.assertNotIn('symbol_ratings', R.set_symbol_ratings(one, lambda s: ''))

    def test_trial_needs_clinical_context(self):
        self.assertNotEqual(self.rate('Crude oil pipeline trial halted at refinery')[1], 'trial failure')
        self.assertNotEqual(self.rate('Fraud trial stopped after juror issue')[1], 'trial failure')
        self.assertEqual(self.rate('Phase 2 trial halted after patient deaths')[1], 'trial failure')
        self.assertEqual(self.rate('Biotech fails to meet primary endpoint')[1], 'trial failure')

    def test_sentences(self):
        self.assertEqual(R.sentences('A b. C d!  E;F ? G'), ['A b.', 'C d!', 'E;F ?', 'G'])
        self.assertEqual(R.sentences('ends.'), ['ends.'])
        self.assertEqual(R.sentences(''), [''])

    def test_rate_for_names_the_company(self):
        it = R.apply(item('Acme soars 60% after FDA nod; Globex and Initech also in focus', symbols=('ACME', 'GLBX', 'INTK')))
        self.assertEqual(it['rating_rule'], 'surge')
        self.assertEqual(R.rate_for(it, 'ACME', 'Acme Robotics Inc')[0], 'up_lot')
        r, rule, conf = R.rate_for(it, 'GLBX', 'Globex Corp')
        self.assertEqual((r, rule), ('up_little', 'surge (about another company)'))
        self.assertLessEqual(conf, 0.3)
        self.assertEqual(R.rate_for(it, 'XYZ')[0], 'up_little')
        one = R.apply(item('Shares soar 60% after FDA nod', symbols=('ACME',)))
        self.assertEqual(R.rate_for(one, 'ACME', 'Acme Robotics')[0], 'up_lot')     # one symbol: its own rating

    def test_hot_list_skips_the_other_company(self):
        if True:
            d = temp_data()
            hl = H.HotList(d, facts=Facts(d), clock=lambda: NOW)
            hl.facts.company = lambda s: {'ACME': 'Acme Robotics', 'GLBX': 'Globex Corp'}.get(s, '')
            hl.facts.get = lambda s: {'price': 5.0, 'avg_volume': 2e6}
            it = R.apply(item('Acme soars 60% after FDA nod; Globex in focus', symbols=('ACME', 'GLBX')))
            it['subjects'] = ['ACME', 'GLBX']
            e, why = hl.qualify(it, 'ACME', NOW)
            self.assertIsNotNone(e, why)
            self.assertEqual(e['rating'], 'up_lot')
            e, why = hl.qualify(it, 'GLBX', NOW)
            self.assertIsNone(e)
            self.assertIn('about another company', why)


class StoryGroupTest(unittest.TestCase):
    """Reworded copies of one story (the 11/09 JHX case) are not new hot entries."""

    def test_same_story(self):
        a = 'James Hardie shares jump 25% after record quarter and buyback'
        self.assertTrue(H.same_story(a, 'James Hardie shares jump 25% after record quarter, buyback - Reuters'))
        self.assertTrue(H.same_story(a, 'JHX: James Hardie shares jump 25% after record quarter and buyback'))
        self.assertFalse(H.same_story(a, 'James Hardie to acquire Azek for $8.75 billion'))
        self.assertFalse(H.same_story(a, 'CORRECTION: James Hardie shares jump 25% after record quarter and buyback'))
        self.assertFalse(H.same_story('', a))

    def hotlist(self):
        hl = H.HotList(temp_data(), facts=Facts(temp_data()), clock=lambda: NOW)
        hl.facts.get = lambda s: {'price': 5.0, 'avg_volume': 2e6}
        hl.facts.company = lambda s: ''
        return hl

    def hot_item(self, title, minutes=10, symbols=('XYZ',), apis=None):
        it = R.apply(item(title, minutes=minutes, symbols=symbols))
        if apis:
            it['apis'] = list(apis)
        return it

    def test_copy_is_not_new(self):
        hl = self.hotlist()
        first = hl.add([self.hot_item('XYZ to be acquired by Globex for $12.50 per share in cash', minutes=30)])
        self.assertEqual(len(first), 1)
        copy = self.hot_item('XYZ to be acquired by Globex for $12.50 per share in cash, deal says', minutes=20,
                             apis=('yahoo',))
        self.assertEqual(hl.add([copy]), [])
        self.assertEqual(hl.add([copy]), [])                     # read again: not counted twice
        doc = json.load(open(os.path.join(H.hot_dir(hl.data), 'hot_list.json')))
        self.assertEqual(len(doc['items']), 1)
        self.assertEqual(doc['items'][0]['copies'], 1)
        self.assertIn('yahoo', doc['items'][0]['apis'])
        events = [json.loads(x) for x in open(os.path.join(H.hot_dir(hl.data), 'events.jsonl'))]
        self.assertEqual([e['event'] for e in events], ['hot', 'story_copy'])
        other = self.hot_item('XYZ receives FDA approval for its eye drop', minutes=5)
        self.assertEqual(len(hl.add([other])), 1)                # another story is new

    def test_copy_in_one_batch_and_other_stock(self):
        hl = self.hotlist()
        a = self.hot_item('XYZ to be acquired by Globex for $12.50 per share in cash', minutes=30)
        b = self.hot_item('XYZ to be acquired by Globex for $12.50 per share in cash, reports say', minutes=25)
        c = self.hot_item('ABC to be acquired by Globex for $12.50 per share in cash', minutes=25, symbols=('ABC',))
        new = hl.add([b, a, c])
        self.assertEqual(sorted(e['symbol'] for e in new), ['ABC', 'XYZ'])
        self.assertEqual([e['id'] for e in new if e['symbol'] == 'XYZ'], [a['id']])   # the first published is kept

    def test_old_story_and_off_switch(self):
        hl = self.hotlist()
        hl.settings['max_age_min'] = 24 * 60
        hl.add([self.hot_item('XYZ to be acquired by Globex for $12.50 per share in cash', minutes=600)])
        self.assertEqual(len(hl.add([self.hot_item('XYZ to be acquired by Globex for $12.50 per share in cash today',
                                                   minutes=10)])), 1)   # 10 h apart: past story_hours
        hl2 = self.hotlist()
        hl2.settings['story_hours'] = 0
        hl2.add([self.hot_item('XYZ to be acquired by Globex for $12.50 per share in cash', minutes=30)])
        self.assertEqual(len(hl2.add([self.hot_item('XYZ to be acquired by Globex for $12.50 per share in cash, '
                                                    'deal says', minutes=20)])), 1)


class RatingTest(unittest.TestCase):
    CASES = [
        ('Acme Corp to be acquired by Globex for $12.50 per share in cash', 'explode', 'buyout'),
        ('Initech Solutions to go private in $6.1bn deal', 'explode', 'buyout'),
        ('Zeta Pharma receives FDA approval for its eye drop', 'explode', 'FDA approval'),
        ('Boom Holdings prices $20 million registered direct offering', 'down_lot', 'offering'),
        ('424B5 Boom Holdings Inc', 'down_lot', 'offering'),
        ('424B2 Maple Harbor Bank', 'up_little', 'no rule (neutral)'),
        ('Xandar Imaging cuts full-year guidance, suspends dividend', 'down_lot', 'guidance cut'),
        ('Biotech fails to meet primary endpoint in phase 3 trial', 'down_lot', 'trial failure'),
        ('FDA issues complete response letter for lead drug', 'down_lot', 'FDA CRL'),
        ('Company receives Nasdaq minimum bid price deficiency notice', 'down_lot', 'delisting / going concern'),
        ('Acme Robotics regains compliance with Nasdaq minimum bid price rule', 'up_little', 'regains compliance'),
        ('Company files for Chapter 11 bankruptcy protection', 'dumped', 'bankruptcy'),
        # dilution / late-filer red flags (11/02 WETO)
        ('Wetour Robotics Delays Annual 20-F Filing Briefly', 'dumped', 'late filing'),
        ('Wetour Robotics Delays Annual Report as Audit Remains Incomplete', 'dumped', 'late filing'),
        ('NT 20-F Wetour Robotics Ltd', 'dumped', 'late filing'),
        ('Wetour Robotics Boosts Share Capital to 2 Trillion Shares', 'down_lot', 'authorized share increase'),
        ('Wetour Robotics Shareholders Approve Authorized Capital Increase to US$ 20 Billion', 'down_lot',
         'authorized share increase'),
        ('Acme to increase the number of authorized shares', 'down_lot', 'authorized share increase'),
        ('Wetour Robotics Announces Temporary Pause of ATM Share Sales', 'down_lot', 'ATM program'),
        ('Acme launches $50M at-the-market program', 'down_lot', 'ATM program'),
        ('Shareholders approve 1-for-20 reverse stock split', 'down_lot', 'reverse split approval'),
        ('Acme files annual report on Form 10-K', 'up_little', 'no rule (neutral)'),
        ('Acme Bank opens new ATM network', 'up_little', 'no rule (neutral)'),
        ('Acme Corp files voluntary petition for relief under the Bankruptcy Code', 'dumped', 'bankruptcy'),
        ('8-K Acme Corp: bankruptcy', 'dumped', 'bankruptcy'),
        ('Acme boosts capital spending', 'up_little', 'no rule (neutral)'),
        ('Founder charged by the SEC with securities fraud', 'dumped', 'fraud / charges'),
        ('Volta Motors beats estimates and raises full-year guidance', 'up_lot', 'beat and raise'),
        ('Globex Securities upgrades Volta Motors to Buy', 'up_lot', 'upgrade'),
        ('Positive topline results in pivotal study', 'up_lot', 'pivotal data'),
        ('Startup wins $2 billion contract with the U.S. Army', 'up_lot', 'big deal'),
        ('Globex Securities downgrades Xandar Imaging, lowers price target', 'down_little', 'downgrade'),
        ('Company beats estimates on strong demand', 'up_little', 'beat'),
        ('Zeta Pharma Deadline: ZTPH Investors with Losses in Excess of $100K Have Opportunity', 'down_little', 'law firm ad'),
        ('12 Small Caps With Short Squeeze Potential', 'up_little', 'no rule (neutral)'),
        ('What to watch this week', 'up_little', 'no rule (neutral)'),
        ('Acme Coin Sinks 12% in a Week After Exchange Hack', 'down_little', 'bad words'),
        ('Small cap sinks 45% after data', 'down_lot', 'plunge'),
        ('Orbital Acme Has a $2.4 Billion Backlog, Yet the Stock Fell 38%', 'down_lot', 'plunge'),
        ('Tiny biotech shares double on trial news', 'up_lot', 'surge'),
    ]

    def test_rules(self):
        for title, rating, rule in self.CASES:
            r, why, conf = R.rate({'title': title})
            self.assertEqual((r, why), (rating, rule), title)
            self.assertTrue(0 <= conf <= 1)

    # design rule 11/02: "XYZ seeks FDA approval" and "breakthrough therapy designation" rated explode, "FDA 510(k)
    # clearance" neutral. Only approval / clearance / authorization verbs explode; the steps before are minor.
    FDA_EXPLODE = ['Zeta Pharma receives FDA approval for its eye drop', 'FDA approves Acme Bio\'s lead drug',
                   'Acme Bio wins FDA approval for its lead drug', 'FDA grants approval to Acme Bio drug',
                   'Acme Medical receives FDA 510(k) clearance for its device', 'Acme Medical secures FDA clearance',
                   'Acme Dx receives Emergency Use Authorization for its test', 'Acme Dx granted EUA for test',
                   'CHMP adopts positive opinion for Acme Bio drug', 'Acme Bio granted accelerated approval by FDA',
                   'Acme Bio announces FDA approval of KRAZATI', 'European Commission grants marketing authorization for Acme drug']
    FDA_MINOR = ['XYZ seeks FDA approval for lead drug', 'XYZ receives Breakthrough Therapy Designation from FDA',
                 'XYZ granted FDA Fast Track designation', 'XYZ receives Orphan Drug Designation',
                 'XYZ submits NDA to FDA', 'XYZ files 510(k) submission for its device',
                 'FDA accepts XYZ NDA for priority review', 'XYZ announces PDUFA date of March 3',
                 'XYZ announces positive Type B meeting with FDA', 'XYZ announces FDA alignment on regulatory pathway',
                 'XYZ receives FDA clearance of IND application', 'XYZ receives FDA approval to begin phase 2 trial',
                 'XYZ plans to submit a BLA application next year', 'XYZ files for FDA approval of lead drug']
    FDA_BEARISH = [('XYZ receives complete response letter from FDA', 'down_lot'), ('FDA issues CRL for XYZ drug', 'down_lot'),
                   ('FDA refuses to file XYZ application', 'dumped'), ('XYZ receives refusal to file letter', 'dumped')]

    def test_fda_approval_verbs_explode(self):
        for title in self.FDA_EXPLODE:
            self.assertEqual(R.rate({'title': title})[:2], ('explode', 'FDA approval'), title)

    def test_fda_steps_are_minor(self):
        for title in self.FDA_MINOR:
            r, rule, _ = R.rate({'title': title})
            self.assertEqual(r, 'up_little', title)
            self.assertNotIn(r, R.HOT, title)
            self.assertEqual(rule, 'FDA filing / designation', title)

    def test_fda_crl_and_refuse_to_file_bearish(self):
        for title, rating in self.FDA_BEARISH:
            self.assertEqual(R.rate({'title': title})[0], rating, title)

    def test_non_fda_approval_not_explode(self):
        self.assertNotEqual(R.rate({'title': 'XYZ receives approval from shareholders for merger'})[0], 'explode')
        self.assertEqual(R.rate({'title': 'Shareholders approve 1-for-20 reverse stock split'})[0], 'down_lot')

    def test_every_item_is_rated(self):
        it = item('Acme Corp to be acquired by Globex')
        self.assertEqual((it['rating'], it['rating_rule']), ('explode', 'buyout'))
        self.assertIn(it['rating'], R.RATINGS)

    def test_halts(self):
        news = item('XYZ trading halted (T1 news pending)', kind='halt', extra={'reason': 'T1'})
        self.assertEqual(news['rating'], 'up_little')
        self.assertLess(news['rating_conf'], 0.5)              # no direction: never hot on its own
        sec = item('XYZ trading halted (H10 SEC trading suspension)', kind='halt', extra={'reason': 'H10'})
        self.assertEqual(sec['rating'], 'dumped')

    def test_merge_rerates(self):
        from osa_news.store import Store
        d = temp_data()
        s = Store(os.path.join(d, 'news'), clock=lambda: NOW)
        a = item('Acme announces news')
        s.add([a])
        b = dict(a, summary='Acme to be acquired by Globex for $5 per share in cash', apis=['yahoo'], api='yahoo')
        st = s.add([b])
        self.assertEqual(st['items'][0]['rating'], 'explode')

    def test_stronger(self):
        self.assertEqual(R.stronger('up_little', 'dumped'), 'dumped')
        self.assertEqual(R.stronger('explode', 'dumped'), 'explode')


def write_tables(d, rows):
    folder = os.path.join(d, 'proc', 'stock_market_data')
    os.makedirs(folder, exist_ok=True)
    with open(os.path.join(folder, 'finvizelite_ownership_stock_table_20261030_200025_1.csv'), 'w') as h:
        h.write('Ticker,Market Cap,Shares Outstanding,Shares Float,Short Float,Average Volume,Price,Change,Volume\n')
        for r in rows:
            h.write(','.join(str(x) for x in r) + '\n')


class FactsTest(unittest.TestCase):
    def test_tables_and_numbers(self):
        d = temp_data()
        write_tables(d, [('ACME', 5e8, 5e7, 3e7, '12.5%', 2000000, 12.5, '3.1%', 100000)])
        f = Facts(d).get('acme')
        self.assertEqual(f['price'], 12.5)
        self.assertEqual(f['short_float'], 0.125)
        self.assertEqual(f['float_shares'], 3e7)
        self.assertEqual(Facts(d).get('NONE'), {})
        self.assertIsNone(number('-'))
        self.assertEqual(number('1,234'), 1234.0)

    def test_nightly_cache(self):
        from osa_news.facts import build_cache, runway
        d = temp_data()
        folder = os.path.join(d, 'proc', 'osa_fam', 'fundamentals')
        os.makedirs(folder)
        with open(os.path.join(folder, 'FAMCO.json'), 'w') as h:
            json.dump({'row': {'Cash_Runway_Months': 30.0, 'Float_Shares': 1e8}}, h)
        asked = []

        def info(s):
            asked.append(s)
            if s == 'BAD':
                raise RuntimeError('no')
            return {'total_cash': 12e6, 'operating_cash_flow': -24e6, 'float_shares': 5e6,
                    'runway_months': runway(12e6, -24e6)}
        st = build_cache(d, ['famco', 'BIO', 'BAD'], info=info, rate_per_min=0)
        self.assertEqual(st, {'symbols': 3, 'fam': 1, 'yahoo': 1, 'failed': 1, 'fresh': 0, 'large': 0,
                              'timed_out': False})
        self.assertEqual(asked, ['BIO', 'BAD'])
        f = Facts(d)
        self.assertEqual(f.get('BIO')['runway_months'], 6.0)
        self.assertEqual(f.get('FAMCO')['runway_months'], 30.0)
        self.assertIsNone(runway(1e6, 5e6))
        # a second run resumes: what is fresh is skipped, the failed one is asked again
        asked.clear()
        st = build_cache(d, ['famco', 'BIO', 'BAD'], info=info, rate_per_min=0)
        self.assertEqual((st['fresh'], asked), (2, ['BAD']))
        asked.clear()
        build_cache(d, ['famco', 'BIO', 'BAD'], info=info, rate_per_min=0, fresh_hours=0)
        self.assertEqual(asked, ['BIO', 'BAD'])

    def test_facts_saved_as_it_goes(self):
        from osa_news.facts import build_cache
        d = temp_data()
        path = os.path.join(d, 'news', 'facts', 'facts.json')
        lines, seen = [], []

        def info(s):
            if s == 'S5':           # a Ctrl-C half way: the first saves are on disk
                raise KeyboardInterrupt
            return {'float_shares': 1e6}
        with self.assertRaises(KeyboardInterrupt):
            build_cache(d, [f"S{i}" for i in range(8)], info=info, rate_per_min=0, save_every=2,
                        progress=lines.append, workers=1)
        with open(path) as h:
            seen = sorted(json.load(h)['symbols'])
        self.assertNotIn('S5', seen)
        self.assertIn('S0', seen)                                   # what was read before the Ctrl-C is kept
        asked = []
        build_cache(d, [f"S{i}" for i in range(8)], info=lambda s: asked.append(s) or {'float_shares': 1},
                    rate_per_min=0, save_every=2)
        self.assertEqual(sorted(asked), sorted(set(f"S{i}" for i in range(8)) - set(seen)))

    def test_facts_runway_only_small_caps_in_parallel(self):
        import threading
        from osa_news.facts import build_cache
        d = temp_data()
        write_tables(d, [('BIG', 5e9, 1e8, 9e7, '2%', 5000000, 40.0, '1%', 1),
                         ('TINY', 5e7, 1e7, 8e6, '20%', 900000, 3.0, '5%', 2)])
        asked, threads = [], set()

        def info(s):
            asked.append(s)
            threads.add(threading.get_ident())
            time.sleep(0.01)
            return {'total_cash': 1e6, 'operating_cash_flow': -1.2e7}
        syms = ['BIG', 'TINY'] + [f"N{i}" for i in range(20)]           # N*: not in the tables, cap unknown
        st = build_cache(d, syms, info=info, rate_per_min=0, workers=4)
        self.assertNotIn('BIG', asked)
        self.assertEqual((st['large'], st['yahoo'], len(asked)), (1, 21, 21))
        self.assertGreater(len(threads), 1)
        asked.clear()
        build_cache(d, ['BIG'], info=info, rate_per_min=0, runway_max_cap=0, fresh_hours=0)
        self.assertEqual(asked, ['BIG'])

    def test_facts_bounded_and_locked(self):
        import fcntl
        import threading
        from osa_news.facts import FactsBusy, build_cache
        d = temp_data()
        gate = threading.Event()

        def info(s):
            if s == 'HANG':
                gate.wait(5)                # a request that never answers (released at the end of the test)
                return {'total_cash': 9.0}
            return {'total_cash': 1.0}
        t = time.monotonic()
        st = build_cache(d, ['HANG', 'OK1', 'OK2'], info=info, rate_per_min=0, workers=2, request_timeout=0.5)
        self.assertLess(time.monotonic() - t, 3)
        self.assertEqual((st['yahoo'], st['failed'], st['timed_out']), (2, 1, False))
        st = build_cache(d, ['HANG', 'OK3'], info=info, rate_per_min=0, workers=2, request_timeout=0,
                         max_minutes=1 / 60, fresh_hours=0)
        self.assertTrue(st['timed_out'])
        gate.set()
        with open(os.path.join(d, 'news', 'facts', 'facts.json')) as h:
            self.assertIn('OK3', json.load(h)['symbols'])           # saved before stopping
        with open(os.path.join(d, 'news', 'facts', 'facts.lock'), 'w') as held:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)        # another run holds the lock
            with self.assertRaises(FactsBusy):
                build_cache(d, ['OK1'], info=info, rate_per_min=0)

    def test_facts_rate_is_shared_by_the_workers(self):
        from osa_news.facts import build_cache
        d = temp_data()
        now = [1e9]
        waits = []

        def sleep(sec):
            waits.append(sec)
            now[0] += sec
        build_cache(d, [f"R{i}" for i in range(5)], info=lambda s: {'total_cash': 1.0}, rate_per_min=60, workers=1,
                    clock=lambda: now[0], sleep=sleep)
        self.assertAlmostEqual(sum(waits), 4.0)                         # 5 starts, 1 s apart


class HotTest(unittest.TestCase):
    def setUp(self):
        self.d = temp_data()
        write_tables(self.d, [('BIG', 5e9, 1e8, 9e7, '2%', 5000000, 40.0, '1%', 1),
                              ('THIN', 1e7, 1e6, 8e5, '1%', 20000, 3.0, '0%', 1),
                              ('PENNY', 1e7, 1e7, 1e7, '1%', 900000, 0.4, '0%', 1)])
        self.h = H.HotList(self.d, clock=lambda: NOW + datetime.timedelta(seconds=5))

    def test_qualify_and_write(self):
        good = item('BIG, THIN, PENNY and NEW to be acquired by Mega for $60 per share in cash', symbols=['BIG', 'THIN', 'PENNY', 'NEW'])
        meh = item('Big Corp beats estimates', symbols=['BIG'])
        old = item('Big Corp files for Chapter 11 bankruptcy', minutes=600, symbols=['BIG'])
        new = self.h.add([good, meh, old])
        self.assertEqual({e['symbol'] for e in new}, {'BIG', 'NEW', 'PENNY'})   # thin, not hot, old news out;
        #                                                                 sub-$1 news is kept (news_min_price)
        by = {e['symbol']: e for e in new}
        self.assertEqual(by['NEW']['liquidity'], 'unknown')
        self.assertEqual(by['BIG']['liquidity'], 'ok')
        self.assertEqual(by['BIG']['float_shares'], 9e7)
        self.assertEqual(self.h.add([good]), [])                            # once
        twice = item('Big Corp files for Chapter 11 bankruptcy', symbols=['BIG'])
        self.assertEqual(len(self.h.add([twice, dict(twice)])), 1)          # twice in one batch: once
        listed = H.read_hot(self.d, now=NOW)
        self.assertEqual(len(listed), 4)
        self.assertEqual(H.read_hot(self.d, max_age_min=5, now=NOW), [])   # published 10 min ago
        self.assertEqual(len(H.read_hot(self.d, up_only=True, now=NOW)), 3)
        with open(os.path.join(H.hot_dir(self.d), 'events.jsonl')) as h:
            ev = [json.loads(l) for l in h]
        self.assertEqual(ev[0]['seen_sec'], 600.0)
        self.assertEqual(ev[0]['rated_sec'], 605.0)
        self.assertEqual(len(ev), 4)

    def test_settings_and_keep_hours(self):
        os.makedirs(H.hot_dir(self.d), exist_ok=True)
        with open(os.path.join(H.hot_dir(self.d), 'settings.json'), 'w') as h:
            json.dump({'ratings': ['dumped'], 'bogus': 1}, h)
        h2 = H.HotList(self.d, clock=lambda: NOW)
        self.assertEqual(h2.add([item('Big to be acquired for $9 per share in cash', symbols=['BIG'])]), [])
        self.assertEqual(len(h2.add([item('Big files for Chapter 11', symbols=['BIG'])])), 1)
        later = H.HotList(self.d, clock=lambda: NOW + datetime.timedelta(hours=30))
        later.add([item('Big files Chapter 7', symbols=['BIG'], minutes=-30 * 60 + 5,
                        fetched=NOW + datetime.timedelta(hours=30))])
        titles = [e['title'] for e in H.read_hot(self.d, now=NOW + datetime.timedelta(hours=30))]
        self.assertEqual(titles, ['Big files Chapter 7'])                   # the 30 hour old one pruned


if __name__ == '__main__':
    unittest.main()
