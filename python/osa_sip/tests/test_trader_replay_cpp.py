# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The two-week replay gate of the C++ trader (cpp/osa_trader/replay.h; cpp/bin/osa_trader_rules 'replay.day') against
the Python one (osa_sip/broker/replay.py replay_day on broker/trader.py), which stays the development version and the
reference: python3 -m unittest tests.test_trader_replay_cpp (from python/osa_sip). Run it through
automate/osa_study.sh (a replay: isolated from production, read-only data).

Each real trading day before today (OSA_REPLAY_DAYS days back from OSA_REPLAY_LAST, default the last 10 with archived
lists and 1 minute bars: the bar cache, which keeps bar_cache.KEEP_DAYS days, else the pattern candles): the
archived SIP lists as they were written (real, read only), the production paper settings, the real paper ledgers of
the days before (the AGBRF goal history), and the day's real 5 minute bars made from the cached 1 minute bars
(var/osa_sip/cache/bars1m, read only; a day it no longer has from the pattern database's candles,
patterns/candles, which keeps every day) for every ticker of its lists, 21 days back. The traders' own bar cache
reads see the same: OSA_BAR_CACHE_FALLBACK (bar_cache.py / bar_cache.h) points both at a scratch folder of the
candles for the days the cache no longer has (the cache stays the first source). The ETF guard's inputs are
copied into each side's scratch root (etf_inputs: the day's profile table; today's effective list and name cache,
which the archive keeps no dated copy of), so no replay reads tonight's live files. Both replays run cron's whole day
(a cycle every 5 minutes 4:00-19:55, the scheduled flattens) in their own scratch folder, with no network on either
side; then every file of the two scratch folders (the day's ledger, the trader's state files) is compared byte for
byte, the grid's timing-only 'ms' masked.
"""

from __future__ import annotations

import dataclasses
import datetime
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE.parent.parent))
sys.path.insert(0, str(HERE.parents[1] / 'osa_news'))

import pandas as pd  # noqa: E402

from osa_sip import bar_cache, mtf_matrix, tox_flags  # noqa: E402
from osa_sip.broker import replay as R, settings as S, trader as T  # noqa: E402
from tests.test_trader_cycle_cpp import OFF, files_of, no_network  # noqa: E402
from tests.test_trader_plan_rules_cpp import BIN, jsonable  # noqa: E402

REAL = Path(os.environ.get('OSA_REPLAY_REAL_DATA', os.environ.get('OSA_REPLAY_DATA', Path.home() / 'osa_data')))
DAYS = int(os.environ.get('OSA_REPLAY_DAYS', '10'))
LAST = os.environ.get('OSA_REPLAY_LAST', '')
OUT = os.environ.get('OSA_REPLAY_OUT', '')          # keep the scratch folders and a summary here (the study's /study/out)


def replay_days() -> list:
    reports = REAL / 'screeners' / 'sip' / 'reports'
    days = set()
    for folder in (reports / 'archive', reports / 'archive' / 'history'):
        for p in folder.glob('sip_daytrade_top10_*.csv') if folder.is_dir() else []:
            m = R.LIST_RE.match(p.name)
            if m:
                d = datetime.datetime.strptime(m.group(2), '%Y%m%d').date()
                if d.weekday() < 5:
                    days.add(d)
    have = cached_days() | candle_days()
    # never today: its lists and bar cache are still being written while the two sides run one after the other
    today = datetime.datetime.now(ZoneInfo('America/New_York')).date()
    days = sorted(d for d in days if d.isoformat() in have and d < today and (not LAST or d.isoformat() <= LAST))
    return days[-DAYS:]


CACHE = REAL / 'var' / 'osa_sip' / 'cache' / 'bars1m'
CANDLES = REAL / 'patterns' / 'candles'


def cached_days() -> set:
    return {p.name for p in CACHE.glob('*') if p.is_dir()}


def candle_days() -> set:
    return {p.name for p in CANDLES.glob('*') if p.is_dir()}


def candle_rows(day: str, ticker: str) -> list:
    """The pattern database's cached 1 minute candles of the day (patterns/candles/<day>/<T>_1m.csv.gz, 20:00 the
    evening before to 20:00, kept for every day) as bar cache rows: [{t (UTC), o, h, l, c, v, vw}] of the day's
    04:00-20:00 ET, the bar cache's own span."""
    f = CANDLES / day / f"{ticker}_1m.csv.gz"
    if not f.exists():
        return []
    df = pd.read_csv(f)
    idx = pd.to_datetime(df['Datetime'], utc=True)
    et = idx.dt.tz_convert('America/New_York')
    keep = (et.dt.strftime('%Y-%m-%d') == day) & (et.dt.hour >= 4) & (et.dt.hour < 20)
    out = []
    for t, r in zip(idx[keep], df[keep].itertuples(index=False)):
        out.append({'t': t.strftime('%Y-%m-%dT%H:%M:%SZ'), 'o': float(r.Open), 'h': float(r.High), 'l': float(r.Low),
                    'c': float(r.Close), 'v': int(r.Volume), 'vw': float(r.VWAP)})
    return out


