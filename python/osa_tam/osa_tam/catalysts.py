# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""Recent catalysts: news headlines, analyst rating changes, earnings and ex-dividend dates."""

from __future__ import annotations

import re

import pandas as pd

from .marketdata import TickerData

CATALYST_COLUMNS = ['Number', 'Timestamp', 'Type', 'Tags', 'Detail', 'Source', 'URL']

# Keyword tags for news headlines (a headline can get several)
CATALYST_TAGS = {
    'Earnings': r'earnings|quarter|q[1-4]\b|revenue|eps|results|profit',
    'Guidance': r'guidance|outlook|forecast|raises|lowers|cuts',
    'Analyst': r'upgrade|downgrade|price target|initiat|overweight|underweight|outperform|neutral rating',
    'M&A': r'acqui|merger|buyout|takeover|deal to buy|to be bought',
    'Regulatory': r'fda|sec\b|approval|antitrust|regulator|probe|investigation|ftc|doj',
    'Legal': r'lawsuit|sues|settle|court|verdict',
    'Capital': r'offering|buyback|repurchase|dividend|split|debt|notes due',
    'Product': r'launch|unveil|release|partnership|contract|order',
    'Management': r'\bceo\b|\bcfo\b|resign|appoint|steps down|executive',
    'Short squeeze': r'short squeeze|short sellers?|short interest|squeez',
}


def empty_catalysts() -> pd.DataFrame:
    return pd.DataFrame(columns=CATALYST_COLUMNS)


def to_market_time(value, tz):
    """
    Parses a timestamp into US Eastern market time, then into the price data's time zone
    (naive when the price data is naive). Epoch numbers are UTC; text with a zone is
    converted; dates and times without a zone are taken as US Eastern.
    """
    if value is None or value == '':
        return pd.NaT
    if isinstance(value, (int, float)):
        ts = pd.to_datetime(value, unit='s', utc=True)
    else:
        ts = pd.to_datetime(str(value), errors='coerce')
        if ts is pd.NaT:
            return pd.NaT
    ts = ts.tz_convert('America/New_York') if ts.tzinfo is not None else ts.tz_localize('America/New_York')
    return ts.tz_convert(tz) if tz is not None else ts.tz_localize(None)


def tag_headline(title: str) -> str:
    tags = [name for name, pattern in CATALYST_TAGS.items() if re.search(pattern, title, re.IGNORECASE)]
    return ', '.join(tags) or 'General'


def get_catalysts(ticker: TickerData, tz, news_days: int, analyst_days: int, log=None) -> tuple[pd.DataFrame, object]:
    """Returns (catalysts numbered oldest first, next earnings timestamp or NaT)."""
    now = to_market_time(pd.Timestamp.now(tz='UTC').isoformat(), tz)
    rows = []

    # News: two layouts have been returned over time, so both are read
    try:
        news = ticker.news or []
    except Exception as error:
        news = []
        if log:
            log.warning("news unavailable: %s", error)
    for item in news:
        if not isinstance(item, dict):
            continue
        content = item.get('content', item) or {}
        title = (content.get('title') or '').strip()
        when = to_market_time(content.get('pubDate') or content.get('displayTime') or
                              item.get('providerPublishTime'), tz)
        provider = content.get('provider')
        source = provider.get('displayName') if isinstance(provider, dict) else item.get('publisher', '')
        canonical = content.get('canonicalUrl')
        url = canonical.get('url') if isinstance(canonical, dict) else item.get('link', '')
        if title and when is not pd.NaT and (now - when).days <= news_days:
            rows.append({'Timestamp': when, 'Type': 'News', 'Tags': tag_headline(title),
                         'Detail': title, 'Source': source or '', 'URL': url or ''})

    # Analyst upgrades / downgrades
    try:
        grades = ticker.upgrades_downgrades
    except Exception as error:
        grades = None
        if log:
            log.warning("analyst actions unavailable: %s", error)
    if isinstance(grades, pd.DataFrame) and not grades.empty:
        for _, g in grades.reset_index().iterrows():
            when = to_market_time(str(g.get('GradeDate')), tz)
            if when is not pd.NaT and (now - when).days <= analyst_days:
                detail = f"{g.get('Firm', '')}: {g.get('Action', '')} {g.get('FromGrade', '') or ''} -> {g.get('ToGrade', '')}"
                rows.append({'Timestamp': when, 'Type': 'Analyst', 'Tags': 'Analyst',
                             'Detail': re.sub(r'\s+', ' ', detail), 'Source': g.get('Firm', '') or '', 'URL': ''})

    # Upcoming earnings and ex-dividend dates
    next_earnings = pd.NaT
    try:
        calendar = ticker.calendar
    except Exception as error:
        calendar = None
        if log:
            log.warning("earnings calendar unavailable: %s", error)
    if isinstance(calendar, pd.DataFrame):
        calendar = calendar.iloc[:, 0].to_dict() if not calendar.empty else {}
    if isinstance(calendar, dict):
        earnings = calendar.get('Earnings Date')
        earnings = earnings if isinstance(earnings, (list, tuple)) else [earnings]
        upcoming = [to_market_time(str(d), tz) for d in earnings if d is not None]
        upcoming = [d for d in upcoming if d is not pd.NaT and d >= now.normalize()]
        if upcoming:
            next_earnings = min(upcoming)
            rows.append({'Timestamp': next_earnings, 'Type': 'Earnings (upcoming)', 'Tags': 'Earnings',
                         'Detail': f"Next earnings report {next_earnings:%Y-%m-%d}",
                         'Source': 'Earnings calendar', 'URL': ''})
        ex_div = calendar.get('Ex-Dividend Date')
        if ex_div is not None:
            when = to_market_time(str(ex_div), tz)
            if when is not pd.NaT and abs((when - now).days) <= max(news_days, 30):
                rows.append({'Timestamp': when, 'Type': 'Ex-dividend', 'Tags': 'Capital',
                             'Detail': f"Ex-dividend date {when:%Y-%m-%d}", 'Source': 'Dividend calendar', 'URL': ''})

    catalysts = pd.DataFrame(rows, columns=CATALYST_COLUMNS[1:])
    catalysts = catalysts.sort_values('Timestamp').reset_index(drop=True)
    catalysts.insert(0, 'Number', range(1, len(catalysts) + 1))
    return catalysts, next_earnings
