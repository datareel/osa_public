# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Public (derived-only) TAM / FAM top 10 fragment for the open website.

personal, 2026-11-04 (vendor data review): the public site may show only OSA's own analysis. The full page
(report.render_top: prices, facts from the market data and fundamentals, news headlines, the plan history with
prices, every analyzed stock) stays for the User Login area and the GUIs; Runner.write_top also writes
reports/<key>_top10_public.inc.html with, per pick:

  kept     rank, ticker, company name, OSA score, status / rating badges, the "now" action, the plan as
           PERCENTAGES from the top of the entry zone (zone width, average-down levels, sell points, stop) with
           the buy-by date, sell ETAs, time stop, max hold and reviews, sell warnings without numbers; closed plans
           as ticker, dates, result % and the reason; the scoreboard
  dropped  every price (current, entry zone, levels, issue price), model facts, market strip, news, plan history,
           Reasons, the every-analyzed-stock table

OSA_PUBLIC_FRAGMENTS=off skips it. Tests: python/osa_hold/tests/test_public.py.
"""

from __future__ import annotations

import os
import re

from . import plans as P
from .htmlkit import TABLE_SCRIPT, badge, crumbs, esc, fragment, num, sortable_table
from .report import CLOSED_COLUMNS, LEVEL_BADGE, RATING_BADGE, _scoreboard

_NUMBER = re.compile(r'\d+\.\d|\$\s*\d|\d{3,}')     # a price, a dollar amount or a big number (not "3 days")


def enabled() -> bool:
    return os.environ.get('OSA_PUBLIC_FRAGMENTS', 'on').strip().lower() not in ('off', '0', 'no', 'false')


def clean(text) -> str:
    """'' when the text quotes a price or a vendor number."""
    text = str(text or '')
    return '' if _NUMBER.search(text) else text


def _rel(value, base) -> str:
    v, b = num(value), num(base)
    return '&ndash;' if v is None or not b else f'{v / b - 1:+.1%}'


def plan_grid(plan: dict) -> str:
    top = plan['entry_high']
    hit = ' <span class="osa-hp-hit">bought</span>'
    adds = ''.join(f"<li><b>{esc(a['label'])}: buy {a['weight']:.0%}</b> {_rel(a['price'], top)}"
                   f"{hit if a['filled'] else ''}</li>" for a in plan['adds'])
    sells = ''
    for t in plan['targets']:
        when = f"reached {P.fmt_time(t['hit'])}" if t['hit'] else f"around {P.fmt_time(t['eta'])}"
        sells += (f"<li><b>{esc(t['label'])}: sell {t['part']:.0%} of the holding</b> {_rel(t['price'], top)}"
                  f"<span class=\"osa-hp-eta\">{esc(when)}</span></li>")
    entry = ('<span>Bought</span>' if any(e['kind'] == 'buy' for e in plan['events'])
             else f"<span>Buy by</span><em>{esc(P.fmt_time(plan['entry_by']))}</em>")
    stop_note = 'weekly close' if plan['stop_rule'] == 'weekly_close' else 'any trade'
    raised = ' (raised to break-even)' if plan['current_stop'] > plan['stop'] + 1e-12 else ''
    return f"""<div class="osa-dt-plan osa-hp-plan">
