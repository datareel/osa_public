# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Parity of the C++ data fetchers (cpp/bin/osa_fetch) with the Python ones (docs/automation/osa_sip_run_cpp.md,
item 3): the same request through both, compared bar by bar.

    python3 -m osa_sip.fetch_parity bars [--symbols A,B | --last-run] [--periods 1y:1d,5d:5m+]
    python3 -m osa_sip.fetch_parity screens [--phase pre|regular|post] [--max-age HOURS]
    python3 -m osa_sip.fetch_parity news [--symbols A,B | --all] [--news-days N] [--hot-max-age MIN]

news: the news database's part of a run (no request): each symbol's inputs.json news fields (news_source.as_yahoo of
osa_news.reader.news_for, catalysts.get_catalysts news, engine.news_inputs, run_inputs.news_fields; US Eastern and
naive), whether the news manager covers it (reader.Coverage), and the hot list (osa_news.hot.read_hot) against
osa_fetch news, at one held now. A symbol whose last headline or rating depends on how pandas orders equal times is
'tie_order'.

screens: universe.build_universe + pipeline.session_gainers against osa_fetch screens, the universe and gainers CSV
byte for byte (both read the same day's Finviz table files: --max-age, default 48 h, so neither downloads them; the
movers, gainers, after-hours and Alpaca passes are fetched by each); rows equal in another order where the change
ties are 'tie_order' (pandas' quicksort).

'5m+' = with the extended hours (prepost). Keys from the environment (source automate/osa_keys.sh first: the secrets database).
Exit 0 when every symbol's bars are equal.
"""

from __future__ import annotations

import argparse
import datetime
import json
import subprocess
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
from . import prod_bin  # noqa: E402
BINARY = prod_bin.prod_bin('osa_fetch')          # osa_prod's build
if str(REPO / 'python') not in sys.path:
    sys.path.append(str(REPO / 'python'))


def cpp_bars(symbols, period, interval, prepost, now, binary=BINARY) -> tuple[dict, dict]:
    r = subprocess.run([str(binary), 'bars', '--period', period, '--interval', interval, '--symbols', ','.join(symbols),
                        '--now', str(now)] + (['--prepost'] if prepost else []), capture_output=True, text=True, timeout=600)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.strip()[:300])
    lines = [json.loads(x) for x in r.stdout.splitlines() if x.strip()]
    out = {}
    for line in lines[:-1]:
        out.setdefault(line['s'], []).append(line)
    return out, lines[-1]


def python_bars(symbols, period, interval, prepost, now) -> dict:
    from get_market_data.alpaca.provider import AlpacaFirstProvider
    from get_market_data.yfinance.provider import YahooProvider
    prov = AlpacaFirstProvider(YahooProvider(), now=lambda: datetime.datetime.fromtimestamp(now, datetime.timezone.utc))
    tf, build, start = prov._plan(period, interval)
    rows = prov._alpaca(list(symbols), tf, start)
    frames = {s: prov._frame(r, interval, prepost, build) for s, r in rows.items()}
    return {s: f for s, f in frames.items() if not f.empty}


def compare_bars(py: dict, cpp: dict, interval: str) -> list:
    bad = []
    for s in sorted(set(py) | set(cpp)):
        f, c = py.get(s), cpp.get(s, [])
        if f is None:
            bad.append({'symbol': s, 'why': 'C++ only'})
            continue
        if len(f) != len(c):
            bad.append({'symbol': s, 'why': 'bar count', 'python': len(f), 'cpp': len(c)})
            continue
        for (ix, row), line in zip(f.iterrows(), c):
            key = ix.strftime('%Y-%m-%d') if interval == '1d' else int(ix.timestamp())
            if key != (line['d'] if interval == '1d' else line['ts']) or \
                    (row.Open, row.High, row.Low, row.Close, float(row.Volume)) != \
                    (line['o'], line['h'], line['l'], line['c'], line['v']):
                bad.append({'symbol': s, 'why': 'bar', 'at': str(ix)})
                break
    return bad


def screens(phase: str, max_age: float, binary=BINARY) -> list:
    import dataclasses
    import os
    import tempfile
    if str(REPO / 'python' / 'osa_news') not in sys.path:
        sys.path.insert(0, str(REPO / 'python' / 'osa_news'))
    from . import alpaca_gainers, pipeline, snapshot, universe
    from .config import Paths, Settings, default_data_dir
    from .var_paths import sip_cache
    real = Paths(default_data_dir())
    snap = snapshot.load(snapshot.ready(real)[-1])
    known = {f.name for f in dataclasses.fields(Settings)}
    st = Settings(**{k: v for k, v in snap['settings'].items() if k in known})
    st.finviz_auth = os.environ.get('FINVIZ_AUTH_TOKEN', '')
    st.finviz_max_age, st.bar_cache = max_age, False
    tmp = Path(tempfile.mkdtemp(prefix='fetch_parity_'))

    class _P(Paths):
        @property
        def market_data(self):
            return real.market_data
    paths = _P(tmp)
    alpaca_gainers.write_snapshot = lambda *a, **k: None       # the cockpit's files: not written by a check
    alpaca_gainers.write_losers = lambda *a, **k: None
    import datetime as _dt
    now = _dt.datetime.now()
    t = time.time()
    uni = universe.build_universe(st, paths, now=now)
    gain = pipeline.session_gainers(st, paths, now, phase)
    tp = time.time() - t
    d = dataclasses.asdict(st)
    d.pop('finviz_auth', None)
    (tmp / 'settings.json').write_text(json.dumps(d, default=str))
    t = time.time()
    r = subprocess.run([str(binary), 'screens', '--phase', phase, '--settings', str(tmp / 'settings.json'),
                        '--market-dir', str(real.market_data), '--asset-cache', str(sip_cache(paths.root) / 'alpaca_assets.json'),
                        '--out', str(tmp / 'cpp'), '--now', str(int(now.timestamp()))], capture_output=True, text=True, timeout=900)
    tc = time.time() - t
    out = []
    for name, frame in (('universe', uni), ('gainers', gain)):
        py = frame.to_csv(index=False)
        cp = (tmp / 'cpp' / f'{name}.csv').read_text() if r.returncode == 0 else ''
        res = {'what': name, 'rows': len(frame), 'python_sec': round(tp, 1), 'cpp_sec': round(tc, 1), 'match': py == cp}
        if py != cp and sorted(py.splitlines()) == sorted(cp.splitlines()):
            res.update(match=True, tie_order=True)
        out.append(res)
    import shutil
    shutil.rmtree(tmp, ignore_errors=True)
    return out


def python_news(symbols, data: str, news_days: int, now_ns: int, naive: bool) -> dict:
    from unittest import mock
    import pandas as pd
    from . import engine, run_inputs
    from .catalysts import empty_catalysts, get_catalysts
    from .news_source import as_yahoo, context_count, mark
    from osa_news.reader import Coverage, news_for

    class T:
        def __init__(self, items):
            self.news = items
    fixed = pd.Timestamp(now_ns, tz='UTC')
    tz = None if naive else 'America/New_York'
    out = {}
    cov = Coverage(data)
    with mock.patch.object(pd.Timestamp, 'now', staticmethod(lambda tz=None: fixed if tz is None else fixed.tz_convert(tz))):
        for s in symbols:
            items = []
            try:
                items = mark(s, as_yahoo(news_for(s, days=7, data=data)))     # NewsStackProvider.news: subjects
                news, _ = get_catalysts(T(items), tz, news_days, 0, analyst=False, calendar=False)
            except Exception:       # noqa: BLE001
                news = empty_catalysts()
            f = engine.news_inputs(news)
            f.update(run_inputs.news_fields(news))
            f['news_context_count'] = context_count(items)
            f['covered'] = cov.covered(s)
            out[s] = f
    return out


def news(symbols, data: str, news_days: int, hot_age: float, binary=BINARY, now_ns: int | None = None) -> dict:
    import time as _t
    now_ns = now_ns or _t.time_ns()
    res = {'symbols': len(symbols), 'match': 0, 'tie_order': 0, 'differ': [], 'hot': None}
    for naive in (False, True):
        t = _t.time()
        py = python_news(symbols, data, news_days, now_ns, naive)
        tp = _t.time() - t
        cmd = [str(binary), 'news', '--data', data, '--symbols', ','.join(symbols), '--news-days', str(news_days),
               '--now-ns', str(now_ns), '--hot-max-age', str(hot_age)] + (['--naive'] if naive else [])
        t = _t.time()
        cpp = json.loads(subprocess.run(cmd, capture_output=True, text=True, check=True).stdout)
        tc = _t.time() - t
        res[f"{'naive' if naive else 'et'}_sec"] = {'python': round(tp, 2), 'cpp': round(tc, 2)}
        for s in symbols:
            a, b = py[s], dict(cpp['symbols'].get(s) or {})
            tie = b.pop('tie', False)
            if naive and not a.get('news_naive') and a.get('news_newest_ns') is None:
                pass
            bad = {k: (a.get(k), b.get(k)) for k in set(a) | set(b) if a.get(k) != b.get(k)}
            if not bad:
                res['match'] += 1
            elif tie and set(bad) <= {'latest_news', 'news_rating'}:
                res['tie_order'] += 1
                res.setdefault('ties', []).append((s, naive, bad))
            else:
                res['differ'].append({'symbol': s, 'naive': naive, 'fields': {k: [str(x)[:80] for x in v] for k, v in bad.items()}})
        if not naive:
            from osa_news.hot import read_hot
            ph = read_hot(data, max_age_min=hot_age) if hot_age >= 0 else []
            res['hot'] = {'python': len(ph), 'cpp': len(cpp['hot']), 'match': json.loads(json.dumps(ph)) == cpp['hot']}
    res['ok'] = not res['differ'] and (res['hot'] or {}).get('match', True)
    return res


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description='C++ fetcher parity (docs/automation/osa_sip_run_cpp.md)')
    ap.add_argument('what', choices=['bars', 'screens', 'news'])
    ap.add_argument('--all', action='store_true', help='news: every symbol in the database')
    ap.add_argument('--news-days', type=int, default=3)
    ap.add_argument('--hot-max-age', type=float, default=240)
    ap.add_argument('--phase', default='regular')
    ap.add_argument('--max-age', type=float, default=48.0)
    ap.add_argument('--symbols', default='')
    ap.add_argument('--last-run', action='store_true', help="the latest production run's symbols")
    ap.add_argument('--periods', default='1y:1d,5d:5m+')
    args = ap.parse_args(argv)
    import logging
    logging.disable(logging.WARNING)
    if args.what == 'screens':
        res = screens(args.phase, args.max_age)
        for r in res:
            print(json.dumps(r))
        return 0 if all(r['match'] for r in res) else 1
    symbols = [s for s in args.symbols.split(',') if s]
    if args.what == 'news':
        import os
        sys.path.insert(0, str(REPO / 'python' / 'osa_news'))
        from osa_news import paths as npaths
        data = os.environ.get('OSA_CORE_MAIN_DATA') or os.environ.get('OSA_DATA') or str(Path.home() / 'osa_data')
        if args.all or not symbols:
            symbols = sorted(p.stem for p in Path(npaths.by_symbol_root(data)).glob('*.json'))
        res = news(symbols, data, args.news_days, args.hot_max_age)
        res['differ'] = res['differ'][:12]
        print(json.dumps(res, indent=1))
        return 0 if res['ok'] else 1
    if args.last_run or not symbols:
        from . import snapshot
        from .config import Paths, default_data_dir
        symbols = snapshot.load(snapshot.ready(Paths(default_data_dir()))[-1])['symbols']
    now = int(time.time())
    ok = True
    for spec in args.periods.split(','):
        period, interval = spec.split(':')
        prepost = interval.endswith('+')
        interval = interval.rstrip('+')
        t = time.time()
        py = python_bars(symbols, period, interval, prepost, now)
        tp = time.time() - t
        t = time.time()
        cpp, tail = cpp_bars(symbols, period, interval, prepost, now)
        tc = time.time() - t
        bad = compare_bars(py, cpp, interval)
        ok &= not bad
        print(json.dumps({'period': period, 'interval': interval, 'prepost': prepost, 'symbols': len(symbols),
                          'python_symbols': len(py), 'cpp_symbols': len(cpp), 'bars': sum(len(f) for f in py.values()),
                          'python_sec': round(tp, 2), 'cpp_sec': round(tc, 2), 'cpp_missing': tail.get('missing'),
                          'cpp_error': tail.get('error'), 'diffs': bad[:5], 'match': not bad}))
    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(main())
