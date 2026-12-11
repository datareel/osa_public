# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The store's merge batching (Store.merge_batch_sec, the news manager's merge_batch_min; 11/23/2026, option a of
store.py's design note): a merge that only adds symbols is held and written at most once per merge_batch_sec per
id; anything else is written at once and carries the held symbols; stop / day rollover / rebuild flush; another
writer's newer line is merged in. The C++ twin (osa_prod's cpp/bin/osa_news_items_selftest, OSA_NEWS_ITEMS_SELFTEST)
gives the same answers and the same files on CASE (skipped without it); automate/tests/news_merge_batch in osa_prod
holds these answers as recorded here (record_case)."""

import datetime
import glob
import json
import os
import subprocess
import sys
import unittest

from fakes import HERE, temp_data

sys.path.insert(0, os.path.join(HERE, '..', '..', 'osa_sip'))

from osa_news import manager as M  # noqa: E402
from osa_news.store import Store, symbol_only  # noqa: E402
from osa_sip import manager as sipm  # noqa: E402


def it(item_id, symbols, **kw):
    d = {'id': item_id, 'time': '2026-11-20T15:00:00Z', 'title': f'Title {item_id}', 'symbols': symbols,
         'apis': ['nasdaq'], 'kind': 'news', 'fetched': '2026-11-20T15:01:00Z', 'rating': 'up_little',
         'rating_rule': 'no rule (neutral)', 'rating_conf': 0.1}
    d.update(kw)
    return d


DAY = '2026-11-20'
# One session of requests: the C++ selftest's ops (set_now, store_add, store_flush, append_line), "@" = the root
CASE = [
    {'op': 'set_now', 'now': 1795000000},
    {'op': 'store_add', 'merge_batch_sec': 300, 'items': [it('A', ['XA']), it('B', ['XB'])]},      # new: written
    {'op': 'set_now', 'now': 1795000060},
    {'op': 'store_add', 'merge_batch_sec': 300, 'items': [it('A', ['ZA'])]},                       # held
    {'op': 'set_now', 'now': 1795000120},
    {'op': 'store_add', 'merge_batch_sec': 300, 'items': [it('A', ['WA'])]},                       # still held
    {'op': 'store_flush', 'force': False},                                                         # not due
    {'op': 'set_now', 'now': 1795000180},
    {'op': 'store_add', 'merge_batch_sec': 300, 'items': [it('B', ['VB'], summary='B summary')]},  # at once
    {'op': 'set_now', 'now': 1795000200},
    {'op': 'store_add', 'merge_batch_sec': 300, 'items': [it('A', [], summary='A summary')]},      # carries ZA, WA
    {'op': 'set_now', 'now': 1795000260},
    {'op': 'store_add', 'merge_batch_sec': 300, 'items': [it('B', ['UB'])]},                       # held at 260
    {'op': 'set_now', 'now': 1795000600},
    {'op': 'store_add', 'merge_batch_sec': 300, 'items': [it('C', ['XC'])]},                       # B due: written
    {'op': 'set_now', 'now': 1795000700},
    {'op': 'store_add', 'merge_batch_sec': 300, 'items': [it('A', ['TA'])]},                       # held
    # another writer (SIP's direct fetch) appends a newer line of A: a new publisher
    {'op': 'append_line', 'day': DAY, 'line': it('A', ['XA', 'ZA', 'WA'], summary='A summary', publishers=['P2'])},
    {'op': 'set_now', 'now': 1795001100},
    {'op': 'store_flush', 'force': False},                       # A due: the held TA merged onto the other line
    {'op': 'store_add', 'merge_batch_sec': 300, 'items': [it('C', ['YC']), it('D', ['XD'])]},      # C held, D new
    {'op': 'store_flush', 'force': True},                                                          # the stop
    {'op': 'store_flush', 'force': True},                                                          # nothing left
    {'op': 'store_add', 'merge_batch_sec': 0, 'items': [it('D', ['YD'])]},                         # off: at once
]


def run_py(case, root):
    now = [0.0]
    st = Store(root, keep_days=36500, clock=lambda: datetime.datetime.fromtimestamp(now[0], datetime.timezone.utc))
    out = []
    for r in case:
        op = r['op']
        if op == 'set_now':
            now[0] = r['now']
            a = True
        elif op == 'store_add':
            st.merge_batch_sec = r['merge_batch_sec']
            s = st.add([dict(i) for i in r['items']])
            a = {'new': s['new'], 'merged': s['merged'], 'symbols': sorted(s['symbols']),
                 'ids': [i['id'] for i in s['items']]}
        elif op == 'store_flush':
            a = {'written': st.flush(force=r['force']), 'held': len(st.held)}
        else:
            path = st.day_file(r['day'])
            with open(path, 'a', encoding='utf-8') as f:
                f.write(json.dumps(r['line'], separators=(',', ':'), ensure_ascii=False) + '\n')
            a = True
        out.append(a)
    return out


def run_cpp(case, root, binary):
    p = subprocess.Popen([binary], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                         env=dict(os.environ, TZ='America/New_York'))
    out = []
    for r in case:
        req = dict(r, news_root=root, keep_days=36500)
        if r['op'] == 'append_line':
            req = {'op': 'append_line', 'path': os.path.join(root, '..', 'db', 'news', 'store', r['day'], 'news.jsonl'),
                   'line': json.dumps(r['line'], separators=(',', ':'), ensure_ascii=False)}
        p.stdin.write(json.dumps(req) + '\n')
        p.stdin.flush()
        a = json.loads(p.stdout.readline())
        if r['op'] == 'store_add' and isinstance(a, dict) and 'new' in a:
            a = {'new': a['new'], 'merged': a['merged'], 'symbols': sorted(a['symbols']),
                 'ids': [i['id'] for i in a['items']]}
        elif r['op'] in ('set_now', 'append_line'):
            a = True
        out.append(a)
    p.stdin.close()
    p.wait()
    return out


def tree(data):
    """The store's files: the day file's bytes, each by_symbol file's items."""
    with open(os.path.join(data, 'db', 'news', 'store', DAY, 'news.jsonl'), encoding='utf-8') as f:
        day = f.read()
    idx = {}
    for p in sorted(glob.glob(os.path.join(data, 'db', 'news', 'by_symbol', '*.json'))):
        with open(p, encoding='utf-8') as f:
            idx[os.path.basename(p)] = json.load(f)['items']
    return day, idx


