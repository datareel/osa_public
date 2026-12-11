# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The Finviz hot picks feed and the standing Finviz check (design rule 2026-11-05: "we need a finziv hot picks init"; "add a
check to get the top gainers and loser from finviz and bounce that against our lists and update out learning
databases"). docs/automation/osa_sip_picks.md.

When it runs: inside the production SIP run, right after the run published (cli.main -> after_run, still under the
run lock): so it never runs in parallel with the run's own Finviz screens, follows the SIP manager's tiered cadence
(every run 4:00-20:00) without a cron line or a lock of its own, uses the run's own Finviz token (the SIP wrapper
loads it from the secrets database: automate/osa_keys.sh finviz, environment only) and checks the lists the run just
published. Dev cores and shadow (snapshot) runs never call it. automate/osa_sip_finviz_picks.sh runs the same step
by hand against the latest production run (the token through osa_keys.sh finviz).

Finviz requests: at most 2 a run, one after the other: the session's top gainers and its top losers (one Elite export
each, every exchange in one request: pre-market and regular = the overview view sorted by change, the change being
the live session's move before 9:30); after 16:00 ONE export of the after-hours view (After-Hours Change / Close /
Volume, as universe.afterhours_gainers) gives both. Nothing is fetched when both parts are off,
or with the free data feeds ($OSA_DATA/flags/data_feeds free: the step is skipped, as PROD).

1. The feed (default OFF; on: OSA_FINVIZ_PICKS=on or the file $OSAvar/osa_sip_run_cpp/finviz_picks.on; off wins:
   OSA_FINVIZ_PICKS=off or the file finviz_picks.off): of the session's top gainers, the ones that pass the
   tradable rules - sip.finviz_picks_min_change, sip.finviz_picks_min_price, sip.finviz_picks_min_dollar_volume
   (price x the export's volume), the day trade 3x ETF rule (etf_policy), no fresh down_lot / dumped news (the run's
   hot list and rows), not held in today's trader ledgers - up to sip.finviz_picks_max (5) become hot picks
   (picks.py) with source finviz:<screen>, the reason (rank, change, volume, price), sessions = this session and
   expiry = the end of this session. A ticker that already has an active pick (a manual one always wins) or that a
   manual remove keeps out is skipped. The NEXT run analyzes them and holds pick spots for them.
2. The check (default ON; off: OSA_FINVIZ_CHECK=off or the file finviz_check.off): the top sip.finviz_check_top
   gainers AND losers against the run: each gets an outcome - listed (on the day or the session list),
   analyzed-not-listed, screened-not-analyzed (in the universe or gainers screen, not analyzed), missed (in neither)
   - with the reason, and whether it is tradable (the rules above, without the change floor):
     screeners/sip/validation/finviz_check/<day>.jsonl     every row of every run (internal: not uploaded)
     screeners/sip/validation/finviz_check/learning.jsonl  labeled samples for the validators / regressions:
                                                           gainers 'long_candidate' (tradable) / 'not_tradable',
                                                           losers 'long_avoid' now (short candidates later)
     $OSAvar/osa_sip_run_cpp/finviz_check_state.json       the last run's counts, the tradable top-10 gainers not
                                                           listed, and how many runs in a row each was not
   osa_ctl check and proc_check show it (status()): INFO with the counts, WARN when a tradable Finviz top-10
   gainer has been missing from our lists for 2 runs in a row.

    python3 -m osa_sip.finviz_picks run [--data DIR] [--feed on|off] [--check on|off]   (the latest run, by hand)
    python3 -m osa_sip.finviz_picks status [--data DIR] [--json]
    python3 -m osa_sip.finviz_picks replay [--day YYYYMMDD] [--from HHMM] [--to HHMM] [--work DIR] [--json]
        recorded production snapshots, offline: each snapshot's recorded market-wide gainers stand in for the Finviz
        table (no Finviz call), the feed writes picks into a scratch folder, the next snapshot runs with them (Python
        lists and the C++ lists, compared) and the report says which picks reached the lists.
