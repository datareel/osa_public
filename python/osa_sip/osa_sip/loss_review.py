# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The daily loss review (design rule 2026-11-02: "From this point on the daily journal I need every loss documented with all
exact entry/exit points, times, technicals, news headlines with times, and candle patterns").

For every losing round trip of a day, on every account the journal reads (production paper / live, the night ledger,
each dev core's virtual ledger: journal.ledgers), one record:
  the account, entry_type (trader.entry_types), ticker, shares; each entry and exit fill (price, ET time, client
  order id); the planned buy / stop / T1 / T2 (entry_levels); the exit reason (the filled legs, plan_exit reasons,
  watched stops, fallbacks); $ and % P&L; technicals at the entry and at the exit (session VWAP, 5 minute EMA9 /
  EMA20 / SMA50 / MA200, MACD line / signal / histogram and its slope over 3 bars, RSI14, Parabolic SAR, relative
  volume of the last minute, % from the session high / low and the prior close; spread: none recorded); the candle
  patterns at the entry and the exit on 1 / 2 / 5 minute bars (patterns.signal: name, tf, direction, verdict and the
  short book_ref only); toxicity with its reasons; the ticker's news headlines from the prior regular close through
  the exit (ET time, source, headline, our rating); what the stock did after the exit (max up / down over 30 and 60
  minutes and to the 20:00 close); and a rule-based likely cause.

Writes DEV's $OSA_DEV_DATA/journal/losses/<day>.jsonl (12/04/2026: never the main root's journal/losses, production's,
which osa_ingest follows; every write checked with osa_devdb.check_dev_write, a path outside $OSA_DEV_DATA refused)
(append only: one line a loss version, the last line of an id is the
current one - the way news items are stored, so osa_ingest can follow the file as KIND_LOSS_REVIEW = 19) and
<day>.md (the readable review: the summary block first, then one section a loss). INTERNAL ONLY: the news
headlines and the trades never go to the website (the web uploads take screeners/ trees only; see the tests).

Cheap enough for the journal's 5 minute job: losses already written are skipped once final (their after-exit
window complete); a loss still inside its window is looked at again at most every RECHECK_MIN minutes. Bars:
Alpaca SIP minutes, one batched call for the day's new losers and one for the 3 days before (SMA50 / MA200), the
journal's bar cache for finished days.

    python3 -m osa_sip.loss_review --day 2026-11-02 [--force] [--data DIR]

--data DIR is where the ledgers, settings and news are read; the review is written to DEV's folder all the same.
"""
from __future__ import annotations

import argparse
import datetime
import json
import math
import os
import sys
from pathlib import Path

import pandas as pd

from . import journal
from .news_paths import news_tree_of_data

ET = 'America/New_York'
RECHECK_MIN = 30
TFS = ('1m', '2m', '5m')
MAX_NEWS = 30


# ---- paths ----

def losses_dir(data: Path | None = None) -> Path:
    """DEV's $OSA_DEV_DATA/journal/losses (journal.losses_dir, 12/04/2026), whatever the data root."""
    return journal.losses_dir(data)


def check_write(path: Path) -> Path:
    """The path, when it is under $OSA_DEV_DATA; else DevWriteRefused (a PermissionError): never production's."""
    return journal._devdb().check_dev_write(path)


def annotations(out_dir: Path, data: Path | None = None) -> dict:
    """{trade id: the latest note} of losses/annotations.jsonl: id, exit_cause (e.g. 'trader_bug'), learn (False: the
    learner and the scorecards leave the trade out), note, actor, time. 11/02 WETO: sold by the news stop ratchet bug,
    not by a rule or by the owner. With data: the main root's journal/losses/annotations.jsonl first (the owner's
    labels, read only), DEV's (out_dir) over it."""
    notes = load_records(Path(data) / 'journal' / 'losses' / 'annotations.jsonl') if data is not None else {}
    notes.update(load_records(Path(out_dir) / 'annotations.jsonl'))
    return notes


def load_records(path: Path) -> dict:
    """{id: the latest record} of a day's jsonl (a later line of an id is its newer version)."""
    out = {}
    try:
        with open(path, encoding='utf-8') as fh:
            for line in fh:
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if isinstance(r, dict) and r.get('id'):
                    out[r['id']] = r
    except OSError:
        pass
    return out


# ---- indicators (on pandas frames: Open High Low Close Volume, an ET index) ----

def _ema(s: pd.Series, n: int) -> pd.Series:
    return s.ewm(span=n, adjust=False).mean()


