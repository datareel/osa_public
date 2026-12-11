# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""Logging to ~/osa_data/logs and the console (osa_tam_swing.log / osa_fam_longhold.log and one file per run)."""

from __future__ import annotations

import logging
import logging.handlers
import re
from pathlib import Path

LOG_FORMAT = '%(asctime)s %(levelname)-7s [%(name)s] %(message)s'
DATE_FORMAT = '%Y-%m-%d %H:%M:%S'


class _NoDataNoise(logging.Filter):
    """Drops the market data library's non-fatal "no data" 404 lines for symbols without data (the run
    already reports them); rate limits and real errors stay in the logs."""

    _DROP = re.compile(r'404|no (?:fundamentals|price|timeseries|earnings|option) data'
                       r'|possibly delisted|symbol may be delisted|no data found', re.IGNORECASE)

    def filter(self, record: logging.LogRecord) -> bool:
        if record.name.split('.', 1)[0] != 'yfinance':
            return True
        return self._DROP.search(record.getMessage()) is None


def setup_logging(log_dir: Path, run_stamp: str, console_level: str = 'INFO', name: str = 'osa_hold',
                  max_bytes: int = 10 * 1024 * 1024, backups: int = 10) -> Path:
    """
    Sends log records to log_dir/<name>.log (rotating, every run), log_dir/<name>_run_<stamp>.log (this run)
    and the console at console_level. Returns the path of the run log.
    """
    log_dir.mkdir(parents=True, exist_ok=True)
    formatter = logging.Formatter(LOG_FORMAT, DATE_FORMAT)
    root = logging.getLogger()
    root.setLevel(logging.DEBUG)
    for handler in list(root.handlers):   # a second call (tests) starts clean
        root.removeHandler(handler)
        handler.close()
    rotating = logging.handlers.RotatingFileHandler(log_dir / f'{name}.log', maxBytes=max_bytes,
                                                    backupCount=backups, encoding='utf-8')
    run_log = log_dir / f'{name}_run_{run_stamp}.log'
    run_handler = logging.FileHandler(run_log, encoding='utf-8')
    for handler in (rotating, run_handler):
        handler.setLevel(logging.DEBUG)
        handler.setFormatter(formatter)
        root.addHandler(handler)
    console = logging.StreamHandler()
    console.setLevel(getattr(logging, console_level.upper(), logging.INFO))
    console.setFormatter(formatter)
    root.addHandler(console)
    noise = _NoDataNoise()
    for handler in root.handlers:
        handler.addFilter(noise)
    logging.captureWarnings(True)
    for noisy in ('yfinance', 'urllib3', 'matplotlib', 'peewee', 'PIL'):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    return run_log


def prune_run_logs(log_dir: Path, keep: int, name: str = 'osa_hold') -> int:
    """Deletes all but the newest `keep` <name>_run_<stamp>.log files. Returns how many were deleted."""
    logs = sorted(log_dir.glob(f'{name}_run_*.log'))
    old = logs[:-keep] if keep > 0 else []
    for path in old:
        try:
            path.unlink()
        except OSError:
            logging.getLogger(name).warning("could not delete old log %s", path)
    return len(old)