"""

from __future__ import annotations

import argparse
import datetime
import json
import logging
import math
import os
import sys
import time
from pathlib import Path

log = logging.getLogger('osa_sip.finviz_picks')

STATE = 'finviz_check_state.json'
CHECK_DIR = Path('screeners') / 'sip' / 'validation' / 'finviz_check'
LEARNING = 'learning.jsonl'
SCREENS = {'pre': 'premarket_gainers', 'regular': 'gainers', 'post': 'afterhours_gainers'}
LOSER_SCREENS = {'pre': 'premarket_losers', 'regular': 'losers', 'post': 'afterhours_losers'}
OUTCOMES = ('listed', 'analyzed-not-listed', 'screened-not-analyzed', 'missed')
WARN_RUNS = 2
WARN_TOP = 10
TIMEOUT = 20.0
OVERVIEW_VIEW = 111
AFTERHOURS_VIEW = 152


# ------------------------------------------------------------------ switches
def var_dir(root) -> Path:
    return Path(root) / 'var' / 'osa_sip_run_cpp'


def switch(root, part: str, env=None) -> tuple[bool, str]:
    """(on, why) of 'picks' (the feed: default OFF) or 'check' (default ON)."""
    env = os.environ if env is None else env
    name = {'picks': 'OSA_FINVIZ_PICKS', 'check': 'OSA_FINVIZ_CHECK'}[part]
    v = env.get(name, '').strip().lower()
    if v in ('off', '0', 'no'):
        return False, name
    if v in ('on', '1', 'yes'):
        return True, name
    d = var_dir(root)
    if (d / f'finviz_{part}.off').exists():
        return False, f'finviz_{part}.off'
    if (d / f'finviz_{part}.on').exists():
        return True, f'finviz_{part}.on'
    return part == 'check', 'default'


# ------------------------------------------------------------------ Finviz
def _num(v):
    from .universe import parse_number
    return parse_number(v)


def _client():
    from .universe import _finvizelite_client
    return _finvizelite_client()


def export_url(view: int, filters, sort: str, token: str, columns: str = '') -> str:
    import urllib.parse
    fvz = _client()
    params = {'v': view, 'f': ','.join(f for f in filters if f), 'auth': token}
    if columns:
        params['c'] = columns
    if sort:
        params['o'] = sort
    return fvz.EXPORT_URL + '?' + urllib.parse.urlencode(params)


def _fetch_default(url: str):
    return _client()._fetch_csv(url, TIMEOUT)


def normalize(raw, phase: str, side: str):
    """A Finviz export as Ticker, Company, Industry, Country, Price, Change (fraction), Volume, ranked (Rank 1 = the
    biggest move of the side). After the close the after-hours columns are the session's."""
    import pandas as pd
    if raw is None or getattr(raw, 'empty', True) or 'Ticker' not in raw.columns:
        return pd.DataFrame(columns=['Rank', 'Ticker', 'Company', 'Industry', 'Country', 'Price', 'Change', 'Volume'])
    df = pd.DataFrame({'Ticker': raw['Ticker'].astype(str).str.strip().str.upper()})
    for c in ('Company', 'Industry', 'Country'):
        df[c] = raw[c].astype(str) if c in raw.columns else ''
    if phase == 'post' and 'After-Hours Change' in raw.columns:
        df['Change'] = raw['After-Hours Change'].map(_num)
        close = raw['After-Hours Close'].map(_num) if 'After-Hours Close' in raw.columns else float('nan')
        df['Price'] = pd.Series(close).where(pd.Series(close) > 0, raw['Price'].map(_num) if 'Price' in raw.columns else 0)
        df['Volume'] = raw['After-Hours Volume'].map(_num) if 'After-Hours Volume' in raw.columns else float('nan')
    else:
        df['Change'] = raw['Change'].map(_num) if 'Change' in raw.columns else float('nan')
        df['Price'] = raw['Price'].map(_num) if 'Price' in raw.columns else float('nan')
        df['Volume'] = raw['Volume'].map(_num) if 'Volume' in raw.columns else float('nan')
    df = df[df['Ticker'].str.len() > 0].drop_duplicates('Ticker')
    df = df[df['Change'].notna()]
    df = df[df['Change'] > 0] if side == 'gainers' else df[df['Change'] < 0]
    df = df.sort_values(['Change', 'Ticker'], ascending=[side != 'gainers', True], kind='stable').reset_index(drop=True)
    df.insert(0, 'Rank', range(1, len(df) + 1))
    return df


def fetch_tables(phase: str, token: str, gainers: bool = True, losers: bool = True, fetch=None) -> dict:
    """{'gainers': frame, 'losers': frame, 'requests': n, 'errors': [...]}: one export per side (pre / regular), one
    for both after the close. fetch(url) -> raw frame (tests: a fake Finviz). The token is never logged."""
    fetch = fetch or _fetch_default
    out = {'gainers': normalize(None, phase, 'gainers'), 'losers': normalize(None, phase, 'losers'),
           'requests': 0, 'errors': []}

    def get(url):
        out['requests'] += 1
        try:
            return fetch(url)
        except Exception as error:      # noqa: BLE001 - the run is published; the next run tries again
            out['errors'].append(f"{type(error).__name__}: {str(error).replace(token, '***') if token else error}")
            return None
    if phase == 'post':
        if gainers or losers:
            raw = get(export_url(AFTERHOURS_VIEW, ['sh_avgvol_o50'], '', token, _client().COLUMN_CODES['afterhours']))
            out['gainers'], out['losers'] = normalize(raw, phase, 'gainers'), normalize(raw, phase, 'losers')
        return out
    if gainers:
        out['gainers'] = normalize(get(export_url(OVERVIEW_VIEW, ['ta_change_u'], '-change', token)), phase, 'gainers')
    if losers:
        out['losers'] = normalize(get(export_url(OVERVIEW_VIEW, ['ta_change_d'], 'change', token)), phase, 'losers')
    return out