def _rsi(c: pd.Series, n: int = 14) -> float | None:
    if len(c) <= n:
        return None
    d = c.diff()
    up = d.clip(lower=0).ewm(alpha=1 / n, adjust=False).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=1 / n, adjust=False).mean()
    rs = up.iloc[-1] / dn.iloc[-1] if dn.iloc[-1] else math.inf
    return round(100 - 100 / (1 + rs), 1) if rs != math.inf else 100.0


def _psar(b: pd.DataFrame, af0: float = 0.02, step: float = 0.02, amax: float = 0.2):
    """(sar, 'up' | 'down') of the last bar (Wilder's Parabolic SAR)."""
    if len(b) < 3:
        return None, None
    hi, lo = b['High'].values, b['Low'].values
    up, af, ep, sar = True, af0, hi[0], lo[0]
    for i in range(1, len(b)):
        sar = sar + af * (ep - sar)
        if up:
            sar = min(sar, lo[i - 1], lo[i - 2] if i > 1 else lo[i - 1])
            if lo[i] < sar:
                up, sar, ep, af = False, ep, lo[i], af0
            elif hi[i] > ep:
                ep, af = hi[i], min(amax, af + step)
        else:
            sar = max(sar, hi[i - 1], hi[i - 2] if i > 1 else hi[i - 1])
            if hi[i] > sar:
                up, sar, ep, af = True, ep, hi[i], af0
            elif lo[i] < ep:
                ep, af = lo[i], min(amax, af + step)
    return round(float(sar), 4), ('up' if up else 'down')


def _five(m1: pd.DataFrame) -> pd.DataFrame:
    return m1.resample('5min', label='left', closed='left').agg(
        {'Open': 'first', 'High': 'max', 'Low': 'min', 'Close': 'last', 'Volume': 'sum'}).dropna()


def _r(x, n=4):
    return None if x is None or (isinstance(x, float) and math.isnan(x)) else round(float(x), n)


def technicals(m1_all: pd.DataFrame, at: pd.Timestamp, price: float, day: str) -> dict:
    """The technicals at `at` (an aware ET time): only bars closed by then count."""
    if m1_all is None or m1_all.empty:
        return {}
    closed = m1_all[m1_all.index + pd.Timedelta(minutes=1) <= at]
    if closed.empty:
        return {}
    today = closed[closed.index.strftime('%Y-%m-%d') == day]
    out = {'price': _r(price)}
    t = at.time()
    sess_start = datetime.time(9, 30) if datetime.time(9, 30) <= t < datetime.time(16, 0) else \
        (datetime.time(16, 0) if t >= datetime.time(16, 0) else datetime.time(4, 0))
    sess = today[today.index.time >= sess_start]
    if len(sess):
        tp = (sess['High'] + sess['Low'] + sess['Close']) / 3
        vol = sess['Volume'].astype(float)
        out['vwap'] = _r((tp * vol).sum() / vol.sum()) if vol.sum() > 0 else None
    b5 = _five(closed)
    b5 = b5[b5.index + pd.Timedelta(minutes=5) <= at]
    c5 = b5['Close'].astype(float)
    if len(c5) >= 9:
        out['ema9_5m'] = _r(_ema(c5, 9).iloc[-1])
    if len(c5) >= 20:
        out['ema20_5m'] = _r(_ema(c5, 20).iloc[-1])
    if len(c5) >= 50:
        out['sma50_5m'] = _r(c5.iloc[-50:].mean())
    if len(c5) >= 200:
        out['ma200_5m'] = _r(c5.iloc[-200:].mean())
    if len(c5) >= 30:
        macd = _ema(c5, 12) - _ema(c5, 26)
        sig = _ema(macd, 9)
        hist = macd - sig
        out.update({'macd_5m': _r(macd.iloc[-1], 5), 'macd_signal_5m': _r(sig.iloc[-1], 5),
                    'macd_hist_5m': _r(hist.iloc[-1], 5),
                    'macd_hist_slope3_5m': _r((hist.iloc[-1] - hist.iloc[-4]) / 3, 6) if len(hist) >= 4 else None})
    out['rsi14_5m'] = _rsi(c5)
    sar, trend = _psar(b5.iloc[-120:])
    out['psar_5m'], out['psar_trend_5m'] = sar, trend
    if len(closed) >= 21:
        v = closed['Volume'].astype(float)
        avg = v.iloc[-21:-1].mean()
        out['rel_volume_1m'] = _r(v.iloc[-1] / avg, 2) if avg else None
    if len(today):
        hod, lod = float(today['High'].max()), float(today['Low'].min())
        out['pct_from_hod'] = _r((price / hod - 1) * 100, 2) if hod else None
        out['pct_from_lod'] = _r((price / lod - 1) * 100, 2) if lod else None
    prior = m1_all[(m1_all.index.strftime('%Y-%m-%d') < day) & (m1_all.index.time < datetime.time(16, 0))]
    if len(prior):
        pc = float(prior['Close'].iloc[-1])
        out['prior_close'] = _r(pc)
        out['pct_from_prior_close'] = _r((price / pc - 1) * 100, 2) if pc else None
    out['spread_pct'] = None                    # no quote snapshot is kept per minute
    return out


