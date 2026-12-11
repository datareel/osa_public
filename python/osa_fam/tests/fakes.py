# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""Offline company profiles for the OSA FAM tests (no network)."""

from __future__ import annotations

# The ACB example from the original swing trade analysis output (November 13, 2021)
ACB = dict(exchange='NMS', longName='Aurora Cannabis Inc.', industry='Drug Manufacturers—Specialty & Generic',
           city='Edmonton', state='AB', website='http://www.auroramj.com', trailingEps=-2.541, forwardEps=-0.43,
           forwardPE=-19.76744, trailingPE=None, debtToEquity=20.088, returnOnEquity=-0.29036, sharesShort=32318957,
           floatShares=198144771, shortRatio=8.34, fullTimeEmployees=1761, ebitda=-205776000,
           enterpriseValue=1716441216, marketCap=1687887616, averageVolume=5041484, averageVolume10days=5500000,
           currentPrice=8.5, targetHighPrice=6.94, targetLowPrice=6.73, fiftyTwoWeekHigh=18.98, fiftyTwoWeekLow=5.85)

STRONG = dict(longName='Strong Co <b>', exchange='NMS', sector='Technology', industry='Software', country='US',
              website='javascript:alert(1)', currentPrice=100.0, trailingEps=6.0, forwardEps=7.0, trailingPE=16.7,
              forwardPE=14.3, trailingPegRatio=0.9, priceToBook=2.5, enterpriseToEbitda=9.0, debtToEquity=30.0,
              returnOnEquity=0.25, profitMargins=0.22, currentRatio=2.1, freeCashflow=5e9, revenueGrowth=0.18,
              earningsGrowth=0.2, targetMeanPrice=125.0, recommendationMean=1.8, fullTimeEmployees=12000,
              floatShares=900e6, sharesShort=9e6, averageVolume=8e6, averageVolume10days=7e6, ebitda=9e9,
              enterpriseValue=80e9, marketCap=90e9, targetHighPrice=150, targetLowPrice=90, fiftyTwoWeekHigh=110,
              fiftyTwoWeekLow=70)

WEAK = dict(longName='Weak Co', currentPrice=4.0, trailingEps=-1.0, forwardEps=-0.8, forwardPE=-5.0, priceToBook=9.0,
            debtToEquity=350.0, returnOnEquity=-0.4, profitMargins=-0.3, currentRatio=0.6, freeCashflow=-2e8,
            revenueGrowth=-0.1, earningsGrowth=-0.5, targetMeanPrice=3.5, recommendationMean=3.6)

PARTIAL = dict(longName='Partial Co', currentPrice=10.0, trailingEps=1.0)

# An ETF (Yahoo quoteType) and a toxic small cap: 1-for-20 reverse split, negative equity, under $1
SPY = dict(longName='SPDR S&P 500 ETF Trust', quoteType='ETF', currentPrice=580.0, trailingPE=27.0)
TOXIC = dict(longName='Toxic Co', exchange='NCM', quoteType='EQUITY', currentPrice=0.45, trailingEps=-3.0,
             bookValue=-1.2, priceToBook=-0.4, totalCash=2e6, operatingCashflow=-12e6, freeCashflow=-13e6,
             ebitda=-9e6, totalDebt=30e6, marketCap=8e6, currentRatio=0.4, lastSplitFactor='1:20',
             lastSplitDate=1767225600)   # 2026-01-01

PROFILES = {'ACB': ACB, 'STRONG': STRONG, 'WEAK': WEAK, 'PARTIAL': PARTIAL, 'EMPTY': {}, 'SPY': SPY,
            'TOXIC': TOXIC}


def _splits():
    import pandas as pd
    return {'TOXIC': pd.Series([0.1, 0.05], index=pd.to_datetime(['2024-06-03', '2026-01-01']))}


def _statements():
    import pandas as pd
    balance = pd.DataFrame({'2026-06-30': [20e6, 5e6, 12e6, -150e6, 45e6, -25e6]},
                           index=['Total Assets', 'Current Assets', 'Current Liabilities', 'Retained Earnings',
                                  'Total Liabilities Net Minority Interest', 'Stockholders Equity'])
    income = pd.DataFrame({'2025-12-31': [-10e6]}, index=['EBIT'])
    return {'TOXIC': (balance, income)}


SPLITS = _splits()
STATEMENTS = _statements()


class FakeTicker:
    def __init__(self, symbol, requests=None):
        self.symbol = symbol
        self.requests = requests if requests is not None else []

    @property
    def info(self):
        if self.symbol == 'BAD':
            raise ConnectionError('download failed')
        return dict(PROFILES.get(self.symbol, {}))

    @property
    def splits(self):
        self.requests.append('splits')
        return SPLITS.get(self.symbol)

    @property
    def quarterly_balance_sheet(self):
        self.requests.append('balance_sheet')
        return STATEMENTS.get(self.symbol, (None, None))[0]

    @property
    def income_stmt(self):
        self.requests.append('income_stmt')
        return STATEMENTS.get(self.symbol, (None, None))[1]


class FakeProvider:
    def __init__(self):
        self.requests = []

    def ticker(self, symbol):
        return FakeTicker(symbol, self.requests)
