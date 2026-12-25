# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""gui: the window models, with no toolkit code: data in, rows and text out.

model.py  the cockpit's core cards, manager and readiness lines, alerts, a day's trades and journal, the settings form
          (checked by the loader's own rules, written atomically), the SIP plan rows and report CSVs, and the manual
          trade tickets (manual_order/1 request files the manager applies; no broker)
pages.py  the Hold, Confidence, Report, System and Memory pages and the news window

Every reader is read only and fail safe: a missing file is a note, never an error. The windows themselves, the
launcher and the Picks page are not in the twin yet."""
