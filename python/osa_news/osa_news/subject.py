# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Which of an item's symbols the item is ABOUT (its subjects), so a story only mentioning a company never moves it
(2026-10-31: "Zdit stock plunges as a search giant cuts its traffic" came back from a GOOG search and was rated
down_lot for GOOG). A symbol is a subject when:

  - the source names it as the company of the item: an SEC filer (filing), a halted stock (halt), or a
    tagging source (Finviz, Alpaca, Benzinga, Marketaux) that tagged at most two tickers
  - the headline has the ticker as a word ("GDYN", "(XRX)"; a one-letter ticker only as "(C)" or "C stock")
  - the headline has the company's name (facts: the screener tables, the SEC ticker list): its first one or two
    significant words ("Acme Robotics", "Xandar Imaging"), suffixes like Inc, Corp, Holdings left out

Only subjects make an item hot, feed the news gate, SIP's news slots and TAM / FAM's warnings. Every symbol
still keeps the item in its news (by_symbol) as context.
"""

from __future__ import annotations

import re

TAGGING = {'finviz', 'alpaca', 'benzinga', 'marketaux'}
SUFFIXES = {'inc', 'incorporated', 'corp', 'corporation', 'co', 'company', 'ltd', 'limited', 'plc', 'holdings',
            'holding', 'group', 'class', 'a', 'b', 'c', 'the', 'sa', 'nv', 'ag', 'lp', 'llc', 'trust', 'de', 'se',
            'common', 'stock', 'shares', 'ordinary', 'adr', 'ads', 'new', 'com', 'international', 'intl'}


def name_words(company: str) -> str:
    """The match phrase of a company name, lower case ('' when none): its first significant word, or the first
    two when the first is under 4 letters ('ast spacemobile')."""
    words = [w for w in re.split(r'[^a-z0-9&]+', (company or '').lower()) if w]
    sig = [w for w in words if w not in SUFFIXES]
    if not sig:
        return ''
    phrase = sig[:2] if len(sig) >= 2 and len(sig[0]) < 4 else sig[:1]
    return ' '.join(phrase) if len(' '.join(phrase)) >= 3 else ''


def ticker_in(symbol: str, title: str) -> bool:
    s = re.escape(symbol.upper())
    if len(symbol) == 1:
        return bool(re.search(rf'\({s}\)|\b{s} stock\b|\b{s} shares\b|:\s*{s}\)', title))
    return bool(re.search(rf'(?<![A-Za-z0-9]){s}(?![A-Za-z0-9])', title))


def name_in(company: str, title: str) -> bool:
    phrase = name_words(company)
    if not phrase:
        return False
    return bool(re.search(rf'(?<![a-z0-9]){re.escape(phrase)}(?![a-z0-9])', title.lower()))


def subjects(item: dict, company_of) -> list:
    """The item's subject symbols. company_of(symbol) -> the company name or ''."""
    symbols = item.get('symbols') or []
    title = item.get('title') or ''
    if item.get('kind') in ('filing', 'halt'):
        return list(symbols)
    tagged = bool(TAGGING & set(item.get('apis') or [])) and len(symbols) <= 2
    out = []
    for s in symbols:
        if tagged or ticker_in(s, title) or name_in(company_of(s), title):
            out.append(s)
    return out
