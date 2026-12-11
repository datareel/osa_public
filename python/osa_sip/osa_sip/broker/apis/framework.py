# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The bare framework of a broker API that is in the SIP trader's API stack but not built yet (personal,
2026-10-30: Alpaca, Interactive Brokers, Schwab and Tradier "set up a bare bones framework so they can be
added in the future", all brokers running in parallel, each with its own trading profile).

A framework module has what the GUIs and the trader need to list it, show its settings and keep its
data apart (trading/<api>/...), and refuses to connect: make_broker raises TradeConfigError, so a
trader run for it stops before any order. To build one out: write its broker class (the BrokerAPI
methods in apis/__init__.py, like webull.WebullBroker), its credentials_from_env, make_broker, and set
IMPLEMENTED = True; then turn it on in the SIP Trader API Settings window.
"""

from __future__ import annotations

from ..settings import TradeConfigError

# Settings every framework API has; a built API adds its own (rate limits, retries, caches, ...)
FRAMEWORK_DEFAULTS = {'enabled': False}
FRAMEWORK_LIMITS = {'enabled': ('bool', None, None)}


def not_built(title: str, mode: str):
    raise TradeConfigError(f"the {title} API is a framework only (not built yet): no {mode} trading through it")