# ------------------------------------------------------------------ the tradable rules
def held_tickers(root, day: datetime.date) -> set:
    """Tickers held in today's trader ledgers (every broker API, paper and live)."""
    from .broker.ledger import Ledger
    out = set()
    for mode in ('paper', 'live'):
        for path in sorted((Path(root) / 'trading').glob(f'*/{mode}/{day:%Y-%m-%d}.jsonl')):
            try:
                out |= set(Ledger(path).state().held())
            except Exception as error:      # noqa: BLE001
                log.warning("ledger %s not read (%s)", path, error)
    return out


def down_news(news_hot, rows: dict) -> dict:
    """{ticker: rating} of the stocks with fresh down_lot / dumped news (the run's hot list, then its rows)."""
    from .news_source import DOWN_RATINGS
    from .pipeline import hot_rating
    out = {}
    for e in news_hot or []:
        if isinstance(e, dict) and e.get('symbol') and hot_rating(e) in DOWN_RATINGS:
            out[e['symbol']] = hot_rating(e)
    for t, r in (rows or {}).items():
        for k in ('News_Hot_Rating', 'News_Rating'):
            v = r.get(k)
            if isinstance(v, str) and v in DOWN_RATINGS:
                out.setdefault(t, v)
    return out


class Rules:
    """The feed's tradable rules (sip params) with the run's ETF list, news and held positions."""

    def __init__(self, p: dict, etf_allow, etf_overrides, down: dict, held: set, gainers_min_price: float = 1.0):
        self.p, self.allow, self.overrides, self.down, self.held = p, list(etf_allow or []), etf_overrides, down, held
        mp = float(p['finviz_picks_min_price'])
        self.min_price = mp if mp >= 0 else float(gainers_min_price)     # -1: the run's gainers floor

    def why_not(self, row: dict, change_floor: bool = True) -> str:
        from . import etf_policy
        t = row['Ticker']
        price, chg, vol = row.get('Price'), row.get('Change'), row.get('Volume')
        ok = lambda v: v is not None and not (isinstance(v, float) and math.isnan(v))      # noqa: E731
        if change_floor and (not ok(chg) or chg < float(self.p['finviz_picks_min_change'])):
            return f"change {chg:+.1%} under {float(self.p['finviz_picks_min_change']):.0%}" if ok(chg) else 'no change'
        if not ok(price) or price < self.min_price:
            return f"price {price} under {self.min_price:.2f}"
        dv = price * vol if ok(vol) else None
        if dv is None or dv < float(self.p['finviz_picks_min_dollar_volume']):
            return (f"dollar volume {dv:,.0f} under {float(self.p['finviz_picks_min_dollar_volume']):,.0f}"
                    if dv is not None else 'no volume')
        why = etf_policy.exclusion(row, self.p, self.allow, self.overrides)
        if why:
            return why
        if t in self.down:
            return f"{self.down[t]} news"
        if t in self.held:
            return 'held in the account (trader ledger)'
        return ''


def rules_for(root, now, settings=None, news_hot=None, rows=None, held=None) -> Rules:
    from . import etf_class, etf_policy, model_params
    p = model_params.sip_of(settings) if settings is not None else model_params.read()['params']['sip']
    rec = getattr(settings, 'etf_effective', None) if settings is not None else None
    if rec is None:
        rec = etf_policy.read_record(root, now)
    overrides = getattr(settings, 'etf_overrides', None) if settings is not None else None
    if overrides is None:
        overrides = etf_class.load_overrides()
    return Rules(p, etf_policy.allowed(p, rec), overrides, down_news(news_hot, rows),
                 held_tickers(root, now.date()) if held is None else held,
                 getattr(settings, 'gainers_min_price', 1.0) if settings is not None else 1.0)


