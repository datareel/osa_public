# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The FAM score: 0-100 from the company's fundamentals only (trading measures such as float, volume
and short interest belong to OSA SIP and OSA TAM).

  Profitability     25  EPS (ttm) positive 5; forward EPS above trailing 5; ROE 8; net profit margin 7
  Valuation         25  forward P/E 8; PEG 7; price / book 5; EV / EBITDA 5
  Financial health  25  debt / equity 10; current ratio 7; free cash flow positive 8
  Growth            15  revenue growth 8; earnings growth 7
  Analyst view      10  upside to the mean price target 6; recommendation 4

A check without data is left out and the score is scaled to the points that had data, so a missing
number never counts as a bad one. Coverage is the share of the 100 points that had data; under
min_coverage the rating is "Limited data".
Rating: 70 or more Strong, 50 Fair, 30 Weak, below 30 Poor.
"""

from __future__ import annotations

import math

CATEGORIES = ('Profitability', 'Valuation', 'Financial health', 'Growth', 'Analyst view')


def _ok(v) -> bool:
    return v is not None and not (isinstance(v, float) and math.isnan(v))


def _pct(v) -> str:
    return f"{v:.1%}"


def _x(v) -> str:
    return f"{v:.2f}"


def _steps(v, steps):
    """Points of the first (test, points, words) whose test(v) is true."""
    for test, points, words in steps:
        if test(v):
            return points, words
    return 0, ''


def checks(f: dict) -> list[dict]:
    """Every check: category, name, value, points earned, maximum and a short verdict. Points is None
    when the data is missing."""
    out = []

    def add(category, name, value, maximum, fmt, steps, else_words):
        if not _ok(value):
            out.append({'Category': category, 'Check': name, 'Value': '', 'Points': None, 'Max': maximum,
                        'Verdict': 'no data'})
            return
        points, words = _steps(value, steps)
        out.append({'Category': category, 'Check': name, 'Value': fmt(value), 'Points': points, 'Max': maximum,
                    'Verdict': words or else_words})

    eps, fwd = f.get('Trailing_EPS'), f.get('Forward_EPS')
    add('Profitability', 'EPS (ttm)', eps, 5, _x, [(lambda v: v > 0, 5, 'profitable')], 'losing money')
    growth = fwd - eps if _ok(eps) and _ok(fwd) else None
    add('Profitability', 'Forward EPS vs trailing', growth, 5, lambda v: f"{fwd:.2f} vs {eps:.2f}",
        [(lambda v: v > 0 and fwd > 0, 5, 'earnings expected to grow'), (lambda v: fwd > 0, 2, 'profitable, not growing')],
        'losses expected')
    add('Profitability', 'Return on equity', f.get('ROE'), 8, _pct,
        [(lambda v: v >= .15, 8, 'excellent (15%+)'), (lambda v: v >= .08, 5, 'good (8%+)'), (lambda v: v > 0, 2, 'low')],
        'negative')
    add('Profitability', 'Net profit margin', f.get('Profit_Margin'), 7, _pct,
        [(lambda v: v >= .15, 7, 'high (15%+)'), (lambda v: v >= .05, 4, 'healthy (5%+)'), (lambda v: v > 0, 2, 'thin')],
        'negative')

    add('Valuation', 'Forward P/E', f.get('Forward_PE'), 8, _x,
        [(lambda v: 0 < v <= 15, 8, 'cheap (15 or less)'), (lambda v: 0 < v <= 25, 5, 'fair (25 or less)'),
         (lambda v: 0 < v <= 40, 2, 'expensive (40 or less)')], 'very expensive or no earnings')
    add('Valuation', 'PEG ratio', f.get('PEG'), 7, _x,
        [(lambda v: 0 < v <= 1, 7, 'growth at a fair price (1 or less)'), (lambda v: 0 < v <= 2, 4, 'fair (2 or less)'),
         (lambda v: 0 < v <= 3, 1, 'rich')], 'expensive for its growth')
    add('Valuation', 'Price / book', f.get('Price_To_Book'), 5, _x,
        [(lambda v: 0 < v <= 3, 5, 'reasonable (3 or less)'), (lambda v: 0 < v <= 6, 2, 'high')],
        'very high or negative book value')
    add('Valuation', 'EV / EBITDA', f.get('EV_To_EBITDA'), 5, _x,
        [(lambda v: 0 < v <= 10, 5, 'cheap (10 or less)'), (lambda v: 0 < v <= 20, 2, 'fair (20 or less)')],
        'expensive or negative EBITDA')

    add('Financial health', 'Debt / equity', f.get('Debt_To_Equity'), 10, _x,
        [(lambda v: 0 <= v < .5, 10, 'low debt'), (lambda v: 0 <= v < 1, 7, 'moderate debt'),
         (lambda v: 0 <= v < 2, 3, 'high debt')], 'very high debt or negative equity')
    add('Financial health', 'Current ratio', f.get('Current_Ratio'), 7, _x,
        [(lambda v: v >= 1.5, 7, 'strong (1.5+)'), (lambda v: v >= 1, 4, 'adequate (1+)')],
        'short term bills exceed short term assets')
    add('Financial health', 'Free cash flow', f.get('Free_Cash_Flow'), 8, lambda v: f"{v:,.0f}",
        [(lambda v: v > 0, 8, 'positive')], 'burning cash')

    add('Growth', 'Revenue growth', f.get('Revenue_Growth'), 8, _pct,
        [(lambda v: v >= .15, 8, 'fast (15%+)'), (lambda v: v >= .05, 5, 'steady (5%+)'), (lambda v: v > 0, 2, 'slow')],
        'shrinking')
    add('Growth', 'Earnings growth', f.get('Earnings_Growth'), 7, _pct,
        [(lambda v: v >= .15, 7, 'fast (15%+)'), (lambda v: v > 0, 3, 'growing')], 'shrinking')

    add('Analyst view', 'Upside to mean target', f.get('Target_Upside'), 6, _pct,
        [(lambda v: v >= .20, 6, 'large (20%+)'), (lambda v: v >= .05, 3, 'some (5%+)'), (lambda v: v > 0, 1, 'small')],
        'price is above the target')
    add('Analyst view', 'Recommendation (1 buy - 5 sell)', f.get('Recommendation_Mean'), 4, lambda v: f"{v:.1f}",
        [(lambda v: v <= 2, 4, 'buy'), (lambda v: v <= 3, 2, 'hold')], 'sell')
    return out


def rating(score: float, coverage: float, min_coverage: float) -> str:
    if coverage < min_coverage:
        return 'Limited data'
    return 'Strong' if score >= 70 else 'Fair' if score >= 50 else 'Weak' if score >= 30 else 'Poor'


def fam_score(f: dict, min_coverage: float = 0.5) -> tuple[dict, list[dict]]:
    """(score fields, checks). FAM_Score 0-100, a score per category (0-100) and the coverage."""
    rows = checks(f)
    have = [r for r in rows if r['Points'] is not None]
    available = sum(r['Max'] for r in have)
    earned = sum(r['Points'] for r in have)
    total = sum(r['Max'] for r in rows)
    score = round(100 * earned / available, 1) if available else float('nan')
    coverage = available / total
    out = {'FAM_Score': score, 'FAM_Rating': rating(score, coverage, min_coverage) if available else 'Limited data',
           'FAM_Points': earned, 'FAM_Points_Available': available, 'Coverage': round(coverage, 2)}
    for category in CATEGORIES:
        cat = [r for r in have if r['Category'] == category]
        cmax = sum(r['Max'] for r in cat)
        out[f"Score_{category.replace(' ', '_')}"] = round(100 * sum(r['Points'] for r in cat) / cmax, 0) \
            if cmax else float('nan')
    return out, rows
