# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""feeds: the twin's own data feed (docs/own_data_feed.md). Off by default; opt-in and gated.

A live transport for the SAME requests the twin already builds (the market, news, calendar and list requests): the
host-free request is mapped onto the one table of public endpoints (endpoints.py), the developer's own keys are filled
in (keys.py), the answer comes back through the services' existing parsers, so a live run and a replay of the same
answers write the same files. Nothing is sent unless every gate is open (gates.py): the twin owns the feeds
(etc/feeds_owner.json says "osa_public"), the command was given --live, the keys come only from the developer's
environment or key file, and every write stays in $OSA_PUBLIC_DATA.

This is the ONLY package of the Python code base that may import a network module
(python/tests/guards/test_no_market_data_feeds.py). No broker host is in the table and no order request exists here. On a
machine where the production engine owns the feeds the twin must not take them: leave feeds_owner.json alone there."""
