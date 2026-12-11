# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The TAM / FAM pages: the top 10 cards with each plan's entry, average-down levels, sell points with their
dates, stop, time limits and sell warnings; plans still open from earlier lists; closed plans with their
results; every analyzed stock. Watch list pages show the same for every stock of the list.

`links(ticker)` (from the run) gives each card its links to the stock's detailed OSA TAM technical report and
OSA FAM fundamentals report, as paths relative to the page, when those reports exist.
"""

from __future__ import annotations

from . import plans as P
from .htmlkit import TABLE_SCRIPT, badge, crumbs, esc, fragment, num, price, sortable_table

LEVEL_BADGE = {'WATCH': '', 'TRIM': 'osa-warn', 'SELL': 'osa-sell'}
RATING_BADGE = {'BUY': 'osa-buy', 'PULLBACK': 'osa-buy', 'ACCUMULATE': 'osa-buy', 'WATCH': 'osa-warn',
                'AVOID': 'osa-sell'}
CLOSED_COLUMNS = [('product', 'Ticker', 'ticker'), ('issued_text', 'Issued', 'text'), ('closed_text', 'Closed', 'text'),
                  ('status', 'Result', 'badge'), ('result_pct', 'Gain', 'spct'), ('close_reason', 'Why', 'wrap')]
SUMMARY_COLUMNS = [('Rank', '#', 'int'), ('Product', 'Ticker', 'ticker'), ('Score', 'Score', 'score'),
                   ('Status', 'Now', 'badge'), ('Price', 'Price', 'price'), ('Entry_Zone', 'Entry zone', 'text'),
                   ('Entry_By', 'Buy by (ET)', 'text'), ('Stop', 'Stop', 'price'), ('Sell_1', 'Sell 1', 'price'),
                   ('Sell_1_ETA', 'Sell 1 around', 'text'), ('Warning', 'Warning', 'wrap')]


def _gain(target, base) -> str:
    t, b = num(target), num(base)
    if t is None or not b:
        return ''
    cls = 'osa-up' if t >= b else 'osa-down'
    return f' <span class="{cls}">{t / b - 1:+.1%}</span>'


def _worst(plan: dict | None, warnings: list[dict]) -> dict | None:
    items = list((plan or {}).get('warnings', {}).values()) or warnings
    return max(items, key=lambda w: P.LEVEL_RANK.get(w['level'], 0), default=None)


def _warn_html(items: list[dict], heading: str) -> str:
    if not items:
        return ''
    items = sorted(items, key=lambda w: -P.LEVEL_RANK.get(w['level'], 0))
    lis = ''
    for w in items:
        since = f' <span class="osa-muted">since {esc(P.fmt_time(w["since"]))}</span>' if w.get('since') else ''
        lis += f"<li>{badge(w['level'], LEVEL_BADGE.get(w['level'], ''))} {esc(w['text'])}{since}</li>"
    calm = all(w['level'] == 'WATCH' for w in items)       # heads-ups only: not the red sell box
    cls = 'osa-hp-warn osa-hp-calm' if calm else 'osa-dt-warn osa-hp-warn'
    role = '' if calm else ' role="alert"'
    return f'<div class="{cls}"{role}><b>{esc(heading)}</b><ul>{lis}</ul></div>'


def plan_grid(plan: dict) -> str:
    entry = plan['entry_high']
    filled_entry = next((e for e in plan['events'] if e['kind'] == 'buy' and e['text'].startswith('Entry')), None)
    entry_note = (f"<span>Bought {esc(P.fmt_time(filled_entry['time']))}</span>" if filled_entry
                  else f"<span>Buy by</span><em>{esc(P.fmt_time(plan['entry_by']))}</em>")
    adds = ''
    for a in plan['adds']:
        hit = f'<span class="osa-hp-hit">bought {esc(P.fmt_time(a["filled"]))}</span>' if a['filled'] else ''
        adds += (f"<li><b>{esc(a['label'])}: buy {a['weight']:.0%}</b> {price(a['price'])}{_gain(a['price'], entry)}"
                 f"{hit}</li>")
    sells = ''
    for t in plan['targets']:
        when_text = f"reached {P.fmt_time(t['hit'])}" if t['hit'] else f"around {P.fmt_time(t['eta'])}"
        sells += (f"<li><b>{esc(t['label'])}: sell {t['part']:.0%} of the holding</b> {price(t['price'])}"
                  f"{_gain(t['price'], entry)}<span class=\"osa-hp-eta\">{esc(when_text)}</span></li>")
    runner = f'<p class="osa-small osa-hp-runner">{esc(plan["runner"])}</p>' if plan.get('runner') else ''
    stop_note = 'weekly close' if plan['stop_rule'] == 'weekly_close' else 'any trade'
    raised = ' (raised to break-even)' if plan['current_stop'] > plan['stop'] + 1e-12 else ''
    return f"""<div class="osa-dt-plan osa-hp-plan">
