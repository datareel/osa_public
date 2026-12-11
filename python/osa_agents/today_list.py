# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
today_list.py - a core's own list of today's extra stocks, the ones its screener does not have (the owner 11/25: "each
core should have a todays list of stocks it wants to added that the screener does not have", "configurable as to
where the list input is from", the owner's is a Webull watch list, "others might be txt or json").

DEV twin (osa_public) of osa_prod python/osa_agents/today_list.py (osa_prod da88a38, e93f9a0, merge 79eef56): the same
config, list and liquid movers, with DEV's roots.

  python3 today_list.py --root CORE_ROOT --repo OSA_REPO [--main MAIN_DATA_ROOT] [--data DEV_ROOT]

Roots: --root is the core's own root and --main production's main root (both READ ONLY; --main default
OSA_CORE_MAIN_DATA or --root); --data is DEV's root of the core (default $OSA_DEV_DATA/cores/<name>, $OSA_DEV_DATA for
the main root; python/osa_devdb.py dev_core_root), where the config is and everything is written. A --data outside
$OSA_DEV_DATA is refused.

DEV_ROOT/etc/today_list.json: {"source": "webull:Today" | "file:etc/today.txt" | "file:etc/today.json", "max": 25,
"sessions": "pre,regular,post"}. A .txt file has one ticker a line (# comments); a .json file is a list of tickers or
{"tickers": [...]}; a relative path is under DEV_ROOT. A webull: source is a Webull watchlist of that name: in DEV
only with OSA_DEV_TODAY_WEBULL=1 and the core's own key in the environment (WEBULL_LIVE_APP_KEY / _SECRET, the
watchlist read only); otherwise the source gives nothing and the result says so. No config: nothing done.
Writes DEV_ROOT/etc/today_list.txt (the tickers now) and adds each new one as a hot pick in DEV's picks
(osa_sip.picks.add on DEV_ROOT, source manual:today_list; production adds them to the core's own picks with
cpp/bin/osa_sip_picks), remembered in DEV_ROOT/var/osa_today_list/<day>.json. Prints a one-line JSON result.
"liquid_movers" (the owner 11/30/2026: the day's liquid mid / large cap movers as candidates, "configurable to
disable"): {"enabled": true, "min_price": 5, "min_dollar_volume": 20000000, "min_change_pct": 3, "max": 10} adds, after
the source's tickers, the newest gainers scan's stocks (MAIN/var/osa_sip_run_cpp/driver/<stamp>/inputs/gainers.csv,
read only) at or over that price, dollar volume and day change, the biggest movers first. Candidates only: the core's
own SIP run and rules decide. "enabled": false (or no block) turns it off; with no "source" only the movers are added.
NOTICE: Rules based automation from public market data. It is not financial advice.
"""
import argparse
import csv
import datetime
import json
import os
import re
import sys
from pathlib import Path

PY = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PY))
import osa_devdb  # noqa: E402  (python/osa_devdb.py: DEV's data root)

TICKER = re.compile(r'^[A-Z0-9][A-Z0-9.\-]{0,9}$')


def from_webull(name: str) -> list:
    if os.environ.get('OSA_DEV_TODAY_WEBULL', '') != '1':
        raise LookupError('webull source off in DEV (OSA_DEV_TODAY_WEBULL=1 with the core\'s own key opts in)')
    from webull.core.client import ApiClient
    from webull.data.quotes.watchlist import Watchlist
    w = Watchlist(ApiClient(os.environ['WEBULL_LIVE_APP_KEY'], os.environ['WEBULL_LIVE_APP_SECRET'], 'us'))
    lists = {x['name']: x['watchlist_id'] for x in w.get_watchlist().json()}
    if name not in lists:
        raise LookupError(f"no Webull watchlist named {name!r}")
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


def add_pick(data: Path, ticker: str, sessions: str, src: str) -> bool:
    """A hot pick of the day in DEV's picks (DEV_ROOT/picks): production's osa_sip_picks add ... --user today_list."""
    sys.path.insert(0, str(PY / 'osa_sip'))
    from osa_sip import picks
    try:
        picks.add(data, ticker, f"the core's today list ({src})", picks.manual_source('today_list'), 'day', 1.0,
                  sessions, None, 'long')
        return True
    except Exception:       # noqa: BLE001 - as production: a refused add is just not added
        return False


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog='today_list')
    ap.add_argument('--root', required=True, help="the core's own root (read only)")
    ap.add_argument('--repo', required=True)
    ap.add_argument('--main', default='', help="production's data root (the gainers scan); default OSA_CORE_MAIN_DATA or ROOT")
    ap.add_argument('--data', default='', help="DEV's root of the core (default $OSA_DEV_DATA/cores/<name>)")
    ap.add_argument('--day', default='', help=argparse.SUPPRESS)        # tests: the picks' day mark
    a = ap.parse_args(argv)
    root = Path(a.root)
    main_root = Path(a.main or os.environ.get('OSA_CORE_MAIN_DATA') or root)
    data = Path(a.data) if a.data else osa_devdb.dev_core_root(root, main_root)
    try:
        osa_devdb.check_dev_write(data)
    except osa_devdb.DevWriteRefused as e:
        print(json.dumps({'today_list': f'refused: {e}'}))
        return 64
    cfg_path = data / 'etc' / 'today_list.json'
    if not cfg_path.exists():
        print(json.dumps({'today_list': 'no etc/today_list.json'}))
        return 0
    cfg = json.loads(cfg_path.read_text())
    src = str(cfg.get('source') or '')
    lm = cfg.get('liquid_movers') if isinstance(cfg.get('liquid_movers'), dict) else {}
    lm_on = bool(lm.get('enabled'))
    note = ''
    if not src and lm_on:
        raw = []
    elif src.startswith('webull:'):
        try:
            raw = from_webull(src[len('webull:'):])
        except LookupError as e:
            raw, note = [], str(e)
    elif src.startswith('file:'):
        p = Path(src[len('file:'):]).expanduser()
        raw = from_file(p if p.is_absolute() else data / p)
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
        try:
            movers = [t for t in liquid_movers(main_root, lm) if TICKER.match(t) and t not in tickers]
        except OSError as e:
            print(json.dumps({'liquid_movers': f'not read: {e}'}), file=sys.stderr)
        tickers += movers
        src = (src + ' + ' if src else '') + 'liquid movers'
    out = data / 'etc' / 'today_list.txt'
    old = []
    if out.exists():
        old = [x.strip() for x in out.read_text().splitlines() if x.strip() and not x.startswith('#')]
    out.write_text(f"# {src}, {datetime.datetime.now().isoformat(timespec='seconds')}\n" + ''.join(t + '\n' for t in tickers))
    added = []
    day = a.day or datetime.date.today().isoformat()
    mark = data / 'var' / 'osa_today_list' / f'{day}.json'
    done = set(json.loads(mark.read_text())) if mark.exists() else set()
    for t in tickers:
        if t in done:
            continue
        if add_pick(data, t, str(cfg.get('sessions') or 'pre,regular,post'), src):
            added.append(t)
            done.add(t)
    mark.parent.mkdir(parents=True, exist_ok=True)
    mark.write_text(json.dumps(sorted(done)) + '\n')
    res = {'today_list': tickers, 'liquid_movers': movers, 'new_picks': added, 'dropped': [t for t in old if t not in tickers]}
    if note:
        res['note'] = note
    print(json.dumps(res))
    return 0


if __name__ == '__main__':
    sys.exit(main())
