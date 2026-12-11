# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""Scripts for the hold trader parity (hold_parity.py / cpp/bin/osa_hold_trader script).
  python3 make_scripts.py OUT_DIR OSA_PUBLIC_PYTHON
case_*.json: the hand made cases of osa_public's tests/test_hold_trader.py (a TAM plan to orders, Sell 1 and the
break-even stop, the stop watch; the overnight gap through the stop; the start day and the 10 plan cap; buys only with
settled cash; a model SELL and a buy-by passing; FAM's Friday weekly-close stop; a dry_run run).
recorded_tam.json / recorded_fam.json: the plan books the real TAM and FAM models write (osa_public's model runs on its
offline fixture provider, python/osa_hold/tests/hold_fakes.py) traded over two weeks of 5 minute bars made around each
plan's levels (some reach the targets, some the stop), on the hold manager's schedule, with the default virtual fill
model. Also writes recorded_<model>_root/ (the plan book in a data root) and recorded_<model>_bars.json for the replay
command's parity. real_tam.json / real_fam.json: the production plan books (real/, copied read-only) on bars made
around their levels. Prints the script names."""
import datetime
import json
import os
import random
import shutil
import sys
import tempfile
from pathlib import Path

MON = datetime.date(2026, 11, 2)
TUE, WED, THU, FRI = (MON + datetime.timedelta(days=i) for i in (1, 2, 3, 4))
IDEAL = dict(slippage_pct=0.0, participation_pct=100.0, max_order_pct_adv=0.0, through_cents=0.0, through_pct=0.0,
             touch_fill_prob=1.0, fast_range_atr=1e9, ext_liquidity_factor=1.0, ext_slippage_mult=1.0,
             spread_pct=0.0, max_spread_pct=1e9, min_bar_volume=0.0, open_close_factor=1.0)


def at(day, hhmm, sec=0):
    h, m = hhmm.split(':')
    return datetime.datetime.combine(day, datetime.time(int(h), int(m), sec))


def iso(t):
    return t.strftime('%Y-%m-%dT%H:%M:%S')


def plan(ticker='ABC', issued=None, model='tam', entry=(48.0, 50.0), stop=44.0, adds=((47.0, 0.25), (45.5, 0.25)),
         targets=((54.0, 1 / 3), (58.0, 0.5), (63.0, 1.0)), status='WAITING', closed=None, close_reason='',
         stop_rule='low', entry_by=None, max_hold=None, score=70.0):
    issued = issued or at(MON - datetime.timedelta(days=3), '20:30')
    return {'id': f"{model}-{ticker}-{issued:%Y%m%d%H%M}", 'model': model, 'product': ticker, 'issued': issued.isoformat(),
            'entry_low': entry[0], 'entry_high': entry[1], 'entry_weight': 0.5,
            'entry_by': (entry_by or at(WED, '16:00')).isoformat(),
            'adds': [{'label': f'Add {i}', 'price': p, 'weight': w, 'filled': None} for i, (p, w) in enumerate(adds, 1)],
            'stop': stop, 'current_stop': stop, 'stop_rule': stop_rule,
            'targets': [{'label': f'Sell {i}', 'price': p, 'part': part, 'eta': at(FRI, '16:00').isoformat(), 'hit': None}
                        for i, (p, part) in enumerate(targets, 1)],
            'max_hold': (max_hold or at(FRI + datetime.timedelta(days=60), '16:00')).isoformat(),
            'breakeven_after': 1 if model == 'tam' else None, 'status': status,
            'closed': closed.isoformat() if closed else None, 'close_reason': close_reason, 'score': score,
            'result_pct': None}


def flat(day, price, start='09:30', end='15:55', **over):
    out, t = [], at(day, start)
    while t <= at(day, end):
        o, h, l, c = over.get(f"{t:%H:%M}", (price, price + 0.1, price - 0.1, price))
        out.append([iso(t), float(o), float(h), float(l), float(c), 200000.0])
        t += datetime.timedelta(minutes=5)
    return out


def step(t, op):
    return {'now': iso(t), 'op': op}


def script(model, plans, bars, steps, settings=None, mode='virtual'):
    s = {'start_day': (MON - datetime.timedelta(days=7)).isoformat(), 'virtual': IDEAL}
    s.update(settings or {})
    last = datetime.datetime.fromisoformat(steps[-1]['now'])
    return {'model': model, 'mode': mode, 'core': 'main', 'production': True, 'settings': s, 'plans': plans,
            'bars': bars, 'steps': steps + [step(last + datetime.timedelta(seconds=5), 'status'),
                                            step(last + datetime.timedelta(seconds=6), 'results'),
                                            step(last + datetime.timedelta(seconds=7), 'write_status')]}


def cases():
    out = {}
    p = plan()
    out['case_tam_orders_breakeven_stop'] = script('tam', [p], {'ABC': flat(MON, 49.5) + flat(TUE, 52.0, **{'11:00': (52.0, 54.5, 52.0, 54.2)})
                                                               + flat(WED, 54.0, **{'10:00': (52.0, 52.0, 49.0, 49.5)})},
        [step(at(MON, '09:31'), 'cycle'), step(at(MON, '09:35', 20), 'cycle'), step(at(MON, '10:00', 20), 'cycle'),
         step(at(TUE, '09:35', 20), 'cycle'), step(at(TUE, '11:15', 20), 'cycle'), step(at(WED, '09:35', 20), 'cycle'),
         step(at(WED, '10:05', 10), 'stops'), step(at(WED, '10:15', 20), 'cycle')])
    out['case_tam_overnight_gap'] = script('tam', [plan()], {'ABC': flat(MON, 49.5) + flat(TUE, 41.0, **{'09:30': (40.0, 42.0, 39.5, 41.0)})},
        [step(at(MON, '09:35', 20), 'cycle'), step(at(MON, '10:00', 20), 'cycle'), step(at(TUE, '09:35', 10), 'stops')])
    old = plan('OLD', issued=at(MON - datetime.timedelta(days=20), '20:30'))
    many = [old] + [plan(f"T{i:02d}", score=60.0 + (i * 7) % 11) for i in range(12)]
    out['case_tam_start_day_and_cap'] = script('tam', many, {q['product']: flat(MON, 49.5) for q in many},
        [step(at(MON, '09:35', 20), 'cycle'), step(at(MON, '10:00', 20), 'cycle')],
        {'virtual_cash': 100000.0, 'max_exposure': 100000.0})
    two = [plan('AAA', issued=at(MON, '03:00')), plan('BBB', issued=at(MON, '03:00'))]
    out['case_tam_settled_cash'] = script('tam', two, {q['product']: flat(MON, 49.5) for q in two},
        [step(at(MON, '09:35', 20), 'cycle'), step(at(MON, '10:00', 20), 'cycle')],
        {'start_day': MON.isoformat(), 'virtual_cash': 1500.0})
    p1 = plan('ABC', status='SOLD', closed=at(MON, '10:30'), close_reason='Sell signal: close under the 50d')
    p2 = plan('XYZ', entry=(30.0, 31.0), stop=27.0, entry_by=at(MON, '12:00'))
    out['case_tam_sell_signal_and_buy_by'] = script('tam', [p1, p2], {'ABC': flat(MON, 49.5), 'XYZ': flat(MON, 33.0)},
        [step(at(MON, '09:35', 20), 'cycle'), step(at(MON, '10:00', 20), 'cycle'), step(at(MON, '10:31', 20), 'cycle'),
         step(at(MON, '10:45', 20), 'cycle'), step(at(MON, '12:15', 20), 'cycle')])
    fp = plan(model='fam', stop_rule='weekly_close')
    out['case_fam_weekly_close'] = script('fam', [fp], {'ABC': flat(MON, 49.5) + flat(THU, 43.0) + flat(FRI, 43.0)},
        [step(at(MON, '09:35', 20), 'cycle'), step(at(MON, '10:35', 20), 'cycle'), step(at(THU, '15:50', 40), 'stops'),
         step(at(FRI, '15:50', 40), 'stops'), step(at(FRI, '15:55', 40), 'stops')])
    out['case_tam_dry_run'] = script('tam', [plan()], {'ABC': flat(MON, 49.5) + flat(TUE, 52.0, **{'11:00': (52.0, 54.5, 52.0, 54.2)})},
        [step(at(MON, '09:35', 20), 'cycle'), step(at(MON, '10:00', 20), 'cycle'), step(at(TUE, '09:35', 20), 'cycle'),
         step(at(TUE, '11:15', 20), 'cycle'), step(at(TUE, '11:20', 10), 'stops')], mode='dry_run')
    out.update(agent_cases())
    out.update(macro_cases())
    return out


MACRO_EVENTS = {'schema_version': 1, 'events': [
    {'id': '2026-10-30/CPI', 'date': '2026-10-30', 'event': 'CPI', 'kind': 'cpi', 'time_et': '08:30', 'group': 'CPI',
     'enabled': True, 'status': 'released', 'surprise': 1, 'label': 'hot inflation', 'surprise_basis': 'reaction'},
    {'id': '2026-11-03/FOMC', 'date': '2026-11-03', 'event': 'FOMC', 'kind': 'fomc', 'time_et': '14:00', 'group': 'FOMC',
     'enabled': True, 'status': 'upcoming', 'surprise': None},
    {'id': '2026-11-05/PPI', 'date': '2026-11-05', 'event': 'PPI', 'kind': 'ppi', 'time_et': '08:30', 'group': 'PPI',
     'enabled': True, 'status': 'upcoming', 'surprise': None}]}


def macro_cases():
    """The macro events on the trader (osa_macro/hold.py / hold_macro.h): shadow (logged only), on (wait for the release,
    a smaller entry after a hot reading, reduce and tighten before the FOMC, a watch on a Technology plan), a disabled block."""
    out = {}
    steps = [step(at(MON, '09:35', 20), 'cycle'), step(at(MON, '10:00', 20), 'cycle'), step(at(MON, '10:30', 20), 'cycle'),
             step(at(TUE, '09:35', 20), 'cycle'), step(at(TUE, '11:15', 20), 'cycle'), step(at(WED, '09:35', 20), 'cycle')]
    bars = {'ABC': flat(MON, 49.5) + flat(TUE, 52.0, **{'11:00': (52.0, 54.5, 52.0, 54.2)}) + flat(WED, 53.0),
            'TEC': flat(MON, 30.5) + flat(TUE, 31.0) + flat(WED, 31.5)}
    tec = dict(plan('TEC', entry=(29.5, 31.0), stop=27.0, adds=(), targets=((36.0, 1.0),)), Sector='Technology')
    plans = [plan('ABC', entry_by=at(TUE, '16:00')), tec]
    for name, block in (('macro_disabled', {'enabled': False, 'mode': 'on'}),
                        ('macro_shadow', {'enabled': True, 'reading_days': 4}),
                        ('macro_on_wait', {'enabled': True, 'mode': 'on'}),
                        ('macro_on_smaller_reduce', {'enabled': True, 'mode': 'on', 'entry_timing': 'off',
                                                     'reading_size_factor': 0.5, 'reading_days': 4, 'hold_through': 'reduce'}),
                        ('macro_on_tighten_watch', {'enabled': True, 'mode': 'on', 'entry_timing': 'smaller',
                                                    'event_size_factor': 0.6, 'hold_through': 'tighten', 'reading_days': 5,
                                                    'kinds': ['cpi', 'fomc', 'ppi']})):
        sc = script('tam', plans, bars, steps, {'macro': block})
        sc['events'] = MACRO_EVENTS
        out[f'case_{name}'] = sc
    return out


def decision(point, day, model='tam', **kw):
    return dict({'schema': f'hold_{point}/1', 'day': day.isoformat(), 'model': model, 'side': 'long'}, **kw)


def afile(day, name, doc, mtime, model='tam'):
    """A canned file of a Claude_AI hold core: agent/hold_<model>/<day>/<name>, its modification time (naive local)."""
    text = doc if isinstance(doc, str) else json.dumps(doc)
    return {'path': f"agent/hold_{model}/{day.isoformat()}/{name}", 'text': text, 'mtime': iso(mtime)}


def agent_cases():
    """A Claude_AI dev hold core (production false, the agent on): canned decisions of every point, applied, clamped,
    ignored, late, stale and invalid ones, and what the trader does with them."""
    out = {}
    fri = MON - datetime.timedelta(days=3)
    dev = {'agent': {'enabled': True}}
    plans = [plan('ABC'), plan('XYZ'), plan('QQQ')]
    files = [afile(fri, 'pick_review_20261030_205000.json', decision('pick_review', fri, keep=['ABC', 'NEW'],
                                                                      drop=[{'ticker': 'xyz', 'reason': 'weak volume'}]),
                   at(fri, '20:50')),
             afile(MON, 'context_entry_review_20261102_091500.json', {'created': iso(at(MON, '09:15'))}, at(MON, '09:15')),
             afile(MON, 'entry_review_2026-11-02.json', decision('entry_review', MON, context='context_entry_review_20261102_091500.json',
                                                                 tickers={'ABC': {'size_factor': 0.5}, 'QQQ': {'hold': True, 'reason': 'earnings'},
                                                                          'ZZZ': {'size_factor': 3.0}}), at(MON, '09:16')),
             afile(MON, 'nightly_tune_2026-11-02.json', decision('nightly_tune', MON, proposals=[{'setting': 'plan_dollars', 'value': 2000}]),
                   at(MON, '09:16'))]
    sc = script('tam', plans, {q['product']: flat(MON, 49.5) for q in plans},
                [step(at(MON, '09:35', 20), 'cycle'), step(at(MON, '10:00', 20), 'cycle')], dev)
    out['agent_tam_drop_hold_size'] = dict(sc, core='claude_ai', production=False, agent_files=files)
    p1 = plan('ABC')
    files = [afile(MON, 'plan_adjust_2026-11-02.json', decision('plan_adjust', MON, tickers={
                 'ABC': {'stop': 48.0, 'targets': [60.0, 53.0], 'max_hold': '2026-12-01', 'reason': 'tighter'}}), at(MON, '10:30')),
             afile(MON, 'entry_review_2026-11-02.json', '{not json', at(MON, '09:10')),
             afile(MON, 'warning_review_20261102_101500.json', decision('warning_review', MON, tickers={'ABC': {'act': 'trim'}}),
                   at(MON, '10:15')),
             afile(MON, 'context_warning_review_20261102_100000.json', {'created': iso(at(MON, '10:00'))}, at(MON, '10:00')),
             afile(MON, 'warning_review_20261102_102000.json', decision('warning_review', MON, context='context_warning_review_20261102_100000.json',
                                                                       tickers={'ABC': {'act': 'sell'}}), at(MON, '10:20')),
             afile(MON, 'pick_review_20261102_090000.json', decision('pick_review', MON, keep=['ABC'], extra=1), at(MON, '09:00')),
             afile(MON, 'plan_adjust_x.json', decision('plan_adjust', MON, tickers={'ABC': {'stop': 40.0, 'max_hold': '2026-13-01'}}),
                   at(MON, '10:31'))]
    sc = script('tam', [p1], {'ABC': flat(MON, 49.5, **{'11:00': (49.5, 49.6, 47.6, 47.8)})},
                [step(at(MON, '09:35', 20), 'cycle'), step(at(MON, '10:00', 20), 'cycle'), step(at(MON, '10:30', 20), 'cycle'),
                 step(at(MON, '10:45', 20), 'cycle'), step(at(MON, '11:05', 10), 'stops'), step(at(MON, '11:15', 20), 'cycle')], dev)
    out['agent_tam_adjust_trim_late_invalid'] = dict(sc, core='claude_ai', production=False, agent_files=files)
    fp = plan(model='fam', stop_rule='weekly_close')
    files = [afile(MON, 'warning_review_20261102_090000.json', decision('warning_review', MON, model='fam', tickers={'ABC': {'act': 'sell'}}),
                   at(MON, '09:00'), 'fam'),
             afile(MON, 'warning_review_20261102_110000.json', decision('warning_review', MON, model='fam', tickers={'ABC': {'act': 'sell', 'reason': 'guidance cut'}}),
                   at(MON, '11:00'), 'fam'),
             afile(MON, 'plan_adjust_2026-11-02.json', decision('plan_adjust', MON, model='tam', tickers={'ABC': {'stop': 46.0}}), at(MON, '09:00'), 'fam')]
    sc = script('fam', [fp], {'ABC': flat(MON, 49.5)},
                [step(at(MON, '09:35', 20), 'cycle'), step(at(MON, '10:35', 20), 'cycle'), step(at(MON, '11:35', 20), 'cycle'),
                 step(at(MON, '12:35', 20), 'cycle')], dev)
    out['agent_fam_stale_and_sell'] = dict(sc, core='claude_ai', production=False, agent_files=files)
    # an ai_trader hold core (11/24): its own plans from trade_plan decisions (valid, left out, late), not the model's
    own = {'agent': {'enabled': True, 'own_trades': True}}
    entry = {'ticker': 'abc', 'entry_low': 49.0, 'entry_high': 50.0, 'stop': 45.0, 'targets': [52.0, 54.0, 58.0],
             'entry_by': '2026-11-06', 'max_hold': '2027-01-04', 'reason': 'pullback to support'}
    files = [afile(fri, 'trade_plan_20261030_201000.json', decision('trade_plan', fri, entries=[
                 dict(entry, ticker='XYZ', entry_by='2026-11-04'), dict(entry, ticker='bad', stop=49.5)]), at(fri, '20:10')),
             afile(MON, 'context_trade_plan_20261102_080000.json', {'created': iso(at(MON, '08:00'))}, at(MON, '08:00')),
             afile(MON, 'trade_plan_20261102_090000.json', decision('trade_plan', MON, context='context_trade_plan_20261102_080000.json',
                                                                    entries=[dict(entry, ticker='QQQ')]), at(MON, '09:00')),
             afile(MON, 'trade_plan_20261102_091000.json', decision('trade_plan', MON, entries=[entry, dict(entry, targets=[60.0, 55.0])]),
                   at(MON, '09:10')),
             afile(MON, 'trade_plan_20261102_120000.json', decision('trade_plan', MON, entries=[dict(entry, ticker='LATE')]), at(MON, '12:00'))]
    sc = script('tam', [plan('ZZZ')], {t: flat(MON, 49.5, **{'13:00': (49.5, 52.5, 49.4, 52.2)}) for t in ('ABC', 'XYZ', 'QQQ', 'LATE', 'ZZZ')},
                [step(at(MON, '09:35', 20), 'cycle'), step(at(MON, '10:00', 20), 'cycle'), step(at(MON, '12:35', 20), 'cycle'),
                 step(at(MON, '13:05', 20), 'cycle'), step(at(MON, '13:10', 10), 'status')], own)
    out['agent_tam_own_trades'] = dict(sc, core='ai_trader', production=False, agent_files=files)
    # the kill switch (agent/KILL at 09:50): the waiting plans' buy-by ends there, the held ones keep their exits
    killed = files + [{'path': 'agent/KILL', 'text': 'owner stop\n', 'mtime': iso(at(MON, '09:50'))}]
    out['agent_tam_own_trades_killed'] = dict(sc, core='ai_trader', production=False, agent_files=killed)
    off = dict(sc, settings=dict(sc['settings'], agent={'enabled': False, 'own_trades': True}))
    out['agent_tam_own_trades_off'] = dict(off, core='ai_trader', production=False, agent_files=files)
    return out


# ---- the recorded cases: the real models' plan books ----
def model_books(pub_python):
    """{model: plan book} from osa_public's TAM and FAM runs on the offline fixture provider."""
    for sub in ('osa_tam', 'osa_fam', 'osa_hold', 'osa_sip', os.path.join('osa_hold', 'tests')):
        sys.path.insert(0, os.path.join(pub_python, sub))
    import hold_fakes as F
    import osa_hold.universe as U
    from osa_fam import longhold_cli
    from osa_tam import swing_cli
    tmp = Path(tempfile.mkdtemp())
    seed = tmp / 'seed.txt'
    seed.write_text(' '.join(t for t in F.STOCKS if t != 'SPY'))
    U.SEED_FILE = seed
    U.seed_table.__defaults__ = (seed,)
    books = {}
    for model, cli in (('tam', swing_cli), ('fam', longhold_cli)):
        root = tmp / model
        cli.main(['--data-dir', str(root), '--log-level', 'ERROR', '--pool-source', 'seed', '--no-watchlists'],
                 provider=F.HoldProvider(now=F.NOW), now=F.NOW)
        books[model] = json.loads((root / 'screeners' / model / 'reports' / f'{model}_plans.json').read_text())
    shutil.rmtree(tmp, ignore_errors=True)
    return books