<div class="osa-dt-buy"><span>Entry: buy {plan['entry_weight']:.0%}</span><b>{price(plan['entry_low'])} &ndash; {price(plan['entry_high'])}</b>
{entry_note}</div>
<div class="osa-dt-stop"><span>Stop ({stop_note}){raised}</span><b>{price(plan['current_stop'])}</b>
<span>{esc(plan.get('stop_text') or '')}</span></div>
<div class="osa-hp-adds"><span>Average down (only before {esc(plan['targets'][0]['label'])})</span><ol>{adds}</ol></div>
<div class="osa-dt-sell"><span>Sell points</span><ol>{sells}</ol>{runner}</div>
</div>"""


def times_html(plan: dict) -> str:
    items = [f"<li><span>Issued</span> {esc(P.fmt_time(plan['issued']))} at {price(plan['issued_price'])}</li>"]
    if plan.get('time_stop'):
        items.append(f"<li><span>Time stop</span> {esc(P.fmt_time(plan['time_stop']))}: "
                     f"{esc(plan.get('time_stop_text') or '')}</li>")
    items.append(f"<li><span>Max hold</span> sell what is left by {esc(P.fmt_time(plan['max_hold']))}</li>")
    if plan.get('reviews'):
        items.append('<li><span>Reviews</span> ' + ', '.join(esc(P.fmt_time(t, True)) for t in plan['reviews']) + '</li>')
    for note in plan.get('notes') or []:
        items.append(f'<li>{esc(note)}</li>')
    return f'<ul class="osa-hp-times">{"".join(items)}</ul>'


def history_html(plan: dict) -> str:
    events = list(reversed(plan['events']))
    lis = ''.join(f"<li><span>{esc(P.fmt_time(e['time']))}</span> {esc(e['text'])}</li>" for e in events)
    return (f'<details class="osa-hp-log"><summary>Plan history ({len(events)})</summary>'
            f'<ol>{lis}</ol></details>')


def card(rank, row: dict | None, plan: dict | None, model, warnings_now: list[dict], label: str, links=None,
         macro: str = '') -> str:
    """One stock's card; `macro` is the run's macro line (run.py MacroHooks.line: osa_macro/hold.py macro_line),
    shown under the facts when there is one (no macro block, or nothing ahead or recent: the card as before)."""
    product = (row or {}).get('Product') or (plan or {}).get('product')
    name = (row or {}).get('Name') or (plan or {}).get('name') or ''
    price_now = (row or {}).get('Price')
    score = num((row or {}).get('Score'))
    rating = (row or {}).get('Rating')
    status, todo = P.action(plan, price_now) if plan else (None, None)
    facts = [f"Price {price(price_now)}"] + (model.facts(row) if row else ['not analyzed this run'])
    head_rank = f'<span class="osa-dt-rank">{esc(rank)}</span>' if rank != '' else ''
    score_html = (f'<span class="osa-dt-score" title="{esc(model.score_help)}"><small>{esc(label)}</small> '
                  f'{score:.0f}</span>') if score is not None else ''
    badges = (badge(status, P.STATUS_BADGE.get(status, '')) if status else '') + \
        (badge(rating, RATING_BADGE.get(rating, '')) if rating else '')
    if plan:
        body = (f'<p class="osa-hp-now"><b>Now:</b> {esc(todo)}</p>{plan_grid(plan)}{times_html(plan)}'
                f'{_warn_html(list(plan["warnings"].values()), "Sell warnings")}{history_html(plan)}')
    else:
        why = (row or {}).get('No_Plan') or f"rated {rating}: no entry plan"
        body = (f'<p class="osa-hp-now"><b>No entry plan:</b> {esc(why)}</p>'
                + _warn_html([{**w, 'since': P.iso(w['time']) if w.get('time') else None} for w in warnings_now],
                             'If you hold it'))
    reasons = (row or {}).get('Reasons') or (plan or {}).get('reasons') or ''
    body += news_html(row, model)
    more = ''.join(f'<a href="{esc(href)}">{esc(text)}</a> ' for text, href in (links(product) if links else []))
    more = f'<p class="osa-small osa-hp-links">{more}</p>' if more else ''
    return f"""<div class="osa-card osa-dt osa-hp" id="osa-hp-{esc(product)}">
