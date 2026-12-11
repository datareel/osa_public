# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""repl_hub_testlib.py - test helper (no production use): a primary osa_repl_hub over DATA/db and a copy hub writing IN
spools under TMP/in, with each database's apply, for the replication tests (test_osa_repl_hub.py and the databases'
repl tests)."""
import os
import subprocess
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
BIN = HERE.parents[0] / 'bin'
CERTS = HERE.parents[0] / '3plibs' / 'datareel' / 'utils' / 'objrepl' / 'objrepl_certs.sh'


class Hub:
    """A primary hub over DATA/db and a copy hub writing IN spools under TMP/in."""
    def __init__(self, test, tmp, data, names, port):
        self.t, self.tmp, self.data, self.port = test, Path(tmp), Path(data), port
        (self.data / 'flags').mkdir(parents=True, exist_ok=True)
        (self.data / 'flags' / 'replicate').write_text(''.join(f'db/{n}\n' for n in names))
        pki = self.tmp / 'pki'
        if not pki.exists():
            r = subprocess.run(['bash', str(CERTS), str(pki), '--copy-host', '127.0.0.1', '--apply'], capture_output=True,
                               text=True, timeout=120)
            test.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        root = self.data / 'db' / 'objrepl' / 'hub'
        root.mkdir(parents=True, exist_ok=True)
        (root / 'objrepl.conf').write_text(
            f"name P\ncopy 127.0.0.1:{port}\nca {pki}/ca.pem\ncert {pki}/primary.pem\nkey {pki}/primary.key\n")
        (self.tmp / 'hubcopy.conf').write_text(
            f"name C\npeer-name P\nlisten 127.0.0.1:{port}\nallow-cn objrepl-primary\nca {pki}/ca.pem\n"
            f"cert {pki}/copy.pem\nkey {pki}/copy.key\n")
        self.procs = []
        self.no_index = False            # the primary with --no-index (12/04/2026: production's hub runs that way)

    def start(self):
        c = subprocess.Popen([str(BIN / 'osa_repl_hub'), 'copy', '--root', str(self.tmp / 'hubcopyroot'), '--conf',
                              str(self.tmp / 'hubcopy.conf'), '--spool-in', str(self.tmp / 'in')],
                             stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
        self.procs.append(c)
        st = self.tmp / 'hubcopyroot' / 'objrepl.status'
        for _ in range(200):
            if st.exists() and 'listening' in st.read_text():
                break
            time.sleep(0.1)
        p = subprocess.Popen([str(BIN / 'osa_repl_hub'), 'primary', '--data', str(self.data), '--db',
                              str(self.data / 'db')] + (['--no-index'] if self.no_index else []), stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
        self.procs.append(p)

    def apply(self, prog, name, into, *extra):
        a = subprocess.Popen([str(BIN / prog), '--repl-apply-spool', str(self.tmp / 'in' / name), '--into', str(into),
                              *extra], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
        self.procs.append(a)
        return a

    def stop(self):
        out = ''
        for p in reversed(self.procs):
            if p.poll() is None:
                p.terminate()
                try:
                    p.wait(30)
                except subprocess.TimeoutExpired:
                    p.kill()
            if p.stderr and not p.stderr.closed:     # a test that read a process's stderr itself (communicate)
                out += p.stderr.read()[-2000:]
        return out


def wait_ok(fn, secs=90):
    last = None
    for _ in range(secs * 5):
        ok, last = fn()
        if ok:
            return last
        time.sleep(0.2)
    return last
