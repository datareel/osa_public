# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The calendar branch's input (osa_news.calendar): the official schedules parsed from saved pages (FOMC, BEA, Census,
2026-11-11), Finnhub's earnings and economic calendars and FRED from saved answers, the entry states (status,
surprise, revisions with both sources, postponed / unconfirmed), and the file per scheduled day. No network.
"""

import datetime
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))

from osa_news.calendar import entries as E
from osa_news.calendar import sources as S
from osa_news.httpget import HttpError

HERE = os.path.dirname(os.path.abspath(__file__))
FIX = os.path.join(HERE, 'fixtures', 'calendar')
UTC = datetime.timezone.utc


def page(name):
    with open(os.path.join(FIX, name), encoding='utf-8') as h:
        return h.read()


def at(s):
    return datetime.datetime.strptime(s, '%Y-%m-%dT%H:%M').replace(tzinfo=S.ET).astimezone(UTC)


ECON = {'economicCalendar': [
    {'actual': None, 'country': 'US', 'estimate': 0.3, 'event': 'CPI MoM', 'impact': 'high', 'prev': 0.4,
     'time': '2026-11-13 13:30:00', 'unit': '%'},
    {'actual': None, 'country': 'US', 'estimate': 0.3, 'event': 'Core CPI MoM', 'impact': 'high', 'prev': 0.3,
     'time': '2026-11-13 13:30:00', 'unit': '%'},
    {'actual': 7.4, 'country': 'US', 'estimate': 7.2, 'event': 'JOLTS Job Openings', 'impact': 'medium', 'prev': 7.6,
     'time': '2026-11-04 15:00:00', 'unit': 'M'},
    {'actual': 1.2, 'country': 'DE', 'estimate': 1.0, 'event': 'Inflation Rate YoY', 'impact': 'high', 'prev': 1.1,
     'time': '2026-11-13 07:00:00', 'unit': '%'}]}

EARNINGS = {'earningsCalendar': [
    {'date': '2026-11-12', 'epsActual': None, 'epsEstimate': 1.25, 'hour': 'amc', 'quarter': 3,
     'revenueActual': None, 'revenueEstimate': 2.1e9, 'symbol': 'ACMR', 'year': 2026},
    {'date': '2026-11-10', 'epsActual': 0.55, 'epsEstimate': 0.5, 'hour': 'bmo', 'quarter': 3,
     'revenueActual': 1.0e9, 'revenueEstimate': 0.9e9, 'symbol': 'ZTPH', 'year': 2026}]}


class Pages(unittest.TestCase):
    def test_fomc(self):
        got = S.parse_fomc(page('fomc_20261111.html'))
        dec = [e for e in got if e['name'].startswith('FOMC rate decision') and e['day'].startswith('2026')]
        self.assertEqual(len(dec), 8)
        self.assertEqual(dec[0]['day'], '2026-01-28')            # January 27-28: the decision on the last day
        self.assertEqual((dec[0]['time_et'], dec[0]['importance']), ('14:00', 'high'))
        self.assertIn('with projections', [e for e in dec if e['day'] == '2026-03-18'][0]['name'])   # 17-18*
        mins = [e for e in got if e['name'].startswith('FOMC minutes')]
        self.assertTrue(any(e['day'] == '2026-02-18' for e in mins))

    def test_bea(self):
        got = S.parse_bea(page('bea_20261111.html'), datetime.date(2026, 11, 11))
        gdp = [e for e in got if 'GDP (Second Estimate)' in e['name']][0]
        self.assertEqual((gdp['day'], gdp['time_et'], gdp['importance']), ('2026-11-25', '08:30', 'high'))
        self.assertFalse(any('Experimental Super Intelligence' in e['name'] for e in got))   # an article: left out
        self.assertTrue(all(e['agency'] == 'BEA' for e in got))

    def test_census(self):
        got = S.parse_census(page('census_20261111.html'))
        cs = [e for e in got if e['name'].startswith('Construction Spending')][0]
        self.assertEqual((cs['day'], cs['time_et'], cs['period']), ('2027-01-04', '10:00', 'November 2026'))
        self.assertGreater(len(got), 20)


BLS_ICS = (
    "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:synthetic\r\n"
    "BEGIN:VEVENT\r\nDTSTART;TZID=US-Eastern:20261113T083000\r\nSUMMARY:Consumer Price Index for Oc\r\n tober 2026\r\n"
    "END:VEVENT\r\n"
    "BEGIN:VEVENT\r\nDTSTART:20261204T133000Z\r\nSUMMARY:Employment Situation for November 2026\r\nEND:VEVENT\r\n"
    "BEGIN:VEVENT\r\nDTSTART;VALUE=DATE:20261209\r\nSUMMARY:Job Openings and Labor Turnover Survey\\, October\r\n"
    "END:VEVENT\r\nEND:VCALENDAR\r\n")

BLS_PAGE = """<table><tr><th>Reference Month</th><th>Release Date</th><th>Release Time</th></tr>
<tr><td>October 2026</td><td>Nov. 13, 2026</td><td>08:30 AM</td></tr>
<tr><td>November 2026</td><td>Dec. 10, 2026</td><td>08:30 AM</td></tr></table>"""


class Manual(unittest.TestCase):
    """osa_news.sh calendar set: a manual value always wins, recorded as a revision with source manual."""
    def setUp(self):
        self.out = tempfile.mkdtemp()
        self.store = E.CalendarStore(self.out)
        E.update(self.store, S.parse_bls_ics(BLS_ICS) + S.parse_finnhub_economic(ECON), at('2026-11-12T20:00'),
                 fred_on=True)

    def set(self, *a, now='2026-11-12T21:00', **kw):
        E.append_manual(self.out, E.manual_request(*a, at(now), **kw))
        return E.update(self.store, [], at(now), fred_on=True, manual=E.load_manual(self.out))

    CPI = 'cal:2026-11-13:macro_release:consumer-price-index'

    def test_moved_to_a_new_day_and_time(self):
        self.set('CPI', '2026-11-13', 'moved', to_day='2026-11-20', to_time='10:00')
        old = self.store.load('2026-11-13')[self.CPI]
        self.assertEqual((old['status'], old['moved_to']), ('postponed', '2026-11-20 10:00'))
        new = self.store.load('2026-11-20')['cal:2026-11-20:macro_release:consumer-price-index']
        self.assertEqual((new['status'], new['time_et'], new['time_firm']), ('scheduled', '10:00', 'confirmed'))
        self.assertIn({'field': 'day', 'old': '2026-11-13', 'new': '2026-11-20', 'new_source': 'manual'},
                      [{k: r[k] for k in ('field', 'old', 'new', 'new_source')} for r in new['revisions']])
        self.assertTrue(any(r['field'] == 'time_et' and r['old'] == '08:30' and r['new'] == '10:00'
                            for r in new['revisions']))
        # the sources still list the old day: the manual move wins on every later update, nothing new written
        before = open(self.store.path('2026-11-13')).read()
        E.update(self.store, S.parse_bls_ics(BLS_ICS) + S.parse_finnhub_economic(ECON), at('2026-11-12T22:00'),
                 fred_on=True, manual=E.load_manual(self.out))
        self.assertEqual(self.store.load('2026-11-13')[self.CPI]['status'], 'postponed')
        self.assertEqual(open(self.store.path('2026-11-13')).read(), before)

    def test_postponed_and_cancelled_stay_after_their_time(self):
        self.set('Consumer Price Index', '2026-11-13', 'postponed')
        self.set('Employment Situation', '2026-12-04', 'cancelled')
        E.update(self.store, [], at('2026-12-06T12:00'), fred_on=True, manual=E.load_manual(self.out))
        self.assertEqual(self.store.load('2026-11-13')[self.CPI]['status'], 'postponed')
        jobs = self.store.load('2026-12-04')['cal:2026-12-04:macro_release:employment-situation']
        self.assertEqual(jobs['status'], 'cancelled')
        self.assertEqual(jobs['revisions'][-1]['new_source'], 'manual')

    def test_manual_actual_wins_over_fred_and_finnhub(self):
        self.set('CPI', '2026-11-13', 'actual', actual=0.4, now='2026-11-13T08:40')
        fin = json.loads(json.dumps(ECON))
        fin['economicCalendar'][0]['actual'] = 0.3
        for hh in ('09:45', '16:00'):                    # twice: the other values kept once each
            E.update(self.store, S.parse_finnhub_economic(fin), at('2026-11-13T' + hh), fred_on=True,
                     actuals=lambda e: (0.5, 0.4, 0.1, 'CPIAUCSL'), manual=E.load_manual(self.out))
        cpi = self.store.load('2026-11-13')[self.CPI]
        self.assertEqual((cpi['actual'], cpi['actual_source'], cpi['status']), (0.4, 'manual', 'released'))
        others = sorted((r['old'], r['old_source']) for r in cpi['revisions'] if r['field'] == 'actual')
        self.assertEqual(others, [(0.3, 'finnhub'), (0.5, 'fred:CPIAUCSL')])
        self.assertAlmostEqual(cpi['surprise'], 1.0)    # (0.4 - 0.3) / 0.1

    def test_clear_and_bad_requests(self):
        self.set('CPI', '2026-11-13', 'postponed')
        self.set('CPI', '2026-11-13', 'clear')
        self.assertEqual(self.store.load('2026-11-13')[self.CPI]['status'], 'scheduled')
        for bad in (dict(action='moved', to_day='2026-13-01'), dict(action='actual'), dict(action='later'),
                    dict(action='moved', to_day='2026-11-20', to_time='25:00')):
            with self.assertRaises(ValueError):
                E.manual_request('CPI', '2026-11-13', bad.pop('action'), at('2026-11-12T21:00'), **bad)

    def test_cli_set(self):
        from osa_news.calendar.__main__ import main
        import contextlib, io
        with contextlib.redirect_stdout(io.StringIO()) as o:
            self.assertEqual(main(['set', 'FOMC rate decision', '2026-12-09', '--postponed', '--out', self.out]), 0)
        self.assertEqual(json.loads(o.getvalue())['set']['kind'], 'central_bank')
        got = self.store.load('2026-12-09')['cal:2026-12-09:central_bank:fomc-rate-decision']
        self.assertEqual((got['status'], got['sources']), ('postponed', ['manual']))


class Bls(unittest.TestCase):
    def test_saved_calendar_file(self):
        got = S.parse_bls_ics(BLS_ICS)
        self.assertEqual([(e['name'], e['day'], e['time_et'], e['period']) for e in got], [
            ('Consumer Price Index', '2026-11-13', '08:30', 'October 2026'),        # a folded SUMMARY line
            ('Employment Situation', '2026-12-04', '08:30', 'November 2026'),       # UTC -> ET
            ('Job Openings and Labor Turnover Survey, October', '2026-12-09', '', '')])
        self.assertEqual(got[2]['time_firm'], 'date_only')
        self.assertTrue(all(e['agency'] == 'BLS' and e['source'] == 'bls_file' for e in got))

    def test_saved_release_page_and_folder(self):
        got = S.parse_bls_page(BLS_PAGE, 'Consumer Price Index')
        self.assertEqual([(e['day'], e['time_et'], e['period']) for e in got],
                         [('2026-11-13', '08:30', 'October 2026'), ('2026-12-10', '08:30', 'November 2026')])
        d = tempfile.mkdtemp()
        for n, t in (('bls.ics', BLS_ICS), ('cpi.htm', BLS_PAGE), ('notes.txt', 'x')):
            with open(os.path.join(d, n), 'w') as h:
                h.write(t)
        self.assertEqual(len(S.fetch(None, 'bls_file', None, datetime.date(2026, 11, 12), inputs=d)), 5)
        self.assertEqual(S.fetch(None, 'bls_file', None, datetime.date(2026, 11, 12), inputs=d + '/none'), [])

    def test_bls_and_finnhub_are_one_entry(self):
        store = E.CalendarStore(tempfile.mkdtemp())
        E.update(store, S.parse_bls_ics(BLS_ICS) + S.parse_finnhub_economic(ECON), at('2026-11-12T20:00'), fred_on=False)
        cpi = store.load('2026-11-13')['cal:2026-11-13:macro_release:consumer-price-index']
        self.assertEqual(sorted(cpi['sources']), ['bls_file', 'finnhub_economic'])
        self.assertEqual((cpi['status'], cpi['time_firm'], cpi['period'], cpi['consensus']),
                         ('scheduled', 'confirmed', 'October 2026', 0.3))


class Apis(unittest.TestCase):
    def test_finnhub_earnings(self):
        got = S.parse_finnhub_earnings(EARNINGS)
        acmr = [e for e in got if e['symbol'] == 'ACMR'][0]
        self.assertEqual((acmr['session'], acmr['time_et'], acmr['consensus'], acmr['consensus_source']),
                         ('post', '16:05', 1.25, 'finnhub'))

    def test_finnhub_economic_primary_indicator_is_the_release(self):
        got = S.parse_finnhub_economic(ECON)
        self.assertEqual(len(got), 3)                             # Germany left out
        cpi = [e for e in got if e['name'] == 'Consumer Price Index'][0]
        self.assertEqual((cpi['day'], cpi['time_et'], cpi['consensus'], cpi['prior']), ('2026-11-13', '08:30', 0.3, 0.4))
        core = [e for e in got if e['event'] == 'Core CPI MoM'][0]
        self.assertTrue(core['indicator'])                       # its own entry
        jolts = [e for e in got if e['name'] == 'Job Openings and Labor Turnover Survey'][0]
        self.assertEqual(jolts['actual'], 7400.0)                 # millions -> FRED's thousands

    def test_not_on_plan(self):
        class Http403:
            def get(self, url, headers=None, params=None, timeout=20):
                raise HttpError('HTTP 403 Forbidden from finnhub.io/api/v1/calendar/economic', 403)

        class Keys:
            def get(self, name):
                return 'x'
        with self.assertRaises(S.NotOnPlan):
            S.fetch(Http403(), 'finnhub_economic', Keys(), datetime.date(2026, 11, 11))

    def test_fred_actual_and_typical_move(self):
        obs = [{'value': str(v)} for v in (300.0, 300.9, 301.5, 302.4, 302.7, 303.6, 304.5)]
        a, p, t = S.fred_actual(obs, 'pct_change')
        self.assertAlmostEqual(a, 0.2964, 3)                    # 304.5 / 303.6 - 1
        self.assertAlmostEqual(p, 0.2973, 3)                    # 303.6 / 302.7 - 1
        self.assertGreater(t, 0)


class FredFixes(unittest.TestCase):
    def test_fomc_decision_actual_from_the_target_range(self):
        obs = [{'date': '2026-10-26', 'value': '4.00'}, {'date': '2026-10-28', 'value': '4.00'},
               {'date': '2026-10-29', 'value': '3.75'}, {'date': '2026-10-30', 'value': '3.75'}]
        self.assertEqual(S.fomc_actual(obs, '2026-10-28'), (3.75, 4.0, 0.25))
        self.assertEqual(S.fomc_actual(obs[:2], '2026-10-28'), (None, None, None))     # the day after not out yet
        store = E.CalendarStore(tempfile.mkdtemp())
        fomc = {'kind': 'central_bank', 'name': 'FOMC rate decision', 'agency': 'Federal Reserve', 'day': '2026-10-28',
                'time_et': '14:00', 'time_firm': 'confirmed', 'importance': 'high', 'source': 'fomc'}
        E.update(store, [fomc], at('2026-10-29T12:00'), fred_on=True, actuals=lambda e: (3.75, 4.0, 0.25, 'DFEDTARU'))
        got = store.load('2026-10-28')['cal:2026-10-28:central_bank:fomc-rate-decision']
        self.assertEqual((got['status'], got['actual'], got['actual_source'], got['prior']),
                         ('released', 3.75, 'fred:DFEDTARU', 4.0))
        self.assertAlmostEqual(got['surprise'], -1.0)            # a 25 bp cut against no change: (3.75 - 4) / 0.25

    def test_late_earnings_actual_is_unconfirmed_first(self):
        store = E.CalendarStore(tempfile.mkdtemp())
        E.update(store, S.parse_finnhub_earnings(EARNINGS), at('2026-11-12T23:00'), fred_on=False)
        self.assertEqual(store.load('2026-11-12')['cal:2026-11-12:earnings:acmr']['status'], 'unconfirmed')
        E.update(store, S.parse_finnhub_earnings(EARNINGS), at('2026-11-14T06:00'), fred_on=False)
        self.assertEqual(store.load('2026-11-12')['cal:2026-11-12:earnings:acmr']['status'], 'postponed')

    def test_typical_move_is_the_last_24_changes(self):
        obs = [{'value': str(v)} for v in [100.0, 200.0] + [100.0 + i for i in range(40)]]   # one old big jump
        _, _, t = S.fred_actual(obs, 'level')
        self.assertEqual(t, 1.0)


class FredErrors(unittest.TestCase):
    """The vet's findings (11/13): a FRED failure skips only that entry (logged, asked again next run); an entry
    without data yet is asked again only after FRED_RETRY, not before FRED_LAG, not after FRED_GIVE_UP."""
    def setUp(self):
        self.store = E.CalendarStore(tempfile.mkdtemp())
        self.rows = [{'kind': 'macro_release', 'name': n, 'agency': 'BLS', 'day': d, 'time_et': '08:30',
                      'time_firm': 'confirmed', 'importance': 'high', 'source': 'fred'}
                     for n, d in (('Consumer Price Index', '2026-11-10'), ('Producer Price Index', '2026-11-12'))]

    def test_a_failed_request_skips_only_its_entry(self):
        asked = []

        def actuals(e):
            asked.append(e['name'])
            if e['name'] == 'Consumer Price Index':
                raise HttpError('HTTP 429 Too Many Requests from api.stlouisfed.org', 429)
            return 0.2, 0.3, 0.1, 'PPIFIS'
        with self.assertLogs('osa_news.calendar', 'WARNING') as logs:
            E.update(self.store, self.rows, at('2026-11-12T12:00'), fred_on=True, actuals=actuals)
        self.assertIn('429', logs.output[0])
        self.assertEqual(sorted(asked), ['Consumer Price Index', 'Producer Price Index'])   # the later one too
        self.assertEqual(self.store.load('2026-11-12')['cal:2026-11-12:macro_release:producer-price-index']['actual'], 0.2)
        cpi = self.store.load('2026-11-10')['cal:2026-11-10:macro_release:consumer-price-index']
        self.assertNotIn('cross_checked', cpi)
        self.assertNotIn('fred_asked', cpi)                   # asked again on the next run (no back-off for an error)
        asked.clear()
        E.update(self.store, self.rows, at('2026-11-12T13:00'), fred_on=True, actuals=lambda e: (_ for _ in ()).throw(ValueError('bad JSON')))
        self.assertTrue(self.store.load('2026-11-10'))      # bad JSON: logged, nothing aborted

    def test_back_off_while_fred_has_no_data(self):
        asked = []

        def none(e):
            asked.append(e['name'])
            return None, None, None, ''
        E.update(self.store, self.rows[1:], at('2026-11-12T09:00'), fred_on=True, actuals=none)
        self.assertEqual(asked, [])                         # 30 min after 08:30: under FRED_LAG
        E.update(self.store, self.rows[1:], at('2026-11-12T10:00'), fred_on=True, actuals=none)
        self.assertEqual(asked, ['Producer Price Index'])
        E.update(self.store, self.rows[1:], at('2026-11-12T13:00'), fred_on=True, actuals=none)
        self.assertEqual(len(asked), 1)                     # 3 h later: under FRED_RETRY
        E.update(self.store, self.rows[1:], at('2026-11-12T16:30'), fred_on=True, actuals=none)
        self.assertEqual(len(asked), 2)
        E.update(self.store, self.rows[1:], at('2026-11-27T12:00'), fred_on=True, actuals=none)
        self.assertEqual(len(asked), 2)                     # past FRED_GIVE_UP

    def test_release_dates_survive_one_failed_release(self):
        class Http:
            def get(self, url, headers=None, params=None, timeout=20):
                if params['release_id'] == 10:
                    raise HttpError('HTTP 500 Internal Server Error from api.stlouisfed.org', 500)
                return 200, json.dumps({'release_dates': [{'release_id': params['release_id'], 'date': '2026-12-10'}]}).encode(), {}

        class Keys:
            def get(self, name):
                return 'k'
        with self.assertLogs('osa_news.calendar', 'WARNING'):
            got = S.fetch(Http(), 'fred', Keys(), datetime.date(2026, 11, 12))
        names = {e['name'] for e in got}
        self.assertNotIn('Consumer Price Index', names)
        self.assertIn('Producer Price Index', names)


class Entries(unittest.TestCase):
    def setUp(self):
        self.out = tempfile.mkdtemp()
        self.store = E.CalendarStore(self.out)

    def test_schedule_consensus_cross_check_and_revision(self):
        bea = {'kind': 'macro_release', 'name': 'Consumer Price Index', 'agency': 'BLS', 'day': '2026-11-13',
               'time_et': '08:30', 'time_firm': 'usual_time', 'importance': 'high', 'source': 'fred'}
        fin = S.parse_finnhub_economic(ECON)
        E.update(self.store, [bea] + fin, at('2026-11-12T20:00'), fred_on=True)
        cpi = self.store.load('2026-11-13')['cal:2026-11-13:macro_release:consumer-price-index']
        self.assertEqual((cpi['status'], cpi['consensus'], cpi['consensus_source']), ('scheduled', 0.3, 'finnhub'))
        self.assertEqual(sorted(cpi['sources']), ['finnhub_economic', 'fred'])
        # released: Finnhub says 0.3, FRED's first vintage says 0.5: FRED holds the actual, both kept as a revision
        fin2 = json.loads(json.dumps(ECON))
        fin2['economicCalendar'][0]['actual'] = 0.3
        E.update(self.store, S.parse_finnhub_economic(fin2), at('2026-11-13T09:45'), fred_on=True,
                 actuals=lambda e: (0.5, 0.4, 0.1, 'CPIAUCSL'))
        cpi = self.store.load('2026-11-13')['cal:2026-11-13:macro_release:consumer-price-index']
        self.assertEqual((cpi['status'], cpi['actual'], cpi['actual_source']), ('released', 0.5, 'fred:CPIAUCSL'))
        rev = [r for r in cpi['revisions'] if r['field'] == 'actual'][0]
        self.assertEqual((rev['old'], rev['old_source'], rev['new'], rev['new_source']), (0.3, 'finnhub', 0.5, 'fred:CPIAUCSL'))
        self.assertEqual(cpi['surprise_basis'], '(actual - consensus) / typical move')
        self.assertAlmostEqual(cpi['surprise'], 2.0)            # (0.5 - 0.3) / 0.1
        self.assertEqual(cpi['cross_checked'], 'fred:CPIAUCSL')

    def test_agreeing_sources_make_no_revision(self):
        fin = json.loads(json.dumps(ECON))
        fin['economicCalendar'][0]['actual'] = 0.3
        E.update(self.store, S.parse_finnhub_economic(fin), at('2026-11-13T09:45'), fred_on=True,
                 actuals=lambda e: (0.3005, 0.4, 0.1, 'CPIAUCSL'))
        cpi = self.store.load('2026-11-13')['cal:2026-11-13:macro_release:consumer-price-index']
        self.assertEqual(cpi['revisions'], [])

    def test_postponed_unconfirmed_and_prior_fallback(self):
        census = {'kind': 'macro_release', 'name': 'Advance Monthly Sales for Retail and Food Services', 'agency': 'Census',
                  'day': '2026-11-17', 'time_et': '08:30', 'time_firm': 'confirmed', 'importance': 'high', 'source': 'census'}
        other = {'kind': 'macro_release', 'name': 'Quarterly Services Survey', 'agency': 'Census', 'day': '2026-11-17',
                 'time_et': '10:00', 'time_firm': 'confirmed', 'importance': 'low', 'source': 'census'}
        E.update(self.store, [census, other], at('2026-11-17T15:00'), fred_on=True, actuals=lambda e: (None, None, None, ''))
        got = self.store.load('2026-11-17')
        self.assertEqual(got['cal:2026-11-17:macro_release:advance-monthly-sales-for-retail-and-food-services']['status'],
                         'postponed')                            # an actual source covers it: none came (a shutdown)
        self.assertEqual(got['cal:2026-11-17:macro_release:quarterly-services-survey']['status'], 'unconfirmed')
        # no consensus: surprise = actual - prior (scaled)
        E.update(self.store, [census], at('2026-11-18T10:00'), fred_on=True,
                 actuals=lambda e: (0.6, 0.2, 0.4, 'RSAFS'))
        rs = self.store.load('2026-11-17')['cal:2026-11-17:macro_release:advance-monthly-sales-for-retail-and-food-services']
        self.assertEqual((rs['status'], rs['surprise_basis'], rs['consensus_source']),
                         ('released', '(actual - prior) / typical move', 'none'))
        self.assertAlmostEqual(rs['surprise'], 1.0)

    def test_earnings_surprise_and_the_file_per_day(self):
        E.update(self.store, S.parse_finnhub_earnings(EARNINGS), at('2026-11-12T12:00'), fred_on=False)
        z = self.store.load('2026-11-10')['cal:2026-11-10:earnings:ztph']
        self.assertEqual((z['status'], z['surprise_basis']), ('released', '(actual - consensus) / |consensus|'))
        self.assertAlmostEqual(z['surprise'], 0.1)
        self.assertEqual(self.store.load('2026-11-12')['cal:2026-11-12:earnings:acmr']['status'], 'scheduled')
        lines = open(self.store.path('2026-11-10')).read().splitlines()
        E.update(self.store, S.parse_finnhub_earnings(EARNINGS), at('2026-11-12T13:00'), fred_on=False)
        self.assertEqual(open(self.store.path('2026-11-10')).read().splitlines(), lines)   # unchanged: no new line



class WrapperTest(unittest.TestCase):
    """automate/osa_news.sh calendar as PROD automate/osa_news_calendar.sh: the subcommands (fetch the default,
    others exit 64), --dry-run runs nothing, and one fetch at a time (osa_news_calendar.lock). Never a network call:
    the dry run stops before anything runs and a held lock stops the fetch before the keys or Python."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        repo = os.path.dirname(os.path.dirname(os.path.dirname(HERE)))
        self.script = os.path.join(repo, 'automate', 'osa_news.sh')
        d = self.tmp.name
        self.var = os.path.join(d, 'var')
        self.env = {'PATH': os.environ.get('PATH', '/usr/bin:/bin'), 'HOME': d, 'OSAdata': d, 'OSA_DATA': d,
                    'OSAvar': self.var, 'OSAdb': os.path.join(d, 'db'), 'OSAetc': os.path.join(d, 'etc'),
                    'OSAlogs': os.path.join(d, 'logs'), 'OSA_PUBLIC_REPO': repo, 'OSA_NEWS_CALENDAR_NO_KEYS': '1'}

    def run_sh(self, *args):
        import subprocess
        return subprocess.run(['bash', self.script, 'calendar'] + list(args), env=self.env, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, universal_newlines=True, timeout=60)

    def test_dry_run(self):
        p = self.run_sh('--dry-run')
        self.assertEqual(p.returncode, 0, p.stdout)
        self.assertIn('DRY RUN - would run: python3 -m osa_news.calendar fetch', p.stdout)
        self.assertIn(f"DRY RUN - writes: {os.path.join(self.tmp.name, 'db')}/news/calendar", p.stdout)
        p = self.run_sh('fetch', '--days', '5', '--dry-run')
        self.assertIn('osa_news.calendar fetch --days 5', p.stdout)
        self.assertFalse(os.path.exists(os.path.join(self.var, 'osa_news_calendar.lock')))

    def test_unknown_subcommand(self):
        p = self.run_sh('bogus')
        self.assertEqual(p.returncode, 64)
        self.assertIn('usage: osa_news.sh calendar [--dry-run]', p.stdout)

    def test_one_fetch_at_a_time(self):
        import fcntl
        os.makedirs(self.var)
        with open(os.path.join(self.var, 'osa_news_calendar.lock'), 'w') as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            p = self.run_sh('fetch')
        self.assertEqual(p.returncode, 0, p.stdout)
        self.assertIn('another run holds', p.stdout)
        self.assertNotIn('Traceback', p.stdout)


if __name__ == '__main__':
    unittest.main()
