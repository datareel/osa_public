# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Streaming news: the stdlib WebSocket client (wsclient.py) against a local server, the Alpaca news stream
(stream.py: auth, subscribe, items, errors, keys never in errors) and the news manager storing what the stream
brings, only while the node gate allows it. Offline: python3 -m unittest tests.test_stream (python/osa_news).
"""

import base64
import hashlib
import json
import os
import socket
import struct
import sys
import threading
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # fakes.py, also when run as tests.<name> from python/osa_news
from fakes import temp_data

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from osa_news import manager as M  # noqa: E402
from osa_news import paths  # noqa: E402
from osa_news.stream import AlpacaStream, parse_alpaca  # noqa: E402
from osa_news.wsclient import WebSocket, WsError  # noqa: E402
from test_manager import FRI, FakeApi, Sync, make_data, write  # noqa: E402
from osa_sip import manager as sipm  # noqa: E402

NEWS = {'T': 'n', 'id': 1, 'headline': 'Runco wins FDA approval for its lead drug', 'summary': 'big',
        'created_at': '2026-10-30T13:59:58Z', 'symbols': ['RUNC'], 'source': 'benzinga', 'url': 'https://x/1'}


def frame(opcode, payload: bytes) -> bytes:
    n = len(payload)
    head = bytes([0x80 | opcode]) + (bytes([n]) if n < 126 else bytes([126]) + struct.pack('>H', n))
    return head + payload


class LocalServer(threading.Thread):
    """A one-connection WebSocket server on localhost: the handshake, then the scripted frames, then it reads the
    client's frames (unmasked here) into self.got."""

    def __init__(self, frames):
        super().__init__(daemon=True)
        self.srv = socket.socket()
        self.srv.bind(('127.0.0.1', 0))
        self.srv.listen(1)
        self.port = self.srv.getsockname()[1]
        self.frames, self.got = frames, []

    def run(self):
        conn, _ = self.srv.accept()
        req = b''
        while b'\r\n\r\n' not in req:
            req += conn.recv(4096)
        key = [l.split(b': ')[1] for l in req.split(b'\r\n') if l.lower().startswith(b'sec-websocket-key')][0]
        accept = base64.b64encode(hashlib.sha1(key + b'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').digest())
        conn.sendall(b'HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n'
                     b'Sec-WebSocket-Accept: ' + accept + b'\r\n\r\n')
        for f in self.frames:
            conn.sendall(f)
        conn.settimeout(2)
        try:
            while True:
                b1, b2 = conn.recv(2)
                n = b2 & 0x7F
                mask = conn.recv(4)
                data = bytes(b ^ mask[i % 4] for i, b in enumerate(conn.recv(n)))
                self.got.append((b1 & 0x0F, data))
        except (OSError, ValueError):
            pass
        conn.close()


class WsClientTest(unittest.TestCase):
    def test_frames(self):
        big = ('x' * 300).encode()
        srv = LocalServer([frame(0x1, b'hello'), frame(0x9, b'p'),            # a ping is answered with a pong
                           bytes([0x01, 3]) + b'abc', bytes([0x80, 3]) + b'def',   # a fragmented message
                           frame(0x1, big), frame(0x8, struct.pack('>H', 1000) + b'bye')])
        srv.start()
        ws = WebSocket(f"ws://127.0.0.1:{srv.port}/v1")
        self.assertEqual(ws.recv(2), 'hello')
        self.assertEqual(ws.recv(2), 'abcdef')
        self.assertEqual(ws.recv(2), 'x' * 300)
        ws.send_text('{"action": "auth"}')
        with self.assertRaises(WsError):
            ws.recv(2)
        ws.close()
        srv.join(3)
        self.assertIn((0xA, b'p'), srv.got)
        self.assertIn((0x1, b'{"action": "auth"}'), srv.got)

    def test_timeout_returns_none(self):
        srv = LocalServer([])
        srv.start()
        ws = WebSocket(f"ws://127.0.0.1:{srv.port}/")
        self.assertIsNone(ws.recv(0.2))
        ws.close()


