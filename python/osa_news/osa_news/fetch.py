# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
One fetch of some symbols through the news stack, outside the manager: `osa_news.sh fetch SYM ...` and SIP's
direct fetch when the news manager is not running (direct=True: only the APIs with sip_direct, within a time
budget). Each API runs in its own thread; the items go into the store (when one is given) and come back.
"""

from __future__ import annotations

import logging
import threading
import time

from . import apis as stack
from .items import utc_now

log = logging.getLogger('osa_news.fetch')


def usable_apis(names=None, direct=False, data=None, secrets=None, symbol_apis=True) -> list:
    """The APIs that can be read now: `names` (default all), only sip_direct ones when direct, only the
    per_symbol / batch ones when symbol_apis."""
    out = []
    for name in names or stack.NEWS_API_NAMES:
        api = stack.get(name, data=data, secrets=secrets)
        if api.available():
            continue
        if symbol_apis and api.KIND == 'market_wide':
            continue
        if direct and not api.settings.get('sip_direct'):
            continue
        if names is None and name == 'google':      # Google News only for what nothing else covered (manager)
            continue
        out.append(api)
    return out


def fetch_symbols(symbols, names=None, store=None, direct=False, budget_sec=None, data=None, secrets=None,
                  since=None, apis=None, per_symbol_limit=None) -> dict:
    """{'items': [...], 'apis': {name: {'items', 'errors', 'requests', 'seconds', 'error'}}, 'stats': store stats}.
    An API still running after budget_sec is left behind (its items are not used). per_symbol_limit: per-symbol
    APIs get only the first N symbols (one request each), and with a budget only as many as their rate limit
    allows in it; batch APIs get them all."""
    symbols = [s.upper() for s in dict.fromkeys(symbols) if s]
    apis = apis if apis is not None else usable_apis(names, direct, data, secrets)
    out = {'items': [], 'apis': {}, 'stats': None}
    results = {}

    def one(api):
        t0 = time.time()
        rec = {'items': 0, 'errors': [], 'requests': 0, 'seconds': 0.0, 'error': ''}
        try:
            asked = () if api.KIND == 'market_wide' else symbols
            if api.KIND == 'per_symbol':
                limit = per_symbol_limit or len(symbols)
                rate = float(api.settings.get('rate_per_min') or 0)
                if budget_sec and rate:     # what its rate limit lets it ask within the budget
                    limit = min(limit, max(1, int(budget_sec * rate / 60.0 * 0.8)))
                asked = symbols[:limit]
            res = api.fetch(asked, since)
            rec.update(items=len(res.items), errors=res.errors, requests=res.requests)
            rec['_items'] = res.items
        except NotImplementedError as error:
            rec['error'] = str(error)
        except Exception as error:              # noqa: BLE001 - one API failing never stops the others
            rec['error'] = api.redact(f"{type(error).__name__}: {error}")
        rec['seconds'] = round(time.time() - t0, 2)
        results[api.NAME] = rec

    threads = [threading.Thread(target=one, args=(a,), name=f"news-{a.NAME}", daemon=True) for a in apis]
    for t in threads:
        t.start()
    deadline = time.time() + budget_sec if budget_sec else None
    for t in threads:
        t.join(None if deadline is None else max(0.0, deadline - time.time()))
    for api in apis:
        rec = results.get(api.NAME)
        if rec is None:
            out['apis'][api.NAME] = {'items': 0, 'errors': [], 'requests': 0, 'seconds': budget_sec,
                                     'error': f"still running after {budget_sec}s: left behind"}
            continue
        out['items'] += rec.pop('_items', [])
        out['apis'][api.NAME] = rec
    if store is not None and out['items']:
        st = store.add(out['items'])
        out['stats'] = {'new': st['new'], 'merged': st['merged'], 'symbols': len(st['symbols'])}
        try:
            from .hot import HotList
            out['stats']['hot'] = len(HotList(data).add(st['items']))
        except Exception as error:      # noqa: BLE001 - stored; the hot list waits for the manager
            log.warning("hot list not updated: %s", error)
    out['fetched'] = utc_now().strftime('%Y-%m-%dT%H:%M:%SZ')
    return out
