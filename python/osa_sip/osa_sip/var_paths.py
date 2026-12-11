# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The data that moved out of proc/ (install 2026-11-02n, personal: "proc is for process states"): caches and work files
live under var/ now, proc/ keeps only process state (pids, heartbeats, locks, run state, the admin status reports).

    proc/osa_sip/cache            -> var/osa_sip/cache            (bars1m, htf, mtf, slot_bars, news_stack, info, ...)
    proc/osa_sip/night            -> var/osa_sip/night            (the overnight list's full copy, quotes history)
    proc/osa_sip/finviz_gainers   -> var/osa_sip/finviz_gainers   (the raw gainers exports)
    proc/osa_fam/fundamentals     -> var/osa_fam/fundamentals
    proc/stock_market_data        -> var/stock_market_data        (the Finviz table downloads)
    proc/internal                 -> var/internal                 (the full copies of the public lists)
    proc/osa_tam                  -> var/osa_tam
    proc/osa_patterns/study_*     -> var/osa_pattern_studies/study_*
    cores/<name>/proc/compare     -> cores/<name>/var/compare

Each tree falls back to its old proc/ place while only that exists (until install_20261102n/migrate_paths.py copied
it): the choice is made at the tree's root, so a writer and its readers always agree. Stdlib only; the same rule as
osa_news/datapaths.py pick(), kept here so osa_sip needs no sys.path setup to import it.
"""

from __future__ import annotations

from pathlib import Path

# name: (new path under the data root, old path under the data root)
TREES = {
    'sip_cache': ('var/osa_sip/cache', 'proc/osa_sip/cache'),
    'sip_night': ('var/osa_sip/night', 'proc/osa_sip/night'),
    'finviz_gainers': ('var/osa_sip/finviz_gainers', 'proc/osa_sip/finviz_gainers'),
    'fam_fundamentals': ('var/osa_fam/fundamentals', 'proc/osa_fam/fundamentals'),
    'market_data': ('var/stock_market_data', 'proc/stock_market_data'),
    'internal': ('var/internal', 'proc/internal'),
    'tam': ('var/osa_tam', 'proc/osa_tam'),
    'pattern_studies': ('var/osa_pattern_studies', 'proc/osa_patterns'),
    'compare': ('var/compare', 'proc/compare'),            # under a core's root
}


def pick(new, old) -> Path:
    """The new path when it exists, else the old one when that exists, else the new one (a fresh install)."""
    new, old = Path(new), Path(old)
    if new.exists():
        return new
    if old.exists():
        return old
    return new


def tree(name: str, root) -> Path:
    """The folder of a moved tree under the data root (or a core's root for 'compare')."""
    new, old = TREES[name]
    root = Path(root)
    return pick(root / new, root / old)


def sip_cache(root) -> Path:
    return tree('sip_cache', root)


def sip_night(root) -> Path:
    return tree('sip_night', root)
