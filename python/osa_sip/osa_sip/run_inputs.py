# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The run inputs folder of the C++ SIP run (cpp/osa_sip_run, docs/automation/osa_sip_run_cpp.md): every input of one
SIP run as plain files, so the C++ run reads files only (no Python objects, no network).

    meta.json        stamp, now (local US Eastern, ISO), phase, the requested tickers, the run's settings
    universe.csv     the pre-screened universe (pandas to_csv: floats round-trip exactly, NaN empty); universe_dtypes.json
    gainers.csv      the session's gainers screen (same format); gainers_dtypes.json
    news_hot.json    the news hot list entries the run read
    picks.json       the hot picks active at the run's time (picks.py: every side and session; the run chooses)
    bars.jsonl       the bars the run read, as feed lines: {"k":"d","s","d","o","h","l","c","v","f":1} daily,
                     {"k":"m","s","ts",...} intraday (ts = bar start, UTC seconds); one "p"/"i" pair per line names
                     the request (period, interval) so a run can tell a 1y daily answer from a 5d one
    bar_errors.json  {symbol: {"<period>|<interval>|<prepost>": error text}} for requests that failed
    bar_sources.json {"SYM|period|interval": the frame's source (alpaca_sip, yahoo)} for every request that answered,
                     an empty answer too (a request missing here failed or was never made); the Finviz quote-store
                     fallback bars (quotes.finviz_bars) of every symbol whose intraday request failed or came back
                     empty are lines with "p": "finviz", keyed "SYM|finviz|<interval>" = 'finviz' or
                     'finviz (extrapolated)'
    corrections.json the SIP regression corrections in effect at the run's time (regression.sip_corrections: the fit
                     of that time from the history copies, the human override applied), plus sip_caps; {} = none
    inputs.json      {symbol: the profile and news fields the analysis reads (engine.inputs_entry), plus
                     news_newest_ns (newest News-type headline, UTC ns; news_naive: wall ns, aged against now_wall_ns), news_sources, news_rating (the run's
                     News_* columns), earnings_ts, tam_report (the TAM report link or '')}; meta.json has now_ns

export_snapshot() writes it from a production run's input snapshot (snapshot.py), for the parity tool
(run_parity.py): the C++ run then sees exactly what the Python run saw.

The lean export (export_snapshot(lean=True); inputs_cpp.lean_export, the switch py_export.<core>): every file but
inputs.json and corrections.json (LEAN_SKIPS: the per-symbol profile / news fields and the regression corrections,
the slow part). It is only for a production publish whose C++ inputs gather builds those two files itself and reads
only the screens and the bars of the Python folder; complete_export() writes the two files into the same folder,
byte for byte what the full export writes, when the C++ gather fails and the Python folder is published instead.

    python3 -m osa_sip.run_inputs SNAPSHOT_DIR OUT_DIR
"""

from __future__ import annotations

import datetime
import json
import math
import os
import sys
from pathlib import Path

import pandas as pd

from . import snapshot as snapshot_mod

FILES = ('meta.json', 'universe.csv', 'gainers.csv', 'news_hot.json', 'picks.json', 'bars.jsonl', 'bar_errors.json', 'bar_sources.json',
         'bar_naive.json', 'corrections.json', 'inputs.json')
ET = 'America/New_York'
LEAN_SKIPS = ('inputs.json', 'corrections.json')     # what a lean export leaves out (complete_export writes them)


def _ns(ts) -> int | None:
    t = pd.Timestamp(ts)
    if t is pd.NaT or t != t:
        return None
    t = t.tz_localize(ET) if t.tzinfo is None else t
    return int(t.value)


def news_fields(news) -> dict:
    """pipeline.news_columns' inputs: the newest News-type headline (UTC ns), the APIs and the rating."""
    from .pipeline import news_columns
    cols = news_columns(news, pd.Timestamp('2000-01-01'))       # sources and rating do not depend on now
    rows = news[news['Type'] == 'News'] if news is not None and not news.empty and 'Type' in news.columns else None
    newest = rows['Timestamp'].max() if rows is not None and not rows.empty else None
    out = {'news_newest_ns': None, 'news_naive': False, 'news_sources': cols['News_Sources'],
           'news_rating': cols['News_Rating']}
    if newest is not None and newest == newest:
        t = pd.Timestamp(newest)
        # a naive newest (news read with the tz of naive daily bars) is aged in US Eastern wall time, as
        # news_columns does: its ns as if UTC, against meta's now_wall_ns
        out.update(news_newest_ns=int(t.value), news_naive=t.tzinfo is None)
    return out


