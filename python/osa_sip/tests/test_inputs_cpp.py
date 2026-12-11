# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The SIP run's inputs gather in C++ (cpp/bin/osa_sip_inputs, osa_sip/inputs_cpp.py) against the Python gather
(run_inputs.export_snapshot), offline:

  - Fixture: a fake data folder (news database, hot list, Finviz profile table, regression corrections with history
    copies and a human override, a TAM report) and a snapshot recorded the way a live run records it (the profile
    from FinvizProfileProvider, Yahoo's info for the ticker the table lacks from yfinance's own parser on recorded
    answers, the news from NewsStackProvider): every file of the C++ folder byte-equal to Python's. Covers requested
    tickers without bars, gainers and news hot picks, an Alpaca outage (Yahoo daily bars, tz-aware news), too few
    daily bars, a history error, halt notices, ties, non-ASCII text, a symbol with no news, a Yahoo refusal.
  - DST and the anchor runs: meta now_ns / now_wall_ns / phase at 04:00, 09:30, 16:00, 20:00 and around both DST
    changes; news aged across the fall-back night (recorded news) equal to Python.
  - Finviz 429 / timeout (no fresh profile table): no profile fields, the run still gathered.
  - Profile feeds (fake feed scripts): the fallback fills only what Finviz left empty, in registry order; a test feed
    is diffed and never merged; a slow feed is killed at its limit, a crash / bad JSON / missing script skipped; the
    keys reach a feed only through its environment; no registry = the yahoo feed (a fake one at its path); the yahoo
    feed's own lookup on a fake provider (time limit, cache never written in a shadow).
  - The switch and the runner: python / missing = nothing runs; shadow = a scratch folder + inputs_parity.jsonl +
    inputs_parity_latest.txt while osa_sip_run publishes from Python's folder; cpp = osa_sip_run publishes from the C++
    folder; a gather past its time budget is stopped and never fails the run.
  - Recorded production snapshots (read-only; skipped without them): the C++ gather from the run's files vs Python.
Needs cpp/bin/osa_sip_inputs (skipped without it): cmake --build cpp/build --target osa_sip_inputs
"""

import dataclasses
import datetime
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.append(str(HERE.parents[1]))           # python/: snapshots pickle get_market_data errors

from osa_sip import prod_bin  # noqa: E402
from osa_sip import inputs_cpp, news_source, profile_source, run_inputs  # noqa: E402
from osa_sip.config import Paths, Settings, settings_record  # noqa: E402
from osa_sip.marketdata import DataError  # noqa: E402
from osa_sip.pipeline import select_symbols  # noqa: E402
from osa_sip.run_shadow import held_now  # noqa: E402

BINARY = inputs_cpp.BINARY
ET = 'America/New_York'


def daily(seed, n, tz=None, source='alpaca_sip'):
    rng = np.random.default_rng(seed)
    close = 10 * np.exp(np.cumsum(rng.normal(0.002, 0.03, n)))
    open_ = close * (1 + rng.normal(0, 0.01, n))
    idx = pd.bdate_range(end=datetime.date.today(), periods=n)
    if tz:
        idx = idx.tz_localize(tz)
    df = pd.DataFrame({'Open': open_, 'High': np.maximum(open_, close) * 1.02, 'Low': np.minimum(open_, close) * 0.98,
                       'Close': close, 'Volume': rng.integers(1e5, 5e6, n).astype(float)}, index=idx)
    if source is not None:
        df.attrs['source'] = source
    return df


def minute(seed, n, end):
    rng = np.random.default_rng(seed)
    close = 5 + np.cumsum(rng.normal(0, 0.02, n))
    idx = pd.date_range(end=pd.Timestamp(end).tz_localize(ET).floor('5min'), periods=n, freq='5min')
    df = pd.DataFrame({'Open': close, 'High': close + 0.03, 'Low': close - 0.03, 'Close': close,
                       'Volume': rng.integers(100, 9000, n)}, index=idx)
    df.attrs['source'] = 'alpaca_sip'
    return df


def iso(t):
    return pd.Timestamp(t).tz_convert('UTC').strftime('%Y-%m-%dT%H:%M:%SZ')


class AllCovered:
    def covered(self, symbol):
        return True


class FakeYahooData:
    """yfinance's YfData for Quote: the recorded answers of one ticker."""

    def __init__(self, summary, quote):
        self.summary, self.quote = summary, quote

    def get_raw_json(self, url, params=None, **kw):
        return self.summary if 'quoteSummary' in url else self.quote


YAHOO_SUMMARY = {'quoteSummary': {'result': [{
    'financialData': {'currentPrice': 3.21, 'maxAge': 86400, 'financialCurrency': 'USD'},
    'quoteType': {'exchange': 'NMS', 'longName': 'Cee Cee Holdings, Inc.', 'shortName': 'Cee Cee', 'symbol': 'CCC'},
    'defaultKeyStatistics': {'floatShares': 12345678, 'sharesShort': 234567, 'shortPercentOfFloat': 0.0512,
                             'shortRatio': 1.7, 'maxAge': 1},
    'assetProfile': {'sector': 'Technology', 'industry': 'Software - Infrastructure', 'city': 'Zürich'},
    'summaryDetail': {'marketCap': 98765432, 'fiftyTwoWeekHigh': {'raw': 9.5, 'fmt': '9.50'}}}], 'error': None}}


def yahoo_quote(now):
    t = int(pd.Timestamp(now).tz_localize(ET).timestamp()) + 5 * 86400
    return {'quoteResponse': {'result': [{'symbol': 'CCC', 'marketCap': 98765000, 'longName': 'Cee Cee Holdings, Inc.',
                                          'earningsTimestamp': t, 'earningsTimestampStart': t - 3600,
                                          'regularMarketTime': {'raw': t, 'fmt': '4:00PM EST'}}], 'error': None}}


def write_news(data: Path, sym: str, items: list):
    d = data / 'db' / 'news' / 'by_symbol'
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{sym}.json").write_text(json.dumps({'symbol': sym, 'items': items}))


FEED_TEMPLATE = """#!{python}
import json, os, sys, time
req = json.loads(sys.stdin.read())
mode = {mode!r}
if mode == 'slow':
    time.sleep(30)
if mode == 'crash':
    print('boom', file=sys.stderr); sys.exit(3)
if mode == 'badjson':
    print('not json'); sys.exit(0)
rows = json.load(open({rows!r})) if {rows!r} else {{}}
out = {{}}
for s in req['symbols']:
    if s in rows:
        out[s] = {{k: v for k, v in rows[s].items() if k in req['missing'].get(s, [])}}
with open({seen!r}, 'a') as h:
    h.write(json.dumps({{'argv': sys.argv[1:], 'key': os.environ.get('FAKE_FEED_KEY') == 'secret-value',
                         'role': req['role'], 'symbols': req['symbols'], 'missing': req['missing'],
                         'time_limit': req['time_limit'], 'cache_write': req['cache_write']}}) + '\\n')
print('fed', len(out), 'symbols', file=sys.stderr)
print(json.dumps({{'rows': out}}))
"""


def write_feed(folder: Path, name: str, mode: str = 'ok', rows: dict | None = None, py: bool = True) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    rf = ''
    if rows is not None:
        rf = str(folder / f"{name}_rows.json")
        Path(rf).write_text(json.dumps(rows))
    f = folder / (f"{name}.py" if py else name)
    f.write_text(FEED_TEMPLATE.format(python=sys.executable, mode=mode, rows=rf, seen=str(folder / f"{name}.seen")))
    f.chmod(0o755)
    return f


