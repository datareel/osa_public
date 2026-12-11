# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
agent_inputs.py - what an OSA AI agent reads before it decides (the owner 11/25: "heavily use the learning DB, news DB,
and forecast cone", feedback, and agents adding learning).

DEV twin (osa_public) of osa_prod python/osa_agents/agent_inputs.py (osa_prod 1ea5fa2 .. f617461, merges 79eef56 and
6c63a70): the same files and candidates, with DEV's roots. automate/osa_core_agent.sh runs it before every agent run
when DEV's root of the core has etc/agent_inputs.on (off by default; production runs it always).

  python3 agent_inputs.py --root CORE_ROOT --main MAIN_DATA_ROOT --repo OSA_REPO [--data DEV_ROOT] [--day YYYY-MM-DD]

Roots: --root is the core's own root and --main production's main root (both READ ONLY); --data is DEV's root of the
core (default $OSA_DEV_DATA/cores/<name>; python/osa_devdb.py dev_core_root), where the switches are and the inputs are
written. A --data outside $OSA_DEV_DATA is refused.

Writes DEV_ROOT/agent/<day>/inputs/ (cores/agent_runner.py inputs_text reads it after the core's own inputs/):
  candidates.json       DEV's today list (DEV_ROOT/etc/today_list.txt, today_list.py), the core's own today list, the
                        tickers of the core's and production's day trade lists today, and the core's own trade plans
                        (up to 25); with the core's etc/agent_sip_free.on no SIP list, the raw movers instead (45)
  similar_today.jsonl   the learning database: osa_sip.similar --summary for each candidate (DEV's Python twin of
                        production's cpp/bin/osa_similar), plus today's similar-setup reads of production's trader
  news_by_ticker.json   the news database: each candidate's latest items (time, title, summary, sentiment)
  news_all.jsonl        EVERY news item stored in the last 24 hours, every ticker, newest first, one per line
  news_hot.json, market_regime.json, cone.json, bounce_prospects.json, drivers_today.jsonl   copies (no SIP outputs for
                        an agent_sip_free core)
  feedback.json         the core's own report card: its last 10 trade days' plans, fills, outcomes, P&L, AI cost
  agent_lessons.jsonl   the shared lessons and news notes every agent has added (the newest 60)
  options.json          with DEV_ROOT/etc/options_flow.on: each pick's call / put volume, ratio and tag, and OOA's unusual
                        options activity (DEV_ROOT/var/osa_options/latest.json, osa_options/options_flow.py)
  level2.json           not in DEV: production's Level 2 book read needs the broker's live key (left out, noted)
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
import sys
from pathlib import Path

PY = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PY))
import osa_devdb  # noqa: E402  (python/osa_devdb.py: DEV's data root)

LISTS = ('sip_daytrade_top10.csv', 'sip_daytrade_top10_pre.csv', 'sip_daytrade_top10_regular.csv',
         'sip_daytrade_top10_post.csv')
SWITCH = 'agent_inputs.on'      # DEV_ROOT/etc/<switch>: DEV only (production runs it before every agent run)

ROWS = {}                   # ticker -> its list row (the similar-setup features)


def movers(main: Path, n: int = 40) -> list:
    """The market's top n movers of the newest gainers scan (raw market data, no SIP judgment), in ticker order."""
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
    return sorted({t for _, t in rows[:n] if t})


def candidates(root: Path, main: Path, day: str, limit: int = 25, data: Path = None) -> list:
    out = []
    # the owner 11/30/2026: an AI core with etc/agent_sip_free.on learns on its own: its candidates are the raw movers
    # pool and its own picks, never the SIP's lists (the core's or production's)
    sip_free = (root / 'etc' / 'agent_sip_free.on').exists()
    # the today lists first (today_list.py; DEV's, then the core's own): the stocks its owner wants looked at
    for base in ((data,) if data else ()) + (root,):
        try:
            for line in (base / 'etc' / 'today_list.txt').read_text().splitlines():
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
    if sip_free:
        for t in movers(main):
            if t not in out:
                out.append(t)
        return out[:limit + 20]
    return out[:limit]


def similar(repo: Path, main: Path, tickers: list, day: str, out: Path, runner=None) -> str:
    """DEV: the Python twin (python -m osa_sip.similar, read only) on production's learning database."""
    lines = []

    def num(row, k, mul=1.0):
        try:
            return str(round(float(row.get(k)) * mul, 4))
        except (TypeError, ValueError):
            return None
    env = dict(os.environ, OSA_DATA=str(main), OSAdata=str(main), PYTHONPATH=str(repo / 'python' / 'osa_sip'))
    for t in tickers:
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
            continue
        argv = [sys.executable, '-m', 'osa_sip.similar', '--summary', '-k', '8'] + flags
        try:
            r = (runner or subprocess.run)(argv, capture_output=True, text=True, timeout=20, env=env)
            text = (r.stdout or '').strip()
            if text:
                lines.append(json.dumps({'ticker': t, 'similar': text[:1500]}))
        except (OSError, subprocess.TimeoutExpired):
            continue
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
        p = main / 'news' / 'by_symbol' / f'{t}.json'
        try:
            items = json.load(open(p)).get('items') or []
        except (OSError, ValueError):
            continue
        items = sorted(items, key=lambda i: str(i.get('time') or ''), reverse=True)[:5]
        res[t] = [{k: (str(i.get(k))[:400] if k == 'summary' else i.get(k))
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
    newest plan that named the ticker wins; the owner 11/27: try many methods and compare them)."""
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
        for line in open(led_dir / f'{d}.jsonl'):
            try:
                r = json.loads(line)
            except ValueError:
                continue
            e = r.get('event')
            if e == 'placed' and (r.get('intent') or {}).get('purpose') == 'entry':
                totals['entries_placed'] += 1
                buys.setdefault(r['intent']['ticker'], {'qty': 0, 'cost': 0.0, 'placed': r['time'][11:16]})
            if e == 'status' and r.get('status') == 'FILLED':
                t, cid = r.get('ticker'), str(r.get('client_order_id') or '')
                q, px = float(r.get('filled_qty') or 0), float(r.get('filled_price') or 0)
                if t in buys and re.search(r'b\d$', cid):          # an entry buy chunk (b1..b4); exits are x.. / fl / ..bs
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
                pnl = s['proceeds'] - avg * min(s['qty'], b['qty'])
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
            cost += sum(float(json.loads(x).get('cost_usd') or 0) for x in open(f))
        except (OSError, ValueError):
            pass
    totals['realized'] = round(totals['realized'], 2)
    for bm in by_method.values():
        bm['win_rate'] = round(bm['wins'] / bm['trades'], 2) if bm['trades'] else None
    out.write_text(json.dumps({'days': days, 'totals': totals, 'by_method': by_method, 'ai_cost_total': round(cost, 2),
                               'net_after_ai_cost': round(totals['realized'] - cost, 2), 'trades': trades[-40:],
                               'note': 'your own results: repeat what won, drop what lost'}, indent=1) + '\n')
    return f"{len(trades)} trades over {len(days)} days"


def lessons(main: Path, out: Path, root: Path = None) -> str:
    p = main / 'var' / 'osa_agent_learning' / 'lessons.jsonl'
    try:
        lines = p.read_text().splitlines()
    except OSError:
        lines = []
    blank = root / 'etc' / 'agent_blank_slate.on' if root else None
    if blank and blank.exists():      # a blank slate (the owner 11/27): only the core's own lessons since it started over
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
    lines = lines[-60:]
    out.write_text('\n'.join(lines) + ('\n' if lines else ''))
    return f"{len(lines)} lessons"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog='agent_inputs')
    ap.add_argument('--root', required=True, help="the core's own root (read only)")
    ap.add_argument('--main', required=True, help="production's main data root (read only)")
    ap.add_argument('--repo', required=True)
    ap.add_argument('--data', default='', help="DEV's root of the core (default $OSA_DEV_DATA/cores/<name>)")
    ap.add_argument('--day', default=datetime.date.today().isoformat())
    a = ap.parse_args(argv)
    try:                                            # YYYY-MM-DD only: it is joined into a path (follow-up review W1)
        if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', a.day):
            raise ValueError(a.day)
        datetime.date.fromisoformat(a.day)
    except ValueError:
        print(f"agent_inputs: refused: --day {a.day!r} is not a date (YYYY-MM-DD)")
        return 64
    root, main, repo = Path(a.root), Path(a.main), Path(a.repo)
    data = Path(a.data) if a.data else osa_devdb.dev_core_root(root, main)
    try:
        osa_devdb.check_dev_write(data)
    except osa_devdb.DevWriteRefused as e:
        print(f"agent_inputs: refused: {e}")
        return 64
    if not (data / 'etc' / SWITCH).exists():
        print(f"agent_inputs: off (no {data}/etc/{SWITCH})")
        return 0
    d = data / 'agent' / a.day / 'inputs'
    try:
        osa_devdb.check_dev_write(d)                # the final folder too, not only the core's root
    except osa_devdb.DevWriteRefused as e:
        print(f"agent_inputs: refused: {e}")
        return 64
    d.mkdir(parents=True, exist_ok=True)
    notes = []

    def step(name, fn):
        try:
            notes.append(f"{name}: {fn()}")
        except Exception as e:        # noqa: BLE001 - best effort: one part never stops the others or the run
            notes.append(f"{name}: left out ({type(e).__name__}: {e})")

    tick = candidates(root, main, a.day, data=data)
    (d / 'candidates.json').write_text(json.dumps(tick) + '\n')
    step('similar_today.jsonl (learning database)', lambda: similar(repo, main, tick, a.day, d / 'similar_today.jsonl'))
    step('news_by_ticker.json (news database)', lambda: news(main, tick, d / 'news_by_ticker.json'))
    step('news_all.jsonl (all news, 24 hours)', lambda: news_all(main, d / 'news_all.jsonl'))
    sip_free = (root / 'etc' / 'agent_sip_free.on').exists()
    # the forecast cone: production's internal reports first, then the older public reports path
    cone = main / 'var' / 'internal' / 'screeners' / 'sip' / 'reports' / 'forecast' / 'sip_forecast_latest.json'
    if not cone.exists():
        cone = main / 'screeners' / 'sip' / 'reports' / 'forecast' / 'sip_forecast_latest.json'
    # agent_sip_free: none of the SIP's own outputs (its forecast cone, bounce prospects, core drivers), only data
    for src, dst in ((main / 'news' / 'hot' / 'hot_list.json', 'news_hot.json'),
                     (main / 'var' / 'market_regime' / 'regime.json', 'market_regime.json')) + (
                    () if sip_free else
                    ((cone, 'cone.json'),
                     (main / 'var' / 'osa_bounce' / 'prospects.json', 'bounce_prospects.json'))) + (
                    # the option-chain read of the core's picks (DEV's), only with DEV_ROOT/etc/options_flow.on
                    ((data / 'var' / 'osa_options' / 'latest.json', 'options.json'),) if (data / 'etc' / 'options_flow.on').exists() else ()):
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
    step('agent_lessons.jsonl (shared lessons)', lambda: lessons(main, d / 'agent_lessons.jsonl', root))
    notes.append('level2.json (the Level 2 book): left out (DEV: no broker book read)')
    (d / 'README.txt').write_text('\n'.join(notes) + '\n')
    print('\n'.join(notes))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
