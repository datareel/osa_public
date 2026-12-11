# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Review fixes in cpp/osa_fetch (offline: local HTTP servers only):
  N4  a request with custom headers (the Alpaca key headers) never follows a redirect, so the keys never reach
      another host; a plain request follows redirects to https only;
  N3  a Finviz table is saved for reuse only whole (temp file + rename): an empty table or a failed write is not
      saved and says why, and no temp file is left.
Compiles a small test program against the real headers (skipped without g++ / libcurl headers).
"""

import http.server
import os
import shutil
import stat
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
CPP = HERE.parents[2] / 'cpp'
from osa_sip import prod_bin  # noqa: E402
PROD_CPP = prod_bin.prod_repo() / 'cpp'       # osa_fetch's sources are osa_prod's (osa_public is Python)

PROG = r'''
#include "fetch_common.h"
#include "screens.h"
#include "sip_run_csv.h"
#include <iostream>
namespace osafetch { inline std::string py_float(double v) { return siprun::py_repr(v); } }   // as osa_fetch.cpp
using namespace osafetch;
int main(int argc, char **argv) {
  std::string mode = argv[1];
  if(mode == "get") {                       // get URL [header]
    std::vector<std::string> h;
    if(argc > 3) h.push_back(argv[3]);
    long st = 0;
    try { std::string b = http_get(argv[2], h, 5, {}, &st); std::cout << "status " << st << " body " << b << "\n"; }
    catch(const std::exception &e) { std::cout << "error " << e.what() << "\n"; }
    return 0;
  }
  if(mode == "table") {                     // table DIR rows
    RawTable t; t.cols = {"Ticker", "Price"};
    int n = std::atoi(argv[3]);
    for(int i = 0; i < n; i++) t.rows.push_back({"T" + std::to_string(i), "1.5"});
    std::cout << "saved [" << write_table_file(argv[2], "overview", t, 1793840520) << "]\n";
    return 0;
  }
  return 2;
}
'''


def build(tmp: Path):
    gxx = shutil.which('g++')
    if not gxx or not (PROD_CPP / 'osa_fetch' / 'fetch_common.h').exists():
        return None
    inc = [p for p in (CPP / '3plibs' / 'third_party', PROD_CPP / 'osa_fetch', PROD_CPP / 'osa_sip_run', CPP / 'include')
           if p.exists()]
    src = tmp / 't.cpp'
    src.write_text(PROG)
    exe = tmp / 't'
    r = subprocess.run([gxx, '-std=c++20', '-O1', *[f'-I{p}' for p in inc], str(src), '-o', str(exe), '-lcurl'],
                       capture_output=True, text=True)
    return exe if r.returncode == 0 else ('compile', r.stderr[-2000:])


class Server(http.server.BaseHTTPRequestHandler):
    hits = None
    target = ''

    def do_GET(self):
        self.hits.append((self.path, self.headers.get('APCA-API-KEY-ID')))
        if self.path.startswith('/redirect'):
            self.send_response(302)
            self.send_header('Location', self.target)
            self.end_headers()
            return
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b'ok')

    def log_message(self, *a):
        pass


def serve():
    hits = []
    handler = type('H', (Server,), {'hits': hits})
    srv = http.server.HTTPServer(('127.0.0.1', 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, handler, hits


class FetchSafety(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp())
        exe = build(cls.tmp)
        if exe is None:
            raise unittest.SkipTest('g++ or the osa_fetch headers not available')
        if isinstance(exe, tuple):
            raise AssertionError('test program did not compile: ' + exe[1])
        cls.exe = exe

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def run_prog(self, *args):
        return subprocess.run([str(self.exe), *args], capture_output=True, text=True, timeout=30).stdout.strip()

    def test_key_headers_never_follow_a_redirect(self):
        a, ha, hits_a = serve()
        b, hb, hits_b = serve()
        try:
            ha.target = f'http://127.0.0.1:{b.server_address[1]}/landing'
            out = self.run_prog('get', f'http://127.0.0.1:{a.server_address[1]}/redirect', 'APCA-API-KEY-ID: secretkey')
            self.assertTrue(out.startswith('error') and 'redirect not followed' in out, out)   # an error, never empty
            self.assertEqual(hits_b, [])                               # the other host never saw the request or key
            # a header without a secret (Finviz: User-Agent only) may follow, but https only: http is refused
            out = self.run_prog('get', f'http://127.0.0.1:{a.server_address[1]}/redirect', 'User-Agent: OSA test')
            self.assertTrue(out.startswith('error'), out)
            self.assertEqual(hits_b, [])
            # no custom headers: a redirect to plain http is refused (https only)
            out = self.run_prog('get', f'http://127.0.0.1:{a.server_address[1]}/redirect')
            self.assertTrue(out.startswith('error'), out)
            self.assertEqual(hits_b, [])
        finally:
            for srv in (a, b):
                srv.shutdown()
                srv.server_close()

    def test_tables_are_saved_whole_or_not_at_all(self):
        d = self.tmp / 'market'
        self.assertEqual(self.run_prog('table', str(d), '3'), 'saved []')
        files = list(d.glob('finvizelite_overview_stock_table_*.csv'))
        self.assertEqual(len(files), 1)
        self.assertEqual(files[0].read_text().splitlines()[0], 'Ticker,Price')
        files[0].unlink()
        self.assertIn('no rows', self.run_prog('table', str(d), '0'))
        self.assertEqual(list(d.glob('*.csv')), [])
        os.chmod(d, stat.S_IRUSR | stat.S_IXUSR)
        try:
            self.assertIn('write failed', self.run_prog('table', str(d), '3'))
        finally:
            os.chmod(d, stat.S_IRWXU)
        self.assertEqual([p for p in d.iterdir()], [])                 # no table, no temp file


if __name__ == '__main__':
    unittest.main()
