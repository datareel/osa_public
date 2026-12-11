# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
options_flow.py - the option-chain read for a core's picks (personal 11/25: "are we factoring in high call and put
volumes?", "Anything we can add for the options chains will be useful"). Tags and logs only: it never gates a buy.

  python3 options_flow.py --root CORE_ROOT [--main MAIN_DATA_ROOT] [--day YYYY-MM-DD] [--max 25]

On when CORE_ROOT/etc/options_flow.on exists (else it does nothing). The tickers: the core's today list
(etc/today_list.txt) and today's rows of its day trade lists (screeners/sip/reports/sip_daytrade_top10*.csv). For each,
one Alpaca OPRA snapshot pass (the contracts expiring within 30 days; APCA_API_KEY_ID / APCA_API_SECRET_KEY from
the environment) gives, from today's contract volume:
  call_volume, put_volume, call_put_ratio, put_share
  ntm_calls / ntm_puts       near the money (strike within 10%), expiring within 14 days
  top_call / top_put         the busiest strike and expiry of each side
  call_jump / put_jump       the change since this core's last read of the ticker today
  tag                        heavy_calls | heavy_puts | balanced | thin (under MIN_VOLUME contracts in all)
Writes CORE_ROOT/var/osa_options/latest.json (ticker -> the newest read), appends each read to
var/osa_options/<day>.jsonl, and writes var/osa_options/trades_<day>.jsonl: each entry the core's trader placed today
with the newest read of that ticker from before it (the options read next to each trade, for the scoreboard).
Prints a one-line JSON result. Best effort: a ticker that fails is noted and skipped.

