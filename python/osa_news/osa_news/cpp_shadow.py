#!/usr/bin/env python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The live shadow of the C++ news manager beside the running Python one (docs/automation/osa_news_manager.md, "C++
build"). Read only on the production data; everything it writes is under the scratch folder. Dev / parity tooling:
the C++ manager is osa_prod's ($OSA_PROD_REPO/cpp/bin/osa_news_manager); osa_public runs only the Python one.

  cpp_shadow.py setup   --scratch DIR [--run]     the scratch OSA data folder (dry run without --run):
        DIR/data/{screeners,trading,profiles,var/stock_market_data}  symlinks to the live folders (read only: the
                                                    watch list, the facts, the trade settings)
        DIR/data/db/news/{store (the last --days days), by_symbol, sec}, news/{hot, facts, calibration}
                                                    copies (the shadow's store starts where the live one is)
        DIR/data/news/<api>/api_settings.json       the shadow's reduced rates (SHADOW_SETTINGS)
        DIR/data/var/osa_news_manager/config.json   the shadow config: SHADOW_APIS only, no gate, no stream, no
                                                    osa_ingest / osa_news_db, no trader wake, no SIP run asks
        DIR/env.sh                                  OSA_DATA / OSAvar / OSAlogs / OSAetc / OSA_UPLOAD=0 for the run
        DIR/live_offsets.json                       the live store's day file sizes now (the compare window start)
  cpp_shadow.py record --scratch DIR --out REC [--only CASE ...]
        one small real request set per API (RECORD; the keys from the environment), the answers saved under REC
        (never in the repository); OSA_NEWS_LIVE_RECORDED=REC runs test_manager_cpp.LiveRecordedParity on them
  cpp_shadow.py compare --scratch DIR [--from T] [--to T]
        per API over the window: polls, items, requests, errors of both (history.jsonl), the C++ poll ids
        (poll_ids.jsonl) against the ids the live Python manager stored, and the ids the shadow stored against the
        live store. Writes DIR/compare.txt and DIR/compare.json.

Rate limits: the shadow doubles the API calls. Skipped (covered by the recorded-response parity tests): marketaux and
alphavantage (daily quotas), finnhub (60 / min, Python uses 50), massive (5 / min), yahoo (Python child either way;
Yahoo throttles the host). Reduced: finviz, alpaca, nasdaq, google. The Alpaca news stream is never opened (one
connection per account).
"""

import argparse
import json
import os
import shutil
import sys
import time

LIVE = os.path.expanduser('~/osa_data')
SHADOW_APIS = ['finviz', 'alpaca', 'nasdaq', 'sec', 'sec_filings', 'wires', 'nasdaq_halts', 'google', 'benzinga']
SKIPPED = {'marketaux': 'daily quota 90 requests (free tier 100)', 'alphavantage': 'daily quota 20 requests (25)',
           'finnhub': 'free tier 60 / min, Python already uses 50', 'massive': 'free tier 5 / min, Python uses them all',
           'yahoo': 'Python child either way (cpp_child.py); Yahoo throttles the host (429s)',
           'polygon': 'framework only (off)', 'tiingo': 'framework only (off)', 'webull': 'framework only (off)',
           'stocktwits': 'framework only (off)'}
SHADOW_SETTINGS = {
    'finviz': {'poll_sec': 300, 'rate_per_min': 10},       # Elite export: 429-prone, Python polls every 60 s
    'alpaca': {'rate_per_min': 30},                        # the account's 200 / min data limit is shared
    'nasdaq': {'rate_per_min': 10},
    'google': {'rate_per_min': 5},
    'benzinga': {'rate_per_min': 15},
}
CONFIG = {'apis': SHADOW_APIS, 'gate': '', 'stream_alpaca': False, 'ingest': False, 'news_db_enabled': False,
          'wake_trader': False, 'wake_sip': False, 'runner_detector': False}


def plan(scratch, days):
    data = os.path.join(scratch, 'data')
    steps = [('offsets', None, os.path.join(scratch, 'live_offsets.json'))]      # first: the live sizes before the copy
    for name in ('screeners', 'trading', 'profiles'):
        steps.append(('link', os.path.join(LIVE, name), os.path.join(data, name)))
    steps.append(('link', os.path.join(LIVE, 'var', 'stock_market_data'), os.path.join(data, 'var', 'stock_market_data')))
    store = os.path.join(LIVE, 'db', 'news', 'store')
    for day in sorted(d for d in os.listdir(store) if d[:2] == '20')[-days:]:
        steps.append(('copytree', os.path.join(store, day), os.path.join(data, 'db', 'news', 'store', day)))
    for tree in ('by_symbol', 'sec'):
        steps.append(('copytree', os.path.join(LIVE, 'db', 'news', tree), os.path.join(data, 'db', 'news', tree)))
    for tree in ('facts', 'calibration'):
        src = os.path.join(LIVE, 'news', tree)
        if os.path.isdir(src):
            steps.append(('copytree', src, os.path.join(data, 'news', tree)))
    hot = os.path.join(LIVE, 'news', 'hot')
    if os.path.isdir(hot):
        steps.append(('copytree', hot, os.path.join(data, 'news', 'hot')))      # the hot list's symbols are tier 0
    sipc = os.path.join(LIVE, 'var', 'osa_sip_manager', 'config.json')
    if os.path.exists(sipc):
        steps.append(('copy', sipc, os.path.join(data, 'var', 'osa_sip_manager', 'config.json')))   # holidays
    for name in SHADOW_APIS:
        src = os.path.join(LIVE, 'news', name, 'api_settings.json')
        steps.append(('settings', src, os.path.join(data, 'news', name, 'api_settings.json')))
    steps.append(('config', None, os.path.join(data, 'var', 'osa_news_manager', 'config.json')))
    steps.append(('env', None, os.path.join(scratch, 'env.sh')))
    steps.append(('shadow_offsets', None, os.path.join(scratch, 'shadow_offsets.json')))
    return steps


def setup(scratch, days, run):
    scratch = os.path.abspath(scratch)
    if os.path.realpath(scratch).startswith(os.path.realpath(LIVE)):
        raise SystemExit('ERROR - the scratch folder must not be under ~/osa_data')
    data = os.path.join(scratch, 'data')
    for kind, src, dest in plan(scratch, days):
        print(f"{'' if run else 'DRY RUN '}{kind:9s} {src or '-'} -> {dest}")
        if not run:
            continue
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        if kind == 'link':
            if not os.path.lexists(dest):
                os.symlink(src, dest)
        elif kind == 'copytree':
            if os.path.isdir(dest):
                shutil.rmtree(dest)
            shutil.copytree(src, dest)
        elif kind == 'copy':
            shutil.copy2(src, dest)
        elif kind == 'settings':
            doc = {}
            try:
                with open(src) as h:
                    doc = json.load(h)
            except (OSError, ValueError):
                pass
            doc.update(SHADOW_SETTINGS.get(os.path.basename(os.path.dirname(dest)), {}))
            with open(dest, 'w') as h:
                json.dump(doc, h, indent=1)
        elif kind == 'config':
            with open(dest, 'w') as h:
                json.dump(CONFIG, h, indent=1)
        elif kind == 'env':
            with open(dest, 'w') as h:
                h.write(f"export OSA_DATA={data} OSAdata={data} OSAvar={data}/var OSAlogs={data}/logs "
                        f"OSAetc={data}/etc OSA_NEWS_MANAGER_DIR={data}/var/osa_news_manager OSA_UPLOAD=0 "
                        f"OSA_NEWS_SHADOW=1 TZ=America/New_York\n"
                        "unset OSA_MANAGER_FALLBACK_FILE OSA_MANAGER_FALLBACK_CMD OSA_CORE OSA_CORE_MAIN_DATA\n")
        elif kind == 'offsets':
            store = os.path.join(LIVE, 'db', 'news', 'store')
            off = {d: os.path.getsize(os.path.join(store, d, 'news.jsonl')) for d in os.listdir(store)
                   if os.path.exists(os.path.join(store, d, 'news.jsonl'))}
            with open(dest, 'w') as h:
                json.dump({'at': time.time(), 'sizes': off}, h)
        elif kind == 'shadow_offsets':
            store = os.path.join(data, 'db', 'news', 'store')
            off = {d: os.path.getsize(os.path.join(store, d, 'news.jsonl')) for d in os.listdir(store)
                   if os.path.exists(os.path.join(store, d, 'news.jsonl'))}
            with open(dest, 'w') as h:
                json.dump({'at': time.time(), 'sizes': off}, h)
    if run:
        for d in ('logs', 'etc'):
            os.makedirs(os.path.join(data, d), exist_ok=True)
    return 0


def read_jsonl(path, start=0):
    out = []
    try:
        with open(path, 'rb') as h:
            h.seek(start)
            for line in h.read().splitlines():
                try:
                    out.append(json.loads(line))
                except ValueError:
                    pass
    except OSError:
        pass
    return out


def compare(scratch, t0=None, t1=None):
    data = os.path.join(scratch, 'data')
    offsets = json.load(open(os.path.join(scratch, 'live_offsets.json')))
    py_hist = read_jsonl(os.path.join(LIVE, 'var', 'osa_news_manager', 'history.jsonl'))
    cpp_hist = read_jsonl(os.path.join(data, 'var', 'osa_news_manager', 'history.jsonl'))
    t0 = t0 or min([h['start'] for h in cpp_hist] or [offsets['at']])
    t1 = t1 or time.time()
    rows = {}
    for side, hist in (('py', py_hist), ('cpp', cpp_hist)):
        for h in hist:
            if not (t0 <= h.get('start', 0) <= t1):
                continue
            r = rows.setdefault(h['api'], {}).setdefault(side, {'polls': 0, 'ok': 0, 'items': 0, 'new': 0, 'merged': 0,
                                                                  'requests': 0, 'errors': 0, 'symbols': 0})
            r['polls'] += 1
            if h.get('result') == 'ok':
                r['ok'] += 1
                for k in ('items', 'new', 'merged', 'requests', 'errors', 'symbols'):
                    r[k] += int(h.get(k) or 0)
            else:
                r['errors'] += 1
    # the ids: what the live Python manager stored / merged in the window (appended day file lines), every id the
    # live store has, the ids each C++ poll returned, and what the shadow stored in the window
    store = os.path.join(LIVE, 'db', 'news', 'store')
    py_window, live_all, live_time, live_syms = {}, {}, {}, {}
    for d in sorted(os.listdir(store)):
        p = os.path.join(store, d, 'news.jsonl')
        if not os.path.exists(p):
            continue
        start = offsets['sizes'].get(d, 0)
        pos = 0
        with open(p, 'rb') as h:                 # every id of the live store (ids and APIs only)
            for raw in h:
                at, pos = pos, pos + len(raw)
                try:
                    it = json.loads(raw)
                except ValueError:
                    continue
                before = live_all.get(it['id'])
                now_apis = set(it.get('apis') or [])
                if at >= start:
                    # the API(s) that made this line: a new item's first API, or the APIs a merge added
                    added = {it.get('api')} if before is None else now_apis - before
                    for a in added:
                        py_window.setdefault(a, set()).add(it['id'])
                live_all.setdefault(it['id'], set()).update(now_apis)
                live_time[it['id']] = it.get('time') or ''
                live_syms[it['id']] = it.get('symbols') or []
    cpp_ids = {}
    for rec in read_jsonl(os.path.join(data, 'var', 'osa_news_manager', 'poll_ids.jsonl')):
        if t0 <= rec['t'] <= t1:
            cpp_ids.setdefault(rec['api'], set()).update(rec['ids'])
    shadow_offsets = json.load(open(os.path.join(scratch, 'shadow_offsets.json')))['sizes']
    sstore = os.path.join(data, 'db', 'news', 'store')
    cpp_stored = {}
    for d in sorted(os.listdir(sstore)):
        p = os.path.join(sstore, d, 'news.jsonl')
        for it in read_jsonl(p, shadow_offsets.get(d, 0)):
            for a in it.get('apis') or []:
                cpp_stored.setdefault(a, set()).add(it['id'])
    # published in the window (5 min margins): the ids each store has for each API (market-wide feeds: equal sets)
    shadow_all, shadow_time = {}, {}
    for d in sorted(os.listdir(sstore)):
        for it in read_jsonl(os.path.join(sstore, d, 'news.jsonl')):
            shadow_all.setdefault(it['id'], set()).update(it.get('apis') or [])
            shadow_time[it['id']] = it.get('time') or ''
    lo = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(t0 + 300))
    hi = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(t1 - 300))
    pub = {}
    # the Python side only for items about a symbol the shadow watches: the live manager also polls the symbols
    # its Alpaca stream named (the shadow opens no stream), which the shadow never sees
    try:
        watched = set(json.load(open(os.path.join(data, 'news', 'watch.json')))['symbols'])
    except (OSError, ValueError, KeyError):
        watched = set()
    market_wide = {'sec', 'wires', 'nasdaq_halts'}
    for side, allm, tm in (('py', live_all, live_time), ('cpp', shadow_all, shadow_time)):
        for i, apis_ in allm.items():
            if lo <= tm.get(i, '') <= hi:
                for a in apis_:
                    if side == 'py' and a not in market_wide and not (set(live_syms.get(i, ())) & watched):
                        continue
                    pub.setdefault(a, {}).setdefault(side, set()).add(i)
    out = {'from': t0, 'to': t1, 'apis': {}, 'skipped': SKIPPED}
    # py ids in c++: the ids the live Python manager stored new or merged in for that API in the window (the API that
    # made the line) that the C++ polls of the same API returned in the window too
    lines = [f"C++ news manager shadow vs the live Python manager, {time.strftime('%Y-%m-%d %H:%M', time.localtime(t0))}"
             f" - {time.strftime('%H:%M', time.localtime(t1))} ET ({(t1 - t0) / 60:.0f} min)", '',
             f"{'API':<13} {'polls py/c++':>13} {'items py/c++':>15} {'req py/c++':>11} {'err py/c++':>10} "
             f"{'py ids in c++':>14} {'c++ stored in live':>19} {'published in window py/c++/both':>32}"]
    for api in sorted(set(rows) | set(cpp_ids)):
        r = rows.get(api, {})
        p, c = r.get('py', {}), r.get('cpp', {})
        pw, ci, cs = py_window.get(api, set()), cpp_ids.get(api, set()), cpp_stored.get(api, set())
        found = len(pw & ci)
        in_live = len([i for i in cs if i in live_all])
        in_live_api = len([i for i in cs if api in live_all.get(i, ())])
        out['apis'][api] = {'py': p, 'cpp': c, 'py_window_ids': len(pw), 'py_ids_found_by_cpp': found,
                            'cpp_ids': len(ci), 'cpp_stored': len(cs), 'cpp_stored_in_live': in_live,
                            'cpp_stored_in_live_same_api': in_live_api,
                            'cpp_stored_missing_in_live': sorted(i for i in cs if i not in live_all)[:20],
                            'published_in_window': {'py': len(pub.get(api, {}).get('py', ())),
                                                    'cpp': len(pub.get(api, {}).get('cpp', ())),
                                                    'both': len(pub.get(api, {}).get('py', set()) &
                                                                pub.get(api, {}).get('cpp', set())),
                                                    'py_only': sorted(pub.get(api, {}).get('py', set()) -
                                                                      pub.get(api, {}).get('cpp', set()))[:20],
                                                    'cpp_only': sorted(pub.get(api, {}).get('cpp', set()) -
                                                                       pub.get(api, {}).get('py', set()))[:20]}}
        lines.append(f"{api:<13} {p.get('polls', 0):>6}/{c.get('polls', 0):<6} {p.get('items', 0):>7}/{c.get('items', 0):<7} "
                     f"{p.get('requests', 0):>5}/{c.get('requests', 0):<5} {p.get('errors', 0):>4}/{c.get('errors', 0):<5} "
                     f"{found:>6}/{len(pw):<7} {in_live:>8}/{len(cs):<10} "
                     f"{out['apis'][api]['published_in_window']['py']:>10}/{out['apis'][api]['published_in_window']['cpp']}"
                     f"/{out['apis'][api]['published_in_window']['both']}")
    lines += ['', 'Skipped in the shadow (recorded-response parity covers them):']
    lines += [f"  {k}: {v}" for k, v in SKIPPED.items()]
    with open(os.path.join(scratch, 'compare.json'), 'w') as h:
        json.dump(out, h, indent=1)
    with open(os.path.join(scratch, 'compare.txt'), 'w') as h:
        h.write('\n'.join(lines) + '\n')
    print('\n'.join(lines))
    return 0


# ---- record: real answers of the live APIs, one small request set each, for the recorded-response parity ----
# (vendor data: kept in the scratch folder, never in the repository; no key is written: a route is the URL up to its
# first key parameter)
RECORD = [  # (case, api, symbols from the watch list (n) or a fixed list, settings)
    ('alpaca', 'alpaca', 10, {'pages': 1, 'batch_size': 30}),
    ('finviz', 'finviz', 5, {'batch_size': 10}),
    ('nasdaq', 'nasdaq', 2, {}),
    ('google', 'google', 2, {}),
    ('sec', 'sec', 0, {}),
    ('sec_filings', 'sec_filings', 3, {}),
    ('wires', 'wires', 0, {}),
    ('nasdaq_halts', 'nasdaq_halts', 0, {}),
    ('finnhub', 'finnhub', 1, {}),
    ('massive', 'massive', 1, {}),
]
KEY_PARAMS = ('token=', 'auth=', 'apiKey=', 'api_token=', 'apikey=')


def _route(url):
    """The URL without its scheme, up to (not including) its first key parameter; finnhub: up to its symbol (its
    from / to dates follow the clock)."""
    url = url.split('://', 1)[-1]
    cut = len(url)
    for k in KEY_PARAMS:
        for sep in ('?', '&'):
            i = url.find(sep + k)
            if i >= 0:
                cut = min(cut, i)
    url = url[:cut]
    if 'finnhub.io' in url and '&from=' in url:
        url = url[:url.index('&from=')]
    for k in KEY_PARAMS:
        if k in url:
            raise ValueError('a key parameter left in a route')
    return url


def record(scratch, out_dir, only=None):
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from osa_news import apis, items
    data = os.path.join(scratch, 'data')
    watch = json.load(open(os.path.join(data, 'news', 'watch.json')))['symbols']
    ranked = sorted(watch, key=lambda s: (watch[s]['tier'], s))
    os.makedirs(out_dir, exist_ok=True)
    for case, name, n, settings in RECORD:
        if only and case not in only:
            continue
        a = apis.get(name, data=data)
        why = a.available()
        if why:
            print(f"{case}: skipped ({why})")
            continue
        a.settings.update(settings)
        http = a.http
        real_get = http.get
        bodies = []

        def get(url, headers=None, timeout=20, params=None, _real=real_get, _b=bodies):
            import urllib.parse
            full = url + (('&' if '?' in url else '?') + urllib.parse.urlencode(params) if params else '')
            status, body, info = _real(url, headers=headers, timeout=timeout, params=params)
            _b.append((_route(full), body))
            return status, body, info
        http.get = get
        symbols = ranked[:n] if n else []
        now = time.time()
        since = items.utc_now() - __import__('datetime').timedelta(hours=float(a.settings.get('lookback_hours') or 72))
        try:
            res = a.fetch(symbols, since)
            got = len(res.items)
        except Exception as error:          # noqa: BLE001
            got = f"error {a.redact(error)}"
        d = os.path.join(out_dir, case)
        os.makedirs(d, exist_ok=True)
        routes = []
        for i, (route, body) in enumerate(bodies):
            path = os.path.join(d, f"{i}.body")
            with open(path, 'wb') as h:
                h.write(body)
            routes.append([route, path])
        with open(os.path.join(d, 'case.json'), 'w') as h:
            json.dump({'api': name, 'symbols': symbols, 'since': since.timestamp(), 'now': now, 'settings': settings,
                       'routes': routes, 'data': data}, h, indent=1)
        print(f"{case}: {len(bodies)} answers, {got} items")
    return 0


def main(argv=None):
    p = argparse.ArgumentParser(prog='cpp_shadow.py')
    sub = p.add_subparsers(dest='cmd', required=True)
    s = sub.add_parser('setup')
    s.add_argument('--scratch', required=True)
    s.add_argument('--days', type=int, default=3)
    s.add_argument('--run', action='store_true')
    s = sub.add_parser('compare')
    s.add_argument('--scratch', required=True)
    s.add_argument('--from', dest='t0', type=float)
    s.add_argument('--to', dest='t1', type=float)
    s = sub.add_parser('record')
    s.add_argument('--scratch', required=True)
    s.add_argument('--out', required=True)
    s.add_argument('--only', nargs='*')
    a = p.parse_args(argv)
    if a.cmd == 'record':
        return record(os.path.abspath(a.scratch), os.path.abspath(a.out), a.only)
    if a.cmd == 'setup':
        return setup(a.scratch, a.days, a.run)
    return compare(os.path.abspath(a.scratch), a.t0, a.t1)


if __name__ == '__main__':
    sys.exit(main())