def fresh():
    d = temp_data()
    os.makedirs(os.path.join(d, 'db', 'news'), exist_ok=True)
    return d


def record_case(folder):
    """Writes CASE, the Python answers and the files to folder (osa_prod's automate/tests/news_merge_batch)."""
    d = fresh()
    answers = run_py(CASE, os.path.join(d, 'news'))
    day, idx = tree(d)
    with open(os.path.join(folder, 'requests.jsonl'), 'w') as f:
        f.writelines(json.dumps(r) + '\n' for r in CASE)
    with open(os.path.join(folder, 'answers.jsonl'), 'w') as f:
        f.writelines(json.dumps(a, sort_keys=True) + '\n' for a in answers)
    with open(os.path.join(folder, 'day.jsonl'), 'w', encoding='utf-8') as f:
        f.write(day)
    with open(os.path.join(folder, 'by_symbol.json'), 'w', encoding='utf-8') as f:
        json.dump(idx, f, indent=1, sort_keys=True)
        f.write('\n')


class MergeBatchTest(unittest.TestCase):
    def setUp(self):
        self.data = fresh()
        self.root = os.path.join(self.data, 'news')
        self.answers = run_py(CASE, self.root)
        self.day, self.idx = tree(self.data)
        self.lines = [json.loads(x) for x in self.day.splitlines()]

    def test_symbol_only(self):
        a = it('A', ['X'])
        self.assertTrue(symbol_only(a, dict(a, symbols=['X', 'Y'], subjects=['Y'])))
        self.assertFalse(symbol_only(a, dict(a, symbols=['X', 'Y'], summary='s')))
        self.assertFalse(symbol_only(a, dict(a)))

    def test_held_written_with_the_next_other_change(self):
        ids = [x['id'] for x in self.lines]
        # A: new, then its summary line carrying the held ZA and WA, then the held TA onto the other writer's line
        a = [x for x in self.lines if x['id'] == 'A']
        self.assertEqual(a[1]['symbols'], ['XA', 'ZA', 'WA'])
        self.assertEqual(a[1]['summary'], 'A summary')
        self.assertEqual(a[-1]['symbols'], ['XA', 'ZA', 'WA', 'TA'])
        self.assertEqual(a[-1]['publishers'], ['P2'])                 # the other writer's change is kept
        self.assertEqual(len(a), 4)                                   # 2 writes, the other line, 1 flush
        self.assertEqual(ids.count('B'), 3)                           # new, summary (with VB), the flush of UB
        self.assertEqual(self.answers[6], {'written': 0, 'held': 1})  # not due yet
        self.assertEqual(self.answers[19], {'written': 1, 'held': 0})

    def test_stop_flushes_everything(self):
        self.assertEqual(self.answers[21], {'written': 1, 'held': 0})     # C's YC
        self.assertEqual(self.answers[22], {'written': 0, 'held': 0})
        c = [x for x in self.lines if x['id'] == 'C']
        self.assertEqual(c[-1]['symbols'], ['XC', 'YC'])

    def test_off_is_as_before(self):
        """Without the other writer's line, batch on and off end with the same final item per id and the same
        by_symbol items, in fewer lines."""
        case = [r for r in CASE if r['op'] != 'append_line'] + [{'op': 'store_flush', 'force': True}]
        runs = {}
        for sec in (0, 300):
            d = fresh()
            run_py([dict(r, merge_batch_sec=sec) if r['op'] == 'store_add' else r for r in case], os.path.join(d, 'news'))
            day, idx = tree(d)
            final = {}
            for x in day.splitlines():
                j = json.loads(x)
                final[j['id']] = j
            runs[sec] = (final, idx, len(day.splitlines()))
        self.assertEqual(runs[0][0], runs[300][0])
        self.assertEqual(runs[0][1], runs[300][1])
        self.assertLess(runs[300][2], runs[0][2])

    def test_cpp_parity(self):
        binary = os.environ.get('OSA_NEWS_ITEMS_SELFTEST')
        if not binary or not os.access(binary, os.X_OK):
            self.skipTest('OSA_NEWS_ITEMS_SELFTEST (osa_prod cpp/bin/osa_news_items_selftest) not set')
        d = fresh()
        answers = run_cpp(CASE, os.path.join(d, 'news'), binary)
        self.assertEqual(answers, self.answers)
        self.assertEqual(tree(d), (self.day, self.idx))


