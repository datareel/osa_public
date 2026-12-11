# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
options_flow.py - the option-chain read for a core's picks (the owner 11/25: "are we factoring in high call and put
volumes?", "Anything we can add for the options chains will be useful"). Tags and logs only: it never gates a buy.

DEV twin (osa_public) of osa_prod python/osa_options/options_flow.py (osa_prod 9f92b3f .. f617461, merge 6c63a70):
the same read, tags, files and result line, with DEV's roots and DEV's data rule.

  python3 options_flow.py --root CORE_ROOT [--main MAIN_DATA_ROOT] [--data DEV_ROOT] [--day YYYY-MM-DD] [--max 25]
                          [--tickers-file FILE] [--ooa-feed DIR|off] [--alpaca] [--oi]

Roots:
  --root   the core's own root (production's data, READ ONLY): its day trade lists and its trader's ledgers
  --main   production's main data root (READ ONLY): the list prices; default --root
  --data   DEV's root of the core, where everything is written and the switch is: default $OSA_DEV_DATA/cores/<name>
           ($OSA_DEV_DATA for the main root; python/osa_devdb.py dev_core_root). A --data outside $OSA_DEV_DATA is
           refused.

On when DEV_ROOT/etc/options_flow.on exists (else it does nothing). The tickers: --tickers-file (an AI core's
inputs/candidates.json), else DEV's today list (DEV_ROOT/etc/today_list.txt), the core's own today list
(CORE_ROOT/etc/today_list.txt) and today's rows of the core's day trade lists (screeners/sip/reports/sip_daytrade_top10*
.csv). For each, today's contract volume of the contracts expiring within 30 days gives:
  call_volume, put_volume, call_put_ratio, put_share
  ntm_calls / ntm_puts       near the money (strike within 10%), expiring within 14 days
  top_call / top_put         the busiest strike and expiry of each side
  near_expiry                this week's expiries: call / put volume, ratio, tag and the busiest strike vs the price
  call_jump / put_jump       the change since this core's last read of the ticker today
  tag                        heavy_calls | heavy_puts | balanced | thin (under MIN_VOLUME contracts in all)
  ooa_activity               OOA's unusual options activity of the ticker (flags, top unusual contracts) when fresh
