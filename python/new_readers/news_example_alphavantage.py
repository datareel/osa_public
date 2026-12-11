#!/usr/bin/env python3
# *******************************
# ******** Start of File ********
# *******************************
# -----------------------------------------------------------
# Python Script
# Operating System: RHEL/CENTOS
# Python version used: 3.x
# Produced By: DataReel Software Development Team
# File Creation Date: 10/31/2026
# Date Last Modified: 10/31/2026
# Copyright (c) 2026 DataReel Software Development
# -----------------------------------------------------------
# ------------- Program Description and Details -------------
# -----------------------------------------------------------
#
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

# NOTICE: Any program included in this distribution is only for data
# analysis. Output data should never be interpreted as any kind of
# financial advice. By using this software you are assuming the entire
# risk of interpreting the output data and agree that any financial loss
# or gain you incur is exclusively based on your interpretation and
# implementation. You agree the authors of this open source code cannot
# be held accountable for your financial loss or be given credit for
# your financial gain. Before making any financial decisions please
# consult a professional financial advisor, broker, or other licensed
# financial professional.

# Example: Alpha Vantage news and sentiment, through the OSA news API stack (python/osa_news, apis/alphavantage).
# Key: ALPHAVANTAGE_API_KEY (alphavantage.co)
# Limits: 25 requests a day free (news and sentiment may need a premium plan); this example asks one symbol
# Prints each symbol's headlines (time ET, rating, publisher, link), newest first.
#
#   ./news_example_alphavantage.py [--symbols AAPL,XRX] [--since HOURS] [--limit N] [--json]

# -----------------------------------------------------------
import sys

from news_example_common import run

# Default one symbol: every symbol is one request of the 25 a day.
sys.argv += [] if any(a.startswith('--symbols') for a in sys.argv) else ['--symbols', 'AAPL']

if __name__ == '__main__':
    sys.exit(run('alphavantage', 'Alpha Vantage news and sentiment'))

# -----------------------------------------------------------
# *******************************
# ********* End of File *********
# *******************************
