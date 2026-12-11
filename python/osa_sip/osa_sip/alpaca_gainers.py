# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The Alpaca SIP gainers scan (design rule 11/02: "We need the Alpaca data to be used as soon as possible"; INLF, a
Chinese small cap at $0.20, and FRGT never reached a list: the Finviz exports are US-domiciled, $1+ only).

Every US-listed, tradable stock (Alpaca assets: NASDAQ, NYSE, AMEX, ARCA, BATS; no OTC; warrants, rights and units
left out; foreign companies and ADRs included) is read from SIP snapshots, 1,000 symbols a request (about 14 a
scan, under a second each; the market data plan allows 10,000 a minute). A stock's move is its last trade against
the reference close: the previous close before the open and during the day, today's close after hours. The best
alpaca_gainers_top by move that pass the price floor and the quote spread are then given their session volume from
1 minute bars; those with alpaca_gainers_min_dollar_volume of trading in the session are the gainers, in the same
columns as the Finviz gainers screen (Ticker, Company, Price, Change, Volume) plus Dollar_Volume, Spread_Pct,
Exchange, and Source 'Alpaca SIP gainers'. pipeline.py merges them with the Finviz gainers (one row a ticker).

The asset list is cached for a day in var/osa_sip/cache/alpaca_assets.json (the trading API allows 200 requests
a minute). Keys: APCA_API_KEY_ID / APCA_API_SECRET_KEY (osa_news secrets), as headers only. Best effort: any
failure logs a warning and returns an empty frame, so the Finviz gainers still work alone.
"""
from __future__ import annotations

import datetime
import json
import logging
import os
import re
import sys
import time
import urllib.request
from pathlib import Path

import pandas as pd

from .var_paths import sip_cache

# osa_news (the shared Alpaca client) is a sibling under python/, as in bar_cache.py: the cron / manager environment
# has no PYTHONPATH, and without this every fast gainers pass logged "scan failed (No module named 'osa_news')"
_PY = Path(__file__).resolve().parents[2]
for _p in (str(_PY), str(_PY / 'osa_news')):
    if _p not in sys.path:
        sys.path.insert(0, _p)

log = logging.getLogger('osa_sip.alpaca_gainers')

ASSETS_URL = 'https://api.alpaca.markets/v2/assets'
EXCHANGES = ('NASDAQ', 'NYSE', 'AMEX', 'ARCA', 'BATS')
SKIP_NAME = re.compile(r'\b(warrants?|rights?|units?)\b', re.I)
CHUNK = 1000
ASSETS_MAX_AGE = 20 * 3600
ET = 'America/New_York'
SESSION_START = {'pre': (4, 0), 'regular': (9, 30), 'post': (16, 0), 'closed': (4, 0)}
REF_MAX_AGE_DAYS = 7    # a reference close older than this is not a previous close (11/02 CASK: a symbol back after
                        # a year, its 'previous' bar from 2025-09-19 at $0.60, +2,842%): the stock is skipped


def _news_bars():
    from osa_news import bars as B          # the shared Alpaca client (keys, redaction, paging)
    return B


def assets(cache: Path, keys: tuple, opener=urllib.request.urlopen, now: float | None = None) -> list[dict]:
    """[{symbol, name, exchange}] of the tradable US-listed stocks, from the day's cache or the trading API."""
    now = time.time() if now is None else now
    try:
        if cache.exists() and now - cache.stat().st_mtime < ASSETS_MAX_AGE:
            return json.loads(cache.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        pass
    B = _news_bars()
    doc = B._get(ASSETS_URL, {'status': 'active', 'asset_class': 'us_equity'}, keys, 60, opener)
    out = [{'symbol': a['symbol'], 'name': a.get('name') or '', 'exchange': a.get('exchange')}
           for a in doc if a.get('tradable') and a.get('exchange') in EXCHANGES
           and re.fullmatch(r'[A-Z]{1,5}', a.get('symbol') or '') and not SKIP_NAME.search(a.get('name') or '')]
    try:
        cache.parent.mkdir(parents=True, exist_ok=True)
        tmp = cache.with_name(cache.name + '.tmp')
        tmp.write_text(json.dumps(out), encoding='utf-8')
        os.replace(tmp, cache)
    except OSError as error:
        log.warning("Alpaca gainers: asset cache not written (%s)", error)
    return out


def _day(stamp) -> str:
    """The US Eastern date of an Alpaca trade time."""
    return pd.Timestamp(stamp).tz_convert(ET).strftime('%Y-%m-%d') if stamp else ''


def _stale(ref_day: str, today: str) -> bool:
    """True when the reference bar's date is missing or more than REF_MAX_AGE_DAYS before today."""
    try:
        age = (datetime.date.fromisoformat(today) - datetime.date.fromisoformat(ref_day)).days
    except ValueError:
        return True
    return age > REF_MAX_AGE_DAYS


def movers(snaps: dict, today: str, phase: str, min_price: float, max_spread_pct: float, min_change: float,
           down: bool = False) -> list:
    """(change, symbol, last, reference close, spread %) of the snapshots up at least min_change (down: down at least
    min_change, the biggest drop first): the last trade must be today's; before the open and during the day against
    the previous close, after hours against today's close."""
    out = []
    for sym, s in snaps.items():
        try:
            trade, daily, prev, quote = (s.get('latestTrade') or {}), (s.get('dailyBar') or {}), \
                (s.get('prevDailyBar') or {}), (s.get('latestQuote') or {})
            last = float(trade.get('p') or 0)
            if last < min_price or _day(trade.get('t')) != today:
                continue
            daily_today = str(daily.get('t') or '')[:10] == today    # stamped 04:00Z / 05:00Z: the UTC date
            if phase == 'post':
                ref_bar = daily if daily_today else {}
            else:
                ref_bar = prev if daily_today else daily
            ref = float(ref_bar.get('c') or 0)
            if ref <= 0 or _stale(str(ref_bar.get('t') or '')[:10], today):
                continue
            change = last / ref - 1
            if (change > -min_change) if down else (change < min_change):
                continue
            ask, bid = float(quote.get('ap') or 0), float(quote.get('bp') or 0)
            spread = (ask - bid) / ((ask + bid) / 2) * 100 if ask > 0 and bid > 0 and ask >= bid else None
            if max_spread_pct > 0 and (spread is None or spread > max_spread_pct):
                continue
            out.append((change, sym, last, ref, spread))
        except (TypeError, ValueError):
            continue
    out.sort(key=lambda x: (x[0] if down else -x[0], x[1]))
    return out


def scan(settings, paths, now: datetime.datetime, phase: str, opener=urllib.request.urlopen,
         secrets=None) -> pd.DataFrame:
    """The session's gainers from the Alpaca SIP snapshots (see the module); an empty frame when off or failing."""
    if not getattr(settings, 'alpaca_gainers', False):
        return pd.DataFrame()
    t0 = time.monotonic()
    try:
        B = _news_bars()
        keys = B._keys(secrets)
        listed = assets(sip_cache(paths.root) / 'alpaca_assets.json', keys, opener)
        names = {a['symbol']: a for a in listed}
        syms = sorted(names)
        snaps = {}
        for i in range(0, len(syms), CHUNK):
            doc = B._get(B.SNAPSHOTS_URL, {'symbols': ','.join(syms[i:i + CHUNK]), 'feed': 'sip'}, keys, 30, opener)
            snaps.update(doc if isinstance(doc, dict) else {})
        local = pd.Timestamp(now).tz_localize(ET) if pd.Timestamp(now).tzinfo is None else pd.Timestamp(now).tz_convert(ET)
        today = local.strftime('%Y-%m-%d')
        ranked = movers(snaps, today, phase, settings.alpaca_gainers_min_price, settings.alpaca_gainers_max_spread_pct,
                        settings.movers_min_change)[:settings.alpaca_gainers_top]
        losers = movers(snaps, today, phase, settings.alpaca_gainers_min_price, settings.alpaca_gainers_max_spread_pct,
                        settings.movers_min_change, down=True)[:settings.alpaca_gainers_top] \
            if getattr(settings, 'alpaca_losers', True) else []
        if not ranked and not losers:
            log.info("Alpaca gainers (%s): none up >= %.1f%% of %d symbols (%.1f s)", phase,
                     100 * settings.movers_min_change, len(snaps), time.monotonic() - t0)
            return pd.DataFrame()
        h, m = SESSION_START.get(phase, (4, 0))
        start = local.replace(hour=h, minute=m, second=0, microsecond=0)
        bars = B.alpaca_bars_many(list(dict.fromkeys(r[1] for r in ranked + losers)), start.to_pydatetime(), None,
                                  feed='sip', timeout=30, secrets=secrets, opener=opener)
    except Exception as error:      # noqa: BLE001 - best effort: the Finviz gainers work alone
        log.warning("Alpaca gainers (%s): scan failed (%s)", phase, error)
        failed = pd.DataFrame()
        failed.attrs['error'] = f"{type(error).__name__}: {error}"      # fast_gainers.py: a failed pass, not 'none'
        return failed
    rows, seen = [], []
    for change, sym, last, ref, spread in ranked:
        bs = bars.get(sym) or []
        vol = sum(float(b.get('v') or 0) for b in bs)
        dollars = sum(float(b.get('v') or 0) * float(b.get('vw') or b.get('c') or 0) for b in bs)
        a = names.get(sym, {})
        seen.append({'Ticker': sym, 'Company': a.get('name', ''), 'Price': round(last, 4), 'Change': round(change, 4),
                     'Dollar_Volume': round(dollars), 'Spread_Pct': None if spread is None else round(spread, 2),
                     'Exchange': a.get('exchange'),
                     'Passed': dollars >= settings.alpaca_gainers_min_dollar_volume})
        if dollars < settings.alpaca_gainers_min_dollar_volume:
            continue
        rows.append({'Ticker': sym, 'Company': a.get('name', ''), 'Price': round(last, 4), 'Change': round(change, 4),
                     'Volume': vol, 'Dollar_Volume': round(dollars), 'Spread_Pct': None if spread is None else round(spread, 2),
                     'Reference_Close': ref, 'Exchange': a.get('exchange'), 'Source': 'Alpaca SIP gainers'})
    df = pd.DataFrame(rows)
    if getattr(settings, 'bar_cache', True):         # the shared 1-minute bar cache (bar_cache.py): no extra call
        from . import bar_cache
        bar_cache.put_many(paths.root, today, bars)
        bar_cache.prune(paths.root, today)
    write_snapshot(paths, now, phase, len(snaps), seen, settings)
    if losers:
        write_losers(paths, now, phase, len(snaps), _move_rows(losers, bars, names, settings), settings)
    log.info("Alpaca gainers (%s): %d of %d symbols up >= %.1f%% with $%s+ traded (spread <= %g%%, price >= %g), "
             "%.1f s: %s", phase, len(df), len(snaps), 100 * settings.movers_min_change,
             f"{settings.alpaca_gainers_min_dollar_volume:,.0f}", settings.alpaca_gainers_max_spread_pct,
             settings.alpaca_gainers_min_price, time.monotonic() - t0,
             ', '.join(f"{r['Ticker']} {r['Change'] * 100:+.0f}%" for r in rows[:12]) or '-')
    return df


def _move_rows(ranked: list, bars: dict, names: dict, settings) -> list:
    """The snapshot rows of ranked moves: rank, move, $ volume (session bars), the $ volume floor, toxicity."""
    from . import toxicity
    out = []
    for rank, (change, sym, last, ref, spread) in enumerate(ranked, 1):
        bs = bars.get(sym) or []
        dollars = sum(float(b.get('v') or 0) * float(b.get('vw') or b.get('c') or 0) for b in bs)
        a = names.get(sym, {})
        row = {'Rank': rank, 'Ticker': sym, 'Company': a.get('name', ''), 'Price': round(last, 4),
               'Change': round(change, 4), 'Reference_Close': ref, 'Volume': sum(float(b.get('v') or 0) for b in bs),
               'Dollar_Volume': round(dollars), 'Spread_Pct': None if spread is None else round(spread, 2),
               'Exchange': a.get('exchange'), 'Passed': dollars >= settings.alpaca_gainers_min_dollar_volume}
        row['Toxicity'] = toxicity.score(row)[0]
        out.append(row)
    return out


SESSION_NAMES = {'pre': 'pre', 'regular': 'regular', 'post': 'post', 'closed': 'overnight'}
LOSERS_DIR = Path('losers')                         # under screeners/sip: alpaca_losers_<session>.json (osa_ingest
                                                    # keeps each version as a KIND_SCAN_LOSERS record)


def _write_json(path: Path, doc) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(doc, default=str), encoding='utf-8')
    os.replace(tmp, path)


