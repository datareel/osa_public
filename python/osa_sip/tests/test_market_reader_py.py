# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The market reader in Python (get_market_data/alpaca_reader.py), the twin of osa_prod's C++ osa_market_reader:

  - offline, crafted answers: the modes' shapes, Yahoo's hourly grid, the session window, missing symbols, the free
    feeds' refusals, the Finviz fields and the table cache (no network, no keys; a temporary data folder);
  - osa_prod's recorded answers (automate/tests/market_reader: cases.txt and the paid / free HTTP answers), every case's
    exit and shape check (jq) - skipped when osa_prod's checkout or jq is not there;
  - parity: the same cases through osa_prod's built binary give the same documents - skipped when osa_prod is not built.

    python3 -m unittest tests.test_market_reader_py     (from python/osa_sip)
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from osa_sip import marketdata  # noqa: E402,F401 - python/ on sys.path
from osa_sip import prod_bin  # noqa: E402
from get_market_data import alpaca_reader as AR  # noqa: E402
from get_market_data import market_reader as MR  # noqa: E402

PY = HERE.parents[1]
FIX = prod_bin.prod_repo() / 'automate' / 'tests' / 'market_reader'
CLEAR = ('APCA_API_KEY_ID', 'APCA_API_SECRET_KEY', 'FINVIZ_AUTH_TOKEN', 'OSA_MARKET_READER', 'OSA_MARKET_READER_RECORD',
         'OSA_MARKET_READER_REPLAY', 'OSA_MARKET_READER_FINVIZ_CACHE', 'OSA_DATA_FEEDS', 'OSA_CORE_MAIN_DATA', 'OSAvar',
         'OSA_MARKET_READER_DEADLINE')


class Scratch(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='osa_market_reader_py_'))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        (self.tmp / 'data' / 'var').mkdir(parents=True)
        self.replay = self.tmp / 'replay'
        self.replay.mkdir()
        env = {k: v for k, v in os.environ.items() if k not in CLEAR}
        env.update(OSA_DATA=str(self.tmp / 'data'), OSAdata=str(self.tmp / 'data'), OSA_DATA_FEEDS_LOG='0',
                   OSA_MARKET_READER_REPLAY=str(self.replay), OSA_MARKET_READER_NO_REFRESH='1',
                   OSA_MARKET_READER_NOW='1795188299', OSA_DATA_FEEDS='paid')     # 2026-11-20 11:04 ET
        p = mock.patch.dict(os.environ, env, clear=True)
        p.start()
        self.addCleanup(p.stop)
        MR._mode_state.update(got='', file='', mtime=-2)

    def answer(self, url, body, status='OK'):
        (self.replay / f"{AR.fnv_hex(AR.sanitize(url))}.txt").write_text(f"{status}\n{body}")

    def bars_url(self, syms, tf, start, end=None, adj='all', feed='sip'):
        q = [('symbols', syms), ('timeframe', tf), ('start', start)]
        if end:
            q.append(('end', end))
        q += [('limit', '10000'), ('feed', feed), ('adjustment', adj), ('sort', 'asc')]
        return f"{AR.BARS_URL}?{AR.query(q)}"


