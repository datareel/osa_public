# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Polygon.io ticker news - FRAMEWORK ONLY (IMPLEMENTED False): settings and key names are in place, fetch() is not written yet.
Endpoint: https://api.polygon.io/v2/reference/news?ticker=SYM&published_utc.gte=ISO&limit=50 (apiKey). Needs POLYGON_API_KEY.
"""

from __future__ import annotations

from .framework import Framework


class PolygonNews(Framework):
    NAME = 'polygon'
    TITLE = 'Polygon.io ticker news'
    KIND = 'per_symbol'
    KEYS = ('POLYGON_API_KEY',)
    DEFAULTS = {'enabled': False, 'poll_sec': 120, 'slow_poll_sec': 3600, 'rate_per_min': 5, 'batch_size': 1}
    DOC = """Endpoint: https://api.polygon.io/v2/reference/news?ticker=SYM&published_utc.gte=ISO&limit=50 (apiKey). Needs POLYGON_API_KEY."""


API = PolygonNews
