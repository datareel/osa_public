# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Finviz Elite data via the authenticated CSV export (subscription only).

Finviz Elite (https://finviz.com/elite.ashx) exposes the screener as a direct CSV download at
elite.finviz.com/export.ashx with an auth token. Unlike scraping the screener page (finvizfinance),
this is sanctioned for subscribers and is not served the Cloudflare bot wall, so it works from any IP.

The token is read from the FINVIZ_AUTH_TOKEN environment variable (or passed in). It is a credential:
keep it out of source control, argv and logs.
"""
