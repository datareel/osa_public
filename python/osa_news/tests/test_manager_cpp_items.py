# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""Parity of the C++ items layer (cpp/osa_managers/news_items.cpp, news_store.cpp) with the Python one (items.py,
rating.py, subject.py, facts.py company names, store.py): the same inputs on both sides, the outputs compared byte for
byte (an item answer of cpp/bin/osa_news_items_selftest is the store line itself). Skipped when the selftest binary
is not built (cmake --build cpp/build --target osa_news_items_selftest).

  - every make_item call the Python API parsers make on tests/fixtures (recorded from the real parsers) and from the
    Alpaca stream frames, replayed into C++
  - hand-made hard cases: html entities, numeric references, Unicode, times (RFC 822, ISO, US dates, epoch ms, DST
    edges), long text cuts, one case per rating rule, halts, case methods
  - merge cases and store sequences (day files, by_symbol files, last_write and stats) in temp folders
  - a real sample: the newest lines of the live store day file (read only), made again and stored on both sides

OSA_NEWS_CPP_LIVE_LINES (default 2000) sets the size of the real sample (0 skips it), OSA_NEWS_CPP_LIVE_DAYS (default 2)
how many of the newest store days it reads from.
"""

from __future__ import annotations

import datetime
import glob
import importlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..'))
sys.path.insert(0, HERE)  # fakes.py, also when run as tests.<name> from python/osa_news
REPO = os.path.dirname(os.path.dirname(os.path.dirname(HERE)))
BIN = os.path.join(os.environ.get('OSA_PROD_REPO') or os.path.expanduser('~/git/osa_prod'), 'cpp', 'bin', 'osa_news_items_selftest')

from fakes import NOW, api, fixture, temp_data  # noqa: E402

from osa_news import items as I  # noqa: E402
from osa_news import rating as R  # noqa: E402
from osa_news import store as S  # noqa: E402
from osa_news import subject as SUBJ  # noqa: E402
from osa_news.facts import Facts  # noqa: E402

NOW_TS = NOW.timestamp()


def dumps(obj) -> str:
    return json.dumps(obj, separators=(',', ':'), ensure_ascii=False)


class Cpp:
    def __init__(self):
        env = dict(os.environ, TZ='America/New_York')
        self.proc = subprocess.Popen(['nice', '-n', '19', BIN], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     env=env, universal_newlines=False)

    def ask(self, req: dict) -> str:
        self.proc.stdin.write((json.dumps(req, ensure_ascii=False) + '\n').encode('utf-8'))
        self.proc.stdin.flush()
        return self.proc.stdout.readline().decode('utf-8').rstrip('\n')

    def close(self):
        self.proc.stdin.close()
        self.proc.wait(10)


def when_json(when):
    if isinstance(when, datetime.datetime):
        if when.tzinfo is None:
            return when.isoformat()
        return {'ts': when.timestamp()}
    return when


def make_req(args, kwargs) -> dict:
    names = ['api', 'title', 'when', 'symbols', 'url', 'summary', 'publisher', 'kind', 'tags', 'fetched', 'extra']
    call = dict(zip(names, args))
    call.update(kwargs)
    req = {'op': 'make_item', 'api': call.get('api'), 'title': call.get('title'),
           'when': when_json(call.get('when')), 'symbols': list(call.get('symbols') or []),
           'url': call.get('url') or '', 'summary': call.get('summary') or '', 'publisher': call.get('publisher') or '',
           'kind': call.get('kind') or 'news'}
    if call.get('tags') is not None:
        req['tags'] = list(call['tags'])
    if call.get('fetched') is not None:
        req['fetched'] = call['fetched'].timestamp()
    if call.get('extra'):
        req['extra'] = call['extra']
    if not isinstance(req['title'], str):
        req['title'] = '' if req['title'] is None else str(req['title'])
    return req


class Recorder:
    """Wraps make_item in every API module (and the stream) and keeps each call with Python's answer."""

    def __init__(self):
        self.calls = []
        self.patches = []

    def __enter__(self):
        real = I.make_item

        def rec(*args, **kwargs):
            out = real(*args, **kwargs)
            self.calls.append((args, kwargs, out))
            return out
        mods = ['osa_news.stream'] + [f"osa_news.apis.{os.path.basename(p)[:-3]}"
                                      for p in glob.glob(os.path.join(HERE, '..', 'osa_news', 'apis', '*.py'))]
        for m in mods:
            mod = importlib.import_module(m)
            if hasattr(mod, 'make_item'):
                p = mock.patch.object(mod, 'make_item', rec)
                p.start()
                self.patches.append(p)
        return self

    def __exit__(self, *exc):
        for p in self.patches:
            p.stop()


