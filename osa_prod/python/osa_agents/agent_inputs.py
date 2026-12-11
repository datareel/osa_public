# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
agent_inputs.py - what an OSA AI agent reads before it decides (automate/osa_core_agent.sh runs it before every agent
run; personal 11/25: "heavily use the learning DB, news DB, and forecast cone", feedback, and agents adding learning).

  python3 agent_inputs.py --root CORE_ROOT --main MAIN_DATA_ROOT --repo OSA_REPO [--day YYYY-MM-DD]

Writes CORE_ROOT/agent/<day>/inputs/:
  candidates.json       the tickers of the core's and production's day trade lists today, plus every stock on the
                        news hot list (personal 12/07: no filters on an AI core's inputs; no count limit)
  similar_today.jsonl   the learning database: osa_similar --summary for each candidate (how the most similar past
                        setups ended), plus today's similar-setup reads of production's trader
  news_by_ticker.json   the news database: each candidate's latest items (time, title, summary, sentiment)
  news_hot.json         the hot news list
  news_all.jsonl        EVERY news item stored in the last 24 hours, every ticker, newest first, one per line, the
                        same story once (personal 12/07: "sending the news to all cores": no rating, volume or price
                        gate; the hot list is only the rated part of it)
  cone.json             the forecast cone of the newest SIP run (each pick's odds and price quantiles)
  market_regime.json, bounce_prospects.json, drivers_today.jsonl   as before
  feedback.json         the core's own report card: its last 10 trade days' plans, fills, outcomes, P&L, AI cost
  agent_lessons.jsonl   the core's OWN lessons and news notes (personal 12/07: each AI core has its own learning
                        database, CORE_ROOT/var/osa_agent_learning/lessons.jsonl), all of them
  bus_today.jsonl       the event bus (news/bus/events.jsonl): today's events, oldest first: news up or down, halts,
                        spikes, macro releases and the owner's manual / misc events (personal 12/07: every catalyst to
                        every core; an event may be what woke this run)
  macro.json            the scheduled US macro events (CPI, PPI, jobs, FOMC + press conference) of the last 3 days and
                        the next 14, each with its ET time and, once out, its reading (consensus / prior / actual /
                        reaction) from the macro database (personal 12/07: CPI Thursday; information only, no rule)
  level2.json           with etc/book_depth.on: the Level 2 book read (50 levels) of every candidate, in words
  options.json          with etc/options_flow.on: each pick's call / put volume, ratio and tag (osa_options/options_flow.py)
                        (12/03: read from OOA's shared feed when fresh, with OOA's unusual options activity as ooa_activity)
