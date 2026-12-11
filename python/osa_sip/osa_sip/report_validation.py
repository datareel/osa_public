# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
HTML for the validation and confidence pages (include fragments for the website and stand-alone
pages for opening from disk). Styled by osa_sip.css.
"""

from __future__ import annotations

from .htmlkit import TABLE_SCRIPT, badge, crumbs, esc, fragment, num, pct, sortable_table

VALIDATION_TITLE = 'Day trade validation'
VALIDATION_DESCRIPTION = ('What the trader would have done with the previous day trade lists (a replay of the paper '
                          'trader), and a fixed-share check of each top 10 pick')
CONFIDENCE_TITLE = 'Day trade confidence'
CONFIDENCE_DESCRIPTION = 'Confidence in the SIP day trade model from its validated results, patterns learned and plans'

OUTCOME_BADGE = {'Win': 'osa-buy', 'Loss': 'osa-sell', 'Loss (stopped)': 'osa-sell', 'Breakeven': 'osa-warn',
                 'No entry': '', 'No result': ''}

RESULT_COLUMNS = [
    ('DT_Rank', '#', 'int'), ('Ticker', 'Ticker', 'text'), ('Day_Trade_Score', 'Score', 'int'),
    ('Collapse_Risk', 'Risk', 'badge'), ('Outcome', 'Outcome', 'badge'), ('Net_Pct', 'Net %', 'spct'),
    ('Net_Dollars', 'Net $ (1000 sh)', 'money'), ('Shares_Filled', 'Shares', 'int'),
    ('Average_Entry', 'Avg entry', 'money'), ('Targets_Hit', 'Targets', 'int'), ('Max_Up_Pct', 'Max up', 'spct'),
    ('Max_Down_Pct', 'Max down', 'spct'), ('Exit_Reason', 'Exit', 'text'),
    ('Trader_Net', 'Trader $', 'money'), ('Trader_Result', 'Trader', 'text'),
]
TRADER_TABLE = [
    ('Ticker', 'Ticker', 'text'), ('Session', 'Session', 'text'), ('Entry', 'Entry', 'text'),
    ('Exit_Mode', 'Exit mode', 'text'), ('Result', 'Result', 'text'), ('Net', 'Net $', 'money'),
    ('Net_Pct', 'Net %', 'spct'), ('Shares', 'Shares', 'int'), ('Cost', 'Cost', 'money'),
    ('Avg_Buy', 'Avg buy', 'money'), ('Avg_Sell', 'Avg sell', 'money'), ('Exits', 'Exits', 'text'),
]


# The open website's copies (public=True; vendor data review 2026-11-04): results in % and counts only, never an
# entry / buy / sell price, a cost or a dollar amount on a fixed share count (they give the prices back).
PUBLIC_DROP = {'Net_Dollars', 'Shares_Filled', 'Average_Entry', 'Trader_Net', 'Net', 'Shares', 'Cost', 'Avg_Buy',
               'Avg_Sell', 'Exits', 'Entry'}


def _public_cols(cols, public: bool):
    return [c for c in cols if not (public and c[0] in PUBLIC_DROP)]


def _money(value) -> str:
    v = num(value)
    return '&ndash;' if v is None else f"{v:,.2f}"


def _trader_section(replay, public: bool = False) -> str:
    """The trader replay: the day's net as the paper trader would have traded it, and its trades."""
    if replay is None:
        return ''
    t = replay.total or {}
    net = t.get('Net') or 0.0
    cls = 'osa-up' if net > 0 else 'osa-down' if net < 0 else ''
    wr = pct(t.get('Win_Rate'), 0) if t.get('Win_Rate') is not None else '&ndash;'
    stat_badges = (badge(f"{t.get('Trades', 0)} trades", '') + badge(f"{t.get('Wins', 0)} wins", 'osa-buy')
                   + badge(f"win rate {wr}", '') + badge(f"{t.get('Orders', 0)} orders", ''))
    note = f'<p class="osa-note">{esc(t["Note"])}.</p>' if t.get('Note') else ''
    return f"""<h2>Trader replay</h2>
<p class="osa-sub">The paper trader run again over the day, every 5 minute cycle from 4:00 to the 19:50 flatten, with
its own settings: dollar position sizing, the position and exposure caps, the refusal checks, the pre-market and
after-hours sessions and the end of day flatten. Each cycle reads the lists that had been written by then and the bars
that had closed; orders fill against the bars after them. No fees.</p>
<div class="osa-stats">{stat_badges}
{'' if public else f'<span class="osa-dt-total {cls}">Trader replay net: {_money(net)}</span>'}</div>
{sortable_table('osa-val-trader', _public_cols(TRADER_TABLE, public), replay.trades, 'Net_Pct' if public else 'Net', search=False,
                empty='The trader would not have traded this day.')}
{note}"""


