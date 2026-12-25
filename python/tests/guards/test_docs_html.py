# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""docs_html: the HTML manual in docs/html matches docs/*.md (every page listed, none stale, no stray file).

Fix a failure with: python3 tools/docs/build_docs.py
"""
import contextlib
import importlib.util
import io
import os
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
BUILDER = os.path.join(ROOT, "tools", "docs", "build_docs.py")


def load_builder():
    spec = importlib.util.spec_from_file_location("osa_build_docs", BUILDER)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class DocsHtmlTest(unittest.TestCase):
    def test_html_manual_is_current(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = load_builder().main(["--check"])
        self.assertEqual(rc, 0, out.getvalue())


if __name__ == "__main__":
    unittest.main()