def after_exit(m1_day: pd.DataFrame, at: pd.Timestamp, price: float, day: str, now: pd.Timestamp) -> dict:
    """Max up / down % after the exit over 30 and 60 minutes and to 20:00 (complete once that time has passed)."""
    out = {}
    if m1_day is None or m1_day.empty or not price:
        return {'complete': False}
    close_at = pd.Timestamp(f"{day} 20:00", tz=ET)
    for name, end in (('30m', at + pd.Timedelta(minutes=30)), ('60m', at + pd.Timedelta(minutes=60)),
                      ('close', close_at)):
        w = m1_day[(m1_day.index >= at.floor('min') + pd.Timedelta(minutes=1)) & (m1_day.index < end)]
        out[f"max_up_{name}_pct"] = _r((float(w['High'].max()) / price - 1) * 100, 2) if len(w) else None
        out[f"max_down_{name}_pct"] = _r((float(w['Low'].min()) / price - 1) * 100, 2) if len(w) else None
    out['complete'] = bool(now >= close_at)
    return out


# ---- the trades ----

def _frame(bars: list) -> pd.DataFrame:
    if not bars:
        return pd.DataFrame(columns=['Open', 'High', 'Low', 'Close', 'Volume'])
    df = pd.DataFrame([{'t': b['t'], 'Open': b['o'], 'High': b['h'], 'Low': b['l'], 'Close': b['c'],
                        'Volume': b.get('v') or 0} for b in bars])
    df.index = pd.to_datetime(df.pop('t'), utc=True).dt.tz_convert(ET)
    return df[~df.index.duplicated()].sort_index()


def _et(text: str) -> pd.Timestamp:
    t = pd.Timestamp(str(text))
    return t.tz_localize(ET) if t.tzinfo is None else t.tz_convert(ET)


def _settings_file(data: Path, account: str) -> Path:
    if account.startswith('core:'):
        return Path(data) / 'cores' / account.split(':')[1] / 'trading' / 'trade_settings_paper.json'
    return Path(data) / 'trading' / ('trade_settings_live.json' if account.startswith('live')
                                     else 'trade_settings_paper.json')


def _max_position(data: Path, account: str):
    try:
        return float(json.loads(_settings_file(data, account).read_text()).get('max_position_dollars') or 0) or None
    except (OSError, ValueError, TypeError):
        return None