# ------------------------------------------------------------------ the feed
def feed(root, gainers, phase: str, rules: Rules, now: datetime.datetime) -> dict:
    """The feed's picks = the session's top sip.finviz_picks_max tradable gainers NOW: each one without an active pick
    is added (finviz:<screen>, this session, until its end); the feed's own picks of this screen that left that top
    are removed (a feed remove drops its own picks only; a manual pick is never touched). A ticker with an active
    manual pick or kept out by a manual remove is skipped and does not count.
    {'written': [...], 'removed': [...], 'kept': [...], 'skipped': {ticker: why}}."""
    from . import picks
    screen = SCREENS[phase]
    source = f"finviz:{screen}"
    active, blocked = picks.fold_state(picks.read_requests(root), now)
    mine = {p['ticker'] for p in active if p['source'] == source}
    other = {p['ticker'] for p in active if p['source'] != source}
    out = {'written': [], 'removed': [], 'kept': [], 'skipped': {}}
    n = int(rules.p['finviz_picks_max'])
    want, reqs = [], []
    for r in gainers.to_dict(orient='records') if gainers is not None else []:
        if len(want) >= n:
            break
        t = r['Ticker']
        why = rules.why_not(r)
        if not why and t in other:
            why = 'already a hot pick (' + next(p['source'] for p in active if p['ticker'] == t) + ')'
        if not why and t in blocked:
            why = 'removed by hand'
        if why:
            out['skipped'][t] = why
            continue
        want.append(t)
        if t in mine:
            out['kept'].append(t)
            continue
        reason = (f"Finviz {screen.replace('_', ' ')} #{r['Rank']}: {r['Change']:+.1%}, volume {r['Volume']:,.0f}, "
                  f"${r['Price']:.2f}")
        try:
            reqs.append(picks.make_request(t, 'add', 'long', reason, source, phase, 1.0, [phase], None, now))
        except picks.PickError as error:
            want.pop()
            out['skipped'][t] = str(error)
    for t in sorted(mine - set(want)):
        reqs.append(picks.make_request(t, 'remove', 'long', f'left the Finviz top {n}', source, phase, 1.0, None, None, now))
        out['removed'].append(t)
    if reqs:
        picks.append(root, reqs, now)
    out['written'] = [q['ticker'] for q in reqs if q['action'] == 'add']
    return out


# ------------------------------------------------------------------ the check
def published_lists(root, phase: str) -> dict:
    """{ticker: [list names]} of the lists the run published (their internal twins): day and this session's."""
    import pandas as pd
    from .config import Paths
    from .storage import full_path
    reports = Paths(Path(root)).reports
    out = {}
    for name, f in (('day', 'sip_daytrade_top10.csv'), (phase, f'sip_daytrade_top10_{phase}.csv')):
        try:
            df = pd.read_csv(full_path(reports / f), keep_default_na=False, na_values=[''])
        except (OSError, ValueError, pd.errors.EmptyDataError):
            continue
        for t in df.get('Ticker', []):
            out.setdefault(str(t), [])
            if name not in out[str(t)]:
                out[str(t)].append(name)
    return out


def outcome_of(t: str, listed: dict, analyzed: dict, screened: set) -> tuple[str, str]:
    if t in listed:
        return 'listed', 'on the ' + ' and '.join(listed[t]) + ' list'
    if t in analyzed:
        r = analyzed[t] or {}
        sc = r.get('SIP_Score')
        bits = [f"SIP score {sc:.0f}" if isinstance(sc, (int, float)) and not math.isnan(sc) else 'not scored']
        for k in ('Tech_Refusal', 'Tech_Reasons'):
            if isinstance(r.get(k), str) and r[k].strip():
                bits.append(r[k].strip()[:120])
                break
        return 'analyzed-not-listed', '; '.join(bits)
    if t in screened:
        return 'screened-not-analyzed', 'in our screens, below the analysis cut'
    return 'missed', 'not in our screens'


def check(gainers, losers, listed: dict, analyzed: dict, screened: set, rules: Rules, top: int) -> list[dict]:
    rows = []
    for side, frame in (('gainer', gainers), ('loser', losers)):
        if frame is None or frame.empty:
            continue
        for r in frame.head(top).to_dict(orient='records'):
            t = r['Ticker']
            outcome, reason = outcome_of(t, listed, analyzed, screened)
            why = rules.why_not(r, change_floor=False)
            rows.append({'side': side, 'rank': int(r['Rank']), 'ticker': t, 'change': _clean(r.get('Change')),
                         'price': _clean(r.get('Price')), 'volume': _clean(r.get('Volume')),
                         'outcome': outcome, 'reason': reason, 'tradable': not why, 'not_tradable': why,
                         'lists': listed.get(t, [])})
    return rows


def _clean(v):
    try:
        v = float(v)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(v) or math.isinf(v) else round(v, 6)