<div class="osa-dt-head">{head_rank}<h3>{esc(product)}</h3><span class="osa-muted osa-dt-company">{esc(name)}</span>
{score_html}</div>
<div class="osa-badges">{badges}</div>
<p class="osa-small">{' &middot; '.join(facts)}</p>
{macro_html(macro)}{body}
{f'<p class="osa-small osa-why">{esc(reasons)}</p>' if reasons else ''}
{more}</div>"""


def macro_html(macro: str) -> str:
    """The card's macro line (docs/automation/osa_macro.md, TAM / FAM hold side), or nothing."""
    return f'<p class="osa-small osa-hp-macro">{esc(macro)}</p>\n' if macro else ''


def news_html(row: dict | None, model) -> str:
    """Nothing: the cards are public pages, and the stock's news (Runner.attach_news) stays in the desktop apps
    (design rule 2026-11-01: no news, headlines or news ratings on the public site)."""
    return ''


def summary_rows(items, start: int = 1) -> list[dict]:
    out = []
    for i, (row, plan) in enumerate(items, start=start):
        product = (row or {}).get('Product') or plan['product']
        rec = {'Rank': i, 'Product': product, 'href': f'#osa-hp-{product}', 'Score': (row or {}).get('Score'),
               'Price': (row or {}).get('Price')}
        if plan:
            status, _ = P.action(plan, rec['Price'])
            first = plan['targets'][0]
            worst = _worst(plan, [])
            rec.update({'Status': status, 'Entry_Zone': f"{plan['entry_low']:.6g} - {plan['entry_high']:.6g}",
                        'Entry_By': P.fmt_time(plan['entry_by'])[4:] if plan['status'] == 'WAITING' else 'bought',
                        'Stop': plan['current_stop'], 'Sell_1': first['price'],
                        'Sell_1_ETA': ('reached' if first['hit'] else P.fmt_time(first['eta'], True)[4:]),
                        'Warning': f"{worst['level']}: {worst['text']}" if worst else ''})
        else:
            rec.update({'Status': (row or {}).get('Rating'), 'Warning': (row or {}).get('No_Plan') or ''})
        out.append(rec)
    return out


def closed_table(closed: list[dict], table_id: str, limit: int = 60) -> str:
    rows = [{**p, 'href': f"#osa-hp-{p['product']}", 'issued_text': P.fmt_time(p['issued'])[4:],
             'closed_text': P.fmt_time(p['closed'])[4:]} for p in closed[:limit]]
    for r in rows:
        r.pop('href')
    return sortable_table(table_id, CLOSED_COLUMNS, rows, 'closed_text', empty='No closed plans yet.')


def _scoreboard(closed: list[dict]) -> str:
    done = [p for p in closed if p.get('result_pct') is not None]
    if not done:
        return ''
    wins = sum(1 for p in done if p['result_pct'] > 0)
    avg = sum(p['result_pct'] for p in done) / len(done)
    return (f'<div class="osa-stats">{badge(f"{len(done)} bought and closed", "")}'
            f'{badge(f"{wins} wins", "osa-buy")}{badge(f"{len(done) - wins} losses", "osa-sell")}'
            f'{badge(f"average {avg:+.1%}", "osa-buy" if avg > 0 else "osa-sell")}</div>')


