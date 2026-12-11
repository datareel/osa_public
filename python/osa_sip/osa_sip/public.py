# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Public (derived-only) SIP day trade fragments for the open website.

personal, 2026-11-04 (vendor data review): the public site may show only OSA's own analysis, never vendor data.
The full fragments (report.render_daytrade: prices, volume, float / short interest, headlines, charts) stay for
the User Login area and the GUIs; this module writes reports/sip_daytrade_<phase>_public.inc.html next to them
with, per pick:

  kept     rank, ticker, company name, day trade score, session badges, collapse risk, entry style, the
           learned time windows, warnings without numbers, and the plan as PERCENTAGES from the start
           position (add, stop, targets, risk, reward / risk)
  dropped  every price (reference, start, add, stop, targets, resistance), pre-market / after-hours change,
           relative volume, RSI, float, short interest, news tags and headlines, Reasons (they quote moves and
           volume), exit rules with prices, the per-pick and summary charts, live entry state notes

Never a price or a vendor value: test_public.py renders real rows and checks no price from the row and no
chart or headline reaches the fragment. OSA_PUBLIC_FRAGMENTS=off skips writing them.
"""

from __future__ import annotations

import json
import logging
import os
import re

from . import intraday
from .htmlkit import TABLE_SCRIPT, badge, esc, fragment, num, sortable_table

log = logging.getLogger(__name__)

RISK_BADGE = {'High': 'osa-sell', 'Moderate': 'osa-warn', 'Low': 'osa-buy'}
SESSION_HEADINGS = {'pre': ('Pre-market top', '4:00-9:30 AM ET'), 'regular': ('Day top', '9:30 AM-4:00 PM ET'),
                    'post': ('After-hours top', '4:00-8:00 PM ET'), 'night': ('Overnight top', '8:00 PM-4:00 AM ET')}
SESSION_BY = {'pre': '9:25 AM', 'regular': '3:55 PM', 'post': '7:55 PM', 'night': '4:00 AM'}
_DIGIT = re.compile(r'\d')


def enabled() -> bool:
    return os.environ.get('OSA_PUBLIC_FRAGMENTS', 'on').strip().lower() not in ('off', '0', 'no', 'false')


def _rel(value, base) -> float | None:
    v, b = num(value), num(base)
    return None if v is None or not b else v / b - 1


def _p(x: float | None, signed: bool = True) -> str:
    return '&ndash;' if x is None else (f'{x:+.1%}' if signed else f'{x:.1%}')


def plan_pct(r: dict) -> dict:
    """The plan as fractions of the start position (no prices)."""
    buy = r.get('Buy_Start')
    return {'add': _rel(r.get('Add_Price'), buy), 'stop': _rel(r.get('Stop_Exit'), buy),
            'targets': [_rel(r.get(f'Sell_Target_{i}'), buy) for i in range(1, 5)],
            'blend': _rel(r.get('Average_Entry'), buy)}


def public_rules(phase: str | None, p: dict) -> list[str]:
    stop, t2 = p['stop'], p['targets'][1]
    out = [f"EXIT the whole position if it trades {_p(-stop if stop is not None else None, False)} below the start "
           "price; never add below the stop."]
    if t2 is not None:
        out.append(f"After Target 2 ({_p(t2)}) move the stop up to your blended cost: never let a winner turn "
                   "into a loss.")
    if phase in ('pre', 'post'):
        out.append('Extended-hours trading is thin: limit orders only, a stop order does not trigger, so watch '
                   'the stop yourself. Size smaller than in the regular session.')
    out.append(f"It is a day trade: be out by {SESSION_BY.get(phase or 'regular', '3:55 PM')}, win or lose.")
    return out


def card(r: dict, phase: str | None = None, chart: str | None = None) -> str:
    name = esc(r.get('Ticker', ''))
    p = plan_pct(r)
    sessions = ''.join(badge(s, 'osa-buy') for s in r.get('Sessions') or [])
    if r.get('Gainer_Slot') is True:
        sessions = badge('Top ' + (r['Sessions'][0].lower() if r.get('Sessions') else 'session') + ' gainer',
                         'osa-buy') + sessions
    targets = ''.join(f'<li><b>{"Peak" if i == 3 else f"Target {i + 1}"}</b> {_p(t)}</li>'
                      for i, t in enumerate(p['targets']))
    risk = num(r.get('Risk_From_Average_Pct'))
    rr = num(r.get('Reward_Risk'))
    windows = ''.join(f'<div><span>{esc(label)}</span><b>{esc(r.get(key))}</b></div>'
                      for label, key in (('Low (buy)', 'Entry_Window'), ('High (peak)', 'Peak_Window'),
                                         ('Bounce (2nd high)', 'Bounce_Window')) if r.get(key))
    bs = intraday.buy_sell_windows(r)
    timing_note = (f"Buy the dip around <b>{esc(bs['Buy_Window'])}</b>, sell into the first high after it, around "
                   f"<b>{esc(bs['Sell_Window'])}</b>." if bs.get('Sell_Window') else '')
    timing = (f'<div class="osa-dt-timing">{windows}</div><p class="osa-small osa-dt-timing-note">'
              f'{timing_note} Times learned from recent sessions.</p>') if windows else ''
    style = r.get('Entry_Style') or ''
    style_cls = {'Full size': 'osa-buy', 'Scale in': 'osa-warn', 'Hold off': 'osa-sell'}.get(style, '')
    style_html = f'<p class="osa-dt-style">{badge("Entry: " + style, style_cls)}</p>' if style else ''
    warns = [w for w in (r.get('Warnings') or []) if not _DIGIT.search(str(w))]
    warn_html = ('<div class="osa-dt-warn" role="alert"><b>Warning</b><ul>'
                 + ''.join(f'<li>{esc(w)}</li>' for w in warns) + '</ul></div>') if warns else ''
    rules = ''.join(f'<li>{x}</li>' for x in public_rules(phase, p))
    collapse = r.get('Collapse_Risk', '')
    return f"""<div class="osa-card osa-dt">
