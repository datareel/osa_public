# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The runner-learning job (osa_news/learn): phrase normalization and masking, the phrase / prior statistics, the
runner and volume measurements on fake bars, and one fake day end to end (fake news store, fake bar source, no
network). Offline: python3 -m unittest discover -s tests -p test_learn.py
"""

import datetime
import json
import os
import sys
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # fakes.py, also when run as tests.<name> from python/osa_news
from fakes import temp_data

from osa_news.learn import DEFAULT_SETTINGS
from osa_news.learn import calendar as cal
from osa_news.learn import job as J
from osa_news.learn import measure as M
from osa_news.learn import phrases as P
from osa_news.learn import priors as PR
from osa_news.learn import trends as T
from osa_news.learn.bars import BarCache

DAY, PREV = '2026-10-28', '2026-10-27'


def ep(day, hh, mm):
    return cal.epoch(day, datetime.time(hh, mm))


class Normalize(unittest.TestCase):
    def test_masks(self):
        t = P.normalize('Peraso Inc. (NASDAQ: PRSO) Agrees to Be Acquired by Affle for $4.20 Per Share, up 35% on '
                        'Oct. 31, 2026; 1,200 jobs', ['PRSO'], lambda s: 'Peraso Inc.')
        self.assertEqual(t, '<ticker> agrees to be acquired by affle for <usd> per share, up <pct> on <date> ; <num> jobs')

    def test_usd_units_and_iso_dates(self):
        t = P.normalize('XYZ prices $7.5 million offering on 2026-10-30', ['XYZ'])
        self.assertEqual(t, '<ticker> prices <usd> offering on <date>')

    def test_single_letter_ticker_only_in_parentheses(self):
        t = P.normalize('A big day for Agilent (NYSE: A)', ['A'])
        self.assertIn('a big day', t)
        self.assertTrue(t.endswith('<ticker>'))

    def test_ngrams_drop_stopword_only(self):
        g = P.ngrams('to be acquired by the company')
        self.assertIn('to be acquired', g)
        self.assertIn('acquired', g)
        self.assertNotIn('to be', g)
        self.assertNotIn('by the', g)
        self.assertFalse([x for x in g if x.split()[-1] in P.STOP])

    def test_item_phrases(self):
        it = {'title': 'ACME announces pricing of $10 million registered direct offering', 'summary': '',
              'symbols': ['ACME'], 'rating_rule': 'offering'}
        ph = P.item_phrases(it, lambda s: 'Acme Corp')
        self.assertIn('rule:offering', ph)
        self.assertIn('key:registered direct', ph)
        self.assertIn('key:priced offering', ph)
        self.assertIn('cat:offering', ph)
        self.assertIn('registered direct offering', ph)
        self.assertFalse([p for p in ph if 'acme' in p])


class Stats(unittest.TestCase):
    def test_beta_and_wilson(self):
        self.assertAlmostEqual(P.beta_p(0, 0, 0.1), 0.1)
        self.assertAlmostEqual(P.beta_p(5, 10, 0.1), (5 + 1) / 20)
        lo, hi = P.wilson(5, 10)
        self.assertTrue(lo < 0.5 < hi)

    def rows(self):
        rows = []
        for i in range(40):
            up = i < 8                          # base up 20 %
            ph = ['key:fda approval'] if i < 6 else ['common']
            if 30 <= i < 36:
                ph = ['key:priced offering']
            rows.append({'day': f'2026-10-{1 + i % 20:02d}', 'phrases': ph, 'key': f'k{i}', 'symbol': f'S{i % 7}', 'up': int(up), 'down': int(30 <= i < 35),
                         'rating': 'up_little', 'rule': 'no rule', 'r_next_close': 12.0 if up else -1.0,
                         'lead5_min': 10.0 if up else None, 'session': 'pre', 'price_bucket': '1-5'})
        return rows

    def test_summarize_and_rank(self):
        rows = self.rows()
        doc = P.build('/nonexistent', min_n=5, write=False, rows=rows)
        s = doc['windows']['all']['phrases']['key:fda approval']
        self.assertEqual((s['n'], s['up']), (6, 6))
        self.assertAlmostEqual(s['p_up'], (6 + 0.2 * 10) / 16, places=4)
        self.assertAlmostEqual(s['lift_up'], round(s['p_up'] / 0.2, 3), places=3)
        self.assertEqual(s['mean_move'], 12.0)
        self.assertEqual(s['rating_agrees'], 1.0)
        top_up = [r['phrase'] for r in doc['ranked']['top_up']]
        self.assertEqual(top_up[0], 'key:fda approval')
        self.assertEqual(doc['ranked']['top_down'][0]['phrase'], 'key:priced offering')
        misses = [r['phrase'] for r in doc['ranked']['rater_misses']]
        self.assertIn('key:fda approval', misses)          # up 6/6 but rated up_little

    def test_dedupe_and_min_symbols(self):
        rows = self.rows()
        for r in rows[:6]:
            r['phrases'] = r['phrases'] + ['fda', 'approval']      # same items as key:fda approval
        for r in rows[10:16]:
            r['phrases'] = r['phrases'] + ['one stock story']
            r['symbol'] = 'ONE'
        doc = P.build('/nonexistent', min_n=5, write=False, rows=rows)
        top = [r['phrase'] for r in doc['ranked']['top_up']]
        self.assertIn('key:fda approval', top)
        self.assertNotIn('fda', top)
        self.assertNotIn('one stock story', top)

    def test_auc_and_thresholds(self):
        self.assertEqual(T.auc([3, 4], [1, 2]), 1.0)
        self.assertEqual(T.auc([1, 2], [3, 4]), 0.0)
        self.assertEqual(T.auc([1], [1]), 0.5)
        rows = [{'rvol_5': 10, 'runner': 1, 'lead_to_first5_min': 4}, {'rvol_5': 6, 'runner': 0},
                {'rvol_5': 1, 'runner': 1, 'lead_to_first5_min': 30}, {'rvol_5': 0.5, 'runner': 0}]
        t = {r['threshold']: r for r in T.threshold_table(rows, 'rvol_5', (5,))}
        self.assertEqual((t[5]['flagged'], t[5]['tp'], t[5]['precision'], t[5]['recall']), (2, 1, 0.5, 0.5))

    def test_priors_score_and_backtest(self):
        rows = []
        for night in range(12):
            d = f'2026-09-{night + 1:02d}'
            for i in range(40):
                hot = i < 4
                rows.append({'day': d, 'symbol': f'S{i}', 'rule': 'buyout' if hot else 'no rule', 'rating': 'up_little',
                             'price_bucket': '1-5', 'ran': int(hot and i < 3), 'dumped': 0, 'moved': int(hot),
                             'traded_pre': 1})
        base = sum(r['ran'] for r in rows) / len(rows)
        tab = PR.table(rows, 'ran', base)
        self.assertEqual(tab['rule']['buyout']['n'], 48)
        self.assertGreater(PR.score({'rule': 'buyout'}, tab, base), PR.score({'rule': 'no rule'}, tab, base))
        bt = PR.backtest(rows, min_train=100, tops=(3,))
        self.assertGreater(bt['results']['top3']['score']['precision'], bt['results']['top3']['random_rate']['precision'])


def minute_bars(day, path):
    """path: [(hh, mm, price, volume)] -> one bar a minute from each point to the next."""
    out = []
    for (h, m, p, v), nxt in zip(path, path[1:] + [None]):
        t, end = ep(day, h, m), (ep(day, nxt[0], nxt[1]) if nxt else ep(day, h, m) + 60)
        while t < end:
            out.append([t, p, p, p, p, v, 10, p])
            t += 60
    return out


def ramp(day, start_hm, p0, p1, minutes, vol):
    t0 = ep(day, *start_hm)
    return [[t0 + 60 * i, p0 + (p1 - p0) * i / minutes] * 1 + [0] * 0 for i in range(minutes)]


def fake_bars(symbol, tf, day):
    if tf == '1Day':
        close = 10.0
        if day == DAY and symbol in ('RUN', 'MISS'):
            return [[ep(day, 0, 0), 10, 14, 10, 13.0, 1e6, 100, 12]]
        return [[ep(day, 0, 0), close, close, close, close, 1e5, 100, close]]
    if tf == '30Min':
        return [[ep(day, 4, 0) + 1800 * k, 10, 10, 10, 10, 3000, 10, 10] for k in range(32)]
    if tf == '1Min' and day == DAY:
        flat = [[ep(day, 4, 0) + 60 * k, 10, 10, 10, 10, 100, 1, 10] for k in range(960)]
        if symbol in ('RUN', 'MISS'):
            start = ep(day, 7, 0) if symbol == 'RUN' else ep(day, 8, 0)
            for b in flat:
                k = (b[0] - start) // 60
                if 0 <= k:
                    p = min(10 + 0.1 * k, 13.0)
                    b[1] = b[2] = b[3] = b[4] = b[7] = p
                    b[5] = 50000 if k < 60 else 1000
        return flat
    return []


class FakeFetch:
    def __init__(self):
        self.calls = 0

    def __call__(self, symbols, tf, start, end):
        self.calls += 1
        s = datetime.datetime.fromisoformat(start.replace('Z', '+00:00'))
        e = datetime.datetime.fromisoformat(end.replace('Z', '+00:00'))
        out = {}
        d = cal.et(s).date()
        while d <= cal.et(e).date():
            if d.weekday() < 5:
                for sym in symbols:
                    out.setdefault(sym, []).extend(fake_bars(sym, tf, d.isoformat()))
            d += datetime.timedelta(days=1)
        return out


def item(i, sym, hh, mm, rating, rule, title, day=DAY, conf=0.8):
    ts = cal.at(day, datetime.time(hh, mm))
    return {'id': f'id{i}', 'symbols': [sym], 'subjects': [sym], 'time': ts.strftime('%Y-%m-%dT%H:%M:%SZ'),
            'fetched': ts.strftime('%Y-%m-%dT%H:%M:%SZ'), 'title': title, 'summary': '', 'api': 'alpaca',
            'apis': ['alpaca'], 'publisher': 'X', 'kind': 'news', 'tags': [], 'rating': rating, 'rating_rule': rule,
            'rating_conf': conf}


class Measure(unittest.TestCase):
    def test_sessions_runner_and_times(self):
        bars = fake_bars('RUN', '1Min', DAY)
        ms = M.sessions(DAY, bars, 10.0, 13.0, DEFAULT_SETTINGS)
        pre = [m for m in ms if m['session'] == 'pre' and m['dir'] == 'up']
        self.assertEqual(len(pre), 1)
        self.assertEqual(pre[0]['first5'], ep(DAY, 7, 5))
        self.assertEqual(pre[0]['first10'], ep(DAY, 7, 10))
        self.assertAlmostEqual(pre[0]['peak_pct'], 30.0, places=1)
        self.assertFalse([m for m in ms if m['session'] == 'regular'])      # flat from the open

    def test_news_volume_baseline_and_floor(self):
        bars = fake_bars('RUN', '1Min', DAY)
        prof = M.profile([(PREV, fake_bars('RUN', '30Min', PREV))])
        self.assertAlmostEqual(prof[0], 100.0)
        v = M.news_volume(bars, prof, DAY, ep(DAY, 7, 0), 10.0, DEFAULT_SETTINGS)
        # 5 minutes of 50000 vs a baseline of 5 x 100 shares (the floor: $2000 / $10 = 200 shares a minute)
        self.assertEqual(v['vol_5'], 250000)
        self.assertAlmostEqual(v['rvol_5'], 250000 / (5 * 200), places=2)
        self.assertAlmostEqual(v['rpre_5'], 50000 / 200, places=2)
        self.assertAlmostEqual(v['ret_5'], 4.0, places=1)


class EndToEnd(unittest.TestCase):
    def setUp(self):
        self.data = temp_data()
        self.out = os.path.join(self.data, 'learn_out')
        store = os.path.join(self.data, 'news', 'store', DAY)
        os.makedirs(store)
        items = [item(1, 'RUN', 6, 55, 'explode', 'buyout', 'RUN agrees to be acquired for $13 per share in cash'),
                 item(2, 'QUIET', 10, 0, 'up_lot', 'upgrade', 'QUIET upgraded to buy'),
                 item(3, 'RUN', 2, 0, 'up_lot', 'pivotal data', 'RUN phase 3 topline met primary endpoint')]
        with open(os.path.join(store, 'news.jsonl'), 'w') as h:
            for it in items:
                h.write(json.dumps(it) + '\n')
        hist = os.path.join(self.data, 'screeners', 'sip', 'reports', 'archive', 'history')
        os.makedirs(hist)
        with open(os.path.join(hist, 'sip_universe_20261028_040001.csv'), 'w') as h:
            h.write('Ticker,Price\nMISS,10\nRUN,10\nQUIET,10\n')
        self.fetch = FakeFetch()
        now = cal.epoch('2026-11-01', datetime.time(12, 0))
        self.L = J.Learn(self.data, self.out, cache=BarCache(os.path.join(self.out, 'cache'), fetch=self.fetch),
                         now=now, hot_settings={**__import__('osa_news.hot', fromlist=['DEFAULTS']).DEFAULTS,
                                                'calibrated_conf': False})

    def test_day(self):
        r = self.L.run_day(DAY)
        recs = r['records_list']
        runners = {x['symbol']: x for x in recs if x['type'] == 'runner'}
        self.assertEqual(set(runners), {'RUN', 'MISS'})
        self.assertTrue(runners['RUN']['caught'])
        self.assertEqual(runners['RUN']['caught_by'], 'hot_sim')
        self.assertEqual(runners['RUN']['first5_et'], '07:05')
        self.assertFalse(runners['MISS']['caught'])
        miss = [x for x in recs if x['type'] == 'miss']
        self.assertEqual([(m['symbol'], m['reason']) for m in miss], [('MISS', 'no_news')])
        news = {x['symbol']: x for x in recs if x['type'] == 'news'}
        self.assertEqual(news['RUN']['runner'], 1)
        self.assertEqual(news['RUN']['lead_to_first5_min'], 10.0)
        self.assertEqual(news['QUIET']['runner'], 0)
        fa = [x for x in recs if x['type'] == 'false_alarm']
        self.assertEqual([x['symbol'] for x in fa], ['QUIET'])
        closed = [x for x in recs if x['type'] == 'closed_item']
        self.assertEqual(len(closed), 1)
        self.assertEqual((closed[0]['ran'], closed[0]['pub_slot']), (1, 'overnight'))
        self.assertTrue(r['phrase_list'])
        # append-only: a rerun adds nothing and asks the bar source nothing new
        calls = self.fetch.calls
        r2 = self.L.run_day(DAY)
        self.assertEqual(r2['new'], 0)
        self.assertEqual(self.fetch.calls, calls)
        doc = T.build(self.out)
        self.assertEqual(doc['windows']['all']['recall']['pre']['runners'], 2)
        self.assertEqual(doc['windows']['all']['recall']['pre']['caught'], 1)
        self.assertEqual(doc['windows']['all']['misses']['detect'], {'no_news': 1})

    def test_requeued_twice_makes_two_keys(self):
        """A hot entry requeued at night and again at the 4:00 open (one requeue per stage) gives two action records
        with their own keys (the stage in the key), not one key twice."""
        key = f"{2:016x}:QUIET"
        self.L.live_hot = [{'event': 'requeued', 'key': key, 'symbol': 'QUIET', 'rating': 'up_lot',
                            'rating_after': 'up_lot', 'published': f"{DAY}T04:00:00Z",
                            'fresh_at': f"{DAY}T05:00:00Z", 'stage': 'night'},
                           {'event': 'requeued', 'key': key, 'symbol': 'QUIET', 'rating': 'up_lot',
                            'rating_after': 'up_lot', 'published': f"{DAY}T04:00:00Z",
                            'fresh_at': f"{DAY}T08:00:00Z", 'stage': 'open'}]
        recs = self.L.run_day(DAY)['records_list']
        keys = [x['key'] for x in recs]
        self.assertEqual(len(keys), len(set(keys)), [k for k in keys if keys.count(k) > 1])
        live = sorted(x['key'] for x in recs if x['type'] == 'action' and x.get('source') == 'live_requeued')
        self.assertEqual(live, [f"action:hot:live_requeued:{key}:night", f"action:hot:live_requeued:{key}:open"])

    def test_unfinished_day_skipped(self):
        self.L.now = cal.epoch(DAY, datetime.time(12, 0))
        self.assertEqual(self.L.run_day(DAY)['skipped'], 'the day is not over yet')
        self.assertEqual(self.fetch.calls, 0)

    def test_append_records_dedupes(self):
        path = os.path.join(self.out, 'x.jsonl')
        self.assertEqual(J.append_records(path, [{'key': 'a'}, {'key': 'b'}]), 2)
        self.assertEqual(J.append_records(path, [{'key': 'a'}, {'key': 'c'}]), 1)
        old = 'action:hot:live_requeued:00000000000000a1:QUIET'       # a day written before the stage joined the key
        self.assertEqual(J.append_records(path, [{'key': old}]), 1)
        self.assertEqual(J.append_records(path, [{'key': old + ':night'}, {'key': old + ':open'}]), 0)
        self.assertEqual(J.append_records(path, [{'key': 'action:hot:live_requeued:00000000000000b2:ZZ:night'}]), 1)


if __name__ == '__main__':
    unittest.main()


class Surge(unittest.TestCase):
    def test_first_surge(self):
        bars = fake_bars('RUN', '1Min', DAY)
        prof = M.profile([(PREV, fake_bars('RUN', '30Min', PREV))])
        sv = M.surges(bars, prof, DAY, ep(DAY, 4, 0), ep(DAY, 9, 30), 10.0, ks=(5, 20))
        # 7:00 bar: 50000 shares in 5 min vs 5 x 200 floor -> 50x at once; up 0 % then (> 0 needed): 7:01 bar
        self.assertEqual(sv[5][0], ep(DAY, 7, 2))
        self.assertAlmostEqual(sv[5][1], 1.0, places=1)


class Sources(unittest.TestCase):
    """The Alpaca month: 'check' records from the 'checked' lines that carry a bars source, and the trends'
    primary vs Yahoo shadow comparison (catch rate, false alarms, lag, lead after the lag)."""

    def test_check_records_and_source_tables(self):
        d = temp_data()
        hot = os.path.join(d, 'news', 'hot')
        os.makedirs(hot, exist_ok=True)
        t0 = datetime.datetime(2026, 11, 2, 13, 0, tzinfo=datetime.timezone.utc)
        lines = []
        for i, (sym, va, sva, lag, slag) in enumerate((('RUN', 8.0, 6.0, 30, 210), ('RUN2', 9.0, 2.0, 40, 200),
                                                      ('FLAT', 7.0, 7.0, 35, 190), ('OLD', None, None, None, None))):
            ev = {'event': 'checked', 'key': f"k{i}:{sym}", 'symbol': sym, 'checked': J._t((t0 + datetime.timedelta(minutes=i)).timestamp())}
            if sym != 'OLD':                     # an old-format line (no source): left out
                ev.update(source='alpaca_sip', lag_sec=lag, volume_after={'5': {'ratio': va}},
                          shadow={'lag_sec': slag, 'volume_after': {'5': {'ratio': sva}}})
            lines.append(json.dumps(ev))
        with open(os.path.join(hot, 'events.jsonl'), 'w') as h:
            h.write('\n'.join(lines) + '\n')
        job = J.Learn.__new__(J.Learn)
        job.data = d
        moves = {'RUN': [{'dir': 'up', 'first5': t0.timestamp() + 20 * 60}],
                 'RUN2': [{'dir': 'up', 'first5': t0.timestamp() + 61 * 60 + 600}]}
        recs = job._checks('2026-11-02', t0.timestamp() - 3600, t0.timestamp() + 86400, moves)
        self.assertEqual([r['symbol'] for r in recs], ['RUN', 'RUN2', 'FLAT'])
        self.assertEqual((recs[0]['ran'], recs[0]['lead_min'], recs[0]['va5'], recs[0]['shadow_va5']),
                         (True, 20.0, 8.0, 6.0))
        tab = T.source_tables(recs)
        self.assertEqual(tab['primary:alpaca_sip']['catch_rate'], 1.0)         # RUN and RUN2 both flagged at 5x
        self.assertEqual(tab['primary:alpaca_sip']['false_alarms'], 1)         # FLAT
        self.assertEqual(tab['shadow:yahoo']['catch_rate'], 0.5)               # Yahoo missed RUN2 (2x)
        self.assertEqual(tab['shadow:yahoo']['median_lag_sec'], 200)
        self.assertEqual(tab['primary:alpaca_sip']['median_lead_min_after_lag'], round((20 - 0.5 + 70 - 40 / 60) / 2, 1))


class DbScan(unittest.TestCase):
    def test_from_to_pick_the_files(self):
        from osa_news.learn import db as D
        d = temp_data()
        os.makedirs(os.path.join(d, 'runners'))
        for day in ('2026-10-27', '2026-10-28', '2026-10-29'):
            with open(os.path.join(d, 'runners', f"{day}.jsonl"), 'w') as h:
                h.write(json.dumps({'type': 'runner', 'key': f"r:{day}", 'day': day, 'symbol': 'AAA'}) + '\n')
        opened = []
        real = open

        def spy(path, *a, **k):
            if str(path).endswith('.jsonl'):
                opened.append(os.path.basename(str(path)))
            return real(path, *a, **k)
        import builtins
        with unittest.mock.patch.object(builtins, 'open', spy):
            rows = D.scan(d, **{'from': '2026-10-28', 'to': '2026-10-28'})
        self.assertEqual([r['key'] for r in rows], ['r:2026-10-28'])
        self.assertEqual(opened, ['2026-10-28.jsonl'])                     # the other days' files not read


class Split(unittest.TestCase):
    def test_reverse_split_prev_close(self):
        class Cache:
            bars = {('1Day', 'S', PREV): [[0, 1, 1, 1, 0.5, 0, 0, 0]], ('1Day', 'S', DAY): [[0, 5, 5, 5, 5.0, 0, 0, 0]],
                    ('1DayAdj', 'S', PREV): [[0, 1, 1, 1, 5.0, 0, 0, 0]], ('1DayAdj', 'S', DAY): [[0, 5, 5, 5, 5.0, 0, 0, 0]]}

            def get(self, tf, s, d):
                return self.bars.get((tf, s, d), [])
        L = J.Learn.__new__(J.Learn)
        L.cache = Cache()
        # a 1-for-10 reverse split on DAY: the raw 0.50 close is 5.00 in DAY's shares, not a +900 % runner
        self.assertAlmostEqual(L.close_in('S', PREV, DAY), 5.0)
        self.assertAlmostEqual(L.close_in('S', DAY, DAY), 5.0)


class LastAndNow(unittest.TestCase):
    """learn --last (the last trading day before today) and --now (the clock a day's completeness is judged by), as
    PROD osa_news_learn --last / --now."""

    def test_last_trading_day(self):
        from osa_news.learn.cli import last_trading_day
        data = temp_data()
        self.assertEqual(last_trading_day(data, '2026-11-02'), '2026-10-30')     # Monday -> Friday
        self.assertEqual(last_trading_day(data, '2026-11-27'), '2026-11-25')     # Thanksgiving Thursday is closed

    def test_options_parse(self):
        import argparse
        from osa_news.learn.cli import add_arguments
        ap = argparse.ArgumentParser()
        add_arguments(ap)
        a = ap.parse_args(['--last', '--now', '1793404800'])
        self.assertTrue(a.last)
        self.assertEqual(a.now, 1793404800.0)
        self.assertFalse(ap.parse_args([]).last)

    def test_range_is_not_last(self):
        # --to has its own dest: a --from / --to backfill must not turn into a --last (one day) run
        import argparse
        from osa_news.learn.cli import add_arguments
        ap = argparse.ArgumentParser()
        add_arguments(ap)
        a = ap.parse_args(['--from', '2026-10-19', '--to', '2026-10-30'])
        self.assertFalse(a.last)
        self.assertEqual((a.first, a.to), ('2026-10-19', '2026-10-30'))