class Modes(Scratch):
    def test_hourly_bars_on_yahoos_grid_and_the_session_window(self):
        # 30 minute bars 8:00 (pre), 9:00 (pre), 9:30, 10:00, 10:30 and 20:00 (outside 4:00-20:00): hours 8:00, 9:00
        # (9:00 only to 9:30), 9:30 (9:30 + 10:00) and 10:30
        t = ['2026-11-19T13:00:00Z', '2026-11-19T14:00:00Z', '2026-11-19T14:30:00Z', '2026-11-19T15:00:00Z',
             '2026-11-19T15:30:00Z', '2026-11-20T01:00:00Z']
        rows = [{'t': x, 'o': i + 1, 'h': i + 2, 'l': i + 0.5, 'c': i + 1.5, 'v': 100 * (i + 1)} for i, x in enumerate(t)]
        start = AR.iso_z(AR.et_epoch(AR.period_first_day('2d', 1795188299 - 4 * 3600), 4, 0))
        self.answer(self.bars_url('SPY', '30Min', start), json.dumps({'bars': {'SPY': rows}, 'next_page_token': None}))
        doc = AR.dispatch(['bars', 'SPY', '2d', '1h'])
        self.assertEqual(doc['source'], 'alpaca_sip')
        got = [(AR.iso_et(int(b[0]))[11:16], b[2], b[4], b[5]) for b in doc['bars']]
        self.assertEqual(got, [('08:00', 2, 1.5, 100.0), ('09:00', 3, 2.5, 200.0), ('09:30', 5, 4.5, 700.0),
                               ('10:30', 6, 5.5, 500.0)])

    def test_multi_symbol_answers_name_the_missing_and_none_is_a_data_error(self):
        start = AR.iso_z(AR.et_epoch(AR.parse_day('2026-11-17'), 0, 0))
        end = AR.iso_z(AR.et_epoch(AR.parse_day('2026-11-20'), 0, 0) - 1)
        rows = [{'t': '2026-11-17T05:00:00Z', 'o': 1, 'h': 2, 'l': 0.5, 'c': 1.5, 'v': 9},
                {'t': '2026-11-18T05:00:00Z', 'o': 2, 'h': 3, 'l': 1.5, 'c': 2.5, 'v': 9}]
        self.answer(self.bars_url('AAA,BBB', '1Day', start, end, 'split'), json.dumps({'bars': {'AAA': rows}}))
        doc = AR.dispatch(['news_daily', '2026-11-17', '2026-11-20', '20', 'AAA', 'BBB'])
        self.assertEqual(doc, {'bars': {'AAA': [['2026-11-17', 1, 2, 0.5, 1.5], ['2026-11-18', 2, 3, 1.5, 2.5]]},
                               'missing': ['BBB'], 'source': 'alpaca_sip'})
        self.answer(self.bars_url('ZZZ', '1Day', start, end, 'split'), json.dumps({'bars': {}}))
        with self.assertRaises(AR.ReaderError) as e:
            AR.dispatch(['news_daily', '2026-11-17', '2026-11-20', '20', 'ZZZ'])
        self.assertEqual((e.exception.type, str(e.exception)), ('DataError', 'no price history returned for ZZZ'))

    def test_a_400_for_several_symbols_is_asked_again_in_halves(self):
        start = AR.iso_z(AR.et_epoch(AR.parse_day('2026-11-17'), 0, 0))
        row = [{'t': '2026-11-17T05:00:00Z', 'o': 1, 'h': 2, 'l': 0.5, 'c': 1.5, 'v': 9}]
        self.answer(self.bars_url('AAA,BAD', '1Day', start), 'bad symbol', status='HTTP 400')
        self.answer(self.bars_url('AAA', '1Day', start), json.dumps({'bars': {'AAA': row}}))
        self.answer(self.bars_url('BAD', '1Day', start), 'bad symbol', status='HTTP 400')
        doc = AR.dispatch(['hold_history', '1d', '2026-11-17', '0', 'AAA', 'BAD', 'AAA'])
        self.assertEqual(doc['bars'], {'AAA': [['2026-11-17', 1, 2, 0.5, 1.5, 9.0]]})
        self.assertEqual((doc['missing'], doc['failed']), (['BAD'], []))

    def test_free_feeds_refuse_volumes_and_finviz(self):
        os.environ['OSA_DATA_FEEDS'] = 'free'
        for args, want in ((['slot', 'AAPL', '5d', '2026-11-19T14:30:00+00:00'], 'FreeFeedError'),
                           (['news_bars', 'AAPL', '8'], 'FreeFeedError'), (['news_runner_bars', 'AAPL'], 'FreeFeedError'),
                           (['yahoo_info', 'AAPL'], 'NoSourceError'), (['engine_info', 'AAPL'], 'NoSourceError')):
            with self.assertRaises(AR.ReaderError) as e:
                AR.dispatch(args)
            self.assertEqual(e.exception.type, want, args)
        self.assertEqual(AR.answer(['bars', 'AAPL'])[0]['error'][:17], 'ValueError: usage')

    def test_finviz_fields_from_the_table_cache_and_a_stale_table(self):
        head = ('"Ticker","Company","Sector","Industry","Country","Market Cap","Shares Outstanding","Shares Float",'
                '"Short Float","Short Ratio","Short Interest","Average Volume","Volume","Price","Prev Close","P/B",'
                '"EPS (ttm)","Employees","Cash/sh","52-Week Range"\n')
        row = ('"ABC","Abc Corp","Technology","Software","USA","1234.5","10.5","9.25","3.50%","1.2","0.33","850.4",'
               '"123456","12.34","12.00","2.5","-0.12","42","1.50","8.00 - 20.50"\n')
        f = Path(AR.fv_file())
        f.parent.mkdir(parents=True)
        f.write_text(head + row)
        doc = AR.dispatch(['engine_info', 'abc'])
        self.assertEqual(doc['info'], {'floatShares': 9250000, 'sharesShort': 330000, 'shortPercentOfFloat': 0.035,
                                       'shortRatio': 1.2, 'marketCap': 1234500000, 'longName': 'Abc Corp',
                                       'shortName': 'Abc Corp', 'sector': 'Technology', 'industry': 'Software'})
        self.assertEqual((doc['source'], doc.get('source_stale')), ('finviz', None))
        self.assertEqual(AR.dispatch(['news_info', 'ABC'])['info']['totalCash'], 15750000)
        doc = AR.dispatch(['yahoo_info', 'ABC'])        # no corporate actions recorded: no split, still ok
        self.assertEqual(doc['fund']['Price_Now'], 12.34)
        self.assertEqual(doc['fund']['High_52W'], 20.5)
        old = time.time() - 7200
        os.utime(f, (old, old))
        doc = AR.dispatch(['yahoo_info', 'ABC'])
        self.assertTrue(doc['source_stale'])
        self.assertNotIn('Price_Now', doc['fund'])
        self.assertNotIn('Volume', doc['fund'])
        self.assertEqual(doc['fund']['Market_Cap'], 1234500000)

    def test_market_reader_runs_it_in_process_with_yfinance_as_the_backup(self):
        os.environ['OSA_YAHOO_CHILD_LOG'] = '0'
        os.environ['OSAvar'] = str(self.tmp / 'data' / 'var')
        doc = MR.run(['news_bars', 'ZZZ', '8'], 10, yfinance=lambda a, lim: {'bars': [{'t': 'x'}]})
        self.assertEqual(doc['source'], 'yfinance')                      # the reader had no answer recorded

    def test_no_keys_asks_yfinance_without_a_pause(self):
        os.environ.pop('OSA_MARKET_READER_REPLAY')
        os.environ['OSA_YAHOO_CHILD_LOG'] = '0'
        os.environ['OSAvar'] = str(self.tmp / 'data' / 'var')
        self.assertFalse(MR.reader_available())
        doc = MR.run(['bars', 'SPY', '5d', '5m'], 10, yfinance=lambda a, lim: {'bars': [[1.0, 1, 1, 1, 1, 1]]})
        self.assertEqual(doc['source'], 'yfinance')
        self.assertFalse(os.path.exists(MR.pause_file()))
        os.environ.update(APCA_API_KEY_ID='k', APCA_API_SECRET_KEY='s')
        self.assertFalse(MR.reader_available())                         # keys alone: still off (opt-in)
        os.environ['OSA_MARKET_READER'] = 'on'
        self.assertTrue(MR.reader_available())


