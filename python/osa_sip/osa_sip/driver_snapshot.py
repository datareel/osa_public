# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Input snapshots from the C++ SIP driver's runs (osa_prod cpp/bin/osa_sip_driver; dev side only).

Since 11/18 10:40 ET the production SIP runs come from osa_prod's C++ driver, which writes no input snapshot
(screeners/sip/reports/archive/inputs/<stamp>/snapshot.pkl.gz: a pandas pickle, a Python format). The dev cores'
shadow runs, the replays and the parity tools read those snapshots, so this job builds one from each published
driver run folder ($OSAvar/osa_sip_run_cpp/driver/<stamp>: the run inputs folder osa_sip_run published from, the
gather's summary, the daily bar symbols):

  history        every bars.jsonl request as the frame the provider returned (source from bar_sources.json, the
                 failed ones from bar_errors.json as DataError); the quote store's fallback bars are left out (the
                 export adds them, as for a Python snapshot)
  ticker_fields  info: the Finviz profile table row the gather used (profile_source.info_row; none when the table
                 has no row: the C++ gather runs no fallback feed); news: the news database items for the symbol
                 published by the run's time, with the run's direct fetch (news_stack/<SYM>.json) joined for a
                 symbol the news manager does not cover, as NewsStackProvider answered
  the rest       meta.json (time, phase, settings, tickers), universe / gainers (the screens' CSVs), news_hot,
                 picks; symbols = the daily bar symbols (the run's select)

    python3 -m osa_sip.driver_snapshot [--data DIR] [--stamp S] [--all]   (cron: every minute, the new runs)
"""

from __future__ import annotations

import argparse
import datetime
import json
import logging
import os
import sys
from pathlib import Path

log = logging.getLogger('osa_sip.driver_snapshot')


def _frame(lines: list, interval: str, source: str, naive: bool | None):
    from .cpp_fetch import frame_from_lines
    df = frame_from_lines([{**x, 'v': x.get('v') or 0} for x in lines], interval)
    if interval.endswith('d') and naive is False and df.index.tz is None:
        df.index = df.index.tz_localize('America/New_York')
    df.attrs['source'] = source or 'alpaca_sip'
    df.attrs['fallback'] = ''
    return df


def _profile_rows(table: str) -> dict:
    import pandas as pd
    from .profile_source import info_row
    if not table or not Path(table).exists():
        return {}
    df = pd.read_csv(table, keep_default_na=False, na_values=[''], dtype=str)
    rows = {}
    for rec in df.to_dict('records'):
        sym = str(rec.get('Ticker') or '').strip().upper()
        if sym and sym not in rows:
            rows[sym] = info_row(rec)
    return rows


def _news(symbol: str, data: Path, cache: Path, now_utc: str, covered: bool) -> list:
    from osa_news.reader import news_for
    from .news_source import NEWS_DAYS, as_yahoo, mark
    items = [i for i in news_for(symbol, days=NEWS_DAYS, data=data) if (i.get('time') or '') <= now_utc]
    if not covered:
        f = cache / 'news_stack' / f"{symbol}.json"
        try:
            fetched = json.loads(f.read_text()).get('value') or []
        except (OSError, ValueError):
            fetched = []
        seen = {i.get('id') for i in items}
        items = items + [i for i in fetched if i.get('id') not in seen]
    return mark(symbol, as_yahoo(items))


def build(work: Path, data: Path) -> dict:
    from . import news_source  # noqa: F401 - puts python/osa_news on sys.path
    import pandas as pd
    from .cpp_fetch import _read_frame
    from .marketdata import DataError
    from .snapshot import VERSION
    inp = work / 'inputs'
    meta = json.loads((inp / 'meta.json').read_text())
    now = datetime.datetime.fromisoformat(meta['now'])
    gather = json.loads((work / 'gather.json').read_text()) if (work / 'gather.json').exists() else {}
    sources = json.loads((inp / 'bar_sources.json').read_text())
    naive = json.loads((inp / 'bar_naive.json').read_text()) if (inp / 'bar_naive.json').exists() else {}
    errors = json.loads((inp / 'bar_errors.json').read_text())
    groups: dict = {}
    for line in (inp / 'bars.jsonl').read_text().splitlines():
        if not line.strip():
            continue
        x = json.loads(line)
        if x['p'] == 'finviz':
            continue
        groups.setdefault((x['s'], x['p'], x['i']), []).append(x)
    history = {}
    for (s, p, i), lines in groups.items():
        k = f"{s}|{p}|{i}"
        history[(s, p, i, not i.endswith('d'))] = ('ok', _frame(lines, i, sources.get(k, ''), naive.get(k)))
    for s, errs in errors.items():
        for key, text in errs.items():
            p, i, pp = key.split('|')
            history.setdefault((s, p, i, pp == '1'), ('error', DataError(text)))
    sym_file = work / 'symbols_1d.txt'
    symbols = [s for s in sym_file.read_text().split() if s] if sym_file.exists() else list(json.loads((inp / 'inputs.json').read_text()))
    st = meta.get('settings') or {}
    short = set(gather.get('short_daily_bars') or [])
    entries = json.loads((inp / 'inputs.json').read_text())
    table = gather.get('profile_table') or ''
    profile = gather.get('profile')
    if not gather:                          # a run before gather.json (11/18 10:56): the switch and the table of its time
        from .config import Paths
        from .profile_source import mode
        from .universe import latest_finviz_file
        profile = mode(None, paths=Paths(data))
        epoch = (now if now.tzinfo else now.astimezone()).timestamp()
        f = latest_finviz_file(Paths(data).market_data, 'profile', float(st.get('finviz_max_age', 0.5)), epoch)
        table = str(f) if f else ''
    infos = _profile_rows(table) if profile == 'finviz' else {}
    from osa_news.reader import Coverage
    from .datacache import cache_dir
    from .config import Paths
    cov = Coverage(str(data), now=(now if now.tzinfo else now.astimezone()).timestamp())
    cache = cache_dir(Paths(data))
    now_utc = (now if now.tzinfo else now.astimezone()).astimezone(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    min_bars = int(st.get('min_bars', 60))
    fields = {}
    for s in entries:
        if s in short:
            continue
        hit = history.get((s, st.get('history', '1y'), '1d', False))
        if not hit or hit[0] != 'ok' or len(hit[1]) < min_bars:
            continue
        try:
            covered = cov.covered(s)
        except Exception:               # noqa: BLE001
            covered = True
        fields[s] = {'info': ('ok', dict(infos.get(s.upper(), {}))), 'news': ('ok', _news(s, data, cache, now_utc, covered))}
    universe = _read_frame(inp / 'universe.csv', inp / 'universe_dtypes.json')
    gainers = _read_frame(inp / 'gainers.csv', inp / 'gainers_dtypes.json')
    return {'version': VERSION, 'side': 'long', 'now': now, 'phase': meta.get('phase') or '', 'settings': st,
            'universe': universe if universe is not None else pd.DataFrame(),
            'gainers': gainers if gainers is not None else pd.DataFrame(),
            'symbols': symbols, 'tickers': list(meta.get('tickers') or []), 'history': history, 'ticker_fields': fields,
            'news_hot': json.loads((inp / 'news_hot.json').read_text()), 'picks': json.loads((inp / 'picks.json').read_text())}


def pending(data: Path, all_runs: bool = False) -> list:
    """The published driver runs without a snapshot (newest last); only today's unless all_runs."""
    from .config import Paths
    from .snapshot import inputs_dir
    root = data / 'var' / 'osa_sip_run_cpp' / 'driver'
    done = inputs_dir(Paths(data))
    today = datetime.date.today().strftime('%Y%m%d')
    out = []
    for w in sorted(root.iterdir()) if root.is_dir() else []:
        if not (w / 'out' / 'lists.json').exists() or (done / w.name / 'READY').exists():
            continue
        if not all_runs and not w.name.startswith(today):
            continue
        out.append(w)
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog='python3 -m osa_sip.driver_snapshot')
    ap.add_argument('--data', default=None)
    ap.add_argument('--stamp', action='append', default=[])
    ap.add_argument('--all', action='store_true', help="every published run in the driver folder, not today's only")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)-7s [%(name)s] %(message)s',
                        datefmt='%Y-%m-%d %H:%M:%S')
    from .config import Paths
    from .snapshot import write
    data = Path(a.data or os.environ.get('OSA_DATA') or os.environ.get('OSAdata') or '~/osa_data').expanduser()
    root = data / 'var' / 'osa_sip_run_cpp' / 'driver'
    works = [root / s for s in a.stamp] if a.stamp else pending(data, a.all)
    rc = 0
    for w in works:
        try:
            snap = build(w, data)
            folder = write(Paths(data), w.name, snap)
            log.info("snapshot %s: %s (%d history, %d tickers)", w.name, folder, len(snap['history']), len(snap['ticker_fields']))
            if folder is None:
                rc = 1
        except Exception as error:      # noqa: BLE001 - the next run tries again
            log.exception("snapshot %s failed: %s", w.name, error)
            rc = 1
    return rc


if __name__ == '__main__':
    sys.exit(main())
