# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Finviz Elite's daily candlestick and chart pattern screens (ta_candlestick_* and ta_pattern_*), imported as
detections with source 'finviz' on the daily timeframe, so the study can score them next to our own daily
detectors and cross-check them. One export per screen per exchange (about 39 x 3 calls), run once after the
close: the screens describe the last daily bar. Only the day's tickers (lists and gainers) are stored, plus the
screen's total match count in each record. Needs FINVIZ_AUTH_TOKEN (env only, never argv or logs).
"""

from __future__ import annotations

import datetime
import logging
import os
import sys
import time
from pathlib import Path

from . import catalog
from .detect import PATTERN_IDS

log = logging.getLogger(__name__)
_PY = Path(__file__).resolve().parents[3]


def _client():
    if str(_PY) not in sys.path:
        sys.path.insert(0, str(_PY))
    from get_market_data.finvizelite import client
    return client


def screens() -> list[tuple[str, str]]:
    """(filter code, pattern name) for every Finviz screen in the catalog."""
    out = [(f'ta_candlestick_{code}', f'fv_{name}') for code, (name, _d) in catalog.FINVIZ_CANDLES.items()]
    out += [(f'ta_pattern_{code}', f'fv_{code}') for code in catalog.FINVIZ_PATTERNS]
    return out


def collect(day: datetime.date, tickers: dict[str, str], auth: str | None = None, avg_volume: str = 'Over 50K',
            sleep: float = 1.0, export=None, min_interval: float = 3.0) -> list[dict]:
    """Detection records for the day's tickers that match a Finviz screen. export(table, auth, filters) -> frame
    replaces the client (tests). min_interval paces the ~120 export calls (one per screen per exchange) at least
    that many seconds apart: a nightly batch, so Finviz's rate limit (HTTP 429, 11/10 20:30) is not hit."""
    auth = auth or os.environ.get('FINVIZ_AUTH_TOKEN', '')
    if not auth and export is None:
        log.warning("Finviz pattern screens skipped: FINVIZ_AUTH_TOKEN not set")
        return []
    if export is None:
        client = _client()

        def export(table, token, filters):
            return client.export_table(table, token, avg_volume=avg_volume, extra_filters=filters, retries=2,
                                       retry_wait=20, sleep=sleep, min_interval=min_interval)
    out = []
    for code, name in screens():
        try:
            df = export('overview', auth, [code])
        except Exception as error:          # noqa: BLE001 - one screen failing never stops the rest
            log.warning("Finviz screen %s failed: %s", code, type(error).__name__)
            continue
        if df is None or df.empty or 'Ticker' not in df:
            continue
        total = int(len(df))
        price = dict(zip(df['Ticker'].astype(str), df.get('Price', [None] * total)))
        p = catalog.get(name)
        for t in df['Ticker'].astype(str):
            if t not in tickers:
                continue
            out.append({'type': 'detection', 'key': f'det:{day.isoformat()}:{t}:1d:{day:%Y%m%d}:{name}',
                        'day': day.isoformat(), 'ticker': t, 'tf': '1d', 'time': day.isoformat(), 'bar': -1,
                        'pattern': name, 'pattern_id': PATTERN_IDS[name], 'family': 'finviz',
                        'direction': p.direction, 'source': 'finviz', 'price': _f(price.get(t)), 'level': None,
                        'stop': None, 'target': None, 'strength': 0.5, 'screen': code, 'screen_matches': total,
                        'features': {'phase': 'daily'}, 'universe': tickers[t],
                        'detector_version': 0, 'catalog_version': catalog.CATALOG_VERSION})
        if sleep:
            time.sleep(sleep)
    return out


def _f(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None