def ticker_entry(provider, symbol: str, news_days: int, all_stocks: Path | None = None, tz=ET) -> dict:
    """One symbol's inputs.json entry, read as pipeline.analyze_ticker reads them (tz: its daily bars' index tz,
    which analyze_ticker hands get_catalysts)."""
    from . import engine
    from .catalysts import empty_catalysts, get_catalysts
    ticker = provider.ticker(symbol)
    try:
        info = ticker.info or {}
    except Exception:       # noqa: BLE001 - as analyze_ticker: no profile
        info = {}
    try:
        news, _ = get_catalysts(ticker, tz, news_days, 0, analyst=False, calendar=False)
    except Exception:       # noqa: BLE001
        news = empty_catalysts()
    out = engine.inputs_entry(info, news)
    out.update(news_fields(news))
    # the mention-only items (news_source.mark 'context': another company's story naming the ticker): context, not scored
    from .news_source import context_count
    try:
        out['news_context_count'] = context_count(ticker.news)
    except Exception:       # noqa: BLE001 - as get_catalysts: no news
        out['news_context_count'] = 0
    out['earnings_ts'] = info.get('earningsTimestamp') or info.get('earningsTimestampStart')
    name = symbol.replace('^', 'IDX_')
    out['tam_report'] = (f"all_stocks/{name}/{name}.html" if all_stocks is not None
                         and (Path(all_stocks) / name / f"{name}.html").exists() else '')
    return out


def _jsonable(value):
    if isinstance(value, (datetime.datetime, datetime.date)):
        return value.isoformat()
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, (set, tuple)):
        return list(value)
    return str(value)


def _frame_csv(frame, path: Path) -> None:
    """The frame as CSV and its dtypes (<name>_dtypes.json: the C++ run rounds the float columns as pandas does)."""
    if frame is None or not isinstance(frame, pd.DataFrame):
        frame = pd.DataFrame()
    frame.to_csv(path, index=False)
    path.with_name(path.stem + '_dtypes.json').write_text(json.dumps({str(c): str(t) for c, t in frame.dtypes.items()}) + '\n')


def bar_lines(symbol: str, period, interval: str, frame) -> list[str]:
    out = []
    if frame is None or getattr(frame, 'empty', True):
        return out
    minute = not str(interval).endswith('d')
    for ix, r in zip(frame.index, frame[['Open', 'High', 'Low', 'Close', 'Volume']].itertuples(index=False)):
        vals = [float(x) if x == x else None for x in r]
        line = {'k': 'm' if minute else 'd', 's': symbol}
        t = pd.Timestamp(ix)
        if minute:
            t = t.tz_localize('America/New_York') if t.tzinfo is None else t
            line['ts'] = int(t.timestamp())
        else:
            line['d'] = t.strftime('%Y-%m-%d')
        line.update({'o': vals[0], 'h': vals[1], 'l': vals[2], 'c': vals[3], 'v': vals[4], 'f': 1,
                     'p': period, 'i': interval})
        out.append(json.dumps(line))
    return out


def corrections_at(data_dir, now: datetime.datetime, env=None) -> dict:
    """regression.sip_corrections as a run at `now` saw it: the fit then in effect (the newest history copy written
    at or before now, else the current file), the human override applied; plus sip_caps (the code's caps)."""
    from .regression import apply as regression, human, store
    from .regression.sip_model import CAPS
    if not regression.enabled(env):
        return {}
    o = human.load('sip', data_dir)
    if not o.apply:
        return {}
    if o.freeze:
        path = store.override_file('sip', 'frozen.json', data_dir)
    else:
        current = store.corrections_file('sip', data_dir)
        stamp = now.strftime('%Y%m%d_%H%M%S')
        older = sorted(p for p in (current.parent / 'history').glob('*.json') if p.stem <= stamp)
        path = older[-1] if older else current
    doc, why = store.read_path(path, 'sip', now)
    if why:
        return {}
    note = o.note()
    doc = human.scale_sip(doc, o)
    if note:
        doc['human'] = note
    return {**doc, 'sip_caps': dict(CAPS)}