class ManagerFlushTest(unittest.TestCase):
    """merge_batch_min (hot reloaded): set on the store, 0 flushes; the stop and a day rollover flush."""

    def make(self, minutes):
        data = temp_data()
        files = sipm.Files(os.path.join(data, 'var', 'osa_news_manager'))
        files.create()
        cfg = os.path.join(data, 'cfg.json')
        with open(cfg, 'w') as f:
            json.dump({'apis': [], 'gate': '', 'runner_detector': False, 'ingest': False, 'news_db_enabled': False,
                       'check_quote': False, 'merge_batch_min': minutes}, f)
        return M.NewsManager(files, cfg, data=data, clock=lambda: 1795000000.0, gate_runner=lambda argv: 0), cfg

    def test_setting_and_reload(self):
        m, cfg = self.make(5)
        self.assertEqual(m.store.merge_batch_sec, 300)
        self.assertEqual(M.load_config()['merge_batch_min'], 5)       # the default
        m.store.held['x'] = {'day': DAY, 'item': it('x', ['A']), 'base': None, 'since': 0}
        conf = dict(m.config, merge_batch_min=0)
        m._apply_config(conf)
        self.assertEqual(m.store.merge_batch_sec, 0)
        self.assertEqual(m.store.held, {})                            # 0: written at once
        self.assertTrue(os.path.exists(m.store.day_file(DAY)))

    def test_day_rollover_flushes(self):
        m, _ = self.make(5)
        import time
        m.flush_store(1795000000.0)
        # the store's own clock (the real one) says when a held merge is due: held just now, not due
        m.store.held['x'] = {'day': DAY, 'item': it('x', ['A']), 'base': None, 'since': time.time()}
        m.flush_store(1795000010.0)
        self.assertEqual(len(m.store.held), 1)                        # same day, not due
        m.flush_store(1795000000.0 + 86400)
        self.assertEqual(m.store.held, {})


if __name__ == '__main__':
    unittest.main()
