# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Parity of whole trader passes in C++ (cpp/osa_trader/trader.h and its trader_*.inc fragments; cpp/bin/osa_trader_rules
'trader.run') with the Python trader (osa_sip/broker/trader.py), which stays the development version and the
reference: python3 -m unittest tests.test_trader_cycle_cpp (from python/osa_sip).

Each trial takes a real archived day list (screeners/sip/reports/archive/history, read only), synthetic 5 minute bars
for its tickers and SPY, the production paper settings (read only) with the parts not ported yet switched off (see
OFF), and runs the same passes (cycles every 5 minutes, fast passes between them, the scheduled flatten) on two copies
of one scratch data root: the Python Trader on one, the C++ Trader on the other, each with a dry run broker on the
same state file. The pass summaries, the alerts and every file the passes wrote (the day ledger byte for byte, the
broker state, the order-rate counter, carry files, shadow files) must be the same. No network: the bar and news
sources raise.
"""

from __future__ import annotations

import contextlib
import dataclasses
import datetime
import json
import math
import os
import random
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd

HERE = Path(__file__).resolve().parent
# the C++ twin and its generators are osa_prod's (OSA_PROD_REPO, default ~/git/osa_prod); the generators read this checkout
PROD_TRADER = Path(os.environ.get('OSA_PROD_REPO', Path.home() / 'git' / 'osa_prod')) / 'cpp' / 'osa_trader'
os.environ.setdefault('OSA_PUBLIC_REPO', str(HERE.parents[2]))
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE.parent.parent))
sys.path.insert(0, str(HERE.parents[1] / 'osa_news'))

from osa_sip import htf_context, mtf_matrix  # noqa: E402
from osa_sip import tox_flags  # noqa: E402
from osa_sip.broker import settings as S, trader as T  # noqa: E402
from osa_sip.broker.base import DryRunBroker  # noqa: E402
from tests.test_trader_plan_rules_cpp import BIN, jsonable  # noqa: E402

ET = ZoneInfo('America/New_York')
REAL = Path(os.environ.get('OSA_CYCLE_REAL_DATA', Path.home() / 'osa_data'))
TRIALS = int(os.environ.get('OSA_CYCLE_TRIALS', '12'))
# the production settings the C++ trader has no port for yet: off in the parity run (each one is turned back on when
# its module is ported: patterns.signal, bots, news_slots bars, similar setups)
OFF = {'similar_setups': 'off'}
# OSA_CYCLE_EXTRA: a JSON object of settings laid over the production ones in both traders (a new rule's own parity run)
OFF.update(json.loads(os.environ.get('OSA_CYCLE_EXTRA') or '{}'))


class NoNetwork(ConnectionError):
    pass


def no_network(*a, **k):
    raise ConnectionError('no network in the parity run')


def plans() -> list[Path]:
    hist = REAL / 'screeners' / 'sip' / 'reports' / 'archive' / 'history'
    return sorted(hist.glob('sip_daytrade_top10_2026*.csv')) if hist.is_dir() else []


def bars_for(r: random.Random, day: datetime.date, ref: float, levels: dict | None = None, start: datetime.datetime | None = None,
             n_prior: int = 3) -> list:
    """[[iso ET, o, h, l, c, v]] 5 minute bars 04:00-19:55 for the prior weekdays and the day. With levels (Buy_Start,
    Stop_Exit, Sell_Target_1): from `start` on the day's price walks to the buy, then runs to the targets or falls
    through the stop, so the passes see fills, exits and stop-outs."""
    days, d = [], day
    while len(days) < n_prior:
        d -= datetime.timedelta(days=1)
        if d.weekday() < 5:
            days.append(d)
    rows = []
    for dd in sorted(days) + [day]:
        price = ref * (1 + r.gauss(0, 0.05))
        t = datetime.datetime(dd.year, dd.month, dd.day, 4, 0, tzinfo=ET)
        end = datetime.datetime(dd.year, dd.month, dd.day, 20, 0, tzinfo=ET)
        drift = r.choice([-0.0006, 0, 0.0004, 0.001])
        buy, stop, t1 = (levels or {}).get('buy'), (levels or {}).get('stop'), (levels or {}).get('t1')
        plan_day = dd == day and buy and stop and t1 and buy > stop
        goal, phase = None, 0
        while t < end:
            if plan_day and start is not None and t.replace(tzinfo=None) >= start - datetime.timedelta(minutes=10):
                if phase == 0:
                    goal = buy * (1 + r.uniform(-0.025, -0.003))
                    phase = 1
                if phase == 1 and price <= goal * 1.004:
                    goal = r.choice([t1 * 1.01, stop * 0.98, buy * 1.002])
                    phase = 2
                drift = max(-0.03, min(0.03, (goal / price - 1) / 3))
            o = price
            c = max(0.05, price * (1 + drift + r.gauss(0, 0.006 if plan_day else 0.012)))
            h = max(o, c) * (1 + abs(r.gauss(0, 0.003)))
            lo = min(o, c) * (1 - abs(r.gauss(0, 0.003)))
            regular = 9 * 60 + 30 <= t.hour * 60 + t.minute < 16 * 60
            v = r.randint(2000, 90000) if regular else r.randint(0, 6000)
            rows.append([t.isoformat(), round(o, 4), round(h, 4), round(lo, 4), round(c, 4), v])
            price = c
            t += datetime.timedelta(minutes=5)
    return rows


def frame(rows: list, now: datetime.datetime):
    keep = [x for x in rows if datetime.datetime.fromisoformat(x[0]).replace(tzinfo=None) + datetime.timedelta(minutes=5) <= now]
    if not keep:
        return None
    idx = pd.to_datetime([x[0] for x in keep], utc=True).tz_convert('America/New_York')   # one zone across DST
    return pd.DataFrame({'Open': [x[1] for x in keep], 'High': [x[2] for x in keep], 'Low': [x[3] for x in keep],
                         'Close': [x[4] for x in keep], 'Volume': [float(x[5]) for x in keep]}, index=idx)


def _no_ms(line: bytes) -> bytes:
    """A ledger line with the grid's 'ms' (its own computing time, never the same twice) taken out."""
    try:
        r = json.loads(line)
    except ValueError:
        return line
    if isinstance(r, dict) and isinstance(r.get('mtf'), dict) and 'ms' in r['mtf']:
        r['mtf'] = {k: v for k, v in r['mtf'].items() if k != 'ms'}
        return json.dumps(r).encode()
    return line


