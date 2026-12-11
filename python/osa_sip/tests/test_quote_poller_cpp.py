# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The C++ quote poller (cpp/bin/osa_sip_quotes) against quotes.poll, which stays the reference:
python3 -m unittest tests.test_quote_poller_cpp (from python/osa_sip). The parity cases are skipped when the binary is
not built (cmake --build cpp/build --target osa_sip_quotes).

  parity     the same day trade lists and recorded Finviz exports (<band|broad>_<EXCHANGE>.csv) through both: the
             quote store byte for byte (header, ISO times with microseconds, repr floats, append without a second
             header, pruning to 15 files) in every branch of poll: band covers all, band misses one (broad pass),
             band fails (broad), broad fails (band table kept), session lists of today / an earlier day, prices with
             '-' / '$' / '1.2M' / text cells, empty export bodies, a login page, NaN volume, zero prices, duplicates,
             no lists, a list without prices (broad only); random fuzz of the lists and tables; the real lists and
             Finviz overview table of $OSA_DATA (read only) when present
  wrapper    automate/osa_sip_quote_poller.sh runs the Python job only (no cpp switch since 11/23/2026)
"""

import datetime
import os
import random
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from osa_sip import quotes_cpp as qc  # noqa: E402

BIN = qc.BINARY
REPO = HERE.parents[2]
WRAPPER = REPO / 'automate' / 'osa_sip_quote_poller.sh'
built = unittest.skipUnless(os.access(BIN, os.X_OK), f"{BIN} not built")
NOW = datetime.datetime(2026, 11, 6, 10, 35, 2, 123456)
DAY = NOW.date().isoformat()
HDR = 'No.,Ticker,Company,Sector,Industry,Country,Market Cap,P/E,Price,Change,Volume\n'


def table(rows):
    """A Finviz overview export body: rows of (ticker, price text, volume text)."""
    return HDR + ''.join(f'{i},{t},"{t} Inc, Ltd",Tech,Software,USA,123.4,,{p},1.5%,{v}\n'
                         for i, (t, p, v) in enumerate(rows, 1))


class Scratch(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.tables = self.root / 'tables'
        self.tables.mkdir()
        self.lists = {}

    def tearDown(self):
        self.tmp.cleanup()

    def put_list(self, name, rows, cols=('DT_Rank', 'Session_Day', 'Ticker', 'Company', 'Reference_Price')):
        self.lists[name] = ','.join(cols) + '\n' + ''.join(','.join(str(x) for x in r) + '\n' for r in rows)

    def put_table(self, kind, ex, body):
        (self.tables / f'{kind}_{ex}.csv').write_text(body)

    def both(self, now=NOW, quotes_before=None):
        """(cpp store files, python store files): {name: text}."""
        out = []
        for side in ('cpp', 'python'):
            d = self.root / side
            rep = d / 'screeners' / 'sip' / 'reports'
            rep.mkdir(parents=True, exist_ok=True)
            for n, text in self.lists.items():
                (rep / n).write_text(text)
            q = d / 'screeners' / 'sip' / 'quotes'
            for n, text in (quotes_before or {}).items():
                q.mkdir(parents=True, exist_ok=True)
                (q / n).write_text(text)
            if side == 'cpp':
                r = qc.run_cpp(d, now.isoformat(timespec='microseconds'), tables=self.tables)
                self.assertEqual(r.returncode, 0, r.stderr)
            else:
                qc.replay_python(d, self.tables, now)
            out.append({f.name: f.read_text() for f in sorted(q.glob('*'))} if q.exists() else {})
        return out

    def same(self, **kw):
        c, p = self.both(**kw)
        self.assertEqual(c, p)
        return c


@built
class Parity(Scratch):
    def ten(self):
        self.put_list('sip_daytrade_top10.csv', [(1, DAY, 'AAA', 'A', 2.15), (2, DAY, 'BBB', 'B', 10.5),
                                                  (3, DAY, 'CCC', 'C', '')])

    def full_tables(self, kind):
        self.put_table(kind, 'NASDAQ', table([('AAA', '2.17', '1234567'), ('ZZZ', '3.3', '5')]))
        self.put_table(kind, 'NYSE', table([('BBB', '10.4999', '22000000'), ('CCC', '0.00012345', '')]))
        self.put_table(kind, 'AMEX', table([]))

    def test_band_covers_all(self):
        self.ten()
        self.full_tables('band')
        c = self.same()
        self.assertEqual(len(c[f'{DAY}.csv'].splitlines()), 4)
        self.assertIn('2026-11-06T10:35:02.123456-05:00,BBB,10.4999,22000000.0', c[f'{DAY}.csv'])

    def test_band_misses_one_broad_pass(self):
        self.ten()
        self.put_table('band', 'NASDAQ', table([('AAA', '2.17', '1')]))
        self.put_table('band', 'NYSE', table([]))
        self.put_table('band', 'AMEX', '')
        self.full_tables('broad')
        c = self.same()
        self.assertIn('CCC', c[f'{DAY}.csv'])

    def test_band_fails_and_broad_fails(self):
        self.ten()
        self.put_table('band', 'NASDAQ', table([('AAA', '2.17', '1')]))     # NYSE missing: the band table fails
        self.full_tables('broad')
        self.same()
        shutil.rmtree(self.tables)
        self.tables.mkdir()
        self.put_table('band', 'NASDAQ', table([('AAA', '2.17', '1')]))
        self.put_table('band', 'NYSE', table([('BBB', '$10.40', '2.5M')]))
        self.put_table('band', 'AMEX', table([]))
        self.put_table('broad', 'NASDAQ', '<html>login</html>')            # not a table: the band table is kept
        c = self.same()
        self.assertIn('BBB,10.4,2500000.0', c[f'{DAY}.csv'])

    def test_cells(self):
        self.put_list('sip_daytrade_top10.csv', [(i, DAY, t, t, p) for i, (t, p) in enumerate(
            [('A1', 1), ('B2', 2), ('C3', 3), ('D4', 4), ('E5', 5), ('F6', 6), ('NA', 7), ('G7', 8)], 1)])
        self.put_table('band', 'NASDAQ', table([('A1', '-', '100'), ('B2', '0', '5'), ('C3', '1.23456789', '-'),
                                                ('D4', '4.00005', '1,000'), ('E5', 'abc', '7'), ('NA', '7.1', '9')]))
        self.put_table('band', 'NYSE', table([('F6', '6.5', '1e3'), ('G7', '8', '12'), ('G7', '8.01', '13')]))
        self.put_table('band', 'AMEX', table([('', '9', '1')]))
        self.full_tables('broad')
        self.same()

    def test_quoted_cells_and_bad_list(self):
        self.put_list('sip_daytrade_top10.csv', [(1, DAY, 'AAA', 'A', 2.15), (2, DAY, 'BBB', 'B', 10.5)])
        self.lists['sip_daytrade_top10_pre.csv'] = 'Session_Day,Ticker,Close\n' + DAY + ',CCC,1,extra\n'
        self.put_table('band', 'NASDAQ', HDR + '1,AAA,"A, Inc",T,S,USA,1,,"2.5",1%,"1,000"\n2,"BBB",B,T,S,USA,1,,3\n')
        self.put_table('band', 'NYSE', table([]))
        self.put_table('band', 'AMEX', table([]))
        c = self.same()
        self.assertIn('AAA,2.5,1000.0', c[f'{DAY}.csv'])

    def test_session_lists_and_append_and_prune(self):
        self.put_list('sip_daytrade_top10.csv', [(1, DAY, 'AAA', 'A', 2.15)])
        self.put_list('sip_daytrade_top10_pre.csv', [(1, DAY, 'BBB', 'B', 10.5)])
        self.put_list('sip_daytrade_top10_post.csv', [(1, '2026-11-05', 'CCC', 'C', 0.0001)])   # an earlier day
        self.put_list('sip_daytrade_top10_regular.csv', [(1, DAY, 'aaa ', 'A', 99)])
        self.full_tables('band')
        old = {f'2026-10-{d:02d}.csv': 'Time,Ticker,Price,Volume\n' for d in range(10, 28)}
        old[f'{DAY}.csv'] = 'Time,Ticker,Price,Volume\n2026-11-06T04:00:03-05:00,AAA,2.0,1.0\n'
        c = self.same(quotes_before=old)
        self.assertEqual(len(c), 15)
        self.assertEqual(c[f'{DAY}.csv'].count('Time,'), 1)

    def test_no_lists_no_prices_whole_second(self):
        c, p = self.both()
        self.assertEqual(c, p)
        self.assertEqual(c, {})
        self.put_list('sip_daytrade_top10.csv', [(1, 'AAA', 'A')], cols=('DT_Rank', 'Ticker', 'Company'))
        self.full_tables('broad')
        self.same(now=NOW.replace(microsecond=0))

    def test_fuzz(self):
        rng = random.Random(7)
        for case in range(40):
            shutil.rmtree(self.tables)
            self.tables.mkdir()
            for side in ('cpp', 'python'):
                shutil.rmtree(self.root / side, ignore_errors=True)
            names = [''.join(rng.choice('ABCDEFGHIJKLMNOPQRSTUVWXYZ') for _ in range(rng.randint(1, 4))) for _ in range(30)]
            picks = rng.sample(names, rng.randint(1, 12))
            px = lambda: rng.choice([f'{rng.uniform(0.01, 900):.{rng.randint(0, 6)}f}', '', '-', '0', 'x'])   # noqa: E731
            self.lists = {}
            self.put_list('sip_daytrade_top10.csv', [(i, DAY, t, t, px()) for i, t in enumerate(picks, 1)])
            for kind in ('band', 'broad'):
                for ex in ('NASDAQ', 'NYSE', 'AMEX'):
                    if rng.random() < 0.1:
                        continue                                   # that exchange failed
                    rows = [(t, px(), rng.choice([str(rng.randint(0, 10**9)), '', f'{rng.uniform(0, 99):.2f}M']))
                            for t in rng.sample(names, rng.randint(0, 12))]
                    self.put_table(kind, ex, table(rows) if rows or rng.random() < 0.5 else '')
            now = NOW + datetime.timedelta(minutes=5 * case, microseconds=rng.choice([0, rng.randint(1, 999999)]))
            with self.subTest(case=case):
                self.same(now=now)

    def test_real_lists_and_table(self):
        data = Path(os.environ.get('OSA_DATA') or '~/osa_data').expanduser()
        rep = data / 'screeners' / 'sip' / 'reports'
        md = sorted((data / 'var' / 'stock_market_data').glob('finvizelite_overview_stock_table_*.csv'))
        if not (rep / 'sip_daytrade_top10.csv').exists() or not md:
            self.skipTest('no real lists / overview table under $OSA_DATA')
        for n in qc.REPORTS:
            if (rep / n).exists():
                self.lists[n] = (rep / n).read_text()
        lines = md[-1].read_text().splitlines(True)
        head, body = lines[0], lines[1:]
        third = len(body) // 3 + 1
        for kind in ('band', 'broad'):
            for i, ex in enumerate(('NASDAQ', 'NYSE', 'AMEX')):
                self.put_table(kind, ex, head + ''.join(body[i * third:(i + 1) * third]))
        day = datetime.datetime.strptime(md[-1].name.split('_')[4], '%Y%m%d')
        for now in (day.replace(hour=4, minute=0, second=3, microsecond=86310), day.replace(hour=20)):
            with self.subTest(now=now):
                c = self.same(now=now)
                self.assertTrue(c, 'no ticks written from the real table')


class Fallback(unittest.TestCase):
    """The wrapper runs the Python job only (11/23/2026: no cpp switch), checked with a fake Python (OSA_PYTHON)
    that only records that it ran and a fake binary that must never run."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.data = self.root / 'data'
        self.mark = self.root / 'python_ran'
        self.fake_py = self.root / 'fake_python'
        self.fake_py.write_text(f'#!/bin/bash\necho "$@" > {self.mark}\nexit 0\n')
        self.fake_py.chmod(0o755)

    def tearDown(self):
        self.tmp.cleanup()

    def run_wrapper(self, env_extra=None, switch=None, binary=None):
        if switch is not None:
            (self.data / 'var' / 'osa_sip_run_cpp').mkdir(parents=True, exist_ok=True)
            (self.data / 'var' / 'osa_sip_run_cpp' / 'quotes.public').write_text(switch + '\n')
        env = {k: v for k, v in os.environ.items() if not k.startswith('OSA') and k not in ('FINVIZ_AUTH_TOKEN',)}
        env.update(OSA_PUBLIC_REPO=str(REPO), OSAdata=str(self.data), OSA_PYTHON=str(self.fake_py),
                   OSAlogs=str(self.data / 'logs'), OSAvar=str(self.data / 'var'))
        if binary is not None:
            env['OSA_SIP_QUOTES_BIN'] = str(binary)
        env.update(env_extra or {})
        if self.mark.exists():
            self.mark.unlink()
        r = subprocess.run(['bash', str(WRAPPER), '--log-level', 'INFO'], capture_output=True, text=True, env=env,
                           timeout=120)
        return r, self.mark.exists()

    def fake_bin(self, body):
        b = self.root / 'fake_bin'
        b.write_text('#!/bin/bash\n' + body + '\n')
        b.chmod(0o755)
        return b

    def logs(self):
        return ''.join(f.read_text() for f in sorted((self.data / 'logs').glob('osa_sip_run_quote_*.log')))

    def test_default_python(self):
        r, ran = self.run_wrapper(binary=self.fake_bin('exit 0'))
        self.assertTrue(ran)
        r, ran = self.run_wrapper(switch='python', binary=self.fake_bin('exit 0'))
        self.assertTrue(ran)
        r, ran = self.run_wrapper(switch='nonsense', binary=self.fake_bin('exit 0'))
        self.assertTrue(ran)


    def test_cpp_switch_and_env_are_ignored(self):
        mark = self.root / 'cpp_ran'
        b = self.fake_bin(f'touch {mark}; exit 0')
        for env, sw in (({}, 'cpp'), ({'OSA_SIP_QUOTES': 'cpp'}, None), ({'OSA_SIP_QUOTES': 'cpp'}, 'cpp')):
            with self.subTest(env=env, switch=sw):
                r, ran = self.run_wrapper(env_extra=env, switch=sw, binary=b)
                self.assertTrue(ran, r.stdout + r.stderr)
                self.assertFalse(mark.exists())


if __name__ == '__main__':
    unittest.main()
