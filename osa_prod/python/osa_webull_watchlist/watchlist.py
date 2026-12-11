# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
watchlist.py - a SIP core's current picks into one of the owner's Webull watchlists (personal 11/25: "Under OSA SIP keep a
list of today's picks", one list per core he names). Python only because the Webull OpenAPI SDK is Python.

  python3 watchlist.py --root CORE_ROOT [--now HH:MM] [--dry-run]

The core names its list in CORE_ROOT/etc/webull_watchlist.json: {"list": "OSA SIP", "top": 10}; no file, nothing done.
"pull": {"Today": "etc/max_price_exempt.txt"} also writes the symbols of those Webull lists into those files (under the
core root, one a line), e.g. the trader's max price exemptions (personal 11/25: "except for what is in my Today watch list").
The picks are the list the core's trader trades now: sip_daytrade_top10_pre.csv before 09:30, sip_daytrade_top10.csv
09:30-16:00, sip_daytrade_top10_post.csv after, in rank order (the first `top`). The watchlist is created when it is
missing, then made exactly those picks in that order. The live app key is used (the only one Webull's watchlist API
takes), for watchlists only: never an order. Each push is logged in CORE_ROOT/var/osa_webull_watchlist/last.json.
NOTICE: Rules based automation from public market data. It is not financial advice.
"""
import argparse
import csv
import datetime
import json
import os
import sys
from pathlib import Path


def picks(root: Path, hhmm: str, top: int) -> tuple[list, str]:
    reports = root / 'screeners' / 'sip' / 'reports'
    name = 'sip_daytrade_top10_pre.csv' if hhmm < '09:30' else 'sip_daytrade_top10.csv' if hhmm < '16:00' \
        else 'sip_daytrade_top10_post.csv'
    path = reports / name
    if not path.exists():
        return [], str(path)
    with open(path) as f:
        rows = [r for r in csv.DictReader(f) if (r.get('Ticker') or '').strip()]
    rows.sort(key=lambda r: float(r.get('DT_Rank') or 999))
    out = []
    for r in rows:
        t = r['Ticker'].strip().upper()
        if t not in out:
            out.append(t)
    return out[:top], str(path)


def push(list_name: str, symbols: list, dry: bool) -> dict:
    from webull.core.client import ApiClient
    from webull.data.quotes.watchlist import Watchlist
    key, secret = os.environ.get('WEBULL_LIVE_APP_KEY'), os.environ.get('WEBULL_LIVE_APP_SECRET')
    if not key or not secret:
        raise SystemExit('no Webull live app key (automate/drsecrets.sh webull)')
    w = Watchlist(ApiClient(key, secret, 'us'))
    lists = {x['name']: x['watchlist_id'] for x in w.get_watchlist().json()}
    if list_name not in lists:
        if dry:
            return {'create': list_name, 'add': symbols}
        w.create_watchlist(list_name)
        lists = {x['name']: x['watchlist_id'] for x in w.get_watchlist().json()}
    wid = lists[list_name]
    got = w.get_instruments(wid).json()
    items = got if isinstance(got, list) else got.get('instruments') or []
    old = [i.get('symbol') for i in items]
    gone = [s for s in old if s not in symbols]
    new = [s for s in symbols if s not in old]
    sort = [{'symbol': s, 'category': 'US_STOCK', 'sort': 100 - i} for i, s in enumerate(symbols)]
    if not dry:
        if gone:
            w.remove_instruments(wid, [{'symbol': s, 'category': 'US_STOCK'} for s in gone])
        if new:
            w.add_instruments(wid, [x for x in sort if x['symbol'] in new])
        keep = [x for x in sort if x['symbol'] not in new]
        if keep:
            w.update_instruments(wid, keep)
    return {'list': list_name, 'removed': gone, 'added': new, 'now': symbols}


def pull(root: Path, wanted: dict) -> dict:
    """The symbols of the Webull lists named in `wanted` ({list name: file under root}) written to those files."""
    from webull.core.client import ApiClient
    from webull.data.quotes.watchlist import Watchlist
    w = Watchlist(ApiClient(os.environ['WEBULL_LIVE_APP_KEY'], os.environ['WEBULL_LIVE_APP_SECRET'], 'us'))
    lists = {x['name']: x['watchlist_id'] for x in w.get_watchlist().json()}
    out = {}
    for name, rel in wanted.items():
        if name not in lists:
            out[name] = 'no such Webull list'
            continue
        got = w.get_instruments(lists[name]).json()
        items = got if isinstance(got, list) else got.get('instruments') or []
        syms = [str(i.get('symbol') or '').upper() for i in items if i.get('symbol')]
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + '.tmp')
        tmp.write_text(f"# Webull list {name}, pulled {datetime.datetime.now().isoformat(timespec='seconds')}\n" +
                       ''.join(s + '\n' for s in syms))
        tmp.replace(path)
        out[name] = syms
    return out


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog='osa_webull_watchlist')
    p.add_argument('--root', required=True)
    p.add_argument('--now', default=None, help='HH:MM (default now, US Eastern)')
    p.add_argument('--dry-run', action='store_true')
    a = p.parse_args(argv)
    root = Path(a.root)
    cfg_path = root / 'etc' / 'webull_watchlist.json'
    if not cfg_path.exists():
        print(f"no {cfg_path}: nothing to do")
        return 0
    cfg = json.loads(cfg_path.read_text())
    name, top = str(cfg.get('list') or '').strip(), int(cfg.get('top') or 10)
    if not name:
        print(f"{cfg_path}: no list name")
        return 2
    pulled = pull(root, cfg['pull']) if isinstance(cfg.get('pull'), dict) and cfg['pull'] and not a.dry_run else {}
    hhmm = a.now or datetime.datetime.now().strftime('%H:%M')
    symbols, source = picks(root, hhmm, top)
    if not symbols:
        print(json.dumps({'pulled': pulled, 'push': f"no picks in {source}: the list is left as it is"}))
        return 0
    out = push(name, symbols, a.dry_run)
    out['pulled'] = pulled
    out.update(time=datetime.datetime.now().isoformat(timespec='seconds'), source=source, dry_run=a.dry_run)
    if not a.dry_run:
        d = root / 'var' / 'osa_webull_watchlist'
        d.mkdir(parents=True, exist_ok=True)
        (d / 'last.json').write_text(json.dumps(out, indent=1) + '\n')
    print(json.dumps(out))
    return 0


if __name__ == '__main__':
    sys.exit(main())
