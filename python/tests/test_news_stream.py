# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The live news stream (osa.data.news.stream, CHANGELOG A484): the WebSocket frames, the login, the stories in the
store, the reconnect and its waits, and when the news chain rests on the stream. Nothing connects: the connections
are scripted (the engine's test_news_stream.cpp, synthetic stories)."""
import json
import os
import unittest

from osa.calendar import market as cal
from osa.core import json_io
from osa.data import provider_chain as pc
from osa.data.news.service import poll_chain
from osa.data.news.source import Fetcher, Response, load_status
from osa.data.news.sources import make_source
from osa.data.news.store import Store
from osa.data.news.stream import (GOT_ALIVE, GOT_QUIET, GOT_TEXT, StreamError, StreamHooks, StreamLogin, WsFrames,
                                  run_stream, stream_covers, stream_status_path)
from tests.scen import REPO, scratch


def fri(hh, mm):
    return cal.from_et(cal.parse_date("2026-12-11"), hh * 60 + mm)


def root(name):
    prod_root = scratch("stream_" + name)
    json_io.atomic_write(prod_root + "/etc/feeds_owner.json", '{"schema": "feeds_owner/1", "owner": "osa"}\n')
    return prod_root


def story(i, title, sym="QZAB"):
    return json.dumps([{"T": "n", "id": i, "headline": title, "created_at": "2026-12-11T15:00:00Z", "symbols": [sym],
                        "url": "https://news.example.invalid/%d" % i, "summary": "", "source": "benzinga"}])


LOGIN = ['[{"T":"success","msg":"connected"}]', '[{"T":"success","msg":"authenticated"}]',
         '[{"T":"subscription","news":["*"]}]']


def session(more):
    return LOGIN + list(more)


class World:
    """one scripted world: each connection plays its steps; the clock moves with every read and wait"""

    def __init__(self):
        self.now = fri(10, 0)
        self.sessions = []
        self.sent, self.waits, self.logs = [], [], []
        self.logins = self.pings = self.stored = 0
        self.done = False

    class Conn:
        def __init__(self, w, steps):
            self.w, self.steps, self.i = w, steps, 0

        def send_text(self, t):
            self.w.sent.append(t)

        def ping(self):
            self.w.pings += 1

        def recv(self, sec):
            if self.i >= len(self.steps):
                self.w.done = True
                return GOT_QUIET, ""
            s = self.steps[self.i]
            self.i += 1
            if s in ("quiet", "pong"):
                self.w.now += int(sec)
                return (GOT_ALIVE if s == "pong" else GOT_QUIET), ""
            if s.startswith("drop:"):
                raise StreamError(s[5:])
            self.w.now += 1
            return GOT_TEXT, s

    def hooks(self):
        def connect(url):
            if not self.sessions:
                self.done = True
                raise StreamError("no more sessions")
            s = self.sessions.pop(0)
            if s and s[0] == "refuse":
                raise StreamError("no connection: SECRETVALUE")
            return World.Conn(self, s)

        def login():
            self.logins += 1
            return StreamLogin("KEYID", "SECRETVALUE", "")

        def wait(n):
            self.now += n
            self.waits.append(n)

        def stored(items):
            self.stored += len(items)
        return StreamHooks(connect, login, lambda: self.now, wait, lambda: self.done, stored, self.logs.append)


def status(prod_root):
    return json_io.read_json(stream_status_path(prod_root))[0] or {}


def write_stream(prod_root, connected, updated, good, last):
    json_io.atomic_write(stream_status_path(prod_root), json.dumps({"connected": connected, "updated": updated,
                                                             "good_since": good, "last_message": last,
                                                             "last_item_at": last}) + "\n")


class Stream(unittest.TestCase):
    def test_frames_are_read_whole_split_and_in_parts(self):
        mask = [1, 2, 3, 4]
        for n in (5, 300, 70000):   # the three length forms
            payload = "x" * n
            f = WsFrames.frame(0x1, payload, mask)
            w = WsFrames()
            w.feed(f[:-1])
            self.assertEqual(w.next()[0], WsFrames.MORE)
            w.feed(f[-1:])
            self.assertEqual(w.next(), (WsFrames.TEXT, payload))
        w = WsFrames()   # a message in two parts with a ping between them, unmasked as a server sends
        w.feed(b"\x01\x03abc" + b"\x89\x01p" + b"\x80\x02de" + b"\x88\x05\x03\xe8bye")
        self.assertEqual(w.next(), (WsFrames.PING, "p"))
        self.assertEqual(w.next(), (WsFrames.TEXT, "abcde"))
        self.assertEqual(w.next(), (WsFrames.CLOSE, "1000 bye"))
        big = WsFrames()
        big.feed(b"\x81\x7f\x7f\xff\xff\xff\xff\xff\xff\xff")
        with self.assertRaises(StreamError):
            big.next()

    def test_a_story_is_stored_at_once_and_a_polled_copy_is_the_same_item(self):
        prod_root = root("store")
        store = Store(prod_root, 3650)
        w = World()
        w.sessions = [session([story(1, "QZAB wins a large order"), "not json", story(1, "QZAB wins a large order"),
                               "quiet"])]
        run_stream(prod_root, store, w.hooks())
        self.assertEqual(len(store.day_items("2026-12-11")), 1)
        self.assertEqual(w.stored, 1)
        self.assertEqual(len(w.sent), 2)
        self.assertIn('"auth"', w.sent[0])
        self.assertIn('"*"', w.sent[1])
        src = make_source("alpaca")
        from osa.data.news.source import Request
        req = Request(symbols=["QZAB"])
        p = src.parse(req, '{"news":' + story(1, "QZAB wins a very large order") + "}", w.now)
        self.assertEqual(len(p.items), 1)
        self.assertEqual(store.add(p.items, w.now).new_items, 0)
        self.assertIs(status(prod_root)["connected"], False)   # a clean end says so at once
        self.assertEqual(status(prod_root)["new_today"], 1)

    def test_a_drop_waits_longer_each_time_and_a_good_run_starts_over(self):
        prod_root = root("drop")
        w = World()
        up = LOGIN + ["pong"] * 20 + ["drop:connection closed"]   # 100 s up
        w.sessions = [["refuse"], ["refuse"], ["refuse"], up, ["refuse"]]
        run_stream(prod_root, Store(prod_root, 3650), w.hooks())
        self.assertEqual(sum(w.waits), 5 + 10 + 20 + 5 + 10)
        self.assertEqual(w.logins, 1)
        self.assertGreaterEqual(w.pings, 3)
        for l in w.logs:
            self.assertNotIn("SECRETVALUE", l)
        self.assertNotIn("SECRETVALUE", json.dumps(status(prod_root)))

    def test_a_silent_connection_is_dropped(self):
        prod_root = root("silent")
        w = World()
        w.sessions = [session(["quiet"] * 40)]
        run_stream(prod_root, Store(prod_root, 3650), w.hooks())
        self.assertTrue(any("no sign of life" in l for l in w.logs))

    def test_a_refused_key_rests_half_an_hour_and_is_read_again(self):
        prod_root = root("auth")
        w = World()
        w.sessions = [[LOGIN[0], '[{"T":"error","code":402,"msg":"auth failed"}]'], session(["quiet"])]
        run_stream(prod_root, Store(prod_root, 3650), w.hooks())
        self.assertEqual(sum(w.waits), 1800)
        self.assertEqual(w.logins, 2)
        self.assertIn("news_stream_down", json_io.read_text(prod_root + "/var/alerts.jsonl") or "")

    def test_stories_wait_while_the_store_cannot_be_written(self):
        prod_root = root("full")
        json_io.atomic_write(prod_root + "/news/items", "a file where the folder should be\n")
        store = Store(prod_root, 3650)
        w = World()
        h = w.hooks()
        reads = [0]
        broken = [False]

        def clock():
            reads[0] += 1
            if reads[0] == 40:   # later the disk is well again
                st = status(prod_root)
                broken[0] = st.get("good_since", 0) != 0 and st.get("waiting", 0) > 0
                os.remove(prod_root + "/news/items")
            return w.now
        h.clock = clock
        w.sessions = [session([story(1, "QZAB wins a large order")] + ["pong"] * 40)]
        run_stream(prod_root, store, h)
        self.assertFalse(broken[0])
        self.assertEqual(len(store.day_items("2026-12-11")), 1)
        self.assertEqual(status(prod_root)["waiting"], 0)

    def test_the_stream_covers_the_news_only_when_it_is_whole(self):
        prod_root = root("covers")
        now = fri(10, 0)
        self.assertFalse(stream_covers(prod_root, now)[0])
        write_stream(prod_root, True, now, now - 600, now - 60)
        self.assertEqual(stream_covers(prod_root, now), (True, now - 60))
        write_stream(prod_root, False, now, now - 600, now - 60)
        self.assertFalse(stream_covers(prod_root, now)[0])
        write_stream(prod_root, True, now - 90, now - 600, now - 60)   # the process hangs
        self.assertFalse(stream_covers(prod_root, now)[0])
        write_stream(prod_root, True, now, now - 100, now - 60)   # just connected: the polls read the gap
        self.assertFalse(stream_covers(prod_root, now)[0])
        write_stream(prod_root, True, now, now - 7200, now - 3000)   # no message for 50 minutes in the session
        self.assertFalse(stream_covers(prod_root, now)[0])
        night = fri(22, 0)
        write_stream(prod_root, True, night, night - 7200, night - 3000)   # quiet at night is normal
        self.assertTrue(stream_covers(prod_root, night)[0])

    def test_the_chain_rests_on_the_stream_and_asks_again_when_it_is_down(self):
        class Counting(Fetcher):
            def __init__(self):
                self.asked = {}

            def get(self, r):
                self.asked[r.source] = self.asked.get(r.source, 0) + 1
                if r.source == "alpaca":
                    return Response(200, '{"news": []}', "")
                return Response(0, "", "not in this test")
        prod_root = root("chain")
        cfg, errs = pc.load_providers_file(REPO + "/etc/providers.json")
        self.assertIsNotNone(cfg, errs)
        store = Store(prod_root, 3650)
        ch = pc.ProviderChain(cfg.services["news"], prod_root)
        f = Counting()
        now = fri(10, 0)
        write_stream(prod_root, True, now, now - 600, now - 60)
        r = poll_chain(ch, f, store, prod_root, ["QZAB"], now)
        self.assertEqual(f.asked.get("alpaca", 0), 0)
        self.assertGreater(f.asked.get("benzinga", 0), 0)
        self.assertTrue(r.cycle.ok)
        st = load_status(prod_root, "alpaca")
        self.assertEqual((st.last_success, st.last_new_at), (now, now - 60))
        write_stream(prod_root, False, now + 60, 0, now)
        poll_chain(ch, f, store, prod_root, ["QZAB"], now + 60)
        self.assertEqual(f.asked.get("alpaca", 0), 1)


if __name__ == "__main__":
    unittest.main()