def files_of(root: Path) -> dict:
    """{path: bytes}; a .jsonl file line by line with the timing-only 'ms' of the grid masked (the rest byte for byte)."""
    out = {}
    for p in sorted(root.rglob('*')):
        if not p.is_file():
            continue
        data = p.read_bytes()
        if p.suffix == '.jsonl':
            data = b'\n'.join(_no_ms(x) for x in data.split(b'\n'))
        out[str(p.relative_to(root))] = data
    return out


def scenario(seed: int, plan_files: list):
    r = random.Random(seed)
    src = r.choice(plan_files)
    stamp = src.stem.rsplit('_', 2)[-2:]
    day = datetime.datetime.strptime(stamp[0], '%Y%m%d').date()
    t0 = datetime.datetime.strptime(stamp[0] + stamp[1], '%Y%m%d%H%M%S')
    start = t0 + datetime.timedelta(minutes=r.choice([1, 3, 6]))
    passes, t = [], start
    for _ in range(r.randint(4, 24)):
        passes.append({'kind': 'cycle', 'now': t.replace(second=2).isoformat()})
        for k in range(r.randint(0, 2)):
            passes.append({'kind': 'fast', 'now': (t + datetime.timedelta(seconds=30 * (k + 1) + 2)).isoformat()})
        t += datetime.timedelta(minutes=5)
    if r.random() < 0.3:
        passes.append({'kind': 'scheduled_flatten', 'now': t.replace(second=5).isoformat()})
    passes.append({'kind': 'status', 'now': (t + datetime.timedelta(seconds=10)).isoformat()})
    return dict(src=src, day=day, passes=passes, cash=r.choice([5000.0, 25000.0, 100000.0]), seed=seed)