class FakeWs:
    def __init__(self, script):
        self.script, self.sent, self.closed = list(script), [], False

    def recv(self, timeout=None):
        if not self.script:
            raise WsError('closed by the server (1000)')
        x = self.script.pop(0)
        if isinstance(x, Exception):
            raise x
        return x

    def send_text(self, text):
        self.sent.append(json.loads(text))

    def ping(self):
        pass

    def close(self):
        self.closed = True


HELLO = ['[{"T":"success","msg":"connected"}]', '[{"T":"success","msg":"authenticated"}]',
         '[{"T":"subscription","news":["*"]}]']


class AlpacaStreamTest(unittest.TestCase):
    def test_session(self):
        ws = FakeWs(HELLO + [None, json.dumps([NEWS, {'T': 'n', 'headline': ''}])])
        s = AlpacaStream('KEYID', 'SECRETX', connect=lambda url: ws)
        with self.assertRaises(WsError):
            s.session()
        self.assertEqual(ws.sent[0], {'action': 'auth', 'key': 'KEYID', 'secret': 'SECRETX'})
        self.assertEqual(ws.sent[1], {'action': 'subscribe', 'news': ['*']})
        items = s.drain()
        self.assertEqual([(i['symbols'], i['api'], i['publisher']) for i in items], [(['RUNC'], 'alpaca_stream', 'Benzinga')])
        self.assertEqual(items[0]['rating'], 'explode')
        self.assertEqual((s.state['items'], s.state['messages']), (1, 1))

    def test_auth_refused_and_keys_never_reported(self):
        ws = FakeWs([HELLO[0], '[{"T":"error","code":402,"msg":"auth failed for SECRETX"}]'])
        s = AlpacaStream('KEYID', 'SECRETX', connect=lambda url: ws, backoff_sec=0.01)
        t = threading.Thread(target=s.run)
        t.start()
        for _ in range(100):
            if s.state['last_error']:
                break
            threading.Event().wait(0.01)
        s.stop()
        t.join(2)
        self.assertIn('expected', s.state['last_error'])
        self.assertNotIn('SECRETX', s.state['last_error'])
        self.assertIn('***', s.state['last_error'])

    def test_backoff_resets_after_a_stable_session(self):
        now = [1000.0]
        waits = []
        s = AlpacaStream('k', 's', backoff_sec=5, backoff_max_sec=120, clock=lambda: now[0])
        runs = iter([0, 0, 90, 0])                      # seconds each session stays connected

        def session():
            up = next(runs, None)
            if up is None:
                s.stop_event.set()
                raise WsError('done')
            s.state['since'] = now[0]
            now[0] += up
            raise WsError('dropped')
        s.session = session
        s.stop_event.wait = lambda sec: waits.append(sec) or s.stop_event.is_set()
        s.run()
        self.assertEqual(waits[:4], [5, 10, 5, 10])     # doubled, then back to 5 after the 90 s session

    def test_stream_error_message(self):
        ws = FakeWs(HELLO + ['[{"T":"error","code":406,"msg":"connection limit exceeded"}]'])
        s = AlpacaStream('k', 's', connect=lambda url: ws)
        with self.assertRaises(WsError) as ctx:
            s.session()
        self.assertIn('connection limit', str(ctx.exception))

    def test_parse(self):
        self.assertEqual(parse_alpaca({'T': 'success'}), [])
        self.assertEqual(len(parse_alpaca([NEWS, NEWS])), 2)


class FakeStream:
    def __init__(self):
        self.items, self.started, self.stopped = [], 0, 0
        self.state = {'connected': True}
        self.alive = False

    def start(self):
        self.started += 1
        self.alive = True

    def stop(self):
        self.stopped += 1
        self.alive = False

    def running(self):
        return self.alive

    def drain(self):
        out, self.items = self.items, []
        return out