def trading_days(first, n):
    out, d = [], first
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d += datetime.timedelta(days=1)
    return out


def walk_bars(p, days, seed):
    """5 minute regular-session bars from inside the entry zone, with a drift that takes the stock to its targets
    (Sell 2, seed even) or through its stop (seed odd); a small overnight gap each day."""
    rnd = random.Random(seed)
    price = (float(p['entry_low']) + float(p['entry_high'])) / 2      # inside the entry zone: the entry fills
    up = seed % 2 == 0
    targets = [float(t['price']) for t in p['targets']]
    stop = float(p['stop'])
    goal = (targets[min(1, len(targets) - 1)] * 1.01 if targets else price * 1.2) if up else stop * 0.97
    n = len(days) * 78
    drift = (goal / price) ** (1.0 / n) - 1
    vol = 0.0025
    rows = []
    for d in days:
        price *= 1 + rnd.uniform(-0.004, 0.004)
        t = at(d, '09:30')
        while t <= at(d, '15:55'):
            o = price
            price = max(0.5, price * (1 + drift + rnd.uniform(-vol, vol)))
            hi = max(o, price) * (1 + rnd.uniform(0, vol))
            lo = min(o, price) * (1 - rnd.uniform(0, vol))
            rows.append([iso(t), round(o, 4), round(hi, 4), round(lo, 4), round(price, 4), float(rnd.randint(50000, 400000))])
            t += datetime.timedelta(minutes=5)
    return rows


