# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""Model edge_rules: a PRIVATE CORE STUB (the twin of the public copy's cpp/src/cores/edge_rules.cpp stub).

The edge cores' rules are private and are not published (docs/engine/edge_cores.md). This stub keeps the interface
that the manager and the runner call: make_edge_strategy builds a model that watches nothing, places no order and
reports "private core stub" in its status. The cores that name this model (cores/tqqq_trend, cores/runner_shorts)
ship disabled with no rule parameters.

EdgeInput is the record of what a day used of a core's own file, kept once at its first use in the day's
inputs.jsonl (A498); the manager keeps the mechanism, and the stub never uses it.
The guard python/tests/guards/test_private_stubs.py fails if real logic comes back into this file."""
from osa.trading.strategy import Strategy

STUB = "private core stub"


class EdgeInput:
    """what a day used of the core's file (A498): have/content/why as recorded, keep(content, why) to record once"""

    def __init__(self, have=False, content=None, why="", keep=None):
        self.have, self.content, self.why, self.keep = have, content, why, keep
        self._kept = False

    def used(self, content, why):
        """the first use records the content (or None with why); later uses change nothing"""
        if self.have or self._kept:
            return
        self._kept = True
        if self.keep is not None:
            self.keep(content, why)


class PrivateEdgeStub(Strategy):
    """the stub model: no signal, no order"""

    def __init__(self, setup):
        super().__init__()
        self.setup = setup

    def name(self):
        return "edge_stub"

    def status(self):
        return {"setup": self.setup, "stub": STUB}


def make_edge_strategy(setup, folder, day, input=None):
    """the model of an edge_rules core (the stub: every setup alike)"""
    return PrivateEdgeStub(setup)