def trips(data: Path, day: str) -> list[dict]:
    """The day's closed losing round trips, every account: the ledger facts (no prices fetched)."""
    from .broker import report
    from .broker.ledger import Ledger
    from .broker.trader import entry_types
    out = []
    d = datetime.date.fromisoformat(day)
    for account, path in journal.ledgers(Path(data), day):
        try:
            led = Ledger(path)
            rows, _ = report.day_trades(d, led)
        except Exception:               # noqa: BLE001 - one bad ledger never stops the review
            continue
        types = entry_types(led.records)
        state = led.state()
        for row in rows:
            if row.get('Result') != 'Loss':
                continue
            tk = row['Ticker']
            first_fill = {}
            for r in led.records:
                if r.get('event') == 'status' and (r.get('filled_qty') or 0) > 0 and r.get('client_order_id'):
                    first_fill.setdefault(r['client_order_id'], r.get('time'))
            fills = []
            for coid, o in state.orders.items():
                if o.get('ticker') != tk or not (o.get('filled_qty') or 0) > 0:
                    continue
                fills.append({'side': o.get('side'), 'leg': o.get('leg'), 'purpose': o.get('purpose'),
                              'type': o.get('order_type'), 'qty': o.get('filled_qty'), 'price': o.get('filled_price'),
                              'time': first_fill.get(coid) or o.get('placed_at'), 'order_id': coid})
            fills.sort(key=lambda f: str(f['time']))
            entries = [f for f in fills if f['side'] == 'BUY']
            exits = [f for f in fills if f['side'] == 'SELL']
            if not entries or not exits:
                continue
            levels, tox, tox_why = {}, None, ''
            events = []
            for r in led.records:
                if r.get('ticker') != tk and (r.get('intent') or {}).get('ticker') != tk:
                    continue
                ev = r.get('event')
                if ev == 'entry_levels':
                    levels = dict(r.get('levels') or {})
                    tox, tox_why = r.get('toxicity', tox), r.get('toxicity_reasons', tox_why)
                if ev in ('plan_exit', 'ext_stop', 'exit_fallback', 'exit_protect', 'target_refused', 'reject',
                          'stop_level', 'human', 'entry_broken', 'lockout', 'toxicity_shadow', 'toxic_loss_exit'):
                    events.append({'time': r.get('time'), 'event': ev,
                                   'detail': str(r.get('reason') or r.get('note') or r.get('message') or
                                                 r.get('stop') or r.get('stop_price') or r.get('action') or '')[:160]})
            reason = row.get('Exits') or ''
            plan = [e['detail'] for e in events if e['event'] == 'plan_exit']
            if plan:
                reason = f"{reason}; {plan[-1]}" if reason else plan[-1]
            if any(e['event'] == 'ext_stop' for e in events):
                reason = f"{reason}; watched stop" if reason else 'watched stop'
            out.append({'id': f"{day}|{account}|{tk}", 'day': day, 'account': account, 'ticker': tk,
                        'entry_type': types.get(tk, 'plan_limit'), 'session': row.get('Session'),
                        'shares': row.get('Shares'), 'cost': row.get('Cost'), 'avg_buy': row.get('Avg_Buy'),
                        'avg_sell': row.get('Avg_Sell'), 'pnl': row.get('Net'),
                        'pnl_pct': _r((row.get('Net_Pct') or 0) * 100, 2), 'entries': entries, 'exits': exits,
                        'plan': {'buy': levels.get('Buy_Start'), 'stop': levels.get('Stop_Exit'),
                                 't1': levels.get('Sell_Target_1'), 't2': levels.get('Sell_Target_2')},
                        'exit_reason': reason or 'sold', 'events': events[-20:],
                        'toxicity': tox, 'toxicity_reasons': tox_why,
                        'max_position_dollars': _max_position(Path(data), account)})
    return out


# ---- news ----

def news_for(data: Path, ticker: str, day: str, since: pd.Timestamp, until: pd.Timestamp) -> list[dict]:
    out = []
    d = datetime.date.fromisoformat(day)
    for dd in (d - datetime.timedelta(days=k) for k in (3, 2, 1, 0)):
        p = news_tree_of_data(data, 'store') / dd.isoformat() / 'news.jsonl'
        try:
            fh = open(p, encoding='utf-8')
        except OSError:
            continue
        with fh:
            for line in fh:
                if ticker not in line:
                    continue
                try:
                    j = json.loads(line)
                except ValueError:
                    continue
                syms = set(j.get('symbols') or []) | set(j.get('subjects') or [])
                if ticker not in syms or not j.get('time'):
                    continue
                t = pd.Timestamp(j['time']).tz_convert(ET)
                if since <= t <= until:
                    out.append({'time': t.strftime('%Y-%m-%d %H:%M'), 'source': j.get('publisher') or j.get('api'),
                                'api': j.get('api'), 'headline': str(j.get('title') or '')[:240],
                                'rating': j.get('rating'), 'id': j.get('id')})
    seen, uniq = set(), []
    for n in sorted(out, key=lambda x: x['time']):
        if n['id'] in seen:
            continue                          # a later line of the same id is its newer version
        seen.add(n['id'])
        uniq.append(n)
    return uniq[-MAX_NEWS:]


# ---- patterns ----

def patterns_at(ticker: str, day: str, m1_day: pd.DataFrame, at: pd.Timestamp) -> list[dict]:
    try:
        from .patterns import signal
    except Exception:                   # noqa: BLE001 - no pattern module: none recorded
        return []
    if m1_day is None or len(m1_day) < 3:
        return []
    items = signal.pattern_checks(ticker, day, at=at.strftime('%H:%M'), bars=m1_day, tfs=TFS)
    return [{'name': i.get('name'), 'tf': i.get('tf'), 'direction': i.get('direction'), 'verdict': i.get('verdict'),
             'book_ref': i.get('book_ref') or ''} for i in items]


# ---- the likely cause ----