def write_losers(paths, now, phase: str, scanned: int, rows: list, settings) -> None:
    """The session's biggest losers (design rule 11/02: market overreactions to the downside, for the next session's
    bounce): screeners/sip/losers/alpaca_losers_<session>.json, and the day's copy under history/<day>/ (the nightly
    outcome labels read them). Best effort."""
    try:
        session = SESSION_NAMES.get(phase, phase or 'overnight')
        doc = {'at': datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='seconds'),
               'local': str(now)[:19], 'phase': phase, 'session': session, 'side': 'losers', 'scanned': scanned,
               'min_dollar_volume': settings.alpaca_gainers_min_dollar_volume,
               'rows': [{**r, 'Session': session} for r in rows]}
        base = Path(paths.sip) / LOSERS_DIR
        _write_json(base / f'alpaca_losers_{session}.json', doc)
        _write_json(base / 'history' / str(now)[:10] / f'alpaca_losers_{session}.json', doc)
    except Exception as error:      # noqa: BLE001 - the scan's result never depends on the snapshot
        log.warning("Alpaca losers: snapshot not written (%s)", error)


SNAPSHOT = Path('gainers') / 'alpaca_gainers.json'     # under screeners/sip: the cockpit's "Gainers now" (osa_ingest
                                                    # keeps each version as a KIND_SCAN_GAINERS record)


