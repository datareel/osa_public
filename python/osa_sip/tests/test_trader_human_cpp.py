# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Parity of the human controls and commands in C++ (cpp/osa_trader/human.h, pyjson.h; cpp/bin/osa_trader_rules) with
the Python ones (osa_sip/broker/human.py and Trader._load_human), which stay the development versions and the
reference: python3 -m unittest tests.test_trader_human_cpp (from python/osa_sip).

  pyjson    Path.read_text() + json.loads on fuzzed documents (valid, torn, mutated, bad UTF-8, a BOM): the same value
            or the same error text, which the trader writes into the ledger ("unreadable (Expecting ...)")
  controls  random controls.json files (today, another day, torn, wrong types) and ledgers with an earlier
            human_controls line: the same controls, answers and byte-identical ledgers
  commands  random command folders: the same pending commands in the same order, the same expiry, the same archive
"""

from __future__ import annotations

import datetime
import json
import os
import random
import shutil
import sys
import tempfile
import types
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE.parent.parent))

from osa_sip.broker import human  # noqa: E402
from osa_sip.broker.ledger import Ledger  # noqa: E402
from osa_sip.broker.trader import Trader  # noqa: E402
from tests.test_trader_plan_rules_cpp import BIN, jsonable, run_cpp  # noqa: E402
from tests.test_trader_risk_cpp import canon  # noqa: E402

DAY = datetime.date(2026, 11, 17)


def rand_value(r: random.Random, depth: int = 0):
    x = r.random()
    if depth > 3 or x < 0.35:
        return r.choice([0, 1, -7, 3.25, 1e-7, 12345678901, True, False, None, 'abc', 'é ü', '\U0001F600 x',
                         'tab\there', 'q"uote', 'back\\slash', '', float('nan'), 0.1, -0.0])
    if x < 0.65:
        return [rand_value(r, depth + 1) for _ in range(r.randint(0, 4))]
    return {r.choice(['a', 'b', 'day', 'tickers', 'é', 'x y']): rand_value(r, depth + 1) for _ in range(r.randint(0, 4))}


def mutate(r: random.Random, text: str) -> bytes:
    b = text.encode('utf-8')
    k = r.random()
    if k < 0.3 and b:
        return b[:r.randint(0, len(b) - 1)]                                   # torn
    if k < 0.55 and b:
        i = r.randint(0, len(b) - 1)
        return b[:i] + r.choice([b'"', b',', b':', b'}', b']', b'{', b'\\', b'x', b' ', b'\n', b'\t', b'1', b'-', b'e',
                                 b'\\u12', b'\\ud83d\\ude00', b'NaN', b'\x00']) + b[i:]
    if k < 0.7 and b:
        i = r.randint(0, len(b) - 1)
        return b[:i] + b[i + 1:]
    if k < 0.78:
        return r.choice([b'\xff', b'\xe2\x82', b'\xc3', b'\xed\xa0\x80', b'\x80']) + b
    if k < 0.82:
        return '﻿'.encode() + b
    if k < 0.9 and b:
        i = r.randint(0, len(b))
        return b[:i] + r.choice([b'\xe2\x82', b'\xf0\x9f\x98', b'\xc3\x28']) + b[i:]
    return b


def py_loads(b: bytes):
    try:
        return {'value': json.loads(b.decode('utf-8')), 'nan': False}
    except (UnicodeDecodeError, ValueError) as e:
        return {'error': str(e)}


def controls_doc(r: random.Random) -> bytes:
    doc = {'day': r.choice([str(DAY), str(DAY), str(DAY) + 'T10:00:00', '2026-11-16', None, 20261117])}
    if r.random() < 0.9:
        doc['pause_entries'] = r.choice([
            {k: r.choice([True, False, 1, 'true']) for k in r.sample(['all', 'pre', 'regular', 'post', 'other'], r.randint(0, 4))}
            | ({'reason': r.choice(['lunch', '', None, 5])} if r.random() < 0.6 else {}),
            None, [], ['all'], 'all'])
    if r.random() < 0.9:
        tickers = {}
        for t in r.sample(['IOVA', ' abc ', 'xyz', 'ABC', 'é1'], r.randint(0, 4)):
            tickers[t] = r.choice([
                {'block': r.choice([True, False, 1, None]), 'size_factor': r.choice([0.5, 2, '0.3', ' 0.05 ', 'nan', None, 'x', True, 1]),
                 'buy_offset_pct': r.choice([-0.5, 0, 3, '-9', None, 'inf']), 'reason': r.choice(['news', '', None, 7])},
                {'size_factor': 0.25}, {'block': True}, 'bad', None])
        doc['tickers'] = r.choice([tickers, tickers, tickers, ['IOVA'], 'x', None, {}])
    text = json.dumps(doc, allow_nan=True)
    if r.random() < 0.15:
        return mutate(r, text)
    if r.random() < 0.05:
        return r.choice([b'[1, 2]', b'"text"', b'', b'null'])
    return text.encode()


def command_files(r: random.Random) -> dict:
    out = {}
    now = datetime.datetime(2026, 11, 17, 10, 30, 0)
    for k in range(r.randint(0, 6)):
        when = now - datetime.timedelta(minutes=r.choice([1, 5, 14, 16, 60, 60 * 24]), seconds=r.randint(0, 59))
        tstr = r.choice([when.isoformat(), when.isoformat(timespec='seconds'), when.strftime('%Y-%m-%d %H:%M'),
                         (when + datetime.timedelta(hours=5)).isoformat() + 'Z', when.isoformat() + '-05:00',
                         when.strftime('%Y%m%dT%H%M%S'), 'bad', '', None, 12])
        d = {'id': r.choice([f"c{k}", None, '', f"c{k % 2}"]), 'ticker': r.choice(['iova ', 'ABC', '', None]),
             'action': r.choice(list(human.ACTIONS) + ['buy', None]), 'reason': r.choice(['owner', None, 3]),
             'time': tstr, 'order': r.choice(['osa261117ABCb1', None]), 'price': r.choice([1.25, '2.5', -1, 2e9, None, 'x'])}
        name = r.choice([f"{k:03d}_cmd.json", f"z{k}.json", f".h{k}.json", f"n{k}.txt"])
        out[name] = json.dumps(d).encode() if r.random() < 0.9 else r.choice([b'{torn', b'', b'[]'])
    return out


def report(h, tickers, price):
    return {'summary': h.summary(), 'source': h.source, 'day': h.day, 'active': h.active(),
            'paused': {p: h.paused(p or None) for p in ('', 'pre', 'regular', 'post')},
            'tickers': {t: {'blocked': h.blocked(t), 'size': h.size(t), 'buy_price': h.buy_price(t, price)} for t in tickers}}


def call(fn):
    try:
        return {'ok': True, 'result': jsonable(fn())}
    except Exception as e:                      # noqa: BLE001
        return {'ok': False, 'error': repr(e)}


class HumanParity(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        if not os.access(BIN, os.X_OK):
            raise AssertionError(f"{BIN} is not built: cmake --build cpp/build --target osa_trader_rules")

    def same(self, w, g) -> bool:
        if w['ok'] != g['ok']:
            return False
        return not w['ok'] or canon(w['result']) == canon(g['result'])

    def test_pyjson(self):
        cs, want = [], []
        for seed in range(6000):
            r = random.Random(seed)
            text = json.dumps(rand_value(r), allow_nan=True, ensure_ascii=r.random() < 0.5,
                              indent=r.choice([None, None, 1]))
            b = mutate(r, text) if r.random() < 0.85 else text.encode()
            cs.append(('pyjson.loads', {'hex': b.hex()}))
            want.append(py_loads(b))
        got = run_cpp(cs)
        def plain(v):                   # what the runner's JSON can carry: inf as null, lone surrogates dropped
            if isinstance(v, float) and v in (float('inf'), float('-inf')):
                return None
            if isinstance(v, dict):
                return {plain(k): plain(x) for k, x in v.items()}
            if isinstance(v, list):
                return [plain(x) for x in v]
            return v

        def carried(w):
            try:
                json.dumps(w, ensure_ascii=False).encode('utf-8')
                return True
            except UnicodeEncodeError:
                return False                # a lone surrogate (Python keeps it, UTF-8 can't)
        bad = [(w, g) for w, g in zip(want, got) if carried(w) and
               (not g['ok'] or canon(plain(w)) != canon({k: v for k, v in g['result'].items() if k != 'kind'}))]
        print(f"\npyjson parity: {len(cs)} documents, {len(bad)} differences, "
              f"{sum(1 for w in want if 'error' in w)} errors", file=sys.stderr)
        self.assertEqual(len(bad), 0, '\n'.join(f"py={w}\ncpp={g}" for w, g in bad[:6]))

    def test_controls_and_commands(self):
        n = mism = 0
        rep = []
        tickers = ['IOVA', 'ABC', 'XYZ', 'É1', ' ABC ']
        with tempfile.TemporaryDirectory() as tmp:
            for trial in range(400):
                r = random.Random(trial)
                base = Path(tmp) / f't{trial}'
                for side in ('py', 'cpp'):
                    (base / side / 'human' / 'commands').mkdir(parents=True)
                ctl = controls_doc(r) if r.random() < 0.9 else None
                cmds = command_files(r)
                led_lines = []
                if r.random() < 0.5:
                    summ = human.HumanControls.load(base / 'none', DAY).summary()
                    summ = r.choice([summ, {'pause_entries': ['all'], 'pause_reason': 'earlier',
                                            'tickers': {'IOVA': {'block': True, 'size_factor': 1.0, 'buy_offset_pct': 0.0,
                                                                 'reason': 'x'}}}])
                    led_lines.append(json.dumps({'time': '2026-11-17T09:00:00', 'event': 'human_controls',
                                                 'controls': summ, 'source': 'earlier'}))
                make_dir = r.random() < 0.05
                for side in ('py', 'cpp'):
                    md = base / side
                    if ctl is not None:
                        (md / 'human' / 'controls.json').write_bytes(ctl)
                    for name, b in cmds.items():
                        (md / 'human' / 'commands' / name).write_bytes(b)
                    if make_dir:
                        (md / 'human' / 'commands' / 'dir.json').mkdir(exist_ok=True)
                    (md / 'ledger.jsonl').write_text(''.join(x + '\n' for x in led_lines))
                price = r.choice([None, 0.95, 4.0])
                now = '2026-11-17T10:30:00'
                done = r.sample(['c0', 'c1', 'c2', '000_cmd'], r.randint(0, 2))
                # Python
                py = []
                py.append(call(lambda: report(human.HumanControls.load(base / 'py', DAY), tickers, price)))
                summ = json.loads(led_lines[0])['controls'] if led_lines else {}
                py.append(call(lambda: report(human.HumanControls.from_summary(summ, DAY, 'src'), tickers, price)))
                ns = types.SimpleNamespace(paths=types.SimpleNamespace(mode_dir=lambda mode: base / 'py'), mode='paper',
                                           day=DAY, human=None,
                                           ledger=Ledger(base / 'py' / 'ledger.jsonl',
                                                         clock=lambda: datetime.datetime.fromisoformat(now)))
                py.append(call(lambda: (Trader._load_human(ns), report(ns.human, tickers, price))[1]))

                def pend():
                    out = []
                    nowdt = datetime.datetime.fromisoformat(now)
                    for c in human.pending_commands(base / 'py', set(done)):
                        out.append({'id': c.id, 'ticker': c.ticker, 'action': c.action, 'reason': c.reason, 'time': c.time,
                                    'order': c.order, 'price': c.price, 'expired': c.expired(nowdt),
                                    'expired_started': c.expired(nowdt, True), 'file': c.path.name})
                        human.archive(c)
                    return out
                py.append(call(pend))
                g = run_cpp([('human.load', {'mode_dir': str(base / 'cpp'), 'day': str(DAY), 'tickers': tickers, 'price': price}),
                             ('human.from_summary', {'summary': summ, 'day': str(DAY), 'source': 'src', 'tickers': tickers,
                                                     'price': price}),
                             ('human.load_into', {'ledger': str(base / 'cpp' / 'ledger.jsonl'), 'mode_dir': str(base / 'cpp'),
                                                  'day': str(DAY), 'now': now, 'tickers': tickers, 'price': price}),
                             ('human.pending', {'mode_dir': str(base / 'cpp'), 'done': done, 'now': now, 'archive': True})])
                g = json.loads(json.dumps(g).replace(str(base / 'cpp'), str(base / 'py')))   # the paths in 'source'
                for k, (w, gg) in enumerate(zip(py, g)):
                    n += 1
                    if not self.same(w, gg):
                        mism += 1
                        if len(rep) < 8:
                            rep.append(f"trial {trial} call {k}: py={json.dumps(w)[:700]}\n  cpp={json.dumps(gg)[:700]}\n"
                                       f"  controls={ctl[:300] if ctl else None}")
                for side_file in ('ledger.jsonl',):
                    n += 1
                    if (base / 'py' / side_file).read_bytes() != (base / 'cpp' / side_file).read_bytes().replace(
                            str(base / 'cpp').encode(), str(base / 'py').encode()):
                        mism += 1
                        rep.append(f"trial {trial} {side_file} differs:\n{(base / 'py' / side_file).read_text()[-500:]}\n"
                                   f"{(base / 'cpp' / side_file).read_text()[-500:]}")
                pyc = sorted(str(p.relative_to(base / 'py')) for p in (base / 'py').rglob('*'))
                cpc = sorted(str(p.relative_to(base / 'cpp')) for p in (base / 'cpp').rglob('*'))
                n += 1
                if pyc != cpc:
                    mism += 1
                    rep.append(f"trial {trial} archive differs: {pyc} {cpc}")
        print(f"\nhuman controls parity: {n} checks, {mism} differences", file=sys.stderr)
        self.assertEqual(mism, 0, '\n'.join(rep))

    def test_expired(self):
        now = datetime.datetime(2026, 11, 17, 10, 30, 0)
        cs, want = [], []
        r = random.Random(3)
        for _ in range(3000):
            w = now - datetime.timedelta(minutes=r.uniform(-30, 2000))
            t = r.choice([w.isoformat(), w.isoformat(timespec='seconds'), w.strftime('%Y-%m-%d %H:%M'),
                          w.strftime('%Y-%m-%dT%H'), w.strftime('%Y%m%dT%H%M%S'), w.strftime('%Y%m%d'),
                          (w + datetime.timedelta(hours=5)).strftime('%Y-%m-%dT%H:%M:%SZ'),
                          w.strftime('%Y-%m-%dT%H:%M:%S') + r.choice(['-05:00', '+00:00', '-0500', '+05:30', '-05']),
                          w.isoformat().replace('.', ','), 'x', '', '2026-13-01', '2026-02-30T10:00', '2026-11-17T24:00'])
            c = human.Command('i', 'T', 'sell_now', time=t)
            cs.append(('human.expired', {'time': t, 'now': now.isoformat()}))
            want.append(c.expired(now))
        got = run_cpp(cs)
        bad = [(c[1]['time'], w, g) for c, w, g in zip(cs, want, got) if not g['ok'] or g['result'] != w]
        print(f"\nhuman expired parity: {len(cs)} times, {len(bad)} differences", file=sys.stderr)
        self.assertEqual(len(bad), 0, str(bad[:8]))


if __name__ == '__main__':
    unittest.main()
