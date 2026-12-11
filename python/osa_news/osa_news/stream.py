# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Streaming news (personal, 2026-10-31: "speed and efficiency means everything"): the polls find a headline when its
symbol's turn comes (minutes, hours at the weekend); a stream pushes every headline the moment it is published.

AlpacaStream: Alpaca's real-time news WebSocket (wss://stream.data.alpaca.markets/v1beta1/news, Benzinga sourced,
every symbol: subscribe "*"), with APCA_API_KEY_ID / APCA_API_SECRET_KEY (the alpaca API's keys, sent in the auth
message, never logged). One thread keeps the connection: auth, subscribe, items onto a queue the news manager drains
every second (store, rating, hot list, instant check: the same path as a poll's items), a ping every ping_sec, and a
reconnect after backoff_sec doubling to backoff_max_sec when it drops. Alpaca allows one news stream connection per
account, so it runs only on the node the DRCM node gate allows (the manager stops it on a refusal).
"""

from __future__ import annotations

import json
import logging
import queue
import threading
import time

from .items import make_item
from .wsclient import WebSocket, WsError

log = logging.getLogger('osa_news.stream')

ALPACA_URL = 'wss://stream.data.alpaca.markets/v1beta1/news'


def parse_alpaca(messages) -> list:
    """The news items of one Alpaca stream message (a JSON list of {'T': 'n', ...})."""
    out = []
    for n in messages if isinstance(messages, list) else [messages]:
        if not isinstance(n, dict) or n.get('T') != 'n':
            continue
        source = str(n.get('source') or 'alpaca').strip()
        item = make_item('alpaca_stream', n.get('headline'), n.get('created_at'), n.get('symbols') or [],
                         url=n.get('url') or '', summary=n.get('summary') or '',
                         publisher=source.title() if source.islower() else source)
        if item:
            out.append(item)
    return out


class AlpacaStream:
    NAME = 'alpaca_stream'

    def __init__(self, key: str, secret: str, url: str = ALPACA_URL, connect=WebSocket, ping_sec: float = 30,
                 backoff_sec: float = 5, backoff_max_sec: float = 120, clock=time.time, sleep=time.sleep,
                 stable_sec: float = 60):
        self.stable_sec = stable_sec
        self._key, self._secret = key, secret
        self.url, self.connect = url, connect
        self.ping_sec, self.backoff_sec, self.backoff_max_sec = ping_sec, backoff_sec, backoff_max_sec
        self.clock, self.sleep = clock, sleep
        self.items = queue.Queue()
        self.stop_event = threading.Event()
        self.thread = None
        self.ws = None
        self.state = {'connected': False, 'since': None, 'last_message': None, 'messages': 0, 'items': 0,
                      'connects': 0, 'last_error': None, 'last_error_time': None}

    # ---- control (the manager's thread) ----
    def start(self) -> None:
        if self.thread is not None and self.thread.is_alive():
            return
        self.stop_event.clear()
        self.thread = threading.Thread(target=self.run, name='news-stream-alpaca', daemon=True)
        self.thread.start()

    def stop(self) -> None:
        self.stop_event.set()
        ws = self.ws
        if ws is not None:
            ws.close()                      # wakes the reader
        self.state['connected'] = False

    def running(self) -> bool:
        return self.thread is not None and self.thread.is_alive()

    def drain(self, limit: int = 1000) -> list:
        out = []
        while len(out) < limit:
            try:
                out.append(self.items.get_nowait())
            except queue.Empty:
                break
        return out

    # ---- the stream thread ----
    def run(self) -> None:
        backoff = self.backoff_sec
        while not self.stop_event.is_set():
            started = self.clock()
            try:
                self.session()
            except Exception as error:      # noqa: BLE001 - reported, then reconnect
                msg = _redact(str(error), self._key, self._secret)
                self.state.update(connected=False, last_error=msg[:300], last_error_time=self.clock())
                if not self.stop_event.is_set():
                    log.warning("alpaca news stream: %s (reconnect in %.0fs)", msg, backoff)
            finally:
                if self.ws is not None:
                    self.ws.close()
                    self.ws = None
                self.state['connected'] = False
            if self.state.get('since') and self.state['since'] >= started and \
                    self.clock() - self.state['since'] >= self.stable_sec:
                backoff = self.backoff_sec          # it was up long enough: a fresh drop starts the backoff over
            if self.stop_event.wait(backoff):
                break
            backoff = min(backoff * 2, self.backoff_max_sec)

    def session(self) -> None:
        self.ws = ws = self.connect(self.url)
        self.state['connects'] += 1
        self._expect(ws.recv(15), 'connected')
        ws.send_text(json.dumps({'action': 'auth', 'key': self._key, 'secret': self._secret}))
        self._expect(ws.recv(15), 'authenticated')
        ws.send_text(json.dumps({'action': 'subscribe', 'news': ['*']}))
        sub = ws.recv(15)
        if not sub or 'subscription' not in sub:
            raise WsError(f"subscribe not confirmed: {str(sub)[:200]}")
        self.state.update(connected=True, since=self.clock(), last_error=None)
        log.info("alpaca news stream connected (subscribed to all news)")
        last_ping = self.clock()
        while not self.stop_event.is_set():
            text = ws.recv(timeout=5)
            now = self.clock()
            if text is None:
                if now - last_ping >= self.ping_sec:
                    ws.ping()
                    last_ping = now
                continue
            try:
                data = json.loads(text)
            except ValueError:
                continue
            self.state['messages'] += 1
            self.state['last_message'] = now
            errors = [m for m in (data if isinstance(data, list) else [data])
                      if isinstance(m, dict) and m.get('T') == 'error']
            if errors:
                raise WsError(f"stream error: {errors[0].get('code')} {errors[0].get('msg')}")
            for item in parse_alpaca(data):
                self.items.put(item)
                self.state['items'] += 1

    @staticmethod
    def _expect(text, word: str) -> None:
        if not text or word not in text:
            raise WsError(f"expected {word!r}, got {str(text)[:200]}")


def _redact(text: str, *secrets) -> str:
    for s in secrets:
        if s:
            text = text.replace(s, '***')
    return text
