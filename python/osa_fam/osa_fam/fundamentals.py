# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Company fundamentals from the stock profile (the yfinance Ticker.info dictionary).

Values are taken as published, with two conversions so every ratio reads the same way:
  Debt_To_Equity  info['debtToEquity'] is a percentage (20.088 means 0.20); stored as a ratio
  Dividend_Yield  trailingAnnualDividendYield (a fraction; dividendYield changed units over time)
Missing values are NaN, never 0, so a missing number is never scored as a bad one.
"""

from __future__ import annotations

import math

import numpy as np

# Output name -> info key (first key that has a number wins)
NUMBERS = {
    'Price': ('currentPrice', 'regularMarketPrice', 'previousClose'),
    'Trailing_EPS': ('trailingEps', 'epsTrailingTwelveMonths'),
    'Forward_EPS': ('forwardEps', 'epsForward'),
    'Trailing_PE': ('trailingPE',),
    'Forward_PE': ('forwardPE',),
    'PEG': ('trailingPegRatio', 'pegRatio'),
    'Price_To_Book': ('priceToBook',),
    'Book_Value': ('bookValue',),
    'Price_To_Sales': ('priceToSalesTrailing12Months',),
    'EV_To_EBITDA': ('enterpriseToEbitda',),
    'ROE': ('returnOnEquity',),
    'ROA': ('returnOnAssets',),
    'Profit_Margin': ('profitMargins',),
    'Operating_Margin': ('operatingMargins',),
    'Gross_Margin': ('grossMargins',),
    'Revenue_Growth': ('revenueGrowth',),
    'Earnings_Growth': ('earningsGrowth', 'earningsQuarterlyGrowth'),
    'Free_Cash_Flow': ('freeCashflow',),
    'Operating_Cash_Flow': ('operatingCashflow',),
    'Current_Ratio': ('currentRatio',),
    'Quick_Ratio': ('quickRatio',),
    'Total_Cash': ('totalCash',),
    'Total_Debt': ('totalDebt',),
    'Total_Revenue': ('totalRevenue',),
    'EBITDA': ('ebitda',),
    'Enterprise_Value': ('enterpriseValue',),
    'Market_Cap': ('marketCap',),
    'Dividend_Yield': ('trailingAnnualDividendYield',),
    'Payout_Ratio': ('payoutRatio',),
    'Target_Mean': ('targetMeanPrice',),
    'Target_High': ('targetHighPrice',),
    'Target_Low': ('targetLowPrice',),
    'Recommendation_Mean': ('recommendationMean',),
    'Analyst_Count': ('numberOfAnalystOpinions',),
    'High_52W': ('fiftyTwoWeekHigh',),
    'Low_52W': ('fiftyTwoWeekLow',),
    'Beta': ('beta',),
    'Employees': ('fullTimeEmployees',),
    'Float_Shares': ('floatShares',),
    'Shares_Short': ('sharesShort',),
    'Short_Percent_Of_Float': ('shortPercentOfFloat',),
    'Short_Ratio': ('shortRatio',),
    'Avg_Volume': ('averageVolume',),
    'Avg_Volume_10D': ('averageVolume10days',),
    'Insider_Own': ('heldPercentInsiders',),
    'Institution_Own': ('heldPercentInstitutions',),
}
TEXTS = {'Company': ('longName', 'shortName'), 'Exchange': ('exchange',), 'Sector': ('sector',),
         'Industry': ('industry',), 'City': ('city',), 'State': ('state',), 'Country': ('country',),
         'Website': ('website',), 'Quote_Type': ('quoteType',), 'Recommendation': ('recommendationKey',), 'Currency': ('financialCurrency',
                                                                                          'currency')}


def number(value):
    """A finite float, or None (bools, text and NaN are not numbers)."""
    if isinstance(value, bool) or value is None:
        return None
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(v) or math.isinf(v) else v


FUND_QUOTE_TYPES = {'ETF', 'MUTUALFUND', 'CLOSEDENDFUND'}
FUND_INDUSTRY = 'exchange traded fund'


def is_fund(f: dict | None) -> bool:
    """True for an ETF or other fund (Yahoo quoteType, or Finviz's "Exchange Traded Fund" industry).
    Funds hold other companies, so a company fundamentals score does not apply to them."""
    if not f:
        return False
    quote_type = str(f.get('Quote_Type') or f.get('quoteType') or '').strip().upper()
    industry = str(f.get('Industry') or '').strip().lower()
    return quote_type in FUND_QUOTE_TYPES or industry == FUND_INDUSTRY


def extract(info: dict) -> dict:
    """The fundamentals of one company (see the module notes)."""
    info = info or {}
    out = {}
    for name, keys in NUMBERS.items():
        out[name] = next((number(info.get(k)) for k in keys if number(info.get(k)) is not None), None)
    for name, keys in TEXTS.items():
        out[name] = next((str(info[k]) for k in keys if info.get(k)), '')
    raw = number(info.get('debtToEquity'))
    out['Debt_To_Equity'] = raw / 100 if raw is not None else None
    if out['Short_Percent_Of_Float'] is None and out['Shares_Short'] and out['Float_Shares']:
        out['Short_Percent_Of_Float'] = out['Shares_Short'] / out['Float_Shares']
    price, target = out['Price'], out['Target_Mean']
    out['Target_Upside'] = target / price - 1 if price and target else None
    return {k: (np.nan if v is None else v) for k, v in out.items()}
