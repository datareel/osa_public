# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""fixtures_private: the test fixtures must be publishable as they are (see fixtures_scan.py), and the scan must
catch what it is for."""
import base64
import gzip
import io
import os
import shutil
import tarfile
import tempfile
import unittest

from tests.guards import fixtures_scan, scan

FIXTURES = os.path.join(scan.REPO, "tests", "fixtures")


class FixturesPrivate(unittest.TestCase):
    def test_fixtures_are_clean(self):
        n, bad = fixtures_scan.scan_dir(FIXTURES)
        lines = ["%s: %s" % (k, "; ".join(v)) for k, v in sorted(bad.items())]
        self.assertEqual(bad, {}, "fixtures hold private data:\n" + "\n".join(lines))
        self.assertGreater(n, 0)

    def test_private_names_in_fixtures(self):
        terms = scan.PrivateTerms()
        if not terms.present:
            self.skipTest(scan.SKIP_NAMES)
        bad = fixtures_scan.scan_dir(FIXTURES, terms)[1]
        self.assertEqual(bad, {}, "private names in the fixtures: " + ", ".join(sorted(bad)))

    def test_scan_catches_planted_data(self):
        t = tempfile.mkdtemp(prefix="osa_fixscan_")
        try:
            terms = scan.PrivateTerms([])
            terms.add("zqxreader", "sub")
            def put(name, data):
                with open(os.path.join(t, name), "wb") as f:
                    f.write(data)
            put("ok.eml", b"From: alerts@benzinga.com\nTo: reader@example.com\nicon@2x.png\n")
            self.assertEqual(fixtures_scan.scan_dir(t, terms)[1], {})
            cases = {
                "plain.eml": b"To: someone@mail-host.org\n",
                "qp.eml": b"To: some=\none@mail-host.org\n",
                "pct.html": b"<a href='x?to=someone%40mail-host.org'>",
                "b64.html": b"<a href='x?d=" + base64.urlsafe_b64encode(b'{"email":"someone@mail-host.org"}') + b"'>",
                "name.txt": b"report for ZQXREADER\n",
                "name64.txt": base64.b64encode(b'{"reader":"zqxreader-1234"}') + b"\n",
            }
            for name, data in cases.items():
                for f in os.listdir(t):
                    os.remove(os.path.join(t, f))
                put(name, data)
                self.assertNotEqual(fixtures_scan.scan_dir(t, terms)[1], {}, "not caught: " + name)
                # a report never repeats the private part of an address
                self.assertNotIn("someone", repr(fixtures_scan.scan_dir(t, terms)[1]))
            for f in os.listdir(t):
                os.remove(os.path.join(t, f))
            put("mail.gz", gzip.compress(b"To: someone@mail-host.org\n"))
            self.assertNotEqual(fixtures_scan.scan_dir(t, terms)[1], {})
            os.remove(os.path.join(t, "mail.gz"))
            buf = io.BytesIO()
            with tarfile.open(fileobj=buf, mode="w:gz") as tf:
                data = b"To: someone@mail-host.org\n"
                info = tarfile.TarInfo("inner.eml")
                info.size = len(data)
                tf.addfile(info, io.BytesIO(data))
            put("set.tar.gz", buf.getvalue())
            self.assertIn("set.tar.gz:inner.eml", fixtures_scan.scan_dir(t, terms)[1])
        finally:
            shutil.rmtree(t, ignore_errors=True)

    def test_missing_folder_fails(self):
        self.assertNotEqual(fixtures_scan.scan_dir("/nonexistent/osa/fixtures")[1], {})


if __name__ == "__main__":
    unittest.main()
