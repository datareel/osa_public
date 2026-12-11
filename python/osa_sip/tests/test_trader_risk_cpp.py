# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Parity of the ledger fold and the risk checks in C++ (cpp/osa_trader/ledger.h, risk.h; cpp/bin/osa_trader_rules)
with the Python ones (osa_sip/broker/ledger.py DayState / Ledger._fold, risk.py), which stay the development versions
and the reference: python3 -m unittest tests.test_trader_risk_cpp (from python/osa_sip).

Ledgers: every real day ledger on this node (read only: $OSA_DATA/trading/<api>/<mode>/*.jsonl and the dev cores'
trading folders) plus seeded random days (entries, partial fills, exits, replaces, rejects, errors, carries, lockouts,
fallbacks). The fold must give the same state (floats bit for bit), and every risk check the same answer.
"""

from __future__ import annotations

import dataclasses
import datetime
import json
import os
import random
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE.parent.parent))

from osa_sip import market_calendar  # noqa: E402
from osa_sip.broker import planner, risk  # noqa: E402
from osa_sip.broker.ledger import Ledger  # noqa: E402
from osa_sip.broker.settings import TradeSettings  # noqa: E402
from tests.test_trader_plan_rules_cpp import BIN, _nan_none, jsonable, run_cpp  # noqa: E402


def _num_float(v):
    """Sums of an empty list are int 0 in Python and 0.0 in C++: numbers compare as floats (bit for bit)."""
    if isinstance(v, bool) or v is None:
        return v
    if isinstance(v, int):
        return float(v)
    if isinstance(v, dict):
        return {k: _num_float(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_num_float(x) for x in v]
    return v


def canon(v) -> str:
    return json.dumps(_num_float(_nan_none(jsonable(v))), sort_keys=True, allow_nan=True)

DATA = Path(os.environ.get('OSA_DATA', os.environ.get('OSAdata', Path.home() / 'osa_data')))
RANDOM_DAYS = int(os.environ.get('OSA_RISK_DAYS', '400'))
TICKERS = ['ABC', 'XYZ', 'NVDA', 'SUB1', 'LONGTICKERNAMEQ']


def real_ledgers() -> list:
    out = []
    for root in [DATA / 'trading'] + sorted((DATA / 'cores').glob('*/trading')):
        for f in sorted(root.glob('*/*/*.jsonl')) + sorted(root.glob('*/*.jsonl')):
            if f.name[:4].isdigit():
                recs = []
                for line in f.read_text(errors='replace').splitlines():
                    line = line.strip()
                    if line:
                        try:
                            recs.append(json.loads(line))
                        except ValueError:
                            pass
                if recs:
                    out.append(recs)
    return out


def random_day(seed: int) -> list:
    r = random.Random(seed)
    t = datetime.datetime(2026, 11, 17, 4, 0, 0)
    recs = []

    def add(event, **d):
        nonlocal t
        t += datetime.timedelta(seconds=r.randint(1, 600))
        recs.append({'time': t.isoformat(timespec='seconds'), 'event': event, **d})

    add('start_of_day', settled_cash=r.choice([None, 2500.0, 10000.0, 0.0]))
    if r.random() < 0.3:
        add('start_of_day', settled_cash=7777.0)
    if r.random() < 0.2:
        add('adopted_carry', ticker=r.choice(TICKERS), shares=r.choice([10, 0, 25.0, None]),
            mark=r.choice([None, 0, 3.21]), avg_cost=r.choice([None, 2.5]))
    orders = []
    for _ in range(r.randint(0, 25)):
        k = r.random()
        tk = r.choice(TICKERS)
        if k < 0.3:
            row = {'Ticker': tk, 'Buy_Start': r.choice([0.5, 2.0, 15.0]), 'Stop_Exit': 0.4, 'Add_Price': 0.45,
                   'Sell_Target_1': 20.0, 'Sell_Target_2': 25.0}
            row['Stop_Exit'] = row['Buy_Start'] * 0.9
            row['Add_Price'] = row['Buy_Start'] * 0.95
            for i in planner.entry_intents(row, r.choice(['full', 'scale_in']), TradeSettings(), t.date()):
                add('placed', intent=i.record(), order_id=f"o{len(recs)}", version=r.choice([1, 2]))
                orders.append(i.record())
            add('entry_mode', ticker=tk, mode=r.choice(['full', 'scale_in']))
        elif k < 0.45 and orders:
            o = r.choice(orders)
            q = o['quantity']
            add('status', client_order_id=o['client_order_id'], status=r.choice(['PARTIAL_FILLED', 'FILLED', 'CANCELLED']),
                filled_qty=r.choice([q, q // 2, 0, None, float(q)]), filled_price=r.choice([None, o.get('limit_price') or 1.0,
                                                                                          (o.get('limit_price') or 1.0) * 1.01]))
        elif k < 0.55:
            held = r.randint(1, 50)
            for i in planner.exit_intents(tk, held, {'Sell_Target_1': 3.0, 'Sell_Target_2': 3.5, 'Stop_Exit': 2.0},
                                          r.choice(['split', 'target1']), t.date(), r.randint(1, 3)):
                add('placed', intent=i.record(), order_id=f"o{len(recs)}", version=r.randint(1, 4))
                orders.append(i.record())
        elif k < 0.6 and orders:
            o = r.choice(orders)
            add('replaced', client_order_id=o['client_order_id'], limit_price=r.choice([1.5, 2.25]),
                stop_price=r.choice([None, 1.9]), quantity=r.choice([1, 5]))
        elif k < 0.67:
            add('reject', ticker=tk, side=r.choice(['BUY', 'SELL']), order_type='LIMIT', price=r.choice([None, 1.234, 5]),
                session=r.choice(['pre', 'regular', None]), counts=r.choice([True, False, None]))
        elif k < 0.72:
            add('error', counts=r.choice([True, False]))
        elif k < 0.76:
            add('cycle_ok')
        elif k < 0.8:
            add('lockout', ticker=tk, session=r.choice(['pre', 'regular', None]))
        elif k < 0.84:
            add('exit_fallback', ticker=tk, session='regular', time=r.choice([None, t.isoformat()]))
        elif k < 0.87:
            add('stop_level', ticker=tk, stop_price=1.11)
        elif k < 0.9:
            add('exit_mode', ticker=tk, mode='target1')
        elif k < 0.92:
            add('flattened')
        else:
            add('positions', note='ignored')
    return recs


def settings_variants() -> list:
    a = TradeSettings()
    b = TradeSettings()
    for k, v in (('extended_hours', True), ('open_bridge', True), ('max_open_positions', 1), ('max_orders_per_day', 3),
                 ('max_position_dollars', 100.0), ('max_total_exposure', 150.0), ('max_daily_loss', 5.0),
                 ('max_api_errors', 1), ('reject_storm_tickers', 1), ('reject_storm_minutes', 600)):
        setattr(b, k, v)
    return [a, b]


def state_dict(st, prices) -> dict:
    d = {
        'orders': st.orders,
        'holdings': {t: {**dataclasses.asdict(h), 'shares': h.shares, 'avg_cost': h.avg_cost, 'realized': h.realized}
                     for t, h in st.holdings.items()},
        'entry_modes': st.entry_modes, 'exit_modes': st.exit_modes, 'exit_versions': st.exit_versions,
        'stops': st.stops, 'start_cash': st.start_cash, 'placed': st.placed, 'error_streak': st.error_streak,
        'flattened': st.flattened, 'rejects': st.rejects, 'fallbacks': {k: list(v) for k, v in st.fallbacks.items()},
        'lockouts': st.lockouts, 'held': list(st.held()), 'working_buy_cost': st.working_buy_cost(),
        'bought_cost': st.bought_cost(), 'exposure': st.exposure(prices), 'sold_proceeds': st.sold_proceeds(),
        'day_pnl': st.day_pnl(prices), 'entries': st.entries(), 'tickers_traded': sorted(st.tickers_traded()),
        'open_orders': len(st.open_orders())}
    return d


def fold(recs):
    lg = Ledger(Path('/nonexistent/osa_risk_test.jsonl'))
    lg.records = recs
    return lg.state()


def calls(recs: list, s, sd: dict, r: random.Random) -> list:
    out = []
    prices = r.choice([{}, {t: r.choice([None, 0, 1.0, 2.5, 3.3]) for t in TICKERS}])
    try:
        st = fold(recs)
    except Exception:
        st = None
    base = {'records': recs, 'prices': prices, 'settings': sd}
    out.append(('ledger.fold', lambda: state_dict(fold(recs), prices), base))
    if st is None:
        return out
    for sc in (None, 0.0, 500.0, 12000.0):
        out.append(('risk.spendable_cash', lambda sc=sc: risk.spendable_cash(st, sc), {**base, 'settled_cash': sc}))
    tk = r.choice(TICKERS)
    row = {'Ticker': tk, 'Buy_Start': r.choice([0.8, 4.0, 40.0]), 'Stop_Exit': 0.5, 'Add_Price': 0.6}
    row['Stop_Exit'] = row['Buy_Start'] * 0.9
    row['Add_Price'] = row['Buy_Start'] * 0.95
    intents = planner.entry_intents(row, r.choice(['full', 'scale_in']), s, datetime.date(2026, 11, 17))
    for book in (None, [tk], ['ZZZ']):
        for sc in (None, 50.0, 9000.0):
            for reentry in (False, True):
                scope = None if book is None else (lambda t, book=book: t in book)
                out.append(('risk.check_entry',
                            lambda sc=sc, scope=scope, reentry=reentry: risk.check_entry(intents, row, st, s, sc, prices, scope, reentry),
                            {**base, 'intents': jsonable(intents), 'row': row, 'settled_cash': sc, 'book': book,
                             'reentry': reentry}))
    out.append(('risk.check_entry', lambda: risk.check_entry([], row, st, s, None, prices), {**base, 'intents': [], 'row': row}))
    # the similar-setups boost (planner.boost_intents; release gate decision 3) with risk.check_entry re-run on the
    # boosted size, as the trader's size_fits: the per-entry caps (dollars, risk to the stop + gap, max_shares) and the
    # settled cash; a bigger risk / dollar room so the boost has room to grow and to shrink
    for mult in (1.0, 3.0):
        s2 = dataclasses.replace(s, max_risk_per_trade=s.max_risk_per_trade * mult,
                                 max_position_dollars=s.max_position_dollars * mult)
        sd2 = {**sd, 'max_risk_per_trade': s2.max_risk_per_trade, 'max_position_dollars': s2.max_position_dollars}
        for factor, stop, gap, sc in ((1.5, row['Stop_Exit'], 0.0, None), (1.5, row['Stop_Exit'], 2.0, 500.0),
                                      (3.0, row['Stop_Exit'], 0.0, 12000.0), (1.0, row['Stop_Exit'], 0.0, None),
                                      (2.0, None, 0.0, None), (1.5, row['Stop_Exit'], 0.0, 0.0)):
            def py_boost(s2=s2, factor=factor, stop=stop, gap=gap, sc=sc):
                fits = (lambda v: not risk.check_entry(v, row, st, s2, sc, prices, None, False))
                return planner.boost_intents(intents, factor, s2, stop, gap, fits)
            out.append(('risk.boost_intents', py_boost,
                        {**base, 'settings': sd2, 'intents': jsonable(intents), 'row': row, 'factor': factor,
                         'stop': stop, 'gap_pct': gap, 'settled_cash': sc, 'reentry': False}))
    for positions in (None, {}, {t: r.choice([0, 5, 1000, 2.5]) for t in TICKERS}):
        for ex in ((), (tk,)):
            out.append(('risk.auto_trip', lambda positions=positions, ex=ex: list(risk.auto_trip(st, s, prices, positions, ex)),
                        {**base, 'positions': positions, 'exclude': list(ex)}))
    for now in ('2026-11-17T09:00:00', '2026-11-17T23:59:59', '2026-11-18T00:00:00'):
        out.append(('risk.reject_storm', lambda now=now: risk.reject_storm(st, datetime.datetime.fromisoformat(now), s),
                    {**base, 'now': now}))
    for sess in ('pre', 'regular', None):
        out.append(('risk.locked_out', lambda sess=sess: risk.locked_out(st, tk, sess),
                    {**base, 'ticker': tk, 'session': sess or ''}))
    return out


def fixed_calls(s, sd: dict) -> list:
    out = []
    for now in ('2026-11-17T03:59:59', '2026-11-17T04:00:00', '2026-11-17T09:29:59.900000', '2026-11-17T09:30:00',
                '2026-11-17T15:59:00', '2026-11-27T13:00:00', '2026-11-27T16:30:00', '2026-11-20T23:00:00',
                '2026-11-21T10:00:00', '2026-11-22T03:00:00'):
        dt = datetime.datetime.fromisoformat(now)
        close = market_calendar.close_minute(dt.date())
        out.append(('risk.session_of', lambda dt=dt: risk.session_of(dt), {'now': now, 'close': close}))
        out.append(('risk.next_premarket', lambda dt=dt: risk.next_premarket(dt).isoformat(), {'now': now}))
        for st_, en in (('09:30', '15:30'), ('9:5', '16:00'), ('04:00', '04:00'), ('25:00', '26:00'), ('x', '1:2:3'), (' 7:00', '08: 0')):
            out.append(('risk.in_window', lambda dt=dt, st_=st_, en=en: risk.in_window(dt, st_, en),
                        {'now': now, 'start': st_, 'end': en}))
        for phase in ('pre', 'regular', 'post', 'night'):
            out.append(('risk.bridge_open', lambda dt=dt, phase=phase: risk.bridge_open(s, phase, dt),
                        {'settings': sd, 'phase': phase, 'now': now}))
    for phase in ('pre', 'regular', 'post', None):
        out.append(('risk.entry_window', lambda phase=phase: list(w) if (w := risk.entry_window(s, phase)) else None,
                    {'settings': sd, 'phase': phase or ''}))
    out.append(('risk.end_times', lambda: list(risk.end_times(s)), {'settings': sd}))
    for ext in (False, True):
        out.append(('risk.band_pct', lambda ext=ext: risk.band_pct(s, ext), {'settings': sd, 'extended': ext}))
    r = random.Random(4)
    for _ in range(3000):
        price = r.choice([0.0, 0.0123, 0.5, 0.99, 1.0, 2.37, 15.5, 120.0])
        i = planner.OrderIntent('ABC', r.choice(['x1t', 'x2s', 'b1', 'xs', 'fl']), r.choice(['BUY', 'SELL']),
                                r.choice(['LIMIT', 'STOP_LOSS', 'MARKET']), r.randint(1, 100), 'cid',
                                limit_price=r.choice([None, price, price * 1.07, price * 0.93]),
                                purpose=r.choice(['entry', 'exit', 'flatten']))
        last = r.choice([None, 0.0, price, price * 1.05, price * 0.95])
        avg = r.choice([None, 0.0, price * 1.02, price * 0.98])
        band = r.choice([0.0, 1.0, 5.0, 10.0])
        out.append(('risk.check_order', lambda i=i, last=last, avg=avg, band=band: risk.check_order(i, last, avg, band),
                    {'intent': jsonable(i), 'last': last, 'avg_cost': avg, 'band': band}))
        if price:
            out.append(('risk.safe_target', lambda price=price, last=last, avg=avg, band=band: risk.safe_target(price, last, avg, band),
                        {'price': price, 'last': last, 'avg_cost': avg, 'band': band}))
    return out


class RiskParity(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        if not os.access(BIN, os.X_OK):
            raise AssertionError(f"{BIN} is not built: cmake --build cpp/build --target osa_trader_rules")

    def test_ledger_and_risk(self):
        days = real_ledgers()
        n_real = len(days)
        days += [random_day(seed) for seed in range(RANDOM_DAYS)]
        n = mism = 0
        report, by_fn = [], {}
        for s in settings_variants():
            sd = jsonable(dataclasses.asdict(s))
            r = random.Random(11)
            cs = fixed_calls(s, sd)
            for recs in days:
                cs.extend(calls(recs, s, sd, r))
            got = run_cpp([(fn, args) for fn, _, args in cs])
            self.assertEqual(len(got), len(cs))
            for (fn, py, args), g in zip(cs, got):
                n += 1
                try:
                    w, err = py(), None
                except Exception as e:
                    w, err = None, e
                bad = (g['ok'] if err is not None else (not g['ok'] or canon(w) != canon(g['result'])))
                if bad:
                    mism += 1
                    by_fn[fn] = by_fn.get(fn, 0) + 1
                    if len(report) < 12:
                        report.append(f"{fn}: py={'raise ' + repr(err) if err else canon(w)[:500]}\n  cpp={json.dumps(g)[:500]}\n"
                                      f"  args={json.dumps(jsonable({k: v for k, v in args.items() if k not in ('records', 'settings')}))[:300]}")
        print(f"\nledger + risk parity: {n_real} real day ledgers + {RANDOM_DAYS} random, {n} calls, {mism} differences {by_fn}",
              file=sys.stderr)
        self.assertEqual(mism, 0, '\n'.join(report))

    def test_ai_live_entry_refusal(self):
        """12/11 decision D2: risk.ai_live_entry_refusal, the same answer (text included) in C++ and Python. Skipped
        while the C++ rules binary predates D2 (the osa_prod/ copy refreshes from osa_prod)."""
        cs = []
        for mode in ('live', 'paper', 'virtual', 'dry_run', ''):
            for ai in (True, False):
                for state in ('missing', 'unreadable', 'ok', ''):
                    args = {'mode': mode, 'ai': ai, 'core': 'deimos', 'hard_path': '/data/cores/deimos/etc/live_safety_limits.json',
                            'hard_state': state}
                    cs.append(args)
        got = run_cpp([('risk.ai_live_entry_refusal', a) for a in cs])
        if got and not got[0].get('ok') and 'ai_live_entry_refusal' in json.dumps(got[0]):
            self.skipTest(f"{BIN} predates D2 (no risk.ai_live_entry_refusal)")
        self.assertEqual(len(got), len(cs))
        for a, g in zip(cs, got):
            self.assertTrue(g.get('ok'), g)
            self.assertEqual(g['result'], risk.ai_live_entry_refusal(a['mode'], a['ai'], a['core'], a['hard_path'],
                                                                     a['hard_state']), a)


if __name__ == '__main__':
    unittest.main()
