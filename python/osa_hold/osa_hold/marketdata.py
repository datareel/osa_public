# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Market data access: the shared OSA provider (python/get_market_data/yfinance/provider.py), re-exported so the
runs can still be handed a different or fake provider in the tests. Its history_many() reads the bars of a
whole stock pool in a few batch downloads.
"""

from __future__ import annotations

import os
import sys

_PYTHON_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _PYTHON_DIR not in sys.path:
    sys.path.insert(0, _PYTHON_DIR)

from get_market_data.yfinance.provider import YahooProvider  # noqa: E402,F401
