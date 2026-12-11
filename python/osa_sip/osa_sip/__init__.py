# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""OSA SIP (Open Stock Analysis Stocks In Play Model), Datareel Software Development.

Finds the stocks traders are watching today: it builds a candidate list from the Finviz screener
tables (overview, technical, performance and ownership, joined by ticker; Yahoo's most active,
gainers and losers lists when Finviz is unavailable), pre-screens it for activity, then scores the
best candidates on relative volume, price move and gap, range, news and fresh Parabolic SAR, MACD,
ADX and breakout signals. Writes the top 10 long and top 10 short stocks in play as CSV files, an
HTML report and a watch list under ~/osa_data/screeners/sip.

NOTICE: Output is a rules based estimate from public market data. It is not financial advice.
"""

__version__ = "1.0.0"
