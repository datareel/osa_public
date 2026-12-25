# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""tools/sync/prod_diff.py on a scratch repository standing in for the production one: the commits since the last
sync, every changed file sorted into its sync groups, the scrub scan of the changed files, --mark, and the production
repository left exactly as it was."""
import io
import os
import sys
import subprocess
import unittest

from tests import scen

# tools/ is at the repository root, beside python/: found when the tests run from python/ too
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
from tools.sync import prod_diff


def run(repo, *args):
    env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.com", GIT_COMMITTER_NAME="t",
               GIT_COMMITTER_EMAIL="t@example.com")
    return subprocess.run(["git", "-C", repo] + list(args), check=True, capture_output=True, env=env).stdout


def put(repo, rel, text):
    p = os.path.join(repo, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w") as f:
        f.write(text)


class ProdDiff(unittest.TestCase):
    def setUp(self):
        self.repo = scen.scratch("prod_diff_repo")
        run(self.repo, "init", "-q", "-b", "main")
        put(self.repo, "README.md", "engine\n")
        run(self.repo, "add", "-A")
        run(self.repo, "commit", "-q", "-m", "start")
        self.base = run(self.repo, "rev-parse", "HEAD").decode().strip()
        put(self.repo, "cpp/src/data/news/x.cpp", "int x;\n")
        put(self.repo, "cpp/src/gui/w.cpp", "int w;\n")
        put(self.repo, "cpp/tests/fixtures/day_2026-01-02/a.json", "{}\n")
        put(self.repo, "automate/osa_takeover.sh", "true\n")
        put(self.repo, "automate/run.sh", "cat /" + "home/someone/file\n")   # a planted home path
        put(self.repo, "etc/jobs.json", "{}\n")
        put(self.repo, "python/bridge/b.py", "pass\n")
        put(self.repo, "docs/news_service.md", "news\n")
        run(self.repo, "add", "-A")
        run(self.repo, "commit", "-q", "-m", "change things")
        self.state = prod_diff.STATE
        self.saved = open(self.state).read() if os.path.exists(self.state) else None

    def tearDown(self):
        if self.saved is None:
            if os.path.exists(self.state):
                os.remove(self.state)
        else:
            with open(self.state, "w") as f:
                f.write(self.saved)

    def test_groups(self):
        g = prod_diff.groups_of
        self.assertEqual(g("cpp/src/data/news/x.cpp"), ["cpp", "python twin"])
        self.assertEqual(g("cpp/src/gui/w.cpp"), ["cpp"])
        self.assertEqual(g("cpp/tests/fixtures/day/a.json"), ["fixture"])
        self.assertEqual(g("automate/osa_takeover.sh"), ["takeover"])
        self.assertEqual(g("automate/run.sh"), ["automate"])
        self.assertEqual(g("etc/jobs.json"), ["config"])
        self.assertEqual(g("python/bridge/b.py"), ["left out"])
        self.assertEqual(g("CHANGELOG.md"), ["docs"])

    def test_targets(self):
        t = prod_diff.target_of
        self.assertEqual(t("cpp/src/gui/w.cpp"), "osa_prod/cpp/src/gui/w.cpp")
        self.assertEqual(t("automate/run.sh"), "osa_prod/automate/run.sh")
        self.assertEqual(t("cpp/tests/fixtures/day/a.json"), "")
        self.assertEqual(t("automate/hooks/pre-commit"), "")
        self.assertEqual(t("etc/jobs.json"), "")

    def test_report_and_mark_leave_the_repo_alone(self):
        before = run(self.repo, "status", "--porcelain") + run(self.repo, "rev-parse", "HEAD")
        out = io.StringIO()
        self.assertEqual(prod_diff.main([self.repo, "--since", self.base], out), 0)
        t = out.getvalue()
        self.assertIn("1 new commit(s)", t)
        self.assertIn("change things", t)
        self.assertIn("python twin (1)\n  A cpp/src/data/news/x.cpp", t)
        self.assertIn("cpp (2)\n  A cpp/src/data/news/x.cpp -> osa_prod/cpp/src/data/news/x.cpp\n", t)
        self.assertIn("  A automate/run.sh -> osa_prod/automate/run.sh\n", t)
        self.assertIn("fixture (1)", t)
        self.assertIn("takeover (1)", t)
        self.assertIn("left out (1)", t)
        self.assertIn("automate/run.sh: 1 line(s): home path", t)
        self.assertNotIn("python/bridge/b.py:", t)
        out = io.StringIO()
        prod_diff.main([self.repo, "--since", self.base, "--mark"], out)
        head = run(self.repo, "rev-parse", "HEAD").decode().strip()
        self.assertEqual(open(self.state).read().strip(), head)
        out = io.StringIO()
        prod_diff.main([self.repo], out)
        self.assertIn("0 new commit(s)", out.getvalue())
        self.assertEqual(run(self.repo, "status", "--porcelain") + run(self.repo, "rev-parse", "HEAD"), before)

    def test_first_run_needs_since(self):
        if os.path.exists(self.state):
            os.remove(self.state)
        with self.assertRaises(SystemExit):
            prod_diff.main([self.repo], io.StringIO())


if __name__ == "__main__":
    unittest.main()
