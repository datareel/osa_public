# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The news database's trees as SIP reads them (install 2026-11-02n: $OSA_DATA/news/{store,by_symbol,archive,
tox_flags,sec} moved to $OSA_DATA/db/news/<tree>). Same rule as osa_news.paths.news_tree, kept here so the SIP
modules that are handed a news folder need no import of the news package: <data>/db/news/<tree> when it exists,
else the old <data>/news/<tree> when that exists (until the migration copied it), else the db one.
"""

from __future__ import annotations

from pathlib import Path

TREES = ('store', 'by_symbol', 'archive', 'tox_flags', 'sec')


def news_tree(news_dir, name: str) -> Path:
    """The tree <name> of the news folder news_dir (<data>/news)."""
    news_dir = Path(news_dir).expanduser().absolute()
    new = news_dir.parent / 'db' / 'news' / name
    old = news_dir / name
    if new.exists():
        return new
    if old.exists():
        return old
    return new


def news_tree_of_data(data_dir, name: str) -> Path:
    """The tree <name> of an OSA data root (<data>)."""
    return news_tree(Path(data_dir) / 'news', name)