<div class="osa-dt-head"><span class="osa-dt-rank">{esc(r.get('DT_Rank', ''))}</span><h3>{name}</h3>
<span class="osa-muted osa-dt-company">{esc(r.get('Company') or '')}</span>
<span class="osa-dt-score" title="Day trade score 0-100">{num(r.get('Day_Trade_Score')) or 0:.0f}</span></div>
<div class="osa-badges">{sessions}{badge(f"Collapse risk {str(collapse).lower()}", RISK_BADGE.get(collapse, ''))}</div>
<div class="osa-dt-plan">
<div class="osa-dt-buy"><span>Start position</span><b>the start price</b>
<span>Add (cost remediation)</span><b>{_p(p['add'])}</b></div>
<div class="osa-dt-stop"><span>Stop / exit</span><b>{_p(p['stop'])}</b>
<span>Risk from blended cost {_p(risk, False) if risk is not None else '&ndash;'}</span></div>
<div class="osa-dt-sell"><span>Sell a quarter at each</span><ol>{targets}</ol></div>
</div>
{style_html}
{timing}
{warn_html}
{f'<figure class="osa-dt-chart"><img class="osa-zoom" src="charts/{esc(chart)}" alt="{name} plan in % from the start price" loading="lazy"></figure>' if chart else ''}
<ul class="osa-dt-rules">{rules}</ul>
<p class="osa-small">{f"Reward / risk {rr:.1f}" if rr is not None else ''}</p>
</div>"""


def render(keep: list[dict], day, phase: str | None, generated: str, charts: dict | None = None) -> str:
    """One session's public list (no prices, charts or headlines)."""
    name, hours = SESSION_HEADINGS.get(phase or 'regular', SESSION_HEADINGS['regular'])
    charts = charts or {}
    summary = (f'<figure class="osa-dt-summary"><img class="osa-zoom" src="charts/{esc(charts["summary"])}" '
               f'alt="{esc(name)} plan windows"></figure>\n') if charts.get('summary') else ''
    heading = f"{name} {len(keep) or 10} for {day:%a %b} {day.day} ({hours})"
    if not keep:
        body = f'<h2>{esc(heading)}</h2><p class="osa-muted">No day trade setups scored high enough.</p>'
    else:
        body = f"""<h2>{esc(heading)}</h2>
<p class="osa-sub">OSA's day trade picks for this session, best first, with the plan as percentages from your own
start price: add, stop and the four sell targets (sell a quarter at each). No prices are shown here: the
charts show the plan in %. Education and research only, not financial advice.</p>
{summary}<div class="osa-dt-grid">{''.join(card(r, phase, charts.get(str(r.get('Ticker')))) for r in keep)}</div>"""
    body += f'\n<p class="osa-small osa-muted">Updated {esc(generated)}.</p>'
    return fragment('sip', body)


