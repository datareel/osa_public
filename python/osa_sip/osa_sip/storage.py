# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
File helpers (from OSA TAM). Every file is written to a temporary name first and then renamed, so
the web pages never read a half written file.
"""

from __future__ import annotations

import contextlib
import logging
import os
import re
import tempfile
from pathlib import Path

import pandas as pd

from .employees import INTERNAL_COLUMNS       # the employees columns stay internal
from .crowdfunding import INTERNAL_COLUMNS as CROWDFUNDING_COLUMNS     # internal: SEC evidence columns

log = logging.getLogger('osa_sip.storage')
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
    # and no hot pick columns (picks.py: who asked for a pick and why stays internal)
    # and no employees columns (employees.py: vendor profile data, evidence for the trader and the learning DB)
    # and no crowdfunding columns (crowdfunding.py: evidence for the trader and the learning DB)
    drop = [c for c in df.columns if PUBLIC_BANNED.search(str(c)) or str(c).startswith('Pick_') or str(c) in ('Etf_Slot', 'Premium_Slot', 'Premium_Regime')
            or str(c) in INTERNAL_COLUMNS or str(c) in CROWDFUNDING_COLUMNS]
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


@contextlib.contextmanager
def run_lock(root: Path):
    """Stops two runs writing the same files at the same time. Raises BlockingIOError if busy."""
    root.mkdir(parents=True, exist_ok=True)
    lock_path = root / '.osa_sip.lock'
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
    MOVED to `store` instead of being deleted, so the full run history is kept and nothing is lost.
    SIP always prunes its own 'archive' folders (reports/, watchlists/, validation/), which the
    uploads already exclude from the website, so `store` defaults to a 'history' subfolder there -
    out of the way of the globs that read the recent runs, but still on disk. The recursive sweep
    and date-based ageing of this history is done by osa_archive.sh. Returns the number of files
    moved.
    """
    if keep <= 0 or not directory.is_dir():
        return 0
    store = store if store is not None else directory / 'history'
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
