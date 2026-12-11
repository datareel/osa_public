# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
FAM pages: one report per ticker and a sortable summary of every ticker.

Each page is written twice: <name>.inc.html (include fragment for PHP pages with their own header
and menus) and <name>.html (stand-alone page linking the external osa_fam.css).
"""

from __future__ import annotations

import pandas as pd

from .htmlkit import TABLE_SCRIPT, badge, big, crumbs, esc, fragment, money, num, pct, sortable_table
from .scoring import CATEGORIES

SUMMARY_TITLE = 'Fundamental analysis summary'
SUMMARY_DESCRIPTION = 'FAM scores of every analyzed company: profitability, valuation, financial health, growth'
SUMMARY_LINK = '../summary_reports/fam_summary.html'
RATING_TEXT = {'Strong': 'Strong fundamentals', 'Fair': 'Fair fundamentals', 'Weak': 'Weak fundamentals',
               'Poor': 'Poor fundamentals', 'Limited data': 'Limited data', 'Toxic': 'Toxic asset'}
TOXIC_NOTE = ("Toxic asset: a recent, repeated or upcoming reverse split together with severe financial distress "
              "(negative equity, under 12 months of cash, Altman Z'' in the distress zone) or delisting risk (price "
              "under $1, over the counter), or two of those distress / delisting signals. The risk of bankruptcy, "
              "heavy dilution or delisting to the OTC market is high. At risk: one such signal, or two warning signs.")

SUMMARY_COLUMNS = [
    ('Rank', '#', 'int'), ('Ticker', 'Ticker', 'ticker'), ('FAM_Score', 'FAM score', 'score'),
    ('FAM_Rating', 'Rating', 'badge'),
    ('Score_Profitability', 'Profit.', 'int'), ('Score_Valuation', 'Value', 'int'),
    ('Score_Financial_health', 'Health', 'int'), ('Score_Growth', 'Growth', 'int'),
    ('Score_Analyst_view', 'Analysts', 'int'), ('Price', 'Price', 'money'), ('Trailing_EPS', 'EPS', 'dec2'),
    ('Forward_PE', 'Fwd P/E', 'dec1'), ('PEG', 'PEG', 'dec2'), ('Debt_To_Equity', 'Debt/Eq', 'dec2'),
    ('ROE', 'ROE', 'pct'), ('Profit_Margin', 'Margin', 'pct'), ('Revenue_Growth', 'Rev. growth', 'pct'),
    ('Target_Upside', 'Target upside', 'spct'), ('Market_Cap', 'Market cap', 'big'), ('Coverage', 'Data', 'pct'),
    ('Toxic_Status', 'Risk', 'badge'), ('Sector', 'Sector', 'text'), ('Company', 'Company', 'text'),
    ('Generated', 'Updated', 'date'),
]
TOXIC_COLUMNS = [
    ('Ticker', 'Ticker', 'ticker'), ('FAM_Score', 'FAM score', 'score'), ('Price', 'Price', 'money'),
    ('Market_Cap', 'Market cap', 'big'), ('Reverse_Splits_3Y', 'Reverse splits (3y)', 'int'),
    ('Last_Reverse_Split', 'Last reverse split', 'text'), ('Upcoming_Reverse_Split', 'Upcoming', 'text'),
    ('Cash_Runway_Months', 'Cash runway (months)', 'dec1'), ('Altman_Z', "Altman Z''", 'dec2'),
    ('Company', 'Company', 'text'),
]


def _value_table(rows: list[tuple[str, str]]) -> str:
    return '<dl class="osa-kv">' + ''.join(f'<dt>{esc(k)}</dt><dd>{v}</dd>' for k, v in rows) + '</dl>'


def _checks_table(checks: list[dict], category: str) -> str:
    rows = [c for c in checks if c['Category'] == category]
    body = ''.join(
        f"<tr><td>{esc(c['Check'])}</td><td class='osa-num'>{esc(c['Value']) or '&ndash;'}</td>"
        f"<td class='osa-num'>{'&ndash;' if c['Points'] is None else c['Points']}/{c['Max']}</td>"
        f"<td class='{'osa-muted' if c['Points'] is None else ''}'>{esc(c['Verdict'])}</td></tr>" for c in rows)
    return (f"<table><thead><tr><th>Check</th><th class='osa-num'>Value</th><th class='osa-num'>Points</th>"
            f"<th>Verdict</th></tr></thead><tbody>{body}</tbody></table>")


def _signals_table(signals: list[dict]) -> str:
    def verdict(s):
        if s['Hit'] is None:
            return "<td class='osa-muted'>no data</td>"
        if not s['Hit']:
            return '<td>no</td>'
        return f"<td>{badge('Yes', 'osa-warn' if s['Group'] == 'Warning sign' else 'osa-sell')}</td>"
    body = ''.join(f"<tr><td>{esc(s['Group'])}</td><td>{esc(s['Signal'])}</td>"
                   f"<td>{esc(s['Value']) or '&ndash;'}</td>{verdict(s)}</tr>" for s in signals)
    return (f"<table><thead><tr><th>Group</th><th>Signal</th><th>Value</th><th>Found</th></tr></thead>"
            f"<tbody>{body}</tbody></table>")


def render_ticker_page(r: dict, checks: list[dict], signals: list[dict] | None = None) -> str:
    """One company's report as an include fragment."""
    symbol = r['Ticker']
    score = num(r.get('FAM_Score'))
    rating = r.get('FAM_Rating', '')
    where = ' &middot; '.join(esc(r.get(k)) for k in ('Exchange', 'Sector', 'Industry') if r.get(k))
    place = ', '.join(p for p in (r.get('City'), r.get('State'), r.get('Country')) if p)
    website = r.get('Website') or ''
    site = (f' &middot; <a href="{esc(website)}" rel="noopener nofollow">{esc(website)}</a>'
            if website.startswith(('http://', 'https://')) else '')
    hero = f"""<section class="osa-hero">
<div>
<h1>{esc(symbol)} <small class="osa-muted">{esc(r.get('Company', ''))}</small></h1>
<div class="osa-price">{money(r.get('Price'))}<small>{where}</small></div>
<div class="osa-badges">{badge(RATING_TEXT.get(rating, rating), 'osa-sell' if rating == 'Toxic' else None, True)}
{badge(r.get('Toxic_Status'), None, True) if r.get('Toxic_Status') and rating != 'Toxic' else ''}
{badge(f"Data for {pct(r.get('Coverage'), 0)} of the checks", '' if (num(r.get('Coverage')) or 0) >= .5 else 'osa-warn')}</div>
<p class="osa-why">{esc(place)}{site}</p>
</div>
<div class="osa-hero-side">
<div class="osa-ring" style="--p:{(score or 0):.0f}" title="FAM score: 0 = weakest, 100 = strongest fundamentals">
<div><b>{'&ndash;' if score is None else f'{score:.0f}'}</b><span>FAM<br>score</span></div></div>
<span class="osa-muted">Generated {esc(r.get('Generated'))}</span>
</div></section>"""

    cards = ''
    for category in CATEGORIES:
        part = num(r.get('Score_' + category.replace(' ', '_')))
        part_text = '&ndash;' if part is None else f"{part:.0f}/100"
        cards += (f"<section class='osa-card'><h2>{esc(category)} <span class='osa-muted'>{part_text}</span></h2>"
                  f"{_checks_table(checks, category)}</section>")
    key = _value_table([
        ('Trailing / forward EPS', f"{money(r.get('Trailing_EPS'))} / {money(r.get('Forward_EPS'))}"),
        ('Trailing / forward P/E', f"{money(r.get('Trailing_PE'))} / {money(r.get('Forward_PE'))}"),
        ('Debt / equity (mrq)', money(r.get('Debt_To_Equity'))),
        ('Return on equity / assets', f"{pct(r.get('ROE'))} / {pct(r.get('ROA'))}"),
        ('Gross / operating / net margin',
         f"{pct(r.get('Gross_Margin'))} / {pct(r.get('Operating_Margin'))} / {pct(r.get('Profit_Margin'))}"),
        ('Revenue / EBITDA', f"{big(r.get('Total_Revenue'))} / {big(r.get('EBITDA'))}"),
        ('Free / operating cash flow', f"{big(r.get('Free_Cash_Flow'))} / {big(r.get('Operating_Cash_Flow'))}"),
        ('Cash / debt', f"{big(r.get('Total_Cash'))} / {big(r.get('Total_Debt'))}"),
        ('Market cap / enterprise value', f"{big(r.get('Market_Cap'))} / {big(r.get('Enterprise_Value'))}"),
        ('Dividend yield / payout', f"{pct(r.get('Dividend_Yield'))} / {pct(r.get('Payout_Ratio'))}"),
        ('Analyst targets low / mean / high',
         f"{money(r.get('Target_Low'))} / {money(r.get('Target_Mean'))} / {money(r.get('Target_High'))}"),
        ('Analysts / recommendation', f"{big(r.get('Analyst_Count'))} / {esc(r.get('Recommendation') or '-')}"),
        ('52 week low / high', f"{money(r.get('Low_52W'))} / {money(r.get('High_52W'))}"),
        ('Float / short % of float', f"{big(r.get('Float_Shares'))} / {pct(r.get('Short_Percent_Of_Float'))}"),
        ('Employees', big(r.get('Employees'))),
        ('Book value per share', money(r.get('Book_Value'))),
    ])
    status = r.get('Toxic_Status') or ''
    toxic_card = ''
    if signals:
        found = (f"<p><b>{esc(status)}:</b> {esc(r.get('Toxic_Reasons'))}</p>" if status
                 else "<p>No toxic asset signals found.</p>")
        toxic_card = (f"<section class='osa-card osa-wide'><h2>Toxic asset checks "
                      f"{badge(status, None) if status else badge('Clear', 'osa-buy')}</h2>{found}"
                      f"{_signals_table(signals)}<p class='osa-note'>{esc(TOXIC_NOTE)}</p></section>")
    body = f"""{crumbs(('Fundamentals', SUMMARY_LINK), (symbol, None))}
{hero}
<div class="osa-grid">
{toxic_card if status else ''}
{cards}
<section class="osa-card"><h2>Key numbers</h2>{key}</section>
{'' if status else toxic_card}
</div>
<p class="osa-note">FAM score (0-100): profitability 25 (EPS, EPS growth, ROE, net margin), valuation 25 (forward P/E, PEG,
price / book, EV / EBITDA), financial health 25 (debt / equity, current ratio, free cash flow), growth 15 (revenue and
earnings growth) and analyst view 10 (upside to the mean target, recommendation). Checks without data are left out and
the score is scaled to the rest. 70+ strong, 50+ fair, 30+ weak, below 30 poor.</p>"""
    return fragment('ticker', body)


