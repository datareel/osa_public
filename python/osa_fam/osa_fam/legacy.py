# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The original OSA swing trade analysis (python/post_analysis/make_stock_profile.py, 2021-2026), kept so
the new FAM score can be compared with it.

12 categories of up to 5 points, 60 in all: full time employees, float, short interest, forward P/E,
return on equity, EBITDA, enterprise value vs market cap, average volume, average volume vs the 10
day average, and the price against the analyst high and low targets and the 52 week high and low.

The scoring and the text below are generated from the original program without changes (every
print() became emit()), including its quirks: a missing value counts as 0, a short interest of
exactly 5% earns no points, and a float of exactly 20M, 100M, 500M or 1B shares scores in two
categories. Written to <TICKER>_swing_trade_analysis_<stamp>.txt with the sts_csv1 / sts_csv2 lines,
so bash/queries/get_swing_trade_analysis.sh style searches keep working.
"""

from __future__ import annotations

import datetime
import time

NUMBER_KEYS = ('trailingEps', 'forwardEps', 'forwardPE', 'trailingPE', 'debtToEquity', 'returnOnEquity',
               'sharesShort', 'shortRatio', 'fullTimeEmployees', 'floatShares', 'ebitda', 'enterpriseValue',
               'marketCap', 'averageVolume', 'averageVolume10days', 'currentPrice', 'targetHighPrice',
               'targetLowPrice', 'fiftyTwoWeekHigh', 'fiftyTwoWeekLow')
TEXT_KEYS = ('exchange', 'longName', 'industry', 'city', 'state', 'website')


def legacy_values(info: dict) -> dict:
    """The original program's inputs: a missing or None value is 0 (numbers) or "" (text)."""
    info = info or {}
    values = {k: (info.get(k) if info.get(k) is not None else 0) for k in NUMBER_KEYS}
    values.update({k: (info.get(k) if info.get(k) is not None else '') for k in TEXT_KEYS})
    values['shortInterest'] = 0 if values['floatShares'] == 0 else (values['sharesShort'] / values['floatShares']) * 100
    return values