# --- the C++ publish path (runner.publish_cpp): osa_sip_run writes the CSVs and the full fragments into the data
# folder, the Python run is the shadow, so the public copies are rendered from the published CSVs afterwards.

_STAMP = re.compile(r'^<!-- osa-sip-run phase=\w+ epoch=\d+ -->\n')
_PRICE_KEYS = ('Reference_Price', 'Buy_Start', 'Add_Price', 'Stop_Exit', 'Average_Entry', 'Resistance', 'Close',
               'Night_Last', 'AH_Last', 'Price', 'Entry', 'Stop', 'Target_1', 'Target_2', 'Prev_Close', 'Day_High',
               'Day_Low', 'EMA_9', 'EMA_20', 'VWAP_20', 'High_20', 'Low_20', 'High_52W', 'Low_52W', 'PSAR',
               'Sell_Target_1', 'Sell_Target_2', 'Sell_Target_3', 'Sell_Target_4')


def rows_from_csv(path) -> list[dict]:
    """A session list CSV (daytrade.to_frame: lists joined with '; ') back to rows for render()."""
    import math
    import pandas as pd
    rows = []
    for r in pd.read_csv(path).to_dict(orient='records'):
        r = {k: (None if isinstance(v, float) and math.isnan(v) else v) for k, v in r.items()}
        for k in ('Sessions', 'Warnings'):
            r[k] = [x.strip() for x in str(r[k]).split(';') if x.strip()] if r.get(k) else []
        if isinstance(r.get('Gainer_Slot'), str):
            r['Gainer_Slot'] = r['Gainer_Slot'].strip().lower() == 'true'
        rows.append(r)
    return rows


def price_leaks(rows: list[dict], html: str) -> list[str]:
    """Prices from the rows that appear in the html (the open site must never show one)."""
    return [f"{r.get('Ticker')} {k}" for r in rows for k in _PRICE_KEYS
            if isinstance(r.get(k), (int, float)) and r[k] >= 1 and f'{r[k]:.2f}' in html]


STATUS_FILE = 'osa_sip_public_status.json'      # $OSA_DATA/var: proc_check WARNs on a skipped list


def render_night(rows: list[dict], day, generated: str) -> str:
    """The overnight list (night_list.py rows) without prices: rank, ticker, OSA's technical check result, direction
    and the plan as percentages from the start price. No price, move, volume, RSI / ADR values or reasons text."""
    name, hours = SESSION_HEADINGS['night']
    head = f'<h2 style="margin-top:22px">{name} {len(rows) or 10} for the night before {day:%a %b} {day.day} ({hours})</h2>'
    note = ('<p class="osa-small osa-muted">Overnight trading (the 24-hour market from 8 PM to 4 AM ET) works only with '
            'limit orders, at brokers that offer it, and only for the stocks they list for it. Volume is very thin and '
            'spreads wide; size small and never chase. Levels are percentages from your own start price. Prices and '
            'charts are not shown here. Education and research only, not financial advice.</p>')
    if not rows:
        return head + note + '<p class="osa-muted">No overnight setups yet tonight.</p>'
    trs = []
    for r in rows:
        p = plan_pct(r)
        rr = num(r.get('Reward_Risk'))
        trs.append('<tr>' + ''.join(f'<td>{c}</td>' for c in (
            esc(r.get('DT_Rank', '')), f"<strong>{esc(r.get('Ticker', ''))}</strong>",
            esc(r.get('Tech_Passed') or ''), esc(r.get('Direction') or ''), _p(p['add']), _p(p['stop']),
            _p(p['targets'][0]), _p(p['targets'][1]), f'{rr:.1f}' if rr is not None else '&ndash;')) + '</tr>')
    table = ('<div class="osa-table-wrap"><table class="osa-table"><thead><tr><th>#</th><th>Ticker</th>'
             '<th>Technical check</th><th>Daily trend</th><th>Add</th><th>Stop</th><th>Target 1</th><th>Target 2</th>'
             '<th>Reward / risk</th></tr></thead><tbody>' + ''.join(trs) + '</tbody></table></div>')
    rules = ('<p class="osa-small">Exits: sell with a limit order at or just under the bid if it trades below the stop '
             '(stop orders do not trigger overnight); after Target 2 raise your exit to your cost; be out by 4 AM or '
             'carry it into the pre-market with a stop.</p>')
    return fragment('sip', head + note + table + rules + f'\n<p class="osa-small osa-muted">Updated {esc(generated)}.</p>')


