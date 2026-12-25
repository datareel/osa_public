# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""Day replays against the reference engine: tests/fixtures/replay_synth (invented QZ.. tickers, bars, plan rows and
the AI Trader's recorded trade plans; make_inputs.py). expected/<core>/ is the reference engine's replay of the same
day (make_goldens.sh): the day summary, the journal and the decisions file must be byte-equal. Each core runs twice
and the runs must agree; every record says origin "replay". This replaces the frozen real days of the reference
engine's own replay test, which this tree does not ship."""
import json
import os
import unittest

from osa.calendar import market as cal
from osa.cores.runner import run_day
from osa.store.market_source import FixtureSource
from osa.core import json_io

from .scen import REPO, core, scratch

FX = os.path.join(REPO, "tests", "fixtures", "replay_synth")
DAY = "2026-12-16"
PROMPTS = os.path.join(REPO, "osa_prod", "cpp", "prompts")
CORES = ("ai_trader", "open_momentum", "private_rules", "public", "short_bias")


def text_of(p):
    try:
        with open(p, encoding="utf-8") as f:
            return f.read()
    except OSError:
        return ""


def jsonl(p):
    return [json.loads(l) for l in text_of(p).splitlines() if l.strip()]


class ReplaySynth(unittest.TestCase):
    def run_core(self, name):
        want_dir = os.path.join(FX, "expected", name)
        if not os.path.isfile(os.path.join(want_dir, "summary.json")):
            self.skipTest("replay_synth goldens not made yet (make_goldens.sh with the reference engine)")
        cfg = core(name)
        if name == "ai_trader":
            cfg.ai.backend = "recorded"
        day = cal.parse_date(DAY)
        a, b = scratch("rps_%s_a" % name), scratch("rps_%s_b" % name)
        x = run_day(cfg, FixtureSource(os.path.join(FX, "days", name)), day, a, PROMPTS)
        y = run_day(cfg, FixtureSource(os.path.join(FX, "days", name)), day, b, PROMPTS)
        self.assertTrue(text_of(os.path.join(a, "journal.jsonl")))
        for f in ("journal.jsonl", "decisions.jsonl"):
            self.assertEqual(text_of(os.path.join(a, f)), text_of(os.path.join(b, f)), f)
            for r in jsonl(os.path.join(a, f)):
                self.assertEqual(r.get("origin"), "replay", f)
        self.assertEqual(x.to_json(), y.to_json())
        self.assertEqual(json_io.dump1(x.to_json()) + "\n", text_of(os.path.join(want_dir, "summary.json")))
        for f in ("journal.jsonl", "decisions.jsonl"):
            self.assertEqual(text_of(os.path.join(a, f)), text_of(os.path.join(want_dir, f)), f)

    def test_ai_trader(self):
        self.run_core("ai_trader")

    def test_open_momentum(self):
        self.run_core("open_momentum")

    def test_private_rules(self):
        self.run_core("private_rules")

    def test_public(self):
        self.run_core("public")

    def test_short_bias(self):
        self.run_core("short_bias")


if __name__ == "__main__":
    unittest.main()
