# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
User profiles and their watch lists, for the TAM / FAM watch list analysis.

  ~/osa_data/etc/profiles.dat                          extra user names, one per line (# starts a comment)
  ~/osa_data/profiles/<user>/watchlists/<list>.txt     tickers, one or more per line (spaces or commas),
                                                       '# NAME:<title>' and '# PROC:YES|NO' header lines;
                                                       subfolders are read too, 'archive' folders are not
  ~/osa_data/profiles/<user>/reports/<tam|fam>/        what the models write for each list

The default user is openstock ($OSAdefault_profile). A list with '# PROC:NO' is skipped. The tickers of a
watch list stay under its profile: they are analyzed for the list's own pages and never added to the
public top 10 pool.
"""

from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

log = logging.getLogger('osa_hold.profiles')

DEFAULT_USER = 'openstock'
NAME_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$')
TICKER_PATTERN = re.compile(r'^[A-Z0-9][A-Z0-9.\-=^]{0,19}$')


def normalize_ticker(text: str) -> str:
    """Upper case and validate a ticker symbol. Raises ValueError for anything else."""
    symbol = str(text).strip().upper()
    if not TICKER_PATTERN.match(symbol):
        raise ValueError(f"invalid ticker symbol: {text!r}")
    return symbol


@dataclass
class WatchList:
    user: str
    stem: str                  # the name of the report files (the file name without .txt)
    name: str                  # the '# NAME:' title, else the file name
    products: list = field(default_factory=list)    # tickers (named like the plan engine's field)
    bad: list = field(default_factory=list)


def default_user() -> str:
    name = os.environ.get('OSAdefault_profile') or DEFAULT_USER
    return name if NAME_RE.match(name) else DEFAULT_USER


def users(root: Path) -> list[str]:
    """The default user first, then the users of etc/profiles.dat and the folders under profiles/."""
    names = [default_user()]
    listing = root / 'etc' / 'profiles.dat'
    if listing.is_file():
        for line in listing.read_text(encoding='utf-8', errors='replace').splitlines():
            word = line.split('#', 1)[0].strip()
            if word:
                names.append(word)
    folder = root / 'profiles'
    if folder.is_dir():
        names += sorted(p.name for p in folder.iterdir() if p.is_dir())
    out = []
    for name in names:
        if NAME_RE.match(name) and name not in out:
            out.append(name)
    return out


def read_watchlist(path: Path, user: str, stem: str | None = None) -> WatchList | None:
    """A watch list file, or None when it says # PROC:NO."""
    stem = stem or path.stem
    wl = WatchList(user=user, stem=stem, name=path.stem.replace('_', ' '))
    for line in path.read_text(encoding='utf-8', errors='replace').replace('\r', '').splitlines():
        text = line.strip()
        if text.startswith('#'):
            m = re.match(r'#\s*(NAME|PROC)\s*:\s*(.*)$', text, re.IGNORECASE)
            if m and m.group(1).upper() == 'NAME' and m.group(2).strip():
                wl.name = m.group(2).strip()
            elif m and m.group(1).upper() == 'PROC' and m.group(2).strip().upper().startswith('NO'):
                return None
            continue
        for word in text.split('#', 1)[0].replace(',', ' ').split():
            try:
                ticker = normalize_ticker(word)
            except ValueError:
                wl.bad.append(word)
                continue
            if ticker not in wl.products:
                wl.products.append(ticker)
    return wl


def watchlist_files(folder: Path) -> list[tuple[str, Path]]:
    """(report name, file) of every watch list of a profile, subfolders included, archive folders skipped.
    A list in a subfolder whose name is already taken is named <subfolder>_<name>."""
    out, seen = [], set()
    for path in sorted(folder.glob('**/*.txt')):
        parts = path.relative_to(folder).parts
        if any(p.lower() == 'archive' for p in parts[:-1]):
            continue
        stem = path.stem
        if stem in seen and len(parts) > 1:
            stem = f"{parts[-2]}_{stem}"
        if not NAME_RE.match(stem) or stem in seen:
            log.warning("skipping watch list %s: use letters, digits, _ . - in a unique file name", path)
            continue
        seen.add(stem)
        out.append((stem, path))
    return out


def watchlists(root: Path, only_user: str | None = None) -> list[WatchList]:
    """Every watch list to analyze, user by user."""
    out = []
    for user in users(root):
        if only_user and user != only_user:
            continue
        folder = root / 'profiles' / user / 'watchlists'
        if not folder.is_dir():
            continue
        for stem, path in watchlist_files(folder):
            try:
                wl = read_watchlist(path, user, stem)
            except OSError as error:
                log.warning("cannot read watch list %s: %s", path, error)
                continue
            if wl is None:
                continue
            if wl.bad:
                log.warning("watch list %s: ignored %s", path, ', '.join(wl.bad))
            if wl.products:
                out.append(wl)
    return out


def report_dir(root: Path, user: str, model: str) -> Path:
    return root / 'profiles' / user / 'reports' / model
