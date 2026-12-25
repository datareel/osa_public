# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""public_docs_scan_self: the public scan must catch each kind of private detail (one planted line per kind) and pass
a clean tree. The planted name is a made-up word added to the term set for the test (the real names live only in
the local, never-committed terms file); the matching itself is what is tested."""
import os
import shutil
import tempfile
import unittest

from tests.guards import scan

PLANTED = "zqxprivhost"   # a made-up name standing in for a host / person


class PublicDocsScanSelf(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.mkdtemp(prefix="osa_pubscan_")
        os.makedirs(os.path.join(self.t, "docs"))
        self.terms = scan.PrivateTerms([])
        self.terms.add(PLANTED, "sub")
        self.terms.add("zqxword", "word")
        self.write("CHANGELOG.md", "# clean\n")
        self.write("docs/a.md", "nothing private here; @reboot and 1/10000 dollar are fine; one AI Trader\n")

    def tearDown(self):
        shutil.rmtree(self.t, ignore_errors=True)

    def write(self, rel, text):
        p = os.path.join(self.t, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w") as f:
            f.write(text)

    def bad(self):
        return scan.scan_public(self.t, self.terms)

    def test_clean_tree_passes(self):
        self.assertEqual(self.bad(), {})

    def test_every_planted_kind_in_docs_is_caught(self):
        for line in ["see /home/someone/x", "under ~/osa_data", "copied to the " + PLANTED, "on " + PLANTED.upper() + "-2",
                     "the zqxword box", "10.1.2.3 answered", "mail me@mail-host.org", "key sk-ant-abc",
                     "crontab line 133", "made +150.92", "lost $974", "runs on claude-sonnet-9", "a gpt-4 run",
                     "backend " + "claude" + "_code"]:
            self.write("CHANGELOG.md", line + "\n")
            self.assertNotEqual(self.bad(), {}, "not caught: " + line)

    def test_docs_folder_is_scanned(self):
        self.write("docs/b.md", "under ~/osa_data\n")
        self.assertIn(os.path.join("docs", "b.md"), self.bad())

    def test_word_terms_need_a_whole_word(self):
        self.write("CHANGELOG.md", "the zqxwordy box and prezqxword\n")
        self.assertEqual(self.bad(), {})

    def test_example_addresses_pass(self):
        self.write("CHANGELOG.md", "mail someone@example.com\n")
        self.assertEqual(self.bad(), {})

    def test_code_is_scanned(self):
        self.write("python/osa/ok.py", 'data = os.path.expanduser("~/osa_public_data")\nprice = f"${x:.2f}"\n')
        self.assertEqual(self.bad(), {})
        for line in ['host = "web1.%s.com"' % PLANTED, 'dest = "/home2/someone/osa_data"', "ip = '10.1.2.3'",
                     'model = "claude-opus-9"', 'backend = "claude' + '_code"', 'k = "-----BEGIN PRIVATE KEY"']:
            self.write("osa_prod/automate/bad.sh", line + "\n")
            self.assertIn(os.path.join("osa_prod", "automate", "bad.sh"), self.bad(), "not caught in code: " + line)
        # an engine line marked public-endpoint: waives only the home path and key value patterns
        for line in ['u = "https://x.vendor.com/rss/home/"   # public-endpoint: Vendor', "ip = '127.0.0.1'",
                     'tag = "-----BEGIN "']:
            self.write("osa_prod/automate/bad.sh", line + "\n")
            self.assertNotIn(os.path.join("osa_prod", "automate", "bad.sh"), self.bad(), "caught: " + line)
        for line in ["ip = '10.1.2.3'   # public-endpoint: Vendor", 'model = "claude-opus-9"   # guard-ok: x']:
            self.write("osa_prod/automate/bad.sh", line + "\n")
            self.assertIn(os.path.join("osa_prod", "automate", "bad.sh"), self.bad(), "not caught in code: " + line)
        os.remove(os.path.join(self.t, "osa_prod", "automate", "bad.sh"))

    def _with_env(self, value, fn):
        old = os.environ.get(scan.LOCAL_TERMS_ENV)
        if value is None:
            os.environ.pop(scan.LOCAL_TERMS_ENV, None)
        else:
            os.environ[scan.LOCAL_TERMS_ENV] = value
        try:
            return fn()
        finally:
            if old is None:
                os.environ.pop(scan.LOCAL_TERMS_ENV, None)
            else:
                os.environ[scan.LOCAL_TERMS_ENV] = old

    def test_local_terms_file_is_read(self):
        local = os.path.join(self.t, "terms.local")
        self.write("terms.local", "# notes\nZqxLocalHost\nzqxlw word\n")

        def check():
            entries = scan.load_terms()
            self.assertEqual(len(entries), 2)
            terms = scan.PrivateTerms(entries)
            self.assertTrue(terms.present)
            self.assertTrue(terms.find("on web.zqxlocalhost.net"))
            self.assertTrue(terms.find("the zqxlw box"))
            self.assertFalse(terms.find("the zqxlwy box"))
            self.write("terms.local", "zqx bogus\n")
            with self.assertRaises(ValueError):
                scan.load_terms()
        self._with_env(local, check)

    def test_a_named_terms_file_that_is_missing_fails(self):
        def check():
            with self.assertRaises(OSError):   # a typo in the variable never quietly turns the check off
                scan.load_terms()
        self._with_env(os.path.join(self.t, "missing.local"), check)

    def test_no_terms_file_skips_only_the_names(self):
        old = scan.LOCAL_TERMS_FILE
        scan.LOCAL_TERMS_FILE = os.path.join(self.t, "absent.local")
        try:
            def check():
                self.assertIsNone(scan.load_terms())
                terms = scan.PrivateTerms()
                self.assertFalse(terms.present)
                self.assertFalse(terms.find("anything"))
                self.write("CHANGELOG.md", "under ~/osa_data\n")   # the other checks still run
                self.assertNotEqual(scan.scan_public(self.t, terms), {})
            self._with_env(None, check)
        finally:
            scan.LOCAL_TERMS_FILE = old

    def test_terms_files_are_never_committed(self):
        with open(os.path.join(scan.REPO, ".gitignore")) as f:
            self.assertIn("python/tests/guards/private_terms.local", f.read().split())
        self.assertFalse(os.path.exists(os.path.join(scan.HERE, "private_terms.sha256")))

if __name__ == "__main__":
    unittest.main()
