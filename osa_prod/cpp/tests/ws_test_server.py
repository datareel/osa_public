#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""A local TLS WebSocket server for test_news_stream (CHANGELOG A484). ws_test_server.py CERT KEY PORT_FILE

One connection: the upgrade, a greeting in the same bytes as the upgrade's answer, then it answers what the client
sends: a login, a subscription (with a ping first and a story in two parts), and a close.
"""
import base64, hashlib, json, os, socket, ssl, struct, sys

cert, key, port_file = sys.argv[1:4]
ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
ctx.load_cert_chain(cert, key)
srv = socket.create_server(("127.0.0.1", 0))
srv.settimeout(30)
with open(port_file + ".tmp", "w") as f:
    f.write(str(srv.getsockname()[1]))
os.rename(port_file + ".tmp", port_file)


def frame(op, data, fin=True):
    n = len(data)
    head = bytes([(0x80 if fin else 0) | op])
    head += bytes([n]) if n < 126 else bytes([126]) + struct.pack(">H", n) if n < 65536 else bytes([127]) + struct.pack(">Q", n)
    return head + data


def text(obj):
    return frame(1, json.dumps(obj).encode())


def exactly(c, n):
    b = b""
    while len(b) < n:
        got = c.recv(n - len(b))
        if not got:
            sys.exit(3)
        b += got
    return b


def read(c):
    b1, b2 = exactly(c, 2)
    n = b2 & 0x7F
    if n == 126:
        n = struct.unpack(">H", exactly(c, 2))[0]
    if not b2 & 0x80:
        sys.exit(4)  # a client's frame must be masked
    mask = exactly(c, 4)
    return b1 & 0x0F, bytes(x ^ mask[i % 4] for i, x in enumerate(exactly(c, n)))


raw, _ = srv.accept()
raw.settimeout(30)
c = ctx.wrap_socket(raw, server_side=True)
req = b""
while b"\r\n\r\n" not in req:
    req += c.recv(4096)
lines = req.decode().split("\r\n")
k = [x.split(": ", 1)[1] for x in lines if x.lower().startswith("sec-websocket-key:")][0]
if len(base64.b64decode(k, validate=True)) != 16:
    sys.exit(5)
accept = base64.b64encode(hashlib.sha1((k + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()).decode()
c.sendall(("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: %s\r\n\r\n" % accept).encode()
          + text([{"T": "success", "msg": "connected"}]))
op, data = read(c)
if json.loads(data) != {"action": "auth", "key": "KEYID", "secret": "SECRETVALUE"}:
    sys.exit(6)
c.sendall(text([{"T": "success", "msg": "authenticated"}]))
op, data = read(c)
c.sendall(text([{"T": "subscription", "news": ["*"]}]) + frame(9, b"hello"))
op, data = read(c)
if op != 0xA or data != b"hello":
    sys.exit(7)
story = json.dumps([{"T": "n", "id": 9, "headline": "ABCD wins a large order", "created_at": "2026-12-11T15:00:00Z",
                     "symbols": ["ABCD"], "url": "", "summary": "s" * 500, "source": "benzinga"}]).encode()
c.sendall(frame(1, story[:200], fin=False) + frame(0, story[200:]))
c.sendall(frame(8, struct.pack(">H", 1001) + b"going away"))
try:
    c.recv(100)
except OSError:
    pass
