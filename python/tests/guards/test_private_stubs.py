# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""private_stubs: the private cores' code ships as stubs (the edge cores, owner decision 12/24). Fails when real
logic comes back into a stub file: a copy sync that brought the production content over, or an edit that grew one.
The stub files are tools/sync/prod_diff.py's STUB_ON_SYNC (their places in this tree)."""
import json
import os
import sys
import re
import unittest

from tests.guards import scan

# tools/ is at the repository root, beside python/: found when the tests run from python/ too
sys.path.insert(0, scan.REPO)
from tools.sync import prod_diff

REPO = scan.REPO
MARK = re.compile(r"private core stub", re.I)
# words of the rules a stub must not hold (thresholds, setups' mechanics, study wording)
RULE_WORDS = re.compile(r"usual[ _]move|UsualDay|STOP_PCT|MAX_FEE|GAP_MIN|DOUBLED|borrow|vwap|ten year|10 year|"
                        r"on_minute|on_fill|submit\(|OrderIntent|checks\(\)", re.I)
MAX_LINES = {".h": 45, ".cpp": 30, ".py": 60}


def read(rel):
    with open(os.path.join(REPO, rel), encoding="utf-8") as f:
        return f.read()


def code_part(text, ext):
    """the text without its comment lines (a stub may say in words what it stands in for)"""
    lead = "#" if ext == ".py" else "//"
    return "\n".join(l for l in text.splitlines() if not l.strip().startswith(lead))


class PrivateStubs(unittest.TestCase):
    def test_every_stub_file_is_there(self):
        for prod, here in prod_diff.STUB_ON_SYNC.items():
            for rel in here:
                self.assertTrue(os.path.isfile(os.path.join(REPO, rel)), rel)
            self.assertEqual(prod_diff.groups_of(prod), ["stub on sync"], prod)

    def test_model_stubs_hold_no_rules(self):
        for rel in ("osa_prod/cpp/src/cores/edge_rules.h", "osa_prod/cpp/src/cores/edge_rules.cpp",
                    "python/osa/cores/edge_rules.py"):
            t = read(rel)
            ext = os.path.splitext(rel)[1]
            self.assertTrue(MARK.search(t), rel + ": no 'private core stub' mark")
            self.assertLessEqual(len(t.splitlines()), MAX_LINES[ext], rel + ": longer than a stub")
            hits = RULE_WORDS.findall(code_part(t, ext))
            self.assertEqual(hits, [], rel + ": rule logic in a stub")

    def test_runners_selection_is_a_stub(self):
        t = read("osa_prod/cpp/src/data/market/market_runners.cpp")
        self.assertRegex(t, r"std::vector<Runner> runner_candidates\([^)]*\)\s*\{\s*return \{\};\s*\}")
        self.assertNotRegex(t, r"change\s*>=|day_before\s*>=")
        self.assertNotRegex(read("osa_prod/cpp/src/data/market/market_runners.h"), r"\d+% or more")
        self.assertNotIn("runners_job_lists_the_shorts", read("osa_prod/cpp/tests/test_market.cpp"))

    def test_stub_tests_test_the_stub(self):
        for rel in ("osa_prod/cpp/tests/test_edge_rules.cpp", "python/tests/test_edge_rules.py"):
            t = read(rel)
            self.assertTrue(MARK.search(t), rel)
            self.assertEqual(RULE_WORDS.findall(code_part(t, os.path.splitext(rel)[1])), [], rel)

    def test_cores_ship_disabled_with_no_rules(self):
        for n in ("tqqq_trend", "runner_shorts"):
            j = json.loads(read("cores/%s/core.json" % n))
            self.assertFalse(j["enabled"], n)
            self.assertNotIn("settings", j, n)
            self.assertEqual(set(j.get("edge", {})), {"setup"}, n)

    def test_jobs_and_docs_describe_no_rule(self):
        jobs = json.loads(read("etc/jobs.json"))["jobs"]
        d = next(j["description"] for j in jobs if j["name"] == "market_runners")
        self.assertNotRegex(d, r"\d+% or more")
        for rel in ("docs/engine/edge_cores.md", "docs/engine_only.md"):
            t = read(rel)
            self.assertNotRegex(t, r"\d+% or more|usual move|ten year|10 year", rel)


if __name__ == "__main__":
    unittest.main()


class NeverCopy(unittest.TestCase):
    """The production tree's private data (prod_diff.NEVER_COPY, the live cores' settings snapshot): not here in any
    form. Checked by name and by its schema tag, so the guard itself holds none of its values."""

    def tracked(self):
        import subprocess
        r = subprocess.run(["git", "-C", REPO, "ls-files", "-co", "--exclude-standard"], capture_output=True, text=True)
        return [l for l in r.stdout.splitlines() if l]

    def test_no_never_copy_file(self):
        for rel in self.tracked():
            name = os.path.basename(rel)
            self.assertFalse(name.startswith("live_core_settings"), rel)
            for prod in prod_diff.NEVER_COPY:
                self.assertNotEqual(name, os.path.basename(prod), rel)

    def test_no_snapshot_content_or_test(self):
        own = {"python/tests/guards/test_private_stubs.py", "tools/sync/prod_diff.py"}
        tag = "live_core_settings" + "/1"
        for rel in self.tracked():
            if rel in own or rel.startswith("docs/html/") or not rel.endswith((".json", ".cpp", ".h", ".py", ".md", ".sh", ".txt")):
                continue
            try:
                t = read(rel)
            except (OSError, UnicodeDecodeError):
                continue
            self.assertNotIn(tag, t, rel)
        t = read("osa_prod/cpp/tests/test_manual_switches.cpp")
        self.assertNotIn("every_manual_switch_is_off_in_the_live_cores", t)
        self.assertNotIn("live_core_settings_", t)
