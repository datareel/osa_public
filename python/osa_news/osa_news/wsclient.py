# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
A small WebSocket client (RFC 6455) on the standard library, for the news streams (stream.py): TLS, the HTTP
upgrade, masked client frames, text / ping / pong / close, fragmented messages. One thread uses one connection.
No compression extension is asked for, so every frame is plain.
"""

from __future__ import annotations

import base64
import os
import socket
import ssl
import struct
import urllib.parse


class WsError(Exception):
    pass


class WebSocket:
    def __init__(self, url: str, timeout: float = 15.0, headers=None):
        u = urllib.parse.urlsplit(url)
        if u.scheme not in ('wss', 'ws'):
            raise WsError(f"not a websocket url: {u.scheme}")
        port = u.port or (443 if u.scheme == 'wss' else 80)
        raw = socket.create_connection((u.hostname, port), timeout=timeout)
        if u.scheme == 'wss':
            raw = ssl.create_default_context().wrap_socket(raw, server_hostname=u.hostname)
        self.sock = raw
        self.buf = b''
        self.closed = False
        key = base64.b64encode(os.urandom(16)).decode()
        path = (u.path or '/') + (f"?{u.query}" if u.query else '')
        lines = [f"GET {path} HTTP/1.1", f"Host: {u.hostname}", 'Upgrade: websocket', 'Connection: Upgrade',
                 f"Sec-WebSocket-Key: {key}", 'Sec-WebSocket-Version: 13']
        lines += [f"{k}: {v}" for k, v in (headers or {}).items()]
        self.sock.sendall(('\r\n'.join(lines) + '\r\n\r\n').encode())
        head = self._read_until(b'\r\n\r\n')
        status = head.split(b'\r\n', 1)[0].decode('latin-1')
        if ' 101 ' not in status + ' ':
            raise WsError(f"upgrade refused: {status}")

    def _read_until(self, marker: bytes) -> bytes:
        while marker not in self.buf:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise WsError('connection closed during the handshake')
            self.buf += chunk
        head, self.buf = self.buf.split(marker, 1)
        return head

    def _read(self, n: int) -> bytes:
        while len(self.buf) < n:
            chunk = self.sock.recv(65536)
            if not chunk:
                self.closed = True
                raise WsError('connection closed')
            self.buf += chunk
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def _send(self, opcode: int, payload: bytes) -> None:
        head = bytes([0x80 | opcode])
        n = len(payload)
        if n < 126:
            head += bytes([0x80 | n])
        elif n < 65536:
            head += bytes([0x80 | 126]) + struct.pack('>H', n)
        else:
            head += bytes([0x80 | 127]) + struct.pack('>Q', n)
        mask = os.urandom(4)
        self.sock.sendall(head + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(payload)))

    def send_text(self, text: str) -> None:
        self._send(0x1, text.encode())

    def recv(self, timeout: float | None = None) -> str | None:
        """The next text message; None when none came within timeout (the connection stays usable only when
        nothing of a frame had arrived). Pings are answered here. A close raises WsError."""
        self.sock.settimeout(timeout)
        parts, opcode0 = [], None
        while True:
            try:
                b1, b2 = self._read(2)
            except (socket.timeout, TimeoutError):
                if parts:
                    raise WsError('timed out inside a message')
                return None
            self.sock.settimeout(30)        # the rest of a started frame comes at once
            fin, opcode = b1 & 0x80, b1 & 0x0F
            n = b2 & 0x7F
            if n == 126:
                n = struct.unpack('>H', self._read(2))[0]
            elif n == 127:
                n = struct.unpack('>Q', self._read(8))[0]
            if b2 & 0x80:
                mask = self._read(4)
                payload = bytes(b ^ mask[i % 4] for i, b in enumerate(self._read(n)))
            else:
                payload = self._read(n)
            if opcode == 0x9:               # ping
                self._send(0xA, payload)
                self.sock.settimeout(timeout)
                continue
            if opcode == 0xA:               # pong
                self.sock.settimeout(timeout)
                continue
            if opcode == 0x8:
                self.closed = True
                code = struct.unpack('>H', payload[:2])[0] if len(payload) >= 2 else 1005
                raise WsError(f"closed by the server ({code}) {payload[2:].decode('utf-8', 'replace')}")
            if opcode in (0x1, 0x2):
                opcode0 = opcode
                parts = [payload]
            elif opcode == 0x0:
                parts.append(payload)
            if fin and opcode0 is not None:
                data = b''.join(parts)
                return data.decode('utf-8', 'replace') if opcode0 == 0x1 else data.decode('latin-1')

    def ping(self) -> None:
        self._send(0x9, b'osa')

    def close(self) -> None:
        if not self.closed:
            try:
                self._send(0x8, struct.pack('>H', 1000))
            except OSError:
                pass
        self.closed = True
        try:
            self.sock.close()
        except OSError:
            pass