def write_registry(data: Path, feeds: list) -> Path:
    f = data / 'var' / 'osa_sip_run_cpp' / 'feeds.json'
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps({'feeds': feeds}))
    return f


def news(t, title, apis=('finviz',), rating='', tags=None, kind='news', n=0, subjects=None):
    out = {'id': f"{abs(hash((title, n))) % 10**12:012d}", 'time': iso(t), 'title': title, 'apis': list(apis),
           'rating': rating, 'tags': list(tags or []), 'kind': kind, 'publisher': 'Wire', 'url': 'https://x'}
    if subjects is not None:
        out['subjects'] = list(subjects)
    return out


def build_case(tmp: Path, now: datetime.datetime):
    """A data folder and a snapshot recorded the way a live run records it."""
    data = tmp / 'data'
    paths = Paths(data)
    nowts = pd.Timestamp(now).tz_localize(ET)
    h = lambda hours: nowts - pd.Timedelta(hours=hours)          # noqa: E731
    # news database
    # subjects (11/10): AAA's newest item is another company's story naming AAA (context only); GGG's own news says
    # so; BBB's items have no subjects (stored before subjects: counted as before)
    write_news(data, 'AAA', [news(h(0.2), 'Zeta Pharma explodes on deal with AAA', ('alpaca',), 'explode', ['M&A'],
                                  subjects=['ZZZ']),
                             news(h(0.3), 'Sector roundup names AAA', ('finviz',), subjects=[]),
                             news(h(1), 'AAA wins FDA approval', subjects=['AAA']),
                             news(h(1), 'AAA raises guidance', ('alpaca', 'finviz'), 'up_lot', subjects=['aaa', 'ZZZ']),
                             news(h(30), 'AAA trading halted: news pending', ('nasdaq_halts',), 'explode', ['Halt']),
                             news(h(50), 'Ünïcode headline ✓ 🚀 "quoted"', ('wires',), 'up_little', ['Product']),
                             news(h(100), 'too old for news_days', ('finviz',))])
    write_news(data, 'BBB', [news(h(2), 'BBB shares resume trading after circuit breaker halt', ('wires',), 'up_lot'),
                             news(h(2), 'BBB announces offering', ('sec',), 'down_lot', ['Offering']),
                             news(h(-0.01), 'BBB a minute in the future', ('finviz',))])
    write_news(data, 'YYY', [news(h(5), 'YYY quarter results beat', ('finnhub',), 'up_little')])
    write_news(data, 'HHH', [news(h(0.5), 'HHH explodes on buyout', ('alpaca',), 'explode', ['M&A'])])
    write_news(data, 'GGG', [news(h(3), 'GGG gains', ('yahoo',), '', [], subjects=['GGG'])])
    # (CCC, DUP: no news)
    # hot list
    hot = [{'key': 'a:HHH', 'symbol': 'HHH', 'rating': 'explode', 'title': 'HHH explodes', 'published': iso(h(0.5)),
            'conf': 0.7, 'price': None, 'apis': ['alpaca']},
           {'key': 'b:OLD', 'symbol': 'OLD', 'rating': 'explode', 'published': iso(h(9))},
           {'key': 'c:FUT', 'symbol': 'FUT', 'rating': 'up_lot', 'published': iso(h(20)), 'fresh_at': iso(h(-2))},
           {'key': 'd:DWN', 'symbol': 'DWN', 'rating': 'down_lot', 'rating_after': 'dumped', 'published': iso(h(1)),
            'title': 'Dwn delisting ünïcode'}]
    (data / 'news' / 'hot').mkdir(parents=True, exist_ok=True)
    (data / 'news' / 'hot' / 'hot_list.json').write_text(json.dumps({'items': hot}))
    # the Finviz profile table (fresh now, real clock)
    md = paths.market_data
    md.mkdir(parents=True, exist_ok=True)
    epoch = int(time.time()) - 60
    stamp = datetime.datetime.fromtimestamp(epoch).strftime('%Y%m%d_%H%M%S')
    (md / f"finvizelite_profile_stock_table_{stamp}_{epoch}.csv").write_text(
        'Ticker,Company,Sector,Industry,Market Cap,Shares Float,Short Float,Short Ratio,Earnings Date\n'
        'AAA,"Aaa, Inc.",Healthcare,Biotechnology,26250000.0,8840000.0,7.93%,0.38,11/5/2026 4:30:00 PM\n'
        'BBB,Bbb Corp ,Technology,,1.5B,,3.77%,,11/12/2026 8:00:00 AM\n'
        'DUP,First Dup,Energy,Oil,1000.0,10.0,1%,1,3/9/2027\n'
        'dup,Second Dup,Energy,Oil,2000.0,20.0,2%,2,\n'
        'YYY,Yyy Ltd,Industrials,Machinery,2126469999.9999998,-,-,-,-\n'
        'GGG,Ggg Co,Utilities,Power,5.0M,1.2M,12.5%,4.2,11/2/2026 8:30:00 AM\n'
        'HHH,,,,,,,,\n')
    (md / f"finvizelite_profile_stock_table_20200101_000000_{epoch - 7200}.csv").write_text('Ticker,Company\nAAA,Stale\n')
    # regression corrections: the current fit, two history copies (one after the run), a human override
    reg = data / 'var' / 'osa_regression' / 'sip'
    (reg / 'history').mkdir(parents=True, exist_ok=True)

    def fit(hours, offset):
        g = (nowts - pd.Timedelta(hours=hours)).isoformat(timespec='seconds')
        return {'schema': 1, 'model': 'sip', 'host': 'x', 'generated': g, 'caps': {'dip': [0.7, 1.15]},
                'phases': {'pre': {'score_offset': offset, 'dip_factor': 1.1, 'features': {'RVOL': {'points_per_sd': 2}}},
                           'regular': {'score_offset': -3, 'target_factor': 0.9, 'stop_factor': 1.05,
                                       'features': {'RVOL': {'points_per_sd': 1.5}, 'ATR_Pct': {'points_per_sd': -0.25}}}},
                'findings': [{'area': 'SIP Day', 'text': 'Ünïcode 59% "x"', 'gap': 0.0578}]}
    (reg / 'corrections.json').write_text(json.dumps(fit(-1, 9.0), indent=1))
    before = (nowts - pd.Timedelta(hours=2)).strftime('%Y%m%d_%H%M%S')
    after = (nowts + pd.Timedelta(minutes=30)).strftime('%Y%m%d_%H%M%S')
    (reg / 'history' / f"{before}.json").write_text(json.dumps(fit(2, 1.25), indent=1))
    (reg / 'history' / f"{after}.json").write_text(json.dumps(fit(-0.5, 7.0), indent=1))
    hum = data / 'db' / 'regression' / 'sip'
    hum.mkdir(parents=True, exist_ok=True)
    (hum / 'human.json').write_text(json.dumps({'apply': True, 'strength': 0.5, 'phases_off': ['pre', 'bogus'],
                                                'reason': 'watching é'}))
    # a TAM report
    (paths.all_stocks / 'AAA').mkdir(parents=True, exist_ok=True)
    (paths.all_stocks / 'AAA' / 'AAA.html').write_text('<html></html>')
    # recorded Yahoo answers (CCC: in no profile table)
    ydir = tmp / 'yahoo'
    ydir.mkdir()
    (ydir / 'CCC.quoteSummary.json').write_text(json.dumps(YAHOO_SUMMARY))
    (ydir / 'CCC.quote.json').write_text(json.dumps(yahoo_quote(now)))

    # the screens and the selection
    settings = Settings(candidates=6, daytrade_gainers=2, profile_source='finviz', news_days=3, charts=False)
    uni = pd.DataFrame({'Ticker': ['AAA', 'BBB', 'CCC', 'YYY', 'SHORT', 'ERR', 'DUP', 'ZZZ'],
                        'Company': ['Aaa', 'Bbb, "B"', 'Ccc', 'Yyy', 'Short', 'Err', 'Dup', 'Zzz'],
                        'Change': [0.1, 0.05, 0.01, 0.2, 0.0, np.nan, 0.03, 0.0],
                        'Pre_Score': [90.0, 80.0, 70.0, 60.0, 50.0, 40.0, 30.0, 20.0],
                        'Source': ['Finviz movers'] * 8})
    gainers = pd.DataFrame({'Ticker': ['GGG', 'AAA', 'QQQQ'], 'Change': [0.5, 0.1, 0.05], 'Price': [1.5, 2.0, 3.0],
                            'Source': ['Finviz gainers', '', 'Alpaca SIP gainers']})
    hot_read = []
    from osa_news.hot import read_hot
    hot_read = read_hot(str(data), max_age_min=settings.news_hot_max_age_min, now=nowts.tz_convert('UTC').to_pydatetime())
    screened = {r['Ticker']: r for r in uni.to_dict(orient='records')}
    symbols = select_symbols(['REQ'], uni, gainers, hot_read, screened, settings, 'regular', sort_kind='stable')
    # bars (what the run read)
    hist = {}
    for i, s in enumerate(['AAA', 'BBB', 'CCC', 'DUP', 'GGG', 'HHH', 'QQQQ']):
        hist[(s, '1y', '1d', False)] = ('ok', daily(i, 200))
    hist[('YYY', '1y', '1d', False)] = ('ok', daily(9, 200, tz=ET, source='yahoo'))       # Alpaca outage: Yahoo
    hist[('SHORT', '1y', '1d', False)] = ('ok', daily(10, 12))
    hist[('ERR', '1y', '1d', False)] = ('error', DataError('ERR: no bars (HTTP 429)'))
    hist[('AAA', '5d', '5m', True)] = ('ok', minute(1, 300, now))
    hist[('HHH', '5d', '5m', True)] = ('ok', pd.DataFrame())
    hist[('BBB', '5d', '5m', True)] = ('error', DataError('timeout'))
    # the ticker fields the run read: a symbol it failed on its bars has none
    yahoo = {'CCC': None}

    class Base:
        def ticker(self, symbol):
            t = type('T', (), {})()
            if symbol == 'CCC':
                from yfinance.scrapers.quote import Quote
                q = Quote(FakeYahooData(YAHOO_SUMMARY, yahoo_quote(now)), 'CCC')
                q._fetch_info()
                yahoo['CCC'] = q._info
                t.info = q._info
            else:
                t.info = {}             # Yahoo refused (HHH, QQQQ): no profile
            return t

    prof = profile_source.FinvizProfileProvider(Base(), settings, paths)
    stack = news_source.NewsStackProvider(Base(), str(data), coverage=AllCovered())
    tf = {}
    for s in symbols:
        kind, df = hist.get((s, '1y', '1d', False), ('error', None))
        if kind != 'ok' or df is None or len(df) < settings.min_bars:
            continue
        tf[s] = {'info': ('ok', prof.ticker(s).info), 'news': ('ok', stack.news(s))}
    snap = {'version': 1, 'side': 'long', 'now': now, 'phase': 'regular', 'settings': settings_record(settings),
            'universe': uni, 'gainers': gainers, 'news_hot': hot_read, 'tickers': ['REQ'], 'symbols': symbols,
            'history': hist, 'ticker_fields': tf}
    # the yahoo fallback as a fake feed: the info yfinance made of the recorded answers
    feed = write_feed(ydir, 'yahoo_fake', rows={'CCC': {k: v for k, v in (yahoo['CCC'] or {}).items()
                                                         if isinstance(v, (int, float, str))}})
    write_registry(data, [{'name': 'yahoo', 'command': str(feed), 'role': 'fallback', 'timeout': 20}])
    return snap, paths, settings, ydir