Writes DEV_ROOT/var/osa_options/latest.json (ticker -> the newest read), appends each read to
DEV_ROOT/var/osa_options/<day>.jsonl, writes DEV_ROOT/var/osa_options/trades_<day>.jsonl (each entry the core's trader
placed today, from the core's ledgers, with the newest read of that ticker from before it) and appends the reads to
$OSA_DEV_DATA/proc/osa_forecast/<day>/options.jsonl (production: next to the cone's files). Prints a one-line JSON result.

Data (12/03/2026, the owner: "OOA is going to supply OSA unusual options activity"; keep data calls to a minimum, no
duplication). OOA is the one live OPRA poller. DEV reads OOA's shared feed only: a pick whose OOA file
(<feed>/<day>/<SYM>.json) is fresh (OOA_FRESH_SEC), covers every strike and 30 days is read from it (source "ooa").
The feed: --ooa-feed DIR, else $OSA_OOA_FEED, else ~/ooa_data/feed/options; "off": no feed.
  * The request file: production writes its picks to OOA's request folder (<feed>/requests/osa_agents_<core>.txt) so
    OOA polls them. DEV never writes into OOA's folders: it writes the same file to
    $OSA_DEV_DATA/ooa_requests/osa_agents_<core>.txt, a record of what DEV would ask (OOA never reads it).
  * Alpaca: none by default. A pick with no fresh OOA file is listed in the result's "no_ooa" and skipped. --alpaca
    (or OSA_DEV_OPTIONS_ALPACA=1) opts in to production's Alpaca fallback (source "alpaca") with DEV's own keys:
    APCA_API_KEY_ID / APCA_API_SECRET_KEY in the environment, which automate/osa_core_agent.sh loads only then, from
    DEV's automate/osa_keys.sh news (the core's own key plan), never production's key files or config.
  * Open interest (production: Yahoo, once a day): only with --oi (or OSA_DEV_OPTIONS_OI=1), from DEV's own
    osa_news.options.yahoo_contracts; kept in $OSA_DEV_DATA/var/osa_options/oi/<day>.json.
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

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import osa_devdb  # noqa: E402  (python/osa_devdb.py: DEV's data root)

LISTS = ('sip_daytrade_top10.csv', 'sip_daytrade_top10_pre.csv', 'sip_daytrade_top10_regular.csv',
         'sip_daytrade_top10_post.csv')
OCC = re.compile(r'^([A-Z.]{1,6})(\d\d)(\d\d)(\d\d)([CP])(\d{8})$')
TICKER = re.compile(r'^[A-Z][A-Z.\-]{0,9}$')
MIN_VOLUME = 500            # contracts today, calls + puts: under it the read is "thin"
HEAVY_RATIO = 3.0           # calls / puts at or over it: heavy_calls; puts / calls at or over it: heavy_puts
NEAR_EXPIRY_DAYS = 7        # this week's (and next Monday's) expiries
OOA_FRESH_SEC = 600         # an OOA file older than this is stale (OOA polls a requested name every 240 s)
OOA_TOP_UNUSUAL = 5         # unusual contracts passed on per pick


def _on(env_name: str) -> bool:
    return os.environ.get(env_name, '').strip().lower() in ('1', 'yes', 'true', 'on')


def tickers(roots, day: str, limit: int) -> list:
    """The today lists of `roots` (DEV's first), then today's rows of the core's day trade lists (roots[-1])."""
    out = []
    for root in roots:
        try:
            for line in (root / 'etc' / 'today_list.txt').read_text().splitlines():
                t = line.split('#', 1)[0].strip().upper()
                if t and t not in out:
                    out.append(t)
        except OSError:
            pass
    for name in LISTS:
        try:
            with open(roots[-1] / 'screeners' / 'sip' / 'reports' / name) as f:
                for r in csv.DictReader(f):
                    t = (r.get('Ticker') or '').strip().upper()
                    if t and str(r.get('Session_Day', ''))[:10] == day and t not in out:
                        out.append(t)
        except OSError:
            pass
    return [t for t in out if TICKER.match(t)][:limit]


def snapshots(sym: str, day: str, key: str, secret: str, days: int = 30) -> list:
    """[(type C|P, expiry date, strike, volume today)] for the contracts expiring within `days` days (Alpaca OPRA;
    DEV calls it only with --alpaca)."""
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
        out += _contracts(doc)
        token = doc.get('next_page_token') or ''
        if not token:
            break
    return out


def _contracts(doc: dict) -> list:
    out = []
    for occ, snap in (doc.get('snapshots') or {}).items():
        m = OCC.match(occ)
        if not m:
            continue
        bar = (snap or {}).get('dailyBar') or {}
        exp = datetime.date(2000 + int(m.group(2)), int(m.group(3)), int(m.group(4)))
        out.append((m.group(5), exp, int(m.group(6)) / 1000.0, float(bar.get('v') or 0)))
    return out


def ooa_feed_dir(arg: str):
    v = arg or os.environ.get('OSA_OOA_FEED', '') or str(Path.home() / 'ooa_data' / 'feed' / 'options')
    return None if v == 'off' else Path(v)


def ooa_request(feed: Path, core: str, picks: list) -> bool:
    """DEV's record of production's OOA request (the picks, one per line, atomic) in
    $OSA_DEV_DATA/ooa_requests/osa_agents_<core>.txt; only when OOA's feed folder exists, as production. Never in
    OOA's folder: OOA does not read it."""
    if not feed or not feed.is_dir() or not picks:
        return False
    try:
        rq = osa_devdb.check_dev_write(osa_devdb.dev_root() / 'ooa_requests')
        rq.mkdir(parents=True, exist_ok=True)
        name = 'osa_agents_' + re.sub(r'[^A-Za-z0-9_]', '_', core) + '.txt'
        tmp = rq / ('.' + name + '.tmp')
        tmp.write_text('# OSA AI core ' + core + ': its picks, for OOA unusual options activity (options_flow.py)\n'
                       + '# DEV record only (osa_public): OOA never reads this folder\n'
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
    return _contracts(doc)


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


def _tag(cv: float, pv: float) -> str:
    if cv + pv < MIN_VOLUME:
        return 'thin'
    if pv == 0 or cv / pv >= HEAVY_RATIO:
        return 'heavy_calls'
    if cv == 0 or pv / cv >= HEAVY_RATIO:
        return 'heavy_puts'
    return 'balanced'


def read(contracts: list, price, day: str, prev: dict) -> dict:
    today = datetime.date.fromisoformat(day)
    cv = sum(v for t, _, _, v in contracts if t == 'C')
    pv = sum(v for t, _, _, v in contracts if t == 'P')

    def near(t):
        return sum(v for ty, e, k, v in contracts if ty == t and (e - today).days <= 14 and price and abs(k / price - 1) <= 0.10)

    def top(t):
        best = max((c for c in contracts if c[0] == t), key=lambda c: c[3], default=None)
        return None if not best or not best[3] else {'strike': best[2], 'expiry': best[1].isoformat(), 'volume': int(best[3])}
    total = cv + pv
    out = {'call_volume': int(cv), 'put_volume': int(pv), 'call_put_ratio': round(cv / pv, 2) if pv else None,
           'put_share': round(pv / total, 3) if total else None, 'ntm_calls': int(near('C')), 'ntm_puts': int(near('P')),
           'top_call': top('C'), 'top_put': top('P'), 'contracts': len(contracts), 'price': price, 'tag': _tag(cv, pv)}
    # near expiry (the owner 11/25: call / put volume and short interest "give us a better idea of direction especially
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
        out['near_expiry'] = {'days': NEAR_EXPIRY_DAYS, 'expiry': min(x[1] for x in ne).isoformat(), 'call_volume': int(ncv),
                              'put_volume': int(npv), 'call_put_ratio': round(ncv / npv, 2) if npv else None,
                              'busiest_strike': ks, 'busiest_volume': int(kv),
                              'strike_vs_price_pct': round((ks / price - 1) * 100, 1) if ks and price else None,
                              'tag': _tag(ncv, npv)}
    if prev and prev.get('day') == day:
        out['call_jump'] = out['call_volume'] - int(prev.get('call_volume') or 0)
        out['put_jump'] = out['put_volume'] - int(prev.get('put_volume') or 0)
    return out


def yahoo_oi(sym: str, day: str, near_days: int = 30) -> dict:
    """{'call_oi', 'put_oi'} of the nearest expiries from DEV's own Yahoo reader (osa_news.options); network."""
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'osa_news'))
    from osa_news import options as news_options
    cs = news_options.yahoo_contracts(sym.replace('.', '-'), datetime.date.fromisoformat(day), near_days)
    return {'call_oi': int(sum(c['oi'] or 0 for c in cs if c['type'] == 'C')),
            'put_oi': int(sum(c['oi'] or 0 for c in cs if c['type'] == 'P'))}