def schedule(model, day):
    out = []
    t = at(day, '09:35')
    every = datetime.timedelta(minutes=15 if model == 'tam' else 60)
    while t <= at(day, '15:50'):
        out.append((t + datetime.timedelta(seconds=20), 'cycle'))
        t += every
    if model == 'fam':
        out.append((at(day, '15:50', 40), 'stops'))
    else:
        t = at(day, '09:35')
        while t < at(day, '16:00'):
            out.append((t + datetime.timedelta(seconds=10), 'stops'))
            t += datetime.timedelta(minutes=5)
    return sorted(out)


def recorded(out_dir, pub_python):
    books = model_books(pub_python)
    first = datetime.date(2026, 10, 26)                  # the Monday after the fixture runs (Friday 10/23 17:00)
    days = trading_days(first, 10)
    names = []
    for model, book in books.items():
        plans = list(book['active'].values()) + list(book['closed'])
        if not plans:
            raise SystemExit(f"the {model} run issued no plans")
        bars = {p['product']: walk_bars(p, days, i) for i, p in enumerate(plans)}
        steps = [{'now': iso(t), 'op': kind} for d in days for t, kind in schedule(model, d)]
        steps.append({'now': iso(at(days[-1], '16:05')), 'op': 'results'})
        steps.append({'now': iso(at(days[-1], '16:05', 1)), 'op': 'status'})
        steps.append({'now': iso(at(days[-1], '16:05', 2)), 'op': 'write_status'})
        name = f"recorded_{model}"
        sc = {'model': model, 'mode': 'virtual', 'core': 'main', 'production': True,
              'settings': {'start_day': '2026-10-01', 'owner': 'personal'}, 'plans': plans, 'bars': bars, 'steps': steps}
        (out_dir / f"{name}.json").write_text(json.dumps(sc))
        root = out_dir / f"{name}_root"
        (root / 'screeners' / model / 'reports').mkdir(parents=True, exist_ok=True)
        (root / 'screeners' / model / 'reports' / f'{model}_plans.json').write_text(json.dumps(book))
        (root / 'trading').mkdir(exist_ok=True)
        (root / 'trading' / f'hold_settings_{model}.json').write_text(json.dumps({}))
        (out_dir / f"{name}_bars.json").write_text(json.dumps(bars))
        names.append(name)
    return names