class ManagerStreamTest(unittest.TestCase):
    def make(self, gate_rc=0, stream='auto', keys=True):
        self.data = make_data()
        files = sipm.Files(os.path.join(self.data, 'var', 'osa_news_manager'))
        files.create()
        alpaca = FakeApi('alpaca', 'batch')
        if not keys:
            alpaca.KEYS = ('NOT_SET_ANYWHERE_X',)
        cfg = os.path.join(self.data, 'cfg.json')
        write(cfg, json.dumps({'apis': ['alpaca'], 'gate': '/bin/gate', 'runner_detector': False, 'ingest': False, 'news_db_enabled': False,
                               'stream_alpaca': stream, 'check': False}))
        self.gate = [gate_rc]
        m = M.NewsManager(files, cfg, data=self.data, clock=lambda: FRI, gate_runner=lambda argv: self.gate[0],
                          api_factory=lambda n: alpaca, executor=Sync())
        self.fake = FakeStream()
        m.stream_factory = lambda: self.fake
        return m

    def test_items_stored_and_hot(self):
        m = self.make()
        m.tick(FRI)
        self.assertEqual(self.fake.started, 1)
        item = parse_alpaca([NEWS])[0]
        self.fake.items = [item]
        m.tick(FRI + 1)
        with open(os.path.join(paths.by_symbol_root(self.data), 'RUNC.json')) as h:
            self.assertEqual(json.load(h)['items'][0]['title'], NEWS['headline'])
        self.assertEqual(m.stream_today['items'], 1)
        self.assertEqual(m.stream_today['lag_sec'], 3.0)       # published 13:59:58, stored 14:00:01
        with open(m.files.state) as h:
            self.assertEqual(json.load(h)['stream']['items'], 1)

    def test_gate_refusal_stops_it(self):
        m = self.make()
        m.tick(FRI)
        self.assertTrue(self.fake.alive)
        self.gate[0] = 1
        m.gate['checked'] = 0
        m.tick(FRI + 120)
        self.assertEqual(self.fake.stopped, 1)
        self.assertIsNone(m.stream)

    def test_stream_failure_never_stops_the_polls(self):
        m = self.make(stream=True)
        api = m.apis['alpaca']

        def boom():
            raise RuntimeError('stream constructor failed')
        m.stream_factory = boom
        m.tick(FRI)                                     # no exception out of tick
        self.assertIsNone(m.stream)
        self.assertIn('stream constructor failed', m.stream_today['error'])
        self.assertTrue(api.calls)                      # the polls ran
        m.stream_factory = lambda: self.fake            # a stream whose items break the store
        m.tick(FRI + 1)
        self.fake.items = [{'not': 'an item'}]
        real_add = m.store.add

        def add(items):                                 # a bad stream item breaks the store; poll items do not
            if any('not' in i for i in items):
                raise ValueError('bad item')
            return real_add(items)
        m.store.add = add
        n = len(api.calls)
        m.tick(FRI + 400)
        self.assertIsNone(m.stream)
        self.assertEqual(self.fake.stopped, 1)
        self.assertGreater(len(api.calls), n)
        m.apis.pop('alpaca')                            # stream_alpaca on but no alpaca API: not wanted (no KeyError)
        self.assertFalse(m.stream_wanted())

    def test_off_without_keys_or_setting(self):
        m = self.make(keys=False)
        m.tick(FRI)
        self.assertIsNone(m.stream)
        m = self.make(stream=False)
        m.tick(FRI)
        self.assertIsNone(m.stream)


