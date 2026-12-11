# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The shared market regime (osa_sip/market_regime.py)."""
import datetime
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from osa_sip import market_regime as R  # noqa: E402


def series(closes, start=datetime.date(2025, 1, 1)):
    return [{'d': (start + datetime.timedelta(days=i)).isoformat(), 'c': c} for i, c in enumerate(closes)]


class RegimeTest(unittest.TestCase):
    def test_states(self):
        cfg = R.load_config({})
        self.assertEqual(R.state_of(9.99, cfg), 'bull')
        self.assertEqual(R.state_of(10, cfg), 'correction')
        self.assertEqual(R.state_of(19.99, cfg), 'correction')
        self.assertEqual(R.state_of(20, cfg), 'bear')

    def test_compute_and_since(self):
        closes = [100] * 10 + [110] + [105] * 5 + [95] * 5 + [85] * 3
        rec = R.compute(series(closes))
        self.assertEqual(rec['state'], 'bear')
        self.assertAlmostEqual(rec['drawdown_pct'], (1 - 85 / 110) * 100, places=3)
        self.assertEqual(rec['high_close'], 110)
        self.assertEqual(rec['since'], series(closes)[21]['d'])
        self.assertIsNone(rec['sma200'])

    def test_rolling_high(self):
        closes = [200] + [100] * 30
        self.assertEqual(R.compute(series(closes), R.load_config({'high_sessions': 20}))['state'], 'bull')
        self.assertEqual(R.compute(series(closes))['state'], 'bear')

    def test_override_and_config(self):
        rec = R.compute(series([100] * 30), R.load_config({'override': 'bear'}))
        self.assertEqual((rec['state'], rec['computed_state']), ('bear', 'bull'))
        for bad in ({'override': 'crash'}, {'bear_drawdown_pct': 0}, {'correction_drawdown_pct': 30},
                    {'high_sessions': 5}, {'sip_mode': 'trade'}):
            with self.assertRaises(ValueError, msg=bad):
                R.load_config(bad)

    def test_intraday(self):
        rec = R.compute(series([100] * 30))
        live = R.intraday(rec, 79.0, '2026-11-05T10:00-05:00')
        self.assertEqual(live['state'], 'bear')
        self.assertEqual(live['since'], '2026-11-05')
        up = R.intraday(rec, 101.0, '2026-11-05T10:00-05:00')
        self.assertEqual((up['high_close'], up['drawdown_pct']), (101.0, 0.0))

    def test_files_and_live_config(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertIsNone(R.read(d))
            R.write(R.compute(series([100] * 30 + [88])), d)
            self.assertEqual(R.read(d)['state'], 'correction')
            (R.folder(d) / 'config.json').write_text(json.dumps({'correction_drawdown_pct': 15}))
            self.assertEqual(R.read(d)['state'], 'bull')          # the live config re-reads the stored drawdown
            (R.folder(d) / 'config.json').write_text(json.dumps({'override': 'bear'}))
            self.assertEqual(R.read(d)['state'], 'bear')
            (R.folder(d) / 'config.json').write_text('{bad')
            self.assertEqual(R.read(d)['state'], 'correction')    # a bad config = the defaults
            self.assertIn('S&P 500 12.0% under its high', R.describe(R.read(d)))

    def test_inverse_gate(self):
        self.assertTrue(R.inverse_allowed('bear_only', {'state': 'bear'}))
        self.assertFalse(R.inverse_allowed('bear_only', {'state': 'correction'}))
        self.assertFalse(R.inverse_allowed('bear_only', None))
        self.assertTrue(R.inverse_allowed('any', None))
        self.assertFalse(R.inverse_allowed('never', {'state': 'bear'}))

    def test_refresh_from_bars_file(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / 'bars.jsonl'
            bars = series([100] * 225 + [70])
            f.write_text('\n'.join(json.dumps({'k': 'd', 's': 'SPY', **b}) for b in bars) + '\n')
            now = datetime.datetime.fromisoformat(bars[-1]['d'] + 'T20:25:00-05:00')
            rec = R.refresh(d, bars_file=f, now=now)
            self.assertEqual(rec['state'], 'bear')
            self.assertTrue((Path(d) / 'var' / 'market_regime' / 'regime.json').exists())

    def test_refresh_refuses_a_bad_or_stale_record(self):
        """osa_prod osa_market_regime.sh: >= 200 sessions, a last close > 0 and a last bar from the last 5 days;
        a refused refresh keeps the old regime.json; --dry-run writes nothing."""
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / 'bars.jsonl'
            out = Path(d) / 'var' / 'market_regime' / 'regime.json'
            bars = series([100] * 225 + [95])
            f.write_text('\n'.join(json.dumps({'k': 'd', 's': 'SPY', **b}) for b in bars) + '\n')
            last = datetime.date.fromisoformat(bars[-1]['d'])
            at = lambda day: datetime.datetime.combine(day, datetime.time(20, 25)).astimezone()   # noqa: E731
            rec = R.refresh(d, bars_file=f, now=at(last), dry_run=True)
            self.assertEqual(rec['state'], 'bull')
            self.assertFalse(out.exists())                        # dry run: nothing written
            R.refresh(d, bars_file=f, now=at(last + datetime.timedelta(days=5)))
            before = out.read_text()
            with self.assertRaisesRegex(ValueError, 'stale last bar'):
                R.refresh(d, bars_file=f, now=at(last + datetime.timedelta(days=6)))
            self.assertEqual(out.read_text(), before)             # the old file kept
            short = Path(d) / 'short.jsonl'
            short.write_text('\n'.join(json.dumps({'k': 'd', 's': 'SPY', **b}) for b in bars[-150:]) + '\n')
            with self.assertRaisesRegex(ValueError, '150 sessions'):
                R.refresh(d, bars_file=short, now=at(last))
            self.assertEqual(out.read_text(), before)
            self.assertEqual(R.main(['refresh', '--data', d, '--bars', str(short),
                                     '--now', at(last).isoformat()]), 1)
            self.assertEqual(R.main(['refresh', '--data', d, '--bars', str(f), '--dry-run',
                                     '--now', at(last).isoformat()]), 0)
            self.assertEqual(out.read_text(), before)

    def test_sanity_problem(self):
        good = {'state': 'bull', 'symbol': 'SPY', 'sessions': 504, 'last_close': 600.0, 'last_date': '2026-11-20'}
        today = datetime.date(2026, 11, 20)
        self.assertEqual(R.sanity_problem(good, today), '')
        self.assertIn('no state', R.sanity_problem(dict(good, state=None), today))
        self.assertIn('no symbol', R.sanity_problem(dict(good, symbol=None), today))
        self.assertIn('last close', R.sanity_problem(dict(good, last_close=0), today))
        self.assertEqual(R.sanity_problem(dict(good, last_date='2026-11-15'), today), '')
        self.assertIn('stale', R.sanity_problem(dict(good, last_date='2026-11-14'), today))

    def test_badge(self):
        self.assertEqual(R.badge_text({'state': 'bull', 'drawdown_pct': 1.58}), 'Market: bull, S&P 500 -1.6% from its high')
        self.assertEqual(R.badge_text(None), '')


if __name__ == '__main__':
    unittest.main()
