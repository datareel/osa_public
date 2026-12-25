# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""stream: the live news stream (the engine's news_stream.h, CHANGELOG A484): one WebSocket that sends every story
seconds after it is published, instead of a request a minute for the watched symbols only. The job news_stream keeps
it running in the engine; it ships disabled.

The items go into the same store as the polls', under the same source name and article ids, so a story that comes
both ways is one item. While the stream covers everything (stream_covers) the news chain does not ask that source;
the moment it does not, the chain asks again as before. <data root>/news/stream/status.json tells which (written
every 15 s).

The twin has the frames, the session logic and the status, with the connection, the clock and the wait as
parameters (tests replay frames). It has no socket: there is no live connection here (no network module outside
python/osa/data/feeds/), so `news stream --live` is refused."""
import json

from osa.calendar import market as cal
from osa.core import json_io
from osa.data.news.alert import raise_alert
from osa.data.news.item import When, et_day, lower, make_item, upper
from osa.data.news.source import backoff_sec, url_encode
from osa.data.news.sources import jget, py_title, sor, sval

STREAM_SETTLE_SEC, STREAM_STATUS_MAX_AGE, STREAM_QUIET_SEC = 300, 60, 1800
MAX_MESSAGE = 16 << 20


class StreamError(Exception):
    pass


class WsFrames:
    """the bytes of a WebSocket (RFC 6455): frames in and out, over any byte stream"""
    MORE, TEXT, PING, PONG, CLOSE = "more", "text", "ping", "pong", "close"

    def __init__(self):
        self._buf = b""
        self._message = b""
        self._in_message = False

    def feed(self, data):
        self._buf += data

    def next(self):
        """(kind, text): the next message (a close: "code reason"); MORE when no whole message is in the buffer.
        Raises StreamError on a broken frame."""
        while True:
            b = self._buf
            if len(b) < 2:
                return self.MORE, ""
            fin, masked, op = b[0] & 0x80, b[1] & 0x80, b[0] & 0x0F
            if b[0] & 0x70:
                raise StreamError("a frame with an unknown extension")
            n = b[1] & 0x7F
            head = 2
            if n in (126, 127):
                nb = 2 if n == 126 else 8
                if len(b) < head + nb:
                    return self.MORE, ""
                n = int.from_bytes(b[2:2 + nb], "big")
                head += nb
            if n > MAX_MESSAGE or len(self._message) + n > MAX_MESSAGE:
                raise StreamError("a message over 16 MB")
            start = head + (4 if masked else 0)
            if len(b) < start + n:
                return self.MORE, ""
            payload = b[start:start + n]
            if masked:
                m = b[head:head + 4]
                payload = bytes(c ^ m[i % 4] for i, c in enumerate(payload))
            self._buf = b[start + n:]
            if op in (0x9, 0xA):
                return (self.PING if op == 0x9 else self.PONG), payload.decode("utf-8", "replace")
            if op == 0x8:
                code = (payload[0] << 8 | payload[1]) if n >= 2 else 1005
                return self.CLOSE, str(code) + (" " + payload[2:].decode("utf-8", "replace") if n > 2 else "")
            if op in (0x1, 0x2):
                self._message = payload
                self._in_message = True
            elif op == 0x0 and self._in_message:
                self._message += payload
            else:
                raise StreamError("an unexpected frame")
            if not fin:
                continue
            self._in_message = False
            text, self._message = self._message, b""
            return self.TEXT, text.decode("utf-8", "replace")

    @staticmethod
    def frame(opcode, payload, mask):
        p = payload.encode("utf-8") if isinstance(payload, str) else payload
        n = len(p)
        f = bytearray([0x80 | opcode])
        nb = 0 if n < 126 else 2 if n < 65536 else 8
        f.append(0x80 | (n if nb == 0 else 126 if nb == 2 else 127))
        if nb:
            f += n.to_bytes(nb, "big")
        f += bytes(mask[:4])
        f += bytes(c ^ mask[i % 4] for i, c in enumerate(p))
        return bytes(f)


# what a connection's recv answers
GOT_TEXT, GOT_QUIET, GOT_ALIVE = "text", "quiet", "alive"


def alpaca_stream_url():
    """the stream's address, as a provider tag (the twin names no host outside the feeds package)"""
    return "alpaca_stream:/v1beta1/news"


def parse_alpaca_stream(messages, now):
    """the stories of a stream message list: {"T": "n", "id", "headline", "created_at", "symbols", "url", "summary",
    "source"}; the items carry the source name and the article id of the polls"""
    out = []
    lst = messages if isinstance(messages, list) else [messages]
    for n in lst:
        if not isinstance(n, dict) or sval(n, "T") != "n":
            continue
        syms = jget(n, "symbols")
        tickers = [t for t in syms if isinstance(t, str)] if isinstance(syms, list) else []
        src = sor(n, "source", "alpaca").strip()
        all_lower = bool(src) and src == lower(src) and src != upper(src)
        it = make_item("alpaca", sval(n, "headline"), When.from_json(jget(n, "created_at")), tickers, sval(n, "url"),
                       sval(n, "summary"), py_title(src) if all_lower else src, "news", None, now)
        if it is None:
            continue
        it.source_id = sval(n, "id")
        out.append(it)
    return out