def causes(rec: dict) -> list[str]:
    out = []
    ev = {e['event'] for e in rec.get('events') or []}
    if ev & {'reject', 'exit_fallback', 'exit_protect', 'target_refused'}:
        out.append('failed / duplicate exit order')
    mp = rec.get('max_position_dollars')
    if mp and (rec.get('cost') or 0) > mp * 1.02:
        out.append(f"oversize (${rec['cost']:,.0f} over the ${mp:,.0f} limit)")
    te = rec.get('tech_entry') or {}
    price = te.get('price') or rec.get('avg_buy')
    sma, vwap, slope = te.get('sma50_5m'), te.get('vwap'), te.get('macd_hist_slope3_5m')
    if price and ((sma and price > sma * 1.12) or (vwap and price > vwap * 1.02 and slope is not None and slope < 0)):
        out.append('chased extended')
    pats = rec.get('patterns_entry') or []
    shorts = sum(1 for p in pats if p.get('direction') == 'short')
    if shorts and shorts > sum(1 for p in pats if p.get('direction') == 'long'):     # the bears outnumber the bulls
        out.append('bearish pattern at entry')
    first_in = rec['entries'][0]
    t_in = _et(first_in['time'])
    if any(_et(n['time'] + ':00') >= t_in - pd.Timedelta(minutes=60) and _et(n['time'] + ':00') <= t_in
           for n in rec.get('news') or []):
        if rec.get('price_entry_30m') is not None and price and rec['price_entry_30m'] < price:
            out.append('news fade')
    stop = (rec.get('plan') or {}).get('stop')
    stop_exits = [x for x in rec['exits'] if x.get('leg', '').endswith('s') or x.get('leg', '').startswith('xs')]
    if stop and stop_exits and min(float(x['price'] or 0) for x in stop_exits) < stop * 0.99:
        out.append('gap through the stop')
    buy = (rec.get('plan') or {}).get('buy') or rec.get('avg_buy')
    after = rec.get('after') or {}
    if stop and buy and (buy - stop) / buy < 0.015 and after.get('max_up_60m_pct') is not None and \
            rec.get('avg_sell') and rec['avg_sell'] * (1 + after['max_up_60m_pct'] / 100) > (rec.get('avg_buy') or 0):
        out.append('stop too tight (back over the entry within 60 min)')
    if (rec.get('avg_buy') or 0) < 1:
        out.append('sub-$1 slippage')
    reason = str(rec.get('exit_reason') or '')
    if 'time stop' in reason:
        out.append('time stop')
    if 'flatten' in reason:
        out.append('flatten')
    return out or ['stop hit (no rule matched)']


# ---- one day ----

def _prior_days(day: str, n: int = 3) -> list[str]:
    d, out = datetime.date.fromisoformat(day), []
    while len(out) < n:
        d -= datetime.timedelta(days=1)
        if d.weekday() < 5:
            out.append(d.isoformat())
    return out


def not_reviewed_note(t: dict, day: str, err: str = '') -> str:
    """The review output's line for a loser without minute bars of its day (12/04/2026)."""
    return f"no bars for {t['ticker']} on {day}: not reviewed ({t.get('account')}, ${float(t.get('pnl') or 0):,.2f})" \
        + (f" - {err}" if err else '')