def note_status(status_file, phase: str, leaks: list[str] | None) -> None:
    """Record a skipped (leaks) or written (None) public list for proc_check."""
    if status_file is None:
        return
    from pathlib import Path
    import datetime
    path = Path(status_file)
    try:
        state = json.loads(path.read_text()) if path.exists() else {}
    except (OSError, ValueError):
        state = {}
    now = datetime.datetime.now().isoformat(timespec='seconds')
    entry = state.get(phase, {})
    if leaks:
        entry.update(skipped=now, leaks=leaks[:10])
    else:
        entry.update(written=now)
        entry.pop('leaks', None)
        entry.pop('skipped', None)
    state[phase] = entry
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix('.tmp')
        tmp.write_text(json.dumps(state, indent=1))
        os.replace(tmp, path)
    except OSError as error:
        log.warning("public status not written: %s", error)


def write_one(reports, phase: str, rows: list[dict], day, generated: str, stamp: str = '', status_file=None,
              charts: dict | None = None) -> bool:
    """Write sip_daytrade_<phase>_public.inc.html unless it would show a price (then WARNING + status for proc_check)."""
    from pathlib import Path
    from .storage import atomic_write_text
    html = stamp + (render_night(rows, day, generated) if phase == 'night' else render(rows, day, phase, generated, charts))
    leaks = price_leaks(rows, html)
    if leaks:
        log.warning("public %s list skipped: price found (%s); the open site keeps the older list", phase,
                    ', '.join(leaks[:5]))
        note_status(status_file, phase, leaks)
        return False
    atomic_write_text(Path(reports) / f'sip_daytrade_{phase}_public.inc.html', html)
    note_status(status_file, phase, None)
    return True


def write_from_csv(reports, phases=('pre', 'regular', 'post', 'night'), generated: str | None = None,
                   status_file=None) -> list[str]:
    """sip_daytrade_<phase>_public.inc.html from each sip_daytrade_top10_<phase>.csv that is newer than its public
    copy, with the run stamp of the full fragment. A list whose html would show a price is not written."""
    import datetime
    from pathlib import Path
    reports, done = Path(reports), []
    for phase in phases:
        csv, out = reports / f'sip_daytrade_top10_{phase}.csv', reports / f'sip_daytrade_{phase}_public.inc.html'
        if not csv.exists() or (out.exists() and out.stat().st_mtime >= csv.stat().st_mtime):
            continue
        rows = rows_from_csv(csv)
        when = datetime.datetime.fromtimestamp(csv.stat().st_mtime)
        day = (datetime.date.fromisoformat(str(rows[0]['Session_Day'])[:10]) if rows and rows[0].get('Session_Day')
               else when.date())
        full = reports / f'sip_daytrade_{phase}.inc.html'
        m = _STAMP.match(full.read_text()[:200]) if full.exists() else None
        charts = {}
        if phase != 'night':
            try:
                from . import public_charts
                charts = public_charts.write(reports, phase, rows, when)
            except Exception as error:      # noqa: BLE001 - the list goes out without its charts
                log.warning("public %s charts failed: %s", phase, error)
        if write_one(reports, phase, rows, day, generated or when.strftime('%Y-%m-%d %H:%M:%S'),
                     m.group(0) if m else '', status_file, charts):
            done.append(phase)
    return done


# --- the Blended tab (sip_report_public.inc.html) and the gainers tabs (sip_movers_<phase>_public.inc.html) -----------

ANALYZED_COLUMNS = [('Rank', '#', 'int'), ('Ticker', 'Ticker', 'ticker'), ('Company', 'Company', 'text'),
                    ('SIP_Score', 'SIP score', 'score'), ('Action', 'Action', 'badge'), ('Direction', 'Direction', 'text'),
                    ('Activity_Score', 'Activity', 'score'), ('Setup_Score', 'Setup', 'score'),
                    ('Direction_Score', 'Direction score', 'score')]