@unittest.skipUnless(BINARY.exists(), 'osa_prod not built (osa_sip_inputs)')
class Fixture(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='osa_inputs_cpp_'))
        self.env = {'OSA_SIP_NEWS': 'stack', 'OSA_SIP_PROFILE': 'finviz', 'OSA_SIP_INPUTS_FEEDS': 'on'}
        self.patch = mock.patch.dict(os.environ, self.env)
        self.patch.start()
        for k in ('OSA_REGRESSION', 'OSA_CORE_MAIN_DATA', 'OSA_SIP_INPUTS'):
            os.environ.pop(k, None)

    def tearDown(self):
        self.patch.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def gather(self, snap, paths, settings, ydir, **extra):
        with held_now(snap['now']):
            py = run_inputs.export_snapshot(snap, self.tmp / 'python', all_stocks=paths.all_stocks, data_dir=paths.root)
        req = inputs_cpp.request(snap, py, paths, settings)
        req.update(**extra)
        g = inputs_cpp.Gather(req, self.tmp / 'cpp', timeout=60)
        self.assertTrue(g.wait(), g.error)
        return py, g

    def assert_equal_folders(self, py, cpp):
        files = inputs_cpp.diff_folders(py, cpp)
        bad = {k: v for k, v in files.items() if not v['match']}
        self.assertEqual(bad, {}, json.dumps(bad, default=str)[:3000])

    def test_live_gather_equals_python(self):
        now = (pd.Timestamp.now(tz=ET) - pd.Timedelta(minutes=20)).tz_localize(None).to_pydatetime().replace(microsecond=123456)
        snap, paths, settings, ydir = build_case(self.tmp, now)
        py, g = self.gather(snap, paths, settings, ydir)
        self.assert_equal_folders(py, g.out)
        s = g.summary
        self.assertEqual(s['symbols'], len(snap['symbols']))
        self.assertIn('HHH', snap['symbols'])                   # the hot pick joined
        self.assertEqual(s['fed_profile'], ['CCC'])
        self.assertIn('HHH', s['no_profile'])
        self.assertEqual([f['feed'] for f in s['feeds']], ['yahoo'])
        needs = json.loads((g.out / 'needs_profile.json').read_text())
        self.assertEqual(sorted(needs), ['CCC', 'HHH', 'QQQQ'] if 'QQQQ' in needs else ['CCC', 'HHH'])
        self.assertEqual(needs['CCC']['filled_by'].get('longName'), 'yahoo')
        self.assertEqual(s['short_daily_bars'], ['SHORT'])
        self.assertIn('ERR', s['no_daily_bars'])
        self.assertIn('REQ', s['no_daily_bars'])
        self.assertTrue(s['profile_table'].endswith('.csv') and '20200101' not in s['profile_table'])
        self.assertEqual(s['corrections'], 'applied')
        inputs = json.loads((g.out / 'inputs.json').read_text())
        self.assertFalse(inputs['YYY']['news_naive'])           # Yahoo daily bars: US Eastern news times
        self.assertTrue(inputs['AAA']['news_naive'])
        self.assertEqual(inputs['CCC']['news_count'], 0)        # no news at all
        # subjects: AAA's two mention-only items are context, not news (counts, Latest_News, rating)
        self.assertEqual(inputs['AAA']['news_context_count'], 2)
        self.assertNotIn('Zeta', inputs['AAA']['latest_news'])
        self.assertNotIn('M&A', inputs['AAA']['news_tags'])
        self.assertEqual(inputs['BBB']['news_context_count'], 0)    # no subjects: counted as before
        self.assertEqual(inputs['BBB']['news_count'], 3)
        self.assertEqual(s['news_subjects']['context'], 2)
        self.assertGreater(s['news_subjects']['no_subjects'], 0)
        self.assertEqual(inputs['AAA']['tam_report'], 'all_stocks/AAA/AAA.html')
        self.assertEqual(inputs['AAA']['earnings_ts'], profile_source.earnings_epoch('11/5/2026 4:30:00 PM'))
        corr = json.loads((g.out / 'corrections.json').read_text())
        self.assertNotIn('pre', corr['phases'])
        self.assertIn('human: strength 0.50', corr['human'])
        self.assertTrue(inputs_cpp.sanity(g.out, snap)['ok'])

    def test_finviz_429_no_profile_table(self):
        """The profile download failed (429 / timeout): no fresh table; Yahoo answers what it can."""
        now = (pd.Timestamp.now(tz=ET) - pd.Timedelta(minutes=20)).tz_localize(None).to_pydatetime()
        snap, paths, settings, ydir = build_case(self.tmp, now)
        for f in paths.market_data.glob('*profile*'):
            f.unlink()
        # what the Python run records then: Yahoo's info only (the table is empty)
        for s, f in snap['ticker_fields'].items():
            f['info'] = ('ok', f['info'][1] if f['info'][1].get('profileSource') != 'finviz' else {})
        py, g = self.gather(snap, paths, settings, ydir)
        self.assert_equal_folders(py, g.out)
        self.assertEqual(g.summary.get('profile_why'), 'no fresh profile table')
        self.assertEqual(g.summary['fed_profile'], ['CCC'])

    def test_dst_fall_back_recorded_news(self):
        """A run the morning after the fall-back night, news from before and after it (naive daily bars: wall time)."""
        now = datetime.datetime(2026, 11, 2, 9, 30, 0, 250000)
        snap, paths, settings, ydir = build_case(self.tmp, now)
        nowts = pd.Timestamp(now).tz_localize(ET)
        times = [pd.Timestamp('2026-11-01 01:30', tz='UTC') + pd.Timedelta(hours=k) for k in (4, 5, 6, 7)]  # 1:30 EDT/EST
        items = [news(times[0], 'before the change'), news(times[1], 'the repeated hour'), news(times[2], 'after the change'),
                 news(nowts - pd.Timedelta(days=3, minutes=5), 'just over 3 days'), news(times[3], 'after the change')]
        for s in ('AAA', 'YYY'):
            snap['ticker_fields'][s]['news'] = ('ok', news_source.as_yahoo(items))
        snap['news_hot'] = []
        snap['symbols'] = [s for s in snap['symbols'] if s != 'HHH']
        with held_now(now):
            py = run_inputs.export_snapshot(snap, self.tmp / 'python', all_stocks=paths.all_stocks, data_dir=paths.root)
        req = inputs_cpp.request(snap, py, paths, replay=True, work=self.tmp, news='recorded')
        g = inputs_cpp.Gather(req, self.tmp / 'cpp', timeout=60)
        self.assertTrue(g.wait(), g.error)
        a, b = (json.loads((d / 'inputs.json').read_text()) for d in (py, g.out))
        for s in ('AAA', 'YYY'):
            for k in ('news_count', 'latest_news', 'news_newest_ns', 'news_naive', 'news_sources'):
                self.assertEqual(a[s][k], b[s][k], (s, k))
        for name in ('meta.json', 'news_hot.json', 'corrections.json', 'bars.jsonl', 'bar_sources.json'):
            self.assertTrue(inputs_cpp.diff_file(name, py / name, g.out / name)['match'], name)


