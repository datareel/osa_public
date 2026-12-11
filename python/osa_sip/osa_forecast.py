#!/usr/bin/env python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The SIP forecast cone, Python side: fit | backtest | score | eval | bars | show (osa_sip/forecast/cli.py)."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from osa_sip.forecast.cli import main  # noqa: E402

if __name__ == '__main__':
    sys.exit(main())
