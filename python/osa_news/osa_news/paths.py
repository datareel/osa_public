# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""Where the news stack keeps its files (all under $OSA_DATA, default ~/osa_data)."""

from __future__ import annotations

import os


def data_dir() -> str:
    """The main $OSA_DATA: news is market data every SIP core shares, so a dev core (OSA_CORE_MAIN_DATA set by
    osa_sip cores/registry.py) reads the production news database too."""
    return (os.environ.get('OSA_CORE_MAIN_DATA') or os.environ.get('OSA_DATA') or os.environ.get('OSAdata')
            or os.path.expanduser('~/osa_data'))


def news_root(data=None) -> str:
    """$OSA_DATA/news: each API's folder (<api>/), the hot list, facts, calibration and learn_cases. The news
    database itself (store/, by_symbol/, archive/, tox_flags/, the SEC ticker list) moved to $OSA_DATA/db/news
    (install 2026-11-02n): use store_root() and the others below, never news_root()/store."""
    return os.path.join(data or data_dir(), 'news')


def api_dir(name: str, data=None) -> str:
    return os.path.join(news_root(data), name)


def api_settings_file(name: str, data=None) -> str:
    return os.path.join(api_dir(name, data), 'api_settings.json')


def var_dir(data=None) -> str:
    if data is None and os.environ.get('OSAvar'):
        return os.environ['OSAvar']
    return os.path.join(data or data_dir(), 'var')


def manager_root(data=None) -> str:
    """The news manager's state folder: $OSAvar/osa_news_manager."""
    return os.environ.get('OSA_NEWS_MANAGER_DIR') or os.path.join(var_dir(data), 'osa_news_manager')


# ---- the news database: $OSA_DATA/db/news (install 2026-11-02n), the old news/ folder until the migration ----


def _devdb():
    """python/osa_devdb.py: development reads production's databases read only (design rule 11/18)."""
    import sys as _sys
    _py = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    if _py not in _sys.path:
        _sys.path.insert(0, _py)
    import osa_devdb
    return osa_devdb
# Each tree falls back to its old place while db/news/<tree> does not exist (datapaths.pick), so the news manager
# (the writer) and every reader agree on one folder; the migration (install_20261102n/migrate_paths.py, run with
# the news manager stopped) copies the old tree, and from then on both use db/news.

def news_tree(news_dir, name: str) -> str:
    """A news database tree for a given news folder (<data>/news, as Store and tox_flags are handed it):
    <data>/db/news/<name> when it exists, else <data>/news/<name> when that exists, else the db one."""
    from .datapaths import pick
    news_dir = os.path.abspath(os.path.expanduser(str(news_dir)))
    data = os.path.dirname(news_dir)
    dev = _devdb()
    if dev.is_standalone('news') and dev._inside(os.path.join(data, 'db'), dev.main_root() / 'db'):
        return str(dev.db_dir('news', '') / name)          # osa_public's standalone copy (flags/dev_databases)
    return str(pick(os.path.join(data, 'db', 'news', name), os.path.join(news_dir, name)))


def _db_tree(name: str, data=None) -> str:
    return news_tree(news_root(data), name)


def store_root(data=None) -> str:
    """The day files: <store_root>/YYYY-MM-DD/news.jsonl (append only)."""
    return _db_tree('store', data)


def by_symbol_root(data=None) -> str:
    """The per-symbol index: <by_symbol_root>/<SYM>.json."""
    return _db_tree('by_symbol', data)


def archive_root(data=None) -> str:
    """Day files older than keep_days, gzipped: <archive_root>/YYYY-MM-DD*.gz."""
    return _db_tree('archive', data)


def tox_flags_root(data=None) -> str:
    """The SEC / toxicity filing cache (osa_sip/tox_flags.py): <SYM>.json and docs.json."""
    return _db_tree('tox_flags', data)


def sec_root(data=None) -> str:
    """Where the SEC company_tickers.json cache lives. Only that cache moved: the sec API's own folder (its
    api_settings.json) stays api_dir('sec')."""
    return _db_tree('sec', data)
