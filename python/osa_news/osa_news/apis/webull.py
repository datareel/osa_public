# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Webull news - FRAMEWORK ONLY (IMPLEMENTED False): settings and key names are in place, fetch() is not written yet.
Webull OpenAPI has no documented news endpoint for the SIP trader account; the app news feed is not an API. Placeholder for when one is offered (keys would be the SIP trader ones in ~/.config/osa/webull.env).
"""

from __future__ import annotations

from .framework import Framework


class WebullNews(Framework):
    NAME = 'webull'
    TITLE = 'Webull news'
    KIND = 'per_symbol'
    KEYS = ()
    DEFAULTS = {'enabled': False, 'poll_sec': 600, 'slow_poll_sec': 3600, 'rate_per_min': 10, 'batch_size': 1}
    DOC = """Webull OpenAPI has no documented news endpoint for the SIP trader account; the app news feed is not an API. Placeholder for when one is offered (keys would be the SIP trader ones in ~/.config/osa/webull.env)."""


API = WebullNews
