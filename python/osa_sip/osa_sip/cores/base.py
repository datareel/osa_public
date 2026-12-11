# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The Core class: one method per stage of the SIP model and the SIP trader, the slots a core keeps, retunes or
replaces (registry.STAGES).

  stage        methods                                         today's code (cores/public.py calls it)
  screener     build_universe                                  universe.build_universe
  indicators   calculate_indicators, classify_trend            indicators.*
  sip_score    measure, score, plan, reasons                   signals.*
  daytrade     daytrade_score, daytrade_plan, daily_profile    daytrade.score / plan / daily_profile
  lists        build_lists, session_list                       daytrade.build / session_list
  intraday     intraday_analyze, timing_profile, extended_profile   intraday.*
  regression   sip_corrections, sip_row, trader_corrections    regression/apply.*
  trading      entry_mode, exit_mode, buy_levels, entry_intents, exit_intents   broker/strategy, planner
  risk         check_entry, position_slots, goal_risk          broker/risk, conditions, agbrf

A core with no code of its own is Public with a manifest (registry.load_manifest); a core that replaces a stage
subclasses Public (cores/<name>.py) and overrides only that stage's methods. Phase 1 builds the slots; the SIP
run and the trader still call today's functions directly, so behavior cannot change. Phase 5 routes the stages
through the selected core and moves the scoring weights into its manifest.
"""

from __future__ import annotations

from . import registry


class Core:
    """A SIP core: its manifest (registry.load_manifest) and one method per stage. Every method of the base
    class raises NotImplementedError; Public (public.py) implements them all with today's functions."""

    title = 'core'

    def __init__(self, info: registry.Core | None = None):
        self.info = info

    @property
    def name(self) -> str:
        return self.info.name if self.info else registry.PUBLIC

    @property
    def manifest(self) -> dict:
        return self.info.manifest if self.info else dict(registry.MANIFEST_DEFAULTS, name=registry.PUBLIC)

    def stage_options(self, stage: str) -> dict:
        """The manifest's options for one stage ({} when it keeps the base core's)."""
        if stage not in registry.STAGES:
            raise KeyError(stage)
        return dict(self.manifest.get('stages', {}).get(stage, {}))

    def _todo(self, stage: str):
        raise NotImplementedError(f"core {self.name} has no {stage} stage")

    # screener
    def build_universe(self, *args, **kwargs):
        self._todo('screener')

    # indicators
    def calculate_indicators(self, *args, **kwargs):
        self._todo('indicators')

    def classify_trend(self, *args, **kwargs):
        self._todo('indicators')

    # sip_score
    def measure(self, *args, **kwargs):
        self._todo('sip_score')

    def score(self, *args, **kwargs):
        self._todo('sip_score')

    def plan(self, *args, **kwargs):
        self._todo('sip_score')

    def reasons(self, *args, **kwargs):
        self._todo('sip_score')

    # daytrade
    def daytrade_score(self, *args, **kwargs):
        self._todo('daytrade')

    def daytrade_plan(self, *args, **kwargs):
        self._todo('daytrade')

    def daily_profile(self, *args, **kwargs):
        self._todo('daytrade')

    # lists
    def build_lists(self, *args, **kwargs):
        self._todo('lists')

    def session_list(self, *args, **kwargs):
        self._todo('lists')

    # intraday
    def intraday_analyze(self, *args, **kwargs):
        self._todo('intraday')

    def timing_profile(self, *args, **kwargs):
        self._todo('intraday')

    def extended_profile(self, *args, **kwargs):
        self._todo('intraday')

    # regression
    def sip_corrections(self, *args, **kwargs):
        self._todo('regression')

    def sip_row(self, *args, **kwargs):
        self._todo('regression')

    def trader_corrections(self, *args, **kwargs):
        self._todo('regression')

    # trading
    def entry_mode(self, *args, **kwargs):
        self._todo('trading')

    def exit_mode(self, *args, **kwargs):
        self._todo('trading')

    def buy_levels(self, *args, **kwargs):
        self._todo('trading')

    def entry_intents(self, *args, **kwargs):
        self._todo('trading')

    def exit_intents(self, *args, **kwargs):
        self._todo('trading')

    # risk
    def check_entry(self, *args, **kwargs):
        self._todo('risk')

    def position_slots(self, *args, **kwargs):
        self._todo('risk')

    def goal_risk(self, *args, **kwargs):
        self._todo('risk')


# Every stage method of Core, by stage (tests check each is implemented by Public)
STAGE_METHODS = {
    'screener': ('build_universe',),
    'indicators': ('calculate_indicators', 'classify_trend'),
    'sip_score': ('measure', 'score', 'plan', 'reasons'),
    'daytrade': ('daytrade_score', 'daytrade_plan', 'daily_profile'),
    'lists': ('build_lists', 'session_list'),
    'intraday': ('intraday_analyze', 'timing_profile', 'extended_profile'),
    'regression': ('sip_corrections', 'sip_row', 'trader_corrections'),
    'trading': ('entry_mode', 'exit_mode', 'buy_levels', 'entry_intents', 'exit_intents'),
    'risk': ('check_entry', 'position_slots', 'goal_risk'),
}


def load(info: registry.Core | None = None) -> Core:
    """The Core object of a resolved core: Public for 'public' and for every core based on it (phase 1 has no
    other stage code)."""
    from .public import Public
    if info is not None and info.manifest.get('base', registry.PUBLIC) != registry.PUBLIC and info.name != registry.PUBLIC:
        raise registry.CoreError(f"core {info.name}: base {info.manifest['base']!r} is not supported yet (public only)")
    return Public(info)