def label(row: dict) -> str:
    if row['side'] == 'loser':
        return 'long_avoid'
    return 'long_candidate' if row['tradable'] else 'not_tradable'


def _append(path: Path, rows: list[dict]) -> None:
    if not rows:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, 'a', encoding='utf-8') as handle:
        handle.write(''.join(json.dumps(r) + '\n' for r in rows))


def record_check(root, rows: list[dict], now: datetime.datetime, stamp: str, phase: str, feed_out: dict | None,
                 requests: int, errors: list, var_root=None) -> dict:
    """Write the day file, the learning samples and the state (with the consecutive-miss counts)."""
    at = now.replace(microsecond=0).isoformat()
    base = {'day': now.date().isoformat(), 'at': at, 'stamp': stamp, 'phase': phase}
    folder = Path(root) / CHECK_DIR
    _append(folder / f"{now:%Y%m%d}.jsonl", [{**base, **r} for r in rows])
    _append(folder / LEARNING, [{**base, 'ticker': r['ticker'], 'side': r['side'], 'rank': r['rank'],
                                 'change': r['change'], 'price': r['price'], 'volume': r['volume'],
                                 'outcome': r['outcome'], 'tradable': r['tradable'], 'label': label(r),
                                 'source': 'finviz'} for r in rows])
    state_path = var_dir(var_root or root) / STATE
    try:
        prev = json.loads(state_path.read_text())
    except (OSError, ValueError):
        prev = {}
    runs = prev.get('miss_runs') or {} if prev.get('day') == base['day'] else {}
    missing = [r['ticker'] for r in rows if r['side'] == 'gainer' and r['rank'] <= WARN_TOP and r['tradable']
               and r['outcome'] != 'listed']
    runs = {t: int(runs.get(t, 0)) + 1 for t in missing}
    counts = {}
    for r in rows:
        counts.setdefault(r['side'], {o: 0 for o in OUTCOMES})[r['outcome']] += 1
    state = {**base, 'counts': counts, 'missing_top10': missing, 'miss_runs': runs,
             'warn': sorted(t for t, n in runs.items() if n >= WARN_RUNS), 'requests': requests, 'errors': errors,
             'feed': feed_out or {}}
    state_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = state_path.with_suffix('.tmp')
    tmp.write_text(json.dumps(state, indent=1) + '\n')
    os.replace(tmp, state_path)
    return state


# ------------------------------------------------------------------ the run's step
def after_run(paths, settings, result, now: datetime.datetime, env=None, fetch=None) -> dict | None:
    """The production run's step after its publish (cli.main). Never raises; returns the state or None."""
    from .report_movers import session_phase
    root = Path(paths.root)
    try:
        feed_on, feed_why = switch(root, 'picks', env)
        check_on, check_why = switch(root, 'check', env)
        if not feed_on and not check_on:
            return None
        from .universe import free_feeds
        if free_feeds():                # the free data feeds: no Finviz Elite request (osa_sip_driver.cpp finviz_check)
            log.info("Finviz picks / check: the free data feeds (no Finviz Elite), skipped")
            return None
        token = getattr(settings, 'finviz_auth', '') or ''
        if not token and fetch is None:
            log.info("Finviz picks / check: no Finviz token, skipped")
            return None
        phase = session_phase(now)
        t0 = time.time()
        tables = fetch_tables(phase, token, True, check_on, fetch)
        rows = {}
        res = getattr(result, 'results', None)
        if res is not None and not res.empty:
            rows = {r['Ticker']: r for r in res.to_dict(orient='records')}
        rules = rules_for(root, now, settings, getattr(result, 'news_hot', None), rows)
        feed_out = feed(root, tables['gainers'], phase, rules, now) if feed_on else {'off': feed_why}
        state = None
        if check_on:
            screened = set()
            for frame in (getattr(result, 'universe', None), getattr(result, 'gainers', None)):
                if frame is not None and not getattr(frame, 'empty', True) and 'Ticker' in frame.columns:
                    screened |= set(frame['Ticker'].astype(str))
            top = int(rules.p['finviz_check_top'])
            out = check(tables['gainers'], tables['losers'], published_lists(root, phase), rows, screened, rules, top)
            state = record_check(root, out, now, getattr(result, 'stamp', ''), phase, feed_out, tables['requests'],
                                 tables['errors'])
        log.info("Finviz %s: %d request(s) in %.1f s%s; feed %s%s", SCREENS[phase], tables['requests'], time.time() - t0,
                 f" ({'; '.join(tables['errors'])})" if tables['errors'] else '',
                 ', '.join(feed_out.get('written') or []) or 'none' if feed_on else f'off ({feed_why})',
                 f"; check {state['counts']}, not listed (tradable top 10): {', '.join(state['missing_top10']) or '-'}"
                 if state else '')
        return state
    except Exception as error:      # noqa: BLE001 - after the publish: never fails the run
        log.warning("Finviz picks / check failed: %s", error)
        return None