def review(data: Path, day: str, fetch=None, now: datetime.datetime | None = None, force: bool = False,
           log=print, cache: Path | None = None, htf_fetch=None, skipped: list | None = None) -> list[dict]:
    """Writes the day's loss review (jsonl versions + md) and returns the current records.

    A loser without minute bars of its day (the fetch returned none, or failed) is not reviewed (12/04/2026: its
    empty frame crashed the whole review, so no loser of the day was reviewed): it is left out of the jsonl (tried
    again on the next run), one line 'no bars for TICKER on DATE: not reviewed' goes to the log and to the md's
    'Not reviewed' list, and the other losers are reviewed. `skipped`, when given, gets those lines."""
    skipped = [] if skipped is None else skipped
    data = Path(data)
    now_ts = pd.Timestamp(now or datetime.datetime.now()).tz_localize(ET) if (now is None or now.tzinfo is None) \
        else pd.Timestamp(now).tz_convert(ET)
    out_dir = losses_dir(data)                  # DEV's, never the main root's (production's osa_ingest follows it)
    jl = out_dir / f"{day}.jsonl"
    have = load_records(jl)
    found = trips(data, day)
    notes = annotations(out_dir, data)
    todo = []
    for t in found:
        old = have.get(t['id'])
        note = notes.get(t['id'])
        renote = bool(note) and old is not None and old.get('exit_cause') != note.get('exit_cause')
        if old and not force and not renote:
            if old.get('final') and old.get('pnl') == t['pnl']:
                continue
            last = pd.Timestamp(old.get('computed_at') or '1970-01-01').tz_localize(ET) \
                if pd.Timestamp(old.get('computed_at') or '1970-01-01').tzinfo is None \
                else pd.Timestamp(old['computed_at']).tz_convert(ET)
            if old.get('pnl') == t['pnl'] and now_ts - last < pd.Timedelta(minutes=RECHECK_MIN):
                continue
        todo.append(t)
    if todo:
        today = now_ts.strftime('%Y-%m-%d')
        cache = Path(cache) if cache else journal.journal_dir() / 'bars'     # the journal's minute bar cache
        syms = sorted({t['ticker'] for t in todo})
        try:
            day_bars = journal.fetch_bars(syms, day, cache, today, fetch)
            prior = {}
            for p in _prior_days(day):
                for s, b in journal.fetch_bars(syms, p, cache, today, fetch).items():
                    prior.setdefault(s, []).extend(b)
            err = ''
        except Exception as error:      # noqa: BLE001 - no bars: the facts are written, the technicals empty
            day_bars, prior, err = {}, {}, f"{type(error).__name__}: {error}"[:200]
        htf = {}
        if fetch is None or htf_fetch is not None:      # the daily / 60m bars (htf_context.py; none with a test fetch)
            from . import htf_context
            try:
                htf = htf_context.fetch(syms, day, data, bars_many=htf_fetch)
            except Exception as error:  # noqa: BLE001 - no higher timeframe context
                log(f"loss review {day}: higher timeframe bars unavailable ({error})")
        done = []
        for t in todo:
            m1_day = _frame(day_bars.get(t['ticker']) or [])
            if m1_day.empty:                    # no bars of its day: not reviewed, the other losers still are
                skipped.append(not_reviewed_note(t, day, err))
                log(f"loss review {day}: {skipped[-1]}")
                continue
            m1_all = pd.concat([_frame(prior.get(t['ticker']) or []), m1_day]).sort_index()
            m1_all = m1_all[~m1_all.index.duplicated()]
            t_in = _et(t['entries'][0]['time'])
            t_out = _et(t['exits'][-1]['time'])
            px_in, px_out = float(t['entries'][0]['price'] or 0), float(t['exits'][-1]['price'] or 0)
            t['tech_entry'] = technicals(m1_all, t_in, px_in, day)
            t['tech_exit'] = technicals(m1_all, t_out, px_out, day)
            if t['ticker'] in htf:
                from . import htf_context
                t['htf_entry'] = htf_context.context_at(t['ticker'], t_in, px_in, htf[t['ticker']])
            else:
                t['htf_entry'] = {}
            try:                        # the owner's 9 x 4 indicator checklist at the entry (mtf_matrix.py)
                from . import mtf_matrix
                t['mtf_entry'] = mtf_matrix.matrix(m1_all, (htf.get(t['ticker']) or (None, None))[1], t_in) \
                    if len(m1_all) else mtf_matrix.na('no bars')
            except Exception as error:  # noqa: BLE001 - na, never a missing review
                t['mtf_entry'] = {'na': str(error)[:120]}
            t['patterns_entry'] = patterns_at(t['ticker'], day, m1_day, t_in)
            t['patterns_exit'] = patterns_at(t['ticker'], day, m1_day, t_out)
            prev = _prior_days(day, 1)[0]
            t['news'] = news_for(data, t['ticker'], day, pd.Timestamp(f"{prev} 16:00", tz=ET), t_out)
            w = m1_day[(m1_day.index >= t_in + pd.Timedelta(minutes=29)) & (m1_day.index <= t_in + pd.Timedelta(minutes=31))]
            t['price_entry_30m'] = _r(float(w['Close'].iloc[-1])) if len(w) else None
            t['after'] = after_exit(m1_day, t_out, px_out, day, now_ts)
            if t.get('toxicity') is None:
                from . import toxicity
                tox, why = toxicity.score({'Close': px_in, **{k: v for k, v in (t.get('plan') or {}).items()}},
                                          ' '.join(n['headline'] for n in t['news']))
                t['toxicity'], t['toxicity_reasons'] = tox, '; '.join(why)
            t['likely_cause'] = causes(t)
            note = annotations(out_dir, data).get(t['id'])
            if note:                            # the owner's / an operator's word on the trade beats the rules
                t['exit_cause'], t['learn'] = note.get('exit_cause'), bool(note.get('learn', True))
                t['annotation'] = note.get('note') or ''
                if note.get('exit_cause'):
                    t['likely_cause'] = [f"exit: {note['exit_cause']} (annotated)"] + t['likely_cause']
            t['final'] = bool(t['after'].get('complete'))
            t['computed_at'] = now_ts.strftime('%Y-%m-%dT%H:%M:%S')
            t['bars_error'] = err
            have[t['id']] = t
            done.append(t)
        if done:
            check_write(jl)
            out_dir.mkdir(parents=True, exist_ok=True)
            with open(jl, 'a', encoding='utf-8') as fh:
                for t in done:
                    fh.write(json.dumps(t, default=str, separators=(',', ':')) + '\n')
        log(f"loss review {day}: {len(done)} loss(es) written ({len(found)} today)"
            f"{f', {len(todo) - len(done)} not reviewed (no bars)' if len(done) < len(todo) else ''}"
            f"{' - ' + err if err else ''}")
    recs = [have[t['id']] for t in found if t['id'] in have]
    if todo or force or not (out_dir / f"{day}.md").exists():
        write_md(out_dir / f"{day}.md", day, recs, skipped)
    return recs


