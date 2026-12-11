# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The overnight list (personal, 2026-11-01: "On our stocks in play on the website we do not cover overnight trading";
CLAUDE.md: the night session 20:00-04:00 gets its own list and chart, Webull-eligible symbols only).

Every 30 minutes from 20:00 to 04:00 on the nights Webull trades (Sunday to Thursday evenings) and on each news
wake, the SIP manager runs automate/osa_sip_night_list.sh, which writes

  screeners/sip/reports/sip_daytrade_top10_night.csv        the list (archive/..._night_<stamp>.csv too)
  screeners/sip/reports/sip_daytrade_night.inc.html          the website's Overnight tab (run stamp phase=night)
  screeners/sip/reports/charts/sip_daytrade_summary_night.png  each pick's move from 20:00 to 04:00
  var/osa_sip/night/<evening>.jsonl                          the overnight quotes of each pass (the chart's points),
                                                             30 days

Candidates: the news hot list's up items fresh for the night (explode / up_lot / up_little after the instant
check: the queue's 20:00 refresh, or published in the last 24 hours), and the evening's after-hours list and
after-hours gainers. Only stocks Webull trades overnight are kept (its instrument flag, asked through
`osa_trader.sh overnight`, read-only: the broker keys stay in the trader's wrapper); a stock it can't answer
about is left out. Ranked by the news run probability (run_prob), then the rating, then the move (overnight
quote against the 8 PM after-hours close, else the after-hours move). Levels come from the stock's own
after-hours bars (Alpaca SIP, Yahoo backup: daytrade.session_levels on the after-hours dip and swing), centred
on the overnight price when there is one. Rows carry Session_Day = the trading day the night leads into: the
night's picks are scored on that morning's pre-market (session_scores 'night').

  Night_Score  0-100 for the page: run_prob x 60 (none: 0) + rating (explode 25, up_lot 18, up_little 8, a
               non-news mover 0) + move (+20 % or more 15, +10 % 11, +5 % 8, +2 % 5, up 2)
"""

from __future__ import annotations

import datetime
import json
import logging
import os
import subprocess
from pathlib import Path

import numpy as np
import pandas as pd

from . import daytrade, intraday, techcheck
from .var_paths import sip_night
from .config import FILE_STAMP_FORMAT, Paths, Settings
from .htmlkit import esc, fragment
from .report_movers import run_stamp
from .storage import atomic_write_csv, atomic_write_text

log = logging.getLogger('osa_sip.night')

MARKET_TZ = 'America/New_York'
UP = ('explode', 'up_lot', 'up_little')
RATING_PTS = {'explode': 25.0, 'up_lot': 18.0, 'up_little': 8.0}
RATING_ORDER = {'explode': 3, 'up_lot': 2, 'up_little': 1}
START_MIN, END_MIN = 20 * 60, 4 * 60          # the night session, ET
FRESH_HOURS = 24                               # a hot item published this long ago still counts
MOVERS_TAKE = 10                               # after-hours list / gainers rows taken
HISTORY_DAYS = 30                              # var/osa_sip/night/<evening>.jsonl kept this long


# ----------------------------------------------------------------------------------------------- time
def eastern(now: datetime.datetime) -> datetime.datetime:
    t = pd.Timestamp(now)
    return (t.tz_localize(MARKET_TZ) if t.tzinfo is None else t.tz_convert(MARKET_TZ)).to_pydatetime()


def evening_of(now: datetime.datetime) -> datetime.date:
    """The evening a night belongs to: before 04:00 it is the day before."""
    t = eastern(now)
    return (t - datetime.timedelta(days=1)).date() if t.hour * 60 + t.minute < END_MIN else t.date()


def in_night(now: datetime.datetime) -> bool:
    """20:00-04:00 ET on a night Webull trades: Sunday to Thursday evenings (holidays: the caller's schedule)."""
    t = eastern(now)
    m = t.hour * 60 + t.minute
    if not (m >= START_MIN or m < END_MIN):
        return False
    return evening_of(now).weekday() in (6, 0, 1, 2, 3)


def session_day(now: datetime.datetime) -> datetime.date:
    """The trading day the night leads into (the morning after the evening; Sunday night -> Monday)."""
    day = evening_of(now) + datetime.timedelta(days=1)
    while day.weekday() >= 5:
        day += datetime.timedelta(days=1)
    return day


def _f(v):
    try:
        f = float(v)
        return None if np.isnan(f) else f
    except (TypeError, ValueError):
        return None


def _utc(text):
    try:
        t = pd.Timestamp(str(text))
        return (t.tz_localize('UTC') if t.tzinfo is None else t).tz_convert('UTC')
    except Exception:              # noqa: BLE001
        return None


# ----------------------------------------------------------------------------------------- candidates
def hot_candidates(data_dir: Path, now: datetime.datetime) -> dict:
    """{ticker: news fields} of the hot list's up items fresh for the night (newest item per ticker)."""
    try:
        doc = json.loads((Path(data_dir) / 'news' / 'hot' / 'hot_list.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}
    items = doc.get('items') if isinstance(doc, dict) else doc
    now_utc = pd.Timestamp(eastern(now)).tz_convert('UTC')
    out = {}
    for e in items or []:
        if not isinstance(e, dict) or not e.get('symbol'):
            continue
        rating = e.get('rating_after') or (e.get('check') or {}).get('rating_after') or e.get('rating')
        if rating not in UP:
            continue
        fresh = _utc(e.get('fresh_at'))
        published = _utc(e.get('published'))
        if fresh is not None:
            if fresh > now_utc:
                continue           # queued for later (the 04:00 open)
        elif published is None or now_utc - published > pd.Timedelta(hours=FRESH_HOURS):
            continue
        t = str(e['symbol']).upper()
        prev = out.get(t)
        if prev and (prev['News_Hot_Time'] or '') >= str(e.get('published') or ''):
            continue
        out[t] = {'News_Hot_Rating': rating, 'News_Hot_Rule': str(e.get('rule') or ''),
                  'News_Hot_Title': str(e.get('title') or '')[:200],     # internal only (INTERNAL_COLUMNS)
                  'News_Hot_Time': e.get('published'), 'Run_Prob': _f(e.get('run_prob')),
                  'Float_Shares': _f(e.get('float_shares')), 'Avg_Volume': _f(e.get('avg_volume')),
                  'News_Price': _f(e.get('price'))}
    return out


def mover_candidates(paths: Paths, evening: datetime.date) -> dict:
    """{ticker: fields} from the evening's after-hours list and after-hours gainers (files of that evening)."""
    out = {}
    for name, source in (('sip_daytrade_top10_post.csv', 'after-hours list'), ('sip_movers_post.csv', 'after-hours gainer')):
        path = paths.reports / name
        try:
            if datetime.datetime.fromtimestamp(path.stat().st_mtime).date() != evening:
                continue           # an earlier evening's list
            df = pd.read_csv(path, dtype={'Ticker': str})
        except (OSError, ValueError):
            continue
        for r in df.head(MOVERS_TAKE).to_dict(orient='records'):
            t = str(r.get('Ticker') or '').upper()
            if not t or t == 'NAN':
                continue
            row = out.setdefault(t, {'Sources': []})
            row['Sources'].append(source)
            for k in ('Company', 'Float_Shares', 'Avg_Volume', 'Short_Float'):
                if r.get(k) is not None and k not in row:
                    row[k] = r.get(k)
    return out


# ----------------------------------------------------------------------------------------------- broker
def broker_view(repo: Path, tickers: list, timeout: int = 90, runner=None) -> dict:
    """{'supported': {t: bool}, 'quotes': {t: price}} from `osa_trader.sh overnight --mode paper` (read-only;
    the Webull keys stay in the trader's wrapper). {} parts when it fails."""
    if not tickers:
        return {'supported': {}, 'quotes': {}}
    argv = [str(Path(repo) / 'automate' / 'osa_trader.sh'), 'overnight', '--mode', 'paper',
            '--quote', ','.join(sorted(tickers)), '--log-level', 'ERROR']
    try:
        if runner is not None:
            text = runner(argv)
        else:
            res = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
            text = res.stdout
        for line in reversed(text.strip().splitlines()):
            if line.startswith('{'):
                doc = json.loads(line)
                return {'supported': {str(k).upper(): v for k, v in (doc.get('supported') or {}).items()
                                      if isinstance(v, bool)},
                        'quotes': {str(k).upper(): float(v) for k, v in (doc.get('quotes') or {}).items()
                                   if _f(v)}}
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        log.warning("overnight broker view failed: %s", error)
    return {'supported': {}, 'quotes': {}}


# ---------------------------------------------------------------------------------------------- bars
def after_hours(bars: pd.DataFrame) -> dict:
    """The last after-hours session in the bars: its 8 PM close (AH_Last), move against that day's 4 PM close
    (AH_Change) and volume (AH_Volume), and the day (AH_Day)."""
    if bars is None or bars.empty:
        return {}
    b = bars.copy()
    idx = b.index.tz_convert(MARKET_TZ) if b.index.tz is not None else b.index.tz_localize(MARKET_TZ)
    b.index = idx
    mins = idx.hour * 60 + idx.minute
    ah = b[(mins >= 960) & (mins < 1200)]
    if ah.empty:
        return {}
    day = ah.index[-1].normalize()
    ah = ah[ah.index.normalize() == day]
    reg = b[(b.index.normalize() == day) & (mins >= 570) & (mins < 960)]
    close = float(reg['Close'].iloc[-1]) if not reg.empty else None
    last = float(ah['Close'].iloc[-1])
    return {'AH_Last': last, 'AH_Day': day.date().isoformat(), 'AH_Volume': int(ah['Volume'].sum()),
            'AH_Change': (last / close - 1) if close else None, 'Regular_Close': close}


def move_pts(move) -> float:
    if move is None or move <= 0:
        return 0.0
    for floor, pts in ((0.20, 15.0), (0.10, 11.0), (0.05, 8.0), (0.02, 5.0)):
        if move >= floor:
            return pts
    return 2.0


# ---------------------------------------------------------------------------------------------- build
def build(paths: Paths, settings: Settings, provider, now: datetime.datetime, repo: Path, runner=None) -> list[dict]:
    """The night's list (see the module notes), best first."""
    evening = evening_of(now)
    news = hot_candidates(paths.root, now)
    movers = mover_candidates(paths, evening)
    tickers = sorted(set(news) | set(movers))
    if not tickers:
        log.info("night list: no candidates")
        return []
    view = broker_view(repo, tickers, runner=runner)
    supported, quotes = view['supported'], view['quotes']
    unknown = [t for t in tickers if t not in supported]
    if unknown:
        log.info("night list: overnight support unknown for %s: left out", ', '.join(unknown))
    keep = [t for t in tickers if supported.get(t) is True]
    dropped = [t for t in tickers if supported.get(t) is False]
    if dropped:
        log.info("night list: not traded overnight at Webull: %s", ', '.join(dropped))
    bars = provider.history_many(keep, period='5d', interval='5m', prepost=True) if keep else {}
    try:
        daily = provider.history_many(keep, period='1y', interval='1d', prepost=False) if keep else {}
    except Exception as error:   # noqa: BLE001 - no daily reads: the RSI / ADR / trend checks are 'na'
        log.warning("night list: daily bars failed: %s", error)
        daily = {}
    history = load_history(paths, evening)
    rows = []
    for t in keep:
        r = {'Ticker': t, 'Session_Phase': 'night', 'Overnight': 'yes', **movers.get(t, {}), **news.get(t, {})}
        r['Sources'] = ', '.join((['news'] if t in news else []) + movers.get(t, {}).get('Sources', []))
        b = bars.get(t)
        r['Bars_Source'] = getattr(b, 'attrs', {}).get('source', '') if b is not None else ''
        r.update(after_hours(b))
        night = quotes.get(t)
        r['Night_Last'] = night
        base = r.get('AH_Last')
        r['Night_Move'] = (night / base - 1) if night and base else None
        ref = night or base or r.get('News_Price')
        if not ref:
            continue
        floor = getattr(settings, 'news_min_price', 0.01) if t in news else settings.min_price
        if ref < floor:
            continue
        try:
            r.update(intraday.extended_profile(b, now, 'post', settings.intraday_lookback_days))
        except Exception as error:   # noqa: BLE001
            log.warning("%s: after-hours profile failed: %s", t, error)
        lv = daytrade.session_levels({**r, 'AH_Last': ref}, 'post')
        if lv.get('Plan_Problem'):          # the plan sanity guard (daytrade.plan_problem)
            log.warning("%s: no plan (night): %s", t, lv['Plan_Problem'])
            continue
        if not lv:
            continue
        r.update(lv)
        r['Reference_Source'] = 'overnight quote' if night else 'after-hours close'
        move = r['Night_Move'] if r['Night_Move'] is not None else r.get('AH_Change')
        r['Session_Move'] = move
        news_pts = 60 * (r.get('Run_Prob') or 0) + RATING_PTS.get(r.get('News_Hot_Rating'), 0)
        r['Night_Score'] = round(min(100.0, news_pts + move_pts(move)), 1)
        r['News_Points'] = round(min(r['Night_Score'], news_pts), 1)
        r['Tech_Points'] = round(r['Night_Score'] - r['News_Points'], 1)
        r.update(techcheck.daily_reads(daily.get(t)))
        path = [h['quotes'][t]['q'] for h in history if ((h.get('quotes') or {}).get(t) or {}).get('q')]
        if night:
            path.append(night)
        r.update(techcheck.evaluate(r, 'night', settings, now, path=path, base=base))
        r['Session_Score'] = r['Night_Score']
        r['Day_Trade_Score'] = r['Night_Score']
        rows.append(r)
    rows = techcheck.gate(rows, 'night', settings, now, log, 'night')
    rows.sort(key=lambda r: (-(r.get('Run_Prob') if r.get('Run_Prob') is not None else -1),
                             -RATING_ORDER.get(r.get('News_Hot_Rating'), 0),
                             -(r['Session_Move'] if r.get('Session_Move') is not None else -9), r['Ticker']))
    rows = rows[:settings.daytrade_top]
    day = session_day(now)
    for i, r in enumerate(rows, 1):
        r['DT_Rank'] = i
        r['Session_Day'] = day.isoformat()
        log.info("  night %2d %-6s score %5.1f run_prob %s %s move %s  ref %.4g buy %.4g stop %.4g T1 %.4g",
                 i, r['Ticker'], r['Night_Score'], r.get('Run_Prob'), r.get('News_Hot_Rating') or '-',
                 f"{r['Session_Move']:+.1%}" if r.get('Session_Move') is not None else 'n/a',
                 r['Reference_Price'], r['Buy_Start'], r['Stop_Exit'], r['Sell_Target_1'])
    return rows


# The public list (reports/, uploaded to the website) carries no news at all - no rating, catalyst type, run
# probability or news-weighted score, and no column named for news or sources (design rule 2026-11-01: the public rows show
# technical reasons only; storage.public_frame drops any such column as well). Everything, headlines included, is in
# the internal copy (internal_file, under var/osa_sip/night, never uploaded) for the C++ / Python GUIs and the night
# trader.
COLUMNS = ['DT_Rank', 'Ticker', 'Overnight', 'Reference_Price', 'Night_Last', 'Night_Move', 'AH_Last', 'AH_Change',
           'AH_Volume', 'AH_Day', 'Session_Move', 'Buy_Start', 'Add_Price', 'Stop_Exit', 'Average_Entry',
           'Sell_Target_1', 'Sell_Target_2', 'Sell_Target_3', 'Sell_Target_4', 'Reward_Risk', 'Session_Levels',
           'Session_Phase', 'Session_Day', *techcheck.TECH_COLUMNS, 'Tech_Points', 'RSI_14', 'ADR_Pct', 'Direction']
INTERNAL_COLUMNS = (COLUMNS[:2] + ['Night_Score', 'Run_Prob', 'News_Hot_Rating', 'News_Hot_Rule', 'News_Hot_Time',
                                   'News_Hot_Title', 'Sources', 'Reference_Source', 'Bars_Source', 'Session_Score',
                                   'Day_Trade_Score', 'News_Points'] + COLUMNS[2:])


def to_frame(rows: list[dict], columns=None) -> pd.DataFrame:
    columns = columns or COLUMNS
    return pd.DataFrame([{c: r.get(c) for c in columns} for r in rows], columns=columns)


def internal_file(paths: Paths) -> Path:
    """The list with its headlines, for the GUIs only: under var/ (proc/ before 2026-11-02n), never uploaded."""
    return sip_night(paths.root) / 'sip_daytrade_top10_night_full.csv'


def news_signal(r: dict) -> str:
    """The news cell of the internal views (GUIs): the rating and the catalyst type. Never on a public page."""
    rating = r.get('News_Hot_Rating')
    if not rating:
        return esc(r.get('Sources') or '')
    rule = str(r.get('News_Hot_Rule') or '')
    rule = '' if rule.startswith('no rule') else rule
    return f"news: {esc(rating)}" + (f" ({esc(rule)})" if rule else '')


# ------------------------------------------------------------------------------------- quotes history
def history_file(paths: Paths, evening: datetime.date) -> Path:
    return sip_night(paths.root) / f"{evening.isoformat()}.jsonl"


def record_quotes(paths: Paths, rows: list[dict], now: datetime.datetime) -> None:
    """Appends this pass's overnight quotes (and each pick's 8 PM base) to the evening's history."""
    pts = {r['Ticker']: {'q': r.get('Night_Last'), 'base': r.get('AH_Last')} for r in rows if r.get('Night_Last')}
    if not pts:
        return
    path = history_file(paths, evening_of(now))
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, 'a', encoding='utf-8') as f:
        f.write(json.dumps({'time': eastern(now).isoformat(timespec='seconds'), 'quotes': pts}) + '\n')
    keep = (evening_of(now) - datetime.timedelta(days=HISTORY_DAYS)).isoformat()
    for old in path.parent.glob('????-??-??.jsonl'):
        if old.stem < keep:
            old.unlink()


def load_history(paths: Paths, evening: datetime.date) -> list[dict]:
    try:
        lines = history_file(paths, evening).read_text(encoding='utf-8').splitlines()
    except OSError:
        return []
    out = []
    for line in lines:
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out


def night_minute(t: datetime.datetime) -> float:
    """Minutes since 20:00 of the evening (0-480)."""
    m = t.hour * 60 + t.minute + t.second / 60
    return m - START_MIN if m >= START_MIN else m + (24 * 60 - START_MIN)


# ---------------------------------------------------------------------------------------------- chart
def chart(rows: list[dict], history: list[dict], path: Path, now: datetime.datetime, dpi: int = 110):
    """The overnight list on the session charts' renderer (charts.session_timeline, 20:00-04:00 across midnight):
    one row per pick, its move since the 8 PM close and buy / Target 1 levels at the right, the 'now' dot coloured
    by the move over tonight's passes. No news text (public)."""
    from .charts import session_timeline
    if not rows:
        return None
    out = []
    for r in rows:
        t, moves = r['Ticker'], []
        for h in history:
            p = (h.get('quotes') or {}).get(t)
            if p and p.get('q') and p.get('base'):
                moves.append(p['q'] / p['base'] - 1)
        drift = moves[-1] - moves[0] if len(moves) > 1 else (moves[-1] if moves else 0.0)
        levels = ' > '.join(_px(r.get(k)) for k in ('Buy_Start', 'Sell_Target_1') if _px(r.get(k)))
        if _px(r.get('Stop_Exit')):
            levels += f"{', ' if levels else ''}stop {_px(r.get('Stop_Exit'))}"
        out.append({'Ticker': t, 'DT_Rank': r.get('DT_Rank'), 'Session_Day': r.get('Session_Day'),
                    'Session_Move': moves[-1] if moves else r.get('Session_Move'), 'Entry_State': levels,
                    'Intraday_Trend': 'Bullish' if drift > 0.005 else 'Bearish' if drift < -0.005 else 'Sideways',
                    'Buy_Start': r.get('Buy_Start'), 'Stop_Exit': r.get('Stop_Exit'),
                    'Sell_Target_1': r.get('Sell_Target_1'), 'Night_Last': r.get('Night_Last')})
    return session_timeline(out, path, now, 'night', dpi)


# ----------------------------------------------------------------------------------------------- page
def _pct(v):
    return '' if v is None or (isinstance(v, float) and np.isnan(v)) else f"{100 * v:+.1f}%"


def _px(v):
    v = _f(v)
    return '' if v is None else (f"{v:.2f}" if v >= 1 else f"{v:.4f}")


def render(rows: list[dict], now: datetime.datetime, generated: str) -> str:
    day = session_day(now)
    head = (f'<h2 style="margin-top:22px">Overnight top {len(rows) or 10} for the night before '
            f'{day:%a %b} {day.day} (8:00 PM - 4:00 AM ET)</h2>')
    note = ('<p class="osa-small osa-muted">Overnight trading (the 24-hour market from 8 PM to 4 AM ET) works only '
            'with limit orders, at brokers that offer it, and only for the stocks they list for it: this list keeps '
            'stocks with an overnight session. Volume is very thin and spreads wide; size small and never chase. '
            'Every pick passed the technical check (above its 8 PM close and holding it, not overextended against its '
            'average daily range, RSI not overheated, daily trend not bearish).</p>')
    if not rows:
        return head + note + '<p class="osa-muted">No overnight setups yet tonight.</p>'
    fig = ('<figure class="osa-dt-summary"><img class="osa-zoom" src="charts/sip_daytrade_summary_night.png" '
           'alt="Overnight moves since 8 PM"></figure>')
    trs = []
    for r in rows:
        trs.append('<tr>' + ''.join(f'<td>{c}</td>' for c in (
            r['DT_Rank'], f"<strong>{esc(r['Ticker'])}</strong>",
            esc(r.get('Tech_Reasons') or '') + (f" ({esc(r['Tech_Passed'])})" if r.get('Tech_Passed') else ''),
            _px(r.get('Reference_Price')), _pct(r.get('Session_Move')), _px(r.get('Buy_Start')),
            _px(r.get('Stop_Exit')), _px(r.get('Sell_Target_1')), _px(r.get('Sell_Target_2')))) + '</tr>')
    table = ('<div class="osa-table-wrap"><table class="osa-table"><thead><tr><th>#</th><th>Ticker</th>'
             '<th>Technical reasons</th><th>Price</th><th>Move</th><th>Buy</th><th>Stop</th>'
             '<th>Target 1</th><th>Target 2</th></tr></thead><tbody>' + ''.join(trs) + '</tbody></table></div>')
    rules = ('<p class="osa-small">Exits: sell with a limit order at or just under the bid if it trades below the stop '
             '(stop orders do not trigger overnight); after Target 2 raise your exit to your cost; be out by 4 AM or '
             'carry it into the pre-market with a stop.</p>')
    return head + note + fig + table + rules + f'\n<p class="osa-small osa-muted">Updated {esc(generated)}.</p>'


# ----------------------------------------------------------------------------------------------- write
def write(paths: Paths, rows: list[dict], now: datetime.datetime, settings: Settings) -> None:
    stamp = eastern(now).strftime(FILE_STAMP_FORMAT)
    frame = to_frame(rows)
    paths.reports.mkdir(parents=True, exist_ok=True)
    (paths.archive).mkdir(parents=True, exist_ok=True)
    atomic_write_csv(frame.round(4), paths.reports / 'sip_daytrade_top10_night.csv')
    atomic_write_csv(frame.round(4), paths.archive / f'sip_daytrade_top10_night_{stamp}.csv')
    internal_file(paths).parent.mkdir(parents=True, exist_ok=True)
    atomic_write_csv(to_frame(rows, INTERNAL_COLUMNS).round(4), internal_file(paths))
    record_quotes(paths, rows, now)
    try:
        out = chart(rows, load_history(paths, evening_of(now)), paths.charts / 'sip_daytrade_summary_night.png', now,
                    getattr(settings, 'chart_dpi', 110))
        if out is not None:
            (paths.archive / 'charts').mkdir(parents=True, exist_ok=True)
            import shutil
            shutil.copy2(out, paths.archive / 'charts' / f"sip_daytrade_summary_night_{stamp}.png")
    except Exception as error:      # noqa: BLE001 - a chart is never worth failing the list
        log.warning("night chart failed: %s", error)
    generated = eastern(now).strftime('%a %b %d, %Y %I:%M %p ET')
    atomic_write_text(paths.reports / 'sip_daytrade_night.inc.html',
                      run_stamp('night', now) + fragment('sip', render(rows, now, generated)))
    try:                                        # the open website's copy: no prices (public.py)
        from . import public
        if public.enabled():
            public.write_one(paths.reports, 'night', [dict(r) for r in rows], session_day(now), generated,
                             run_stamp('night', now), paths.root / 'var' / public.STATUS_FILE)
    except Exception as error:      # noqa: BLE001 - the full list is written; the public copy waits for the next run
        log.warning("public night list not written: %s", error)
    log.info("night list: %d picks written (sip_daytrade_top10_night.csv)", len(rows))


def run(paths: Paths, settings: Settings, provider, now: datetime.datetime, repo: Path, force: bool = False,
        runner=None) -> int:
    """One pass; 0 = written, 1 = outside the night (nothing written unless force)."""
    if not force and not in_night(now):
        log.info("night list: not a night session now (20:00-04:00, Sunday-Thursday evenings)")
        return 1
    rows = build(paths, settings, provider, now, repo, runner=runner)
    write(paths, rows, now, settings)
    return 0


def main(argv=None) -> int:
    import argparse

    from .logsetup import setup_logging
    from .marketdata import make_provider
    p = argparse.ArgumentParser(description='The SIP overnight list (20:00-04:00 ET)')
    p.add_argument('--data-dir', default=os.environ.get('OSA_DATA') or str(Path.home() / 'osa_data'))
    p.add_argument('--force', action='store_true', help='write it outside the night session too')
    p.add_argument('--log-level', default='INFO')
    args = p.parse_args(argv)
    paths = Paths(Path(args.data_dir))
    setup_logging(paths.logs, 'night_list_' + datetime.datetime.now().strftime(FILE_STAMP_FORMAT),
                  console_level=args.log_level)
    settings = Settings()
    repo = Path(os.environ.get('OSA_PUBLIC_REPO') or Path(__file__).resolve().parents[3])
    provider = make_provider(request_delay=0.5)
    now = datetime.datetime.now(datetime.timezone.utc)
    rc = run(paths, settings, provider, now, repo, force=args.force)
    fetches = getattr(provider, 'fetches', None)
    if callable(fetches):
        log.info("market data: %s", ', '.join(f"{k} {v}" for k, v in sorted(fetches().items())) or 'none')
    return 0 if rc in (0, 1) else rc
