# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Webull Level 2 is NON-DISPLAY data (no redistribution, display or storage): broker/depth.py keeps the book in memory
only. With a fake broker returning a 20-level book (distinctive prices and sizes), a full trader day with
book_narrative on (the entry, held samples, the exit fills):
  - writes nothing under depth_dir (it does not even exist) and no file the same day without depth reads does not;
  - its ledger lines carry none of the book keys and no book price or size anywhere;
  - its log output has no book number;
  - book_narrative (entry line and each exit fill) holds only the enum strings of depth.NARRATIVE_ENUMS /
    NARRATIVE_LISTS (no int, float or bool anywhere, lists capped) and reason strings under 'reasons';
  - with the key off there is no field and no book read; depth_shadow off: every bucket 'unknown', book 'off'.
Offline: python3 -m unittest tests.test_depth_nondisplay (from python/osa_sip)
"""

from __future__ import annotations

import json
import logging
import re
import sys
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent.parent / 'osa_news'))

from osa_sip.broker import depth  # noqa: E402
from osa_sip.broker.base import BrokerError  # noqa: E402

T0 = 1793700000.0                   # an epoch on 2026-11-03 (ET)
BID0, ASK0, TICK = 9.973, 9.987, 0.01
LEVEL_SIZE, WALL_SIZE, PRINT_SIZE = 137, 7919, 211
WALL_AT = round(ASK0 + 3 * TICK, 3)        # 10.017: an ask wall within 2 % of the price
BOOK_PRICES = {round(BID0 - i * TICK, 3) for i in range(20)} | {round(ASK0 + i * TICK, 3) for i in range(20)}
BOOK_SIZES = {LEVEL_SIZE, WALL_SIZE, PRINT_SIZE}
BOOK_NUMBERS = BOOK_PRICES | BOOK_SIZES | {round(100 * (ASK0 - BID0) / ((ASK0 + BID0) / 2), 4)}   # + the spread %
NUMBER_RE = re.compile(r'(?<![\w.])(' + '|'.join(re.escape(f"{x:g}") for x in sorted(BOOK_NUMBERS)) + r')(?![\w])')


def deep_book(n=20, walls=None):
    walls = {WALL_AT: WALL_SIZE} if walls is None else walls
    bids = [{'price': f"{BID0 - i * TICK:.3f}", 'size': str(LEVEL_SIZE)} for i in range(n)]
    asks = [{'price': f"{ASK0 + i * TICK:.3f}", 'size': str(LEVEL_SIZE)} for i in range(n)]
    for lv in bids + asks:
        p = round(float(lv['price']), 3)
        if p in walls:
            lv['size'] = str(walls[p])
    return {'symbol': 'RUN', 'bids': bids, 'asks': asks}


class BookBroker:
    """Webull's depth / tick reads: a 20-level book (max_levels 1: Nasdaq Basic, more refused) and prints at the
    book's prices."""

    def __init__(self, max_levels=50, walls=None):
        self.max_levels, self.walls = max_levels, walls
        self.asked, self.tick_calls = [], 0
        self.depth_options = {'depth_shadow': True, 'depth_levels': 20}

    def depth_quote(self, symbol, n):
        self.asked.append(n)
        if n > self.max_levels:
            raise BrokerError('depth: HTTP Status: 417, Code: ILLEGAL_PARAMETER, Msg: depth not more than 1',
                              417, 'ILLEGAL_PARAMETER')
        return deep_book(min(n, 20, self.max_levels), self.walls)

    def ticks(self, symbol, count=200):
        self.tick_calls += 1
        return {'result': [{'time': str(int(T0 * 1000)), 'price': f"{ASK0:.3f}", 'volume': str(PRINT_SIZE)}]}


def fake_trades(symbol, start, end):
    return [(end - 30, 10.0, 50), (end - 20, 10.0, 300)]


def walk(x, path=''):
    """(path, leaf) for every leaf of a JSON value; dict keys as paths."""
    if isinstance(x, dict):
        for k, v in x.items():
            yield from walk(v, f"{path}.{k}")
    elif isinstance(x, list):
        for i, v in enumerate(x):
            yield from walk(v, f"{path}[{i}]")
    else:
        yield path, x


def keys_of(x):
    if isinstance(x, dict):
        for k, v in x.items():
            yield k
            yield from keys_of(v)
    elif isinstance(x, list):
        for v in x:
            yield from keys_of(v)


def files_under(root: Path) -> set:
    return {str(p.relative_to(root)) for p in root.rglob('*') if p.is_file()}


