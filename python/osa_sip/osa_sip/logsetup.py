# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""Logging to ~/osa_data/logs and the console."""

from __future__ import annotations

import logging
import logging.handlers
import re
from pathlib import Path

LOGGER_NAME = 'osa_sip'
LOG_FORMAT = '%(asctime)s %(levelname)-7s [%(name)s] %(message)s'
DATE_FORMAT = '%Y-%m-%d %H:%M:%S'


class _YFinanceNoiseFilter(logging.Filter):
    """
    Drops yfinance's own non-fatal ERROR lines for symbols that simply have no data: ETFs and
    thin tickers have no fundamentals, and delisted or invalid symbols have no price history, so
    yfinance logs an ``HTTP Error 404`` / ``no ... data found`` for each one. The analysis already
    catches these and moves on, so they are only noise. Real yfinance problems - rate limits
    (``429``, ``Too Many Requests``) and the like - are left alone, so ``grep -i error`` on the
    logs still finds the failures that matter. Applied to every handler, so it also covers
    yfinance's child loggers.
    """

    _DROP = re.compile(r'404|no (?:fundamentals|price|timeseries|earnings|option) data'
                       r'|possibly delisted|symbol may be delisted|no data found', re.IGNORECASE)

    def filter(self, record: logging.LogRecord) -> bool:
        if record.name.split('.', 1)[0] != 'yfinance':
            return True
        return self._DROP.search(record.getMessage()) is None


def setup_logging(log_dir: Path, run_stamp: str, console_level: str = 'INFO',
                  max_bytes: int = 10 * 1024 * 1024, backups: int = 10) -> Path:
    """
    Sends log records to:
      - log_dir/osa_sip.log      rotating log of every run (10 MB x 10 files by default)
      - log_dir/<name>_run_<stamp>.log   the log of this run only
      - the console (stderr)       at console_level
    Returns the path of the run log.
    """
    log_dir.mkdir(parents=True, exist_ok=True)
    formatter = logging.Formatter(LOG_FORMAT, DATE_FORMAT)

    root = logging.getLogger()
    root.setLevel(logging.DEBUG)
    for handler in list(root.handlers):   # a second call (tests) starts clean
        root.removeHandler(handler)
        handler.close()

    rotating = logging.handlers.RotatingFileHandler(log_dir / 'osa_sip.log', maxBytes=max_bytes,
                                                    backupCount=backups, encoding='utf-8')
    rotating.setLevel(logging.DEBUG)
    rotating.setFormatter(formatter)
    root.addHandler(rotating)

    run_log = log_dir / f'{LOGGER_NAME}_run_{run_stamp}.log'
    run_handler = logging.FileHandler(run_log, encoding='utf-8')
    run_handler.setLevel(logging.DEBUG)
    run_handler.setFormatter(formatter)
    root.addHandler(run_handler)

    console = logging.StreamHandler()
    console.setLevel(getattr(logging, console_level.upper(), logging.INFO))
    console.setFormatter(formatter)
    root.addHandler(console)

    # Drop yfinance's non-fatal "no data" 404 noise from every handler (keeps rate limits etc.)
    noise = _YFinanceNoiseFilter()
    for handler in root.handlers:
        handler.addFilter(noise)

    # Warnings from pandas / matplotlib go to the log instead of stderr
    logging.captureWarnings(True)
    # Third party libraries only log their own warnings and errors
    for noisy in ('yfinance', 'urllib3', 'matplotlib', 'peewee', 'PIL'):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    return run_log


def prune_run_logs(log_dir: Path, keep: int) -> int:
    """Deletes all but the newest `keep` <name>_run_<stamp>.log files. Returns how many were deleted."""
    logs = sorted(log_dir.glob(f'{LOGGER_NAME}_run_*.log'))
    old = logs[:-keep] if keep > 0 else []
    for path in old:
        try:
            path.unlink()
        except OSError:
            logging.getLogger(LOGGER_NAME).warning("could not delete old log %s", path)
    return len(old)


class TickerAdapter(logging.LoggerAdapter):
    """Prefixes every message with the ticker symbol."""

    def process(self, msg, kwargs):
        return f"{self.extra['ticker']}: {msg}", kwargs


def ticker_logger(symbol: str) -> TickerAdapter:
    return TickerAdapter(logging.getLogger(f'{LOGGER_NAME}.ticker'), {'ticker': symbol})