def swing_trade_analysis(SYMBOL: str, info: dict, now: datetime.datetime | None = None,
                         etime: int | None = None) -> dict:  # noqa: N803 (the original variable name)
    """Returns {'Legacy_Score', 'Legacy_Max', 'Legacy_Percent', 'text'} for one stock."""
    now = now or datetime.datetime.now()
    etime = int(round(time.time(), 0)) if etime is None else etime
    long_datetime = now.strftime("%A %B %d, %Y %H:%M:%S %p")
    csv_date = now.strftime("%m/%d/%Y")
    v = legacy_values(info)
    (trailingEps, forwardEps, forwardPE, trailingPE, debtToEquity, returnOnEquity, sharesShort, shortRatio,
     fullTimeEmployees, floatShares, ebitda, enterpriseValue, marketCap, averageVolume, averageVolume10days,
     currentPrice, targetHighPrice, targetLowPrice, fiftyTwoWeekHigh, fiftyTwoWeekLow) = (v[k] for k in NUMBER_KEYS)
    exchange, longName, industry, city, state, website = (v[k] for k in TEXT_KEYS)
    shortInterest = v['shortInterest']
    lines: list[str] = []

    def emit(*parts):
        lines.append(' '.join(str(p) for p in parts))

    # ---- generated from make_stock_profile.py, unchanged ----
    emit("Swing Trade Analysis")
    emit(long_datetime)
    emit("Epoch Time: " + str(etime))
    emit(SYMBOL + " [" + exchange + "]")
    emit(longName)
    emit(industry)
    if not state:
       emit(city)
    else:
       emit(city + ", " + state)
    emit(website)
    emit("")
    emit("Key swing trading indicators")
    emit("------")
    emit(" |")
    emit(" EPS - Earnings per share indicates company profits relative to its share price")
    emit(" Trailing EPS = " + str(trailingEps))
    emit(" Forward EPS = " + str(forwardEps))
    emit("------")
    emit("  |")
    emit("  P/E ratio - Price per share / EPS indicates if a company is overvalued or undervalued")
    emit("  Forward PE = " + str(forwardPE))
    emit("  Trailing PE = " + str(trailingPE))
    emit("------")
    emit("   |")
    emit("   Debt to Equity - Debt most recent quarter divided / Shareholder Equity")
    emit("   Debt To Equity = " + str(debtToEquity) + " (mrq)")
    emit("------")
    emit("    |")
    emit("    ROE - Return on equity to indicate how well a company is doing with money invested")
    emit("    Return On Equity = " + str(returnOnEquity))
    emit("-------")
    emit("     |")
    emit("     Short Interest Divide short by float to get short interest, under 5% minor, over 20% major")
    emit("     Short Interest = " + str(round(shortInterest, 2)) + "%")
    emit("     Shares Short = " + format(sharesShort, ","))
    emit("     Short Ratio = " + str(shortRatio))
    emit("------")
    emit("")

    swing_trade_score = 0

    if fullTimeEmployees == 0:
       emit("* " + SYMBOL + " has 0 full time employees")

    if fullTimeEmployees > 0 and fullTimeEmployees <= 49:
       emit("** " + SYMBOL + " only has " + str(fullTimeEmployees) + " full time employees")
       swing_trade_score += 2

    if fullTimeEmployees >= 50 and fullTimeEmployees <= 99:
       emit("*** " + SYMBOL + " has " + str(fullTimeEmployees) + " full time employees")
       swing_trade_score += 3

    if fullTimeEmployees >=   100:
       emit("***** " + SYMBOL + " has " + str(fullTimeEmployees) + " full time employees")
       swing_trade_score += 5

    if floatShares <= 20000000:
       emit("***** " + SYMBOL + " is a low float stock at " + format(floatShares, ",") + " publicly traded shares")
       swing_trade_score += 5

    if floatShares >= 20000000 and floatShares <= 100000000:
       emit("**** " + SYMBOL + " is a medium float stock at " + format(floatShares, ",") + " publicly traded shares")
       swing_trade_score += 4

    if floatShares >= 100000000 and floatShares <= 500000000:
       emit("*** " + SYMBOL + " is a high float stock at " + format(floatShares, ",") + " publicly traded shares")
       swing_trade_score += 3

    if floatShares >= 500000000 and floatShares <= 1000000000:
       emit("** " + SYMBOL + " is a very high float stock at " + format(floatShares, ",") + " publicly traded shares")
       swing_trade_score += 2

    if shortInterest == 0:
       emit("* " + SYMBOL + " is not shortable")
       swing_trade_score += 1

    if shortInterest < 5 and shortInterest > 0:
       emit("* " + SYMBOL + " has a low short interest less than 5% at " + str(round(shortInterest,2)))
       swing_trade_score += 1

    if shortInterest > 5 and shortInterest <= 20:
       emit("*** " + SYMBOL + " has a high short interest greater than 5% and less than 20% at " + str(round(shortInterest,2)))
       swing_trade_score += 3

    if shortInterest > 20:
       emit("***** " + SYMBOL + " has an extremely high short interest greater than 20% at " + str(round(shortInterest,2)))
       swing_trade_score += 5

    if floatShares >= 1000000000:
       emit("* " + SYMBOL + " is an extremely high float stock at " + format(floatShares, ",") + " publicly traded shares")
       swing_trade_score += 1

    if forwardPE == 0:
       emit("* " + SYMBOL + " has no forward PE")

    if forwardPE < 0:
       emit("* " + SYMBOL + " has a negative forward PE of " + str(round(forwardPE, 2)))
       swing_trade_score -= 5

    if forwardPE < 10 and forwardPE > 0:
       emit("****** " + SYMBOL + " is undervalued with a forward PE of less than 10 at " + str(round(forwardPE, 2)))
       swing_trade_score += 5

    if forwardPE >= 10:
       emit("* " + SYMBOL + " is overvalued with a forward PE equal to to greater than 10 at " + str(round(forwardPE,2)))
       swing_trade_score += 1

    if returnOnEquity == 0:
       emit("* " + SYMBOL + " Return on equity is 0")

    if returnOnEquity < 0:
       emit("* " + SYMBOL + " has a negative return on equity at " + str(round(returnOnEquity, 2)))
       swing_trade_score -= 5

    if returnOnEquity > 0:
       emit("****** " + SYMBOL + " has a positive return on equity at " + str(round(returnOnEquity, 2)))
       swing_trade_score += 5

    if ebitda == 0:
       emit("* " + SYMBOL + " EBITDA is 0")

    if ebitda < 0:
       emit("* " + SYMBOL + " has a negative EBITDA at " + format(ebitda, ","))
       swing_trade_score -= 5

    if ebitda > 0:
       emit("****** " + SYMBOL + " has a positive EBITDA at " + format(ebitda, ","))
       swing_trade_score += 5

    if enterpriseValue > marketCap:
       emit("***** " + SYMBOL + " has an enterprise value greater than its market cap " + format(enterpriseValue, ",") + " > " + format(marketCap, ","))
       swing_trade_score += 5

    if marketCap > enterpriseValue:
       emit("* " + SYMBOL + " has an enterprise value less than than its market cap " + format(enterpriseValue, ",") + " < " + format(marketCap, ","))
       swing_trade_score += 1

    if averageVolume < 1000000:
       emit("* " + SYMBOL + " average volume is under 1M at " + format(averageVolume, ","))
       swing_trade_score += 1

    if averageVolume >= 1000000 and averageVolume <= 20000000:
       emit("*** " + SYMBOL + " average volume is between 1M and 20M at " + format(averageVolume, ","))
       swing_trade_score += 3

    if averageVolume >= 20000000:
       emit("***** " + SYMBOL + " average volume is at or above 20M at " + format(averageVolume, ","))
       swing_trade_score += 5

    if averageVolume > averageVolume10days:
       emit("***** " + SYMBOL + " average volume is over the 10 day averageVolume " + format(averageVolume10days, ","))
       swing_trade_score += 5

    if currentPrice >= targetHighPrice:
       emit("* " + SYMBOL + " current price of " + str(round(currentPrice, 2)) + " is at or above its target high price of " + str(round(targetHighPrice, 2)))
       swing_trade_score += 1

    if currentPrice < targetHighPrice:
       emit("***** " + SYMBOL + " current price of " + str(round(currentPrice, 2)) + " is below its target high price of " + str(round(targetHighPrice, 2)))
       swing_trade_score += 5

    if currentPrice <= targetLowPrice:
       emit("* " + SYMBOL + " current price of " + str(round(currentPrice, 2)) + " is at or below its target low price of " + str(round(targetLowPrice, 2)))
       swing_trade_score += 1

    if currentPrice > targetLowPrice:
       emit("***** " + SYMBOL + " current price of " + str(round(currentPrice, 2)) + " is above its target low price of " + str(round(targetLowPrice, 2)))
       swing_trade_score += 5

    if currentPrice >= fiftyTwoWeekHigh:
       emit("* " + SYMBOL + " current price of " + str(round(currentPrice, 2)) + " is at or above its 52 week high price of " + str(round(fiftyTwoWeekHigh, 2)))
       swing_trade_score += 1

    if currentPrice < fiftyTwoWeekHigh:
       emit("***** " + SYMBOL + " current price of " + str(round(currentPrice, 2)) + " is below its 52 high price of " + str(round(fiftyTwoWeekHigh, 2)))
       swing_trade_score += 5

    if currentPrice <= fiftyTwoWeekLow:
       emit("* " + SYMBOL + " current price of " + str(round(currentPrice, 2)) + " is at or below its 52 week low price of " + str(round(fiftyTwoWeekLow, 2)))
       swing_trade_score += 1

    if currentPrice > fiftyTwoWeekLow:
       emit("***** " + SYMBOL + " current price of " + str(round(currentPrice, 2)) + " is above its 52 low price of " + str(round(fiftyTwoWeekLow, 2)))
       swing_trade_score += 5

    # 11/07/2021: Swing trade analysis has 12 categories with high score of 5 for a total of 60 points
    swing_trade_categories = 12
    swing_trade_category_high_score = 5
    swing_trade_high_score = swing_trade_categories * swing_trade_category_high_score

    emit("")
    swing_trade_score_precent = (swing_trade_score / swing_trade_high_score) * 100
    emit("Swing trade score for " + SYMBOL + " = " + str(swing_trade_score) + " points out of " + str(swing_trade_high_score) + " possible or " + str(int(round(swing_trade_score_precent, 2))) + "%")
    emit("sts_csv1:" + SYMBOL + ", " + str(swing_trade_score) + ", " + str(swing_trade_high_score) + ", " + str(int(round(swing_trade_score_precent, 2))) + ", " + csv_date)
    emit("Swing trade score CSV2 values = Score, SYMBOL, Date, Price, Trailing EPS, Forward PE, Debt To Equity, ROE, Short Interest") 
    emit("sts_csv2:" + str(int(round(swing_trade_score_precent, 2))) + ", " + SYMBOL + ", " + csv_date + ", " + str(currentPrice) + ", " + str(trailingEps) + ", " + str(forwardPE) + ", " + str(debtToEquity) + ", " + str(returnOnEquity) + ", " + str(round(shortInterest, 2)))

    # ---- end of the generated part ----
    return {'Legacy_Score': swing_trade_score, 'Legacy_Max': swing_trade_high_score,
            'Legacy_Percent': int(round(swing_trade_score_precent, 2)), 'text': '\n'.join(lines) + '\n'}