OOA's options feed first (12/03/2026, personal: "OOA is going to supply OSA unusual options activity"): the picks are
written to OOA's request file (<feed>/requests/osa_agents_<core>.txt, rewritten each run; OOA drops it after 45 minutes
without a rewrite) and OOA's live host polls them every 240 seconds with every strike. A pick whose OOA file
(<feed>/<day>/<SYM>.json) is fresh (OOA_FRESH_SEC), covers every strike and 30 days is read from it, with no Alpaca
call (source "ooa"), and gets OOA's unusual options activity (<feed>/activity/<day>/<SYM>.json: flags such as
heavy_call_volume or otm_call_buying, and the top unusual contracts) as "ooa_activity". Any other pick (outside the
host's 9:30 AM to 4:15 PM ET, the first run after a new pick, the host down) is read from Alpaca as before (source
"alpaca"). The feed: --ooa-feed DIR, else $OSA_OOA_FEED, else ~/ooa_data/feed/options; "off": Alpaca only. OSA only
reads OOA's files and writes its own request file.
NOTICE: Rules based automation from public market data. It is not financial advice.
"""
import argparse
import csv
import datetime
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

LISTS = ('sip_daytrade_top10.csv', 'sip_daytrade_top10_pre.csv', 'sip_daytrade_top10_regular.csv',
         'sip_daytrade_top10_post.csv')
OCC = re.compile(r'^([A-Z.]{1,6})(\d\d)(\d\d)(\d\d)([CP])(\d{8})$')
TICKER = re.compile(r'^[A-Z][A-Z.\-]{0,9}$')
MIN_VOLUME = 500            # contracts today, calls + puts: under it the read is "thin"
HEAVY_RATIO = 3.0           # calls / puts at or over it: heavy_calls; puts / calls at or over it: heavy_puts
NEAR_EXPIRY_DAYS = 7        # this week's (and next Monday's) expiries


def tickers(root: Path, day: str, limit: int) -> list:
    out = []
    try:
        for line in (root / 'etc' / 'today_list.txt').read_text().splitlines():
            t = line.split('#', 1)[0].strip().upper()
            if t and t not in out:
                out.append(t)
    except OSError:
        pass
    for name in LISTS:
        try:
            with open(root / 'screeners' / 'sip' / 'reports' / name) as f:
                for r in csv.DictReader(f):
                    t = (r.get('Ticker') or '').strip().upper()
                    if t and str(r.get('Session_Day', ''))[:10] == day and t not in out:
                        out.append(t)
        except OSError:
            pass
    return [t for t in out if TICKER.match(t)][:limit]


def snapshots(sym: str, day: str, key: str, secret: str, days: int = 30) -> list:
    """[(type C|P, expiry date, strike, volume today)] for the contracts expiring within `days` days."""
    lte = (datetime.date.fromisoformat(day) + datetime.timedelta(days=days)).isoformat()
    out, token = [], ''
    for _ in range(10):
        q = {'feed': 'opra', 'limit': '1000', 'expiration_date_lte': lte}
        if token:
            q['page_token'] = token
        url = 'https://data.alpaca.markets/v1beta1/options/snapshots/' + urllib.parse.quote(sym) + '?' + urllib.parse.urlencode(q)
        req = urllib.request.Request(url, headers={'APCA-API-KEY-ID': key, 'APCA-API-SECRET-KEY': secret})
        with urllib.request.urlopen(req, timeout=10) as r:
            doc = json.loads(r.read().decode())
        for occ, snap in (doc.get('snapshots') or {}).items():
            m = OCC.match(occ)
            if not m:
                continue
            bar = (snap or {}).get('dailyBar') or {}
            exp = datetime.date(2000 + int(m.group(2)), int(m.group(3)), int(m.group(4)))
            out.append((m.group(5), exp, int(m.group(6)) / 1000.0, float(bar.get('v') or 0)))
        token = doc.get('next_page_token') or ''
        if not token:
            break
    return out


OOA_FRESH_SEC = 600         # an OOA file older than this is stale (OOA polls a requested name every 240 s)
OOA_TOP_UNUSUAL = 5         # unusual contracts passed on per pick


def ooa_feed_dir(arg: str):
    v = arg or os.environ.get('OSA_OOA_FEED', '') or str(Path.home() / 'ooa_data' / 'feed' / 'options')
    return None if v == 'off' else Path(v)


def ooa_request(feed: Path, core: str, picks: list) -> bool:
    """Write the picks to OOA's request file (one per line, atomic); only when OOA's feed folder exists."""
    if not feed or not feed.is_dir() or not picks:
        return False
    try:
        rq = feed / 'requests'
        rq.mkdir(exist_ok=True)
        name = 'osa_agents_' + re.sub(r'[^A-Za-z0-9_]', '_', core) + '.txt'
        tmp = rq / ('.' + name + '.tmp')          # not *.txt: OOA never reads half a file
        tmp.write_text('# OSA AI core ' + core + ': its picks, for OOA unusual options activity (options_flow.py)\n'
                       + ''.join(t + '\n' for t in picks))
        tmp.replace(rq / name)
        return True
    except OSError:
        return False


def ooa_contracts(feed: Path, sym: str, day: str, now: float):
    """[(type, expiry, strike, volume)] from OOA's fresh, every-strike, 30-day file of the ticker, else None."""
    if not feed:
        return None
    try:
        doc = json.loads((feed / day / (sym + '.json')).read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(doc, dict) or doc.get('schema') != 'ooa_shared_options/1' or doc.get('feed') != 'opra':
        return None
    if now - float(doc.get('epoch') or 0) > OOA_FRESH_SEC:
        return None
    if doc.get('strike_price_gte') is not None or doc.get('strike_price_lte') is not None:
        return None                                # a strike window: the totals need every strike
    lte = (datetime.date.fromisoformat(day) + datetime.timedelta(days=30)).isoformat()
    if str(doc.get('expiration_date_lte') or '') < lte:
        return None
    out = []
    for occ, snap in (doc.get('snapshots') or {}).items():
        m = OCC.match(occ)
        if not m:
            continue
        bar = (snap or {}).get('dailyBar') or {}
        exp = datetime.date(2000 + int(m.group(2)), int(m.group(3)), int(m.group(4)))
        out.append((m.group(5), exp, int(m.group(6)) / 1000.0, float(bar.get('v') or 0)))
    return out


def ooa_activity(feed: Path, sym: str, day: str, now: float):
    """OOA's unusual options activity of the ticker (its flags and top unusual contracts) when fresh, else None."""
    if not feed:
        return None
    try:
        doc = json.loads((feed / 'activity' / day / (sym + '.json')).read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(doc, dict) or doc.get('schema') != 'ooa_options_activity/1' or now - float(doc.get('epoch') or 0) > OOA_FRESH_SEC:
        return None
    keep = ('flags', 'call_volume', 'put_volume', 'call_put_ratio', 'near_call_volume', 'near_put_volume', 'otm_call_volume',
            'otm_put_volume', 'unusual_call_volume', 'unusual_call_at_ask', 'unusual_put_volume', 'unusual_put_at_ask',
            'unusual_contracts', 'time')
    out = {k: doc[k] for k in keep if k in doc}
    out['unusual'] = (doc.get('unusual') or [])[:OOA_TOP_UNUSUAL]
    return out


def price_of(root: Path, main: Path, sym: str, day: str):
    for base in (root, main):
        for name in LISTS:
            try:
                with open(base / 'screeners' / 'sip' / 'reports' / name) as f:
                    for r in csv.DictReader(f):
                        if (r.get('Ticker') or '').strip().upper() == sym and str(r.get('Session_Day', ''))[:10] == day:
                            for k in ('Intraday_Last', 'Price', 'Close'):
                                try:
                                    v = float(r.get(k) or 0)
                                    if v > 0:
                                        return v
                                except ValueError:
                                    pass
            except OSError:
                pass
    return None


def read(contracts: list, price, day: str, prev: dict) -> dict:
    today = datetime.date.fromisoformat(day)
    cv = sum(v for t, _, _, v in contracts if t == 'C')
    pv = sum(v for t, _, _, v in contracts if t == 'P')
    near = lambda t: sum(v for ty, e, k, v in contracts if ty == t and (e - today).days <= 14 and price and abs(k / price - 1) <= 0.10)
    def top(t):
        best = max((c for c in contracts if c[0] == t), key=lambda c: c[3], default=None)
        return None if not best or not best[3] else {'strike': best[2], 'expiry': best[1].isoformat(), 'volume': int(best[3])}
    total = cv + pv
    if total < MIN_VOLUME:
        tag = 'thin'
    elif pv == 0 or cv / pv >= HEAVY_RATIO:
        tag = 'heavy_calls'
    elif cv == 0 or pv / cv >= HEAVY_RATIO:
        tag = 'heavy_puts'
    else:
        tag = 'balanced'
    out = {'call_volume': int(cv), 'put_volume': int(pv), 'call_put_ratio': round(cv / pv, 2) if pv else None,
           'put_share': round(pv / total, 3) if total else None, 'ntm_calls': int(near('C')), 'ntm_puts': int(near('P')),
           'top_call': top('C'), 'top_put': top('P'), 'contracts': len(contracts), 'price': price, 'tag': tag}
    # near expiry (personal 11/25: call / put volume and short interest "give us a better idea of direction especially
    # when the options are close to expiring"): the contracts expiring within NEAR_EXPIRY_DAYS, their call / put
    # volume and ratio, and the busiest strike (where the hedging and any pin are) with its distance from the price
    ne = [x for x in contracts if 0 <= (x[1] - today).days <= NEAR_EXPIRY_DAYS]
    if ne:
        ncv = sum(v for t, _, _, v in ne if t == 'C')
        npv = sum(v for t, _, _, v in ne if t == 'P')
        by_strike = {}
        for t, e, k, v in ne:
            by_strike[k] = by_strike.get(k, 0) + v
        ks, kv = max(by_strike.items(), key=lambda kv: kv[1]) if by_strike else (None, 0)
        nt = ncv + npv
        out['near_expiry'] = {'days': NEAR_EXPIRY_DAYS, 'expiry': min(x[1] for x in ne).isoformat(), 'call_volume': int(ncv),
                              'put_volume': int(npv), 'call_put_ratio': round(ncv / npv, 2) if npv else None,
                              'busiest_strike': ks, 'busiest_volume': int(kv),
                              'strike_vs_price_pct': round((ks / price - 1) * 100, 1) if ks and price else None,
                              'tag': 'thin' if nt < MIN_VOLUME else ('heavy_calls' if not npv or ncv / npv >= HEAVY_RATIO else
                                                                    'heavy_puts' if not ncv or npv / ncv >= HEAVY_RATIO else 'balanced')}
    if prev and prev.get('day') == day:
        out['call_jump'] = out['call_volume'] - int(prev.get('call_volume') or 0)
        out['put_jump'] = out['put_volume'] - int(prev.get('put_volume') or 0)
    return out


def oi_change(main_root: Path, sym: str, day: str, near_days: int = 30) -> dict:
    """Opened or closed (personal 11/25: was the stock bought or the contract only sold): the open interest of the
    nearest expiries (Yahoo, python/osa_yahoo/yahoo_child.news_options; it updates once a day) against the last
    earlier day's, kept in <main data>/var/osa_options/oi/<day>.json. Calls / puts opened (OI up 5%+), closed (down
    5%+) or flat; 'first read' the first day. {} on a failure."""
    oi_dir = main_root / 'var' / 'osa_options' / 'oi'
    oi_dir.mkdir(parents=True, exist_ok=True)
    today_p = oi_dir / f'{day}.json'
    try:
        cur = json.loads(today_p.read_text())
    except (OSError, ValueError):
        cur = {}
    if sym not in cur:
        try:
            sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'osa_yahoo'))
            import yahoo_child
            cs = yahoo_child.news_options(sym.replace('.', '-'), day, near_days).get('contracts') or []
        except Exception:      # noqa: BLE001 - best effort (Yahoo refuses, no yfinance)
            return {}
        cur[sym] = {'call_oi': int(sum(c['oi'] for c in cs if c['type'] == 'C')), 'put_oi': int(sum(c['oi'] for c in cs if c['type'] == 'P'))}
        tmp = today_p.with_suffix('.json.tmp')
        tmp.write_text(json.dumps(cur, indent=1) + '\n')
        tmp.replace(today_p)
    prev = None
    for f in sorted(oi_dir.glob('20??-??-??.json'), reverse=True):
        if f.stem < day:
            try:
                prev = json.loads(f.read_text()).get(sym)
            except (OSError, ValueError):
                prev = None
            if prev:
                prev['day'] = f.stem
                break
    out = dict(cur[sym])
    if not prev:
        out['change'] = 'first read'
        return out
    def word(now, before):
        if not before:
            return 'opened' if now else 'flat'
        x = now / before - 1
        return 'opened' if x >= 0.05 else ('closed' if x <= -0.05 else 'flat')
    out.update({'since': prev['day'], 'call_oi_change_pct': round((out['call_oi'] / prev['call_oi'] - 1) * 100, 1) if prev.get('call_oi') else None,
                'put_oi_change_pct': round((out['put_oi'] / prev['put_oi'] - 1) * 100, 1) if prev.get('put_oi') else None,
                'calls': word(out['call_oi'], prev.get('call_oi')), 'puts': word(out['put_oi'], prev.get('put_oi'))})
    out['change'] = f"calls {out['calls']}, puts {out['puts']}"
    return out