def _fills_section(fills: dict | None) -> str:
    """The day's fill check (broker/fillcheck.py) for each mode that traded: paper (and live)."""
    if not fills:
        return ''
    from .broker.report import FILL_TABLE
    out = []
    for mode, rows in fills.items():
        suspect = [r for r in rows if r.get('Suspect')]
        gap = sum(r.get('Gap_Dollars') or 0 for r in rows)
        out.append(f"""<h3>{esc(mode.title())} fills: {len(rows)} checked, {len(suspect)} suspect, gap {_money(gap)}</h3>
{sortable_table(f'osa-val-fills-{mode}', FILL_TABLE, suspect, 'Seen', descending=False, search=False,
                empty='No suspect fills.')}""")
    return f"""<h2>Fill check</h2>
<p class="osa-sub">The broker's fills of the day against the 5 minute bars: a limit filled through its price, a fill
outside the bars' range, or one seen more than 15 minutes after the price went through, is suspect.</p>
{''.join(out)}"""


def render_validation(day, rows: list[dict], total: dict, shares: int, generated: str, missing=None,
                      replay=None, public: bool = False, fills: dict | None = None) -> str:
    """One day's validation as an include fragment: the trader replay first (when it ran), then the
    fixed-share check of each top 10 pick."""
    missing = missing or []
    wr = pct(total.get('win_rate'), 0) if total.get('win_rate') is not None else '&ndash;'
    net = _money(total.get('net_dollars'))
    cls = 'osa-up' if (total.get('net_dollars') or 0) > 0 else 'osa-down' if (total.get('net_dollars') or 0) < 0 else ''
    for r in rows:
        r['Outcome_cls'] = OUTCOME_BADGE.get(r.get('Outcome'), '')
    stat_badges = (badge(f"{total.get('taken', 0)} of {total.get('picks', 0)} traded", '')
                   + badge(f"{total.get('wins', 0)} wins", 'osa-buy')
                   + badge(f"win rate {wr}", ''))
    columns = RESULT_COLUMNS if replay is not None else [c for c in RESULT_COLUMNS if not c[0].startswith('Trader_')]
    columns = _public_cols(columns, public)
    plan_head = (f"<h2>Plan check: {shares:,} shares a pick</h2>" if replay is not None else '')
    body = f"""{crumbs(('Day trade', '../reports/sip_report.inc.html'), (VALIDATION_TITLE, None))}
<h1>{esc(VALIDATION_TITLE)} &mdash; {esc(str(day))}</h1>
{_trader_section(replay, public)}
{'' if public else _fills_section(fills)}
{plan_head}
<p class="osa-sub">What the day trade top 10 for {esc(str(day))} (the list made before the open) would have returned,
trading a fixed {shares:,} shares per pick to the plan from the 9:30 bar: buy on the dips, sell a quarter at each target,
break-even stop after Target 2, close the rest at the bell. A check of the plan levels, not of the trader: a fixed share
count weighs a high-priced stock far more than a cheap one. No fees or slippage. Updated {esc(generated)}</p>
<div class="osa-stats">{stat_badges}
{'' if public else f'<span class="osa-dt-total {cls}">Net on {shares:,} shares each: {net}</span>'}</div>
{sortable_table('osa-val', columns, rows, 'DT_Rank', descending=False, search=False,
                empty='No validated trades for this day.', detail=('Why', 'Why'))}
{f'<p class="osa-note">No intraday data for: {esc(", ".join(missing))}.</p>' if missing else ''}
<p class="osa-note">Net % is on the shares that actually filled; a pick only trades if the price dipped to the start
position. "No entry" means it never dipped. A bar that touches both the stop and a target counts as the stop
(pessimistic). This is an estimate from past 5 minute bars, not financial advice.</p>
{TABLE_SCRIPT}"""
    return fragment('validation', body)


