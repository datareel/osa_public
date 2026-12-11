# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The one switch between the paid market data feeds and the free ones (Python twin of PROD cpp/osa_fetch/data_feeds.h,
11/20/2026: "we need the option to switch between paid data feed and free ones"), for the news stack's market reads
(the instant check's bars, the options note, the runner detector, the calibration's daily bars):

  paid  Alpaca SIP (and OPRA for options) first, yfinance as the backup
  free  yfinance first, Alpaca's free IEX feed as the backup (no OPRA)

The mode is the first word of $OSA_DATA/flags/data_feeds that is not a comment ('#' to the end of a line): "paid" or
"free". A missing file, an empty one or any other word means paid. OSA_DATA_FEEDS=paid|free in the environment
overrides the file (tests). Read again when the file changes. A failing paid reader puts the backup first for a while
(bars.py ALPACA_PAUSE_SEC, options.py OPRA_PAUSE_SEC), as PROD's reader_failing pause.

DEV note: PROD reads through its C++ osa_market_reader (Alpaca + Finviz Elite; DEV's Python twin is
get_market_data/alpaca_reader.py) with the Python yfinance child as the backup. DEV's news stack already reads Alpaca and yfinance in Python (bars.py, options.py), so
DEV keeps the Python twin; the Finviz Elite profile fields of the reader are not part of the news stack's reads here.
"""

from __future__ import annotations

import logging
import os
import threading

log = logging.getLogger('osa_news.data_feeds')

_lock = threading.Lock()
_cache = {'path': None, 'mtime': None, 'mode': None}


def data_dir() -> str:
    for name in ('OSA_CORE_MAIN_DATA', 'OSA_DATA', 'OSAdata'):
        v = os.environ.get(name)
        if v:
            return v
    return os.path.join(os.path.expanduser('~'), 'osa_data')


def word_mode(word: str) -> str:
    w = (word or '').strip().lower()
    return w if w in ('paid', 'free') else ''


def read_mode_full(data: str | None = None) -> tuple:
    """(mode, where it came from, an unrecognised word or '') read fresh."""
    env = os.environ.get('OSA_DATA_FEEDS')
    if env is not None:
        m = word_mode(env)
        if m:
            return m, 'OSA_DATA_FEEDS', ''
        if env:
            return 'paid', 'OSA_DATA_FEEDS', env
    path = os.path.join(data or data_dir(), 'flags', 'data_feeds')
    try:
        with open(path, encoding='utf-8') as handle:
            for line in handle:
                words = line.split('#', 1)[0].split()
                if words:
                    m = word_mode(words[0])
                    return (m or 'paid'), path, ('' if m else words[0])
    except OSError:
        return 'paid', f"no {path}", ''
    return 'paid', f"{path} (empty)", ''


def mode(data: str | None = None) -> str:
    """'paid' or 'free' for this data folder: read at the first call and again when the flag file changes."""
    if os.environ.get('OSA_DATA_FEEDS') is not None:
        return read_mode_full(data)[0]
    path = os.path.join(data or data_dir(), 'flags', 'data_feeds')
    try:
        mtime = os.stat(path).st_mtime
    except OSError:
        mtime = -1
    with _lock:
        if _cache['mode'] is None or _cache['path'] != path or _cache['mtime'] != mtime:
            m, where, bad = read_mode_full(data)
            if bad:
                log.warning("data feeds: '%s' in %s is not a mode (paid | free): paid", bad, where)
            if m != _cache['mode']:
                log.info("data feeds: %s (%s)", m, where)
            _cache.update(path=path, mtime=mtime, mode=m)
        return _cache['mode']


def paid(data: str | None = None) -> bool:
    return mode(data) == 'paid'
