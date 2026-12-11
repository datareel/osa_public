# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""Settings and the ~/osa_data directory layout of OSA FAM."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

TIMESTAMP_FORMAT = '%Y-%m-%d %H:%M:%S'
FILE_STAMP_FORMAT = '%Y%m%d_%H%M%S'
CSS_DIR_NAME = 'css'
SUMMARY_DIR_NAME = 'summary_reports'
SUMMARY_CSV = 'fam_summary.csv'

TICKER_PATTERN = re.compile(r'^[A-Z0-9][A-Z0-9.\-=^]{0,19}$')


def default_data_dir() -> Path:
    """$OSA_DATA (or $OSAdata from bash/env/set_vars.sh) when set, else ~/osa_data."""
    return Path(os.environ.get('OSA_DATA') or os.environ.get('OSAdata') or '~/osa_data').expanduser()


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
    """Every directory OSA FAM reads or writes."""
    root: Path

    @property
    def logs(self) -> Path:
        return self.root / 'logs'

    @property
    def fam(self) -> Path:
        return self.root / 'fam'

    @property
    def summary(self) -> Path:
        return self.fam / SUMMARY_DIR_NAME

    @property
    def css(self) -> Path:
        return self.fam / CSS_DIR_NAME

    @property
    def profiles(self) -> Path:
        return self.root / 'profiles'

    def ticker(self, symbol: str) -> Path:
        return self.fam / ticker_dir_name(symbol)

    def create(self) -> None:
        for path in (self.logs, self.summary, self.css):
            path.mkdir(parents=True, exist_ok=True)


@dataclass
class Settings:
    retries: int = 3
    retry_wait: float = 2.0
    request_delay: float = 2.0
    keep_runs: int = 10
    min_coverage: float = 0.5     # share of the score's points that need data for a full rating
    finviz_auth: str = ''         # Finviz Elite token: Elite fundamentals (primary), Yahoo fills the gaps
    include_etfs: bool = False    # ETFs and funds are skipped: a company fundamentals score does not apply
    split_calendar: bool = True   # read the Nasdaq split calendar for upcoming reverse splits (toxic assets)
