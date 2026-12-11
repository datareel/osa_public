# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The SIP premium list (design rule 2026-11-05: "if the runners are not making the chart look at premium stocks", "4 and 5
dollar swings", "price tiers all sessions"): liquid large / mid caps whose normal day swings several dollars.

  nightly     python -m osa_sip.premium_policy refresh: the seed list (sip.premium_seed) and every stock of the newest
              SIP run's universe (the archived input snapshot's Finviz screen) that passes the Finviz numbers, checked
              again on their own daily bars: last close >= sip.premium_min_price, the sip.premium_atr_days (14) day
              average true range in dollars >= sip.premium_min_atr_usd, the sip.premium_volume_days (20) day average
              dollar volume (close x volume) >= sip.premium_min_dollar_volume, market cap >= sip.premium_min_market_cap
              (when known); the passing seeds first, then the others by ATR % (the swing for the price), up to
              sip.premium_max -> $OSA_DATA/var/osa_sip_run_cpp/premium_effective.json (every stock's numbers and why it
              is in or out)
  the run     reads the file at its start (pipeline.run -> settings.premium_effective, kept in the run's settings record
              and its input snapshot, so a replay and the C++ run use the same list). Listed = the file's list while
              fresh (sip.premium_max_age_hours), else the seed list, + sip.premium_allowlist - sip.premium_denylist; the
              fresh file's names + the allowlist are analyzed every run (sip.premium_add_to_run; no fresh file: the
              seeds count only when the run has them) and may hold a premium spot
              (daytrade.hold_premium_slots). A row of the run that passes the same numbers on its own analysis
              (row_passes: Close, ATR_14, Avg_Volume_20, Market_Cap; sip.premium_from_universe) is premium too.
  price tier  daytrade.tier_drop: on every list (sip.price_tier_sessions "all", or "pre" for the pre-market only) a
              stock priced over sip.price_tier_max is listed only when premium; the allowed 3x ETFs are exempt.

