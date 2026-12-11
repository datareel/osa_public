# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Keys never go on a command line (security scan S5): the SIP screener CLI has no --finviz-auth TOKEN, the token
comes from FINVIZ_AUTH_TOKEN only; the log lines that name the token's source name the secrets database
(osa_keys.sh finviz), not a plain-text file (S4).
python3 -m unittest tests.test_secrets_argv (from python/osa_sip)
"""

import contextlib
import io
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from osa_sip import cli  # noqa: E402


class SecretsArgvTests(unittest.TestCase):
    def test_no_finviz_auth_option(self):
        self.assertNotIn('--finviz-auth', cli.build_parser().format_help())
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            cli.build_parser().parse_args(['--finviz-auth', 'test-dummy'])

    def test_token_from_the_environment(self):
        args = cli.build_parser().parse_args([])
        with mock.patch.dict(os.environ, {'FINVIZ_AUTH_TOKEN': 'test-dummy'}):
            self.assertEqual(cli.settings_from(args).finviz_auth, 'test-dummy')
        with mock.patch.dict(os.environ, {'FINVIZ_AUTH_TOKEN': ''}):
            self.assertEqual(cli.settings_from(args).finviz_auth, '')

    def test_messages_name_the_secrets_database(self):
        repo = HERE.parents[2]
        for rel in ('python/osa_sip/osa_sip/universe.py', 'python/osa_fam/osa_fam/pipeline.py',
                    'python/osa_sip/osa_sip/hot_reload.py'):
            text = (repo / rel).read_text()
            self.assertNotIn('~/.finviz_auth', text, rel)
        self.assertIn('osa_keys.sh finviz', (repo / 'python/osa_sip/osa_sip/universe.py').read_text())


if __name__ == '__main__':
    unittest.main()
