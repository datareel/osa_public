# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The site export and the trade report against the reference engine: tests/fixtures/site_synth (an invented data
folder, make_inputs.py: a replayed day, a short, carried positions in and out, an AI Trader with decisions and cost,
a code-named core that is not the production core, TAM / FAM hold books with open, waiting, closed and retired plans,
a cash deposit). expected/ is the reference engine's output at 2026-12-16 16:30 ET (make_goldens.sh); the twin must
print the same bytes. This replaces the reference engine's real-data cases (carry_*, site_hold_*, cash_flows_*),
which this tree does not ship."""
import contextlib
import io
import os
import shutil
import unittest

from osa.cli import osa_cli

from .scen import REPO, scratch

FX = os.path.join(REPO, "tests", "fixtures", "site_synth")
NOW = "2026-12-16T16:30"
CORES = ("public", "ai_trader", "open_momentum", "private_rules", "tam_public", "fam_public")


def text_of(p):
    try:
        with open(p, encoding="utf-8") as f:
            return f.read()
    except OSError:
        return ""


class SiteSynth(unittest.TestCase):
    def setUp(self):
        if not os.path.isfile(os.path.join(FX, "expected", "site.json")):
            self.skipTest("site_synth goldens not made yet (make_goldens.sh with the reference engine)")
        root = scratch("site_synth")
        self.prod_root = os.path.join(root, "prod_root")
        shutil.copytree(os.path.join(FX, "prod_root"), self.prod_root)
        for c in CORES:
            os.makedirs(os.path.join(self.prod_root, "cores", c), exist_ok=True)
            shutil.copy(os.path.join(REPO, "cores", c, "core.json"), os.path.join(self.prod_root, "cores", c, "core.json"))
        self.old = os.environ.get("OSA_PUBLIC_DATA")
        os.environ["OSA_PUBLIC_DATA"] = self.prod_root

    def tearDown(self):
        if self.old is None:
            os.environ.pop("OSA_PUBLIC_DATA", None)
        else:
            os.environ["OSA_PUBLIC_DATA"] = self.old

    def cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stderr(err):
            rc = osa_cli.main(list(argv), out)
        return rc, out.getvalue(), err.getvalue().replace(os.path.dirname(self.prod_root), "{tmp}")

    def test_site_export_print(self):
        rc, out, err = self.cli("export", "site", "--now", NOW, "--print")
        self.assertEqual(rc, 0, err)
        self.assertEqual(out, text_of(os.path.join(FX, "expected", "site.json")))
        self.assertEqual(err, text_of(os.path.join(FX, "expected", "site_notes.txt")))

    def test_trade_report_why(self):
        rc, out, err = self.cli("report", "trades", "--why", "--now", NOW)
        self.assertEqual(out + err, text_of(os.path.join(FX, "expected", "trades_why.txt")))


if __name__ == "__main__":
    unittest.main()
