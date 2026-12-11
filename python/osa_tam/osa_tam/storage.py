# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Files under ~/osa_data:

  logs/osa_tam.log, logs/run_<stamp>.log
  all_stocks/<TICKER>/<TICKER>.html                    latest report, stand-alone page
  all_stocks/<TICKER>/<TICKER>.inc.html                latest report, include fragment for PHP pages
  all_stocks/<TICKER>/<TICKER>_report_<stamp>.html     report of each run (stand-alone page)
  all_stocks/<TICKER>/<TICKER>_<kind>_<stamp>.csv      bars, summary, options, gamma_by_strike, catalysts
  all_stocks/<TICKER>/<TICKER>_<kind>_<stamp>.png      trend and gamma charts
  all_stocks/summary_reports/all_stocks_summary.csv    newest row of every ticker, most bullish first
  all_stocks/summary_reports/all_stocks_summary.html   sortable summary, stand-alone page
  all_stocks/summary_reports/all_stocks_summary.inc.html   sortable summary, include fragment
  all_stocks/css/osa_trend.css                          stylesheet of every page and fragment
  all_stocks/summary_reports/all_stocks_summary_<stamp>.csv   tickers of each run

Every file is written to a temporary name first and then renamed, so the web pages
never read a half written file.
"""

from __future__ import annotations

import contextlib
import logging
import os
import re
import tempfile
from pathlib import Path

import numpy as np
import pandas as pd

from .config import SUMMARY_CSV, Paths, ticker_dir_name

log = logging.getLogger('osa_tam.storage')
STAMP_RE = re.compile(r'_(\d{8}_\d{6})\.(csv|png|html)$')


def atomic_write_text(path: Path, text: str) -> Path:
    if is_public(path) and Path(path).suffix.lower() in ('.html', '.htm', '.json', '.csv', '.txt', '.md'):
        text = public_text(text, path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f'.{path.name}.', dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8', newline='') as handle:
            handle.write(text)
        os.chmod(tmp, 0o644)   # readable by the web server
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise
    return path


# News never goes to the public website (design rule 2026-11-01: "on the public web site we cannot republish any of the
# news or news headlines. That stays internal to our CPP and Python GUIs"; later: no news wording at all, the public
# rows show technical reasons only). A file written anywhere but an archive, proc/ or var/ folder (internal, never
# uploaded) is public: a CSV loses every column named for news / headlines / articles, its news catalyst rows, and any
# cell part (a '; ' list item) carrying those words or a news rating code; every public text file is checked
# (public_text) and the card markup uses <div>, not <article>. The desktop apps keep everything.
PUBLIC_BANNED = re.compile(r'(?i)(?<![a-z])(news|headlines?|articles?)|up_lot|up_little|down_little|down_lot'
                           r'|dumped|explode|surge|(?<![a-z])sources?:')       # 'source:' = a catalyst's source
NEWS_TEXT_COLUMNS = ('Latest_News', 'News_Hot_Title', 'Latest_Catalyst', 'News_Title', 'Headline', 'News_Summary',
                     'News_URL')


def _pick(new: Path, old: Path) -> Path:
    """new when it exists, else old when that exists, else new (osa_sip/var_paths.py pick)."""
    return new if new.exists() or not old.exists() else old


def is_public(path) -> bool:
    parts = Path(path).parts
    if {'archive', 'proc'} & set(parts):
        return False
    # an OSA var/ folder (<data>/var/..., var/internal since 2026-11-02n) is internal; the system's /var (e.g.
    # /var/www) is not
    return not any(p == 'var' and not (i == 1 and parts[0] == '/') for i, p in enumerate(parts))


def internal_twin(path) -> Path | None:
    """The full (internal) copy of a public file: <root>/var/internal/<its path under root>, e.g.
    ~/osa_data/var/internal/screeners/sip/reports/sip_daytrade_top10.csv. The trader, the GUIs and the tests read
    it; it is never uploaded. None for a path outside the public folders."""
    parts = Path(path).parts
    for i, part in enumerate(parts):
        if part in ('screeners', 'profiles') or (part == 'data' and parts[i + 1:i + 2] == ('fam',)):
            root = Path(*parts[:i])           # var/internal; proc/internal until the 2026-11-02n migration
            return _pick(root / 'var' / 'internal', root / 'proc' / 'internal') / Path(*parts[i:])
    return None


def full_path(path) -> Path:
    """The file to read for internal use: its internal twin when that is there, else the file itself."""
    twin = internal_twin(path)
    return twin if twin is not None and twin.exists() else Path(path)


def public_cell(value):
    """A text cell without the banned words: the '; ' list items that carry one are left out."""
    if not isinstance(value, str) or not PUBLIC_BANNED.search(value):
        return value
    return '; '.join(p for p in value.split('; ') if not PUBLIC_BANNED.search(p))


def public_frame(df: pd.DataFrame) -> pd.DataFrame:
    """The frame for a public file: no news columns, no news catalyst rows, no banned words in its text cells."""
    drop = [c for c in df.columns if PUBLIC_BANNED.search(str(c))]
    if drop:
        df = df.drop(columns=drop)
    df = df.copy()
    if 'Type' in df.columns:
        df = df[~df['Type'].astype(str).str.lower().str.startswith('news')]
    for c in df.columns:
        if df[c].dtype == object or pd.api.types.is_string_dtype(df[c]):
            df[c] = df[c].map(public_cell)
    return df


def public_text(text: str, path) -> str:
    """A public text file's content: <article> card markup as <div>; any banned word left is logged (and raises
    with OSA_PUBLIC_STRICT=1, the tests), never silently published."""
    text = re.sub(r'<(/?)article\b', r'<\1div', text)
    hit = PUBLIC_BANNED.search(text)
    if hit:
        where = text[max(0, hit.start() - 40):hit.end() + 40].replace('\n', ' ')
        if os.environ.get('OSA_PUBLIC_STRICT') == '1':
            raise ValueError(f"public file {path}: '{hit.group(0)}' in ...{where}...")
        log.warning("public file %s: '%s' in ...%s...", path, hit.group(0), where)
    return text


def atomic_write_csv(df: pd.DataFrame, path: Path) -> Path:
    if is_public(path):                     # archives, proc/ and var/ are internal: kept whole
        twin = internal_twin(path)
        if twin is not None:                # the whole frame for the trader / GUIs, never uploaded
            twin.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_text(twin, df.to_csv(index=False, lineterminator='\n'))
        df = public_frame(df)
    return atomic_write_text(path, df.to_csv(index=False, lineterminator='\n'))


def ticker_file(paths: Paths, symbol: str, kind: str, stamp: str, ext: str) -> Path:
    name = ticker_dir_name(symbol)
    return paths.ticker(symbol) / f"{name}_{kind}_{stamp}.{ext}"


def latest_page(paths: Paths, symbol: str) -> Path:
    name = ticker_dir_name(symbol)
    return paths.ticker(symbol) / f"{name}.html"


def latest_fragment(paths: Paths, symbol: str) -> Path:
    name = ticker_dir_name(symbol)
    return paths.ticker(symbol) / f"{name}.inc.html"


@contextlib.contextmanager
def run_lock(root: Path):
    """Stops two runs writing the same files at the same time. Raises BlockingIOError if busy."""
    root.mkdir(parents=True, exist_ok=True)
    lock_path = root / '.osa_tam.lock'
    handle = open(lock_path, 'a+')
    try:
        try:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except ImportError:   # Windows: no advisory locks, run unlocked
            pass
        handle.seek(0)
        handle.truncate()
        handle.write(str(os.getpid()))
        handle.flush()
        yield lock_path
    finally:
        handle.close()


def prune_runs(directory: Path, keep: int, store: Path | None = None) -> int:
    """
    Keeps the files of the newest `keep` run stamps in `directory`; the files of older runs are
    MOVED to `store` (default directory/'archive') instead of being deleted, so the full run
    history is kept off the website - the uploads exclude any 'archive' folder - and nothing is
    lost. Returns the number of files moved. osa_archive.sh later trims and ages these by date.
    """
    if keep <= 0 or not directory.is_dir():
        return 0
    store = store if store is not None else directory / 'archive'
    by_stamp: dict[str, list[Path]] = {}
    for path in directory.iterdir():
        m = STAMP_RE.search(path.name)
        if m and path.is_file():
            by_stamp.setdefault(m.group(1), []).append(path)
    old_stamps = sorted(by_stamp)[:-keep]
    if old_stamps:
        store.mkdir(parents=True, exist_ok=True)
    moved = 0
    for stamp in old_stamps:
        for path in by_stamp[stamp]:
            try:
                os.replace(path, store / path.name)
                moved += 1
            except OSError as error:
                log.warning("could not archive %s: %s", path, error)
    return moved


def merge_summary(paths: Paths, rows: list[dict], replace: bool = False) -> pd.DataFrame:
    """
    Combines this run's rows with the existing all-stocks summary: a ticker analyzed now
    replaces its old row; tickers from earlier runs stay unless replace=True or their
    report page is gone. Sorted most bullish first with a Rank column.
    """
    new = pd.DataFrame(rows)
    summary_path = paths.summary / SUMMARY_CSV
    frames = [new]
    if not replace and summary_path.exists():
        try:
            old = pd.read_csv(summary_path, dtype={'Ticker': str}, keep_default_na=False, na_values=[''])
            old = old[~old['Ticker'].isin(set(new['Ticker']))] if 'Ticker' in old else old.iloc[0:0]
            if 'Ticker' in old:
                old = old[old['Ticker'].map(lambda t: latest_page(paths, str(t)).exists())]
            if not old.empty:
                frames.insert(0, old)
        except Exception as error:   # a damaged summary is rebuilt from this run
            log.warning("could not read %s (%s), starting a new summary", summary_path, error)
    merged = pd.concat(frames, ignore_index=True, sort=False)
    merged['Bullish_Score'] = pd.to_numeric(merged['Bullish_Score'], errors='coerce')
    merged = merged.sort_values(['Bullish_Score', 'Ticker'], ascending=[False, True], na_position='last')
    merged = merged.drop(columns=['Rank'], errors='ignore').reset_index(drop=True)
    merged.insert(0, 'Rank', np.arange(1, len(merged) + 1))
    return merged
