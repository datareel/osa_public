# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
OSA SIP trader: turns the day trade top 10 into orders through a broker API (apis/, Webull first).

A separate process from the screener (osa_sip_trader.py). Modes: off (default), dry_run (no API calls)
and paper (the broker API's sandbox: Webull). Live trading is not enabled in this version. See
docs/sip_trader_design.md and docs/webull_openapi_notes.md.

NOTICE: Rules based automation from public market data. It is not financial advice.
"""