def ticker_title(r: dict) -> str:
    return f"{r['Ticker']} fundamental analysis - {r.get('FAM_Rating', '')}"


def ticker_description(r: dict) -> str:
    return f"{r['Ticker']}: FAM score {r.get('FAM_Score')}, profitability, valuation, financial health and growth"


def render_summary_page(summary: pd.DataFrame, generated: str) -> str:
    rows = []
    for rec in summary.to_dict(orient='records'):
        rec['href'] = f"../{rec.get('Report')}" if rec.get('Report') else ''
        rows.append(rec)
    counts = summary['FAM_Rating'].value_counts() if not summary.empty else {}
    stats = ''.join(badge(f"{counts.get(k, 0)} {k.lower()}", None) for k in ('Strong', 'Fair', 'Weak', 'Poor'))
    stats += badge(f"{counts.get('Toxic', 0)} toxic", 'osa-sell' if counts.get('Toxic', 0) else None)
    toxic_rows = [r for r in rows if r.get('FAM_Rating') == 'Toxic']
    toxic_html = ''
    if toxic_rows:
        toxic_html = f"""<section class="osa-card osa-wide" style="margin:16px 0">
<h2>Toxic assets {badge(str(len(toxic_rows)), 'osa-sell')}</h2>
<p class="osa-sub">Companies with a recent, repeated or upcoming reverse split and severe financial distress or delisting
risk. High risk of bankruptcy, heavy dilution or delisting to the OTC market.</p>
{sortable_table('osa-fam-toxic', TOXIC_COLUMNS, toxic_rows, 'FAM_Score', search=False,
                detail=('Toxic_Reasons', 'Why'))}
</section>"""
    body = f"""{crumbs(('Fundamentals', None))}
<h1>{esc(SUMMARY_TITLE)}</h1>
<p class="osa-sub">Strongest fundamentals first; companies with limited data, then toxic assets, last. Click a column heading to sort. Updated {esc(generated)}</p>
<div class="osa-stats">{stats}</div>
{toxic_html}
{sortable_table('osa-fam-sum', SUMMARY_COLUMNS, rows, 'Rank', descending=False)}
<p class="osa-note">FAM score (0-100) from fundamentals only; the category columns are each out of 100. Risk marks toxic assets and companies at risk. ETFs and funds are not analyzed.
Open a ticker for every check and number.</p>
<p class="osa-note">{esc(TOXIC_NOTE)}</p>
{TABLE_SCRIPT}"""
    return fragment('summary', body)
