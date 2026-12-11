# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The E*TRADE API of the SIP trader: a framework only, not built yet (see apis/framework.py).

Planned: E*TRADE REST API (OAuth 1, the token renewed daily). A slot in PROD too
(cpp/osa_trader/broker_apis.h, a C++ adapter to come; osa_prod has no Python broker adapters).
Credentials will come from the environment only (ETRADE_<MODE>_...), never from a settings file; its data
stays in $OSA_DATA/trading/etrade/<mode> and its trading profiles in $OSA_DATA/trading/etrade/.
API documentation: https://developer.etrade.com/home
"""

from __future__ import annotations

from .framework import FRAMEWORK_DEFAULTS, FRAMEWORK_LIMITS, not_built

NAME = 'etrade'
TITLE = 'E*TRADE'
IMPLEMENTED = False
DOCS = 'https://developer.etrade.com/home'
CREDENTIAL_ENV = 'ETRADE_<MODE>_...'

API_DEFAULTS = dict(FRAMEWORK_DEFAULTS)
API_LIMITS = dict(FRAMEWORK_LIMITS)


def make_broker(mode: str, paths, env=None, read_only: bool = False):
    not_built(TITLE, mode)