# ------------------------------------------------------------------ status (osa_ctl / proc_check)
def status(main, now: float | None = None) -> list[tuple[str, str, str]]:
    """[(INFO | WARN, name, detail)] of the feed and the check."""
    now = now or time.time()
    out = []
    feed_on, why = switch(main, 'picks')
    try:
        st = json.loads((var_dir(main) / STATE).read_text())
    except (OSError, ValueError):
        st = {}
    today = datetime.date.fromtimestamp(now).isoformat()
    f = st.get('feed') or {}
    out.append(('INFO', f"Finviz hot picks feed: {'on' if feed_on else 'off'} ({why})",
                (f"last run wrote {', '.join(f['written']) or 'none'}" if 'written' in f else '')))
    if st.get('day') != today:
        out.append(('INFO', 'Finviz check: no run today', ''))
        return out
    c = st.get('counts') or {}
    text = '; '.join(f"{side}s " + ', '.join(f"{k} {v}" for k, v in c.get(side, {}).items() if v)
                     for side in ('gainer', 'loser') if side in c)
    out.append(('INFO', f"Finviz check {st.get('at', '')[11:16]} ({st.get('phase')}): {text or 'no rows'}",
                ('errors: ' + '; '.join(st['errors'])) if st.get('errors') else ''))
    if st.get('warn'):
        out.append(('WARN', f"Finviz check: tradable top-10 gainer(s) not on our lists {WARN_RUNS}+ runs in a row: "
                    + ', '.join(f"{t} ({st['miss_runs'][t]})" for t in st['warn']), 'see screeners/sip/validation/'
                    f"finviz_check/{today.replace('-', '')}.jsonl"))
    return out


# ------------------------------------------------------------------ by hand: the latest production run
def run_latest(root, feed_mode: str = '', check_mode: str = '', fetch=None) -> dict | None:
    """The step against the latest recorded production run (its snapshot and its published lists)."""
    import types
    from . import snapshot
    from .config import Paths
    paths = Paths(Path(root))
    folders = snapshot.ready(paths)
    if not folders:
        print('no input snapshot: nothing to check against', file=sys.stderr)
        return None
    snap = snapshot.load(folders[-1])
    import pandas as pd
    env = dict(os.environ)
    if feed_mode:
        env['OSA_FINVIZ_PICKS'] = feed_mode
    if check_mode:
        env['OSA_FINVIZ_CHECK'] = check_mode
    from .config import Settings
    import dataclasses
    known = {f.name for f in dataclasses.fields(Settings)}
    settings = Settings(**{k: v for k, v in (snap.get('settings') or {}).items() if k in known})
    settings.finviz_auth = os.environ.get('FINVIZ_AUTH_TOKEN', '')
    settings.etf_effective = (snap.get('settings') or {}).get('etf_effective')
    analyzed = pd.DataFrame({'Ticker': list(snap.get('symbols') or [])})
    result = types.SimpleNamespace(results=analyzed, universe=snap.get('universe'), gainers=snap.get('gainers'),
                                   news_hot=snap.get('news_hot'), stamp=folders[-1].name)
    from .picks import eastern_now
    return after_run(paths, settings, result, eastern_now(), env, fetch)


# ------------------------------------------------------------------ replay (offline, recorded snapshots)
def recorded_tables(snap: dict) -> dict:
    """The snapshot's market-wide gainers (the Finviz / Alpaca SIP screen it recorded) as a Finviz-format table, and
    its universe's losers: the stand-in for a Finviz export in a replay (no network)."""
    import pandas as pd
    g = snap.get('gainers')
    g = g.copy() if isinstance(g, pd.DataFrame) else pd.DataFrame()
    u = snap.get('universe')
    u = u.copy() if isinstance(u, pd.DataFrame) else pd.DataFrame()

    def table(df):
        if df.empty or 'Ticker' not in df.columns:
            return pd.DataFrame(columns=['Ticker'])
        out = pd.DataFrame({'Ticker': df['Ticker']})
        for c in ('Company', 'Industry', 'Country', 'Price', 'Change', 'Volume'):
            out[c] = df[c] if c in df.columns else (df['Close'] if c == 'Price' and 'Close' in df.columns else None)
        return out
    return {'gainers': normalize(table(g), snap.get('phase', ''), 'gainers'),
            'losers': normalize(table(u), snap.get('phase', ''), 'losers'), 'requests': 0, 'errors': []}


import contextlib