def _rate_table(table_id: str, label: str, rows: list[dict]) -> str:
    cols = [(label, label, 'text'), ('Trades', 'Trades', 'int'), ('Win rate', 'Win rate', 'pct'),
            ('Avg win', 'Avg win', 'spct'), ('Avg loss', 'Avg loss', 'spct')]
    records = [{label: r['group'], 'Trades': r['taken'], 'Win rate': r['win_rate'], 'Avg win': r['avg_win'],
                'Avg loss': r['avg_loss']} for r in rows]
    return sortable_table(table_id, cols, records, 'Trades', search=False, empty='No data yet.')


def render_confidence(model: dict, generated: str) -> str:
    """The confidence model as an include fragment."""
    c = model['confidence']
    o = model['overall']
    score = num(c['score']) or 0
    calib = [{'Score band': r['band'], 'Trades': r['taken'], 'Win rate': r['win_rate'], 'Avg result': r['expectancy']}
             for r in model['calibration']]
    calib_cols = [('Score band', 'Score band', 'text'), ('Trades', 'Trades', 'int'), ('Win rate', 'Win rate', 'pct'),
                  ('Avg result', 'Avg result', 'spct')]
    plans = ''.join(f'<li>{esc(p)}</li>' for p in model['plans'])
    hero = f"""<section class="osa-hero">
<div>
<h1>{esc(CONFIDENCE_TITLE)}</h1>
<div class="osa-badges">{badge(c['label'], 'osa-buy' if score >= 45 else 'osa-warn' if score >= 20 else 'osa-sell',
                               True)}</div>
<p class="osa-why">{esc(c['basis'])}. Over {model['days']} session(s)
{f"({esc(str(model['first_day']))} to {esc(str(model['last_day']))})" if model['first_day'] else ''},
{o['taken']} trades taken, win rate {pct(o['win_rate'], 0) if o['win_rate'] is not None else '&ndash;'},
average result {pct(o['expectancy'], 1, signed=True) if o['expectancy'] is not None else '&ndash;'} per trade.</p>
</div>
<div class="osa-hero-side">
<div class="osa-ring" style="--p:{score:.0f}" title="Confidence 0-100">
<div><b>{score:.0f}</b><span>confidence</span></div></div>
<span class="osa-muted">Updated {esc(generated)}</span>
</div></section>"""
    body = f"""{crumbs(('Day trade', '../reports/sip_report.inc.html'), (CONFIDENCE_TITLE, None))}
{hero}
<div class="osa-grid">
<section class="osa-card"><h2>Overall</h2><dl class="osa-kv">
<dt>Trades taken</dt><dd>{o['taken']} of {o['picks']}</dd>
<dt>Win rate</dt><dd>{pct(o['win_rate'], 0) if o['win_rate'] is not None else '&ndash;'}</dd>
<dt>Average win</dt><dd>{pct(o['avg_win'], 1, signed=True) if o['avg_win'] is not None else '&ndash;'}</dd>
<dt>Average loss</dt><dd>{pct(o['avg_loss'], 1, signed=True) if o['avg_loss'] is not None else '&ndash;'}</dd>
<dt>Expectancy / trade</dt><dd>{pct(o['expectancy'], 2, signed=True) if o['expectancy'] is not None else '&ndash;'}</dd>
<dt>Average $ / trade</dt><dd>{_money(o['avg_dollars'])}</dd>
</dl></section>
<section class="osa-card"><h2>Score calibration</h2>
<p class="osa-small">Does a higher day trade score really win more often?</p>
{sortable_table('osa-calib', calib_cols, calib, 'Score band', descending=False, search=False, empty='No data yet.')}
</section>
</div>
<h2 style="margin-top:22px">Patterns learned</h2>
<div class="osa-grid">
<section class="osa-card"><h2>By collapse risk</h2>{_rate_table('osa-pat-risk', 'Collapse risk', model['patterns']['collapse_risk'])}</section>
<section class="osa-card"><h2>Warning vs none</h2>{_rate_table('osa-pat-warn', 'Group', model['patterns']['warning'])}</section>
<section class="osa-card"><h2>By session</h2>{_rate_table('osa-pat-sess', 'Session', model['patterns']['session'])}</section>
<section class="osa-card"><h2>Earnings in play</h2>{_rate_table('osa-pat-earn', 'Group', model['patterns']['earnings'])}</section>
</div>
<section class="osa-card osa-wide" style="margin-top:16px"><h2>Plan to maximize gains and minimize losses</h2>
<ul class="osa-dt-rules">{plans}</ul></section>
<p class="osa-note">Rules based and explainable: every number comes from the recorded results of past day trade lists.
A higher day trade score should win more often and the stop should cap the losses; the plans above say what the
results suggest changing. Not financial advice.</p>
{TABLE_SCRIPT}"""
    return fragment('confidence', body)