class NewsDbChildTest(unittest.TestCase):
    """The news manager keeps cpp/bin/osa_news_db --follow (the news object database writer) running at nice 10:
    restarted with a backoff, killed and restarted when its heartbeat stops, off with news_db_enabled false, its state
    in status --json, stopped with the manager."""

    def make(self, enabled=True):
        data = make_data()
        files = sipm.Files(os.path.join(data, 'var', 'osa_news_manager'))
        files.create()
        cfg = os.path.join(data, 'cfg.json')
        write(cfg, json.dumps({'apis': ['a'], 'gate': '', 'runner_detector': False, 'stream_alpaca': False,
                               'ingest': False, 'check': False, 'news_db_enabled': enabled, 'news_db_hang_sec': 900}))
        api = FakeApi('a', 'batch')
        self.env = mock.patch.dict(os.environ, {'OSAvar': os.path.join(data, 'var')})
        self.env.start()
        self.addCleanup(self.env.stop)
        m = M.NewsManager(files, cfg, data=data, clock=lambda: FRI, api_factory=lambda n: api, executor=Sync())
        self.started = []

        def launch(argv):
            self.started.append(argv)
            return FakeProc(2000 + len(self.started))
        m.news_db_launcher = launch
        return m, data

    def beat(self, m, data, t, pid=None):
        out = os.path.join(data, 'var', 'osa_news_db', 'oodb')
        os.makedirs(out, exist_ok=True)
        write(os.path.join(out, 'writer.json'), json.dumps({'pid': pid or m.news_db.pid, 'heartbeat': t,
                                                             'last_commit': t - 5, 'phase': 'follow', 'created': 7}))

    def test_started_niced_restarted_and_in_the_status(self):
        m, data = self.make()
        m.tick(FRI)
        self.assertEqual(len(self.started), 1)
        self.assertEqual(self.started[0][:3], ['nice', '-n', '10'])
        self.assertTrue(self.started[0][3].endswith('cpp/bin/osa_news_db'))
        self.assertEqual(self.started[0][4:7], ['--follow', '--data', data])
        self.assertIn('--var', self.started[0])
        self.beat(m, data, FRI + 1)
        m.tick(FRI + 1)
        self.assertEqual(len(self.started), 1)
        m.news_db.returncode = 1                            # it died: restarted after news_db_restart_sec
        m.tick(FRI + 2)
        self.assertEqual(len(self.started), 1)
        m.tick(FRI + 31)
        self.assertEqual(len(self.started), 1)              # news_db_restart_sec 30 (11/13 vet)
        m.tick(FRI + 32)
        self.assertEqual(len(self.started), 2)
        self.beat(m, data, FRI + 32)
        m.tick(FRI + 33)
        with open(m.files.state) as h:
            st = json.load(h)['news_db']
        self.assertEqual((st['running'], st['restarts'], st['last_exit'], st['phase'], st['created']),
                         (True, 1, 1, 'follow', 7))
        text = M.describe_status({'news_db': st}, 1, 2, FRI + 34)
        self.assertIn('News object database (osa_news_db): running', text)
        child = m.news_db
        m.stop_requested = True                             # the manager stops (osa_update.sh stop): so does it
        m.tick(FRI + 35)
        self.assertTrue(child.terminated)

    def test_exit_4_backoff_doubles_to_the_cap_and_resets_after_a_healthy_run(self):
        """11/13 vet: osa_news_db exits 4 after 20 failed passes in a row; the restarts wait 30 s, doubling to 600 s,
        and the wait starts at 30 s again after a run of news_db_stable_sec (600 s) up."""
        m, data = self.make()
        t = FRI
        m.tick(t)
        waits = []
        for _ in range(7):                                  # a writer that exits 4 again 5 s after each start
            t += 5
            m.news_db.returncode = 4
            m.tick(t)
            started = len(self.started)
            gone = t
            while len(self.started) == started:
                t += 1
                m.tick(t)
            waits.append(t - gone)
        self.assertEqual(waits, [30, 60, 120, 240, 480, 600, 600])
        self.assertEqual(m.news_db_state['last_exit'], 4)
        t += 601                                            # healthy for news_db_stable_sec: the backoff resets
        self.beat(m, data, t)
        m.tick(t)
        m.news_db.returncode = 4
        t += 1
        m.tick(t)
        gone = t
        started = len(self.started)
        while len(self.started) == started:
            t += 1
            m.tick(t)
        self.assertEqual(t - gone, 30)

    def test_hang_is_killed_and_restarted(self):
        m, data = self.make()
        m.tick(FRI)
        self.beat(m, data, FRI + 10)
        m.tick(FRI + 800)                                   # beat 790 s ago: still within news_db_hang_sec
        self.assertEqual(len(self.started), 1)
        first = m.news_db
        m.tick(FRI + 911)                                   # 901 s: hung
        self.assertEqual(first.returncode, -9)
        self.assertEqual(m.news_db_state['hangs'], 1)
        m.tick(FRI + 941)
        self.assertEqual(len(self.started), 2)

    def test_a_long_first_start_that_beats_is_left_alone(self):
        m, data = self.make()
        m.tick(FRI)
        for t in range(0, 1800, 60):                        # 30 minutes of first pass, beating every minute
            self.beat(m, data, FRI + t)
            m.tick(FRI + t + 1)
        self.assertEqual(len(self.started), 1)
        self.assertEqual(m.news_db_state['hangs'], 0)

    def test_off(self):
        m, data = self.make(enabled=False)
        m.tick(FRI)
        self.assertEqual(self.started, [])
        with open(m.files.state) as h:
            st = json.load(h)['news_db']
        self.assertIn('off (news_db_enabled false)', M.describe_status({'news_db': st}, 1, 2, FRI))