<div class="osa-dt-buy"><span>Entry: buy {plan['entry_weight']:.0%}</span><b>zone {_rel(plan['entry_low'], top)} to the top</b>
{entry}</div>
<div class="osa-dt-stop"><span>Stop ({stop_note}){raised}</span><b>{_rel(plan['current_stop'], top)}</b></div>
<div class="osa-hp-adds"><span>Average down (only before {esc(plan['targets'][0]['label'])})</span><ol>{adds}</ol></div>
<div class="osa-dt-sell"><span>Sell points</span><ol>{sells}</ol></div>
</div>"""


def times_html(plan: dict) -> str:
    items = [f"<li><span>Issued</span> {esc(P.fmt_time(plan['issued']))}</li>"]
    if plan.get('time_stop'):
        items.append(f"<li><span>Time stop</span> {esc(P.fmt_time(plan['time_stop']))}</li>")
    items.append(f"<li><span>Max hold</span> sell what is left by {esc(P.fmt_time(plan['max_hold']))}</li>")
    if plan.get('reviews'):
        items.append('<li><span>Reviews</span> ' + ', '.join(esc(P.fmt_time(t, True)) for t in plan['reviews']) + '</li>')
    return f'<ul class="osa-hp-times">{"".join(items)}</ul>'


def warn_html(items: list[dict]) -> str:
    lis = ''
    for w in sorted(items, key=lambda w: -P.LEVEL_RANK.get(w['level'], 0)):
        text = clean(w.get('text')) or {'SELL': 'Time to sell.', 'TRIM': 'Time to trim.'}.get(w['level'], 'Watch it.')
        since = f' <span class="osa-muted">since {esc(P.fmt_time(w["since"]))}</span>' if w.get('since') else ''
        lis += f"<li>{badge(w['level'], LEVEL_BADGE.get(w['level'], ''))} {esc(text)}{since}</li>"
    return f'<div class="osa-dt-warn osa-hp-warn"><b>Sell warnings</b><ul>{lis}</ul></div>' if lis else ''


def card(rank, row: dict | None, plan: dict | None, model) -> str:
    product = (row or {}).get('Product') or (plan or {}).get('product')
    name = (row or {}).get('Name') or (plan or {}).get('name') or ''
    score = num((row or {}).get('Score'))
    rating = (row or {}).get('Rating')
    status, todo = P.action(plan, (row or {}).get('Price')) if plan else (None, None)
    badges = (badge(status, P.STATUS_BADGE.get(status, '')) if status else '') + \
        (badge(rating, RATING_BADGE.get(rating, '')) if rating else '')
    score_html = (f'<span class="osa-dt-score" title="{esc(model.score_help)}"><small>{esc(model.card_label)}</small> '
                  f'{score:.0f}</span>') if score is not None else ''
    head_rank = f'<span class="osa-dt-rank">{esc(rank)}</span>' if rank != '' else ''
    if plan:
        now = clean(todo)
        body = ((f'<p class="osa-hp-now"><b>Now:</b> {esc(now)}</p>' if now else '')
                + plan_grid(plan) + times_html(plan) + warn_html(list(plan['warnings'].values())))
    else:
        body = f'<p class="osa-hp-now"><b>No entry plan</b> (rated {esc(rating or "n/a")})</p>'
    return f"""<div class="osa-card osa-dt osa-hp" id="osa-hp-{esc(product)}">
<div class="osa-dt-head">{head_rank}<h3>{esc(product)}</h3><span class="osa-muted osa-dt-company">{esc(name)}</span>
{score_html}</div>
<div class="osa-badges">{badges}</div>
{body}</div>"""


PUBLIC_SUMMARY = [('Rank', '#', 'int'), ('Product', 'Ticker', 'ticker'), ('Score', 'Score', 'score'),
                  ('Status', 'Now', 'badge'), ('Zone', 'Entry zone', 'text'), ('Entry_By', 'Buy by (ET)', 'text'),
                  ('Stop', 'Stop', 'text'), ('Sell_1', 'Sell 1', 'text'), ('Sell_1_ETA', 'Sell 1 around', 'text'),
                  ('Warning', 'Warning', 'wrap')]
PUBLIC_ANALYZED = [('Product', 'Ticker', 'ticker'), ('Score', 'Score', 'score'), ('Rating', 'Rating', 'badge'),
                   ('Top10', 'In the top 10', 'text')]


def summary_rows(items, start: int = 1) -> list[dict]:
    """The top 10 table without prices: the plan's zone, stop and Sell 1 as % from the top of the entry zone."""
    out = []
    for i, (row, plan) in enumerate(items, start=start):
        product = (row or {}).get('Product') or plan['product']
        rec = {'Rank': i, 'Product': product, 'href': f'#osa-hp-{product}', 'Score': num((row or {}).get('Score'))}
        if plan:
            status, _ = P.action(plan, (row or {}).get('Price'))
            top, first = plan['entry_high'], plan['targets'][0]
            warns = sorted(plan['warnings'].values(), key=lambda w: -P.LEVEL_RANK.get(w['level'], 0))
            worst = warns[0] if warns else None
            rec.update({'Status': status, 'Zone': f"{_rel(plan['entry_low'], top)} to the top",
                        'Entry_By': P.fmt_time(plan['entry_by'])[4:] if plan['status'] == 'WAITING' else 'bought',
                        'Stop': _rel(plan['current_stop'], top), 'Sell_1': _rel(first['price'], top),
                        'Sell_1_ETA': 'reached' if first['hit'] else P.fmt_time(first['eta'], True)[4:],
                        'Warning': (f"{worst['level']}: {clean(worst.get('text')) or 'see the card'}" if worst else '')})
        else:
            rec.update({'Status': (row or {}).get('Rating'), 'Warning': clean((row or {}).get('No_Plan'))})
        out.append(rec)
    return out


