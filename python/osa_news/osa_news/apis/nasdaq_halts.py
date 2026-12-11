# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Nasdaq Trader trading halts (market wide RSS): https://www.nasdaqtrader.com/rss.aspx?feed=tradehalts. Every halt
of a US listed stock (all markets) with its reason code; a resumption adds the resume time. Items are kind halt,
tag Halt.
"""

from __future__ import annotations

from ..items import make_item
from .framework import NewsApi, parse_feed

URL = 'https://www.nasdaqtrader.com/rss.aspx?feed=tradehalts'
REASONS = {
    'T1': 'news pending', 'T2': 'news released', 'T3': 'news and resumption times', 'T5': 'single stock pause',
    'T6': 'extraordinary market activity', 'T7': 'quotation only period', 'T8': 'ETF halt',
    'T12': 'more information requested', 'H4': 'non-compliance', 'H9': 'not current in filings',
    'H10': 'SEC trading suspension', 'H11': 'regulatory concern', 'LUDP': 'volatility pause (LULD)',
    'LUDS': 'volatility pause, straddle', 'MWC1': 'market wide circuit breaker', 'M': 'volatility pause',
    'IPO1': 'IPO not yet trading', 'D': 'security deletion',
}


class NasdaqHalts(NewsApi):
    NAME = 'nasdaq_halts'
    TITLE = 'Nasdaq Trader trading halts'
    KIND = 'market_wide'
    DEFAULTS = {'poll_sec': 20, 'slow_poll_sec': 900, 'rate_per_min': 10}

    def fetch_market(self, res, since):
        for item in parse(self.get(URL)):
            res.add(item)


def parse(body: bytes) -> list:
    out = []
    for e in parse_feed(body):
        sym = (e.get('IssueSymbol') or e.get('title') or '').strip()
        code = (e.get('ReasonCode') or '').strip()
        when = f"{e.get('HaltDate', '').strip()} {e.get('HaltTime', '').strip()[:8]}".strip()
        resume = ' '.join(x for x in (e.get('ResumptionDate', '').strip(), e.get('ResumptionTradeTime', '').strip()[:8]) if x)
        title = f"{sym} trading halted ({code} {REASONS.get(code, '')})".replace(' )', ')')
        if resume:
            title += f", resumed {resume} ET"
        out.append(make_item('nasdaq_halts', title, when, [sym], url='https://www.nasdaqtrader.com/trader.aspx?id=TradeHalts',
                             summary=f"{e.get('IssueName', '')} ({e.get('Market', '')})", publisher='Nasdaq Trader',
                             kind='halt', tags=['Halt'], extra={'reason': code, 'resumed': resume}))
    return [i for i in out if i]


API = NasdaqHalts