# ---- the summary and the readable review ----

def summary(recs: list[dict]) -> dict:
    by_cause, by_acct = {}, {}
    for r in recs:
        for c in r.get('likely_cause') or []:
            key = c.split(' (')[0]
            by_cause[key] = by_cause.get(key, 0) + 1
        k = f"{r['account']} / {r.get('entry_type')}"
        a = by_acct.setdefault(k, {'losses': 0, 'pnl': 0.0})
        a['losses'] += 1
        a['pnl'] = round(a['pnl'] + float(r.get('pnl') or 0), 2)
    return {'losses': len(recs), 'pnl': round(sum(float(r.get('pnl') or 0) for r in recs), 2),
            'by_cause': dict(sorted(by_cause.items(), key=lambda x: -x[1])), 'by_account_entry_type': by_acct}


def _fmt_tech(t: dict) -> str:
    keys = ('price', 'vwap', 'ema9_5m', 'ema20_5m', 'sma50_5m', 'ma200_5m', 'macd_5m', 'macd_signal_5m',
            'macd_hist_5m', 'macd_hist_slope3_5m', 'rsi14_5m', 'psar_5m', 'psar_trend_5m', 'rel_volume_1m',
            'pct_from_hod', 'pct_from_lod', 'pct_from_prior_close')
    return ', '.join(f"{k} {t[k]}" for k in keys if t.get(k) is not None) or '(no bars)'