def render_top(model, picks, still, closed, generated: str, rows: dict | None = None) -> str:
    """The open site's top 10 page: the same sections as report.render_top (summary, cards, still open, closed,
    every analyzed stock) with OSA's own values only. Cards and tables never link to the ticker pages."""
    cards = ''.join(card(i, row, plan, model) for i, (row, plan) in enumerate(picks, start=1))
    still_cards = ''.join(card('', row, plan, model) for row, plan in still)
    closed_rows = [{'product': p['product'], 'issued_text': P.fmt_time(p['issued'])[4:],
                    'closed_text': P.fmt_time(p['closed'])[4:], 'status': p.get('status'),
                    'result_pct': p.get('result_pct'), 'close_reason': clean(p.get('close_reason'))}
                   for p in closed[:60]]
    top = {(row or {}).get('Product') or (plan or {}).get('product') for row, plan in picks}
    analyzed = sorted((rows or {}).values(), key=lambda r: (-(num(r.get('Score')) or 0), str(r.get('Product'))))
    all_rows = [{'Product': r.get('Product'), 'Score': num(r.get('Score')), 'Rating': r.get('Rating'),
                 'Top10': 'yes' if r.get('Product') in top else ''} for r in analyzed]
    still_html = (f'<h2 style="margin-top:22px">Still open from earlier lists</h2><p class="osa-sub">Plans that were '
                  f'bought while the stock was in the top 10. They stay here, with their sell points and warnings, '
                  f'until they close.</p><div class="osa-dt-grid osa-hp-grid">{still_cards}</div>') if still else ''
    intro = model.intro_html() if hasattr(model, 'intro_html') else ''
    notes = model.notes_html() if hasattr(model, 'notes_html') else ''
    body = f"""{crumbs((model.title, None))}
<h1>{esc(model.title)}</h1>
{intro}
<p class="osa-sub">Each plan's levels are shown as percentages from the top of its entry zone, with its dates. Prices
and charts are not shown here. Education and research only, not financial advice.</p>
<p class="osa-runinfo">Updated {esc(generated)} ET &middot; {len(rows or {})} stocks analyzed &middot; times are US Eastern</p>
<h2 style="margin-top:22px">Top {len(picks) or 10} {esc(model.noun)}</h2>
{sortable_table(f'osa-{model.key}-top', PUBLIC_SUMMARY, summary_rows(picks), 'Rank', descending=False, search=False,
                empty='No stock scored high enough for a plan this run.')}
<div class="osa-dt-grid osa-hp-grid">{cards}</div>
{still_html}
<h2 style="margin-top:22px">Closed plans</h2>
{_scoreboard(closed)}
{sortable_table(f'osa-{model.key}-closed', CLOSED_COLUMNS, closed_rows, 'closed_text', empty='No closed plans yet.')}
<h2 style="margin-top:22px">Every analyzed stock</h2>
{sortable_table(f'osa-{model.key}-all', PUBLIC_ANALYZED, all_rows, 'Score')}
{notes}
{TABLE_SCRIPT}"""
    return fragment(model.key, body, model.product, model.product_long)
