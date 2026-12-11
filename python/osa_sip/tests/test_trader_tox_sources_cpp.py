# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Parity of the toxicity check's pull sources in C++ (cpp/osa_trader/tox_sources.h; cpp/bin/osa_tox_sources_rules) with
the Python ones (osa_sip/tox_flags.py SecClient + edgar_pull, alpaca_splits, daily_history, headline_pull and the
yahoo_info child osa_sip/yahoo_child.py), which stay the development versions and the reference:
python3 -m unittest tests.test_trader_tox_sources_cpp (from python/osa_sip).

No network on either side: every HTTP request is answered from the same canned routes.
  edgar     the real SEC ticker map (db/news/sec/company_tickers.json, copied), random submissions (forms, dates,
            items, missing / short columns, former names, addresses) and filing texts (HTML with entities, scripts,
            share capital / ATM / bankruptcy / auditor wording, texts over DOC_BYTES, unreadable texts); docs.json
            carried across the calls and compared at the end
  alpaca_splits   random corporate actions answers; the request URLs are compared too
  daily     the real cached Alpaca daily bars (var/osa_sip/cache/htf, read only) as the bars source
  finnhub / alpaca   headline answers built from the real cached headlines, plus failed requests
  yahoo_info      the real child spawn path, with a scratch stand-in for python that prints a canned answer
  Yahoo bars / slot volumes   the trader's Yahoo backups through the child (osa_sip/yahoo_child.py): frames built
            from the real cached 1 minute bars (several days, across the DST change), the child's answer computed by
            its own code on them, then the C++ parse (bars as naive ET) and news_slots._fetch against the C++
            slot_fetch with Alpaca refused (no keys) so the Yahoo half answers
