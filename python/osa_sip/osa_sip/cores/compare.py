# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Replay compare: how a core would have done against the production core, day by day
(automate/osa_core.sh replay --core NAME --from YYYY-MM-DD --to YYYY-MM-DD).

For each weekday in the range, in a scratch folder (cores/<name>/var/compare/work/<day>/, never the real
roots), both sides are replayed the same way:
  lists    production: its archived lists of the day (and the days before, as the trader saw them).
           the core: when production's input snapshots of the day exist (snapshot.py), the core's own stages
           are re-run on each of them (a shadow run: the core's analyzer options, no market data calls) and
           its lists are written at the times production's were; days without snapshots (before they were
           recorded) replay the trader stage only, on production's lists ("trader only" in the report)
  trades   broker/replay.replay_day for each side with its own trade settings (production's paper profile,
           the core's trading profile), on the same 5 minute bars (fetched once per symbol and day and cached
           in cores/<name>/var/compare/bars/<day>/), with no ledger history on either side (the same AGBRF
           start)
The comparison per day and in total: the picks of each side and their overlap, trades, wins, net and the
difference, tagged side 'long'. Written to cores/<name>/var/compare/compare_<from>_<to>.csv and .html.
Days are independent (own work folder and bars cache), so they replay in parallel worker processes (jobs, default
min(4, cpus - 1), at nice 10); the rows always come out in day order and one failed day never stops the others.
"""

from __future__ import annotations

import datetime
import html
import concurrent.futures
import logging
import multiprocessing
import os
import pickle
import shutil
from pathlib import Path

import pandas as pd

from ..broker import replay
from ..broker.settings import MODE_FILES, TradeSettings, TradePaths
from ..var_paths import tree
from ..config import Paths
from .. import snapshot as snapshots
from . import registry

log = logging.getLogger('osa_sip.cores.compare')

COLUMNS = ['Day', 'Side', 'Mode', 'Snapshots', 'Prod_Picks', 'Core_Picks', 'Overlap', 'Prod_Only', 'Core_Only',
           'Prod_Trades', 'Prod_Wins', 'Prod_Net', 'Core_Trades', 'Core_Wins', 'Core_Net', 'Net_Diff']


def weekdays(first: datetime.date, last: datetime.date) -> list:
    out, day = [], first
    while day <= last:
        if day.weekday() < 5:
            out.append(day)
        day += datetime.timedelta(days=1)
    return out


def yahoo_fetch(day: datetime.date, now: datetime.datetime | None = None):
    """5 minute bars with extended hours (Alpaca SIP, Yahoo backup: within Yahoo's 60 day window)."""
    from ..marketdata import make_provider
    provider = make_provider(retries=3, wait=2.0, request_delay=1.0)
    age = ((now or datetime.datetime.now()).date() - day).days
    period = '1mo' if age <= 25 else '60d'
    return lambda symbol: provider.history(symbol, period, '5m', prepost=True)


def cached(fetch, folder: Path):
    """fetch(symbol) with each symbol's bars kept in folder (one download per symbol and day)."""
    folder.mkdir(parents=True, exist_ok=True)

    def get(symbol):
        path = folder / f"{symbol.replace('/', '_')}.pkl"
        if path.exists():
            return pickle.loads(path.read_bytes())
        bars = fetch(symbol)
        path.write_bytes(pickle.dumps(bars))
        return bars
    return get


def stage_production(main: Path, root: Path, day: datetime.date) -> list:
    """Copy production's archived lists of the day (and the days before) into a scratch root, times kept."""
    out = []
    for v in replay.list_versions(Paths(main).reports, day):
        target = Paths(root).archive / v.path.name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(v.path, target)
        os.utime(target, (v.written.timestamp(), v.written.timestamp()))
        out.append(v)
    return out


def day_snapshots(main: Path, day: datetime.date) -> list:
    return [f for f in snapshots.ready(Paths(main)) if f.name.startswith(day.strftime('%Y%m%d'))]


def shadow_lists(core: registry.Core, root: Path, folders: list, versions: list, runner=None) -> int:
    """Re-run the core's stages on each snapshot into root; each list it writes takes the write time of
    production's list of the same run (else the snapshot's time + 5 minutes). Returns the runs that worked."""
    from .. import cli
    runner = runner or cli.main
    written = {v.path.name: v.written for v in versions}
    ok = 0
    for folder in folders:
        argv = registry.analyzer_options(core.manifest) + [
            '--data-dir', str(root), '--snapshot', str(folder), '--no-charts', '--log-level', 'ERROR',
            '--keep-runs', '100000']
        rc = runner(argv)
        ok += rc in (0, 2)
        stamp = folder.name
        for path in Paths(root).archive.glob(f"sip_daytrade_top10*_{stamp}.csv"):
            when = written.get(path.name) or (datetime.datetime.strptime(stamp, snapshots.STAMP_FORMAT)
                                              + replay.WRITE_LAG)
            os.utime(path, (when.timestamp(), when.timestamp()))
    return ok


def picks(root: Path, day: datetime.date) -> set:
    out = set()
    for v in replay.list_versions(Paths(root).reports, day, days_before=0):
        if v.written.date() == day:
            try:
                out |= set(pd.read_csv(v.path)['Ticker'].dropna().astype(str))
            except (OSError, ValueError, KeyError):
                pass
    return out


def put_settings(source: Path, root: Path) -> None:
    """The trading profile (paper / virtual) a side replays with, copied into its scratch root."""
    target = root / 'trading' / MODE_FILES['paper']
    target.parent.mkdir(parents=True, exist_ok=True)
    if source.exists():
        shutil.copy2(source, target)


def compare_day(core: registry.Core, day: datetime.date, fetch, runner=None, work: Path | None = None) -> dict:
    main, croot = Path(core.main), Path(core.root)
    work = work or tree('compare', croot) / 'work' / day.isoformat()
    if work.exists():
        shutil.rmtree(work)
    prod, mine = work / 'production', work / 'core'
    versions = stage_production(main, prod, day)
    put_settings(TradePaths(main).mode_settings_file('paper'), prod)
    put_settings(TradePaths(croot).mode_settings_file('virtual'), mine)
    folders = day_snapshots(main, day)
    if folders:
        runs = shadow_lists(core, mine, folders, versions, runner)
        mode = 'stages' if runs else 'trader only (shadow runs failed)'
        if not runs:
            stage_production(main, mine, day)
    else:
        stage_production(main, mine, day)
        mode = 'trader only'
    bars = cached(fetch, tree('compare', croot) / 'bars' / day.isoformat())
    results = {}
    for side, root in (('prod', prod), ('core', mine)):
        settings = TradeSettings.load_for_mode(TradePaths(root), 'paper')
        results[side] = replay.replay_day(root, day, bars, mode='paper', settings=settings)
    p, c = picks(prod, day), picks(mine, day)
    pt, ct = results['prod'].total or {}, results['core'].total or {}
    row = {'Day': day.isoformat(), 'Side': 'long', 'Mode': mode, 'Snapshots': len(folders),
           'Prod_Picks': len(p), 'Core_Picks': len(c), 'Overlap': len(p & c),
           'Prod_Only': ' '.join(sorted(p - c)), 'Core_Only': ' '.join(sorted(c - p)),
           'Prod_Trades': pt.get('Trades', 0), 'Prod_Wins': pt.get('Wins', 0), 'Prod_Net': pt.get('Net', 0.0) or 0.0,
           'Core_Trades': ct.get('Trades', 0), 'Core_Wins': ct.get('Wins', 0), 'Core_Net': ct.get('Net', 0.0) or 0.0}
    row['Net_Diff'] = round(row['Core_Net'] - row['Prod_Net'], 2)
    return row


def render(core_name: str, frame: pd.DataFrame, first, last) -> str:
    head = ''.join(f"<th>{html.escape(c)}</th>" for c in frame.columns)
    body = ''.join('<tr>' + ''.join(f"<td>{html.escape(str(v))}</td>" for v in r) + '</tr>'
                   for r in frame.itertuples(index=False))
    return (f"<!doctype html><html><head><meta charset='utf-8'><title>Core {html.escape(core_name)} vs production"
            f"</title></head><body><h1>Core {html.escape(core_name)} vs production, {first} to {last}</h1>"
            f"<p>Replay of both sides on the same bars; 'trader only' days replay the trader on production's "
            f"lists (no input snapshots that day). Not financial advice.</p>"
            f"<table border='1' cellspacing='0' cellpadding='3'><tr>{head}</tr>{body}</table></body></html>")


def default_jobs() -> int:
    return max(1, min(4, (os.cpu_count() or 1) - 1))


def failed_row(day: datetime.date, error) -> dict:
    return {'Day': day.isoformat(), 'Side': 'long', 'Mode': f"failed: {error}"}


# what the worker processes replay with: set before the pool forks, so the fetch / runner callables
# (closures in the tests) never have to be pickled; only the day goes to a worker and its row comes back
_JOB = {}


def _nice():
    try:
        os.nice(10)
    except OSError:
        pass


def _one_day(day: datetime.date) -> dict:
    core, fetch_for, runner = _JOB['core'], _JOB['fetch_for'], _JOB['runner']
    try:
        return compare_day(core, day, fetch_for(day), runner)
    except Exception as error:      # noqa: BLE001 - one bad day never stops the comparison
        log.exception("compare %s failed: %s", day, error)
        return failed_row(day, error)


def replay_days(core: registry.Core, days: list, fetch_for, runner=None, jobs: int = 1) -> list:
    """One row per day, in day order; jobs > 1 replays the days in that many forked worker processes."""
    _JOB.update(core=core, fetch_for=fetch_for, runner=runner)
    jobs = max(1, min(int(jobs), len(days)))
    if jobs == 1:
        return [_one_day(day) for day in days]
    rows = {}
    with concurrent.futures.ProcessPoolExecutor(max_workers=jobs, mp_context=multiprocessing.get_context('fork'),
                                                initializer=_nice) as pool:
        futures = {pool.submit(_one_day, day): day for day in days}
        for future in concurrent.futures.as_completed(futures):
            day = futures[future]
            try:
                rows[day] = future.result()
            except Exception as error:  # noqa: BLE001 - a worker that died (a crash, not an exception)
                log.error("compare %s failed: %s", day, error)
                rows[day] = failed_row(day, error)
    return [rows[day] for day in days]


def run(core: registry.Core, first: datetime.date, last: datetime.date, fetch_for=None, runner=None,
        jobs: int | None = None) -> tuple:
    """Compare every weekday from first to last; returns (frame, csv path, html path)."""
    if core.production:
        raise registry.CoreError(f"{core.name} is the production core: compare a dev core against it")
    fetch_for = fetch_for or yahoo_fetch
    rows = replay_days(core, weekdays(first, last), fetch_for, runner, default_jobs() if jobs is None else jobs)
    frame = pd.DataFrame(rows, columns=COLUMNS)
    if not frame.empty:
        nums = ['Prod_Trades', 'Prod_Wins', 'Prod_Net', 'Core_Trades', 'Core_Wins', 'Core_Net', 'Net_Diff']
        total = {c: frame[c].fillna(0).sum() for c in nums}
        total.update(Day='TOTAL', Side='long', Mode='')
        frame = pd.concat([frame, pd.DataFrame([total])], ignore_index=True)[COLUMNS]
    out = tree('compare', core.root)
    out.mkdir(parents=True, exist_ok=True)
    csv_path = out / f"compare_{first:%Y%m%d}_{last:%Y%m%d}.csv"
    html_path = csv_path.with_suffix('.html')
    frame.round(2).to_csv(csv_path, index=False)
    html_path.write_text(render(core.name, frame.round(2), first, last))
    return frame, csv_path, html_path