@unittest.skipUnless(os.access(BIN, os.X_OK), 'osa_prod not built (osa_news_items_selftest)')
class ItemsParity(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cpp = Cpp()
        cls.cpp.ask({'op': 'set_now', 'now': NOW_TS})
        cls.clock = mock.patch.object(I, 'utc_now', lambda: NOW)
        cls.clock.start()
        cls.sclock = mock.patch.object(S, 'utc_now', lambda: NOW)
        cls.sclock.start()

    @classmethod
    def tearDownClass(cls):
        cls.clock.stop()
        cls.sclock.stop()
        cls.cpp.close()

    def same(self, req, want, what=''):
        got = self.cpp.ask(req)
        self.assertEqual(got, dumps(want), f"{what} {json.dumps(req, ensure_ascii=False)[:300]}")

    # ---- the generated tables ----
    def test_tables_current(self):
        res = subprocess.run([sys.executable, os.path.join(REPO, 'python', 'cpp_headers', 'gen_news_tables.py'), '--check'],
                             stdout=subprocess.PIPE, universal_newlines=True)
        self.assertEqual(res.returncode, 0, res.stdout)

    # ---- every make_item call of the API parsers on the fixtures ----
    def fixture_calls(self):
        T = 'tok-123456'
        ua = {'user_agent': 'Test Operator ops@example.com'}
        from osa_news.httpget import HttpError
        with Recorder() as r:
            api('finviz', [('news_export.ashx', fixture('finviz.csv'))], keys={'FINVIZ_AUTH_TOKEN': T},
                settings={'batch_size': 2}).fetch(['XRX', 'ZTPH', 'BOOM'], since=NOW.replace(day=1))
            api('finviz', [('news_export.ashx', fixture('finviz.csv'))], keys={'FINVIZ_AUTH_TOKEN': T}).fetch(['XRX'])
            api('benzinga', [('api.benzinga.com', fixture('benzinga.json'))], keys={'BENZINGA_API_KEY': T}).fetch(['XRX', 'BOOM', 'ZTPH'])
            api('alpaca', [('data.alpaca.markets', fixture('alpaca.json'))],
                keys={'APCA_API_KEY_ID': 'kid-1234', 'APCA_API_SECRET_KEY': 'sec-1234'}).fetch(['XRX', 'BOOM'])
            api('alpaca', [('data.alpaca.markets', fixture('alpaca.json'))],
                keys={'APCA_API_KEY_ID': 'kid-1234', 'APCA_API_SECRET_KEY': 'sec-1234'}).fetch([])
            api('finnhub', [('finnhub.io', fixture('finnhub.json'))], keys={'FINNHUB_API_KEY': T}).fetch(['XRX'])
            api('alphavantage', [('alphavantage.co', fixture('alphavantage.json'))],
                keys={'ALPHAVANTAGE_API_KEY': T}).fetch(['XRX'])
            api('marketaux', [('marketaux.com', fixture('marketaux.json'))], keys={'MARKETAUX_API_TOKEN': T}).fetch(['XRX', 'BOOM'])
            api('massive', [('/v2/reference/news', fixture('massive_news.json')),
                            ('/benzinga/v2/news', fixture('massive_benzinga.json'))], keys={'MASSIVE_API_KEY': T},
                settings={'sources': ['news', 'benzinga']}).fetch(['XRX'])
            api('nasdaq', [('api.nasdaq.com', fixture('nasdaq.json'))]).fetch(['XRX'])
            data = temp_data()
            api('sec', [('company_tickers.json', fixture('sec_tickers.json')), ('browse-edgar', fixture('sec_current.atom'))],
                settings={**ua, 'forms': ['8-K']}, data=data).fetch()
            api('sec_filings', [('company_tickers.json', fixture('sec_tickers.json')),
                                ('data.sec.gov/submissions/CIK0009770450', fixture('sec_submissions.json'))],
                settings=ua, data=data).fetch(['XRX'], since=NOW.replace(day=1))
            api('wires', [('prnewswire.com', fixture('prnewswire.xml')), ('businesswire', HttpError('HTTP 403')),
                          ('globenewswire', HttpError('HTTP 403'))]).fetch()
            api('nasdaq_halts', [('nasdaqtrader.com', fixture('halts.xml'))]).fetch()
            api('google', [('news.google.com', fixture('google.xml'))]).fetch(['QZSI'])
            from osa_news.stream import parse_alpaca
            parse_alpaca([{'T': 'n', 'headline': 'Boom Holdings soars 45% on buyout talk', 'created_at': '2026-10-30T13:31:02Z',
                           'symbols': ['BOOM', 'brk/b'], 'source': 'benzinga', 'summary': 'Shares &gt; up', 'url': 'u'},
                          {'T': 'success', 'msg': 'authenticated'}])
        return r.calls

    def test_fixture_items(self):
        calls = self.fixture_calls()
        self.assertGreater(len(calls), 30)
        n = 0
        for args, kwargs, out in calls:
            self.same(make_req(args, kwargs), out, 'fixture make_item')
            n += 1
        print(f"\n  fixture make_item calls compared: {n}", file=sys.stderr)

    # ---- hand-made hard cases ----
    HARD_TEXT = [
        'Acme &amp; Co', '&ampx', '&amp', '&AMP;', '&notit; &notin; &not', '&#x80;&#128;&#150;&#0;&#13;&#xD800;&#1114112;',
        '&#99999999999999999999;', '&#x;&#;&#xZ', '&#65&#x42z', '&;&&&;', 'a &unknownentityname; b',
        '&' + 'a' * 40 + ';', '&nbsp;&nbsp x', '&lt;b&gt;bold&lt;/b&gt;', 'Café “quoted” — dash',
        'İstanbul Biotech K', 'Emoji \U0001F680 rockets', 'tabs\tand\nnew\r\nlines\x0b\x0c\x1c\x1f\x85\xa0 end',
        '<p>Para <a href="x">link</a></p> <<double>> <> a < b > c', '<unclosed tag text', 'x' * 450, 'é' * 620,
        ' lead and trail ' + ' ' * 10, 'Q3 results: EPS $1.20 beats; revenue up 12%', '  ', '',
        'ßŉǰ ẞ title', 'O\'Reilly\'s 3rd-quarter vs. o\'neil', 'hello WORLD Hello-World x1b2',
        'ǅungla ǈ ǋ', 'ΣΑΣ σ', 'ＡＢＣ fullwidth', 'DŽ dž ﬃ ﬁ',
    ]
    TIMES = [
        'Fri, 30 Oct 2026 16:05:00 -0400', 'Fri, 30 Oct 2026 16:05:00 GMT', '30 Oct 2026 16:05:00 +0000',
        'Fri, 30 Oct 2026 16:05 EST', 'Fri, 30 Oct 26 16:05:00 PDT', '30-Oct-2026 16:05:00 -0000', 'Oct 30 2026 16:05:00',
        'Fri,30 Oct 2026 16:05:00 +0530', 'Friday, 30 October 2026 4.05.07 +0100', 'Sun, 01 Nov 2026 01:30:00',
        'Sun, 08 Mar 2026 02:30:00', 'Sun, 01 Nov 2026 01:59:59 EDT', '30 Oct 2026 25:00:00', '31 Feb 2026 10:00:00',
        '2026-10-30T13:31:02Z', '2026-10-30T13:31:02.123456Z', '2026-10-30T13:31:02.1234567+00:00', '2026-10-30 13:31:02',
        '2026-10-30', '2026-10-30T13', '2026-10-30T1331', '2026-10-30 09:31:00.500', '2026-11-01 01:30:00',
        '2026-03-08 02:30:00', '2026-03-08 03:30:00', '2026-11-01T01:30:00-05:00', '2026-10-30T13:31:02 +02:00',
        '2026-10-30T13:31:02+05', '2026-10-30T24:00:00', '2026-02-30', '2026-10-30T13:31:02.', '2026-10-30x13:31',
        '10/30/2026 09:31:00', '1/5/2026 9:05:07', '10/30/2026', '10/30/2026  09:31:00', '13/30/2026', 'Oct 30, 2026',
        'oct 30, 2026', 'October 30, 2026', 'Sept 30, 2026', 'May  5,  2026', '30 October 2026 10:00', 'garbage',
        '20261030T133102', ' 2026-10-30T13:31:02Z ', 'Mon, 2 Nov 2026 08:00:00 +9999', 'Mon, 2 Nov 2026 08:00:00 +23:00',
        1793367060, 1793367060123, 1793367060.5, 1793367060.9999996, 0, 1e11, 100000000001, None, '',
    ]

    def test_text_functions(self):
        import html
        for s in self.HARD_TEXT:
            self.same({'op': 'unescape', 's': s}, html.unescape(s), 'unescape')
            for limit in (0, 5, 60, 400, 600):
                self.same({'op': 'clean_text', 's': s, 'limit': limit}, I.clean_text(s, limit), 'clean_text')
            self.same({'op': 'normalize_title', 's': s}, I.normalize_title(s), 'normalize_title')
            self.same({'op': 'tag', 's': s}, I.tag(s), 'tag')
            for op, fn in (('title', str.title), ('islower', str.islower), ('lower', str.lower), ('upper', str.upper),
                           ('strip', str.strip)):
                self.same({'op': op, 's': s}, fn(s), op)
        for title in ('Acme beats - Reuters', 'Acme - beats - Yahoo Finance', 'A - B', 'x - ' + 'y' * 70,
                      'Headline - Pub\n', 'Headline -  Publisher Name Here'):
            self.same({'op': 'normalize_title', 's': title}, I.normalize_title(title), 'normalize_title')
            self.same({'op': 'item_id', 'title': title, 'ts': NOW_TS}, I.item_id(title, NOW), 'item_id')
        syms = ['xrx', ' brk/b ', 'BRK.B', '^GSPC', 'TOOLONGSYMBOL1', '1ABC', 'A', 'ab-c', 'x.y.z', '', None, 'é', 'ß', 'xrx']
        self.same({'op': 'clean_symbols', 'symbols': syms}, I.clean_symbols(syms), 'clean_symbols')

    def test_times(self):
        for t in self.TIMES:
            for eastern in (True, False):
                py = I.parse_time(t, eastern_if_naive=eastern)
                want = py.timestamp() if py is not None else None
                got = json.loads(self.cpp.ask({'op': 'parse_time', 'when': t, 'eastern': eastern}))
                if want is None or got is None:
                    self.assertEqual(got, want, f"parse_time {t!r} eastern={eastern}")
                else:
                    self.assertAlmostEqual(got, want, places=5, msg=f"parse_time {t!r} eastern={eastern}")
            for title in ('Same headline',):
                req = {'op': 'make_item', 'api': 'finviz', 'title': title, 'when': t, 'symbols': ['XRX']}
                self.same(req, I.make_item('finviz', title, t, ['XRX']), f'make_item time {t!r}')
        for ts in (NOW_TS, 1772953200, 1772956800, 1793516400, 1793512800, 1793520000, 0, 1.5):
            self.same({'op': 'et_day', 'ts': ts}, I.et_day(datetime.datetime.fromtimestamp(ts, datetime.timezone.utc)), 'et_day')

    def rule_cases(self) -> list:
        """A title per rating rule built from its pattern's first alternative (where the pattern allows it), and
        sample texts for the good / bad words and the halt codes."""
        texts = [
            'Rosen Law Firm reminds investors who lost money', 'SEC charges CEO with fraud', 'files for bankruptcy',
            'FDA rejects drug', 'auditor resigns', 'delays annual report', 'increase authorized shares',
            'at-the-market offering', 'approves 1-for-10 reverse split', 'agrees to be acquired for $5 per share in cash',
            'complete response letter', 'IND clearance', 'FDA approves Zeta drug', 'submits NDA to the FDA',
            'FDA approval for Zeta', 'short squeeze sends shares up', 'short squeeze candidates list',
            'prices $20 million public offering', 'cuts full-year guidance', 'fails to meet primary endpoint',
            'regains compliance', 'receives Nasdaq deficiency notice', 'shares plunge', 'stock sank 45%',
            'beats estimates and raises guidance', 'positive topline phase 3 data', 'upgraded to buy',
            'wins $2 billion contract', 'partnership with Nvidia', 'stock soars', 'jumps 50%', 'added to the S&P 500',
            'downgrade', 'misses estimates', 'lawsuit filed', 'CEO resigns', 'beats consensus', 'raises price target',
            'announces buyback', 'new contract', 'record growth gains', 'weak loss decline risk', 'nothing here',
            'beat beat miss', 'BEATS ESTIMATES', 'Fraud investigation by law firm', 'fraud class action',
            'Ünïcode böok rises', 'İnvestors with losses', 'stock up 300%',
            'x\u0301fda approves drug', 'a\u203ffda approves', '\u017fhort squeeze', 'raıses guidance',
            # the rule guards (rating.TIMEFRAME / CLINICAL / TRIAL_STRONG and the sentence cut)
            'Intel stock has plunged 45% year to date', 'Intel stock has plunged 45% year-to-date. Shares sank 40% today',
            'Shares sank 40% since January; analysts shrug', 'Stock up 300% in 2025!  Now what?',
            'Crude oil trial halted at the refinery', 'Phase 2 trial halted after patient deaths',
            'Pipeline trial stopped. Fails to meet primary endpoint', 'Stock soars 60% this year', 'Stock soars 60%;this year',
            'Stock soars 60%.\tThis year was rough', 'ends with a dot.', '...  ', 'trial failed in court',
        ]
        for rating, name, pattern, conf in R.RULES:
            texts.append(f"{name} news for the stock")
        return texts

    def test_rating_rules(self):
        n = 0
        for text in self.rule_cases():
            for summary in ('', 'a summary that says beats estimates', 'loss'):
                item = {'title': text, 'summary': summary, 'kind': 'news'}
                want = dict(item)
                R.apply(want)
                self.same({'op': 'rate', 'item': item}, want, 'rate')
                n += 1
        for code in ('H10', 'h4', 'T1', '', 'LUDP', None):
            item = {'title': 'X halted', 'summary': '', 'kind': 'halt', 'extra': {'reason': code}}
            want = dict(item)
            R.apply(want)
            self.same({'op': 'rate', 'item': item}, want, 'rate halt')
        item = {'title': 'no summary key', 'kind': 'news'}
        want = dict(item)
        R.apply(want)
        self.same({'op': 'rate', 'item': item}, want, 'rate')
        # every rule must be reachable from the C++ side the same way: a case per rule where the name matches
        for text in self.rule_cases():
            req = {'op': 'make_item', 'api': 'wires', 'title': text, 'when': '2026-10-30T13:00:00Z', 'symbols': ['XRX'],
                   'summary': text, 'kind': 'press_release', 'publisher': 'PR Newswire'}
            self.same(req, I.make_item('wires', text, '2026-10-30T13:00:00Z', ['XRX'], summary=text,
                                       kind='press_release', publisher='PR Newswire'), 'make_item rule')
        halt_extra = {'reason': 'T1', 'resumed': ''}
        req = {'op': 'make_item', 'api': 'nasdaq_halts', 'title': 'QRTO trading halted (T1 news pending)',
               'when': '10/30/2026 19:50:00', 'symbols': ['QRTO'], 'kind': 'halt', 'tags': ['Halt'], 'extra': halt_extra}
        self.same(req, I.make_item('nasdaq_halts', 'QRTO trading halted (T1 news pending)', '10/30/2026 19:50:00',
                                   ['QRTO'], kind='halt', tags=['Halt'], extra=halt_extra), 'halt item')
        req = {'op': 'make_item', 'api': 'x', 'title': 'bad kind', 'when': '2026-10-30', 'symbols': ['A'], 'kind': 'blog',
               'tags': []}
        self.same(req, I.make_item('x', 'bad kind', '2026-10-30', ['A'], kind='blog', tags=[]), 'kind')
        for t, s in (('', ['A']), ('t', []), ('t', ['1']), ('&nbsp;', ['A'])):
            self.same({'op': 'make_item', 'api': 'x', 'title': t, 'when': '2026-10-30', 'symbols': s},
                      I.make_item('x', t, '2026-10-30', s), 'none')

    def test_merge(self):
        a = I.make_item('finviz', 'Boom Holdings soars', '2026-10-30T13:00:00Z', ['BOOM'], publisher='Benzinga')
        b = I.make_item('alpaca', 'Boom Holdings soars', '2026-10-30T12:59:00Z', ['BOOM', 'XRX'], summary='more',
                        url='https://u', publisher='Reuters', kind='press_release')
        c = I.make_item('sec', 'Boom Holdings soars', '2026-10-30T14:00:00Z', ['BOOM'], kind='filing', tags=['13D'])
        cases = [(a, b), (b, a), (a, a), (a, c), (c, a), ({'id': 'x'}, a), (a, {'id': 'x'}),
                 ({**a, 'summary': None, 'publishers': None}, b), ({**a, 'kind': 'weird'}, {**b, 'kind': 'other'})]
        for old, new in cases:
            out, changed = I.merge(old, new)
            self.same({'op': 'merge', 'old': old, 'new': new}, {'item': out, 'changed': changed}, 'merge')

    # ---- the store ----
    def store_pair(self, items_batches, keep_days=90, max_per_symbol=400, seed=None):
        """Runs the batches through a Python Store and the C++ one in two temp data folders (the same seed files)
        and compares every file and the stats."""
        roots = []
        for side in ('py', 'cpp'):
            d = tempfile.mkdtemp(prefix=f'osa_news_items_{side}_')
            os.makedirs(os.path.join(d, 'news'))
            if seed:
                seed(d)
            roots.append(d)
        py = S.Store(os.path.join(roots[0], 'news'), keep_days, max_per_symbol, clock=lambda: NOW)
        for batch in items_batches:
            want = py.add(json.loads(json.dumps(batch)))
            got = json.loads(self.cpp.ask({'op': 'store_add', 'news_root': os.path.join(roots[1], 'news'),
                                           'keep_days': keep_days, 'max_per_symbol': max_per_symbol, 'items': batch}))
            self.assertNotIn('error', got)
            self.assertEqual((got['new'], got['merged'], got['too_old'], got['symbols']),
                             (want['new'], want['merged'], want['too_old'], sorted(want['symbols'])))
            self.assertEqual([dumps(i) for i in got['items']], [dumps(i) for i in want['items']])
        ws = py.stats()
        gs = json.loads(self.cpp.ask({'op': 'stats', 'news_root': os.path.join(roots[1], 'news')}))
        ws.pop('last_write')
        lw = gs.pop('last_write')
        self.assertEqual(gs, ws)
        self.assertTrue(lw is None or abs(lw - os.path.getmtime(os.path.join(roots[1], 'db', 'news', 'store', 'last_write'))) < 1e-6)
        files = {}
        for k, root in enumerate(roots):
            for p in glob.glob(os.path.join(root, '**', '*'), recursive=True):
                if os.path.isfile(p) and not p.endswith('.lock'):
                    with open(p, 'rb') as handle:
                        files.setdefault(os.path.relpath(p, root), [None, None])[k] = handle.read()
        diff = [f for f, (a, b) in files.items() if a != b]
        self.assertEqual(diff, [], f"files differ: {diff[:5]}")
        for r in roots:
            shutil.rmtree(r)
        return len(files)

    def test_store_sequences(self):
        calls = self.fixture_calls()
        fixture_items = [out for _, _, out in calls if out]
        a = I.make_item('finviz', 'Boom Holdings soars', '2026-10-30T13:00:00Z', ['BOOM'], publisher='Benzinga')
        b = I.make_item('alpaca', 'Boom Holdings soars', '2026-10-30T12:59:00Z', ['BOOM', 'XRX'],
                        summary='Boom Holdings agrees to be acquired ' + 'x' * 300, url='https://u', publisher='Reuters')
        old = I.make_item('finviz', 'Ancient news', '2026-01-02T13:00:00Z', ['BOOM'])
        late = I.make_item('finviz', 'Late night item', '2026-10-31T02:30:00Z', ['XRX', 'BRK.B'])
        batches = [fixture_items[:20], fixture_items[20:], [a], [b, a, old, late], [b], fixture_items[:5] + [None, {}]]

        def seed(d):
            os.makedirs(os.path.join(d, 'db', 'news', 'sec'))
            with open(os.path.join(d, 'db', 'news', 'sec', 'company_tickers.json'), 'wb') as handle:
                handle.write(fixture('sec_tickers.json'))
        n = self.store_pair(batches, seed=seed)
        self.assertGreater(n, 5)
        self.store_pair([fixture_items, fixture_items[::-1]], keep_days=2, max_per_symbol=3, seed=seed)

    def test_store_torn_and_foreign_lines(self):
        """A day file another writer appended to (and a torn last line) is read the same way."""
        a = I.make_item('finviz', 'Boom Holdings soars', '2026-10-30T13:00:00Z', ['BOOM'])
        b = I.make_item('benzinga', 'Boom Holdings soars', '2026-10-30T13:00:00Z', ['BOOM'], summary='s')

        def seed(d):
            day = os.path.join(d, 'db', 'news', 'store', '2026-10-30')
            os.makedirs(day)
            with open(os.path.join(day, 'news.jsonl'), 'w') as handle:
                handle.write(dumps({**a, 'subjects': ['BOOM']}) + '\n' + 'not json\n' + dumps({'no': 'id'}) + '\n{"id":"torn')
        self.store_pair([[b], [a, b]], seed=seed)

    def test_store_big_day_file(self):
        """A day file over the C++ reader's 8 MB piece (news_store.cpp Store::day): lines across the piece
        boundaries, \\r\\n endings, an id written twice (the last line wins), then merges of ids from the start,
        the middle and the end of the file, the same id twice in one batch and new items: the same as Python."""
        base = []
        for k in range(10000):
            t = f'2026-10-30T{10 + k % 10:02d}:{k % 60:02d}:{(k // 60) % 60:02d}Z'
            base.append(I.make_item('finviz', f'Company {k} news item number {k}', t, ['BOOM' if k % 2 else 'XRX'],
                                    summary=('detail %d ' % k) * 300, publisher='Benzinga'))

        def seed(d):
            day = os.path.join(d, 'db', 'news', 'store', '2026-10-30')
            os.makedirs(day)
            with open(os.path.join(day, 'news.jsonl'), 'wb') as handle:
                for k, it in enumerate(base):
                    handle.write(dumps({**it, 'subjects': it['symbols']}).encode() + (b'\r\n' if k % 3 == 0 else b'\n'))
                handle.write(dumps({**base[7], 'subjects': ['XRX'], 'kind': 'pr'}).encode() + b'\n')
            self.assertGreater(os.path.getsize(os.path.join(day, 'news.jsonl')), 9 << 20)

        def again(k, api='alpaca'):
            it = base[k]
            return I.make_item(api, it['title'], it['time'], it['symbols'] + ['BRK.B'], url=f'https://u/{k}',
                               publisher='Reuters')
        fresh = I.make_item('finviz', 'Late night item', '2026-10-31T02:30:00Z', ['XRX'])
        batches = [[again(0), again(7), again(5000), again(9999)],
                   [again(8000), again(8000, 'benzinga'), fresh],
                   [again(0, 'benzinga'), again(5001), fresh]]
        self.store_pair(batches, seed=seed)

    def test_subjects(self):
        data = tempfile.mkdtemp(prefix='osa_news_subj_')
        os.makedirs(os.path.join(data, 'db', 'news', 'sec'))
        with open(os.path.join(data, 'db', 'news', 'sec', 'company_tickers.json'), 'wb') as handle:
            handle.write(fixture('sec_tickers.json'))
        os.makedirs(os.path.join(data, 'screeners', 'sip', 'reports'))
        with open(os.path.join(data, 'screeners', 'sip', 'reports', 'sip_candidates.csv'), 'w') as handle:
            handle.write('Ticker,Company,Close\nGOOG,"Alphabet Inc. Class C",100\nAST,"AST SpaceMobile, Inc.",5\n'
                         'C,Citigroup Inc,50\nXX,"",1\n')
        facts = Facts(data)
        for title, symbols, apis, kind in (
                ('Zdit stock plunges as a search giant cuts its traffic', ['GOOG', 'ZDIT'], ['google'], 'news'),
                ('Alphabet beats estimates', ['GOOG'], ['nasdaq'], 'news'), ('AST SpaceMobile launches', ['AST'], ['yahoo'], 'news'),
                ('Citi (C) shares rise', ['C'], ['yahoo'], 'news'), ('C stock and more', ['C'], ['yahoo'], 'news'),
                ('Xandar Imaging news', ['XRX'], ['yahoo'], 'news'), ('Anything', ['A', 'B'], ['finviz'], 'news'),
                ('Anything', ['A', 'B', 'C'], ['finviz'], 'news'), ('Filing', ['A', 'B', 'C'], ['sec'], 'filing'),
                ('XRX: results (XRX)', ['XRX', 'GOOG'], ['wires'], 'press_release')):
            item = {'title': title, 'symbols': symbols, 'apis': apis, 'kind': kind}
            self.same({'op': 'subjects', 'item': item, 'data': data}, SUBJ.subjects(item, facts.company), 'subjects')
        shutil.rmtree(data)

    # ---- a seeded fuzz of titles / summaries / times ----
    def test_fuzz(self):
        import random
        rnd = random.Random(20261108)
        words = ['FDA', 'approves', 'approval', 'beats', 'estimates', 'raises', 'guidance', 'offering', 'S-3', '424B5',
                 'shares', 'stock', 'jumps', '45%', 'plunges', 'CEO', 'resigns', 'buyout', 'per share in cash', 'Q3',
                 'eps', 'reverse split', 'Nasdaq', 'deficiency', '(NASDAQ: XRX)', 'NYSE: ABC', 'short squeeze', 'halt',
                 'lawsuit', 'Rosen Law', 'investors who lost', 'upgrade', 'to buy', 'price target', 'record', 'growth',
                 'loss', 'weak', '&amp;', '&nbsp;', '&#8217;', '&eacute', '<b>', '</b>', '\u00e9', 'e\u0301', '\u0130',
                 '\u0131', '\u017f', '\u212a', '\u03a3', '\u00df', '\u2014', '\U0001F680', '\t', '\n', '\xa0', '-', ' - ',
                 'Reuters', 'go private', 'tender offer for all', 'FDA clears', 'phase 3', 'topline', 'CRL', 'IND',
                 'Fast Track', 'contract with the U.S. Army', 'multi-billion order', 'soars', 'up 300%', 'down 35%']
        def text(n):
            return ''.join(rnd.choice(words) + rnd.choice(['', ' ', ' ', ', ', '. ', ': ', '_']) for _ in range(n))
        times = self.TIMES + ['2026-10-%02dT%02d:%02d:00Z' % (rnd.randint(1, 31), rnd.randint(0, 23), rnd.randint(0, 59))
                              for _ in range(20)]
        n = 0
        for _ in range(1500):
            title, summary = text(rnd.randint(1, 12)), text(rnd.randint(0, 40))
            when = rnd.choice(times)
            syms = rnd.sample(['XRX', 'boom', 'C', 'brk/b', 'ZTPH', '', 'TOOLONGSYMBOL1'], rnd.randint(1, 3))
            kind = rnd.choice(['news', 'press_release', 'filing', 'halt', 'analyst', 'x'])
            req = {'op': 'make_item', 'api': 'wires', 'title': title, 'when': when, 'symbols': syms,
                   'summary': summary, 'kind': kind, 'publisher': rnd.choice(['', 'PR Newswire'])}
            self.same(req, I.make_item('wires', title, when, syms, summary=summary, kind=kind,
                                       publisher=req['publisher']), 'fuzz make_item')
            self.same({'op': 'normalize_title', 's': title}, I.normalize_title(title), 'fuzz normalize_title')
            for op, fn in (('title', str.title), ('islower', str.islower), ('lower', str.lower), ('upper', str.upper)):
                self.same({'op': op, 's': title}, fn(title), 'fuzz ' + op)
            n += 1
        print(f"\n  fuzz cases: {n}", file=sys.stderr)

    # ---- a real sample from the live store (read only) ----
    def test_live_sample(self):
        lines_wanted = int(os.environ.get('OSA_NEWS_CPP_LIVE_LINES', '2000'))
        live = os.path.expanduser('~/osa_data/db/news/store')
        days = sorted(d for d in os.listdir(live) if len(d) == 10 and os.path.isdir(os.path.join(live, d))) if lines_wanted and os.path.isdir(live) else []
        if not days:
            self.skipTest('no live store here')
        lines = []
        for day in reversed(days[-int(os.environ.get('OSA_NEWS_CPP_LIVE_DAYS', '2')):]):
            with open(os.path.join(live, day, 'news.jsonl'), 'rb') as handle:
                lines = handle.read().splitlines()[-lines_wanted:] + lines
            if len(lines) >= lines_wanted:
                break
        lines = lines[-lines_wanted:]
        remade, n, mism = [], 0, []
        for raw in lines:
            try:
                it = json.loads(raw)
            except ValueError:
                continue
            fetched = I.parse_iso(it.get('fetched')) or NOW
            args = (it.get('api') or 'x', it.get('title') or '', it.get('time'), it.get('symbols') or [])
            kw = dict(url=it.get('url') or '', summary=it.get('summary') or '', publisher=it.get('publisher') or '',
                      kind=it.get('kind') or 'news', tags=None, fetched=fetched, extra=it.get('extra'))
            want = I.make_item(*args, **kw)
            got = self.cpp.ask(make_req(args, kw))
            n += 1
            if got != dumps(want):
                mism.append((raw[:200], got[:200]))
            if want:
                remade.append(want)
        print(f"\n  live sample: {n} items remade, {len(mism)} mismatches", file=sys.stderr)
        self.assertEqual(mism[:3], [])
        # the store on both sides (keep_days large: the sample is days old against the fixed clock)
        live_sec = os.path.expanduser('~/osa_data/db/news/sec/company_tickers.json')
        live_cand = os.path.expanduser('~/osa_data/screeners/sip/reports/sip_candidates.csv')

        def seed(d):
            if os.path.exists(live_sec):
                os.makedirs(os.path.join(d, 'db', 'news', 'sec'))
                shutil.copy(live_sec, os.path.join(d, 'db', 'news', 'sec'))
            if os.path.exists(live_cand):
                os.makedirs(os.path.join(d, 'screeners', 'sip', 'reports'))
                shutil.copy(live_cand, os.path.join(d, 'screeners', 'sip', 'reports'))
        batches = [remade[i:i + 250] for i in range(0, len(remade), 250)]
        self.store_pair(batches, keep_days=400, seed=seed)


if __name__ == '__main__':
    unittest.main()
