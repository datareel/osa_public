# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The Interactive Brokers API of the SIP trader: a framework only, not built yet (see apis/framework.py).

Planned: the TWS API through IB Gateway (logged in by the account owner; paper 4002, live 4001). A slot in
PROD too (cpp/osa_trader/broker_apis.h, a C++ adapter to come; osa_prod has no Python broker adapters).
Credentials will come from the environment only (IBKR_<MODE>_...), never from a settings file; its data
stays in $OSA_DATA/trading/ibkr/<mode> and its trading profiles in $OSA_DATA/trading/ibkr/.
API documentation: https://www.interactivebrokers.com/campus/ibkr-api-page/
"""

from __future__ import annotations

from .framework import FRAMEWORK_DEFAULTS, FRAMEWORK_LIMITS, not_built

NAME = 'ibkr'
TITLE = 'Interactive Brokers'
IMPLEMENTED = False
DOCS = 'https://www.interactivebrokers.com/campus/ibkr-api-page/'
CREDENTIAL_ENV = 'IBKR_<MODE>_...'

API_DEFAULTS = dict(FRAMEWORK_DEFAULTS)
API_LIMITS = dict(FRAMEWORK_LIMITS)


def make_broker(mode: str, paths, env=None, read_only: bool = False):
    not_built(TITLE, mode)
