# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
today_list.py - a core's own list of today's extra stocks, the ones its screener does not have (personal 11/25: "each
core should have a todays list of stocks it wants to added that the screener does not have", "configurable as to
where the list input is from", "personal is Webull watch list", "others might be txt or json").

  python3 today_list.py --root CORE_ROOT --repo OSA_REPO

CORE_ROOT/etc/today_list.json: {"source": "webull:Today" | "file:etc/today.txt" | "file:etc/today.json", "max": 25,
"sessions": "pre,regular,post"}. A webull: source is the owner's Webull watchlist of that name (the live app key from
WEBULL_LIVE_APP_KEY / _SECRET, for the watchlist read only); a .txt file has one ticker a line (# comments); a .json
file is a list of tickers or {"tickers": [...]}; a relative path is under the core root. No config: nothing done.
Writes CORE_ROOT/etc/today_list.txt (the tickers now) and adds each new one as a hot pick of the core (cpp/bin/
osa_sip_picks --data-dir CORE_ROOT add T --expires day --user today_list), so the core's own SIP analysis gives it
real levels; an AI trader core reads the list in its inputs (agent_inputs.py). Prints a one-line JSON result.
"liquid_movers" (personal 11/30/2026: the day's liquid mid / large cap movers as candidates, "configurable to disable"):
{"enabled": true, "min_price": 5, "min_dollar_volume": 20000000, "min_change_pct": 3, "max": 10} adds, after the
source's tickers, the newest gainers scan's stocks (MAIN/var/osa_sip_run_cpp/driver/<stamp>/inputs/gainers.csv) at or
over that price, dollar volume and day change, the biggest movers first. Candidates only: the core's own SIP run and
rules decide. "enabled": false (or no block) turns it off; with no "source" only the movers are added.
NOTICE: Rules based automation from public market data. It is not financial advice.
"""
import argparse
import datetime
import json
import os
import re
import subprocess
import sys
from pathlib import Path

TICKER = re.compile(r'^[A-Z0-9][A-Z0-9.\-]{0,9}$')


def from_webull(name: str) -> list:
    from webull.core.client import ApiClient
    from webull.data.quotes.watchlist import Watchlist
    w = Watchlist(ApiClient(os.environ['WEBULL_LIVE_APP_KEY'], os.environ['WEBULL_LIVE_APP_SECRET'], 'us'))
    lists = {x['name']: x['watchlist_id'] for x in w.get_watchlist().json()}
    if name not in lists:
        raise SystemExit(f"no Webull watchlist named {name!r}")
    got = w.get_instruments(lists[name]).json()
    items = got if isinstance(got, list) else got.get('instruments') or []
    return [str(i.get('symbol') or '') for i in items]


def from_file(path: Path) -> list:
    text = path.read_text()
    if path.suffix.lower() == '.json':
        doc = json.loads(text)
        return [str(x) for x in (doc.get('tickers') if isinstance(doc, dict) else doc) or []]
    return [line.split('#', 1)[0] for line in text.splitlines()]


def liquid_movers(main: Path, cfg: dict) -> list:
    """the newest gainers scan's liquid movers: price, dollar volume and day change at or over the minimums"""
    import csv
    drv = main / 'var' / 'osa_sip_run_cpp' / 'driver'
    stamps = sorted(d.name for d in drv.iterdir() if (d / 'inputs' / 'gainers.csv').exists()) if drv.is_dir() else []
    if not stamps:
        return []

    def num(x):
        try:
            return float(str(x).replace('%', '').replace(',', ''))
        except ValueError:
            return 0.0
    lo_px, lo_dv = float(cfg.get('min_price', 5)), float(cfg.get('min_dollar_volume', 20e6))
    lo_ch = float(cfg.get('min_change_pct', 3)) / 100.0       # the scan's Change is a fraction (0.05 = +5%)
    rows = []
    with open(drv / stamps[-1] / 'inputs' / 'gainers.csv', newline='') as f:
        for r in csv.DictReader(f):
            px, ch = num(r.get('Price')), num(r.get('Change'))
            dv = num(r.get('Dollar_Volume')) or px * num(r.get('Volume'))
            if px >= lo_px and dv >= lo_dv and ch >= lo_ch:
                rows.append((ch, str(r.get('Ticker') or '')))
    rows.sort(key=lambda x: -x[0])
    return [t for _, t in rows][:int(cfg.get('max', 10))]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog='today_list')
    ap.add_argument('--root', required=True)
    ap.add_argument('--repo', required=True)
    ap.add_argument('--main', default='', help="production's data root (the gainers scan); default OSA_CORE_MAIN_DATA or ROOT")
    a = ap.parse_args(argv)
    root, repo = Path(a.root), Path(a.repo)
    cfg_path = root / 'etc' / 'today_list.json'
    if not cfg_path.exists():
        print(json.dumps({'today_list': 'no etc/today_list.json'}))
        return 0
    cfg = json.loads(cfg_path.read_text())
    src = str(cfg.get('source') or '')
    lm = cfg.get('liquid_movers') if isinstance(cfg.get('liquid_movers'), dict) else {}
    lm_on = bool(lm.get('enabled'))
    if not src and lm_on:
        raw = []
    elif src.startswith('webull:'):
        raw = from_webull(src[len('webull:'):])
    elif src.startswith('file:'):
        p = Path(src[len('file:'):]).expanduser()
        raw = from_file(p if p.is_absolute() else root / p)
    else:
        print(json.dumps({'today_list': f"unknown source {src!r} (webull:NAME or file:PATH)"}))
        return 2
    tickers = []
    for t in raw:
        t = t.strip().upper()
        if TICKER.match(t) and t not in tickers:
            tickers.append(t)
    tickers = tickers[:int(cfg.get('max') or 25)]
    movers = []
    if lm_on:
        main_root = Path(a.main or os.environ.get('OSA_CORE_MAIN_DATA') or root)
        try:
            movers = [t for t in liquid_movers(main_root, lm) if TICKER.match(t) and t not in tickers]
        except OSError as e:
            print(json.dumps({'liquid_movers': f'not read: {e}'}), file=sys.stderr)
        tickers += movers
        src = (src + ' + ' if src else '') + 'liquid movers'
    out = root / 'etc' / 'today_list.txt'
    old = []
    if out.exists():
        old = [x.strip() for x in out.read_text().splitlines() if x.strip() and not x.startswith('#')]
    out.write_text(f"# {src}, {datetime.datetime.now().isoformat(timespec='seconds')}\n" + ''.join(t + '\n' for t in tickers))
    added = []
    day = datetime.date.today().isoformat()
    mark = root / 'var' / 'osa_today_list' / f'{day}.json'
    done = set(json.loads(mark.read_text())) if mark.exists() else set()
    for t in tickers:
        if t in done:
            continue
        r = subprocess.run([str(repo / 'cpp' / 'bin' / 'osa_sip_picks'), '--data-dir', str(root), 'add', t, '--expires', 'day',
                            '--sessions', str(cfg.get('sessions') or 'pre,regular,post'), '--user', 'today_list',
                            '--reason', f"the core's today list ({src})"], capture_output=True, text=True, timeout=30)
        if r.returncode == 0:
            added.append(t)
            done.add(t)
    mark.parent.mkdir(parents=True, exist_ok=True)
    mark.write_text(json.dumps(sorted(done)) + '\n')
    print(json.dumps({'today_list': tickers, 'liquid_movers': movers, 'new_picks': added, 'dropped': [t for t in old if t not in tickers]}))
    return 0


if __name__ == '__main__':
    sys.exit(main())
