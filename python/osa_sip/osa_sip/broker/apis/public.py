# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The Public.com API of the SIP trader: a framework only, not built yet (see apis/framework.py).

Planned: Public.com REST API (API key). A slot in PROD too (cpp/osa_trader/broker_apis.h).
Credentials will come from the environment only (PUBLIC_<MODE>_...), never from a settings file; its data
stays in $OSA_DATA/trading/public/<mode> and its trading profiles in $OSA_DATA/trading/public/.
API documentation: https://public.com/api/docs
"""

from __future__ import annotations

from .framework import FRAMEWORK_DEFAULTS, FRAMEWORK_LIMITS, not_built

NAME = 'public'
TITLE = 'Public.com'
IMPLEMENTED = False
DOCS = 'https://public.com/api/docs'
CREDENTIAL_ENV = 'PUBLIC_<MODE>_...'

API_DEFAULTS = dict(FRAMEWORK_DEFAULTS)
API_LIMITS = dict(FRAMEWORK_LIMITS)


def make_broker(mode: str, paths, env=None, read_only: bool = False):
    not_built(TITLE, mode)