class StreamSettings:
    def __init__(self):
        self.recv_sec = 5.0
        self.ping_sec = 30
        self.silent_sec = 95      # nothing at all, not even a pong: the connection is dead
        self.login_sec = 15
        self.backoff_sec, self.backoff_max_sec = 5, 120
        self.stable_sec = 60      # up this long: the next drop starts the wait over
        self.auth_rest_sec = 1800  # the key refused: one try each half hour
        self.status_sec = 15
        self.max_pending = 5000   # stories kept while the store cannot be written


class StreamLogin:
    def __init__(self, id_="", secret="", error=""):
        self.id, self.secret, self.error = id_, secret, error


class StreamHooks:
    """connect(url) -> a connection (send_text(t), ping(), recv(timeout) -> (GOT_*, text); raises when it ends);
    login() -> StreamLogin; clock() -> seconds; wait(n); stop() -> bool; stored(items); log(text)"""

    def __init__(self, connect=None, login=None, clock=None, wait=None, stop=None, stored=None, log=None):
        self.connect, self.login, self.clock, self.wait = connect, login, clock, wait
        self.stop, self.stored, self.log = stop, stored, log


class _AuthRefused(Exception):
    pass


def _messages(text):
    try:
        j = json.loads(text)
    except ValueError:
        return []
    return [j] if isinstance(j, dict) else j if isinstance(j, list) else []


def _check_error(lst):
    """an error message of the stream ends the session; 401, 402, 403, 404 and 409: the key refused"""
    for m in lst:
        if not isinstance(m, dict) or m.get("T") != "error":
            continue
        c = m.get("code")
        code = c if isinstance(c, int) and not isinstance(c, bool) else 0
        msg = "stream error %d: %s" % (code, m["msg"] if isinstance(m.get("msg"), str) else "?")
        if 401 <= code <= 404 or code == 409:
            raise _AuthRefused(msg)
        raise StreamError(msg)


def _has(lst, typ, msg=None):
    return any(isinstance(m, dict) and m.get("T") == typ and (msg is None or m.get("msg") == msg) for m in lst)


def _redact(text, values):
    for k in values:
        if not k:
            continue
        text = text.replace(k, "[key]")
        enc = url_encode(k)
        if enc != k:
            text = text.replace(enc, "[key]")
    return text


