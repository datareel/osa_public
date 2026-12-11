# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Public: today's SIP model and SIP trader as a core. Every method calls today's function unchanged, with the
arguments it was given, so Public is the existing model exactly; the modules are imported when a method is
first used (pandas), never at import time.
"""

from __future__ import annotations

from .base import Core


class Public(Core):
    title = 'Public'

    # screener
    def build_universe(self, *args, **kwargs):
        from ..universe import build_universe
        return build_universe(*args, **kwargs)

    # indicators
    def calculate_indicators(self, *args, **kwargs):
        from ..indicators import calculate_indicators
        return calculate_indicators(*args, **kwargs)

    def classify_trend(self, *args, **kwargs):
        from ..indicators import classify_trend
        return classify_trend(*args, **kwargs)

    # sip_score
    def measure(self, *args, **kwargs):
        from ..signals import measure
        return measure(*args, **kwargs)

    def score(self, *args, **kwargs):
        from ..signals import score
        return score(*args, **kwargs)

    def plan(self, *args, **kwargs):
        from ..signals import plan
        return plan(*args, **kwargs)

    def reasons(self, *args, **kwargs):
        from ..signals import reasons
        return reasons(*args, **kwargs)

    # daytrade
    def daytrade_score(self, *args, **kwargs):
        from .. import daytrade
        return daytrade.score(*args, **kwargs)

    def daytrade_plan(self, *args, **kwargs):
        from .. import daytrade
        return daytrade.plan(*args, **kwargs)

    def daily_profile(self, *args, **kwargs):
        from .. import daytrade
        return daytrade.daily_profile(*args, **kwargs)

    # lists
    def build_lists(self, *args, **kwargs):
        from .. import daytrade
        return daytrade.build(*args, **kwargs)

    def session_list(self, *args, **kwargs):
        from .. import daytrade
        return daytrade.session_list(*args, **kwargs)

    # intraday
    def intraday_analyze(self, *args, **kwargs):
        from .. import intraday
        return intraday.analyze(*args, **kwargs)

    def timing_profile(self, *args, **kwargs):
        from .. import intraday
        return intraday.timing_profile(*args, **kwargs)

    def extended_profile(self, *args, **kwargs):
        from .. import intraday
        return intraday.extended_profile(*args, **kwargs)

    # regression
    def sip_corrections(self, *args, **kwargs):
        from ..regression import apply
        return apply.sip_corrections(*args, **kwargs)

    def sip_row(self, *args, **kwargs):
        from ..regression import apply
        return apply.sip_row(*args, **kwargs)

    def trader_corrections(self, *args, **kwargs):
        from ..regression import apply
        return apply.trader_corrections(*args, **kwargs)

    # trading
    def entry_mode(self, *args, **kwargs):
        from ..broker import strategy
        return strategy.entry_mode(*args, **kwargs)

    def exit_mode(self, *args, **kwargs):
        from ..broker import strategy
        return strategy.exit_mode(*args, **kwargs)

    def buy_levels(self, *args, **kwargs):
        from ..broker import strategy
        return strategy.buy_levels(*args, **kwargs)

    def entry_intents(self, *args, **kwargs):
        from ..broker import planner
        return planner.entry_intents(*args, **kwargs)

    def exit_intents(self, *args, **kwargs):
        from ..broker import planner
        return planner.exit_intents(*args, **kwargs)

    # risk
    def check_entry(self, *args, **kwargs):
        from ..broker import risk
        return risk.check_entry(*args, **kwargs)

    def position_slots(self, *args, **kwargs):
        from ..broker import conditions
        return conditions.position_slots(*args, **kwargs)

    def goal_risk(self, *args, **kwargs):
        from ..broker import agbrf
        return agbrf.risk_for(*args, **kwargs)