@unittest.skipUnless(BINARY.exists(), 'osa_prod not built (osa_sip_inputs)')
class NewsCacheJoin(unittest.TestCase):
    """A symbol the news manager does not cover: the run's direct fetch (the news_stack disk cache) joined to the
    database's items as NewsStackProvider.with_stored does: the database at its 400-item cap and the fetch adding
    more (counts, tags, rating, tie order), the C++ inputs.json byte-equal to Python's."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='osa_news_cache_'))
        self.patch = mock.patch.dict(os.environ, {'OSA_SIP_NEWS': 'stack', 'OSA_SIP_CACHE': 'on',
                                                  'OSA_SIP_PROFILE': 'finviz',
                                                  # the news join only: no profile feed (its Python side has no Yahoo)
                                                  'OSA_SIP_INPUTS_FEEDS': 'off'})
        self.patch.start()
        for k in ('OSA_CORE_MAIN_DATA', 'OSA_REGRESSION'):
            os.environ.pop(k, None)

    def tearDown(self):
        self.patch.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_case(self, stale_cache=False, extra_fetch=None):
        from osa_sip import datacache
        data = self.tmp / 'data'
        paths = Paths(data)
        now = (pd.Timestamp.now(tz=ET) - pd.Timedelta(seconds=30)).tz_localize(None).to_pydatetime()
        nowts = pd.Timestamp(now).tz_localize(ET)
        h = lambda hours: nowts - pd.Timedelta(hours=hours)          # noqa: E731
        # the database at its cap: 400 items, the newest a down_lot
        stored = [news(h(1 + k * 0.1), f"EHGO item {k}", ('finviz',), '', None, n=k) for k in range(399)]
        stored.append(news(h(0.5), 'EHGO offering priced', ('sec',), 'down_lot', ['Offering'], n=999))
        stored.sort(key=lambda i: i['time'], reverse=True)
        write_news(data, 'EHGO', stored)
        write_news(data, 'COVR', [news(h(2), 'COVR news', ('finviz',), 'up_little')])
        # the run's direct fetch: 2 items the database already has (ids), 9 it does not (older than its 400th);
        # an explode, a tie at one time, other APIs and tags
        fetched = [dict(stored[0]), dict(stored[5])]
        for k in range(9):
            it = news(h(45 + (k // 2)), f"EHGO fetched {k}", ('benzinga', 'alpaca'), 'up_lot' if k == 3 else '',
                      ['M&A'] if k == 1 else None, n=5000 + k)
            fetched.append(it)
        fetched.append(news(h(46), 'EHGO wins a contract, explodes', ('alpaca',), 'explode', ['Product'], n=7000))
        cache = datacache.DiskCache(datacache.cache_dir(paths),
                                    clock=lambda: time.time() - (2000 if stale_cache else 60))
        cache.put(news_source.CACHE_KIND, 'EHGO', fetched)
        # the Python run: NewsStackProvider over the same database and cache (no manager: nothing covered)
        settings = Settings(candidates=5, daytrade_gainers=0, news_days=3, charts=False)
        uni = pd.DataFrame({'Ticker': ['EHGO', 'COVR'], 'Pre_Score': [2.0, 1.0], 'Source': ['Finviz movers'] * 2})
        hist = {('EHGO', '1y', '1d', False): ('ok', daily(1, 200)), ('COVR', '1y', '1d', False): ('ok', daily(2, 200))}

        class Base:
            def ticker(self, symbol):
                t = type('T', (), {})()
                t.info = {}
                return t
        asked = []

        def fetcher(syms):                  # the direct fetch: EHGO only when its entry is stale; COVR has none
            asked.extend(syms)
            return {s.upper(): (list(extra_fetch) if s == 'EHGO' and extra_fetch is not None else []) for s in syms}
        self.asked = asked
        stack = news_source.NewsStackProvider(Base(), str(data), cache=datacache.DiskCache(datacache.cache_dir(paths)),
                                              fetcher=fetcher)
        stack.prefetch_news(['EHGO', 'COVR'])
        tf = {s: {'info': ('ok', {}), 'news': ('ok', stack.news(s))} for s in ['EHGO', 'COVR']}
        snap = {'version': 1, 'side': 'long', 'now': now, 'phase': 'regular', 'settings': settings_record(settings),
                'universe': uni, 'gainers': pd.DataFrame(), 'news_hot': [], 'tickers': [], 'symbols': ['EHGO', 'COVR'],
                'history': hist, 'ticker_fields': tf}
        with held_now(now):
            py = run_inputs.export_snapshot(snap, self.tmp / 'python', all_stocks=paths.all_stocks, data_dir=paths.root)
        req = inputs_cpp.request(snap, py, paths, settings)
        self.assertTrue(req['news_cache'])
        g = inputs_cpp.Gather(req, self.tmp / 'cpp', timeout=60)
        self.assertTrue(g.wait(), g.error)
        return py, g

    def test_join_equals_python(self):
        py, g = self.run_case()
        a, b = (json.loads((d / 'inputs.json').read_text()) for d in (py, g.out))
        self.assertEqual(b, a)
        self.assertEqual((py / 'inputs.json').read_bytes(), (g.out / 'inputs.json').read_bytes())
        self.assertGreater(a['EHGO']['news_count'], 0)
        self.assertEqual(self.asked, ['COVR'])                           # EHGO's entry was fresh: not fetched
        self.assertEqual(g.summary['news_cache_joined'], 2)               # COVR's fetch came back empty
        self.assertEqual(g.summary['news_cache_extra'], {'EHGO': 10})
        self.assertEqual(g.summary['news_uncached'], {})

    def test_stale_entry_python_refetches_and_cpp_reads_the_new_one(self):
        extra = [news(pd.Timestamp.now(tz=ET) - pd.Timedelta(hours=50), 'EHGO refetched', ('alpaca',), 'up_lot', n=8000)]
        py, g = self.run_case(stale_cache=True, extra_fetch=extra)
        self.assertEqual((py / 'inputs.json').read_bytes(), (g.out / 'inputs.json').read_bytes())
        self.assertEqual(g.summary['news_cache_extra'], {'EHGO': 1})
        self.assertEqual(sorted(self.asked), ['COVR', 'EHGO'])

    def test_pickle_reader(self):
        """read_pickle on what pickle.dump writes for the cache's plain data (shared references, all scalar types)."""
        import pickle
        shared = ['x', 'y']
        value = {'fetched': 1793882824.4270296, 'symbol': 'EHGO', 'value': [
            {'id': 'a', 'n': 7, 'big': 2 ** 40, 'neg': -5, 'f': -0.25, 't': True, 'z': None, 'l': shared, 'm': shared,
             'u': 'Ünïcode ✓ 🚀', 'tup': (1, 2), 'e': [], 'd': {}, 'long': 2 ** 62}]}
        f = self.tmp / 'p.pkl'
        f.write_bytes(pickle.dumps(value, protocol=4))
        tmpd = self.tmp / 'cache' / 'news_stack'
        tmpd.mkdir(parents=True)
        (tmpd / 'EHGO.pkl').write_bytes(pickle.dumps(value, protocol=4))
        want = json.loads(json.dumps(value['value']))
        # through the binary: a covered-less run on one symbol with only the cache as news
        data = self.tmp / 'd'
        (data / 'b').mkdir(parents=True)
        (data / 'u.csv').write_text('Ticker,Pre_Score\nEHGO,1.0\n')
        line = {'k': 'd', 's': 'EHGO', 'd': '2026-11-03', 'o': 1.0, 'h': 1.0, 'l': 1.0, 'c': 1.0, 'v': 1.0, 'f': 1,
                'p': '1y', 'i': '1d'}
        (data / 'b' / 'bars.jsonl').write_text(json.dumps(line) + '\n')
        (data / 'b' / 'bar_sources.json').write_text(json.dumps({'EHGO|1y|1d': 'alpaca_sip'}))
        g = inputs_cpp.Gather({'now': datetime.datetime.fromtimestamp(1793882824).isoformat(), 'settings': {'min_bars': 1},
                               'universe': str(data / 'u.csv'), 'bars_dir': str(data / 'b'), 'news_data': str(data),
                               'news_cache': str(self.tmp / 'cache')}, self.tmp / 'out', timeout=30)
        self.assertTrue(g.wait(), g.error)
        self.assertEqual(g.summary['news_cache_joined'], 1)
        self.assertEqual(g.summary['news_cache_extra'], {'EHGO': len(want)})
        (tmpd / 'EHGO.pkl').write_bytes(b'garbage')
        g = inputs_cpp.Gather({'now': datetime.datetime.fromtimestamp(1793882824).isoformat(), 'settings': {'min_bars': 1},
                               'universe': str(data / 'u.csv'), 'bars_dir': str(data / 'b'), 'news_data': str(data),
                               'news_cache': str(self.tmp / 'cache')}, self.tmp / 'out2', timeout=30)
        self.assertTrue(g.wait(), g.error)
        self.assertIn('unreadable', g.summary['news_uncached']['EHGO'])