def trades(root: Path, day: str, d: Path) -> int:
    """Each entry the core placed today, with the newest options read of the ticker from before it."""
    reads = []
    try:
        for line in open(d / f'{day}.jsonl'):
            try:
                reads.append(json.loads(line))
            except ValueError:
                pass
    except OSError:
        return 0
    rows = []
    for mode in ('virtual', 'paper'):
        try:
            led = open(root / 'trading' / 'webull' / mode / f'{day}.jsonl')
        except OSError:
            continue
        for line in led:
            try:
                r = json.loads(line)
            except ValueError:
                continue
            it = r.get('intent') or {}
            if r.get('event') != 'placed' or it.get('purpose') != 'entry':
                continue
            t, when = str(it.get('ticker') or ''), str(r.get('time') or '')
            best = None
            for x in reads:
                if x.get('ticker') == t and str(x.get('time') or '') <= when:
                    best = x
            rows.append({'time': when, 'ticker': t, 'mode': mode, 'options': best})
    (d / f'trades_{day}.jsonl').write_text(''.join(json.dumps(x) + '\n' for x in rows))
    return len(rows)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog='options_flow')
    ap.add_argument('--root', required=True)
    ap.add_argument('--main', default='')
    ap.add_argument('--day', default=datetime.date.today().isoformat())
    ap.add_argument('--max', type=int, default=25)
    ap.add_argument('--tickers-file', default='', help="a JSON list of tickers (an AI core's inputs/candidates.json) instead of the lists")
    ap.add_argument('--ooa-feed', default='', help="OOA's shared options feed (default $OSA_OOA_FEED or ~/ooa_data/feed/options; off: Alpaca only)")
    a = ap.parse_args(argv)
    root = Path(a.root)
    main_root = Path(a.main) if a.main else root
    if not (root / 'etc' / 'options_flow.on').exists():
        print(json.dumps({'options_flow': 'off (no etc/options_flow.on)'}))
        return 0
    key, secret = os.environ.get('APCA_API_KEY_ID', ''), os.environ.get('APCA_API_SECRET_KEY', '')
    if not key or not secret:
        print(json.dumps({'options_flow': 'no Alpaca keys'}))
        return 2
    d = root / 'var' / 'osa_options'
    d.mkdir(parents=True, exist_ok=True)
    try:
        latest = json.loads((d / 'latest.json').read_text())
    except (OSError, ValueError):
        latest = {}
    now = datetime.datetime.now().isoformat(timespec='seconds')
    done, failed, tags, records, sources = [], {}, {}, [], {}
    alpaca_calls, requested = 0, False
    with open(d / f'{a.day}.jsonl', 'a') as log:
        picks = tickers(root, a.day, a.max)
        if a.tickers_file:
            try:
                picks = [str(x).strip().upper() for x in json.loads(Path(a.tickers_file).read_text())][:a.max]
                picks = [t for t in picks if TICKER.match(t)]
            except (OSError, ValueError):
                pass
        feed = ooa_feed_dir(a.ooa_feed)
        requested = ooa_request(feed, root.name, picks)
        wall = datetime.datetime.now().timestamp()
        for t in picks:
            contracts, source = ooa_contracts(feed, t, a.day, wall), 'ooa'
            try:
                if contracts is None:
                    contracts, source = snapshots(t, a.day, key, secret), 'alpaca'
                    alpaca_calls += 1
                rec = read(contracts, price_of(root, main_root, t, a.day), a.day, latest.get(t) or {})
            except (urllib.error.URLError, OSError, ValueError) as e:
                failed[t] = type(e).__name__ + (f' {e.code}' if isinstance(e, urllib.error.HTTPError) else '')
                continue
            rec = {'time': now, 'day': a.day, 'ticker': t, 'source': source, **rec}
            act = ooa_activity(feed, t, a.day, wall)
            if act:
                rec['ooa_activity'] = act
            sources[t] = source
            oi = oi_change(main_root, t, a.day)
            if oi:
                rec['oi'] = oi
            latest[t] = rec
            log.write(json.dumps(rec) + '\n')
            records.append(rec)
            done.append(t)
            tags[t] = rec['tag']
    tmp = d / 'latest.json.tmp'
    tmp.write_text(json.dumps(latest, indent=1) + '\n')
    tmp.replace(d / 'latest.json')
    n = trades(root, a.day, d)
    # next to the cone's files (production's proc/osa_forecast/<day>/options.jsonl): the SIP spike cone reports the
    # newest read of each pick, and the cone's next fit can learn from it
    try:
        rec_p = main_root / 'proc' / 'osa_forecast' / a.day / 'options.jsonl'
        rec_p.parent.mkdir(parents=True, exist_ok=True)
        with open(rec_p, 'a') as f:
            for r in records:
                f.write(json.dumps({'core': root.name if root != main_root else 'main', **r}) + '\n')
    except OSError:
        pass
    print(json.dumps({'options_flow': len(done), 'tags': tags, 'failed': failed, 'trades_tagged': n, 'sources': sources,
                      'alpaca_reads': alpaca_calls, 'ooa_requested': requested}))
    return 0


if __name__ == '__main__':
    sys.exit(main())