class CycleParity(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        if not os.access(BIN, os.X_OK):
            raise AssertionError(f"{BIN} is not built: cmake --build cpp/build --target osa_trader_rules")

    def test_cycles(self):
        plan_files = plans()
        if not plan_files:
            self.skipTest('no archived day lists on this node')
        real_settings = S.TradeSettings.load_for_mode(S.TradePaths(REAL), 'paper')
        bad, n_pass = [], 0
        saved = {k: os.environ.get(k) for k in ('OSA_DATA', 'OSAdata', 'OSAvar', 'OSA_CORE', 'OSA_CORE_MAIN_DATA', 'OSA_SIP_ENGINE_CORE')}
        patches = [(mtf_matrix, '_bars_many', lambda timeout: no_network)]
        try:
            import osa_news.bars as B
            patches += [(B, 'alpaca_bars_many', no_network), (B, 'alpaca_bars', no_network)]
        except Exception:               # noqa: BLE001
            pass
        old = [(m, k, getattr(m, k)) for m, k, _ in patches]
        for m, k, v in patches:
            setattr(m, k, v)
        try:
            keep = os.environ.get('OSA_CYCLE_KEEP')
            only = os.environ.get('OSA_CYCLE_ONLY')
            with (contextlib.nullcontext(keep) if keep else tempfile.TemporaryDirectory()) as tmp:
                for i in range(TRIALS):
                    if only is not None and str(i) != only:
                        continue
                    sc = scenario(i, plan_files)
                    r = random.Random(1000 + i)
                    a, b = Path(tmp) / f"{i}_py", Path(tmp) / f"{i}_cpp"
                    plan = a / 'screeners' / 'sip' / 'reports' / 'sip_daytrade_top10.csv'
                    plan.parent.mkdir(parents=True)
                    shutil.copy(sc['src'], plan)
                    df = pd.read_csv(plan)
                    bars = {}
                    for _, row in df.iterrows():
                        ref = float(row.get('Reference_Price') or row.get('Close') or 5.0)
                        if not math.isfinite(ref) or ref <= 0:
                            ref = 5.0
                        lv = {'buy': row.get('Buy_Start'), 'stop': row.get('Stop_Exit'), 't1': row.get('Sell_Target_1')}
                        lv = {k: (float(v) if v is not None and v == v else None) for k, v in lv.items()}
                        start = datetime.datetime.fromisoformat(sc['passes'][0]['now'])
                        bars[str(row['Ticker'])] = bars_for(r, sc['day'], ref, lv, start)
                    bars['SPY'] = bars_for(r, sc['day'], 600.0)
                    self.write_cache_and_map(a, sc['day'], bars, r)
                    (a / 'trading' / 'webull' / 'paper').mkdir(parents=True)
                    (a / 'patterns').mkdir()
                    for name in ('edge_patterns.json', 'edges.json'):        # the real pattern verdicts (read only copies)
                        if (REAL / 'patterns' / name).exists():
                            shutil.copy(REAL / 'patterns' / name, a / 'patterns' / name)
                    subprocess.run([sys.executable, str(PROD_TRADER / 'gen_patterns_catalog.py'), '--refs', str(a)],
                                   check=True, capture_output=True)
                    shutil.copytree(a, b)
                    st = dataclasses.replace(real_settings, **OFF)
                    want = self.run_python(a, plan, st, sc, bars)
                    got = self.run_cpp(b, b / plan.relative_to(a), st, sc, bars)
                    n_pass += len(sc['passes'])
                    fa, fb = files_of(a), files_of(b)
                    sums_w = [w['summary'] for w in want]
                    sums_g = [g['summary'] for g in got]
                    diff = sorted(k for k in set(fa) | set(fb) if fa.get(k) != fb.get(k))
                    if sums_w != sums_g or diff or [w['alerts'] for w in want] != [g['alerts'] for g in got]:
                        bad.append({'trial': i, 'src': sc['src'].name, 'summaries': [(w, g) for w, g in zip(sums_w, sums_g) if w != g][:3],
                                    'files': diff[:6], 'ledger_diff': self.ledger_diff(a, b, diff)})
        finally:
            for m, k, v in old:
                setattr(m, k, v)
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
        print(f"\ntrader cycle parity: {TRIALS} days, {n_pass} passes, {len(bad)} days with differences", file=sys.stderr)
        self.assertEqual(len(bad), 0, json.dumps(bad[:2], default=str)[:6000])

    @staticmethod
    def write_cache_and_map(root: Path, day: datetime.date, bars: dict, r: random.Random) -> None:
        """The day's 1 minute bar cache (5 minute bars split in five, Alpaca rows in UTC) and a bot toolkit level map
        with levels near each ticker's prices, so the bar cache paths and the bot shadow book run as in production."""
        folder = root / 'var' / 'osa_sip' / 'cache' / 'bars1m' / day.isoformat()
        folder.mkdir(parents=True, exist_ok=True)
        tickers = {}
        for t, rows in bars.items():
            out = []
            for x in rows:
                t0 = datetime.datetime.fromisoformat(x[0])
                if t0.date() != day:
                    continue
                o, h, lo, c, v = x[1], x[2], x[3], x[4], x[5]
                for k in range(5):
                    a1 = o + (c - o) * k / 5
                    a2 = o + (c - o) * (k + 1) / 5
                    hh = max(a1, a2) if k not in (1, 3) else max(a1, a2, h if k == 1 else max(a1, a2))
                    ll = min(a1, a2) if k != 2 else min(a1, a2, lo)
                    tt = (t0 + datetime.timedelta(minutes=k)).astimezone(datetime.timezone.utc)
                    out.append({'t': tt.strftime('%Y-%m-%dT%H:%M:%SZ'), 'o': round(a1, 4), 'h': round(hh, 4), 'l': round(ll, 4),
                                'c': round(a2, 4), 'v': v // 5, 'vw': round((hh + ll + a2) / 3, 4)})
            (folder / f"{t}.json").write_text(json.dumps(out))
            if t != 'SPY' and out:
                mid = out[len(out) // 2]['c']
                tickers[t] = {'atr5': round(mid * 0.004, 4), 'atr_d': round(mid * 0.03, 4), 'pdc': round(mid * 0.98, 2),
                              'levels': [{'type': r.choice(['pdh', 'pdl', 'pdc', 'round', 'call_oi', 'put_oi']),
                                          'price': round(mid * (1 - r.uniform(0.002, 0.03)), 2)} for _ in range(r.randint(1, 4))]}
        m = {'day': day.isoformat(), 'tickers': tickers, 'inverse': [], 'sweeps': {}, 'spy': {'pdc': 598.0}, 'version': 1}
        (root / 'var' / 'osa_sip_run_cpp').mkdir(parents=True, exist_ok=True)
        (root / 'var' / 'osa_sip_run_cpp' / 'level_map.json').write_text(json.dumps(m))

    @staticmethod
    def ledger_diff(a: Path, b: Path, diff: list) -> list:
        out = []
        for k in diff:
            if not k.endswith('.jsonl'):
                continue
            la = (a / k).read_text().splitlines() if (a / k).exists() else []
            lb = (b / k).read_text().splitlines() if (b / k).exists() else []
            for n, (x, y) in enumerate(zip(la + [''] * (len(lb) - len(la)), lb + [''] * (len(la) - len(lb)))):
                if x != y:
                    try:
                        paths = []

                        def walk(u, v, path=''):
                            if isinstance(u, dict) and isinstance(v, dict):
                                if list(u) != list(v):
                                    paths.append((path + '.<keys>', list(u), list(v)))
                                for kk in u:
                                    if kk in v:
                                        walk(u[kk], v[kk], f"{path}.{kk}")
                            elif isinstance(u, list) and isinstance(v, list) and len(u) == len(v):
                                for ii, (p1, p2) in enumerate(zip(u, v)):
                                    walk(p1, p2, f"{path}[{ii}]")
                            elif json.dumps(u) != json.dumps(v) and not path.endswith('.mtf.ms'):
                                paths.append((path, u, v))
                        walk(json.loads(x), json.loads(y))
                        out.append({'file': k, 'line': n, 'event': json.loads(x).get('event'), 'diffs': paths[:6]})
                    except Exception:   # noqa: BLE001
                        out.append({'file': k, 'line': n, 'py': x[:700], 'cpp': y[:700]})
                    break
        return out

    def env_for(self, root: Path) -> dict:
        env = dict(os.environ)
        env.update({'OSA_DATA': str(root), 'OSAdata': str(root), 'OSAvar': str(root / 'var'), 'OSA_CORE': 'main'})
        env.pop('OSA_PATTERNS_DIR', None)
        env.pop('OSA_CORE_MAIN_DATA', None)
        env.pop('OSA_SIP_ENGINE_CORE', None)
        return env

    def run_python(self, root: Path, plan: Path, st, sc, bars) -> list:
        os.environ.update({'OSA_DATA': str(root), 'OSAdata': str(root), 'OSAvar': str(root / 'var'), 'OSA_CORE': 'main'})
        os.environ.pop('OSA_CORE_MAIN_DATA', None)
        os.environ.pop('OSA_PATTERNS_DIR', None)
        os.environ.pop('OSA_SIP_ENGINE_CORE', None)
        from osa_sip import etf_policy
        from osa_sip.broker import explosive
        etf_policy._TRADER_CACHE.clear()
        explosive._ETF_CACHE.clear()
        mtf_matrix._MEMO.clear()
        out = []
        paths = S.TradePaths(root)
        state = paths.mode_dir('paper') / 'dryrun_state.json'
        for p in sc['passes']:
            now = datetime.datetime.fromisoformat(p['now'])
            alerts = []
            broker = DryRunBroker(sc['cash'], state)

            def slot_fetch(ticker, start, end, period, now=now):
                """news_slots._fetch from the run's own bars (UTC), closed by now when open-ended."""
                utc = datetime.timezone.utc
                lo = start.astimezone(utc)
                hi = end.astimezone(utc) if end is not None else None
                now_utc = now.replace(tzinfo=ET).astimezone(utc)
                got = []
                for x in bars.get(ticker) or []:
                    t = datetime.datetime.fromisoformat(x[0]).astimezone(utc)
                    if t < lo or (t >= hi if hi is not None else t + datetime.timedelta(minutes=5) > now_utc):
                        continue
                    got.append((t, float(x[5])))
                return (got, 'alpaca_sip') if ticker in bars else ([], 'none (no bars)')
            from osa_sip.broker import news_slots as NS
            NS._fetch = slot_fetch
            try:
                tr = T.Trader('paper', st, paths, broker, plan, bars_loader=lambda t, now=now: frame(bars[t], now) if t in bars else None,
                              clock=lambda now=now: now, sleep=lambda s: None, alert=lambda m, s, t: alerts.append([m, s, t]),
                              sip_quotes=lambda syms: {})
                tr.tox_checker = tox_flags.Checker(root / 'news', sources={})
                if p['kind'] == 'cycle':
                    summary = tr.cycle()
                elif p['kind'] == 'fast':
                    summary = tr.fast_pass()
                elif p['kind'] == 'scheduled_flatten':
                    summary = tr.scheduled_flatten()
                elif p['kind'] == 'status':
                    summary = json.dumps(jsonable(tr.status()))
                else:
                    summary = tr.flatten()
            except Exception as error:      # noqa: BLE001
                summary = f"RAISED {type(error).__name__}: {error}"
            out.append({'summary': summary, 'alerts': alerts})
        return out

    def run_cpp(self, root: Path, plan: Path, st, sc, bars) -> list:
        paths = S.TradePaths(root)
        req = {'fn': 'trader.run', 'args': jsonable({
            'mode': 'paper', 'settings': dataclasses.asdict(st), 'data_dir': str(root), 'plan_file': str(plan),
            'broker_state': str(paths.mode_dir('paper') / 'dryrun_state.json'), 'cash': sc['cash'], 'passes': sc['passes'],
            'bars': bars, 'session_plans': False})}
        r = subprocess.run([str(BIN)], input=json.dumps(req, allow_nan=True) + '\n', capture_output=True, text=True, timeout=1800,
                           env=self.env_for(root))
        if r.returncode != 0:
            dump = os.environ.get('OSA_CYCLE_DUMP')
            if dump:
                Path(dump).write_text(json.dumps(req, allow_nan=True) + '\n')
            raise AssertionError(f"osa_trader_rules exited {r.returncode}: {r.stderr[-800:]}")
        g = json.loads(r.stdout.splitlines()[0])
        if not g.get('ok'):
            raise AssertionError(f"trader.run failed: {g}")
        return g['result']


if __name__ == '__main__':
    unittest.main()