SESSIONS_TITLE = 'Session scores'
SESSIONS_DESCRIPTION = ('How the day trade lists did in the pre-market, the day session and after hours, '
                        'and combined, updated through the day')
STATUS_BADGE = {'final': ('Final', 'osa-buy'), 'live': ('Live', 'osa-warn'), 'waiting': ('Not started', ''),
                'no list': ('No list', '')}


def _score_card(s: dict, shares: int, public: bool = False) -> str:
    """One session's (or the combined) score card."""
    label, cls = STATUS_BADGE.get(s.get('status'), (s.get('status') or '', ''))
    score = num(s.get('score'))
    if score is None:
        ring = '<div class="osa-ring" style="--p:0" title="Score 0-100"><div><b>&ndash;</b><span>score</span></div></div>'
    else:
        ring = (f'<div class="osa-ring" style="--p:{score:.0f}" title="Score 0-100"><div><b>{score:.0f}</b>'
                f'<span>score</span></div></div>')
    if s.get('status') == 'waiting':
        basis = 'The session has not started yet.'
    elif not s.get('picks'):
        basis = 'No list was made for this session.' if s.get('status') == 'no list' else 'No list for this session yet.'
    elif not s.get('taken'):
        basis = f"{s['picks']} picks, none traded yet: no price dipped to its start position."
    else:
        def n(count, word):
            return f"{count} {word}{'' if count == 1 else 's'}"
        basis = (f"{n(s['wins'], 'win')} in {n(s['taken'], 'trade')} from {n(s['picks'], 'pick')}"
                 f"{' (so far)' if s.get('status') == 'live' else ''}.")
    since = f"<dt>List from</dt><dd style='white-space:nowrap'>{esc(s['list_time'])} ET</dd>" if s.get('list_time') else ''
    return f"""<section class="osa-card"><h2>{esc(s.get('label', ''))} {badge(label, cls)}</h2>
<div style="display:flex;gap:16px;align-items:center;flex-wrap:wrap">{ring}
<p class="osa-small" style="flex:1;min-width:140px">{esc(basis)}</p></div>
<dl class="osa-kv">
<dt>Picks / traded</dt><dd>{s.get('picks') or 0} / {s.get('taken') or 0}</dd>
<dt>Win rate</dt><dd>{pct(s.get('win_rate'), 0) if s.get('win_rate') is not None else '&ndash;'}</dd>
<dt>Average result</dt><dd>{pct(s.get('avg_result'), 1, signed=True) if s.get('avg_result') is not None else '&ndash;'}</dd>
{'' if public else f"<dt>Net, {shares:,} sh</dt><dd>{_money(s.get('net_dollars')) if s.get('taken') else '&ndash;'}</dd>"}
{since}</dl></section>"""