@contextlib.contextmanager
def _diagnose(diag: dict):
    """Why each hot pick was or was not listed in a Python run (replay report): the gate's refusals, the slot pass."""
    from unittest import mock
    from . import daytrade
    real_gate, real_hold = daytrade.techcheck.gate, daytrade.hold_pick_slots

    def gate(rows, phase, *a, **k):
        out = real_gate(rows, phase, *a, **k)
        ok = {id(r) for r in out}
        label = a[3] if len(a) > 3 else phase
        for r in rows:
            if daytrade.is_pick(r) and id(r) not in ok:
                diag.setdefault(r['Ticker'], {})[label] = 'technical gate: ' + str(
                    r.get('Tech_Refusal') or r.get('Tech_Reasons') or 'refused')[:120]
        return out

    def hold(keep, cands, key, settings, log, label):
        floor = float(daytrade.DT.get('pick_min_score', 0) or 0)
        for r in cands:
            if daytrade.is_pick(r):
                diag.setdefault(r['Ticker'], {}).setdefault(label, f"passed the gate, {key} {r.get(key)}" + (
                    '' if r.get('Buy_Start') else ', no buy level') + (
                    ' under pick_min_score' if (daytrade._f(r.get(key)) or 0) < floor else '') + (
                    ', down news' if daytrade.news_blocked(r, settings) else '') + ', no free pick spot')
        return real_hold(keep, cands, key, settings, log, label)
    with mock.patch.object(daytrade.techcheck, 'gate', gate), mock.patch.object(daytrade, 'hold_pick_slots', hold):
        yield


def replay(folders, work: Path, data_root, lists: bool = True, cpp: bool = True) -> list[dict]:
    """Each snapshot k: the picks the feed wrote after snapshot k-1 (from its recorded gainers) go into its run (Python
    lists, and the C++ lists compared with them); then the feed runs on snapshot k. The picks folder is work/picks_root."""
    import shutil
    from . import model_params, picks, run_inputs, run_parity, snapshot
    from .config import Paths
    work = Path(work)
    proot = work / 'picks_root'
    shutil.rmtree(proot, ignore_errors=True)
    proot.mkdir(parents=True)
    paths = Paths(Path(data_root))
    out = []
    for folder in folders:
        snap = snapshot.load(folder)
        now = snap['now']
        phase = snap['phase']
        active = picks.for_run(proot, now, env={})
        snap['picks'] = active
        rec = {'stamp': folder.name, 'phase': phase, 'picks_in': [f"{p['ticker']}" for p in picks.run_picks(active, phase)]}
        if lists and active:
            w = work / folder.name
            shutil.rmtree(w, ignore_errors=True)
            w.mkdir(parents=True)
            with run_parity.frozen_now():
                inputs = run_inputs.export_snapshot(snap, w / 'inputs', all_stocks=paths.all_stocks, data_dir=paths.root)
                corr = json.loads((inputs / 'corrections.json').read_text())
                diag = {}
                with _diagnose(diag):
                    py = run_parity.python_lists(snap, corr, w, paths.all_stocks)
                day = [r['Ticker'] for r in py.get('keep') or []]
                ses = [r['Ticker'] for r in py.get('session') or []]
                rec.update(day=day, session=ses,
                           pick_slots_day=[r['Ticker'] for r in py.get('keep') or [] if r.get('Pick_Slot')],
                           pick_slots_session=[r['Ticker'] for r in py.get('session') or [] if r.get('Pick_Slot')])
                lists = {phase: ses, 'day': day}
                rec['why'] = {}
                recorded = set(snap.get('symbols') or [])
                for t in rec['picks_in']:
                    if t not in recorded and t not in day + ses:
                        rec['why'][t] = ('not recorded: the production run did not analyze it, so the snapshot has no '
                                         'bars to replay it with (a live run fetches them)')
                        continue
                    on = [n for n, l in lists.items() if t in l]
                    rec['why'][t] = ('listed: ' + ', '.join(on)) if on else \
                        '; '.join(f"{k}: {v}" for k, v in (diag.get(t) or {}).items()) or \
                        'not in the list pool (no plan: price floor, too few bars or no session trade)'
                if cpp and run_parity.BINARY.exists():
                    r = run_parity.run_cpp(inputs, w / 'out', stage='lists')
                    if r.returncode != 0:
                        rec['cpp'] = {'error': (r.stderr or r.stdout)[:300]}
                    else:
                        cmp = run_parity.compare_rows('lists:day', py.get('keep') or [],
                                                      [json.loads(x) for x in (w / 'out' / 'daytrade.jsonl').read_text().splitlines() if x.strip()])
                        cmp2 = run_parity.compare_rows('lists:session', py.get('session') or [],
                                                       [json.loads(x) for x in (w / 'out' / 'session.jsonl').read_text().splitlines() if x.strip()])
                        rec['cpp'] = {'day_match': cmp['match'], 'session_match': cmp2['match']}
                        if not (cmp['match'] and cmp2['match']):
                            rec['cpp']['diff'] = {k: v for k, v in (cmp if not cmp['match'] else cmp2).items()
                                                  if k in ('order', 'diff_fields', 'diffs')}
            shutil.rmtree(w / 'data', ignore_errors=True)
        # the feed after this run, on the recorded gainers (no Finviz call)
        tables = recorded_tables(snap)
        p = model_params.load_sip(((snap.get('settings') or {}).get('model_params') or {}).get('sip'))
        from . import etf_class, etf_policy
        rules = Rules(p, etf_policy.allowed(p, (snap.get('settings') or {}).get('etf_effective')),
                      etf_class.load_overrides(), down_news(snap.get('news_hot'), {}), set(),
                      (snap.get('settings') or {}).get('gainers_min_price', 1.0))
        f = feed(proot, tables['gainers'], phase, rules, now)
        rec['feed_wrote'] = f['written']
        rec['feed_removed'] = f['removed']
        rec['feed_skipped'] = dict(list(f['skipped'].items())[:8])
        out.append(rec)
    return out