if __name__ == '__main__':
    unittest.main()


class FakeProc:
    def __init__(self, pid):
        self.pid, self.returncode, self.terminated = pid, None, False

    def poll(self):
        return self.returncode

    def terminate(self):
        self.terminated, self.returncode = True, -15

    def wait(self, timeout=None):
        return self.returncode

    def kill(self):
        self.returncode = -9


class IngestChildTest(unittest.TestCase):
    """The news manager keeps cpp/bin/osa_ingest --follow running beside itself."""

    def make(self, ingest=True):
        data = make_data()
        files = sipm.Files(os.path.join(data, 'var', 'osa_news_manager'))
        files.create()
        cfg = os.path.join(data, 'cfg.json')
        write(cfg, json.dumps({'apis': ['a'], 'gate': '', 'runner_detector': False, 'stream_alpaca': False,
                               'ingest': ingest, 'ingest_restart_sec': 10, 'check': False,
                               'news_db_enabled': False}))
        api = FakeApi('a', 'batch')
        m = M.NewsManager(files, cfg, data=data, clock=lambda: FRI, api_factory=lambda n: api, executor=Sync())
        self.started = []

        def launch(argv):
            self.started.append(argv)
            return FakeProc(1000 + len(self.started))
        m.ingest_launcher = launch
        return m, data

    def test_started_restarted_stopped(self):
        m, data = self.make()
        m.tick(FRI)
        self.assertEqual(len(self.started), 1)
        self.assertEqual(self.started[0][1:6], ['--follow', '--backend', 'datareel', '--data', data])
        m.tick(FRI + 1)
        self.assertEqual(len(self.started), 1)              # running: not started twice
        m.ingest.returncode = 1                             # it died
        m.tick(FRI + 2)
        self.assertEqual(len(self.started), 1)              # waits ingest_restart_sec
        m.tick(FRI + 13)
        self.assertEqual(len(self.started), 2)
        with open(m.files.state) as h:
            st = json.load(h)['ingest']
        self.assertEqual((st['running'], st['restarts'], st['last_exit']), (True, 1, 1))
        m.config['ingest_backend'] = 'sqlite'               # a reload switched the backend: restarted with it
        old = m.ingest
        m.tick(FRI + 20)
        self.assertTrue(old.terminated)
        self.assertEqual(self.started[-1][1:4], ['--follow', '--backend', 'sqlite'])
        child = m.ingest
        m.stop_requested = True
        m.tick(FRI + 14)
        self.assertTrue(child.terminated)
        self.assertIn('Object database (osa_ingest)', M.describe_status(st and {'ingest': st}, 1, 2, FRI))

    def test_backoff(self):
        m, _ = self.make()
        t = FRI
        m.tick(t)
        delays = []
        for _ in range(8):                                  # quick exits: 10, 20, 40, ... up to 600 s
            m.ingest.returncode = 1
            m.tick(t + 1)
            delays.append(m.ingest_next - (t + 1))
            t = m.ingest_next
            m.tick(t)
        self.assertEqual(delays, [10, 20, 40, 80, 160, 320, 600, 600])
        m.tick(t + 700)                                     # up 700 s: the next exit starts over at 10 s
        m.ingest.returncode = 1
        m.tick(t + 701)
        self.assertEqual(m.ingest_next - (t + 701), 10)

    def test_start_failure_backs_off_quietly(self):
        m, _ = self.make()
        calls = []

        def broken(argv):
            calls.append(argv)
            raise OSError(8, 'Exec format error')
        m.ingest_launcher = broken
        with self.assertLogs('osa_news.manager', level='WARNING') as logs:
            for sec in range(0, 100):                       # 100 ticks, a second apart
                m.tick(FRI + sec)
        self.assertEqual(len(calls), 4)                     # at 0, 10, 30, 70 s
        self.assertEqual(len(logs.output), 4)               # one line each, no traceback
        self.assertIn('Exec format error', m.ingest_state['last_error'])
        self.assertIsNone(m.ingest)

    def test_no_journal(self):
        m, _ = self.make()
        m.config['ingest_journal'] = False
        m.tick(FRI)
        self.assertIn('--no-journal', self.started[-1])

    def test_ship_log(self):
        """11/10/2026: ingest_ship_log adds --ship-log <dir> (${VAR} expanded); off by default; a change restarts it."""
        m, _ = self.make()
        m.tick(FRI)
        self.assertNotIn('--ship-log', self.started[-1])                 # the default: off
        old_var = os.environ.get('OSAvar')
        os.environ['OSAvar'] = '/tmp/osa_var_test'
        try:
            m.config['ingest_ship_log'] = '${OSAvar}/osa_monitor/realtime'
            old = m.ingest
            m.tick(FRI + 1)
            self.assertTrue(old.terminated)                              # a reload that turns it on restarts it
            m.tick(FRI + 2)
            argv = self.started[-1]
            self.assertEqual(argv[argv.index('--ship-log') + 1], '/tmp/osa_var_test/osa_monitor/realtime')
            m.tick(FRI + 3)
            n = len(self.started)
            m.tick(FRI + 4)
            self.assertEqual(len(self.started), n)                       # unchanged: not restarted again
            m.config['ingest_ship_log'] = ''
            old = m.ingest
            m.tick(FRI + 5)
            self.assertTrue(old.terminated)
            m.tick(FRI + 6)
            self.assertNotIn('--ship-log', self.started[-1])
        finally:
            if old_var is None:
                os.environ.pop('OSAvar', None)
            else:
                os.environ['OSAvar'] = old_var

    def test_ship_log_derived(self):
        """11/10/2026 (r4 review): with the ship log on, --ship-log-derived by_*.btx goes with it (the default;
        ingest_ship_log_derived), '' leaves it out, a bad value is refused (every index shipped), a change restarts
        osa_ingest, and with the ship log off it is never passed."""
        m, data = self.make()
        old_var = os.environ.get('OSAvar')
        os.environ['OSAvar'] = os.path.join(data, 'var')
        try:
            m.config['ingest_ship_log_derived'] = 'by_*.btx'
            m.tick(FRI)
            self.assertNotIn('--ship-log-derived', self.started[-1])     # the ship log off: never passed
            m.config['ingest_ship_log'] = '${OSAvar}/osa_monitor/realtime'
            m.tick(FRI + 1)
            m.tick(FRI + 2)
            argv = self.started[-1]
            self.assertEqual(argv[argv.index('--ship-log-derived') + 1], 'by_*.btx')
            m.config['ingest_ship_log_derived'] = ''
            old = m.ingest
            m.tick(FRI + 3)
            self.assertTrue(old.terminated)                              # a change restarts it
            m.tick(FRI + 4)
            self.assertIn('--ship-log', self.started[-1])
            self.assertNotIn('--ship-log-derived', self.started[-1])
            for bad in ('by_/x.btx', 'a b', 7):
                m.config['ingest_ship_log_derived'] = bad
                with self.assertLogs('osa_news.manager', level='WARNING') as logs:
                    self.assertEqual(m.ingest_ship_derived(), '')
                self.assertIn('refused', logs.output[0])
        finally:
            if old_var is None:
                os.environ.pop('OSAvar', None)
            else:
                os.environ['OSAvar'] = old_var

    def test_ship_objects(self):
        """11/15/2026 (osa-perobject-74): ingest_ship_objects true passes --ship-objects with the ship log on only (off by
        default; never without the ship log), and a change restarts osa_ingest."""
        m, data = self.make()
        old_var = os.environ.get('OSAvar')
        os.environ['OSAvar'] = os.path.join(data, 'var')
        try:
            m.config['ingest_ship_objects'] = True
            m.tick(FRI)
            self.assertNotIn('--ship-objects', self.started[-1])         # the ship log off: never passed
            m.config['ingest_ship_log'] = '${OSAvar}/osa_monitor/realtime'
            m.tick(FRI + 1)
            m.tick(FRI + 2)
            self.assertIn('--ship-objects', self.started[-1])
            n = len(self.started)
            m.tick(FRI + 3)
            self.assertEqual(len(self.started), n)                       # unchanged: not restarted
            m.config['ingest_ship_objects'] = False
            old = m.ingest
            m.tick(FRI + 4)
            self.assertTrue(old.terminated)                              # a change restarts it
            m.tick(FRI + 5)
            self.assertIn('--ship-log', self.started[-1])
            self.assertNotIn('--ship-objects', self.started[-1])
            m.config.pop('ingest_ship_objects')
            m.tick(FRI + 6)
            self.assertNotIn('--ship-objects', self.started[-1])         # off by default
        finally:
            if old_var is None:
                os.environ.pop('OSAvar', None)
            else:
                os.environ['OSAvar'] = old_var

    def test_ship_log_refused(self):
        """11/10/2026: ingest_ship_log must be empty or exactly the realtime root: 123, true, ${UNSET}/x, $OSAvar/x
        (no braces: never expanded) and the old ${OSAvar}/osa_monitor are refused with a warning (no --ship-log)."""
        m, data = self.make()
        old_var = os.environ.get('OSAvar')
        os.environ['OSAvar'] = os.path.join(data, 'var')
        os.environ.pop('GXREPL_UNSET_TEST', None)
        try:
            for bad in (123, True, '${GXREPL_UNSET_TEST}/x', '$OSAvar/x', '${OSAvar}/osa_monitor',
                        '/${OSAvar}/osa_monitor/realtime'):
                m.config['ingest_ship_log'] = bad
                with self.assertLogs('osa_news.manager', level='WARNING') as logs:
                    self.assertEqual(m.ingest_ship_root(), '')
                self.assertIn('refused', logs.output[0])
            m.config['ingest_ship_log'] = '${OSAvar}/osa_monitor/realtime/'
            self.assertEqual(m.ingest_ship_root(), os.path.join(data, 'var', 'osa_monitor', 'realtime'))
            m.config['ingest_ship_log'] = '${OSAvar}/osa_monitor'
            m.tick(FRI)
            self.assertNotIn('--ship-log', self.started[-1])
        finally:
            if old_var is None:
                os.environ.pop('OSAvar', None)
            else:
                os.environ['OSAvar'] = old_var

    def test_off(self):
        m, _ = self.make(ingest=False)
        m.tick(FRI)
        self.assertEqual(self.started, [])
        self.assertIsNone(m.ingest)