class NarrativeShape:
    """Asserts a narrative holds only the allowed enum strings (and reason strings under 'reasons')."""

    def assert_narrative(self, narr):
        self.assertIsInstance(narr, dict)
        allowed = set(depth.NARRATIVE_ENUMS) | set(depth.NARRATIVE_LISTS) | {depth.NARRATIVE_REASONS}
        self.assertEqual(set(narr), allowed)
        for path, leaf in walk(narr):
            self.assertNotIsInstance(leaf, (bool, int, float), path)
            self.assertIsInstance(leaf, str, path)
        for k, enum in depth.NARRATIVE_ENUMS.items():
            self.assertIn(narr[k], enum, k)
        for k, item_enums in depth.NARRATIVE_LISTS.items():
            self.assertIsInstance(narr[k], list)
            self.assertLessEqual(len(narr[k]), depth.NARRATIVE_LIST_CAP)
            for item in narr[k]:
                self.assertEqual(set(item), set(item_enums), k)
                for ik, enum in item_enums.items():
                    self.assertIn(item[ik], enum, f"{k}.{ik}")
        reasons = narr[depth.NARRATIVE_REASONS]
        self.assertIsInstance(reasons, list)
        self.assertLessEqual(len(reasons), depth.NARRATIVE_LIST_CAP)
        self.assertTrue(all(isinstance(r, str) for r in reasons))


class TraderDayTests(unittest.TestCase, NarrativeShape):
    """A full trader day (entry, held passes, target fills) through test_broker's Harness."""

    def setUp(self):
        depth.reset_memory()
        self.patch = mock.patch.object(depth, 'alpaca_trades', fake_trades)
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        depth.reset_memory()

    def day(self, broker=None, narrative=True):
        """(ledger records, files written under the data root, log text, data root existed-dirs check)."""
        from test_broker import Harness, at, plan_row, v1_settings
        h = Harness([plan_row()], settings=v1_settings(book_narrative=narrative))
        logger = logging.getLogger('osa_sip')
        old = logger.level
        try:
            if broker is not None:
                for k in ('depth_quote', 'ticks', 'depth_options'):
                    setattr(h.broker, k, getattr(broker, k))
            with self.assertLogs('osa_sip', level='DEBUG') as cm:
                logger.setLevel(logging.DEBUG)
                logging.getLogger('osa_sip').debug('start')
                outs = [h.cycle(at(9, 40)), h.cycle(at(9, 50), Intraday_Last=9.75),
                        h.cycle(at(10, 0), Intraday_Last=10.0), h.cycle(at(10, 30), Intraday_Last=10.5),
                        h.cycle(at(11, 0), Intraday_Last=10.9)]
                if broker is not None:
                    t = h.trader(at(11, 1))
                    t._prices = {'RUN': 10.0}
                    t.sample_entry = t._book_narrative('RUN', 10.0, 51)     # a direct entry sample too
            root = Path(h.paths.data_dir) if hasattr(h.paths, 'data_dir') else Path(h.tmp.name)
            recs = h.trader(at(11, 2)).ledger.records
            return recs, files_under(Path(h.tmp.name)), '\n'.join(cm.output), outs, root, Path(h.tmp.name)
        finally:
            logger.setLevel(old)
            h.close()

    def test_no_files_no_book_values_no_log_numbers(self):
        base_recs, base_files, _l, base_outs, _r, _t = self.day(None, narrative=False)
        b = BookBroker()
        recs, files, logs, outs, _root, tmp = self.day(b)
        self.assertEqual(outs, base_outs)                       # the same trading
        self.assertGreater(len(b.asked), 3)                     # entry, held and exit reads happened
        # 1. nothing under depth_dir (not even the directory) and no other new file
        self.assertFalse([f for f in files if f.startswith('var/osa_sip/depth')])
        self.assertEqual(files, base_files)
        # 2. no book key, no depth line, no book number in any ledger line
        self.assertFalse([r for r in recs if r['event'] in depth.NON_DISPLAY_EVENTS])
        bad = set(depth.NON_DISPLAY_KEYS)
        for r in recs:
            plain = {k: v for k, v in r.items() if k != 'book_narrative'}   # its own keys: assert_narrative
            self.assertFalse(bad & set(keys_of(plain)), r)
            if (r.get('shadow') or {}).get('tape_source') not in (None, 'alpaca'):
                self.fail(f"Webull tape persisted: {r}")
            for path, leaf in walk(r):
                if isinstance(leaf, (int, float)) and not isinstance(leaf, bool):
                    self.assertNotIn(round(float(leaf), 4), BOOK_NUMBERS, f"{r['event']}{path}")
        # 3. no book number in the log output
        self.assertIsNone(NUMBER_RE.search(logs), NUMBER_RE.search(logs) and logs)
        # the narratives: on the entry line and on each sell fill
        entry = [r for r in recs if r['event'] == 'entry_levels']
        self.assertEqual(len(entry), 1)
        self.assert_narrative(entry[0]['book_narrative'])
        self.assertEqual(entry[0]['book_narrative']['kind'], 'entry')
        self.assertEqual(entry[0]['book_narrative']['book'], 'level2')
        sells = [r for r in recs if r['event'] == 'status' and r['client_order_id'][-3:-1] != 'b1'
                 and r.get('filled_qty')]
        exits = [r for r in recs if 'book_narrative' in r and r['event'] == 'status']
        self.assertTrue(exits)
        for r in exits:
            self.assert_narrative(r['book_narrative'])
            self.assertEqual(r['book_narrative']['kind'], 'exit')
        self.assertTrue(sells)
        buys = [r for r in recs if r['event'] == 'status' and 'b1' in r['client_order_id']]
        self.assertFalse([r for r in buys if 'book_narrative' in r])     # an entry fill is not an exit
        # the file text too (what the ledger writes)
        text = ''.join(p.read_text() for p in tmp.rglob('*.jsonl'))
        self.assertNotIn(str(WALL_SIZE), text)
        self.assertNotIn(f"{BID0:g}", text)

    def test_key_off_no_field_no_read(self):
        b = BookBroker()
        recs, _f, _l, _o, _r, _t = self.day(b, narrative=False)
        self.assertFalse([r for r in recs if 'book_narrative' in r])
        self.assertEqual((b.asked, b.tick_calls), ([], 0))

    def test_depth_shadow_off_unknown(self):
        b = BookBroker()
        b.depth_options = {'depth_shadow': False, 'depth_levels': 20}
        recs, _f, _l, _o, _r, _t = self.day(b)
        narr = [r['book_narrative'] for r in recs if 'book_narrative' in r]
        self.assertTrue(narr)
        for n in narr:
            self.assert_narrative(n)
            self.assertEqual(n['book'], 'off')
            self.assertEqual({n[k] for k in depth.NARRATIVE_ENUMS if k not in ('kind', 'book', 'gate')},
                             {depth.UNKNOWN})
        self.assertEqual(b.asked, [])

    def test_live_has_no_narrative(self):
        from test_broker import Harness, at, v1_settings
        h = Harness(settings=v1_settings(book_narrative=True))
        try:
            b = BookBroker()
            for k in ('depth_quote', 'ticks', 'depth_options'):
                setattr(h.broker, k, getattr(b, k))
            t = h.trader(at(10, 0))
            t.mode = 'live'
            self.assertEqual(t._book_narrative('RUN', 10.0, 50), {})
            self.assertEqual(b.asked, [])
        finally:
            h.close()