def day_rows(day: str, ticker: str) -> list:
    """A day's 1 minute bars: the bar cache first (the live trader's source), else the pattern candles."""
    if (CACHE / day).is_dir():
        return bar_cache.read(REAL, day, ticker, cache_only=True)
    return candle_rows(day, ticker)


ETF_FILES = ('var/osa_sip_run_cpp/etf_effective.json', 'var/osa_sip_run_cpp/asset_names.json')
PROFILE_RE = re.compile(r'finvizelite_profile_stock_table_(\d{8})_(\d{6})_\d+\.csv$')


def etf_inputs(day: datetime.date) -> list:
    """[(source file, path under the data root, which copy)] of the ETF guard's inputs for `day`
    (etf_policy.trader_exclusion: the nightly effective list, the Finviz profile table, the asset name cache). A
    replay reads none of tonight's live files: the gate copies these into each side's scratch root. The profile
    table: the newest one saved by the day's 20:00 (the archive keeps them dated); the effective list and the name
    cache: the archive keeps no dated copy, so today's files (their age is read on the wall clock, as both guards do)."""
    out = []
    folder = REAL / 'var' / 'stock_market_data'
    end = day.strftime('%Y%m%d') + '200000'
    tables = sorted((m.group(1) + m.group(2), p) for p in folder.glob('finvizelite_profile_stock_table_*.csv')
                    if (m := PROFILE_RE.search(p.name)))
    upto = [p for stamp, p in tables if stamp <= end]
    if upto:
        out.append((upto[-1], f"var/stock_market_data/{upto[-1].name}", "the day's copy"))
    elif tables:
        out.append((tables[-1][1], f"var/stock_market_data/{tables[-1][1].name}", "today's (no copy saved by the day)"))
    for rel in ETF_FILES:
        if (REAL / rel).exists():
            out.append((REAL / rel, rel, "today's (the archive keeps no dated copy)"))
    return out


def stage_etf(root: Path, inputs: list) -> None:
    for src, rel, _ in inputs:
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, root / rel)


def fallback(root: Path, days: list) -> Path:
    """OSA_BAR_CACHE_FALLBACK for both traders (bar_cache.py / bar_cache.h): the replay days and the two trading
    days before each (the cache's KEEP_DAYS window) that the bar cache no longer has, from the pattern candles. A day
    d holds the tickers of the lists of d and of the two trading days after it (the replay days whose window reads
    d) and SPY: a function of d alone, so a day replays the same whichever days run with it. The cached days stay
    the first source."""
    cached, have = cached_days(), sorted(candle_days())
    need = set()
    for d in days:
        upto = [x for x in have if x <= d.isoformat()]
        need |= set(upto[-3:])
    for d in sorted(need - cached):
        (root / d).mkdir(parents=True, exist_ok=True)
        i = have.index(d)
        tickers = set().union(*(day_tickers(datetime.date.fromisoformat(x)) for x in have[i:i + 3]))
        for t in sorted(tickers | {'SPY'}):
            rows = candle_rows(d, t)
            if rows:
                (root / d / f"{t}.json").write_text(json.dumps(rows))
    return root


def day_tickers(day: datetime.date) -> set:
    out = set()
    for v in R.list_versions(REAL / 'screeners' / 'sip' / 'reports', day):
        if v.written.date() != day:
            continue
        try:
            df = pd.read_csv(R._present(v.path))
            out |= {str(t).upper() for t in df.get('Ticker', []) if isinstance(t, str) and t}
        except Exception:                   # noqa: BLE001
            pass
    return out