def write(out: Path, now: datetime.datetime, phase: str, stamp: str, tickers, settings: dict, universe, gainers,
          news_hot, history: dict, inputs: dict | None = None, corrections: dict | None = None, picks=None,
          lean: bool = False) -> Path:
    """history: {(symbol, period, interval, prepost): ('ok', frame) | ('error', exception)}; inputs: inputs.json.
    lean: inputs.json and corrections.json are not written (LEAN_SKIPS; write_scored writes them)."""
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    from .config import settings_record          # no secrets (the Finviz token) in a run inputs folder
    meta = {'stamp': stamp, 'now': now.isoformat(), 'now_ns': _ns(now), 'now_wall_ns': int(pd.Timestamp(now).value),
            'phase': phase, 'tickers': list(tickers or []),
            'settings': settings_record(settings)}
    regime = meta['settings'].get('market_regime')         # the shared market regime (market_regime.py), as recorded
    if regime:
        meta['market_regime'] = regime
    if not lean:
        write_scored(out, inputs, corrections)
    (out / 'meta.json').write_text(json.dumps(meta, indent=1, default=_jsonable) + '\n')
    _frame_csv(universe, out / 'universe.csv')
    _frame_csv(gainers, out / 'gainers.csv')
    (out / 'news_hot.json').write_text(json.dumps(list(news_hot or []), default=_jsonable) + '\n')
    (out / 'picks.json').write_text(json.dumps(list(picks or []), default=_jsonable) + '\n')
    lines, errors, sources, naive = [], {}, {}, {}
    for (symbol, period, interval, prepost), (kind, value) in history.items():
        if kind == 'error':
            errors.setdefault(symbol, {})[f"{period}|{interval}|{int(bool(prepost))}"] = str(value)
        elif value is not None:
            lines += bar_lines(symbol, period, interval, value)
            sources[f"{symbol}|{period}|{interval}"] = getattr(value, 'attrs', {}).get('source') or ''
            if str(interval).endswith('d') and not getattr(value, 'empty', True):
                # the daily frame's index is naive or not (the news is read in its tz): the source alone does not
                # say it (11/05 10:00 SOXL: Yahoo bars after an Alpaca timeout came back naive)
                naive[f"{symbol}|{period}|{interval}"] = getattr(value.index, 'tz', None) is None
    (out / 'bar_sources.json').write_text(json.dumps(sources) + '\n')
    (out / 'bar_naive.json').write_text(json.dumps(naive) + '\n')
    tmp = out / '.bars.jsonl.tmp'
    tmp.write_text('\n'.join(lines) + ('\n' if lines else ''))
    os.replace(tmp, out / 'bars.jsonl')
    (out / 'bar_errors.json').write_text(json.dumps(errors, indent=1) + '\n')
    return out


def write_scored(out: Path, inputs: dict | None, corrections: dict | None) -> None:
    """inputs.json and corrections.json (LEAN_SKIPS) of a run inputs folder."""
    out = Path(out)
    (out / 'inputs.json').write_text(json.dumps(inputs or {}, default=_jsonable) + '\n')
    (out / 'corrections.json').write_text(json.dumps(corrections or {}, default=_jsonable) + '\n')


def ticker_inputs(snap: dict, all_stocks: Path | None = None) -> dict:
    """inputs.json of a snapshot: each symbol's profile and news fields (ticker_entry), as the analysis reads them."""
    provider = snapshot_mod.SnapshotProvider(snap)
    st = snap.get('settings') or {}
    news_days, history = st.get('news_days', 3), st.get('history', '1y')
    inputs = {}
    for symbol in snap.get('symbols') or []:
        try:
            df = provider.history(symbol, history, '1d')
        except Exception:       # noqa: BLE001 - no daily bars: the run fails the symbol before it reads inputs
            continue
        try:
            inputs[symbol] = ticker_entry(provider, symbol, news_days, all_stocks, tz=df.index.tz)
        except Exception:       # noqa: BLE001 - a symbol without inputs is scored on none (as the run would fail it)
            continue
    return inputs


