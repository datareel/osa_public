# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Parity of the manual trade window's read-only views in C++ (cpp/osa_trader/manual_view.h; cpp/bin/osa_trader_rules
'manual_view.bars' / 'manual_view.finviz') with the Python ones (osa_sip/broker/cli.py manual_bars,
osa_sip/quotes.py finviz_bars), which stay the development versions and the reference:
python3 -m unittest tests.test_trader_manual_view_cpp (from python/osa_sip). manual-status's view is checked inside
tests.test_trader_manual_cpp (the 'status' steps of the manual trader runs).

manual-bars: frames from the real cached 1 minute bars (var/osa_sip/cache/bars1m, read only) over one to five days,
as 1 / 5 / 15 minute candles, with NaN prices, a fetch that fails and an empty answer. finviz_bars: the real Finviz
quote store (screeners/sip/quotes/<day>.csv, read only) for its tickers at random times, 1 to 3 days, 1 / 5 / 15
minute bars, the gaps forward filled.
"""

from __future__ import annotations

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

import pandas as pd  # noqa: E402

from osa_sip import bar_cache, mtf_matrix, quotes  # noqa: E402
from osa_sip.broker import cli  # noqa: E402
from osa_sip.config import Paths  # noqa: E402
from tests.test_trader_plan_rules_cpp import BIN, jsonable, run_cpp  # noqa: E402
from tests.test_trader_risk_cpp import canon  # noqa: E402

REAL = Path(os.environ.get('OSA_VIEW_REAL_DATA', Path.home() / 'osa_data'))
TRIALS = int(os.environ.get('OSA_VIEW_TRIALS', '150'))


def nan_none(v):
    if isinstance(v, float) and v != v:
        return None
    if isinstance(v, dict):
        return {k: nan_none(x) for k, x in v.items()}
    if isinstance(v, list):
        return [nan_none(x) for x in v]
    return v


def rows_of(df):
    et = df.index.tz_convert('America/New_York') if df.index.tz is not None else df.index
    return [[ts.strftime('%Y-%m-%dT%H:%M:%S'), *(None if x != x else float(x) for x in (r.Open, r.High, r.Low, r.Close, r.Volume))]
            for ts, r in zip(et, df.itertuples())]


class ManualViewParity(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        if not os.access(BIN, os.X_OK):
            raise AssertionError(f"{BIN} is not built: cmake --build cpp/build --target osa_trader_rules")

    def test_manual_bars(self):
        root = REAL / 'var' / 'osa_sip' / 'cache' / 'bars1m'
        days = sorted(p.name for p in root.glob('*') if p.is_dir()) if root.exists() else []
        if not days:
            self.skipTest('no cached 1 minute bars on this node')
        calls, wants = [], []
        for k in range(TRIALS):
            r = random.Random(k)
            i = r.randrange(len(days))
            pick = days[i:i + r.randint(1, 5)]
            syms = sorted(p.stem for p in (root / pick[-1]).glob('*.json'))
            if not syms:
                continue
            sym = r.choice(syms)
            parts = [f for f in (mtf_matrix._rows_frame(bar_cache.read(REAL, d, sym)) for d in pick) if f is not None and len(f)]
            interval = r.choice(['1m', '5m', '15m'])
            kind = r.choices(['ok', 'empty', 'raise'], [0.9, 0.05, 0.05])[0]
            df = None
            if parts and kind == 'ok':
                m1 = pd.concat(parts)
                m1 = m1[~m1.index.duplicated()]
                idx = m1.index.tz_localize('America/New_York', ambiguous='NaT', nonexistent='NaT') if m1.index.tz is None else m1.index
                m1 = m1[~idx.isna()].set_axis(idx[~idx.isna()])
                n = int(interval[:-1])
                df = m1 if n == 1 else m1.resample(f'{n}min').agg({'Open': 'first', 'High': 'max', 'Low': 'min', 'Close': 'last', 'Volume': 'sum'}).dropna(subset=['Close'])
                if len(df) and r.random() < 0.3:          # a NaN price or volume here and there
                    for _ in range(r.randint(1, 4)):
                        df.iloc[r.randrange(len(df)), r.randrange(5)] = float('nan')
            source = r.choice(['alpaca_sip', 'yahoo', 'finviz', 'finviz (extrapolated)'])
            now = datetime.datetime.fromisoformat(pick[-1] + 'T' + r.choice(['09:41:07', '16:02:00', '19:59:59']))

            def fetch(symbol, df=df, kind=kind, source=source):
                if kind == 'raise':
                    raise RuntimeError('no answer from data.alpaca.markets')
                return (df if df is not None else pd.DataFrame()), source
            wants.append(nan_none(json.loads(json.dumps(cli.manual_bars(sym, interval, now, fetch), default=str))))
            calls.append(('manual_view.bars', {'ticker': sym, 'interval': interval, 'now': now.isoformat(),
                                               'bars': rows_of(df) if df is not None else None, 'source': source,
                                               'error': 'no answer from data.alpaca.markets' if kind == 'raise' else ''}))
        got = run_cpp(calls)
        bad, n = [], 0
        for c, w, g in zip(calls, wants, got):
            n += len(w.get('bars') or [])
            if not g['ok'] or canon(w) != canon(g['result']):
                bad.append((c[1]['ticker'], c[1]['interval'], str(w)[:600], str(g)[:600]))
        print(f"\nmanual-bars parity: {len(calls)} charts, {n} candles, {len(bad)} differences", file=sys.stderr)
        self.assertEqual(len(bad), 0, json.dumps(bad[:2], default=str)[:4000])

    def test_finviz_bars(self):
        qdir = REAL / 'screeners' / 'sip' / 'quotes'
        files = sorted(qdir.glob('*.csv')) if qdir.exists() else []
        if not files:
            self.skipTest('no Finviz quote store on this node')
        calls, wants = [], []
        for k in range(TRIALS):
            r = random.Random(100 + k)
            f = r.choice(files)
            try:
                tickers = sorted(set(pd.read_csv(f)['Ticker'].astype(str)))
            except Exception:                   # noqa: BLE001
                continue
            t = r.choice(tickers + ['ZZZZ']) if tickers else 'ZZZZ'
            now = datetime.datetime.fromisoformat(f.stem + 'T' + r.choice(['06:00:00', '11:30:00', '23:59:00']))
            days, im = r.choice([1, 1, 2, 3]), r.choice([1, 5, 5, 15])
            bars, ext = quotes.finviz_bars(Paths(REAL), t.lower() if r.random() < 0.1 else t, now, None, days=days, interval_min=im)
            wants.append({'bars': nan_none(rows_of(bars)) if not bars.empty else [], 'extrapolated': ext})
            calls.append(('manual_view.finviz', {'data_dir': str(REAL), 'ticker': t, 'now': now.isoformat(), 'days': days, 'interval_min': im}))
        got = run_cpp(calls)
        bad, n = [], 0
        for c, w, g in zip(calls, wants, got):
            n += len(w['bars'])
            if not g['ok'] or canon(w) != canon(g['result']):
                bad.append((c[1], str(w)[:600], str(g)[:600]))
        print(f"\nfinviz quote-store bars parity: {len(calls)} reads, {n} bars, {len(bad)} differences", file=sys.stderr)
        self.assertEqual(len(bad), 0, json.dumps(bad[:2], default=str)[:4000])


if __name__ == '__main__':
    unittest.main()
