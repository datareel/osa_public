# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""public_docs: the tree must be publishable as it is.

The docs (CHANGELOG, README, AGENTS, ARCHITECTURE, NOTICE, docs/) hold no home paths, host or node names, IP
addresses, key values, personal or private core names, crontab line numbers, dollar results or AI model names.
Every other text file (source, scripts, configs, tests) holds no literal home path, host or node name, IP address,
e-mail address, key value, personal or private core name or AI model name. Private details belong in internal notes
kept outside this repository.
"""
import unittest

from tests.guards import scan


class PublicDocs(unittest.TestCase):
    def test_tree_is_publishable(self):
        bad = scan.scan_public(scan.REPO)
        self.assertEqual(bad, {}, "private details in the public tree:\n" + scan.report(bad))

    def test_private_names(self):
        """The private host, node, person and private core names, from the local never-committed list. Skipped
        (only this check) where there is no list; the scan above ran every other check."""
        terms = scan.PrivateTerms()
        if not terms.present:
            self.skipTest(scan.SKIP_NAMES)
        self.assertGreater(len(terms), 0)
        bad = scan.scan_public(scan.REPO, terms)
        self.assertEqual(bad, {}, "private names in the public tree:\n" + scan.report(bad))


if __name__ == "__main__":
    unittest.main()