def is_lean(folder: Path) -> bool:
    """A lean export (inputs.json / corrections.json not written yet): never publish from it as is."""
    return any(not (Path(folder) / n).exists() for n in LEAN_SKIPS)


def complete_export(snap_or_dir, folder: Path, all_stocks: Path | None = None, data_dir: Path | None = None) -> Path:
    """The two files a lean export left out, written into its folder: then the folder is the full export's, byte for
    byte (the same ticker_inputs / corrections_at calls on the same snapshot)."""
    snap = snapshot_mod.load(snap_or_dir) if not isinstance(snap_or_dir, dict) else snap_or_dir
    write_scored(folder, ticker_inputs(snap, all_stocks),
                 corrections_at(data_dir, snap['now']) if data_dir is not None else {})
    return Path(folder)


def finviz_fallback(snap: dict, data_dir: Path | None) -> dict:
    """{(symbol, 'finviz', interval, True): ('ok', frame)} and their sources: the quote-store bars the run falls back
    to (quotes.resolve_bars, bars_source auto) for each intraday request that failed or came back empty."""
    from .config import Paths, Settings
    from .quotes import _interval_min, finviz_bars
    st = snap.get('settings') or {}
    if data_dir is None or st.get('bars_source', 'auto') not in ('auto', 'finviz'):
        return {}, {}
    period, interval = st.get('intraday_period', '5d'), st.get('intraday_interval', '5m')
    hist = snap.get('history') or {}
    out, src = {}, {}
    paths = Paths(Path(data_dir))
    for (symbol, p, i, prepost), (kind, value) in list(hist.items()):
        if p != period or i != interval or not prepost:
            continue
        if kind == 'ok' and value is not None and not getattr(value, 'empty', True) and st.get('bars_source', 'auto') != 'finviz':
            continue
        try:
            bars, extrap = finviz_bars(paths, symbol, snap['now'], Settings(), days=1, interval_min=_interval_min(interval))
        except Exception:       # noqa: BLE001 - no quote store bars: the pick gets none, as the run
            continue
        if bars is not None and not bars.empty:
            out[(symbol, 'finviz', interval, True)] = ('ok', bars)
            src[f"{symbol}|finviz|{interval}"] = 'finviz (extrapolated)' if extrap else 'finviz'
    return out, src


def export_snapshot(snap_or_dir, out: Path, all_stocks: Path | None = None, data_dir: Path | None = None,
                    settings: dict | None = None, lean: bool = False) -> Path:
    """all_stocks: where the TAM reports are (TAM_Report links); None = no links. data_dir: the OSA data folder
    whose regression corrections apply (None = none). settings: the run's settings in place of the snapshot's (a
    dev core's own, for its promotion check). lean: no inputs.json / corrections.json (complete_export adds them)."""
    snap = snapshot_mod.load(snap_or_dir) if not isinstance(snap_or_dir, dict) else snap_or_dir
    stamp = snap['now'].strftime(snapshot_mod.STAMP_FORMAT)
    inputs = None if lean else ticker_inputs(snap, all_stocks)
    fv, fv_src = finviz_fallback(snap, data_dir)
    corrections = None if lean else (corrections_at(data_dir, snap['now']) if data_dir is not None else {})
    folder = write(out, snap['now'], snap['phase'], stamp, snap.get('tickers'), settings or snap.get('settings') or {},
                   snap.get('universe'), snap.get('gainers'), snap.get('news_hot'), {**(snap.get('history') or {}), **fv},
                   inputs, corrections, snap.get('picks'), lean=lean)
    if fv_src:                                  # the quote-store bars' own source names (extrapolated or not)
        srcs = json.loads((folder / 'bar_sources.json').read_text())
        srcs.update(fv_src)
        (folder / 'bar_sources.json').write_text(json.dumps(srcs) + '\n')
    return folder


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 2:
        print(__doc__.strip().splitlines()[-1].strip())
        return 64
    print(export_snapshot(Path(argv[0]), Path(argv[1])))
    return 0


if __name__ == '__main__':
    sys.exit(main())
