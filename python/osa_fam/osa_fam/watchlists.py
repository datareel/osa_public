# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Tickers from the OSA watch lists, with the same rules as automate/osa_tam_watchlists.sh:
every .txt file under ~/osa_data/profiles/*/watchlists (archive folders skipped); # starts a
comment; a file containing "# PROC:NO" is skipped; several tickers may share a line, separated by
spaces or commas; invalid symbols are skipped with a warning; each ticker is kept once.
"""

from __future__ import annotations

import logging
from pathlib import Path

from .config import normalize_ticker

log = logging.getLogger('osa_fam.watchlists')


def watchlist_files(profiles: Path) -> list[Path]:
    files = []
    for path in sorted(profiles.glob('*/watchlists/**/*.txt')):
        relative = path.relative_to(profiles).parts
        if 'archive' in relative[2:-1]:
            continue
        files.append(path)
    return files


def read_watchlist(path: Path) -> list[str]:
    text = path.read_text(encoding='utf-8', errors='replace').replace('\r', '')
    if any(line.strip().upper().replace(' ', '') == '#PROC:NO' for line in text.splitlines()):
        log.info("%s: # PROC:NO, skipped", path)
        return []
    tickers = []
    for line in text.splitlines():
        for word in line.split('#', 1)[0].replace(',', ' ').split():
            try:
                tickers.append(normalize_ticker(word))
            except ValueError:
                log.warning("%s: skipping invalid ticker %r", path, word)
    return tickers


def watchlist_tickers(profiles: Path) -> list[str]:
    tickers: list[str] = []
    for path in watchlist_files(profiles):
        tickers.extend(read_watchlist(path))
    return list(dict.fromkeys(tickers))