GAINER_COLUMNS = [('Rank', '#', 'int'), ('Ticker', 'Ticker', 'ticker'), ('Company', 'Company', 'text'),
                  ('OSA_Score', 'OSA score', 'score'), ('Collapse_Risk', 'Collapse risk', 'text'),
                  ('Top10', 'In the top 10', 'text')]
GAINER_TITLES = {'pre': 'Pre-market gainers', 'regular': 'Intraday gainers', 'post': 'After-hours gainers'}
_SCREENED = re.compile(r'(\d[\d,]*) stocks pre-screened')


def _analyzed_rows(candidates: list[dict]) -> list[dict]:
    rows = sorted(candidates, key=lambda r: -(num(r.get('SIP_Score')) or 0))
    return [{'Rank': i, 'Ticker': r.get('Ticker'), 'Company': r.get('Company') or '', 'SIP_Score': num(r.get('SIP_Score')),
             'Action': r.get('Action') or '', 'Direction': r.get('Direction') or '',
             'Activity_Score': num(r.get('Activity_Score')), 'Setup_Score': num(r.get('Setup_Score')),
             'Direction_Score': num(r.get('Direction_Score'))} for i, r in enumerate(rows, start=1)]


def render_blended(daytrade: list[dict], candidates: list[dict], day, generated: str, screened: str = '',
                   charts: dict | None = None) -> str:
    """The full report's public copy: counts, the blended day trade list as cards and every analyzed stock with OSA's
    own scores only (no price, change, gap, volume, indicators, float, market cap)."""
    analyzed = _analyzed_rows(candidates)
    longs = sum(1 for r in candidates if str(r.get('Action') or '').lower().startswith('long'))
    shorts = sum(1 for r in candidates if str(r.get('Action') or '').lower().startswith('short'))
    pre = f'{esc(screened)} stocks pre-screened, ' if screened else ''
    charts = charts or {}
    cards = ''.join(card(r, None, charts.get(str(r.get('Ticker')))) for r in daytrade)
    summary = (f'<figure class="osa-dt-summary"><img class="osa-zoom" src="charts/{esc(charts["summary"])}" '
               f'alt="Day trade top 10 plan windows across the day"></figure>\n') if charts.get('summary') else ''
    body = f"""<h1>Stocks in play</h1>
<p class="osa-sub">Stocks traders are watching today, scored by OSA: activity, setup and direction. The day trade top 10
below is the list to trade; levels are percentages from your own start price. No prices are shown here.
Education and research only, not financial advice.</p>
<p class="osa-runinfo">Updated {esc(generated)} &middot; {pre}{len(candidates)} analyzed</p>
<div class="osa-badges">{badge(f"{longs} long watch", 'osa-buy')}{badge(f"{shorts} short watch", 'osa-sell')}{badge(f"{len(candidates)} analyzed")}</div>
<h2 style="margin-top:22px">Day trade top {len(daytrade) or 10} for {day:%a %b} {day.day}</h2>
{summary}<div class="osa-dt-grid">{cards or '<p class="osa-muted">No day trade setups scored high enough.</p>'}</div>
<h2 style="margin-top:22px">Every analyzed stock</h2>
{sortable_table('osa-sip-analyzed', ANALYZED_COLUMNS, analyzed, 'SIP_Score', empty='No stocks analyzed.')}
{TABLE_SCRIPT}"""
    return fragment('sip', body)


def gainer_rows(movers: list[dict], session: list[dict], candidates: list[dict]) -> list[dict]:
    """The screener's gainers that OSA analyzed, ranked by OSA's own score (the session list's day trade score, else
    the SIP score); no change, price, volume or market cap."""
    top = {r.get('Ticker'): r for r in session}
    cand = {r.get('Ticker'): r for r in candidates}
    rows = []
    for m in movers:
        t = m.get('Ticker')
        if t in top:
            score, risk, in_top = num(top[t].get('Day_Trade_Score')), top[t].get('Collapse_Risk') or '', 'yes'
        elif t in cand:
            score, risk, in_top = num(cand[t].get('SIP_Score')), '', 'no'
        else:
            continue
        rows.append({'Ticker': t, 'Company': m.get('Company') or (cand.get(t) or {}).get('Company') or '',
                     'OSA_Score': score, 'Collapse_Risk': risk, 'Top10': in_top})
    rows.sort(key=lambda r: -(r['OSA_Score'] or 0))
    for i, r in enumerate(rows, start=1):
        r['Rank'] = i
    return rows