def render_session_scores(store: dict, averages: dict, generated: str, public: bool = False) -> str:
    """Today's (the newest day's) session scores with the history of the last days, as an include fragment."""
    shares = store.get('shares') or 1000
    days = sorted(store.get('days', {}), reverse=True)
    if not days:
        body = f"""<h2 id="session-scores">{esc(SESSIONS_TITLE)}</h2>
<p class="osa-muted">No session has been scored yet. The scores start with the first pre-market list of a trading day.</p>"""
        return fragment('sessions', body)
    latest = store['days'][days[0]]
    sessions = latest.get('sessions', {})
    cards = ''.join(_score_card(sessions[p], shares, public) for p in ('night', 'pre', 'regular', 'post') if p in sessions)
    cards += _score_card(latest.get('combined', {}), shares, public)

    def cell(s):
        if not s:
            return None, ''
        if s.get('status') == 'waiting':
            return None, 'not started'
        trades = f"{s.get('taken') or 0} of {s.get('picks') or 0}" if s.get('picks') else 'no list'
        if s.get('status') == 'live':
            trades += ' (live)'
        return s.get('score'), trades

    rows = []
    for d in days[:10]:
        rec = store['days'][d]
        row = {'Day': d}
        for key, s in [(p, rec.get('sessions', {}).get(p)) for p in ('night', 'pre', 'regular', 'post')] + \
                [('day', rec.get('combined'))]:
            row[f'{key}_score'], row[f'{key}_trades'] = cell(s)
        rows.append(row)
    cols = [('Day', 'Day', 'date')]
    for key, label in (('night', 'Overnight'), ('pre', 'Pre-market'), ('regular', 'Day'), ('post', 'After-hours'), ('day', 'Combined')):
        cols += [(f'{key}_score', label, 'score'), (f'{key}_trades', 'Traded', 'text')]
    avg = ''.join(
        f"<dt>{esc(label)}</dt><dd>{averages[k]['avg_score']:.0f} over {averages[k]['days']} day(s), "
        f"{averages[k]['taken']} trades</dd>" if averages.get(k, {}).get('avg_score') is not None else
        f"<dt>{esc(label)}</dt><dd>&ndash;</dd>"
        for k, label in (('night', 'Overnight'), ('pre', 'Pre-market'), ('regular', 'Day'), ('post', 'After-hours'), ('day', 'Combined')))
    body = f"""<h2 id="session-scores">{esc(SESSIONS_TITLE)} &mdash; {esc(days[0])}</h2>
<p class="osa-sub">How each session's day trade list is doing, replayed to the plan on that session's own 5 minute
bars at a fixed {shares:,} shares a pick. Updated every hour; a session's score is final once the session has ended
and does not change after that. Updated {esc(generated)}</p>
<div class="osa-grid" style="grid-template-columns:repeat(auto-fit,minmax(230px,1fr))">{cards}</div>
<section class="osa-card osa-wide" style="margin-top:16px"><h2>Last {min(len(days), 10)} trading day(s)</h2>
{sortable_table('osa-sess-hist', cols, rows, 'Day', search=False, empty='No days scored yet.')}
<h2 style="margin-top:16px">Average final score</h2>
<p class="osa-small">Over the days shown, final sessions only, so one bad session is seen next to the others.</p>
<dl class="osa-kv" style="max-width:520px">{avg}</dl></section>
<p class="osa-note">Each score is 0-100: up to 55 for the win rate (60% or better scores full), up to 30 for the average
result per trade (+1.5% or better), up to 15 for how often a trade reached Target 1 (60% or better). The combined
score pools every trade of the day, so a session with more trades counts for more. The pre-market and after-hours
lists are replayed from the time their first list of the session was made, the day list from the 9:30 open; a live
session marks any open position at the last price. Few trades make a score shaky: read it with the trade count next
to it. An estimate from past bars with no fees or slippage, not financial advice.</p>
{TABLE_SCRIPT}"""
    return fragment('sessions', body)