Best effort: a part that fails is left out and noted in inputs/README.txt; it never stops a run.
NOTICE: Rules based automation from public market data. It is not financial advice.
"""
import argparse
import csv
import datetime
import glob
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

LISTS = ('sip_daytrade_top10.csv', 'sip_daytrade_top10_pre.csv', 'sip_daytrade_top10_regular.csv',
         'sip_daytrade_top10_post.csv')


ROWS = {}                   # ticker -> its list row (the similar-setup features)


def movers(main: Path, n: int = None) -> list:
    """The market's movers of the newest gainers scan (raw market data, no SIP judgment), in ticker order; all of
    them unless n is given (personal 12/07: no filters on an AI core's inputs)."""
    drv = main / 'var' / 'osa_sip_run_cpp' / 'driver'
    runs = sorted(p for p in drv.glob('*/inputs/gainers.csv')) if drv.is_dir() else []
    if not runs:
        return []
    rows = []
    with open(runs[-1]) as f:
        for r in csv.DictReader(f):
            try:
                rows.append((float(r.get('Change') or 0), (r.get('Ticker') or '').strip().upper()))
            except ValueError:
                pass
    rows.sort(key=lambda x: -x[0])
    return sorted({t for _, t in (rows if n is None else rows[:n]) if t})


def hot_symbols(main: Path) -> list:
    """Every stock on the news hot list (newest first), whatever its rating: an AI core sees all of it."""
    try:
        items = json.load(open(main / 'news' / 'hot' / 'hot_list.json')).get('items') or []
    except (OSError, ValueError):
        return []
    items = sorted(items, key=lambda e: str(e.get('published') or ''), reverse=True)
    out = []
    for e in items:
        t = str(e.get('symbol') or '').strip().upper()
        if t and t not in out:
            out.append(t)
    return out


def candidates(root: Path, main: Path, day: str, limit: int = None) -> list:
    out = []
    # personal 11/30/2026: an AI core with etc/agent_sip_free.on learns on its own: its candidates are the raw movers pool
    # and its own picks, never the SIP's lists (the core's or production's)
    sip_free = (root / 'etc' / 'agent_sip_free.on').exists()
    try:        # the core's own today list (today_list.py) comes first: the stocks its owner wants looked at
        for line in (root / 'etc' / 'today_list.txt').read_text().splitlines():
            t = line.split('#', 1)[0].strip().upper()
            if t and t not in out:
                out.append(t)
    except OSError:
        pass
    for base in (() if sip_free else (root, main)):
        for name in LISTS:
            p = base / 'screeners' / 'sip' / 'reports' / name
            try:
                with open(p) as f:
                    for r in csv.DictReader(f):
                        t = (r.get('Ticker') or '').strip().upper()
                        if t and str(r.get('Session_Day', ''))[:10] == day and t not in out:
                            out.append(t)
                            ROWS[t] = r
            except OSError:
                pass
    # the AI core's own recent picks (trade plans) stay in view
    for f in sorted(glob.glob(str(root / 'agent' / day / 'trade_plan_*.json'))):
        try:
            for e in json.load(open(f)).get('entries') or []:
                t = str(e.get('ticker') or '').upper()
                if t and t not in out:
                    out.append(t)
        except (OSError, ValueError):
            pass
    # every news hot list stock too (personal 12/07: news first, no filters)
    for t in hot_symbols(main):
        if t not in out:
            out.append(t)
    if sip_free:
        for t in movers(main):
            if t not in out:
                out.append(t)
    return out if limit is None else out[:limit]


def similar(repo: Path, main: Path, tickers: list, day: str, out: Path) -> str:
    binary = repo / 'cpp' / 'bin' / 'osa_similar'
    lines = []
    def num(row, k, mul=1.0):
        try:
            return str(round(float(row.get(k)) * mul, 4))
        except (TypeError, ValueError):
            return None
    def one(t):
        row = ROWS.get(t) or {}
        flags = []
        for flag, key, mul in (('--price', 'Intraday_Last', 1.0), ('--day_change_pct', 'Change', 100.0),
                               ('--toxicity', 'Toxicity', 1.0), ('--market_cap', 'Market_Cap', 1.0)):
            v = num(row, key, mul)
            if v is not None:
                flags += [flag, v]
        if row.get('Session_Phase'):
            flags += ['--session', row['Session_Phase']]
        if not flags:
            return None
        try:
            r = subprocess.run([str(binary), '--summary', '-k', '8'] + flags, capture_output=True,
                               text=True, timeout=20, env=dict(os.environ, OSA_DATA=str(main), OSAdata=str(main)))
            text = (r.stdout or '').strip()
            return json.dumps({'ticker': t, 'similar': text}) if text else None
        except (OSError, subprocess.TimeoutExpired):
            return None
    # every candidate, uncut (personal 12/07); 8 at a time so the bigger list still fits the run
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=8) as ex:
        for line in ex.map(one, tickers):
            if line:
                lines.append(line)
    led = main / 'trading' / 'webull' / 'paper' / f'{day}.jsonl'
    try:
        for line in open(led):
            if '"event": "similar' in line:
                lines.append(line.strip())
    except OSError:
        pass
    out.write_text('\n'.join(lines) + ('\n' if lines else ''))
    return f"{len(lines)} lines"