def write_md(path: Path, day: str, recs: list[dict], skipped: list | None = None) -> None:
    s = summary(recs)
    lines = [f"# Loss review {day} (internal: trades and news headlines, never published)", '',
             f"**{s['losses']} losing round trip(s), ${s['pnl']:,.2f}**", '']
    if skipped:                                 # losers without minute bars of the day (review())
        lines += ['Not reviewed:', ''] + [f"- {n}" for n in skipped] + ['']
    if s['by_cause']:
        lines += ['| Likely cause | Losses |', '|---|---|'] + [f"| {k} | {v} |" for k, v in s['by_cause'].items()] + ['']
    if s['by_account_entry_type']:
        lines += ['| Account / entry type | Losses | P&L |', '|---|---|---|'] + \
            [f"| {k} | {v['losses']} | ${v['pnl']:,.2f} |" for k, v in s['by_account_entry_type'].items()] + ['']
    lines += ['| Account | Ticker | Type | Shares | Avg buy | Avg sell | P&L | Exit | Likely cause |',
              '|---|---|---|---|---|---|---|---|---|']
    for r in sorted(recs, key=lambda x: float(x.get('pnl') or 0)):
        lines.append(f"| {r['account']} | {r['ticker']} | {r.get('entry_type')} | {r.get('shares')} | {r.get('avg_buy')} "
                     f"| {r.get('avg_sell')} | ${float(r.get('pnl') or 0):,.2f} ({r.get('pnl_pct')}%) | "
                     f"{str(r.get('exit_reason'))[:60]} | {'; '.join(r.get('likely_cause') or [])} |")
    for r in sorted(recs, key=lambda x: float(x.get('pnl') or 0)):
        p = r.get('plan') or {}
        lines += ['', f"## {r['ticker']} - {r['account']} - {r.get('entry_type')} - ${float(r.get('pnl') or 0):,.2f}",
                  '', f"- Likely cause: **{'; '.join(r.get('likely_cause') or [])}**",
                  *([f"- Annotation: {r.get('annotation')} (learn: {'yes' if r.get('learn', True) else 'no'})"]
                    if r.get('annotation') else []),
                  f"- Plan: buy {p.get('buy')}, stop {p.get('stop')}, T1 {p.get('t1')}, T2 {p.get('t2')}; "
                  f"exit: {r.get('exit_reason')}",
                  f"- Toxicity: {r.get('toxicity')} ({r.get('toxicity_reasons') or '-'})"]
        for f in r['entries']:
            lines.append(f"- Entry {f['leg']}: {f['qty']} @ {f['price']} at {f['time']} ({f['order_id']})")
        for f in r['exits']:
            lines.append(f"- Exit {f['leg']} ({f['purpose']}, {f['type']}): {f['qty']} @ {f['price']} at {f['time']} "
                         f"({f['order_id']})")
        lines.append(f"- Technicals at entry: {_fmt_tech(r.get('tech_entry') or {})}")
        h = r.get('htf_entry') or {}
        if h:
            b = h.get('4h') or {}
            comps = ', '.join(k for k in ('sar_below', 'above_mas', 'vol_up', 'sar_above', 'below_mas', 'vol_down') if b.get(k))
            lines.append(f"- Higher timeframe at entry: 4h {b.get('bias')} ({comps or 'none'}); daily trend "
                         f"{(h.get('daily') or {}).get('trend')}; resistance {h.get('resistance')} "
                         f"({h.get('resistance_pct')}%, {h.get('resistance_kind')}); support {h.get('support')} "
                         f"({h.get('support_pct')}%)")
        if r.get('mtf_entry'):
            from . import mtf_matrix
            lines.append(f"- Indicator checklist at entry: {mtf_matrix.text(r['mtf_entry'])}")
        lines.append(f"- Technicals at exit: {_fmt_tech(r.get('tech_exit') or {})}")
        for side in ('entry', 'exit'):
            pats = r.get(f"patterns_{side}") or []
            lines.append(f"- Patterns at {side}: " + (', '.join(
                f"{x['name']}@{x['tf']} ({x['direction']}, {x['verdict']}{', ' + x['book_ref'] if x.get('book_ref') else ''})"
                for x in pats) or '-'))
        a = r.get('after') or {}
        lines.append(f"- After the exit: 30 min +{a.get('max_up_30m_pct')}% / {a.get('max_down_30m_pct')}%, 60 min "
                     f"+{a.get('max_up_60m_pct')}% / {a.get('max_down_60m_pct')}%, to the close "
                     f"+{a.get('max_up_close_pct')}% / {a.get('max_down_close_pct')}%"
                     + ('' if a.get('complete') else ' (so far)'))
        news = r.get('news') or []
        lines.append(f"- News ({len(news)}):" + ('' if news else ' none'))
        for n in news:
            lines.append(f"  - {n['time']} ET [{n.get('source')}, {n.get('rating')}] {n['headline']}")
        for e in r.get('events') or []:
            lines.append(f"- {e['time']} {e['event']}: {e['detail']}")
    check_write(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + '.tmp')
    tmp.write_text('\n'.join(lines) + '\n', encoding='utf-8')
    os.replace(tmp, path)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description='The daily loss review (internal)')
    ap.add_argument('--day', default='', help='YYYY-MM-DD (default today, ET)')
    ap.add_argument('--data', default='', help="the OSA data root read (default $OSA_DATA); the review goes to DEV's "
                    '$OSA_DEV_DATA/journal/losses')
    ap.add_argument('--force', action='store_true', help='recompute every loss of the day')
    ap.add_argument('--cache', default='', help="the minute bar cache (default the journal's)")
    a = ap.parse_args(argv)
    data = Path(a.data).expanduser() if a.data else journal.data_root()
    day = a.day or datetime.datetime.now().strftime('%Y-%m-%d')
    skipped = []
    try:
        check_write(losses_dir(data))
        recs = review(data, day, force=a.force, cache=Path(a.cache).expanduser() if a.cache else None,
                      skipped=skipped)
    except PermissionError as error:            # DevWriteRefused: outside $OSA_DEV_DATA
        print(f"ERROR - {error}", file=sys.stderr)
        return 1
    s = summary(recs)
    print(f"{day}: {s['losses']} losses, ${s['pnl']:,.2f} -> {losses_dir(data) / (day + '.md')}"
          f"{f' ({len(skipped)} not reviewed: no bars)' if skipped else ''}")
    return 0


if __name__ == '__main__':
    sys.exit(main())
