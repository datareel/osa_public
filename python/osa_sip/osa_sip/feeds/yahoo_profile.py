# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The yahoo profile feed (the first registered fallback feed, osa_sip/feeds/__init__.py): yfinance's Ticker.info for the
symbols the Finviz profile table lacks, read the way the Python SIP run reads it - YahooProvider's retrying,
throttled ticker under datacache.CachingProvider (the per-day info cache in $OSA_DATA/var/osa_sip/cache, shared with
the Python run, so a ticker it already read today costs no request). cache_write false (a shadow run) reads the cache
but never writes it. Stops asking once the request's time limit is near; the symbols left get no row.

    python3 python/osa_sip/osa_sip/feeds/yahoo_profile.py < request.json
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

if __name__ == '__main__':                          # run as a script: osa_sip and python/ importable
    _here = Path(__file__).resolve()
    for p in (_here.parents[2], _here.parents[3]):
        if str(p) not in sys.path:
            sys.path.insert(0, str(p))


def provider_for(req: dict):
    """YahooProvider (as make_provider's Yahoo side) under the per-day info cache."""
    from osa_sip import datacache
    from osa_sip.config import Paths
    from osa_sip.marketdata import YahooProvider
    st = req.get('settings') or {}
    base = YahooProvider(retries=int(st.get('retries', 3)), wait=float(st.get('retry_wait', 2.0)),
                         request_delay=float(st.get('request_delay', 0.0)))
    if not datacache.cache_enabled() or not req.get('data'):
        return base
    prov = datacache.CachingProvider(base, datacache.cache_dir(Paths(Path(req['data']))))
    if not req.get('cache_write'):
        prov.cache.put = lambda *a, **k: None       # read the run's cache, never write it
    return prov


def profile(req: dict, provider=None, clock=time.monotonic) -> dict:
    symbols = list(req.get('symbols') or [])
    missing = req.get('missing') or {}
    if not symbols:
        return {}
    provider = provider or provider_for(req)
    t0 = clock()
    budget = max(0.5, float(req.get('time_limit') or 6) * 0.8)
    out = {}
    for sym in symbols:
        if clock() - t0 > budget:
            print(f"yahoo feed: time limit near: {len(symbols) - len(out)} symbols not asked", file=sys.stderr)
            break
        try:
            info = provider.ticker(sym).info or {}
        except Exception as error:      # noqa: BLE001 - as the run: no profile for it
            print(f"yahoo feed: {sym}: {type(error).__name__}", file=sys.stderr)
            continue
        want = missing.get(sym) or list(info)
        out[sym] = {k: info.get(k) for k in want if info.get(k) is not None}
    return out


if __name__ == '__main__':
    from osa_sip.feeds import serve
    sys.exit(serve(profile))
