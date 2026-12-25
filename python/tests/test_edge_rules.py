# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The edge_rules cores in the public tree: a PRIVATE CORE STUB (osa/cores/edge_rules.py). Their core.json files load
(virtual only, the edge block names the setup only, shipped disabled), the model places no order and reports the stub,
and the record of a day's input (EdgeInput, A498) keeps its first use only."""
import copy
import json
import os
import unittest

from osa.cores.edge_rules import STUB, EdgeInput, make_edge_strategy
from osa.settings.settings import load_core_config

from . import scen
from .scen import core


class Settings(unittest.TestCase):
    def test_edge_settings(self):
        for n in ("tqqq_trend", "runner_shorts"):
            c = core(n)
            self.assertEqual(c.model, "edge_rules")
            self.assertEqual(c.run_mode, "virtual")
            with open(os.path.join(scen.REPO, "cores", n, "core.json")) as fh:
                j = json.load(fh)

            def refused(x):
                return load_core_config(x)[0] is None
            self.assertFalse(refused(j))
            for mode in ("paper", "live"):
                x = copy.deepcopy(j)
                x["run_mode"] = mode
                x["broker"] = "alpaca"   # no-feeds-ok: a broker name
                self.assertTrue(refused(x))
            x = copy.deepcopy(j)
            x["edge"]["gap"] = 0.3   # the rules are not settings
            self.assertTrue(refused(x))
            x = copy.deepcopy(j)
            x["edge"]["setup"] = "other"
            self.assertTrue(refused(x))
            x = copy.deepcopy(j)
            del x["edge"]
            self.assertTrue(refused(x))
            x = copy.deepcopy(j)
            x["model"] = "sip_rules"
            self.assertTrue(refused(x))


    def test_shipped_disabled_with_no_rule_parameters(self):
        for n in ("tqqq_trend", "runner_shorts"):
            with open(os.path.join(scen.REPO, "cores", n, "core.json")) as fh:
                j = json.load(fh)
            self.assertFalse(j["enabled"])
            self.assertNotIn("settings", j)
            self.assertEqual(set(j["edge"]), {"setup"})


class Stub(unittest.TestCase):
    def test_stub_places_nothing(self):
        for setup in ("index_trend", "runner_short"):
            s = make_edge_strategy(setup, "", "2026-12-11")
            self.assertEqual(s.name(), "edge_stub")
            self.assertEqual(s.watch(), [])
            self.assertEqual(s.status(), {"setup": setup, "stub": STUB})
            self.assertEqual(STUB, "private core stub")

    def test_edge_input_keeps_the_first_use_only(self):
        kept = []
        e = EdgeInput(keep=lambda c, w: kept.append((c, w)))
        e.used({"a": 1}, "")
        e.used({"a": 2}, "")
        self.assertEqual(kept, [({"a": 1}, "")])
        had = EdgeInput(have=True, content={"a": 0}, keep=lambda c, w: kept.append((c, w)))
        had.used({"a": 3}, "")
        self.assertEqual(len(kept), 1)


if __name__ == "__main__":
    unittest.main()
