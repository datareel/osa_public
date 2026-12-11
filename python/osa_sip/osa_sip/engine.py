# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The core engine from Python: the resident evaluator's rows, the parity check against this package's own model, and
the SIP run bridge.

The evaluator (one per core, docs/automation/osa_core_engine.md) is Python in osa_public (osa_sip.osa_core_eval,
started by automate/osa_core_engine.sh; osa_prod's C++ cpp/bin/osa_core_eval is its production twin). It reads daily
bars from the market bar store (through cpp/bin/osa_market --export, the DataReel store's own reader), the
per-ticker inputs the feeder writes ($OSA_DATA/market/inputs/inputs.json) and the core's params file, and writes
<engine>/<core>/rows.jsonl: for each ticker the fields of pipeline.analyze_ticker's model part
(signals.measure / score / plan / reasons + daytrade.daily_profile). <engine> is DEV's (12/04/2026, engine_home):
$OSA_DEV_DATA/var/osa_core_engine, or a dev core's own var/osa_core_engine; the main root's var (production's) is only
read, for its bar store.

This module:
  python_row()        that model part in Python, for the same bars and inputs (the reference)
  news_inputs()       the four news fields the engine needs, from a catalysts frame (the feeder writes them)
  run_batch()         the evaluator's rows for bars given here (in process; binary=: a C++ build's --batch, such as
                      osa_prod's CPP_BIN, for the parity checks)
  compare()           field-by-field differences between two rows
  read_rows/status    the resident evaluator's output
  bridge_rows()       the SIP run's use of the rows: OSA_SIP_ENGINE=off (default) | shadow | use
"""

from __future__ import annotations

import json
import math
import os
import subprocess
import time
from pathlib import Path

import pandas as pd

from . import daytrade, prod_bin
from .indicators import calculate_indicators
from .signals import measure, plan, reasons, score

REPO = Path(__file__).resolve().parents[3]
# osa_prod's C++ evaluator: dev tooling only (the parity checks); the runtime evaluator is osa_sip.osa_core_eval
CPP_BIN = prod_bin.prod_bin('osa_core_eval')

# The fields the engine computes (pipeline.analyze_ticker's model part); the run adds the rest (news columns,
# earnings, universe columns, TAM report link) itself
MODEL_FIELDS = [
    'As_Of', 'Close', 'Prev_Close', 'Change', 'Gap', 'Day_High', 'Day_Low', 'Volume', 'Avg_Volume_20', 'RVOL',
    'ATR_14', 'ATR_Pct', 'RSI_14', 'ADX_14', 'Plus_DI', 'Minus_DI', 'PSAR', 'SAR_Trend', 'SAR_Flip_Bars', 'MACD',
    'MACD_Signal', 'MACD_Hist', 'MACD_Hist_Prev', 'MACD_Cross_Bars', 'EMA_9', 'EMA_20', 'VWAP_20', 'High_20',
    'Low_20', 'Breakout', 'High_52W', 'Low_52W', 'Float_Shares', 'Short_Percent_Of_Float', 'Days_To_Cover',
    'Market_Cap', 'Company', 'Sector', 'Industry', 'News_Count', 'Tagged_News_Count', 'Latest_News', 'News_Tags',
    'Vote_SAR', 'Vote_MACD', 'Vote_EMA', 'Vote_VWAP', 'Vote_RSI', 'Vote_DI', 'Vote_Day', 'Direction_Score',
    'Direction', 'Dist_52W_High', 'SIP_Score', 'Activity_Score', 'Setup_Score', 'Side', 'Score_Volume',
    'Score_Move', 'Score_Range', 'Score_Catalyst', 'Score_SAR', 'Score_MACD', 'Score_Trend', 'Score_Breakout',
    'Score_Squeeze', 'Action', 'Entry', 'Stop', 'Target_1', 'Target_2', 'Risk_Per_Share', 'Reasons',
    'Runup_P50', 'Runup_P70', 'Runup_P85', 'Runup_P95', 'Dip_P40', 'Dip_P75', 'Dip_P90', 'Profile_Days',
    'Profile_Busy_Days', 'ADR_Pct', 'Close_Location']

# Profile fields the engine reads (yfinance info names)
INFO_FIELDS = ['floatShares', 'sharesShort', 'shortPercentOfFloat', 'shortRatio', 'marketCap', 'longName',
               'shortName', 'sector', 'industry']


def _var_dir() -> Path:
    data = Path(os.environ.get('OSA_DATA') or Path.home() / 'osa_data')
    return Path(os.environ.get('OSAvar') or data / 'var')


def _devdb():
    from .cores import registry
    return registry._devdb()


def engine_home() -> Path:
    """DEV's core engine folder (python/osa_devdb.py engine_dir): $OSA_CORE_ENGINE_DIR, else the run's
    $OSAvar/osa_core_engine when that is under $OSA_DEV_DATA (a dev core's root), else
    $OSA_DEV_DATA/var/osa_core_engine. Never the main root's var (production's engine)."""
    return _devdb().engine_dir(_var_dir())


def engine_dir(core: str = 'main') -> Path:
    return engine_home() / core


# -- the reference ----------------------------------------------------------------------------------------------
def news_inputs(news: pd.DataFrame) -> dict:
    """The news fields signals.measure takes from a catalysts frame (what the feeder writes per ticker)."""
    if news is None or news.empty:
        return {'news_count': 0, 'tagged_news_count': 0, 'latest_news': '', 'news_tags': ''}
    tagged = news[news['Tags'] != 'General']
    return {'news_count': int(len(news)), 'tagged_news_count': int(len(tagged)),
            'latest_news': str(news.iloc[-1]['Detail']),
            'news_tags': ', '.join(sorted({t.strip() for s in news['Tags'] for t in s.split(',')}))}


def python_row(symbol: str, df: pd.DataFrame, info: dict, news: pd.DataFrame, settings) -> dict:
    """pipeline.analyze_ticker's model part for bars already in hand (no data calls)."""
    df = calculate_indicators(df)
    m = measure(df, info or {}, news, settings)
    s = score(m, settings)
    return {'Ticker': symbol, **m, **s, **plan(m, s, settings), 'Reasons': reasons(m, s, settings),
            **daytrade.daily_profile(df, settings.daytrade_lookback)}


def inputs_entry(info: dict, news: pd.DataFrame) -> dict:
    """One ticker's entry in inputs.json: the profile fields the engine reads + the news fields."""
    out = {k: (info or {}).get(k) for k in INFO_FIELDS if (info or {}).get(k) is not None}
    out.update(news_inputs(news))
    return out


def bars_rows(df: pd.DataFrame) -> list:
    return [[ix.strftime('%Y-%m-%d'), float(r.Open), float(r.High), float(r.Low), float(r.Close), float(r.Volume)]
            for ix, r in zip(df.index, df.itertuples())]


# -- the evaluator's batch --------------------------------------------------------------------------------------
def run_batch(items: list[dict], params: str | Path | None = None, binary: Path | None = None,
              timeout: float = 120) -> list[dict]:
    """Rows of the evaluator for items {'t', 'bars' (bars_rows), 'inputs' (inputs_entry)}: the Python evaluator in
    process (binary None; a refused params file raises ValueError), else `binary --batch -` (a C++ build)."""
    if binary is None:
        from . import osa_core_eval
        return osa_core_eval.rows_for(items, params)
    cmd = [str(binary), '--batch', '-']
    if params:
        cmd += ['--params', str(params)]
    text = ''.join(json.dumps(i) + '\n' for i in items)
    done = subprocess.run(cmd, input=text, capture_output=True, text=True, timeout=timeout, check=True)
    return [json.loads(line) for line in done.stdout.splitlines() if line.strip()]


def _same(a, b, rel: float, abs_tol: float) -> bool:
    na = a is None or (isinstance(a, float) and math.isnan(a))
    nb = b is None or (isinstance(b, float) and math.isnan(b))
    if na or nb:
        return na and nb
    if isinstance(a, bool) or isinstance(b, bool):
        return bool(a) == bool(b)
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return math.isclose(float(a), float(b), rel_tol=rel, abs_tol=abs_tol)
    return str(a) == str(b)


def compare(py: dict, cpp: dict, rel: float = 1e-9, abs_tol: float = 1e-9, fields=MODEL_FIELDS) -> list[tuple]:
    """(field, python, c++) for every model field that differs."""
    return [(f, py.get(f), cpp.get(f)) for f in fields if not _same(py.get(f), cpp.get(f), rel, abs_tol)]


# -- the resident evaluator's output ----------------------------------------------------------------------------
def status(core: str = 'main') -> dict:
    try:
        return json.loads((engine_dir(core) / 'status.json').read_text())
    except (OSError, ValueError):
        return {}


def read_rows(core: str = 'main', max_age_sec: float = 180) -> dict:
    """{ticker: row} from the core's last complete pass; {} when there is none or it is older than max_age_sec."""
    path = engine_dir(core) / 'rows.jsonl'
    try:
        if time.time() - path.stat().st_mtime > max_age_sec:
            return {}
        rows = {}
        with open(path) as handle:
            for line in handle:
                if line.strip():
                    r = json.loads(line)
                    rows[r['Ticker']] = r
        return rows
    except (OSError, ValueError, KeyError):
        return {}


# -- the SIP run bridge -----------------------------------------------------------------------------------------
def mode() -> str:
    """OSA_SIP_ENGINE, else the first word of DEV's <engine>/sip_engine_mode (engine_home; switch it with
    `osa_core_engine.sh bridge off|shadow|use`: the next run reads it, nothing restarts), else 'off'."""
    m = (os.environ.get('OSA_SIP_ENGINE') or '').strip().lower()
    if not m:
        try:
            m = (engine_home() / 'sip_engine_mode').read_text().split()[0].strip().lower()
        except (OSError, IndexError):
            m = 'off'
    return m if m in ('off', 'shadow', 'use') else 'off'


# Model fields Python keeps as NaN when missing (the rest are None, as signals._f gives them)
NAN_FIELDS = {'Change', 'Gap', 'RVOL', 'ATR_Pct', 'Dist_52W_High', 'Avg_Volume_20', 'High_20', 'Low_20', 'Entry',
              'Stop', 'Target_1', 'Target_2', 'Risk_Per_Share', 'Runup_P50', 'Runup_P70', 'Runup_P85', 'Runup_P95',
              'Dip_P40', 'Dip_P75', 'Dip_P90', 'ADR_Pct', 'Close_Location'}


def model_part(row: dict) -> dict:
    """The engine row's model fields as the Python row has them (NaN where Python has NaN)."""
    out = {}
    for k in MODEL_FIELDS:
        v = row.get(k)
        out[k] = float('nan') if v is None and k in NAN_FIELDS else v
    return out


def bar_fields(df: pd.DataFrame) -> dict:
    """The model fields that come straight from the daily bars (signals.measure's formulas): the last bar, the
    20 bars before it and the last 252."""
    last, prev = df.iloc[-1], df.iloc[-2]
    year = df.iloc[-252:]
    return {'As_Of': df.index[-1].strftime('%Y-%m-%d'), 'Close': round(float(last['Close']), 4),
            'Prev_Close': round(float(prev['Close']), 4), 'Day_High': float(last['High']),
            'Day_Low': float(last['Low']), 'Volume': float(last['Volume']),
            'Avg_Volume_20': float(df['Volume'].iloc[-21:-1].mean()),
            'High_20': float(df['High'].iloc[-21:-1].max()), 'Low_20': float(df['Low'].iloc[-21:-1].min()),
            'High_52W': float(year['High'].max()), 'Low_52W': float(year['Low'].min())}


def same_bars(engine_row: dict, df: pd.DataFrame) -> bool:
    """True when the engine scored the ticker on the daily bars this run reads: the same last bar (the forming bar's
    price and volume), the same 20 bars before it (a revised volume moves Avg_Volume_20 / RVOL) and the same year's
    range. The feeder polls every 60 s and the vendors revise past volumes, so a fresh engine row can still be on
    other bars than the run; such a ticker is scored here."""
    if df is None or len(df) < 2:
        return False
    want = bar_fields(df)
    if engine_row.get('As_Of') != want['As_Of']:
        return False
    return all(_same(engine_row.get(k), v, 1e-9, 1e-12) for k, v in want.items() if k != 'As_Of')


def same_inputs(engine_row: dict, info: dict, news: pd.DataFrame) -> bool:
    """True when the engine scored the ticker with the profile and news this run sees."""
    want = news_inputs(news)
    if (engine_row.get('News_Count'), engine_row.get('Tagged_News_Count'), engine_row.get('Latest_News') or '',
            engine_row.get('News_Tags') or '') != (want['news_count'], want['tagged_news_count'],
                                                   want['latest_news'], want['news_tags']):
        return False
    info = info or {}

    def num(v):
        try:
            v = float(v)
        except (TypeError, ValueError):
            return None
        return None if math.isnan(v) or math.isinf(v) else v
    short = num(info.get('shortPercentOfFloat'))
    if short is None and num(info.get('sharesShort')) and num(info.get('floatShares')):
        short = num(info.get('sharesShort')) / num(info.get('floatShares'))
    pairs = [('Float_Shares', num(info.get('floatShares'))), ('Short_Percent_Of_Float', short),
             ('Days_To_Cover', num(info.get('shortRatio'))), ('Market_Cap', num(info.get('marketCap')))]
    text = [('Company', info.get('longName') or info.get('shortName') or ''), ('Sector', info.get('sector') or ''),
            ('Industry', info.get('industry') or '')]
    if any((engine_row.get(k) or '') != v for k, v in text):
        return False
    return all(_same(engine_row.get(k), v, 1e-12, 0) for k, v in pairs)


class Bridge:
    """The SIP run's use of the resident engine (OSA_SIP_ENGINE):
      off     nothing (the default)
      shadow  the run scores every ticker itself as always, then writes screeners/sip/engine/
              engine_parity_<stamp>.json: its rows against the engine's on the same bars
      use     a ticker whose engine row is fresh (pass < OSA_SIP_ENGINE_MAX_AGE s, default 180) and was scored
              on this run's daily bars (same_bars) with this run's news and profile inputs (same_inputs) takes
              the engine's model part; any other ticker is scored here as always (pipeline.analyze_ticker). The
              parity file is written too.
    The engine core is OSA_SIP_ENGINE_CORE, else OSA_CORE, else 'main'."""

    def __init__(self, mode_: str, core: str, paths, settings):
        self.mode, self.core, self.paths = mode_, core, paths
        self.rows = read_rows(core, float(os.environ.get('OSA_SIP_ENGINE_MAX_AGE') or 180)) if mode_ == 'use' else {}
        self.used = 0
        self._params_for(settings)

    @classmethod
    def start(cls, settings, paths):
        m = mode()
        if m == 'off':
            return None
        core = (os.environ.get('OSA_SIP_ENGINE_CORE') or os.environ.get('OSA_CORE') or 'main').strip() or 'main'
        try:
            return cls(m, core, paths, settings)
        except Exception:       # noqa: BLE001 - the engine never stops a run
            return None

    def _params_for(self, settings) -> None:
        """A core without a params file gets one from this run's settings, so both score by the same rules
        (osa_core_engine.sh params CORE --set replaces it)."""
        path = engine_dir(self.core) / 'params.json'
        if path.exists():
            return
        body = {'version': 1, 'fresh_bars': settings.fresh_bars, 'min_score': settings.min_score,
                'min_bars': settings.min_bars, 'daytrade_lookback': settings.daytrade_lookback,
                'comment': 'written by the SIP run from its settings (engine.Bridge); edit with osa_core_engine.sh params'}
        try:
            _devdb().check_dev_write(path)          # DEV's engine only (DevWriteRefused is a PermissionError)
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix('.tmp')
            tmp.write_text(json.dumps(body, indent=1) + '\n')
            os.replace(tmp, path)
        except OSError:
            pass

    def row(self, symbol: str):
        r = self.rows.get(symbol)
        if r is not None:
            self.used += 1
        return r

    def finish(self, run_rows: list[dict], stamp: str, analysis_inputs: dict | None = None) -> dict | None:
        """analysis_inputs: pipeline.ANALYSIS_INPUTS ({symbol: (bars, info, news)} this run scored on), for the
        same-inputs check (parity_report)."""
        try:
            rep = parity_report([r for r in run_rows if not r.get('Engine')], self.core,
                                self.paths.root / 'screeners' / 'sip' / 'engine', stamp,
                                analysis_inputs=analysis_inputs)
            rep['used'] = sum(1 for r in run_rows if r.get('Engine'))
            import logging
            logging.getLogger('osa_sip').info(
                "core engine (%s, core %s): %d rows taken from it; parity %d of %d checked rows match (%d skipped)",
                self.mode, self.core, rep['used'], rep['matched'], rep['checked'], rep['skipped'])
            return rep
        except Exception:       # noqa: BLE001
            return None


SCREENER_FILLED = ('Company', 'Sector', 'Industry')
# profile and news fields: a difference here is the inputs (the feeder's last fetch vs the run's), not the scoring
INPUT_FIELDS = {'Company', 'Sector', 'Industry', 'News_Count', 'Tagged_News_Count', 'Latest_News', 'News_Tags',
                'Float_Shares', 'Short_Percent_Of_Float', 'Days_To_Cover', 'Market_Cap'}


def same_input_rows(run_rows: list[dict], analysis_inputs: dict, core: str = 'main',
                    binary: Path | None = None) -> tuple[dict, str]:
    """({ticker: row}, error): the evaluator's rows (run_batch: Python, or a C++ build's --batch; the core's params
    file) on the very daily bars, profile and news this run scored each ticker on (pipeline.ANALYSIS_INPUTS)."""
    items = []
    for r in run_rows:
        got = (analysis_inputs or {}).get(r.get('Ticker'))
        if not got:
            continue
        bars, info, news = got
        if bars is None or len(bars) == 0:
            continue
        items.append({'t': r['Ticker'], 'bars': bars_rows(bars), 'inputs': inputs_entry(info, news)})
    if not items:
        return {}, 'no analysis inputs'
    if binary is not None and not Path(binary).exists():
        return {}, f'{binary} not built'
    params = engine_dir(core) / 'params.json'
    try:
        rows = run_batch(items, params if params.exists() else None, binary=Path(binary) if binary else None)
    except Exception as error:      # noqa: BLE001 - the report says why, the run goes on
        return {}, f'{type(error).__name__}: {error}'
    return {r['Ticker']: r for r in rows if 'error' not in r and r.get('Ticker')}, ''


def _fill(e: dict, r: dict) -> dict:
    e = dict(e)
    for key in SCREENER_FILLED:   # both paths fill these from the screener when the profile has none
        if not e.get(key):
            e[key] = r.get(key)
    return e


def parity_report(run_rows: list[dict], core: str = 'main', out_dir: Path | None = None, stamp: str = '',
                  analysis_inputs: dict | None = None, binary: Path | None = None) -> dict:
    """Shadow mode: the run's own rows against the C++ engine. Written to <out_dir>/engine_parity_<stamp>.json (and
    returned).

    With analysis_inputs (pipeline.ANALYSIS_INPUTS) the logic check is on the same inputs (basis 'same_inputs'):
    each row against the evaluator's batch on the bars, profile and news this run scored it on, so `checked`,
    `matched` and `diffs` are model differences only. The resident engine's rows (rows.jsonl) are scored on the bar
    store's bars and the feeder's last news / profile fetch, which differ from the run's in timing (a revised past
    volume, another vendor's price for an old bar, a newer headline): that comparison is kept as
      skipped        the resident row is not on the run's last bar (another poll of the forming bar)
      inputs / inputs_differ   its news or profile fields differ from the run's
      bars / bars_differ       its model fields differ while the same-inputs row matches the run's: the bar
                               store's history is not the run's (no model difference)
      resident       {checked, matched, diffs} of the plain resident comparison, as before
    Without analysis_inputs (or the binary) the resident comparison is the check (basis 'resident')."""
    engine = read_rows(core)
    same, same_error = same_input_rows(run_rows, analysis_inputs, core, binary) if analysis_inputs else ({}, '')
    basis = 'same_inputs' if same else 'resident'
    checked, matched, diffs = 0, 0, {}
    r_checked, r_matched, r_diffs, skipped, inputs, bars = 0, 0, {}, 0, {}, {}
    for r in run_rows:
        t = r.get('Ticker')
        s_diff = None
        if t in same:
            s_diff = compare(r, _fill(same[t], r), rel=1e-7, abs_tol=1e-7)
            checked += 1
            if s_diff:
                diffs[t] = [[f, _plain(a), _plain(b)] for f, a, b in s_diff]
            else:
                matched += 1
        e = engine.get(t)
        if not e or e.get('As_Of') != r.get('As_Of') or not _same(e.get('Volume'), r.get('Volume'), 0, 0):
            skipped += 1
            continue
        d = compare(r, _fill(e, r), rel=1e-7, abs_tol=1e-7)
        if any(f in INPUT_FIELDS for f, _, _ in d):
            # the feeder's news / profile is older or newer than the run's: `use` scores this ticker in Python
            inputs[t] = [[f, _plain(a), _plain(b)] for f, a, b in d if f in INPUT_FIELDS]
            continue
        r_checked += 1
        if not d:
            r_matched += 1
            continue
        r_diffs[t] = [[f, _plain(a), _plain(b)] for f, a, b in d]
        if s_diff == []:
            bars[t] = r_diffs[t]
    if basis == 'resident':
        checked, matched, diffs = r_checked, r_matched, r_diffs
    report = {'core': core, 'stamp': stamp, 'basis': basis, 'checked': checked, 'matched': matched,
              'skipped': skipped, 'inputs_differ': len(inputs), 'bars_differ': len(bars),
              'engine_status': status(core), 'diffs': diffs, 'inputs': inputs, 'bars': bars,
              'resident': {'checked': r_checked, 'matched': r_matched, 'diffs': r_diffs}}
    if same_error:
        report['same_inputs_error'] = same_error
    if out_dir is not None:
        out_dir = Path(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        tmp = out_dir / f'.engine_parity_{stamp}.tmp'
        tmp.write_text(json.dumps(report, indent=1, default=str) + '\n')
        os.replace(tmp, out_dir / f'engine_parity_{stamp}.json')
    return report


def _plain(v):
    if isinstance(v, float) and math.isnan(v):
        return None
    return v if isinstance(v, (int, float, str, bool)) or v is None else str(v)
