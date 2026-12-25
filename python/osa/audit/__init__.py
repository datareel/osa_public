# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""audit: the one audit path (events), its default sink (a hash-chained JSON-lines file per day, sealed each day)
and the daily anchoring of the day seals (file writers only in the twin: it starts no outside process)."""
