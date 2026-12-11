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

# Example: Massive ticker news (and Benzinga news with the add-on), through the OSA news API stack (python/osa_news, apis/massive).
# Key: MASSIVE_API_KEY (massive.com)
# Limits: 5 requests a minute on the free plan
# Prints each symbol's headlines (time ET, rating, publisher, link), newest first.
#
#   ./news_example_massive.py [--symbols AAPL,XRX] [--since HOURS] [--limit N] [--json]

# -----------------------------------------------------------
import sys

from news_example_common import run

if __name__ == '__main__':
    sys.exit(run('massive', 'Massive ticker news (and Benzinga news with the add-on)'))

# -----------------------------------------------------------
# *******************************
# ********* End of File *********
# *******************************
