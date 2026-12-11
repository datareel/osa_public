# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The data of the OSA Journal window (journal_app.py): the fills, round trips and loss reviews of a day, read only.

Accounts (the same names as the trade database and the loss review): 'paper' (production's paper ledger,
trading/webull/paper/<day>.jsonl), 'paper-night' (its night ledger, .../paper/night/<day>.jsonl), 'live' (when a
live ledger exists) and 'core:<name>' (cores/<name>/trading/webull/virtual/<day>.jsonl). A model / core is the
cockpit's: 'public' (production: paper, paper-night, live) or a dev core of cores/registry.json; a core turned off
(cores/<name>/var/managers.off) is listed as off. The cores/ folder is DEV's, $OSA_DEV_DATA/cores (cores/registry.py
cores_dir, 12/04/2026): DEV's registry and dev cores, never production's <main>/cores; production's ledgers stay
the main root's.

One row per fill (buy, target, stop, stop-out, flatten), with its round trip's result, plan, entry type and, for a
losing round trip, the loss review's technicals, patterns, toxicity and news (DEV's $OSA_DEV_DATA/journal/losses/
<day>.jsonl, journal.losses_dir, 12/04/2026: the reviews DEV's journal job writes, never production's). Notes the
owner writes per trade go to DEV's $OSA_DEV_DATA/journal/notes/<day>.json (journal.notes_dir, 12/04/2026: the only
file this module writes, checked with osa_devdb.check_dev_write; never the main root's journal/notes, production's).
A day without DEV's notes file shows the main root's journal/notes/<day>.json (the owner's older notes, read only);
the first save of that day copies them into DEV's file, which is read from then on.
"""
from __future__ import annotations

import datetime
import json
import os
from pathlib import Path

PRODUCTION = 'public'
ALL = 'all'


def cores_dir(data) -> Path:
    """DEV's cores folder ($OSA_DEV_DATA/cores): the registry and the dev cores' roots."""
    from .cores import registry
    return Path(registry.cores_dir(str(data)))

# A fill's leg -> what it was (the trader's order legs)
LEG_KIND = (('nb', 'buy'), ('b', 'buy'), ('xs', 'stop-out'), ('ps', 'stop'), ('fl', 'flatten'))


def leg_kind(leg: str, side: str, order_type: str) -> str:
    leg = str(leg or '')
    if side == 'BUY':
        return 'buy'
    if leg.endswith('t'):
        return 'target'
    if leg.endswith('s') or order_type == 'STOP_LOSS':
        return 'stop' if not leg.startswith('xs') else 'stop-out'
    for prefix, kind in LEG_KIND:
        if leg.startswith(prefix):
            return kind
    return 'sell'


def cores(data: Path) -> list[tuple[str, bool]]:
    """[(name, on)]: production first, then the dev cores of the registry (off: managers.off)."""
    out = [(PRODUCTION, True)]
    try:
        reg = json.loads((cores_dir(data) / 'registry.json').read_text())
        prod = reg.get('production') or PRODUCTION
        names = sorted(n for n in reg.get('cores', {}) if n != prod)
    except (OSError, ValueError):
        names = sorted(p.name for p in cores_dir(data).glob('*') if (p / 'core.json').exists())
    for n in names:
        out.append((n, not (cores_dir(data) / n / 'var' / 'managers.off').exists()))
    return out


def core_label(name: str, on: bool) -> str:
    return f"{name} (off)" if not on else (f"{name} (production)" if name == PRODUCTION else name)


def ledger_paths(data: Path, core: str, day: str) -> list[tuple[str, Path]]:
    """[(account, ledger path)] of a core ('public', a dev core, or 'all') on a day; missing files left out."""
    data = Path(data)
    out = []
    if core in (PRODUCTION, ALL, 'production'):
        for acct, rel in (('paper', f'trading/webull/paper/{day}.jsonl'),
                          ('paper-night', f'trading/webull/paper/night/{day}.jsonl'),
                          ('live', f'trading/webull/live/{day}.jsonl')):
            out.append((acct, data / rel))
    names = [n for n, _ in cores(data) if n != PRODUCTION] if core == ALL else \
        ([] if core in (PRODUCTION, 'production') else [core])
    for n in names:
        out.append((f'core:{n}', cores_dir(data) / n / 'trading' / 'webull' / 'virtual' / f'{day}.jsonl'))
    return [(a, p) for a, p in out if p.exists()]


def ledger_days(data: Path, core: str) -> list[str]:
    """Every day with a ledger for the core, oldest first."""
    days = set()
    base = Path(data)
    dirs = []
    if core in (PRODUCTION, ALL, 'production'):
        dirs += [base / 'trading/webull/paper', base / 'trading/webull/paper/night', base / 'trading/webull/live']
    for n in ([n for n, _ in cores(base) if n != PRODUCTION] if core == ALL else
              ([] if core in (PRODUCTION, 'production') else [core])):
        dirs.append(cores_dir(base) / n / 'trading/webull/virtual')
    for d in dirs:
        for p in d.glob('20??-??-??.jsonl'):
            days.add(p.stem)
    return sorted(days)


def read_records(path: Path) -> list[dict]:
    out = []
    try:
        with open(path, encoding='utf-8') as fh:
            for line in fh:
                try:
                    out.append(json.loads(line))
                except ValueError:
                    continue
    except OSError:
        pass
    return out


def losses(data: Path, day: str) -> dict:
    """{(account, ticker): the loss review} of a day (DEV's $OSA_DEV_DATA/journal/losses/<day>.jsonl), {} without one."""
    from .journal import losses_dir
    out = {}
    for r in read_records(losses_dir(data) / f'{day}.jsonl'):
        if isinstance(r, dict) and r.get('ticker'):
            out[(r.get('account') or '', r['ticker'])] = r
    return out


def _num(v):
    try:
        return None if v is None or v == '' else float(v)
    except (TypeError, ValueError):
        return None


def _get(d, *keys):
    """The first present key of a dict (the loss review's schema may still grow)."""
    for k in keys:
        if isinstance(d, dict) and d.get(k) not in (None, ''):
            return d[k]
    return None


def day_trades(data: Path, core: str, day: str) -> tuple[list[dict], list[dict]]:
    """(fills, round trips) of a core on a day. A fill: account, ticker, time, side, kind, leg, order type, qty, price,
    value, order id. A round trip: account, ticker, entry type, shares, cost, avg buy / sell, net, net %, result
    (Win / Loss / Open), entry and exit times, plan levels, exit reason, R multiple, hold minutes, the loss review."""
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from osa_sip.broker.ledger import Ledger
    from osa_sip.broker import report
    from osa_sip.broker.trader import entry_types
    reviews = losses(data, day)
    fills, trips = [], []
    d = datetime.date.fromisoformat(day)
    for acct, path in ledger_paths(data, core, day):
        recs = read_records(path)
        intents = {r['intent']['client_order_id']: r['intent'] for r in recs
                   if r.get('event') == 'placed' and isinstance(r.get('intent'), dict)}
        seen = {}
        for r in recs:
            if r.get('event') != 'status' or not (r.get('filled_qty') or 0):
                continue
            coid = r.get('client_order_id')
            qty = float(r.get('filled_qty') or 0)
            new = qty - seen.get(coid, 0.0)          # a partial fill grows: count each part once
            if new <= 0:
                continue
            seen[coid] = qty
            it = intents.get(coid, {})
            side = it.get('side') or ('BUY' if 'b' in str(coid)[-3:] else 'SELL')
            price = _num(r.get('filled_price'))
            fills.append({'account': acct, 'ticker': r.get('ticker') or it.get('ticker'), 'time': r.get('time'),
                          'side': side, 'kind': leg_kind(it.get('leg'), side, it.get('order_type')),
                          'leg': it.get('leg') or '', 'order_type': it.get('order_type') or '', 'qty': new,
                          'price': price, 'value': round(new * price, 2) if price else None, 'order_id': coid})
        try:
            ledger = Ledger(path)
            rows, _ = report.day_trades(d, ledger)
        except Exception:                           # noqa: BLE001 - a torn ledger: its fills still show
            rows = []
        types = entry_types(recs)
        levels, mtfs = {}, {}
        for r in recs:
            if r.get('event') == 'entry_levels' and r.get('ticker'):
                levels[r['ticker']] = r.get('levels') or {}
                if r.get('mtf'):
                    mtfs[r['ticker']] = r['mtf']
        reason = {}
        for r in recs:
            t = r.get('ticker')
            if r.get('event') in ('plan_exit', 'ext_stop', 'flattened', 'exit_fallback', 'exit_protect') and t:
                reason[t] = {'plan_exit': r.get('reason') or 'plan exit', 'ext_stop': f"stop {r.get('stop')}",
                             'flattened': 'flatten', 'exit_fallback': 'exit refused: fallback sell',
                             'exit_protect': 'exit orders failed: plain stop'}[r['event']]
        for t in rows:
            tk = t['Ticker']
            mine = [f for f in fills if f['account'] == acct and f['ticker'] == tk]
            buys = [f for f in mine if f['side'] == 'BUY']
            sells = [f for f in mine if f['side'] != 'BUY']
            lv = levels.get(tk, {})
            rev = reviews.get((acct, tk), {})
            buy, stop = _num(lv.get('Buy_Start')), _num(lv.get('Stop_Exit'))
            risk = (t['Avg_Buy'] - stop) * t['Shares'] if stop and t['Avg_Buy'] and t['Avg_Buy'] > stop else None
            entry_t = buys[0]['time'] if buys else None
            exit_t = sells[-1]['time'] if sells and t['Result'] != 'Open' else None
            hold = None
            if entry_t and exit_t:
                try:
                    hold = round((datetime.datetime.fromisoformat(exit_t) -
                                  datetime.datetime.fromisoformat(entry_t)).total_seconds() / 60, 1)
                except ValueError:
                    pass
            last_sell = sells[-1]['kind'] if sells else ''
            trips.append({'account': acct, 'ticker': tk, 'day': day, 'entry_type': types.get(tk, 'plan_limit'),
                          'shares': t['Shares'], 'cost': t['Cost'], 'avg_buy': t['Avg_Buy'], 'avg_sell': t['Avg_Sell'],
                          'net': t['Net'], 'net_pct': t['Net_Pct'], 'result': t['Result'], 'entry_time': entry_t,
                          'exit_time': exit_t, 'hold_min': hold, 'plan': {'buy': buy, 'stop': stop,
                                                                          't1': _num(lv.get('Sell_Target_1')),
                                                                          't2': _num(lv.get('Sell_Target_2'))},
                          'exit_reason': rev.get('exit_reason') or reason.get(tk) or last_sell,
                          'r_multiple': round(t['Net'] / risk, 2) if risk and t['Result'] != 'Open' else None,
                          'review': rev, 'mtf': mtfs.get(tk) or rev.get('mtf_entry')})
    drv = {(d.get('core'), d.get('ticker')): d for d in drivers_of(data, day, 'all')}
    for t in trips:                                 # the trade driver scorecard of each round trip
        d = drv.get((_driver_core(t['account']), t['ticker']))
        t['drivers'] = {'scores': d.get('scores'), 'parts': d.get('parts')} if d else None
    fills.sort(key=lambda f: (f['time'] or '', f['account'], f['ticker'] or ''))
    return fills, trips


DRIVER_NAMES = ('technical', 'fundamentals', 'news', 'cone', 'learned', 'instinct', 'intuition', 'discipline')


def drivers_of(data: Path, day: str, core: str = 'all') -> list[dict]:
    """The trade driver scorecard of a day (osa_prod cpp/osa_core_scoreboard drivers.h, written with the scoreboard:
    <data>/var/osa_core_scoreboard/drivers.jsonl): every attempted entry of the core(s), filled or not, with its scores
    and parts. core: all, public / production or a core's name. A missing or bad file: []."""
    want = 'public' if core == 'production' else core
    out = []
    try:
        lines = (Path(data) / 'var' / 'osa_core_scoreboard' / 'drivers.jsonl').read_text().splitlines()
    except OSError:
        return out
    for line in lines:
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if d.get('day') == day and (not want or want == 'all' or d.get('core') == want):
            out.append(d)
    return out


def _driver_core(account: str) -> str:
    return account[5:] if account.startswith('core:') else 'public'


def stats(trips: list[dict]) -> dict:
    closed = [t for t in trips if t['result'] != 'Open']
    wins = [t['net'] for t in closed if t['net'] > 0]
    loss = [t['net'] for t in closed if t['net'] <= 0]
    aw = sum(wins) / len(wins) if wins else None
    al = sum(loss) / len(loss) if loss else None
    return {'trades': len(trips), 'closed': len(closed), 'wins': len(wins), 'losses': len(loss),
            'net': round(sum(t['net'] for t in trips), 2), 'win_rate': len(wins) / len(closed) if closed else None,
            'avg_win': aw, 'avg_loss': al, 'payoff': (aw / -al) if aw and al else None}


def summary(trips: list[dict]) -> dict:
    """{'all': stats, 'by_account': {acct: stats}, 'by_type': {entry_type: stats}}."""
    by_a, by_t = {}, {}
    for t in trips:
        by_a.setdefault(t['account'], []).append(t)
        by_t.setdefault(t['entry_type'], []).append(t)
    return {'all': stats(trips), 'by_account': {k: stats(v) for k, v in sorted(by_a.items())},
            'by_type': {k: stats(v) for k, v in sorted(by_t.items())}}


def trip_key(t: dict) -> str:
    return f"{t['account']}|{t['ticker']}|{t.get('entry_time') or ''}"


def rows(fills: list[dict], trips: list[dict]) -> list[dict]:
    """The table rows: one per fill with its round trip (by account and ticker), sorted by time."""
    by = {(t['account'], t['ticker']): t for t in trips}
    out = []
    for f in fills:
        t = by.get((f['account'], f['ticker']), {})
        rev = t.get('review') or {}
        tech = _get(rev, 'tech_entry', 'entry_technicals') or (rev.get('technicals') or {}).get('entry') or {}
        pats = _get(rev, 'patterns_entry') or (rev.get('patterns') or {}).get('entry') or []
        news = rev.get('news') or []
        out.append({**f, 'day': (f['time'] or '')[:10], 'clock': (f['time'] or '')[11:19], 'trip': t,
                    'key': trip_key(t) if t else '', 'entry_type': t.get('entry_type', ''),
                    'result': t.get('result', ''), 'net': t.get('net'), 'net_pct': t.get('net_pct'),
                    'r_multiple': t.get('r_multiple'), 'hold_min': t.get('hold_min'), 'plan': t.get('plan') or {},
                    'exit_reason': t.get('exit_reason', '') if f['side'] != 'BUY' else '',
                    'vwap': _num(_get(tech, 'vwap')), 'ema9': _num(_get(tech, 'ema9_5m', 'ema9')),
                    'ema20': _num(_get(tech, 'ema20_5m', 'ema20')), 'sma50': _num(_get(tech, 'sma50_5m', 'sma50')),
                    'macd_hist': _num(_get(tech, 'macd_hist_5m', 'macd_hist')),
                    'macd_slope': _num(_get(tech, 'macd_hist_slope3_5m', 'macd_hist_slope3')),
                    'rsi': _num(_get(tech, 'rsi14_5m', 'rsi14')), 'from_hod': _num(_get(tech, 'pct_from_hod')),
                    'rel_vol': _num(_get(tech, 'rel_volume_1m', 'rel_volume')),
                    'patterns': ', '.join(f"{p.get('name')}@{p.get('tf')}" for p in pats if isinstance(p, dict)),
                    'toxicity': rev.get('toxicity'),
                    'news': (f"{len(news)} ({news[-1].get('time', '')})" if news else ''),
                    **{f'drv_{n}': ((t.get('drivers') or {}).get('scores') or {}).get(n) for n in DRIVER_NAMES}})
    return out


def money(v) -> str:
    if v is None:
        return ''
    return f"{'-' if v < 0 else ''}${abs(v):,.2f}"


def signed_money(v) -> str:
    if v is None:
        return ''
    return f"{'+' if v > 0 else '-' if v < 0 else ''}${abs(v):,.2f}"


def pct(v, frac: bool = True) -> str:
    """A signed percent; frac: v is a fraction (0.05 = 5 %)."""
    if v is None:
        return ''
    x = v * 100 if frac else v
    return f"{x:+.2f}%"


def num(v, places=4) -> str:
    return '' if v is None else f"{v:,.{places}f}".rstrip('0').rstrip('.') if places else f"{v:,.0f}"


def notes_path(data: Path, day: str) -> Path:
    """DEV's notes of a day: $OSA_DEV_DATA/journal/notes/<day>.json (journal.notes_dir), whatever the data root (`data`
    is kept for the callers' signature)."""
    from .journal import notes_dir
    return notes_dir() / f'{day}.json'


def main_notes_path(data: Path, day: str) -> Path:
    """The main root's journal/notes/<day>.json: the owner's notes from before 12/04/2026, read only."""
    return Path(data) / 'journal' / 'notes' / f'{day}.json'


def _read_notes(path: Path) -> dict | None:
    try:
        notes = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    return notes if isinstance(notes, dict) else None


def load_notes(data: Path, day: str) -> dict:
    """The notes of a day: DEV's file when it exists, else the main root's (read only), else {}."""
    if notes_path(data, day).exists():
        return _read_notes(notes_path(data, day)) or {}
    return _read_notes(main_notes_path(data, day)) or {}


def save_note(data: Path, day: str, key: str, text: str) -> Path:
    """Writes DEV's notes file of the day (the main root's notes, if any, carried over on its first save);
    DevWriteRefused (a PermissionError) when DEV's notes folder is outside $OSA_DEV_DATA."""
    from .journal import _devdb
    p = _devdb().check_dev_write(notes_path(data, day))
    notes = load_notes(data, day)
    if text.strip():
        notes[key] = {'text': text.strip(), 'saved': datetime.datetime.now().isoformat(timespec='seconds')}
    else:
        notes.pop(key, None)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f'.{p.name}.{os.getpid()}.tmp')
    tmp.write_text(json.dumps(notes, indent=2, sort_keys=True))
    os.replace(tmp, p)
    return p


def detail_lines(trip: dict) -> list[tuple[str, str]]:
    """[(text, tag)] for the detail pane: the round trip, then the loss review (any keys it has)."""
    if not trip:
        return [('No round trip for this fill.\n', 'dim')]
    p = trip.get('plan') or {}
    out = [(f"{trip['ticker']}  {trip['account']}  {trip['entry_type']}\n", 'h'),
           (f"{trip['result']}  {signed_money(trip['net'])} ({pct(trip.get('net_pct'))})  {trip['shares']:,} shares  "
            f"avg buy {num(trip['avg_buy'])}  avg sell {num(trip.get('avg_sell'))}\n", 'b'),
           (f"plan: buy {num(p.get('buy'))}  stop {num(p.get('stop'))}  T1 {num(p.get('t1'))}  T2 {num(p.get('t2'))}"
            f"   R {trip.get('r_multiple') if trip.get('r_multiple') is not None else '-'}"
            f"   held {trip.get('hold_min') if trip.get('hold_min') is not None else '-'} min\n", ''),
           (f"entry {trip.get('entry_time') or '-'}   exit {trip.get('exit_time') or '-'}   "
            f"exit: {trip.get('exit_reason') or '-'}\n", '')]
    m = trip.get('mtf') or (trip.get('review') or {}).get('mtf_entry')
    if m:                               # the owner's 9 x 4 indicator checklist at the entry (mtf_matrix.py)
        from . import mtf_matrix
        out.append(('\nIndicator checklist at entry\n', 'h'))
        g = mtf_matrix.grid(m)
        out.append((''.join(f"  {r[0]:<9}" + ''.join(f"{c:>9}" for c in r[1:]) + '\n' for r in g)
                    if g else f"  {mtf_matrix.text(m)}\n", 'mono'))
        if g:
            out.append((f"  align {m.get('align')}/4 bull, {m.get('bear')}/4 bear\n", ''))
    rev = trip.get('review') or {}
    if not rev:
        out.append(('\nNo loss review (only losing round trips get one).\n', 'dim'))
        return out
    cause = rev.get('likely_cause')
    if cause:
        out.append(('\nLikely cause\n', 'h'))
        out.append(('; '.join(cause) if isinstance(cause, list) else str(cause), 'err'))
        out.append(('\n', ''))
    for label, key in (('Technicals at entry', 'tech_entry'), ('Technicals at exit', 'tech_exit')):
        t = rev.get(key) or {}
        if t:
            out.append((f"\n{label}\n", 'h'))
            out.append(('   '.join(f"{k} {v}" for k, v in t.items() if v is not None) + '\n', 'mono'))
    for label, key in (('Patterns at entry', 'patterns_entry'), ('Patterns at exit', 'patterns_exit')):
        ps = rev.get(key) or []
        if ps:
            out.append((f"\n{label}\n", 'h'))
            for i in ps:
                if isinstance(i, dict):
                    ref = f"  [{i['book_ref']}]" if i.get('book_ref') else ''
                    out.append((f"  {i.get('tf')} {i.get('name')} ({i.get('direction')}, {i.get('verdict')}){ref}\n",
                                'err' if i.get('direction') == 'short' else ''))
    if rev.get('toxicity') is not None:
        out.append(('\nToxicity\n', 'h'))
        out.append((f"  {rev.get('toxicity')}  {rev.get('toxicity_reasons') or ''}\n", ''))
    news = rev.get('news') or []
    if news:
        out.append(('\nNews (internal)\n', 'h'))
        for n in news:
            out.append((f"  {n.get('time', '')}  {n.get('source') or n.get('api') or ''}  "
                        f"[{n.get('rating') or '-'}]  {n.get('headline') or n.get('title') or ''}\n", ''))
    after = rev.get('after') or {}
    if after:
        out.append(('\nAfter the exit\n', 'h'))
        out.append(('  ' + '   '.join(f"{k} {v}" for k, v in after.items() if v is not None) + '\n', ''))
    ev = rev.get('events') or []
    if ev:
        out.append(('\nOrder events\n', 'h'))
        for e in ev:
            out.append((f"  {e.get('time', '')}  {e.get('event', '')}  {e.get('detail', '')}\n", 'dim'))
    return out


def dump(data: Path, core: str, day: str, limit: int = 40) -> str:
    """The --dump text: the summary and the first table rows."""
    fills, trips = day_trades(data, core, day)
    s = summary(trips)
    a = s['all']
    lines = [f"== OSA Journal {day} {core}",
             f"trades {a['trades']}  closed {a['closed']}  wins {a['wins']}  losses {a['losses']}  net {signed_money(a['net'])}"
             f"  win rate {pct(a['win_rate']) if a['win_rate'] is not None else '-'}"
             f"  payoff {round(a['payoff'], 2) if a['payoff'] else '-'}"]
    for title, part in (('by account', s['by_account']), ('by entry type', s['by_type'])):
        lines.append(f"== {title}")
        for k, v in part.items():
            lines.append(f"  {k:24} {v['trades']:3} trades  {signed_money(v['net']):>12}"
                         f"  win {pct(v['win_rate']) if v['win_rate'] is not None else '-'}")
    lines.append(f"== fills ({len(fills)})")
    for r in rows(fills, trips)[:limit]:
        lines.append(f"  {r['day']} {r['clock']} {r['account']:18} {r['ticker'] or '':6} {r['side']:4} {r['kind']:8} "
                     f"{num(r['qty'], 0):>8} @ {num(r['price']):>8}  {r['entry_type']:16} {r['result']:4} "
                     f"{signed_money(r['net'])}")
    return '\n'.join(lines) + '\n'
