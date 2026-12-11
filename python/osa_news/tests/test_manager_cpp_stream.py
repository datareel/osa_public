# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The C++ Alpaca news stream (cpp/osa_managers/news_stream.cpp) against the Python one (osa_news/stream.py): the same
recorded frame sequences through both on the same fake clock (the messages sent, pings, closes, backoff waits, the
log lines, the state and the items byte for byte), parse_alpaca on many message variants, and the libcurl WebSocket
client against the local test server of test_stream.py (127.0.0.1 only: never the real Alpaca stream, which allows
one connection per account). Skipped when cpp/bin/osa_news_stream_selftest is not built.
Offline: python3 -m unittest tests.test_manager_cpp_stream (python/osa_news).
"""

import datetime
import json
import logging
import os
import struct
import subprocess
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))

from osa_news import items as I  # noqa: E402
from osa_news import stream as S  # noqa: E402
from test_stream import LocalServer, frame  # noqa: E402

REPO = os.path.abspath(os.path.join(HERE, '..', '..', '..'))
BIN = os.environ.get('OSA_NEWS_STREAM_SELFTEST') or os.path.join(os.environ.get('OSA_PROD_REPO') or os.path.expanduser('~/git/osa_prod'), 'cpp', 'bin', 'osa_news_stream_selftest')
FIXTURES = os.path.join(HERE, 'fixtures')
FETCHED = 1793541600.0          # every item's 'fetched' (OSA_NEWS_FAKE_NOW on the C++ side)


def fixture(name):
    with open(os.path.join(FIXTURES, name), encoding='utf-8') as handle:
        return json.load(handle)


def dumps(item):
    return json.dumps(item, separators=(',', ':'), ensure_ascii=False)


def fake_now():
    return datetime.datetime.fromtimestamp(FETCHED, datetime.timezone.utc)


def run_cpp(args, stdin=None):
    env = dict(os.environ, OSA_NEWS_FAKE_NOW=repr(FETCHED), TZ='America/New_York')
    res = subprocess.run(['nice', '-n', '19', BIN] + args, input=stdin, stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, env=env, timeout=60, universal_newlines=True)
    if res.returncode != 0:
        raise AssertionError(f"{BIN} {' '.join(args)}: exit {res.returncode}: {res.stderr}")
    return res.stdout


# ---- the Python side of a replay: AlpacaStream.run() on a fake clock, fake connections, a fake stop event ----
class _Conn:
    def __init__(self, steps, clock, events):
        self.steps, self.clock, self.events = list(steps), clock, events

    def recv(self, timeout=None):
        if not self.steps:
            raise S.WsError('closed by the server (1000)')
        s = self.steps.pop(0)
        self.clock[0] += s.get('dt', 0)
        if 'recv' in s:
            return s['recv']
        if 'timeout' in s:
            return None
        raise S.WsError(s.get('drop', 'dropped'))

    def send_text(self, text):
        self.events.append({'sent': text})

    def ping(self):
        self.events.append({'ping': self.clock[0]})

    def close(self):
        self.events.append({'close': self.clock[0]})


class _Stop:
    def __init__(self, clock, events):
        self.flag, self.clock, self.events = False, clock, events

    def is_set(self):
        return self.flag

    def set(self):
        self.flag = True

    def clear(self):
        self.flag = False

    def wait(self, sec):
        self.events.append({'wait': sec})
        self.clock[0] += sec
        return self.flag


class _Capture(logging.Handler):
    def __init__(self, events):
        super().__init__()
        self.events = events

    def emit(self, record):
        self.events.append({'log': [record.levelname.lower(), record.getMessage()]})


def run_python(fx):
    events, clock = [], [fx.get('start', 1800000000.0)]
    sessions = list(fx['sessions'])
    box = {}

    def connect(url):
        events.append({'connect': clock[0]})
        if not sessions:
            box['s'].stop_event.set()
            raise S.WsError('no more sessions')
        s = sessions.pop(0)
        if isinstance(s, dict) and 'connect_error' in s:
            raise S.WsError(s['connect_error'])
        return _Conn(s, clock, events)

    s = S.AlpacaStream(fx.get('key', 'K'), fx.get('secret', 'S'), connect=connect, ping_sec=fx.get('ping_sec', 30),
                       backoff_sec=fx.get('backoff_sec', 5), backoff_max_sec=fx.get('backoff_max_sec', 120),
                       clock=lambda: clock[0], stable_sec=fx.get('stable_sec', 60))
    box['s'] = s
    s.stop_event = _Stop(clock, events)
    handler = _Capture(events)
    logger = logging.getLogger('osa_news.stream')
    old_level, old_prop = logger.level, logger.propagate
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    logger.propagate = False
    try:
        with mock.patch.object(I, 'utc_now', fake_now):
            s.run()
    finally:
        logger.removeHandler(handler)
        logger.setLevel(old_level)
        logger.propagate = old_prop
    events.append({'state': dict(s.state)})
    for item in s.drain():
        events.append({'item': dumps(item)})
    return events


@unittest.skipUnless(os.access(BIN, os.X_OK), 'osa_prod not built (osa_news_stream_selftest)')
class StreamReplayParity(unittest.TestCase):
    def compare(self, name):
        fx = fixture(name)
        py = run_python(fx)
        cpp = [json.loads(line) for line in run_cpp(['replay', os.path.join(FIXTURES, name)]).splitlines() if line]
        for i, (a, b) in enumerate(zip(py, cpp)):
            self.assertEqual(a, b, f"{name}: event {i} differs")
        self.assertEqual(len(py), len(cpp), f"{name}: {len(py)} Python events, {len(cpp)} C++")
        return py

    def test_session(self):
        events = self.compare('stream_session.json')
        state = [e['state'] for e in events if 'state' in e][0]
        self.assertEqual(list(state), ['connected', 'since', 'last_message', 'messages', 'items', 'connects',
                                       'last_error', 'last_error_time'])
        self.assertEqual(state['connects'], 5)
        self.assertGreater(sum(1 for e in events if 'item' in e), 5)
        self.assertTrue(any('ping' in e for e in events))
        sent = [e['sent'] for e in events if 'sent' in e]
        self.assertEqual(sent[0], '{"action": "auth", "key": "KEYID", "secret": "SECRETX"}')
        self.assertEqual(sent[1], '{"action": "subscribe", "news": ["*"]}')
        for e in events:
            if 'log' in e:
                self.assertNotIn('SECRETX', e['log'][1])
                self.assertNotIn('KEYID', e['log'][1])
        self.assertNotIn('SECRETX', json.dumps(state))

    def test_backoff(self):
        events = self.compare('stream_backoff.json')
        waits = [e['wait'] for e in events if 'wait' in e]
        self.assertIn(40, waits)                 # doubled up to backoff_max_sec
        self.assertEqual(waits[0], 5)

    def test_parse_variants(self):
        fx = fixture('stream_messages.json')
        lines = '\n'.join(json.dumps(m, ensure_ascii=False) for m in fx['messages']) + '\n'
        out = run_cpp(['parse'], stdin=lines).split('--\n')[:-1]
        self.assertEqual(len(out), len(fx['messages']))
        n = 0
        with mock.patch.object(I, 'utc_now', fake_now):
            for msg, text in zip(fx['messages'], out):
                want = ''.join(dumps(i) + '\n' for i in S.parse_alpaca(msg))
                self.assertEqual(want, text, json.dumps(msg)[:200])
                n += want.count('\n')
        self.assertGreater(n, 10)


@unittest.skipUnless(os.access(BIN, os.X_OK), 'osa_prod not built (osa_news_stream_selftest)')
class CurlWebSocket(unittest.TestCase):
    """The libcurl client against the local server of test_stream.py (127.0.0.1)."""

    def ws(self, srv, *args):
        out = run_cpp(['ws', f"ws://127.0.0.1:{srv.port}/v1"] + list(args))
        srv.join(5)
        return [json.loads(line) for line in out.splitlines() if line]

    def test_frames(self):
        big = ('x' * 300).encode()
        srv = LocalServer([frame(0x1, b'hello'), frame(0x9, b'p'),            # a ping is answered with a pong
                           bytes([0x01, 3]) + b'abc', bytes([0x80, 3]) + b'def',   # a fragmented message
                           frame(0x1, big), frame(0x8, struct.pack('>H', 1000) + b'bye')])
        srv.start()
        got = self.ws(srv, '--recv', '4', '--send', '{"action": "auth"}')
        self.assertEqual(got, [{'text': 'hello'}, {'text': 'abcdef'}, {'text': 'x' * 300},
                               {'error': 'closed by the server (1000) bye'}])
        self.assertIn((0xA, b'p'), srv.got)
        self.assertIn((0x1, b'{"action": "auth"}'), srv.got)

    def test_utf8_and_timeout(self):
        srv = LocalServer([frame(0x1, 'Café — ok'.encode() + b'\xff')])
        srv.start()
        got = self.ws(srv, '--recv', '2', '--timeout', '0.3')
        self.assertEqual(got, [{'text': 'Café — ok�'}, {'timeout': True}])

    def test_refused(self):
        import socket
        s = socket.socket()
        s.bind(('127.0.0.1', 0))
        port = s.getsockname()[1]
        s.close()                                   # nothing listens there
        out = run_cpp(['ws', f"ws://127.0.0.1:{port}/v1"])
        self.assertIn('error', json.loads(out.splitlines()[0]))


    def test_stream_thread_on_a_local_server(self):
        hello = [frame(0x1, t.encode()) for t in ('[{"T":"success","msg":"connected"}]',
                                                  '[{"T":"success","msg":"authenticated"}]',
                                                  '[{"T":"subscription","news":["*"]}]')]
        news = json.dumps([{'T': 'n', 'id': 1, 'headline': 'Runco wins FDA approval for its lead drug',
                            'summary': 'big', 'created_at': '2026-10-30T13:59:58Z', 'symbols': ['RUNC'],
                            'source': 'benzinga', 'url': 'https://x/1'}]).encode()
        srv = LocalServer(hello + [frame(0x1, news)])
        srv.start()
        out = run_cpp(['live', f"ws://127.0.0.1:{srv.port}/v1beta1/news", '1.5'])
        srv.join(5)
        got = [json.loads(line) for line in out.splitlines() if line]
        items = [json.loads(e['item']) for e in got if 'item' in e]
        self.assertEqual([(i['symbols'], i['api'], i['publisher']) for i in items],
                         [(['RUNC'], 'alpaca_stream', 'Benzinga')])
        self.assertIn({'running': True}, got)
        self.assertIn({'running_after_stop': False}, got)
        state = [e['state'] for e in got if 'state' in e][0]
        self.assertEqual((state['connects'], state['messages'], state['items'], state['connected']), (1, 1, 1, False))
        sent = [data for op, data in srv.got if op == 0x1]
        self.assertEqual(sent[:2], [b'{"action": "auth", "key": "KEYID", "secret": "SECRETX"}',
                                    b'{"action": "subscribe", "news": ["*"]}'])
        for e in got:
            if 'log' in e:
                self.assertNotIn('SECRETX', e['log'][1])


# ---- wss:// (11/08 23:02: the first live wss:// connect crashed the C++ manager: libcurl negotiated HTTP/2 by ALPN
# for the CONNECT_ONLY socket and its h2 filter then ran inside curl_easy_recv) ----
def _self_signed(tmp):
    key, crt = os.path.join(tmp, 'key.pem'), os.path.join(tmp, 'crt.pem')
    subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-keyout', key, '-out', crt,
                    '-days', '1', '-subj', '/CN=localhost', '-addext', 'subjectAltName=DNS:localhost,IP:127.0.0.1'],
                   check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60)
    return key, crt


class TlsServer(LocalServer):
    """test_stream's LocalServer behind TLS, offering HTTP/2 first by ALPN the way a real HTTPS front end does
    (stream.data.alpaca.markets): a client that offers h2 gets it."""

    def __init__(self, frames, key, crt):
        super().__init__(frames)
        import ssl
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(crt, key)
        ctx.set_alpn_protocols(['h2', 'http/1.1'])
        self.srv = ctx.wrap_socket(self.srv, server_side=True)
        self.alpn = 'unset'

    def run(self):
        orig = self.srv.accept

        def accept():
            conn, addr = orig()
            self.alpn = conn.selected_alpn_protocol()
            if self.alpn == 'h2':           # an HTTP/2 server speaks first: its SETTINGS frame (what crashed libcurl)
                conn.sendall(b'\x00\x00\x00\x04\x00\x00\x00\x00\x00')
            return conn, addr
        self.srv.accept = accept
        try:
            super().run()
        except OSError:
            pass


@unittest.skipUnless(os.access(BIN, os.X_OK), 'osa_prod not built (osa_news_stream_selftest)')
class CurlWebSocketTls(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.tmp = tempfile.TemporaryDirectory()
        self.key, self.crt = _self_signed(self.tmp.name)
        os.environ['OSA_NEWS_WS_CAINFO'] = self.crt          # tests only: trust the self-signed certificate

    def tearDown(self):
        os.environ.pop('OSA_NEWS_WS_CAINFO', None)
        self.tmp.cleanup()

    def test_wss_frames_http11_no_h2(self):
        srv = TlsServer([frame(0x1, b'hello'), frame(0x9, b'p'), frame(0x1, ('y' * 60000).encode()),
                         frame(0x8, struct.pack('>H', 1000) + b'bye')], self.key, self.crt)
        srv.start()
        out = run_cpp(['ws', f"wss://localhost:{srv.port}/v1beta1/news", '--recv', '3', '--send', '{"action": "auth"}'])
        srv.join(5)
        got = [json.loads(line) for line in out.splitlines() if line]
        self.assertEqual(got, [{'text': 'hello'}, {'text': 'y' * 60000}, {'error': 'closed by the server (1000) bye'}])
        self.assertIn(srv.alpn, (None, 'http/1.1'))          # never h2: a WebSocket upgrade is HTTP/1.1
        self.assertIn((0xA, b'p'), srv.got)

    def test_stream_thread_over_wss(self):
        hello = [frame(0x1, t.encode()) for t in ('[{"T":"success","msg":"connected"}]',
                                                  '[{"T":"success","msg":"authenticated"}]',
                                                  '[{"T":"subscription","news":["*"]}]')]
        news = json.dumps([{'T': 'n', 'id': 1, 'headline': 'Runco wins FDA approval for its lead drug',
                            'summary': 'big', 'created_at': '2026-10-30T13:59:58Z', 'symbols': ['RUNC'],
                            'source': 'benzinga', 'url': 'https://x/1'}]).encode()
        srv = TlsServer(hello + [frame(0x1, news)], self.key, self.crt)
        srv.start()
        out = run_cpp(['live', f"wss://localhost:{srv.port}/v1beta1/news", '1.5'])
        srv.join(5)
        got = [json.loads(line) for line in out.splitlines() if line]
        items = [json.loads(e['item']) for e in got if 'item' in e]
        self.assertEqual([i['symbols'] for i in items], [['RUNC']])
        self.assertIn({'running_after_stop': False}, got)

    def test_untrusted_certificate_refused(self):
        os.environ.pop('OSA_NEWS_WS_CAINFO', None)
        srv = TlsServer([frame(0x1, b'hello')], self.key, self.crt)
        srv.start()
        out = run_cpp(['ws', f"wss://localhost:{srv.port}/v1"])
        self.assertIn('error', json.loads(out.splitlines()[0]))


if __name__ == '__main__':
    unittest.main()