def render_gainers(phase: str, rows: list[dict], generated: str) -> str:
    title = GAINER_TITLES.get(phase, 'Gainers')
    body = f"""<h2 style="margin-top:22px">{esc(title)}</h2>
<p class="osa-sub">This session's gainers that OSA analyzed, ranked by OSA's own score (a screen, not a buy list).
Prices, changes and volume are not shown here.</p>
{sortable_table(f'osa-sip-gainers-{phase}', GAINER_COLUMNS, rows, 'OSA_Score', search=False, empty='No analyzed gainers yet.')}
{TABLE_SCRIPT}
<p class="osa-small osa-muted">Updated {esc(generated)}.</p>"""
    return fragment('sip', body)


def _csv_rows(path):
    from pathlib import Path
    return rows_from_csv(path) if Path(path).exists() else []


def _stamp_of(path) -> str:
    from pathlib import Path
    path = Path(path)
    m = _STAMP.match(path.read_text()[:200]) if path.exists() else None
    return m.group(0) if m else ''


def _write_checked(path, html: str, rows: list[dict], what: str, status_file=None) -> bool:
    from .storage import atomic_write_text
    leaks = price_leaks(rows, html)
    if leaks:
        log.warning("public %s skipped: price found (%s); the open site keeps the older copy", what, ', '.join(leaks[:5]))
        note_status(status_file, what, leaks)
        return False
    atomic_write_text(path, html)
    note_status(status_file, what, None)
    return True


def write_report_pages(reports, generated: str | None = None, status_file=None) -> list[str]:
    """The Blended tab and the gainers tabs from the published CSVs (sip_daytrade_top10.csv, sip_candidates.csv,
    sip_movers_<phase>.csv, sip_daytrade_top10_<phase>.csv), each when its source is newer than its public copy."""
    import datetime
    from pathlib import Path
    reports, done = Path(reports), []
    cand_csv = reports / 'sip_candidates.csv'
    candidates = _csv_rows(cand_csv)
    out = reports / 'sip_report_public.inc.html'
    src = reports / 'sip_daytrade_top10.csv'
    if src.exists() and (not out.exists() or out.stat().st_mtime < max(src.stat().st_mtime,
                                                                          cand_csv.stat().st_mtime if cand_csv.exists() else 0)):
        dt = rows_from_csv(src)
        when = datetime.datetime.fromtimestamp(src.stat().st_mtime)
        day = (datetime.date.fromisoformat(str(dt[0]['Session_Day'])[:10]) if dt and dt[0].get('Session_Day')
               else when.date())
        full = reports / 'sip_report.inc.html'
        m = _SCREENED.search(full.read_text()) if full.exists() else None
        charts = {}
        try:
            from . import public_charts
            charts = public_charts.write(reports, 'blended', dt, when)
        except Exception as error:      # noqa: BLE001 - the page goes out without its charts
            log.warning("public blended charts failed: %s", error)
        html = render_blended(dt, candidates, day, generated or when.strftime('%Y-%m-%d %H:%M:%S'), m.group(1) if m else '',
                              charts)
        if _write_checked(out, html, dt + candidates, 'blended', status_file):
            done.append('blended')
    for phase in GAINER_TITLES:
        src, out = reports / f'sip_movers_{phase}.csv', reports / f'sip_movers_{phase}_public.inc.html'
        if not src.exists() or (out.exists() and out.stat().st_mtime >= src.stat().st_mtime):
            continue
        movers = rows_from_csv(src)
        rows = gainer_rows(movers, _csv_rows(reports / f'sip_daytrade_top10_{phase}.csv'), candidates)
        when = datetime.datetime.fromtimestamp(src.stat().st_mtime)
        html = _stamp_of(reports / f'sip_movers_{phase}.inc.html') + render_gainers(phase, rows,
                                                                                   generated or when.strftime('%Y-%m-%d %H:%M:%S'))
        if _write_checked(out, html, movers, f'gainers {phase}', status_file):
            done.append(f'gainers-{phase}')
    return done