"""

from __future__ import annotations

import datetime
import json
import os
import random
import shutil
import subprocess
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE.parent.parent))
sys.path.insert(0, str(HERE.parents[1] / 'osa_news'))

from osa_sip import tox_flags as T  # noqa: E402
from tests.test_trader_risk_cpp import canon  # noqa: E402

REPO = HERE.parents[2]
PROD_REPO = Path(os.environ.get('OSA_PROD_REPO', Path.home() / 'git' / 'osa_prod'))   # the C++ twin is osa_prod's
BIN = Path(os.environ.get('OSA_TOX_SOURCES_BIN', PROD_REPO / 'cpp' / 'bin' / 'osa_tox_sources_rules'))
REAL = Path(os.environ.get('OSA_TOX_REAL_DATA', Path.home() / 'osa_data'))
TRIALS = int(os.environ.get('OSA_TOX_TRIALS', '200'))
UA = 'OSA parity test osa-test@example.com'
ENV_KEYS = {'APCA_API_KEY_ID': 'test-key-id', 'APCA_API_SECRET_KEY': 'test-secret', 'FINNHUB_API_KEY': 'test-finnhub',
            'OSA_SEC_USER_AGENT': UA}

FORMS = ['8-K', '6-K', '8-K/A', '6-K/A', '10-Q', '10-K', '424B5', '424B3', '424B4', 'S-3', 'NT 10-K', 'SC 13G', 'S-1', '4']
PHRASES = [
    'entered into an At The Market Issuance Sales Agreement', 'an at-the-market offering program',
    'sales of common stock through an "at the market" offering', 'effected a 1-for-25 reverse stock split',
    'approved an increase in the number of authorized shares', 'a reverse split of the issued and outstanding shares',
    'filed a voluntary petition under Chapter 11 of the Bankruptcy Code', 'dismissed BF Borgers CPA PC as its independent registered public accounting firm',
    'engaged a new independent registered public accounting firm', 'substantial doubt about its ability to continue as a going concern',
    'received a deficiency letter from Nasdaq', 'share consolidation', 'the Company&#8217;s ordinary shares', 'AT&amp;T',
    'quarterly results', 'a new product launch', 'Item 3.01 Notice of Delisting', 'warrants exercisable', '&nbsp;&mdash;&nbsp;',
]


class FakeSec(T.SecClient):
    def __init__(self, routes):
        super().__init__(user_agent=UA)
        self.routes = routes

    def get(self, url, limit=None):
        for part, body in self.routes:
            if part in url:
                b = body.encode('utf-8')
                return b if limit is None else b[:limit]
        raise urllib.error.HTTPError(url, 404, 'Not Found', {}, None)


def note(error) -> str:
    return f"{type(error).__name__}: {str(error)[:100]}"


def text_body(r: random.Random) -> str:
    parts = ['<html><head><style>p {x: 1}</style><script>var s = "at the market";</script></head><body>']
    for _ in range(r.randint(1, 12)):
        parts.append(f"<p>{r.choice(PHRASES)}</p>" if r.random() < 0.7 else f"<div>{'x' * r.randint(1, 80)} &amp; more</div>")
    if r.random() < 0.15:
        parts.insert(1, '<p>' + 'filler text ' * 6000 + '</p>')       # past DOC_BYTES: the wording after it is not read
    parts.append('</body></html>')
    return '\n'.join(parts)


def submissions(r: random.Random, today: datetime.date, cik: int):
    n = r.randint(0, 30)
    forms = [r.choice(FORMS) if r.random() < 0.95 else r.choice(FORMS).lower() for _ in range(n)]
    dates = [(today - datetime.timedelta(days=r.randint(-2, 460))).isoformat() if r.random() < 0.97 else r.choice(['', 'bad', None])
             for _ in range(n)]
    accs = [f"000{r.randint(1000000, 9999999)}-{r.randint(10, 26)}-{r.randint(100000, 999999)}" if r.random() < 0.95 else ''
            for _ in range(n)]
    recent = {'form': forms, 'filingDate': dates, 'accessionNumber': accs,
              'primaryDocument': [f"doc{i}.htm" for i in range(n)]}
    if r.random() < 0.8:
        recent['items'] = [r.choice(['', '1.01,9.01', '2.02, 9.01', '3.01', None, '5.02 ,  ,8.01']) for _ in range(n)]
    if n and r.random() < 0.04:
        recent['filingDate'] = dates[:-1]                        # a short column: IndexError
    data = {'cik': cik, 'name': r.choice(['ACME Corp', '', None]), 'filings': {'recent': recent}}
    if r.random() < 0.5:
        data['formerNames'] = [{'name': 'Old ACME Inc'}, {'name': ''}, {'from': 'x'}]
    if r.random() < 0.7:
        data['addresses'] = {'business': {'stateOrCountry': r.choice(['F4', 'NY', 'K3']), 'stateOrCountryDescription': r.choice(['CHINA', '', None]),
                                          'isForeignLocation': r.choice([0, 1, None])},
                             'mailing': {'stateOrCountry': 'E9', 'isForeignLocation': 1}}
        data['stateOfIncorporation'] = r.choice(['DE', 'E9', ''])
    if r.random() < 0.03:
        data = {'name': 'No filings'}
    return data, recent


def run_cpp(calls: list, env: dict) -> list:
    text = ''.join(json.dumps(c) + '\n' for c in calls)
    p = subprocess.run([str(BIN)], input=text, capture_output=True, text=True, timeout=900, env=env)
    if p.returncode != 0:
        raise AssertionError(f"osa_tox_sources_rules exited {p.returncode}: {p.stderr[-500:]}")
    return [json.loads(line) for line in p.stdout.splitlines()]


class ToxSourcesParity(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        if not os.access(BIN, os.X_OK):
            raise AssertionError(f"{BIN} is not built: cmake --build <osa_prod>/cpp/build --target osa_tox_sources_rules")

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.saved = {k: os.environ.get(k) for k in ENV_KEYS}
        os.environ.update(ENV_KEYS)
        self.env = {**os.environ, **ENV_KEYS, 'OSA_DATA': str(self.root / 'nodata'), 'OSAdata': str(self.root / 'nodata')}

    def tearDown(self):
        for k, v in self.saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.tmp.cleanup()

    def roots(self):
        out = {}
        for side in ('py', 'cpp'):
            d = self.root / side
            (d / 'db' / 'news' / 'sec').mkdir(parents=True, exist_ok=True)
            (d / 'news').mkdir(exist_ok=True)
            src = REAL / 'db' / 'news' / 'sec' / 'company_tickers.json'
            if not src.exists():
                src = REAL / 'news' / 'sec' / 'company_tickers.json'
            if src.exists():
                shutil.copy(src, d / 'db' / 'news' / 'sec' / 'company_tickers.json')
            out[side] = d
        return out

    def check(self, want, got, bad, what):
        g = ({'ok': True, 'result': got['result']} if got.get('ok') else {'ok': False, 'note': got.get('note')})
        if canon(want) != canon(g):
            bad.append((what, want, g))

    def test_edgar(self):
        roots = self.roots()
        tick = REAL / 'db' / 'news' / 'sec' / 'company_tickers.json'
        if not (roots['py'] / 'db' / 'news' / 'sec' / 'company_tickers.json').exists():
            self.skipTest('no SEC ticker map on this node')
        data = json.loads(tick.read_text()) if tick.exists() else {}
        rows = list(data.values()) if isinstance(data, dict) else data
        rnd = random.Random(11)
        rows = rnd.sample(rows, min(len(rows), TRIALS))
        py_docs, calls, wants = {}, [], []
        for k, row in enumerate(rows):
            r = random.Random(k)
            ticker = str(row['ticker']).upper() if r.random() < 0.95 else 'ZZZQX'
            today = datetime.date(2026, 11, 18) - datetime.timedelta(days=r.randint(0, 40))
            cik = int(row['cik_str'])
            sub, recent = submissions(r, today, cik)
            routes = [] if r.random() < 0.04 else [[f"CIK{cik:010d}.json", json.dumps(sub)]]
            for i, acc in enumerate(recent['accessionNumber']):
                if acc and r.random() < 0.9:
                    routes.append([f"/{cik}/{acc.replace('-', '')}/doc{i}.htm", text_body(r)])
            sec = FakeSec(routes)
            try:
                want = {'ok': True, 'result': T.edgar_pull(sec, ticker, roots['py'] / 'news', today, py_docs, float('inf'))}
            except Exception as error:      # noqa: BLE001
                want = {'ok': False, 'note': note(error)}
            wants.append(json.loads(json.dumps(want)))
            calls.append({'source': 'edgar', 'ticker': ticker, 'today': today.isoformat(), 'news_root': str(roots['cpp'] / 'news'),
                          'data_dir': str(roots['cpp']), 'routes': routes})
        # a last pull that answers (not a registrant): it saves docs.json, with the texts of failed pulls kept in
        # memory as Python keeps them
        wants.append({'ok': True, 'result': T.edgar_pull(FakeSec([]), 'ZZZQX', roots['py'] / 'news', datetime.date(2026, 11, 18), py_docs, 0)})
        calls.append({'source': 'edgar', 'ticker': 'ZZZQX', 'today': '2026-11-18', 'news_root': str(roots['cpp'] / 'news'),
                      'data_dir': str(roots['cpp']), 'routes': []})
        got = run_cpp(calls, self.env)
        bad, flags = [], {}
        for c, w, g in zip(calls, wants, got):
            self.check(w, g, bad, c['ticker'])
            for f in (w.get('result') or {}).get('filings') or []:
                for x in f.get('flags') or []:
                    flags[x] = flags.get(x, 0) + 1
        cpp_docs = json.loads((roots['cpp'] / 'db' / 'news' / 'tox_flags' / 'docs.json').read_text())
        if canon(cpp_docs) != canon(py_docs):
            bad.append(('docs.json', len(py_docs), len(cpp_docs)))
        print(f"\nedgar pull parity: {len(calls)} pulls, {len(py_docs)} texts, flags {flags}, {len(bad)} differences", file=sys.stderr)
        self.assertEqual(len(bad), 0, json.dumps(bad[:2], default=str)[:4000])

    def test_alpaca_splits(self):
        import osa_news.bars as B
        roots = self.roots()
        real_get = B._get
        calls, wants, urls = [], [], []
        try:
            for k in range(TRIALS):
                r = random.Random(1000 + k)
                today = datetime.date(2026, 11, 18) - datetime.timedelta(days=r.randint(0, 300))
                rs = []
                for _ in range(r.choice([0, 0, 1, 1, 2, 4])):
                    rs.append({'symbol': 'ABC', 'ex_date': r.choice([(today - datetime.timedelta(days=r.randint(0, 400))).isoformat(), None, '2026-01-02T00:00:00Z']),
                               'new_rate': r.choice([1, 1.0, 2, None]), 'old_rate': r.choice([25, 10.0, 8, 0.5]),
                               'process_date': today.isoformat()})
                doc = r.choice([{'corporate_actions': {'reverse_splits': rs}}, {'corporate_actions': {'reverse_splits': rs}},
                                {'corporate_actions': {}}, {}, {'next_page_token': None, 'corporate_actions': {'reverse_splits': rs, 'forward_splits': []}}])
                body = json.dumps(doc)
                seen = []

                def fake(url, q, keys, timeout, opener, body=body, seen=seen):
                    import urllib.parse
                    seen.append(f"{url}?{urllib.parse.urlencode(q)}")
                    return json.loads(body)
                B._get = fake
                ticker = r.choice(['ABC', 'BRK.B', 'X'])
                try:
                    want = {'ok': True, 'result': T.alpaca_splits(ticker, today)}
                except Exception as error:  # noqa: BLE001
                    want = {'ok': False, 'note': note(error)}
                wants.append(json.loads(json.dumps(want)))
                urls.append(seen)
                calls.append({'source': 'alpaca_splits', 'ticker': ticker, 'today': today.isoformat(), 'news_root': str(roots['cpp'] / 'news'),
                              'data_dir': str(roots['cpp']), 'routes': [['corporate-actions', body]]})
        finally:
            B._get = real_get
        got = run_cpp(calls, self.env)
        bad = []
        for c, w, g, u in zip(calls, wants, got, urls):
            self.check(w, g, bad, c['ticker'])
            if u != g.get('urls'):
                bad.append(('url', u, g.get('urls')))
        print(f"\nalpaca splits parity: {len(calls)} answers, {len(bad)} differences", file=sys.stderr)
        self.assertEqual(len(bad), 0, json.dumps(bad[:2], default=str)[:4000])

    def test_daily(self):
        import osa_news.bars as B
        htf = REAL / 'var' / 'osa_sip' / 'cache' / 'htf'
        files = sorted(htf.glob('*/*.json')) if htf.exists() else []
        if not files:
            self.skipTest('no cached daily bars on this node')
        rnd = random.Random(5)
        files = rnd.sample(files, min(len(files), TRIALS))
        real_many = B.alpaca_bars_many
        calls, wants = [], []
        try:
            for k, f in enumerate(files):
                r = random.Random(2000 + k)
                doc = json.loads(f.read_text())
                sym = f.stem
                today = datetime.date.fromisoformat(f.parent.name) - datetime.timedelta(days=r.choice([0, 0, 0, 1, 5, 40]))
                canned = {'1Day': {sym: doc['daily']} if r.random() < 0.95 else {}, '1Hour': {sym: doc['m60']}}
                roots = {s: self.root / f"daily{k}" / s for s in ('py', 'cpp')}
                for d in roots.values():
                    (d / 'news').mkdir(parents=True)

                def fake(symbols, start, end=None, feed='sip', timeout=8, secrets=None, opener=None, timeframe='1Min',
                         adjustment='raw', max_pages=200, canned=canned):
                    by = canned.get(timeframe) or {}
                    return {s: by[s] for s in symbols if s in by}
                B.alpaca_bars_many = fake
                try:
                    want = {'ok': True, 'result': T.daily_history(sym, today, roots['py'])}
                except Exception as error:  # noqa: BLE001
                    want = {'ok': False, 'note': note(error)}
                wants.append(json.loads(json.dumps(want)))
                calls.append({'source': 'daily', 'ticker': sym, 'today': today.isoformat(), 'news_root': str(roots['cpp'] / 'news'),
                              'data_dir': str(roots['cpp']), 'canned': canned})
        finally:
            B.alpaca_bars_many = real_many
        got = run_cpp(calls, self.env)
        bad = []
        for c, w, g in zip(calls, wants, got):
            self.check(w, g, bad, (c['ticker'], c['today']))
        print(f"\ndaily history parity: {len(calls)} real symbol days, {len(bad)} differences", file=sys.stderr)
        self.assertEqual(len(bad), 0, json.dumps(bad[:2], default=str)[:4000])

    def test_headlines(self):
        from osa_news import apis
        from osa_news.apis.framework import BASE_DEFAULTS
        from osa_news.cpp_child import _FakeHttp
        cache = REAL / 'db' / 'news' / 'tox_flags'
        heads = []
        for f in sorted(cache.glob('*.json'))[:400] if cache.exists() else []:
            try:
                d = json.loads(f.read_text())
            except ValueError:
                continue
            for name in ('alpaca', 'yahoo', 'finnhub'):
                heads += [h for h in (d.get(name) or {}).get('headlines') or [] if h.get('title')]
        if not heads:
            heads = [{'time': '2026-11-10T17:05:39Z', 'title': 'A headline'}]
        roots = self.roots()
        now = datetime.datetime(2026, 11, 18, 15, 0, tzinfo=datetime.timezone.utc)
        real_get = apis.get
        calls, wants = [], []
        try:
            for k in range(TRIALS):
                r = random.Random(3000 + k)
                name = r.choice(['finnhub', 'alpaca'])
                ticker = r.choice(['ABC', 'XYZ', 'BRK.B'])
                pick = r.sample(heads, min(len(heads), r.randint(0, 8)))
                if name == 'finnhub':
                    body = [{'headline': h['title'], 'datetime': int(datetime.datetime.fromisoformat(h['time'].replace('Z', '+00:00')).timestamp())
                             if r.random() < 0.9 else r.choice([0, None]), 'related': ticker, 'source': 'X', 'url': 'https://e.x/a', 'summary': ''}
                            for h in pick]
                    routes = [['finnhub.io', json.dumps(body if r.random() < 0.9 else {'error': 'API limit reached'})]]
                else:
                    body = {'news': [{'headline': h['title'], 'created_at': h['time'], 'symbols': r.choice([[ticker], [ticker, 'OTH'], ['OTH']]),
                                      'source': r.choice(['benzinga', 'Globe']), 'url': 'https://e.x/b'} for h in pick], 'next_page_token': None}
                    routes = [['v1beta1/news', json.dumps(body if r.random() < 0.9 else {'message': 'forbidden'})]]
                if r.random() < 0.08:
                    routes = []

                files = []                   # _FakeHttp answers from fixture files
                for j, (part, body) in enumerate(routes):
                    fp = self.root / f"route{k}_{j}.json"
                    fp.write_text(body)
                    files.append([part, str(fp)])

                def fake_get(n, data=None, files=files):
                    cls = apis.api_class(n)
                    api = cls(settings={**BASE_DEFAULTS, **cls.DEFAULTS}, data=str(roots['py']), clock=lambda: now)
                    api._http = _FakeHttp(files, api.secret_values())
                    return api
                apis.get = fake_get
                try:
                    want = {'ok': True, 'result': T.headline_pull(name, ticker, now)}
                except Exception as error:  # noqa: BLE001
                    want = {'ok': False, 'note': note(error)}
                wants.append(json.loads(json.dumps(want)))
                calls.append({'source': name, 'ticker': ticker, 'today': '2026-11-18', 'news_root': str(roots['cpp'] / 'news'),
                              'data_dir': str(roots['cpp']), 'routes': routes, 'now_utc': now.timestamp()})
        finally:
            apis.get = real_get
        got = run_cpp(calls, self.env)
        bad, n_items = [], 0
        for c, w, g in zip(calls, wants, got):
            n_items += len((w.get('result') or {}).get('headlines') or [])
            self.check(w, g, bad, (c['source'], c['ticker']))
        print(f"\nheadline pull parity: {len(calls)} pulls, {n_items} headlines, {len(bad)} differences", file=sys.stderr)
        self.assertEqual(len(bad), 0, json.dumps(bad[:2], default=str)[:4000])

    @unittest.skip("the Yahoo child is osa_prod's python/osa_yahoo (DEV has no yfinance child): its parity is osa_prod's "
                   "automate/tests/run_osa_market_reader_tests.sh (yahoo_child.h against python/osa_yahoo)")
    def test_yahoo_child(self):
        roots = self.roots()
        cache = REAL / 'db' / 'news' / 'tox_flags'
        answers = []
        for f in sorted(cache.glob('*.json'))[:50] if cache.exists() else []:
            try:
                y = json.loads(f.read_text()).get('yahoo_info')
            except ValueError:
                continue
            if y:
                y = {k: v for k, v in y.items() if k != 'time'}
                answers.append(y)
        answers += [{'ok': False, 'fund': {}, 'note': 'no Yahoo quote summary'}, {'error': 'HTTPError: HTTP Error 429: Too Many Requests'},
                    {'error': 'no type here'}]
        fake = self.root / 'fakepy'
        fake.write_text('#!/bin/sh\n# stand-in for python: -m osa_sip.yahoo_child yahoo_info TICKER\ncat "$FAKE_DIR/$4.json"\n')
        fake.chmod(0o755)
        calls, wants = [], []
        for i, a in enumerate(answers):
            t = f"T{i}"
            (self.root / f"{t}.json").write_text(json.dumps(a))
            if 'error' in a:
                e = a['error']
                want = {'ok': False, 'note': e if ': ' in e else f"RuntimeError: {e}"}
            else:
                want = {'ok': True, 'result': a}
            wants.append(want)
            calls.append({'source': 'yahoo_info', 'ticker': t, 'today': '2026-11-18', 'news_root': str(roots['cpp'] / 'news'), 'data_dir': str(roots['cpp'])})
        got = run_cpp(calls, {**self.env, 'OSA_PYTHON': str(fake), 'FAKE_DIR': str(self.root)})
        bad = []
        for c, w, g in zip(calls, wants, got):
            self.check(w, g, bad, c['ticker'])
        print(f"\nyahoo_info child: {len(calls)} answers, {len(bad)} differences", file=sys.stderr)
        self.assertEqual(len(bad), 0, json.dumps(bad[:2], default=str)[:4000])


    def _frames(self, n):
        """5 minute ET frames from the real cached 1 minute bars: 1-5 consecutive cached days of one symbol."""
        import pandas as pd
        from osa_sip import bar_cache, mtf_matrix
        root = REAL / 'var' / 'osa_sip' / 'cache' / 'bars1m'
        days = sorted(p.name for p in root.glob('*') if p.is_dir()) if root.exists() else []
        if not days:
            self.skipTest('no cached 1 minute bars on this node')
        rnd = random.Random(9)
        out = []
        while len(out) < n:
            i = rnd.randrange(len(days))
            pick = days[i:i + rnd.randint(1, 5)]
            syms = sorted(p.stem for p in (root / pick[0]).glob('*.json'))
            if not syms:
                continue
            sym = rnd.choice(syms)
            parts = []
            for d in pick:
                f = mtf_matrix._rows_frame(bar_cache.read(REAL, d, sym))
                if f is not None and len(f):
                    parts.append(f)
            if not parts:
                continue
            m1 = pd.concat(parts)
            m1 = m1[~m1.index.duplicated()]
            idx = m1.index.tz_localize('America/New_York', ambiguous='NaT', nonexistent='NaT') if m1.index.tz is None else m1.index
            m1 = m1[~idx.isna()].set_axis(idx[~idx.isna()])
            df = m1.resample('5min').agg({'Open': 'first', 'High': 'max', 'Low': 'min', 'Close': 'last', 'Volume': 'sum'}).dropna(subset=['Close'])
            df['Volume'] = df['Volume'].astype('int64')
            out.append((sym, df))
        return out

    def _fake_python(self):
        fake = self.root / 'fakepy'
        fake.write_text('#!/bin/sh\n# stand-in for python: -m osa_sip.yahoo_child MODE SYMBOL ...\ncat "$FAKE_DIR/$3_$4.json"\n')
        fake.chmod(0o755)
        return fake

    @unittest.skip("the Yahoo child is osa_prod's python/osa_yahoo (DEV has no yfinance child): its parity is osa_prod's "
                   "automate/tests/run_osa_market_reader_tests.sh (yahoo_child.h against python/osa_yahoo)")
    def test_yahoo_bars(self):
        import pandas as pd
        from osa_sip import yahoo_child
        frames = self._frames(min(TRIALS, 120))
        fake = self._fake_python()
        calls, wants = [], []
        for k, (sym, df) in enumerate(frames):
            r = random.Random(4000 + k)
            t = f"Y{k}"
            kind = r.choices(['ok', 'empty', 'raise'], [0.9, 0.05, 0.05])[0]

            class P:
                def history(self, symbol, period, interval, prepost=False, kind=kind, df=df):
                    if kind == 'raise':
                        raise RuntimeError('price history failed')
                    return df if kind == 'ok' else pd.DataFrame()
            try:
                ans = yahoo_child.bars(t, '5d', '5m', provider=P())
            except Exception as error:      # noqa: BLE001
                ans = {'error': f"{type(error).__name__}: {error}"}
            (self.root / f"bars_{t}.json").write_text(json.dumps(yahoo_child._clean(ans)))
            if kind == 'ok':
                et = df.index.tz_convert('America/New_York')
                want = [[ts.strftime('%Y-%m-%dT%H:%M:%S'), float(x.Open), float(x.High), float(x.Low), float(x.Close), float(x.Volume)]
                        for ts, x in zip(et, df.itertuples())]
            else:
                want = None
            wants.append({'ok': True, 'result': want})
            calls.append({'fn': 'yahoo_child.bars', 'args': {'symbol': t, 'period': '5d', 'interval': '5m'}})
        got = run_cpp(calls, {**self.env, 'OSA_PYTHON': str(fake), 'FAKE_DIR': str(self.root)})
        bad, n = [], 0
        for c, w, g in zip(calls, wants, got):
            n += len(w['result'] or [])
            if canon(w) != canon({'ok': g.get('ok'), 'result': g.get('result')}):
                bad.append((c['args']['symbol'], str(w)[:300], str(g)[:300]))
        print(f"\nyahoo bars backup: {len(calls)} frames, {n} bars, {len(bad)} differences", file=sys.stderr)
        self.assertEqual(len(bad), 0, json.dumps(bad[:2], default=str)[:4000])

    @unittest.skip("the Yahoo child is osa_prod's python/osa_yahoo (DEV has no yfinance child): its parity is osa_prod's "
                   "automate/tests/run_osa_market_reader_tests.sh (yahoo_child.h against python/osa_yahoo)")
    def test_yahoo_slots(self):
        import types
        import pandas as pd
        from osa_sip import yahoo_child
        from osa_sip.broker import news_slots
        frames = self._frames(min(TRIALS, 120))
        fake = self._fake_python()
        for k in ('APCA_API_KEY_ID', 'APCA_API_SECRET_KEY'):
            os.environ.pop(k, None)             # Alpaca refused: the Yahoo half answers
        env = {k: v for k, v in self.env.items() if k not in ('APCA_API_KEY_ID', 'APCA_API_SECRET_KEY')}
        real_yf = sys.modules.get('yfinance')
        calls, wants = [], []
        try:
            for k, (sym, df) in enumerate(frames):
                r = random.Random(5000 + k)
                t = f"S{k}"
                kind = r.choices(['ok', 'empty', 'raise'], [0.85, 0.08, 0.07])[0]

                class Tk:
                    def __init__(self, symbol):
                        pass

                    def history(self, period=None, interval=None, prepost=False, timeout=None, kind=kind, df=df):
                        if kind == 'raise':
                            raise ConnectionError('yahoo down')
                        return df if kind == 'ok' else pd.DataFrame()
                fake_yf = types.SimpleNamespace(Ticker=Tk)
                sys.modules['yfinance'] = fake_yf
                lo, hi = df.index[0], df.index[-1]
                start = (lo + (hi - lo) * r.uniform(0, 0.6)).to_pydatetime()
                end = None if r.random() < 0.4 else (lo + (hi - lo) * r.uniform(0.6, 1.1)).to_pydatetime()
                period = r.choice(['1mo', '1d'])
                rows, src = news_slots._fetch(t, start, end, period)
                wants.append({'ok': True, 'result': [[[d.isoformat(), v] for d, v in rows], src]})
                try:
                    ans = yahoo_child.slot(t, period, start.isoformat(), end.isoformat() if end else None, yf=fake_yf)
                except Exception as error:  # noqa: BLE001
                    ans = {'error': f"{type(error).__name__}: {error}"}
                (self.root / f"slot_{t}.json").write_text(json.dumps(yahoo_child._clean(ans)))
                calls.append({'fn': 'alpaca_data.slot_fetch', 'args': {'ticker': t, 'start_utc': start.timestamp(),
                                                                        'end_utc': end.timestamp() if end else None, 'period': period}})
        finally:
            if real_yf is not None:
                sys.modules['yfinance'] = real_yf
            else:
                sys.modules.pop('yfinance', None)
        got = run_cpp(calls, {**env, 'OSA_PYTHON': str(fake), 'FAKE_DIR': str(self.root)})
        bad, n, srcs = [], 0, {}
        for c, w, g in zip(calls, wants, got):
            n += len(w['result'][0])
            srcs[w['result'][1][:40]] = srcs.get(w['result'][1][:40], 0) + 1
            if canon(w) != canon({'ok': g.get('ok'), 'result': g.get('result')}):
                bad.append((c['args']['ticker'], str(w)[:300], str(g)[:300]))
        print(f"\nyahoo slot volumes: {len(calls)} fetches, {n} rows, sources {srcs}, {len(bad)} differences", file=sys.stderr)
        self.assertEqual(len(bad), 0, json.dumps(bad[:2], default=str)[:4000])

if __name__ == '__main__':
    unittest.main()
