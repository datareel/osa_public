# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""automate/osa_patterns.sh: the Finviz Elite token comes only from automate/osa_keys.sh (the encrypted secrets
database, into the environment); the script never reads ~/.finviz_auth or ~/.config/osa/finviz_auth and never puts a
key on a command line or in its log (design rule 2026-11-03: "Nothing is in plain text"; docs/automation/osa_keys.md).

The run uses a scratch HOME / OSAdata, a stand-in drsecrets.sh (OSA_KEYS_DRSECRETS) and a stand-in python
(OSA_PYTHON) that records its argv and whether it got the token; no real key, database or market data is used."""

import json
import os
import shutil
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
SCRIPT = REPO / 'automate' / 'osa_patterns.sh'
DB_TOKEN = 'db-token-7f3a51e2'
FILE_TOKEN = 'file-token-9c1e08bd'

FAKE_DRSECRETS = """\
# stand-in drsecrets.sh: `groups` prints the variable map; sourced with group names it exports the finviz token
if [ "$1" == "groups" ]; then
    echo "finviz FINVIZ_AUTH_TOKEN"
    exit 0
fi
case " $* " in *" finviz "*) export FINVIZ_AUTH_TOKEN=%s ;; esac
true
""" % DB_TOKEN

FAKE_PYTHON = """\
#!/usr/bin/env python3
import json, os, sys
with open(os.environ['PATTERNS_KEYS_OUT'], 'w') as f:
    json.dump({'argv': sys.argv, 'token': os.environ.get('FINVIZ_AUTH_TOKEN', '')}, f)
print('stand-in osa_patterns.py ran')
"""


class PatternsScriptKeys(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='osa_patterns_keys_'))
        self.home = self.tmp / 'home'
        (self.home / '.config' / 'osa').mkdir(parents=True)
        self.marker = self.home / 'finviz_auth_was_sourced'
        # the plain-text key files the script must leave alone (sourcing the first one would leave a marker)
        (self.home / '.finviz_auth').write_text(f"export FINVIZ_AUTH_TOKEN={FILE_TOKEN}\ntouch {self.marker}\n")
        (self.home / '.config' / 'osa' / 'finviz_auth').write_text(FILE_TOKEN + '\n')
        self.secrets = self.tmp / 'drsecrets'
        self.secrets.mkdir()
        self.drs = self.tmp / 'drsecrets.sh'
        self.drs.write_text(FAKE_DRSECRETS)
        self.python = self.tmp / 'python3'
        self.python.write_text(FAKE_PYTHON)
        self.python.chmod(self.python.stat().st_mode | stat.S_IXUSR)
        self.data = self.tmp / 'osa_data'
        self.out = self.tmp / 'out.json'

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def env(self, database=True):
        if database:
            (self.secrets / 'drsecrets.conf').write_text('# no secrets here\n')
        env = {k: v for k, v in os.environ.items()
               if not any(w in k for w in ('TOKEN', 'KEY', 'SECRET', 'DRSECRETS', 'OSA_CORE', 'APCA'))}
        env.pop('DISPLAY', None)
        for name in ('OSAdata', 'OSAproc', 'OSAlogs', 'OSAetc', 'OSAvar', 'OSA_DATA', 'OSA_BASH_HOME', 'OSA_CPP_HOME'):
            env.pop(name, None)
        env.update(HOME=str(self.home), OSA_PUBLIC_REPO=str(REPO), OSA_PYTHON_HOME=str(REPO / 'python'),
                   OSAdata=str(self.data), OSA_PYTHON=str(self.python), OSA_KEYS_DRSECRETS=str(self.drs),
                   DRSECRETS_DIR=str(self.secrets), PATTERNS_KEYS_OUT=str(self.out), TZ='America/New_York')
        return env

    def run_script(self, env, *args, trace=None):
        cmd = ['bash', str(SCRIPT), *args]
        if trace:
            cmd = ['strace', '-f', '-qq', '-e', 'trace=open,openat,execve', '-s', '256', '-o', str(trace)] + cmd
        r = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=120)
        self.assertTrue(self.out.exists(), r.stdout + r.stderr)
        return r, json.loads(self.out.read_text())

    def logs(self) -> str:
        return ''.join(p.read_text(errors='replace') for p in (self.data / 'logs').glob('osa_patterns_*.log'))

    def test_script_loads_finviz_through_osa_keys_only(self):
        text = SCRIPT.read_text()
        code = '\n'.join(line.split('#', 1)[0] for line in text.splitlines())
        self.assertNotIn('finviz_auth', code)                       # no ~/.finviz_auth, no ~/.config/osa/finviz_auth
        self.assertRegex(code, r'(source|\.) \$\{OSA_PUBLIC_REPO\}/automate/osa_keys\.sh finviz')
        self.assertNotRegex(code, r'--(finviz-)?(auth|token)')    # no token option on the python command line

    def test_token_from_the_database_env_only(self):
        trace = self.tmp / 'strace.txt' if shutil.which('strace') else None
        r, got = self.run_script(self.env(), 'collect', '--from', '2026-11-09', trace=trace)
        self.assertEqual(got['token'], DB_TOKEN)                     # the database's token, in the environment
        self.assertFalse(self.marker.exists())                       # ~/.finviz_auth was not sourced
        argv = ' '.join(got['argv'])
        self.assertTrue(argv.endswith('osa_sip/osa_patterns.py collect --from 2026-11-09'), argv)
        for token in (DB_TOKEN, FILE_TOKEN):
            self.assertNotIn(token, argv)
            self.assertNotIn(token, r.stdout + r.stderr)
            self.assertNotIn(token, self.logs())
        if trace:
            calls = trace.read_text(errors='replace')
            self.assertNotIn('.finviz_auth', calls)                  # not opened, not sourced, not cat
            self.assertNotIn('osa/finviz_auth', calls)
            execs = [line for line in calls.splitlines() if 'execve(' in line]
            self.assertTrue(execs)
            for token in (DB_TOKEN, FILE_TOKEN):                     # no process got a key in its argv
                self.assertFalse([e for e in execs if token in e.split('], ')[0]], token)

    def test_default_nightly_run_passes_no_key(self):
        r, got = self.run_script(self.env())
        self.assertEqual(got['argv'][-1], '--finviz')                # collect --from <today> --finviz: a flag only
        self.assertNotIn(DB_TOKEN, ' '.join(got['argv']))
        self.assertEqual(got['token'], DB_TOKEN)

    def test_no_database_no_plain_text_fallback(self):
        r, got = self.run_script(self.env(database=False), 'show')
        self.assertEqual(got['token'], '')                           # unset: the screens are skipped, not read from a file
        self.assertFalse(self.marker.exists())
        self.assertIn('ERROR - osa_keys', r.stdout + r.stderr)       # it says so (names only)
        self.assertNotIn(FILE_TOKEN, r.stdout + r.stderr + self.logs())


if __name__ == '__main__':
    unittest.main()
