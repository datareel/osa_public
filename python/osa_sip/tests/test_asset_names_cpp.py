# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The C++ name cache (cpp/bin/osa_asset_names) against asset_names.refresh, which stays the reference:
python3 -m unittest tests.test_asset_names_cpp (from python/osa_sip). The parity cases are skipped when the binary is
not built (cmake --build cpp/build --target osa_asset_names).

  parity     both sides ask the same local HTTP server (the trading and paper assets endpoints, which check the key
             headers and the query) and their asset_names.json is compared byte for byte: the trading answer, a 403
             then two cores' paper pairs (the first one short), no keys, every source failing (the gainers asset cache
             over the old file), nothing at all (the file left alone), --out, names with Unicode / escapes / spaces,
             odd symbols and statuses, numbers and True as values, random fuzz; the real 11/06 assets answer and
             name file of $OSA_DATA (read only) when present
  mirror     what the twin does not mirror exits 1 without writing (an HTML 200 answer, a redirect, a name that is a
             list): the wrapper then runs Python
  wrapper    automate/osa_sip_asset_names.sh runs the Python job only (no cpp switch since 11/23/2026)
"""

import http.server
import json
import os
import random
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.request
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from osa_sip import asset_names as A  # noqa: E402
from osa_sip import asset_names_cpp as ac  # noqa: E402

BIN = ac.BINARY
REPO = HERE.parents[2]
WRAPPER = REPO / 'automate' / 'osa_sip_asset_names.sh'
built = unittest.skipUnless(os.access(BIN, os.X_OK), f"{BIN} not built")
NAMES_REL = 'var/osa_sip_run_cpp/asset_names.json'
CACHE_REL = 'var/osa_sip/cache/alpaca_assets.json'


class Server:
    """GET /trading/v2/assets and /paper/v2/assets: routes[(where, key id)] = (status, body bytes, headers)."""

    def __init__(self):
        self.routes, self.log = {}, []
        srv = self

        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                where = self.path.split('/')[1]
                kid, sec = self.headers.get('APCA-API-KEY-ID'), self.headers.get('APCA-API-SECRET-KEY')
                srv.log.append((where, kid, self.path))
                ok_query = self.path.endswith('/v2/assets?status=active&asset_class=us_equity')
                status, body, hdrs = srv.routes.get((where, kid), (401, b'{"message": "unauthorized"}', {}))
                if not ok_query or sec != f'sec-{kid}':
                    status, body, hdrs = 400, b'bad request', {}
                self.send_response(status)
                for k, v in hdrs.items():
                    self.send_header(k, v)
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass

        self.httpd = http.server.ThreadingHTTPServer(('127.0.0.1', 0), H)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def url(self, where):
        return f'http://127.0.0.1:{self.port}/{where}/v2/assets'

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


def assets(n, seed=0, extras=()):
    rng = random.Random(seed)
    out = []
    for i in range(n):
        sym = ''.join(rng.choice('ABCDEFGHIJKLMNOPQRSTUVWXYZ') for _ in range(rng.randint(1, 4))) + str(i)
        out.append({'symbol': sym, 'name': f'Company {i} Inc', 'exchange': 'NYSE', 'status': 'active'})
    return out + list(extras)


ODD = [
    {'symbol': 'brk.b', 'name': '  Berkshire Hathaway Inc. Class B  ', 'status': 'active'},
    {'symbol': ' BF/A ', 'name': 'Brown-Forman "A" \\ Corp\t', 'status': 'active'},
    {'symbol': 'SOC', 'name': 'Société Générale — ADR \U0001F600', 'status': 'active'},
    {'symbol': 'TOOLONGSYMB', 'name': 'too long', 'status': 'active'},
    {'symbol': '1ABC', 'name': 'digit first'},
    {'symbol': 'NOSTAT', 'name': 'no status key'},
    {'symbol': 'INACT', 'name': 'inactive', 'status': 'inactive'},
    {'symbol': 'NULLST', 'name': 'null status', 'status': None},
    {'symbol': 'NONAME', 'name': '', 'status': 'active'},
    {'symbol': 'SPACEN', 'name': ' 　 ', 'status': 'active'},
    {'symbol': 'NUMNAME', 'name': 42, 'status': 'active'},
    {'symbol': 'FLTNAME', 'name': 1.5, 'status': 'active'},
    {'symbol': True, 'name': 'symbol true', 'status': 'active'},
    {'symbol': 7, 'name': 'symbol int'},
    {'symbol': None, 'name': 'no symbol'},
    {'symbol': 'DUP', 'name': 'first'},
    {'symbol': 'dup', 'name': 'second wins'},
    {'symbol': 'CTRL', 'name': 'bell\u0007 del\u007f nl\n', 'status': 'active'},
    'not a dict', 5, None,
]


class Scratch(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.srv = Server()
        self.files = {}

    def tearDown(self):
        self.srv.close()
        self.tmp.cleanup()

    def env(self, keys=(('APCA', 'tk'),), paper=()):
        e = {k: v for k, v in os.environ.items()
             if not (k.startswith('APCA_') or k.startswith('OSA_CORE_') or 'proxy' in k.lower())}
        for _, kid in keys:
            e.update(APCA_API_KEY_ID=kid, APCA_API_SECRET_KEY=f'sec-{kid}')
        for core, kid in paper:
            e[f'OSA_CORE_{core}_ALPACA_PAPER_KEY_ID'] = kid
            e[f'OSA_CORE_{core}_ALPACA_PAPER_SECRET'] = f'sec-{kid}'
        e['no_proxy'] = '*'
        return e

    def route(self, where, kid, status, body):
        self.srv.routes[(where, kid)] = (status, body if isinstance(body, bytes) else json.dumps(body).encode(), {})

    def seed(self, side):
        d = self.root / side
        for rel, text in self.files.items():
            (d / rel).parent.mkdir(parents=True, exist_ok=True)
            (d / rel).write_text(text)
        return d

    def both(self, env, out=False):
        """(cpp exit, cpp file text, python path, python file text)."""
        res = []
        d = self.seed('cpp')
        o = self.root / 'cpp_out' if out else None
        r = ac.run_cpp(d, out_root=o, env=env, extra=['--trading-url', self.srv.url('trading'),
                                                     '--paper-url', self.srv.url('paper')])
        f = (o or d) / NAMES_REL
        res += [r.returncode, f.read_text() if f.exists() else None]
        d = self.seed('python')
        o = self.root / 'python_out' if out else None
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(A, 'TRADING_URL', self.srv.url('trading')), \
                mock.patch.object(A, 'PAPER_URL', self.srv.url('paper')):
            names, source, path = A.refresh(d, o, opener=urllib.request.build_opener(urllib.request.ProxyHandler({})).open)
        f = (o or d) / NAMES_REL
        res += [path, f.read_text() if f.exists() else None]
        self.cpp_err = r.stderr
        return res

    def same(self, env, out=False):
        rc, ct, path, pt = self.both(env, out)
        self.assertEqual(ct, pt, self.cpp_err[-1500:])
        self.assertEqual(rc == 0, path is not None, self.cpp_err[-1500:])
        return rc, ct


@built
class Parity(Scratch):
    def test_trading_answer(self):
        self.route('trading', 'tk', 200, assets(6000, extras=ODD))
        rc, text = self.same(self.env())
        self.assertEqual(rc, 0)
        d = json.loads(text)
        self.assertEqual(d['DUP'], 'second wins')
        self.assertIn('\\u00e9', text)
        self.assertIn('TRUE', d)

    def test_403_then_paper_pairs(self):
        self.route('trading', 'tk', 403, b'{"message": "forbidden tk"}')
        self.route('paper', 'pa', 200, assets(4999))                    # short: not used
        self.route('paper', 'pb', 200, assets(5000, seed=3))
        rc, text = self.same(self.env(paper=(('AAA', 'pa'), ('ZED', 'pb'), ('HALF', ''))))
        self.assertEqual(rc, 0)
        self.assertEqual(len(json.loads(text)), len(A.from_assets(assets(5000, seed=3))))

    def test_not_a_list_and_no_keys_use_cache(self):
        self.files[NAMES_REL] = json.dumps({'OLD': 'Old Name', 'KEEP': 'kept', '_meta': 'x', 'blank': ' ', 'n': 3})
        self.files[CACHE_REL] = json.dumps([{'symbol': 'KEEP', 'name': 'new name', 'status': 'inactive'},
                                            {'symbol': 'NEW', 'name': 'New Co'}, 'junk'])
        self.route('trading', 'tk', 200, {'message': 'not a list'})
        rc, text = self.same(self.env())
        self.assertEqual(json.loads(text), {'KEEP': 'new name', 'NEW': 'New Co', 'OLD': 'Old Name'})
        rc, text = self.same(self.env(keys=()))
        self.assertEqual(rc, 0)

    def test_nothing_answers_file_left(self):
        self.files[NAMES_REL] = '{"OLD": "x"}\n'
        for cache in (None, '[]', '{"a": 1}', 'not json'):
            with self.subTest(cache=cache):
                if cache is None:
                    self.files.pop(CACHE_REL, None)
                else:
                    self.files[CACHE_REL] = cache
                rc, text = self.same(self.env())
                self.assertEqual(rc, 2)
                self.assertEqual(text, '{"OLD": "x"}\n')

    def test_out_root(self):
        self.route('trading', 'tk', 200, assets(5200, seed=5))
        rc, text = self.same(self.env(), out=True)
        self.assertEqual(rc, 0)

    def test_fuzz(self):
        rng = random.Random(11)
        alphabet = 'abcXYZ .-/\'"\\\té  中\U0001F680\u0001'
        for case in range(15):
            extra = [{'symbol': ''.join(rng.choice('ABCDE.-/9 ') for _ in range(rng.randint(0, 12))),
                      'name': ''.join(rng.choice(alphabet) for _ in range(rng.randint(0, 30))),
                      'status': rng.choice(['active', 'inactive', None, 'ACTIVE'])} for _ in range(300)]
            for e in extra:
                if rng.random() < 0.2:
                    e.pop('status')
            self.route('trading', 'tk', 200, assets(5000 + rng.randint(-300, 300), seed=case, extras=extra))
            for side in ('cpp', 'python'):
                shutil.rmtree(self.root / side, ignore_errors=True)
            with self.subTest(case=case):
                self.same(self.env())

    def test_real_answer(self):
        data = Path(os.environ.get('OSA_DATA') or '~/osa_data').expanduser()
        cache, old = data / CACHE_REL, data / NAMES_REL
        if not cache.exists() or not old.exists():
            self.skipTest('no real assets answer / name file under $OSA_DATA')
        doc = json.loads(cache.read_text())
        self.files[NAMES_REL] = old.read_text()
        self.route('trading', 'tk', 200, doc)                           # as the trading answer
        rc, text = self.same(self.env())
        self.assertEqual(rc, 0)
        self.files[CACHE_REL] = cache.read_text()
        self.route('trading', 'tk', 500, b'oops')                       # and as the fallback cache over the old file
        rc, text = self.same(self.env())
        self.assertEqual(rc, 0)
        self.assertGreater(len(json.loads(text)), 10000)


@built
class Mirror(Scratch):
    def test_unmirrored_exit_1_no_write(self):
        cases = [(200, b'<html>login</html>'), (200, json.dumps(assets(5000, extras=[{'symbol': 'L', 'name': ['x']}])).encode()),
                 (200, b'[{"symbol": "NAN", "name": NaN}]')]
        for status, body in cases:
            with self.subTest(body=body[:30]):
                self.srv.routes[('trading', 'tk')] = (status, body, {})
                d = self.seed('cpp')
                r = ac.run_cpp(d, env=self.env(), extra=['--trading-url', self.srv.url('trading')])
                self.assertEqual(r.returncode, 1, r.stderr)
                self.assertFalse((d / NAMES_REL).exists())

    def test_redirect_exit_1(self):
        self.srv.routes[('trading', 'tk')] = (301, b'', {'Location': self.srv.url('paper')})
        d = self.seed('cpp')
        r = ac.run_cpp(d, env=self.env(), extra=['--trading-url', self.srv.url('trading')])
        self.assertEqual(r.returncode, 1, r.stderr)

    def test_keys_never_printed(self):
        self.route('trading', 'tk', 403, b'{"message": "key tk sec-tk rejected"}')
        d = self.seed('cpp')
        r = ac.run_cpp(d, env=self.env(), extra=['--trading-url', self.srv.url('trading')])
        self.assertNotIn('sec-tk', r.stderr + r.stdout)


class Fallback(unittest.TestCase):
    """The wrapper runs the Python job only (11/23/2026: no cpp switch), checked with a fake Python (OSA_PYTHON)
    that only records that it ran and a fake binary that must never run."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.data = self.root / 'data'
        self.mark = self.root / 'python_ran'
        self.fake_py = self.root / 'fake_python'
        self.fake_py.write_text(f'#!/bin/bash\necho "$@" > {self.mark}\nexit 0\n')
        self.fake_py.chmod(0o755)

    def tearDown(self):
        self.tmp.cleanup()

    def run_wrapper(self, env_extra=None, switch=None, binary=None):
        if switch is not None:
            (self.data / 'var' / 'osa_sip_run_cpp').mkdir(parents=True, exist_ok=True)
            (self.data / 'var' / 'osa_sip_run_cpp' / 'asset_names.public').write_text(switch + '\n')
        env = {k: v for k, v in os.environ.items() if not k.startswith('OSA') and not k.startswith('APCA')}
        env.update(OSA_PUBLIC_REPO=str(REPO), OSAdata=str(self.data), OSA_PYTHON=str(self.fake_py),
                   OSAlogs=str(self.data / 'logs'), OSAvar=str(self.data / 'var'),
                   APCA_API_KEY_ID='test-id', APCA_API_SECRET_KEY='test-secret')   # osa_market_keys.sh: no EPDB read
        if binary is not None:
            env['OSA_SIP_ASSET_NAMES_BIN'] = str(binary)
        env.update(env_extra or {})
        if self.mark.exists():
            self.mark.unlink()
        r = subprocess.run(['bash', str(WRAPPER)], capture_output=True, text=True, env=env, timeout=120)
        return r, self.mark.exists()

    def fake_bin(self, body):
        b = self.root / 'fake_bin'
        b.write_text('#!/bin/bash\n' + body + '\n')
        b.chmod(0o755)
        return b

    def logs(self):
        return ''.join(f.read_text() for f in sorted((self.data / 'logs').glob('osa_sip_asset_names_*.log')))

    def test_default_python(self):
        for sw in (None, 'python', 'nonsense'):
            with self.subTest(switch=sw):
                r, ran = self.run_wrapper(switch=sw, binary=self.fake_bin('exit 0'))
                self.assertTrue(ran)


    def test_cpp_switch_and_env_are_ignored(self):
        mark = self.root / 'cpp_ran'
        b = self.fake_bin(f'touch {mark}; exit 0')
        for env, sw in (({}, 'cpp'), ({'OSA_SIP_ASSET_NAMES': 'cpp'}, None), ({'OSA_SIP_ASSET_NAMES': 'cpp'}, 'cpp')):
            with self.subTest(env=env, switch=sw):
                r, ran = self.run_wrapper(env_extra=env, switch=sw, binary=b)
                self.assertTrue(ran, r.stdout + r.stderr)
                self.assertFalse(mark.exists())


if __name__ == '__main__':
    unittest.main()
