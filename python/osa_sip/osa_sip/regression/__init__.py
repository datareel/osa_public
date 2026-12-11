# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
OSA SIP regression models: what the SIP model and the SIP trader keep getting wrong, fed back as
corrections they apply automatically.

  SIP regression (sip_model.py)            the picks' score bias by session, the features that keep
                                           predicting losses (a ridge regression on the score's miss),
                                           and the entry, target and stop distances that miss
  SIP trader regression (trader_model.py)  the trader's fills, missed winners, session results and
                                           broker refusals, per account mode and per broker API

Each model writes $OSA_DATA/var/osa_regression/<model>/corrections.json (store.py) and a "what to do
better" report (report.py). SIP runs (daytrade.py) and SIP trader cycles (broker/trader.py) read the
file through apply.py: a missing, stale (over max_age_hours) or invalid file means no corrections, and
every correction is capped and shrunk toward none while it has few results. Corrections never raise a
position's size, the exposure, the daily loss or order limits, and never lower a score floor.

A regression process manager per model (manager.py) refits when the inputs change. It runs on the
primary node by default and can be shed to the backup node (placement); either node runs it when the
other is down. NOTICE: rules based statistics from past results, not financial advice.
"""

MODELS = ('sip', 'sip_trader')
