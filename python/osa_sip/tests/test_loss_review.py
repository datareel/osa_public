# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The daily loss review (osa_sip/loss_review.py): python3 -m unittest tests.test_loss_review
"""
import datetime
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE.parent.parent / 'osa_news'))

from osa_sip import loss_review as LR  # noqa: E402

DAY = '2026-11-02'


def placed(t, tk, leg, side, kind, qty, price, purpose):
    it = {'ticker': tk, 'leg': leg, 'side': side, 'order_type': kind, 'quantity': qty,
          'client_order_id': f"osa261102{tk}{leg}", 'purpose': purpose, 'session': 'CORE', 'combo_type': 'NORMAL',
          'combo_id': ''}
    it['limit_price' if kind == 'LIMIT' else 'stop_price'] = price
    return {'time': f"{DAY}T{t}", 'event': 'placed', 'intent': it, 'order_id': 'X', 'version': 1}


def filled(t, tk, leg, qty, price):
    return {'time': f"{DAY}T{t}", 'event': 'status', 'client_order_id': f"osa261102{tk}{leg}", 'ticker': tk,
            'status': 'FILLED', 'filled_qty': qty, 'filled_price': price}


def bars(start='04:00', n=600, price=1.0, step=0.0005):
    """Minute bars from `start` ET on DAY (and the days before for SMA50 / MA200), gently rising then falling."""
    out, t = [], datetime.datetime.fromisoformat(f"{DAY}T{start}:00")
    for i in range(n):
        p = price * (1 + step * (i if i < n // 2 else n - i))
        utc = t + datetime.timedelta(minutes=i, hours=5)
        out.append({'t': utc.strftime('%Y-%m-%dT%H:%M:00Z'), 'o': p, 'h': p * 1.002, 'l': p * 0.998, 'c': p, 'v': 1000})
    return out


class LossReviewTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data = Path(self.tmp.name) / 'data'
        # DEV's root, scratch, for the whole test: the review's folder is $OSA_DEV_DATA/journal/losses (12/04/2026) and
        # the readers (journal_view, journal_export) read it there
        _dev = mock.patch.dict(os.environ, {'OSAvar': str(Path(self.tmp.name) / 'var'), 'OSA_DEV_DATA': self.tmp.name})
        _dev.start()
        self.addCleanup(_dev.stop)
        self.losses = Path(self.tmp.name) / 'journal' / 'losses'
        led = self.data / 'trading' / 'webull' / 'paper'
        led.mkdir(parents=True)
        (self.data / 'trading' / 'trade_settings_paper.json').write_text(json.dumps({'max_position_dollars': 5000}))
        recs = [
            {'time': f"{DAY}T10:00:00", 'event': 'entry_levels', 'ticker': 'LOSE',
             'levels': {'Buy_Start': 1.2, 'Stop_Exit': 1.1, 'Sell_Target_1': 1.4, 'Sell_Target_2': 1.5},
             'entry_type': 'plan_limit', 'toxicity': 25, 'toxicity_reasons': 'price under $2'},
            placed('10:00:00', 'LOSE', 'b1', 'BUY', 'LIMIT', 1000, 1.2, 'entry'),
            filled('10:01:00', 'LOSE', 'b1', 1000, 1.2),
            placed('10:01:30', 'LOSE', 'x1s', 'SELL', 'STOP_LOSS', 1000, 1.1, 'exit'),
            filled('10:20:00', 'LOSE', 'x1s', 1000, 1.08),
            {'time': f"{DAY}T10:00:00", 'event': 'entry_levels', 'ticker': 'WIN',
             'levels': {'Buy_Start': 2.0, 'Stop_Exit': 1.9, 'Sell_Target_1': 2.2}},
            placed('10:00:00', 'WIN', 'b1', 'BUY', 'LIMIT', 100, 2.0, 'entry'),
            filled('10:02:00', 'WIN', 'b1', 100, 2.0),
            placed('10:03:00', 'WIN', 'x1t', 'SELL', 'LIMIT', 100, 2.2, 'exit'),
            filled('10:30:00', 'WIN', 'x1t', 100, 2.2)]
        (led / f"{DAY}.jsonl").write_text(''.join(json.dumps(r) + '\n' for r in recs))
        news = self.data / 'news' / 'store' / DAY
        news.mkdir(parents=True)
        (news / 'news.jsonl').write_text(json.dumps({
            'id': 'a1', 'symbols': ['LOSE'], 'subjects': ['LOSE'], 'time': f"{DAY}T14:30:00Z", 'title': 'LOSE wins a deal',
            'publisher': 'PR Newswire', 'api': 'wires', 'rating': 'up_little'}) + '\n')
        self.calls = []

    def tearDown(self):
        self.tmp.cleanup()

    def fetch(self, symbols, start, end, timeout=20):
        self.calls.append((tuple(symbols), start.date().isoformat()))
        day = start.date().isoformat()
        if day != DAY:
            return {s: [] for s in symbols}
        return {s: bars(price=1.2 if s == 'LOSE' else 2.0) for s in symbols}

    def review(self, **kw):
        # the journal's bar cache: DEV's journal_dir ($OSA_DEV_DATA/var/osa_monitor/journal, 12/04/2026), scratch here
        with mock.patch.dict(os.environ, {'OSAvar': str(Path(self.tmp.name) / 'var'), 'OSA_DEV_DATA': self.tmp.name}):
            return LR.review(self.data, DAY, fetch=self.fetch, now=datetime.datetime(2026, 11, 2, 21, 0),
                             log=lambda *a: None, **kw)

    def test_a_loss_gets_every_field_a_win_is_skipped(self):
        recs = self.review()
        self.assertEqual([r['ticker'] for r in recs], ['LOSE'])
        r = recs[0]
        self.assertEqual((r['account'], r['entry_type'], r['shares'], r['pnl']), ('paper', 'plan_limit', 1000, -120.0))
        self.assertEqual(r['entries'][0]['order_id'], 'osa261102LOSEb1')
        self.assertEqual((r['exits'][0]['price'], r['exits'][0]['time']), (1.08, f"{DAY}T10:20:00"))
        self.assertEqual(r['plan'], {'buy': 1.2, 'stop': 1.1, 't1': 1.4, 't2': 1.5})
        for k in ('vwap', 'ema9_5m', 'ema20_5m', 'sma50_5m', 'macd_5m', 'macd_hist_slope3_5m', 'rsi14_5m', 'psar_5m',
                  'rel_volume_1m', 'pct_from_hod'):
            self.assertIn(k, r['tech_entry'], k)
        self.assertIsInstance(r['patterns_entry'], list)
        self.assertEqual(r['news'][0]['headline'], 'LOSE wins a deal')
        self.assertEqual(r['news'][0]['time'], f"{DAY} 09:30")                  # ET
        self.assertIn('max_up_30m_pct', r['after'])
        self.assertTrue(r['final'])
        self.assertTrue(r['likely_cause'])
        md = (self.losses / f"{DAY}.md").read_text()
        self.assertIn('**1 losing round trip(s), $-120.00**', md)
        self.assertIn('## LOSE - paper - plan_limit', md)

    def test_a_loser_without_bars_is_not_reviewed(self):
        """12/04/2026: a loser whose bar fetch returns no bars (an empty frame crashed the whole review: TypeError on
        its RangeIndex) is left out with one clear line; the other losers are still reviewed."""
        with open(self.data / 'trading' / 'webull' / 'paper' / f"{DAY}.jsonl", 'a') as fh:
            for r in (placed('11:00:00', 'NOBR', 'b1', 'BUY', 'LIMIT', 100, 3.0, 'entry'),
                      filled('11:01:00', 'NOBR', 'b1', 100, 3.0),
                      placed('11:01:30', 'NOBR', 'x1s', 'SELL', 'STOP_LOSS', 100, 2.8, 'exit'),
                      filled('11:20:00', 'NOBR', 'x1s', 100, 2.8)):
                fh.write(json.dumps(r) + '\n')
        fetch = self.fetch
        self.fetch = lambda symbols, start, end, **kw: {s: b for s, b in fetch(symbols, start, end, **kw).items()
                                                        if s != 'NOBR'}
        skipped = []
        recs = self.review(skipped=skipped)
        self.assertEqual([r['ticker'] for r in recs], ['LOSE'])              # reviewed all the same
        self.assertEqual(skipped, [f"no bars for NOBR on {DAY}: not reviewed (paper, $-20.00)"])
        self.assertEqual([json.loads(x)['ticker'] for x in (self.losses / f"{DAY}.jsonl").read_text().splitlines()],
                         ['LOSE'])                                           # NOBR: tried again on the next run
        md = (self.losses / f"{DAY}.md").read_text()
        self.assertIn(f"- no bars for NOBR on {DAY}: not reviewed", md)
        self.assertIn('## LOSE - paper - plan_limit', md)
        self.fetch = lambda symbols, start, end, **kw: {}                    # no bars at all: nothing reviewed
        skipped = []
        self.assertEqual([r['ticker'] for r in self.review(force=True, skipped=skipped)], ['LOSE'])   # the kept one
        self.assertEqual(sorted(n.split()[3] for n in skipped), ['LOSE', 'NOBR'])

    def test_idempotent_and_cheap(self):
        self.review()
        n = len(self.calls)
        self.review()                                    # final: nothing fetched or written again
        self.assertEqual(len(self.calls), n)
        lines = (self.losses / f"{DAY}.jsonl").read_text().splitlines()
        self.assertEqual(len(lines), 1)
        self.review(force=True)                          # --force: a newer version, appended
        lines = (self.losses / f"{DAY}.jsonl").read_text().splitlines()
        self.assertEqual(len(lines), 2)
        self.assertEqual(len(LR.load_records(self.losses / f"{DAY}.jsonl")), 1)

    def test_an_annotated_exit_is_marked_and_not_learned(self):
        """11/02 WETO: sold by the news stop ratchet bug, not by a rule or by the owner: an annotation (losses/
        annotations.jsonl) re-reviews the final trade with exit_cause and learn False."""
        recs = self.review()
        tid = recs[0]['id']
        out = self.losses
        (out / 'annotations.jsonl').write_text(json.dumps({'id': tid, 'exit_cause': 'trader_bug', 'learn': False,
                                                           'note': 'the stop raise bug'}) + '\n')
        r = LR.load_records(out / f"{DAY}.jsonl")[tid]
        self.assertNotIn('exit_cause', r)
        self.review()
        r = LR.load_records(out / f"{DAY}.jsonl")[tid]
        self.assertEqual((r['exit_cause'], r['learn']), ('trader_bug', False))
        self.assertEqual(r['likely_cause'][0], 'exit: trader_bug (annotated)')
        self.assertIn('- Annotation: the stop raise bug (learn: no)', (out / f"{DAY}.md").read_text())
        n = len(self.calls)
        self.review()                                    # once annotated: final again, nothing refetched
        self.assertEqual(len(self.calls), n)

    def test_summary(self):
        s = LR.summary(self.review())
        self.assertEqual((s['losses'], s['pnl']), (1, -120.0))
        self.assertEqual(s['by_account_entry_type'], {'paper / plan_limit': {'losses': 1, 'pnl': -120.0}})


class CauseTest(unittest.TestCase):
    def base(self, **over):
        rec = {'entries': [{'time': f"{DAY}T10:00:00", 'price': 2.0, 'leg': 'b1'}],
               'exits': [{'time': f"{DAY}T10:30:00", 'price': 1.9, 'leg': 'x1s'}], 'avg_buy': 2.0, 'avg_sell': 1.9,
               'cost': 2000, 'max_position_dollars': 5000, 'plan': {'buy': 2.0, 'stop': 1.9}, 'events': [],
               'tech_entry': {'price': 2.0}, 'patterns_entry': [], 'news': [], 'after': {}, 'exit_reason': 'stop'}
        rec.update(over)
        return LR.causes(rec)

    def test_each_rule(self):
        self.assertEqual(self.base(), ['stop hit (no rule matched)'])
        self.assertIn('failed / duplicate exit order', self.base(events=[{'event': 'exit_fallback'}]))
        self.assertTrue(any(c.startswith('oversize') for c in self.base(cost=10800)))
        self.assertIn('chased extended', self.base(tech_entry={'price': 2.0, 'sma50_5m': 1.7}))
        self.assertIn('chased extended', self.base(tech_entry={'price': 2.0, 'vwap': 1.9, 'macd_hist_slope3_5m': -0.01}))
        self.assertIn('bearish pattern at entry', self.base(patterns_entry=[{'direction': 'short'}, {'direction': 'short'},
                                                                         {'direction': 'long'}]))
        self.assertNotIn('bearish pattern at entry', self.base(patterns_entry=[{'direction': 'short'},
                                                                            {'direction': 'long'}]))
        self.assertIn('news fade', self.base(news=[{'time': f"{DAY} 09:30"}], price_entry_30m=1.95))
        self.assertIn('gap through the stop', self.base(exits=[{'time': f"{DAY}T10:30:00", 'price': 1.8, 'leg': 'x1s'}]))
        self.assertIn('stop too tight (back over the entry within 60 min)',
                      self.base(plan={'buy': 2.0, 'stop': 1.98}, after={'max_up_60m_pct': 6.0}))
        self.assertIn('sub-$1 slippage', self.base(avg_buy=0.5))
        self.assertIn('time stop', self.base(exit_reason='stop; runner time stop: held 61 min'))
        self.assertIn('flatten', self.base(exit_reason='flatten'))


class InternalOnlyTest(unittest.TestCase):
    def test_never_in_a_web_upload_tree(self):
        """The loss review (trades and news headlines) lives under journal/losses: no upload script sends it."""
        repo = HERE.parent.parent.parent
        for script in sorted((repo / 'automate').glob('*.sh')):
            text = script.read_text(errors='replace')
            if 'rsync' in text or 'upload' in script.name:
                self.assertNotIn('journal/losses', text.replace('--exclude=journal', ''), script.name)
                for line in text.splitlines():
                    if 'rsync' in line and ('${OSAdata}/ ' in line or 'osa_data/ ' in line):
                        self.fail(f"{script.name} uploads the whole data root: {line.strip()}")




class ToxicityCountryTest(unittest.TestCase):
    def test_a_missing_country_is_not_foreign(self):
        """11/02: a list CSV's empty Country came back as 'nan' and scored +10 'non-US (nan)'."""
        from osa_sip import toxicity
        self.assertEqual(toxicity.score({'Close': 50.0, 'Country': float('nan')}), (0, []))
        self.assertEqual(toxicity.score({'Close': 50.0, 'Country': 'nan'}), (0, []))
        self.assertEqual(toxicity.score({'Close': 50.0, 'Country': 'China', 'Market_Cap': 5e9})[0], 10)
        # install-m rules: a China company of unknown market cap counts as a China small cap (+40)
        self.assertEqual(toxicity.score({'Close': 50.0, 'Country': 'China'})[0], 50)


if __name__ == '__main__':
    unittest.main()