def news(main: Path, tickers: list, out: Path) -> str:
    res = {}
    for t in tickers:
        # db/news/by_symbol since the news DB migration (11/02); news/by_symbol stopped updating then (found 12/07:
        # the AI cores read month-old news)
        p = main / 'db' / 'news' / 'by_symbol' / f'{t}.json'
        if not p.exists():
            p = main / 'news' / 'by_symbol' / f'{t}.json'
        try:
            items = json.load(open(p)).get('items') or []
        except (OSError, ValueError):
            continue
        items = sorted(items, key=lambda i: str(i.get('time') or ''), reverse=True)
        # personal 12/07: no filters: every item of the last 24 hours (at least the newest 5), summaries whole
        since = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=24)).strftime('%Y-%m-%dT%H:%M:%S')
        items = [i for n, i in enumerate(items) if n < 5 or str(i.get('time') or '') >= since]
        res[t] = [{k: i.get(k)
                   for k in ('time', 'title', 'summary', 'source', 'sentiment', 'rating', 'kind') if i.get(k) is not None}
                  for i in items]
    out.write_text(json.dumps(res, indent=1) + '\n')
    return f"{sum(1 for v in res.values() if v)} tickers with news"


def news_all(main: Path, out: Path, hours: float = 24.0) -> str:
    """Every item of the news store (db/news/store/<day>/news.jsonl) of the last `hours`, newest first, each id once
    (the store appends an item again when it is updated or merged; the last copy wins)."""
    now = datetime.datetime.now(datetime.timezone.utc)
    since = (now - datetime.timedelta(hours=hours)).strftime('%Y-%m-%dT%H:%M:%S')
    items = {}
    for k in range(int(hours // 24) + 2):        # the UTC days the window touches
        day = (now - datetime.timedelta(days=k)).strftime('%Y-%m-%d')
        p = main / 'db' / 'news' / 'store' / day / 'news.jsonl'
        if not p.exists():
            p = main / 'news' / 'store' / day / 'news.jsonl'
        try:
            f = open(p)
        except OSError:
            continue
        with f:
            for line in f:
                try:
                    i = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(i, dict) or str(i.get('time') or '') < since:
                    continue
                items[i.get('id') or (i.get('title'), i.get('time'))] = i
    rows = sorted(items.values(), key=lambda i: str(i.get('time') or ''), reverse=True)
    syms = set()
    with open(out, 'w') as f:
        for i in rows:
            r = {k: i.get(k) for k in ('time', 'symbols', 'title', 'summary', 'publisher', 'api', 'kind', 'url')
                 if i.get(k) not in (None, '', [])}
            syms.update(r.get('symbols') or [])
            f.write(json.dumps(r) + '\n')
    return f"{len(rows)} items, {len(syms)} tickers"


def methods_of(root: Path, d: str) -> dict:
    """{TICKER: method} of a day: the "[method]" tag that starts an entry's reason in the core's trade plans (the
    newest plan that named the ticker wins; personal 11/27: try many methods and compare them)."""
    out = {}
    for f in sorted(glob.glob(str(root / 'agent' / d / 'trade_plan_*.json'))):
        try:
            for e in json.load(open(f)).get('entries') or []:
                m = re.match(r'\s*\[([^\]]{1,40})\]', str(e.get('reason') or ''))
                if m:
                    out[str(e.get('ticker') or '').upper()] = m.group(1).strip().lower()
        except (OSError, ValueError):
            continue
    return out


def feedback(root: Path, main: Path, day: str, out: Path) -> str:
    """The core's report card from its own ledgers: every entry order of the last 10 trade days and how it ended."""
    led_dir = root / 'trading' / 'webull' / 'virtual'
    days = sorted(p.stem for p in led_dir.glob('20??-??-??.jsonl') if p.stem < day)[-10:]
    trades, totals = [], {'entries_placed': 0, 'filled': 0, 'wins': 0, 'losses': 0, 'realized': 0.0}
    by_method = {}
    for d in days:
        meth = methods_of(root, d)
        buys, sells = {}, {}
        fills = {}            # client order id -> (ticker, filled qty, filled price): the order's largest fill seen
        for line in open(led_dir / f'{d}.jsonl'):
            try:
                r = json.loads(line)
            except ValueError:
                continue
            e = r.get('event')
            if e == 'placed' and (r.get('intent') or {}).get('purpose') == 'entry':
                totals['entries_placed'] += 1
                buys.setdefault(r['intent']['ticker'], {'qty': 0, 'cost': 0.0, 'placed': r['time'][11:16]})
            # every status line with a fill (FILLED, or a part fill then cancelled), once per order: a repeated FILLED
            # line of one order is not a second fill (filled_qty is the order's total so far)
            if e == 'status' and float(r.get('filled_qty') or 0) > 0:
                cid = str(r.get('client_order_id') or '')
                q = float(r.get('filled_qty') or 0)
                if cid not in fills or q >= fills[cid][1]:
                    fills[cid] = (r.get('ticker'), q, float(r.get('filled_price') or 0))
        for cid, (t, q, px) in fills.items():
            if t in buys and re.search(r'b\d$', cid):              # an entry buy chunk (b1..b4); exits are x.. / fl / ..bs
                buys[t]['qty'] += q
                buys[t]['cost'] += q * px
            else:
                sells.setdefault(t, {'qty': 0, 'proceeds': 0.0})
                sells[t]['qty'] += q
                sells[t]['proceeds'] += q * px
        for t, b in buys.items():
            if not b['qty']:
                trades.append({'day': d, 'ticker': t, 'result': 'not filled'})
                continue
            totals['filled'] += 1
            s = sells.get(t)
            avg = b['cost'] / b['qty']
            if s and s['qty']:
                # the shares sold that were bought that day (a carried position's sales are not this day's trade)
                pnl = (s['proceeds'] / s['qty'] - avg) * min(s['qty'], b['qty'])
                totals['realized'] += pnl
                totals['wins' if pnl > 0 else 'losses'] += 1
                m = meth.get(t, 'untagged')
                trades.append({'day': d, 'ticker': t, 'method': m, 'buy': round(avg, 4), 'sell': round(s['proceeds'] / s['qty'], 4),
                               'pnl': round(pnl, 2), 'result': 'win' if pnl > 0 else 'loss'})
                bm = by_method.setdefault(m, {'trades': 0, 'wins': 0, 'losses': 0, 'pnl': 0.0})
                bm['trades'] += 1
                bm['wins' if pnl > 0 else 'losses'] += 1
                bm['pnl'] = round(bm['pnl'] + pnl, 2)
            else:
                trades.append({'day': d, 'ticker': t, 'buy': round(avg, 4), 'result': 'held / carried'})
    cost = 0.0
    for f in glob.glob(str(root / 'agent' / '20??-??-??' / 'costs.jsonl')):
        try:
            cost += sum(float(json.loads(l).get('cost_usd') or 0) for l in open(f))
        except (OSError, ValueError):
            pass
    totals['realized'] = round(totals['realized'], 2)
    for bm in by_method.values():
        bm['win_rate'] = round(bm['wins'] / bm['trades'], 2) if bm['trades'] else None
    out.write_text(json.dumps({'days': days, 'totals': totals, 'by_method': by_method, 'ai_cost_total': round(cost, 2),
                               'net_after_ai_cost': round(totals['realized'] - cost, 2), 'trades': trades[-40:],
                               'note': 'your own results: repeat what won, drop what lost'}, indent=1) + '\n')
    return f"{len(trades)} trades over {len(days)} days"


def level2(repo: Path, tickers: list, out: Path) -> str:
    """The Level 2 book read of the top candidates (cpp/bin/osa_trader book-read; only with OSA_DEPTH_APP_KEY, which
    osa_core_agent.sh sets for a core with etc/book_depth.on): words and buckets only, never a price or size."""
    if not os.environ.get('OSA_DEPTH_APP_KEY'):
        raise RuntimeError('no Level 2 for this core (etc/book_depth.on)')
    # every candidate (personal 12/07: no filters), the time limit grown with the count
    r = subprocess.run([str(repo / 'cpp' / 'bin' / 'osa_trader'), 'book-read'] + list(tickers), capture_output=True, text=True,
                       timeout=max(90, 6 * len(tickers)))
    rows = {}
    for line in (r.stdout or '').splitlines():
        try:
            x = json.loads(line)
            rows[x['ticker']] = {'text': x.get('text'), 'read': x.get('read')}
        except (ValueError, KeyError):
            continue
    out.write_text(json.dumps(rows, indent=1) + '\n')
    # the forecast cone's Level 2 record (labels only): what the cone's next fit can learn from
    try:
        main_root = Path(os.environ.get('OSA_CORE_MAIN_DATA') or out.parents[3])
        day = out.parent.parent.name
        rec = main_root / 'proc' / 'osa_forecast' / day / 'level2.jsonl'
        rec.parent.mkdir(parents=True, exist_ok=True)
        now = datetime.datetime.now().isoformat(timespec='seconds')
        keys = ('full_book', 'imbalance', 'spread', 'spread_trend', 'sell_wall_price_up', 'buy_wall_price_down', 'turnover_vs_spread',
                'wall_above_within_pct', 'wall_below_within_pct', 'spoof_seen', 'tape_side')
        with open(rec, 'a') as f:
            for t, v in rows.items():
                rd = v.get('read') or {}
                if rd.get('book') == 'level2' and rd.get('full_book') not in (None, 'unknown'):
                    f.write(json.dumps({'time': now, 'ticker': t, 'source': 'agent_inputs', 'core': out.parents[3].name,
                                        **{k: rd.get(k) for k in keys}}) + '\n')
    except OSError:
        pass
    return f"{len(rows)} tickers read"


def lessons(main: Path, out: Path, root: Path = None) -> str:
    # personal 12/07: each AI core has its own learning database: CORE_ROOT/var/osa_agent_learning/lessons.jsonl
    # (agent_runner.h share_lessons writes there); before its first own lesson, its own lines of the old shared file
    own = root / 'var' / 'osa_agent_learning' / 'lessons.jsonl' if root else None
    lines = []
    if own is not None and own.exists():
        lines = own.read_text().splitlines()
    else:
        try:
            for line in (main / 'var' / 'osa_agent_learning' / 'lessons.jsonl').read_text().splitlines():
                try:
                    if root is None or json.loads(line).get('core') == root.name:
                        lines.append(line)
                except ValueError:
                    continue
        except OSError:
            pass
    blank = root / 'etc' / 'agent_blank_slate.on' if root else None
    if blank and blank.exists():      # a blank slate (personal 11/27): only the core's own lessons since it started over
        since = datetime.datetime.fromtimestamp(blank.stat().st_mtime).isoformat(timespec='seconds')
        keep = []
        for line in lines:
            try:
                x = json.loads(line)
            except ValueError:
                continue
            if x.get('core') == root.name and str(x.get('time') or '') >= since:
                keep.append(line)
        lines = keep
    out.write_text('\n'.join(lines) + ('\n' if lines else ''))
    return f"{len(lines)} lessons"


def bus_today(main: Path, day: str, out: Path) -> str:
    """Today's event bus lines (ET day), oldest first, each as written."""
    p = main / 'news' / 'bus' / 'events.jsonl'
    n = 0
    with open(out, 'w') as f:
        if p.exists():
            for line in p.read_text(errors='replace').splitlines():
                try:
                    e = json.loads(line)
                    t = datetime.datetime.fromtimestamp(float(e.get('ts') or 0))
                except (ValueError, TypeError, OSError):
                    continue
                if t.date().isoformat() == day:
                    e['time_et'] = t.strftime('%H:%M:%S')
                    f.write(json.dumps(e) + '\n')
                    n += 1
    return f"{n} events"


def macro(main: Path, repo: Path, day: str, out: Path, back: int = 3, ahead: int = 14) -> str:
    """The macro calendar around `day` with any readings (osa_macro.h: $OSA_DATA/etc/macro_calendar.json, else the repo
    copy data/macro/macro_calendar.json; readings $OSA_DATA/db/macro/readings.json)."""
    cal = None
    for c in (os.environ.get('OSA_MACRO_CALENDAR'), main / 'etc' / 'macro_calendar.json', repo / 'data' / 'macro' / 'macro_calendar.json'):
        if c and Path(c).is_file():
            cal = json.loads(Path(c).read_text())
            break
    if cal is None:
        raise FileNotFoundError('no macro_calendar.json')
    readings = {}
    rp = Path(os.environ.get('OSA_MACRO_READINGS') or main / 'db' / 'macro' / 'readings.json')
    if rp.is_file():
        try:
            readings = json.loads(rp.read_text())
        except ValueError:
            readings = {}
    types = cal.get('types', {})
    d0 = datetime.date.fromisoformat(day)
    lo, hi = (d0 - datetime.timedelta(days=back)).isoformat(), (d0 + datetime.timedelta(days=ahead)).isoformat()
    rows = []
    for e in cal.get('events', []):
        dt, ev = e.get('date', ''), e.get('event', '')
        if not (lo <= dt <= hi):
            continue
        r = {'date': dt, 'time_et': e.get('time'), 'event': ev, 'label': types.get(ev, {}).get('label', ev),
             'ref': e.get('ref'), 'when': 'today' if dt == day else ('past' if dt < day else 'upcoming')}
        rd = readings.get(f'{dt} {ev}') or readings.get(f'{dt}|{ev}') or (readings.get(dt, {}) if isinstance(readings.get(dt), dict) else {}).get(ev)
        if isinstance(rd, dict):
            r['reading'] = {k: rd[k] for k in ('consensus', 'prior', 'actual', 'manual_step', 'reaction') if k in rd}
        rows.append(r)
    rows.sort(key=lambda r: (r['date'], r['time_et'] or ''))
    out.write_text(json.dumps({'day': day, 'events': rows,
                               'note': 'information only: what is scheduled and, once out, what it read; no rule'}, indent=1) + '\n')
    return f"{len(rows)} events"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog='agent_inputs')
    ap.add_argument('--root', required=True)
    ap.add_argument('--main', required=True)
    ap.add_argument('--repo', required=True)
    ap.add_argument('--day', default=datetime.date.today().isoformat())
    a = ap.parse_args(argv)
    root, main, repo = Path(a.root), Path(a.main), Path(a.repo)
    d = root / 'agent' / a.day / 'inputs'
    d.mkdir(parents=True, exist_ok=True)
    notes = []

    def step(name, fn):
        try:
            notes.append(f"{name}: {fn()}")
        except Exception as e:        # noqa: BLE001 - best effort: one part never stops the others or the run
            notes.append(f"{name}: left out ({type(e).__name__}: {e})")

    tick = candidates(root, main, a.day)
    (d / 'candidates.json').write_text(json.dumps(tick) + '\n')
    step('similar_today.jsonl (learning database)', lambda: similar(repo, main, tick, a.day, d / 'similar_today.jsonl'))
    step('news_by_ticker.json (news database)', lambda: news(main, tick, d / 'news_by_ticker.json'))
    step('news_all.jsonl (all news, 24 hours)', lambda: news_all(main, d / 'news_all.jsonl'))
    sip_free = (root / 'etc' / 'agent_sip_free.on').exists()
    # agent_sip_free: none of the SIP's own outputs (its forecast cone, bounce prospects, core drivers), only data
    for src, dst in ((main / 'news' / 'hot' / 'hot_list.json', 'news_hot.json'),
                     (main / 'var' / 'market_regime' / 'regime.json', 'market_regime.json')) + (
                    () if sip_free else
                    ((main / 'var' / 'internal' / 'screeners' / 'sip' / 'reports' / 'forecast' / 'sip_forecast_latest.json', 'cone.json'),
                     (main / 'var' / 'osa_bounce' / 'prospects.json', 'bounce_prospects.json'))) + (
                    # the option-chain read of the core's picks, only for a core with etc/options_flow.on
                    ((root / 'var' / 'osa_options' / 'latest.json', 'options.json'),) if (root / 'etc' / 'options_flow.on').exists() else ()):
        step(dst, lambda s=src, t=dst: (shutil.copy2(s, d / t), 'copied')[1])
    def drivers():
        n = 0
        with open(d / 'drivers_today.jsonl', 'w') as f:
            for line in open(main / 'var' / 'osa_core_scoreboard' / 'drivers.jsonl'):
                if f'"day": "{a.day}"' in line:
                    f.write(line)
                    n += 1
        return f"{n} lines"
    if not sip_free:
        step('drivers_today.jsonl', drivers)
    step('feedback.json (your report card)', lambda: feedback(root, main, a.day, d / 'feedback.json'))
    step('agent_lessons.jsonl (own lessons)', lambda: lessons(main, d / 'agent_lessons.jsonl', root))
    step('bus_today.jsonl (event bus)', lambda: bus_today(main, a.day, d / 'bus_today.jsonl'))
    step('macro.json (macro calendar)', lambda: macro(main, repo, a.day, d / 'macro.json'))
    step('level2.json (the Level 2 book)', lambda: level2(repo, tick, d / 'level2.json'))
    (d / 'README.txt').write_text('\n'.join(notes) + '\n')
    print('\n'.join(notes))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