class NarrativeTests(unittest.TestCase, NarrativeShape):
    def setUp(self):
        self.t = T0
        self.mem = {}

    def col(self, broker):
        return depth.DepthCollector(broker, 20, clock=lambda: self.t, trades=None, memory=self.mem)

    def test_level2_buckets(self):
        n = self.col(BookBroker()).book_narrative('RUN', 9.98, 51, 'BUY')
        self.assert_narrative(n)
        self.assertEqual((n['book'], n['spread'], n['imbalance'], n['wall_above_within_pct'],
                          n['wall_below_within_pct'], n['spoof_seen'], n['spoof_count_bucket']),
                         ('level2', 'tight', 'strong_ask', 'yes', 'no', 'no', '0'))
        self.assertEqual(n['depth_vs_size'], 'deep')                    # thousands of shares vs 51
        self.assertEqual(n['large_orders'], [{'side': 'ask', 'distance': 'within_1pct', 'size': 'gt50x',
                                              'behavior': 'added'}])
        self.t += 30
        self.assertEqual(self.col(BookBroker()).book_narrative('RUN', 9.98, 51)['large_orders'][0]['behavior'], 'held')
        thin = self.col(BookBroker()).book_narrative('RUN', 9.98, 1_000_000, 'SELL')
        self.assertEqual(thin['depth_vs_size'], 'thin')

    def test_spoof_pulled_as_price_approaches(self):
        b = BookBroker()
        c = self.col(b)
        c.book_narrative('RUN', 9.98, 50)
        b.walls = {}                                                    # the wall goes, no prints near it ...
        b.ticks = lambda symbol, count=200: {'result': []}
        self.t += 20
        n = c.book_narrative('RUN', WALL_AT - TICK, 50)                 # ... as the price came within 1 tick
        self.assert_narrative(n)
        self.assertEqual((n['spoof_seen'], n['spoof_count_bucket']), ('yes', '1'))
        self.assertEqual(n['spoofs'], [{'side': 'ask', 'lifetime': '5to30s'}])
        self.assertIn({'side': 'ask', 'distance': 'within_1pct', 'size': 'gt50x', 'behavior': 'pulled'},
                      n['large_orders'])
        self.assertEqual(depth._distance_bucket(ASK0, 9.98, ASK0, TICK), 'at_touch')
        self.assertEqual(depth._distance_bucket(10.4, 9.98, ASK0, TICK), 'beyond')
        self.assertEqual(depth._count_bucket(3), '2-3')
        self.assertEqual(depth._count_bucket(7), '4+')

    def test_level1_and_no_book_are_unknown(self):
        n = self.col(BookBroker(max_levels=1)).book_narrative('RUN', 9.98, 51)
        self.assert_narrative(n)
        self.assertEqual(n['book'], 'level1')
        self.assertEqual(n['spread'], 'tight')                          # the top of book still gives the spread
        for k in ('wall_above_within_pct', 'wall_below_within_pct', 'spoof_seen', 'spoof_count_bucket'):
            self.assertEqual(n[k], depth.UNKNOWN, k)
        self.assertEqual((n['large_orders'], n['spoofs']), ([], []))

        class Skip(BookBroker):
            def depth_quote(self, symbol, n):
                return None
        n = self.col(Skip()).book_narrative('RUN', 9.98, 51, reasons=['entry skipped: depth thin vs size'])
        self.assert_narrative(n)
        self.assertEqual(n['book'], 'none')
        self.assertEqual(n['reasons'], ['entry skipped: depth thin vs size'])

    def test_lists_capped(self):
        walls = {round(ASK0 + i * TICK, 3): WALL_SIZE for i in range(1, 9)}
        walls.update({round(BID0 - i * TICK, 3): WALL_SIZE for i in range(1, 9)})
        b = BookBroker(walls=walls)
        b.depth_quote = lambda symbol, n: {'symbol': 'RUN', 'bids': [
            {'price': f"{BID0 - i * TICK:.3f}", 'size': str(walls.get(round(BID0 - i * TICK, 3), 10))}
            for i in range(20)], 'asks': [
            {'price': f"{ASK0 + i * TICK:.3f}", 'size': str(walls.get(round(ASK0 + i * TICK, 3), 10))}
            for i in range(20)]}
        n = self.col(b).book_narrative('RUN', 9.98, 51)
        self.assert_narrative(n)
        self.assertEqual(len(n['large_orders']), depth.NARRATIVE_LIST_CAP)

    def test_no_files_and_watch_prints_buckets_only(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            out = []
            c = depth.DepthCollector(BookBroker(), 20, clock=iter([T0, T0, T0 + 1, T0 + 120] * 3).__next__,
                                     trades=None, memory={})
            depth.watch(c, ['RUN'], 1, sleep=lambda s: None, out=out.append)
            self.assertTrue(out)
            text = '\n'.join(out)
            self.assertIsNone(NUMBER_RE.search(text), text)
            self.assertIn('book=level2', text)
            self.assertFalse(depth.depth_dir(tmp).exists())
            self.assertEqual(list(Path(tmp).iterdir()), [])


class OldLedgerTests(unittest.TestCase):
    """11/03 lines: readers tolerate them and never show their book values."""

    OLD_ENTRY = {'time': '2026-11-03T09:34:00', 'event': 'entry_levels', 'ticker': 'RUN', 'levels': {'Buy_Start': 9.8},
                 'shadow': {'vwap_ext_gt8': False, 'spread_pct': 0.14, 'ask_wall': True, 'ask_wall_price': 10.017,
                            'bid_stack_depth': 2740, 'tape_source': 'webull', 'tape_avg_size': 211.0,
                            'tape_burst': False}}

    def test_scrub(self):
        r = depth.scrub_record(self.OLD_ENTRY)
        self.assertEqual(r['shadow'], {'vwap_ext_gt8': False})
        self.assertIn('spread_pct', self.OLD_ENTRY['shadow'])           # the caller's record is not changed
        alp = depth.scrub_shadow({'tape_source': 'alpaca', 'tape_burst': True, 'depth_levels': 20})
        self.assertEqual(alp, {'tape_source': 'alpaca', 'tape_burst': True})
        self.assertIsNone(depth.scrub_record({'event': 'depth_sample', 'shadow': {'spread_pct': 1}}))
        self.assertIsNone(depth.scrub_record({'event': 'depth_wall', 'price': 10.0}))
        self.assertEqual(depth.scrub_record({'event': 'placed'}), {'event': 'placed'})

    def test_export_scrubs_the_old_lines(self):
        """The trade packet export copies entry lines through the scrub."""
        from osa_sip import journal_export
        self.assertIs(journal_export.scrub_record, depth.scrub_record)


if __name__ == '__main__':
    unittest.main()
