# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""Scripts for the virtual broker parity (virtual_parity.py / cpp/bin/virtual_parity).
  python3 make_scripts.py OUT_DIR [--recorded DATA_DIR CORE DAY ...]
synthetic_*.json: hand made bars and orders for every rule (halt, reopen, low volume, wide spread, fast market, gap,
touch / through, volume cap, open / close bars, extended hours, SSR, shorts + borrow fees, OCO, market, replace,
cancel, the session edge and the session-end fill, the placement refusals, T+1 settlement, a cash account);
synthetic_hold.json: a TAM / FAM hold core's own account (owner, DAY / GTC, fill_from, the gap, T+1 over a weekend).
recorded_<core>_<day>.json (--recorded): the core's real virtual orders of that day (from its account.json) placed at
their real times on a fresh account, prices every 5 minutes, the day's real 1 minute bars from the shared bar cache
(var/osa_sip/cache/mtf/<day>) and 5 minute bars made from them. Read only: nothing under DATA_DIR is written."""
import datetime
import json
import sys
from pathlib import Path

import pandas as pd

KEEP = ('client_order_id', 'combo_type', 'symbol', 'instrument_type', 'market', 'order_type', 'side', 'quantity',
        'entrust_type', 'time_in_force', 'support_trading_session', 'limit_price', 'stop_price')


def iso(t):
    return t.strftime('%Y-%m-%dT%H:%M:%S')


def five(rows1m):
    """5 minute bars (first open, max high, min low, last close, volume sum) from 1 minute rows."""
    if not rows1m:
        return []
    df = pd.DataFrame(rows1m, columns=['t', 'o', 'h', 'l', 'c', 'v'])
    df.index = pd.DatetimeIndex(pd.to_datetime(df['t']))
    g = df.resample('5min', label='left', closed='left')
    out = pd.DataFrame({'o': g['o'].first(), 'h': g['h'].max(), 'l': g['l'].min(), 'c': g['c'].last(),
                        'v': g['v'].sum()}).dropna()
    return [[iso(t), float(r.o), float(r.h), float(r.l), float(r.c), float(r.v)] for t, r in out.iterrows()]


def order(cid, sym, side, kind, qty, limit=None, stop=None, session='CORE'):
    o = {'client_order_id': cid, 'symbol': sym, 'order_type': kind, 'side': side, 'quantity': str(qty),
         'time_in_force': 'DAY', 'support_trading_session': session}
    if limit is not None:
        o['limit_price'] = f"{limit:.2f}"
    if stop is not None:
        o['stop_price'] = f"{stop:.2f}"
    return o


def prices_every(day, start, end, last_of, step_min=5, second=10):
    t = datetime.datetime.combine(day, start) + datetime.timedelta(seconds=second)
    stop = datetime.datetime.combine(day, end)
    out = []
    while t <= stop:
        out.append({'now': iso(t), 'op': 'update_prices', 'prices': last_of(t)})
        t += datetime.timedelta(minutes=step_min)
    return out


def synth_bars(day, base, drift, vol, start='04:00', end='20:00', ext_volume=True, seed=1):
    """1 minute bars with a gentle walk; volume 0 outside 9:30-16:00 unless ext_volume."""
    import random
    rnd = random.Random(seed)
    t = datetime.datetime.combine(day, datetime.time.fromisoformat(start))
    stop = datetime.datetime.combine(day, datetime.time.fromisoformat(end))
    px, rows = base, []
    while t < stop:
        o = px
        px = max(0.05, px * (1 + drift + rnd.uniform(-vol, vol)))
        hi, lo = max(o, px) * (1 + rnd.uniform(0, vol)), min(o, px) * (1 - rnd.uniform(0, vol))
        core = datetime.time(9, 30) <= t.time() < datetime.time(16, 0)
        v = float(rnd.randint(2000, 40000)) if core else (float(rnd.randint(0, 3000)) if ext_volume else 0.0)
        rows.append([iso(t), round(o, 4), round(hi, 4), round(lo, 4), round(px, 4), v])
        t += datetime.timedelta(minutes=1)
    return rows


def last_close(rows, t):
    best = None
    for r in rows:
        if r[0] <= iso(t - datetime.timedelta(minutes=1)):
            best = r[4]
    return best


def synthetic(out_dir):
    d1, d2 = datetime.date(2026, 11, 16), datetime.date(2026, 11, 17)
    settings = {'virtual_slippage_pct': 0.05, 'virtual_touch_fill_prob': 0.3, 'virtual_hard_to_borrow': ['HTB']}
    scripts = {}

    # 1: a long day: limit entries (through / touch), OCO stop + target, market, replace, cancel, flatten at the edge
    a1 = synth_bars(d1, 5.0, 0.00005, 0.0015, seed=3) + synth_bars(d2, 5.4, -0.00003, 0.0015, seed=4)
    a1 = [r for r in a1 if not (r[0][:10] == '2026-11-16' and '10:40' <= r[0][11:16] < '11:00')]     # a halt gap
    for r in a1:
        if r[0][:10] == '2026-11-16' and r[0][11:16] in ('13:00', '13:01', '13:02', '13:03', '13:04'):
            r[5] = 0.0                                          # a zero-volume (halted) bar
        if r[0][:10] == '2026-11-16' and r[0][11:16] == '14:07':
            r[2] = round(r[2] * 1.12, 4); r[3] = round(r[3] * 0.9, 4)      # a fast bar
    b1 = synth_bars(d1, 2.0, -0.00002, 0.002, ext_volume=False, seed=5)      # ext bars without volume (Yahoo style)
    c1 = synth_bars(d1, 20.0, -0.00015, 0.0012, seed=6) + synth_bars(d2, 17.5, 0.0, 0.0012, seed=8)                        # falls under the SSR line (prior close)
    c0 = synth_bars(datetime.date(2026, 11, 13), 24.0, 0.0, 0.002, seed=7)
    syms = {'AAA': a1, 'BBB': b1, 'CCC': c0 + c1, 'HTB': c1}

    def lasts(t):
        out = {}
        for s, rows in syms.items():
            v = last_close(rows, t)
            if v:
                out[s] = v
        return out

    def px(sym, t, k=1.0):
        return round(last_close(syms[sym], datetime.datetime.fromisoformat(t)) * k, 2)

    steps = prices_every(d1, datetime.time(4, 0), datetime.time(6, 0), lasts)
    steps.append({'now': '2026-11-16T06:00:20', 'op': 'place', 'orders': [order('osaBBBb1', 'BBB', 'BUY', 'LIMIT', 500, px('BBB', '2026-11-16T06:00:20', 0.995), session='ALL')]})
    steps.append({'now': '2026-11-16T06:00:30', 'op': 'place', 'orders': [order('osaAAAb1', 'AAA', 'BUY', 'LIMIT', 900, px('AAA', '2026-11-16T06:00:30', 0.99), session='ALL')]})
    steps += prices_every(d1, datetime.time(6, 5), datetime.time(9, 25), lasts)
    steps.append({'now': '2026-11-16T09:25:30', 'op': 'replace', 'cid': 'osaAAAb1', 'limit_price': px('AAA', '2026-11-16T09:25:30', 0.998)})
    steps.append({'now': '2026-11-16T09:31:00', 'op': 'place', 'orders': [order('osaCCCs1', 'CCC', 'SHORT', 'LIMIT', 200, px('CCC', '2026-11-16T09:31:00', 1.003))]})
    steps.append({'now': '2026-11-16T09:31:05', 'op': 'place', 'orders': [order('osaHTBs1', 'HTB', 'SHORT', 'LIMIT', 10, px('HTB', '2026-11-16T09:31:05'))]})
    steps.append({'now': '2026-11-16T09:31:10', 'op': 'place', 'orders': [order('osaAAAx0', 'AAA', 'SELL', 'LIMIT', 99999, px('AAA', '2026-11-16T09:31:10', 1.05))]})
    steps.append({'now': '2026-11-16T09:31:15', 'op': 'place', 'orders': [order('osaAAAb2', 'AAA', 'BUY', 'LIMIT', 10, px('AAA', '2026-11-16T09:31:15', 1.2))]})
    steps.append({'now': '2026-11-16T09:31:20', 'op': 'place', 'orders': [order('osaAAAb3', 'AAA', 'BUY', 'LIMIT', 10 ** 7, px('AAA', '2026-11-16T09:31:20'))]})
    steps += prices_every(d1, datetime.time(9, 30), datetime.time(10, 30), lasts)
    steps.append({'now': '2026-11-16T10:31:00', 'op': 'positions'})
    steps.append({'now': '2026-11-16T10:31:01', 'op': 'place', 'combo': 'oco1',
                  'orders': [order('osaAAAx1v1t', 'AAA', 'SELL', 'LIMIT', 300, px('AAA', '2026-11-16T10:31:01', 1.01)), order('osaAAAx1v1s', 'AAA', 'SELL', 'STOP_LOSS', 300, stop=px('AAA', '2026-11-16T10:31:01', 0.99))]})
    steps.append({'now': '2026-11-16T10:31:02', 'op': 'place', 'orders': [order('osaCCCb9', 'CCC', 'BUY', 'LIMIT', 50, px('CCC', '2026-11-16T10:31:02', 0.9))]})
    steps += prices_every(d1, datetime.time(10, 35), datetime.time(15, 50), lasts)
    steps.append({'now': '2026-11-16T12:00:00', 'op': 'open_order_map'})
    steps.append({'now': '2026-11-16T15:50:30', 'op': 'place', 'orders': [order('osaBBBm1', 'BBB', 'BUY', 'MARKET', 100)]})
    steps.append({'now': '2026-11-16T15:55:10', 'op': 'cash_balances'})
    steps += prices_every(d1, datetime.time(15, 55), datetime.time(19, 50), lasts)
    steps.append({'now': '2026-11-16T19:55:10', 'op': 'place', 'orders': [order('osaBBBflv1', 'BBB', 'SELL', 'LIMIT', 600, px('BBB', '2026-11-16T19:55:10', 1.02), session='ALL'),
                                                                        order('osaAAAflv1', 'AAA', 'SELL', 'LIMIT', 600, px('AAA', '2026-11-16T19:55:10', 0.97), session='ALL')]})
    steps += prices_every(d1, datetime.time(19, 55), datetime.time(20, 5), lasts)
    steps.append({'now': '2026-11-16T20:06:00', 'op': 'check_lines'})
    steps += prices_every(d2, datetime.time(4, 0), datetime.time(9, 0), lasts, step_min=30)
    steps.append({'now': '2026-11-17T09:31:00', 'op': 'place', 'orders': [order('osaCCCxsv1', 'CCC', 'BUY', 'LIMIT', 200, px('CCC', '2026-11-17T09:31:00', 1.03))]})
    steps += prices_every(d2, datetime.time(9, 30), datetime.time(10, 30), lasts)
    for op in ('positions', 'short_positions', 'cash_balances', 'settled_cash', 'account_type', 'check_lines'):
        steps.append({'now': '2026-11-17T10:31:00', 'op': op})
    steps.append({'now': '2026-11-17T10:31:00', 'op': 'order', 'cid': 'osaAAAb1'})
    steps.append({'now': '2026-11-17T10:31:00', 'op': 'cancel', 'cid': 'osaCCCb9'})
    bars1m = {s: rows for s, rows in syms.items()}
    bars5 = {s: five(rows) for s, rows in syms.items()}
    bars5['BBB'] = [r[:5] + [r[5] if '09:30' <= r[0][11:16] < '16:00' else 0.0] for r in bars5['BBB']]
    scripts['synthetic_day'] = {'cash': 50000.0, 'settings': settings, 'bars': bars5, 'bars1m': bars1m, 'steps': steps}

    # 2: a cash account (no shorts), no 1 minute bars (the session-end fill on the 5 minute close / last price)
    s2 = [{'now': '2026-11-16T04:00:10', 'op': 'update_prices', 'prices': {'AAA': 5.0}},
          {'now': '2026-11-16T04:00:20', 'op': 'place', 'orders': [order('osaAAAs1', 'AAA', 'SHORT', 'LIMIT', 10, 5.0)]},
          {'now': '2026-11-16T09:40:00', 'op': 'place', 'orders': [order('osaAAAb1', 'AAA', 'BUY', 'MARKET', 100)]}]
    s2 += prices_every(d1, datetime.time(9, 45), datetime.time(15, 55), lambda t: {'AAA': last_close(a1, t)}, step_min=15)
    s2.append({'now': '2026-11-16T15:58:00', 'op': 'place', 'orders': [order('osaAAAxsv1', 'AAA', 'SELL', 'LIMIT', 100, 3.0)]})
    s2 += [{'now': '2026-11-16T16:00:10', 'op': 'positions'}, {'now': '2026-11-18T09:00:00', 'op': 'cash_balances'},
           {'now': '2026-11-18T09:00:01', 'op': 'check_lines'}]
    scripts['synthetic_cash'] = {'cash': 1000.0, 'settings': {'virtual_margin': False, 'virtual_fee_per_order': 1.0},
                                 'bars': {'AAA': five(a1)}, 'bars1m': None, 'steps': s2}
    scripts['synthetic_hold'] = hold_script()
    for name, s in scripts.items():
        (out_dir / f"{name}.json").write_text(json.dumps(s))
    return list(scripts)


def hold_script():
    """3: a TAM / FAM hold core's own account (owner {model, core}; the hold trader, broker/hold.py): DAY by default
    and expired at the close, GTC across a weekend until it fills, a GTC one expired after GTC_DAYS, a bad time in
    force refused, the watched stop's fill_from (an overnight gap at the open less the slippage, and one inside the
    day at the stop), T+1 over the weekend, and the owner rule (another owner, SIP and a SIP account refused)."""
    fri, mon, tue = datetime.date(2026, 11, 13), datetime.date(2026, 11, 16), datetime.date(2026, 11, 17)

    def day_bars(day, base, over=None, start='09:30', end='15:55'):
        out, t = [], datetime.datetime.combine(day, datetime.time.fromisoformat(start))
        stop = datetime.datetime.combine(day, datetime.time.fromisoformat(end))
        i = 0
        while t <= stop:
            px = round(base + 0.05 * ((i % 7) - 3), 2)
            row = (over or {}).get(t.strftime('%H:%M'), (px, px + 0.1, px - 0.1, px))
            out.append([iso(t)] + [float(x) for x in row] + [150000.0])
            t += datetime.timedelta(minutes=5)
            i += 1
        return out
    abc = day_bars(fri, 50.0) + day_bars(mon, 49.0, {'11:00': (48.9, 49.0, 47.9, 48.2)}) + \
        day_bars(tue, 44.5, {'09:30': (44.0, 45.0, 43.5, 44.5)})
    xyz = day_bars(fri, 20.0) + day_bars(mon, 20.5) + day_bars(tue, 19.0, {'11:00': (19.6, 19.7, 18.6, 18.9)})
    lasts = {'ABC': abc, 'XYZ': xyz}

    def hold(cid, sym, side, kind, qty, limit=None, stop=None, tif='DAY', **extra):
        o = order(cid, sym, side, kind, qty, limit, stop)
        if tif is None:
            o.pop('time_in_force')
        else:
            o['time_in_force'] = tif
        o.update(extra)
        return o
    steps = [{'now': '2026-11-13T09:35:10', 'op': 'update_prices', 'prices': {'ABC': 50.0, 'XYZ': 20.0}},
             {'now': '2026-11-13T09:35:20', 'op': 'place', 'orders': [hold('ost261113ABCe', 'ABC', 'BUY', 'LIMIT', 25, 50.1, tif=None)]},
             {'now': '2026-11-13T09:35:30', 'op': 'place', 'orders': [hold('ost261113XYZe', 'XYZ', 'BUY', 'LIMIT', 60, 20.05)]},
             {'now': '2026-11-13T09:35:40', 'op': 'place', 'orders': [hold('ost261113ABCa1', 'ABC', 'BUY', 'LIMIT', 10, 48.0, tif='GTC')]},
             {'now': '2026-11-13T09:35:50', 'op': 'place', 'orders': [hold('ost261113ABCa2', 'ABC', 'BUY', 'LIMIT', 5, 30.0, tif='gtc')]},
             {'now': '2026-11-13T09:36:00', 'op': 'place', 'orders': [hold('ost261113ABCbad', 'ABC', 'BUY', 'LIMIT', 5, 49.0, tif='IOC')]},
             {'now': '2026-11-13T09:36:10', 'op': 'place', 'orders': [hold('ost261113XYZd', 'XYZ', 'BUY', 'LIMIT', 5, 15.0)]}]
    steps += prices_every(fri, datetime.time(9, 40), datetime.time(15, 55), lambda t: {s: last_close(r, t) for s, r in lasts.items() if last_close(r, t)}, step_min=30)
    steps.append({'now': '2026-11-13T15:30:00', 'op': 'place', 'orders': [hold('ost261113XYZx1t', 'XYZ', 'SELL', 'LIMIT', 30, 19.95)]})
    steps += [{'now': '2026-11-13T16:05:00', 'op': 'open_order_map'}, {'now': '2026-11-13T16:05:01', 'op': 'cash_balances'},
              {'now': '2026-11-13T16:05:02', 'op': 'positions'}]
    steps += prices_every(mon, datetime.time(9, 35), datetime.time(15, 55), lambda t: {s: last_close(r, t) for s, r in lasts.items() if last_close(r, t)}, step_min=30)
    steps += [{'now': '2026-11-16T09:00:00', 'op': 'cash_balances'}, {'now': '2026-11-16T16:05:00', 'op': 'order', 'cid': 'ost261113ABCa1'},
              {'now': '2026-11-16T16:05:01', 'op': 'positions'}]
    # Tuesday: the stop watch's first pass sees the 09:30 bar opened under the 45.00 stop (the gap: the open less the
    # slippage); XYZ's 11:00 bar crosses its 18.80 stop inside the day (at the stop)
    steps += [{'now': '2026-11-17T09:41:00', 'op': 'place', 'orders': [hold('ost261117ABCx1s', 'ABC', 'SELL', 'STOP_LOSS', 35, stop=45.0, fill_from='2026-11-17T09:30:00')]},
              {'now': '2026-11-17T09:41:01', 'op': 'update_prices', 'prices': {'ABC': 44.6}},
              {'now': '2026-11-17T11:07:00', 'op': 'place', 'orders': [hold('ost261117XYZx1s', 'XYZ', 'SELL', 'STOP_LOSS', 30, stop=18.8, fill_from='2026-11-17T11:00:00')]},
              {'now': '2026-11-17T11:07:01', 'op': 'update_prices', 'prices': {'XYZ': 18.9}},
              {'now': '2026-11-17T11:07:02', 'op': 'order', 'cid': 'ost261117ABCx1s'},
              {'now': '2026-11-17T11:07:02', 'op': 'order', 'cid': 'ost261117XYZx1s'},
              {'now': '2026-11-17T11:07:02', 'op': 'order', 'cid': 'ost261113XYZd'},
              {'now': '2026-11-17T11:07:02', 'op': 'positions'}, {'now': '2026-11-17T11:07:03', 'op': 'cash_balances'},
              {'now': '2026-11-17T11:07:04', 'op': 'reopen', 'owner': {'model': 'fam', 'core': 'main'}},
              {'now': '2026-11-17T11:07:05', 'op': 'reopen', 'owner': None},
              {'now': '2026-11-17T11:07:06', 'op': 'reopen', 'owner': {'model': 'tam', 'core': 'main'}},
              {'now': '2026-11-17T11:07:07', 'op': 'sip_owner', 'owner': {'model': 'tam', 'core': 'main'}},
              {'now': '2026-11-18T09:00:00', 'op': 'cash_balances'},
              {'now': '2027-02-11T15:00:00', 'op': 'open_order_map'},
              {'now': '2027-02-11T16:01:00', 'op': 'open_order_map'}, {'now': '2027-02-11T16:01:01', 'op': 'check_lines'}]
    return {'cash': 25000.0, 'owner': {'model': 'tam', 'core': 'main'},
            'settings': {'virtual_slippage_pct': 0.1, 'virtual_touch_fill_prob': 1.0, 'virtual_fast_range_atr': 1000.0}, 'bars': {'ABC': abc, 'XYZ': xyz},
            'bars1m': None, 'steps': steps}


def recorded(out_dir, data_dir, core, day):
    root = Path(data_dir) / 'cores' / core if core != 'public' else Path(data_dir)
    acct = json.loads((root / 'trading' / 'webull' / 'virtual' / 'account.json').read_text())
    try:
        sett = json.loads((root / 'trading' / 'trade_settings_paper.json').read_text())
    except (OSError, ValueError):
        sett = {}
    settings = {k: v for k, v in sett.items() if k.startswith('virtual_')}
    orders = [o for o in acct['orders'].values() if o['placed_at'][:10] == day]
    if not orders:
        return None
    cache = Path(data_dir) / 'var' / 'osa_sip' / 'cache' / 'mtf'
    bars1m = {}
    first_day = (datetime.date.fromisoformat(day) - datetime.timedelta(days=7)).isoformat()
    for sym in sorted({o['symbol'] for o in orders}):
        seen = {}
        for folder in sorted(cache.iterdir()) if cache.is_dir() else []:
            p = folder / f"{sym}.json"
            if p.exists():
                for r in json.loads(p.read_text()):
                    seen[r['t']] = r
        rows = [seen[k] for k in sorted(seen)]
        if not rows:
            continue
        t = pd.to_datetime([r['t'] for r in rows], utc=True).tz_convert('America/New_York').tz_localize(None)
        bars1m[sym] = [[iso(ts), float(r['o']), float(r['h']), float(r['l']), float(r['c']), float(r['v'])]
                       for ts, r in zip(t, rows) if datetime.time(4, 0) <= ts.time() < datetime.time(20, 0)
                       and first_day <= iso(ts)[:10] <= day]
    bars5 = {s: five(rows) for s, rows in bars1m.items()}
    by_time = {}
    for o in orders:
        by_time.setdefault((o['placed_at'], o.get('combo')), []).append({k: o[k] for k in KEEP if k in o})
    steps = []
    for (t, combo), group in by_time.items():
        steps.append({'now': t, 'op': 'place', 'orders': group, 'combo': combo})
    for o in orders:        # the trader's own cancels (not an OCO / expiry / nothing-held one)
        if o['status'] == 'CANCELLED' and not o.get('note') and o.get('done_at'):
            steps.append({'now': o['done_at'], 'op': 'cancel', 'cid': o['client_order_id']})
    dd = datetime.date.fromisoformat(day)
    steps += prices_every(dd, datetime.time(4, 0), datetime.time(20, 5),
                          lambda t: {s: last_close(r, t) for s, r in bars1m.items() if last_close(r, t)})
    steps.sort(key=lambda s: s['now'])
    steps += [{'now': f"{day}T20:10:00", 'op': op} for op in ('positions', 'cash_balances', 'open_order_map', 'check_lines')]
    name = f"recorded_{core}_{day}"
    cash = float(sett.get('virtual_cash') or 100000.0)
    (out_dir / f"{name}.json").write_text(json.dumps({'cash': cash, 'settings': settings, 'bars': bars5,
                                                      'bars1m': bars1m, 'steps': steps}))
    return name


if __name__ == '__main__':
    out = Path(sys.argv[1])
    out.mkdir(parents=True, exist_ok=True)
    names = synthetic(out)
    args = sys.argv[2:]
    if args and args[0] == '--recorded':
        data, rest = args[1], args[2:]
        for core, day in zip(rest[::2], rest[1::2]):
            n = recorded(out, data, core, day)
            if n:
                names.append(n)
    print('\n'.join(names))
