# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""Settings and the ~/osa_data directory layout."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path

# Bar intervals shorter than one day: these get a session VWAP and time stamps on the charts
INTRADAY_INTERVALS = {'1m', '2m', '5m', '15m', '30m', '60m', '90m', '1h'}
TIMESTAMP_FORMAT = '%Y-%m-%d %H:%M:%S'
FILE_STAMP_FORMAT = '%Y%m%d_%H%M%S'

SUMMARY_DIR_NAME = 'summary_reports'
SUMMARY_CSV = 'all_stocks_summary.csv'
SUMMARY_HTML = 'all_stocks_summary.html'
SUMMARY_INC = 'all_stocks_summary.inc.html'   # include fragment for PHP pages
CSS_DIR_NAME = 'css'

# Ticker symbols accepted on the command line (also used by the PHP pages)
TICKER_PATTERN = re.compile(r'^[A-Z0-9][A-Z0-9.\-=^]{0,19}$')


def default_data_dir() -> Path:
    """$OSA_DATA when set, else ~/osa_data."""
    return Path(os.environ.get('OSA_DATA') or '~/osa_data').expanduser()


def normalize_ticker(text: str) -> str:
    """Upper case and validate a ticker symbol. Raises ValueError for anything else."""
    symbol = text.strip().upper()
    if not TICKER_PATTERN.match(symbol):
        raise ValueError(f"invalid ticker symbol: {text!r}")
    return symbol


def ticker_dir_name(symbol: str) -> str:
    """Directory name for a ticker. '^' (index symbols such as ^GSPC) is not URL friendly."""
    return symbol.replace('^', 'IDX_')


@dataclass
class Paths:
    """Every directory the analyzer writes to."""
    root: Path

    @property
    def logs(self) -> Path:
        return self.root / 'logs'

    @property
    def all_stocks(self) -> Path:
        return self.root / 'all_stocks'

    @property
    def summary(self) -> Path:
        return self.all_stocks / SUMMARY_DIR_NAME

    @property
    def css(self) -> Path:
        return self.all_stocks / CSS_DIR_NAME

    def ticker(self, symbol: str) -> Path:
        return self.all_stocks / ticker_dir_name(symbol)

    def create(self) -> None:
        for path in (self.logs, self.all_stocks, self.summary, self.css):
            path.mkdir(parents=True, exist_ok=True)


@dataclass
class Settings:
    """Analysis settings. The defaults match the command line defaults."""
    interval: str = '1d'
    period: str | None = None
    # Trend detection
    adx_threshold: float = 20.0
    score_threshold: int = 3
    confirm_bars: int = 3
    # Forecast
    fresh_bars: int = 5
    horizon: int = 5
    plot_bars: int = 300
    # Options and gamma
    option_days: int = 45
    max_expirations: int = 6
    unusual_volume: int = 500
    bullish_pc: float = 0.7
    bearish_pc: float = 1.0
    near_days: int = 14
    rate: float = 0.04
    # Catalysts
    news_days: int = 7
    analyst_days: int = 30
    # Production
    min_bars: int = 60
    retries: int = 3
    retry_wait: float = 2.0
    request_delay: float = 2.0     # seconds between data downloads
    pause: float = 0.0             # extra seconds between tickers (on top of request_delay)
    keep_runs: int = 10
    charts: bool = True
    site_url: str = 'https://ocacore.com/stocks/tam'
    extra: dict = field(default_factory=dict)

    @property
    def intraday(self) -> bool:
        return self.interval in INTRADAY_INTERVALS

    @property
    def history_period(self) -> str:
        """History to download. A long history gives the duration projection more past trends."""
        if self.period:
            return self.period
        if self.interval == '1m':
            return '7d'
        return '60d' if self.intraday else '5y'
