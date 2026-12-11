# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Alpaca SIP bars in Python, for the jobs that used to call osa_fetch bars (the C++ fetcher is osa_prod's; osa_public
is Python): the ETF list, the premium list, the market regime and the next-day scan. The bars are the ones
AlpacaFirstProvider asks Alpaca for (get_market_data/alpaca/provider.py: _plan, _alpaca, _frame), the same requests
and frames fetch_parity.py checked osa_fetch bars against: Alpaca only (no Yahoo fallback, as osa_fetch bars), the
keys from the environment (automate/osa_market_keys.sh / osa_keys.sh).

    history_many(symbols, period, interval, prepost)  {symbol: frame} (+ the tail {missing, error}), as
                                                      cpp_fetch.cpp_history_many returned
    daily_lines(symbols, period)                      osa_fetch bars' daily feed lines (k d, s, d, o, h, l, c, v)
"""

from __future__ import annotations

import datetime
import json
import sys
from pathlib import Path

PY = Path(__file__).resolve().parents[2]
if str(PY) not in sys.path:
    sys.path.append(str(PY))


def _provider(now=None):
    from get_market_data.alpaca.provider import AlpacaFirstProvider
    from get_market_data.yfinance.provider import YahooProvider
    clock = None
    if now is not None:
        clock = (lambda: datetime.datetime.fromtimestamp(int(now), datetime.timezone.utc))
    return AlpacaFirstProvider(YahooProvider(), now=clock)


def history_many(symbols, period, interval, prepost=False, now=None, provider=None) -> tuple[dict, dict]:
    """({symbol: frame}, {'missing': [...], 'error': ''}); raises when Alpaca can't answer (a refusal, a pause,
    an interval or period it does not have)."""
    prov = provider or _provider(now)
    from get_market_data.alpaca.provider import _tag
    symbols = list(dict.fromkeys(symbols))
    plan = prov._plan(str(period), interval)
    if isinstance(plan, str):
        raise RuntimeError(plan)
    tf, build, start = plan
    rows = prov._alpaca(symbols, tf, start) if symbols else {}
    out = {}
    for s, r in rows.items():
        f = prov._frame(r, interval, prepost, build)
        if not f.empty:
            out[s] = _tag(f, 'alpaca_sip')
    return out, {'missing': [s for s in symbols if s not in out], 'error': ''}


def daily_lines(symbols, period, now=None, provider=None) -> list[str]:
    """The daily bars as osa_fetch bars lines, oldest first per symbol (etf_policy.bars_from_lines reads them)."""
    frames, _ = history_many(symbols, period, '1d', False, now, provider)
    out = []
    for s in symbols:
        f = frames.get(s)
        if f is None:
            continue
        for ix, r in zip(f.index, f[['Open', 'High', 'Low', 'Close', 'Volume']].itertuples(index=False)):
            out.append(json.dumps({'k': 'd', 's': s, 'd': ix.strftime('%Y-%m-%d'), 'o': float(r[0]), 'h': float(r[1]),
                                   'l': float(r[2]), 'c': float(r[3]), 'v': float(r[4])}))
    return out