def _cases():
    out = []
    for line in (FIX / 'cases.txt').read_text().splitlines():
        if line.strip() and not line.startswith('#'):
            out.append([x.strip() for x in line.split(' ;; ')])
    return out


def _dates(feeds):
    d = {}
    for line in (FIX / feeds / 'dates.env').read_text().splitlines():
        k, _, v = line.partition('=')
        d[k] = v
    return d


def _expand(s, d):
    for k in ('TODAY', 'DAY', 'WEEK_AGO', 'MONTH_AGO'):
        s = s.replace(f"@{k}@", d[k])
    return s.replace('@SLOT_START@', f"{d['DAY']}T14:30:00+00:00").replace('@SLOT_END@', f"{d['DAY']}T15:30:00+00:00")


def _run(cmd, feeds, args, data):
    d = _dates(feeds)
    env = {k: v for k, v in os.environ.items() if k not in CLEAR}
    env.update(OSA_DATA=data, OSAdata=data, OSA_DATA_FEEDS=feeds, OSA_DATA_FEEDS_LOG='0', OSA_MARKET_READER_NOW=d['NOW'],
               OSA_MARKET_READER_REPLAY=str(FIX / feeds), OSA_MARKET_READER_FINVIZ_CACHE='0', PYTHONPATH=str(PY))
    p = subprocess.run(cmd + _expand(args, d).split(), capture_output=True, text=True, env=env, cwd='/', timeout=60)
    return p.returncode, p.stdout


@unittest.skipUnless((FIX / 'cases.txt').is_file(), f"osa_prod's recorded market reader answers are not there ({FIX})")
class Recorded(unittest.TestCase):
    """osa_prod's recorded HTTP answers through the Python reader: every case's exit code and jq shape check."""

    PY_CMD = [sys.executable, '-m', 'get_market_data.alpaca_reader']

    @unittest.skipUnless(shutil.which('jq'), 'no jq')
    def test_every_recorded_case(self):
        with tempfile.TemporaryDirectory() as data:
            for name, feeds, want, args, check in _cases():
                with self.subTest(case=f"{feeds} {name}"):
                    rc, out = _run(self.PY_CMD, feeds, args, data)
                    self.assertEqual(rc, int(want), out[:300])
                    self.assertEqual(len(out.splitlines()), 1)
                    j = subprocess.run(['jq', '-e', _expand(check, _dates(feeds))], input=out, capture_output=True,
                                       text=True)
                    self.assertEqual(j.returncode, 0, out[:300])

    @prod_bin.skip_unless_built('osa_market_reader')
    def test_same_documents_as_osa_prods_binary(self):
        with tempfile.TemporaryDirectory() as data:
            for name, feeds, _want, args, _check in _cases():
                with self.subTest(case=f"{feeds} {name}"):
                    rc_c, out_c = _run([str(prod_bin.prod_bin('osa_market_reader'))], feeds, args, data)
                    rc_p, out_p = _run(self.PY_CMD, feeds, args, data)
                    self.assertEqual(rc_p, rc_c)
                    self.assertEqual(json.loads(out_p), json.loads(out_c))


if __name__ == '__main__':
    unittest.main()