def real(out_dir):
    """real_<model>.json: the production plan books of 11/23 (real/<model>_plans.json, copied read-only from the main
    data root) traded from 10/26 to 11/20 on 5 minute bars made around each ticker's first plan (from its issue day),
    on the hold manager's schedule; real_<model>_root / _bars.json for the replay command."""
    names = []
    here = Path(__file__).resolve().parent / 'real'
    first, last = datetime.date(2026, 10, 26), datetime.date(2026, 11, 20)
    for model in ('tam', 'fam'):
        book = json.loads((here / f'{model}_plans.json').read_text())
        plans = list(book['active'].values()) + list(book['closed'])
        firsts = {}
        for q in sorted(plans, key=lambda q: q['issued']):
            firsts.setdefault(q['product'], q)
        bars = {}
        for i, (t, q) in enumerate(sorted(firsts.items())):
            start = max(first, datetime.datetime.fromisoformat(q['issued']).date())
            days = [d for d in trading_days(start, 40) if d <= last]
            if days:
                bars[t] = walk_bars(q, days, i)
        all_days = [d for d in trading_days(first, 40) if d <= last]
        steps = [{'now': iso(t), 'op': kind} for d in all_days for t, kind in schedule(model, d)]
        steps += [{'now': iso(at(last, '16:05')), 'op': 'results'}, {'now': iso(at(last, '16:05', 1)), 'op': 'status'},
                  {'now': iso(at(last, '16:05', 2)), 'op': 'write_status'}]
        name = f"real_{model}"
        sc = {'model': model, 'mode': 'virtual', 'core': 'main', 'production': True,
              'settings': {'start_day': first.isoformat(), 'owner': 'personal'}, 'plans': plans, 'bars': bars,
              'steps': steps}
        (out_dir / f"{name}.json").write_text(json.dumps(sc))
        root = out_dir / f"{name}_root"
        (root / 'screeners' / model / 'reports').mkdir(parents=True, exist_ok=True)
        (root / 'screeners' / model / 'reports' / f'{model}_plans.json').write_text(json.dumps(book))
        (root / 'trading').mkdir(exist_ok=True)
        (root / 'trading' / f'hold_settings_{model}.json').write_text(json.dumps({}))
        (out_dir / f"{name}_bars.json").write_text(json.dumps(bars))
        names.append(name)
    return names


if __name__ == '__main__':
    out = Path(sys.argv[1])
    out.mkdir(parents=True, exist_ok=True)
    names = []
    for name, sc in cases().items():
        (out / f"{name}.json").write_text(json.dumps(sc))
        names.append(name)
    names += recorded(out, sys.argv[2])
    names += real(out)
    print('\n'.join(names))