# ------------------------------------------------------------------ the CLI
def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog='osa_sip_finviz_picks.sh', description=__doc__.split('\n\n')[0])
    ap.add_argument('--data', default=None, help='the OSA data folder (default $OSA_DATA, else ~/osa_data)')
    sub = ap.add_subparsers(dest='cmd', required=True)
    r = sub.add_parser('run', help='the feed and the check against the latest production run (Finviz token from '
                       'the environment)')
    r.add_argument('--feed', choices=('on', 'off'), default='')
    r.add_argument('--check', choices=('on', 'off'), default='')
    s = sub.add_parser('status')
    s.add_argument('--json', action='store_true')
    rp = sub.add_parser('replay', help='recorded snapshots, offline (no Finviz call; writes only under --work)')
    rp.add_argument('--day', default=datetime.date.today().strftime('%Y%m%d'))
    rp.add_argument('--from', dest='start', default='0000')
    rp.add_argument('--to', dest='end', default='2400')
    rp.add_argument('--work', default=None)
    rp.add_argument('--no-lists', action='store_true')
    rp.add_argument('--json', action='store_true')
    args = ap.parse_args(argv)
    root = Path(args.data or os.environ.get('OSA_DATA') or os.environ.get('OSAdata') or '~/osa_data').expanduser()
    python_dir = str(Path(__file__).resolve().parents[2])
    if python_dir not in sys.path:
        sys.path.append(python_dir)
    if args.cmd == 'status':
        rows = status(root)
        print(json.dumps(rows) if args.json else '\n'.join(f"{lv:<5} {name}  {detail}" for lv, name, detail in rows))
        return 1 if any(lv == 'WARN' for lv, _, _ in rows) else 0
    if args.cmd == 'run':
        logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
        st = run_latest(root, args.feed, args.check)
        print(json.dumps(st, indent=1) if st else 'nothing done (switched off, no token or no snapshot)')
        return 0
    import tempfile
    from . import snapshot
    from .config import Paths
    logging.disable(logging.WARNING)
    folders = [f for f in snapshot.ready(Paths(root)) if f.name.startswith(args.day + '_')
               and args.start <= f.name[9:13] <= args.end]
    work = Path(args.work) if args.work else Path(tempfile.mkdtemp(prefix='finviz_picks_replay_'))
    recs = replay(folders, work, root, lists=not args.no_lists)
    if args.json:
        print(json.dumps(recs, indent=1))
    else:
        for x in recs:
            print(f"{x['stamp']} {x['phase']:<7} picks in: {', '.join(x['picks_in']) or '-'}")
            if 'day' in x:
                print(f"    {x['phase']} list: {', '.join(x['session']) or '-'}   pick spots: "
                      f"{', '.join(x['pick_slots_session']) or '-'};  day list pick spots: {', '.join(x['pick_slots_day']) or '-'}"
                      + (f"   C++ == Python: {x['cpp']}" if 'cpp' in x else ''))
            for t, why in (x.get('why') or {}).items():
                print(f"      {t:<6} {why}")
            print(f"    feed added: {', '.join(x['feed_wrote']) or '-'}; removed: {', '.join(x['feed_removed']) or '-'}")
    print(f"work folder: {work}")
    return 0


if __name__ == '__main__':
    sys.exit(main())