@unittest.skipUnless(BINARY.exists(), 'osa_prod not built (osa_sip_inputs)')
class Clock(unittest.TestCase):
    """meta.json's now_ns / now_wall_ns / stamp / phase from the run's time: anchors and DST."""

    def test_times(self):
        from osa_sip.report_movers import session_phase
        tmp = Path(tempfile.mkdtemp())
        try:
            for when in ('2026-11-04T04:00:00', '2026-11-04T09:30:00', '2026-11-04T09:29:59.999999',
                         '2026-11-04T16:00:00.000001', '2026-11-04T20:00:00', '2026-03-08T01:59:59', '2026-03-08T03:00:00',
                         '2026-03-07T23:30:00', '2026-11-01T00:30:00', '2026-11-01T03:00:00', '2026-11-02T09:30:00.500000'):
                now = datetime.datetime.fromisoformat(when)
                g = inputs_cpp.Gather({'now': when, 'settings': {}}, tmp / 'x', timeout=30)
                self.assertTrue(g.wait(), g.error)
                meta = json.loads((tmp / 'x' / 'meta.json').read_text())
                self.assertEqual(meta['now'], now.isoformat())
                self.assertEqual(meta['now_ns'], run_inputs._ns(now), when)
                self.assertEqual(meta['now_wall_ns'], int(pd.Timestamp(now).value), when)
                self.assertEqual(meta['stamp'], now.strftime('%Y%m%d_%H%M%S'))
                self.assertEqual(meta['phase'], session_phase(now), when)
                for name in ('universe.csv', 'gainers.csv'):     # no screens: pandas' empty frame
                    self.assertEqual((tmp / 'x' / name).read_text(), pd.DataFrame().to_csv(index=False))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_json_like_python(self):
        """json.dumps byte for byte: floats as repr, ensure_ascii, NaN, nesting with indent=1."""
        tmp = Path(tempfile.mkdtemp())
        try:
            st = {'a': 0.1 + 0.2, 'b': 1e-05, 'c': 1e16, 'd': 123456789.0, 'e': -0.0, 'f': 'é ✓ 🚀 "\\\n\t\x01', 'g': [],
                  'h': {}, 'i': [1, [2.5, {'x': None}]], 'j': True, 'k': 2 ** 62, 'l': 5e-324, 'm': 1.7976931348623157e308}
            g = inputs_cpp.Gather({'now': '2026-11-04T10:00:00', 'settings': st}, tmp / 'x', timeout=30)
            self.assertTrue(g.wait(), g.error)
            meta = json.loads((tmp / 'x' / 'meta.json').read_text())
            want = json.dumps(meta, indent=1) + '\n'
            self.assertEqual((tmp / 'x' / 'meta.json').read_text(), want)
            self.assertEqual(meta['settings'], st)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