def render_top(model, picks, still, closed, rows: dict, failed: dict, generated: str, ctx: dict, now,
               links=None, macro: str = '') -> str:
    cards = ''.join(card(i, row, plan, model, [], model.card_label, links, macro)
                    for i, (row, plan) in enumerate(picks, start=1))
    still_cards = ''.join(card('', row, plan, model, [], model.card_label, links, macro) for row, plan in still)
    analyzed = sorted((r for r in rows.values()), key=lambda r: (-r['Score'], r['Product']))
    top = {row['Product'] for row, _ in picks}
    all_rows = [{**{k: v for k, v in r.items() if not k.startswith('_')},
                 'href': f"#osa-hp-{r['Product']}" if r['Product'] in top else None} for r in analyzed]
    failed_note = ''
    if failed:
        listed = ', '.join(f"{k} ({v})" for k, v in list(failed.items())[:30])
        failed_note = f'<p class="osa-small">Not analyzed: {esc(listed)}{" ..." if len(failed) > 30 else ""}</p>'
    still_html = ''
    if still:
        still_html = ('<h2 style="margin-top:22px">Still open from earlier lists</h2><p class="osa-sub">Plans that were '
                      'bought while the stock was in the top 10. They stay here, with their sell points and warnings, '
                      f'until they close.</p><div class="osa-dt-grid osa-hp-grid">{still_cards}</div>')
    body = f"""{crumbs((model.title, None))}
<h1>{esc(model.title)}</h1>
{model.intro_html()}
<p class="osa-runinfo">Updated {esc(generated)} ET &middot; {len(rows)} stocks analyzed &middot; times are US Eastern</p>
{model.market_html(ctx)}
<h2 style="margin-top:22px">Top {len(picks) or 10} {esc(model.noun)}</h2>
{sortable_table(f'osa-{model.key}-top', SUMMARY_COLUMNS, summary_rows(picks), 'Rank', descending=False, search=False,
                empty='No stock scored high enough for a plan this run.')}
<div class="osa-dt-grid osa-hp-grid">{cards}</div>
{still_html}
<h2 style="margin-top:22px">Closed plans</h2>
{_scoreboard(closed)}
{closed_table(closed, f'osa-{model.key}-closed')}
<h2 style="margin-top:22px">Every analyzed stock</h2>
{sortable_table(f'osa-{model.key}-all', model.table_columns, all_rows, 'Score', detail=('Reasons', 'Why'))}
{failed_note}
{model.notes_html()}
{TABLE_SCRIPT}"""
    return fragment(model.key, body, model.product, model.product_long)


def render_watchlist(model, wl, rows: dict, book: dict, failed: dict, generated: str, ctx: dict, now,
                     links=None, macro: str = '') -> str:
    items = []
    for product in wl.products:
        row, plan = rows.get(product), book['active'].get(product)
        items.append((row, plan))
    items.sort(key=lambda x: (-(num((x[0] or {}).get('Score')) or -1),
                              (x[0] or {}).get('Product') or (x[1] or {}).get('product') or ''))
    cards = ''
    for i, (row, plan) in enumerate(items, start=1):
        if row is None and plan is None:
            continue
        now_warnings = [] if plan or row is None else model.warnings(row, None, ctx, now)
        cards += card(i, row, plan, model, now_warnings, model.card_label, links, macro)
    missing = [p for p in wl.products if p not in rows and p not in book['active']]
    missing_note = ''
    if missing:
        listed = ', '.join(f"{p} ({failed.get(p, 'no data')})" for p in missing)
        missing_note = (f'<p class="osa-note">No analysis for {esc(listed)}. Check the ticker symbols and that '
                        'the stock has enough price history.</p>')
    present = [x for x in items if x[0] is not None or x[1] is not None]
    top_page = f'../../../../screeners/{model.key}/reports/{model.key}_top10.html'
    body = f"""{crumbs((model.title, top_page), (f'{wl.user} watch lists', None), (wl.name, None))}
<h1>{esc(wl.name)}: {esc(model.title)}</h1>
<p class="osa-sub">{esc(model.watchlist_text)} Watch list <b>{esc(wl.stem)}</b> of <b>{esc(wl.user)}</b>, {len(wl.products)} stocks.</p>
<p class="osa-runinfo">Updated {esc(generated)} ET &middot; times are US Eastern</p>
{model.market_html(ctx)}
{sortable_table(f'osa-{model.key}-wl', SUMMARY_COLUMNS, summary_rows(present), 'Rank', descending=False, search=False)}
{missing_note}
<div class="osa-dt-grid osa-hp-grid">{cards}</div>
<h2 style="margin-top:22px">Closed plans</h2>
{_scoreboard(book['closed'])}
{closed_table(book['closed'], f'osa-{model.key}-wl-closed')}
{model.notes_html()}
{TABLE_SCRIPT}"""
    return fragment(f'{model.key}-watchlist', body, model.product, model.product_long)