Why $500M a day: a $200k position (1,000 shares of a $200 stock) is then under 0.05 % of a day's dollar volume and
under 1 % of a single 5 minute bar's, so the spot fills at the quote in and out, the spread stays a cent or two, and a
VWAP reclaim on a 5 minute bar is real buying, not one print. It is 5x the 3x ETF floor (etf_min_dollar_volume $100M):
a single stock gaps on its own news, an index fund does not. 11/05: ALAB, the thinnest seed, trades about $0.7-1.0B.
The C++ twin of the run part is in cpp/osa_sip_run/sip_run_daytrade.h (PremiumRule).
"""

from __future__ import annotations

import datetime
import json
import logging
import math
import os
import sys
from pathlib import Path

log = logging.getLogger('osa_sip.premium_policy')

VAR_DIR = 'var/osa_sip_run_cpp'
FILE_NAME = 'premium_effective.json'
SEED = ['PLTR', 'ALAB', 'NVDA', 'AMD', 'AVGO', 'TSLA', 'META', 'MU', 'SMCI', 'ARM', 'COIN', 'MSTR']
SIP_PREMIUM_KEYS = ('premium_seed', 'premium_allowlist', 'premium_denylist', 'premium_max', 'premium_min_price',
                    'premium_min_atr_usd', 'premium_min_dollar_volume', 'premium_min_market_cap', 'premium_atr_days',
                    'premium_volume_days', 'premium_max_age_hours')


def effective_path(data_root) -> Path:
    return Path(data_root) / VAR_DIR / FILE_NAME


def _f(v):
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(x) or math.isinf(x) else x


def params(p: dict | None) -> dict:
    """The premium keys of a sip block, defaults for the ones it leaves out (a replay's recorded block is older)."""
    from . import model_params
    p = p or {}
    return {k: p.get(k, v) for k, v in model_params.SIP_DEFAULTS.items() if k.startswith(('premium_', 'price_tier_'))}


# ------------------------------------------------------------------ the nightly numbers
def metrics(bars: list[dict], atr_days: int, volume_days: int) -> dict:
    """One stock's numbers from its daily bars (oldest first, {o h l c v d}): the last `atr_days` true ranges' mean in
    dollars and in % of the last close, the last `volume_days` sessions' mean dollar volume (close x volume)."""
    bars = [b for b in bars if all(_f(b.get(k)) is not None for k in ('o', 'h', 'l', 'c', 'v'))]
    out = {'sessions': 0, 'last_close': None, 'last_day': '', 'atr_usd': None, 'atr_pct': None, 'dollar_volume': None}
    if len(bars) < 2:
        return out
    tr = [max(float(b['h']), float(p['c'])) - min(float(b['l']), float(p['c'])) for p, b in zip(bars, bars[1:])]
    out['sessions'] = len(tr)
    out['last_close'], out['last_day'] = float(bars[-1]['c']), str(bars[-1].get('d', ''))
    recent = tr[-atr_days:]
    out['atr_usd'] = sum(recent) / len(recent)
    if out['last_close'] > 0:
        out['atr_pct'] = out['atr_usd'] / out['last_close'] * 100
    vb = bars[-volume_days:]
    out['dollar_volume'] = sum(float(b['c']) * float(b['v']) for b in vb) / len(vb)
    return out


def misses(m: dict, p: dict, market_cap=None) -> list[str]:
    """Why a stock's numbers (metrics) are not premium ([] = premium)."""
    why = []
    if m['sessions'] < p['premium_atr_days']:
        return [f"{m['sessions']} sessions of bars (needs {p['premium_atr_days']})"]
    for key, floor, label in (('last_close', p['premium_min_price'], 'price'),
                              ('atr_usd', p['premium_min_atr_usd'], 'ATR $'),
                              ('dollar_volume', p['premium_min_dollar_volume'], 'dollar volume')):
        if m[key] is None or m[key] < floor:
            why.append(f"{label} {m[key] if m[key] is None else round(m[key], 2)} under {floor:g}")
    cap = _f(market_cap)
    if cap is not None and cap < p['premium_min_market_cap']:
        why.append(f"market cap {cap / 1e9:.1f}B under {p['premium_min_market_cap'] / 1e9:g}B")
    return why


def ticker_cell(v) -> str:
    """A universe frame's Ticker cell as text: a missing cell (None, or the NaN pandas gives a None in to_dict) is ''
    (not 'NAN'), as the C++ reads the run's universe.csv."""
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return ''
    return str(v or '').strip().upper()


def universe_candidates(universe, p: dict) -> dict:
    """{TICKER: market cap} of a run's universe frame (Finviz: Price, ATR (14 day, $), Avg_Volume, Market_Cap) that
    passes the premium numbers on the screen's own values (the bars decide)."""
    out = {}
    if universe is None or getattr(universe, 'empty', True):
        return out
    for r in universe.to_dict('records'):
        t = ticker_cell(r.get('Ticker'))
        price, atr, vol, cap = (_f(r.get(k)) for k in ('Price', 'ATR', 'Avg_Volume', 'Market_Cap'))
        if not t or None in (price, atr, vol):
            continue
        if price >= p['premium_min_price'] and atr >= p['premium_min_atr_usd'] \
                and vol * price >= p['premium_min_dollar_volume'] and (cap is None or cap >= p['premium_min_market_cap']):
            out[t] = cap
    return out


def rank(numbers: dict, p: dict, caps: dict | None = None, seeds: list | None = None) -> dict:
    """{'selected': [...], 'stocks': {T: {...numbers, 'in', 'why', 'seed', 'rank'}}}: the passing seeds first, then
    the others by ATR %, up to premium_max."""
    caps = caps or {}
    seeds = list(p['premium_seed'] if seeds is None else seeds)
    rows, passing = {}, []
    for t, m in numbers.items():
        m = dict(m)
        why = misses(m, p, caps.get(t))
        m.update({'seed': t in seeds, 'market_cap': caps.get(t), 'in': False, 'rank': None, 'why': '; '.join(why)})
        rows[t] = m
        if not why:
            passing.append(t)
    passing.sort(key=lambda t: (not rows[t]['seed'], -(rows[t]['atr_pct'] or 0), t))
    selected = []
    for i, t in enumerate(passing, 1):
        rows[t]['rank'] = i
        if len(selected) >= int(p['premium_max']):
            rows[t]['why'] = f"rank {i}: no room under premium_max {int(p['premium_max'])}"
            continue
        selected.append(t)
        rows[t]['in'] = True
        rows[t]['why'] = (f"{'seed, ' if rows[t]['seed'] else ''}ATR ${rows[t]['atr_usd']:.2f} "
                          f"({rows[t]['atr_pct']:.1f}%), close {rows[t]['last_close']:.2f}, "
                          f"${rows[t]['dollar_volume'] / 1e6:,.0f}M a day")
    return {'selected': selected, 'stocks': rows}


def build_file(bars: dict, p: dict, now: datetime.datetime, candidates: dict, source: str = '') -> dict:
    """candidates: {TICKER: market cap or None} (the seeds and the universe's passing stocks)."""
    numbers = {t: metrics(bars.get(t) or [], int(p['premium_atr_days']), int(p['premium_volume_days']))
               for t in candidates}
    ranked = rank(numbers, p, candidates)
    return {'version': 1, 'generated': now.isoformat(timespec='seconds'), 'generated_epoch': now.timestamp(),
            'source': source, 'params': {k: p[k] for k in SIP_PREMIUM_KEYS if k in p},
            'selected': ranked['selected'], 'stocks': ranked['stocks']}


def write_file(doc: dict, data_root) -> Path:
    path = effective_path(data_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix('.json.tmp')
    tmp.write_text(json.dumps(doc, indent=1, sort_keys=True) + '\n', encoding='utf-8')
    os.replace(tmp, path)
    return path


# ------------------------------------------------------------------ the run
def read_record(data_root, now: datetime.datetime) -> dict:
    """What a run keeps of the file (settings.premium_effective): {'file', 'generated', 'age_hours', 'selected',
    'error'} (etf_policy.read_record's shape)."""
    from . import etf_policy
    path = effective_path(data_root)
    rec = {'file': str(path), 'generated': '', 'age_hours': None, 'selected': [], 'error': ''}
    try:
        doc = json.loads(path.read_text(encoding='utf-8'))
    except FileNotFoundError:
        rec['error'] = 'missing'
        return rec
    except (OSError, ValueError) as error:
        rec['error'] = f'unreadable: {error}'
        return rec
    sel = doc.get('selected') if isinstance(doc, dict) else None
    ep = _f(doc.get('generated_epoch')) if isinstance(doc, dict) else None
    if not isinstance(sel, list) or ep is None:
        rec['error'] = 'bad file'
        return rec
    rec['selected'] = [str(t).strip().upper() for t in sel if isinstance(t, str) and t.strip()]
    rec['generated'] = str(doc.get('generated', ''))
    now_epoch = now.timestamp() if now.tzinfo else etf_policy._local_epoch(now)
    rec['age_hours'] = round((now_epoch - ep) / 3600.0, 3)
    return rec


def fresh(p: dict, rec: dict | None) -> bool:
    return bool(rec) and not rec.get('error') and rec.get('age_hours') is not None \
        and float(rec['age_hours']) <= float(p['premium_max_age_hours'])


def listed(p: dict, rec: dict | None) -> list[str]:
    """The premium list of a run: the file's list while fresh, else the seed list; plus the allowlist, minus the
    denylist (in that order, without repeats)."""
    p = params(p)
    out = []
    for t in (list(rec.get('selected') or []) if fresh(p, rec) else list(p['premium_seed'])) + list(p['premium_allowlist']):
        if t not in out and t not in p['premium_denylist']:
            out.append(t)
    return out


def row_passes(row: dict, p: dict) -> bool:
    """A run's row that passes the premium numbers on its own analysis (the daily bars): Close, ATR_14 ($),
    Avg_Volume_20 x Close and Market_Cap (sip.premium_from_universe)."""
    p = params(p)
    if not p['premium_from_universe'] or str(row.get('Ticker') or '') in p['premium_denylist']:
        return False
    close, atr, vol, cap = (_f(row.get(k)) for k in ('Close', 'ATR_14', 'Avg_Volume_20', 'Market_Cap'))
    if close is None or atr is None or vol is None or cap is None:
        return False
    return close >= p['premium_min_price'] and atr >= p['premium_min_atr_usd'] \
        and vol * close >= p['premium_min_dollar_volume'] and cap >= p['premium_min_market_cap']


def ensure_record(settings, paths_root, now) -> None:
    """pipeline.run: settings.premium_effective (once per real run)."""
    if getattr(settings, 'premium_effective', None) is None:
        settings.premium_effective = read_record(paths_root, now)


def run_listed(settings) -> list[str]:
    from . import model_params
    return listed(model_params.sip_of(settings), getattr(settings, 'premium_effective', None))


def run_added(settings) -> list[str]:
    """The names a run adds to its tickers (sip.premium_add_to_run): the file's list while fresh + the allowlist -
    the denylist. Without a fresh file the seeds still count as premium but are not added (no 12 extra symbols on a
    node or test without the nightly job)."""
    from . import model_params
    p = params(model_params.sip_of(settings))
    rec = getattr(settings, 'premium_effective', None)
    out = []
    for t in (list(rec.get('selected') or []) if fresh(p, rec) else []) + list(p['premium_allowlist']):
        if t not in out and t not in p['premium_denylist']:
            out.append(t)
    return out


# ------------------------------------------------------------------ the nightly job
def latest_universe(data_root):
    """The newest archived SIP run's universe frame (its input snapshot), or None."""
    from . import snapshot
    from .config import Paths
    for folder in reversed(snapshot.ready(Paths(Path(data_root)))):
        try:
            snap = snapshot.load(folder)
        except Exception as error:                      # noqa: BLE001 - an older one will do
            log.warning("snapshot %s unreadable: %s", folder.name, error)
            continue
        return snap.get('universe'), folder.name
    return None, ''


def candidates_for(p: dict, universe=None, caps: dict | None = None) -> dict:
    """{TICKER: market cap or None}: the seeds and the allowlist, then the universe's passing stocks."""
    from . import model_params
    found = universe_candidates(universe, p)
    caps = caps or {}
    out = {}
    for t in list(p['premium_seed']) + list(p['premium_allowlist']) + list(found):
        if t in out or t in p['premium_denylist'] or t in model_params.SIP_DEFAULTS['etf_pool_3x']:
            continue
        out[t] = found.get(t, caps.get(t))
    return out


def refresh(data_root, now: datetime.datetime | None = None, bars_file: Path | None = None, fetch: bool = True,
            p: dict | None = None, out_root=None) -> dict:
    from . import etf_policy, model_params
    now = now or datetime.datetime.now().astimezone()
    p = params(p or model_params.read()['params']['sip'])
    universe, snap_name = latest_universe(data_root)
    caps = {}
    try:
        info = etf_policy.profile_table(data_root)
        if info is not None:
            import csv
            with info.open(newline='', encoding='utf-8') as fh:
                caps = {r['Ticker'].strip().upper(): _f(r.get('Market Cap')) for r in csv.DictReader(fh) if r.get('Ticker')}
    except Exception as error:                          # noqa: BLE001 - the caps are a check, not a need
        log.warning("profile table unreadable: %s", error)
    cands = candidates_for(p, universe, caps)
    if bars_file:
        bars = etf_policy.bars_from_lines(Path(bars_file).read_text(encoding='utf-8').splitlines())
        source = f'file {Path(bars_file).name}'
    elif fetch:
        bars, source = _fetch(list(cands), int(max(p['premium_atr_days'], p['premium_volume_days'])) + 10), 'alpaca bars'
    else:
        raise RuntimeError('no bars: give --bars FILE or allow the fetch')
    doc = build_file(bars, p, now, cands, f"{source}; universe {snap_name or 'none'}")
    path = write_file(doc, out_root or data_root)
    log.info("premium list: %s -> %s", ', '.join(doc['selected']) or 'none', path)
    return doc


def _fetch(symbols: list[str], sessions: int) -> dict:
    """One Alpaca daily bars request (alpaca_bars.py, Python; keys from the environment only, osa_keys.sh)."""
    from . import alpaca_bars, etf_policy
    period = f"{max(1, (sessions * 7) // 5 // 30 + 1)}mo"
    return etf_policy.bars_from_lines(alpaca_bars.daily_lines(symbols, period))


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog='python -m osa_sip.premium_policy',
                                 description='The SIP premium list: refresh (nightly) or show')
    ap.add_argument('command', choices=['refresh', 'show'])
    ap.add_argument('--data', type=Path, default=Path(os.environ.get('OSA_DATA') or '~/osa_data').expanduser(),
                    help='the OSA data folder (the newest SIP input snapshot and the profile table are read there)')
    ap.add_argument('--out', type=Path, help='write the file under this root instead of --data')
    ap.add_argument('--bars', type=Path, help='daily bars as feed lines instead of a fetch')
    ap.add_argument('--no-fetch', action='store_true')
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
    if a.command == 'show':
        try:
            print(effective_path(a.out or a.data).read_text())
        except OSError as error:
            print(f'no premium list: {error}', file=sys.stderr)
            return 1
        return 0
    if a.bars is None and not a.no_fetch:
        try:
            from zoneinfo import ZoneInfo
            h = datetime.datetime.now(ZoneInfo('America/New_York'))
        except Exception:                               # noqa: BLE001
            h = datetime.datetime.now().astimezone()
        if h.weekday() < 5 and datetime.time(9, 30) <= h.time() < datetime.time(16, 0):
            print('refusing a fetch in market hours (09:30-16:00 ET)', file=sys.stderr)
            return 2
    doc = refresh(a.data, bars_file=a.bars, fetch=not a.no_fetch, out_root=a.out)
    print(' '.join(doc['selected']) or '(none)')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