@unittest.skipUnless(BINARY.exists(), 'osa_prod not built (osa_sip_inputs)')
class Feeds(unittest.TestCase):
    """The profile feeds the C++ gather runs (fake feed scripts)."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='osa_feeds_'))
        (self.tmp / 'u.csv').write_text('Ticker,Pre_Score\nAAA,3.0\nBBB,2.0\nCCC,1.0\n')
        (self.tmp / 'b').mkdir()
        lines = [json.dumps({'k': 'd', 's': s, 'd': '2026-11-03', 'o': 1.0, 'h': 1.0, 'l': 1.0, 'c': 1.0, 'v': 1.0,
                             'f': 1, 'p': '1y', 'i': '1d'}) for s in ('AAA', 'BBB', 'CCC')]
        (self.tmp / 'b' / 'bars.jsonl').write_text('\n'.join(lines) + '\n')
        (self.tmp / 'b' / 'bar_sources.json').write_text(json.dumps({f"{s}|1y|1d": 'alpaca_sip' for s in ('AAA', 'BBB', 'CCC')}))
        (self.tmp / 'profile.csv').write_text('Ticker,Company,Sector,Industry,Market Cap,Shares Float,Short Float,Short Ratio,'
                                              'Earnings Date\nAAA,Aaa Inc,Tech,Soft,1000.0,,1.5%,0.5,\n')
        self.feeds = self.tmp / 'feeds'
        self.rows = {'AAA': {'floatShares': 77, 'longName': 'NOT USED', 'earningsTimestamp': 1793900000},
                     'BBB': {'longName': 'Bbb Corp', 'shortName': 'Bbb', 'marketCap': 5000000, 'shortRatio': 1.25},
                     'CCC': {'sector': 'Energy'}}

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def gather(self, feeds=None, timeout=60, **extra):
        req = {'now': '2026-11-04T10:00:00', 'settings': {'min_bars': 1}, 'universe': str(self.tmp / 'u.csv'),
               'bars_dir': str(self.tmp / 'b'), 'profile': 'finviz', 'profile_table': str(self.tmp / 'profile.csv'),
               'feed_python': sys.executable, 'repo': str(self.tmp)}
        if feeds is not None:
            req['feeds_file'] = str(write_registry(self.tmp / 'data', feeds))
        req.update(extra)
        t = time.time()
        g = inputs_cpp.Gather(req, self.tmp / 'out', timeout=timeout)
        self.assertTrue(g.wait(), g.error)
        g.wall = time.time() - t
        return g, json.loads((self.tmp / 'out' / 'inputs.json').read_text())

    def feed(self, name, mode='ok', role='fallback', **kw):
        f = write_feed(self.feeds, name, mode, self.rows)
        return {'name': name, 'command': str(f), 'role': role, 'timeout': kw.pop('timeout', 10), **kw}

    def seen(self, name):
        p = self.feeds / f"{name}.seen"
        return [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []

    def test_fallback_fills_only_what_finviz_left(self):
        g, e = self.gather([self.feed('one', fields=['longName', 'shortName']), self.feed('two')])
        self.assertEqual(e['AAA']['longName'], 'Aaa Inc')               # Finviz's, never the feed's
        self.assertNotIn('floatShares', e['AAA'])                        # missing_rows: AAA has a row, not asked
        self.assertEqual(e['BBB']['longName'], 'Bbb Corp')
        self.assertEqual(e['BBB']['marketCap'], 5000000)
        self.assertIs(type(e['BBB']['marketCap']), int)
        self.assertEqual(e['CCC']['sector'], 'Energy')
        one, two = self.seen('one')[0], self.seen('two')[0]
        self.assertEqual(one['symbols'], ['BBB', 'CCC'])
        self.assertEqual(one['missing']['BBB'], ['longName', 'shortName'])
        self.assertNotIn('longName', two['missing']['BBB'])             # filled by the first feed
        needs = json.loads((self.tmp / 'out' / 'needs_profile.json').read_text())
        self.assertEqual(needs['BBB']['filled_by'], {'longName': 'one', 'shortName': 'one', 'marketCap': 'two',
                                                     'shortRatio': 'two'})
        self.assertEqual(sorted(needs), ['BBB', 'CCC'])
        self.assertEqual(g.summary['fed_profile'], ['BBB', 'CCC'])
        self.assertEqual([r.get('filled') for r in g.summary['feeds']], [2, 3])
        self.assertIn('fed 2 symbols', g.summary['feeds'][0]['log'][0])

    def test_missing_fields_mode(self):
        g, e = self.gather([self.feed('mf', **{'for': 'missing_fields'})])
        self.assertEqual(e['AAA']['floatShares'], 77)                    # an empty Finviz field filled
        self.assertEqual(e['AAA']['longName'], 'Aaa Inc')
        self.assertEqual(e['AAA']['earnings_ts'], 1793900000)

    def test_test_feed_never_merged(self):
        g, e = self.gather([self.feed('t', role='test', **{'for': 'all'})])
        self.assertNotIn('longName', e['BBB'])
        self.assertNotEqual(e['AAA'].get('floatShares'), 77)
        side = json.loads((self.tmp / 'out' / 'feeds_test.json').read_text())
        self.assertEqual(side['t']['diff']['AAA']['longName'], ['Aaa Inc', 'NOT USED'])
        self.assertEqual(side['t']['diff']['BBB']['longName'], [None, 'Bbb Corp'])
        report = (self.tmp / 'out' / 'feeds_test_report.txt').read_text()
        self.assertIn('t: 3 symbols', report)
        self.assertEqual(self.seen('t')[0]['role'], 'test')

    def test_failures_never_fail_the_gather(self):
        feeds = [self.feed('slow', 'slow', timeout=1), self.feed('crash', 'crash'), self.feed('bad', 'badjson'),
                 {'name': 'gone', 'command': str(self.tmp / 'nope.py'), 'role': 'fallback', 'timeout': 5},
                 self.feed('off', enabled=False), {'name': 'broken', 'role': 'fallback'}, self.feed('good')]
        g, e = self.gather(feeds)
        self.assertLess(g.wall, 10)
        recs = {r.get('feed'): r for r in g.summary['feeds'] if 'feed' in r}
        self.assertIn('time limit', recs['slow']['error'])
        self.assertEqual(recs['crash']['error'], 'exit 3')
        self.assertIn('boom', recs['crash']['log'][0])
        self.assertEqual(recs['bad']['error'], 'not JSON on stdout')
        self.assertIn('exit', recs['gone']['error'])
        self.assertFalse(recs['off']['enabled'])
        self.assertTrue(any('broken' in r.get('warning', '') for r in g.summary['feeds']))
        self.assertEqual(e['BBB']['longName'], 'Bbb Corp')               # the good feed still filled it

    def test_keys_only_through_the_environment(self):
        with mock.patch.dict(os.environ, {'FAKE_FEED_KEY': 'secret-value'}):
            g, e = self.gather([self.feed('k')])
        s = self.seen('k')[0]
        self.assertTrue(s['key'])
        self.assertEqual(s['argv'], [])                                   # nothing but the script
        self.assertNotIn('secret-value', json.dumps(g.summary))
        self.assertNotIn('secret-value', (self.tmp / 'out' / 'needs_profile.json').read_text())

    def test_default_registry_is_the_yahoo_fallback(self):
        """No feeds.json: the yahoo feed at its repo path (a fake one here: never a live call)."""
        rel = Path('python/osa_sip/osa_sip/feeds')
        write_feed(self.tmp / rel, 'yahoo_profile', rows=self.rows)
        g, e = self.gather(feeds_file=str(self.tmp / 'no_such_feeds.json'))
        self.assertEqual(e['BBB']['longName'], 'Bbb Corp')
        self.assertEqual([r['feed'] for r in g.summary['feeds']], ['yahoo'])
        seen = [json.loads(x) for x in (self.tmp / rel / 'yahoo_profile.seen').read_text().splitlines()]
        self.assertEqual(seen[0]['time_limit'], 6)
        self.assertFalse(seen[0]['cache_write'])
        g, e = self.gather(feeds_file=str(self.tmp / 'no_such_feeds.json'), feeds_off=True)
        self.assertNotIn('longName', e['BBB'])


class ProfileExport(unittest.TestCase):
    """The profile table's export: every listing (Cboe too), no average-volume floor, one request; the universe
    tables' exports unchanged; the C++ export's URL = the Python one."""

    def test_python_urls(self):
        import urllib.parse
        from get_market_data.finvizelite import client
        q = urllib.parse.parse_qs(urllib.parse.urlparse(client.export_url('profile', 'ALL', 'TOKEN', 'Any', geo='all')).query,
                                  keep_blank_values=True)
        self.assertEqual(q['f'], [''])
        self.assertEqual(q['v'], ['152'])
        self.assertEqual(q['c'], [client.COLUMN_CODES['profile']])
        u = client.export_url('overview', 'NASDAQ', 'TOKEN', 'Over 2M')
        self.assertIn('f=exch_nasd%2Csh_avgvol_o2000%2Cgeo_usa', u)

    def test_profile_download_is_wide_and_the_universe_is_not(self):
        from osa_sip import universe
        s = Settings(finviz_auth='x' * 8)
        seen = []

        class Done:
            returncode, stdout, stderr = 0, '', ''

        def run(cmd, **kw):
            seen.append(cmd)
            self.assertNotIn('x' * 8, ' '.join(cmd))                  # the token goes through the environment
            return Done()
        with mock.patch.object(universe.subprocess, 'run', run), mock.patch.object(Path, 'is_file', lambda p: True):
            universe.run_finviz_script(['overview'], s, Paths(Path(tempfile.mkdtemp())))
            # the widened export (the owner's switch profile_wide.on: Any / ALL)
            wide = dataclasses.replace(s, finviz_avg_volume='Any', finviz_exchanges='ALL', finviz_countries='all')
            universe.run_finviz_script(['profile'], wide, Paths(Path(tempfile.mkdtemp())))
        uni, prof = seen
        self.assertNotIn('--exchanges', uni)
        self.assertEqual(uni[uni.index('--avg-volume') + 1], 'Over 2M')
        self.assertEqual(prof[prof.index('--exchanges') + 1], 'ALL')
        self.assertEqual(prof[prof.index('--avg-volume') + 1], 'Any')
        self.assertEqual(prof[prof.index('--geo') + 1], 'all')

    def test_python_export_all(self):
        from get_market_data.finvizelite import client
        urls = []

        def fetch(url, timeout):
            urls.append(url)
            return pd.DataFrame({'Ticker': ['COHX', 'DUOG'], 'Market Cap': [None, None]})
        with mock.patch.object(client, '_fetch_csv', fetch):
            df = client.export_table('profile', 'TOKEN', ['ALL'], 'Any', sleep=0, geo='all')
        self.assertEqual(len(urls), 1)
        self.assertEqual(list(df['Ticker']), ['COHX', 'DUOG'])

    @unittest.skipUnless(prod_bin.prod_bin('osa_fetch').exists(), 'osa_prod not built (osa_fetch)')
    def test_cpp_url_equals_python(self):
        import subprocess
        from get_market_data.finvizelite import client
        b = prod_bin.prod_bin('osa_fetch')
        for table, ex, vol, geo in (('profile', 'ALL', 'Any', 'all'), ('overview', 'NASDAQ', 'Over 2M', 'usa'),
                                    ('ownership', 'AMEX', 'Over 50K', 'all')):
            got = subprocess.run([str(b), 'export-url', '--period', table, '--interval', ex, '--symbols', vol,
                                  '--phase', geo], capture_output=True, text=True).stdout.strip()
            # the same query; the endpoint differs on purpose: osa_fetch asks /export directly (export.ashx answers
            # with a 301 to it since 11/04, which the Python client follows)
            self.assertEqual(got, client.export_url(table, ex, 'TOKEN', vol, geo=geo).replace('/export.ashx?', '/export?'),
                             table)

    def test_widened_table(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            (tmp / 'run.csv').write_text('Ticker,Company,Short Ratio\nAAA,Aaa,1.5\nSOXL,Direxion 3X,0.43\n')
            (tmp / 'wide.csv').write_text('Ticker,Company,Short Ratio\nAAA,Aaa NEW,9\nCOHX,Tradr 2X,0.38\n')
            out = inputs_cpp.widened_table(tmp / 'run.csv', tmp / 'wide.csv', tmp / 'w.csv')
            df = pd.read_csv(out)
            self.assertEqual(list(df['Ticker']), ['AAA', 'SOXL', 'COHX'])
            self.assertEqual(df['Company'][0], 'Aaa')                      # the run's own rows unchanged
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class YahooFeed(unittest.TestCase):
    """feeds/yahoo_profile.py's lookup on a fake provider (no network)."""

    def test_profile(self):
        from osa_sip.feeds import yahoo_profile, serve

        class T:
            def __init__(self, s):
                self.s = s

            @property
            def info(self):
                if self.s == 'ERR':
                    raise RuntimeError('429')
                return {'longName': self.s + ' Corp', 'marketCap': 123, 'sector': None, 'beta': 1.1}

        class P:
            def ticker(self, s):
                return T(s)

        req = {'symbols': ['AAA', 'ERR', 'BBB'], 'missing': {'AAA': ['longName', 'sector'], 'BBB': ['marketCap']},
               'time_limit': 6}
        out = yahoo_profile.profile(req, provider=P())
        self.assertEqual(out, {'AAA': {'longName': 'AAA Corp'}, 'BBB': {'marketCap': 123}})
        ticks = iter([0, 0, 10, 10, 10])
        out = yahoo_profile.profile(req, provider=P(), clock=lambda: next(ticks))
        self.assertEqual(list(out), ['AAA'])                             # the time limit near: the rest not asked
        import io
        o = io.StringIO()
        serve(lambda r: yahoo_profile.profile(r, provider=P()), stdin=io.StringIO(json.dumps(req)), stdout=o)
        self.assertEqual(json.loads(o.getvalue()), {'rows': {'AAA': {'longName': 'AAA Corp'}, 'BBB': {'marketCap': 123}}})
        o = io.StringIO()
        serve(lambda r: 1 / 0, stdin=io.StringIO('{}'), stdout=o)
        self.assertEqual(json.loads(o.getvalue()), {'rows': {}})

    def test_shadow_never_writes_the_cache(self):
        from osa_sip.feeds import yahoo_profile
        tmp = Path(tempfile.mkdtemp())
        try:
            with mock.patch.dict(os.environ, {'OSA_SIP_CACHE': 'on'}):
                p = yahoo_profile.provider_for({'data': str(tmp), 'cache_write': False})
                p.cache.put('info', 'AAA', {'x': 1})
                self.assertIsNone(p.cache.get('info', 'AAA'))
                p = yahoo_profile.provider_for({'data': str(tmp), 'cache_write': True})
                p.cache.put('info', 'AAA', {'x': 1})
                self.assertEqual(p.cache.get('info', 'AAA')[1], {'x': 1})
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


