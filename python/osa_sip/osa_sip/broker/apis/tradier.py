# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The Tradier API of the SIP trader: a framework only, not built yet (see apis/framework.py).

Planned: Tradier Brokerage API, sandbox (paper) and live accounts.
Credentials will come from the environment only (TRADIER_<MODE>_...), never from a settings file; its data
stays in $OSA_DATA/trading/tradier/<mode> and its trading profiles in $OSA_DATA/trading/tradier/.
API documentation: https://documentation.tradier.com/
"""

from __future__ import annotations

from .framework import FRAMEWORK_DEFAULTS, FRAMEWORK_LIMITS, not_built

NAME = 'tradier'
TITLE = 'Tradier'
IMPLEMENTED = False
DOCS = 'https://documentation.tradier.com/'
CREDENTIAL_ENV = 'TRADIER_<MODE>_...'

API_DEFAULTS = dict(FRAMEWORK_DEFAULTS)
API_LIMITS = dict(FRAMEWORK_LIMITS)


def make_broker(mode: str, paths, env=None, read_only: bool = False):
    not_built(TITLE, mode)