def frames(day: datetime.date, tickers) -> dict:
    """{ticker: 5 minute frame (tz-aware ET)} from the 1 minute bars of the 21 days up to `day` (day_rows: the bar
    cache, else the pattern candles)."""
    days = sorted(d for d in cached_days() | candle_days() if (day - datetime.timedelta(days=21)).isoformat() <= d <= day.isoformat())
    out = {}
    for t in sorted(tickers):
        parts = [f for f in (mtf_matrix._rows_frame(day_rows(d, t)) for d in days) if f is not None and len(f)]
        if not parts:
            continue
        m1 = pd.concat(parts)
        m1 = m1[~m1.index.duplicated()]
        if m1.index.tz is None:
            idx = m1.index.tz_localize('America/New_York', ambiguous='NaT', nonexistent='NaT')
            m1 = m1[~idx.isna()].set_axis(idx[~idx.isna()])
        df = m1.resample('5min').agg({'Open': 'first', 'High': 'max', 'Low': 'min', 'Close': 'last', 'Volume': 'sum'}).dropna(subset=['Close'])
        if len(df):
            out[t] = df
    return out


class ReplayGate(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        if not os.access(BIN, os.X_OK):
            raise AssertionError(f"{BIN} is not built: cmake --build cpp/build --target osa_trader_rules")

    def test_two_weeks(self):
        days = replay_days()
        if not days:
            self.skipTest('no archived day lists with cached bars on this node')
        base = S.TradeSettings.load_for_mode(S.TradePaths(REAL), 'paper')
        st = dataclasses.replace(base, **OFF)
        import osa_news.bars as B
        from osa_sip.broker import news_slots as NS
        patches = [(mtf_matrix, '_bars_many', lambda timeout: no_network), (B, 'alpaca_bars_many', no_network), (B, 'alpaca_bars', no_network),
                   (T, 'default_sip_quotes', lambda symbols: {}), (T, 'default_alert', lambda mode, subject, text: None),
                   (tox_flags.Checker, 'default_sources', lambda self: {}), (NS, '_fetch', lambda *a, **k: ([], 'none (no network)'))]
        old = [(m, k, getattr(m, k)) for m, k, _ in patches]
        saved = {k: os.environ.get(k) for k in ('OSA_DATA', 'OSAdata', 'OSAvar', 'OSA_CORE', 'OSA_CORE_MAIN_DATA',
                                                'OSA_BAR_CACHE_FALLBACK')}
        for m, k, v in patches:
            setattr(m, k, v)
        bad, summary = [], []
        keep = Path(OUT) if OUT else None
        try:
            with tempfile.TemporaryDirectory() as tmp:
                base_dir = keep or Path(tmp)
                tickers = {d: day_tickers(d) for d in days}
                fb = fallback(base_dir / 'bars1m_fallback', days)
                os.environ['OSA_BAR_CACHE_FALLBACK'] = str(fb)      # both sides (env_for copies os.environ)
                for day in days:
                    t0 = time.monotonic()
                    fr = frames(day, tickers[day])
                    rows = {t: [[ts.tz_convert('America/New_York').strftime('%Y-%m-%dT%H:%M:%S'), float(r.Open), float(r.High), float(r.Low),
                                 float(r.Close), float(r.Volume)] for ts, r in zip(df.index, df.itertuples())] for t, df in fr.items()}
                    work = {s: base_dir / f"{day}_{s}" for s in ('py', 'cpp')}
                    etf = etf_inputs(day)
                    for w in work.values():
                        w.mkdir(parents=True, exist_ok=True)
                        stage_etf(w, etf)
                    print(f"replay {day}: ETF inputs " + '; '.join(f"{Path(r).name} = {how}" + (f" ({Path(sp).name})" if 'day' in how else '')
                                                           for sp, r, how in etf), file=sys.stderr, flush=True)
                    env = self.env_for(work['py'])
                    os.environ.update(env)
                    os.environ.pop('OSA_CORE_MAIN_DATA', None)
                    mtf_matrix._MEMO.clear()
                    try:
                        res = R.replay_day(REAL, day, lambda s: fr.get(s, pd.DataFrame()), 'paper', settings=st, work_dir=work['py'])
                        py_cycles = res.cycles
                    except Exception as error:      # noqa: BLE001
                        py_cycles = f"RAISED {type(error).__name__}: {error}"
                    t1 = time.monotonic()
                    req = {'fn': 'replay.day', 'args': jsonable({'data_dir': str(REAL), 'day': day.isoformat(), 'mode': 'paper',
                                                                 'settings': dataclasses.asdict(st), 'work_dir': str(work['cpp']), 'bars': rows})}
                    r = subprocess.run([str(BIN)], input=json.dumps(req, allow_nan=True) + '\n', capture_output=True, text=True, timeout=7200,
                                       env=self.env_for(work['cpp']))
                    t2 = time.monotonic()
                    g = json.loads(r.stdout.splitlines()[0]) if r.returncode == 0 and r.stdout else {'ok': False, 'error': r.stderr[-800:]}
                    cpp_cycles = g['result']['cycles'] if g.get('ok') else f"RAISED {g.get('error')}"
                    if py_cycles != cpp_cycles:
                        bad.append({'day': str(day), 'cycles': [py_cycles, cpp_cycles]})
                    fp = {k: v for k, v in files_of(work['py']).items() if not k.startswith('screeners/sip/validation')}
                    fc = {k: v for k, v in files_of(work['cpp']).items() if not k.startswith('screeners/sip/validation')}
                    diffs = []
                    for name in sorted(set(fp) | set(fc)):
                        if fp.get(name) != fc.get(name):
                            a, b = (fp.get(name) or b'').decode('utf-8', 'replace'), (fc.get(name) or b'').decode('utf-8', 'replace')
                            al, bl = a.split('\n'), b.split('\n')
                            k = next((j for j, (x, y) in enumerate(zip(al, bl)) if x != y), min(len(al), len(bl)))
                            diffs.append({'file': name, 'line': k, 'py': (al[k] if k < len(al) else '')[:1500], 'cpp': (bl[k] if k < len(bl) else '')[:1500]})
                    ledger = work['py'] / 'trading' / 'webull' / 'paper' / f"{day}.jsonl"
                    lines = len(ledger.read_text().splitlines()) if ledger.exists() else 0
                    events = {}
                    for line in (ledger.read_text().splitlines() if ledger.exists() else []):
                        try:
                            ev = json.loads(line).get('event')
                        except ValueError:
                            continue
                        events[ev] = events.get(ev, 0) + 1
                    summary.append({'day': str(day), 'tickers': len(fr), 'cycles': py_cycles, 'ledger_lines': lines, 'files': len(fp),
                                    'differences': len(diffs), 'python_sec': round(t1 - t0, 1), 'cpp_sec': round(t2 - t1, 1),
                                    'placed': events.get('placed', 0), 'fills': events.get('status', 0), 'refused': events.get('refused', 0)})
                    print(f"replay {day}: {summary[-1]}", file=sys.stderr, flush=True)
                    if diffs:
                        bad.append({'day': str(day), 'diffs': diffs[:3]})
        finally:
            for m, k, v in old:
                setattr(m, k, v)
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
        if keep:
            (keep / 'replay_gate_summary.json').write_text(json.dumps({'days': summary, 'bad': bad}, indent=1, default=str))
        total = sum(s['ledger_lines'] for s in summary)
        print(f"\ntrader replay gate: {len(days)} days, {total} ledger lines, {len(bad)} days with differences", file=sys.stderr)
        self.assertEqual(len(bad), 0, json.dumps(bad[:2], default=str)[:6000])

    def env_for(self, root: Path) -> dict:
        env = dict(os.environ)
        env.update({'OSA_DATA': str(root), 'OSAdata': str(root), 'OSAvar': str(root / 'var'), 'OSA_CORE': 'main',
                    'OSA_ALERT_MAIL_CMD': '/bin/true', 'OSA_ALERT_PUSH_CMD': '/bin/true', 'OSA_ALERT_DISABLE': '1'})
        env.pop('OSA_CORE_MAIN_DATA', None)
        env.pop('OSA_TRADING_DISABLED', None)
        env.pop('OSA_PATTERNS_DIR', None)
        return env


if __name__ == '__main__':
    unittest.main()