def write_snapshot(paths, now, phase: str, scanned: int, seen: list, settings) -> None:
    """The scan's top movers (passed or not the $ volume floor) for the cockpit, written whole (temp + rename);
    best effort."""
    try:
        path = Path(paths.sip) / SNAPSHOT
        path.parent.mkdir(parents=True, exist_ok=True)
        doc = {'at': datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='seconds'),
               'local': str(now)[:19], 'phase': phase, 'scanned': scanned,
               'min_dollar_volume': settings.alpaca_gainers_min_dollar_volume, 'rows': seen}
        tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(doc, default=str), encoding='utf-8')
        os.replace(tmp, path)
        session = SESSION_NAMES.get(phase, phase or 'overnight')     # the day's copy per session (outcome labels)
        _write_json(path.parent / 'history' / str(now)[:10] / f'alpaca_gainers_{session}.json',
                    {**doc, 'session': session, 'side': 'gainers'})
    except Exception as error:      # noqa: BLE001 - the scan's result never depends on the snapshot
        log.warning("Alpaca gainers: snapshot not written (%s)", error)


def merge(finviz: pd.DataFrame, alpaca: pd.DataFrame) -> pd.DataFrame:
    """The Finviz gainers and the Alpaca SIP gainers, one row a ticker: a ticker on both keeps the Finviz row (its
    columns) with the Alpaca move when that is bigger."""
    if alpaca is None or alpaca.empty:
        return finviz
    if finviz is None or finviz.empty:
        return alpaca.reset_index(drop=True)
    fv = finviz.copy()
    both = fv['Ticker'].isin(alpaca['Ticker'])
    if both.any() and 'Change' in fv.columns:
        al = alpaca.set_index('Ticker')['Change']
        fv.loc[both, 'Change'] = [max(float(c) if pd.notna(c) else -1, float(al[t]))
                                  for t, c in zip(fv.loc[both, 'Ticker'], fv.loc[both, 'Change'])]
    extra = alpaca[~alpaca['Ticker'].isin(fv['Ticker'])]
    return pd.concat([fv, extra], ignore_index=True, sort=False)