def oi_change(oi_root: Path, sym: str, day: str, reader=None) -> dict:
    """Opened or closed (the owner 11/25: was the stock bought or the contract only sold): the open interest of the
    nearest expiries against the last earlier day's, kept in <oi_root>/var/osa_options/oi/<day>.json (DEV: oi_root
    is $OSA_DEV_DATA). Calls / puts opened (OI up 5%+), closed (down 5%+) or flat; 'first read' the first day. {} on a
    failure."""
    oi_dir = osa_devdb.check_dev_write(oi_root / 'var' / 'osa_options' / 'oi')
    oi_dir.mkdir(parents=True, exist_ok=True)
    today_p = oi_dir / f'{day}.json'
    try:
        cur = json.loads(today_p.read_text())
    except (OSError, ValueError):
        cur = {}
    if sym not in cur:
        try:
            cur[sym] = (reader or yahoo_oi)(sym, day)
        except Exception:      # noqa: BLE001 - best effort (Yahoo refuses, no yfinance)
            return {}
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
    """Each entry the core placed today (the core's ledgers, read only), with the newest options read of the ticker
    from before it; written to d (DEV's var/osa_options)."""
    reads = []
    try:
        with open(d / f'{day}.jsonl') as f:
            for line in f:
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
        with led:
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
    ap.add_argument('--root', required=True, help="the core's own root (read only)")
    ap.add_argument('--main', default='', help="production's main data root (read only; default --root)")
    ap.add_argument('--data', default='', help="DEV's root of the core (default $OSA_DEV_DATA/cores/<name>)")
    ap.add_argument('--day', default=datetime.date.today().isoformat())
    ap.add_argument('--max', type=int, default=25)
    ap.add_argument('--tickers-file', default='', help="a JSON list of tickers (an AI core's inputs/candidates.json) instead of the lists")
    ap.add_argument('--ooa-feed', default='', help="OOA's shared options feed (default $OSA_OOA_FEED or ~/ooa_data/feed/options; off: none)")
    ap.add_argument('--alpaca', action='store_true', help='opt in to the Alpaca fallback (DEV default: OOA only; env OSA_DEV_OPTIONS_ALPACA=1)')
    ap.add_argument('--oi', action='store_true', help="opt in to Yahoo's open interest (env OSA_DEV_OPTIONS_OI=1)")
    a = ap.parse_args(argv)
    root = Path(a.root)
    main_root = Path(a.main) if a.main else root
    data = Path(a.data) if a.data else osa_devdb.dev_core_root(root, main_root)
    try:
        osa_devdb.check_dev_write(data)
    except osa_devdb.DevWriteRefused as e:
        print(json.dumps({'options_flow': f'refused: {e}'}))
        return 64
    if not (data / 'etc' / 'options_flow.on').exists():
        print(json.dumps({'options_flow': f'off (no {data}/etc/options_flow.on)'}))
        return 0
    use_alpaca = a.alpaca or _on('OSA_DEV_OPTIONS_ALPACA')
    use_oi = a.oi or _on('OSA_DEV_OPTIONS_OI')
    key, secret = os.environ.get('APCA_API_KEY_ID', ''), os.environ.get('APCA_API_SECRET_KEY', '')
    alpaca = 'off'
    if use_alpaca:
        alpaca = 'on' if key and secret else 'no keys'
    d = data / 'var' / 'osa_options'
    d.mkdir(parents=True, exist_ok=True)
    try:
        latest = json.loads((d / 'latest.json').read_text())
    except (OSError, ValueError):
        latest = {}
    now = datetime.datetime.now().isoformat(timespec='seconds')
    done, failed, tags, records, sources, no_ooa = [], {}, {}, [], {}, []
    alpaca_calls = 0
    with open(d / f'{a.day}.jsonl', 'a') as log:
        picks = tickers((data, root), a.day, a.max)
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
                    if alpaca != 'on':           # DEV: no Alpaca call unless opted in (with DEV's own keys)
                        no_ooa.append(t)
                        continue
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
            if use_oi:
                oi = oi_change(osa_devdb.dev_root(), t, a.day)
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
    # production writes these next to the cone's files (proc/osa_forecast/<day>/options.jsonl of its main root); DEV
    # keeps its own copy under $OSA_DEV_DATA
    try:
        rec_p = osa_devdb.check_dev_write(osa_devdb.dev_root() / 'proc' / 'osa_forecast' / a.day / 'options.jsonl')
        rec_p.parent.mkdir(parents=True, exist_ok=True)
        with open(rec_p, 'a') as f:
            for r in records:
                f.write(json.dumps({'core': root.name if root != main_root else 'main', **r}) + '\n')
    except OSError:
        pass
    print(json.dumps({'options_flow': len(done), 'tags': tags, 'failed': failed, 'trades_tagged': n, 'sources': sources,
                      'alpaca_reads': alpaca_calls, 'ooa_requested': requested, 'no_ooa': no_ooa, 'alpaca': alpaca}))
    return 0


if __name__ == '__main__':
    sys.exit(main())