class _Runner:
    def __init__(self, prod_root, store, h, s):
        self.prod_root, self.store, self.h, self.s = prod_root, store, h, s
        self.login = StreamLogin()
        self.have_login = self.connected = False
        self.connected_at = self.good_since = self.last_message = self.last_item_at = 0
        self.last_error_at = self.written_at = 0
        self.connects = self.items = self.fresh = self.dropped = 0
        self.failures = 0
        self.last_error = self.day = ""
        self.pending = []

    def log(self, t):
        if self.h.log:
            self.h.log(t)

    def write_status(self, force):
        now = self.h.clock()
        if not force and now >= self.written_at and now - self.written_at < self.s.status_sec:
            return
        self.written_at = now
        d = et_day(now)
        if d != self.day:
            self.day = d
            self.items = self.fresh = self.dropped = 0
        j = {"schema": "news_stream/1", "updated": now, "updated_et": cal.et_iso(now), "connected": self.connected,
             "connected_at": self.connected_at, "good_since": self.good_since, "last_message": self.last_message,
             "last_item_at": self.last_item_at, "day": self.day, "items_today": self.items, "new_today": self.fresh,
             "dropped_today": self.dropped, "waiting": len(self.pending), "connects": self.connects,
             "failures_in_row": self.failures, "last_error": self.last_error, "last_error_at": self.last_error_at}
        ok, why = json_io.atomic_write(stream_status_path(self.prod_root), json_io.dump1(j) + "\n")
        if not ok:
            self.log("status not written: " + str(why))

    def flush(self):
        if not self.pending:
            return
        now = self.h.clock()
        a = self.store.add(self.pending, now)
        if not a.ok:   # kept and tried again; until then the stream does not cover the news, so the polls go on
            if self.good_since:
                self.log("items not stored: " + a.error)
            self.good_since = 0
            self.last_error = "store: " + a.error
            self.last_error_at = now
            if len(self.pending) > self.s.max_pending:
                self.dropped += len(self.pending) - self.s.max_pending
                self.pending = self.pending[-self.s.max_pending:]
            return
        self.pending = []
        if not self.good_since and self.connected:
            self.good_since = now
        self.fresh += a.new_items
        if a.written and self.h.stored:
            self.h.stored(a.written)

    def answer(self, c):
        end = self.h.clock() + self.s.login_sec
        while not self.h.stop() and self.h.clock() < end:
            got, text = c.recv(1)
            if got == GOT_TEXT:
                lst = _messages(text)
                _check_error(lst)
                return lst
        return []

    def session(self):
        conn = self.h.connect(alpaca_stream_url())
        self.connects += 1
        if not _has(self.answer(conn), "success", "connected"):
            raise StreamError("no greeting from the stream")
        conn.send_text(json.dumps({"action": "auth", "key": self.login.id, "secret": self.login.secret},
                                  separators=(",", ":"), ensure_ascii=False))
        if not _has(self.answer(conn), "success", "authenticated"):
            raise StreamError("the login was not confirmed")
        conn.send_text(json.dumps({"action": "subscribe", "news": ["*"]}, separators=(",", ":")))
        if not _has(self.answer(conn), "subscription"):
            raise StreamError("the subscription was not confirmed")
        heard = pinged = self.h.clock()
        self.connected = True
        self.connected_at = self.good_since = self.last_message = heard
        self.log("connected: every story")
        self.write_status(True)
        while not self.h.stop():
            got, text = conn.recv(self.s.recv_sec)
            now = self.h.clock()
            if got != GOT_QUIET:
                heard = now
            if now - heard >= self.s.silent_sec:
                raise StreamError("no sign of life for %d s" % (now - heard))
            if now - pinged >= self.s.ping_sec:
                conn.ping()
                pinged = now
            if got == GOT_TEXT:
                lst = _messages(text)
                _check_error(lst)
                self.last_message = now
                got_items = parse_alpaca_stream(lst, now)
                if got_items:
                    self.last_item_at = now
                self.items += len(got_items)
                self.pending += got_items
            if self.connected_at and now - self.connected_at >= self.s.stable_sec:
                self.failures = 0
            self.flush()
            self.write_status(False)

    def rest(self, sec):
        done = 0
        while done < sec and not self.h.stop():
            n = min(sec - done, 5)
            self.h.wait(n)
            done += n
            self.flush()
            self.write_status(False)

    def run(self):
        while not self.h.stop():
            wait = 0
            why = ""
            try:
                if not self.have_login:
                    self.login = self.h.login()
                    if not self.login.id or not self.login.secret:
                        raise _AuthRefused(self.login.error or "no key for the news stream")
                    self.have_login = True
                self.session()
            except _AuthRefused as e:
                why = str(e)
                self.have_login = False   # read again: the key may have been changed
                wait = self.s.auth_rest_sec
            except Exception as e:   # a dropped connection, a broken frame, a refused upgrade
                why = str(e)
            was_up = self.connected
            self.connected = False
            self.good_since = self.connected_at = 0
            if self.h.stop():
                break
            self.failures += 1
            if not wait:
                wait = backoff_sec(self.failures, self.s.backoff_sec, self.s.backoff_max_sec)
            why = _redact(why, [self.login.id, self.login.secret])
            self.last_error = why[:300]
            self.last_error_at = self.h.clock()
            self.log(("dropped: " if was_up else "not connected: ") + self.last_error + "; again in %d s, the polls go on"
                     % wait)
            if self.failures == 5 or (wait == self.s.auth_rest_sec and self.failures == 1):
                raise_alert(self.prod_root, self.last_error_at, "news_stream_down", "warning",
                            "the live news stream is down, news is asked each minute instead: " + self.last_error)
            self.write_status(True)
            self.rest(wait)
        self.flush()
        self.write_status(True)   # a clean end: the polls take over at once


def run_stream(prod_data, store, h, s=None):
    """runs until h.stop()"""
    _Runner(prod_data, store, h, s or StreamSettings()).run()


def stream_status_path(prod_data):
    return prod_data + "/news/stream/status.json"


def stream_covers(prod_data, now):
    """(covers, last_item): does the stream carry every story now? Connected and nothing missed for the settle time,
    its status fresh, and on a trading day 04:00-20:00 a message in the last STREAM_QUIET_SEC; last_item: the time of
    its last story"""
    j, _ = json_io.read_json(stream_status_path(prod_data))
    if not isinstance(j, dict):
        return False, 0

    def num(k):
        v = j.get(k)
        return int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else 0
    last_item = num("last_item_at")
    if j.get("connected") is not True:
        return False, last_item
    updated, good = num("updated"), num("good_since")
    if updated > now + 5 or now - updated > STREAM_STATUS_MAX_AGE:
        return False, last_item
    if good <= 0 or now - good < STREAM_SETTLE_SEC:
        return False, last_item
    return (cal.session_at(now) == cal.Session.Closed or now - num("last_message") <= STREAM_QUIET_SEC), last_item