@unittest.skipUnless(BINARY.exists(), 'osa_prod not built (osa_sip_inputs)')
class Switch(unittest.TestCase):
    def test_mode(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            self.assertEqual(inputs_cpp.mode(tmp, env={})[0], 'python')
            (tmp / 'inputs.public').write_text('shadow\n')
            self.assertEqual(inputs_cpp.mode(tmp, env={}), ('shadow', str(tmp / 'inputs.public')))
            (tmp / 'inputs.public').write_text('bogus')
            self.assertEqual(inputs_cpp.mode(tmp, env={})[0], 'python')
            (tmp / 'inputs.dev1').write_text('cpp')
            self.assertEqual(inputs_cpp.mode(tmp, env={'OSA_CORE': 'dev1'})[0], 'cpp')
            self.assertEqual(inputs_cpp.mode(tmp, env={'OSA_SIP_INPUTS': 'python', 'OSA_CORE': 'dev1'})[0], 'python')
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_budget(self):
        """A gather past its budget is stopped: an error in the record, never an exception or a long wait."""
        tmp = Path(tempfile.mkdtemp())
        try:
            slow = tmp / 'slow.sh'
            slow.write_text('#!/bin/sh\nsleep 30\n')
            slow.chmod(0o755)
            t = time.time()
            g = inputs_cpp.Gather({'now': '2026-11-04T10:00:00'}, tmp / 'x', binary=slow, timeout=0.5)
            self.assertFalse(g.wait())
            self.assertIn('budget', g.error)
            self.assertLess(time.time() - t, 5)
            bad = inputs_cpp.Gather({'now': 'not a time'}, tmp / 'y', timeout=10)
            self.assertFalse(bad.wait())
            self.assertIn('unreadable now', bad.error)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


try:                        # the module, not its classes: unittest would collect an imported TestCase here too
    import tests.test_runner as _test_runner
    _PUBLISH = {'cls': _test_runner.Publish}
    del _test_runner
    from tests.test_sip_run_cpp import BINARY as RUN_BINARY
except Exception:           # noqa: BLE001
    _PUBLISH, RUN_BINARY = {}, Path('/nonexistent')


@unittest.skipUnless(BINARY.exists() and RUN_BINARY.exists() and 'cls' in _PUBLISH,
                     'osa_prod not built (osa_sip_inputs or osa_sip_run)')
class Runner(unittest.TestCase):
    """runner.publish_cpp with the switch: python = as before, shadow = report only, cpp = published from C++."""

    def setUp(self):
        self.pub = _PUBLISH['cls']('run_once')
        self.pub.setUp()

    def tearDown(self):
        self.pub.tearDown()

    def run_mode(self, mode):
        with mock.patch.dict(os.environ, {'OSA_SIP_INPUTS': mode, 'OSA_SIP_NEWS': 'stack', 'OSA_SIP_INPUTS_FEEDS': 'off'}):
            paths, rec = self.pub.run_once(mode)
        return paths, rec, paths.root / 'var' / 'osa_sip_run_cpp'

    def test_python_is_today(self):
        paths, rec, root = self.run_mode('python')
        self.assertEqual(rec['published'], 'cpp')
        self.assertTrue(rec['parity'])
        self.assertNotIn('inputs_gather', rec)
        self.assertFalse((root / 'inputs_parity.jsonl').exists())
        self.assertFalse((root / 'inputs_shadow').exists())

    def test_shadow_reports(self):
        paths, rec, root = self.run_mode('shadow')
        self.assertEqual(rec['published'], 'cpp')
        self.assertTrue(rec['parity'], rec)
        g = rec['inputs_gather']
        self.assertEqual((g['mode'], g['published_from']), ('shadow', 'python'))
        lines = (root / 'inputs_parity.jsonl').read_text().splitlines()
        self.assertEqual(len(lines), 1)
        r = json.loads(lines[0])
        self.assertEqual(r['stamp'], '20261103_101500')
        self.assertIsNotNone(r['cpp_sec'])
        self.assertIsNotNone(r['python_sec'])
        self.assertEqual(set(r['files']), set(inputs_cpp.FILES))
        # the fake run's profile is "<S> Corp" from a fake provider: inputs.json differs (no table), the rest equal
        self.assertEqual([n for n, f in r['files'].items() if not f['match']], ['inputs.json'], r['files'])
        self.assertIn('inputs.json', (root / 'inputs_parity_latest.txt').read_text())
        self.assertTrue((root / 'inputs_shadow' / '20261103_101500' / 'meta.json').exists())

    def test_cpp_publishes_from_the_cpp_folder(self):
        paths, rec, root = self.run_mode('cpp')
        self.assertEqual(rec['published'], 'cpp')
        self.assertEqual(rec['inputs_gather']['published_from'], 'cpp')
        self.assertTrue((paths.reports / 'sip_candidates.csv').exists())


SNAPSHOTS = Path(os.environ.get('OSA_DATA') or Path.home() / 'osa_data') / 'screeners' / 'sip' / 'reports' / 'archive' / 'inputs'


def finviz_snapshots(n):
    """The newest n recorded production snapshots whose run read the Finviz profile table (read-only)."""
    from osa_sip import snapshot
    out = []
    for f in reversed(snapshot.ready(SNAPSHOTS)):
        try:
            snap = snapshot.load(f)
        except Exception:       # noqa: BLE001
            continue
        if any(k == 'ok' and isinstance(v, dict) and v.get('profileSource') == 'finviz'
               for k, v in ((x.get('info') or (None, None)) for x in snap['ticker_fields'].values())):
            out.append(f)
        if len(out) >= n:
            break
    return out


@unittest.skipUnless(BINARY.exists() and SNAPSHOTS.is_dir(), 'no osa_sip_inputs or no recorded snapshots')
class RecordedSnapshots(unittest.TestCase):
    """The C++ gather from a production run's files (its recorded hot list and news, the profile table of its time,
    the corrections then in effect) = Python's export, every file; the published outputs build from it."""

    def test_recent(self):
        from osa_sip.config import default_data_dir
        folders = finviz_snapshots(int(os.environ.get('OSA_INPUTS_CPP_SNAPSHOTS', 3)))
        if not folders:
            self.skipTest('no snapshot with Finviz profile fields')
        paths = Paths(default_data_dir())
        tmp = Path(tempfile.mkdtemp())
        try:
            for f in folders:
                rec = inputs_cpp.replay_one(f, paths, tmp / f.name, publish=RUN_BINARY.exists(), news='recorded')
                self.assertNotIn('error', rec)
                self.assertTrue(rec['checks']['ok'], rec['checks'])
                bad = {n: v for n, v in rec['files'].items() if not v['match']}
                self.assertEqual(bad, {}, f"{f.name}: {json.dumps(bad, default=str)[:1500]}")
                if rec.get('publish'):
                    self.assertEqual(rec['publish']['exit'], {'python': 0, 'cpp': 0})
                    self.assertEqual(rec['publish']['differ'], [], f.name)
                shutil.rmtree(tmp / f.name, ignore_errors=True)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == '__main__':
    unittest.main()


class FeedsSwitch(unittest.TestCase):
    def test_off_by_default_on_by_file_or_env(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = Paths(Path(tmp))
            self.assertFalse(inputs_cpp.feeds_on(paths, env={}))
            f = Path(tmp) / 'var' / 'osa_sip_run_cpp' / 'feeds.on'
            f.parent.mkdir(parents=True)
            f.write_text('')
            self.assertTrue(inputs_cpp.feeds_on(paths, env={}))
            self.assertFalse(inputs_cpp.feeds_on(paths, env={'OSA_SIP_INPUTS_FEEDS': 'off'}))
            self.assertTrue(inputs_cpp.feeds_on(Paths(Path(tmp) / 'x'), env={'OSA_SIP_INPUTS_FEEDS': 'on'}))
